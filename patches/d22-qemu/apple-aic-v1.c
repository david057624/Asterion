// SPDX-License-Identifier: GPL-3.0-or-later
/*
 * Apple AIC v1 behavioural model for the D22 iPhone X QEMU machine.
 *
 * T8015 identifies as "apple,t8015-aic" and uses the original AIC register
 * layout (INFO / WHOAMI / EVENT / TARGET_CPU). It is not AIC v2: AIC v2's
 * IRQ_CFG table and separate event aperture belong to later SoCs.
 *
 * This model implements the memory-mapped AIC v1 IRQ routing path. It does
 * not model Apple's A11 fast-IPI system registers or all FIQ sources.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu-common.h"
#include "qemu/module.h"
#include "qemu/bswap.h"
#include "exec/address-spaces.h"
#include "hw/core/cpu.h"
#include "hw/irq.h"
#include "hw/arm/apple-aic.h"

#define T8015_REFCLK_HZ 24000000ULL

typedef struct AppleAICFastIpiTimerContext {
    AppleAICState *aic;
    unsigned cpu;
} AppleAICFastIpiTimerContext;

static AppleAICState *t8015_aic;
static uint16_t t8015_ipi_countdown_ticks;

#define AIC_INFO                 0x0004
#define AIC_CONFIG               0x0010
#define AIC_WHOAMI               0x2000
#define AIC_EVENT                0x2004
#define AIC_IPI_SEND             0x2008
#define AIC_IPI_ACK              0x200c
#define AIC_IPI_MASK_SET         0x2024
#define AIC_IPI_MASK_CLR         0x2028
#define AIC_TARGET_CPU           0x3000
#define AIC_CPU_IPI_SET(cpu)     (0x5008 + ((cpu) << 7))
#define AIC_CPU_IPI_CLR(cpu)     (0x500c + ((cpu) << 7))
#define AIC_CPU_IPI_MASK_SET(cpu) (0x5024 + ((cpu) << 7))
#define AIC_CPU_IPI_MASK_CLR(cpu) (0x5028 + ((cpu) << 7))

#define AIC_MAX_IRQ              0x400
#define AIC_EVENT_TYPE_SHIFT     16
#define AIC_EVENT_TYPE_IRQ       1
#define AIC_EVENT_TYPE_IPI       4
#define AIC_EVENT_IPI_OTHER      1
#define AIC_EVENT_IPI_SELF       2
#define AIC_IPI_OTHER            (1u << 0)
#define AIC_IPI_SELF             (1u << 31)
#define AIC_IRQ_WORD(irq)        ((irq) >> 5)
#define AIC_IRQ_BIT(irq)         (1u << ((irq) & 31))
#define AIC_IRQ_MASK_BYTES       ((AIC_MAX_IRQ / 32) * sizeof(uint32_t))

/*
 * AIC v1 lays out TARGET_CPU[1024] followed by SW_SET, SW_CLR, MASK_SET,
 * MASK_CLR and HW_STATE bitmaps. The 0x8000-byte T8015 register aperture
 * contains this whole block.
 */
#define AIC_SW_SET               (AIC_TARGET_CPU + AIC_MAX_IRQ * 4)
#define AIC_SW_CLR               (AIC_SW_SET + AIC_IRQ_MASK_BYTES)
#define AIC_MASK_SET             (AIC_SW_CLR + AIC_IRQ_MASK_BYTES)
#define AIC_MASK_CLR             (AIC_MASK_SET + AIC_IRQ_MASK_BYTES)
#define AIC_HW_STATE             (AIC_MASK_CLR + AIC_IRQ_MASK_BYTES)
#define AIC_LAYOUT_END           (AIC_HW_STATE + AIC_IRQ_MASK_BYTES)

static unsigned apple_aic_current_cpu(AppleAICState *aic)
{
    unsigned cpu = current_cpu ? current_cpu->cpu_index : 0;

    return cpu < aic->cpus_cnt ? cpu : 0;
}

static bool apple_aic_irq_pending(AppleAICState *aic, unsigned irq)
{
    unsigned word = AIC_IRQ_WORD(irq);
    uint32_t bit = AIC_IRQ_BIT(irq);

    return !(aic->mask[word] & bit) &&
           (aic->irq_level[irq] || (aic->sw_pending[word] & bit));
}

static void apple_aic_update(AppleAICState *aic)
{
    unsigned cpu, irq;

    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        bool active = false;

        bool fast_ipi_wakes = aic->fast_ipi_event_pending[cpu] &&
            (!aic->fast_ipi_nowake[cpu] || !aic->cpus[cpu] ||
             !CPU(aic->cpus[cpu])->halted);

        if ((aic->ipi_pending[cpu] & ~aic->ipi_mask[cpu]) != 0 ||
            fast_ipi_wakes) {
            active = true;
        }

        for (irq = 0; !active && irq < aic->irq_cnt; irq++) {
            if ((aic->target_cpu[irq] & (1u << cpu)) &&
                apple_aic_irq_pending(aic, irq)) {
                active = true;
            }
        }

        qemu_set_irq(aic->irqs[cpu], active);
    }
}

static uint32_t apple_aic_next_event(AppleAICState *aic, unsigned cpu)
{
    unsigned irq;

    /* Fast IPIs are reported through the AIC event register, while the
     * pending-status system register remains set until the guest ACKs it.
     */
    if (aic->fast_ipi_event_pending[cpu]) {
        aic->fast_ipi_event_pending[cpu] = 0;
        apple_aic_update(aic);
        return (AIC_EVENT_TYPE_IPI << AIC_EVENT_TYPE_SHIFT) |
               AIC_EVENT_IPI_OTHER;
    }

    /* IPI event reads are per-CPU and take priority over normal IRQs. */
    if (aic->ipi_pending[cpu] & ~aic->ipi_mask[cpu] & AIC_IPI_OTHER) {
        aic->ipi_pending[cpu] &= ~AIC_IPI_OTHER;
        apple_aic_update(aic);
        return (AIC_EVENT_TYPE_IPI << AIC_EVENT_TYPE_SHIFT) |
               AIC_EVENT_IPI_OTHER;
    }
    if (aic->ipi_pending[cpu] & ~aic->ipi_mask[cpu] & AIC_IPI_SELF) {
        aic->ipi_pending[cpu] &= ~AIC_IPI_SELF;
        apple_aic_update(aic);
        return (AIC_EVENT_TYPE_IPI << AIC_EVENT_TYPE_SHIFT) |
               AIC_EVENT_IPI_SELF;
    }

    /* Lower-numbered IRQs have higher priority. Reading EVENT auto-masks. */
    for (irq = 0; irq < aic->irq_cnt; irq++) {
        uint32_t bit = AIC_IRQ_BIT(irq);
        unsigned word = AIC_IRQ_WORD(irq);

        if ((aic->target_cpu[irq] & (1u << cpu)) &&
            apple_aic_irq_pending(aic, irq)) {
            aic->mask[word] |= bit;
            aic->sw_pending[word] &= ~bit;
            apple_aic_update(aic);
            return (AIC_EVENT_TYPE_IRQ << AIC_EVENT_TYPE_SHIFT) | irq;
        }
    }

    return 0;
}

static uint32_t apple_aic_hw_state(AppleAICState *aic, unsigned word)
{
    uint32_t value = 0;
    unsigned irq;

    for (irq = word * 32;
         irq < MIN((word + 1) * 32, aic->irq_cnt);
         irq++) {
        if (aic->irq_level[irq]) {
            value |= AIC_IRQ_BIT(irq);
        }
    }
    return value;
}

static uint64_t apple_aic_read(void *opaque, hwaddr offset, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    unsigned cpu = apple_aic_current_cpu(aic);
    unsigned index, word;

    if (size != 4 || (offset & 3) || offset >= aic->mapping_size) {
        return 0;
    }

    switch (offset) {
    case AIC_INFO:
        return aic->irq_cnt;
    case AIC_CONFIG:
        return aic->config;
    case AIC_WHOAMI:
        return cpu;
    case AIC_EVENT:
        return apple_aic_next_event(aic, cpu);
    default:
        break;
    }

    if (offset >= AIC_TARGET_CPU && offset < AIC_SW_SET) {
        index = (offset - AIC_TARGET_CPU) / 4;
        return aic->target_cpu[index];
    }
    if (offset >= AIC_SW_SET && offset < AIC_SW_CLR) {
        word = (offset - AIC_SW_SET) / 4;
        return aic->sw_pending[word];
    }
    if (offset >= AIC_SW_CLR && offset < AIC_MASK_SET) {
        return 0; /* write-one-to-clear register */
    }
    if (offset >= AIC_MASK_SET && offset < AIC_MASK_CLR) {
        word = (offset - AIC_MASK_SET) / 4;
        return aic->mask[word];
    }
    if (offset >= AIC_MASK_CLR && offset < AIC_HW_STATE) {
        return 0; /* write-one-to-clear register */
    }
    if (offset >= AIC_HW_STATE && offset < AIC_LAYOUT_END) {
        word = (offset - AIC_HW_STATE) / 4;
        return apple_aic_hw_state(aic, word);
    }

    if (offset >= 0x5000 && offset < 0x5000 + aic->cpus_cnt * 0x80) {
        unsigned local = (offset - 0x5000) & 0x7f;
        unsigned target = (offset - 0x5000) >> 7;

        if (target < aic->cpus_cnt) {
            switch (local) {
            case 0x08:
                return aic->ipi_pending[target];
            case 0x0c:
                return 0;
            case 0x24:
                return aic->ipi_mask[target];
            case 0x28:
                return ~aic->ipi_mask[target];
            default:
                break;
            }
        }
    }

    return 0;
}

static void apple_aic_reset_state(AppleAICState *aic)
{
    unsigned irq, cpu;

    memset(aic->sw_pending, 0, aic->mask_words * sizeof(uint32_t));
    memset(aic->mask, 0xff, aic->mask_words * sizeof(uint32_t));
    memset(aic->irq_level, 0, aic->irq_cnt * sizeof(uint8_t));
    memset(aic->ipi_pending, 0, aic->cpus_cnt * sizeof(uint32_t));
    memset(aic->ipi_mask, 0xff, aic->cpus_cnt * sizeof(uint32_t));
    memset(aic->fast_ipi_pending, 0, aic->cpus_cnt * sizeof(uint32_t));
    memset(aic->fast_ipi_event_pending, 0, aic->cpus_cnt * sizeof(uint8_t));
    memset(aic->fast_ipi_nowake, 0, aic->cpus_cnt * sizeof(bool));
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        timer_del(aic->fast_ipi_timers[cpu]);
    }
    aic->config = 0;
    t8015_ipi_countdown_ticks = 0;

    for (irq = 0; irq < aic->max_irq; irq++) {
        aic->target_cpu[irq] = 1;
    }
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        aic->ipi_mask[cpu] = AIC_IPI_SELF | AIC_IPI_OTHER;
    }
    apple_aic_update(aic);
}

static void apple_aic_write(void *opaque, hwaddr offset,
                            uint64_t value64, unsigned size)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    unsigned cpu = apple_aic_current_cpu(aic);
    uint32_t value = value64;
    unsigned index, word, target;

    if (size != 4 || (offset & 3) || offset >= aic->mapping_size) {
        return;
    }

    switch (offset) {
    case AIC_CONFIG:
        aic->config = value;
        return;
    case AIC_IPI_SEND:
        for (target = 0; target < aic->cpus_cnt && target < 32; target++) {
            if (value & (1u << target)) {
                aic->ipi_pending[target] |= AIC_IPI_OTHER;
            }
        }
        apple_aic_update(aic);
        return;
    case AIC_IPI_ACK:
        aic->ipi_pending[cpu] &= ~value;
        apple_aic_update(aic);
        return;
    case AIC_IPI_MASK_SET:
        aic->ipi_mask[cpu] |= value;
        apple_aic_update(aic);
        return;
    case AIC_IPI_MASK_CLR:
        aic->ipi_mask[cpu] &= ~value;
        apple_aic_update(aic);
        return;
    default:
        break;
    }

    if (offset >= AIC_TARGET_CPU && offset < AIC_SW_SET) {
        uint32_t valid_cpu_mask = aic->cpus_cnt == 32
            ? UINT32_MAX : ((1u << aic->cpus_cnt) - 1u);
        index = (offset - AIC_TARGET_CPU) / 4;
        aic->target_cpu[index] = value & valid_cpu_mask;
        if (aic->target_cpu[index] == 0) {
            aic->target_cpu[index] = 1;
        }
    } else if (offset >= AIC_SW_SET && offset < AIC_SW_CLR) {
        word = (offset - AIC_SW_SET) / 4;
        aic->sw_pending[word] |= value;
    } else if (offset >= AIC_SW_CLR && offset < AIC_MASK_SET) {
        word = (offset - AIC_SW_CLR) / 4;
        aic->sw_pending[word] &= ~value;
    } else if (offset >= AIC_MASK_SET && offset < AIC_MASK_CLR) {
        word = (offset - AIC_MASK_SET) / 4;
        aic->mask[word] |= value;
    } else if (offset >= AIC_MASK_CLR && offset < AIC_HW_STATE) {
        word = (offset - AIC_MASK_CLR) / 4;
        aic->mask[word] &= ~value;
    } else if (offset >= 0x5000 && offset < 0x5000 + aic->cpus_cnt * 0x80) {
        unsigned local = (offset - 0x5000) & 0x7f;
        target = (offset - 0x5000) >> 7;

        if (target < aic->cpus_cnt) {
            switch (local) {
            case 0x08:
                aic->ipi_pending[target] |= value;
                break;
            case 0x0c:
                aic->ipi_pending[target] &= ~value;
                break;
            case 0x24:
                aic->ipi_mask[target] |= value;
                break;
            case 0x28:
                aic->ipi_mask[target] &= ~value;
                break;
            default:
                break;
            }
        }
    }

    apple_aic_update(aic);
}

static const MemoryRegionOps apple_aic_ops = {
    .read = apple_aic_read,
    .write = apple_aic_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .valid.unaligned = false,
};

static void apple_aic_set_irq(void *opaque, int irq, int level)
{
    AppleAICState *aic = APPLE_AIC(opaque);

    if (irq < 0 || (unsigned)irq >= aic->irq_cnt) {
        return;
    }
    aic->irq_level[irq] = !!level;
    apple_aic_update(aic);
}

static void apple_aic_fast_ipi_timeout(void *opaque);

static void init_apple_aic(Object *opaque)
{
    AppleAICState *aic = APPLE_AIC(opaque);
    SysBusDevice *s = SYS_BUS_DEVICE(opaque);
    unsigned cpu;

    aic->chip.iomem = g_new0(MemoryRegion, 1);
    memory_region_init_io(aic->chip.iomem, OBJECT(aic), &apple_aic_ops,
                          aic, "apple-aic-v1", aic->mapping_size);

    aic->irqs = g_new0(qemu_irq, aic->cpus_cnt);
    qdev_init_gpio_in(DEVICE(opaque), apple_aic_set_irq, aic->irq_cnt);
    qdev_init_gpio_out(DEVICE(opaque), aic->irqs, aic->cpus_cnt);
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        sysbus_init_irq(s, &aic->irqs[cpu]);
    }

    aic->target_cpu = g_new0(uint32_t, aic->max_irq);
    aic->sw_pending = g_new0(uint32_t, aic->mask_words);
    aic->mask = g_new0(uint32_t, aic->mask_words);
    aic->irq_level = g_new0(uint8_t, aic->irq_cnt);
    aic->ipi_pending = g_new0(uint32_t, aic->cpus_cnt);
    aic->ipi_mask = g_new0(uint32_t, aic->cpus_cnt);
    aic->fast_ipi_pending = g_new0(uint32_t, aic->cpus_cnt);
    aic->fast_ipi_event_pending = g_new0(uint8_t, aic->cpus_cnt);
    aic->cpu_mpidr = g_new0(uint64_t, aic->cpus_cnt);
    aic->cpus = g_new0(ARMCPU *, aic->cpus_cnt);
    aic->fast_ipi_timers = g_new0(QEMUTimer *, aic->cpus_cnt);
    aic->fast_ipi_timer_contexts = g_new0(void *, aic->cpus_cnt);
    aic->fast_ipi_nowake = g_new0(bool, aic->cpus_cnt);
    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        AppleAICFastIpiTimerContext *context =
            g_new0(AppleAICFastIpiTimerContext, 1);
        context->aic = aic;
        context->cpu = cpu;
        aic->fast_ipi_timer_contexts[cpu] = context;
        aic->fast_ipi_timers[cpu] = timer_new_ns(
            QEMU_CLOCK_VIRTUAL, apple_aic_fast_ipi_timeout, context);
    }
    if (aic->cpus_cnt == 6) {
        aic->cpu_mpidr[0] = 0x00000000;
        aic->cpu_mpidr[1] = 0x00000001;
        aic->cpu_mpidr[2] = 0x00000002;
        aic->cpu_mpidr[3] = 0x00000003;
        aic->cpu_mpidr[4] = 0x00010004;
        aic->cpu_mpidr[5] = 0x00010005;
    }

    apple_aic_reset_state(aic);
}

uint64_t apple_aic_fast_ipi_countdown_read(void)
{
    return t8015_ipi_countdown_ticks;
}

void apple_aic_fast_ipi_countdown_write(uint64_t ticks)
{
    t8015_ipi_countdown_ticks = ticks & 0xffff;
}

static void apple_aic_fast_ipi_timeout(void *opaque)
{
    AppleAICFastIpiTimerContext *context = opaque;
    AppleAICState *aic = context->aic;
    unsigned cpu = context->cpu;

    if (cpu < aic->cpus_cnt) {
        aic->fast_ipi_pending[cpu] = 1;
        aic->fast_ipi_event_pending[cpu] = 1;
        aic->fast_ipi_nowake[cpu] = false;
        apple_aic_update(aic);
    }
}

void apple_aic_set_cpu(AppleAICState *aic, unsigned index, ARMCPU *cpu)
{
    if (aic == NULL || index >= aic->cpus_cnt) {
        return;
    }
    aic->cpus[index] = cpu;
    apple_aic_update(aic);
}

uint64_t apple_aic_fast_ipi_status(unsigned cpu)
{
    if (t8015_aic == NULL || cpu >= t8015_aic->cpus_cnt) {
        return 0;
    }
    return t8015_aic->fast_ipi_pending[cpu] & 1;
}

void apple_aic_fast_ipi_clear(unsigned cpu)
{
    if (t8015_aic == NULL || cpu >= t8015_aic->cpus_cnt) {
        return;
    }
    timer_del(t8015_aic->fast_ipi_timers[cpu]);
    t8015_aic->fast_ipi_pending[cpu] = 0;
    t8015_aic->fast_ipi_event_pending[cpu] = 0;
    t8015_aic->fast_ipi_nowake[cpu] = false;
    apple_aic_update(t8015_aic);
}

/*
 * T8015 implements only SYS_APL_IPI_RR_GLOBAL_EL1. The request's CPU
 * field is Aff0[7:0] and cluster field is Aff1[23:16], not Aff2.
 * T8015 has flat logical CPU IDs 0..5 (Aff1 is zero on all six cores),
 * even though the Monsoon cores expose MPIDR Aff2=1. Keep that hardware
 * topology separate from fast IPI routing. Request type is bits 29:28.
 * Deferred delivery uses the global reference-clock countdown register.
 */
void apple_aic_fast_ipi_request(uint64_t request)
{
    /* T8015 RR_GLOBAL target fields: Aff0[7:0], Aff1[23:16], type[29:28]. */
    unsigned target_cpu = request & 0xff;
    unsigned target_cluster = (request >> 16) & 0xff;
    unsigned request_type = (request >> 28) & 0x3;
    unsigned cpu;

    if (t8015_aic == NULL) {
        return;
    }

    for (cpu = 0; cpu < t8015_aic->cpus_cnt; cpu++) {
        uint64_t mpidr = t8015_aic->cpu_mpidr[cpu];
        unsigned aff0 = mpidr & 0xff;
        unsigned aff1 = (mpidr >> 8) & 0xff;
        uint64_t delay_ns;

        if (aff0 != target_cpu || aff1 != target_cluster) {
            continue;
        }

        timer_del(t8015_aic->fast_ipi_timers[cpu]);
        t8015_aic->fast_ipi_pending[cpu] = 0;
        t8015_aic->fast_ipi_event_pending[cpu] = 0;
        t8015_aic->fast_ipi_nowake[cpu] = false;

        switch (request_type) {
        case 0: /* Immediate: deliver now and allow the target to wake. */
            t8015_aic->fast_ipi_pending[cpu] = 1;
            t8015_aic->fast_ipi_event_pending[cpu] = 1;
            break;
        case 1: /* Retract: cancel any pending or scheduled request. */
            break;
        case 2: /* Deferred: countdown is expressed in 24 MHz REFCLK ticks. */
            if (t8015_ipi_countdown_ticks == 0) {
                t8015_aic->fast_ipi_pending[cpu] = 1;
                t8015_aic->fast_ipi_event_pending[cpu] = 1;
            } else {
                delay_ns = ((uint64_t)t8015_ipi_countdown_ticks *
                            1000000000ULL + T8015_REFCLK_HZ - 1) /
                           T8015_REFCLK_HZ;
                timer_mod(t8015_aic->fast_ipi_timers[cpu],
                          qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + delay_ns);
            }
            break;
        case 3: /* Nowake: do not assert FIQ while the target is halted. */
            t8015_aic->fast_ipi_pending[cpu] = 1;
            t8015_aic->fast_ipi_event_pending[cpu] = 1;
            t8015_aic->fast_ipi_nowake[cpu] = true;
            break;
        default:
            break;
        }

        apple_aic_update(t8015_aic);
        return;
    }
}

AppleAICState *create_apple_aic(hwaddr soc_base, unsigned cpus_cnt,
                                XNUDTNode *node)
{
    DeviceState *dev;
    AppleAICState *aic;
    XNUDTProp *prop;
    unsigned irq_cnt = 896;

    assert(node != NULL);
    assert(cpus_cnt > 0 && cpus_cnt <= 32);

    dev = qdev_new(TYPE_APPLE_AIC);
    aic = APPLE_AIC(dev);

    /* The XNU tree may carry this private property; it is not required by
     * the public T8015 binding. Keep the tree's value in sync if present.
     */
    prop = arm_get_xnu_devicetree_prop(node, "#main-cpus");
    if (prop != NULL && prop->length >= sizeof(uint32_t)) {
        stl_le_p(prop->value, cpus_cnt);
    }

    prop = arm_get_xnu_devicetree_prop(node, "reg");
    assert(prop != NULL && prop->length >= 16);
    aic->mapping_base = soc_base + ldq_le_p(prop->value);
    aic->mapping_size = ldq_le_p(prop->value + 8);

    /* ipid-mask is an XNU-specific hint in some device trees. Linux's
     * T8015 binding instead reports the implemented IRQ count in INFO.
     */
    prop = arm_get_xnu_devicetree_prop(node, "ipid-mask");
    if (prop != NULL && prop->length >= 4 && !(prop->length % 4)) {
        irq_cnt = (prop->length / 4) * 32;
    }
    irq_cnt = MIN(irq_cnt, AIC_MAX_IRQ);

    aic->cpus_cnt = cpus_cnt;
    aic->irq_cnt = irq_cnt;
    aic->max_irq = AIC_MAX_IRQ;
    aic->mask_words = AIC_MAX_IRQ / 32;

    assert(aic->mapping_size >= AIC_LAYOUT_END);
    assert(aic->mapping_size <= 0x10000);

    init_apple_aic(OBJECT(dev));
    t8015_ipi_countdown_ticks = 0;
    t8015_aic = aic;
    return aic;
}

static void apple_aic_finalize(Object *obj)
{
    AppleAICState *aic = APPLE_AIC(obj);
    unsigned cpu;

    for (cpu = 0; cpu < aic->cpus_cnt; cpu++) {
        timer_free(aic->fast_ipi_timers[cpu]);
        g_free(aic->fast_ipi_timer_contexts[cpu]);
    }
    if (t8015_aic == aic) {
        t8015_aic = NULL;
    }
    g_free(aic->fast_ipi_timers);
    g_free(aic->fast_ipi_timer_contexts);
    g_free(aic->fast_ipi_nowake);
    g_free(aic->fast_ipi_event_pending);
    g_free(aic->fast_ipi_pending);
    g_free(aic->cpu_mpidr);
    g_free(aic->cpus);
    g_free(aic->target_cpu);
    g_free(aic->sw_pending);
    g_free(aic->mask);
    g_free(aic->irq_level);
    g_free(aic->ipi_pending);
    g_free(aic->ipi_mask);
    g_free(aic->irqs);
    if (aic->chip.iomem) {
        memory_region_del_subregion(get_system_memory(), aic->chip.iomem);
        memory_region_unref(aic->chip.iomem);
        aic->chip.iomem = NULL;
    }
}

static void apple_aic_realize(DeviceState *dev, Error **errp)
{
    (void)dev;
    (void)errp;
}

static void reset_apple_aic(DeviceState *dev)
{
    apple_aic_reset_state(APPLE_AIC(dev));
}

static void apple_aic_class_init(ObjectClass *c, void *data)
{
    DeviceClass *dc = DEVICE_CLASS(c);
    (void)data;
    dc->desc = "Apple T8015 AIC v1 (MMIO interrupt routing model)";
    dc->user_creatable = true;
    dc->realize = apple_aic_realize;
    dc->reset = reset_apple_aic;
}

static const TypeInfo apple_aic_info = {
    .name = TYPE_APPLE_AIC,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(AppleAICState),
    .instance_finalize = apple_aic_finalize,
    .class_init = apple_aic_class_init,
};

static void apple_aic_register_types(void)
{
    type_register_static(&apple_aic_info);
}

type_init(apple_aic_register_types);
