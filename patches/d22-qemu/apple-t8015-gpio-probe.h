/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef APPLE_T8015_GPIO_PROBE_H
#define APPLE_T8015_GPIO_PROBE_H
#include "hw/arm/xnudt.h"
#include "qapi/error.h"
#include "hw/qdev-core.h"
#include "qom/object.h"
bool apple_t8015_gpio_qtest_prepare(bool requested, XNUDTNode *root, Error **errp);
bool apple_t8015_gpio_qtest_create(bool requested, Object *owner, DeviceState *aic, Error **errp);
#endif
