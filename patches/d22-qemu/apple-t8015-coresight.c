// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple T8015 CoreSight software-lock pairs. This is not an external
 * debug/trace port: no access to guest CPU state, run control, debug
 * authentication, trace capture, or memory is provided by this model.
 *
 * XNU wrote the architectural LAR key at CPU0 coresight-reg + 0xfb0
 * and its decoded initialization also writes component + 0x20000 + 0xfb0.
 * Map those architected LAR/LSR pairs for the six DT-declared CPU
 * apertures. With real secondary starts, XNU #348 then loaded the
 * first three per-core CPMU counter snapshots (64-bit, +0x200/208/210
 * in the +0x20000 component). Apple's public XNU osfmk/arm64/kpc.c
 * identifies ACC_CPMU_PMC0_OFFSET as 0x200. Expose exactly those three
 * inactive, reset-zero read-only snapshots: the TCG CPU profile does
 * not count Apple-specific events. No performance measurement is claimed.
 *
 * References: Arm CoreSight SoC TRM DDI0480 (Lock Status Register);
 * Linux v6.12 include/linux/coresight.h and
 * drivers/hwtracing/coresight/coresight-priv.h (LAR/LSR and unlock key).
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "hw/sysbus.h"
#include "hw/arm/xnu.h"
#include "hw/arm/xnudt.h"
#include "hw/misc/apple-t8015-coresight.h"

#define TYPE_APPLE_T8015_CORESIGHT "apple.t8015-coresight-lock"
OBJECT_DECLARE_SIMPLE_TYPE(AppleT8015CoresightState, APPLE_T8015_CORESIGHT)

#define T8015_CORESIGHT_SIZE    0x40000
#define T8015_CORESIGHT_LAR     0xfb0
#define T8015_CORESIGHT_PAIR    8
#define CORESIGHT_UNLOCK_KEY    0xc5acce55u
#define CORESIGHT_LOCKEXIST     (1u << 0)
#define CORESIGHT_LOCKGRANT    (1u << 1)
#define T8015_CORESIGHT_CPUS    6
#define TYPE_APPLE_T8015_CPMU_SNAPSHOT "apple.t8015-cpmu-snapshot"
#define T8015_CPMU_COMPONENT    0x20000
#define T8015_CPMU_PMC0         0x200
#define T8015_CPMU_SNAPSHOT_SIZE (3 * 8)

struct AppleT8015CoresightState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    bool locked;
};

/* Region starts at LAR. LSR is the following 32-bit read-only word. */
static uint64_t apple_coresight_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleT8015CoresightState *s = opaque;

    (void)size;
    if (offset == 4) {
        return CORESIGHT_LOCKEXIST | (s->locked ? CORESIGHT_LOCKGRANT : 0);
    }
    return 0; /* LAR has no readable payload. */
}

static void apple_coresight_write(void *opaque, hwaddr offset, uint64_t value,
                                  unsigned size)
{
    AppleT8015CoresightState *s = opaque;

    (void)size;
    if (offset == 0) {
        /* This software lock only changes the emulated lock status. It
         * cannot enable a debugger, trace source or any privileged access. */
        s->locked = (uint32_t)value != CORESIGHT_UNLOCK_KEY;
    }
}

static const MemoryRegionOps apple_coresight_ops = {
    .read = apple_coresight_read,
    .write = apple_coresight_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
    .impl.min_access_size = 4,
    .impl.max_access_size = 4,
};

static void apple_coresight_reset(DeviceState *dev)
{
    APPLE_T8015_CORESIGHT(dev)->locked = true;
}

static void apple_coresight_init(Object *obj)
{
    AppleT8015CoresightState *s = APPLE_T8015_CORESIGHT(obj);
    s->locked = true;
    memory_region_init_io(&s->iomem, obj, &apple_coresight_ops, s,
                          TYPE_APPLE_T8015_CORESIGHT, T8015_CORESIGHT_PAIR);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
}

static void apple_coresight_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);
    dc->reset = apple_coresight_reset;
    dc->user_creatable = false;
    (void)data;
}

static const TypeInfo apple_coresight_info = {
    .name = TYPE_APPLE_T8015_CORESIGHT,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleT8015CoresightState),
    .instance_init = apple_coresight_init,
    .class_init = apple_coresight_class_init,
};

/*
 * Read-only snapshot aperture for PMC0..2. No program/enable/overflow
 * register model exists, so these counters are inactive and read zero.
 * Do not invent advancing cycle/instruction counts or permit writes.
 * Strictly accept the 64-bit accesses in the observed kernel sequence,
 * not arbitrary data reads from the rest of CoreSight.
 */
OBJECT_DECLARE_SIMPLE_TYPE(AppleT8015CpmuSnapshotState, APPLE_T8015_CPMU_SNAPSHOT)

struct AppleT8015CpmuSnapshotState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
};

static bool apple_cpmu_snapshot_accepts(void *opaque, hwaddr offset,
                                        unsigned size, bool is_write,
                                        MemTxAttrs attrs)
{
    (void)opaque;
    (void)attrs;
    return !is_write && size == 8 && !(offset & 7) &&
           offset < T8015_CPMU_SNAPSHOT_SIZE;
}

static uint64_t apple_cpmu_snapshot_read(void *opaque, hwaddr offset,
                                         unsigned size)
{
    (void)opaque;
    (void)offset;
    (void)size;
    return 0;
}

static void apple_cpmu_snapshot_write(void *opaque, hwaddr offset,
                                       uint64_t value, unsigned size)
{
    /* The accepts callback rejects all writes before dispatch. */
    (void)opaque;
    (void)offset;
    (void)value;
    (void)size;
}

static const MemoryRegionOps apple_cpmu_snapshot_ops = {
    .read = apple_cpmu_snapshot_read,
    .write = apple_cpmu_snapshot_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 8,
    .valid.max_access_size = 8,
    .valid.unaligned = false,
    .valid.accepts = apple_cpmu_snapshot_accepts,
    .impl.min_access_size = 8,
    .impl.max_access_size = 8,
};

static void apple_cpmu_snapshot_init(Object *obj)
{
    AppleT8015CpmuSnapshotState *s = APPLE_T8015_CPMU_SNAPSHOT(obj);

    memory_region_init_io(&s->iomem, obj, &apple_cpmu_snapshot_ops, s,
                          TYPE_APPLE_T8015_CPMU_SNAPSHOT,
                          T8015_CPMU_SNAPSHOT_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
}

static void apple_cpmu_snapshot_class_init(ObjectClass *klass, void *data)
{
    DEVICE_CLASS(klass)->user_creatable = false;
    (void)data;
}

static const TypeInfo apple_cpmu_snapshot_info = {
    .name = TYPE_APPLE_T8015_CPMU_SNAPSHOT,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleT8015CpmuSnapshotState),
    .instance_init = apple_cpmu_snapshot_init,
    .class_init = apple_cpmu_snapshot_class_init,
};

static void apple_coresight_register_types(void)
{
    type_register_static(&apple_coresight_info);
    type_register_static(&apple_cpmu_snapshot_info);
}

type_init(apple_coresight_register_types);

static void apple_coresight_map_pair(hwaddr address)
{
    DeviceState *dev = qdev_new(TYPE_APPLE_T8015_CORESIGHT);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);
    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map_overlap(bus, 0, address, -10);
}

static void apple_cpmu_snapshot_map(hwaddr address)
{
    DeviceState *dev = qdev_new(TYPE_APPLE_T8015_CPMU_SNAPSHOT);
    SysBusDevice *bus = SYS_BUS_DEVICE(dev);

    sysbus_realize_and_unref(bus, &error_fatal);
    sysbus_mmio_map_overlap(bus, 0, address, -10);
}

void apple_t8015_coresight_create(XNUDTNode *cpus)
{
    uint32_t seen = 0;
    uint64_t bases[T8015_CORESIGHT_CPUS] = { 0 };

    g_return_if_fail(cpus != NULL);
    for (GList *entry = cpus->children; entry; entry = entry->next) {
        XNUDTNode *cpu = entry->data;
        XNUDTProp *cs = arm_get_xnu_devicetree_prop(cpu, "coresight-reg");
        XNUDTProp *reg;
        unsigned index;
        uint64_t base, size;
        bool overlap = false;

        if (!cs) {
            continue;
        }
        reg = arm_get_xnu_devicetree_prop(cpu, "reg");
        if (!reg || reg->length != 4 || cs->length != 16) {
            error_report("Invalid T8015 CPU CoreSight tuple");
            continue;
        }
        index = ldl_le_p(reg->value);
        base = ldq_le_p(cs->value);
        size = ldq_le_p(cs->value + 8);
        /* /cpus coresight-reg values are already physical, not arm-io
         * child offsets. Reject malformed or overlapping apertures. */
        if (index >= T8015_CORESIGHT_CPUS || (seen & (1u << index)) ||
            (base & 0xfff) || size != T8015_CORESIGHT_SIZE ||
            size > UINT64_MAX - base) {
            error_report("Invalid T8015 CPU%u CoreSight aperture", index);
            continue;
        }
        for (unsigned i = 0; i < T8015_CORESIGHT_CPUS; i++) {
            if ((seen & (1u << i)) && base < bases[i] + size &&
                bases[i] < base + size) {
                overlap = true;
                break;
            }
        }
        if (overlap) {
            error_report("Overlapping T8015 CPU%u CoreSight aperture", index);
            continue;
        }
        seen |= 1u << index;
        bases[index] = base;

        apple_coresight_map_pair(base + T8015_CORESIGHT_LAR);
        apple_coresight_map_pair(base + T8015_CPMU_COMPONENT + T8015_CORESIGHT_LAR);
        apple_cpmu_snapshot_map(base + T8015_CPMU_COMPONENT + T8015_CPMU_PMC0);
        fprintf(stderr, "D22 CPU%u CoreSight software locks mapped at "
                "0x%" PRIx64 " and 0x%" PRIx64 "\n", index,
                base + T8015_CORESIGHT_LAR,
                base + T8015_CPMU_COMPONENT + T8015_CORESIGHT_LAR);
        fprintf(stderr, "D22 CPU%u inactive CPMU snapshots mapped at 0x%" PRIx64 "\n",
                index, base + T8015_CPMU_COMPONENT + T8015_CPMU_PMC0);
    }
}
