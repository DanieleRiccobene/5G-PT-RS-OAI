/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#include <stdio.h>
#include <stdlib.h>
#include "executables/nr-ue-sync.h"

static void check(nr_ue_sync_target_t actual, uint64_t dl, uint64_t ul, int ssb)
{
  if (actual.dl_frequency_hz != dl || actual.ul_frequency_hz != ul || actual.ssb_start_subcarrier != ssb) {
    fprintf(stderr, "Unexpected sync target: DL %llu UL %llu SSB %d\n",
            (unsigned long long)actual.dl_frequency_hz,
            (unsigned long long)actual.ul_frequency_hz, actual.ssb_start_subcarrier);
    exit(EXIT_FAILURE);
  }
}

int main(void)
{
  const nr_ue_sync_target_t initial = {3619200000ULL, 3619200000ULL, 516};
  // Recorded failure: reset before SIB1 must not select 19.08 MHz / SSB 0.
  check(nr_ue_resolve_sync_target(initial, 0, 0, 38160, 38160, 0),
        3619200000ULL, 3619200000ULL, 516);
  // Valid TDD Point A reproduces the configured center frequency.
  check(nr_ue_resolve_sync_target(initial, 3600120, 3600120, 38160, 38160, 516),
        3619200000ULL, 3619200000ULL, 516);
  // A real cell change must still update carrier and permit SSB subcarrier 0.
  check(nr_ue_resolve_sync_target(initial, 3700120, 3700120, 38160, 38160, 0),
        3719200000ULL, 3719200000ULL, 0);
  // Missing UL Point A must not synthesize an invalid UL center frequency.
  check(nr_ue_resolve_sync_target(initial, 3700120, 0, 38160, 38160, 120),
        3719200000ULL, 3619200000ULL, 120);
  // FDD with unequal bandwidths preserves separate DL/UL center calculations.
  check(nr_ue_resolve_sync_target(initial, 2100000, 1900000, 18000, 9000, 48),
        2109000000ULL, 1904500000ULL, 48);
  puts("PASS: reset recovery, TDD, cell change, missing UL and FDD sync targets");
  return EXIT_SUCCESS;
}
