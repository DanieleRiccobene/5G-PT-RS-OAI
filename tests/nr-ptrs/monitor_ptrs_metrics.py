#!/usr/bin/env python3
"""Export gNB MAC statistics and PT-RS lifecycle events to CSV; no radio changes."""
import argparse
import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time


FIELDS = (
    "kind", "line", "observed_utc", "frame_slot", "ue_id", "rnti", "direction",
    "sync", "rsrp_dbm", "profile_offset", "profile_L", "profile_K", "phase",
    "rounds_total", "errors_total", "dtx_total", "delta_new_tx", "delta_retx",
    "delta_errors", "delta_dtx", "retx_per_new_tx", "final_errors_per_new_tx",
    "interval_status", "bler_filtered", "mcs_table", "mcs", "mac_goodput_mbps",
    "feedback_snr_db", "overflow_total", "event", "prb_new_total", "prb_retx_total", "prb_current",
    "delta_prb_new", "delta_prb_retx", "prb_per_new_tx", "prb_per_retx",
)
ANSI = re.compile(r"\x1b\[[0-9;]*m")
NUM = r"[-+]?\d+(?:\.\d+)?"


class Monitor:
    def __init__(self, ue_id, settle_samples=2):
        self.ue_id = ue_id
        self.settle_samples = settle_samples
        self.reset()

    def reset(self):
        self.line = 0
        self.frame = ""
        self.overflow = 0
        self.contexts = {}
        self.previous = {}
        self.previous_prb = {}
        self.profile = {}
        self.phase = "unknown"
        self.settling = {"dl": self.settle_samples, "ul": self.settle_samples}

    def boundary(self):
        self.previous.clear()
        self.previous_prb.clear()
        self.settling = {"dl": self.settle_samples, "ul": self.settle_samples}

    def feed(self, raw, observed=""):
        self.line += 1
        text = ANSI.sub("", raw).strip()
        row = dict(kind="event", line=self.line, observed_utc=observed,
                   frame_slot=self.frame, ue_id=self.ue_id)
        frame = re.search(r"Frame.Slot (\d+\.\d+)", text)
        if frame:
            self.frame = frame[1]
        if "ERROR_CODE_OVERFLOW" in text:
            self.overflow += 1
            row.update(overflow_total=self.overflow, event=text)
            return row
        create = re.search(r"UE ID (\d+) RNTI ([0-9a-fA-F]+)\) Create UE context", text)
        if create and int(create[1]) == self.ue_id:
            self.contexts.clear()
            self.profile.clear()
            self.phase = "unknown"
            self.boundary()
            row.update(phase=self.phase, rnti=create[2].lower(), event="UE context created")
            return row
        context = re.search(r"UE RNTI ([0-9a-fA-F]+) CU-UE-ID (\d+) (in-sync|out-of-sync).*", text)
        if context:
            rnti = context[1].lower()
            rsrp = re.search(r"average RSRP (-?\d+)", text)
            self.contexts[rnti] = (int(context[2]), context[3], rsrp[1] if rsrp else "")
        event = re.search(rf"PT-RS update UE {self.ue_id}: (.*)", text)
        if event:
            detail = event[1]
            if "draining DL HARQ" in detail:
                self.phase = "transition"
                self.boundary()
            applied = re.search(r"applied L=(\d+) K=(\d+) with offset (\d+)", detail)
            if applied:
                self.profile.update(profile_L=applied[1], profile_K=applied[2])
            complete = re.search(r"completed offset (\d+)", detail)
            if complete:
                self.profile["profile_offset"] = complete[1]
                self.phase = "configured"
                self.boundary()
            if any(s in detail for s in ("cancelled", "timeout", "releasing")):
                self.phase = "uncertain"
                self.profile.clear()
                self.boundary()
            row.update(self.profile, phase=self.phase, event=detail, overflow_total=self.overflow)
            return row
        removed = re.search(r"Remove NR rnti 0x([0-9a-fA-F]+)", text)
        if removed:
            identity = self.contexts.pop(removed[1].lower(), None)
            if identity and identity[0] == self.ue_id:
                self.boundary()
                self.profile.clear()
                self.phase = "disconnected"
                row.update(phase=self.phase, event=text, overflow_total=self.overflow)
                return row
        match = re.search(r"UE ([0-9a-fA-F]+): (dl|ul)sch_rounds ([\d/]+), .*?sch_errors (\d+)", text)
        if not match:
            return None
        rnti, direction = match[1].lower(), match[2]
        identity = self.contexts.get(rnti)
        if not identity or identity[0] != self.ue_id:
            return None
        rounds = [int(n) for n in match[3].split("/")]
        dtx = re.search(r"(?:pucch0_DTX|ulsch_DTX) (\d+)", text)
        current = (rounds, int(match[4]), int(dtx[1]) if dtx else 0)
        key = (rnti, direction)
        old = self.previous.get(key)
        self.previous[key] = current
        row.update(self.profile, kind="sample", rnti=rnti, direction=direction,
                   sync=identity[1], rsrp_dbm=identity[2], phase=self.phase,
                   rounds_total=match[3], errors_total=current[1], dtx_total=current[2],
                   overflow_total=self.overflow)
        status = "baseline"
        if old:
            valid = (len(old[0]) == len(rounds) and all(a >= b for a, b in zip(rounds, old[0]))
                     and current[1] >= old[1] and current[2] >= old[2])
            if not valid:
                status = "counter_reset"
            elif self.phase in ("transition", "uncertain"):
                status = self.phase
            elif self.settling[direction] > 0:
                status = "settling"
                self.settling[direction] -= 1
            else:
                new = rounds[0] - old[0][0]
                retx = sum(rounds[1:]) - sum(old[0][1:])
                errors, dtx_delta = current[1] - old[1], current[2] - old[2]
                status = "active" if new else "no_new_tx"
                row.update(delta_new_tx=new, delta_retx=retx, delta_errors=errors, delta_dtx=dtx_delta)
                if new:
                    row.update(retx_per_new_tx=retx / new, final_errors_per_new_tx=errors / new)
        row["interval_status"] = status
        prbs = re.search(r"PRB_new_total (\d+) PRB_retx_total (\d+) PRB_current (\d+)", text)
        if prbs:
            counts = tuple(map(int, prbs.groups()))
            row.update(zip(("prb_new_total", "prb_retx_total", "prb_current"), counts))
            previous_prb = self.previous_prb.get(key)
            self.previous_prb[key] = counts
            if (previous_prb and status in ("active", "no_new_tx")
                    and all(a >= b for a, b in zip(counts[:2], previous_prb[:2]))):
                new_prb, retx_prb = (a-b for a, b in zip(counts[:2], previous_prb[:2]))
                row.update(delta_prb_new=new_prb, delta_prb_retx=retx_prb)
                if row.get("delta_new_tx"):
                    row["prb_per_new_tx"] = new_prb / row["delta_new_tx"]
                if row.get("delta_retx"):
                    row["prb_per_retx"] = retx_prb / row["delta_retx"]
        for pattern, names in (
            (rf"BLER ({NUM}) MCS \((\d+)\) (\d+)", ("bler_filtered", "mcs_table", "mcs")),
            (rf"goodput ({NUM}) Mbps", ("mac_goodput_mbps",)),
            (rf"SNR ({NUM})", ("feedback_snr_db",)),
        ):
            value = re.search(pattern, text)
            if value:
                row.update(zip(names, value.groups()))
        return row


class MonitorGroup:
    """Route each context's log records to independent counters; global hardware events once."""
    def __init__(self, settle_samples=2):
        self.monitors = {}
        self.identities = {}
        self.settle_samples = settle_samples
        self.line = self.overflow = 0
        self.frame = ""

    def feed(self, raw, observed=""):
        self.line += 1
        text = ANSI.sub("", raw).strip()
        frame = re.search(r"Frame.Slot (\d+\.\d+)", text)
        if frame:
            self.frame = frame[1]
        if "ERROR_CODE_OVERFLOW" in text:
            self.overflow += 1
            return dict(kind="event", line=self.line, observed_utc=observed,
                        frame_slot=self.frame, overflow_total=self.overflow, event=text)
        header = re.search(r"UE RNTI ([0-9a-fA-F]+) CU-UE-ID (\d+)", text)
        create = re.search(r"UE ID (\d+) RNTI ([0-9a-fA-F]+)\) Create UE context", text)
        event = re.search(r"PT-RS update UE (\d+):", text)
        rnti = re.search(r"(?:UE |Remove NR rnti 0x)([0-9a-fA-F]+)(?::|$)", text)
        ue_id = None
        if header:
            ue_id = int(header[2])
            self.identities[header[1].lower()] = ue_id
        elif create:
            ue_id = int(create[1])
            self.identities[create[2].lower()] = ue_id
        elif event:
            ue_id = int(event[1])
        elif rnti:
            ue_id = self.identities.get(rnti[1].lower())
        if ue_id is None:
            return None
        monitor = self.monitors.setdefault(ue_id, Monitor(ue_id, self.settle_samples))
        monitor.frame = self.frame
        row = monitor.feed(raw, observed)
        if row:
            row.update(line=self.line, overflow_total=self.overflow)
        if "Remove NR rnti" in text and rnti:
            self.identities.pop(rnti[1].lower(), None)
        return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gnb-log", required=True, type=Path)
    parser.add_argument("--ue-id", required=True, type=int, help="Current decimal CU/RRC UE ID")
    parser.add_argument("--output", required=True, type=Path, help="New CSV file; existing files are preserved")
    parser.add_argument("--follow", action="store_true", help="Continue reading appended complete lines; Ctrl+C stops")
    parser.add_argument("--from-end", action="store_true", help="With --follow, seed state from history but export only new lines")
    parser.add_argument("--settle-samples", type=int, default=2, help="Intervals excluded after baseline/change, per direction")
    parser.add_argument("--ready-file", type=Path, help="Create after catching up with log history (automation handshake)")
    parser.add_argument("--all-ues", action="store_true", help="Track separate counters for all RRC UE IDs for reconnection experiments")
    args = parser.parse_args()
    if args.ue_id < 1 or args.settle_samples < 0 or (args.from_end and not args.follow):
        parser.error("Use a positive UE ID, nonnegative settle count, and --from-end only with --follow")
    if args.output.resolve() == args.gnb_log.resolve():
        parser.error("Output must differ from input")
    monitor = MonitorGroup(args.settle_samples) if args.all_ues else Monitor(args.ue_id, args.settle_samples)
    count = 0
    try:
        with args.gnb_log.open() as log, args.output.open("x", newline="") as output:
            writer = csv.DictWriter(output, FIELDS)
            writer.writeheader()
            output.flush()
            ready = False
            historical_end = args.gnb_log.stat().st_size if args.from_end else 0
            while True:
                position = log.tell()
                line = log.readline()
                if line and line.endswith("\n"):
                    historical = position < historical_end
                    observed = datetime.now(timezone.utc).isoformat() if args.follow and not historical else ""
                    row = monitor.feed(line, observed)
                    if row and not historical:
                        writer.writerow(row)
                        output.flush()
                        count += 1
                    continue
                if not args.follow:
                    if line:
                        row = monitor.feed(line)
                        if row:
                            writer.writerow(row)
                            count += 1
                    break
                log.seek(position)  # retain incomplete final line until the writer finishes it
                if args.ready_file and not ready:
                    args.ready_file.write_text("ready\n")
                    ready = True
                if args.gnb_log.stat().st_size < position:
                    raise RuntimeError("Log was truncated; restart monitor for the new gNB session")
                if args.gnb_log.stat().st_ino != os.fstat(log.fileno()).st_ino:
                    raise RuntimeError("Log was replaced; restart monitor for the new gNB session")
                time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Wrote {count} rows to {args.output}")


if __name__ == "__main__":
    main()
