#!/usr/bin/env python3
"""Calibrate downlink capacity, then compare four PT-RS densities using reverse UDP."""
import argparse
import csv
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import uuid
import math

from ptrs_ue_recovery import LinkLost, LiveMetrics, UEProcess

HERE = Path(__file__).resolve().parent
DEFAULT_PROFILES = [(0, 1, 2), (0, 2, 2), (0, 2, 4), (0, 4, 4)]


class TrafficBusy(RuntimeError):
    """The iperf server, rather than the UE, needs to finish/reset its old test."""


class TrafficStuck(RuntimeError):
    """The iperf end-of-test exchange did not finish although the UE stayed in sync.

    Offered load above capacity fills the gNB DL queue; iperf's TCP control
    messages then wait behind it (and are dropped with it), so the client can
    outlive its UDP test by minutes. The radio link is not at fault."""


def utc():
    return datetime.now(timezone.utc).isoformat()


def profile(text):
    try:
        o, l, k = map(int, text.split(","))
        if o in range(4) and l in (1, 2, 4) and k in (2, 4):
            return o, l, k
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("Profile must be OFFSET,L,K: offset 0..3, L=1/2/4, K=2/4")


def capture(command):
    result = subprocess.run(command, text=True, capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError(f"Command failed: {command}\n{result.stderr.strip()}")
    return result.stdout.strip()


def ue_network(interface, server):
    """Tunnel creation and policy-route installation are separate asynchronous steps."""
    try:
        interfaces = json.loads(capture(["ip", "-j", "-4", "addr", "show", "dev", interface]))
        addresses = [a["local"] for entry in interfaces for a in entry.get("addr_info", []) if a["family"] == "inet"]
        if len(addresses) != 1:
            raise LinkLost(f"Waiting for PDU-session IPv4 on {interface}")
        address = addresses[0]
        ipaddress.IPv4Address(address)
        route = json.loads(capture(["ip", "-j", "route", "get", server, "from", address]))[0]
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        if isinstance(exc, LinkLost):
            raise
        raise LinkLost(f"Waiting for UE tunnel/routing: {exc}") from exc
    if route.get("dev") != interface or route.get("type") == "local":
        raise LinkLost(f"Waiting for UE policy routing: {address} -> {server} selects "
                       f"{route.get('dev')}, expected {interface}; no traffic sent")
    return address, route


def telnet(host, port, command, expect, timeout=10):
    """Send one OAI telnet command and require an acknowledgment in its reply."""
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall((command + "\n").encode())
        reply = b""
        while not reply.endswith(b"> ") and len(reply) < 65536:
            data = sock.recv(4096)
            if not data:
                break
            reply += data
    text = reply.decode(errors="replace")
    if expect not in text:
        raise RuntimeError(f"gNB telnet command '{command}' failed: {text.strip()}")
    return text


def mcs_limits(text):
    try:
        low, high = map(int, text.split(","))
        if 0 <= low <= high <= 28:
            return low, high
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("MCS range must be MIN,MAX with 0 <= MIN <= MAX <= 28")


def stop(process):
    if process is not None and process.poll() is None:
        process.send_signal(signal.SIGINT)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
    if process is not None:
        output = getattr(process, "experiment_output", None)
        if output:
            output.close()



def mean(rows, key):
    values = [float(r[key]) for r in rows if r.get(key, "") != ""]
    return sum(values) / len(values) if values else None


def load_iperf(path):
    # iperf 3.16 can prepend an interruption diagnostic before its JSON report.
    # Preserve the raw file and decode only the JSON object, if one was emitted.
    try:
        text = path.read_text()
        start = text.find('{')
        if start < 0:
            return {}
        report, _ = json.JSONDecoder().raw_decode(text[start:])
        return report if isinstance(report, dict) else {}
    except (OSError, ValueError):
        return {}


def summarize(rows, trial, report):
    """Use receiver-side IP measurements and ratio-of-sums HARQ window estimates."""
    selected = [r for r in rows if r.get("observed_utc") and
                trial["start_utc"] <= r["observed_utc"] <= trial.get("valid_end_utc", trial["end_utc"])
                and (not trial.get("ue_id") or r.get("ue_id") == str(trial["ue_id"]) or r.get("ue_id", "") == "")]
    result = dict(config=trial["label"], status=trial["status"],
                  duration_s=trial.get("elapsed_s"), overflow_events=sum(
                      "ERROR_CODE_OVERFLOW" in r.get("event", "") for r in selected))
    for direction in ("dl", "ul"):
        sample = [r for r in selected if r.get("kind") == "sample" and r.get("direction") == direction
                  and r.get("sync") == "in-sync" and r.get("phase") == "configured"
                  and tuple(r.get(k) for k in ("profile_offset", "profile_L", "profile_K")) == tuple(map(str, trial["profile"]))
                  and r.get("interval_status") in ("active", "no_new_tx")]
        total = lambda field: sum(int(r[field]) for r in sample if r.get(field, "") != "")
        new = total("delta_new_tx")
        result.update({f"{direction}_samples": len(sample), f"{direction}_new_tx": new,
                       f"{direction}_retx_per_new_tx": total("delta_retx") / new if new else None,
                       f"{direction}_final_errors_per_new_tx": total("delta_errors") / new if new else None,
                       f"{direction}_dtx": total("delta_dtx")})
        for key in ("bler_filtered", "mac_goodput_mbps", "mcs", "feedback_snr_db", "rsrp_dbm", "prb_per_new_tx", "prb_per_retx"):
            result[f"{direction}_{key}"] = mean(sample, key)
        result[f"{direction}_mcs_tables"] = "/".join(sorted({r["mcs_table"] for r in sample if r.get("mcs_table")}))
    rx = receiver_summary(trial, report)
    result["ip_receiver_mbps"] = rx.get("bits_per_second", 0) / 1e6 if rx else None
    result["ip_loss_pct"] = rx.get("lost_percent")
    result["ip_jitter_ms"] = rx.get("jitter_ms")
    result["warnings"] = []
    if not result["dl_samples"]:
        result["warnings"].append("No usable DL metrics")
    if result["dl_mcs"] is None or result["dl_mcs"] < 2:
        result["warnings"].append("Low/unknown logged MCS: actual PT-RS use is not established")
    if result["overflow_events"]:
        result["warnings"].append("USRP sample loss occurred")
    if not result["dl_new_tx"]:
        result["warnings"].append("No new DL transport blocks in usable intervals")
    return result


def receiver_intervals(trial, report):
    start = report.get("start", {}).get("timestamp", {}).get("timesecs")
    # iperf interval timestamps are relative to test start, after the control handshake.
    launch = datetime.fromisoformat(trial["start_utc"]).timestamp()
    test_start = trial.get("traffic_start_epoch", max(launch, start or launch))
    valid_end = datetime.fromisoformat(trial.get("valid_end_utc", trial["end_utc"])).timestamp()
    for interval in report.get("intervals", []):
        value = interval.get("sum", {})
        if (value.get("sender") is False and not value.get("omitted", False)
                and value.get("seconds", 0) > 0
                and (trial["status"] == "complete" or test_start+value["end"] <= valid_end)):
            yield test_start, value


def receiver_summary(trial, report):
    if trial["status"] == "complete":
        return report.get("end", {}).get("sum_received", {})
    intervals = [v for _, v in receiver_intervals(trial, report)]
    seconds = sum(v["seconds"] for v in intervals)
    packets = sum(v.get("packets", 0) for v in intervals)
    if not seconds:
        return {}
    return dict(seconds=seconds, bits_per_second=sum(v.get("bytes", 0)*8 for v in intervals)/seconds,
                lost_percent=100*sum(v.get("lost_packets", 0) for v in intervals)/packets if packets else 0,
                jitter_ms=sum(v.get("jitter_ms", 0)*v["seconds"] for v in intervals)/seconds)


def measurement_series(trials, reports, rows):
    """Concatenate only credited receiver intervals; preserve UTC mapping in CSV."""
    throughput, goodput, bler, markers = [], [], [], []
    active = 0.0
    previous_profile = None
    for trial, report in zip(trials, reports):
        budget = trial.get("credited_s", 0)
        if budget <= 0 or trial.get("calibration"):
            continue
        identity = tuple(trial["profile"])
        # Reapplying an unchanged profile after recovery is not a density change.
        if identity != previous_profile:
            markers.append(dict(active_s=active, config=trial["label"], profile=list(identity)))
            previous_profile = identity
        for start, value in receiver_intervals(trial, report):
            duration = min(budget, value["seconds"])
            if duration <= 0:
                break
            wall_start = start + value["start"]
            wall_end = wall_start + duration
            throughput.append(dict(config=trial["label"], attempt=trial.get("attempt", 1),
                                   active_start_s=active, active_s=active+duration,
                                   wall_start_epoch=wall_start, wall_end_epoch=wall_end,
                                   receiver_mbps=value["bits_per_second"]/1e6,
                                   loss_pct=value.get("lost_percent"), jitter_ms=value.get("jitter_ms")))
            for row in rows:
                if (row.get("kind") != "sample" or row.get("direction") != "dl"
                        or row.get("ue_id") != str(trial["ue_id"])
                        or row.get("sync") != "in-sync" or row.get("phase") != "configured"
                        or row.get("interval_status") not in ("active", "no_new_tx")
                        or tuple(row.get(k) for k in ("profile_offset", "profile_L", "profile_K")) != tuple(map(str, identity))
                        or not row.get("observed_utc") or row.get("mac_goodput_mbps", "") == ""):
                    continue
                wall = datetime.fromisoformat(row["observed_utc"]).timestamp()
                if wall_start <= wall < wall_end:
                    goodput.append(dict(config=trial["label"], active_s=active+wall-wall_start,
                                        observed_utc=row["observed_utc"], mac_goodput_mbps=float(row["mac_goodput_mbps"])))
                    if row.get("retx_per_new_tx", "") != "":
                        # First-transmission failures in this ~1 s monitor window.
                        bler.append(dict(config=trial["label"], active_s=active+wall-wall_start,
                                         observed_utc=row["observed_utc"], mcs=row.get("mcs", ""),
                                         bler_pct=100*float(row["retx_per_new_tx"])))
            active += duration
            budget -= duration
    return throughput, goodput, bler, markers, active


def profile_text(label):
    """'O0 L1 K2' -> 'L=1 K=2 (offset 0)' for plot legends."""
    try:
        o, l, k = (part[1:] for part in label.split())
        return f"L={l} K={k} (offset {o})"
    except ValueError:
        return label


def make_plots(directory, summary, trials, reports, rows, events, started_utc, dl_mcs=None):
    os.environ.setdefault("MPLCONFIGDIR", str(directory / "matplotlib-cache"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.lines import Line2D
    throughput, goodput, bler, markers, active = measurement_series(trials, reports, rows)
    # One colour per PT-RS configuration; the data trace stays neutral.
    palette = ("#d62728", "#1f77b4", "#2ca02c", "#9467bd", "#ff7f0e", "#8c564b")
    colours = {}
    for marker in markers:
        colours.setdefault(marker["config"], palette[len(colours) % len(palette)])
    mcs_text = f"DL MCS forced to {dl_mcs}" if dl_mcs is not None else "DL MCS adaptive"
    for name, points, field, ylabel, title in (
        ("throughput", goodput, "mac_goodput_mbps", "Mbit/s", "Downlink throughput (gNB MAC, new transport blocks)"),
        ("goodput", throughput, "receiver_mbps", "Mbit/s", "Downlink goodput (UDP payload received by the UE)"),
        ("bler", bler, "bler_pct", "BLER (%)", "Downlink BLER (first-transmission failures per new TB)"),
    ):
        fig, ax = plt.subplots(figsize=(13, 4.6), constrained_layout=True)
        if points:
            # A single trace joins adjacent measurements in compressed time.
            ax.plot([r["active_s"]/60 for r in points], [r[field] for r in points],
                    color="#333333", linewidth=.9)
        else:
            ax.text(.5, .5, "No valid measurements", transform=ax.transAxes, ha="center")
        for i, marker in enumerate(markers):
            colour = colours[marker["config"]]
            begin = marker["active_s"]/60
            finish = markers[i+1]["active_s"]/60 if i+1 < len(markers) else active/60
            ax.axvspan(begin, finish, color=colour, alpha=.07, linewidth=0)
            ax.axvline(begin, color=colour, linewidth=2.2, zorder=3, clip_on=False)  # visible over the y axis at 0
        handles = [Line2D([], [], color=c, linewidth=2.5, label=profile_text(config)) for config, c in colours.items()]
        ax.set_title(f"{title} — {mcs_text}", pad=34 if handles else 6)
        if handles:
            ax.legend(handles=handles, loc="lower center", bbox_to_anchor=(.5, 1.0), ncol=len(handles),
                      frameon=False, fontsize=9, handlelength=1.6, columnspacing=1.8)
        ax.set(xlabel="Accumulated measurement time (minutes; recovery/setup excluded)",
               ylabel=ylabel, xlim=(0, max(active/60, .01)))
        ax.set_ylim(bottom=0)
        ax.grid(axis="y", alpha=.2)
        for ext in ("png", "svg"):
            fig.savefig(directory/f"{name}.{ext}", dpi=150)
        plt.close(fig)
        if points:
            with (directory/f"{name}.csv").open("w", newline="") as f:
                writer = csv.DictWriter(f, points[0].keys())
                writer.writeheader()
                writer.writerows(points)
    (directory/"plot-markers.json").write_text(json.dumps(markers, indent=2)+"\n")


def calibration_result(trials, reports, offered_bps, max_loss):
    """Weighted receiver results from successful/recovered calibration intervals."""
    values = [receiver_summary(t, r) for t, r in zip(trials, reports)]
    seconds = sum(v.get("seconds", 0) for v in values)
    if seconds <= 0:
        raise RuntimeError("Capacity calibration has no receiver measurements")
    received = sum(v.get("bits_per_second", 0)*v.get("seconds", 0) for v in values)/seconds
    loss = sum(v.get("lost_percent", 100)*v.get("seconds", 0) for v in values)/seconds
    return dict(offered_bps=offered_bps, receiver_bps=received, loss_pct=loss,
                sustainable=loss <= max_loss and received >= offered_bps*.95)


def write_results(directory, manifest):
    (directory / "experiment.json").write_text(json.dumps(manifest, indent=2) + "\n")
    if not manifest["trials"]:
        return
    with (directory / "metrics.csv").open() as f:
        rows = list(csv.DictReader(f))
    trials = [t for t in manifest["trials"] if not t.get("calibration")]
    reports, summaries = [], []
    for trial in trials:
        report = load_iperf(directory / trial["iperf_file"])
        reports.append(report)
        summaries.append(summarize(rows, trial, report))
    combined = []
    for index, settings in enumerate(manifest["profiles"], 1):
        members = [(s, t) for s, t in zip(summaries, trials) if t.get("profile_index", 0) == index]
        if not members:
            continue
        total_time = sum(t.get("credited_s", 0) for _, t in members)
        item = dict(config=members[0][0]["config"], status="complete" if total_time >= manifest["duration_s"]-.05 else "partial",
                    duration_s=total_time, attempts=len(members),
                    ue_ids="/".join(str(u) for u in sorted({t['ue_id'] for _, t in members})))
        # A 1 s remainder attempt may hold no monitor sample; its warnings say nothing about the profile.
        measured = ([(s, t) for s, t in members if t.get("credited_s", 0) > 0 and s["dl_samples"]]
                    or [(s, t) for s, t in members if t.get("credited_s", 0) > 0] or members)
        item["warnings"] = sorted({w for s, _ in measured for w in s["warnings"]})
        item["overflow_events"] = sum(s["overflow_events"] for s, _ in members)
        for direction in ("dl", "ul"):
            n = sum(s[f"{direction}_samples"] for s, _ in members)
            new = sum(s[f"{direction}_new_tx"] for s, _ in members)
            item.update({f"{direction}_samples": n, f"{direction}_new_tx": new,
                         f"{direction}_dtx": sum(s[f"{direction}_dtx"] for s, _ in members)})
            for suffix in ("retx_per_new_tx", "final_errors_per_new_tx"):
                key = f"{direction}_{suffix}"
                item[key] = sum((s[key] or 0)*s[f"{direction}_new_tx"] for s, _ in members)/new if new else None
            for suffix in ("bler_filtered", "mac_goodput_mbps", "mcs", "feedback_snr_db", "rsrp_dbm", "prb_per_new_tx", "prb_per_retx"):
                key = f"{direction}_{suffix}"
                valid = [(s[key], s[f"{direction}_samples"]) for s, _ in members if s[key] is not None]
                weight = sum(w for _, w in valid)
                item[key] = sum(v*w for v, w in valid)/weight if weight else None
        for key in ("ip_receiver_mbps", "ip_loss_pct", "ip_jitter_ms"):
            valid = [(s[key], t.get("credited_s", 0)) for s, t in members if s[key] is not None]
            weight = sum(w for _, w in valid)
            item[key] = sum(v*w for v, w in valid)/weight if weight else None
        forced = manifest.get("forced_dl_mcs")
        if forced is not None and item["dl_mcs"] is not None and abs(item["dl_mcs"]-forced) > .5:
            item["warnings"].append(f"Logged DL MCS {item['dl_mcs']:.1f} differs from forced MCS {forced}")
        combined.append(item)
    for basename, data in (("attempt-summary", summaries), ("summary", combined)):
        (directory / f"{basename}.json").write_text(json.dumps(data, indent=2)+"\n")
        if data:
            with (directory / f"{basename}.csv").open("w", newline="") as f:
                writer = csv.DictWriter(f, data[0].keys())
                writer.writeheader()
                writer.writerows(data)
    with (directory / "timeline.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, ("type", "utc", "end_utc", "ue_id", "new_ue_id", "label", "reason"), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(manifest.get("events", []))
    make_plots(directory, summaries, trials, reports, rows, manifest.get("events", []), manifest["started_utc"],
               manifest.get("forced_dl_mcs"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offered-mbps", type=float, help="Skip calibration and use this fixed UDP load")
    parser.add_argument("--capacity-seconds", type=int, default=20, help="Seconds per calibration probe")
    parser.add_argument("--capacity-rates", default="2,4,6,8,10,12,16,20,30,40,60", help="Increasing UDP probe rates in Mbit/s")
    parser.add_argument("--capacity-loss-pct", type=float, default=1.0)
    parser.add_argument("--capacity-margin", type=float, default=1.05, help="Measurement load / sustainable capacity")
    parser.add_argument("--ue-id", required=True, type=int)
    parser.add_argument("--gnb-log", type=Path, default=Path("/tmp/gnb-phone-ue-watch.log"))
    parser.add_argument("--output", required=True, type=Path, help="New experiment directory")
    parser.add_argument("--profile", action="append", type=profile, help="Repeat 1–4 times: OFFSET,L,K")
    parser.add_argument("--duration", type=int, default=300, help="Traffic seconds per profile (default 300)")
    parser.add_argument("--ue-interface", default="oaitun_ue1")
    parser.add_argument("--ue-ip", help="Default: detect IPv4 of UE interface")
    parser.add_argument("--server-container", default="oai-ext-dn")
    parser.add_argument("--server-ip", help="Default: detect container IPv4")
    parser.add_argument("--external-server", action="store_true", help="Use an already running server; requires --server-ip")
    parser.add_argument("--iperf-port", type=int, default=5202, help="Dedicated port, default 5202")
    parser.add_argument("--host", default="127.0.0.1", help="gNB telnet host")
    parser.add_argument("--port", type=int, default=9081, help="gNB telnet port")
    parser.add_argument("--dl-mcs", type=int, choices=range(29), metavar="0..28",
                        help="Force this DL MCS (telnet 'ci set_dl_mcs') once the UE is attached and before traffic; "
                             "requires the gNB telnet module 'ci'")
    parser.add_argument("--attach-dl-mcs", type=mcs_limits, default=(0, 9), metavar="MIN,MAX",
                        help="Adaptive DL MCS range restored before every UE (re)attachment when --dl-mcs is used "
                             "(default 0,9)")
    parser.add_argument("--stale-seconds", type=float, default=15)
    parser.add_argument("--no-restart-ue", action="store_true", help="Wait for UE self-reconnection instead of restarting it")
    parser.add_argument("--ue-pid", type=int, help="Existing nr-uesoftmodem PID to manage; default: identify the single running UE")
    parser.add_argument("--ue-command-json", type=Path, help="JSON argv array to launch/relaunch UE; default: adopt running UE command")
    parser.add_argument("--modem-log-dir", type=Path,
                        help="Existing directory, preferably tmpfs, for managed UE logs and working files; "
                             "the output directory receives symbolic links")
    parser.add_argument("--reconnect-timeout", type=float, default=180, help="Maximum wait per reconnection in seconds")
    parser.add_argument("--max-recoveries", type=int, default=20, help="Maximum recoveries; 0 means unlimited until interrupted")
    parser.add_argument("--restart-delay", type=float, default=3, help="Seconds between stopping and starting a managed UE")
    parser.add_argument("--dry-run", action="store_true", help="Print plan without starting processes or changing radio settings")
    args = parser.parse_args()
    profiles = args.profile or DEFAULT_PROFILES
    try:
        rates = [float(v) for v in args.capacity_rates.split(",")]
    except ValueError:
        parser.error("Invalid capacity rates")
    if (not rates or any(not math.isfinite(v) or v <= 0 for v in rates)
            or rates != sorted(set(rates)) or args.capacity_seconds < 1
            or not 0 <= args.capacity_loss_pct < 100 or not 1 < args.capacity_margin <= 1.5
            or (args.offered_mbps is not None and (not math.isfinite(args.offered_mbps) or args.offered_mbps <= 0))):
        parser.error("Invalid capacity calibration parameters")
    if not 1 <= len(profiles) <= 4 or len(set(profiles)) != len(profiles):
        parser.error("Choose 1 to 4 distinct profiles")
    if (not 1 <= args.ue_id < 0xfffffe or args.duration <= 0 or args.stale_seconds <= 0
            or args.reconnect_timeout <= 0 or args.max_recoveries < 0 or args.restart_delay < 0):
        parser.error("Invalid UE ID, duration or stale timeout")
    if not all(1 <= p <= 65535 for p in (args.port, args.iperf_port)):
        parser.error("Ports must be 1..65535")
    if args.external_server and not args.server_ip:
        parser.error("--external-server requires --server-ip")
    for index, (o, l, k) in enumerate(profiles, 1):
        print(f"{index}: O={o} L={l} K={k}, {args.duration}s, UDP load: {str(args.offered_mbps)+' Mbit/s' if args.offered_mbps else 'automatic capacity calibration'}", flush=True)
    print(f"Measurement time: {len(profiles)*args.duration/60:g} minutes, plus setup/reconfiguration gaps.", flush=True)
    if args.dl_mcs is not None:
        print(f"DL MCS: adaptive {args.attach_dl_mcs[0]}..{args.attach_dl_mcs[1]} during attachment, "
              f"then forced to {args.dl_mcs} for calibration and all profiles.", flush=True)
    if args.dry_run:
        return 0
    # Validate dependencies and routing before changing the UE configuration.
    args.gnb_log.open().close()
    if args.modem_log_dir and not args.modem_log_dir.is_dir():
        raise RuntimeError(f"--modem-log-dir {args.modem_log_dir} is not a directory")
    if not args.server_ip:
        addresses = capture(["docker", "inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}", args.server_container]).split()
        if len(addresses) != 1:
            raise RuntimeError("Expected one container address; use --server-ip")
        args.server_ip = addresses[0]
    ipaddress.IPv4Address(args.server_ip)
    capture(["iperf3", "--version"])
    if not args.external_server:
        capture(["docker", "exec", args.server_container, "iperf3", "--version"])
    args.output.mkdir(parents=True, exist_ok=False)
    directory = args.output.resolve()
    os.environ.setdefault("MPLCONFIGDIR", str(directory / "matplotlib-cache"))
    try:
        import matplotlib  # fail before launching traffic if plotting is unavailable
    except ImportError as exc:
        raise RuntimeError("Matplotlib is required: python3 -m pip install matplotlib") from exc
    del matplotlib
    manifest = dict(started_utc=utc(), status="running", offered_bps=round(args.offered_mbps*1e6) if args.offered_mbps else None,
                    calibration=[], capacity_margin=args.capacity_margin,
                    ue_id=args.ue_id, ue_ip=args.ue_ip, server_ip=args.server_ip,
                    profiles=profiles, duration_s=args.duration, trials=[], commands=[], events=[], recoveries=0,
                    forced_dl_mcs=args.dl_mcs, attach_dl_mcs=list(args.attach_dl_mcs))
    processes, handles = [], []
    live = None
    pidfile = f"/tmp/ptrs-iperf-{uuid.uuid4().hex}.pid"

    def launch(command, outfile):
        manifest["commands"].append(command)
        handle = (directory / outfile).open("a" if outfile.endswith("-update.log") or outfile == "server.log" else "w")
        handles.append(handle)
        process = subprocess.Popen(command, stdout=handle, stderr=subprocess.STDOUT)
        process.experiment_output = handle
        processes.append(process)
        return process

    def healthy():
        if monitor.poll() is not None:
            raise RuntimeError("Metrics monitor exited; see monitor.log")
        if server is not None and server.poll() is not None:
            raise RuntimeError("iperf server exited; see server.log (port may already be occupied)")

    server = monitor = manager = None
    mcs_forced = False

    def set_dl_mcs(low, high, reason):
        """Cell-wide limits: a range keeps attachment robust, equal limits force one MCS."""
        nonlocal mcs_forced
        command = f"ci set_dl_mcs {low} {high}"
        manifest["commands"].append(command)
        telnet(args.host, args.port, command, f"DL MCS limits set to {low}..{high}")
        manifest["events"].append(dict(type="dl_mcs", utc=utc(), label=f"{low}..{high}", reason=reason))
        mcs_forced = low == high == args.dl_mcs
        print(f"DL MCS limits {low}..{high}: {reason}", flush=True)

    def stop_server():
        nonlocal server
        if server is None:
            return
        cleanup = ['docker', 'exec', args.server_container, 'sh', '-c',
                   'if [ -f "$1" ]; then read -r pid < "$1"; '
                   'case "$pid" in ""|*[!0-9]*) exit 1;; esac; '
                   'if tr "\\000" " " < /proc/"$pid"/cmdline 2>/dev/null | grep -Fq -- "$1"; then kill -INT "$pid"; fi; '
                   'rm -f "$1"; fi', 'sh', pidfile]
        try:
            capture(cleanup)
        finally:
            stop(server)
            server = None

    def start_server():
        nonlocal server
        if not args.external_server:
            stop_server()
            server = launch(["docker", "exec", args.server_container, "iperf3", "-s", "-p", str(args.iperf_port), "-I", pidfile], "server.log")
            # Allow the old socket to close and the new listener to bind before traffic starts.
            time.sleep(.5)
            if server.poll() is not None:
                raise RuntimeError("iperf server could not start; see server.log")

    def save():
        (directory / "experiment.json").write_text(json.dumps(manifest, indent=2)+"\n")

    def network(refresh=False):
        previous_ip = args.ue_ip
        args.ue_ip, route = ue_network(args.ue_interface, args.server_ip)
        if previous_ip and previous_ip != args.ue_ip:
            print(f"UE tunnel address refreshed: {previous_ip} -> {args.ue_ip}", flush=True)
        manifest.update(ue_ip=args.ue_ip, route=route)

    def recover(reason):
        manifest["stage"] = "recovering UE connection"
        manifest["recoveries"] += 1
        if args.max_recoveries and manifest["recoveries"] > args.max_recoveries:
            raise RuntimeError("Recovery limit reached; partial results preserved")
        event = dict(type="outage", utc=utc(), reason=reason, old_ue_id=live.ue_id)
        manifest["events"].append(event)
        save()
        print(f"Connection lost: {reason}. Pausing measurement and recovering UE.", flush=True)
        if args.dl_mcs is not None:
            # The replacement UE context must attach at a robust MCS.
            set_dl_mcs(*args.attach_dl_mcs, "UE reattachment")
        since = time.monotonic()
        start_server()  # an interrupted reverse UDP test can leave its server busy
        if manager:
            manager.terminate()
            time.sleep(args.restart_delay)
            event["ue_pid"] = manager.restart()
            manifest["events"].append(dict(type="ue_restarted", utc=utc(), pid=manager.pid))
            since = time.monotonic()
        return since, event

    try:
        if not args.no_restart_ue:
            manager = UEProcess(directory, args.ue_command_json, args.ue_pid,
                                args.modem_log_dir.resolve() if args.modem_log_dir else None)
            if not manager.alive():
                manager.restart()
        start_server()
        monitor = launch([sys.executable, str(HERE / "monitor_ptrs_metrics.py"), "--gnb-log", str(args.gnb_log.resolve()),
                          "--ue-id", str(args.ue_id), "--output", str(directory / "metrics.csv"),
                          "--follow", "--from-end", "--all-ues", "--ready-file", str(directory / "monitor.ready")], "monitor.log")
        deadline = time.monotonic()+30
        while not (directory / "monitor.ready").exists():
            healthy()
            if time.monotonic() > deadline:
                raise RuntimeError("Metrics monitor did not become ready")
            time.sleep(.2)
        live = LiveMetrics(directory / "metrics.csv", args.stale_seconds, args.ue_id)
        if args.dl_mcs is not None:
            set_dl_mcs(*args.attach_dl_mcs, "UE attachment and RRC signalling")
        manifest["stage"] = "waiting for UE connection"
        save()
        since = time.monotonic()
        outage = None
        attempt = 0
        # Calibrate using sparse PT-RS at the same offset, then validate and bisect
        # the first failing rate. Calibration time is excluded from profile plots.
        jobs = [] if args.offered_mbps else [dict(calibration=True, rate=r*1e6, profile=(profiles[0][0], 4, 4)) for r in rates]
        jobs += [dict(calibration=False, index=i, profile=p) for i, p in enumerate(profiles, 1)]
        low = high = None
        refinements = 0
        calibration_done = args.offered_mbps is not None
        job_number = 0
        while job_number < len(jobs):
            job = jobs[job_number]
            job_number += 1
            is_calibration = job["calibration"]
            if is_calibration and calibration_done:
                continue
            if not is_calibration and not calibration_done:
                raise RuntimeError("Calibration did not bracket capacity; extend --capacity-rates")
            index = 0 if is_calibration else job["index"]
            settings = job["profile"]
            offered_bps = int(job["rate"] if is_calibration else manifest["offered_bps"])
            o, l, k = settings
            target_duration = args.capacity_seconds if is_calibration else args.duration
            remaining = float(target_duration)
            first_trial = len(manifest["trials"])
            busy_since = None
            while remaining > .05:
                attempt += 1
                trial = None
                client = update = None
                try:
                    # A retry stays on this profile; new IDs come only from fresh gNB contexts.
                    deadline = time.monotonic()+args.reconnect_timeout
                    while True:
                        healthy()
                        if manager and not manager.alive():
                            raise LinkLost(manager.exit_description())
                        identified, rnti = manager.radio_identity() if manager else (False, None)
                        candidate = None if identified and rnti is None else live.candidate(since, rnti)
                        if candidate is not None:
                            if (outage is None and not manifest["trials"] and candidate != args.ue_id
                                    and not args.ue_command_json and not rnti):
                                # Initially use the requested ID; recovery can select a replacement.
                                candidate = None
                            if candidate is not None:
                                try:
                                    network(refresh=outage is not None)
                                    break
                                except (LinkLost, subprocess.SubprocessError, OSError) as exc:
                                    last_wait_error = str(exc)
                                except RuntimeError as exc:
                                    last_wait_error = str(exc)
                        if time.monotonic() > deadline:
                            raise LinkLost("Reconnection/PDU session not ready before timeout")
                        time.sleep(.3)
                    live.bind(candidate)
                    stage_label = "Capacity calibration" if is_calibration else f"Profile {index}"
                    manifest["stage"] = f"{stage_label}: configuring PT-RS"
                    save()
                    print(f"{stage_label}: applying O={o} L={l} K={k} to UE {candidate}; {remaining:.1f}s remaining", flush=True)
                    update_file = f"profile-{index}-attempt-{attempt}-update.log"
                    command = [sys.executable, str(HERE / "set_ptrs_offset.py"), "--ue-id", str(candidate),
                               "--offset", str(o), "--time-spacing", str(l), "--freq-spacing", str(k),
                               "--host", args.host, "--port", str(args.port), "--gnb-log", str(args.gnb_log.resolve())]
                    live.poll()
                    completions = live.configured_count
                    # A newly in-sync UE may still be completing security/bearer setup.
                    while True:
                        update = launch(command, update_file)
                        limit = time.monotonic()+30
                        while update.poll() is None:
                            healthy()
                            live.check()
                            if time.monotonic() > limit:
                                raise LinkLost("PT-RS command timed out")
                            time.sleep(.2)
                        stop(update)
                        if update.returncode == 0:
                            break
                        detail = (directory/update_file).read_text()
                        if "Usage:" in detail or "Time/frequency spacings" in detail or "monolithic" in detail:
                            raise RuntimeError(f"Unsupported PT-RS command; see {update_file}")
                        live.check()
                        if time.monotonic() > deadline:
                            raise LinkLost(f"PT-RS update not accepted; see {update_file}")
                        time.sleep(1)
                    limit = time.monotonic()+args.stale_seconds
                    # Require a completion newer than this request: when the same profile is
                    # reapplied, the previous 'configured' state would otherwise match at once
                    # and the following 'transition' row would look like a lost profile.
                    while live.profile != tuple(map(str, settings)) or live.configured_count <= completions:
                        healthy()
                        live.check()
                        if time.monotonic() > limit:
                            raise LinkLost("Monitor did not observe PT-RS completion")
                        time.sleep(.2)
                    applied = dict(type="profile_applied", utc=utc(), profile=settings,
                                   label=f"O{o} L{l} K{k}", ue_id=candidate, attempt=attempt)
                    manifest["events"].append(applied)
                    if outage:
                        outage.update(end_utc=applied["utc"], new_ue_id=candidate)
                        outage = None
                    if args.dl_mcs is not None and not mcs_forced:
                        # PT-RS reconfiguration itself runs at MCS 0 regardless of these limits.
                        set_dl_mcs(args.dl_mcs, args.dl_mcs, "measurement")
                    trial = dict(profile=settings, profile_index=index, label=applied["label"], attempt=attempt, calibration=is_calibration, offered_bps=offered_bps,
                                 ue_id=candidate, rnti=live.current.get("rnti"), ue_ip=args.ue_ip,
                                 start_utc=utc(), status="running", iperf_file=f"profile-{index}-attempt-{attempt}-iperf.json")
                    trial["valid_end_utc"] = trial["start_utc"]
                    manifest["trials"].append(trial)
                    start = time.monotonic()
                    # Revalidate after RRC signaling too; the UE may have recreated its tunnel.
                    network()
                    if args.ue_ip != trial["ue_ip"]:
                        raise LinkLost("UE address changed during PT-RS setup")
                    command = ["iperf3", "-c", args.server_ip, "-B", args.ue_ip,
                               "--bind-dev", args.ue_interface, "-p", str(args.iperf_port),
                               "-R", "-u", "-b", str(offered_bps), "-l", "1200", "-t", str(max(1, math.ceil(remaining))),
                               "-i", "1", "-J", "--get-server-output", "--connect-timeout", "5000"]
                    client = launch(command, trial["iperf_file"])
                    manifest["stage"] = f"{stage_label}: receiving UDP at offered {offered_bps/1e6:g} Mbps"
                    save()
                    next_status = start+30
                    while client.poll() is None:
                        healthy()
                        if manager and not manager.alive():
                            raise LinkLost(manager.exit_description())
                        live.check(settings)
                        trial["valid_end_utc"] = max(trial["start_utc"], live.current.get("last_good_utc") or trial["start_utc"])
                        now = time.monotonic()
                        if now-start > remaining+30:
                            raise TrafficStuck("iperf client exceeded its time limit")
                        if now >= next_status:
                            print(f"Profile {index}/{len(profiles)}: {target_duration-remaining+now-start:.0f}/{target_duration}s", flush=True)
                            next_status = now+30
                        time.sleep(.2)
                    if client.returncode:
                        detail = load_iperf(directory/trial["iperf_file"]).get("error", "")
                        # After an overload the DL queue can delay the control connection
                        # for a few seconds; the UE is still checked by live.check().
                        if "server is busy" in detail.lower() or "unable to connect" in detail.lower():
                            raise TrafficBusy(detail)
                        raise LinkLost(f"iperf failed; see {trial['iperf_file']}")
                    stop(client)
                    healthy()
                    live.check(settings)
                    report = load_iperf(directory/trial["iperf_file"])
                    seconds = report.get("end", {}).get("sum_received", {}).get("seconds", 0)
                    if report.get("error") or seconds < min(remaining, 1)*.9:
                        raise LinkLost("iperf receiver report missing or prematurely ended")
                    trial.update(status="complete", credited_s=min(remaining, seconds))
                    trial["valid_end_utc"] = utc()
                    busy_since = None
                except TrafficBusy as exc:
                    stop(client)
                    trial.update(status="partial", credited_s=0, error=str(exc))
                    manifest["events"].append(dict(type="traffic_retry", utc=utc(), reason=str(exc), ue_id=live.ue_id))
                    print("iperf server busy; retrying traffic without restarting the UE.", flush=True)
                    busy_since = busy_since or time.monotonic()
                    if time.monotonic()-busy_since > args.reconnect_timeout:
                        raise RuntimeError("iperf server stayed busy beyond the traffic retry timeout")
                    start_server()
                    time.sleep(1)
                except TrafficStuck as exc:
                    # SIGINT makes iperf write the receiver intervals it has.
                    stop(client)
                    report = load_iperf(directory/trial["iperf_file"])
                    trial.update(status="partial", error=str(exc), end_utc=utc(), elapsed_s=time.monotonic()-start)
                    trial["credited_s"] = min(remaining, receiver_summary(trial, report).get("seconds", 0))
                    if trial["credited_s"] <= 0:
                        since, outage = recover(str(exc))
                    else:
                        # Keep the UE; only the iperf server is reset. Any remainder is
                        # measured by a short follow-up attempt on the same profile.
                        manifest["events"].append(dict(type="traffic_retry", utc=utc(), reason=str(exc), ue_id=live.ue_id))
                        print(f"iperf did not finish ({trial['credited_s']:.0f}s of receiver data kept); "
                              "resetting the iperf server without restarting the UE.", flush=True)
                        start_server()
                except LinkLost as exc:
                    stop(update)
                    stop(client)
                    if trial:
                        trial.update(status="partial", error=str(exc), end_utc=utc(), elapsed_s=time.monotonic()-start)
                        report = load_iperf(directory/trial["iperf_file"])
                        trial["credited_s"] = min(remaining, receiver_summary(trial, report).get("seconds", 0))
                    since, outage = recover(str(exc))
                finally:
                    stop(update)
                    stop(client)
                    if trial:
                        trial.setdefault("end_utc", utc())
                        trial.setdefault("elapsed_s", time.monotonic()-start)
                        if trial["status"] == "running":
                            trial["status"] = "partial"
                        remaining = max(0, remaining-trial.get("credited_s", 0))
                        trial["remaining_s"] = remaining
                    save()
            if is_calibration:
                batch = manifest["trials"][first_trial:]
                result = calibration_result(batch, [load_iperf(directory/t["iperf_file"]) for t in batch],
                                            offered_bps, args.capacity_loss_pct)
                result["validation"] = job.get("validation", False)
                manifest["calibration"].append(result)
                print(f"Capacity probe {offered_bps/1e6:g} Mbps: received {result['receiver_bps']/1e6:.2f}, "
                      f"loss {result['loss_pct']:.2f}%, sustainable={result['sustainable']}", flush=True)
                if job.get("validation"):
                    if not result["sustainable"]:
                        raise RuntimeError("Capacity validation failed; link is not repeatable enough for comparison")
                    manifest["capacity_bps"] = low
                    manifest["offered_bps"] = round(low*args.capacity_margin)
                    calibration_done = True
                    print(f"Capacity {low/1e6:g} Mbps; experiment load {manifest['offered_bps']/1e6:g} Mbps", flush=True)
                else:
                    if result["sustainable"]:
                        low = offered_bps
                    else:
                        high = offered_bps
                        if low is None:
                            raise RuntimeError("Lowest calibration rate failed; fix connectivity or lower --capacity-rates")
                    if high is not None:
                        # Discard unneeded higher probes; use three bisection probes
                        # and a repeat at the highest passing rate.
                        jobs[job_number:] = [j for j in jobs[job_number:] if not j["calibration"]]
                        if refinements < 3:
                            refinements += 1
                            jobs.insert(job_number, dict(calibration=True, rate=(low+high)/2, profile=settings))
                        else:
                            jobs.insert(job_number, dict(calibration=True, rate=low, profile=settings, validation=True))
                save()
        manifest["status"] = "complete"
    except (Exception, KeyboardInterrupt) as exc:
        manifest.update(status="failed" if not isinstance(exc, KeyboardInterrupt) else "interrupted", error=str(exc) or "Ctrl+C")
        print(f"Experiment stopped: {manifest['error']}", file=sys.stderr, flush=True)
    finally:
        if live:
            live.close()
        if mcs_forced:
            try:
                set_dl_mcs(*args.attach_dl_mcs, "experiment finished")
            except (OSError, RuntimeError) as exc:
                manifest["cleanup_warning"] = f"DL MCS not restored: {exc}"
        try:
            stop_server()
        except Exception as exc:
            manifest["cleanup_warning"] = str(exc)
        for process in reversed(processes):
            stop(process)
        for handle in handles:
            handle.close()
        if manager:
            manager.close()
            manifest.update(active_ue_pid=manager.pid, ue_restarts=manager.restarts)
        manifest["ended_utc"] = utc()
        write_results(directory, manifest)
    print(f"Results: {directory} ({manifest['status']})", flush=True)
    return 0 if manifest["status"] == "complete" else 1


if __name__ == "__main__":
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
