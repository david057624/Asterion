/* SPDX-License-Identifier: GPL-3.0-or-later */
/* AP GPIO digital fixture, explicitly QTest-only. No board wiring or
 * stock guest access. No physical reset or electrical semantics asserted. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/arm/apple-t8015-gpio-probe.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "qemu/module.h"
#include "t8015-gpio-core.h"

#define GPIO_BASE UINT64_C(0x233100000)
#define TYPE_T8015_GPIO_FIXTURE "asterion-t8015-ap-gpio-qtest"
OBJECT_DECLARE_SIMPLE_TYPE(T8015GpioFixture, T8015_GPIO_FIXTURE)

struct T8015GpioFixture {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    qemu_irq irq[T8015_GPIO_GROUPS];
    T8015GpioCore core;
};

static bool fixture_allowed(void)
{
    return qtest_enabled() && qtest_driver() && !blk_next(NULL);
}
static void update_irqs(T8015GpioFixture *s)
{
    unsigned g;
    for (g = 0; g < T8015_GPIO_GROUPS; ++g) {
        qemu_set_irq(s->irq[g], t8015_gpio_irq(&s->core, g));
    }
}
static void input_changed(void *opaque, int pin, int level)
{
    T8015GpioFixture *s = T8015_GPIO_FIXTURE(opaque);
    if (fixture_allowed() && pin >= 0 && (level == 0 || level == 1) &&
        t8015_gpio_input(&s->core, (unsigned)pin, level != 0)) {
        update_irqs(s);
    }
}
static MemTxResult gpio_read(void *opaque, hwaddr offset, uint64_t *value,
                             unsigned size, MemTxAttrs attrs)
{
    T8015GpioFixture *s = opaque;
    uint32_t v = 0;
    (void)attrs;
    *value = 0;  /* Error return only, not a successful unsupported read. */
    if (!fixture_allowed() || offset >= T8015_GPIO_APERTURE ||
        !t8015_gpio_read(&s->core, (uint32_t)offset, size, &v)) {
        return MEMTX_ERROR;
    }
    *value = v;
    return MEMTX_OK;
}
static MemTxResult gpio_write(void *opaque, hwaddr offset, uint64_t value,
                              unsigned size, MemTxAttrs attrs)
{
    T8015GpioFixture *s = opaque;
    (void)attrs;
    if (!fixture_allowed() || offset >= T8015_GPIO_APERTURE ||
        value > UINT32_MAX ||
        !t8015_gpio_write(&s->core, (uint32_t)offset, size, (uint32_t)value)) {
        return MEMTX_ERROR;
    }
    update_irqs(s);
    return MEMTX_OK;
}
static const MemoryRegionOps ops = {
    .read_with_attrs = gpio_read,
    .write_with_attrs = gpio_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4, .valid.max_access_size = 4,
    .valid.unaligned = false,
    .impl.min_access_size = 4, .impl.max_access_size = 4,
    .impl.unaligned = false,
};
static void reset_fixture(DeviceState *dev)
{
    T8015GpioFixture *s = T8015_GPIO_FIXTURE(dev);
    t8015_gpio_reset(&s->core);
    update_irqs(s);
}
static void realize(DeviceState *dev, Error **errp)
{
    if (!fixture_allowed()) {
        error_setg(errp, "ASTERION_D22_GPIO_QTEST_REJECTED: prerequisite changed");
        return;
    }
    reset_fixture(dev);
}
static void instance_init(Object *obj)
{
    T8015GpioFixture *s = T8015_GPIO_FIXTURE(obj);
    SysBusDevice *bus = SYS_BUS_DEVICE(obj);
    memory_region_init_io(&s->mmio, obj, &ops, s,
                          "t8015.ap-gpio-qtest", T8015_GPIO_APERTURE);
    sysbus_init_mmio(bus, &s->mmio);
    qdev_init_gpio_in_named(DEVICE(obj), input_changed, "input", T8015_GPIO_PINS);
}
static void class_init(ObjectClass *klass, void *opaque)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    (void)opaque;
    dc->user_creatable = false;
    dc->realize = realize;
    dc->reset = reset_fixture;
}
static const TypeInfo gpio_type = {
    .name = TYPE_T8015_GPIO_FIXTURE,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(T8015GpioFixture),
    .instance_init = instance_init,
    .class_init = class_init,
};
static void register_types(void)
{
    type_register_static(&gpio_type);
}
type_init(register_types);

static XNUDTNode *child(XNUDTNode *parent, const char *name)
{
    XNUDTNode *found = NULL;
    GList *i;
    for (i = parent ? parent->children : NULL; i; i = i->next) {
        XNUDTNode *n = i->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name)+1 &&
            !memcmp(p->value, name, p->length)) {
            if (found) return NULL;
            found = n;
        }
    }
    return found;
}
static bool word(XNUDTNode *n, const char *name, uint32_t expected)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == 4 && ldl_le_p(p->value) == expected;
}
static bool unique_link(XNUDTNode *parent, uint32_t phandle)
{
    unsigned count = 0;
    GList *it;
    for (it = parent ? parent->children : NULL; it; it = it->next) {
        count += word(it->data, "AAPL,phandle", phandle);
    }
    return count == 1;
}
static bool string(XNUDTNode *n, const char *name, const char *expected)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == strlen(expected)+1 &&
           !memcmp(p->value, expected, p->length);
}
static bool range_ok(XNUDTProp *r, uint64_t offset, uint64_t size, uint64_t expect)
{
    unsigned i, count = 0;
    if (!r || !r->length || r->length % 24) return false;
    for (i = 0; i < r->length; i += 24) {
        uint64_t start = ldq_le_p(r->value+i), phys = ldq_le_p(r->value+i+8);
        uint64_t span = ldq_le_p(r->value+i+16), delta;
        if (offset < start) continue;
        delta = offset-start;
        if (delta >= span || size > span-delta || delta > UINT64_MAX-phys ||
            size > UINT64_MAX-(phys+delta)) continue;
        if (phys+delta != expect) return false;
        ++count;
    }
    return count == 1;
}

static bool gpio_words(XNUDTNode *n, const char *name,
                       const uint32_t *expected, unsigned count)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    unsigned i;
    if (!p || p->length != count * 4u) {
        return false;
    }
    for (i = 0; i < count; ++i) {
        if (ldl_le_p(p->value + i * 4u) != expected[i]) {
            return false;
        }
    }
    return true;
}
static bool exact_compat(XNUDTNode *n)
{
    static const char bytes[] = "gpio,t8015\0gpio,s5l8960x";
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, "compatible") : NULL;
    return p && p->length == sizeof(bytes) && !memcmp(p->value, bytes, sizeof(bytes));
}
bool apple_t8015_gpio_qtest_prepare(bool requested, XNUDTNode *root,
                                     Error **errp)
{
    XNUDTNode *bus, *gpio, *aic, *ans;
    XNUDTProp *reg, *ranges, *ic;
    uint32_t gpio_id, aic_id, ans_id;
    static const uint32_t irqs[7] = {50, 51, 52, 53, 54, 55, 56};
    uint32_t spi[4];
    if (!requested) {
        return true;
    }
    if (!fixture_allowed()) {
        error_setg(errp, "ASTERION_D22_GPIO_QTEST_REJECTED: QTest accelerator and frontend without block backend required");
        return false;
    }
    bus = child(root, "arm-io");
    gpio = child(bus, "gpio");
    aic = child(bus, "aic");
    ans = child(bus, "ans");
    if (string(root, "model", "iPhone10,3") && string(root, "target-type", "D22")) {
        gpio_id = 36; aic_id = 28; ans_id = 73;
    } else if (string(root, "model", "iPhone10,6") && string(root, "target-type", "D221")) {
        gpio_id = 38; aic_id = 30; ans_id = 75;
    } else {
        goto bad;
    }
    reg = gpio ? arm_get_xnu_devicetree_prop(gpio, "reg") : NULL;
    ranges = bus ? arm_get_xnu_devicetree_prop(bus, "ranges") : NULL;
    ic = gpio ? arm_get_xnu_devicetree_prop(gpio, "interrupt-controller") : NULL;
    if (!gpio || gpio->nprops != 13 || gpio->children ||
        !exact_compat(gpio) || !string(gpio, "role", "AP") ||
        !string(gpio, "device_type", "interrupt-controller") ||
        !word(gpio, "AAPL,phandle", gpio_id) || !unique_link(bus, gpio_id) ||
        !word(aic, "AAPL,phandle", aic_id) || !unique_link(bus, aic_id) ||
        !word(ans, "AAPL,phandle", ans_id) || !unique_link(bus, ans_id) ||
        !word(gpio, "interrupt-parent", aic_id) || !ic || ic->length != 0 ||
        !word(gpio, "#interrupt-cells", 2) || !word(gpio, "#address-cells", 0) ||
        !word(gpio, "#gpio-pins", T8015_GPIO_PINS) ||
        !word(gpio, "#gpio-int-groups", T8015_GPIO_GROUPS) ||
        !gpio_words(gpio, "interrupts", irqs, T8015_GPIO_GROUPS) ||
        !reg || reg->length != 16 || ldq_le_p(reg->value) != 0x33100000 ||
        ldq_le_p(reg->value+8) != T8015_GPIO_APERTURE ||
        !range_ok(ranges, 0x33100000, T8015_GPIO_APERTURE, GPIO_BASE)) {
        goto bad;
    }
    /* Verify the static provider relation only. No ANS/SPI signal,
     * firmware, readiness or attachment is simulated by this fixture. */
    spi[0] = gpio_id; spi[1] = 0x4750494f; spi[2] = 131; spi[3] = 0x00010001;
    if (!gpio_words(ans, "function-spi0_sclk_config", spi, 4)) {
        goto bad;
    }
    spi[2] = 132;
    if (!gpio_words(ans, "function-spi0_mosi_config", spi, 4)) {
        goto bad;
    }
    return true;
bad:
    error_setg(errp, "ASTERION_D22_GPIO_QTEST_REJECTED: unexpected exact AP GPIO topology");
    return false;
}

bool apple_t8015_gpio_qtest_create(bool requested, Object *owner,
                                  DeviceState *aic, Error **errp)
{
    MemoryRegionSection section;
    DeviceState *dev;
    SysBusDevice *bus;
    unsigned g;
    if (!requested) {
        return true;
    }
    if (!fixture_allowed() || !aic || !owner ||
        object_property_find(owner, "gpio-fixture")) {
        error_setg(errp, "ASTERION_D22_GPIO_QTEST_REJECTED: prerequisite changed");
        return false;
    }
    section = memory_region_find(get_system_memory(), GPIO_BASE, T8015_GPIO_APERTURE);
    if (section.mr) {
        memory_region_unref(section.mr);
        error_setg(errp, "ASTERION_D22_GPIO_QTEST_REJECTED: existing MMIO overlap");
        return false;
    }

    dev = qdev_new(TYPE_T8015_GPIO_FIXTURE);
    bus = SYS_BUS_DEVICE(dev);
    object_property_add_child(owner, "gpio-fixture", OBJECT(dev));
    if (!sysbus_realize_and_unref(bus, errp)) {
        object_unparent(OBJECT(dev));
        return false;
    }
    /* The pinned D22 AIC is manually initialized and lacks a canonical
     * QOM path. SysBus link resolution silently drops its child IRQs.
     * Like the isolated storage/USB fixtures, retain the actual AIC input
     * callback pointers instead; no new AIC parent/guest behavior. */
    for (g = 0; g < T8015_GPIO_GROUPS; ++g) {
        T8015_GPIO_FIXTURE(dev)->irq[g] = qdev_get_gpio_in(aic, 50 + g);
    }
    sysbus_mmio_map(bus, 0, GPIO_BASE);
    reset_fixture(dev);
    fprintf(stderr, "ASTERION_D22_GPIO_QTEST_MODE_ONLY (synthetic GPIO, no guest)\n");
    return true;
}
