/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#include "NR_MAC_gNB/nr_ptrs_control.h"
#include "NR_MAC_gNB/mac_proto.h"
#include "NR_MAC_gNB/mac_rrc_dl_handler.h"
#include "NR_MAC_COMMON/nr_mac_common.h"
#include "uper_decoder.h"

RAN_CONTEXT_t RC;
struct configmodule_interface_s *uniqCfg;
void exit_function(const char *file, const char *function, int line, const char *s, int assertion)
{
  abort();
}
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #c); exit(1); } } while (0)
#define NEW(p) ((p) = calloc_or_fail(1, sizeof(*(p))))

static NR_PTRS_DownlinkConfig_t *get_ptrs(NR_CellGroupConfig_t *cg)
{
  return cg->spCellConfig->spCellConfigDedicated->initialDownlinkBWP->pdsch_Config->choice.setup
      ->dmrs_DownlinkForPDSCH_MappingTypeA->choice.setup->phaseTrackingRS->choice.setup;
}

static int offset_of(NR_CellGroupConfig_t *cg)
{
  long *value = get_ptrs(cg)->resourceElementOffset;
  return value ? *value + 1 : 0;
}

/* A minimal, ASN.1-encodable cell group. Full modem initialization is not
 * needed to exercise production clone/encode/stage/commit operations. */
static NR_CellGroupConfig_t *fixture(void)
{
  NR_CellGroupConfig_t *cg;
  NEW(cg);
  NEW(cg->spCellConfig);
  NR_ServingCellConfig_t *sc = NEW(cg->spCellConfig->spCellConfigDedicated);
  NR_BWP_DownlinkDedicated_t *bwp = NEW(sc->initialDownlinkBWP);
  NEW(bwp->pdsch_Config);
  bwp->pdsch_Config->present = NR_SetupRelease_PDSCH_Config_PR_setup;
  NR_PDSCH_Config_t *pdsch = NEW(bwp->pdsch_Config->choice.setup);
  pdsch->resourceAllocation = NR_PDSCH_Config__resourceAllocation_resourceAllocationType1;
  pdsch->prb_BundlingType.present = NR_PDSCH_Config__prb_BundlingType_PR_staticBundling;
  NEW(pdsch->prb_BundlingType.choice.staticBundling);
  NEW(pdsch->dmrs_DownlinkForPDSCH_MappingTypeA);
  pdsch->dmrs_DownlinkForPDSCH_MappingTypeA->present = NR_SetupRelease_DMRS_DownlinkConfig_PR_setup;
  NR_DMRS_DownlinkConfig_t *dmrs = NEW(pdsch->dmrs_DownlinkForPDSCH_MappingTypeA->choice.setup);
  NEW(dmrs->phaseTrackingRS);
  dmrs->phaseTrackingRS->present = NR_SetupRelease_PTRS_DownlinkConfig_PR_setup;
  NR_PTRS_DownlinkConfig_t *p = NEW(dmrs->phaseTrackingRS->choice.setup);
  NEW(p->timeDensity);
  const long thresholds[] = {2, 4, 10};
  for (int i = 0; i < 3; ++i) {
    long *t = calloc_or_fail(1, sizeof(long));
    *t = thresholds[i];
    ASN_SEQUENCE_ADD(&p->timeDensity->list, t);
  }
  return cg;
}

int main(void)
{
  logInit();
  gNB_MAC_INST *mac = calloc_or_fail(1, sizeof(*mac));
  RC.nrmac = &mac;
  CHECK(pthread_mutex_init(&mac->sched_lock, NULL) == 0);
  mac->radio_config.pdsch_AntennaPorts = (nr_pdsch_AntennaPorts_t){.N1 = 1, .N2 = 1, .XP = 1};
  NR_UE_info_t *ue = calloc_or_fail(1, sizeof(*ue));
  mac->UE_info.connected_ue_list[0] = ue;
  ue->rnti = 0x1234;
  ue->CellGroup = fixture();
  ue->current_DL_BWP.dci_format = NR_DL_DCI_FORMAT_1_1;
  ue->UE_sched_ctrl.feedback_dl_harq.head = -1;
  ue->UE_sched_ctrl.retrans_dl_harq.head = -1;

  CHECK(!nr_cellgroup_set_ptrs_offset(NULL, 0, 0));
  CHECK(!nr_cellgroup_set_ptrs_offset(ue->CellGroup, 0, -1));
  CHECK(!nr_cellgroup_set_ptrs_offset(ue->CellGroup, 0, 4));
  CHECK(!nr_cellgroup_set_ptrs_offset(ue->CellGroup, 7, 1));
  CHECK(nr_mac_begin_ptrs_update(0xbeef, 1) < 0);
  mac->radio_config.pdsch_AntennaPorts.XP = 2;
  CHECK(nr_mac_begin_ptrs_update(ue->rnti, 1) < 0);
  mac->radio_config.pdsch_AntennaPorts.XP = 1;
  NR_PTRS_DownlinkConfig_t *p = get_ptrs(ue->CellGroup);
  *p->timeDensity->list.array[0] = 0;
  CHECK(nr_mac_begin_ptrs_update(ue->rnti, 1) < 0);
  CHECK(offset_of(ue->CellGroup) == 0 && ue->ptrsCellGroup == NULL);
  *p->timeDensity->list.array[0] = 2;

  CHECK(nr_mac_begin_ptrs_profile_update(ue->rnti, 0, 3, 2) < 0);
  CHECK(nr_mac_begin_ptrs_profile_update(ue->rnti, 0, 1, 3) < 0);
  CHECK(nr_mac_begin_ptrs_profile_update(ue->rnti, 0, 1, 0) < 0);
  CHECK(!ue->ptrsCellGroup && ue->ptrs_update_state == NR_PTRS_IDLE);

  /* Apply all 24 profiles through the production staging/encoding/commit
   * path, with default, 256-QAM and low-SE MCS tables. Check boundaries as
   * well as the MCS-0 transition on both sides of each reconfiguration. */
  const int spacings[] = {1, 2, 4};
  NR_PDSCH_Config_t *pdsch = ue->CellGroup->spCellConfig->spCellConfigDedicated->initialDownlinkBWP
      ->pdsch_Config->choice.setup;
  unsigned profiles = 0;
  for (int table = 0; table < 3; ++table) {
    free_and_zero(pdsch->mcs_Table);
    if (table) {
      NEW(pdsch->mcs_Table);
      *pdsch->mcs_Table = table == 1 ? NR_PDSCH_Config__mcs_Table_qam256 : NR_PDSCH_Config__mcs_Table_qam64LowSE;
    }
    for (int ti = 0; ti < 3; ++ti)
      for (int K = 2; K <= 4; K += 2)
        for (int off = 0; off < 4; ++off) {
          uint8_t old_k, old_l, port, power, old_off;
          CHECK(set_dl_ptrs_values(get_ptrs(ue->CellGroup), 24, 12, table,
                                  &old_k, &old_l, &port, &power, &old_off, 14));
          CHECK(nr_mac_begin_ptrs_profile_update(ue->rnti, off, spacings[ti], K) == 0);
          byte_array_t wire = {0};
          CHECK(nr_mac_poll_ptrs_update(ue->rnti, &wire) == 1);
          NR_CellGroupConfig_t *decoded = NULL;
          CHECK(uper_decode_complete(NULL, &asn_DEF_NR_CellGroupConfig, (void **)&decoded,
                                     wire.buf, wire.len).code == RC_OK);
          uint8_t k, l, re;
          CHECK(set_dl_ptrs_values(get_ptrs(ue->CellGroup), 24, 12, table,
                                  &k, &l, &port, &power, &re, 14));
          CHECK(k == old_k && l == old_l && re == old_off); /* not applied before acknowledgment */
          CHECK(!set_dl_ptrs_values(get_ptrs(decoded), 24, 0, table, &k, &l, &port, &power, &re, 14));
          CHECK(!set_dl_ptrs_values(get_ptrs(ue->CellGroup), 24, 0, table, &k, &l, &port, &power, &re, 14));
          const int mcsi[] = {2, 12, table == 1 ? 27 : 28};
          const int rbsi[] = {3, 24, 275};
          for (int m = 0; m < 3; ++m)
            for (int r = 0; r < 3; ++r) {
              CHECK(set_dl_ptrs_values(get_ptrs(decoded), rbsi[r], mcsi[m], table,
                                      &k, &l, &port, &power, &re, 14));
              CHECK(k == K && (1U << l) == spacings[ti] && re == off);
            }
          CHECK(!set_dl_ptrs_values(get_ptrs(decoded), 24, 1, table, &k, &l, &port, &power, &re, 14));
          CHECK(nr_mac_finish_ptrs_update(ue->rnti, true));
          CHECK(set_dl_ptrs_values(get_ptrs(ue->CellGroup), 24, 12, table,
                                  &k, &l, &port, &power, &re, 14));
          CHECK(k == K && (1U << l) == spacings[ti] && re == off);
          ASN_STRUCT_FREE(asn_DEF_NR_CellGroupConfig, decoded);
          free_byte_array(wire);
          ++profiles;
        }
  }
  free_and_zero(pdsch->mcs_Table);

  /* All four transitions, including explicit offset11 -> absent offset00. */
  const int sequence[] = {1, 2, 3, 0};
  for (int i = 0; i < 4; ++i) {
    int previous = offset_of(ue->CellGroup);
    CHECK(nr_mac_begin_ptrs_update(ue->rnti, sequence[i]) == 0);
    CHECK(nr_mac_begin_ptrs_update(ue->rnti, 2) < 0); /* overlapping request */
    CHECK(ue->ptrs_update_state == NR_PTRS_DRAINING);
    CHECK(offset_of(ue->CellGroup) == previous);
    CHECK(offset_of(ue->ptrsCellGroup) == sequence[i]);
    ue->UE_sched_ctrl.feedback_dl_harq.head = 0;
    byte_array_t encoded = {0};
    CHECK(nr_mac_poll_ptrs_update(ue->rnti, &encoded) == 0 && !encoded.buf);
    ue->UE_sched_ctrl.feedback_dl_harq.head = -1;
    ue->UE_sched_ctrl.retrans_dl_harq.head = 0;
    CHECK(nr_mac_poll_ptrs_update(ue->rnti, &encoded) == 0);
    ue->UE_sched_ctrl.retrans_dl_harq.head = -1;
    CHECK(nr_mac_poll_ptrs_update(ue->rnti, &encoded) == 1);
    CHECK(ue->ptrs_update_state == NR_PTRS_WAIT_COMPLETE);
    NR_CellGroupConfig_t *received = NULL;
    CHECK(uper_decode_complete(NULL, &asn_DEF_NR_CellGroupConfig, (void **)&received,
                               encoded.buf, encoded.len).code == RC_OK);
    CHECK(offset_of(received) == sequence[i]);
    /* Both old and decoded-new configurations suppress PT-RS at MCS 0. */
    uint8_t k, l, port, power, offset;
    CHECK(!set_dl_ptrs_values(get_ptrs(ue->CellGroup), 24, 0, 0, &k, &l, &port, &power, &offset, 14));
    CHECK(!set_dl_ptrs_values(get_ptrs(received), 24, 0, 0, &k, &l, &port, &power, &offset, 14));
    CHECK(offset_of(ue->CellGroup) == previous);
    CHECK(nr_mac_finish_ptrs_update(ue->rnti, true));
    CHECK(ue->ptrs_update_state == NR_PTRS_IDLE && !ue->ptrsCellGroup);
    CHECK(offset_of(ue->CellGroup) == sequence[i]);
    CHECK(!nr_mac_finish_ptrs_update(ue->rnti, true)); /* duplicate completion */
    ASN_STRUCT_FREE(asn_DEF_NR_CellGroupConfig, received);
    free_byte_array(encoded);
  }
  CHECK(nr_mac_begin_ptrs_update(ue->rnti, 3) == 0);
  CHECK(nr_mac_finish_ptrs_update(ue->rnti, false)); /* pre-send cancellation */
  CHECK(offset_of(ue->CellGroup) == 0 && ue->ptrs_update_state == NR_PTRS_IDLE);
  CHECK(nr_mac_begin_ptrs_update(ue->rnti, 3) == 0);
  byte_array_t encoded = {0};
  CHECK(nr_mac_poll_ptrs_update(ue->rnti, &encoded) == 1);
  ue->current_DL_BWP.bwp_id = 1; /* conflicting state must never commit */
  CHECK(!nr_mac_finish_ptrs_update(ue->rnti, true));
  CHECK(offset_of(ue->CellGroup) == 0 && ue->ptrs_update_state == NR_PTRS_WAIT_COMPLETE);
  CHECK(nr_mac_finish_ptrs_update(ue->rnti, false));
  free_byte_array(encoded);
  ASN_STRUCT_FREE(asn_DEF_NR_CellGroupConfig, ue->CellGroup);
  free(ue);
  pthread_mutex_destroy(&mac->sched_lock);
  free(mac);
  puts("PASS: four encoded offsets, HARQ drain, deferred activation, overlap/rejection and cancellation");
  printf("PASS: %u staged/encoded/applied profiles (24 for each of 3 MCS tables), bandwidth and MCS boundaries\n", profiles);
}
