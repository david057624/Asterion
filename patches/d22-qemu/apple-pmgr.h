// SPDX-License-Identifier: GPL-3.0-or-later
/* Apple T8015 PMGR interface for QEMU's D22 iPhone X machine. */

#ifndef HW_MISC_APPLE_PMGR_H
#define HW_MISC_APPLE_PMGR_H

#include "hw/sysbus.h"
#include "hw/arm/xnu.h"

DeviceState *apple_pmgr_create(XNUDTNode *arm_io, XNUDTNode *node);

#endif
