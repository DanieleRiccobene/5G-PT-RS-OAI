#!/usr/bin/env python3
"""Start the two X310 modems and a calibrated 10 MHz PT-RS density experiment."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / 'build'
CONF = ROOT / 'targets/PROJECTS/GENERIC-NR-5GC/CONF'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=BUILD/'ptrs-experiments'/datetime.now().strftime('density-10mhz-%Y%m%d-%H%M%S'))
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--gnb-cpus', help='Optional taskset CPU list for the gNB')
    parser.add_argument('--ue-cpus', help='Optional taskset CPU list for the UE')
    parser.add_argument('--reconnect-timeout', type=float, default=60)
    parser.add_argument('--max-recoveries', type=int, default=2)
    parser.add_argument('--burst-tx', action='store_true', help='Use timed TDD bursts instead of continuous TX')
    parser.add_argument('--sl-ahead', type=int, default=6, help='gNB TX processing advance in slots')
    parser.add_argument('--usrp-tx-thread', action='store_true', help='Use a separate gNB USRP transmit thread')
    parser.add_argument('--startup-timeout', type=float, default=120,
                        help='Maximum seconds to launch the first traffic probe')
    parser.add_argument('--dl-mcs', type=int, choices=range(29), metavar='0..28',
                        help='Force this DL MCS after the UE attaches (attachment uses --attach-dl-mcs); default: adaptive')
    parser.add_argument('--attach-dl-mcs', default='0,9', metavar='MIN,MAX',
                        help='Adaptive DL MCS range for (re)attachment when --dl-mcs is used (default 0,9)')
    parser.add_argument('--duration', type=int, default=300, help='Measurement seconds per PT-RS profile')
    parser.add_argument('--log-root', type=Path, default=Path('/dev/shm/oai-ptrs'),
                        help='RAM-backed directory for modem logs and working files (default: /dev/shm/oai-ptrs)')
    args = parser.parse_args()
    if not 1 <= args.sl_ahead < 20 or args.reconnect_timeout <= 0 or args.max_recoveries < 1 or args.startup_timeout <= 0:
        parser.error('Use sl-ahead 1..19, positive timeouts, and at least one recovery')
    session = args.output.resolve()
    # The modems write logs synchronously from real-time threads. On the root HDD,
    # ext4 journal waits blocked those threads for 100-400 ms, causing USRP
    # overflows/late TX and loss of UE synchronization; keep logs in RAM instead.
    ram = args.log_root.resolve()/session.name
    gnb = [str(BUILD/'nr-softmodem'), '-O', str(CONF/'gnb.ptrs.band78.fr1.24PRB.usrpx310.conf'),
           '--gNBs.[0].min_rxtxtime', '6', '--RUs.[0].sl_ahead', str(args.sl_ahead),
           '--continuous-tx', '--telnetsrv', '--telnetsrv.shrmod', 'rrc,ci',
           '--telnetsrv.listenaddr', '127.0.0.1', '--telnetsrv.listenport', '9081']
    ue = [str(BUILD/'nr-uesoftmodem'), '-O', str(CONF/'ue.conf'), '--band', '78', '--numerology', '1',
          '-r', '24', '-C', '3619200000', '--ssb', '24', '--ue-fo-compensation', '--cont-fo-comp', '1',
          '--RUs.[0].att_rx', '20', '--agc']
    if args.burst_tx:
        gnb.remove('--continuous-tx')
    if args.usrp_tx_thread:
        gnb += ['--usrp-tx-thread-config', '1']
    if args.gnb_cpus:
        gnb = ['taskset', '-c', args.gnb_cpus] + gnb
    if args.ue_cpus:
        ue = ['taskset', '-c', args.ue_cpus] + ue
    runner = [sys.executable, str(ROOT/'tests/nr-ptrs/run_ptrs_experiment.py'), '--ue-id', '1',
              '--gnb-log', str(session/'gnb.log'), '--ue-command-json', str(session/'ue-command.json'),
              '--output', str(session/'measurement'), '--max-recoveries', str(args.max_recoveries),
              '--reconnect-timeout', str(args.reconnect_timeout), '--modem-log-dir', str(ram),
              '--duration', str(args.duration)]
    if args.dl_mcs is not None:
        runner += ['--dl-mcs', str(args.dl_mcs), '--attach-dl-mcs', args.attach_dl_mcs]
    if args.dry_run:
        print(json.dumps(dict(gnb=gnb, ue=ue, experiment=runner, modem_logs=str(ram)), indent=2))
        return 0
    if os.geteuid() != 0:
        raise RuntimeError('Run this launcher with sudo in your terminal; root is required for UE tunnel creation and real-time scheduling')
    for name in ('nr-softmodem', 'nr-uesoftmodem'):
        if subprocess.run(['pgrep', '-x', name], stdout=subprocess.DEVNULL).returncode == 0:
            raise RuntimeError(f'{name} is already running; stop it before launching the isolated 10 MHz experiment')
    # Fail before radio startup if the core or host dependencies are unavailable.
    subprocess.run(['docker', 'inspect', 'oai-amf', 'oai-upf', 'oai-ext-dn'], check=True, stdout=subprocess.DEVNULL)
    subprocess.run(['iperf3', '--version'], check=True, stdout=subprocess.DEVNULL)
    import matplotlib  # noqa: F401
    session.mkdir(parents=True, exist_ok=False)
    os.chmod(session, 0o755)
    ram.mkdir(parents=True, exist_ok=False)
    os.chmod(ram, 0o755)
    (ram/'gnb.log').touch()
    (session/'gnb.log').symlink_to(ram/'gnb.log')
    (session/'ue-command.json').write_text(json.dumps(ue, indent=2)+'\n')
    (session/'commands.json').write_text(json.dumps(dict(gnb=gnb, ue=ue, runner=runner), indent=2)+'\n')
    print(f'Session: {session}', flush=True)
    print(f'Live modem logs (RAM): {ram}', flush=True)
    child = None
    startup_expired = False
    traffic_started = False
    with (ram/'gnb.log').open('w') as gnb_log, (session/'runner.log').open('w') as runner_log:
        modem = subprocess.Popen(gnb, cwd=ram, stdout=gnb_log, stderr=subprocess.STDOUT, start_new_session=True)
        startup_deadline = time.monotonic() + args.startup_timeout
        try:
            deadline = startup_deadline
            while True:
                if modem.poll() is not None:
                    raise RuntimeError(f'gNB exited ({modem.returncode}); see {session}/gnb.log')
                log = (session/'gnb.log').read_text(errors='replace')
                if 'Received NGSetupResponse' in log:
                    try:
                        with socket.create_connection(('127.0.0.1', 9081), timeout=1):
                            break
                    except OSError:
                        pass
                if time.monotonic() > deadline:
                    startup_expired = True
                    raise RuntimeError('gNB did not establish NGAP and telnet before startup timeout')
                time.sleep(1)
            child = subprocess.Popen(runner, cwd=BUILD, stdout=runner_log, stderr=subprocess.STDOUT, start_new_session=True)
            (session/'processes.json').write_text(json.dumps(dict(gnb_pid=modem.pid, runner_pid=child.pid)))
            print('gNB connected to core; UE startup and capacity calibration launched.', flush=True)
            last = 0
            while child.poll() is None:
                if modem.poll() is not None:
                    raise RuntimeError('gNB exited during experiment')
                if not traffic_started:
                    try:
                        state = json.loads((session/'measurement/experiment.json').read_text())
                        traffic_started = bool(state.get('trials'))
                    except (OSError, ValueError):
                        pass
                    if not traffic_started and time.monotonic() >= startup_deadline:
                        startup_expired = True
                        raise RuntimeError('Startup timeout: no traffic probe launched; stopping this attempt')
                if time.monotonic()-last >= 30:
                    state_path = session/'measurement/experiment.json'
                    if state_path.exists():
                        try:
                            state = json.loads(state_path.read_text())
                            credit = sum(t.get('credited_s', 0) for t in state['trials'] if not t.get('calibration'))
                            print(f"Status: {state.get('stage', state['status'])}; completed measurement {credit:.0f}/{4*args.duration}s; "
                                  f"recoveries {state['recoveries']}; see runner.log for current progress", flush=True)
                        except (ValueError, KeyError):
                            pass
                    last = time.monotonic()
                time.sleep(1)
            return child.returncode
        finally:
            if child and child.poll() is None:
                child.send_signal(signal.SIGTERM)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
            if startup_expired:
                from ptrs_ue_recovery import UEProcess
                try:
                    state = json.loads((session/'measurement/experiment.json').read_text())
                    if state.get('active_ue_pid'):
                        UEProcess(session, pid=state['active_ue_pid']).terminate()
                except (OSError, ValueError, RuntimeError):
                    pass
                if modem.poll() is None:
                    os.killpg(modem.pid, signal.SIGINT)
                    try:
                        modem.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(modem.pid, signal.SIGKILL)
                        modem.wait()
            # Radios are intentionally left running for inspection after a normal
            # runner exit. A failed gNB startup has no UE child to clean up.
            # /dev/shm does not survive a reboot: keep a disk snapshot of the logs.
            snapshot = session/'modem-logs'
            snapshot.mkdir(exist_ok=True)
            for log in sorted(ram.glob('*.log')):
                try:
                    shutil.copyfile(log, snapshot/log.name)
                except OSError as exc:
                    print(f'Could not snapshot {log}: {exc}', flush=True)
            print(f'Logs and results: {session} (log snapshot in {snapshot}; live logs in {ram})', flush=True)


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        sys.exit(main())
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
