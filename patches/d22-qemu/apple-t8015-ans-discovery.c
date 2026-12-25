/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Opt-in cold discovery observer, not an ANS controller. */
#include "qemu/osdep.h"
#include <glib/gstdio.h>
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/arm/apple-t8015-ans-discovery.h"
#include "hw/misc/apple-pmgr.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/runstate.h"
#include "sysemu/tcg.h"
#include "t8015-ans-discovery-core.h"

#define ANS_TRACE_LIMIT 128
#define ANS_PMGR_GATE UINT64_C(0x232080328)
typedef struct AnsDiscoveryMMIO {
    MemoryRegion iomem;
    enum T8015AnsRegion region;
} AnsDiscoveryMMIO;
static struct {
    XNUDTNode *ans, *sart;
    bool requested, failed;
    unsigned sequence;
    AnsDiscoveryMMIO mmio[T8015_ANS_REGION_COUNT];
} discovery; /* one non-hotpluggable D22 machine per QEMU process */

static XNUDTNode *unique_child(XNUDTNode *parent, const char *name)
{
    XNUDTNode *out = NULL;
    GList *it;
    if (!parent) {
        return NULL;
    }
    for (it = parent->children; it; it = it->next) {
        XNUDTNode *n = it->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name) + 1 &&
            !memcmp(p->value, name, p->length)) {
            if (out) {
                return NULL;
            }
            out = n;
        }
    }
    return out;
}
static bool exact(XNUDTNode *node, const char *key, const char *value)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, key) : NULL;
    return p && p->length == strlen(value) + 1 &&
           !memcmp(p->value, value, p->length);
}
static bool words(XNUDTNode *node, const char *key,
                  const uint32_t *v, unsigned count)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, key) : NULL;
    unsigned i;
    if (!p || p->length != count * 4) {
        return false;
    }
    for (i = 0; i < count; ++i) {
        if (ldl_le_p(p->value + 4 * i) != v[i]) {
            return false;
        }
    }
    return true;
}
static bool tuple(XNUDTProp *ranges, XNUDTProp *reg, unsigned i,
                  uint64_t want_base, uint64_t want_size)
{
    uint64_t off, size;
    unsigned pos, hits = 0;
    if (!ranges || !ranges->length || ranges->length % 24 ||
        !reg || reg->length % 16 || i >= reg->length / 16) {
        return false;
    }
    off = ldq_le_p(reg->value + i * 16);
    size = ldq_le_p(reg->value + i * 16 + 8);
    if (size != want_size || size == 0 || size > UINT64_MAX - off) {
        return false;
    }
    for (pos = 0; pos < ranges->length; pos += 24) {
        uint64_t base = ldq_le_p(ranges->value + pos);
        uint64_t phys = ldq_le_p(ranges->value + pos + 8);
        uint64_t span = ldq_le_p(ranges->value + pos + 16);
        uint64_t delta;
        if (off < base) {
            continue;
        }
        delta = off - base;
        if (delta >= span || size > span - delta ||
            delta > UINT64_MAX - phys || size > UINT64_MAX - (phys + delta)) {
            continue;
        }
        if (phys + delta != want_base) {
            return false;
        }
        hits++;
    }
    return hits == 1;
}
static bool gate_matches(XNUDTNode *arm_io, XNUDTProp *ranges)
{
    XNUDTNode *pmgr = unique_child(arm_io, "pmgr");
    XNUDTProp *dev = pmgr ? arm_get_xnu_devicetree_prop(pmgr, "devices") : NULL;
    XNUDTProp *grp = pmgr ? arm_get_xnu_devicetree_prop(pmgr, "ps-regs") : NULL;
    XNUDTProp *reg = pmgr ? arm_get_xnu_devicetree_prop(pmgr, "reg") : NULL;
    unsigned pos, hits = 0;
    if (!dev || !grp || !reg || dev->length % 48 || grp->length % 12 ||
        grp->length < 60 || reg->length < 16 ||
        !tuple(ranges, reg, 0, UINT64_C(0x232000000), UINT64_C(0x100000)) ||
        ldl_le_p(grp->value + 48) != 0 ||
        ldl_le_p(grp->value + 52) != 0x80300) {
        return false;
    }
    for (pos = 0; pos < dev->length; pos += 48) {
        const uint8_t *d = (const uint8_t *)dev->value + pos;
        if (d[3] == 154) {
            if (d[0] & 0x10 || d[10] != 5 || d[11] != 4 ||
                memcmp(d + 32, "ANS2", sizeof("ANS2"))) {
                return false;
            }
            hits++;
        }
    }
    return hits == 1;
}
static bool layout_matches(XNUDTNode *root, XNUDTNode *arm_io,
                           XNUDTNode *ans, XNUDTNode *sart)
{
    static const unsigned indices[] = {0, 1, 3, 4, 5, 6};
    static const uint32_t irqs[] = {266, 265, 268, 267, 270};
    static const uint32_t gate[] = {154}, clock[] = {311, 312};
    static const uint32_t nvme_irq[] = {4}, version[] = {1};
    XNUDTNode *aic = unique_child(arm_io, "aic");
    XNUDTProp *ranges = arm_io ? arm_get_xnu_devicetree_prop(arm_io, "ranges") : NULL;
    XNUDTProp *a = ans ? arm_get_xnu_devicetree_prop(ans, "reg") : NULL;
    XNUDTProp *s = sart ? arm_get_xnu_devicetree_prop(sart, "reg") : NULL;
    uint32_t ans_id, sart_id, aic_id;
    unsigned i, ans_hits = 0, sart_hits = 0, aic_hits = 0;
    GList *it;
    /* Phandles are local to each 20F66 tree. The storage windows and
     * interrupt numbers are shared, but the node references differ. */
    if (exact(root, "model", "iPhone10,3") && exact(root, "target-type", "D22")) {
        ans_id = 73;
        sart_id = 75;
        aic_id = 28;
    } else if (exact(root, "model", "iPhone10,6") &&
               exact(root, "target-type", "D221")) {
        ans_id = 75;
        sart_id = 77;
        aic_id = 30;
    } else {
        return false;
    }
    if (!exact(ans, "compatible", "iop-ans2,t8015") ||
        !exact(sart, "compatible", "sart,t8015") ||
        !words(ans, "interrupts", irqs, ARRAY_SIZE(irqs)) ||
        !words(ans, "interrupt-parent", &aic_id, 1) ||
        !words(aic, "AAPL,phandle", &aic_id, 1) ||
        !words(ans, "iommu-parent", &sart_id, 1) ||
        !words(ans, "AAPL,phandle", &ans_id, 1) ||
        !words(sart, "AAPL,phandle", &sart_id, 1) ||
        !words(ans, "clock-gates", gate, 1) ||
        !words(ans, "power-gates", gate, 1) ||
        !words(ans, "clock-ids", clock, 2) ||
        !words(ans, "nvme-interrupt-idx", nvme_irq, 1) ||
        !words(ans, "iop-version", version, 1) ||
        !a || a->length != 144 || !s || s->length != 16 ||
        !tuple(ranges, a, 2, UINT64_C(0x259d20044), 4) ||
        !tuple(ranges, s, 0, t8015_ans_windows[T8015_ANS_SART].base,
                             t8015_ans_windows[T8015_ANS_SART].size) ||
        !gate_matches(arm_io, ranges)) {
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(indices); ++i) {
        if (!tuple(ranges, a, indices[i], t8015_ans_windows[i].base,
                                         t8015_ans_windows[i].size)) {
            return false;
        }
    }
    for (i = 112; i < 144; ++i) {
        if (a->value[i]) {
            return false;
        }
    }
    for (it = arm_io->children; it; it = it->next) {
        ans_hits += words(it->data, "AAPL,phandle", &ans_id, 1);
        sart_hits += words(it->data, "AAPL,phandle", &sart_id, 1);
        aic_hits += words(it->data, "AAPL,phandle", &aic_id, 1);
    }
    return ans_hits == 1 && sart_hits == 1 && aic_hits == 1;
}

/* Existing actual stock archive payload digests, not signing authorization.
 * The virtual DT differs by nonce/bridge context, so validate its exact
 * ANS layout here and verify original stock DT in the private launcher. */
static bool file_digest(const char *path, size_t expected_size,
                        const char *expected)
{
    struct stat st;
    FILE *f = NULL;
    GChecksum *checksum = NULL;
    uint8_t buf[65536];
    size_t total = 0;
    bool ok = false;
    if (!path || !*path) {
        return false;
    }
    f = g_fopen(path, "rb");
    if (!f || fstat(fileno(f), &st) || !S_ISREG(st.st_mode) ||
        st.st_size < 0 || (uint64_t)st.st_size != expected_size) {
        goto out;
    }
    checksum = g_checksum_new(G_CHECKSUM_SHA256);
    if (!checksum) {
        goto out;
    }
    while (total < expected_size) {
        size_t got = fread(buf, 1, MIN(sizeof(buf), expected_size - total), f);
        if (got == 0) {
            goto out;
        }
        g_checksum_update(checksum, buf, (gssize)got);
        total += got;
    }
    ok = fgetc(f) == EOF && !ferror(f) &&
         !strcmp(g_checksum_get_string(checksum), expected);
out:
    if (checksum) {
        g_checksum_free(checksum);
    }
    if (f) {
        fclose(f);
    }
    return ok;
}
bool apple_t8015_ans_discovery_prepare(bool requested, XNUDTNode *root,
                                      const char *kernel, const char *ramdisk,
                                      const char *trustcache, const char *nvram,
                                      const char *bootargs, Error **errp)
{
    XNUDTNode *arm_io;

    if (!requested) {
        return true; /* Do not change normal guest node visibility or MMIO. */
    }
    if (!tcg_enabled() || qtest_enabled() || blk_next(NULL)) {
        error_setg(errp, "ASTERION_D22_ANS_DISCOVERY_REJECTED: TCG with no block backend required");
        return false;
    }
    arm_io = unique_child(root, "arm-io");
    discovery.ans = unique_child(arm_io, "ans");
    discovery.sart = unique_child(arm_io, "sart-ans");
    if (!layout_matches(root, arm_io, discovery.ans, discovery.sart)) {
        error_setg(errp, "ASTERION_D22_ANS_DISCOVERY_REJECTED: unexpected ANS layout");
        return false;
    }
    if (!bootargs || strcmp(bootargs, "serial=3 rd=md0 -v") ||
        !file_digest(kernel, 50888704,
                     "e6fa75598f47b5a9460a60913e2ac8e4cd6cd60eb475bb31da65b68ffbcfdad5") ||
        !file_digest(ramdisk, 106954752,
                     "abf6d0281cffd6fdead38043e0a6291189164d2c06383218adcb95d8dc25efc8") ||
        !file_digest(trustcache, 5546,
                     "6157a12dfbf2a3ef6b6467a60b9679853229e986a8a98cb28dedfe05fd5591f5") ||
        !file_digest(nvram, 8192,
                     "57d40b9870dddd53d1338310ba8859ebe0b6b80cf1250dbb6918221643b91a05")) {
        error_setg(errp, "ASTERION_D22_ANS_DISCOVERY_REJECTED: expected stock 20F66 restore inputs and empty virtual NVRAM");
        return false;
    }
    discovery.requested = true;
    return true;
}
bool apple_t8015_ans_discovery_keep(XNUDTNode *child)
{
    return discovery.requested &&
           (child == discovery.ans || child == discovery.sart);
}
static void stop(const char *reason)
{
    if (!discovery.failed) {
        discovery.failed = true;
        fprintf(stderr, "ASTERION_D22_ANS_DISCOVERY_STOP reason=%s no_firmware=1 no_dma=1 no_disk=1\n", reason);
        qemu_system_shutdown_request(SHUTDOWN_CAUSE_HOST_ERROR);
    }
}
static bool observe(const char *kind, uint64_t addr, unsigned size, bool write,
                    const char *disposition)
{
    if (discovery.failed) {
        return false;
    }
    if (discovery.sequence >= ANS_TRACE_LIMIT) {
        stop("trace_budget");
        return false;
    }
    fprintf(stderr, "ASTERION_D22_ANS_DISCOVERY_ACCESS seq=%u kind=%s addr=0x%" PRIx64
            " width=%u direction=%s disposition=%s\n",
            ++discovery.sequence, kind, addr, size,
            write ? "write" : "read", disposition);
    return true;
}
void apple_t8015_ans_discovery_pmgr(uint64_t addr, unsigned size,
                                   bool write, uint32_t value)
{
    /* Observe existing virtual PMGR model only; do not modify its state or
     * imply actual physical rails/firmware startup. No raw unrelated data. */
    if (discovery.requested && addr == ANS_PMGR_GATE && size == 4 &&
        observe("pmgr_virtual_gate154", addr, size, write, "existing_model")) {
        fprintf(stderr, "ASTERION_D22_ANS_DISCOVERY_PMGR seq=%u reset_bit=%u target_bits=%u actual_bits=%u\n",
                discovery.sequence, (value >> 31) & 1u, value & 15u,
                (value >> 4) & 15u);
    }
}
static MemTxResult mmio_access(AnsDiscoveryMMIO *m, hwaddr offset,
                               unsigned size, bool write, uint64_t *value)
{
    bool ok = t8015_ans_cold_access(m->region, offset, size, write, value);
    if (!observe("ans_mmio", t8015_ans_windows[m->region].base + offset,
                 size, write, ok ? "cold_read" : "unsupported")) {
        return MEMTX_ERROR;
    }
    if (!ok) {
        stop("unsupported_ans_access");
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}
static MemTxResult mmio_read(void *opaque, hwaddr offset, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    (void)attrs;
    return mmio_access(opaque, offset, size, false, value);
}
static MemTxResult mmio_write(void *opaque, hwaddr offset, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    (void)attrs;
    return mmio_access(opaque, offset, size, true, &value);
}
static const MemoryRegionOps mmio_ops = {
    .read_with_attrs = mmio_read,
    .write_with_attrs = mmio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1, .valid.max_access_size = 8,
    .valid.unaligned = true,
    .impl.min_access_size = 1, .impl.max_access_size = 8,
    .impl.unaligned = true,
};

bool apple_t8015_ans_discovery_create(Object *owner, Error **errp)
{
    static const char *const names[] = {
        "t8015.ans-discovery.asc", "t8015.ans-discovery.control",
        "t8015.ans-discovery.nvme", "t8015.ans-discovery.aux0",
        "t8015.ans-discovery.aux1", "t8015.ans-discovery.aux2",
        "t8015.ans-discovery.sart"
    };
    unsigned i;
    if (!discovery.requested) {
        return true;
    }
    if (!tcg_enabled() || qtest_enabled() || blk_next(NULL)) {
        error_setg(errp, "ANS discovery prerequisite changed");
        return false;
    }
    for (i = 0; i < T8015_ANS_REGION_COUNT; ++i) {
        MemoryRegionSection section = memory_region_find(get_system_memory(),
            t8015_ans_windows[i].base, t8015_ans_windows[i].size);
        if (section.mr) {
            memory_region_unref(section.mr);
            error_setg(errp, "ANS discovery overlaps existing MMIO: %s", names[i]);
            return false;
        }
    }
    for (i = 0; i < T8015_ANS_REGION_COUNT; ++i) {
        AnsDiscoveryMMIO *m = &discovery.mmio[i];
        m->region = (enum T8015AnsRegion)i;
        memory_region_init_io(&m->iomem, owner, &mmio_ops, m, names[i],
                              t8015_ans_windows[i].size);
        memory_region_add_subregion(get_system_memory(), t8015_ans_windows[i].base,
                                    &m->iomem);
    }
    apple_pmgr_set_ans_observer(apple_t8015_ans_discovery_pmgr);
    fprintf(stderr, "ASTERION_D22_ANS_DISCOVERY_MODE_ONLY no_firmware=1 no_dma=1 no_disk=1 max_trace=%u\n",
            ANS_TRACE_LIMIT);
    return true;
}
