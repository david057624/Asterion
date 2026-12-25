/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Synthetic QTest-only D22 peripheral transfer adapter. Never realizes a
 * USBDevice, Host USB bus, descriptor, VID, Apple identity or restore service.
 * A private test mailbox inside the verified leaf aperture injects abstract
 * host tokens; it is NOT a hardware register interface. No network/char
 * backend. The original guest ADT remains unchanged and ordinary TCG rejects.
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/int128.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/irq.h"
#include "hw/arm/apple-t8015-usb-gadget-probe.h"
#include "sysemu/qtest.h"
#include "sysemu/reset.h"
#include "t8015-usb-gadget-core.h"

#define DG_D22_BASE UINT64_C(0x230100000)
#define DG_D22_APERTURE UINT64_C(0x10000)
#define DG_D22_WRAPPER UINT64_C(0x230000000)
#define DG_D22_IRQ 324u
#define DG_HW_PAGE UINT64_C(0x1000)
#define DG_TEST_PAGE UINT64_C(0xf000)
/* Deliberately non-hardware mailbox in a separate test-only page. */
#define TEST_MAGIC UINT32_C(0x51474246)
#define TEST_ID 0u
#define TEST_CMD 4u
#define TEST_EP 8u
#define TEST_LEN 12u
#define TEST_STATUS 16u
#define TEST_ACTUAL 20u
#define TEST_DATA 0x100u
enum {
    TEST_ATTACH = 1, TEST_DETACH, TEST_RESET, TEST_ENUM_DONE,
    TEST_SETUP, TEST_OUT, TEST_IN,
};
typedef struct UsbGadgetProbe {
    dg_fixture core;
    MemoryRegion device_mmio, host_mmio, *ram;
    hwaddr ram_base;
    uint64_t ram_size;
    qemu_irq irq;
    uint32_t host_ep, host_len, actual;
    dg_result status;
    uint8_t host_data[DG_MAX_PACKET];
} UsbGadgetProbe;

static bool ram_dma(void *opaque, bool from_guest, uint64_t addr,
                    uint8_t *bytes, size_t len)
{
    UsbGadgetProbe *p = opaque;
    MemoryRegionSection section;
    bool ok;
    if (!qtest_enabled() || !len || addr < p->ram_base ||
        addr - p->ram_base >= p->ram_size ||
        (uint64_t)len > p->ram_size - (addr - p->ram_base)) {
        return false;
    }
    /* Exact board-owned sysram, never an aliased/MMIO/foreign mapping. */
    section = memory_region_find(get_system_memory(), addr, len);
    if (!section.mr) {
        return false;
    }
    ok = section.mr == p->ram &&
         section.offset_within_address_space == addr &&
         section.offset_within_region == addr - p->ram_base &&
         int128_get64(section.size) == len &&
         memory_region_is_ram(section.mr) &&
         !memory_region_is_ram_device(section.mr) &&
         !memory_region_is_protected(section.mr) &&
         (from_guest || !section.readonly);
    memory_region_unref(section.mr);
    if (!ok) {
        return false;
    }
    return address_space_rw(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED,
                            bytes, len, !from_guest) == MEMTX_OK;
}
static void update_irq(UsbGadgetProbe *p)
{
    qemu_set_irq(p->irq, qtest_enabled() && dg_irq(&p->core));
}
static void clear_host(UsbGadgetProbe *p)
{
    p->host_ep = p->host_len = p->actual = 0;
    memset(p->host_data, 0, sizeof(p->host_data));
}
static void probe_reset(void *opaque)
{
    UsbGadgetProbe *p = opaque;
    dg_init(&p->core, p->ram_base, p->ram_size, ram_dma, p);
    clear_host(p);
    p->status = DG_DISCONNECTED;
    update_irq(p);
}
static MemTxResult device_read(void *opaque, hwaddr addr, uint64_t *value,
                               unsigned size, MemTxAttrs attrs)
{
    UsbGadgetProbe *p = opaque;
    uint32_t data = 0;
    (void)attrs;
    if (!qtest_enabled() || size != 4 || addr > UINT32_MAX ||
        !dg_mmio_read(&p->core, (uint32_t)addr, &data)) {
        return MEMTX_ERROR;
    }
    *value = data;
    return MEMTX_OK;
}
static MemTxResult device_write(void *opaque, hwaddr addr, uint64_t value,
                                unsigned size, MemTxAttrs attrs)
{
    UsbGadgetProbe *p = opaque;
    bool ok;
    (void)attrs;
    if (!qtest_enabled() || size != 4 || addr > UINT32_MAX || value > UINT32_MAX) {
        return MEMTX_ERROR;
    }
    ok = dg_mmio_write(&p->core, (uint32_t)addr, (uint32_t)value);
    update_irq(p);
    return ok ? MEMTX_OK : MEMTX_ERROR;
}
static dg_result host_command(UsbGadgetProbe *p, uint32_t cmd)
{
    size_t actual = 0;
    dg_result status;
    p->actual = 0;
    switch (cmd) {
    case TEST_ATTACH:
        clear_host(p);
        dg_attach(&p->core, true);
        return DG_ACK;
    case TEST_DETACH:
        dg_attach(&p->core, false);
        clear_host(p);
        return DG_ACK;
    case TEST_RESET:
        clear_host(p);
        return dg_bus_reset(&p->core);
    case TEST_ENUM_DONE:
        clear_host(p);
        return dg_enum_done(&p->core);
    case TEST_SETUP:
        if (p->host_ep || p->host_len != 8) {
            return DG_BAD_PACKET;
        }
        return dg_setup(&p->core, p->host_data);
    case TEST_OUT:
        if (p->host_ep >= DG_EP_COUNT || p->host_len > DG_MAX_PACKET) {
            return DG_BAD_PACKET;
        }
        status = dg_out(&p->core, p->host_ep, p->host_data, p->host_len);
        if (status == DG_ACK) {
            p->actual = p->host_len;
        }
        return status;
    case TEST_IN:
        /* Never leave stale guest payload after a failed IN. */
        memset(p->host_data, 0, sizeof(p->host_data));
        if (p->host_ep >= DG_EP_COUNT || p->host_len > DG_MAX_PACKET) {
            return DG_BAD_PACKET;
        }
        status = dg_in(&p->core, p->host_ep, p->host_data, p->host_len, &actual);
        if (status == DG_ACK && actual <= p->host_len) {
            p->actual = (uint32_t)actual;
        }
        return status;
    default:
        return DG_UNSUPPORTED;
    }
}
static MemTxResult host_read(void *opaque, hwaddr addr, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    UsbGadgetProbe *p = opaque;
    (void)attrs;
    if (!qtest_enabled() || size != 4 || (addr & 3)) {
        return MEMTX_ERROR;
    }
    switch (addr) {
    case TEST_ID: *value = TEST_MAGIC; return MEMTX_OK;
    case TEST_EP: *value = p->host_ep; return MEMTX_OK;
    case TEST_LEN: *value = p->host_len; return MEMTX_OK;
    case TEST_STATUS: *value = p->status; return MEMTX_OK;
    case TEST_ACTUAL: *value = p->actual; return MEMTX_OK;
    default:
        if (addr >= TEST_DATA && addr - TEST_DATA <= sizeof(p->host_data) - 4) {
            *value = ldl_le_p(p->host_data + (addr - TEST_DATA));
            return MEMTX_OK;
        }
        return MEMTX_ERROR;
    }
}
static MemTxResult host_write(void *opaque, hwaddr addr, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    UsbGadgetProbe *p = opaque;
    (void)attrs;
    if (!qtest_enabled() || size != 4 || (addr & 3) || value > UINT32_MAX) {
        return MEMTX_ERROR;
    }
    switch (addr) {
    case TEST_EP: p->host_ep = (uint32_t)value; return MEMTX_OK;
    case TEST_LEN: p->host_len = (uint32_t)value; return MEMTX_OK;
    case TEST_CMD:
        p->status = host_command(p, (uint32_t)value);
        update_irq(p);
        return MEMTX_OK;
    default:
        if (addr >= TEST_DATA && addr - TEST_DATA <= sizeof(p->host_data) - 4) {
            stl_le_p(p->host_data + (addr - TEST_DATA), (uint32_t)value);
            return MEMTX_OK;
        }
        return MEMTX_ERROR;
    }
}
#define REGS_32BIT_OPS \
    .endianness = DEVICE_LITTLE_ENDIAN, \
    .valid.min_access_size = 4, .valid.max_access_size = 4, .valid.unaligned = false, \
    .impl.min_access_size = 4, .impl.max_access_size = 4, .impl.unaligned = false
static const MemoryRegionOps device_ops = {
    .read_with_attrs = device_read, .write_with_attrs = device_write, REGS_32BIT_OPS,
};
static const MemoryRegionOps host_ops = {
    .read_with_attrs = host_read, .write_with_attrs = host_write, REGS_32BIT_OPS,
};
static XNUDTNode *child(XNUDTNode *parent, const char *name)
{
    GList *it;
    XNUDTNode *found = NULL;
    if (!parent) {
        return NULL;
    }
    for (it = parent->children; it; it = it->next) {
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
static bool compatible(XNUDTNode *node, const char *exact, size_t len)
{
    XNUDTProp *p = node ? arm_get_xnu_devicetree_prop(node, "compatible") : NULL;
    return p && p->length == len && !memcmp(p->value, exact, len);
}
static bool tuple(XNUDTNode *node, uint64_t offset, uint64_t len)
{
    XNUDTProp *reg = node ? arm_get_xnu_devicetree_prop(node, "reg") : NULL;
    return reg && reg->length == 16 && ldq_le_p(reg->value) == offset &&
           ldq_le_p(reg->value + 8) == len;
}
static bool translate(XNUDTProp *ranges, uint64_t off, uint64_t len,
                      uint64_t *physical)
{
    bool found = false;
    unsigned i;
    if (!ranges || !ranges->length || ranges->length % 24 || !len ||
        off > UINT64_MAX - len) {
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
        *physical = target + delta;
        found = true;
    }
    return found;
}
bool apple_t8015_usb_gadget_qtest_prepare(bool requested, XNUDTNode *arm_io,
                                         T8015UsbGadgetProbeLayout *layout,
                                         Error **errp)
{
    const char wrapper_compat[] = "usb-complex,t8015\0usb-complex,t8011";
    const char device_compat[] = "usb-device,t8015\0usb-device,t7000\0usb-device,s5l8900x";
    XNUDTNode *wrapper, *device;
    XNUDTProp *arm_ranges, *usb_ranges, *irq;
    uint64_t wrapper_base = 0, bus_offset = 0, device_base = 0;
    memset(layout, 0, sizeof(*layout));
    if (!requested) {
        return true;
    }
    if (!qtest_enabled()) {
        error_setg(errp, "ASTERION_D22_USB_QTEST_REQUIRED: synthetic USB gadget requires QTest accelerator; no guest USB");
        return false;
    }
    wrapper = child(arm_io, "usb-complex");
    device = child(wrapper, "usb-device");
    arm_ranges = arm_io ? arm_get_xnu_devicetree_prop(arm_io, "ranges") : NULL;
    usb_ranges = wrapper ? arm_get_xnu_devicetree_prop(wrapper, "ranges") : NULL;
    irq = device ? arm_get_xnu_devicetree_prop(device, "interrupts") : NULL;
    if (!compatible(wrapper, wrapper_compat, sizeof(wrapper_compat)) ||
        !compatible(device, device_compat, sizeof(device_compat)) ||
        !tuple(wrapper, UINT64_C(0x30000000), UINT64_C(0x100)) ||
        !tuple(device, UINT64_C(0x100000), DG_D22_APERTURE) ||
        !usb_ranges || usb_ranges->length != 24 ||
        ldq_le_p(usb_ranges->value) != 0 ||
        ldq_le_p(usb_ranges->value + 8) != UINT64_C(0x30000000) ||
        ldq_le_p(usb_ranges->value + 16) != UINT64_C(0x700000) ||
        !translate(arm_ranges, UINT64_C(0x30000000), UINT64_C(0x100), &wrapper_base) ||
        !translate(usb_ranges, UINT64_C(0x100000), DG_D22_APERTURE, &bus_offset) ||
        !translate(arm_ranges, bus_offset, DG_D22_APERTURE, &device_base) ||
        wrapper_base != DG_D22_WRAPPER || device_base != DG_D22_BASE ||
        !irq || irq->length != 4 || ldl_le_p(irq->value) != DG_D22_IRQ) {
        error_setg(errp, "ASTERION_D22_USB_QTEST_LAYOUT_REJECTED: unexpected D22 USB gadget device-tree layout");
        return false;
    }
    layout->requested = true;
    layout->base = device_base;
    return true;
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
bool apple_t8015_usb_gadget_qtest_create(Object *owner,
                                        const T8015UsbGadgetProbeLayout *layout,
                                        MemoryRegion *sysram, hwaddr ram_base,
                                        DeviceState *aic, Error **errp)
{
    UsbGadgetProbe *p;
    if (!layout->requested) {
        return true;
    }
    if (!qtest_enabled() || !sysram || !aic || layout->base != DG_D22_BASE ||
        !unmapped(layout->base, DG_HW_PAGE) ||
        !unmapped(layout->base + DG_TEST_PAGE, DG_HW_PAGE)) {
        error_setg(errp, "ASTERION_D22_USB_QTEST_CREATE_REJECTED: prerequisite or MMIO overlap");
        return false;
    }
    p = g_new0(UsbGadgetProbe, 1);
    p->ram = sysram; p->ram_base = ram_base; p->ram_size = memory_region_size(sysram);
    p->irq = qdev_get_gpio_in(aic, DG_D22_IRQ);
    if (!dg_init(&p->core, p->ram_base, p->ram_size, ram_dma, p)) {
        g_free(p);
        error_setg(errp, "ASTERION_D22_USB_QTEST_CREATE_REJECTED: invalid RAM");
        return false;
    }
    /* Board lifetime, QTest only, no hotplug/migration/TCG exposure. */
    memory_region_init_io(&p->device_mmio, owner, &device_ops, p,
                          "t8015.usb-gadget-qtest.device", DG_HW_PAGE);
    memory_region_init_io(&p->host_mmio, owner, &host_ops, p,
                          "t8015.usb-gadget-qtest.host-fixture", DG_HW_PAGE);
    memory_region_add_subregion(get_system_memory(), layout->base, &p->device_mmio);
    memory_region_add_subregion(get_system_memory(), layout->base + DG_TEST_PAGE, &p->host_mmio);
    probe_reset(p);
    qemu_register_reset(probe_reset, p);
    fprintf(stderr, "ASTERION_D22_USB_GADGET_QTEST_MODE_ONLY: synthetic host tokens, not Apple USB\n");
    return true;
}
