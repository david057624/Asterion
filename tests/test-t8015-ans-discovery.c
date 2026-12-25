/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "t8015-ans-discovery-core.h"
#include <assert.h>
#include <stdio.h>

int main(void)
{
    unsigned i, j;
    uint64_t off, v;
    for (i = 0; i < T8015_ANS_REGION_COUNT; ++i) {
        for (j = i + 1; j < T8015_ANS_REGION_COUNT; ++j) {
            assert(t8015_ans_windows[i].base + t8015_ans_windows[i].size <=
                   t8015_ans_windows[j].base ||
                   t8015_ans_windows[j].base + t8015_ans_windows[j].size <=
                   t8015_ans_windows[i].base);
        }
        for (off = 0; off < t8015_ans_windows[i].size; off += 4) {
            bool ok = (i == T8015_ANS_ASC && (off == 0x8108 || off == 0x810c)) ||
                      (i == T8015_ANS_CONTROL && off == 0x44) ||
                      (i == T8015_ANS_SART && off < 0x80);
            assert(t8015_ans_cold_access((enum T8015AnsRegion)i, off, 4, false, &v) == ok);
            assert(v == ((i == T8015_ANS_ASC && ok) ? UINT64_C(1) << 17 : 0));
            assert(!t8015_ans_cold_access((enum T8015AnsRegion)i, off, 4, true, &v));
            assert(!t8015_ans_cold_access((enum T8015AnsRegion)i, off, 8, false, &v));
        }
        assert(!t8015_ans_cold_access((enum T8015AnsRegion)i,
                                     t8015_ans_windows[i].size, 4, false, &v));
        assert(!t8015_ans_cold_access((enum T8015AnsRegion)i, 1, 4, false, &v));
        assert(!t8015_ans_cold_access((enum T8015AnsRegion)i, UINT64_MAX, 4, false, &v));
    }
    assert(!t8015_ans_cold_access(T8015_ANS_REGION_COUNT, 0, 4, false, &v));
    assert(!t8015_ans_cold_access(T8015_ANS_ASC, 0x8108, 4, false, NULL));
    puts("ASTERION_ANS_DISCOVERY_CORE_PASS cold_reads_only_no_dma_no_disk");
    return 0;
}
