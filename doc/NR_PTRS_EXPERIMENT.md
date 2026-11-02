# Automated PT-RS downlink experiment

`tests/nr-ptrs/run_ptrs_experiment.py` orchestrates the existing PT-RS command
client, metrics exporter, and iperf3. Start the gNB, core and UE first and
complete registration/PDU-session establishment. This runner measures the
running setup; it does not start the radios or repair failed registration.

Run from the repository root:

```bash
sudo python3 tests/nr-ptrs/run_ptrs_experiment.py \
  --ue-id 2 \
  --gnb-log /tmp/gnb-phone-ue-watch.log \
  --output build/ptrs-experiments/run-01
```

Replace `2` with the initial decimal CU/RRC UE ID. Later IDs are discovered
automatically after reconnection. The output directory must not exist.
Run with privileges sufficient to stop/restart the root-owned software UE.
The default adopts the one running `nr-uesoftmodem` process, records its
command and working directory, and restarts it only when recovery is needed.
The gNB stays running. The default profiles, in order, are:

| Offset | Time spacing L (symbols) | Frequency spacing K (RBs) | Measurement duration |
| --- | --- | --- | --- |
| 0 | 1 | 2 | 300 seconds |
| 1 | 2 | 2 | 300 seconds |
| 2 | 2 | 4 | 300 seconds |
| 3 | 4 | 4 | 300 seconds |

This is **20 minutes of traffic measurements**, plus brief server setup,
RRC confirmation, and client startup gaps. Each profile gets its own
300-second measurement budget at a constant **offered** 10 Mbit/s, with
1200-byte datagrams. Received throughput can be lower. Traffic pauses
between profiles while reconfiguration completes; this avoids attributing
transition traffic to a measured profile. If a connection drops, the runner
keeps usable completed iperf receiver intervals, pauses the budget, restarts
the UE, detects its new RRC ID, refreshes its tunnel IP/route, reapplies the
same profile, and runs its remaining time. Recovery extends wall-clock time
beyond 20 minutes. Timing alignment is based on observed logs and iperf
intervals, so it is approximate; no unreported traffic time is invented.

To choose any one to four distinct configurations from the 24 possibilities,
repeat `--profile OFFSET,L,K`. For example, isolate offset changes while
holding density constant:

```bash
sudo python3 tests/nr-ptrs/run_ptrs_experiment.py \
  --ue-id 2 --output build/ptrs-experiments/offset-comparison \
  --profile 0,2,4 --profile 1,2,4 --profile 2,2,4 --profile 3,2,4
```

Allowed offsets are 0,1,2,3; L is 1,2,4; K is 2,4. More than four profiles,
duplicates, and invalid values are rejected. Default profiles vary multiple
parameters, so differences cannot be attributed to offset alone.

## Prerequisites and routing

- Python 3 and Matplotlib (`python3 -m pip install matplotlib` if missing).
- iperf3 on the host and in `oai-ext-dn`.
- Docker access for the current user.
- gNB telnet RRC module listening on 127.0.0.1:9081; override with `--host`/`--port`.
- A working UE PDU-session interface, default `oaitun_ue1`.

The script detects the UE IPv4 and the `oai-ext-dn` IPv4. It validates that
`ip route get SERVER from UE_IP` selects the UE tunnel. A host bridge or
loopback route pauses traffic until the tunnel policy route is ready.
OAI installs the tunnel address and its source-policy route in separate
steps, so a brief bridge fallback after reconnection is retryable. The route
and actual tunnel address are rechecked after PT-RS signaling, immediately
before traffic. iperf also uses `--bind-dev` to bind explicitly to the tunnel.
The runner does not add/delete host routes or disable the route guard.
For the same-PC deployment, preserve the UE's source-policy routing through
the tunnel and the external-DN return route through the UPF.

The runner automatically starts a dedicated iperf server in `oai-ext-dn`
on port **5202**. It stops only the server it owns, identified by a unique
PID file and matching command line. Existing port-5201 servers are unaffected.
An occupied selected port causes a failure. Override with `--iperf-port`.
After an outage, the experiment-owned server is restarted so its previous
reverse UDP test cannot stay stuck. A server-busy reply resets/retries the
owned server without restarting a healthy UE. For an external server, the
runner waits/retries up to `--reconnect-timeout`; it cannot reset that server.

For an independently managed server, start `iperf3 -s -p 5202` there and use
`--external-server --server-ip ADDRESS`. This server is not stopped by the
runner. Other overrides: `--server-container`, `--ue-interface`, `--ue-ip`.
The `--ue-ip` compatibility hint is refreshed against the actual tunnel IP.

## Results

| File | Content |
| --- | --- |
| `comparison.png`, `.svg` | Line plots versus elapsed time for BLER, HARQ retries/failures, MAC goodput, MCS, interval DTX, PUCCH/PUSCH SNR, RSRP, IP throughput/loss/jitter and overflows |
| `throughput.png`, `.svg` | One-color receiver UDP throughput trace and vertical PT-RS application markers; no legend, labels, reference line or shaded bands |
| `throughput.csv` | Receiver throughput intervals used for the time plot |
| `metrics.csv` | Raw gNB measurements and PT-RS/overflow events, with independent counters for each RRC ID |
| `summary.csv`, `.json` | Per-profile aggregates across recovery attempts, credited duration, UE IDs, status and warnings |
| `attempt-summary.csv`, `.json` | Per-attempt measurements, including partial attempts |
| `timeline.csv` | PT-RS applications and outage start/end times |
| `profile-N-attempt-M-iperf.json` | iperf receiver/sender results and server output |
| `profile-N-attempt-M-update.log` | PT-RS request and confirmed completion |
| `experiment.json` | Addresses, route, commands, planned profiles, observation timestamps, completion/error status |
| `monitor.log`, `server.log` | Child-process diagnostics |
| `ue-restart-N.log` | Output of each automatically started software UE |

The comparison uses means of valid logged samples; these are not weighted
by radio airtime. Retransmission/failure ratios use sums of counter deltas,
not the average of per-interval ratios. Baseline, transition and settling
intervals are excluded from MAC aggregates. Receiver-side UDP goodput,
loss and jitter cover the entire iperf interval. Logs are observed
asynchronously, so timestamp alignment is approximate and does not resolve
individual slots. The throughput time axis starts at client launch and
includes control-connection startup and inter-profile gaps.

DTX and final HARQ failures are distinct from UDP packet loss. The logged
DL feedback SNR is PUCCH SNR, **not DL PDSCH SINR**. MCS table indices are
saved in the summary; comparing indices from different tables requires
care. Missing values appear as N/A rather than invented zeros.

Orange vertical lines mark **confirmed PT-RS applications**, including
reapplication after recovery. Labels identify offset/L/K and the RRC UE ID.
Gray bands mark recovery periods. Lines are broken across attempts and
invalid/settling samples; missing data is never plotted as zero. This is a
time-series dashboard; no histogram/bar comparison is generated.

## Connection recovery and UE process management

This automatic ID selection is intended for your **single-UE lab**. It
chooses a fresh in-sync RRC context from gNB statistics, not an AMF table
index or a historical ID. Multiple simultaneously fresh in-sync contexts
cause an explicit error instead of commanding an arbitrary phone.

The default manages the single running `nr-uesoftmodem` process. To select
it explicitly, add `--ue-pid PID` (the actual modem PID, not its sudo wrapper).
Linux process start-time tokens guard against signaling a reused PID; only
that UE and its identified modem helper descendants are stopped. Insufficient
permissions cause an error before the experiment proceeds.

Alternatively, `--ue-command-json FILE` accepts a JSON array of command
arguments for a managed UE. Supply absolute executable/config paths. Without
`--ue-pid`, this starts a new managed UE; stop the manually launched instance
first to avoid competing for the B205mini. With `--ue-pid`, it adopts that
UE and uses the supplied command on restart. No shell evaluation is used.

`--no-restart-ue` disables process management and waits for self-reconnection
(or a manually restarted UE), while still discovering the replacement ID.
On completion/abort, the UE is left running; its last managed PID is saved
as `active_ue_pid` in `experiment.json`, and its output continues in the
corresponding restart log. The final applied PT-RS profile remains set.

Out-of-sync, context replacement/release, no fresh statistics for 15 seconds,
UE process exit, failed iperf traffic and recoverable RRC setup failures
trigger recovery. The runner retries PT-RS setup while security/bearer setup
finishes, then requires confirmed completion before resuming traffic.
It validates that the refreshed tunnel route still traverses the radio.

Each reconnect wait is limited by `--reconnect-timeout` (default 180 seconds).
`--max-recoveries` defaults to 20; `0` permits unlimited recovery until
interrupted. `--restart-delay` defaults to 3 seconds between UE stop/start.
A core authentication problem can prevent reconnection; restarting the UE
cannot repair it. Unsupported telnet commands, ambiguous UE identities,
monitor/server failures and log replacement/truncation
remain fatal and preserve diagnostics. Ctrl+C/SIGTERM cleans up experiment
traffic/monitor/server processes and saves partial plots when data exists.

RRC completion verifies configuration, not actual transmitted PT-RS. Use
the PHY TX/RX traces in [NR_PTRS.md](NR_PTRS.md) to establish pilot presence.
At MCS 0/1 these runtime profiles suppress PT-RS. Short grants can suppress
it too. Summary warnings flag low/unknown average logged MCS and USRP
overflows; neither a higher logged MCS nor a clean run alone proves PT-RS
was used on every allocation. Stabilize the radio link and core
authentication before interpreting differences between profiles.

## Validation without a 20-minute radio test

Print the plan, with no network or radio changes:

```bash
sudo python3 tests/nr-ptrs/run_ptrs_experiment.py \
  --ue-id 2 --output build/ptrs-experiments/preview --dry-run
```

Tests:

```bash
python3 tests/nr-ptrs/test_ptrs_experiment.py
python3 tests/nr-ptrs/test_ptrs_metrics.py
python3 tests/nr-ptrs/test_ptrs_experiment.py --integration
```

The integration test uses actual loopback iperf3 with a simulated telnet
RRC server, synthetic gNB statistics, and mocked route/Docker commands.
It checks two short profiles, time-series plotting, command rejection,
owned-server cleanup, a simulated software-UE restart, ID change 2 to 3,
profile reapplication, and accumulation of the remaining measurement time.
Route-readiness tests cover a missing tunnel and bridge fallback followed
by a correct tunnel route. Integration also injects a busy-server reply and
checks that it does not count as a UE recovery.
Its generated figures are test fixtures, not RF performance results.
`--duration` changes seconds per profile for short orchestration checks;
leave it at 300 for the requested experiment.
