/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef APPLE_T8015_AES_CALLER_KEY_PROBE_H
#define APPLE_T8015_AES_CALLER_KEY_PROBE_H
#include "qapi/error.h"
#include "qom/object.h"
#include "exec/memory.h"
#include "hw/arm/xnudt.h"
bool apple_t8015_aes_caller_key_qtest_prepare(bool requested, XNUDTNode *root,
                                             Error **errp);
bool apple_t8015_aes_caller_key_qtest_create(bool requested, Object *owner,
                                            MemoryRegion *ram, hwaddr base,
                                            Error **errp);
#endif
