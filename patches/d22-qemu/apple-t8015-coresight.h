// SPDX-License-Identifier: GPL-3.0-or-later
/* Narrow Apple T8015 CoreSight software-lock interface for D22. */
#ifndef HW_MISC_APPLE_T8015_CORESIGHT_H
#define HW_MISC_APPLE_T8015_CORESIGHT_H

#include "hw/arm/xnu.h"

void apple_t8015_coresight_create(XNUDTNode *cpus);

#endif
