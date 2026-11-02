#!/usr/bin/env python3
"""Move only X310 34EEB9C from 192.168.50.2 to 192.168.40.2.

The gNB is connected to enp4s0f0np0; UE 34EEB9E stays on enp4s0f1np1.
Default: plan only. --apply needs root for temporary host routing.
"""
import argparse
import json
import os
import re
import subprocess

from setup_two_x310 import identify, run


EEPROM = '/usr/libexec/uhd/utils/usrp_burn_mb_eeprom'
GNB_INTERFACE = 'enp4s0f0np0'
UE_INTERFACE = 'enp4s0f1np1'


def repair():
    if os.geteuid() != 0:
        raise RuntimeError('Run with sudo: temporary radio routing requires root')
    if run(['pgrep', '-f', r'(^|/)uhd_image_loader([[:space:]]|$)'], check=False).returncode == 0:
        raise RuntimeError('Wait for uhd_image_loader before changing radio routing')
    for process in ('nr-softmodem', 'nr-uesoftmodem'):
        if run(['pgrep', '-x', process], check=False).returncode == 0:
            raise RuntimeError(f'Stop {process} before changing radio routing')
    for address, interface, source in (
            ('192.168.40.2', GNB_INTERFACE, '192.168.40.1'),
            ('192.168.50.2', UE_INTERFACE, '192.168.50.1')):
        routes = json.loads(run(['ip', '-j', 'route', 'get', address]).stdout)
        if len(routes) != 1 or routes[0].get('dev') != interface or routes[0].get('prefsrc') != source:
            raise RuntimeError(f'Unexpected route to {address}: {routes}; no changes made')
    # Identify the UE on its normal route. Never write to this device.
    identify('192.168.50.2', '34EEB9E')
    if identify('192.168.40.2', '34EEB9C', check=False):
        print('Both serials already respond at their intended addresses; no changes needed.')
        return
    if json.loads(run(['ip', '-j', 'route', 'show', 'exact', '192.168.50.2/32']).stdout):
        raise RuntimeError('Existing 192.168.50.2/32 route must be reviewed; no changes made')
    address_added = route_added = False
    try:
        run(['ip', 'addr', 'add', '192.168.50.1/32', 'dev', GNB_INTERFACE, 'noprefixroute'])
        address_added = True
        run(['ip', 'route', 'add', '192.168.50.2/32', 'dev', GNB_INTERFACE, 'src', '192.168.50.1'])
        route_added = True
        identify('192.168.50.2', '34EEB9C')
        device = '--args=type=x300,addr=192.168.50.2,serial=34EEB9C'
        before = run([EEPROM, device, '--read-all']).stdout
        match = re.search(r'EEPROM\s+\["ip-addr3"\]\s+is\s+"([^"]+)"', before)
        current = match.group(1) if match else None
        if current == '192.168.40.2':
            print('34EEB9C EEPROM already contains 192.168.40.2; power-cycle it to activate.')
        elif current == '192.168.50.2':
            result = run([EEPROM, device, '--values=ip-addr3=192.168.40.2'])
            print(result.stdout, end='')
            # X300 firmware serves cached EEPROM reads until reboot. A fresh
            # utility process cannot verify this write before a power cycle.
            print('UHD write command succeeded. Address verification is pending a power cycle of 34EEB9C.')
        else:
            raise RuntimeError('Unexpected ip-addr3 value; EEPROM not changed')
    finally:
        # Remove only temporary entries successfully created by this invocation.
        cleanup_errors = []
        if route_added:
            result = run(['ip', 'route', 'del', '192.168.50.2/32', 'dev', GNB_INTERFACE], check=False)
            if result.returncode:
                cleanup_errors.append(result.stderr)
        if address_added:
            result = run(['ip', 'addr', 'del', '192.168.50.1/32', 'dev', GNB_INTERFACE], check=False)
            if result.returncode:
                cleanup_errors.append(result.stderr)
        if cleanup_errors:
            raise RuntimeError(f'Temporary network cleanup failed: {cleanup_errors}')
    identify('192.168.50.2', '34EEB9E')
    print('UE 34EEB9E remains reachable at 192.168.50.2. Its EEPROM was not changed.')
    print('Power-cycle only gNB X310 34EEB9C, then verify discovery at 192.168.40.2.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if not args.apply:
        print(__doc__)
    else:
        try:
            repair()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise SystemExit(str(exc))
