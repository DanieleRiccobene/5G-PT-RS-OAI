# X310 UE connectivity investigation — 2026-10-28

## Current radios

| Role | Serial | Radio IP | Host interface | Host IP |
| --- | --- | --- | --- | --- |
| gNB | 34EEB9C | 192.168.40.2 | enp4s0f0np0 | 192.168.40.1 |
| UE | 34EEB9E | 192.168.50.2 | enp4s0f1np1 | 192.168.50.1 |

## Fixed recovery failure

The UE log recorded successful initial synchronization at 3.6192 GHz, then
PBCH failures before SIB1 acquisition. After T310 expired and MAC reset, the
PHY received a synchronization request with Point A frequency zero. It
calculated a center frequency of 19.08 MHz and changed SSB offset 516 to 0.
The UE could no longer find this cell.

`executables/nr-ue.c` now retains the current DL/UL frequencies and SSB
position when no valid DL Point A is supplied. A valid cell configuration
still changes frequencies and permits an actual SSB offset of zero. A
missing UL Point A retains the previous UL frequency instead of inventing
an out-of-band carrier.

Built `nr-uesoftmodem` and `test_nr_ue_sync_target` successfully. The regression
executable passed reset recovery, TDD, valid cell change/zero SSB, missing
UL, and FDD cases:

```bash
./build/tests/nr-ue-sync/test_nr_ue_sync_target
```

CTest is not enabled in the current build directory; run this executable
directly. The running UE must be restarted to load the rebuilt binary.
This fix addresses failed recovery, not the initial PBCH decode failures.

## Host and transport measurements

During a 20-second sample with both modems running:

- gNB NIC: 668,535 additional received packets; 3,640 additional
  `rx_eth_crc_err`; 10 additional `port_rx_dp_di_dropped_packets`.
- UE NIC: 454,307 additional received packets; no new reported error/drop
  counters in that sample.

During a separate 15-second host sample:

- UDP received 854,286 datagrams; `RcvbufErrors`, `SndbufErrors`,
  `InErrors`, and `InCsumErrors` did not increase.
- Softnet processed 860,810 packets; dropped/time-squeeze counters did not
  increase.
- CPU governors: performance. NIC PCIe link: 8 GT/s, width x4.
- Both radio interfaces have MTU 9000. Radio data sockets reported receive
  buffer limits near 49.8 MB and socket drop counters of zero.
- gNB NIC RX/TX rings: 1024/1024; supported maxima 4096/2048.
- gNB NIC receive interrupt coalescing: adaptive enabled, 60 microseconds.

The evidence does not support increasing socket buffers as the immediate
fix. CRC errors remain unresolved; no cable/SFP replacement has been
verified. The user requested continued investigation of software causes.
No NIC, kernel, or process scheduling settings were changed.

## Next software trial

The current `RUs` block overrides CLI RX/TX gain arguments. `att_rx=20`
was confirmed to produce actual hardware RX gain 23 dB. The log still
reported an RX gain correction of -17 dB. OAI applies this correction
only when `--agc` is enabled; logging `adjust_rxgain` alone does not apply it.

Stop the old UE and launch the rebuilt one, leaving the gNB running:

```bash
cd /home/openlab/oai-pilots/build
sudo ./nr-uesoftmodem \
  -O ../targets/PROJECTS/GENERIC-NR-5GC/CONF/ue.conf \
  --band 78 --numerology 1 -r 106 \
  -C 3619200000 --ssb 516 -E --ue-fo-compensation \
  --RUs.[0].att_rx 20 --agc \
  2>&1 | tee /tmp/nrue-x310.log
```

Check for `Rxgain adjusted`, successful SIB1/registration/PDU session,
and sustained traffic. If recovery occurs before SIB1, expect `empty carrier
configuration; retaining DL 3619200000 Hz` and SSB offset 516. Watch for
repeated T310 expiry, RAR LDPC failures, and gNB stream discontinuities.
Hardware validation of the rebuilt recovery path and the AGC trial remains
pending a UE restart. Sudo requires the user's local password.

## Follow-up after the requested restart

The user restarted the rebuilt UE with `--agc`. Live logs confirm gain
corrections are applied (approximately 6–7 dB actual RX gain) and every
observed empty-configuration recovery retained 3.6192 GHz and SSB offset 516.
PBCH decoding and T310 failures continued, without successful SIB1 acquisition
in this run. The gNB continued reporting large numbers of receive-sequence
errors and short sample reads. The recovery fix is hardware-observed, but
connection stability and packet loss remain unresolved.

### PT-RS traffic crash in 16-QAM decoding (2026-10-28)

Run-04 kernel logs reported two DL__actor general protection faults at binary
address 0x4cab05. `addr2line` and disassembly identified the aligned SIMD store
in `nr_16qam_llr` (`nr_phy_common.c`). A local GDB regression reproduced SIGSEGV
at that exact source line with an output pointer aligned to 8 but not 16 bytes.
PT-RS removal changes the per-symbol LLR stride; aligning the enclosing slot
array does not align every symbol. The four-RE path now uses unaligned stores.

`test_nr_ptrs_llr_alignment` checks 3604 combinations of RE counts (0..900)
and valid 16-QAM output alignments, checking values and guard regions. It fails
with SIGSEGV before the fix and passes afterward. The UE was rebuilt; hardware
traffic validation after restarting the UE remains necessary. The experiment
runner now includes exit codes/signals and restart log paths in failure reports.

The preceding "received all 0 pdu" diagnostic marks decoding unsuccessful; it
is not itself a fatal exit. Other run-04 restart attempts separately aborted on
short USRP reads after overflow (`readBlockSize == tmp`). The SIMD fix does not
resolve those receive overflows. `--max-recoveries 0` allows unlimited recovery
attempts, not zero attempts.

## 10 MHz density run startup, 2026-10-29

Session: `build/ptrs-experiments/density-10mhz-run-01`.
Both radios initialized at 15.36 MS/s, 3619.2 MHz, 24 PRBs, and gNB NGSetup
completed. UE attempt 1 decoded SIB1, completed random access/RRCSetupComplete,
but SRB1 hit max retransmissions. gNB UE fc36 reported DL rounds 23/21/21/21
and 21 final errors, despite initially successful uplink signaling. Resync
then repeatedly failed SIB1 decoding. No PDU tunnel or calibration trial was
established during this check.

UE attempt 1 aborted at `readBlockSize == tmp`: 6562/7680 samples, UHD
out-of-sequence overflow. Attempt 2 hit the same assertion and then segfaulted
while exiting. Kernel address 0x1840b in liboai_usrpdevif.so resolves to
`trx_usrp_write()` at the TX stream dereference. The preceding log explicitly
shows `exit_function`/`releasing USRP`. Emergency exit previously freed streams
while UL actors were still running. It now leaves destruction to process exit;
normal shutdown retains its post-join radio cleanup. UE rebuilt; hardware
verification of that shutdown change is pending a subsequent restart/error.
This fixes a secondary shutdown race, not the original sample loss.

A 15-second NIC check showed gNB rx_eth_crc_err unchanged at 779435 and UE
unchanged at zero; descriptor-drop counters were zero on both ports. During
that same interval attempt 2 SIB1 decode failures rose from 2057 to 2807,
without additional UHD overflows. Therefore these observations do not establish
an ongoing Ethernet physical fault as the cause of the decoding failures.

## 10 MHz experiment failures: root causes and fixes, 2026-10-30

The 24-PRB experiment failed in every run: loss of UE synchronization after
some minutes, UE crashes, recoveries that never succeeded, and DL BLER of
about 9% even at MCS 2. Five independent problems were found.

### 1. Disk stalls of the real-time threads (main cause)

`/`, `/home` and `/tmp` are on a rotating SMR HDD (Seagate ST8000DM004).
OAI writes its logs with a synchronous `write()` from the calling thread
(`common/utils/LOG/log.c`), including real-time threads. With `bpftrace`
(off-CPU tracing of the modem threads), `ru_thread`, `UEthread_0`,
`L1_tx_thread` and `SYNC__actor` were blocked for 100–400 ms in
`jbd2_journal_get_write_access` (ext4 journal). UE deadline misses of
50–460 ms and gNB `L` bursts happened at the same moment in both modems.

Fix: `start_ptrs_density_experiment.py` runs the modems with working
directory and logs in `/dev/shm/oai-ptrs/<session>` (RAM). The session folder
holds a `gnb.log` symlink, the UE logs are symlinks in `measurement/`
(`run_ptrs_experiment.py --modem-log-dir`), and a disk copy is saved to
`modem-logs/` when the launcher exits. With RAM logs: 6 minutes of 4 Mbit/s
traffic and 6 PT-RS changes with 0% loss, 0 deadline misses, 0 `L` bursts.
`/dev/shm` is cleared on reboot.

### 2. A short stall left the gNB (and UE) permanently late

Freezing the gNB for 150 ms (`kill -STOP`) reproduced it: endless `L` and
no recovery. The socket buffers absorb the RX backlog, but the modem then
runs at real-time pace and never catches up; the radio TX FIFO fills with late
packets, discarded at the sample rate, so every later packet is late as well.
`radio/USRP/usrp_lib.cpp` now reads the asynchronous TX messages: on late
packets it pauses TX until the radio stops reporting them, closes the burst
(the next packet starts a new timed burst) and drops the RX backlog
(`get_time_now()`). The resulting RX timestamp jump is handled by the
existing `ts_offset` logic. After a 150 ms gNB freeze: one `L` burst, then
the UE reconnects on its own; after a 300 ms UE freeze: re-establishment.

### 3. UE crashes on RX overflow and on the TX reorder queue

`AssertFatal(readBlockSize == tmp)` aborted the UE on any overflow.
`executables/nr-ue.c` now completes short reads (`read_rx_block`); the
timing error is handled by PBCH failures, RLF and re-synchronization. The
lost samples shift TX timestamps, and the reorder queue never found the
expected timestamp ("Write queue full"); `radio/COMMON/common_lib.c` now
resumes from the oldest pending write when half the queue is waiting.

### 4. UE re-synchronization stuck at maximum RX gain

With `--agc`, every failed cell search increased the gain until the
maximum (38 dB), saturating with this strong link (RSRP -43 dBm, normal gain
7 dB): `synch Failed` forever. The sweep now restarts from 0 dB when the
maximum is reached (`nrue_ru_get_rx_gain`). Verified with the gNB off for
35 s: the sweep restarts and the UE synchronizes as soon as the cell is back.

### 5. PT-RS offset 0 on the DC subcarrier

With 24 PRB, FFT bin 0 (DC) is carrier subcarrier 144 = RB 12, subcarrier
0. With offset 0, RB 12 carries PT-RS when `RNTI mod K` selects it (K=4:
RNTI mod 4 = 0; K=2: even RNTI). On hardware that pilot is corrupted
(analogue DC impairment: a 10 MHz `tune_offset` on both radios did not
help) and biases the phase estimate of the whole symbol; retransmissions use
the same RBs and fail too. First-transmission BLER: O0/L4/K4 9.2%,
O0/L4/K2 7.8% versus O1 1.3%. The original failed run (RNTI 0x5c04) was
stuck at MCS 2 with 9% BLER. RFsim with a 24-PRB carrier and RNTI 0x1234
(same pilot on DC) passes 100/100: the PT-RS mapping is correct.

Fix: the UE excludes the pilot on DC from the common-phase estimate
(`nr_ptrs_dc_re`, `nr_ptrs_cpe_estimation`); the RE is still removed from
the data. Same DC-hitting RNTI after the fix: O0/L4/K4 0.7–0.8%, O0/L4/K2
0.06%, O0/L1/K2 0.00%.

### Other observations

- A commercial phone used the same IMSI (001010000000044) as the software
  UE: duplicate registrations (CU-UE-ID 2/3, PCMAX 15 dBm) and spurious RA
  attempts. The UE now uses 001010000000047.
- After a gNB restart, the software UE's RRC hangs after the
  "RRCSetup in response to RRCReestablishment" fallback (queue growing).
  This doesn't affect the experiment, where the gNB keeps running and the
  runner restarts the UE.
- On one gNB start UHD aborted with `Reference Clock PLL failed to lock to
  internal source`; the next start worked.

### Final verification

Full launcher run with all fixes (`build/ptrs-experiments/10mhz-fixed-run`):
calibration 4.5 Mbit/s (load 4.725 Mbit/s), four profiles × 300 s complete,
0 recoveries, 0 overflows, DL MCS 9, 0 final HARQ errors, 0% UDP loss,
about 4.3 Mbit/s received for each profile (DL retx/new TB: O0/L1/K2 0.0%,
O0/L2/K2 0.9%, O0/L2/K4 0.4%, O0/L4/K4 0.9%). The RNTI (0x5928, mod 4 = 0)
put the offset-0 pilot on DC. RFsim with `--carrier 24` and `--carrier 106`
(O0 with L4/K4, L4/K2, L1/K2; O2 with L4/K4): 100/100 for each case.
