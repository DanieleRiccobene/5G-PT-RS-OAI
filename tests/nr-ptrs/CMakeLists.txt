# SPDX-License-Identifier: LicenseRef-CSSL-1.0
# Compile the production mapping code with section GC to isolate this regression
# from unrelated MAC procedures and their modem runtime dependencies.
add_executable(test_nr_dl_ptrs
  test_nr_dl_ptrs.c
  ${OPENAIR2_DIR}/LAYER2/NR_MAC_COMMON/nr_mac_common.c
  ${OPENAIR1_DIR}/PHY/NR_REFSIG/ptrs_nr.c
  ${OPENAIR1_DIR}/PHY/NR_REFSIG/nr_dmrs_rx.c)
target_compile_options(test_nr_dl_ptrs PRIVATE -ffunction-sections -fdata-sections)
target_link_options(test_nr_dl_ptrs PRIVATE -Wl,--gc-sections -Wl,--no-export-dynamic)
target_link_libraries(test_nr_dl_ptrs PRIVATE minimal_lib asn1_nr_rrc_hdrs asn1_lte_rrc_hdrs m)
add_test(NAME test_nr_dl_ptrs COMMAND test_nr_dl_ptrs)
add_executable(test_nr_ptrs_llr_alignment
  test_nr_ptrs_llr_alignment.c
  ${OPENAIR1_DIR}/PHY/nr_phy_common/src/nr_phy_common.c)
target_include_directories(test_nr_ptrs_llr_alignment PRIVATE ${OPENAIR1_DIR}/PHY/nr_phy_common/inc)
target_compile_options(test_nr_ptrs_llr_alignment PRIVATE -ffunction-sections -fdata-sections)
target_link_options(test_nr_ptrs_llr_alignment PRIVATE -Wl,--gc-sections -Wl,--no-export-dynamic)
target_link_libraries(test_nr_ptrs_llr_alignment PRIVATE minimal_lib m)
add_test(NAME test_nr_ptrs_llr_alignment COMMAND test_nr_ptrs_llr_alignment)
add_executable(test_nr_ptrs_control
  test_nr_ptrs_control.c
  ${OPENAIR2_DIR}/LAYER2/NR_MAC_gNB/nr_ptrs_control.c
  ${OPENAIR2_DIR}/LAYER2/NR_MAC_gNB/mac_rrc_dl_handler.c
  ${OPENAIR2_DIR}/LAYER2/NR_MAC_gNB/gNB_scheduler_primitives.c
  ${OPENAIR2_DIR}/LAYER2/NR_MAC_COMMON/nr_mac_common.c)
target_compile_options(test_nr_ptrs_control PRIVATE -ffunction-sections -fdata-sections)
target_link_options(test_nr_ptrs_control PRIVATE -Wl,--gc-sections -Wl,--no-export-dynamic)
target_link_libraries(test_nr_ptrs_control PRIVATE minimal_lib asn1_nr_rrc asn1_lte_rrc_hdrs asn1_f1ap ds nr_common m)
add_test(NAME test_nr_ptrs_control COMMAND test_nr_ptrs_control)
if(TARGET tests)
  add_dependencies(tests test_nr_dl_ptrs test_nr_ptrs_control test_nr_ptrs_llr_alignment)
endif()
