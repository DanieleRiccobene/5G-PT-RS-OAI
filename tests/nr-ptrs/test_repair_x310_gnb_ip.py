"""Serial protection and temporary routing cleanup tests; no hardware access."""
import json
import subprocess
import unittest
from unittest.mock import patch

import repair_x310_gnb_ip as repair


class RepairTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.reads = 0

    def run_command(self, argv, check=True):
        self.commands.append(argv)
        output, code = '', 0
        if argv[0] == 'pgrep':
            code = 1
        elif argv[:4] == ['ip', '-j', 'route', 'get']:
            subnet = argv[-1].split('.')[2]
            output = json.dumps([{'dev': repair.GNB_INTERFACE if subnet == '40' else repair.UE_INTERFACE,
                                  'prefsrc': f'192.168.{subnet}.1'}])
        elif argv[:4] == ['ip', '-j', 'route', 'show']:
            output = '[]'
        elif '--read-all' in argv:
            self.reads += 1
            output = 'EEPROM ["ip-addr3"] is "192.168.50.2"'
        return subprocess.CompletedProcess(argv, code, output, '')

    def invoke(self, identities):
        with patch.object(repair.os, 'geteuid', return_value=0), \
                patch.object(repair, 'run', side_effect=self.run_command), \
                patch.object(repair, 'identify', side_effect=identities):
            repair.repair()

    def assert_cleaned(self):
        self.assertIn(['ip', 'route', 'del', '192.168.50.2/32', 'dev', repair.GNB_INTERFACE], self.commands)
        self.assertIn(['ip', 'addr', 'del', '192.168.50.1/32', 'dev', repair.GNB_INTERFACE], self.commands)

    def test_writes_only_gnb_and_restores_route(self):
        self.invoke([True, False, True, True])
        writes = [c for c in self.commands if '--values=ip-addr3=192.168.40.2' in c]
        self.assertEqual(len(writes), 1)
        self.assertIn('serial=34EEB9C', writes[0][1])
        # A second pre-reboot read would still return the cached old value.
        self.assertEqual(self.reads, 1)
        self.assertFalse(any('--values=ip-addr3' in c for c in self.commands))
        self.assert_cleaned()

    def test_wrong_serial_prevents_write_and_restores_route(self):
        with self.assertRaisesRegex(RuntimeError, 'wrong serial'):
            self.invoke([True, False, RuntimeError('wrong serial')])
        self.assertFalse(any(c[0] == repair.EEPROM for c in self.commands))
        self.assert_cleaned()

    def test_correct_addresses_require_no_mutation(self):
        self.invoke([True, True])
        self.assertFalse(any(c[:2] == ['ip', 'addr'] or c[0] == repair.EEPROM for c in self.commands))


if __name__ == '__main__':
    unittest.main()
