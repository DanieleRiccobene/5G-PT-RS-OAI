#!/usr/bin/env python3
"""Unit tests; --integration additionally uses loopback iperf and a simulated RRC server."""
import argparse
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from run_ptrs_experiment import LiveMetrics, load_iperf, profile, summarize, ue_network, measurement_series, calibration_result, mcs_limits, profile_text
from ptrs_ue_recovery import LinkLost, UEProcess

HERE = Path(__file__).resolve().parent


class SummaryTests(unittest.TestCase):
    def test_compressed_time_clips_recovery_and_calibration(self):
        from datetime import datetime, timezone
        stamp = lambda n: datetime.fromtimestamp(n, timezone.utc).isoformat()
        trials, reports = [], []
        # 4 x 300s; first profile interrupted and resumed after a 20-minute outage.
        for idx, (wall, seconds, settings) in enumerate([
                (0, 100, (0, 1, 2)), (1300, 200, (0, 1, 2)),
                (1600, 300, (0, 2, 2)), (2000, 300, (0, 2, 4)), (2500, 300, (0, 4, 4))]):
            trials.append(dict(start_utc=stamp(wall), end_utc=stamp(wall+seconds+10),
                               valid_end_utc=stamp(wall+seconds), status="partial", credited_s=seconds,
                               profile=settings, label=str(settings), attempt=idx, ue_id=1))
            reports.append(dict(intervals=[dict(sum=dict(sender=False, start=i, end=i+1, seconds=1,
                                                         bits_per_second=8e6)) for i in range(seconds+10)]))
        points, _, _, markers, duration = measurement_series(trials, reports, [])
        self.assertEqual(duration, 1200)
        self.assertEqual(len(points), 1200)
        self.assertEqual([p['active_s'] for p in markers], [0, 300, 600, 900])
        self.assertEqual(points[100]['active_start_s'], 100)
        self.assertEqual(points[100]['wall_start_epoch'], 1300)

    def test_mcs_limits_and_legend_text(self):
        self.assertEqual(mcs_limits("0,9"), (0, 9))
        for bad in ("9,0", "0,29", "-1,4", "5"):
            with self.assertRaises(argparse.ArgumentTypeError):
                mcs_limits(bad)
        self.assertEqual(profile_text("O0 L1 K2"), "L=1 K=2 (offset 0)")

    def test_capacity_uses_received_rate_and_loss(self):
        trial = dict(status='complete')
        report = lambda rate, loss: dict(end=dict(sum_received=dict(seconds=20, bits_per_second=rate, lost_percent=loss)))
        self.assertTrue(calibration_result([trial], [report(9.99e6, .1)], 10e6, 1)['sustainable'])
        self.assertFalse(calibration_result([trial], [report(8e6, 20)], 10e6, 1)['sustainable'])
        self.assertFalse(calibration_result([trial], [report(8e6, 0)], 10e6, 1)['sustainable'])

    def test_profiles(self):
        self.assertEqual(profile("3,4,4"), (3, 4, 4))
        for value in ("4,1,2", "0,3,2", "0,2", "0,1,3"):
            with self.assertRaises(argparse.ArgumentTypeError):
                profile(value)

    def test_weighted_counters_and_transition_exclusion(self):
        trial = dict(start_utc="a", end_utc="z", label="O0 L1 K2", profile=(0, 1, 2), status="complete")
        base = dict(observed_utc="b", kind="sample", direction="dl", sync="in-sync", phase="configured",
                    profile_offset="0", profile_L="1", profile_K="2", interval_status="active",
                    delta_new_tx="10", delta_retx="5", delta_errors="1", delta_dtx="2", mcs="12")
        rows = [base, dict(base, delta_new_tx="90", delta_retx="9", delta_errors="0"),
                dict(base, interval_status="settling", delta_retx="999"),
                dict(base, sync="out-of-sync", delta_retx="999"),
                dict(base, profile_L="4", delta_retx="999"),
                dict(base, interval_status="no_new_tx", delta_new_tx="0", delta_retx="1", delta_errors="0")]
        result = summarize(rows, trial, {"end": {"sum_received": {"bits_per_second": 8e6, "lost_percent": 20, "jitter_ms": 1}}})
        self.assertAlmostEqual(result["dl_retx_per_new_tx"], .15)
        self.assertAlmostEqual(result["dl_final_errors_per_new_tx"], .01)
        self.assertEqual(result["ip_receiver_mbps"], 8)
        self.assertIsNone(result["ul_bler_filtered"])

    def test_live_disconnect(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"metrics.csv"
            path.write_text("kind,phase,sync,ue_id\nsample,configured,out-of-sync,2\n")
            live = LiveMetrics(path, 1)
            try:
                with self.assertRaisesRegex(RuntimeError, "out of sync"):
                    live.check()
            finally:
                live.close()

    def test_select_managed_rnti_with_other_phone(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'metrics.csv'
            path.write_text('kind,phase,sync,ue_id,rnti\nsample,unknown,in-sync,1,aaaa\nsample,unknown,in-sync,2,bbbb\n')
            live = LiveMetrics(path, 10)
            try:
                self.assertEqual(live.candidate(0, 'bbbb'), 2)
                self.assertIsNone(live.candidate(0, 'cccc'))
                with self.assertRaisesRegex(RuntimeError, 'Multiple'):
                    live.candidate(0)
            finally:
                live.close()

    def test_live_reconnection_id_and_epoch(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"metrics.csv"
            path.write_text("kind,phase,sync,ue_id,rnti,event,observed_utc\n"
                            "sample,configured,in-sync,2,abcd,,2026-10-26T10:00:00+00:00\n")
            live = LiveMetrics(path, 10, 2)
            try:
                since = time.monotonic()
                self.assertEqual(live.candidate(since), 2)
                live.bind(2)
                with path.open('a') as f:
                    f.write("sample,configured,out-of-sync,2,abcd,,2026-10-26T10:00:01+00:00\n"
                            "event,unknown,,3,beef,UE context created,2026-10-26T10:00:02+00:00\n"
                            "sample,unknown,in-sync,3,beef,,2026-10-26T10:00:03+00:00\n")
                self.assertEqual(live.candidate(since), 3)
                live.bind(3)
                self.assertIsNone(live.profile)
                live.check()
            finally:
                live.close()

    def test_managed_process_restart(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            command = directory/'command.json'
            command.write_text(json.dumps([sys.executable, '-c', 'import time; time.sleep(120)']))
            manager = UEProcess(directory, command)
            try:
                first = manager.restart()
                second = manager.restart()
                self.assertNotEqual(first, second)
                self.assertTrue(manager.alive())
                self.assertEqual(manager.restarts, 2)
            finally:
                manager.terminate()
                manager.close()

    def test_managed_exit_diagnostic(self):
        with tempfile.TemporaryDirectory() as d:
            directory = Path(d)
            command = directory/'command.json'
            command.write_text(json.dumps([sys.executable, '-c', 'raise SystemExit(7)']))
            manager = UEProcess(directory, command)
            try:
                manager.restart()
                manager.process.wait(timeout=10)
                self.assertFalse(manager.alive())
                self.assertIn('exit code 7', manager.exit_description())
                self.assertIn('ue-restart-1.log', manager.exit_description())
            finally:
                manager.terminate()
                manager.close()

    def test_managed_logs_in_separate_directory(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as ram:
            directory = Path(d)
            command = directory/'command.json'
            command.write_text(json.dumps([sys.executable, '-c', 'import os; print(os.getcwd(), flush=True)']))
            manager = UEProcess(directory, command, log_dir=Path(ram))
            try:
                manager.restart()
                manager.process.wait(timeout=10)
                link = directory/'ue-restart-1.log'
                self.assertTrue(link.is_symlink())
                self.assertEqual(link.resolve(), (Path(ram)/'ue-restart-1.log').resolve())
                manager.handle.flush()
                self.assertEqual(Path(link.read_text().strip()).resolve(), Path(ram).resolve())
            finally:
                manager.terminate()
                manager.close()

    def test_interrupted_iperf_diagnostic(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'report.json'
            path.write_text('iperf_json_finish: pthread_mutex_lock: Success\n{"intervals": []}\n')
            self.assertEqual(load_iperf(path), {'intervals': []})

    def test_route_readiness_and_current_ip(self):
        address = json.dumps([{'addr_info': [{'family': 'inet', 'local': '12.1.1.164'}]}])
        wrong = json.dumps([{'dev': 'demo-oai'}])
        correct = json.dumps([{'dev': 'oaitun_ue1'}])
        with patch('run_ptrs_experiment.capture', side_effect=[address, wrong, address, correct]) as command:
            with self.assertRaisesRegex(LinkLost, 'Waiting for UE policy routing'):
                ue_network('oaitun_ue1', '192.168.70.138')
            ip, route = ue_network('oaitun_ue1', '192.168.70.138')
            self.assertEqual(ip, '12.1.1.164')
            self.assertEqual(route['dev'], 'oaitun_ue1')
            self.assertTrue(all('get' in c.args[0] or 'show' in c.args[0] for c in command.call_args_list))

    def test_missing_tunnel_is_retryable(self):
        with patch('run_ptrs_experiment.capture', side_effect=RuntimeError('Device does not exist')):
            with self.assertRaises(LinkLost):
                ue_network('oaitun_ue1', '192.168.70.138')


def integration():
    """No SDR, core containers or real UE: only loopback UDP and fabricated log lines."""
    if not shutil.which("iperf3"):
        raise RuntimeError("iperf3 required for integration test")
    root = Path(tempfile.mkdtemp(prefix="ptrs-experiment-test-"))
    gnb = root/"gnb.log"
    gnb.write_text("")
    bindir = root/"bin"
    bindir.mkdir()
    real_iperf = shutil.which('iperf3')
    busy_file = root/'inject-busy-once'
    busy_file.touch()
    fake_iperf = bindir/'iperf3'
    fake_iperf.write_text('#!/usr/bin/env python3\nimport os,sys,json,time\nfrom pathlib import Path\n'
                         f'p=Path({str(busy_file)!r})\n'
                         'if "-c" in sys.argv and p.exists():\n p.unlink(); print(\'{"error":"the server is busy running a test. try again later"}\'); sys.exit(1)\n'
                         'if "-c" in sys.argv and os.environ.get("TEST_CAPACITY_BPS"):\n'
                         ' rate=float(sys.argv[sys.argv.index("-b")+1]); seconds=int(sys.argv[sys.argv.index("-t")+1]); cap=float(os.environ["TEST_CAPACITY_BPS"])\n'
                         ' received=min(rate,cap); loss=100*(1-received/rate); time.sleep(seconds)\n'
                         ' v=dict(sender=False,seconds=seconds,bits_per_second=received,lost_percent=loss,bytes=received*seconds/8)\n'
                         ' print(json.dumps(dict(intervals=[dict(sum=dict(v,start=0,end=seconds))],end=dict(sum_received=v)))); sys.exit(0)\n'
                         f'os.execv({real_iperf!r}, [{real_iperf!r}]+sys.argv[1:])\n')
    fake_iperf.chmod(0o755)
    # Route inspection is intentionally mocked; traffic itself stays on loopback.
    fake_ip = bindir/"ip"
    fake_ip.write_text('#!/usr/bin/env python3\nimport sys\n'
                       'print(\'[ {"addr_info": [{"family":"inet","local":"127.0.0.1"}]} ]\' if "addr" in sys.argv else \'[ {"dev": "lo", "type": "unicast"} ]\')\n')
    fake_ip.chmod(0o755)
    fake_docker = bindir/"docker"
    fake_docker.write_text('#!/usr/bin/env python3\nimport os,sys\n'
                           'assert sys.argv[1] == "exec"\ncmd=sys.argv[3:]\n'
                           'if cmd[0] == "iperf3" and "-s" in cmd: cmd += ["-B", "127.0.0.1"]\n'
                           'os.execvp(cmd[0],cmd)\n')
    fake_docker.chmod(0o755)
    environment = dict(os.environ, PATH=str(bindir)+os.pathsep+os.environ["PATH"])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    listener.settimeout(.2)
    telnet_port = listener.getsockname()[1]
    with socket.socket() as port_socket:
        port_socket.bind(("127.0.0.1", 0))
        iperf_port = port_socket.getsockname()[1]
    halt = threading.Event()
    lock = threading.Lock()
    commands = []
    reject = threading.Event()
    recovery_test = threading.Event()
    generation_file = root/'ue-generation'
    drop_after = [float('inf')]

    def append(text):
        with lock, gnb.open("a") as f:
            f.write(text)

    def stats():
        n = 0
        last_identity = None
        while not halt.wait(.1):
            n += 1
            try:
                generation = int(generation_file.read_text()) if generation_file.exists() else 0
            except ValueError:
                continue
            ue, rnti = (3, 'beef') if recovery_test.is_set() and generation >= 2 else (2, '9ac5')
            sync = 'out-of-sync' if recovery_test.is_set() and generation < 2 and time.monotonic() >= drop_after[0] else 'in-sync'
            if (ue, rnti) != last_identity:
                if last_identity:
                    append(f"Remove NR rnti 0x{last_identity[1]}\n")
                append(f"[NR_RRC] [--] (cellID 0, UE ID {ue} RNTI {rnti}) Create UE context: CU UE ID {ue}\n")
                last_identity = (ue, rnti)
            append(f"[NR_MAC] Frame.Slot {n%1024}.0\nUE RNTI {rnti} CU-UE-ID {ue} {sync} PH 48 dB, average RSRP -73 (2 meas)\n"
                   f"UE {rnti}: dlsch_rounds {n*100}/{n*10}/{n}/0, dlsch_errors 0, pucch0_DTX 0 (SNR 19.1-0.9 dB), BLER 0.1 MCS (0) 12 CCE fail 0, goodput 9.8 Mbps\n"
                   f"UE {rnti}: ulsch_rounds {n*10}/{n}/0/0, ulsch_errors 0, ulsch_DTX 0, BLER 0.1 MCS (0) 10 (Qm 2 deltaMCS 0 dB) NPRB 5 SNR 15.0 (+0.0) dB CCE fail 0, goodput 0.1 Mbps\n")

    def rrc():
        while not halt.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            with conn:
                message = conn.recv(1024).decode().strip()
                commands.append(message)
                if message.startswith("ci set_dl_mcs "):
                    low, high = message.split()[2:]
                    conn.sendall(f"DL MCS limits set to {low}..{high}\nsoftmodem_gnb> ".encode())
                    continue
                if reject.is_set():
                    conn.sendall(b"Usage: rrc ptrs <rrc_ue_id decimal> <offset 0..3>\nsoftmodem_gnb> ")
                    continue
                _, _, ue, offset, l, k = message.split()
                conn.sendall(f"Queued PT-RS offset {offset} for RRC UE {ue}; check gNB PT-RS update logs for acceptance/completion\nsoftmodem_gnb> ".encode())
                append(f"PT-RS update UE {ue}: draining DL HARQ before offset {offset} (xid 1)\n"
                       f"PT-RS update UE {ue}: applied L={l} K={k} with offset {offset} (xid 1)\n"
                       f"PT-RS update UE {ue}: completed offset {offset} (xid 1)\n")
                if recovery_test.is_set() and ue == '2':
                    drop_after[0] = time.monotonic()+1.8

    threads = [threading.Thread(target=fn, daemon=True) for fn in (stats, rrc)]
    for thread in threads:
        thread.start()
    try:
        command = [sys.executable, str(HERE/"run_ptrs_experiment.py"), "--ue-id", "2",
                                 "--no-restart-ue", "--offered-mbps", "10",
                                 "--gnb-log", str(gnb), "--output", str(root/"results"),
                                 "--profile", "0,1,2", "--profile", "3,4,4", "--duration", "2",
                                 "--ue-interface", "lo", "--ue-ip", "127.0.0.1", "--server-ip", "127.0.0.1",
                                 "--iperf-port", str(iperf_port), "--port", str(telnet_port), "--dl-mcs", "20"]
        result = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=45)
        print(result.stdout)
        if result.returncode:
            raise AssertionError(result.stderr + f"\nArtifacts: {root}")
        assert commands == ["ci set_dl_mcs 0 9", "rrc ptrs 2 0 1 2", "ci set_dl_mcs 20 20", "rrc ptrs 2 0 1 2",
                            "rrc ptrs 2 3 4 4", "ci set_dl_mcs 0 9"], commands
        initial = json.loads((root/'results'/'experiment.json').read_text())
        assert initial['recoveries'] == 0
        assert any(e['type'] == 'traffic_retry' for e in initial['events'])
        data = json.loads((root/"results"/"summary.json").read_text())
        assert len(data) == 2 and all(r["status"] == "complete" for r in data)
        assert all(r["dl_samples"] > 0 and r["ip_receiver_mbps"] > 0 for r in data), data
        for name in ("goodput.png", "throughput.png", "bler.png", "bler.csv", "metrics.csv", "summary.csv"):
            assert (root/"results"/name).stat().st_size > 100
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", iperf_port)) != 0, "Owned iperf server leaked"
        calibrated = list(command)
        pos = calibrated.index('--offered-mbps')
        del calibrated[pos:pos+2]
        calibrated[calibrated.index('--output')+1] = str(root/'calibrated')
        calibrated += ['--capacity-rates', '1,2', '--capacity-seconds', '1']
        calibrated_result = subprocess.run(calibrated, env=dict(environment, TEST_CAPACITY_BPS='1500000'),
                                           capture_output=True, text=True, timeout=60)
        assert calibrated_result.returncode == 0, calibrated_result.stdout + calibrated_result.stderr
        calibrated_state = json.loads((root/'calibrated/experiment.json').read_text())
        assert calibrated_state['capacity_bps'] == 1500000, calibrated_state['calibration']
        assert calibrated_state['offered_bps'] == 1575000
        assert len(calibrated_state['calibration']) == 6
        assert all(t['credited_s'] > 0 for t in calibrated_state['trials'])
        assert len(json.loads((root/'calibrated/plot-markers.json').read_text())) == 2
        reject.set()
        command[command.index("--output")+1] = str(root/"rejected")
        rejected = subprocess.run(command, env=environment, capture_output=True, text=True, timeout=30)
        assert rejected.returncode == 1, rejected.stdout + rejected.stderr
        failed = json.loads((root/"rejected"/"experiment.json").read_text())
        assert failed["status"] == "failed" and not failed["trials"], failed
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", iperf_port)) != 0, "Server leaked on rejection"
        reject.clear()
        recovery_test.set()
        simulated_ue = root/'simulated_ue.py'
        simulated_ue.write_text('import sys,time\nfrom pathlib import Path\np=Path(sys.argv[1])\n'
                                'n=int(p.read_text()) if p.exists() else 0\np.write_text(str(n+1))\ntime.sleep(300)\n')
        ue_command = root/'ue-command.json'
        ue_command.write_text(json.dumps([sys.executable, str(simulated_ue), str(generation_file)]))
        resumed_command = list(command)
        resumed_command.remove('--no-restart-ue')
        resumed_command[resumed_command.index('--output')+1] = str(root/'recovered')
        resumed_command[resumed_command.index('--duration')+1] = '4'
        # One profile, interrupted and resumed on a new RRC ID.
        del resumed_command[resumed_command.index('--profile')+2:resumed_command.index('--profile')+4]
        resumed_command += ['--ue-command-json', str(ue_command), '--restart-delay', '0', '--max-recoveries', '2']
        resumed = subprocess.run(resumed_command, env=environment, capture_output=True, text=True, timeout=45)
        print(resumed.stdout)
        assert resumed.returncode == 0, resumed.stderr + f'\nArtifacts: {root}'
        recovered = json.loads((root/'recovered'/'experiment.json').read_text())
        assert recovered['recoveries'] == 1, recovered
        assert [t['ue_id'] for t in recovered['trials']] == [2, 3], recovered
        assert recovered['trials'][0]['credited_s'] > 0, recovered
        assert abs(sum(t.get('credited_s', 0) for t in recovered['trials'])-4) < .05
        assert any(e['type'] == 'outage' and e.get('new_ue_id') == 3 for e in recovered['events'])
        assert [c for c in commands if c.startswith('rrc')][-1] == 'rrc ptrs 3 0 1 2', commands
        # Reattachment at the robust range, then forcing again for the new UE context.
        assert commands[-4:] == ['ci set_dl_mcs 0 9', 'rrc ptrs 3 0 1 2', 'ci set_dl_mcs 20 20', 'ci set_dl_mcs 0 9'], commands
        print(f"PASS loopback integration: profiles, rejection, UE restart, new ID, resumed duration, time plots. Artifacts: {root}")
    finally:
        halt.set()
        for thread in threads:
            thread.join(timeout=2)
        listener.close()
        manifest_file = root/'recovered'/'experiment.json'
        if manifest_file.exists():
            pid = json.loads(manifest_file.read_text()).get('active_ue_pid')
            if pid:
                try:
                    os.kill(pid, 15)
                except ProcessLookupError:
                    pass


if __name__ == "__main__":
    if "--integration" in sys.argv:
        integration()
    else:
        unittest.main()
