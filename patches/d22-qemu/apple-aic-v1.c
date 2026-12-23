// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v1 device model for the D22 iPhone X QEMU machine.
 *
 * Based on the D22 QEMU Apple AIC device originally authored by Xiao.
 * Copyright (C) 2024 Xiao
 *
 * This file is distributed under the GNU General Public License version 3
 * or (at your option) any later version. It is an experimental behavioural
 * model, not a claim of cycle-accurate A11 interrupt-controller emulation.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu-common.h"
#include "qemu/module.h"
#include "hw/irq.h"
#include "hw/arm/apple-aic.h"

#define AIC_INFO                 0x0004
#define AIC_CONFIG               0x0010
#define AIC_WHOAMI               0x2000
#define AIC_EVENT                0x2004
#define AIC_IPI_SEND             0x2008
#define AIC_IPI_ACK              0x200c
#define AIC_IPI_MASK_SET         0x2024
#define AIC_IPI_MASK_CLR         0x2028
#define AIC_TARGET_CPU           0x3000
#define AIC_MAX_IRQ              0x400
#define AIC_SW_SET               (AIC_TARGET_CPU + AIC_MAX_IRQ * 4)
#define AIC_SW_CLR               (AIC_SW_SET + (AIC_MAX_IRQ / 32) * 4)
#define AIC_MASK_SET             (AIC_SW_CLR + (AIC_MAX_IRQ / 32) * 4)
#define AIC_MASK_CLR             (AIC_MASK_SET + (AIC_MAX_IRQ / 32) * 4)
#define AIC_HW_STATE             (AIC_MASK_CLR + (AIC_MAX_IRQ / 32) * 4)
#define AIC_EVENT_TYPE_IRQ       1
#define AIC_EVENT_TYPE_IPI       4
#define AIC_EVENT_IPI_OTHER      1
#define AIC_EVENT_IPI_SELF       2
#define AIC_IPI_OTHER            (1u << 0)
#define AIC_IPI_SELF             (1u << 31)
#define AIC_CPU_IPI_SET(cpu)     (0x5008 + ((cpu) << 7))
#define AIC_CPU_IPI_CLR(cpu)     (0x500c + ((cpu) << 7))
#define AIC_CPU_IPI_MASK_SET(cpu) (0x5024 + ((cpu) << 7))
#define AIC_CPU_IPI_MASK_CLR(cpu) (0x5028 + ((cpu) << 7))
#define AIC_IRQ_WORD(irq)        ((irq) >> 5)
#define AIC_IRQ_BIT(irq)         (1u << ((irq) & 31))
#define AIC_MASK_WORDS           (AIC_MAX_IRQ / 32)

static void apple_aic_update(AppleAICState *aic)
{
    unsigned cpu;
    unsigned irq;

    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        bool active = false;

        for (irq = 0; irq < aic->irq_cnt; irq++) {
            uint32_t bit = AIC_IRQ_BIT(irq);
            unsigned word = AIC_IRQ_WORD(irq);

            if ((aic->mask[word] & bit) == 0 &&
                (aic->target_cpu[irq] & (1u << cpu)) != 0 &&
                ((aic->irq_level[irq] != 0) ||
                 ((aic->sw_pending[word] & bit) != 0))) {
                active = true;
                break;
            }
        }

        if (cpu < aic->cpus_cnt && aic->ipi_pending && aic->ipi_mask &&
            (aic->ipi_pending[cpu] & ~aic->ipi_mask[cpu]) != 0) {
            active = true;
        }

        if (cpu < aic->cpus_cnt && aic->irqs) {
            qemu_set_irq(aic->irqs[cpu], active);
        }
    }
}

static uint32_t apple_aic_next_event(AppleAICState *aic)
{
    unsigned irq;

    /* The AIC v1 event register prioritises the lowest-numbered HW IRQ. */
    for (irq = 0; irq < aic->irq_cnt; irq++) {
        uint32_t bit = AIC_IRQ_BIT(irq);
        unsigned word = AIC_IRQ_WORD(irq);

        if ((aic->mask[word] & bit) == 0 &&
            (aic->target_cpu[irq] & 1u) != 0 &&
            ((aic->irq_level[irq] != 0) ||
             ((aic->sw_pending[word] & bit) != 0))) {
            /* Reading EVENT acknowledges and masks the selected IRQ. */
            aic->mask[word] |= bit;
            aic->sw_pending[word] &= ~bit;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IRQ << 16) | irq;
        }
    }

    /* This D22 machine currently exposes one CPU. Normal IPI delivery is
     * modelled for that CPU; A11 fast-IPI system-register behaviour is not. */
    if (aic->cpus_cnt > 0) {
        uint32_t pending = aic->ipi_pending[0] & ~aic->ipi_mask[0];

        if (pending & AIC_IPI_OTHER) {
            aic->ipi_pending[0] &= ~AIC_IPI_OTHER;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IPI << 16) | AIC_EVENT_IPI_OTHER;
        }
        if (pending & AIC_IPI_SELF) {
            aic->ipi_pending[0] &= ~AIC_IPI_SELF;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IPI << 16) | AIC_EVENT_IPI_SELF;
        }
    }

    return 0;
}

static uint64_t apple_aic_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    uint32_t value = 0;
    unsigned irq;
    unsigned cpu;

    if (size != 4) {
        return 0;
    }

    switch (offset) {
    case AIC_INFO:
        value = aic->irq_cnt & 0xffff;
        break;
    case AIC_CONFIG:
        value = aic->config;
        break;
    case AIC_WHOAMI:
        /* The upstream D22 board currently instantiates only CPU 0. */
        value = 0;
        break;
    case AIC_EVENT:
        value = apple_aic_next_event(aic);
        break;
    default:
        if (offset >= AIC_TARGET_CPU &&
            offset < AIC_TARGET_CPU + AIC_MAX_IRQ * 4 &&
            (offset & 3) == 0) {
            irq = (offset - AIC_TARGET_CPU) / 4;
            value = aic->target_cpu[irq];
        } else if (offset >= AIC_SW_SET &&
                   offset < AIC_SW_SET + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            value = aic->sw_pending[(offset - AIC_SW_SET) / 4];
        } else if (offset >= AIC_MASK_SET &&
                   offset < AIC_MASK_SET + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            value = aic->mask[(offset - AIC_MASK_SET) / 4];
        } else if (offset >= AIC_HW_STATE &&
                   offset < AIC_HW_STATE + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            unsigned word = (offset - AIC_HW_STATE) / 4;
            for (irq = word * 32; irq < MIN((word + 1) * 32, aic->irq_cnt); irq++) {
                if (aic->irq_level[irq]) {
                    value |= AIC_IRQ_BIT(irq);
                }
            }
        } else {
            for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
                if (offset == AIC_CPU_IPI_SET(cpu) ||
                    offset == AIC_CPU_IPI_CLR(cpu)) {
                    value = aic->ipi_pending[cpu];
                    break;
                }
                if (offset == AIC_CPU_IPI_MASK_SET(cpu) ||
                    offset == AIC_CPU_IPI_MASK_CLR(cpu)) {
                    value = aic->ipi_mask[cpu];
                    break;
                }
            }
        }
        break;
    }

    return value;
}

static void apple_aic_write(void *opaque, hwaddr offset,
                            uint64_t value, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    unsigned irq;
    unsigned cpu;

    if (size != 4) {
        return;
    }

    switch (offset) {
    case AIC_CONFIG:
        aic->config = value;
        break;
    case AIC_IPI_SEND:
        for (cpu = 0; cpu < aic->cpus_cnt && cpu < 32; cpu++) {
            if (value & (1u << cpu)) {
                aic->ipi_pending[cpu] |= AIC_IPI_OTHER;
            }
        }
        break;
    case AIC_IPI_ACK:
        if (aic->cpus_cnt > 0) {
            aic->ipi_pending[0] &= ~(uint32_t)value;
        }
        break;
    case AIC_IPI_MASK_SET:
        if (aic->cpus_cnt > 0) {
            aic->ipi_mask[0] |= value;
        }
        break;
    case AIC_IPI_MASK_CLR:
        if (aic->cpus_cnt > 0) {
            aic->ipi_mask[0] &= ~(uint32_t)value;
        }
        break;
    default:
        if (offset >= AIC_TARGET_CPU &&
            offset < AIC_TARGET_CPU + AIC_MAX_IRQ * 4 &&
            (offset & 3) == 0) {
            irq = (offset - AIC_TARGET_CPU) / 4;
            if (irq < aic->irq_cnt) {
                aic->target_cpu[irq] = value;
            }
        } else if (offset >= AIC_SW_SET &&
                   offset < AIC_SW_SET + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            aic->sw_pending[(offset - AIC_SW_SET) / 4] |= value;
        } else if (offset >= AIC_SW_CLR &&
                   offset < AIC_SW_CLR + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            aic->sw_pending[(offset - AIC_SW_CLR) / 4] &= ~(uint32_t)value;
        } else if (offset >= AIC_MASK_SET &&
                   offset < AIC_MASK_SET + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            aic->mask[(offset - AIC_MASK_SET) / 4] |= value;
        } else if (offset >= AIC_MASK_CLR &&
                   offset < AIC_MASK_CLR + AIC_MASK_WORDS * 4 &&
                   (offset & 3) == 0) {
            aic->mask[(offset - AIC_MASK_CLR) / 4] &= ~(uint32_t)value;
        } else {
            for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
                if (offset == AIC_CPU_IPI_SET(cpu)) {
                    aic->ipi_pending[cpu] |= value;
                    break;
                }
                if (offset == AIC_CPU_IPI_CLR(cpu)) {
                    aic->ipi_pending[cpu] &= ~(uint32_t)value;
                    break;
                }
                if (offset == AIC_CPU_IPI_MASK_SET(cpu)) {
                    aic->ipi_mask[cpu] |= value;
                    break;
                }
                if (offset == AIC_CPU_IPI_MASK_CLR(cpu)) {
                    aic->ipi_mask[cpu] &= ~(uint32_t)value;
                    break;
                }
            }
        }
        break;
    }

    apple_aic_update(aic);
}

static const MemoryRegionOps apple_aic_ops = {
    .read = apple_aic_read,
    .write = apple_aic_write,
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
    MemoryRegion *iomem = g_new(MemoryRegion, 1);
    unsigned cpu;

    memory_region_init_io(iomem, OBJECT(aic), &apple_aic_ops, opaque,
                          TYPE_APPLE_AIC, aic->mapping_size);
    aic->chip.iomem = iomem;

    aic->irqs = g_new0(qemu_irq, aic->cpus_cnt);
    qdev_init_gpio_in(DEVICE(opaque), apple_aic_set_irq, aic->irq_cnt);
    qdev_init_gpio_out(DEVICE(opaque), aic->irqs, aic->cpus_cnt);
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        sysbus_init_irq(s, &aic->irqs[cpu]);
    }

    aic->target_cpu = g_new0(uint32_t, AIC_MAX_IRQ);
    aic->irq_level = g_new0(uint8_t, aic->irq_cnt);
    aic->sw_pending = g_new0(uint32_t, AIC_MASK_WORDS);
    aic->mask = g_new0(uint32_t, AIC_MASK_WORDS);
    aic->ipi_pending = g_new0(uint32_t, aic->cpus_cnt);
    aic->ipi_mask = g_new0(uint32_t, aic->cpus_cnt);

    /* Power-on default: route interrupts to boot CPU but keep them masked. */
    for (cpu = 0; cpu < aic->irq_cnt; cpu++) {
        aic->target_cpu[cpu] = 1;
    }
    for (cpu = 0; cpu < AIC_MASK_WORDS; cpu++) {
        aic->mask[cpu] = UINT32_MAX;
    }
}

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node)
{
    DeviceState *dev;
    AppleAICState *aic;
    XNUDTProp *prop;
    hwaddr mapping_base;

    assert(node != NULL);
    dev = qdev_new(TYPE_APPLE_AIC);
    aic = APPLE_AIC(dev);

    prop = arm_get_xnu_devicetree_prop(node, "#main-cpus");
    assert(prop != NULL && prop->length >= sizeof(uint32_t));
    *(uint32_t *)prop->value = cpus_cnt;

    prop = arm_get_xnu_devicetree_prop(node, "reg");
    assert(prop != NULL && prop->length >= 16);
    mapping_base = soc_base + *(uint64_t *)prop->value;
    aic->mapping_size = *(uint64_t *)(prop->value + 8);

    prop = arm_get_xnu_devicetree_prop(node, "ipid-mask");
    assert(prop != NULL && prop->length > 0 && (prop->length % 4) == 0);
    aic->ipid_cnt = prop->length / 4;
    aic->irq_cnt = aic->ipid_cnt * 32;
    assert(aic->irq_cnt > 0 && aic->irq_cnt <= AIC_MAX_IRQ);
    /* Includes the AIC v1 base register bank and the CPU IPI register bank. */
    assert(aic->mapping_size >= AIC_CPU_IPI_MASK_CLR(0) + sizeof(uint32_t));

    aic->mapping_base = mapping_base;
    aic->cpus_cnt = cpus_cnt;
    assert(aic->cpus_cnt > 0 && aic->cpus_cnt <= 32);

    init_apple_aic(OBJECT(dev));
    return aic;
}

static void apple_aic_realize(DeviceState *dev, Error **errp)
{
    /* The machine creates the MMIO region and GPIO wiring before mapping it. */
    (void)dev;
    (void)errp;
}

static void reset_apple_aic(DeviceState *dev)
{
    AppleAICState *aic = APPLE_AIC(dev);
    unsigned irq;

    if (!aic->mask || !aic->target_cpu) {
        return;
    }

    memset(aic->sw_pending, 0, AIC_MASK_WORDS * sizeof(uint32_t));
    memset(aic->mask, 0xff, AIC_MASK_WORDS * sizeof(uint32_t));
    memset(aic->irq_level, 0, aic->irq_cnt * sizeof(uint8_t));
    memset(aic->ipi_pending, 0, aic->cpus_cnt * sizeof(uint32_t));
    memset(aic->ipi_mask, 0, aic->cpus_cnt * sizeof(uint32_t));
    for (irq = 0; irq < aic->irq_cnt; irq++) {
        aic->target_cpu[irq] = 1;
    }
    aic->config = 0;
    apple_aic_update(aic);
}

static void apple_aic_class_init(ObjectClass *c, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(c);
    dc->desc = "Apple AIC v1 (D22 behavioural model)";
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
