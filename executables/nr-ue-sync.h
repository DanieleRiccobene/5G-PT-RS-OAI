/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#ifndef NR_UE_SYNC_H
#define NR_UE_SYNC_H

#include <stdint.h>

typedef struct {
  uint64_t dl_frequency_hz;
  uint64_t ul_frequency_hz;
  int ssb_start_subcarrier;
} nr_ue_sync_target_t;

/* MAC reset before SIB1 can supply an empty carrier/SSB configuration.
 * Zero Point A means there is no new cell configuration, not a 0-Hz carrier.
 * Retain the acquisition target in that case so recovery can find the cell.
 */
static inline nr_ue_sync_target_t nr_ue_resolve_sync_target(nr_ue_sync_target_t current,
                                                          uint32_t dl_point_a_khz,
                                                          uint32_t ul_point_a_khz,
                                                          uint64_t dl_bandwidth_khz,
                                                          uint64_t ul_bandwidth_khz,
                                                          int configured_ssb_start)
{
  if (dl_point_a_khz == 0)
    return current;

  current.dl_frequency_hz = (dl_point_a_khz + dl_bandwidth_khz / 2) * 1000;
  if (ul_point_a_khz != 0)
    current.ul_frequency_hz = (ul_point_a_khz + ul_bandwidth_khz / 2) * 1000;
  current.ssb_start_subcarrier = configured_ssb_start;
  return current;
}

#endif
