// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v2 state for the D22 iPhone X QEMU machine.
 * D22 QEMU machine skeleton is derived from KpwnZ/d22-qemu.
 * Copyright (C) 2024 Xiao
 */

#ifndef APPLE_AIC_H
#define APPLE_AIC_H

#include "cpu.h"
#include "exec/hwaddr.h"
#include "exec/memory.h"
#include "hw/arm/xnu.h"
#include "hw/arm/xnudt.h"
#include "hw/sysbus.h"
#include "qom/object.h"

#define TYPE_APPLE_AIC "apple.aic"
OBJECT_DECLARE_SIMPLE_TYPE(AppleAICState, APPLE_AIC)

typedef struct AppleAICChip {
    MemoryRegion *iomem;
    MemoryRegion *event_iomem;
} AppleAICChip;

typedef struct AppleAICState {
    SysBusDevice parent;
    hwaddr mapping_base;
    hwaddr mapping_size;
    hwaddr event_mapping_base;
    hwaddr event_mapping_size;
    hwaddr irq_cfg_base;
    hwaddr sw_set_base;
    hwaddr sw_clr_base;
    hwaddr mask_set_base;
    hwaddr mask_clr_base;
    hwaddr hw_state_base;
    hwaddr layout_end;
    unsigned cpus_cnt;
    unsigned irq_cnt;
    unsigned max_irq;
    unsigned mask_words;
    qemu_irq *irqs;
    ARMCPU *cpu;
    AppleAICChip chip;
    uint32_t config;
    uint32_t *irq_cfg;
    uint32_t *sw_pending;
    uint32_t *mask;
    uint8_t *irq_level;
} AppleAICState;

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node);

#endif
