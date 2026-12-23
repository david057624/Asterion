// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v1 device model state for the D22 iPhone X QEMU machine.
 * Based on the D22 QEMU header originally authored by Xiao.
 * Copyright (C) 2024 Xiao
 */

#ifndef APPLE_AIC_H
#define APPLE_AIC_H

#include "cpu.h"
#include "exec/hwaddr.h"
#include "exec/memory.h"
#include "hw/arm/boot.h"
#include "hw/arm/xnu.h"
#include "hw/arm/xnudt.h"
#include "hw/boards.h"
#include "qemu-common.h"
#include "qom/object.h"
#include "hw/sysbus.h"

#define TYPE_APPLE_AIC "apple.aic"
OBJECT_DECLARE_SIMPLE_TYPE(AppleAICState, APPLE_AIC)

typedef struct AppleAICChip {
    AppleAICState *aic_state;
    MemoryRegion *iomem;
} AppleAICChip;

typedef struct AppleAICState {
    SysBusDevice parent;
    hwaddr mapping_base;
    hwaddr mapping_size;
    unsigned cpus_cnt;
    unsigned ipid_cnt;
    unsigned irq_cnt;
    qemu_irq *irqs;
    QEMUTimer *timer;
    struct {
        void *aic_state;
        MemoryRegion *iomem;
    } chip;
    ARMCPU *cpu;

    uint32_t config;
    uint32_t *target_cpu;
    uint32_t *sw_pending;
    uint32_t *mask;
    uint32_t *ipi_pending;
    uint32_t *ipi_mask;
    uint8_t *irq_level;
} AppleAICState;

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node);

#endif
