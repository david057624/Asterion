// SPDX-License-Identifier: GPL-2.0-or-later
#ifndef HW_ARM_APPLE_T8015_CPU_START_H
#define HW_ARM_APPLE_T8015_CPU_START_H

#include "hw/arm/xnu.h"
#include "target/arm/cpu.h"
#include "exec/memory.h"
#include "qapi/error.h"

/*
 * Target-specific direct-kernel CPU reset/start registers. This does not
 * model Apple's power/clock sequencing, deep sleep or authenticated iBoot.
 * Install after all backing regions and xnu_init_memory, before first reset.
 */
bool apple_t8015_cpu_start_create(Object *owner, MemoryRegion *system_memory,
                                 XNUDTNode *root, ARMCPU **cpus,
                                 unsigned cpu_count, hwaddr kernel_entry,
                                 Error **errp);

#endif
