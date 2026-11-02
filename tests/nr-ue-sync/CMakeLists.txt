# SPDX-License-Identifier: LicenseRef-CSSL-1.0
add_executable(test_nr_ue_sync_target test_nr_ue_sync_target.c)
target_include_directories(test_nr_ue_sync_target PRIVATE ${PROJECT_SOURCE_DIR})
add_test(NAME test_nr_ue_sync_target COMMAND test_nr_ue_sync_target)
if(TARGET tests)
  add_dependencies(tests test_nr_ue_sync_target)
endif()
