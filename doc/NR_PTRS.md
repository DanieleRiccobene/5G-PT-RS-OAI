<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Downlink PT-RS placement

For the current single-port downlink path (associated DM-RS port 1000),
PT-RS supports three time spacings (1, 2, 4 symbols), two frequency spacings
(2, 4 resource blocks), and four RE-offset choices. This gives 24 parameter
combinations for a suitable allocation. Short allocations and configured
MCS/bandwidth thresholds can suppress PT-RS; these are not 24 guaranteed
patterns for every grant. DM-RS symbols are excluded from PT-RS placement.

Add a `phaseTrackingRS` list inside the relevant `gNBs` entry, for example:

```c
phaseTrackingRS = ({
  dl_ptrsFreqDensity0_0 = 1;
  dl_ptrsFreqDensity1_0 = 25;
  dl_ptrsTimeDensity0_0 = 2;
  dl_ptrsTimeDensity1_0 = 4;
  dl_ptrsTimeDensity2_0 = 10;
  dl_ptrsEpreRatio_0 = 0;
  dl_ptrsReOffset_0 = -1;
});
```

The frequency values are scheduled-RB thresholds: below 1 PT-RS is absent,
from 1 to 24 the spacing is 2 RBs, and from 25 it is 4 RBs (other validity
checks still apply). The MCS thresholds select absence below MCS 2,
spacing 4 at MCS 2..3, spacing 2 at MCS 4..9, and spacing 1 at higher eligible
MCS values. They are thresholds, not direct density values. Retransmission
and reserved-MCS rules still apply.

The existing configuration encoding is preserved:

| `dl_ptrsReOffset_0` | RRC choice | FAPI offset | Subcarrier within RB, DM-RS type 1 / type 2, port 1000 |
|---:|---|---:|---|
| -1 (or omitted) | absent, meaning offset00 | 0 | 0 / 0 |
| 0 | offset01 | 1 | 2 / 1 |
| 1 | offset10 | 2 | 6 / 6 |
| 2 | offset11 | 3 | 8 / 7 |

Do not set the config value to 3: RRC has only three explicit enum values;
the fourth choice is the absent field. These mappings follow TS 38.211
Table 7.4.1.2.2-1. The selected RB within each frequency-spacing group also
depends on RNTI and scheduled bandwidth.

MAC carries the four-choice index in FAPI. Both gNB transmission and OAI UE
reception convert that index to the physical subcarrier using
`nr_dl_ptrs_k_re_ref()`. Rebuild both OAI modems after changing this code;
restart the gNB after editing the startup configuration file. Runtime offset
updates for a connected commercial phone are described below. This does not cover
multi-port PT-RS, uplink PT-RS repairs, or adaptive interference avoidance.

## Runtime PT-RS changes for a commercial phone

The `rrc ptrs` command changes the DL resource-element offset and optionally
the time/frequency spacings, per connected UE and its active DL BWP.
The four offset choices remain associated with
DM-RS port 1000: subcarriers `{0,2,6,8}` for DM-RS type 1 or `{0,1,6,7}`
for type 2. PT-RS remains on separate OFDM symbols. The offset-only form
preserves the existing density thresholds. The optional spacing pair selects
L=1/2/4 OFDM symbols and K=2/4 RBs through standard RRC density thresholds.

The phone learns the new offset through standard, protected
`RRCReconfiguration`. This is an RRC-timescale manual control, not slot-level
hopping or automatic interference detection. Restricting the subcarriers
alone does not guarantee reception under interference.

Build and enable the command module:

```sh
cmake -S . -B build -DENABLE_TELNETSRV=ON
cmake --build build --target nr-softmodem telnetsrv test_nr_ptrs_control -j6
```

Configure the `phaseTrackingRS` block above **before the phone connects**.
The supplied `gnb1.prs.band78.fr1.106PRB.usrpx310.conf` now includes this
block and explicitly selects one PDSCH antenna port; restart the gNB and
reconnect the phone to apply it. The command deliberately does not enable
PT-RS on an unconfigured phone. For other configs, use one PDSCH antenna port
(`pdsch_AntennaPorts_N1 = 1; pdsch_AntennaPorts_N2 = 1; pdsch_AntennaPorts_XP = 1;`).
The first time-density threshold must be positive, e.g. `2` in the example.
Omitted time density, threshold zero, multi-port operation, PHY-test mode,
and CU/DU split deployments are rejected by this controller.

Append these options to the normal gNB launch command, from `build/`:

```sh
--telnetsrv --telnetsrv.shrmod rrc --telnetsrv.listenaddr 127.0.0.1 --telnetsrv.listenport 9090
```

The X310 configuration sets `listenport = 9081` and `listenaddr = "127.0.0.81"`.
The command-line options above explicitly override both. If you already
started the gNB with only `--telnetsrv.listenaddr 127.0.0.1`, it listens on
`127.0.0.1:9081`: add `--port 9081` to the Python command instead of restarting.

After the phone connects and finishes its initial reconfiguration:

```sh
python3 tests/nr-ptrs/set_ptrs_offset.py \
  --ue-id 1 --offset 2 --gnb-log /tmp/gnb-phone.log
```

Run the Python command from the repository root. Use the **decimal RRC/CU UE
ID** shown in the gNB log (`CU-UE-ID`), not the hexadecimal RNTI. The log
must belong to the running gNB and include RRC info messages. With
`--gnb-log`, the script exits successfully only after observing the matching
completion; without it, success means the command was queued.

Alternatively, connect with `telnet 127.0.0.1 9090` and enter:

```text
rrc ptrs 1 2
```

Runtime offsets are `0,1,2,3`, unlike the startup config values `-1,0,1,2`.
Wait for `PT-RS update UE 1: completed offset 2` before the next command.
Offsets are not persisted across a UE release or gNB restart.

To change time and frequency spacing in the same transaction as the offset:

```sh
python3 tests/nr-ptrs/set_ptrs_offset.py \
  --ue-id 1 --offset 2 --time-spacing 2 --freq-spacing 4 --port 9081 \
  --gnb-log /tmp/gnb-phone-ue-watch.log
```

Use the current connected UE ID and the running gNB's port/log file. Both
spacing arguments must be supplied together; omitting both retains the old
offset-only behavior. The equivalent telnet command is:

```text
rrc ptrs 1 2 2 4
```

The arguments are `UE-ID offset L K`. The old `rrc ptrs UE-ID offset` syntax
continues to work. Restart the rebuilt gNB once to load support for the
extended command. Subsequent profile changes take place at runtime.

For a combined update, expect these messages with the same transaction ID:

```text
PT-RS update UE 1: requested L=2 K=4 with offset 2 (xid ...)
PT-RS update UE 1: applied L=2 K=4 with offset 2 (xid ...)
PT-RS update UE 1: completed offset 2 (xid ...)
```

With `--gnb-log`, the client requires the matching density-application message
as well as completion. PHY debug traces should then show `L=2 K=4 offset=2`
for eligible transmissions. There are 3 x 2 x 4 = 24 requested profiles.

These controls select **spacing**, rather than arbitrary symbol/RB indices.
The symbol pattern also depends on the scheduled PDSCH start/duration and
DM-RS symbols. The first RB in each K-RB group depends on RNTI and scheduled
bandwidth. These mapping rules remain shared with the commercial phone;
see [TS 38.211, 7.4.1.2.2](https://www.etsi.org/deliver/etsi_ts/138200_138299/138211/17.06.00_60/ts_138211v170600p.pdf).

The combined profiles use the following thresholds. Equal adjacent values
disable unwanted density ranges, as specified in
[TS 38.214, 5.1.6.3](https://www.etsi.org/deliver/etsi_ts/138200_138299/138214/16.12.00_60/ts_138214v161200p.pdf).
Here U=28 for 256-QAM and U=29 for the default/low-SE MCS tables.

| Requested spacing | RRC thresholds |
|---|---|
| L=1 | timeDensity = [2, 2, 2] |
| L=2 | timeDensity = [2, 2, U] |
| L=4 | timeDensity = [2, U, U] |
| K=2 | frequencyDensity = [1, 276] |
| K=4 | frequencyDensity = [1, 1] |

Thus MCS 0 and 1 suppress PT-RS, preserving the transition at MCS 0. The
chosen density applies to eligible MCS values from 2 upward and eligible
allocations of 3..275 RBs. Short-allocation exclusions still apply, and
the waveform requires scheduled downlink traffic. The shared MCS helper
also now uses the correct upper threshold 29 for the low-SE table.

The transition is:

1. Queue the command to the RRC task and reject overlapping transactions.
2. Clone the active cell group and change its PT-RS offset and, when requested,
   density thresholds. Stop new DL
   grants while old HARQ transmissions drain (up to approximately 2 seconds).
3. Send the RRC update and schedule new DL blocks at MCS 0. Both old and new
   configurations suppress PT-RS at this MCS because their first threshold
   is positive. The restriction also applies when the usual minimum MCS is higher.
4. On the matching `RRCReconfigurationComplete`, change the active MAC
   PT-RS settings and restore normal scheduling. A HARQ ACK alone cannot activate it.

A failure before sending cancels the update and retains the old offset.
After sending, a five-second completion timeout triggers normal connection
release; it does not guess which offset the phone has applied. Throughput
can temporarily decrease during the update.

`test_nr_ptrs_control` exercises the production MAC control functions,
ASN.1 round trips for all four offsets, HARQ draining, unchanged active
configuration before completion, overlapping requests, and cancellation.
The existing PHY RFsim matrix does **not** test a phone's RRC reconfiguration.
The offset-only command has subsequently completed with the commercial phone
(the user log contains its RRC acknowledgment and application). Combined
time/frequency updates require a new attached-phone test. Interference
resilience has not been established by these checks.

The absence of `resourceElementOffset` represents offset00, including when
reconfiguring from another offset; see the PTRS-DownlinkConfig field
description in [TS 38.331](https://www.etsi.org/deliver/etsi_ts/138300_138399/138331/18.08.00_60/ts_138331v180800p.pdf).

With a carrier whose scheduled RBs contain the DC subcarrier (e.g. 24 PRB:
RB 12, subcarrier 0), offset 0 places a PT-RS on DC for some RNTIs. On real
radios that pilot is corrupted and biased the phase estimate of the whole
symbol (first-transmission BLER about 9% at any MCS). The OAI UE therefore
excludes the pilot on FFT bin 0 from the phase estimate; the mapping itself is
unchanged. A commercial phone may behave differently.

## Verify PT-RS generation after an update

The `completed offset` message confirms RRC acknowledgment and application
of the active MAC setting. To observe the PHY transmit-grid path, connect
to the running gNB with `telnet 127.0.0.1 9081` (or its configured port) and
briefly enable PHY logging:

```text
softmodem log level_debug 0-0
```

Generate downlink traffic on the phone and watch the running gNB log:

```sh
tail -n 0 -F /tmp/gnb-phone-ue-watch.log | rg --line-buffered 'DL PT-RS TX|PT-RS update'
```

With DM-RS type 1 and offset 2, the PHY trace contains `offset=2 kRE=6`.
PT-RS requires an eligible MCS and bandwidth; there may be no pilots during
idle traffic or low-MCS grants. The current PHY trace has no UE ID, so use
a single active test UE when attributing it. Restore the previous log level
after observation, e.g.:

```text
softmodem log level_info 0-0
```

This verifies transmit-grid generation. Independent confirmation of the
radiated resource elements requires IQ capture and analysis.

The telnet logging handler previously referenced the unimplemented
`log_maskmap_ptr()` function and could terminate the modem on its first log
command. It now uses the existing generated `flag_name` list. Rebuild
`telnetsrv` and restart the gNB to load the repaired library.

## Regression check

```sh
cmake --build build --target test_nr_dl_ptrs -j4
./build/tests/nr-ptrs/test_nr_dl_ptrs
./build/tests/nr-ptrs/test_nr_ptrs_control
python3 tests/nr-ptrs/test_ptrs_client.py
```

The test exercises all 24 combinations for each DM-RS configuration type,
checks the symbol mask and frequency grid including FFT wraparound, and
checks omitted fields, invalid offsets, and short-allocation exclusions.
It is a mapping regression test, not an over-the-air reliability test.
The control regression additionally stages, ASN.1-encodes and applies all
24 profiles for each of three MCS tables, checks MCS/bandwidth boundaries,
and confirms that old settings remain active until completion. The Python
test checks both wire formats and matching profile-completion requirements.

## RFsim integration matrix

The PHY-test integration harness restarts the gNB and UE for each setting and lets the
UE load that case's generated RRC configuration. It uses PHY-test mode over
local TCP RFsim; no USRP or core network is involved. The runtime RRC command
above requires an attached SA UE and is deliberately unavailable in PHY-test mode.

```sh
cmake --build build --target nr-softmodem nr-uesoftmodem test_nr_dl_ptrs -j4
python3 tests/nr-ptrs/run_rfsim_matrix.py --output build/ptrs-rfsim/new-run
python3 tests/nr-ptrs/run_rfsim_matrix.py --runtime-profiles --output build/ptrs-rfsim/new-profile-run
```

`--carrier 24` uses the 24-PRB X310 configuration (10 MHz): the 24 scheduled
RBs then contain the DC subcarrier, unlike with the default 106-PRB carrier.
`--case L,K,OFFSET` (repeatable) selects a subset of cases.

Use a new output directory each time. The default is 24 cases, 20 warmup
decode attempts followed by 100 measured attempts per case, MCS 12, 24
scheduled RBs, DM-RS type 1, one layer, and RFsim port 14043. The test uses
`min_rxtxtime=6` and disables SRS. No artificial phase noise, interference,
or jamming is injected. `--limit 1 --baseline` runs a no-PT-RS control.

For each case, `gnb.conf`, `commands.json`, `gnb.log`, `ue.log`, and
`result.json` are saved; `summary.json` contains the matrix. A case passes
only when the measured scheduled data blocks all decode successfully and
both PHY logs confirm actual PT-RS processing with the expected time spacing,
frequency spacing, offset index, and physical subcarrier. PHY debug traces
are enabled only by the harness's command line.
`--runtime-profiles` uses the same density thresholds as the runtime
controller. It still restarts the pair for each case; it does not exercise
live RRC signaling to a phone.

The initial integration run exposed a pre-existing Q15 normalization bug:
a zero-phase PT-RS estimate could produce +32768 and wrap to -32768 in an
`int16_t`, rotating data by pi. The estimator now scales with `INT16_MAX`
and uses unity correction when pilot energy is zero. A targeted unit test
reproduced the failure before the fix and verifies both cases afterward.

PHY-test mode may report inability to create/configure `oaitun_ue1` when
run without network-administration privileges. The measured result is PHY
transport-block CRC decoding of generated test data, not IP throughput or
core-network attachment. RFsim success also does not establish performance
with real radios or resilience under interference.

## Monitoring live PT-RS experiments

For automatic 10 Mbit/s downlink traffic, up to four five-minute profiles,
automatic UE recovery, and end-of-run time-series/throughput graphs, see
[the automated experiment runner](NR_PTRS_EXPERIMENT.md).

Export the existing gNB MAC statistics without changing the running radio:

```bash
python3 tests/nr-ptrs/monitor_ptrs_metrics.py \
  --gnb-log /tmp/gnb-phone-ue-watch.log --ue-id 2 \
  --output /tmp/ptrs-live.csv --follow --from-end
```

Use the current decimal CU/RRC UE ID, not the UE application's index 0 or
the hexadecimal RNTI. Ctrl+C ends collection. Output files must be new;
the monitor does not overwrite them. Without `--follow --from-end`, it
exports the complete existing log and exits. To inspect an exported file:

```bash
tail -n 5 /tmp/ptrs-live.csv
```

The CSV contains separate DL/UL sample rows, PT-RS lifecycle events, UE
removal events, and global USRP overflow events. It records:

| Column | Interpretation |
| --- | --- |
| `bler_filtered` | OAI's filtered HARQ feedback metric, not independent per-block CRC measurement |
| `mac_goodput_mbps` | Existing gNB MAC throughput estimate, not application throughput |
| `mcs`, `mcs_table` | Logged link adaptation state; per-grant MCS may differ |
| `delta_new_tx`, `delta_retx` | Counter differences: round 0 and sum of rounds 1+ |
| `retx_per_new_tx` | Retransmission attempts per new transport block over this interval |
| `delta_errors` | Increase in final HARQ failures |
| `final_errors_per_new_tx` | Final failures per new block; approximate across interval boundaries |
| `delta_dtx` | DL: missing PUCCH feedback; UL: PUSCH DTX indications |
| `feedback_snr_db` | DL row: PUCCH SNR; UL row: PUSCH SNR. Neither is downlink PDSCH SINR |
| `rsrp_dbm`, `sync` | Latest matching UE context status from gNB statistics |
| `profile_offset`, `profile_L`, `profile_K` | Last RRC-completed requested profile; blanks mean unknown |
| `overflow_total` | Global overflow count since this input log's beginning, not attributed to a UE |

HARQ counters are cumulative. The monitor subtracts consecutive snapshots;
it leaves ratios empty when there are no new transmissions. Ratios are
window approximations, can exceed one, and are not exact cohort BLER:
retransmissions/final failures may belong to blocks started in a preceding
interval. Counter decreases are marked as resets. Transition intervals,
the first sample, and two further intervals per direction after a change
are excluded from these differences (`interval_status`). Increase
`--settle-samples` if adaptation has not stabilized. Filtered BLER and
goodput can retain history beyond this exclusion period.

`observed_utc` is the monitor's observation time for live lines, not the
radio event timestamp. Offline rows have no invented wall-clock time;
use source `line` and the latest periodic `frame_slot` marker (which wraps
every 1024 frames). Keep the source log. Truncation/replacement detected
while following ends collection; restart for each new gNB session.

For a comparison, first generate steady **downlink user traffic**, collect
a baseline, apply one profile with `set_ptrs_offset.py --gnb-log ...`, wait
for completion and adaptation, and collect another interval of equal
duration. Repeat A/B/A using the same traffic, antennas, gains and channel.
Use an iperf server reachable through the UE's PDU session; avoid measuring
host loopback when both radios run on one PC. Log IP throughput separately
if it is the desired outcome.

Confirm actual PT-RS use with PHY TX/RX traces described above. Profile
completion alone does not prove pilots were present in data allocations.
In particular, the runtime profiles suppress PT-RS at MCS 0/1 and short
allocations can suppress it too. Avoid interpreting idle traffic,
out-of-sync periods, or USRP sample-loss events as evidence of a profile's
performance. This exporter does not measure EVM or residual phase error.

Parser verification:

```bash
python3 tests/nr-ptrs/test_ptrs_metrics.py
```

## Calibrated 10 MHz density comparison

Run the complete hardware setup from a terminal:

```sh
sudo python3 tests/nr-ptrs/start_ptrs_density_experiment.py \
  --output build/ptrs-experiments/density-10mhz-run-01
```

The modems write logs synchronously from real-time threads, so the launcher
keeps their working directory and logs in RAM (`/dev/shm/oai-ptrs/<session>`,
option `--log-root`); on the root HDD, ext4 journal waits blocked those threads
for 100–400 ms and caused loss of synchronization. The session folder contains
symlinks and, at exit, a `modem-logs/` copy. See
[NR_UE_CONNECTIVITY_DEBUG.md](NR_UE_CONNECTIVITY_DEBUG.md) for details.

The launcher requires both modems to be stopped, uses the existing core, starts
X310 34EEB9C (192.168.40.2) as gNB, and starts/restarts X310 34EEB9E
(192.168.50.2) as UE. It writes separate gNB and runner logs in the session
folder; UE restart logs and experiment artifacts are in `measurement/`.
Existing modems are never killed by this launcher. Modems are left running
for inspection after the runner finishes. A new output directory is required.

The separate `gnb.ptrs.band78.fr1.24PRB.usrpx310.conf` configures 24 PRBs at
30 kHz SCS (10 MHz nominal bandwidth), center 3619.2 MHz, Point A 3614.88 MHz,
SSB offset 24, and a matching 24-PRB BWP/CORESET0. PRS is disabled in this
experiment configuration. DL MCS may adapt from 0 to 9 so connection setup can use robust signaling;
UL MCS is capped at 9. Actual MCS is recorded for interpretation; this is not
a fixed-MCS comparison. PT-RS transitions still use the temporary MCS-0 mechanism. No changes to the original
106-PRB config or UE credentials are needed. Standard sampling at this bandwidth
is 15.36 MS/s; the launcher does not use `-E`.

The runner now calibrates by default, using offset 0, L=4, K=4. It increases
reverse UDP load until the receiver loses more than 1% of packets or delivers
less than 95% of the offered rate, then performs three bisection probes and
repeats the highest passing load. Each probe lasts 20 seconds by default.
A failed validation or a sweep without a capacity bracket stops the run.
This is a short empirical sustainable-capacity estimate, not a guaranteed
long-term link capacity. Probe reports and results are retained in
`experiment.json` and the per-attempt iperf files. Experiment load is then fixed
at 1.05 times the highest validated passing rate for all four profiles.
Options: `--capacity-rates`, `--capacity-seconds`, `--capacity-loss-pct`,
`--capacity-margin`; `--offered-mbps 10` explicitly skips calibration.

Default profiles are O0/L1/K2, O0/L2/K2, O0/L2/K4 and O0/L4/K4, each with 300
seconds of credited measurement. Reconnection resumes the same profile with
the current RRC UE ID and refreshed tunnel address. The launcher allows five
recoveries before stopping with partial results; the standalone runner's
`--max-recoveries 0` still means unlimited.

Only `throughput.png/svg` and `goodput.png/svg` are plotted:

- Throughput is the gNB's filtered scheduled **new transport-block** byte rate
  (the legacy log calls this `goodput`); it includes MAC overhead/padding and
  is not an acknowledgement-based delivery measurement or total HARQ airtime.
- Goodput is iperf's received UDP payload rate at the UE.

Each plot uses one blue line, no legend, and orange vertical lines at density
changes (normally 5, 10, and 15 minutes). Setup, capacity calibration and
recovery time are removed from the horizontal axis. A complete run spans 20
minutes of accumulated measurement; a failed run shows only actual credited
time. Connecting samples across removed outages is a visualization convention,
not evidence of uninterrupted wall-clock service. CSVs retain UTC/epoch mappings,
and `timeline.csv` retains recovery and reapplication events, including those
that do not change density.

`metrics.csv` still records BLER, retransmissions, MCS and overflow events.
The rebuilt gNB adds cumulative PRBs scheduled for new transmissions and
retransmissions. The monitor derives interval totals and PRBs per new TB or
retransmission; counters reset/settle with the existing context/profile rules.
The current-slot PRB field is only a snapshot and can be zero between grants.
Loss/jitter are in `goodput.csv` and the iperf reports; summaries retain radio
metrics although they are no longer plotted. Missing measurements are not
invented to extend a failed run to 20 minutes.

The hardware launcher enables continuous gNB transmission and UE continuous
frequency-offset compensation (`--cont-fo-comp 1`). Optional `--gnb-cpus` and
`--ue-cpus` lists apply taskset affinity. On this 16-core/32-thread host, the
trial uses `--gnb-cpus 2-7,18-23 --ue-cpus 8-15,24-31`, keeping physical
cores and their SMT siblings separate between modems. These are host-specific
settings, not a guarantee against sample loss. Managed UE identification now
matches the RNTI from its own log to the gNB context instead of choosing among
unrelated connected phones.

## Forcing a high DL MCS at runtime

At low MCS the PT-RS overhead only consumes surplus LDPC redundancy, so all
densities give the same goodput. To expose the trade-off, the gNB telnet module
`ci` provides:

```
ci set_dl_mcs <mcs>              # force one DL MCS (min = max)
ci set_dl_mcs <min_mcs> <max_mcs>  # restore BLER-based adaptation in a range
```

The limits are cell-wide and also override the CQI-derived per-UE cap; HARQ
retransmissions keep the MCS of their first transmission, and a PT-RS
reconfiguration still uses MCS 0 while it is pending. Load the module with
`--telnetsrv.shrmod rrc,ci`. Do not keep a high forced MCS while a UE attaches:
a new context starts at `min_mcs`.

The launcher does this automatically with `--dl-mcs N`
(`start_ptrs_density_experiment.py --dl-mcs 22`): the runner restores the
adaptive `--attach-dl-mcs` range (default `0,9`) before every attachment or
recovery, forces `N` once the PT-RS profile is configured, and restores the
range at the end. Results add `bler.png`/`bler.csv` (first-transmission
failures per new TB in each ~1 s monitor window); in `throughput.png`,
`goodput.png` and `bler.png` each PT-RS configuration has its own coloured
vertical line and shaded segment, listed in the legend under the title. A
summary warning is added if the logged MCS differs from the forced one.

A pilot sweep on the two-X310 bench (24 PRB, SNR about 21 dB, 64-QAM table,
20-25 s per step, saturating UDP) put the useful operating point at MCS 22:

| MCS | L=1 K=2 retx/new TB | L=4 K=4 retx/new TB |
|-----|---------------------|---------------------|
| 20  | 0.7%                | 0.3%                |
| 21  | 9.5%                | 1.2%                |
| 22  | 28.6%               | 4.8%                |
| 23  | 42-89%              | 30-32%              |
| 25+ | ~98%                | ~98%                |

Result on 2026-11-02 (`build/ptrs-experiments/10mhz-mcs22-run3`, MCS 22 forced,
capacity calibrated with L=4 K=4 at 12.5 Mbit/s, offered 13.1 Mbit/s,
4 x 300 s, no recovery):

| Profile | retx/new TB | MAC throughput | UDP goodput | UDP loss |
|---------|-------------|----------------|-------------|----------|
| L=1 K=2 | 34.2%       | 9.88 Mbit/s    | 9.48 Mbit/s | 16.3%    |
| L=2 K=2 | 13.4%       | 11.70 Mbit/s   | 11.27 Mbit/s| 2.8%     |
| L=2 K=4 | 7.4%        | 12.38 Mbit/s   | 11.94 Mbit/s| 0.0%     |
| L=4 K=4 | 5.9%        | 12.56 Mbit/s   | 12.09 Mbit/s| 0.0%     |

HARQ recovered every failed first transmission (residual errors about 0.01%),
so the cost of denser PT-RS appears as retransmissions and lower goodput.
Because the offered load exceeds the capacity of the denser profiles, the DL
queue fills and iperf's end-of-test exchange can stall; the runner then keeps
the receiver intervals, resets only the iperf server and measures any remaining
second without restarting the UE.
