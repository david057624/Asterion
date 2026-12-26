/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef ASTERION_T8015_GPIO_CORE_H
#define ASTERION_T8015_GPIO_CORE_H
#include <stdbool.h>
#include <stdint.h>

#define T8015_GPIO_PINS 223u
#define T8015_GPIO_GROUPS 7u
#define T8015_GPIO_WORDS 7u
#define T8015_GPIO_APERTURE 0x1000u
#define T8015_GPIO_DATA 1u
#define T8015_GPIO_MODE_MASK (7u << 1)
#define T8015_GPIO_MUX_MASK (3u << 5)
#define T8015_GPIO_INPUT_ENABLE (1u << 9)
#define T8015_GPIO_GROUP_MASK (7u << 16)
#define T8015_GPIO_CONFIG_MASK (T8015_GPIO_DATA | T8015_GPIO_MODE_MASK | \
    T8015_GPIO_MUX_MASK | T8015_GPIO_INPUT_ENABLE | T8015_GPIO_GROUP_MASK)

typedef struct T8015GpioCore {
    uint32_t config[T8015_GPIO_PINS];
    uint32_t edges[T8015_GPIO_GROUPS][T8015_GPIO_WORDS];
    bool sample[T8015_GPIO_PINS], driven[T8015_GPIO_PINS];
} T8015GpioCore;

/* Synthetic fixture reset, not physical T8015 reset straps. All pins
 * IRQ-disabled, undriven, with no pending events. */
void t8015_gpio_reset(T8015GpioCore *gpio);
bool t8015_gpio_read(const T8015GpioCore *gpio, uint32_t offset,
                     unsigned size, uint32_t *value);
bool t8015_gpio_write(T8015GpioCore *gpio, uint32_t offset,
                      unsigned size, uint32_t value);
bool t8015_gpio_input(T8015GpioCore *gpio, unsigned pin, bool level);
bool t8015_gpio_irq(const T8015GpioCore *gpio, unsigned group);
#endif
