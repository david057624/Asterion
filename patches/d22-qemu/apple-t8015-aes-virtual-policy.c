/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Explicit virtual ordinary-AES policy, not Apple hardware identity.
 * All protected key classes are unavailable in this virtual instance.
 * No UID/GID/SKG keys, physical fuse/reset state, authorization, nonce,
 * self-test success or secure readiness is invented. Other security
 * accesses are unimplemented, with a first-boundary stop in stock TCG.
 */
#include "qemu/osdep.h"
#include <glib/gstdio.h>
#include "qemu/bswap.h"
#include "qemu/int128.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/core/cpu.h"
#include "hw/arm/apple-t8015-aes-virtual-policy.h"
#include "hw/arm/apple-t8015-aes-caller-key-probe.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/runstate.h"
#include "sysemu/tcg.h"

#define SECURITY_BASE UINT64_C(0x2352d0000)
#define SECURITY_SIZE UINT64_C(0x4000)
#define MAIN_BASE UINT64_C(0x22e008000)
#define MAIN_SIZE UINT64_C(0x4000)
#define PROTECTED_CLASSES_UNAVAILABLE 0x0fu

static struct {
    XNUDTNode *aes;
    MemoryRegion security;
    bool requested, qtest, stopped, availability_observed;
} policy;

static bool prerequisites(bool qtest)
{
    if (getenv("ASTERION_D22_PID1_WAIT_TRACE") || blk_next(NULL)) {
        return false;
    }
    if (qtest) {
        return qtest_enabled() && qtest_driver();
    }
    return tcg_enabled() && !qtest_enabled() && !qtest_driver() &&
           !qemu_tcg_mttcg_enabled();
}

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

static bool exact_string(XNUDTNode *node, const char *key, const char *value)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, key) : NULL;
    return p && p->length == strlen(value) + 1 &&
           !memcmp(p->value, value, p->length);
}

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

bool apple_t8015_aes_virtual_prepare(bool requested, XNUDTNode *root,
    const char *kernel, const char *ramdisk, const char *trustcache,
    const char *nvram, const char *bootargs, Error **errp)
{
    Error *local = NULL;
    XNUDTNode *bus, *aes;
    bool qtest;
    if (!requested) {
        return true;
    }
    if (getenv("ASTERION_D22_PID1_WAIT_TRACE")) {
        error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: diagnostic modes are mutually exclusive");
        return false;
    }
    qtest = qtest_enabled();
    if (!prerequisites(qtest)) {
        error_setg(errp, "%s", qtest ?
            "ASTERION_D22_AES_VIRTUAL_REJECTED: QTest accelerator and frontend without block backend required" :
            "ASTERION_D22_AES_VIRTUAL_REJECTED: stock single-thread TCG without QTest frontend or block backend required");
        return false;
    }
    if (!apple_t8015_aes_virtual_topology(root, &local)) {
        error_free(local);
        error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: unexpected exact AES v2 topology");
        return false;
    }
    bus = child(root, "arm-io");
    aes = child(bus, "aes");
    if (!aes) {
        error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: unexpected exact AES v2 topology");
        return false;
    }
    if (!qtest) {
        if (!exact_string(root, "model", "iPhone10,3") ||
            !exact_string(root, "target-type", "D22")) {
            error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: stock virtual profile requires iPhone10,3 D22");
            return false;
        }
        /* Host runner pins the original DT hash. The parsed virtual tree
         * retains the strict topology and a disposable random context;
         * its hash cannot equal the original stock tree. */
        if (!stock_inputs(kernel, ramdisk, trustcache, nvram, bootargs)) {
            error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: exact stock restore inputs required");
            return false;
        }
    }
    policy.aes = aes;
    policy.requested = true;
    policy.qtest = qtest;
    return true;
}

bool apple_t8015_aes_virtual_keep(XNUDTNode *child_node)
{
    return policy.requested && !policy.qtest && child_node == policy.aes;
}
bool apple_t8015_aes_virtual_access_allowed(void)
{
    return policy.requested && !policy.stopped && prerequisites(policy.qtest);
}
void apple_t8015_aes_virtual_boundary(hwaddr physical, unsigned size,
                                      bool write, unsigned op)
{
    if (!policy.requested || policy.qtest || policy.stopped) {
        return;
    }
    policy.stopped = true;
    /* Reject outside the known device apertures without printing an
     * unexpected address or arbitrary caller-provided data. */
    if ((physical >= MAIN_BASE && physical - MAIN_BASE < MAIN_SIZE) ||
        (physical >= SECURITY_BASE && physical - SECURITY_BASE < SECURITY_SIZE)) {
        if (size == 1 || size == 2 || size == 4 || size == 8) {
            fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_ACCESS seq=1 addr=0x%" PRIx64
                " width=%u direction=%s op=%u disposition=unsupported\n",
                (uint64_t)physical, size, write ? "write" : "read", op <= 15 ? op : 0);
        }
    }
    fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_STOP reason=unsupported-boundary\n");
    qemu_system_shutdown_request(SHUTDOWN_CAUSE_HOST_ERROR);
}
static MemTxResult security_read(void *opaque, hwaddr offset, uint64_t *value,
                                  unsigned size, MemTxAttrs attrs)
{
    (void)opaque;
    (void)attrs;
    *value = 0; /* initialized for error return, not an unsupported success */
    if (!apple_t8015_aes_virtual_access_allowed() || offset != 0 || size != 4) {
        apple_t8015_aes_virtual_boundary(SECURITY_BASE + offset, size, false, 0);
        return MEMTX_ERROR;
    }
    *value = PROTECTED_CLASSES_UNAVAILABLE;
    if (!policy.availability_observed) {
        policy.availability_observed = true;
        fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_AVAILABILITY_READ addr=0x2352d0000 width=4 protected_classes=unavailable\n");
    }
    return MEMTX_OK;
}
static MemTxResult security_write(void *opaque, hwaddr offset, uint64_t value,
                                   unsigned size, MemTxAttrs attrs)
{
    (void)opaque;
    (void)value;
    (void)attrs;
    apple_t8015_aes_virtual_boundary(SECURITY_BASE + offset, size, true, 0);
    return MEMTX_ERROR;
}
static const MemoryRegionOps security_ops = {
    .read_with_attrs = security_read,
    .write_with_attrs = security_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1, .valid.max_access_size = 8,
    .valid.unaligned = true,
    .impl.min_access_size = 1, .impl.max_access_size = 8,
    .impl.unaligned = true,
};

/* Same exact verified PMGR low-priority fallback used by the earlier
 * error-only AES observer. No changes outside the security aperture. */
static bool exact_pmgr_fallback(const MemoryRegionSection *section)
{
    MemoryRegion *mr = section->mr;
    Object *owner = mr ? memory_region_owner(mr) : NULL;
    const char *name = mr ? memory_region_name(mr) : NULL;
    return mr && owner && name &&
           !strcmp(name, "apple.t8015-pmgr") &&
           !strcmp(object_get_typename(owner), "apple.t8015-pmgr") &&
           mr->container == get_system_memory() &&
           mr->addr == UINT64_C(0x235200000) && mr->priority == -10 &&
           memory_region_size(mr) == 0x100000 &&
           !mr->alias && !memory_region_is_ram(mr) &&
           !memory_region_is_rom(mr) && !memory_region_is_romd(mr) &&
           !memory_region_is_ram_device(mr) &&
           !section->readonly && !section->nonvolatile &&
           section->offset_within_address_space == SECURITY_BASE &&
           section->offset_within_region == 0xd0000 &&
           int128_eq(section->size, int128_make64(SECURITY_SIZE));
}
bool apple_t8015_aes_virtual_create_security(bool requested, Object *owner,
                                             Error **errp)
{
    MemoryRegionSection section;
    bool overlap = false;
    if (!requested) {
        return true;
    }
    if (!owner || !apple_t8015_aes_virtual_access_allowed()) {
        error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: prerequisite changed");
        return false;
    }
    section = memory_region_find(get_system_memory(), SECURITY_BASE, SECURITY_SIZE);
    if (section.mr) {
        overlap = exact_pmgr_fallback(&section);
        memory_region_unref(section.mr);
        if (!overlap) {
            error_setg(errp, "ASTERION_D22_AES_VIRTUAL_REJECTED: existing security MMIO overlap");
            return false;
        }
    }
    memory_region_init_io(&policy.security, owner, &security_ops, NULL,
                          "t8015.aes-virtual.policy", SECURITY_SIZE);
    if (overlap) {
        memory_region_add_subregion_overlap(get_system_memory(), SECURITY_BASE,
                                             &policy.security, 0);
    } else {
        memory_region_add_subregion(get_system_memory(), SECURITY_BASE,
                                    &policy.security);
    }
    if (policy.qtest) {
        fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_QTEST_MODE_ONLY no_protected_keys=1\n");
    } else {
        fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_STOCK_MODE_ONLY no_protected_keys=1 ordinary_crypto=1 max_boundary=1\n");
    }
    return true;
}
