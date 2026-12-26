/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "apple-t8015-dart-core.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define BASE UINT64_C(0x800000000)
#define PAGE UINT64_C(4096)
#define IOVA UINT64_C(0xc0203004)
#define TTBR(pa) (UINT32_C(0x80000000) | (uint32_t)((pa) >> 12))
typedef struct Ram {
    uint8_t bytes[8 * 4096];
    bool irq;
    unsigned reads, writes, irq_edges;
} Ram;
static bool memory(void *opaque, uint64_t pa, void *buf, size_t n, bool write)
{
    Ram *r = opaque;
    assert(pa >= BASE && n <= sizeof(r->bytes) &&
           pa - BASE <= sizeof(r->bytes) - n);
    if (write) {
        memcpy(r->bytes + (pa - BASE), buf, n);
        ++r->writes;
    } else {
        memcpy(buf, r->bytes + (pa - BASE), n);
        ++r->reads;
    }
    return true;
}
static void irq(void *opaque, bool level)
{
    Ram *r = opaque;
    if (level != r->irq) {
        ++r->irq_edges;
    }
    r->irq = level;
}
static void put64(Ram *r, uint64_t off, uint64_t v)
{
    assert(off <= sizeof(r->bytes) - 8);
    for (unsigned i = 0; i < 8; ++i) {
        r->bytes[off + i] = (uint8_t)(v >> (i * 8));
    }
}
static uint32_t reg(T8015DartCore *d, uint32_t off)
{
    uint32_t x = UINT32_MAX;
    assert(t8015_dart_mmio_read(d, off, 4, &x));
    return x;
}
static void wr(T8015DartCore *d, uint32_t off, uint32_t value)
{
    assert(t8015_dart_mmio_write(d, off, 4, value));
}
static void ack(T8015DartCore *d, Ram *r)
{
    assert(r->irq);
    wr(d, 0x40, reg(d, 0x40));
    assert(!r->irq && reg(d, 0x40) == 0 && reg(d, 0x50) == 0);
}
static void invalidate(T8015DartCore *d, uint32_t sid_map)
{
    wr(d, 0x34, sid_map);
    wr(d, 0x20, 0x1002);
    assert(reg(d, 0x20) == 0);
}
int main(void)
{
    T8015DartCore d;
    Ram r = {0};
    uint8_t data[4] = {9,8,7,6};
    const uint8_t orig[4] = {1,2,3,4};
    unsigned reads, writes;
    assert(!t8015_dart_init(&d, 0, BASE, sizeof(r.bytes), memory, irq, &r));
    assert(!t8015_dart_init(&d, 17, BASE, sizeof(r.bytes), memory, irq, &r));
    assert(!t8015_dart_init(&d, 2, UINT64_C(1)<<36, 4096, memory, irq, &r));
    assert(!t8015_dart_init(&d, 2, BASE, 4095, memory, irq, &r));
    assert(t8015_dart_init(&d, 2, BASE, sizeof(r.bytes), memory, irq, &r));
    assert(!r.irq && reg(&d, 0x100) == 0 && reg(&d, 0x20c) == 0);
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, true));
    assert(r.writes == 0 && r.reads == 0 && !r.irq);
    assert(!t8015_dart_mmio_write(&d, 0x100, 4, 0x100));
    assert(!t8015_dart_mmio_write(&d, 0x20c, 4, TTBR(BASE - PAGE)));
    assert(!t8015_dart_mmio_write(&d, 0x20c, 4, TTBR(BASE + sizeof(r.bytes))));
    assert(!t8015_dart_mmio_write(&d, 0x20c, 4, 0x81000000));
    assert(!t8015_dart_mmio_write(&d, 0x34, 4, 4));
    assert(!t8015_dart_mmio_write(&d, 0x20, 4, 0x1002));
    assert(!t8015_dart_mmio_write(&d, 0x64, 4, 0x233ffc));
    assert(!t8015_dart_mmio_write(&d, 0x100, 2, 0x80));
    assert(!t8015_dart_mmio_write(&d, 0x101, 4, 0x80));
    puts("ASTERION_DART_CORE_COLD_BOUNDS");

    /* TTBR index3, table index1, leaf index3; PA above 32 bits. */
    wr(&d, 0x100, 0x80);
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000001 && reg(&d, 0x50) == IOVA &&
           reg(&d, 0x4c) == 0x4a);
    assert(!t8015_dart_mmio_write(&d, 0x40, 4, 1) && r.irq);
    ack(&d, &r);
    wr(&d, 0x20c, TTBR(BASE));
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000002);
    ack(&d, &r);
    put64(&r, 8, (BASE + PAGE) | 1); /* invalid old-Hx table flags */
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000002);
    ack(&d, &r);
    put64(&r, 8, (BASE - PAGE) | 3); /* malicious out-of-board table */
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000002);
    ack(&d, &r);
    put64(&r, 8, (BASE + PAGE) | 3);
    put64(&r, PAGE + 3 * 8, (BASE + PAGE * 2) | 3);
    memcpy(r.bytes + PAGE * 2 + 4, orig, 4);
    assert(t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(!memcmp(data, orig, 4));
    data[0] = 0x55;
    assert(t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, true));
    assert(r.bytes[PAGE * 2 + 4] == 0x55);
    reads = r.reads; writes = r.writes;
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA + 4091, data, 4, true));
    assert(!t8015_dart_transfer(&d, 0, 0x4a, UINT64_C(1) << 32, data, 4, true));
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 0, true));
    assert(!t8015_dart_transfer(&d, 2, 0x4a, IOVA, data, 4, true));
    assert(r.reads == reads && r.writes == writes && !r.irq);
    /* Prove all top-level TTBR selectors, not just root3. */
    wr(&d, 0x200, TTBR(BASE));
    wr(&d, 0x204, TTBR(BASE));
    wr(&d, 0x208, TTBR(BASE));
    for (unsigned top = 0; top < 4; ++top) {
        uint64_t iova = (IOVA & UINT64_C(0x3fffffff)) | ((uint64_t)top << 30);
        assert(t8015_dart_transfer(&d, 0, 0x4a, iova, data, 4, false));
        assert(data[0] == 0x55);
    }
    wr(&d, 0x200, 0); wr(&d, 0x204, 0); wr(&d, 0x208, 0);
    assert(t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    puts("ASTERION_DART_CORE_REAL_DMA");

    /* Independent SID1 same IOVA, different root/table/data. */
    wr(&d, 0x104, 0x80);
    wr(&d, 0x21c, TTBR(BASE + PAGE * 3));
    put64(&r, PAGE * 3 + 8, (BASE + PAGE * 4) | 3);
    put64(&r, PAGE * 4 + 3 * 8, (BASE + PAGE * 5) | 3);
    r.bytes[PAGE * 5 + 4] = 0xa5;
    assert(t8015_dart_transfer(&d, 1, 0x4a, IOVA, data, 4, false));
    assert(data[0] == 0xa5);
    /* Change both leaf tables, flush SID0 only, then SID1. */
    put64(&r, PAGE + 3 * 8, (BASE + PAGE * 6) | 3);
    put64(&r, PAGE * 4 + 3 * 8, (BASE + PAGE * 7) | 3);
    r.bytes[PAGE * 6 + 4] = 0x66;
    r.bytes[PAGE * 7 + 4] = 0x77;
    assert(t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(data[0] == 0x55);
    invalidate(&d, 1);
    assert(t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(data[0] == 0x66);
    assert(t8015_dart_transfer(&d, 1, 0x4a, IOVA, data, 4, false));
    assert(data[0] == 0xa5);
    invalidate(&d, 2);
    assert(t8015_dart_transfer(&d, 1, 0x4a, IOVA, data, 4, false));
    assert(data[0] == 0x77);
    puts("ASTERION_DART_CORE_TLB_ISOLATION");

    /* Permission faults must not modify target data, and first IRQ latches. */
    put64(&r, PAGE + 3 * 8, (BASE + PAGE * 6) | 3 | 0x80);
    invalidate(&d, 1);
    writes = r.writes;
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, true));
    assert(r.writes == writes && r.bytes[PAGE * 6 + 4] == 0x66);
    assert(reg(&d, 0x40) == 0x80000408 && r.irq);
    put64(&r, PAGE * 4 + 3 * 8, (BASE + PAGE * 7) | 3 | 0x100);
    invalidate(&d, 2);
    assert(!t8015_dart_transfer(&d, 1, 0x4b, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000408 && reg(&d, 0x4c) == 0x4a);
    ack(&d, &r);
    assert(!t8015_dart_transfer(&d, 1, 0x4b, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x81000010 && reg(&d, 0x4c) == 0x4b);
    ack(&d, &r);
    put64(&r, PAGE + 3 * 8, (BASE + sizeof(r.bytes)) | 3);
    invalidate(&d, 1);
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, true));
    assert(reg(&d, 0x40) == 0x80000404 && r.writes == writes);
    ack(&d, &r);
    put64(&r, PAGE + 3 * 8, (BASE + PAGE * 6) | 1); /* unsupported subpage */
    invalidate(&d, 1);
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, false));
    assert(reg(&d, 0x40) == 0x80000004);
    t8015_dart_reset(&d);
    assert(!r.irq && reg(&d, 0x100) == 0 && reg(&d, 0x20c) == 0 &&
           reg(&d, 0x40) == 0 && reg(&d, 0x34) == 0);
    assert(!t8015_dart_transfer(&d, 0, 0x4a, IOVA, data, 4, true));
    assert(r.writes == writes);
    puts("ASTERION_DART_CORE_FAULT_IRQ");
    puts("ASTERION_DART_CORE_PASS");
    return 0;
}
