#!/usr/bin/env python3
"""Run the 24 single-port DL PT-RS patterns over local OAI RFsim (no SDR/core).

Each case starts a fresh gNB/UE pair so the RRC configuration is consistent.
Results and full logs are kept under --output. No privileged system changes.
"""
import argparse
import itertools
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[2]
CONF = ROOT / 'targets/PROJECTS/GENERIC-NR-5GC/CONF'
# Carrier PRBs -> (gNB base configuration, UE SSB subcarrier offset)
CARRIERS = {106: ('gnb.sa.band78.fr1.106PRB.usrpb210.conf', 516),
            24: ('gnb.ptrs.band78.fr1.24PRB.usrpx310.conf', 24)}

def stop(proc):
    if proc and proc.poll() is None:
        os.killpg(proc.pid, signal.SIGINT)
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()

def run_case(args, spacing, density, offset):
    name = f'L{spacing}-K{density}-O{offset}'
    folder = args.output / name
    folder.mkdir()
    conf_name, ssb = CARRIERS[args.carrier]
    # Drop any PT-RS block of the base configuration; the case inserts its own.
    base = re.sub(r'phaseTrackingRS\s*=\s*\(\{.*?\}\);', '', (CONF / conf_name).read_text(), flags=re.S)
    # RFsim roles and ports come from the command line, not a hardware config's block.
    base = re.sub(r'\nrfsimulator\s*:\s*\{.*?\};', '\n', base, flags=re.S)
    thresholds = {1: (0, 1, 2), 2: (0, 1, 29), 4: (0, 29, 29)}[spacing]
    frequency_threshold = 25 if density == 2 else 24
    if args.runtime_profiles:
        # Same table-0 thresholds produced by nr_cellgroup_set_ptrs_profile.
        # This remains a startup PHY-test matrix, not live RRC reconfiguration.
        thresholds = {1: (2, 2, 2), 2: (2, 2, 29), 4: (2, 29, 29)}[spacing]
        frequency_threshold = 276 if density == 2 else 1
    config = f'''phaseTrackingRS = ({{
      dl_ptrsFreqDensity0_0 = 1;
      dl_ptrsFreqDensity1_0 = {frequency_threshold};
      dl_ptrsTimeDensity0_0 = {thresholds[0]};
      dl_ptrsTimeDensity1_0 = {thresholds[1]};
      dl_ptrsTimeDensity2_0 = {thresholds[2]};
      dl_ptrsEpreRatio_0 = 0;
      dl_ptrsReOffset_0 = {offset - 1};
    }});'''
    if args.baseline:
        config = ''
    base, count = re.subn(r'(gNB_name\s*=\s*"[^"]*"\s*;)', lambda m: m[0] + '\n' + config, base, count=1)
    if count != 1:
        raise RuntimeError('Cannot locate gNB configuration entry')
    (folder / 'gnb.conf').write_text(base)
    # libconfig resolves includes next to the case configuration.
    for include in re.findall(r'@include\s+"([^"]+)"', base):
        (folder / include).write_bytes((CONF / include).read_bytes())
    common = ['--rfsim', '--phy-test', '--rfsimulator.[0].serverport', str(args.port),
              '--log_config.global_log_options', 'level,nocolor', '--log_config.phy_log_level', 'debug']
    gcmd = [str(args.build / 'nr-softmodem'), '-O', 'gnb.conf', *common, '--rfsimulator.[0].serveraddr', 'server',
            '-m', '12', '-M', '24', '-l', '1', '-D', '2',
            '--gNBs.[0].min_rxtxtime', '6', '--gNBs.[0].do_SRS', 'none']
    ucmd = [str(args.build / 'nr-uesoftmodem'), *common, '-r', str(args.carrier), '--numerology', '1', '--band', '78',
            '-C', '3619200000', '--ssb', str(ssb), '--rfsimulator.[0].serveraddr', '127.0.0.1',
            '--log_config.mac_log_level', 'debug']
    (folder / 'commands.json').write_text(json.dumps({'gnb': gcmd, 'ue': ucmd}, indent=2))
    env = os.environ.copy()
    env['LD_LIBRARY_PATH'] = str(args.build) + ':' + env.get('LD_LIBRARY_PATH', '')
    gnb = ue = None
    result = {'case': name, 'L': spacing, 'K': density, 'offset': offset, 'ptrs_enabled': not args.baseline, 'status': 'FAIL'}
    started = time.monotonic()
    try:
        with (folder / 'gnb.log').open('w') as gf, (folder / 'ue.log').open('w') as uf:
            gnb = subprocess.Popen(gcmd, cwd=folder, env=env, stdout=gf, stderr=subprocess.STDOUT, start_new_session=True)
            deadline = time.monotonic() + args.timeout
            while not ((folder / 'reconfig.raw').exists() and (folder / 'rbconfig.raw').exists()):
                if gnb.poll() is not None:
                    raise RuntimeError(f'gNB exited during startup: {gnb.returncode}')
                if time.monotonic() > deadline:
                    raise RuntimeError('Timed out waiting for RRC configuration')
                time.sleep(0.2)
            ue = subprocess.Popen(ucmd, cwd=folder, env=env, stdout=uf, stderr=subprocess.STDOUT, start_new_session=True)
            # Observe decoded scheduled data, plus actual TX/RX PT-RS processing.
            expected = f'L={spacing} K={density} offset={offset} kRE={(0, 2, 6, 8)[offset]}'
            while time.monotonic() < deadline:
                time.sleep(0.5)
                glog = (folder / 'gnb.log').read_text(errors='replace')
                ulog = (folder / 'ue.log').read_text(errors='replace')
                # Scheduled PHY-test data uses 24 RB and MCS 12. Exclude SIB decodes.
                decoded = re.findall(r'DLSCH Decoded,[^\n]*result: ([01])[^\n]*mcs 12[^\n]*nb_rb 24\b', ulog)
                measured = decoded[args.warmup:args.warmup + args.blocks]
                good = measured.count('1')
                bad = measured.count('0')
                tx = glog.count('DL PT-RS TX ' + expected)
                rx = ulog.count('DL PT-RS RX ' + expected)
                result.update(decoded_ok=good, decoded_nok=bad, total_observed=len(decoded), warmup_blocks=args.warmup, tx_ptrs_symbols=tx, rx_ptrs_symbols=rx)
                if re.search(r'Assertion .*failed|Segmentation fault|AddressSanitizer', glog + ulog):
                    raise RuntimeError('Modem assertion/crash; inspect logs')
                if gnb.poll() is not None or ue.poll() is not None:
                    raise RuntimeError(f'Modem exited: gNB={gnb.poll()}, UE={ue.poll()}')
                if len(measured) >= args.blocks and (args.baseline or (tx > 0 and rx > 0)):
                    result['status'] = 'PASS' if bad == 0 else 'DECODE_ERRORS'
                    break
                if len(glog) + len(ulog) > 200 * 1024 * 1024:
                    raise RuntimeError('Log size limit exceeded')
            else:
                raise RuntimeError('Timed out before enough decoded blocks with verified PT-RS')
    except Exception as exc:
        result['error'] = str(exc)
    finally:
        stop(ue)
        stop(gnb)
    result['elapsed_seconds'] = round(time.monotonic() - started, 2)
    (folder / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
    return result

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--build', type=Path, default=ROOT / 'build')
    ap.add_argument('--output', type=Path, required=True, help='New directory for logs and results')
    ap.add_argument('--port', type=int, default=14043)
    ap.add_argument('--blocks', type=int, default=100)
    ap.add_argument('--warmup', type=int, default=20)
    ap.add_argument('--timeout', type=float, default=45)
    ap.add_argument('--baseline', action='store_true', help='Run without PT-RS as a control')
    ap.add_argument('--runtime-profiles', action='store_true',
                    help='Use runtime-controller spacing thresholds; each case still restarts the PHY-test pair')
    ap.add_argument('--limit', type=int, default=24, help='Limit cases for debugging')
    ap.add_argument('--carrier', type=int, choices=sorted(CARRIERS), default=106,
                    help='Carrier PRBs; with 24 the 24 scheduled RBs contain the DC subcarrier')
    ap.add_argument('--case', action='append', help='Repeatable L,K,OFFSET subset, e.g. 4,4,0')
    args = ap.parse_args()
    if args.blocks < 1 or args.warmup < 0 or not 1 <= args.limit <= 24 or args.timeout <= 0:
        ap.error('blocks/timeout must be positive, warmup nonnegative, and limit in 1..24')
    args.build = args.build.resolve()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    metadata = {'blocks_per_case': args.blocks, 'warmup_blocks': args.warmup,
                'baseline': args.baseline, 'runtime_profiles': args.runtime_profiles,
                'channel': 'RFsim default direct connection, no added noise or jammer',
                'dmrs_type': 1, 'layers': 1, 'mcs': 12, 'scheduled_rbs': 24, 'carrier_prbs': args.carrier,
                'binary_sha256': {name: hashlib.sha256((args.build / name).read_bytes()).hexdigest()
                                  for name in ('nr-softmodem', 'nr-uesoftmodem')}}
    (args.output / 'metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
    results = []
    cases = list(itertools.product((1, 2, 4), (2, 4), range(4)))[:args.limit]
    if args.case:
        cases = [tuple(int(v) for v in c.split(',')) for c in args.case]
        if not all(c in itertools.product((1, 2, 4), (2, 4), range(4)) for c in cases):
            ap.error('--case must be L,K,OFFSET with L in 1,2,4, K in 2,4 and OFFSET in 0..3')
    for spacing, density, offset in cases:
        result = run_case(args, spacing, density, offset)
        results.append(result)
        (args.output / 'summary.json').write_text(json.dumps(results, indent=2) + '\n')
        print(json.dumps(result), flush=True)
    return 0 if all(r['status'] == 'PASS' for r in results) else 1

if __name__ == '__main__':
    raise SystemExit(main())
