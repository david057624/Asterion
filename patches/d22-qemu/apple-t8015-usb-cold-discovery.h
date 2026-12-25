/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef APPLE_T8015_USB_COLD_DISCOVERY_H
#define APPLE_T8015_USB_COLD_DISCOVERY_H
#include "hw/arm/xnudt.h"
#include "qapi/error.h"
#include "qom/object.h"
bool apple_t8015_usb_cold_prepare(bool requested, XNUDTNode *root,
    const char *kernel, const char *ramdisk, const char *trustcache,
    const char *nvram, const char *bootargs, Error **errp);
bool apple_t8015_usb_cold_keep(XNUDTNode *child);
bool apple_t8015_usb_cold_create(Object *owner, Error **errp);
#endif
