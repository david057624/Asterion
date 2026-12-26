/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef ASTERION_T8015_DART_QTEST_H
#define ASTERION_T8015_DART_QTEST_H
#include "hw/arm/xnudt.h"
#include "qapi/error.h"
#include "hw/qdev-core.h"
#include "exec/memory.h"
bool apple_t8015_dart_qtest_prepare(bool requested, XNUDTNode *root,
                                   Error **errp);
bool apple_t8015_dart_qtest_create(bool requested, Object *owner,
                                  MemoryRegion *ram, hwaddr base,
                                  DeviceState *aic, Error **errp);
#endif
