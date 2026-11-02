#!/usr/bin/env python3
"""Prepare two directly connected X310s on separate NIC ports; default is plan only.

--apply changes host addresses and the UE radio's ip-addr3 EEPROM entry.
It does not flash FPGA images. Stop both modems before applying.
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess


def run(argv, check=True):
    result = subprocess.run(argv, text=True, capture_output=True, timeout=60)
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(argv)}: {result.stderr.strip() or result.stdout.strip()}")
    return result


def identify(address, serial, check=True):
    result = run(['uhd_find_devices', f'--args=type=x300,addr={address}'], check=False)
    found = re.findall(r'^\s*serial:\s*(\S+)', result.stdout, re.MULTILINE)
    if found == [serial]:
        return True
    if check:
        raise RuntimeError(f"Expected X310 serial {serial} at {address}; discovered {found}")
    return False


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apply', action='store_true', help='Apply NIC configuration and UE IP EEPROM change; needs root')
    p.add_argument('--repair-duplicate-host-ip', action='store_true',
                   help='Remove only misplaced 192.168.40.1 from the UE-facing NIC before setup')
    p.add_argument('--gnb-interface', default='enp4s0f1np1')
    p.add_argument('--ue-interface', default='enp4s0f0np0')
    p.add_argument('--gnb-serial', default='34EEB9E')
    p.add_argument('--ue-serial', default='34EEB9C')
    args = p.parse_args()
    if args.gnb_interface == args.ue_interface or args.gnb_serial == args.ue_serial:
        p.error('The two interfaces and serial numbers must be distinct')
    print(f'gNB: {args.gnb_interface} 192.168.40.1/24 -> X310 {args.gnb_serial} 192.168.40.2')
    print(f'UE:  {args.ue_interface} 192.168.50.1/24 -> X310 {args.ue_serial} 192.168.50.2')
    print('Both X310 cables must use radio SFP port 1 (HG 10G). MTU: 9000.')
    if not args.apply:
        print('Plan only. --apply requires root and persistently changes the UE radio IP; power-cycle UE afterward.')
        return
    if os.geteuid() != 0:
        raise RuntimeError('Run with sudo to configure NIC addresses')
    if run(['pgrep', '-f', r'(^|/)uhd_image_loader([[:space:]]|$)'], check=False).returncode == 0:
        raise RuntimeError('Wait for the FPGA image loader to finish before changing radio routes')
    for process in ('nr-softmodem', 'nr-uesoftmodem'):
        if run(['pgrep', '-x', process], check=False).returncode == 0:
            raise RuntimeError(f'Stop {process} before configuring the radio network')
    eeprom = Path('/usr/libexec/uhd/utils/usrp_burn_mb_eeprom')
    if not eeprom.is_file():
        raise RuntimeError(f'Missing UHD EEPROM utility: {eeprom}')
    configurations = []
    for interface, address in ((args.gnb_interface, '192.168.40.1'), (args.ue_interface, '192.168.50.1')):
        data = json.loads(run(['ip', '-j', '-4', 'addr', 'show', 'dev', interface]).stdout)
        addresses = [a for link in data for a in link.get('addr_info', [])]
        current = [a['local'] for a in addresses]
        allowed = {address}
        if args.repair_duplicate_host_ip and interface == args.ue_interface:
            allowed.add('192.168.40.1')
        if any(a not in allowed for a in current):
            raise RuntimeError(f'{interface} has unexpected IPv4 addresses {current}; no addresses were removed')
        configurations.append((interface, address, addresses))
    # Validate both interfaces before changing either of them.
    for interface, address, addresses in configurations:
        run(['ip', 'link', 'set', 'dev', interface, 'mtu', '9000', 'up'])
        current = [a['local'] for a in addresses]
        if address not in current:
            run(['ip', 'addr', 'add', f'{address}/24', 'dev', interface])
        if interface == args.ue_interface and args.repair_duplicate_host_ip:
            for alias in addresses:
                if alias['local'] == '192.168.40.1':
                    prefix = alias['prefixlen']
                    run(['ip', 'addr', 'del', f'192.168.40.1/{prefix}', 'dev', interface])
                    print(f'Removed duplicate 192.168.40.1/{prefix} from {interface}')
    if args.repair_duplicate_host_ip:
        # A managed connected route can survive removal of the duplicate address.
        # Remove only the old radio subnet route on the UE-facing interface.
        stale = json.loads(run(['ip', '-j', 'route', 'show', 'exact', '192.168.40.0/24',
                                'dev', args.ue_interface]).stdout)
        for entry in stale:
            if (entry.get('dst') != '192.168.40.0/24'
                    or entry.get('dev') != args.ue_interface or entry.get('gateway')
                    or entry.get('prefsrc') != '192.168.40.1'):
                raise RuntimeError(f'Unexpected radio subnet route; review before removal: {entry}')
            command = ['ip', 'route', 'del', '192.168.40.0/24', 'dev', args.ue_interface,
                       'src', '192.168.40.1']
            if 'metric' in entry:
                command += ['metric', str(entry['metric'])]
            run(command)
            print(f'Removed stale 192.168.40.0/24 route from {args.ue_interface}')
    route = json.loads(run(['ip', '-j', 'route', 'get', '192.168.40.2']).stdout)
    if not route or route[0].get('dev') != args.gnb_interface:
        raise RuntimeError(f'gNB route still selects the wrong interface: {route}; no EEPROM write attempted')
    identify('192.168.40.2', args.gnb_serial)
    if identify('192.168.50.2', args.ue_serial, check=False):
        print('UE radio already uses 192.168.50.2; EEPROM unchanged.')
        return
    # Both radios initially use 40.2. A temporary /32 directs ONLY that radio
    # destination to the UE NIC port while its serial and EEPROM are checked.
    existing = json.loads(run(['ip', '-j', 'route', 'show', 'exact', '192.168.40.2/32']).stdout)
    if existing:
        raise RuntimeError('An existing 192.168.40.2/32 host route must be reviewed before proceeding')
    temporary_address = temporary_route = False
    try:
        run(['ip', 'addr', 'add', '192.168.40.1/32', 'dev', args.ue_interface, 'noprefixroute'])
        temporary_address = True
        run(['ip', 'route', 'add', '192.168.40.2/32', 'dev', args.ue_interface, 'src', '192.168.40.1'])
        temporary_route = True
        identify('192.168.40.2', args.ue_serial)
        device = f'--args=type=x300,addr=192.168.40.2,serial={args.ue_serial}'
        before = run([str(eeprom), device, '--read-all']).stdout
        if 'ip-addr3' not in before:
            raise RuntimeError('Could not read the UE radio ip-addr3 EEPROM entry')
        run([str(eeprom), device, '--values=ip-addr3=192.168.50.2'])
        after = run([str(eeprom), device, '--values=ip-addr3']).stdout
        if '192.168.50.2' not in after:
            raise RuntimeError('UE IP EEPROM readback did not confirm 192.168.50.2')
        print('UE ip-addr3 readback confirmed 192.168.50.2. Power-cycle this UE radio to activate it.')
    finally:
        if temporary_route:
            run(['ip', 'route', 'del', '192.168.40.2/32', 'dev', args.ue_interface], check=False)
        if temporary_address:
            run(['ip', 'addr', 'del', '192.168.40.1/32', 'dev', args.ue_interface], check=False)
    print('Temporary route removed. Host NIC addresses are runtime settings and must be restored after host reboot.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
