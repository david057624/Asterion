/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Stock restore-only first access observer. No AES device, DMA, keys or replies. */
#include "qemu/osdep.h"
#include <glib/gstdio.h>
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/arm/apple-t8015-aes-cold-discovery.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/runstate.h"
#include "sysemu/tcg.h"

typedef struct AesColdRegion {
    const char *name;
    hwaddr base, size;
    MemoryRegion mmio;
} AesColdRegion;
static struct {
    XNUDTNode *aes;
    bool requested, stopped;
    AesColdRegion regions[2];
} cold = {
    .regions = {
        { .name = "main", .base = UINT64_C(0x22e008000), .size = 0x4000 },
        { .name = "security", .base = UINT64_C(0x2352d0000), .size = 0x4000 },
    },
};
static XNUDTNode *child(XNUDTNode *parent, const char *name)
{
    XNUDTNode *found = NULL;
    GList *it;
    for (it = parent ? parent->children : NULL; it; it = it->next) {
        XNUDTNode *n = it->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name) + 1 &&
            !memcmp(p->value, name, p->length)) {
            if (found) {
                return NULL;
            }
            found = n;
        }
    }
    return found;
}
static bool translate(XNUDTProp *ranges, uint64_t offset,
                      uint64_t size, uint64_t expected)
{
    unsigned i, found = 0;
    if (!ranges || !ranges->length || ranges->length % 24 ||
        !size || offset > UINT64_MAX - size) {
        return false;
    }
    for (i = 0; i < ranges->length; i += 24) {
        uint64_t start = ldq_le_p(ranges->value + i);
        uint64_t phys = ldq_le_p(ranges->value + i + 8);
        uint64_t span = ldq_le_p(ranges->value + i + 16);
        uint64_t delta;
        if (offset < start) {
            continue;
        }
        delta = offset - start;
        if (delta >= span || size > span - delta ||
            delta > UINT64_MAX - phys || size > UINT64_MAX - (phys + delta)) {
            continue;
        }
        if (phys + delta != expected) {
            return false;
        }
        ++found;
    }
    return found == 1;
}
static bool exact_string(XNUDTNode *node, const char *key, const char *value)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, key) : NULL;
    return p && p->length == strlen(value) + 1 &&
           !memcmp(p->value, value, p->length);
}
static bool word(XNUDTNode *node, const char *key, uint32_t value)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, key) : NULL;
    return p && p->length == 4 && ldl_le_p(p->value) == value;
}
static bool unique_link(XNUDTNode *parent, uint32_t phandle)
{
    unsigned hits = 0;
    GList *it;
    for (it = parent ? parent->children : NULL; it; it = it->next) {
        hits += word(it->data, "AAPL,phandle", phandle);
    }
    return hits == 1;
}
static bool layout(XNUDTNode *root, XNUDTNode **out)
{
    XNUDTNode *arm_io = child(root, "arm-io");
    XNUDTNode *aic = child(arm_io, "aic");
    XNUDTNode *aes = child(arm_io, "aes");
    uint32_t aic_id, aes_id;
    XNUDTProp *ranges = arm_io ? arm_get_xnu_devicetree_prop(arm_io, "ranges") : NULL;
    XNUDTProp *reg = aes ? arm_get_xnu_devicetree_prop(aes, "reg") : NULL;

    if (exact_string(root, "model", "iPhone10,3") &&
        exact_string(root, "target-type", "D22")) {
        aic_id = 28; aes_id = 41;
    } else if (exact_string(root, "model", "iPhone10,6") &&
               exact_string(root, "target-type", "D221")) {
        aic_id = 30; aes_id = 43;
    } else {
        return false;
    }
    if (!aes || aes->nprops != 9 ||
        !exact_string(aes, "compatible", "aes,s8000") ||
        !exact_string(aes, "device_type", "aes") ||
        !word(aic, "AAPL,phandle", aic_id) || !unique_link(arm_io, aic_id) ||
        !word(aes, "AAPL,phandle", aes_id) || !unique_link(arm_io, aes_id) ||
        !word(aes, "interrupt-parent", aic_id) ||
        !word(aes, "interrupts", 302) || !word(aes, "aes-version", 2) ||
        !word(aes, "clock-gates", 89) || aes->children != NULL ||
        arm_get_xnu_devicetree_prop(aes, "iommu-parent") ||
        arm_get_xnu_devicetree_prop(aes, "dma-parent") ||
        !reg || reg->length != 32 ||
        ldq_le_p(reg->value) != 0x2e008000 ||
        ldq_le_p(reg->value + 8) != 0x4000 ||
        ldq_le_p(reg->value + 16) != 0x352d0000 ||
        ldq_le_p(reg->value + 24) != 0x4000 ||
        !translate(ranges, 0x2e008000, 0x4000, cold.regions[0].base) ||
        !translate(ranges, 0x352d0000, 0x4000, cold.regions[1].base)) {
        return false;
    }
    *out = aes;
    return true;
}
static bool prerequisites(void)
{
    return tcg_enabled() && !qtest_enabled() && !qtest_driver() && !blk_next(NULL);
}
/* Same exact stock validation as existing cold observers; private here so
 * no existing profile behavior or path-trigger changes. */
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
static bool stock_inputs(const char *kernel, const char *ramdisk,
                                  const char *trustcache, const char *nvram,
                                  const char *bootargs)
{
    return !(!bootargs || strcmp(bootargs, "serial=3 rd=md0 -v") ||
        !file_digest(kernel, 50888704,
                     "e6fa75598f47b5a9460a60913e2ac8e4cd6cd60eb475bb31da65b68ffbcfdad5") ||
        !file_digest(ramdisk, 106954752,
                     "abf6d0281cffd6fdead38043e0a6291189164d2c06383218adcb95d8dc25efc8") ||
        !file_digest(trustcache, 5546,
                     "6157a12dfbf2a3ef6b6467a60b9679853229e986a8a98cb28dedfe05fd5591f5") ||
        !file_digest(nvram, 8192,
                     "57d40b9870dddd53d1338310ba8859ebe0b6b80cf1250dbb6918221643b91a05"));
}
bool apple_t8015_aes_cold_prepare(bool requested, XNUDTNode *root,
    const char *kernel, const char *ramdisk, const char *trustcache,
    const char *nvram, const char *bootargs, Error **errp)
{
    XNUDTNode *aes = NULL;
    if (!requested) {
        return true;
    }
    if (getenv("ASTERION_D22_PID1_WAIT_TRACE")) {
        error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: PID1 wait tracing is mutually exclusive");
        return false;
    }
    if (!prerequisites()) {
        error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: TCG without QTest frontend or block backend required");
        return false;
    }
    if (!layout(root, &aes)) {
        error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: invalid exact stock AES layout or board");
        return false;
    }
    /* Host runner verifies the original board hash before producing the
     * disposable virtual boot context. Its nonce is intentionally random.
     * Never compare the virtual tree's bytes to the original tree hash. */
    if (!stock_inputs(kernel, ramdisk, trustcache, nvram, bootargs)) {
        error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: exact stock restore inputs required");
        return false;
    }
    cold.aes = aes;
    cold.requested = true;
    return true;
}
bool apple_t8015_aes_cold_keep(XNUDTNode *child_node)
{
    return cold.requested && child_node == cold.aes;
}
static MemTxResult reject_first(AesColdRegion *region, hwaddr offset,
                                unsigned size, bool write)
{
    if (!cold.stopped) {
        cold.stopped = true;
        fprintf(stderr, "ASTERION_D22_AES_COLD_ACCESS seq=1 region=%s addr=0x%" PRIx64
                " width=%u direction=%s disposition=unsupported\n",
                region->name, (uint64_t)(region->base + offset), size,
                write ? "write" : "read");
        fprintf(stderr, "ASTERION_D22_AES_COLD_STOP reason=unsupported-mmio\n");
        qemu_system_shutdown_request(SHUTDOWN_CAUSE_HOST_ERROR);
    }
    return MEMTX_ERROR;
}
static MemTxResult read_cold(void *opaque, hwaddr offset, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    (void)attrs;
    *value = 0; /* initialized only for error return, not a successful read */
    return reject_first(opaque, offset, size, false);
}
static MemTxResult write_cold(void *opaque, hwaddr offset, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    (void)value;
    (void)attrs;
    return reject_first(opaque, offset, size, true);
}
static const MemoryRegionOps ops = {
    .read_with_attrs = read_cold, .write_with_attrs = write_cold,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1, .valid.max_access_size = 8, .valid.unaligned = true,
    .impl.min_access_size = 1, .impl.max_access_size = 8, .impl.unaligned = true,
};
/* The security aperture lies inside the existing wide, low-priority PMGR
 * fallback, which deliberately permits concrete device precedence. Only this
 * exact fully visible I/O section of the pinned PMGR backing may overlap.
 * No PMGR behavior or mapping outside the 0x4000 observer is changed. */
static bool exact_pmgr_fallback(const AesColdRegion *r,
                                const MemoryRegionSection *section)
{
    MemoryRegion *mr = section->mr;
    Object *owner = mr ? memory_region_owner(mr) : NULL;
    const char *name = mr ? memory_region_name(mr) : NULL;

    return r->base == UINT64_C(0x2352d0000) && r->size == 0x4000 &&
           mr && owner && name &&
           !strcmp(name, "apple.t8015-pmgr") &&
           !strcmp(object_get_typename(owner), "apple.t8015-pmgr") &&
           mr->container == get_system_memory() &&
           mr->addr == UINT64_C(0x235200000) && mr->priority == -10 &&
           memory_region_size(mr) == 0x100000 &&
           !mr->alias && !memory_region_is_ram(mr) &&
           !memory_region_is_rom(mr) && !memory_region_is_romd(mr) &&
           !memory_region_is_ram_device(mr) &&
           !section->readonly && !section->nonvolatile &&
           section->offset_within_address_space == r->base &&
           section->offset_within_region == 0xd0000 &&
           int128_eq(section->size, int128_make64(r->size));
}

bool apple_t8015_aes_cold_create(Object *owner, Error **errp)
{
    static const char *const names[] = {
        "t8015.aes-cold.main", "t8015.aes-cold.security",
    };
    unsigned i;
    bool pmgr_overlap = false;
    if (!cold.requested) {
        return true;
    }
    if (!prerequisites()) {
        error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: prerequisite changed");
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(cold.regions); ++i) {
        AesColdRegion *r = &cold.regions[i];
        MemoryRegionSection s = memory_region_find(get_system_memory(), r->base, r->size);
        if (s.mr) {
            bool expected = i == 1 && exact_pmgr_fallback(r, &s);
            memory_region_unref(s.mr);
            if (!expected) {
                error_setg(errp, "ASTERION_D22_AES_COLD_REJECTED: existing MMIO overlap");
                return false;
            }
            pmgr_overlap = true;
        }
    }
    for (i = 0; i < ARRAY_SIZE(cold.regions); ++i) {
        AesColdRegion *r = &cold.regions[i];
        memory_region_init_io(&r->mmio, owner, &ops, r, names[i], r->size);
        if (i == 1 && pmgr_overlap) {
            memory_region_add_subregion_overlap(get_system_memory(), r->base,
                                                &r->mmio, 0);
        } else {
            memory_region_add_subregion(get_system_memory(), r->base, &r->mmio);
        }
    }
    fprintf(stderr, "ASTERION_D22_AES_COLD_MODE_ONLY no_hardware=1 no_dma=1 no_keys=1 max_trace=1\n");
    return true;
}
