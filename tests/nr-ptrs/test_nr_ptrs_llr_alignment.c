/* SPDX-License-Identifier: LicenseRef-CSSL-1.0 */
#include "nr_phy_common.h"
#include <stdio.h>
#include <stdlib.h>

int main(void)
{
  /* Removing PT-RS leaves symbol strides that need not be 16-byte aligned.
   * Exercise vector blocks, four-RE blocks and scalar tails at each valid
   * 16-QAM symbol alignment, including a 75-RB grant minus 38 PT-RS REs. */
  enum { MAX_RE = 900, GUARD = 12345 };
  c16_t rx[MAX_RE] __attribute__((aligned(32)));
  c16_t mag[MAX_RE] __attribute__((aligned(32)));
  int16_t output[MAX_RE * 4 + 32] __attribute__((aligned(32)));
  for (int i = 0; i < MAX_RE; ++i) {
    rx[i] = (c16_t){(i % 101) - 50, (i % 71) - 35};
    mag[i] = (c16_t){100, 200};
  }
  for (int offset = 0; offset < 16; offset += 4) {
    for (int count = 0; count <= MAX_RE; ++count) {
      for (int i = 0; i < MAX_RE * 4 + 32; ++i)
        output[i] = GUARD;
      nr_16qam_llr(rx, mag, output + offset, count);
      for (int i = 0; i < count; ++i) {
        int16_t expected[] = {rx[i].r, rx[i].i, 100 - abs(rx[i].r), 200 - abs(rx[i].i)};
        for (int j = 0; j < 4; ++j)
          if (output[offset + 4 * i + j] != expected[j])
            return fprintf(stderr, "LLR mismatch offset=%d count=%d RE=%d\n", offset, count, i), 1;
      }
      for (int i = 0; i < MAX_RE * 4 + 32; ++i)
        if ((i < offset || i >= offset + count * 4) && output[i] != GUARD)
          return fprintf(stderr, "Output guard overwritten\n"), 1;
    }
  }
  puts("16-QAM PT-RS alignment: 3604 cases passed");
  return 0;
}
