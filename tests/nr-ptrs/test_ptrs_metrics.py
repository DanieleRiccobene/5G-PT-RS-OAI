#!/usr/bin/env python3
"""Check measurement boundaries and counter handling, including inactive links."""
import unittest
from monitor_ptrs_metrics import Monitor, MonitorGroup


def stats(rounds, errors=0, dtx=0, ue="9ac5"):
    return (f"UE {ue}: dlsch_rounds {rounds}, dlsch_errors {errors}, "
            f"pucch0_DTX {dtx} (SNR 19.1-0.9 dB), BLER 0.12500 "
            "MCS (0) 12 CCE fail 3, goodput 4.25 Mbps")


class MetricsTest(unittest.TestCase):
    def setUp(self):
        self.m = Monitor(2, settle_samples=0)
        self.m.feed("\x1b[0mUE RNTI 9ac5 CU-UE-ID 2 in-sync PH 48 dB, average RSRP -73 (5 meas)")

    def test_deltas_and_idle(self):
        self.assertEqual(self.m.feed(stats("100/20/5/1"))["interval_status"], "baseline")
        row = self.m.feed(stats("120/24/6/1", 1, 2))
        self.assertEqual(row["delta_new_tx"], 20)
        self.assertEqual(row["delta_retx"], 5)
        self.assertEqual(row["retx_per_new_tx"], .25)
        self.assertEqual(row["final_errors_per_new_tx"], .05)
        self.assertEqual(row["mac_goodput_mbps"], "4.25")
        self.assertEqual(row["feedback_snr_db"], "19.1")
        idle = self.m.feed(stats("120/24/6/1", 1, 2))
        self.assertEqual(idle["interval_status"], "no_new_tx")
        self.assertNotIn("retx_per_new_tx", idle)

    def test_prb_deltas_and_context_boundary(self):
        self.m.feed(stats("100/20/5/1") + ", PRB_new_total 2400 PRB_retx_total 400 PRB_current 24")
        row = self.m.feed(stats("110/22/5/1") + ", PRB_new_total 2600 PRB_retx_total 448 PRB_current 24")
        self.assertEqual(row['delta_prb_new'], 200)
        self.assertEqual(row['prb_per_new_tx'], 20)
        self.assertEqual(row['prb_per_retx'], 24)
        self.m.boundary()
        row = self.m.feed(stats("111/22/5/1") + ", PRB_new_total 2624 PRB_retx_total 448 PRB_current 24")
        self.assertNotIn('delta_prb_new', row)

    def test_change_excludes_crossing_interval(self):
        self.m.feed(stats("100/20/5/1"))
        self.m.feed("PT-RS update UE 2: draining DL HARQ before offset 0 (xid 1)")
        self.m.feed("PT-RS update UE 2: applied L=2 K=4 with offset 0 (xid 1)")
        self.m.feed("PT-RS update UE 2: completed offset 0 (xid 1)")
        row = self.m.feed(stats("120/24/6/1"))
        self.assertEqual(row["interval_status"], "baseline")
        self.assertNotIn("delta_new_tx", row)
        self.assertEqual(row["profile_L"], "2")
        self.assertEqual(row["profile_K"], "4")
        self.assertEqual(row["profile_offset"], "0")

    def test_counter_reset_other_ue_and_overflow(self):
        self.m.feed(stats("100/20/5/1"))
        self.assertEqual(self.m.feed(stats("2/0/0/0"))["interval_status"], "counter_reset")
        self.m.feed("UE RNTI abcd CU-UE-ID 3 in-sync PH 48 dB")
        self.assertIsNone(self.m.feed(stats("100/20/5/1", ue="abcd")))
        self.assertEqual(self.m.feed("ERROR_CODE_OVERFLOW (Out of sequence error)")["overflow_total"], 1)

    def test_settling_and_release(self):
        self.m.settling["dl"] = 1
        self.m.feed(stats("100/20/5/1"))
        self.assertEqual(self.m.feed(stats("120/24/6/1"))["interval_status"], "settling")
        self.assertEqual(self.m.feed(stats("140/28/7/1"))["interval_status"], "active")
        self.assertEqual(self.m.feed("Remove NR rnti 0x9ac5")["phase"], "disconnected")
        self.assertIsNone(self.m.feed(stats("150/30/7/1")))

    def test_group_isolates_reconnection_counters(self):
        group = MonitorGroup(0)
        group.feed("UE RNTI 9ac5 CU-UE-ID 2 in-sync PH 48 dB")
        self.assertEqual(group.feed(stats("100/20/5/1"))["ue_id"], 2)
        event = group.feed("Remove NR rnti 0x9ac5")
        self.assertEqual(event["phase"], "disconnected")
        group.feed("UE RNTI abcd CU-UE-ID 3 in-sync PH 48 dB")
        row = group.feed(stats("5/0/0/0", ue="abcd"))
        self.assertEqual(row["ue_id"], 3)
        self.assertEqual(row["interval_status"], "baseline")
        self.assertNotIn("delta_new_tx", row)


if __name__ == "__main__":
    unittest.main()
