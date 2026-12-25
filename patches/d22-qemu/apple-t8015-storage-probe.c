/* SPDX-License-Identifier: GPL-3.0-or-later */
/* QEMU 6.1 host-only diagnostic adapter. The guest-visible device tree
 * remains unchanged; only the no-vCPU QTest accelerator may use it. */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/int128.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/irq.h"
#include "hw/arm/apple-t8015-storage-probe.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/reset.h"
#include "t8015-storage-core.h"

typedef struct StorageProbe StorageProbe;
typedef struct StorageMMIO {
    StorageProbe *probe;
    enum T8015StorageRegion region;
    uint32_t bias;
    MemoryRegion iomem;
} StorageMMIO;

struct StorageProbe {
    struct T8015Storage core;
    StorageMMIO mmio[4];
    MemoryRegion *ram;
    hwaddr ram_base;
    uint64_t ram_size;
    BlockBackend *blk;
    uint64_t disk_bytes;
    qemu_irq lines[5];
    bool busy;
    bool reset_pending;
};

static const unsigned irq_ids[5] = {265, 266, 267, 268, 270};

static bool probe_ram_valid(void *opaque, uint64_t addr, size_t len, bool write)
{
    StorageProbe *p = opaque;
    MemoryRegionSection section;
    bool ok;
    if (p->reset_pending || !len || addr < p->ram_base ||
        addr - p->ram_base >= p->ram_size ||
        (uint64_t)len > p->ram_size - (addr - p->ram_base)) {
        return false;
    }
    /* Do not accept arbitrary RAM-like devices, ROM, AMCC placeholders,
     * or MMIO merely because the guest added a SART entry. Require the
     * exact board-owned sys.ram region and the entire contiguous slice. */
    section = memory_region_find(get_system_memory(), addr, len);
    if (!section.mr) {
        return false;
    }
    ok = section.mr == p->ram &&
         section.offset_within_address_space == addr &&
         section.offset_within_region == addr - p->ram_base &&
         int128_get64(section.size) == len &&
         memory_region_is_ram(section.mr) &&
         !memory_region_is_protected(section.mr) &&
         !memory_region_is_ram_device(section.mr) &&
         (!write || !section.readonly);
    memory_region_unref(section.mr);
    return ok;
}
static bool probe_ram_read(void *opaque, uint64_t addr, void *data, size_t len)
{
    return probe_ram_valid(opaque, addr, len, false) &&
           address_space_rw(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                            data, len, false) == MEMTX_OK;
}
static bool probe_ram_write(void *opaque, uint64_t addr, const void *data, size_t len)
{
    return probe_ram_valid(opaque, addr, len, true) &&
           address_space_write(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                               data, len) == MEMTX_OK;
}
static bool probe_disk_span(StorageProbe *p, uint64_t off, size_t len)
{
    return !p->reset_pending && len && len <= INT_MAX && off < p->disk_bytes &&
           len <= p->disk_bytes - off &&
           blk_getlength(p->blk) == (int64_t)p->disk_bytes;
}
static bool probe_disk_read(void *opaque, uint64_t off, void *data, size_t len)
{
    StorageProbe *p = opaque;
    return probe_disk_span(p, off, len) &&
           blk_pread(p->blk, (int64_t)off, data, (int)len) == (int)len;
}
static bool probe_disk_write(void *opaque, uint64_t off, const void *data, size_t len)
{
    StorageProbe *p = opaque;
    return probe_disk_span(p, off, len) && blk_is_writable(p->blk) &&
           blk_pwrite(p->blk, (int64_t)off, data, (int)len, 0) == (int)len;
}
static bool probe_disk_flush(void *opaque)
{
    StorageProbe *p = opaque;
    return !p->reset_pending && blk_flush(p->blk) == 0;
}
static void probe_irq(void *opaque, unsigned irq, bool high)
{
    StorageProbe *p = opaque;
    unsigned i;
    for (i = 0; i < ARRAY_SIZE(irq_ids); ++i) {
        if (irq_ids[i] == irq) {
            qemu_set_irq(p->lines[i], high);
            return;
        }
    }
}
static void probe_reset(void *opaque)
{
    StorageProbe *p = opaque;
    /* Synchronous block calls may poll the main loop. Do not reenter the
     * transport or mutate queue state during in-flight operations. This
     * adapter is intentionally QTest-only; no vCPU executes. */
    if (p->busy) {
        p->reset_pending = true;
        return;
    }
    p->reset_pending = false;
    t8015_storage_reset(&p->core);
    /* QTest synthetic data transfer only. Core never returns the ANS
     * boot-success value, and this is unreachable to a normal guest. */
    t8015_storage_set_data_path_ready(&p->core, true);
}
static MemTxResult probe_mmio_read(void *opaque, hwaddr addr, uint64_t *value,
                                   unsigned size, MemTxAttrs attrs)
{
    StorageMMIO *m = opaque;
    StorageProbe *p = m->probe;
    bool ok;
    (void)attrs;
    if (p->busy || addr > UINT32_MAX - m->bias) {
        return MEMTX_ERROR;
    }
    p->busy = true;
    ok = t8015_storage_mmio_read(&p->core, m->region,
                                 (uint32_t)addr + m->bias, size, value);
    p->busy = false;
    if (p->reset_pending) {
        probe_reset(p);
        return MEMTX_ERROR;
    }
    return ok ? MEMTX_OK : MEMTX_ERROR;
}
static MemTxResult probe_mmio_write(void *opaque, hwaddr addr, uint64_t value,
                                    unsigned size, MemTxAttrs attrs)
{
    StorageMMIO *m = opaque;
    StorageProbe *p = m->probe;
    bool ok;
    (void)attrs;
    if (p->busy || addr > UINT32_MAX - m->bias) {
        return MEMTX_ERROR;
    }
    p->busy = true;
    ok = t8015_storage_mmio_write(&p->core, m->region,
                                  (uint32_t)addr + m->bias, size, value);
    p->busy = false;
    if (p->reset_pending) {
        probe_reset(p);
        return MEMTX_ERROR;
    }
    return ok ? MEMTX_OK : MEMTX_ERROR;
}
static const MemoryRegionOps probe_mmio_ops = {
    .read_with_attrs = probe_mmio_read,
    .write_with_attrs = probe_mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 8,
    .valid.unaligned = false,
    .impl.min_access_size = 4,
    .impl.max_access_size = 8,
    .impl.unaligned = false,
};

static XNUDTNode *child(XNUDTNode *parent, const char *name)
{
    GList *it;
    XNUDTNode *result = NULL;
    for (it = parent->children; it; it = it->next) {
        XNUDTNode *n = it->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name) + 1 &&
            !memcmp(p->value, name, p->length)) {
            if (result) {
                return NULL;
            }
            result = n;
        }
    }
    return result;
}
static bool matches_compat(XNUDTNode *n, const char *compat)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, "compatible") : NULL;
    return p && p->length == strlen(compat) + 1 &&
           !memcmp(p->value, compat, p->length);
}
static bool tuple(XNUDTProp *ranges, XNUDTNode *node, unsigned idx,
                  uint64_t expected_size, uint64_t *physical)
{
    XNUDTProp *reg = node ? arm_get_xnu_devicetree_prop(node, "reg") : NULL;
    uint64_t off, len, out = 0;
    bool found = false;
    unsigned i;
    if (!ranges || !ranges->length || ranges->length % 24 ||
        !reg || reg->length % 16 || idx >= reg->length / 16) {
        return false;
    }
    off = ldq_le_p(reg->value + 16 * idx);
    len = ldq_le_p(reg->value + 16 * idx + 8);
    if (len != expected_size || !len || len > UINT64_MAX - off) {
        return false;
    }
    for (i = 0; i < ranges->length; i += 24) {
        uint64_t base = ldq_le_p(ranges->value + i);
        uint64_t target = ldq_le_p(ranges->value + i + 8);
        uint64_t span = ldq_le_p(ranges->value + i + 16);
        uint64_t delta;
        if (off < base) {
            continue;
        }
        delta = off - base;
        if (delta >= span || len > span - delta ||
            delta > UINT64_MAX - target ||
            len > UINT64_MAX - (target + delta)) {
            continue;
        }
        if (found) {
            return false;
        }
        out = target + delta;
        found = true;
    }
    if (found) {
        *physical = out;
    }
    return found;
}
static bool exact_irq_set(XNUDTNode *ans)
{
    XNUDTProp *p = arm_get_xnu_devicetree_prop(ans, "interrupts");
    unsigned i;
    unsigned seen = 0;
    if (!p || p->length != ARRAY_SIZE(irq_ids) * 4) {
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(irq_ids); ++i) {
        unsigned j;
        unsigned n = ldl_le_p(p->value + i * 4);
        for (j = 0; j < ARRAY_SIZE(irq_ids) && irq_ids[j] != n; ++j) {}
        if (j == ARRAY_SIZE(irq_ids) || (seen & (1u << j))) {
            return false;
        }
        seen |= 1u << j;
    }
    return seen == 31;
}
static bool unmapped(uint64_t base, uint64_t size)
{
    MemoryRegionSection section = memory_region_find(get_system_memory(), base, size);
    if (section.mr) {
        memory_region_unref(section.mr);
        return false;
    }
    return true;
}

bool apple_t8015_storage_qtest_prepare(XNUDTNode *arm_io,
                                      T8015StorageProbeLayout *layout,
                                      Error **errp)
{
    XNUDTNode *ans, *sart;
    XNUDTProp *ranges;
    uint64_t *bases = layout->bases;
    uint64_t ans_bus, ctrl_bus, ctrl_reg;

    memset(layout, 0, sizeof(*layout));
    if (!blk_by_name("asterion-storage-fixture")) {
        return true; /* default boot entirely unchanged */
    }
    if (!qtest_enabled()) {
        error_setg(errp, "ASTERION_D22_STORAGE_QTEST_REQUIRED: asterion-storage-fixture requires the QTest accelerator; no iOS boot support");
        return false;
    }
    ans = arm_io ? child(arm_io, "ans") : NULL;
    sart = arm_io ? child(arm_io, "sart-ans") : NULL;
    ranges = arm_io ? arm_get_xnu_devicetree_prop(arm_io, "ranges") : NULL;
    if (!matches_compat(ans, "iop-ans2,t8015") ||
        !matches_compat(sart, "sart,t8015") ||
        !tuple(ranges, ans, 0, 0xc000, &ans_bus) ||
        !tuple(ranges, ans, 1, 0x2000, &ctrl_bus) ||
        !tuple(ranges, ans, 2, 4, &ctrl_reg) ||
        !tuple(ranges, ans, 3, 0x60000, &bases[3]) ||
        !tuple(ranges, sart, 0, 0x8000, &bases[0]) ||
        ans_bus != UINT64_C(0x257000000) ||
        ctrl_bus != UINT64_C(0x259d20000) ||
        ctrl_reg != ctrl_bus + 0x44 ||
        bases[3] != UINT64_C(0x259cc0000) ||
        bases[0] != UINT64_C(0x259c50000) || !exact_irq_set(ans)) {
        error_setg(errp, "unexpected D22 T8015 storage probe device-tree layout");
        return false;
    }
    bases[1] = ans_bus + 0x8000;
    bases[2] = ctrl_reg;
    layout->requested = true;
    return true;
}


bool apple_t8015_storage_qtest_create(Object *owner,
                                      const T8015StorageProbeLayout *layout,
                                      MemoryRegion *sysram, hwaddr ram_base,
                                      DeviceState *aic, Error **errp)
{
    static const char *const names[4] = {
        "t8015.storage-qtest.sart", "t8015.storage-qtest.mailbox",
        "t8015.storage-qtest.control", "t8015.storage-qtest.nvme"
    };
    /* Narrow implemented subwindows: unsupported offsets reject. */
    static const uint64_t map_sizes[4] = {0x80, 0x840, 4, 0x1304};
    const struct T8015StorageOps ops = {
        .ram_valid = probe_ram_valid, .ram_read = probe_ram_read,
        .ram_write = probe_ram_write, .disk_read = probe_disk_read,
        .disk_write = probe_disk_write, .disk_flush = probe_disk_flush,
        .irq_level = probe_irq,
    };
    BlockBackend *blk;
    const uint64_t *bases = layout->bases;
    int64_t length;
    bool read_only;
    StorageProbe *p;
    unsigned i;

    if (!layout->requested) {
        return true;
    }
    blk = blk_by_name("asterion-storage-fixture");
    if (!qtest_enabled() || !blk || !sysram || !aic) {
        error_setg(errp, "T8015 storage QTest prerequisite lost");
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(map_sizes); ++i) {
        if (!unmapped(bases[i], map_sizes[i])) {
            error_setg(errp, "T8015 storage probe overlaps an existing MMIO window");
            return false;
        }
    }
    length = blk_getlength(blk);
    if (length <= 0 || length % 4096) {
        error_setg(errp, "storage fixture must have positive 4096-byte-aligned length");
        return false;
    }
    /* An if=none backend has not yet granted this device write permission.
     * Inspect media capability before requesting permission, not the
     * permission mask (blk_is_writable) that we set immediately below. */
    read_only = !blk_supports_write_perm(blk);
    if (blk_set_perm(blk, BLK_PERM_CONSISTENT_READ |
                    (read_only ? 0 : BLK_PERM_WRITE),
                    BLK_PERM_CONSISTENT_READ, errp) < 0) {
        return false;
    }
    blk_set_allow_write_beyond_eof(blk, false);
    p = g_new0(StorageProbe, 1);
    p->ram = sysram; p->ram_base = ram_base; p->ram_size = memory_region_size(sysram);
    p->blk = blk; p->disk_bytes = (uint64_t)length;
    blk_ref(blk);
    for (i = 0; i < ARRAY_SIZE(irq_ids); ++i) {
        p->lines[i] = qdev_get_gpio_in(aic, irq_ids[i]);
    }
    if (!t8015_storage_init(&p->core, &ops, p, p->disk_bytes, 12, read_only)) {
        blk_unref(blk);
        g_free(p);
        error_setg(errp, "could not initialize T8015 storage QTest transport");
        return false;
    }
    /* Board-owned, non-hotpluggable and test-only. Never use migration in
     * this prototype; a production model must provide explicit lifecycle. */
    for (i = 0; i < ARRAY_SIZE(map_sizes); ++i) {
        p->mmio[i].probe = p;
        p->mmio[i].region = (enum T8015StorageRegion)i;
        p->mmio[i].bias = i == 2 ? 0x44 : 0;
        memory_region_init_io(&p->mmio[i].iomem, owner, &probe_mmio_ops,
                              &p->mmio[i], names[i], map_sizes[i]);
        memory_region_add_subregion(get_system_memory(), bases[i], &p->mmio[i].iomem);
    }
    probe_reset(p);
    qemu_register_reset(probe_reset, p);
    fprintf(stderr, "ASTERION_D22_STORAGE_QTEST_MODE_ONLY (no ANS firmware)\n");
    return true;
}
