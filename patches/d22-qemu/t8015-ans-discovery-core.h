/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef T8015_ANS_DISCOVERY_CORE_H
#define T8015_ANS_DISCOVERY_CORE_H
#include <stdbool.h>
#include <stdint.h>

enum T8015AnsRegion {
    T8015_ANS_ASC, T8015_ANS_CONTROL, T8015_ANS_NVME, T8015_ANS_AUX0,
    T8015_ANS_AUX1, T8015_ANS_AUX2, T8015_ANS_SART, T8015_ANS_REGION_COUNT
};
struct T8015AnsWindow { uint64_t base, size; };
extern const struct T8015AnsWindow t8015_ans_windows[T8015_ANS_REGION_COUNT];
/* No real firmware, no FIFO transaction, no DMA and no disk. Return true
 * only for narrowly defined reads of an explicitly cold virtual observer. */
bool t8015_ans_cold_access(enum T8015AnsRegion region, uint64_t offset,
                          unsigned size, bool write, uint64_t *result);
#endif
