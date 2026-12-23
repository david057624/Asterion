// SPDX-License-Identifier: GPL-3.0-or-later
/* Apple S5L UART interface for QEMU's D22/T8015 machine. */

#ifndef HW_CHAR_APPLE_S5L_UART_H
#define HW_CHAR_APPLE_S5L_UART_H

#include "hw/sysbus.h"
#include "chardev/char.h"

DeviceState *apple_s5l_uart_create(hwaddr addr, Chardev *chr, qemu_irq irq);

#endif
