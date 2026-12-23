// SPDX-License-Identifier: GPL-3.0-or-later
/* Apple T8015 watchdog block interface for QEMU's D22 machine. */

#ifndef HW_MISC_APPLE_T8015_WDT_H
#define HW_MISC_APPLE_T8015_WDT_H

#include "hw/sysbus.h"
#include "hw/arm/xnu.h"

DeviceState *apple_t8015_wdt_create(hwaddr soc_base, XNUDTNode *node,
                                    qemu_irq irq);

#endif
