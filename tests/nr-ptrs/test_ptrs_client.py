#!/usr/bin/env python3
"""Check the CLI wire command and acknowledgment requirements without a modem."""
import contextlib
import importlib.util
import io
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("ptrs_client", Path(__file__).with_name("set_ptrs_offset.py"))
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class Connection:
    def __init__(self):
        self.command = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def settimeout(self, timeout):
        pass

    def sendall(self, command):
        self.command = command

    def recv(self, size):
        return b"Queued PT-RS offset 2 for RRC UE 7; check logs\nsoftmodem_gnb> "


class ClientTests(unittest.TestCase):
    def run_client(self, extra, log_text=None):
        connection = Connection()
        # The first chunk is a deliberately incomplete line. The client must
        # retain it until the following read completes the record.
        log = unittest.mock.MagicMock()
        log.read.side_effect = [log_text[:19], log_text[19:]] if log_text else [""]
        output = io.StringIO()
        argv = ["set_ptrs_offset.py", "--ue-id", "7", "--offset", "2", *extra]
        with patch("sys.argv", argv), patch.object(client.socket, "create_connection", return_value=connection), \
             patch.object(client.Path, "open", return_value=log), \
             patch.object(client.time, "monotonic", side_effect=[0, 0, 0, 20]), \
             patch.object(client.time, "sleep"), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            try:
                status = client.main()
            except SystemExit as exc:
                status = exc.code
        return status, connection.command, output.getvalue(), log

    def test_legacy_offset_only_wire_format(self):
        status, command, output, _ = self.run_client([])
        self.assertEqual(status, 0)
        self.assertEqual(command, b"rrc ptrs 7 2\n")
        self.assertIn("Queued only", output)

    def test_combined_profile_requires_matching_application(self):
        lines = (
            "PT-RS update UE 7: draining DL HARQ before offset 2 (xid 1)\n"
            "PT-RS update UE 7: applied L=4 K=2 with offset 2 (xid 1)\n"
            "PT-RS update UE 7: completed offset 2 (xid 1)\n"
        )
        status, command, _, log = self.run_client(
            ["--time-spacing", "4", "--freq-spacing", "2", "--gnb-log", "fake.log"], lines)
        self.assertEqual(status, 0)
        self.assertEqual(command, b"rrc ptrs 7 2 4 2\n")
        log.seek.assert_called_once_with(0, 2)
        log.close.assert_called_once()

    def test_offset_completion_alone_cannot_confirm_profile(self):
        lines = (
            "PT-RS update UE 7: draining DL HARQ before offset 2 (xid 1)\n"
            "PT-RS update UE 7: applied L=1 K=4 with offset 2 (xid 1)\n"
            "PT-RS update UE 7: completed offset 2 (xid 1)\n"
        )
        status, _, output, _ = self.run_client(
            ["--time-spacing", "4", "--freq-spacing", "2", "--gnb-log", "fake.log"], lines)
        self.assertEqual(status, 1)
        self.assertIn("Timed out", output)

    def test_partial_or_invalid_spacing_rejected_before_connection(self):
        for args in (["--time-spacing", "2"], ["--freq-spacing", "4"],
                     ["--time-spacing", "3", "--freq-spacing", "2"]):
            status, command, _, _ = self.run_client(args)
            self.assertEqual(status, 2)
            self.assertIsNone(command)


if __name__ == "__main__":
    unittest.main()
