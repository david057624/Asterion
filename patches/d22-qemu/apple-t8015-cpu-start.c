// SPDX-License-Identifier: GPL-2.0-or-later
/*
 * Minimal T8015 CPU cold-start register interface, for an unsigned virtual
 * direct-kernel boot. No fabricated secure boot or physical power sequencing.
 * Register/request layout is documented in Asahi Linux m1n1 src/smp.c:
 * T8015 uses PMGR+0xd4000, mask startup/status +4, enable core(s) +8;
 * D22's DT enumerates flat reg IDs 0..5. CPU-impl-reg +0 holds RVBAR.
 * XNU xnu-8796.121.2 osfmk/arm64/start.s documents reset vector = _start
 * rounded down to 4 KiB; reset starts at the vector, not the first CPU entry.
 * Genuine XNU #347 wrote all five secondary masks to +4/+8; no RVBAR writes
 * preceded those requests. Readback of the latches is virtual bookkeeping,
 * not a measured physical status protocol.
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qapi/error.h"
#include "exec/memory.h"
#include "sysemu/reset.h"
#include "hw/arm/xnudt.h"
#include "hw/arm/apple-t8015-cpu-start.h"
#include "target/arm/arm-powerctl.h"

#define T8015_CPUS             6
#define T8015_FLAT_MASK        ((1u << T8015_CPUS) - 1)
#define T8015_CPU_START_OFF    UINT64_C(0xd4000)
#define T8015_RVBAR_ADDR       UINT64_C(0x0000fffffffff000)
#define T8015_RVBAR_LOCK       UINT64_C(1)

typedef struct AppleT8015CpuRVBAR {
    ARMCPU *cpu;
    MemoryRegion iomem;
    hwaddr base;
    uint64_t value;
} AppleT8015CpuRVBAR;

typedef struct AppleT8015CpuStart {
    AppleT8015CpuRVBAR core[T8015_CPUS];
    MemoryRegion start_iomem;
    uint64_t reset_vector;
    uint32_t status_latch;
    uint32_t start_latch;
    uint32_t issued_mask;
} AppleT8015CpuStart;

/* No relocation fallback: fail on bad, ambiguous, or out-of-range DT data. */
static bool translate_arm_io(XNUDTProp *ranges, uint64_t child,
                             uint64_t size, uint64_t *physical)
{
    uint64_t result = 0;
    bool found = false;

    if (!ranges || !ranges->length || ranges->length % 24 ||
        !size || size > UINT64_MAX - child) {
        return false;
    }
    for (unsigned i = 0; i < ranges->length; i += 24) {
        const uint8_t *r = ranges->value + i;
        uint64_t child_base = ldq_le_p(r);
        uint64_t parent_base = ldq_le_p(r + 8);
        uint64_t span = ldq_le_p(r + 16);
        uint64_t delta, translated;

        if (child < child_base) {
            continue;
        }
        delta = child - child_base;
        if (delta >= span || size > span - delta ||
            delta > UINT64_MAX - parent_base) {
            continue;
        }
        translated = parent_base + delta;
        if (size > UINT64_MAX - translated ||
            (found && translated != result)) {
            return false;
        }
        result = translated;
        found = true;
    }
    *physical = result;
    return found;
}

static bool rvbar_accepts(void *opaque, hwaddr offset, unsigned size,
                          bool is_write, MemTxAttrs attrs)
{
    (void)opaque;
    (void)is_write;
    (void)attrs;
    return (size == 8 && offset == 0) ||
           (size == 4 && (offset == 0 || offset == 4));
}

static uint64_t rvbar_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleT8015CpuRVBAR *s = opaque;

    return size == 8 ? s->value : (uint32_t)(s->value >> (offset * 8));
}

static void rvbar_write(void *opaque, hwaddr offset, uint64_t value,
                        unsigned size)
{
    AppleT8015CpuRVBAR *s = opaque;
    uint64_t next;

    if (s->value & T8015_RVBAR_LOCK) {
        /* Conservative virtual lock semantics: do not weaken a lock.
         * Physical privileged unlock is not modelled by this controller. */
        return;
    }
    if (size == 8) {
        next = value;
    } else if (offset == 0) {
        next = (s->value & UINT64_C(0xffffffff00000000)) | (uint32_t)value;
    } else {
        next = (s->value & UINT64_C(0xffffffff)) |
               ((uint64_t)(uint32_t)value << 32);
    }
    s->value = next & (T8015_RVBAR_ADDR | T8015_RVBAR_LOCK);
    s->cpu->rvbar = s->value & T8015_RVBAR_ADDR;
}

static const MemoryRegionOps rvbar_ops = {
    .read = rvbar_read,
    .write = rvbar_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 8,
        .unaligned = false,
        .accepts = rvbar_accepts,
    },
    .impl = {
        .min_access_size = 4,
        .max_access_size = 8,
    },
};

static uint64_t start_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleT8015CpuStart *s = opaque;

    (void)size;
    return offset == 0 ? s->status_latch : s->start_latch;
}

static void start_write(void *opaque, hwaddr offset, uint64_t value,
                        unsigned size)
{
    AppleT8015CpuStart *s = opaque;
    uint32_t mask = (uint32_t)value & T8015_FLAT_MASK;

    (void)size;
    if (offset == 0) {
        /* Relative register +4: startup/status request latch. */
        s->status_latch |= mask;
        return;
    }

    /* Relative register +8: one request bit per flat CPU ID. Never
     * release all CPUs automatically or call reset again for a live CPU.
     * No power-off, sleep or wake implementation is claimed. */
    s->start_latch |= mask;
    mask &= ~(1u | s->issued_mask);
    for (unsigned i = 1; i < T8015_CPUS; i++) {
        int rc;
        uint32_t bit = 1u << i;
        AppleT8015CpuRVBAR *core = &s->core[i];
        uint64_t entry = core->value & T8015_RVBAR_ADDR;

        if (!(mask & bit)) {
            continue;
        }
        if (!entry) {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "T8015 CPU%u start with no RVBAR entry\n", i);
            continue;
        }

        /* Pinned QEMU's preexisting async power-control helper is the
         * hardware-reset analogue: CPU reset selects rvbar, EL1h, DAIF;
         * async helper wakes it and marks PSCI_ON internally. This does
         * not expose PSCI to the guest. I/O callbacks run under the BQL. */
        core->cpu->rvbar = entry;
        rc = arm_set_cpu_on_and_reset(core->cpu->mp_affinity);
        if (rc == QEMU_ARM_POWERCTL_RET_SUCCESS ||
            rc == QEMU_ARM_POWERCTL_ALREADY_ON ||
            rc == QEMU_ARM_POWERCTL_ON_PENDING) {
            /* The pinned helper queues work asynchronously. Suppress
             * duplicate start requests until a full machine reset. */
            s->issued_mask |= bit;
            fprintf(stderr, "D22_CPU_START: core=%u affinity=0x%" PRIx64
                    " rvbar=0x%" PRIx64 " result=%d\n", i,
                    core->cpu->mp_affinity, entry, rc);
        } else {
            qemu_log_mask(LOG_GUEST_ERROR,
                          "T8015 CPU%u cold-start rejected: %d\n", i, rc);
        }
    }
}

static const MemoryRegionOps start_ops = {
    .read = start_read,
    .write = start_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = {
        .min_access_size = 4,
        .max_access_size = 4,
        .unaligned = false,
    },
    .impl = {
        .min_access_size = 4,
        .max_access_size = 4,
    },
};

static void cpu_start_reset(void *opaque)
{
    AppleT8015CpuStart *s = opaque;

    s->status_latch = 0;
    s->start_latch = 0;
    s->issued_mask = 1; /* Boot CPU never started through this interface. */
    for (unsigned i = 0; i < T8015_CPUS; i++) {
        s->core[i].value = s->reset_vector;
        s->core[i].cpu->rvbar = s->reset_vector;
    }
}

bool apple_t8015_cpu_start_create(Object *owner, MemoryRegion *system_memory,
                                 XNUDTNode *root, ARMCPU **cpus,
                                 unsigned cpu_count, hwaddr kernel_entry,
                                 Error **errp)
{
    XNUDTNode *arm_io, *pmgr;
    XNUDTProp *ranges, *reg, *compatible;
    AppleT8015CpuStart *s;
    uint64_t pmgr_base, pmgr_size, start_base, vector;
    uint64_t impl_bases[T8015_CPUS];

    if (!root || !owner || !system_memory || !cpus ||
        cpu_count != T8015_CPUS) {
        error_setg(errp, "T8015 CPU start requires the six-core D22 machine");
        return false;
    }
    vector = kernel_entry & T8015_RVBAR_ADDR;
    if (vector == 0 || vector != (kernel_entry & ~UINT64_C(0xfff))) {
        error_setg(errp, "T8015 direct-kernel reset vector is not representable");
        return false;
    }

    arm_io = arm_get_xnu_devicetree_node_by_path(root, "/device-tree/arm-io");
    pmgr = arm_get_xnu_devicetree_node_by_path(root, "/device-tree/arm-io/pmgr");
    if (!arm_io || !pmgr) {
        error_setg(errp, "T8015 CPU start requires arm-io and PMGR DT nodes");
        return false;
    }
    ranges = arm_get_xnu_devicetree_prop(arm_io, "ranges");
    compatible = arm_get_xnu_devicetree_prop(pmgr, "compatible");
    reg = arm_get_xnu_devicetree_prop(pmgr, "reg");
    if (!compatible || compatible->length != sizeof("pmgr1,t8015") ||
        memcmp(compatible->value, "pmgr1,t8015", sizeof("pmgr1,t8015")) ||
        !reg || reg->length < 16 || reg->length % 16) {
        error_setg(errp, "T8015 CPU start requires exact T8015 PMGR topology");
        return false;
    }

    pmgr_size = ldq_le_p(reg->value + 8);
    if (pmgr_size < T8015_CPU_START_OFF + 12 ||
        !translate_arm_io(ranges, ldq_le_p(reg->value), pmgr_size,
                          &pmgr_base)) {
        error_setg(errp, "T8015 PMGR startup registers outside valid DT range");
        return false;
    }
    start_base = pmgr_base + T8015_CPU_START_OFF + 4;
    if (start_base & 3) {
        error_setg(errp, "Unaligned T8015 startup aperture");
        return false;
    }

    /* Validate every address and CPU before creating any memory overlay. */
    for (unsigned i = 0; i < T8015_CPUS; i++) {
        char path[64];
        XNUDTNode *node;
        XNUDTProp *impl, *id;

        g_snprintf(path, sizeof(path), "/device-tree/cpus/cpu%u", i);
        node = arm_get_xnu_devicetree_node_by_path(root, path);
        impl = node ? arm_get_xnu_devicetree_prop(node, "cpu-impl-reg") : NULL;
        id = node ? arm_get_xnu_devicetree_prop(node, "reg") : NULL;
        /* Match the board's configured Mistral/Monsoon affinity, not
         * the flat DT ID alone. Request masks remain flat IDs. */
        uint64_t expected_affinity = i < 4 ? i : (0x10000u | i);
        if (!cpus[i] || !impl || impl->length != 16 ||
            !id || id->length != 4 || ldl_le_p(id->value) != i ||
            cpus[i]->mp_affinity != expected_affinity ||
            ldq_le_p(impl->value + 8) < 8) {
            error_setg(errp, "Invalid T8015 cpu%u topology or CPU implementation registers", i);
            return false;
        }
        impl_bases[i] = ldq_le_p(impl->value);
        if (!impl_bases[i] || (impl_bases[i] & 7) ||
            impl_bases[i] > UINT64_MAX - 8 ||
            (impl_bases[i] < start_base + 8 && start_base < impl_bases[i] + 8)) {
            error_setg(errp, "Invalid or overlapping RVBAR aperture for cpu%u", i);
            return false;
        }
        for (unsigned j = 0; j < i; j++) {
            if (impl_bases[i] == impl_bases[j]) {
                error_setg(errp, "Duplicate T8015 RVBAR aperture");
                return false;
            }
        }
    }

    /* These overlays live for the machine's lifetime (owner = machine).
     * No other PMGR registers or auxiliary apertures are intercepted. */
    s = g_new0(AppleT8015CpuStart, 1);
    s->reset_vector = vector;
    for (unsigned i = 0; i < T8015_CPUS; i++) {
        AppleT8015CpuRVBAR *core = &s->core[i];

        core->cpu = cpus[i];
        core->base = impl_bases[i];
        memory_region_init_io(&core->iomem, owner, &rvbar_ops, core,
                              "t8015.cpu-rvbar", 8);
        memory_region_add_subregion_overlap(system_memory, core->base,
                                            &core->iomem, 0);
    }
    memory_region_init_io(&s->start_iomem, owner, &start_ops, s,
                          "t8015.cpu-start", 8);
    memory_region_add_subregion_overlap(system_memory, start_base,
                                        &s->start_iomem, 0);
    cpu_start_reset(s);
    qemu_register_reset(cpu_start_reset, s);
    fprintf(stderr, "D22 CPU cold-start model mapped at 0x%" PRIx64
            " reset-vector=0x%" PRIx64 "\n", start_base, vector);
    return true;
}
