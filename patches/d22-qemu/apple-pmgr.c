// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple T8015 PMGR register model for the D22 iPhone X QEMU machine.
 *
 * The register fields and power-state protocol follow the upstream Linux
 * apple,pmgr-pwrstate binding/driver. This model implements the MMIO
 * register interface and immediate target-to-actual state transitions.
 * It does not physically gate clocks, reset lines, or power rails.
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "hw/sysbus.h"
#include "hw/arm/xnu.h"
#include "hw/misc/apple-pmgr.h"

#define TYPE_APPLE_T8015_PMGR "apple.t8015-pmgr"
OBJECT_DECLARE_SIMPLE_TYPE(ApplePMGRState, APPLE_T8015_PMGR)

#define PMGR_RESET        (1u << 31)
#define PMGR_AUTO_ENABLE  (1u << 28)
#define PMGR_PS_AUTO      (0x0fu << 24)
#define PMGR_PS_MIN       (0x0fu << 16)
#define PMGR_PARENT_OFF   (1u << 11)
#define PMGR_DEV_DISABLE  (1u << 10)
#define PMGR_WAS_CLKGATED (1u << 9)
#define PMGR_WAS_PWRGATED (1u << 8)
#define PMGR_PS_ACTUAL    (0x0fu << 4)
#define PMGR_PS_TARGET    (0x0fu)

#define PMGR_PS_ACTIVE    0x0fu
#define PMGR_PS_CLKGATE   0x04u
#define PMGR_PS_PWRGATE   0x00u

struct ApplePMGRState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    uint32_t *registers;
    bool *power_state_register;
    uint64_t size;
    unsigned register_count;
};

static uint32_t apple_pmgr_read_reg(ApplePMGRState *s, hwaddr offset)
{
    unsigned index = offset >> 2;

    if (index >= s->register_count) {
        return 0;
    }
    return s->registers[index];
}

static void apple_pmgr_write_power_state(ApplePMGRState *s,
                                         unsigned index, uint32_t value)
{
    uint32_t old = s->registers[index];
    uint32_t actual = (value & PMGR_PS_TARGET) << 4;
    uint32_t flags = old & (PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED);

    /* The WAS_* bits are hardware status flags and are write-one-to-clear. */
    flags &= ~(value & (PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED));

    /*
     * A guest power-domain request is completed immediately in this model:
     * PS_ACTUAL follows PS_TARGET. The host does not actually gate power.
     * Keep the rest of the writable PMGR state bits as programmed by XNU.
     */
    s->registers[index] =
        (value & ~(PMGR_PS_ACTUAL | PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED)) |
        actual | flags;
}

static uint64_t apple_pmgr_read(void *opaque, hwaddr offset, unsigned size)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(opaque);

    if (size != 4 || (offset & 3) || offset >= s->size) {
        return 0;
    }
    return apple_pmgr_read_reg(s, offset);
}

static void apple_pmgr_write(void *opaque, hwaddr offset,
                             uint64_t value64, unsigned size)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(opaque);
    unsigned index;
    uint32_t value = value64;

    if (size != 4 || (offset & 3) || offset >= s->size) {
        return;
    }

    index = offset >> 2;
    if (s->power_state_register[index]) {
        apple_pmgr_write_power_state(s, index, value);
    } else {
        /* Unclassified PMGR registers are retained as ordinary MMIO state. */
        s->registers[index] = value;
    }
}

static const MemoryRegionOps apple_pmgr_ops = {
    .read = apple_pmgr_read,
    .write = apple_pmgr_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static void apple_pmgr_reset(DeviceState *dev)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(dev);
    unsigned index;

    memset(s->registers, 0, s->register_count * sizeof(uint32_t));
    for (index = 0; index < s->register_count; index++) {
        if (s->power_state_register[index]) {
            s->registers[index] =
                (PMGR_PS_ACTIVE << 4) | PMGR_PS_ACTIVE;
        }
    }
}

static void apple_pmgr_init(Object *obj)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(obj);
    SysBusDevice *bus = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &apple_pmgr_ops, s,
                          TYPE_APPLE_T8015_PMGR, 4);
    sysbus_init_mmio(bus, &s->iomem);
}

static void apple_pmgr_finalize(Object *obj)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(obj);

    g_free(s->registers);
    g_free(s->power_state_register);
}

static void apple_pmgr_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->reset = apple_pmgr_reset;
    dc->user_creatable = true;
    (void)data;
}

static const TypeInfo apple_pmgr_info = {
    .name = TYPE_APPLE_T8015_PMGR,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(ApplePMGRState),
    .instance_init = apple_pmgr_init,
    .instance_finalize = apple_pmgr_finalize,
    .class_init = apple_pmgr_class_init,
};

static void apple_pmgr_register_types(void)
{
    type_register_static(&apple_pmgr_info);
}

type_init(apple_pmgr_register_types);

static void apple_pmgr_mark_power_domains(ApplePMGRState *s, XNUDTNode *node)
{
    GList *entry;

    for (entry = node->children; entry != NULL; entry = entry->next) {
        XNUDTNode *child = entry->data;
        XNUDTProp *reg = arm_get_xnu_devicetree_prop(child, "reg");
        XNUDTProp *label = arm_get_xnu_devicetree_prop(child, "label");
        uint32_t offset;
        unsigned index;

        /* PMGR subnodes with label+reg describe individual power domains. */
        if (reg == NULL || reg->length < 4 || label == NULL) {
            continue;
        }

        offset = ldl_le_p(reg->value);
        if ((offset & 3) != 0 || (uint64_t)offset + 4 > s->size) {
            continue;
        }

        index = offset >> 2;
        s->power_state_register[index] = true;
        s->registers[index] = (PMGR_PS_ACTIVE << 4) | PMGR_PS_ACTIVE;
    }
}

DeviceState *apple_pmgr_create(hwaddr soc_base, XNUDTNode *node)
{
    DeviceState *dev;
    SysBusDevice *bus;
    ApplePMGRState *s;
    XNUDTProp *reg;
    uint64_t offset;

    g_return_val_if_fail(node != NULL, NULL);

    /*
     * Keep the device-tree lookup trace until the T8015 PMGR handoff has
     * passed CI. Do not dereference GList::data here: the point is to expose
     * bad links/pointers without turning the diagnostic into another crash.
     */
    fprintf(stderr,
            "ASTERION_D22_PMGR_NODE node=%p nprops=%u properties=%p children=%p\\n",
            node, node->nprops, node->properties, node->children);
    {
        GList *item = node->properties;
        unsigned item_index = 0;

        while (item != NULL && item_index < MIN(node->nprops, 64u)) {
            fprintf(stderr,
                    "ASTERION_D22_PMGR_PROP index=%u list=%p data=%p next=%p prev=%p\\n",
                    item_index, item, item->data, item->next, item->prev);
            item = item->next;
            item_index++;
        }
        fprintf(stderr, "ASTERION_D22_PMGR_PROP_COUNT_SEEN=%u\\n", item_index);
    }

    reg = arm_get_xnu_devicetree_prop(node, "reg");
    fprintf(stderr, "ASTERION_D22_PMGR_REG_POINTER=%p\\n", reg);
    g_return_val_if_fail(reg != NULL && reg->length >= 16, NULL);

    offset = ldq_le_p(reg->value);
    dev = qdev_new(TYPE_APPLE_T8015_PMGR);
    s = APPLE_T8015_PMGR(dev);
    s->size = ldq_le_p(reg->value + 8);
    if (s->size < 4 || (s->size & 3) != 0 || s->size > 0x100000) {
        error_report("Invalid T8015 PMGR MMIO window size: 0x%" PRIx64,
                     s->size);
        object_unref(OBJECT(dev));
        return NULL;
    }

    s->register_count = s->size / sizeof(uint32_t);
    s->registers = g_new0(uint32_t, s->register_count);
    s->power_state_register = g_new0(bool, s->register_count);
    memory_region_set_size(&s->iomem, s->size);
    apple_pmgr_mark_power_domains(s, node);

    bus = SYS_BUS_DEVICE(dev);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map(bus, 0, soc_base + offset);

    return dev;
}
