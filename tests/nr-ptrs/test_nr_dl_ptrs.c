/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#include <stdio.h>
#include <stdlib.h>
#include "NR_MAC_COMMON/nr_mac_common.h"
#include "PHY/TOOLS/tools_defs.h"
#include "PHY/NR_REFSIG/ptrs_nr.h"

struct configmodule_interface_s *uniqCfg = NULL;
void exit_function(const char *file, const char *function, int line, const char *s, int assertion)
{
  abort();
}
#define CHECK(c) do { if (!(c)) { fprintf(stderr, "FAIL line %d: %s\n", __LINE__, #c); exit(1); } } while (0)

int main(void)
{
  logInit();
  NR_PTRS_DownlinkConfig_t cfg = {0};
  long freq_values[] = {1, 25};
  long time_values[] = {2, 4, 10};
  long *freq_array[] = {&freq_values[0], &freq_values[1]};
  long *time_array[] = {&time_values[0], &time_values[1], &time_values[2]};
  __typeof__(*cfg.frequencyDensity) freq = {0};
  __typeof__(*cfg.timeDensity) time = {0};
  freq.list.count = 2;
  freq.list.array = freq_array;
  time.list.count = 3;
  time.list.array = time_array;
  cfg.frequencyDensity = &freq;
  cfg.timeDensity = &time;
  long ratio = 0;
  cfg.epre_Ratio = &ratio;
  const int mcs[] = {12, 6, 3}; // spacings 1, 2, 4
  const uint16_t symbol_masks[] = {0x3ffb, 0x1551, 0x0441}; // DM-RS at symbol 2
  const uint8_t expected_re[2][4] = {{0, 2, 6, 8}, {0, 1, 6, 7}};
  unsigned combinations = 0;
  for (int type = 0; type < 2; ++type)
    for (int l = 0; l < 3; ++l)
      for (int k = 2; k <= 4; k += 2)
        for (long offset = -1; offset <= 2; ++offset) {
          cfg.resourceElementOffset = offset < 0 ? NULL : &offset;
          freq_values[1] = k == 2 ? 25 : 24;
          uint8_t K, L, port, power, re;
          CHECK(set_dl_ptrs_values(&cfg, 24, mcs[l], 0, &K, &L, &port, &power, &re, 14));
          CHECK(K == k && L == l && port == 1 && power == 0 && re == offset + 1);
          const uint8_t sc = nr_dl_ptrs_k_re_ref(re, type, port);
          CHECK(sc == expected_re[type][offset + 1]);
          uint16_t mask = 0;
          set_ptrs_symb_idx(&mask, 14, 0, 1 << L, 1 << 2);
          CHECK(mask == symbol_masks[l]);
          // Compare every RE with an independent expected grid, including FFT wraparound.
          for (int start = 0; start <= 2024; start += 2024)
            for (int i = 0; i < 24 * 12; ++i) {
              bool expected = (i / 12) % k == 0 && i % 12 == expected_re[type][offset + 1];
              CHECK(is_ptrs_subcarrier((start + i) % 2048, 0x1234, K, 24, sc, start, 2048) == expected);
            }
          ++combinations;
        }
  uint8_t K, L, port, power, re;
  cfg = (NR_PTRS_DownlinkConfig_t){0};
  CHECK(set_dl_ptrs_values(&cfg, 24, 12, 0, &K, &L, &port, &power, &re, 14));
  CHECK(K == 2 && L == 0 && port == 1 && power == 0 && re == 0);
  ratio = 3;
  cfg.epre_Ratio = &ratio;
  CHECK(set_dl_ptrs_values(&cfg, 24, 12, 0, &K, &L, &port, &power, &re, 14));
  CHECK(power == 3 && port == 1 && re == 0);
  long bad_offset = 3;
  cfg.resourceElementOffset = &bad_offset;
  CHECK(!set_dl_ptrs_values(&cfg, 24, 12, 0, &K, &L, &port, &power, &re, 14));
  cfg.resourceElementOffset = NULL;
  cfg.frequencyDensity = &freq;
  cfg.timeDensity = &time;
  CHECK(!set_dl_ptrs_values(&cfg, 24, 1, 0, &K, &L, &port, &power, &re, 14));
  CHECK(!set_dl_ptrs_values(&cfg, 24, 3, 0, &K, &L, &port, &power, &re, 4));
  CHECK(!set_dl_ptrs_values(&cfg, 24, 6, 0, &K, &L, &port, &power, &re, 2));
  // Perfect, zero-phase QPSK pilots must yield a positive-real correction.
  // +32768 wraps to -32768 in int16_t and would rotate data by pi.
  uint32_t gold[1] = {0};
  c16_t samples[24 * 12];
  for (int i = 0; i < 24 * 12; ++i)
    samples[i] = (c16_t){1000, 1000};
  int16_t phase[2] = {0};
  int32_t n_ptrs = 0;
  nr_ptrs_cpe_estimation(2, 0, 24, 0x1234, 2048, -1, samples, gold, phase, &n_ptrs);
  printf("Zero-phase PT-RS correction: %d + j%d\n", phase[0], phase[1]);
  CHECK(n_ptrs == 12 && phase[0] == INT16_MAX && phase[1] == 0);
  memset(samples, 0, sizeof(samples));
  nr_ptrs_cpe_estimation(2, 0, 24, 0x1234, 2048, -1, samples, gold, phase, &n_ptrs);
  CHECK(phase[0] == INT16_MAX && phase[1] == 0);
  // 24-PRB carrier, 512-point FFT: FFT bin 0 is carrier subcarrier 144 (RB 12, subcarrier 0).
  freq_alloc_bitmap_t alloc = {.first_rb = 0, .last_rb = 23, .num_rbs = 24, .bitmap = {0xffffff}};
  CHECK(nr_ptrs_dc_re(512, 512 - 144, 0, &alloc) == 144);
  alloc.bitmap[0] &= ~(1u << 5); // RB 5 not allocated: RB 12 is the 12th extracted RB
  CHECK(nr_ptrs_dc_re(512, 512 - 144, 0, &alloc) == 132);
  alloc = (freq_alloc_bitmap_t){.first_rb = 13, .last_rb = 23, .num_rbs = 11, .bitmap = {0xffe000}};
  CHECK(nr_ptrs_dc_re(512, 512 - 144, 0, &alloc) == -1);
  // With K=4 and RNTI 0x1234, offset00 places a pilot on RB 12 subcarrier 0, i.e. on DC.
  for (int i = 0; i < 24 * 12; ++i)
    samples[i] = (c16_t){1000, 1000};
  samples[144] = (c16_t){-30000, 5000};
  nr_ptrs_cpe_estimation(4, 0, 24, 0x1234, 512, -1, samples, gold, phase, &n_ptrs);
  CHECK(n_ptrs == 6 && phase[1] != 0);
  for (int i = 0; i < 24 * 12; ++i)
    samples[i] = (c16_t){1000, 1000};
  samples[144] = (c16_t){-30000, 5000};
  nr_ptrs_cpe_estimation(4, 0, 24, 0x1234, 512, 144, samples, gold, phase, &n_ptrs);
  printf("PT-RS correction with corrupted DC pilot excluded: %d + j%d\n", phase[0], phase[1]);
  CHECK(n_ptrs == 6 && phase[0] == INT16_MAX && phase[1] == 0);
  printf("PASS: %u combinations (24 per DM-RS type), default/invalid settings and short-allocation exclusions\n", combinations);
  logTerm();
  return 0;
}
