/* SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef D22_WAIT_TRACE_H
#define D22_WAIT_TRACE_H
#include "hw/arm/d22-wait-logic.h"
#include "exec/memory.h"
extern bool d22_wait_trace_enabled;
bool d22_wait_trace_enable(const char *kernel, const char *dt,
                           const char *ramdisk, const char *trustcache,
                           const char *nvram, const char *bootargs,
                           const char *cpu_type, uint64_t ram, unsigned cpus,
                           bool ramfb, bool other_diagnostic);
void d22_wait_trace_set_ram(MemoryRegion *mr, uint64_t base);
#endif
