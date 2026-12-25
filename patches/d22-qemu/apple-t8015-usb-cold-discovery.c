/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Stock restore-only first access observer. No USB controller or replies. */
#include "qemu/osdep.h"
#include <glib/gstdio.h>
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/arm/apple-t8015-usb-cold-discovery.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/runstate.h"
#include "sysemu/tcg.h"

typedef struct UsbColdRegion {
    const char *name;
    hwaddr base, size;
    MemoryRegion mmio;
} UsbColdRegion;
static struct {
    XNUDTNode *wrapper;
    bool requested, stopped;
    UsbColdRegion regions[2];
} cold = {
    .regions = {
        { .name = "wrapper", .base = UINT64_C(0x230000000), .size = 0x100 },
        { .name = "peripheral", .base = UINT64_C(0x230100000), .size = 0x10000 },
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
static bool exact_compat(XNUDTNode *node, const char *bytes, size_t len)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, "compatible") : NULL;
    return p && p->length == len && !memcmp(p->value, bytes, len);
}
static bool reg_matches(XNUDTNode *node, uint64_t base, uint64_t len)
{
    XNUDTProp *reg = node ? arm_get_xnu_devicetree_prop(node, "reg") : NULL;
    return reg && reg->length == 16 && ldq_le_p(reg->value) == base &&
           ldq_le_p(reg->value + 8) == len;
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
static bool layout(XNUDTNode *root, XNUDTNode **wrapper,
                   XNUDTNode **ehci, XNUDTNode **ohci)
{
    XNUDTNode *arm_io = child(root, "arm-io");
    XNUDTNode *aic = child(arm_io, "aic");
    uint32_t aic_id, wrapper_id, device_id, ehci_id, ohci_id;
    /* Observed in both original 20F66 trees. Only node relationships,
     * not a hardware readiness, ID or IRQ delivery implementation. */
    if (exact_string(root, "model", "iPhone10,3") &&
        exact_string(root, "target-type", "D22")) {
        aic_id = 28; wrapper_id = 119; device_id = 120; ehci_id = 121; ohci_id = 123;
    } else if (exact_string(root, "model", "iPhone10,6") &&
               exact_string(root, "target-type", "D221")) {
        aic_id = 30; wrapper_id = 121; device_id = 122; ehci_id = 123; ohci_id = 125;
    } else {
        return false;
    }
    const char wrapper_compat[] = "usb-complex,t8015\0usb-complex,t8011";
    const char device_compat[] = "usb-device,t8015\0usb-device,t7000\0usb-device,s5l8900x";
    const char ehci_compat[] = "usb-ehci,t8015\0usb-ehci,t8002";
    const char ohci_compat[] = "usb-ohci,t8015\0usb-ohci,t8002";
    XNUDTNode *w = child(arm_io, "usb-complex"), *d = child(w, "usb-device");
    XNUDTNode *e = child(w, "usb-ehci0"), *o = child(w, "usb-ohci0");
    XNUDTProp *r = arm_io ? arm_get_xnu_devicetree_prop(arm_io, "ranges") : NULL;
    XNUDTProp *u = w ? arm_get_xnu_devicetree_prop(w, "ranges") : NULL;
    XNUDTProp *irq = d ? arm_get_xnu_devicetree_prop(d, "interrupts") : NULL;
    if (!exact_compat(w, wrapper_compat, sizeof(wrapper_compat)) ||
        !exact_compat(d, device_compat, sizeof(device_compat)) ||
        !exact_compat(e, ehci_compat, sizeof(ehci_compat)) ||
        !exact_compat(o, ohci_compat, sizeof(ohci_compat)) ||
        !word(aic, "AAPL,phandle", aic_id) || !unique_link(arm_io, aic_id) ||
        !word(w, "AAPL,phandle", wrapper_id) || !unique_link(arm_io, wrapper_id) ||
        !word(d, "AAPL,phandle", device_id) || !unique_link(w, device_id) ||
        !word(e, "AAPL,phandle", ehci_id) || !unique_link(w, ehci_id) ||
        !word(o, "AAPL,phandle", ohci_id) || !unique_link(w, ohci_id) ||
        !word(d, "interrupt-parent", aic_id) ||
        !word(e, "interrupt-parent", aic_id) || !word(o, "interrupt-parent", aic_id) ||
        g_list_length(w->children) != 3 || d->children != NULL ||
        !reg_matches(w, 0x30000000, 0x100) ||
        !reg_matches(d, 0x100000, 0x10000) ||
        !u || u->length != 24 ||
        ldq_le_p(u->value) != 0 || ldq_le_p(u->value + 8) != 0x30000000 ||
        ldq_le_p(u->value + 16) != 0x700000 ||
        !translate(r, 0x30000000, 0x100, cold.regions[0].base) ||
        !translate(u, 0x100000, 0x10000, 0x30100000) ||
        !translate(r, 0x30100000, 0x10000, cold.regions[1].base) ||
        !irq || irq->length != 4 || ldl_le_p(irq->value) != 324) {
        return false;
    }
    *wrapper = w;
    *ehci = e;
    *ohci = o;
    return true;
}
static bool prerequisites(void)
{
    return tcg_enabled() && !qtest_enabled() && !qtest_driver() && !blk_next(NULL);
}
/* Same exact stock validation as ANS, deliberately private here to avoid changing ANS behavior or path-trigger. */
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
static void hide_compatible(XNUDTNode *node)
{
    XNUDTProp *p = arm_get_xnu_devicetree_prop(node, "compatible");
    GList *it;
    if (p) {
        memset(p->value, 0, p->length);
    }
    /* Prevent sibling host-controller/port driver matching in this profile. */
    for (it = node->children; it; it = it->next) {
        hide_compatible(it->data);
    }
}
bool apple_t8015_usb_cold_prepare(bool requested, XNUDTNode *root,
    const char *kernel, const char *ramdisk, const char *trustcache,
    const char *nvram, const char *bootargs, Error **errp)
{
    XNUDTNode *wrapper = NULL, *ehci = NULL, *ohci = NULL;
    if (!requested) {
        return true;
    }
    if (!prerequisites()) {
        error_setg(errp, "ASTERION_D22_USB_COLD_REJECTED: TCG without QTest frontend or block backend required");
        return false;
    }
    if (!layout(root, &wrapper, &ehci, &ohci)) {
        error_setg(errp, "ASTERION_D22_USB_COLD_REJECTED: unexpected USB layout");
        return false;
    }
    if (!stock_inputs(kernel, ramdisk, trustcache, nvram, bootargs)) {
        error_setg(errp, "ASTERION_D22_USB_COLD_REJECTED: expected stock 20F66 restore inputs and empty virtual NVRAM");
        return false;
    }
    /* Only diagnostic profile: preserve verified USB peripheral branch,
     * never enable the unrelated host-controller children. Default untouched. */
    hide_compatible(ehci);
    hide_compatible(ohci);
    cold.wrapper = wrapper;
    cold.requested = true;
    return true;
}
bool apple_t8015_usb_cold_keep(XNUDTNode *child_node)
{
    return cold.requested && child_node == cold.wrapper;
}
static MemTxResult reject_first(UsbColdRegion *region, hwaddr offset,
                                unsigned size, bool write)
{
    if (!cold.stopped) {
        cold.stopped = true;
        fprintf(stderr, "ASTERION_D22_USB_COLD_ACCESS seq=1 kind=%s addr=0x%" PRIx64
                " width=%u direction=%s disposition=unsupported\n",
                region->name, (uint64_t)(region->base + offset), size,
                write ? "write" : "read");
        fprintf(stderr, "ASTERION_D22_USB_COLD_STOP reason=first_unimplemented_access\n");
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
bool apple_t8015_usb_cold_create(Object *owner, Error **errp)
{
    static const char *const names[] = {
        "t8015.usb-cold.wrapper", "t8015.usb-cold.peripheral",
    };
    unsigned i;
    if (!cold.requested) {
        return true;
    }
    if (!prerequisites()) {
        error_setg(errp, "ASTERION_D22_USB_COLD_REJECTED: prerequisite changed");
        return false;
    }
    for (i = 0; i < ARRAY_SIZE(cold.regions); ++i) {
        UsbColdRegion *r = &cold.regions[i];
        MemoryRegionSection s = memory_region_find(get_system_memory(), r->base, r->size);
        if (s.mr) {
            memory_region_unref(s.mr);
            error_setg(errp, "ASTERION_D22_USB_COLD_REJECTED: existing MMIO overlap");
            return false;
        }
    }
    for (i = 0; i < ARRAY_SIZE(cold.regions); ++i) {
        UsbColdRegion *r = &cold.regions[i];
        memory_region_init_io(&r->mmio, owner, &ops, r, names[i], r->size);
        memory_region_add_subregion(get_system_memory(), r->base, &r->mmio);
    }
    fprintf(stderr, "ASTERION_D22_USB_COLD_MODE_ONLY no_hardware=1 no_dma=1 no_usb=1 no_sep=1 max_trace=1\n");
    return true;
}
