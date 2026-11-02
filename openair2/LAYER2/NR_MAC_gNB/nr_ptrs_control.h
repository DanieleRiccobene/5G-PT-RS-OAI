/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#ifndef NR_PTRS_CONTROL_H
#define NR_PTRS_CONTROL_H

#include "NR_CellGroupConfig.h"
#include "common/utils/ds/byte_array.h"

/* Offset is the on-air choice 0..3, not the configuration-file enum -1..2.
 * Only already configured, single-port DL PT-RS is changed. */
bool nr_cellgroup_set_ptrs_offset(NR_CellGroupConfig_t *cg, int bwp_id, int offset);
/* L=1/2/4 symbols, K=2/4 RBs. Both zero preserves existing densities. */
bool nr_cellgroup_set_ptrs_profile(NR_CellGroupConfig_t *cg, int bwp_id, int offset, int L, int K);
int nr_mac_begin_ptrs_update(unsigned rnti, int offset);
int nr_mac_begin_ptrs_profile_update(unsigned rnti, int offset, int L, int K);
/* 0: draining HARQ, 1: ready (caller owns encoded), -1: cancelled/invalid UE. */
int nr_mac_poll_ptrs_update(unsigned rnti, byte_array_t *encoded);
bool nr_mac_finish_ptrs_update(unsigned rnti, bool apply);

#endif
