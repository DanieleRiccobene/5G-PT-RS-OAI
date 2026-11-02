<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# Downlink PT-RS RFsim results — 2026-10-20

All 24 combinations passed after correcting PT-RS phase normalization:
**2,400 measured scheduled transport-block decode attempts, zero CRC failures.**
Each case discards 20 warmup attempts and measures the following 100.
Both TX and RX PHY logs confirm the requested L, K, offset, and physical kRE.
The no-PT-RS control also passed 100/100 measured attempts.

## Conditions

- Local gNB and OAI UE, RFsim PHY-test mode, fresh processes per case.
- 106-RB carrier, numerology 1; 24 scheduled downlink RBs; MCS 12;
  one layer; DM-RS type 1; associated port 1000.
- Default direct RFsim connection, no channel model/noise/jammer added.
- SRS disabled and min_rxtxtime=6 for the test fixture.
- This matrix predates the runtime control implementation; startup RRC
  configuration was regenerated for each case.
- PHY generated-data CRC test only. Unprivileged TUN setup errors do not
  establish any IP/user-plane connectivity, which was not tested.

## Runtime-control validation — 2026-10-20

After adding runtime offset control:

- gNB, OAI UE, and telnet modules built successfully.
- `test_nr_ptrs_control` passed: ASN.1 round trips for offsets 1, 2, 3, 0,
  HARQ draining, deferred activation, rejection of overlapping/unsupported
  requests, and cancellation. These exercise the production MAC functions.
- `test_nr_dl_ptrs` passed all 48 mapping cases and estimator regressions.
- A running RFsim gNB accepted the new telnet command, rejected offset 4,
  and rejected RRC updates in PHY-test mode as intended. The Python client
  correctly reported this rejection.
- The L1/K2/O0 RFsim regression passed **100/100** measured CRC decodes,
  with actual TX/RX PT-RS traces. Artifacts:
  `build/ptrs-rfsim/runtime-regression/` and `build/ptrs-rfsim/runtime-cli/`.

This does not establish successful runtime reconfiguration with a commercial
phone. That requires an attached SA phone and the procedure in `NR_PTRS.md`.

## Combined spacing profiles

The runtime command now accepts `UE-ID offset L K`, where L=1/2/4 symbols
and K=2/4 RBs. The offset-only syntax remains supported. The offset-only
procedure has since completed with the commercial phone; combined spacing
reconfiguration has not yet been verified on that phone.

- `test_nr_ptrs_control`: all 72 production stage/encode/apply cases passed
  (24 profiles for each of the default, 256-QAM and low-SE MCS tables),
  including boundary grants and MCS-0 suppression during the transition.
- `test_nr_dl_ptrs`: 48 mapping combinations and estimator regressions passed.
- `test_ptrs_client.py`: four CLI/log-monitoring tests passed, including
  rejection of an offset-only completion for a requested density change.
- Real telnet parser: all 24 extended commands and the legacy command
  accepted for queuing; seven invalid forms rejected. The Python profile
  request reached RRC, which correctly rejected PHY-test mode.
- `--runtime-profiles` RFsim matrix: all 24 startup profiles passed,
  **2,400/2,400 measured decode attempts**, with requested TX/RX L/K/offset
  traces. Each case uses 20 warmup attempts followed by 100 measured attempts,
  MCS 12, 24 RBs, single-layer DM-RS type 1, and no added interference.

Artifacts: `build/ptrs-rfsim/runtime-density-profiles/` and
`build/ptrs-rfsim/runtime-density-command/`. The RFsim matrix restarts each
pair and does not establish successful live RRC density reconfiguration.

## Defect found by integration testing

The initial matrix had decoding errors in every case despite correct offset
mapping. A targeted estimator test reproduced a zero-phase correction of
`-32768 + j0`: normalization scaled +1 to 32768, outside signed int16 range.
Scaling by `INT16_MAX` fixes that sign flip; zero pilot energy now yields a
unity correction instead of division by zero. The regression test verifies
these cases in addition to the existing 48 mapping cases.

## Measured results

Offsets O0..O3 correspond to config values -1, 0, 1, 2.
Errors are counted over 100 measured attempts per row, including retransmissions.

| Case | Errors before fix | Errors after fix | Result |
|---|---:|---:|---|
| L1-K2-O0 | 38 | 0 | PASS |
| L1-K2-O1 | 27 | 0 | PASS |
| L1-K2-O2 | 33 | 0 | PASS |
| L1-K2-O3 | 33 | 0 | PASS |
| L1-K4-O0 | 66 | 0 | PASS |
| L1-K4-O1 | 69 | 0 | PASS |
| L1-K4-O2 | 63 | 0 | PASS |
| L1-K4-O3 | 50 | 0 | PASS |
| L2-K2-O0 | 32 | 0 | PASS |
| L2-K2-O1 | 29 | 0 | PASS |
| L2-K2-O2 | 38 | 0 | PASS |
| L2-K2-O3 | 22 | 0 | PASS |
| L2-K4-O0 | 51 | 0 | PASS |
| L2-K4-O1 | 60 | 0 | PASS |
| L2-K4-O2 | 59 | 0 | PASS |
| L2-K4-O3 | 44 | 0 | PASS |
| L4-K2-O0 | 25 | 0 | PASS |
| L4-K2-O1 | 14 | 0 | PASS |
| L4-K2-O2 | 32 | 0 | PASS |
| L4-K2-O3 | 20 | 0 | PASS |
| L4-K4-O0 | 42 | 0 | PASS |
| L4-K4-O1 | 52 | 0 | PASS |
| L4-K4-O2 | 54 | 0 | PASS |
| L4-K4-O3 | 42 | 0 | PASS |

## Reproduction and evidence

See [NR_PTRS.md](NR_PTRS.md#rfsim-integration-matrix) for the command and configuration.
The harness is [run_rfsim_matrix.py](../tests/nr-ptrs/run_rfsim_matrix.py).

Local artifacts (build outputs, not tracked source):

- [Initial matrix](../build/ptrs-rfsim/matrix-initial/summary.json)
- [Final matrix](../build/ptrs-rfsim/matrix-fixed/summary.json)
- [CSV comparison](../build/ptrs-rfsim/matrix-fixed/results.csv)
- [Binary hashes and test settings](../build/ptrs-rfsim/matrix-fixed/metadata.json)
- [No-PT-RS control](../build/ptrs-rfsim/baseline-final/summary.json)

Each case directory contains its exact commands, config, RRC files, and full
modem logs. This establishes decoding for the tested clean-channel setup,
not hardware interoperability, multi-layer operation, DM-RS type 2 over RFsim,
or interference/jammer resilience.
