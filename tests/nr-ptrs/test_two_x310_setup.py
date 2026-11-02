"""Mocked checks for duplicate-address repair and serial guards; no hardware access."""
import json
import subprocess
import unittest
from unittest.mock import patch

import setup_two_x310 as setup


class SetupTests(unittest.TestCase):
    def fake_run(self, argv, check=True):
        self.commands.append(argv)
        output = ''
        code = 0
        if argv[0] == 'pgrep':
            code = 1
        elif argv[:5] == ['ip', '-j', '-4', 'addr', 'show']:
            addresses = [{'local': '192.168.40.1', 'prefixlen': 24}]
            if argv[-1] == 'enp4s0f0np0':
                addresses.append({'local': '192.168.50.1', 'prefixlen': 24})
            output = json.dumps([{'addr_info': addresses}])
        elif argv[:4] == ['ip', '-j', 'route', 'get']:
            output = json.dumps([{'dev': 'enp4s0f1np1'}])
        elif argv[:4] == ['ip', '-j', 'route', 'show']:
            output = json.dumps(getattr(self, 'stale_routes', [])) if '192.168.40.0/24' in argv else '[]'
        elif '--read-all' in argv:
            output = 'EEPROM ["ip-addr3"] is "192.168.40.2"'
        elif '--values=ip-addr3' in argv:
            output = 'EEPROM ["ip-addr3"] is "192.168.50.2"'
        return subprocess.CompletedProcess(argv, code, output, '')

    def invoke(self, extra, identities):
        self.commands = []
        with patch('sys.argv', ['setup', '--apply']+extra), patch('setup_two_x310.os.geteuid', return_value=0), \
                patch('setup_two_x310.Path.is_file', return_value=True), \
                patch('setup_two_x310.run', side_effect=self.fake_run), \
                patch('setup_two_x310.identify', side_effect=identities):
            setup.main()

    def test_explicit_repair_and_temp_cleanup(self):
        self.invoke(['--repair-duplicate-host-ip'], [True, False, True])
        self.assertIn(['ip', 'addr', 'del', '192.168.40.1/24', 'dev', 'enp4s0f0np0'], self.commands)
        self.assertIn(['ip', 'addr', 'del', '192.168.40.1/32', 'dev', 'enp4s0f0np0'], self.commands)
        writes = [c for c in self.commands if '--values=ip-addr3=192.168.50.2' in c]
        self.assertEqual(len(writes), 1)
        self.assertIn('serial=34EEB9C', writes[0][1])
        self.assertFalse(any(c[:3] == ['ip', 'addr', 'del'] and c[-1] == 'enp4s0f1np1' for c in self.commands))

    def test_requires_explicit_repair(self):
        with self.assertRaisesRegex(RuntimeError, 'unexpected IPv4'):
            self.invoke([], [])
        self.assertFalse(any(c[:2] in (['ip', 'link'], ['ip', 'addr']) for c in self.commands))

    def test_stale_subnet_route_removed(self):
        self.stale_routes = [{'dst': '192.168.40.0/24', 'dev': 'enp4s0f0np0',
                              'prefsrc': '192.168.40.1', 'metric': 102}]
        self.invoke(['--repair-duplicate-host-ip'], [True, False, True])
        self.assertIn(['ip', 'route', 'del', '192.168.40.0/24', 'dev', 'enp4s0f0np0',
                       'src', '192.168.40.1', 'metric', '102'], self.commands)

    def test_unexpected_subnet_route_is_preserved(self):
        self.stale_routes = [{'dst': '192.168.40.0/24', 'dev': 'enp4s0f0np0',
                              'prefsrc': '192.168.40.1', 'gateway': '192.168.50.254'}]
        with self.assertRaisesRegex(RuntimeError, 'Unexpected radio subnet route'):
            self.invoke(['--repair-duplicate-host-ip'], [])
        self.assertFalse(any(c[:3] == ['ip', 'route', 'del'] for c in self.commands))

    def test_serial_failure_prevents_eeprom_write(self):
        with self.assertRaisesRegex(RuntimeError, 'wrong UE serial'):
            self.invoke(['--repair-duplicate-host-ip'], [True, False, RuntimeError('wrong UE serial')])
        self.assertFalse(any('--values=ip-addr3=192.168.50.2' in c for c in self.commands))
        self.assertIn(['ip', 'route', 'del', '192.168.40.2/32', 'dev', 'enp4s0f0np0'], self.commands)


if __name__ == '__main__':
    unittest.main()
