/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef HW_ARM_APPLE_T8015_STORAGE_PROBE_H
#define HW_ARM_APPLE_T8015_STORAGE_PROBE_H
#include "hw/arm/xnudt.h"
#include "exec/memory.h"
#include "hw/qdev-core.h"
#include "qapi/error.h"

/* This hook is a no-op unless the QTest accelerator (no guest CPU) and an
 * explicitly named synthetic backend are BOTH selected. Not a normal
 * iOS boot feature, and no ordinary guest can force transport readiness. */
typedef struct T8015StorageProbeLayout {
    bool requested;
    uint64_t bases[4];
} T8015StorageProbeLayout;

/* Snapshot the original DT before the guest loader hides unimplemented
 * compatible strings. This never changes the DT, including normal boot. */
bool apple_t8015_storage_qtest_prepare(XNUDTNode *arm_io,
                                      T8015StorageProbeLayout *layout,
                                      Error **errp);
bool apple_t8015_storage_qtest_create(Object *owner,
                                      const T8015StorageProbeLayout *layout,
                                      MemoryRegion *sysram, hwaddr ram_base,
                                      DeviceState *aic, Error **errp);
#endif
