// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple T8015 AIC v1 state for the D22 iPhone X QEMU machine.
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
#include "qemu/timer.h"

#define TYPE_APPLE_AIC "apple.aic"
OBJECT_DECLARE_SIMPLE_TYPE(AppleAICState, APPLE_AIC)

typedef struct AppleAICChip {
    MemoryRegion *iomem;
} AppleAICChip;

typedef struct AppleAICState {
    SysBusDevice parent;
    hwaddr mapping_base;
    hwaddr mapping_size;
    unsigned cpus_cnt;
    unsigned irq_cnt;
    unsigned max_irq;
    unsigned mask_words;
    qemu_irq *irqs;
    ARMCPU *cpu;
    AppleAICChip chip;
    uint32_t config;
    uint32_t *target_cpu;
    uint32_t *sw_pending;
    uint32_t *mask;
    uint8_t *irq_level;
    uint32_t *ipi_pending;
    uint32_t *ipi_mask;
    uint32_t *fast_ipi_pending;
    uint8_t *fast_ipi_event_pending;
    uint64_t *cpu_mpidr;
    ARMCPU **cpus;
    QEMUTimer **fast_ipi_timers;
    void **fast_ipi_timer_contexts;
    bool *fast_ipi_nowake;
} AppleAICState;

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node);
void apple_aic_fast_ipi_request(uint64_t request);
uint64_t apple_aic_fast_ipi_status(unsigned cpu);
void apple_aic_fast_ipi_clear(unsigned cpu);
void apple_aic_set_cpu(AppleAICState *aic, unsigned index, ARMCPU *cpu);
uint64_t apple_aic_fast_ipi_countdown_read(void);
void apple_aic_fast_ipi_countdown_write(uint64_t ticks);

#endif
