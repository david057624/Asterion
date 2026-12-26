/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Explicit QTest-only primary JPEG0 DART. Synthetic QOM transactions are
 * NOT a stock client interface; no JPEG device or guest node is exposed. */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "hw/arm/apple-t8015-dart-qtest.h"
#include "hw/sysbus.h"
#include "hw/irq.h"
#include "qapi/visitor.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "qemu/module.h"
#include "apple-t8015-dart-core.h"

#define DART_BASE UINT64_C(0x222004000)
#define DART_IRQ 272
#define TYPE_DART_JPEG0_QTEST "asterion-t8015-dart-jpeg0-qtest"
#define REJECT "ASTERION_D22_DART_JPEG0_QTEST_REJECTED: "
OBJECT_DECLARE_SIMPLE_TYPE(DartJpeg0Fixture, DART_JPEG0_QTEST)

struct DartJpeg0Fixture {
    SysBusDevice parent_obj;
    MemoryRegion mmio;
    MemoryRegion *ram;
    hwaddr ram_base;
    qemu_irq irq;
    T8015DartCore core;
    uint64_t fixture_iova;
    uint32_t fixture_data, fixture_result;
};
static bool allowed(void)
{
    return qtest_enabled() && qtest_driver() && !blk_next(NULL);
}
static bool ram_only(DartJpeg0Fixture *s, uint64_t pa, uint64_t len, bool write)
{
    MemoryRegionSection section;
    bool ok;
    uint64_t ram_size = s->core.ram_size;
    if (!allowed() || !len || pa < s->ram_base || len > ram_size ||
        pa - s->ram_base > ram_size - len) {
        return false;
    }
    section = memory_region_find(get_system_memory(), pa, len);
    if (!section.mr) {
        return false;
    }
    ok = section.mr == s->ram &&
         section.offset_within_address_space == pa &&
         section.offset_within_region == pa - s->ram_base &&
         int128_eq(section.size, int128_make64(len)) &&
         memory_region_is_ram(section.mr) &&
         !memory_region_is_ram_device(section.mr) &&
         !memory_region_is_protected(section.mr) &&
         !memory_region_is_rom(section.mr) &&
         (!write || !section.readonly);
    memory_region_unref(section.mr);
    return ok;
}
static bool ram_transfer(void *opaque, uint64_t pa, void *buf,
                         size_t len, bool write)
{
    DartJpeg0Fixture *s = opaque;
    uint64_t page = pa & ~UINT64_C(0xfff);
    if (!len || len > T8015_DART_PAGE_SIZE - (pa & 0xfff) ||
        !ram_only(s, page, T8015_DART_PAGE_SIZE, write) ||
        !ram_only(s, pa, len, write)) {
        return false;
    }
    return address_space_rw(&address_space_memory, pa,
                             MEMTXATTRS_UNSPECIFIED, buf, len, write) == MEMTX_OK;
}
static void report_irq(void *opaque, bool level)
{
    DartJpeg0Fixture *s = opaque;
    qemu_set_irq(s->irq, level);
}
static MemTxResult read_reg(void *opaque, hwaddr off, uint64_t *value,
                            unsigned size, MemTxAttrs attrs)
{
    DartJpeg0Fixture *s = opaque;
    uint32_t v = 0;
    (void)attrs;
    *value = 0;
    if (!allowed() || off >= T8015_DART_REGION_SIZE ||
        !t8015_dart_mmio_read(&s->core, (uint32_t)off, size, &v)) {
        return MEMTX_ERROR;
    }
    *value = v;
    return MEMTX_OK;
}
static MemTxResult write_reg(void *opaque, hwaddr off, uint64_t value,
                             unsigned size, MemTxAttrs attrs)
{
    DartJpeg0Fixture *s = opaque;
    (void)attrs;
    if (!allowed() || off >= T8015_DART_REGION_SIZE || value > UINT32_MAX ||
        !t8015_dart_mmio_write(&s->core, (uint32_t)off, size, (uint32_t)value)) {
        return MEMTX_ERROR;
    }
    return MEMTX_OK;
}
static const MemoryRegionOps ops = {
    .read_with_attrs = read_reg, .write_with_attrs = write_reg,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4, .valid.max_access_size = 4,
    .valid.unaligned = false,
    .impl.min_access_size = 4, .impl.max_access_size = 4,
    .impl.unaligned = false,
};
/* This QOM control is deliberately not a board hardware MMIO register.
 * Only QTest can issue one four-byte synthetic client transfer. */
static void fixture_transfer(Object *obj, Visitor *v, const char *name,
                             void *opaque, Error **errp)
{
    DartJpeg0Fixture *s = DART_JPEG0_QTEST(obj);
    uint32_t command;
    uint8_t data[4];
    (void)opaque;
    if (!visit_type_uint32(v, name, &command, errp)) {
        return;
    }
    if (!allowed() || (command != 1 && command != 2)) {
        error_setg(errp, REJECT "invalid synthetic transfer");
        return;
    }
    stl_le_p(data, s->fixture_data);
    bool ok = t8015_dart_transfer(&s->core, 0, 0x4a, s->fixture_iova,
                                  data, sizeof(data), command == 2);
    if (ok && command == 1) {
        s->fixture_data = ldl_le_p(data);
    }
    s->fixture_result = ok ? 1 : 2;
}
static void reset_fixture(DeviceState *dev)
{
    DartJpeg0Fixture *s = DART_JPEG0_QTEST(dev);
    t8015_dart_reset(&s->core);
    s->fixture_iova = s->fixture_data = s->fixture_result = 0;
}
static void realize(DeviceState *dev, Error **errp)
{
    DartJpeg0Fixture *s = DART_JPEG0_QTEST(dev);
    if (!allowed() || !s->ram || !s->irq ||
        !t8015_dart_init(&s->core, 1, s->ram_base,
                          memory_region_size(s->ram), ram_transfer, report_irq, s)) {
        error_setg(errp, REJECT "prerequisite changed");
        return;
    }
    reset_fixture(dev);
}
static void instance_init(Object *obj)
{
    DartJpeg0Fixture *s = DART_JPEG0_QTEST(obj);
    memory_region_init_io(&s->mmio, obj, &ops, s,
                          "t8015.dart-jpeg0-qtest", T8015_DART_REGION_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->mmio);
    object_property_add_uint64_ptr(obj, "fixture-iova", &s->fixture_iova,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint32_ptr(obj, "fixture-data", &s->fixture_data,
                                   OBJ_PROP_FLAG_READWRITE);
    object_property_add_uint32_ptr(obj, "fixture-result", &s->fixture_result,
                                   OBJ_PROP_FLAG_READ);
    object_property_add(obj, "fixture-transfer", "uint32", NULL,
                        fixture_transfer, NULL, NULL);
}
static void class_init(ObjectClass *klass, void *opaque)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    (void)opaque;
    dc->user_creatable = false;
    dc->realize = realize;
    dc->reset = reset_fixture;
}
static const TypeInfo dart_type = {
    .name = TYPE_DART_JPEG0_QTEST,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(DartJpeg0Fixture),
    .instance_init = instance_init,
    .class_init = class_init,
};
static void register_types(void)
{
    type_register_static(&dart_type);
}
type_init(register_types);

static XNUDTNode *unique_child(XNUDTNode *parent, const char *name)
{
    XNUDTNode *found = NULL;
    for (GList *i = parent ? parent->children : NULL; i; i = i->next) {
        XNUDTNode *n = i->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name) + 1 && !memcmp(p->value, name, p->length)) {
            if (found) {
                return NULL;
            }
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
static bool bytes(XNUDTNode *n, const char *name, const void *value, size_t len)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == len && !memcmp(p->value, value, len);
}
static bool str(XNUDTNode *n, const char *name, const char *value)
{
    return bytes(n, name, value, strlen(value) + 1);
}
static bool words2(XNUDTNode *n, const char *name, uint32_t a, uint32_t b)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == 8 && ldl_le_p(p->value) == a &&
           ldl_le_p(p->value + 4) == b;
}
static bool qwords2(XNUDTNode *n, const char *name, uint64_t a, uint64_t b)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == 16 && ldq_le_p(p->value) == a &&
           ldq_le_p(p->value + 8) == b;
}
static bool unique_link(XNUDTNode *parent, uint32_t phandle)
{
    unsigned count = 0;
    for (GList *i = parent ? parent->children : NULL; i; i = i->next) {
        count += word(i->data, "AAPL,phandle", phandle);
    }
    return count == 1;
}
static bool range_matches(XNUDTNode *bus, uint64_t off, uint64_t pa)
{
    XNUDTProp *p = arm_get_xnu_devicetree_prop(bus, "ranges");
    unsigned count = 0;
    if (!p || !p->length || p->length % 24) {
        return false;
    }
    for (unsigned i = 0; i < p->length; i += 24) {
        uint64_t lo = ldq_le_p(p->value + i);
        uint64_t target = ldq_le_p(p->value + i + 8);
        uint64_t span = ldq_le_p(p->value + i + 16);
        uint64_t delta;
        if (off < lo) {
            continue;
        }
        delta = off - lo;
        if (delta >= span || T8015_DART_REGION_SIZE > span - delta) {
            continue;
        }
        if (delta > UINT64_MAX - target || target + delta != pa) {
            return false;
        }
        ++count;
    }
    return count == 1;
}
bool apple_t8015_dart_qtest_prepare(bool requested, XNUDTNode *root,
                                   Error **errp)
{
    XNUDTNode *bus, *dart, *jpeg, *mapper, *aic;
    uint32_t aic_id, jpeg_id, dart_id, mapper_id;
    static const char jpeg_compat[] = "jpeg,t8015\0jpeg,s5l8920x";
    static const char instance[12] = "TRADDART";
    if (!requested) {
        return true;
    }
    if (!allowed()) {
        error_setg(errp, REJECT "QTest accelerator and frontend without block backend required");
        return false;
    }
    if (str(root, "model", "iPhone10,3") && str(root, "target-type", "D22")) {
        aic_id = 28; jpeg_id = 133; dart_id = 134; mapper_id = 135;
    } else if (str(root, "model", "iPhone10,6") && str(root, "target-type", "D221")) {
        aic_id = 30; jpeg_id = 135; dart_id = 136; mapper_id = 137;
    } else {
        goto bad;
    }
    bus = unique_child(root, "arm-io");
    dart = unique_child(bus, "dart-jpeg0");
    jpeg = unique_child(bus, "jpeg0");
    mapper = unique_child(dart, "mapper-jpeg0");
    aic = unique_child(bus, "aic");
    if (!bus || !dart || !jpeg || !mapper || !aic ||
        dart->nprops != 17 || jpeg->nprops != 13 || mapper->nprops != 7 ||
        g_list_length(dart->children) != 1 || jpeg->children || mapper->children ||
        !str(dart, "compatible", "dart,t8015") || !str(dart, "device_type", "dart") ||
        !word(dart, "AAPL,phandle", dart_id) || !unique_link(bus, dart_id) ||
        !word(jpeg, "AAPL,phandle", jpeg_id) || !unique_link(bus, jpeg_id) ||
        !word(aic, "AAPL,phandle", aic_id) || !unique_link(bus, aic_id) ||
        !word(mapper, "AAPL,phandle", mapper_id) || !unique_link(dart, mapper_id) ||
        !word(dart, "interrupt-parent", aic_id) ||
        !word(jpeg, "interrupt-parent", aic_id) ||
        !word(dart, "interrupts", DART_IRQ) || !word(jpeg, "interrupts", 271) ||
        !word(dart, "clock-gates", 146) || !word(dart, "power-gates", 146) ||
        !word(dart, "page-size", 4096) || !word(dart, "sids", 1) ||
        !word(dart, "stt-idx-width", 10) || !word(dart, "dart-options", 5) ||
        !word(dart, "fetch-config", 0x000e0303) ||
        !word(dart, "diag-config", 0x80000100) ||
        !qwords2(dart, "error-reflector", 0x233ffc000, 0x233ffc000) ||
        !bytes(dart, "instance", instance, sizeof(instance)) ||
        !qwords2(dart, "reg", 0x22004000, 0x4000) ||
        !range_matches(bus, 0x22004000, DART_BASE) ||
        !bytes(jpeg, "compatible", jpeg_compat, sizeof(jpeg_compat)) ||
        !str(jpeg, "device_type", "jpeg") || !str(jpeg, "hw-type", "a0103") ||
        !str(jpeg, "coprovider-group", "jpeg") ||
        !word(jpeg, "iommu-parent", mapper_id) ||
        !qwords2(jpeg, "reg", 0x22000000, 0x4000) ||
        !range_matches(bus, 0x22000000, UINT64_C(0x222000000)) ||
        !words2(jpeg, "clock-gates", 144, 41) ||
        !words2(jpeg, "power-gates", 144, 41) ||
        !words2(jpeg, "clock-ids", 318, 319) ||
        !str(mapper, "compatible", "iommu-mapper") ||
        !str(mapper, "device_type", "dart-mapper") ||
        !word(mapper, "reg", 0) || !word(mapper, "tail-padding", 2) ||
        !qwords2(mapper, "dead-mappings", 0x7ffff000, 0x1000)) {
        goto bad;
    }
    return true;
bad:
    error_setg(errp, REJECT "unexpected exact D22/D221 JPEG0 DART topology");
    return false;
}
bool apple_t8015_dart_qtest_create(bool requested, Object *owner,
                                  MemoryRegion *ram, hwaddr base,
                                  DeviceState *aic, Error **errp)
{
    DeviceState *dev;
    DartJpeg0Fixture *s;
    SysBusDevice *bus;
    MemoryRegionSection section;
    if (!requested) {
        return true;
    }
    if (!allowed() || !owner || !aic || !ram ||
        object_property_find(owner, "dart-jpeg0-fixture") ||
        !memory_region_is_ram(ram) || memory_region_is_ram_device(ram) ||
        memory_region_is_protected(ram) || memory_region_is_rom(ram) ||
        base != UINT64_C(0x40000000) ||
        memory_region_size(ram) != UINT64_C(3221225472)) {
        error_setg(errp, REJECT "prerequisite changed");
        return false;
    }
    section = memory_region_find(get_system_memory(), DART_BASE, T8015_DART_REGION_SIZE);
    if (section.mr) {
        memory_region_unref(section.mr);
        error_setg(errp, REJECT "existing DART MMIO overlap");
        return false;
    }
    dev = qdev_new(TYPE_DART_JPEG0_QTEST);
    s = DART_JPEG0_QTEST(dev);
    bus = SYS_BUS_DEVICE(dev);
    s->ram = ram;
    s->ram_base = base;
    /* Pinned manually initialized AIC has no canonical QOM path. */
    s->irq = qdev_get_gpio_in(aic, DART_IRQ);
    object_property_add_child(owner, "dart-jpeg0-fixture", OBJECT(dev));
    if (!sysbus_realize_and_unref(bus, errp)) {
        object_unparent(OBJECT(dev));
        return false;
    }
    sysbus_mmio_map(bus, 0, DART_BASE);
    reset_fixture(dev);
    fprintf(stderr, "ASTERION_D22_DART_JPEG0_QTEST_MODE_ONLY (synthetic DMA client, no guest)\n");
    return true;
}
