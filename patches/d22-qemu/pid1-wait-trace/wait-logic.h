/* SPDX-License-Identifier: GPL-2.0-or-later
 * Target-only diagnostic for the exact 20F66 kernel. No guest mutation.
 */
#ifndef D22_WAIT_LOGIC_H
#define D22_WAIT_LOGIC_H
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

#define D22_WAIT_ENTRY UINT64_C(0xfffffff00721e6c8)
#define D22_WAIT_RET UINT64_C(0xfffffff00721e7dc)
#define D22_WAIT_BLOCK UINT64_C(0xfffffff007222ddc)
#define D22_WAIT_PARAM UINT64_C(0xfffffff0072225f4)
#define D22_WAIT_TEXT_START UINT64_C(0xfffffff0071b4000)
#define D22_WAIT_TEXT_END UINT64_C(0xfffffff007830000)
#define D22_WAIT_LIMIT 4096
enum D22WaitKind { D22_WAIT_NONE, D22_WAIT_CALL, D22_WAIT_ENTER, D22_WAIT_RETURN };
typedef struct D22WaitRecord {
    uint64_t thread, tid, event; /* transient, never output thread/event */
    uint64_t pc, target;
    enum D22WaitKind kind;
} D22WaitRecord;

static inline bool d22_wait_block_target(uint64_t target)
{
    return target == D22_WAIT_ENTRY || target == D22_WAIT_BLOCK ||
           target == D22_WAIT_PARAM;
}

static inline enum D22WaitKind d22_wait_classify(uint64_t pc, uint32_t insn,
                                                uint64_t *target)
{
    uint64_t rel;
    *target = 0;
    if (pc < D22_WAIT_TEXT_START || pc >= D22_WAIT_TEXT_END || (pc & 3)) {
        return D22_WAIT_NONE;
    }
    if (pc == D22_WAIT_ENTRY && insn == 0xd10143ff) {
        return D22_WAIT_ENTER;
    }
    if (pc == D22_WAIT_RET && insn == 0xd65f03c0) {
        return D22_WAIT_RETURN;
    }
    /* Only direct B/BL; explicit wrapper tail branches are not origins. */
    if ((insn & 0x7c000000) != 0x14000000 ||
        pc == UINT64_C(0xfffffff007222de4) ||
        pc == UINT64_C(0xfffffff0072225f8)) {
        return D22_WAIT_NONE;
    }
    rel = insn & UINT64_C(0x03ffffff);
    if (rel & UINT64_C(0x02000000)) {
        rel |= UINT64_C(0xfffffffffc000000);
    }
    *target = pc + (rel << 2);
    if (d22_wait_block_target(*target)) {
        return D22_WAIT_CALL;
    }
    /* Additional verified wait-origin callsites; advisory only. */
    switch (*target) {
    case UINT64_C(0xfffffff00721da14): /* assert_wait */
    case UINT64_C(0xfffffff00721e108): /* assert_wait_deadline */
    case UINT64_C(0xfffffff00721e32c):
    case UINT64_C(0xfffffff00721db94):
    case UINT64_C(0xfffffff00721de38):
    case UINT64_C(0xfffffff0075e32cc): /* msleep */
    case UINT64_C(0xfffffff0075e320c):
    case UINT64_C(0xfffffff0075e3384):
    case UINT64_C(0xfffffff0075e339c): /* tsleep */
    case UINT64_C(0xfffffff00722bbf0): /* semaphore_wait */
    case UINT64_C(0xfffffff00722bf48):
    case UINT64_C(0xfffffff00722bf28):
        return D22_WAIT_CALL;
    default:
        return D22_WAIT_NONE;
    }
}

/* Candidate must be the latest recorded block entry for this exact thread
 * and TID. Any later return or block-entry record invalidates it. Require
 * immediately preceding same-thread event to be a direct block call.
 * A later same-thread call is also inconsistent with an outstanding block.
 */
static inline const D22WaitRecord *
d22_wait_pending_call(const D22WaitRecord *r, size_t n, size_t entry)
{
    size_t i;
    if (entry >= n || r[entry].kind != D22_WAIT_ENTER || !r[entry].event) {
        return NULL;
    }
    for (i = entry + 1; i < n; ++i) {
        if (r[i].thread == r[entry].thread && r[i].tid == r[entry].tid) {
            return NULL;
        }
    }
    for (i = entry; i > 0; ) {
        --i;
        if (r[i].thread == r[entry].thread && r[i].tid == r[entry].tid) {
            if (r[i].kind == D22_WAIT_CALL &&
                d22_wait_block_target(r[i].target)) {
                return &r[i];
            }
            return NULL;
        }
    }
    return NULL;
}
static inline bool d22_wait_final_match(const D22WaitRecord *entry,
                                       uint64_t tid, uint32_t state,
                                       uint64_t event, uint64_t continuation)
{
    return entry->tid == tid && state == 1 &&
           entry->event && entry->event == event && !continuation;
}
#endif
