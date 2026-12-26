/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef APPLE_T8015_AES_VIRTUAL_POLICY_H
#define APPLE_T8015_AES_VIRTUAL_POLICY_H
#include "hw/arm/xnudt.h"
#include "qapi/error.h"
#include "exec/hwaddr.h"
#include "qom/object.h"

bool apple_t8015_aes_virtual_prepare(bool requested, XNUDTNode *root,
    const char *kernel, const char *ramdisk, const char *trustcache,
    const char *nvram, const char *bootargs, Error **errp);
bool apple_t8015_aes_virtual_create_security(bool requested, Object *owner,
    Error **errp);
bool apple_t8015_aes_virtual_keep(XNUDTNode *child_node);
bool apple_t8015_aes_virtual_access_allowed(void);
/* Physical address and operation-class nibble only; never raw FIFO words. */
void apple_t8015_aes_virtual_boundary(hwaddr physical, unsigned size,
    bool write, unsigned op);
#endif
