/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Original narrow implementation of the ordinary primary T8015 DART.
 * Hardware facts: OrchardLinux/linux apple-dart.c (blob 255ca34061b...),
 * io-pgtable-dart.c (blob 9c0b81a57e2...), exact D22 stock ADT dart-jpeg0.
 * No copied source. This fixture deliberately has no fault redirection,
 * bypass, power/clock/diagnostic/physical reset or external DMA model. */
#include "apple-t8015-dart-core.h"
#include <string.h>

#define PA_LIMIT (UINT64_C(1) << 36)
#define PAGE_MASK UINT64_C(0xffffff000)
#define LEAF_VALID UINT64_C(1)
#define LEAF_FULL_PAGE UINT64_C(2)
#define LEAF_NO_WRITE (UINT64_C(1) << 7)
#define LEAF_NO_READ (UINT64_C(1) << 8)
#define LEAF_ALLOWED (PAGE_MASK | LEAF_VALID | LEAF_FULL_PAGE | LEAF_NO_WRITE | LEAF_NO_READ)
#define TTBR_VALID UINT32_C(0x80000000)
#define TTBR_ADDR_MASK UINT32_C(0x00ffffff)
#define TCR_TRANSLATE UINT32_C(0x80)
#define FAULT_VALID UINT32_C(0x80000000)
#define FAULT_WRITE UINT32_C(0x400)
#define FAULT_NO_ROOT UINT32_C(1)
#define FAULT_NO_TABLE UINT32_C(2)
#define FAULT_NO_LEAF UINT32_C(4)
#define FAULT_WRITE_DENIED UINT32_C(8)
#define FAULT_READ_DENIED UINT32_C(16)

static bool ram_contains(const T8015DartCore *d, uint64_t pa, uint64_t len)
{
    return len && pa >= d->ram_base && len <= d->ram_size &&
           pa - d->ram_base <= d->ram_size - len;
}
static void flush(T8015DartCore *d, unsigned sid)
{
    memset(d->tlb[sid], 0, sizeof(d->tlb[sid]));
}
void t8015_dart_reset(T8015DartCore *d)
{
    d->select = d->error = d->fault_iova = d->fault_axi_id = 0;
    memset(d->tcr, 0, sizeof(d->tcr));
    memset(d->ttbr, 0, sizeof(d->ttbr));
    memset(d->tlb, 0, sizeof(d->tlb));
    d->irq(d->opaque, false);
}
bool t8015_dart_init(T8015DartCore *d, unsigned count, uint64_t base,
                     uint64_t len, T8015DartRam ram, T8015DartIrq irq,
                     void *opaque)
{
    if (!d || !count || count > T8015_DART_MAX_SIDS || !ram || !irq ||
        base >= PA_LIMIT || len > PA_LIMIT - base || len < T8015_DART_PAGE_SIZE ||
        (base & (T8015_DART_PAGE_SIZE - 1)) ||
        (len & (T8015_DART_PAGE_SIZE - 1))) {
        return false;
    }
    memset(d, 0, sizeof(*d));
    d->sid_count = count;
    d->ram_base = base;
    d->ram_size = len;
    d->ram = ram;
    d->irq = irq;
    d->opaque = opaque;
    t8015_dart_reset(d);
    return true;
}
static bool reg_shape(uint32_t off, unsigned width)
{
    return width == 4 && !(off & 3) && off < T8015_DART_REGION_SIZE;
}
bool t8015_dart_mmio_read(T8015DartCore *d, uint32_t off, unsigned width,
                           uint32_t *value)
{
    if (!value || !reg_shape(off, width)) {
        return false;
    }
    if (off >= 0x100 && off < 0x100 + d->sid_count * 4) {
        *value = d->tcr[(off - 0x100) / 4];
        return true;
    }
    if (off >= 0x200 && off < 0x200 + d->sid_count * 16) {
        unsigned n = (off - 0x200) / 4;
        *value = d->ttbr[n / 4][n % 4];
        return true;
    }
    switch (off) {
    case 0x20: /* The fixture flush is synchronous and complete. */
        *value = 0;
        return true;
    case 0x34:
        *value = d->select;
        return true;
    case 0x40:
        *value = d->error;
        return true;
    case 0x4c:
        *value = d->fault_axi_id;
        return true;
    case 0x50:
        *value = d->fault_iova;
        return true;
    default:
        return false;
    }
}
bool t8015_dart_mmio_write(T8015DartCore *d, uint32_t off, unsigned width,
                            uint32_t val)
{
    if (!reg_shape(off, width)) {
        return false;
    }
    if (off >= 0x100 && off < 0x100 + d->sid_count * 4) {
        unsigned sid = (off - 0x100) / 4;
        if (val != 0 && val != TCR_TRANSLATE) {
            return false; /* no untranslated/bypass mode */
        }
        /* Conservative fixture policy: reconfiguration invalidates entries. */
        if (d->tcr[sid] != val) {
            flush(d, sid);
        }
        d->tcr[sid] = val;
        return true;
    }
    if (off >= 0x200 && off < 0x200 + d->sid_count * 16) {
        unsigned n = (off - 0x200) / 4;
        uint64_t base = (uint64_t)(val & TTBR_ADDR_MASK) << 12;
        if ((val & ~(TTBR_VALID | TTBR_ADDR_MASK)) ||
            (!(val & TTBR_VALID) && val != 0) ||
            ((val & TTBR_VALID) && !ram_contains(d, base, T8015_DART_PAGE_SIZE))) {
            return false;
        }
        if (d->ttbr[n / 4][n % 4] != val) {
            flush(d, n / 4);
        }
        d->ttbr[n / 4][n % 4] = val;
        return true;
    }
    switch (off) {
    case 0x20:
        if (val != 0x1002 || !d->select) {
            return false;
        }
        for (unsigned sid = 0; sid < d->sid_count; ++sid) {
            if (d->select & (UINT32_C(1) << sid)) {
                flush(d, sid);
            }
        }
        return true;
    case 0x34:
        if (val >> d->sid_count) {
            return false;
        }
        d->select = val;
        return true;
    case 0x40:
        /* Exact driver writeback acknowledgement is supported; do not
         * invent hardware semantics for partial/reserved error writes. */
        if (!val) {
            return true;
        }
        if (val != d->error) {
            return false;
        }
        d->error = d->fault_iova = d->fault_axi_id = 0;
        d->irq(d->opaque, false);
        return true;
    default:
        return false; /* includes reflector/diagnostic/fetch and unknown state */
    }
}
static bool page_entry(T8015DartCore *d, uint64_t page, unsigned index,
                        uint64_t *entry)
{
    uint8_t raw[8];
    uint64_t value = 0;
    if ((page & (T8015_DART_PAGE_SIZE - 1)) || index >= 512 ||
        !ram_contains(d, page, T8015_DART_PAGE_SIZE) ||
        !d->ram(d->opaque, page + index * sizeof(raw), raw, sizeof(raw), false)) {
        return false;
    }
    for (unsigned i = 0; i < sizeof(raw); ++i) {
        value |= (uint64_t)raw[i] << (8 * i);
    }
    *entry = value;
    return true;
}
static bool fault(T8015DartCore *d, unsigned sid, uint32_t axi_id,
                   uint32_t iova, bool write, uint32_t cause)
{
    /* First-fault latch is explicit fixture policy; no redirection. */
    if (!(d->error & FAULT_VALID)) {
        d->error = FAULT_VALID | (sid << 24) | (write ? FAULT_WRITE : 0) | cause;
        d->fault_iova = iova;
        d->fault_axi_id = axi_id;
        d->irq(d->opaque, true);
    }
    return false;
}
bool t8015_dart_transfer(T8015DartCore *d, unsigned sid, uint32_t axi_id,
                          uint64_t iova, void *data, size_t len, bool write)
{
    uint32_t page;
    uint64_t offset, pte, pa, root, table;
    T8015DartCache *cached;
    if (!data || sid >= d->sid_count || iova > UINT32_MAX ||
        !len || len > T8015_DART_PAGE_SIZE ||
        d->tcr[sid] != TCR_TRANSLATE) {
        return false;
    }
    offset = iova & (T8015_DART_PAGE_SIZE - 1);
    if (len > T8015_DART_PAGE_SIZE - offset) {
        return false;
    }
    page = (uint32_t)(iova >> 12);
    cached = &d->tlb[sid][page % T8015_DART_CACHE_SLOTS];
    if (cached->valid && cached->page == page) {
        pte = cached->leaf;
    } else {
        uint32_t ttbr = d->ttbr[sid][(iova >> 30) & 3];
        if (!(ttbr & TTBR_VALID)) {
            return fault(d, sid, axi_id, (uint32_t)iova, write, FAULT_NO_ROOT);
        }
        root = (uint64_t)(ttbr & TTBR_ADDR_MASK) << 12;
        if (!page_entry(d, root, (iova >> 21) & 511, &table) ||
            (table & ~PAGE_MASK) != 3 ||
            !ram_contains(d, table & PAGE_MASK, T8015_DART_PAGE_SIZE)) {
            return fault(d, sid, axi_id, (uint32_t)iova, write, FAULT_NO_TABLE);
        }
        if (!page_entry(d, table & PAGE_MASK, (iova >> 12) & 511, &pte) ||
            (pte & ~LEAF_ALLOWED) ||
            (pte & (LEAF_VALID | LEAF_FULL_PAGE)) != (LEAF_VALID | LEAF_FULL_PAGE) ||
            !ram_contains(d, pte & PAGE_MASK, T8015_DART_PAGE_SIZE)) {
            return fault(d, sid, axi_id, (uint32_t)iova, write, FAULT_NO_LEAF);
        }
        *cached = (T8015DartCache){ .page = page, .leaf = pte, .valid = true };
    }
    if (write && (pte & LEAF_NO_WRITE)) {
        return fault(d, sid, axi_id, (uint32_t)iova, true, FAULT_WRITE_DENIED);
    }
    if (!write && (pte & LEAF_NO_READ)) {
        return fault(d, sid, axi_id, (uint32_t)iova, false, FAULT_READ_DENIED);
    }
    pa = (pte & PAGE_MASK) + offset;
    if (!ram_contains(d, pa, len)) {
        return false;
    }
    if (!d->ram(d->opaque, pa, data, len, write)) {
        return fault(d, sid, axi_id, (uint32_t)iova, write,
                     write ? FAULT_WRITE_DENIED : FAULT_READ_DENIED);
    }
    return true;
}
