// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple S5L UART behavioural device for the D22/T8015 iPhone X machine.
 *
 * Register layout and Apple-specific status/enable bits follow the upstream
 * Linux apple,s5l-uart driver. This is an early console/PIO model: DMA, full
 * modem control, clock/power gating and exact analog timing are not modeled.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "hw/sysbus.h"
#include "hw/qdev-properties.h"
#include "hw/qdev-properties-system.h"
#include "chardev/char-fe.h"
#include "hw/irq.h"
#include "hw/char/apple-s5l-uart.h"

#define TYPE_APPLE_S5L_UART "apple.s5l-uart"
OBJECT_DECLARE_SIMPLE_TYPE(AppleS5LUartState, APPLE_S5L_UART)

#define APPLE_S5L_UART_SIZE       0x4000
#define APPLE_S5L_FIFO_SIZE       16

#define ULCON                     0x00
#define UCON                      0x04
#define UFCON                     0x08
#define UMCON                     0x0c
#define UTRSTAT                   0x10
#define UERSTAT                   0x14
#define UFSTAT                    0x18
#define UMSTAT                    0x1c
#define UTXH                      0x20
#define URXH                      0x24
#define UBRDIV                    0x28
#define UFRACVAL                  0x2c

#define UCON_RXTO_ENABLE           (1u << 9)
#define UCON_RXTO_LEGACY_ENABLE    (1u << 11)
#define UCON_RX_THRESHOLD_ENABLE  (1u << 12)
#define UCON_TX_THRESHOLD_ENABLE  (1u << 13)
#define UCON_APPLE_IRQ_ENABLES     (UCON_RXTO_ENABLE | \
                                    UCON_RXTO_LEGACY_ENABLE | \
                                    UCON_RX_THRESHOLD_ENABLE | \
                                    UCON_TX_THRESHOLD_ENABLE)

#define UFCON_FIFO_ENABLE          (1u << 0)
#define UFCON_RESET_RX             (1u << 1)
#define UFCON_RESET_TX             (1u << 2)
#define UFCON_RX_TRIGGER_SHIFT     4
#define UFCON_RX_TRIGGER_MASK      (7u << UFCON_RX_TRIGGER_SHIFT)

#define UTRSTAT_RX_READY           (1u << 0)
#define UTRSTAT_TX_BUFFER_EMPTY    (1u << 1)
#define UTRSTAT_TX_EMPTY           (1u << 2)
#define UTRSTAT_RX_TIMEOUT_LEGACY  (1u << 3)
#define UTRSTAT_RX_THRESHOLD       (1u << 4)
#define UTRSTAT_TX_THRESHOLD       (1u << 5)
#define UTRSTAT_RX_TIMEOUT         (1u << 9)
#define UTRSTAT_APPLE_FLAGS        (UTRSTAT_RX_TIMEOUT_LEGACY | \
                                    UTRSTAT_RX_THRESHOLD | \
                                    UTRSTAT_TX_THRESHOLD | \
                                    UTRSTAT_RX_TIMEOUT)

#define UFSTAT_RX_COUNT_MASK       0x0f
#define UFSTAT_RX_FULL             (1u << 8)

typedef struct AppleS5LUartState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    CharBackend chr;
    qemu_irq irq;
    QEMUTimer *rx_timeout;
    uint32_t regs[APPLE_S5L_UART_SIZE / sizeof(uint32_t)];
    uint8_t rx_fifo[APPLE_S5L_FIFO_SIZE];
    unsigned rx_head;
    unsigned rx_tail;
    unsigned rx_count;
} AppleS5LUartState;

static uint32_t *uart_reg(AppleS5LUartState *s, hwaddr offset)
{
    return &s->regs[offset / sizeof(uint32_t)];
}

static void apple_s5l_uart_update_irq(AppleS5LUartState *s)
{
    uint32_t ucon = *uart_reg(s, UCON);
    uint32_t status = *uart_reg(s, UTRSTAT);
    bool rx_timeout = (status & UTRSTAT_RX_TIMEOUT) &&
                      (ucon & UCON_RXTO_ENABLE);
    bool rx_timeout_legacy = (status & UTRSTAT_RX_TIMEOUT_LEGACY) &&
                             (ucon & UCON_RXTO_LEGACY_ENABLE);
    bool rx_threshold = (status & UTRSTAT_RX_THRESHOLD) &&
                        (ucon & UCON_RX_THRESHOLD_ENABLE);
    bool tx_threshold = (status & UTRSTAT_TX_THRESHOLD) &&
                        (ucon & UCON_TX_THRESHOLD_ENABLE);

    qemu_set_irq(s->irq, rx_timeout || rx_timeout_legacy ||
                         rx_threshold || tx_threshold);
}

static void apple_s5l_uart_refresh_rx(AppleS5LUartState *s)
{
    uint32_t *status = uart_reg(s, UTRSTAT);
    bool fifo_enabled = !!(*uart_reg(s, UFCON) & UFCON_FIFO_ENABLE);
    unsigned threshold = 1;

    if (fifo_enabled) {
        unsigned encoded = (*uart_reg(s, UFCON) & UFCON_RX_TRIGGER_MASK) >>
                           UFCON_RX_TRIGGER_SHIFT;
        threshold = encoded == 1 ? 8 : (encoded + 1);
    }

    if (s->rx_count != 0) {
        *status |= UTRSTAT_RX_READY;
    } else {
        *status &= ~(UTRSTAT_RX_READY | UTRSTAT_RX_THRESHOLD |
                     UTRSTAT_RX_TIMEOUT | UTRSTAT_RX_TIMEOUT_LEGACY);
        timer_del(s->rx_timeout);
    }

    if (s->rx_count >= threshold) {
        *status |= UTRSTAT_RX_THRESHOLD;
        timer_del(s->rx_timeout);
    } else if (s->rx_count != 0) {
        timer_mod(s->rx_timeout,
                  qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 1000000);
    } else {
        *status &= ~UTRSTAT_RX_THRESHOLD;
    }

    apple_s5l_uart_update_irq(s);
}

static void apple_s5l_uart_timeout(void *opaque)
{
    AppleS5LUartState *s = opaque;

    if (s->rx_count != 0) {
        *uart_reg(s, UTRSTAT) |= UTRSTAT_RX_TIMEOUT |
                                 UTRSTAT_RX_TIMEOUT_LEGACY;
        apple_s5l_uart_update_irq(s);
    }
}

static int apple_s5l_uart_can_receive(void *opaque)
{
    AppleS5LUartState *s = opaque;

    if (*uart_reg(s, UFCON) & UFCON_FIFO_ENABLE) {
        return APPLE_S5L_FIFO_SIZE - s->rx_count;
    }
    return s->rx_count == 0;
}

static void apple_s5l_uart_receive(void *opaque, const uint8_t *buf, int size)
{
    AppleS5LUartState *s = opaque;
    int index;

    for (index = 0; index < size; index++) {
        if (*uart_reg(s, UFCON) & UFCON_FIFO_ENABLE) {
            if (s->rx_count == APPLE_S5L_FIFO_SIZE) {
                *uart_reg(s, UERSTAT) |= 1u; /* overrun */
                break;
            }
            s->rx_fifo[s->rx_tail] = buf[index];
            s->rx_tail = (s->rx_tail + 1) % APPLE_S5L_FIFO_SIZE;
            s->rx_count++;
        } else if (s->rx_count == 0) {
            *uart_reg(s, URXH) = buf[index];
            s->rx_count = 1;
        } else {
            *uart_reg(s, UERSTAT) |= 1u;
            break;
        }
    }

    apple_s5l_uart_refresh_rx(s);
}

static void apple_s5l_uart_event(void *opaque, QEMUChrEvent event)
{
    AppleS5LUartState *s = opaque;
    const uint8_t zero = 0;

    if (event == CHR_EVENT_BREAK) {
        apple_s5l_uart_receive(s, &zero, 1);
        *uart_reg(s, UERSTAT) |= (1u << 3);
    }
}

static uint32_t apple_s5l_uart_read_rx(AppleS5LUartState *s)
{
    uint32_t value = *uart_reg(s, URXH);

    if (*uart_reg(s, UFCON) & UFCON_FIFO_ENABLE) {
        if (s->rx_count != 0) {
            value = s->rx_fifo[s->rx_head];
            s->rx_head = (s->rx_head + 1) % APPLE_S5L_FIFO_SIZE;
            s->rx_count--;
        }
    } else if (s->rx_count != 0) {
        s->rx_count = 0;
    }

    apple_s5l_uart_refresh_rx(s);
    return value;
}

static uint64_t apple_s5l_uart_read(void *opaque, hwaddr offset,
                                    unsigned size)
{
    AppleS5LUartState *s = opaque;

    if (size != 4 || (offset & 3) || offset >= APPLE_S5L_UART_SIZE) {
        return 0;
    }

    switch (offset) {
    case UERSTAT: {
        uint32_t value = *uart_reg(s, UERSTAT);
        *uart_reg(s, UERSTAT) = 0;
        return value;
    }
    case UFSTAT: {
        uint32_t value = s->rx_count & UFSTAT_RX_COUNT_MASK;
        if (s->rx_count == APPLE_S5L_FIFO_SIZE) {
            value |= UFSTAT_RX_FULL;
        }
        return value;
    }
    case URXH:
        return apple_s5l_uart_read_rx(s);
    default:
        return *uart_reg(s, offset);
    }
}

static void apple_s5l_uart_write(void *opaque, hwaddr offset,
                                 uint64_t value, unsigned size)
{
    AppleS5LUartState *s = opaque;
    uint32_t data = value;

    if (size != 4 || (offset & 3) || offset >= APPLE_S5L_UART_SIZE) {
        return;
    }

    switch (offset) {
    case UTRSTAT:
        /* Apple S5L status flags are write-one-to-clear. */
        *uart_reg(s, UTRSTAT) &= ~(data & UTRSTAT_APPLE_FLAGS);
        apple_s5l_uart_update_irq(s);
        break;
    case UFCON:
        *uart_reg(s, UFCON) = data & ~(UFCON_RESET_RX | UFCON_RESET_TX);
        if (data & UFCON_RESET_RX) {
            s->rx_head = 0;
            s->rx_tail = 0;
            s->rx_count = 0;
        }
        apple_s5l_uart_refresh_rx(s);
        break;
    case UTXH: {
        uint8_t byte = data;
        if (qemu_chr_fe_backend_connected(&s->chr)) {
            qemu_chr_fe_write_all(&s->chr, &byte, 1);
        }
        *uart_reg(s, UTRSTAT) |= UTRSTAT_TX_BUFFER_EMPTY |
                                 UTRSTAT_TX_EMPTY |
                                 UTRSTAT_TX_THRESHOLD;
        apple_s5l_uart_update_irq(s);
        break;
    }
    case UCON:
        *uart_reg(s, UCON) = data;
        apple_s5l_uart_update_irq(s);
        break;
    case ULCON:
    case UMCON:
    case UBRDIV:
    case UFRACVAL:
        *uart_reg(s, offset) = data;
        break;
    case UERSTAT:
    case UFSTAT:
    case UMSTAT:
    case URXH:
        /* Read-only status or receive registers. */
        break;
    default:
        /* Reserved locations are retained for safe read-back. */
        *uart_reg(s, offset) = data;
        break;
    }
}

static const MemoryRegionOps apple_s5l_uart_ops = {
    .read = apple_s5l_uart_read,
    .write = apple_s5l_uart_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static void apple_s5l_uart_reset(DeviceState *dev)
{
    AppleS5LUartState *s = APPLE_S5L_UART(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->rx_head = 0;
    s->rx_tail = 0;
    s->rx_count = 0;
    *uart_reg(s, UCON) = (1u << 2) | (1u << 0) | (1u << 7);
    *uart_reg(s, UFCON) = UFCON_FIFO_ENABLE | (1u << UFCON_RX_TRIGGER_SHIFT);
    *uart_reg(s, UTRSTAT) = UTRSTAT_TX_BUFFER_EMPTY | UTRSTAT_TX_EMPTY;
    timer_del(s->rx_timeout);
    apple_s5l_uart_update_irq(s);
}

static void apple_s5l_uart_init(Object *obj)
{
    AppleS5LUartState *s = APPLE_S5L_UART(obj);
    SysBusDevice *bus = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &apple_s5l_uart_ops, s,
                          TYPE_APPLE_S5L_UART, APPLE_S5L_UART_SIZE);
    sysbus_init_mmio(bus, &s->iomem);
    sysbus_init_irq(bus, &s->irq);

    /* Reset image before the first machine-wide reset can reach this device. */
    *uart_reg(s, UCON) = (1u << 2) | (1u << 0) | (1u << 7);
    *uart_reg(s, UFCON) = UFCON_FIFO_ENABLE | (1u << UFCON_RX_TRIGGER_SHIFT);
    *uart_reg(s, UTRSTAT) = UTRSTAT_TX_BUFFER_EMPTY | UTRSTAT_TX_EMPTY;
}

static void apple_s5l_uart_realize(DeviceState *dev, Error **errp)
{
    AppleS5LUartState *s = APPLE_S5L_UART(dev);

    s->rx_timeout = timer_new_ns(QEMU_CLOCK_VIRTUAL,
                                 apple_s5l_uart_timeout, s);
    qemu_chr_fe_set_handlers(&s->chr, apple_s5l_uart_can_receive,
                             apple_s5l_uart_receive, apple_s5l_uart_event,
                             NULL, s, NULL, true);
    (void)errp;
}

static Property apple_s5l_uart_properties[] = {
    DEFINE_PROP_CHR("chardev", AppleS5LUartState, chr),
    DEFINE_PROP_END_OF_LIST(),
};

static void apple_s5l_uart_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->realize = apple_s5l_uart_realize;
    dc->user_creatable = true;
    dc->reset = apple_s5l_uart_reset;
    device_class_set_props(dc, apple_s5l_uart_properties);
    (void)data;
}

static const TypeInfo apple_s5l_uart_info = {
    .name = TYPE_APPLE_S5L_UART,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleS5LUartState),
    .instance_init = apple_s5l_uart_init,
    .class_init = apple_s5l_uart_class_init,
};

static void apple_s5l_uart_register_types(void)
{
    type_register_static(&apple_s5l_uart_info);
}

type_init(apple_s5l_uart_register_types);

DeviceState *apple_s5l_uart_create(hwaddr addr, Chardev *chr, qemu_irq irq)
{
    DeviceState *dev = qdev_new(TYPE_APPLE_S5L_UART);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    qdev_prop_set_chr(dev, "chardev", chr);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map(bus, 0, addr);
    sysbus_connect_irq(bus, 0, irq);
    return dev;
}
