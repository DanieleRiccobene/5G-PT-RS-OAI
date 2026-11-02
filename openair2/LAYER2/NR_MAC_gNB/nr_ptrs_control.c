/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#include "nr_ptrs_control.h"
#include "mac_proto.h"
#include "mac_rrc_dl_handler.h"
#include "uper_encoder.h"

bool nr_cellgroup_set_ptrs_offset(NR_CellGroupConfig_t *cg, int bwp_id, int offset)
{
  return nr_cellgroup_set_ptrs_profile(cg, bwp_id, offset, 0, 0);
}

bool nr_cellgroup_set_ptrs_profile(NR_CellGroupConfig_t *cg, int bwp_id, int offset, int L, int K)
{
  if (!((L == 0 && K == 0) || ((L == 1 || L == 2 || L == 4) && (K == 2 || K == 4))))
    return false;
  if (!cg || offset < 0 || offset > 3 || !cg->spCellConfig || !cg->spCellConfig->spCellConfigDedicated)
    return false;
  NR_ServingCellConfig_t *sc = cg->spCellConfig->spCellConfigDedicated;
  NR_BWP_DownlinkDedicated_t *bwp = bwp_id == 0 ? sc->initialDownlinkBWP : NULL;
  if (bwp_id > 0 && sc->downlinkBWP_ToAddModList)
    for (int i = 0; i < sc->downlinkBWP_ToAddModList->list.count; ++i) {
      NR_BWP_Downlink_t *candidate = sc->downlinkBWP_ToAddModList->list.array[i];
      if (candidate->bwp_Id == bwp_id)
        bwp = candidate->bwp_Dedicated;
    }
  if (!bwp || !bwp->pdsch_Config || bwp->pdsch_Config->present != NR_SetupRelease_PDSCH_Config_PR_setup)
    return false;
  NR_PDSCH_Config_t *pdsch = bwp->pdsch_Config->choice.setup;
  /* TS 38.214 5.1.6.3: upper MCS threshold is 28 for 256-QAM,
   * 29 for the default and low-SE tables. Equal thresholds disable rows. */
  const long upper = pdsch->mcs_Table && *pdsch->mcs_Table == NR_PDSCH_Config__mcs_Table_qam256 ? 28 : 29;
  NR_SetupRelease_DMRS_DownlinkConfig_t *dmrs[] = {
      pdsch->dmrs_DownlinkForPDSCH_MappingTypeA, pdsch->dmrs_DownlinkForPDSCH_MappingTypeB};
  NR_PTRS_DownlinkConfig_t *ptrs[2] = {0};
  int count = 0;
  /* Validate everything before modifying anything. A positive first MCS
   * threshold gives both receiver and transmitter a PT-RS-free MCS 0 while
   * the new offset is being delivered, regardless of when the UE applies it. */
  for (int i = 0; i < 2; ++i) {
    if (!dmrs[i] || dmrs[i]->present != NR_SetupRelease_DMRS_DownlinkConfig_PR_setup)
      continue;
    NR_SetupRelease_PTRS_DownlinkConfig_t *setup = dmrs[i]->choice.setup->phaseTrackingRS;
    if (!setup)
      continue;
    if (setup->present != NR_SetupRelease_PTRS_DownlinkConfig_PR_setup || !setup->choice.setup)
      return false;
    NR_PTRS_DownlinkConfig_t *p = setup->choice.setup;
    if (!p->timeDensity || p->timeDensity->list.count != 3 || *p->timeDensity->list.array[0] <= 0)
      return false;
    if (K && p->frequencyDensity && p->frequencyDensity->list.count != 2)
      return false;
    if (p->ext1 && p->ext1->maxNrofPorts_r16
        && *p->ext1->maxNrofPorts_r16 != NR_PTRS_DownlinkConfig__ext1__maxNrofPorts_r16_n1)
      return false;
    ptrs[count++] = p;
  }
  if (count == 0)
    return false;
  for (int i = 0; i < count; ++i) {
    if (L) {
      /* Keep pilots absent below MCS 2 so both configurations permit the
       * existing MCS-0 transition. Select one spacing for eligible grants. */
      *ptrs[i]->timeDensity->list.array[0] = 2;
      *ptrs[i]->timeDensity->list.array[1] = L == 4 ? upper : 2;
      *ptrs[i]->timeDensity->list.array[2] = L == 1 ? 2 : upper;
      if (!ptrs[i]->frequencyDensity) {
        ptrs[i]->frequencyDensity = calloc_or_fail(1, sizeof(*ptrs[i]->frequencyDensity));
        for (int j = 0; j < 2; ++j) {
          long *value = calloc_or_fail(1, sizeof(*value));
          ASN_SEQUENCE_ADD(&ptrs[i]->frequencyDensity->list, value);
        }
      }
      *ptrs[i]->frequencyDensity->list.array[0] = 1;
      /* NR PDSCH has at most 275 RBs. 276 selects K=2 for every eligible
       * allocation; equal thresholds 1,1 select K=4. */
      *ptrs[i]->frequencyDensity->list.array[1] = K == 2 ? 276 : 1;
    }
    free_and_zero(ptrs[i]->resourceElementOffset);
    if (offset > 0) {
      ptrs[i]->resourceElementOffset = calloc_or_fail(1, sizeof(long));
      *ptrs[i]->resourceElementOffset = offset - 1;
    }
  }
  return true;
}

int nr_mac_begin_ptrs_update(unsigned rnti, int offset)
{
  return nr_mac_begin_ptrs_profile_update(rnti, offset, 0, 0);
}

int nr_mac_begin_ptrs_profile_update(unsigned rnti, int offset, int L, int K)
{
  if (!RC.nrmac || !RC.nrmac[0])
    return -1;
  gNB_MAC_INST *mac = RC.nrmac[0];
  NR_SCHED_LOCK(&mac->sched_lock);
  NR_UE_info_t *ue = find_nr_UE(&mac->UE_info, rnti);
  int ret = -1;
  const nr_pdsch_AntennaPorts_t *ports = &mac->radio_config.pdsch_AntennaPorts;
  if (!ue || !ue->CellGroup || ue->ptrs_update_state || ue->reconfigCellGroup || ue->reestablish_rlc || ue->ra
      || !nr_mac_ue_is_active(ue) || ue->current_DL_BWP.dci_format != NR_DL_DCI_FORMAT_1_1
      || ports->N1 * ports->N2 * ports->XP != 1)
    goto out;
  NR_CellGroupConfig_t *copy = clone_CellGroupConfig(ue->CellGroup);
  if (!nr_cellgroup_set_ptrs_profile(copy, ue->current_DL_BWP.bwp_id, offset, L, K)) {
    ASN_STRUCT_FREE(asn_DEF_NR_CellGroupConfig, copy);
    goto out;
  }
  ue->ptrsCellGroup = copy;
  ue->ptrs_update_bwp = ue->current_DL_BWP.bwp_id;
  ue->ptrs_update_offset = offset;
  ue->ptrs_update_time_spacing = L;
  ue->ptrs_update_freq_spacing = K;
  ue->ptrs_update_state = NR_PTRS_DRAINING;
  ret = 0;
out:
  NR_SCHED_UNLOCK(&mac->sched_lock);
  return ret;
}

int nr_mac_poll_ptrs_update(unsigned rnti, byte_array_t *encoded)
{
  gNB_MAC_INST *mac = RC.nrmac[0];
  NR_SCHED_LOCK(&mac->sched_lock);
  NR_UE_info_t *ue = find_nr_UE(&mac->UE_info, rnti);
  int ret = -1;
  if (!ue || ue->ptrs_update_state != NR_PTRS_DRAINING || !ue->ptrsCellGroup
      || ue->reconfigCellGroup || ue->reestablish_rlc || ue->ra
      || ue->current_DL_BWP.bwp_id != ue->ptrs_update_bwp)
    goto out;
  if (ue->UE_sched_ctrl.feedback_dl_harq.head >= 0 || ue->UE_sched_ctrl.retrans_dl_harq.head >= 0) {
    ret = 0;
    goto out;
  }
  void *buf = NULL;
  ssize_t len = uper_encode_to_new_buffer(&asn_DEF_NR_CellGroupConfig, NULL, ue->ptrsCellGroup, &buf);
  if (len <= 0) {
    free(buf);
    goto out;
  }
  *encoded = (byte_array_t){.buf = buf, .len = len};
  ue->ptrs_update_state = NR_PTRS_WAIT_COMPLETE;
  ret = 1;
out:
  NR_SCHED_UNLOCK(&mac->sched_lock);
  return ret;
}

bool nr_mac_finish_ptrs_update(unsigned rnti, bool apply)
{
  gNB_MAC_INST *mac = RC.nrmac[0];
  NR_SCHED_LOCK(&mac->sched_lock);
  NR_UE_info_t *ue = find_nr_UE(&mac->UE_info, rnti);
  bool ok = false;
  if (ue && ue->ptrs_update_state) {
    ok = !apply || (ue->ptrs_update_state == NR_PTRS_WAIT_COMPLETE
                   && ue->current_DL_BWP.bwp_id == ue->ptrs_update_bwp
                   && nr_cellgroup_set_ptrs_profile(ue->CellGroup, ue->ptrs_update_bwp, ue->ptrs_update_offset,
                                                    ue->ptrs_update_time_spacing, ue->ptrs_update_freq_spacing));
    /* Keep low MCS on failed application: the RRC caller releases the UE. */
    if (ok)
      ue->ptrs_update_state = NR_PTRS_IDLE;
    ASN_STRUCT_FREE(asn_DEF_NR_CellGroupConfig, ue->ptrsCellGroup);
    ue->ptrsCellGroup = NULL;
  }
  NR_SCHED_UNLOCK(&mac->sched_lock);
  return ok;
}
