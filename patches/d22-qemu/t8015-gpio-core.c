/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Original narrow digital AP GPIO fixture. Register facts corroborated by
 * Linux v6.13 pinctrl-apple-gpio.c and T8015 DTS, plus OpenBSD aplpinctrl.c.
 * No physical reset, pull/drive/lock, analog or alternate peripheral model.
 * Synthetic inputs have explicit validity; no board input is invented.
 */
#include "t8015-gpio-core.h"
#include <string.h>

static unsigned mode(uint32_t config)
{
    return (config >> 1) & 7u;
}
static unsigned group_of(uint32_t config)
{
    return (config >> 16) & 7u;
}
static bool gpio_input_enabled(uint32_t config)
{
    return !(config & T8015_GPIO_MUX_MASK) &&
           (config & T8015_GPIO_INPUT_ENABLE) && mode(config) != 1;
}
static bool active_level(const T8015GpioCore *gpio, unsigned pin)
{
    uint32_t cfg = gpio->config[pin];
    return gpio->driven[pin] && gpio_input_enabled(cfg) &&
           ((mode(cfg) == 2 && gpio->sample[pin]) ||
            (mode(cfg) == 3 && !gpio->sample[pin]));
}
static uint32_t valid_bits(unsigned word)
{
    /* 223 pins: 6 complete words and 31 valid bits in the seventh. */
    return word == 6 ? UINT32_C(0x7fffffff) : UINT32_MAX;
}
static uint32_t pending(const T8015GpioCore *gpio, unsigned group,
                        unsigned word)
{
    uint32_t bits = gpio->edges[group][word];
    unsigned first = word * 32, pin;
    for (pin = first; pin < first + 32 && pin < T8015_GPIO_PINS; ++pin) {
        if (group_of(gpio->config[pin]) == group && active_level(gpio, pin)) {
            bits |= UINT32_C(1) << (pin % 32);
        }
    }
    return bits & valid_bits(word);
}

void t8015_gpio_reset(T8015GpioCore *gpio)
{
    unsigned i;
    memset(gpio, 0, sizeof(*gpio));
    for (i = 0; i < T8015_GPIO_PINS; ++i) {
        gpio->config[i] = 7u << 1;
    }
}

static bool status_register(uint32_t offset, unsigned *group, unsigned *word)
{
    uint32_t delta;
    if (offset < 0x800u) {
        return false;
    }
    delta = offset - 0x800u;
    *group = delta / 0x40u;
    *word = (delta % 0x40u) / 4u;
    return *group < T8015_GPIO_GROUPS && *word < T8015_GPIO_WORDS;
}

bool t8015_gpio_read(const T8015GpioCore *gpio, uint32_t offset,
                     unsigned size, uint32_t *value)
{
    unsigned pin, group, word;
    uint32_t cfg;
    if (!value || size != 4 || (offset & 3) ||
        offset >= T8015_GPIO_APERTURE) {
        return false;
    }
    pin = offset / 4;
    if (pin < T8015_GPIO_PINS) {
        cfg = gpio->config[pin];
        /* Only GPIO mode has digital line behavior. Mode 0 is plain
         * input in the ISC driver; sampling it without input-enable is
         * an explicit fixture policy, not a measured electrical behavior.
         * The mux value does not invent an alternate peripheral. */
        if (!(cfg & T8015_GPIO_MUX_MASK) && mode(cfg) != 1) {
            cfg &= ~T8015_GPIO_DATA;
            if (gpio->driven[pin] && gpio->sample[pin] &&
                (mode(cfg) == 0 || (cfg & T8015_GPIO_INPUT_ENABLE))) {
                cfg |= T8015_GPIO_DATA;
            }
        }
        *value = cfg;
        return true;
    }
    if (status_register(offset, &group, &word)) {
        *value = pending(gpio, group, word);
        return true;
    }
    return false;
}

bool t8015_gpio_write(T8015GpioCore *gpio, uint32_t offset,
                      unsigned size, uint32_t value)
{
    unsigned pin, group, word;
    if (size != 4 || (offset & 3) || offset >= T8015_GPIO_APERTURE) {
        return false;
    }
    pin = offset / 4;
    if (pin < T8015_GPIO_PINS) {
        unsigned old_group = group_of(gpio->config[pin]);
        if ((value & ~T8015_GPIO_CONFIG_MASK) || group_of(value) >= T8015_GPIO_GROUPS) {
            return false;
        }
        /* Do not guess the undocumented migration of a latched pending
         * edge between hardware groups. Ack it before moving the pin. */
        if (group_of(value) != old_group &&
            (gpio->edges[old_group][pin / 32] & (UINT32_C(1) << (pin % 32)))) {
            return false;
        }
        gpio->config[pin] = value;
        return true;
    }
    if (status_register(offset, &group, &word) &&
        !(value & ~valid_bits(word))) {
        gpio->edges[group][word] &= ~value;
        /* Level IRQ is a computed fixture condition. Acknowledge cannot
         * suppress an explicitly driven still-active level. Exact silicon
         * reassert timing is not modeled. */
        return true;
    }
    return false;
}

bool t8015_gpio_input(T8015GpioCore *gpio, unsigned pin, bool level)
{
    bool prior, known;
    uint32_t config;
    unsigned m, group;
    if (pin >= T8015_GPIO_PINS) {
        return false;
    }
    prior = gpio->sample[pin];
    known = gpio->driven[pin];
    gpio->sample[pin] = level;
    gpio->driven[pin] = true;
    config = gpio->config[pin];
    m = mode(config);
    group = group_of(config);
    /* First synthetic sample establishes baseline, never a fabricated edge. */
    if (known && prior != level && gpio_input_enabled(config) &&
        ((m == 4 && level) || (m == 5 && !level) || m == 6)) {
        gpio->edges[group][pin / 32] |= UINT32_C(1) << (pin % 32);
    }
    return true;
}
bool t8015_gpio_irq(const T8015GpioCore *gpio, unsigned group)
{
    unsigned word;
    if (group >= T8015_GPIO_GROUPS) {
        return false;
    }
    for (word = 0; word < T8015_GPIO_WORDS; ++word) {
        if (pending(gpio, group, word)) {
            return true;
        }
    }
    return false;
}
