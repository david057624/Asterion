/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "t8015-ans-discovery-core.h"
const struct T8015AnsWindow t8015_ans_windows[T8015_ANS_REGION_COUNT] = {
    [T8015_ANS_ASC] = {UINT64_C(0x257000000), UINT64_C(0xc000)},
    [T8015_ANS_CONTROL] = {UINT64_C(0x259d20000), UINT64_C(0x2000)},
    [T8015_ANS_NVME] = {UINT64_C(0x259cc0000), UINT64_C(0x60000)},
    [T8015_ANS_AUX0] = {UINT64_C(0x258000000), UINT64_C(0x10000)},
    [T8015_ANS_AUX1] = {UINT64_C(0x259b90000), UINT64_C(0x8000)},
    [T8015_ANS_AUX2] = {UINT64_C(0x259d43c00), UINT64_C(0x400)},
    [T8015_ANS_SART] = {UINT64_C(0x259c50000), UINT64_C(0x8000)},
};
bool t8015_ans_cold_access(enum T8015AnsRegion region, uint64_t offset,
                          unsigned size, bool write, uint64_t *result)
{
    if (!result) {
        return false;
    }
    *result = 0;
    if ((unsigned)region >= T8015_ANS_REGION_COUNT || write || size != 4 ||
        (offset & 3) || offset >= t8015_ans_windows[region].size ||
        size > t8015_ans_windows[region].size - offset) {
        return false;
    }
    /* Known mailbox EMPTY field, no queue or IOP running. No assertion
     * about the silicon reset content of undocumented/reserved bits. */
    if (region == T8015_ANS_ASC && (offset == 0x8108 || offset == 0x810c)) {
        *result = UINT64_C(1) << 17;
        return true;
    }
    if (region == T8015_ANS_CONTROL && offset == 0x44) {
        return true; /* Cold virtual IOP stopped; RUN never accepted. */
    }
    if (region == T8015_ANS_SART && offset < 0x80) {
        return true; /* 16 config + address slots, empty deny-all table. */
    }
    return false; /* Including all NVMe, FIFO data, firmware status. */
}
