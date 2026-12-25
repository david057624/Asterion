// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple T8015 watchdog block for the D22 iPhone X machine.
 *
 * Register layout and control semantics follow the upstream Linux
 * apple-wdt driver. Counters are driven by the T8015 24 MHz reference clock.
 * This model implements watchdog timing and reset/IRQ behaviour, but not
 * physical reset-domain routing or the separate WD0 recovery boot mode.
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "hw/arm/xnu.h"
#include "hw/arm/xnudt.h"
#include "hw/misc/apple-t8015-wdt.h"
#include "sysemu/runstate.h"

#define TYPE_APPLE_T8015_WDT "apple.t8015-wdt"
OBJECT_DECLARE_SIMPLE_TYPE(AppleT8015WdtState, APPLE_T8015_WDT)

#define APPLE_WDT_SIZE             0x4000
#define APPLE_WDT_REFCLK_HZ        24000000ULL

#define WD0_CUR_TIME               0x00
#define WD0_BITE_TIME              0x04
#define WD0_BARK_TIME              0x08
#define WD0_CTRL                   0x0c
#define WD1_CUR_TIME               0x10
#define WD1_BITE_TIME              0x14
#define WD1_CTRL                   0x1c
#define WD2_CUR_TIME               0x20
#define WD2_BITE_TIME              0x24
#define WD2_CTRL                   0x2c

#define WDT_CTRL_IRQ_EN            (1u << 0)
#define WDT_CTRL_IRQ_STATUS        (1u << 1)
#define WDT_CTRL_RESET_EN          (1u << 2)

typedef struct AppleT8015WdtTimerContext {
    struct AppleT8015WdtState *wdt;
    unsigned index;
    bool bark;
} AppleT8015WdtTimerContext;

struct AppleT8015WdtState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq;
    QEMUTimer *bark_timer;
    QEMUTimer *bite_timer[3];
    AppleT8015WdtTimerContext bark_context;
    AppleT8015WdtTimerContext bite_context[3];
    uint32_t current_base[3];
    int64_t current_start_ns[3];
    uint32_t bite_time[3];
    uint32_t bark_time;
    uint32_t control[3];
    bool bite_armed[3];
    bool bark_armed;
    uint64_t mapping_size;
};

static uint64_t apple_wdt_elapsed_ticks(AppleT8015WdtState *s, unsigned index)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint64_t elapsed_ns = now > s->current_start_ns[index]
        ? now - s->current_start_ns[index] : 0;
    uint64_t ticks = (elapsed_ns / 1000000000ULL) * APPLE_WDT_REFCLK_HZ +
        ((elapsed_ns % 1000000000ULL) * APPLE_WDT_REFCLK_HZ) /
            1000000000ULL;

    return (uint64_t)s->current_base[index] + ticks;
}

static uint32_t apple_wdt_current_time(AppleT8015WdtState *s,
                                       unsigned index)
{
    uint64_t ticks = apple_wdt_elapsed_ticks(s, index);
    return ticks > UINT32_MAX ? UINT32_MAX : (uint32_t)ticks;
}

static int64_t apple_wdt_ticks_to_ns(uint64_t ticks)
{
    uint64_t seconds = ticks / APPLE_WDT_REFCLK_HZ;
    uint64_t remainder = ticks % APPLE_WDT_REFCLK_HZ;

    if (seconds > INT64_MAX / 1000000000LL) {
        return INT64_MAX;
    }
    return seconds * 1000000000LL +
        (remainder * 1000000000ULL + APPLE_WDT_REFCLK_HZ - 1) /
            APPLE_WDT_REFCLK_HZ;
}

static void apple_wdt_update_irq(AppleT8015WdtState *s)
{
    bool level = (s->control[0] &
                  (WDT_CTRL_IRQ_EN | WDT_CTRL_IRQ_STATUS)) ==
                 (WDT_CTRL_IRQ_EN | WDT_CTRL_IRQ_STATUS);
    qemu_set_irq(s->irq, level);
}

static void apple_wdt_bark_expired(void *opaque)
{
    AppleT8015WdtTimerContext *ctx = opaque;
    AppleT8015WdtState *s = ctx->wdt;

    if ((s->control[0] & WDT_CTRL_IRQ_EN) != 0) {
        s->control[0] |= WDT_CTRL_IRQ_STATUS;
        apple_wdt_update_irq(s);
    }
}

static void apple_wdt_bite_expired(void *opaque)
{
    AppleT8015WdtTimerContext *ctx = opaque;
    AppleT8015WdtState *s = ctx->wdt;
    unsigned index = ctx->index;

    if (s->control[index] & WDT_CTRL_RESET_EN) {
        /* Prevent duplicate reset requests while the main loop handles it. */
        s->control[index] &= ~WDT_CTRL_RESET_EN;
        qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET);
    }
}

static void apple_wdt_rearm(AppleT8015WdtState *s, unsigned index)
{
    uint32_t current;
    int64_t now;

    if (index == 0 && s->bark_timer) {
        timer_del(s->bark_timer);
    }
    if (s->bite_timer[index]) {
        timer_del(s->bite_timer[index]);
    }

    current = apple_wdt_current_time(s, index);
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (index == 0 && s->bark_armed &&
        (s->control[0] & WDT_CTRL_IRQ_EN) &&
        s->bark_time > current) {
        timer_mod_ns(s->bark_timer, now +
                     apple_wdt_ticks_to_ns((uint64_t)s->bark_time - current));
    } else if (index == 0 && s->bark_armed &&
               (s->control[0] & WDT_CTRL_IRQ_EN) &&
               s->bark_time <= current) {
        s->control[0] |= WDT_CTRL_IRQ_STATUS;
        apple_wdt_update_irq(s);
    }

    if ((s->control[index] & WDT_CTRL_RESET_EN) && s->bite_armed[index]) {
        uint64_t remaining = s->bite_time[index] > current
            ? (uint64_t)s->bite_time[index] - current : 0;
        int64_t delay = remaining ? apple_wdt_ticks_to_ns(remaining) : 1;
        timer_mod_ns(s->bite_timer[index], now + delay);
    }
}

static uint32_t apple_wdt_read_register(AppleT8015WdtState *s,
                                        hwaddr offset)
{
    switch (offset) {
    case WD0_CUR_TIME:
    case WD1_CUR_TIME:
    case WD2_CUR_TIME:
        return apple_wdt_current_time(s, offset / 0x10);
    case WD0_BITE_TIME:
        return s->bite_time[0];
    case WD0_BARK_TIME:
        return s->bark_time;
    case WD0_CTRL:
        return s->control[0];
    case WD1_BITE_TIME:
        return s->bite_time[1];
    case WD1_CTRL:
        return s->control[1];
    case WD2_BITE_TIME:
        return s->bite_time[2];
    case WD2_CTRL:
        return s->control[2];
    default:
        return 0;
    }
}

static uint64_t apple_wdt_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleT8015WdtState *s = APPLE_T8015_WDT(opaque);

    if (size != 4 || (offset & 3) || offset >= s->mapping_size) {
        return 0;
    }
    return apple_wdt_read_register(s, offset);
}

static void apple_wdt_write_control(AppleT8015WdtState *s,
                                    unsigned index, uint32_t value)
{
    uint32_t status = s->control[index] & WDT_CTRL_IRQ_STATUS;

    if (value & WDT_CTRL_IRQ_STATUS) {
        status = 0;
    }
    s->control[index] = (value & (WDT_CTRL_IRQ_EN | WDT_CTRL_RESET_EN)) |
                        status;
    apple_wdt_rearm(s, index);
    if (index == 0) {
        apple_wdt_update_irq(s);
    }
}

static void apple_wdt_write(void *opaque, hwaddr offset,
                            uint64_t value64, unsigned size)
{
    AppleT8015WdtState *s = APPLE_T8015_WDT(opaque);
    uint32_t value = value64;
    unsigned index;

    if (size != 4 || (offset & 3) || offset >= s->mapping_size) {
        return;
    }

    switch (offset) {
    case WD0_CUR_TIME:
    case WD1_CUR_TIME:
    case WD2_CUR_TIME:
        index = offset / 0x10;
        s->current_base[index] = value;
        s->current_start_ns[index] =
            qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        apple_wdt_rearm(s, index);
        break;
    case WD0_BITE_TIME:
        s->bite_time[0] = value;
        s->bite_armed[0] = true;
        apple_wdt_rearm(s, 0);
        break;
    case WD0_BARK_TIME:
        s->bark_time = value;
        s->bark_armed = true;
        apple_wdt_rearm(s, 0);
        break;
    case WD0_CTRL:
        apple_wdt_write_control(s, 0, value);
        break;
    case WD1_BITE_TIME:
        s->bite_time[1] = value;
        s->bite_armed[1] = true;
        apple_wdt_rearm(s, 1);
        break;
    case WD1_CTRL:
        apple_wdt_write_control(s, 1, value);
        break;
    case WD2_BITE_TIME:
        s->bite_time[2] = value;
        s->bite_armed[2] = true;
        apple_wdt_rearm(s, 2);
        break;
    case WD2_CTRL:
        apple_wdt_write_control(s, 2, value);
        break;
    default:
        break;
    }
}

static const MemoryRegionOps apple_wdt_ops = {
    .read = apple_wdt_read,
    .write = apple_wdt_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static void apple_wdt_reset(DeviceState *dev)
{
    AppleT8015WdtState *s = APPLE_T8015_WDT(dev);
    unsigned index;

    for (index = 0; index < 3; index++) {
        timer_del(s->bite_timer[index]);
        s->current_base[index] = 0;
        s->current_start_ns[index] =
            qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        s->bite_time[index] = 0;
        s->control[index] = 0;
        s->bite_armed[index] = false;
    }
    timer_del(s->bark_timer);
    s->bark_time = 0;
    s->bark_armed = false;
    apple_wdt_update_irq(s);
}

static void apple_wdt_init(Object *obj)
{
    AppleT8015WdtState *s = APPLE_T8015_WDT(obj);
    SysBusDevice *bus = SYS_BUS_DEVICE(obj);

    s->mapping_size = APPLE_WDT_SIZE;
    memory_region_init_io(&s->iomem, obj, &apple_wdt_ops, s,
                          TYPE_APPLE_T8015_WDT, APPLE_WDT_SIZE);
    sysbus_init_mmio(bus, &s->iomem);
    sysbus_init_irq(bus, &s->irq);

    s->bark_context = (AppleT8015WdtTimerContext){ .wdt = s, .index = 0, .bark = true };
    s->bark_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, apple_wdt_bark_expired,
                                 &s->bark_context);
    for (unsigned index = 0; index < 3; index++) {
        s->bite_context[index] = (AppleT8015WdtTimerContext){
            .wdt = s, .index = index, .bark = false
        };
        s->bite_timer[index] = timer_new_ns(QEMU_CLOCK_VIRTUAL,
                                            apple_wdt_bite_expired,
                                            &s->bite_context[index]);
    }
}

static void apple_wdt_finalize(Object *obj)
{
    AppleT8015WdtState *s = APPLE_T8015_WDT(obj);
    timer_free(s->bark_timer);
    for (unsigned index = 0; index < 3; index++) {
        timer_free(s->bite_timer[index]);
    }
}

static void apple_wdt_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->reset = apple_wdt_reset;
    dc->user_creatable = true;
    (void)data;
}

static const TypeInfo apple_wdt_info = {
    .name = TYPE_APPLE_T8015_WDT,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleT8015WdtState),
    .instance_init = apple_wdt_init,
    .instance_finalize = apple_wdt_finalize,
    .class_init = apple_wdt_class_init,
};

static void apple_wdt_register_types(void)
{
    type_register_static(&apple_wdt_info);
}

type_init(apple_wdt_register_types);

DeviceState *apple_t8015_wdt_create(hwaddr soc_base, XNUDTNode *node,
                                    qemu_irq irq)
{
    DeviceState *dev;
    SysBusDevice *bus;
    AppleT8015WdtState *s;
    XNUDTProp *reg;
    uint64_t offset;

    if (!node) {
        return NULL;
    }
    reg = arm_get_xnu_devicetree_prop(node, "reg");
    if (!reg || reg->length < 16) {
        return NULL;
    }

    offset = ldq_le_p(reg->value);
    dev = qdev_new(TYPE_APPLE_T8015_WDT);
    s = APPLE_T8015_WDT(dev);
    s->mapping_size = ldq_le_p(reg->value + 8);
    if (s->mapping_size < APPLE_WDT_SIZE) {
        object_unref(OBJECT(dev));
        return NULL;
    }

    bus = SYS_BUS_DEVICE(dev);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map(bus, 0, soc_base + offset);
    sysbus_connect_irq(bus, 0, irq);
    return dev;
}
