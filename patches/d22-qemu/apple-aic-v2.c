// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v2 behavioural model for the D22 iPhone X QEMU machine.
 *
 * The D22 QEMU machine skeleton is derived from KpwnZ/d22-qemu.
 * Copyright (C) 2024 Xiao
 *
 * This file is distributed under the GNU General Public License version 3
 * or (at your option) any later version. It is an experimental model, not
 * a claim of cycle-accurate A11 interrupt-controller emulation.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu-common.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "hw/irq.h"
#include "hw/arm/apple-aic.h"

#define AIC_VERSION              0x0000
#define AIC_INFO1                0x0004
#define AIC_INFO3                0x000c
#define AIC2_CONFIG              0x0014
#define AIC2_CONFIG_ENABLE       (1u << 0)

#define AIC2_IRQ_CFG             0x2000
#define AIC_EVENT                0x0000 /* Separate event MMIO window. */

#define AIC_MAX_IRQ              0x400
#define AIC_MASK_WORDS           (AIC_MAX_IRQ / 32)
#define AIC_SW_SET               (AIC2_IRQ_CFG + AIC_MAX_IRQ * 4)
#define AIC_SW_CLR               (AIC_SW_SET + AIC_MASK_WORDS * 4)
#define AIC_MASK_SET             (AIC_SW_CLR + AIC_MASK_WORDS * 4)
#define AIC_MASK_CLR             (AIC_MASK_SET + AIC_MASK_WORDS * 4)
#define AIC_HW_STATE             (AIC_MASK_CLR + AIC_MASK_WORDS * 4)
#define AIC2_LAYOUT_END          (AIC_HW_STATE + AIC_MASK_WORDS * 4)

#define AIC_EVENT_TYPE_IRQ       1
#define AIC_EVENT_IRQ_MASK       0xffff
#define AIC_EVENT_TYPE_SHIFT     16
#define AIC_EVENT_DIE_SHIFT      24
#define AIC_IRQ_WORD(irq)        ((irq) >> 5)
#define AIC_IRQ_BIT(irq)         (1u << ((irq) & 31))

static void apple_aic_update(AppleAICState *aic)
{
    bool active = false;
    unsigned irq;

    if (aic->config & AIC2_CONFIG_ENABLE) {
        for (irq = 0; irq < aic->irq_cnt; irq++) {
            uint32_t bit = AIC_IRQ_BIT(irq);
            unsigned word = AIC_IRQ_WORD(irq);

            if ((aic->mask[word] & bit) == 0 &&
                ((aic->irq_level[irq] != 0) ||
                 ((aic->sw_pending[word] & bit) != 0))) {
                active = true;
                break;
            }
        }
    }

    if (aic->cpus_cnt > 0 && aic->irqs) {
        qemu_set_irq(aic->irqs[0], active);
    }
}

static uint32_t apple_aic_next_event(AppleAICState *aic)
{
    unsigned irq;

    if (!(aic->config & AIC2_CONFIG_ENABLE)) {
        return 0;
    }

    /* AIC v2 reports the lowest pending, unmasked IRQ for the boot CPU. */
    for (irq = 0; irq < aic->irq_cnt; irq++) {
        uint32_t bit = AIC_IRQ_BIT(irq);
        unsigned word = AIC_IRQ_WORD(irq);

        if ((aic->mask[word] & bit) == 0 &&
            ((aic->irq_level[irq] != 0) ||
             ((aic->sw_pending[word] & bit) != 0))) {
            /*
             * Reading the event register acknowledges and masks the IRQ.
             * The guest unmasks it again after completing its handler.
             */
            aic->mask[word] |= bit;
            aic->sw_pending[word] &= ~bit;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IRQ << AIC_EVENT_TYPE_SHIFT) |
                   (irq & AIC_EVENT_IRQ_MASK);
        }
    }

    return 0;
}

static uint32_t apple_aic_read_core(AppleAICState *aic, hwaddr offset)
{
    unsigned irq;
    unsigned word;

    switch (offset) {
    case AIC_VERSION:
        return 2;
    case AIC_INFO1:
        /* One interrupt die; count comes from the D22 ipid-mask property. */
        return aic->irq_cnt & 0xffff;
    case AIC_INFO3:
        /* The model exposes a 32-aligned table sized to its input lines. */
        return (aic->max_irq & 0xffff) | (1u << 24);
    case AIC2_CONFIG:
        return aic->config;
    default:
        break;
    }

    if (offset >= AIC2_IRQ_CFG &&
        offset < AIC2_IRQ_CFG + aic->max_irq * 4 &&
        (offset & 3) == 0) {
        irq = (offset - AIC2_IRQ_CFG) / 4;
        return aic->irq_cfg[irq];
    }

    if (offset >= AIC_SW_SET &&
        offset < AIC_SW_SET + (aic->max_irq / 32) * 4 &&
        (offset & 3) == 0) {
        word = (offset - AIC_SW_SET) / 4;
        return aic->sw_pending[word];
    }

    if (offset >= AIC_MASK_SET &&
        offset < AIC_MASK_SET + (aic->max_irq / 32) * 4 &&
        (offset & 3) == 0) {
        word = (offset - AIC_MASK_SET) / 4;
        return aic->mask[word];
    }

    if (offset >= AIC_HW_STATE &&
        offset < AIC_HW_STATE + (aic->max_irq / 32) * 4 &&
        (offset & 3) == 0) {
        uint32_t value = 0;
        word = (offset - AIC_HW_STATE) / 4;
        for (irq = word * 32; irq < MIN((word + 1) * 32, aic->irq_cnt); irq++) {
            if (aic->irq_level[irq]) {
                value |= AIC_IRQ_BIT(irq);
            }
        }
        return value;
    }

    return 0;
}

static void apple_aic_write_core(AppleAICState *aic,
                                 hwaddr offset, uint32_t value)
{
    unsigned irq;
    unsigned word;

    if (offset == AIC2_CONFIG) {
        aic->config = value & AIC2_CONFIG_ENABLE;
        apple_aic_update(aic);
        return;
    }

    if (offset >= AIC2_IRQ_CFG &&
        offset < AIC2_IRQ_CFG + aic->max_irq * 4 &&
        (offset & 3) == 0) {
        irq = (offset - AIC2_IRQ_CFG) / 4;
        aic->irq_cfg[irq] = value;
        return;
    }

    if (offset >= AIC_SW_SET &&
        offset < AIC_SW_SET + (aic->max_irq / 32) * 4 &&
        (offset & 3) == 0) {
        word = (offset - AIC_SW_SET) / 4;
        aic->sw_pending[word] |= value;
    } else if (offset >= AIC_SW_CLR &&
               offset < AIC_SW_CLR + (aic->max_irq / 32) * 4 &&
               (offset & 3) == 0) {
        word = (offset - AIC_SW_CLR) / 4;
        aic->sw_pending[word] &= ~value;
    } else if (offset >= AIC_MASK_SET &&
               offset < AIC_MASK_SET + (aic->max_irq / 32) * 4 &&
               (offset & 3) == 0) {
        word = (offset - AIC_MASK_SET) / 4;
        aic->mask[word] |= value;
    } else if (offset >= AIC_MASK_CLR &&
               offset < AIC_MASK_CLR + (aic->max_irq / 32) * 4 &&
               (offset & 3) == 0) {
        word = (offset - AIC_MASK_CLR) / 4;
        aic->mask[word] &= ~value;
    }

    apple_aic_update(aic);
}

static uint64_t apple_aic_core_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || (offset & 3) != 0 || offset >= aic->mapping_size) {
        return 0;
    }
    return apple_aic_read_core(aic, offset);
}

static void apple_aic_core_write(void *opaque, hwaddr offset,
                                 uint64_t value, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || (offset & 3) != 0 || offset >= aic->mapping_size) {
        return;
    }
    apple_aic_write_core(aic, offset, value);
}

static uint64_t apple_aic_event_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || offset != AIC_EVENT) {
        return 0;
    }
    return apple_aic_next_event(aic);
}

static void apple_aic_event_write(void *opaque, hwaddr offset,
                                  uint64_t value, unsigned size)
{
    /* The AIC v2 event aperture is read-only from the guest. */
    (void)opaque;
    (void)offset;
    (void)value;
    (void)size;
}

static const MemoryRegionOps apple_aic_core_ops = {
    .read = apple_aic_core_read,
    .write = apple_aic_core_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static const MemoryRegionOps apple_aic_event_ops = {
    .read = apple_aic_event_read,
    .write = apple_aic_event_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static void apple_aic_set_irq(void *opaque, int irq, int level)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (irq < 0 || (unsigned)irq >= aic->irq_cnt) {
        return;
    }

    aic->irq_level[irq] = !!level;
    apple_aic_update(aic);
}

static void init_apple_aic(Object *opaque)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    SysBusDevice *s = SYS_BUS_DEVICE(opaque);
    unsigned cpu;

    aic->chip.iomem = g_new0(MemoryRegion, 1);
    aic->chip.event_iomem = g_new0(MemoryRegion, 1);

    memory_region_init_io(aic->chip.iomem, OBJECT(aic),
                          &apple_aic_core_ops, opaque,
                          "apple-aic-v2-core", aic->mapping_size);
    memory_region_init_io(aic->chip.event_iomem, OBJECT(aic),
                          &apple_aic_event_ops, opaque,
                          "apple-aic-v2-event", aic->event_mapping_size);

    aic->irqs = g_new0(qemu_irq, aic->cpus_cnt);
    qdev_init_gpio_in(DEVICE(opaque), apple_aic_set_irq, aic->irq_cnt);
    qdev_init_gpio_out(DEVICE(opaque), aic->irqs, aic->cpus_cnt);
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        sysbus_init_irq(s, &aic->irqs[cpu]);
    }

    aic->irq_cfg = g_new0(uint32_t, aic->max_irq);
    aic->sw_pending = g_new0(uint32_t, aic->max_irq / 32);
    aic->mask = g_new(uint32_t, aic->max_irq / 32);
    aic->irq_level = g_new0(uint8_t, aic->irq_cnt);

    memset(aic->mask, 0xff, (aic->max_irq / 32) * sizeof(uint32_t));
}

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node)
{
    DeviceState *dev;
    AppleAICState *aic;
    XNUDTProp *prop;

    assert(node != NULL);
    dev = qdev_new(TYPE_APPLE_AIC);
    aic = APPLE_AIC(dev);

    prop = arm_get_xnu_devicetree_prop(node, "#main-cpus");
    assert(prop != NULL && prop->length >= sizeof(uint32_t));
    stl_le_p(prop->value, cpus_cnt);

    prop = arm_get_xnu_devicetree_prop(node, "reg");
    assert(prop != NULL && prop->length >= 32);
    aic->mapping_base = soc_base + ldq_le_p(prop->value);
    aic->mapping_size = ldq_le_p(prop->value + 8);
    aic->event_mapping_base = soc_base + ldq_le_p(prop->value + 16);
    aic->event_mapping_size = ldq_le_p(prop->value + 24);

    prop = arm_get_xnu_devicetree_prop(node, "ipid-mask");
    assert(prop != NULL && prop->length > 0 && (prop->length % 4) == 0);
    aic->ipid_cnt = prop->length / 4;
    aic->irq_cnt = aic->ipid_cnt * 32;
    aic->max_irq = ROUND_UP(aic->irq_cnt, 32);

    assert(aic->irq_cnt > 0 && aic->irq_cnt <= AIC_MAX_IRQ);
    assert(aic->mapping_size >= AIC2_LAYOUT_END);
    assert(aic->event_mapping_size >= sizeof(uint32_t));
    assert(cpus_cnt > 0);

    aic->cpus_cnt = cpus_cnt;
    aic->config = 0;

    init_apple_aic(OBJECT(dev));
    return aic;
}

static void apple_aic_realize(DeviceState *dev, Error **errp)
{
    (void)dev;
    (void)errp;
}

static void reset_apple_aic(DeviceState *dev)
{
    AppleAICState *aic = APPLE_AIC(dev);

    if (!aic->mask) {
        return;
    }

    memset(aic->sw_pending, 0, (aic->max_irq / 32) * sizeof(uint32_t));
    memset(aic->mask, 0xff, (aic->max_irq / 32) * sizeof(uint32_t));
    memset(aic->irq_level, 0, aic->irq_cnt * sizeof(uint8_t));
    memset(aic->irq_cfg, 0, aic->max_irq * sizeof(uint32_t));
    aic->config = 0;
    apple_aic_update(aic);
}

static void apple_aic_class_init(ObjectClass *c, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(c);
    dc->desc = "Apple AIC v2 (D22 behavioural model)";
    dc->realize = apple_aic_realize;
    dc->reset = reset_apple_aic;
}

static const TypeInfo apple_aic_info = {
    .name = TYPE_APPLE_AIC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleAICState),
    .class_init = apple_aic_class_init,
};

static void apple_aic_register_types(void)
{
    type_register_static(&apple_aic_info);
}

type_init(apple_aic_register_types);
