// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple T8015 PMGR register model for the D22 iPhone X QEMU machine.
 *
 * The register fields and power-state protocol follow the upstream Linux
 * apple,pmgr-pwrstate binding/driver. Packed D22 ps-regs/devices address
 * layout is also documented by Asahi Linux m1n1 src/pmgr.c. This model implements the MMIO
 * register interface and immediate target-to-actual state transitions.
 * It does not physically gate clocks, reset lines, or power rails.
 */

#include "qemu/osdep.h"
#include "qemu/module.h"
#include "qemu/error-report.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "hw/sysbus.h"
#include "hw/arm/xnu.h"
#include "hw/arm/xnudt.h"
#include "hw/misc/apple-pmgr.h"

#define TYPE_APPLE_T8015_PMGR "apple.t8015-pmgr"
OBJECT_DECLARE_SIMPLE_TYPE(ApplePMGRState, APPLE_T8015_PMGR)

#define PMGR_RESET        (1u << 31)
#define PMGR_AUTO_ENABLE  (1u << 28)
#define PMGR_PS_AUTO      (0x0fu << 24)
#define PMGR_PS_MIN       (0x0fu << 16)
#define PMGR_PARENT_OFF   (1u << 11)
#define PMGR_DEV_DISABLE  (1u << 10)
#define PMGR_WAS_CLKGATED (1u << 9)
#define PMGR_WAS_PWRGATED (1u << 8)
#define PMGR_PS_ACTUAL    (0x0fu << 4)
#define PMGR_PS_TARGET    (0x0fu)

#define PMGR_PS_ACTIVE    0x0fu
#define PMGR_PS_CLKGATE   0x04u
#define PMGR_PS_PWRGATE   0x00u

#define PMGR_REG_POWER_ACTIVE 1
#define PMGR_REG_POWER_OFF    2
#define T8015_PMGR_AUX_PS_OFFSET 0x80240

struct ApplePMGRState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    uint32_t *registers;
    uint8_t *power_state_register;
    uint64_t size;
    unsigned register_count;
    bool auxiliary;
};

static uint32_t apple_pmgr_read_reg(ApplePMGRState *s, hwaddr offset)
{
    unsigned index = offset >> 2;

    if (index >= s->register_count) {
        return 0;
    }
    return s->registers[index];
}

static void apple_pmgr_write_power_state(ApplePMGRState *s,
                                         unsigned index, uint32_t value)
{
    uint32_t old = s->registers[index];
    uint32_t actual = (value & PMGR_PS_TARGET) << 4;
    uint32_t flags = old & (PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED);

    /* The WAS_* bits are hardware status flags and are write-one-to-clear. */
    flags &= ~(value & (PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED));

    /*
     * A guest power-domain request is completed immediately in this model:
     * PS_ACTUAL follows PS_TARGET. The host does not actually gate power.
     * Keep the rest of the writable PMGR state bits as programmed by XNU.
     */
    s->registers[index] =
        (value & ~(PMGR_PS_ACTUAL | PMGR_WAS_CLKGATED | PMGR_WAS_PWRGATED)) |
        actual | flags;
}

static uint64_t apple_pmgr_read(void *opaque, hwaddr offset, unsigned size)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(opaque);

    if (size == 8 && s->auxiliary && !(offset & 7) &&
        offset <= s->size && s->size - offset >= 8) {
        return apple_pmgr_read_reg(s, offset) |
               ((uint64_t)apple_pmgr_read_reg(s, offset + 4) << 32);
    }
    if (size != 4 || (offset & 3) || offset >= s->size) {
        return 0;
    }
    return apple_pmgr_read_reg(s, offset);
}

static void apple_pmgr_write(void *opaque, hwaddr offset,
                             uint64_t value64, unsigned size)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(opaque);
    unsigned index;
    uint32_t value = value64;

    if (size == 8 && s->auxiliary && !(offset & 7) &&
        offset <= s->size && s->size - offset >= 8) {
        s->registers[offset >> 2] = (uint32_t)value64;
        s->registers[(offset >> 2) + 1] = (uint32_t)(value64 >> 32);
        return;
    }
    if (size != 4 || (offset & 3) || offset >= s->size) {
        return;
    }

    index = offset >> 2;
    if (s->power_state_register[index]) {
        apple_pmgr_write_power_state(s, index, value);
    } else {
        /* Unclassified PMGR registers are retained as ordinary MMIO state. */
        s->registers[index] = value;
    }
}

/*
 * Power-state registers retain their 32-bit interface. Genuine T8015
 * XNU uses a 64-bit load from auxiliary address 0x208e70048; rejecting
 * that width causes a synchronous external abort even with a mapped
 * aperture. Keep both access widths coherent in auxiliary regions.
 */
static bool apple_pmgr_accepts(void *opaque, hwaddr offset, unsigned size,
                               bool is_write, MemTxAttrs attrs)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(opaque);

    (void)is_write;
    (void)attrs;
    return (size == 4 || (s->auxiliary && size == 8)) &&
           !(offset & (size - 1)) && offset <= s->size &&
           size <= s->size - offset;
}

static const MemoryRegionOps apple_pmgr_ops = {
    .read = apple_pmgr_read,
    .write = apple_pmgr_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 8,
    .valid.unaligned = false,
    .valid.accepts = apple_pmgr_accepts,
    .impl.min_access_size = 4,
    .impl.max_access_size = 8,
};

static void apple_pmgr_reset(DeviceState *dev)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(dev);
    unsigned index;

    memset(s->registers, 0, s->register_count * sizeof(uint32_t));
    for (index = 0; index < s->register_count; index++) {
        if (s->power_state_register[index] == PMGR_REG_POWER_ACTIVE) {
            s->registers[index] =
                (PMGR_PS_ACTIVE << 4) | PMGR_PS_ACTIVE;
        }
    }
}

static void apple_pmgr_init(Object *obj)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(obj);
    SysBusDevice *bus = SYS_BUS_DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &apple_pmgr_ops, s,
                          TYPE_APPLE_T8015_PMGR, 4);
    sysbus_init_mmio(bus, &s->iomem);
}

static void apple_pmgr_finalize(Object *obj)
{
    ApplePMGRState *s = APPLE_T8015_PMGR(obj);

    g_free(s->registers);
    g_free(s->power_state_register);
}

static void apple_pmgr_class_init(ObjectClass *klass, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(klass);

    dc->reset = apple_pmgr_reset;
    dc->user_creatable = true;
    (void)data;
}

static const TypeInfo apple_pmgr_info = {
    .name = TYPE_APPLE_T8015_PMGR,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(ApplePMGRState),
    .instance_init = apple_pmgr_init,
    .instance_finalize = apple_pmgr_finalize,
    .class_init = apple_pmgr_class_init,
};

static void apple_pmgr_register_types(void)
{
    type_register_static(&apple_pmgr_info);
}

type_init(apple_pmgr_register_types);

static void apple_pmgr_mark_power_domains(ApplePMGRState *s, XNUDTNode *node)
{
    GList *entry;

    for (entry = node->children; entry != NULL; entry = entry->next) {
        XNUDTNode *child = entry->data;
        XNUDTProp *reg = arm_get_xnu_devicetree_prop(child, "reg");
        XNUDTProp *label = arm_get_xnu_devicetree_prop(child, "label");
        uint32_t offset;
        unsigned index;

        /* PMGR subnodes with label+reg describe individual power domains. */
        if (reg == NULL || reg->length < 4 || label == NULL) {
            continue;
        }

        offset = ldl_le_p(reg->value);
        if ((offset & 3) != 0 || (uint64_t)offset + 4 > s->size) {
            continue;
        }

        index = offset >> 2;
        s->power_state_register[index] = PMGR_REG_POWER_ACTIVE;
        s->registers[index] = (PMGR_PS_ACTIVE << 4) | PMGR_PS_ACTIVE;
    }
}

/*
 * The Apple (not Linux) flattened device tree describes actual T8015 power
 * state registers with a table of 12-byte groups (window index, base
 * offset, group attributes) and 48-byte device descriptors. In each
 * descriptor byte 10 is the 8-byte register index, byte 11 selects the
 * group, and bit 4 indicates a virtual device without an MMIO register.
 *
 * Reference: AsahiLinux/m1n1 src/pmgr.c pmgr_get_psreg/device_get_addr.
 * Keep the two data formats separate: labelled Linux child domains and
 * Apple's packed tables. Do not assume any unclassified register is a PS.
 */
#define PMGR_GROUP_LEN 12
#define PMGR_DEVICE_LEN 48
#define PMGR_FLAG_VIRTUAL 0x10
#define PMGR_REG_TUPLE_LEN 16
#define PMGR_BUS_RANGE_LEN 24
#define PMGR_MAX_WINDOWS 64

static unsigned apple_pmgr_mark_packed_domains(ApplePMGRState *s,
    XNUDTProp *groups, XNUDTProp *devices, unsigned window)
{
    unsigned count = 0;
    if (groups == NULL || devices == NULL ||
        groups->length % PMGR_GROUP_LEN || devices->length % PMGR_DEVICE_LEN) {
        return 0;
    }

    for (unsigned pos = 0; pos < devices->length; pos += PMGR_DEVICE_LEN) {
        const uint8_t *device = devices->value + pos;
        unsigned group = device[11];
        uint64_t offset;
        unsigned index;

        if ((device[0] & PMGR_FLAG_VIRTUAL) ||
            group >= groups->length / PMGR_GROUP_LEN) {
            continue;
        }
        const uint8_t *entry = groups->value + group * PMGR_GROUP_LEN;
        if (ldl_le_p(entry) != window) {
            continue;
        }
        offset = (uint64_t)ldl_le_p(entry + 4) + (uint64_t)device[10] * 8;
        if ((offset & 3) || offset + 4 > s->size) {
            continue;
        }
        index = offset >> 2;
        if (!s->power_state_register[index]) {
            count++;
        }
        s->power_state_register[index] = PMGR_REG_POWER_ACTIVE;
        s->registers[index] = (PMGR_PS_ACTIVE << 4) | PMGR_PS_ACTIVE;
    }
    return count;
}

/* Apple arm-io ranges are little-endian child/parent/size triples.
 * T8015 has a normal offset window plus an identity-mapped high aperture.
 * Blindly adding soc_base to tuple 29 relocates 0x60c000000 incorrectly.
 */
static bool apple_pmgr_translate_range(XNUDTProp *ranges, uint64_t offset,
                                       uint64_t size, hwaddr *physical)
{
    bool found = false;
    if (!ranges || !ranges->length || ranges->length % PMGR_BUS_RANGE_LEN ||
        size < 4 || (size & 3) || (offset & 3) || size > 0x100000 ||
        size > UINT64_MAX - offset) {
        return false;
    }
    for (unsigned i = 0; i < ranges->length; i += PMGR_BUS_RANGE_LEN) {
        const uint8_t *entry = ranges->value + i;
        uint64_t child = ldq_le_p(entry);
        uint64_t parent = ldq_le_p(entry + 8);
        uint64_t length = ldq_le_p(entry + 16);
        uint64_t delta, translated;

        if (offset < child) {
            continue;
        }
        delta = offset - child;
        if (delta >= length || size > length - delta ||
            delta > UINT64_MAX - parent) {
            continue;
        }
        translated = parent + delta;
        if ((translated & 3) || size > UINT64_MAX - translated ||
            (found && *physical != translated)) {
            return false;
        }
        *physical = translated;
        found = true;
    }
    return found;
}

static DeviceState *apple_pmgr_create_region(hwaddr physical, XNUDTNode *node,
    XNUDTProp *groups, XNUDTProp *devices, unsigned window,
    uint64_t size, bool auxiliary)
{
    DeviceState *dev;
    SysBusDevice *bus;
    ApplePMGRState *s;
    unsigned domains = 0;

    if (size < 4 || (size & 3) || size > 0x100000 ||
        (physical & 3) || size > UINT64_MAX - physical) {
        error_report("Invalid T8015 PMGR window %u: physical=0x%" PRIx64
                     " size=0x%" PRIx64, window, (uint64_t)physical, size);
        return NULL;
    }
    dev = qdev_new(TYPE_APPLE_T8015_PMGR);
    s = APPLE_T8015_PMGR(dev);
    s->size = size;
    s->register_count = size / sizeof(uint32_t);
    s->auxiliary = auxiliary;
    s->registers = g_new0(uint32_t, s->register_count);
    s->power_state_register = g_new0(uint8_t, s->register_count);
    memory_region_set_size(&s->iomem, size);
    if (!auxiliary) {
        if (window == 0) {
            apple_pmgr_mark_power_domains(s, node);
        }
        domains = apple_pmgr_mark_packed_domains(s, groups, devices, window);
        /*
         * This T8015-specific hardware power-state register is outside
         * the packed devices table. Genuine XNU writes target 0xf at
         * 0x232080240 and waits until bits [7:4] match [3:0]. The trace
         * showed reads stuck at 0xf. Do not infer semantics for other
         * unclassified registers; model only this confirmed handshake.
         * Keep the observed virtual reset value (off) until requested.
         */
        if (window == 0 && physical == 0x232000000 &&
            size >= T8015_PMGR_AUX_PS_OFFSET + 4) {
            unsigned index = T8015_PMGR_AUX_PS_OFFSET / 4;
            if (!s->power_state_register[index]) {
                s->power_state_register[index] = PMGR_REG_POWER_OFF;
                fprintf(stderr, "D22 PMGR auxiliary power-state register enabled\n");
            }
        }
    }

    bus = SYS_BUS_DEVICE(dev);
    sysbus_realize_and_unref(bus, &error_fatal);
    /* The wide DT windows contain more specific peripherals (e.g. WDT).
     * Map as the lower-priority PMGR backing region so a concrete mapped
     * device always keeps its own register semantics. */
    sysbus_mmio_map_overlap(bus, 0, physical, auxiliary ? -20 : -10);
    if (auxiliary) {
        fprintf(stderr, "D22 PMGR auxiliary MMIO: base=0x%" PRIx64
                ", size=0x%" PRIx64 "\n", (uint64_t)physical, size);
    } else {
        fprintf(stderr, "D22 PMGR window %u: base=0x%" PRIx64
                ", %u packed power-state registers\n", window,
                (uint64_t)physical, domains);
    }
    return dev;
}

/*
 * PMGR's genuine reg table also contains overlapping auxiliary performance
 * apertures. XNU's fault at 0xfffffff005677c2c translated using QEMU's
 * guest MMU to physical 0x208e70048 (tuple 6, also contained by tuple 7).
 * These are real DT-declared ranges, not bridge registers or power-state
 * groups. Merge aliases so the same register has a single backing store.
 * Concrete emulated devices and classified PMGR windows keep priority.
 *
 * This only retains ordinary register state; thermal/performance counters
 * and PLL/voltage behavior are not asserted to work.
 */
typedef struct PMGRAuxRange {
    uint64_t start, end;
} PMGRAuxRange;

static void apple_pmgr_map_auxiliary(XNUDTProp *bus_ranges, XNUDTNode *node,
    XNUDTProp *reg, unsigned windows, const bool *used, const bool *bridge)
{
    PMGRAuxRange ranges[PMGR_MAX_WINDOWS];
    unsigned count = 0;
    for (unsigned window = 0; window < windows; window++) {
        if (used[window] || bridge[window]) {
            continue;
        }
        uint64_t offset = ldq_le_p(reg->value + window * PMGR_REG_TUPLE_LEN);
        uint64_t size = ldq_le_p(reg->value + window * PMGR_REG_TUPLE_LEN + 8);
        hwaddr physical;
        if (!apple_pmgr_translate_range(bus_ranges, offset, size, &physical)) {
            error_report("Invalid T8015 auxiliary MMIO window %u", window);
            continue;
        }
        unsigned pos = count++;
        while (pos > 0 && ranges[pos - 1].start > physical) {
            ranges[pos] = ranges[pos - 1];
            pos--;
        }
        ranges[pos] = (PMGRAuxRange){ physical, physical + size };
    }
    for (unsigned i = 0; i < count; ) {
        uint64_t start = ranges[i].start, end = ranges[i].end;
        unsigned first = i++;
        while (i < count && ranges[i].start <= end) {
            end = MAX(end, ranges[i].end);
            i++;
        }
        /* Keep the emulation bounded, even on malformed guest DT data. */
        if (end - start > 0x100000) {
            error_report("D22 PMGR merged auxiliary aperture too large");
            continue;
        }
        apple_pmgr_create_region(start, node, NULL, NULL, first,
                                 end - start, true);
    }
}

DeviceState *apple_pmgr_create(XNUDTNode *arm_io, XNUDTNode *node)
{
    DeviceState *first = NULL;
    XNUDTProp *reg, *groups, *devices, *bridges, *bridge_index, *optional;
    XNUDTProp *bus_ranges;
    bool used[PMGR_MAX_WINDOWS] = { true };
    bool bridge_windows[PMGR_MAX_WINDOWS] = { false };
    unsigned windows;

    g_return_val_if_fail(arm_io != NULL && node != NULL, NULL);
    bus_ranges = arm_get_xnu_devicetree_prop(arm_io, "ranges");
    g_return_val_if_fail(bus_ranges != NULL && bus_ranges->length &&
                         !(bus_ranges->length % PMGR_BUS_RANGE_LEN), NULL);
    reg = arm_get_xnu_devicetree_prop(node, "reg");
    g_return_val_if_fail(reg != NULL && reg->length >= PMGR_REG_TUPLE_LEN &&
                         !(reg->length % PMGR_REG_TUPLE_LEN), NULL);
    windows = reg->length / PMGR_REG_TUPLE_LEN;
    g_return_val_if_fail(windows <= PMGR_MAX_WINDOWS, NULL);

    groups = arm_get_xnu_devicetree_prop(node, "ps-regs");
    devices = arm_get_xnu_devicetree_prop(node, "devices");
    if (groups && devices &&
        !(groups->length % PMGR_GROUP_LEN) &&
        !(devices->length % PMGR_DEVICE_LEN)) {
        for (unsigned pos = 0; pos < groups->length; pos += PMGR_GROUP_LEN) {
            unsigned window = ldl_le_p(groups->value + pos);
            if (window < windows) {
                used[window] = true;
            }
        }
    }

    /* PMGR bridge apertures are explicitly described by #bridges and
     * bridge-reg-index. Back mandatory virtual bridge registers with
     * ordinary readable/writable state reset to zero; actual physical
     * fabric QoS, arbitration and training are not modeled. An optional
     * bridge may lack boot-time tunables but still has physical registers
     * in the DT reg table. Map its aperture independently of the presence
     * of bridge-settings; do not synthesize optional tuning data. */
    bridges = arm_get_xnu_devicetree_prop(node, "#bridges");
    bridge_index = arm_get_xnu_devicetree_prop(node, "bridge-reg-index");
    optional = arm_get_xnu_devicetree_prop(node, "optional-bridge-mask");
    if (bridges && bridge_index && bridges->length == 4 &&
        bridge_index->length == 4 && (!optional || optional->length == 4)) {
        unsigned count = ldl_le_p(bridges->value);
        unsigned start = ldl_le_p(bridge_index->value);
        uint32_t optional_mask = optional ? ldl_le_p(optional->value) : 0;
        if (count <= 32 && start < windows && count <= windows - start) {
            for (unsigned bridge = 0; bridge < count; bridge++) {
                char property[32];
                bridge_windows[start + bridge] = true;
                g_snprintf(property, sizeof(property), "bridge-settings-%u", bridge);
                used[start + bridge] = true;
                if ((optional_mask & (1u << bridge)) &&
                    !arm_get_xnu_devicetree_prop(node, property)) {
                    fprintf(stderr, "D22 PMGR optional bridge %u mapped without tunables\n",
                            bridge);
                }
            }
        } else {
            error_report("Invalid T8015 bridge aperture topology");
        }
    }

    /* Map classified power-state and bridge windows first. Any remaining
     * DT-declared auxiliary register ranges get lower-priority backing. */
    for (unsigned window = 0; window < windows; window++) {
        if (used[window]) {
            uint64_t offset = ldq_le_p(reg->value + window * PMGR_REG_TUPLE_LEN);
            uint64_t size = ldq_le_p(reg->value + window * PMGR_REG_TUPLE_LEN + 8);
            hwaddr physical;
            if (!apple_pmgr_translate_range(bus_ranges, offset, size, &physical)) {
                error_report("Untranslated T8015 PMGR window %u", window);
                continue;
            }
            DeviceState *dev = apple_pmgr_create_region(physical, node,
                groups, devices, window, size, false);
            if (window == 0) {
                first = dev;
            }
        }
    }
    apple_pmgr_map_auxiliary(bus_ranges, node, reg, windows, used, bridge_windows);
    return first;
}
