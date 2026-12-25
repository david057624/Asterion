/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef APPLE_T8015_ANS_DISCOVERY_H
#define APPLE_T8015_ANS_DISCOVERY_H
#include "hw/arm/xnudt.h"
#include "qapi/error.h"
#include "qom/object.h"
bool apple_t8015_ans_discovery_prepare(bool requested, XNUDTNode *arm_io,
                                      const char *kernel, const char *ramdisk,
                                      const char *trustcache,
                                      const char *nvram, const char *bootargs,
                                      Error **errp);
bool apple_t8015_ans_discovery_keep(XNUDTNode *child);
bool apple_t8015_ans_discovery_create(Object *owner, Error **errp);
void apple_t8015_ans_discovery_pmgr(uint64_t addr, unsigned size,
                                   bool write, uint32_t value);
#endif
