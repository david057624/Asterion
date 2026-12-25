/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef HW_ARM_APPLE_T8015_USB_GADGET_PROBE_H
#define HW_ARM_APPLE_T8015_USB_GADGET_PROBE_H
#include "hw/arm/xnudt.h"
#include "exec/memory.h"
#include "hw/qdev-core.h"
#include "qapi/error.h"

/* Host QTest only, no CPU/real USB or restore responder. Default unchanged. */
typedef struct T8015UsbGadgetProbeLayout {
    bool requested;
    uint64_t base;
} T8015UsbGadgetProbeLayout;
bool apple_t8015_usb_gadget_qtest_prepare(bool requested, XNUDTNode *arm_io,
                                         T8015UsbGadgetProbeLayout *layout,
                                         Error **errp);
bool apple_t8015_usb_gadget_qtest_create(Object *owner,
                                        const T8015UsbGadgetProbeLayout *layout,
                                        MemoryRegion *sysram, hwaddr ram_base,
                                        DeviceState *aic, Error **errp);
#endif
