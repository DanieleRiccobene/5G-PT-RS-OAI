#!/usr/bin/env python3
"""Request one connected phone's DL PT-RS offset and optional time/frequency spacings."""
import argparse
import re
import socket
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ue-id", type=int, required=True, help="Decimal RRC/CU UE ID, not hexadecimal RNTI")
    parser.add_argument("--offset", type=int, choices=range(4), required=True)
    parser.add_argument("--time-spacing", type=int, choices=(1, 2, 4), help="PT-RS L spacing in OFDM symbols")
    parser.add_argument("--freq-spacing", type=int, choices=(2, 4), help="PT-RS K spacing in resource blocks")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--gnb-log", type=Path, help="Wait for completion in this local gNB log")
    parser.add_argument("--timeout", type=float, default=10)
    args = parser.parse_args()
    if not 1 <= args.ue_id < 0xfffffe or args.timeout <= 0:
        parser.error("Invalid UE ID or timeout")
    if (args.time_spacing is None) != (args.freq_spacing is None):
        parser.error("Supply --time-spacing and --freq-spacing together, or omit both to retain existing densities")
    log = None
    try:
        if args.gnb_log:
            log = args.gnb_log.open()
            log.seek(0, 2)  # do not accept a completion from an earlier request
        with socket.create_connection((args.host, args.port), timeout=args.timeout) as sock:
            sock.settimeout(args.timeout)
            # OAI sends its first prompt only after receiving a command.
            command = f"rrc ptrs {args.ue_id} {args.offset}"
            if args.time_spacing is not None:
                command += f" {args.time_spacing} {args.freq_spacing}"
            sock.sendall((command + "\n").encode())
            reply = b""
            while not reply.endswith(b"> "):
                data = sock.recv(4096)
                if not data:
                    break
                reply += data
                if len(reply) > 65536:
                    raise RuntimeError("Unexpected telnet response")
        text = reply.decode(errors="replace")
        print(text.strip())
        if f"Queued PT-RS offset {args.offset} for RRC UE {args.ue_id}" not in text:
            raise RuntimeError("Request was not queued")
        if not log:
            print("Queued only; use --gnb-log to verify RRC completion.")
            return 0
        deadline = time.monotonic() + args.timeout
        # Match the transaction ID from this request's 'draining' line.
        xid = None
        density_applied = args.time_spacing is None
        pending = ""
        while time.monotonic() < deadline:
            pending += log.read()
            lines = pending.split("\n")
            pending = lines.pop()
            for line in lines:
                if f"PT-RS update rejected" in line and (
                    f"UE {args.ue_id}:" in line or f"UE {args.ue_id} not found" in line
                ):
                    raise RuntimeError(line.strip())
                if f"PT-RS update UE {args.ue_id}:" not in line:
                    continue
                print(line.strip())
                if "cancelled" in line or "timeout" in line or "releasing" in line:
                    raise RuntimeError("PT-RS update failed")
                match = re.search(rf"draining DL HARQ before offset {args.offset} \(xid (\d+)\)", line)
                if match:
                    xid = match[1]
                if xid is not None and (f"applied L={args.time_spacing} K={args.freq_spacing} "
                                        f"with offset {args.offset} (xid {xid})") in line:
                    density_applied = True
                if xid is not None and density_applied and f"completed offset {args.offset} (xid {xid})" in line:
                    return 0
            time.sleep(0.05)
        raise RuntimeError("Timed out waiting for RRC completion; inspect the gNB log")
    except ConnectionRefusedError:
        parser.exit(
            1,
            f"Connection refused at {args.host}:{args.port}; no command was sent.\n"
            "Check that the gNB was started with --telnetsrv --telnetsrv.shrmod rrc, "
            "and match --host/--port to its telnetsrv listenaddr/listenport.\n"
            "The X310 example config sets port 9081 unless overridden at startup.\n",
        )
    except (OSError, RuntimeError) as exc:
        parser.exit(1, f"{exc}\n")
    finally:
        if log:
            log.close()


if __name__ == "__main__":
    raise SystemExit(main())
