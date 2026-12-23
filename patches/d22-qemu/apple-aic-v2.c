// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v2 behavioural model for the D22 iPhone X QEMU machine.
 *
 * D22 QEMU machine skeleton is derived from KpwnZ/d22-qemu.
 * Copyright (C) 2024 Xiao
 *
 * Experimental single-boot-CPU model. Per-CPU event pages, six-core
 * fast-IPI system registers and full IRQ_CFG semantics remain unimplemented.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu-common.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "hw/irq.h"
#include "hw/arm/apple-aic.h"

#define AIC2_VERSION             0x0000
#define AIC2_INFO1               0x0004
#define AIC2_INFO3               0x000c
#define AIC2_RESET               0x0010
#define AIC2_RESET_RESET         (1u << 0)
#define AIC2_CONFIG              0x0014
#define AIC2_CONFIG_ENABLE       (1u << 0)

#define AIC2_IRQ_CFG             0x2000
#define AIC2_EVENT               0x0000
#define AIC_MAX_IRQ              0x400

#define AIC_EVENT_TYPE_IRQ       1
#define AIC_EVENT_TYPE_SHIFT     16
#define AIC_IRQ_WORD(irq)        ((irq) >> 5)
#define AIC_IRQ_BIT(irq)         (1u << ((irq) & 31))
#define AIC_IRQ_CFG_TARGET       0x0f

static void apple_aic_update(AppleAICState *aic)
{
    bool active = false;
    unsigned irq;

    if (aic->config & AIC2_CONFIG_ENABLE) {
        for (irq = 0; irq < aic->irq_cnt; irq++) {
            uint32_t bit = AIC_IRQ_BIT(irq);
            unsigned word = AIC_IRQ_WORD(irq);

            if (!(aic->mask[word] & bit) &&
                (aic->irq_level[irq] || (aic->sw_pending[word] & bit))) {
                active = true;
                break;
            }
        }
    }

    if (aic->cpus_cnt && aic->irqs) {
        qemu_set_irq(aic->irqs[0], active);
    }
}

static uint32_t apple_aic_next_event(AppleAICState *aic)
{
    unsigned irq;

    if (!(aic->config & AIC2_CONFIG_ENABLE)) {
        return 0;
    }

    for (irq = 0; irq < aic->irq_cnt; irq++) {
        uint32_t bit = AIC_IRQ_BIT(irq);
        unsigned word = AIC_IRQ_WORD(irq);

        if (!(aic->mask[word] & bit) &&
            (aic->irq_level[irq] || (aic->sw_pending[word] & bit))) {
            /* AIC event reads auto-ack and mask the selected source. */
            aic->mask[word] |= bit;
            aic->sw_pending[word] &= ~bit;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IRQ << AIC_EVENT_TYPE_SHIFT) | irq;
        }
    }

    return 0;
}

static uint32_t apple_aic_read_core(AppleAICState *aic, hwaddr offset)
{
    unsigned index;
    unsigned word;

    switch (offset) {
    case AIC2_VERSION:
        return 2;
    case AIC2_INFO1:
        /* One die, and the number of implemented IRQs. */
        return aic->irq_cnt;
    case AIC2_INFO3:
        /* Max IRQ index and max die index; both are zero-based limits here. */
        return (aic->max_irq & 0xffff);
    case AIC2_CONFIG:
        return aic->config;
    default:
        break;
    }

    if (offset >= aic->irq_cfg_base &&
        offset < aic->sw_set_base &&
        !(offset & 3)) {
        index = (offset - aic->irq_cfg_base) / 4;
        return aic->irq_cfg[index];
    }

    if (offset >= aic->sw_set_base &&
        offset < aic->sw_clr_base &&
        !(offset & 3)) {
        word = (offset - aic->sw_set_base) / 4;
        return aic->sw_pending[word];
    }

    if (offset >= aic->mask_set_base &&
        offset < aic->mask_clr_base &&
        !(offset & 3)) {
        word = (offset - aic->mask_set_base) / 4;
        return aic->mask[word];
    }

    if (offset >= aic->hw_state_base &&
        offset < aic->layout_end &&
        !(offset & 3)) {
        uint32_t value = 0;
        word = (offset - aic->hw_state_base) / 4;
        for (index = word * 32;
             index < MIN((word + 1) * 32, aic->irq_cnt); index++) {
            if (aic->irq_level[index]) {
                value |= AIC_IRQ_BIT(index);
            }
        }
        return value;
    }

    return 0;
}

static void apple_aic_write_core(AppleAICState *aic,
                                 hwaddr offset, uint32_t value)
{
    unsigned index;
    unsigned word;

    if (offset == AIC2_RESET) {
        if (value & AIC2_RESET_RESET) {
            memset(aic->sw_pending, 0, aic->mask_words * sizeof(uint32_t));
            memset(aic->mask, 0xff, aic->mask_words * sizeof(uint32_t));
            memset(aic->irq_level, 0, aic->irq_cnt * sizeof(uint8_t));
            memset(aic->irq_cfg, 0, aic->max_irq * sizeof(uint32_t));
            aic->config = 0;
            apple_aic_update(aic);
        }
        return;
    }

    if (offset == AIC2_CONFIG) {
        aic->config = value & AIC2_CONFIG_ENABLE;
        apple_aic_update(aic);
        return;
    }

    if (offset >= aic->irq_cfg_base &&
        offset < aic->sw_set_base &&
        !(offset & 3)) {
        index = (offset - aic->irq_cfg_base) / 4;
        /* Store the documented target/delay fields; other bits are reserved. */
        aic->irq_cfg[index] = value & 0xff;
        return;
    }

    if (offset >= aic->sw_set_base &&
        offset < aic->sw_clr_base &&
        !(offset & 3)) {
        word = (offset - aic->sw_set_base) / 4;
        aic->sw_pending[word] |= value;
    } else if (offset >= aic->sw_clr_base &&
               offset < aic->mask_set_base &&
               !(offset & 3)) {
        word = (offset - aic->sw_clr_base) / 4;
        aic->sw_pending[word] &= ~value;
    } else if (offset >= aic->mask_set_base &&
               offset < aic->mask_clr_base &&
               !(offset & 3)) {
        word = (offset - aic->mask_set_base) / 4;
        aic->mask[word] |= value;
    } else if (offset >= aic->mask_clr_base &&
               offset < aic->hw_state_base &&
               !(offset & 3)) {
        word = (offset - aic->mask_clr_base) / 4;
        aic->mask[word] &= ~value;
    }

    apple_aic_update(aic);
}

static uint64_t apple_aic_core_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || (offset & 3) || offset >= aic->mapping_size) {
        return 0;
    }
    return apple_aic_read_core(aic, offset);
}

static void apple_aic_core_write(void *opaque, hwaddr offset,
                                 uint64_t value, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || (offset & 3) || offset >= aic->mapping_size) {
        return;
    }
    apple_aic_write_core(aic, offset, value);
}

static uint64_t apple_aic_event_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (size != 4 || offset != AIC2_EVENT) {
        return 0;
    }
    return apple_aic_next_event(aic);
}

static void apple_aic_event_write(void *opaque, hwaddr offset,
                                  uint64_t value, unsigned size)
{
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
    aic->sw_pending = g_new0(uint32_t, aic->mask_words);
    aic->mask = g_new(uint32_t, aic->mask_words);
    aic->irq_level = g_new0(uint8_t, aic->irq_cnt);
    memset(aic->mask, 0xff, aic->mask_words * sizeof(uint32_t));
}

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node)
{
    DeviceState *dev;
    AppleAICState *aic;
    XNUDTProp *prop;
    uint32_t reg_words;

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
    assert(prop != NULL && prop->length > 0 && !(prop->length % 4));
    aic->irq_cnt = (prop->length / 4) * 32;
    aic->max_irq = aic->irq_cnt;
    aic->mask_words = DIV_ROUND_UP(aic->max_irq, 32);
    reg_words = aic->mask_words * sizeof(uint32_t);

    aic->irq_cfg_base = AIC2_IRQ_CFG;
    aic->sw_set_base = aic->irq_cfg_base + aic->max_irq * sizeof(uint32_t);
    aic->sw_clr_base = aic->sw_set_base + reg_words;
    aic->mask_set_base = aic->sw_clr_base + reg_words;
    aic->mask_clr_base = aic->mask_set_base + reg_words;
    aic->hw_state_base = aic->mask_clr_base + reg_words;
    aic->layout_end = aic->hw_state_base + reg_words;

    assert(aic->irq_cnt > 0 && aic->irq_cnt <= AIC_MAX_IRQ);
    assert(aic->mapping_size >= aic->layout_end);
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
    memset(aic->sw_pending, 0, aic->mask_words * sizeof(uint32_t));
    memset(aic->mask, 0xff, aic->mask_words * sizeof(uint32_t));
    memset(aic->irq_level, 0, aic->irq_cnt * sizeof(uint8_t));
    memset(aic->irq_cfg, 0, aic->max_irq * sizeof(uint32_t));
    aic->config = 0;
    apple_aic_update(aic);
}

static void apple_aic_class_init(ObjectClass *c, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(c);
    (void)data;
    dc->desc = "Apple AIC v2 (D22 single-CPU behavioural model)";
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
