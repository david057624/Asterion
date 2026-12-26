#!/usr/bin/env bash
set -Eeuo pipefail

# Build the upstream D22/D221 QEMU research machine in an isolated CI workspace.
# This does not install or replace the system QEMU binary.
readonly REPO_URL="https://github.com/KpwnZ/d22-qemu.git"
readonly PINNED_COMMIT="4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1"
readonly SOURCE_DIR="${RUNNER_TEMP:-/tmp}/asterion-d22-qemu-src"
readonly BUILD_DIR="${RUNNER_TEMP:-/tmp}/asterion-d22-qemu-build"
readonly LOG_DIR="${GITHUB_WORKSPACE:-$PWD}/d22-qemu-logs"

# Optional host-only optimization comparison. Standard builds remain -O0.
readonly QEMU_OPTIMIZATION="${ASTERION_QEMU_OPTIMIZATION:-0}"
case "$QEMU_OPTIMIZATION" in
    0|2) ;;
    *) echo "ASTERION_QEMU_OPTIMIZATION must be 0 or 2" >&2; exit 2 ;;
esac

mkdir -p "$LOG_DIR"
bash -n "$GITHUB_WORKSPACE/qemu/run-d22.sh"
bash "$GITHUB_WORKSPACE/qemu/run-d22.sh" --help > "$LOG_DIR/d22-runner-help.txt"
{
    echo "D22 QEMU upstream: $REPO_URL"
    echo "Pinned commit: $PINNED_COMMIT"
    echo "Build host: $(uname -a)"
    echo "Compiler: $(cc --version | head -n 1)"
    echo "Meson: $(meson --version)"
} | tee "$LOG_DIR/build-environment.txt"

git init "$SOURCE_DIR"
git -C "$SOURCE_DIR" remote add origin "$REPO_URL"
git -C "$SOURCE_DIR" fetch --depth 1 origin "$PINNED_COMMIT"
git -C "$SOURCE_DIR" checkout --detach FETCH_HEAD
actual="$(git -C "$SOURCE_DIR" rev-parse HEAD)"
test "$actual" = "$PINNED_COMMIT"
git -C "$SOURCE_DIR" submodule status > "$LOG_DIR/submodules-before.txt"

# Apply Asterion's GPL-3.0-or-later T8015 AIC v1 model to the disposable
# upstream source checkout. T8015 uses the original AIC register layout:
# one register aperture with WHOAMI/EVENT in the core window, not AIC v2's
# IRQ_CFG table plus separate per-die event aperture.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-aic-v1.c" \
    "$SOURCE_DIR/hw/arm/apple-aic.c"
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-aic-v1.h" \
    "$SOURCE_DIR/include/hw/arm/apple-aic.h"
echo "Applied Asterion Apple T8015 AIC v1 register/IRQ model." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Install a dedicated Apple S5L UART rather than routing the T8015
# apple,s5l-uart device-tree node through QEMU's Samsung Exynos UART model.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-s5l-uart.c" \
    "$SOURCE_DIR/hw/char/apple-s5l-uart.c"
install -D -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-s5l-uart.h" \
    "$SOURCE_DIR/include/hw/char/apple-s5l-uart.h"

python3 - "$SOURCE_DIR/hw/char/meson.build" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

meson_path = Path(sys.argv[1])
meson = meson_path.read_text()
source_line = "softmmu_ss.add(when: 'CONFIG_EXYNOS4', if_true: files('exynos4210_uart.c'))"
apple_line = "softmmu_ss.add(files('apple-s5l-uart.c'))"
if apple_line not in meson:
    if source_line not in meson:
        raise SystemExit("Could not locate the Exynos UART source registration")
    meson = meson.replace(source_line, source_line + "\n" + apple_line, 1)
meson_path.write_text(meson)

machine_path = Path(sys.argv[2])
machine = machine_path.read_text()
if '#include "hw/char/apple-s5l-uart.h"' not in machine:
    machine = machine.replace(
        '#include "hw/arm/exynos4210.h"',
        '#include "hw/char/apple-s5l-uart.h"',
        1,
    )
old_call = "exynos4210_uart_create(base, 256, 0, chr, qdev_get_gpio_in(DEVICE(m->peripherals.aic), int_v))"
new_call = "apple_s5l_uart_create(base, chr, qdev_get_gpio_in(DEVICE(m->peripherals.aic), int_v))"
if old_call in machine:
    machine = machine.replace(old_call, new_call, 1)
elif new_call not in machine:
    raise SystemExit("Could not locate D22 UART instantiation for Apple S5L replacement")
machine_path.write_text(machine)
PY
echo "Installed and wired the Apple S5L UART model." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Install the T8015 PMGR register model and map its optional secondary node.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-pmgr.c" \
    "$SOURCE_DIR/hw/misc/apple-pmgr.c"
install -D -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-pmgr.h" \
    "$SOURCE_DIR/include/hw/misc/apple-pmgr.h"

python3 - "$SOURCE_DIR/hw/misc/meson.build" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

meson_path = Path(sys.argv[1])
meson = meson_path.read_text()
apple_line = "softmmu_ss.add(files('apple-pmgr.c'))"
if apple_line not in meson:
    marker = "# ARM devices"
    if marker not in meson:
        raise SystemExit("Could not locate the ARM device section in hw/misc/meson.build")
    meson = meson.replace(marker, apple_line + "\n\n" + marker, 1)
meson_path.write_text(meson)

machine_path = Path(sys.argv[2])
machine = machine_path.read_text()
include_line = '#include "hw/misc/apple-pmgr.h"'
if include_line not in machine:
    marker = '#include "hw/char/apple-s5l-uart.h"'
    if marker not in machine:
        raise SystemExit("Could not locate the Apple S5L UART include in the D22 machine")
    machine = machine.replace(marker, marker + "\n" + include_line, 1)

marker = "    xnu_init_memory(&s->bootinfo, s, devicetree, (const uint8_t *)nvram_proxy_data, &entry, as, sysmem, &s->pc_pa, &s->bootargs_pa);"
calls = marker + """
    XNUDTNode *pmgr_parent =
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io");
    apple_pmgr_create(pmgr_parent,
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/pmgr"));
    /* The pinned path lookup exits(1) when a node is missing, so only
     * use it for required nodes. Inspect direct children for an optional
     * pmgr_mini, preserving the exact arm-io parent address translation. */
    XNUDTNode *pmgr_mini = NULL;
    for (GList *pmgr_child_link = pmgr_parent->children; pmgr_child_link;
         pmgr_child_link = pmgr_child_link->next) {
        XNUDTNode *pmgr_child = pmgr_child_link->data;
        XNUDTProp *pmgr_child_name = arm_get_xnu_devicetree_prop(pmgr_child, "name");
        if (pmgr_child_name && pmgr_child_name->length == sizeof("pmgr_mini") &&
            !memcmp(pmgr_child_name->value, "pmgr_mini", sizeof("pmgr_mini"))) {
            pmgr_mini = pmgr_child;
            break;
        }
    }
    if (pmgr_mini != NULL) {
        apple_pmgr_create(pmgr_parent, pmgr_mini);
        fprintf(stderr, "D22: optional pmgr_mini node mapped\\n");
    } else {
        fprintf(stderr, "D22: optional pmgr_mini node not present\\n");
    }"""
if "apple_pmgr_create(pmgr_parent" not in machine:
    if marker not in machine:
        raise SystemExit("Could not locate D22 XNU memory initialization point")
    machine = machine.replace(marker, calls, 1)
machine_path.write_text(machine)
PY
echo "Installed the Apple T8015 PMGR model; optional secondary node is guarded." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Map only the architected CoreSight LAR/LSR pairs used by real XNU's
# CPU debug initialization. This does not implement a debugger or trace port.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-coresight.c" \
    "$SOURCE_DIR/hw/misc/apple-t8015-coresight.c"
install -D -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-coresight.h" \
    "$SOURCE_DIR/include/hw/misc/apple-t8015-coresight.h"

python3 - "$SOURCE_DIR/hw/misc/meson.build" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PYCORESIGHT'
from pathlib import Path
import sys

meson_path, machine_path = map(Path, sys.argv[1:3])
meson = meson_path.read_text()
apple_line = "softmmu_ss.add(files('apple-t8015-coresight.c'))"
if apple_line not in meson:
    marker = "softmmu_ss.add(files('apple-pmgr.c'))"
    if meson.count(marker) != 1:
        raise SystemExit("Could not uniquely locate PMGR registration for CoreSight")
    meson = meson.replace(marker, marker + "\n" + apple_line, 1)
meson_path.write_text(meson)

machine = machine_path.read_text()
include_line = '#include "hw/misc/apple-t8015-coresight.h"'
if include_line not in machine:
    marker = '#include "hw/misc/apple-pmgr.h"'
    if machine.count(marker) != 1:
        raise SystemExit("Could not uniquely locate PMGR include for CoreSight")
    machine = machine.replace(marker, marker + "\n" + include_line, 1)

marker = "    xnu_init_memory(&s->bootinfo, s, devicetree, (const uint8_t *)nvram_proxy_data, &entry, as, sysmem, &s->pc_pa, &s->bootargs_pa);"
call = """    apple_t8015_coresight_create(
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/cpus"));"""
if "apple_t8015_coresight_create(" not in machine:
    if machine.count(marker) != 1:
        raise SystemExit("Could not uniquely locate D22 memory init for CoreSight")
    machine = machine.replace(marker, marker + "\n" + call, 1)
machine_path.write_text(machine)
PYCORESIGHT
echo "Installed DT CPU CoreSight software-lock pairs (no debug/trace port)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# The genuine XNU kernel issues a flat per-CPU cold-start mask through
# PMGR. Instantiate only this DT-derived RVBAR/start register overlay.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-cpu-start.c" \
    "$SOURCE_DIR/hw/arm/apple-t8015-cpu-start.c"
install -D -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-cpu-start.h" \
    "$SOURCE_DIR/include/hw/arm/apple-t8015-cpu-start.h"

python3 - "$SOURCE_DIR/hw/arm/meson.build" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PYCPUSTART'
from pathlib import Path
import sys

meson_path, machine_path = map(Path, sys.argv[1:3])
meson = meson_path.read_text()
apple_line = "arm_ss.add(files('apple-t8015-cpu-start.c'))"
if apple_line not in meson:
    marker = "arm_ss.add(files('t8015-idevice.c'), fdt)"
    if meson.count(marker) != 1:
        raise SystemExit("Could not uniquely locate D22 target CPU-start registration")
    meson = meson.replace(marker, marker + "\n" + apple_line, 1)
meson_path.write_text(meson)

machine = machine_path.read_text()
include_line = '#include "hw/arm/apple-t8015-cpu-start.h"'
if include_line not in machine:
    marker = '#include "hw/misc/apple-pmgr.h"'
    if machine.count(marker) != 1:
        raise SystemExit("Could not uniquely locate D22 PMGR include")
    machine = machine.replace(marker, marker + "\n" + include_line, 1)

# All PMGR backing regions have been mapped here. CPU overlay wins only
# for its explicitly modelled 8-byte registers, and CPU0 stays on the
# board's existing direct-entry reset callback.
marker = '    d22_create_aic(s, arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/aic"));'
call = """    if (!apple_t8015_cpu_start_create(OBJECT(machine), sysmem, devicetree,
                                      s->cpus, 6, s->pc_pa, &error_fatal)) {
        exit(1);
    }"""
if "apple_t8015_cpu_start_create(" not in machine:
    if machine.count(marker) != 1:
        raise SystemExit("Could not uniquely locate D22 CPU-start init point")
    machine = machine.replace(marker, call + "\n" + marker, 1)
machine_path.write_text(machine)
PYCPUSTART
echo "Installed DT-driven T8015 cold-start/RVBAR overlays." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Install the T8015 three-channel watchdog with its WD0 bark interrupt.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-wdt.c" \
    "$SOURCE_DIR/hw/misc/apple-t8015-wdt.c"
install -D -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-t8015-wdt.h" \
    "$SOURCE_DIR/include/hw/misc/apple-t8015-wdt.h"

python3 - "$SOURCE_DIR/hw/misc/meson.build" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

meson_path = Path(sys.argv[1])
meson = meson_path.read_text()
apple_line = "softmmu_ss.add(files('apple-t8015-wdt.c'))"
if apple_line not in meson:
    marker = "softmmu_ss.add(files('apple-pmgr.c'))"
    if marker not in meson:
        raise SystemExit("Could not locate Apple PMGR registration in hw/misc/meson.build")
    meson = meson.replace(marker, marker + "\n" + apple_line, 1)
meson_path.write_text(meson)

machine_path = Path(sys.argv[2])
machine = machine_path.read_text()
include_line = '#include "hw/misc/apple-t8015-wdt.h"'
if include_line not in machine:
    marker = '#include "hw/misc/apple-pmgr.h"'
    if marker not in machine:
        raise SystemExit("Could not locate Apple PMGR include in D22 machine")
    machine = machine.replace(marker, marker + "\n" + include_line, 1)

call = """    apple_t8015_wdt_create(s->soc_base_pa,
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/wdt"),
        qdev_get_gpio_in(DEVICE(s->peripherals.aic), 172));"""
if "apple_t8015_wdt_create(" not in machine:
    # WD0 routes its IRQ through the AIC, which must already exist.
    marker = '    d22_create_aic(s, arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/aic"));'
    if machine.count(marker) != 1:
        raise SystemExit("Could not uniquely locate D22 AIC initialization for watchdog mapping")
    machine = machine.replace(marker, marker + "\n" + call, 1)
machine_path.write_text(machine)
PY
echo "Installed and wired Apple T8015 watchdog WD0/WD1/WD2 with AIC IRQ 172." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Give the D22 machine Apple MIDR identities and a six-core MPIDR topology.
# Execution still uses QEMU's Cortex-A57 TCG translator; these CPU profiles do
# not claim cycle-accurate Mistral/Monsoon microarchitecture emulation.
python3 - "$SOURCE_DIR/target/arm/cpu64.c" "$SOURCE_DIR/include/hw/arm/d22-idevice.h" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

cpu64_path, machine_header_path, machine_path = map(Path, sys.argv[1:4])

cpu64 = cpu64_path.read_text()
if '#include "hw/arm/apple-aic.h"' not in cpu64:
    cpu64 = cpu64.replace(
        '#include "hw/qdev-properties.h"',
        '#include "hw/qdev-properties.h"\n#include "hw/arm/apple-aic.h"',
        1,
    )
marker = "static const ARMCPUInfo aarch64_cpus[] = {"
profiles = """static uint64_t aarch64_apple_ipi_status_read(CPUARMState *env,
                                                   const ARMCPRegInfo *ri)
{
    (void)ri;
    return apple_aic_fast_ipi_status(CPU(env_archcpu(env))->cpu_index);
}

static void aarch64_apple_ipi_status_write(CPUARMState *env,
                                            const ARMCPRegInfo *ri,
                                            uint64_t value)
{
    (void)ri;
    if (value & 1) {
        apple_aic_fast_ipi_clear(CPU(env_archcpu(env))->cpu_index);
    }
}

static uint64_t aarch64_apple_ipi_global_read(CPUARMState *env,
                                                  const ARMCPRegInfo *ri)
{
    /* RR_GLOBAL is a write-only request register on A11. */
    (void)env;
    (void)ri;
    return 0;
}

static void aarch64_apple_ipi_global_write(CPUARMState *env,
                                           const ARMCPRegInfo *ri,
                                           uint64_t value)
{
    (void)env;
    (void)ri;
    apple_aic_fast_ipi_request(value);
}

static uint64_t aarch64_apple_ipi_countdown_read(CPUARMState *env,
                                                  const ARMCPRegInfo *ri)
{
    (void)env;
    (void)ri;
    return apple_aic_fast_ipi_countdown_read();
}

static void aarch64_apple_ipi_countdown_write(CPUARMState *env,
                                               const ARMCPRegInfo *ri,
                                               uint64_t value)
{
    (void)env;
    (void)ri;
    apple_aic_fast_ipi_countdown_write(value);
}

static const ARMCPRegInfo apple_a11_cp_reginfo[] = {
    /* These callbacks use shared AIC/timer device state. ARM_CP_IO makes
     * QEMU's TCG cpreg helpers hold the device I/O mutex, including cross-core
     * IRQ updates, rather than doing unlocked I/O from a vCPU thread. */
    /* A11 has the GLOBAL fast-IPI register; LOCAL is not implemented. */
    { .name = "SYS_APL_IPI_RR_GLOBAL_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 5, .crn = 15, .crm = 0, .opc2 = 1,
      .access = PL1_RW, .type = ARM_CP_NO_RAW | ARM_CP_OVERRIDE | ARM_CP_IO,
      .readfn = aarch64_apple_ipi_global_read,
      .writefn = aarch64_apple_ipi_global_write },
    { .name = "SYS_APL_IPI_SR_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 5, .crn = 15, .crm = 1, .opc2 = 1,
      .access = PL1_RW, .type = ARM_CP_NO_RAW | ARM_CP_OVERRIDE | ARM_CP_IO,
      .readfn = aarch64_apple_ipi_status_read,
      .writefn = aarch64_apple_ipi_status_write },
    { .name = "SYS_APL_IPI_CR_EL1", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 5, .crn = 15, .crm = 3, .opc2 = 1,
      .access = PL1_RW, .type = ARM_CP_NO_RAW | ARM_CP_OVERRIDE | ARM_CP_IO,
      .readfn = aarch64_apple_ipi_countdown_read,
      .writefn = aarch64_apple_ipi_countdown_write },
    REGINFO_SENTINEL
};

static void aarch64_apple_mistral_initfn(Object *obj)
{
    ARMCPU *cpu;

    aarch64_a57_initfn(obj);
    cpu = ARM_CPU(obj);
    /* A11 executes ARMv8.1 LSE atomics. The pinned TCG translator
     * implements LDADD/CAS but gates them on this architectural field.
     * Keep the rest of the A57 feature baseline unchanged. */
    cpu->isar.id_aa64isar0 =
        FIELD_DP64(cpu->isar.id_aa64isar0, ID_AA64ISAR0, ATOMIC, 2);
    /* XNU uses MSR PAN,#imm. TCG implements the privileged access
     * checks as well as the PSTATE bit; advertise FEAT_PAN (v8.1). */
    cpu->isar.id_aa64mmfr1 =
        FIELD_DP64(cpu->isar.id_aa64mmfr1, ID_AA64MMFR1, PAN, 1);
    /* The actual A11 XNU context switch saves/restores PSTATE.UAO.
     * Use pinned QEMU's architected FEAT_UAO, including its normal EL0
     * access checks and UAO/PAN-aware LDTR/STTR permissions. No stub. */
    cpu->isar.id_aa64mmfr2 =
        FIELD_DP64(cpu->isar.id_aa64mmfr2, ID_AA64MMFR2, UAO, 1);
    cpu->dtb_compatible = "apple,mistral";
    cpu->midr = 0x610f0990;
    /* XNU APPLEMONSOON cache definitions: 32K D / 48K I / 1M L2. */
    cpu->ctr = 0x8444c004;
    cpu->clidr = 0x0a200023;
    cpu->ccsidr[0] = 0x700fe01a; /* 32KB L1 D, 4-way, 64B line */
    cpu->ccsidr[1] = 0x200fe02a; /* 48KB L1 I, 6-way, 64B line */
    cpu->ccsidr[2] = 0x707fe07a; /* 1MB unified L2 */
    define_arm_cp_regs(cpu, apple_a11_cp_reginfo);
}

static void aarch64_apple_monsoon_initfn(Object *obj)
{
    ARMCPU *cpu;

    aarch64_a57_initfn(obj);
    cpu = ARM_CPU(obj);
    /* A11 executes ARMv8.1 LSE atomics. The pinned TCG translator
     * implements LDADD/CAS but gates them on this architectural field.
     * Keep the rest of the A57 feature baseline unchanged. */
    cpu->isar.id_aa64isar0 =
        FIELD_DP64(cpu->isar.id_aa64isar0, ID_AA64ISAR0, ATOMIC, 2);
    /* XNU uses MSR PAN,#imm. TCG implements the privileged access
     * checks as well as the PSTATE bit; advertise FEAT_PAN (v8.1). */
    cpu->isar.id_aa64mmfr1 =
        FIELD_DP64(cpu->isar.id_aa64mmfr1, ID_AA64MMFR1, PAN, 1);
    /* The actual A11 XNU context switch saves/restores PSTATE.UAO.
     * Use pinned QEMU's architected FEAT_UAO, including its normal EL0
     * access checks and UAO/PAN-aware LDTR/STTR permissions. No stub. */
    cpu->isar.id_aa64mmfr2 =
        FIELD_DP64(cpu->isar.id_aa64mmfr2, ID_AA64MMFR2, UAO, 1);
    cpu->dtb_compatible = "apple,monsoon";
    cpu->midr = 0x610f0890;
    /* XNU APPLEMONSOON cache definitions: 64K D / 96K I / 8M L2. */
    cpu->ctr = 0x8444c004;
    cpu->clidr = 0x0a200023;
    cpu->ccsidr[0] = 0x701fe01a; /* 64KB L1 D, 4-way, 64B line */
    cpu->ccsidr[1] = 0x201fe02a; /* 96KB L1 I, 6-way, 64B line */
    cpu->ccsidr[2] = 0x73ffe07a; /* 8MB unified L2 */
    define_arm_cp_regs(cpu, apple_a11_cp_reginfo);
}

"""
if "aarch64_apple_mistral_initfn" not in cpu64:
    if marker not in cpu64:
        raise SystemExit("Could not locate the AArch64 CPU model registry")
    cpu64 = cpu64.replace(marker, profiles + marker, 1)
registry_old = '''static const ARMCPUInfo aarch64_cpus[] = {
    { .name = "cortex-a57",         .initfn = aarch64_a57_initfn },'''
registry_new = '''static const ARMCPUInfo aarch64_cpus[] = {
    { .name = "apple-mistral",      .initfn = aarch64_apple_mistral_initfn },
    { .name = "apple-monsoon",      .initfn = aarch64_apple_monsoon_initfn },
    { .name = "cortex-a57",         .initfn = aarch64_a57_initfn },'''
if registry_old in cpu64:
    cpu64 = cpu64.replace(registry_old, registry_new, 1)
elif registry_new not in cpu64:
    raise SystemExit("Could not register the Apple CPU identity profiles")
cpu64_path.write_text(cpu64)

# The pinned generic v8 table installs NEW_REG_16 at CPU realization, after
# the Apple initfn, and ARM_CP_OVERRIDE permits the second definition to win.
# Preserve that legacy raw register on other CPU types while retaining the
# actual Apple IPI_SR W1C callback on Mistral and Monsoon.
helper_path = cpu64_path.with_name("helper.c")
helper = helper_path.read_text()
legacy = '''    { .name = "NEW_REG_16", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 5, .crn = 15, .crm = 1, .opc2 = 1,
      .resetvalue = 0,
      .access = PL1_RW, .fieldoffset = offsetof(CPUARMState, cp15.op0_3__op1_5__crn_15__crm_1__op2_1) },
'''
legacy_end = '''    REGINFO_SENTINEL
};

/* Used to describe the behaviour of EL2 regs when EL2 does not exist.  */'''
separated = '''    REGINFO_SENTINEL
};

/* Preserve the pinned upstream raw legacy register for non-D22 CPU models.
 * The two Apple profiles implement the same encoding as actual IPI_SR, with
 * a write-one-to-clear callback. Do not replace that callback at realize. */
static const ARMCPRegInfo d22_legacy_ipi_sr_reginfo[] = {
    { .name = "NEW_REG_16", .state = ARM_CP_STATE_AA64,
      .opc0 = 3, .opc1 = 5, .crn = 15, .crm = 1, .opc2 = 1,
      .resetvalue = 0,
      .access = PL1_RW, .fieldoffset = offsetof(CPUARMState, cp15.op0_3__op1_5__crn_15__crm_1__op2_1) },
    REGINFO_SENTINEL
};

/* Used to describe the behaviour of EL2 regs when EL2 does not exist.  */'''
register_anchor = '        define_arm_cp_regs(cpu, v8_cp_reginfo);'
register_legacy = '''        define_arm_cp_regs(cpu, v8_cp_reginfo);
        if (strcmp(object_get_typename(OBJECT(cpu)),
                   ARM_CPU_TYPE_NAME("apple-mistral")) != 0 &&
            strcmp(object_get_typename(OBJECT(cpu)),
                   ARM_CPU_TYPE_NAME("apple-monsoon")) != 0) {
            define_arm_cp_regs(cpu, d22_legacy_ipi_sr_reginfo);
        }'''
if helper.count(legacy + legacy_end) == 1 and helper.count(register_anchor) == 1:
    helper = helper.replace(legacy + legacy_end, separated, 1)
    helper = helper.replace(register_anchor, register_legacy, 1)
elif separated not in helper or register_legacy not in helper:
    raise SystemExit("Could not uniquely separate conflicting generic IPI_SR encoding")
helper_path.write_text(helper)

header = machine_header_path.read_text()
if "ARMCPU *cpus[6];" not in header:
    header_old = "    ARMCPU *cpu;\n"
    if header_old not in header:
        raise SystemExit("Could not locate D22 CPU state field")
    header = header.replace(header_old, header_old + "    ARMCPU *cpus[6];\n", 1)
machine_header_path.write_text(header)

machine = machine_path.read_text()
machine = machine.replace("    ARMCPU *cpu;\n", "", 1)
machine = machine.replace("    DeviceState *cpudev;\n", "", 1)
old_cpu_block = """    // setting up cpu
    Object *cpuobj = object_new(machine->cpu_type);
    cpu = ARM_CPU(cpuobj);
    cs = CPU(cpu);
    cpudev = DEVICE(cpu);

    sysmem = get_system_memory();

    object_property_set_link(cpuobj, "memory", OBJECT(sysmem),
                             &error_abort);

    //set secure monitor to false
    object_property_set_bool(cpuobj, "has_el3", false, NULL);
    object_property_set_bool(cpuobj, "has_el2", false, NULL);
    object_property_set_bool(cpuobj, "realized", true, &error_fatal);

    as = cpu_get_address_space(cs, ARMASIdx_NS);
    object_unref(cpuobj);

    s->cpu = cpu;
"""
new_cpu_block = """    // Instantiate the documented T8015 six-core topology. The Apple MIDR
    // identities are exposed, but instruction execution still uses the
    // Cortex-A57 TCG implementation until an Apple core model exists.
    static const uint64_t mpidr[6] = {
        0x00000000, 0x00000001, 0x00000002, 0x00000003,
        0x00010004, 0x00010005,
    };
    unsigned int cpu_index;

    sysmem = get_system_memory();

    for (cpu_index = 0; cpu_index < 6; cpu_index++) {
        const char *model = cpu_index < 4
            ? ARM_CPU_TYPE_NAME("apple-mistral")
            : ARM_CPU_TYPE_NAME("apple-monsoon");
        Object *cpuobj = object_new(model);
        ARMCPU *apple_cpu = ARM_CPU(cpuobj);
        CPUState *apple_cs = CPU(apple_cpu);
        /* QEMU's CPU list and AIC routing use this stable logical index. */
        apple_cs->cpu_index = cpu_index;

        object_property_set_link(cpuobj, "memory", OBJECT(sysmem),
                                 &error_abort);
        object_property_set_int(cpuobj, "mp-affinity", mpidr[cpu_index],
                                &error_abort);
        /* T8015 system counter is clocked at 24 MHz. */
        object_property_set_int(cpuobj, "cntfrq", 24000000, &error_abort);
        object_property_set_bool(cpuobj, "has_el3", false, NULL);
        object_property_set_bool(cpuobj, "has_el2", false, NULL);
        if (cpu_index != 0) {
            object_property_set_bool(cpuobj, "start-powered-off", true,
                                     &error_abort);
        }
        object_property_set_bool(cpuobj, "realized", true, &error_fatal);

        s->cpus[cpu_index] = apple_cpu;
        if (cpu_index == 0) {
            cs = apple_cs;
            as = cpu_get_address_space(cs, ARMASIdx_NS);
        }
        object_unref(cpuobj);
    }

    s->cpu = s->cpus[0];
"""
if old_cpu_block in machine:
    machine = machine.replace(old_cpu_block, new_cpu_block, 1)
elif new_cpu_block not in machine:
    raise SystemExit("Could not locate original single-CPU D22 initialization block")

old_timer = """    qdev_connect_gpio_out(cpudev, GTIMER_VIRT, qdev_get_gpio_in(cpudev, ARM_CPU_FIQ));"""
# Wire timer and AIC together below; each CPU FIQ has two independent
# level sources and must not be connected directly to both producers.
new_timer = "    /* Virtual timer FIQ is connected alongside AIC in d22_create_aic. */"
if old_timer in machine:
    machine = machine.replace(old_timer, new_timer, 1)
elif new_timer not in machine:
    raise SystemExit("Could not locate D22 virtual timer wiring")

if "mc->default_cpus = 6;" not in machine:
    marker = '    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a57");'
    replacement = '''    mc->default_cpu_type = ARM_CPU_TYPE_NAME("apple-mistral");
    mc->default_cpus = 6;
    mc->min_cpus = 6;
    mc->max_cpus = 6;'''
    if marker not in machine:
        raise SystemExit("Could not locate D22 default CPU configuration")
    machine = machine.replace(marker, replacement, 1)
machine_path.write_text(machine)

# Keep the kernel's Apple timebase-frequency properties and CNTFRQ_EL0
# consistent with the T8015 24 MHz always-on reference clock.
xnu_path = machine_path.parent / "xnu.c"
xnu = xnu_path.read_text()
old_freq = "uint64_t freq = 2000000;"
new_freq = "uint64_t freq = 24000000;"
if old_freq in xnu:
    xnu = xnu.replace(old_freq, new_freq, 1)
elif new_freq not in xnu:
    raise SystemExit("Could not locate the D22 XNU timebase-frequency override")

# The original workaround changed only cpu0. Apply the same physical
# reference-counter frequency to every A11 CPU node in the XNU device tree.
old_cpu0 = """    XNUDTNode *node = arm_get_xnu_devicetree_node_by_path(root, "/device-tree/cpus/cpu0");
    assert(node != NULL);
    XNUDTProp *prop = arm_get_xnu_devicetree_prop(node, "timebase-frequency");
    if (prop) {
        memcpy(prop->value, &freq, sizeof(freq));
    } else {
        arm_add_xnu_devicetree_prop(root, "timebase-frequency", sizeof(freq), (char *)&freq, "/device-tree/cpus/cpu0");
    }
    prop = arm_get_xnu_devicetree_prop(node, "fixed-frequency");
    if (prop) {
        memcpy(prop->value, &freq, sizeof(freq));
    } else {
        arm_add_xnu_devicetree_prop(root, "fixed-frequency", sizeof(freq), (char *)&freq, "/device-tree/cpus/cpu0");
    }"""
new_cpu_nodes = """    XNUDTNode *node = NULL;
    XNUDTProp *prop;
    char cpu_path[64];
    for (unsigned int cpu_index = 0; cpu_index < 6; cpu_index++) {
        g_snprintf(cpu_path, sizeof(cpu_path),
                   "/device-tree/cpus/cpu%u", cpu_index);
        node = arm_get_xnu_devicetree_node_by_path(root, cpu_path);
        if (node == NULL) {
            continue;
        }

        prop = arm_get_xnu_devicetree_prop(node, "timebase-frequency");
        if (prop) {
            memcpy(prop->value, &freq, MIN(prop->length, sizeof(freq)));
        } else {
            arm_add_xnu_devicetree_prop(root, "timebase-frequency",
                                        sizeof(freq), (char *)&freq, cpu_path);
        }

        prop = arm_get_xnu_devicetree_prop(node, "fixed-frequency");
        if (prop) {
            memcpy(prop->value, &freq, MIN(prop->length, sizeof(freq)));
        } else {
            arm_add_xnu_devicetree_prop(root, "fixed-frequency",
                                        sizeof(freq), (char *)&freq, cpu_path);
        }
    }
    node = arm_get_xnu_devicetree_node_by_path(root, "/device-tree/cpus/cpu0");
    assert(node != NULL);"""
if old_cpu0 in xnu:
    xnu = xnu.replace(old_cpu0, new_cpu_nodes, 1)
elif new_cpu_nodes not in xnu:
    raise SystemExit("Could not locate the original cpu0 timebase device-tree block")
# The static D22 device-tree template has zero bank size/count; XNU's
# IODTNVRAM would receive a zero-sized bank and dereference a null buffer.
# This direct loader accepts exactly one 8 KiB emulated proxy bank and no
# physical NOR controller. Publish the corresponding boot-time properties.
nvram_anchor = """    prop = arm_get_xnu_devicetree_prop(node, "nvram-proxy-data");
    memset(prop->value, 0, prop->length);
    memcpy(prop->value, nvram_proxy_data, 8192);
    prop = arm_get_xnu_devicetree_prop(node, "nvram-total-size");
    if (!prop) {
        uint64_t data = 8192;
        arm_add_xnu_devicetree_prop(root, "nvram-total-size", sizeof(uint32_t), (char *)&data, "/device-tree/chosen");
    } else { *(uint32_t *)prop->value = 8192; }"""
nvram_block = """    prop = arm_get_xnu_devicetree_prop(node, "nvram-proxy-data");
    if (!prop || prop->length != 8192) {
        fprintf(stderr, "D22: expected an 8192-byte nvram-proxy-data property\\n");
        exit(EXIT_FAILURE);
    }
    memcpy(prop->value, nvram_proxy_data, 8192);

    /* Single emulated bank, no physical/raw NOR controller. */
    const struct { const char *name; uint32_t value; } nvram_props[] = {
        { "nvram-total-size", 8192 },
        { "nvram-bank-size", 8192 },
        { "nvram-bank-count", 1 },
        { "nvram-current-bank", 0 },
        { "nvram-raw", 0 },
    };
    for (unsigned int i = 0; i < G_N_ELEMENTS(nvram_props); i++) {
        uint32_t value = GUINT32_TO_LE(nvram_props[i].value);
        prop = arm_get_xnu_devicetree_prop(node, nvram_props[i].name);
        if (prop) {
            if (prop->length != sizeof(value)) {
                fprintf(stderr, "D22: invalid %s property size\\n", nvram_props[i].name);
                exit(EXIT_FAILURE);
            }
            memcpy(prop->value, &value, sizeof(value));
        } else {
            arm_add_xnu_devicetree_prop(root, nvram_props[i].name,
                sizeof(value), (char *)&value, "/device-tree/chosen");
        }
    }"""
if xnu.count(nvram_anchor) != 1:
    raise SystemExit("Could not uniquely locate the D22 NVRAM proxy setup")
xnu = xnu.replace(nvram_anchor, nvram_block, 1)

# The upstream loader predates our PMGR model and deliberately hides the
# pmgr compatible property twice. The real kernel then panics "AMFI: No
# PMGR?" despite the mapped hardware. Its function-mcc_ctrl references
# the MCC node (phandle 0x27 on the D22 DT), whose register aperture is
# already backed by amcc.ram. Leave that dependency visible as well;
# this is not complete MCC hardware emulation.
old_pmgr = """    node = arm_get_xnu_devicetree_node_by_path(root, "/device-tree/arm-io/pmgr");
    prop = arm_get_xnu_devicetree_prop(node, "compatible");
    memset(prop->value, 0, prop->length);

"""
if xnu.count(old_pmgr) != 1:
    raise SystemExit("Could not uniquely locate the upstream PMGR hiding block")
xnu = xnu.replace(old_pmgr, "", 1)
old_keep = 'static bool keep_compatible(const char *name) {'
new_keep = old_keep + """
    if (strcmp(name, "pmgr") == 0 || strcmp(name, "pmgr_mini") == 0 ||
        strcmp(name, "mcc") == 0) {
        return true;
    }"""
if xnu.count(old_keep) != 1:
    raise SystemExit("Could not uniquely locate the upstream device filter")
xnu = xnu.replace(old_keep, new_keep, 1)
xnu_path.write_text(xnu)


PY

# Expand the T8015 AIC to all six CPU interfaces.
python3 - "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text()
irq_header = '#include "hw/or-irq.h"'
if irq_header not in source:
    anchor = '#include "hw/arm/apple-aic.h"'
    if source.count(anchor) != 1:
        raise SystemExit("Could not uniquely locate D22 AIC include")
    source = source.replace(anchor, anchor + "\n" + irq_header, 1)
source = source.replace(
    "create_apple_aic(s->soc_base_pa, 1, node)",
    "create_apple_aic(s->soc_base_pa, 6, node)",
    1,
)
old = """    qdev_connect_gpio_out(DEVICE(aic), 0, qdev_get_gpio_in(DEVICE(s->cpu), ARM_CPU_FIQ));"""
new = """    for (unsigned int cpu = 0; cpu < 6; cpu++) {
        DeviceState *cpudev = DEVICE(s->cpus[cpu]);
        DeviceState *fiq_or = qdev_new(TYPE_OR_IRQ);

        /* Both are level-triggered FIQ sources. A deassert from either
         * must not clear the other producer's still-pending interrupt.
         * QEMU's standard OR_IRQ retains each independent input level.
         */
        object_property_add_child(OBJECT(s), "cpu-fiq[*]", OBJECT(fiq_or));
        object_property_set_int(OBJECT(fiq_or), "num-lines", 2, &error_abort);
        qdev_realize_and_unref(fiq_or, NULL, &error_fatal);
        qdev_connect_gpio_out(fiq_or, 0, qdev_get_gpio_in(cpudev, ARM_CPU_FIQ));
        qdev_connect_gpio_out(DEVICE(aic), cpu, qdev_get_gpio_in(fiq_or, 0));
        qdev_connect_gpio_out(cpudev, GTIMER_VIRT, qdev_get_gpio_in(fiq_or, 1));
    }"""
if old in source:
    source = source.replace(old, new, 1)
elif new not in source:
    raise SystemExit("Could not locate D22 AIC-to-CPU interrupt wiring")
aic_cpu_hook = """    aic->cpu = s->cpu;
    for (unsigned int cpu = 0; cpu < 6; cpu++) {
        apple_aic_set_cpu(aic, cpu, s->cpus[cpu]);
    }"""
if aic_cpu_hook not in source:
    if "    aic->cpu = s->cpu;" not in source:
        raise SystemExit("Could not locate D22 AIC CPU state assignment")
    source = source.replace("    aic->cpu = s->cpu;", aic_cpu_hook, 1)
path.write_text(source)
PY
# Add stage markers around post-loader machine wiring so a crash can be
# localized to the AIC, UART, timer or reset setup from CI serial output.
python3 - "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text()
markers = [
    ("    d22_create_aic(s, arm_get_xnu_devicetree_node_by_path(devicetree, \"/device-tree/arm-io/aic\"));",
     "    fprintf(stderr, \"ASTERION_D22_STAGE: before AIC\\n\");\n    d22_create_aic(s, arm_get_xnu_devicetree_node_by_path(devicetree, \"/device-tree/arm-io/aic\"));\n    fprintf(stderr, \"ASTERION_D22_STAGE: after AIC\\n\");"),
    ("    d22_create_s3c_uart(s, serial_hd(0), arm_get_xnu_devicetree_node_by_path(devicetree, \"/device-tree/arm-io/uart0\"));",
     "    fprintf(stderr, \"ASTERION_D22_STAGE: before UART\\n\");\n    d22_create_s3c_uart(s, serial_hd(0), arm_get_xnu_devicetree_node_by_path(devicetree, \"/device-tree/arm-io/uart0\"));\n    fprintf(stderr, \"ASTERION_D22_STAGE: after UART\\n\");"),
    ("    qemu_register_reset(d22_cpu_reset, s);",
     "    fprintf(stderr, \"ASTERION_D22_STAGE: before reset registration\\n\");\n    qemu_register_reset(d22_cpu_reset, s);\n    fprintf(stderr, \"ASTERION_D22_STAGE: machine init complete\\n\");"),
]
for old, new in markers:
    if old in source:
        source = source.replace(old, new, 1)
    elif new not in source:
        raise SystemExit(f"Could not instrument D22 machine stage: {old[:80]}")
path.write_text(source)
PY
echo "Installed Apple MIDR CPU identities and six-core T8015 MPIDR topology (secondary CPUs parked until requested)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Harden the legacy direct-kernel loader: reject missing/truncated firmware
# cleanly and bound the Mach-O header search to the supplied file.
python3 - "$SOURCE_DIR/hw/arm/xnu.c" "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

xnu_path, machine_path = map(Path, sys.argv[1:3])
xnu = xnu_path.read_text()
old = """    g_file_get_contents(info->kernel_filename, &data, &len, NULL);
    gchar *macho_hdr = data;
    if(len <= 0) { exit(0); }
    while (*(uint32_t *)data != 0xFEEDFACF) {
        data += 0x4;
    }
    ismacho = *(uint32_t *)data == 0xFEEDFACF;
    if (!ismacho) {
        fprintf(stderr, "[!] invalid file format\\n");
        return -1;
    }"""
new = """    gchar *macho_hdr = NULL;
    gsize macho_offset;
    if (info->kernel_filename == NULL ||
        !g_file_get_contents(info->kernel_filename, &data, &len, NULL) ||
        len < sizeof(struct mach_header_64)) {
        error_report("D22: kernelcache is missing, unreadable, or truncated");
        g_free(data);
        return -1;
    }
    macho_hdr = data;
    for (macho_offset = 0;
         macho_offset + sizeof(uint32_t) <= len;
         macho_offset += sizeof(uint32_t)) {
        uint32_t magic;
        memcpy(&magic, data + macho_offset, sizeof(magic));
        if (magic == 0xFEEDFACF) {
            data += macho_offset;
            ismacho = 1;
            break;
        }
    }
    if (!ismacho ||
        (gsize)(data - macho_hdr) + sizeof(struct mach_header_64) > len) {
        error_report("D22: no valid 64-bit Mach-O header in kernelcache");
        g_free(macho_hdr);
        return -1;
    }"""
if old in xnu:
    xnu = xnu.replace(old, new, 1)
elif new not in xnu:
    raise SystemExit("Could not find the unbounded XNU Mach-O scan to harden")
# The real D22 kernel starts on a 64 KiB boundary. Rounding the trustcache
# address UP can place it inside xnu.kernel (CI run 332). Round DOWN instead.
old_tc = "    tcaddr = align64(rom_base - tcsize - 0x4000);"
new_tc = """    /* The cache precedes the kernel. Round down to preserve that gap. */
    tcaddr = align64low(rom_base - tcsize - 0x4000);"""
if old_tc in xnu:
    xnu = xnu.replace(old_tc, new_tc, 1)
elif new_tc not in xnu:
    raise SystemExit("Could not locate D22 trustcache placement")
xnu_path.write_text(xnu)

machine = machine_path.read_text()
old_nvram = """    gchar *nvram_proxy_data = NULL;
    gsize nvram_proxy_len = 0;
    g_file_get_contents(s->nvram_fn, &nvram_proxy_data, &nvram_proxy_len, NULL);
    assert(nvram_proxy_data != NULL);

    gsize dt_len = 0;
    gchar *dt_data = NULL;
    g_file_get_contents(s->bootinfo.dtb_filename, &dt_data, &dt_len, NULL);
    assert(dt_data != NULL);"""
new_nvram = """    gchar *nvram_proxy_data = NULL;
    gsize nvram_proxy_len = 0;
    if (s->nvram_fn[0] == '\\0' ||
        !g_file_get_contents(s->nvram_fn, &nvram_proxy_data,
                             &nvram_proxy_len, NULL) ||
        nvram_proxy_len != 8192) {
        error_report("D22: NVRAM proxy must be readable and exactly 8192 bytes");
        g_free(nvram_proxy_data);
        exit(1);
    }

    gsize dt_len = 0;
    gchar *dt_data = NULL;
    if (s->bootinfo.dtb_filename == NULL ||
        !g_file_get_contents(s->bootinfo.dtb_filename, &dt_data,
                             &dt_len, NULL) || dt_len == 0) {
        error_report("D22: decoded device tree is missing or unreadable");
        g_free(nvram_proxy_data);
        g_free(dt_data);
        exit(1);
    }"""
if old_nvram in machine:
    machine = machine.replace(old_nvram, new_nvram, 1)
elif new_nvram not in machine:
    raise SystemExit("Could not locate D22 NVRAM/device-tree unchecked reads")
call = "    xnu_init_memory(&s->bootinfo, s, devicetree, (const uint8_t *)nvram_proxy_data, &entry, as, sysmem, &s->pc_pa, &s->bootargs_pa);"
guarded = """    if (xnu_init_memory(&s->bootinfo, s, devicetree,
                        (const uint8_t *)nvram_proxy_data, &entry, as,
                        sysmem, &s->pc_pa, &s->bootargs_pa) < 0) {
        error_report("D22: XNU kernel loader rejected the supplied firmware");
        exit(1);
    }"""
if call in machine:
    machine = machine.replace(call, guarded, 1)
elif guarded not in machine:
    raise SystemExit("Could not guard the D22 XNU loader return status")
machine_path.write_text(machine)
PY
echo "Hardened D22 kernelcache, device-tree and NVRAM input validation." | tee -a "$LOG_DIR/local-build-adjustments.txt"


# The fork includes a reference to a display header missing from this revision.
# The display callback is an empty placeholder and the source is not built by meson.
if [[ ! -f "$SOURCE_DIR/include/hw/display/d22-display.h" ]]; then
    sed -i '/#include "hw\/display\/d22-display.h"/d' "$SOURCE_DIR/hw/arm/t8015-idevice.c"
    echo "Removed unused include for missing D22 display stub." | tee "$LOG_DIR/local-build-adjustments.txt"
fi

# Optional direct-kernel boot scanout. The machine still defaults to ramfb=off;
# no CLCD, DCP, GPU, SpringBoard or host-drawn UI is implemented.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-bootfb.py" "$SOURCE_DIR"
# Explicit XNU boot Video text-console diagnostic only. Ordinary ramfb=on
# (Windows preview) and disabled defaults remain unchanged.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-bootfb-text.py" "$SOURCE_DIR"
echo "Applied opt-in guest-RAM D22 boot framebuffer (off by default)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Install the QTest-only storage transport. A normal guest never sees it.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-storage-qtest.py" "$SOURCE_DIR"
echo "Applied isolated T8015 storage QTest fixture (not guest enabled)." | tee -a "$LOG_DIR/local-build-adjustments.txt"
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-ans-discovery.py" "$SOURCE_DIR"
echo "Applied optional cold ANS observer (default hidden; no firmware, DMA or disk)." | tee -a "$LOG_DIR/local-build-adjustments.txt"
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-usb-gadget-qtest.py" "$SOURCE_DIR"
echo "Applied isolated D22 USB gadget QTest fixture (no guest USB)." | tee -a "$LOG_DIR/local-build-adjustments.txt"
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-usb-cold-discovery.py" "$SOURCE_DIR"
echo "Applied optional USB first-access observer (default hidden; no USB controller)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Opt-in exact-stock target PID1 wait-callsite observer. Ordinary guests have
# no instrumentation or output; never changes firmware, timing or devices.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/pid1-wait-trace/install.py" "$SOURCE_DIR"
echo "Applied optional exact-stock PID1 wait-origin diagnostic (default off)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Explicit exact-stock, error-only AES first access, never a crypto service.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-aes-cold-discovery.py" "$SOURCE_DIR"
echo "Applied optional AES first-access observer (default hidden; no keys, DMA or hardware)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Synthetic QTest-only caller-key protocol/crypto fixture; never guest-visible.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-aes-caller-key-qtest.py" "$SOURCE_DIR"
echo "Applied isolated ordinary AES caller-key QTest fixture (no guest security state)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Synthetic AP GPIO register/digital-line fixture; never exposed to guest.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-gpio-qtest.py" "$SOURCE_DIR"
echo "Applied isolated T8015 AP GPIO QTest fixture (no stock GPIO service)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Explicit opt-in virtual ordinary-only AES profile, never default.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-aes-virtual-ordinary.py" "$SOURCE_DIR"
echo "Applied virtual ordinary AES protocol and unavailable protected-key policy (no authorization claims)." | tee -a "$LOG_DIR/local-build-adjustments.txt"

# Isolated ordinary T8015 DART translated-DMA fixture, no stock guest exposure.
python3 "$GITHUB_WORKSPACE/patches/d22-qemu/install-dart-qtest.py" "$SOURCE_DIR"
echo "Applied exact JPEG0 DART QTest-only translated DMA fixture." | tee -a "$LOG_DIR/local-build-adjustments.txt"

mkdir -p "$BUILD_DIR"
cd "$BUILD_DIR"

# D22's original fork is based on QEMU 6.1.94. Disable optional host UI and
# integration libraries to make this a deterministic headless build check.
"$SOURCE_DIR/configure" \
    --target-list=aarch64-softmmu \
    --extra-cflags="-g -O${QEMU_OPTIMIZATION} -Werror=implicit-function-declaration" \
    --disable-werror \
    --disable-gtk \
    --disable-sdl \
    --disable-opengl \
    --disable-virglrenderer \
    --disable-spice \
    --disable-slirp \
    --disable-capstone \
    --disable-tools \
    --enable-vnc 2>&1 | tee "$LOG_DIR/configure.log"

make -j2 qemu-system-aarch64 2>&1 | tee "$LOG_DIR/build.log"

QEMU="$BUILD_DIR/qemu-system-aarch64"
test -x "$QEMU"
"$QEMU" --version | tee "$LOG_DIR/version.txt"
"$QEMU" -M help | tee "$LOG_DIR/machines.txt"

if ! grep -Eiq 'd22' "$LOG_DIR/machines.txt"; then
    echo "The built QEMU binary does not list the d22-idevice machine." >&2
    exit 1
fi

# Ask QEMU to instantiate the machine class far enough to enumerate its
# configurable firmware inputs. This is a registration/configuration smoke
# test only; without real D22 firmware it is not an iOS boot test.
"$QEMU" -M d22-idevice,help > "$LOG_DIR/d22-machine-properties.txt" 2>&1
for property in kernel dtb initrd append firmware graphics usb smp; do
    if ! grep -Fq "$property" "$LOG_DIR/d22-machine-properties.txt"; then
        echo "D22 machine property is missing: $property" >&2
        cat "$LOG_DIR/d22-machine-properties.txt" >&2
        exit 1
    fi
done

"$QEMU" -device help | tee "$LOG_DIR/devices.txt"
for device in apple.aic apple.s5l-uart apple.t8015-pmgr apple.t8015-wdt; do
    if ! grep -Fq "$device" "$LOG_DIR/devices.txt"; then
        echo "The built QEMU binary did not register required Apple device: $device" >&2
        exit 1
    fi
done

"$QEMU" -cpu help | tee "$LOG_DIR/cpus.txt"
for cpu in apple-mistral apple-monsoon; do
    if ! grep -Fq "$cpu" "$LOG_DIR/cpus.txt"; then
        echo "The built QEMU binary did not register required Apple CPU profile: $cpu" >&2
        exit 1
    fi

    # Instantiate the CPU under QEMU's ARM virtual board while paused. This
    # catches invalid CPU class registration and duplicate/bad sysreg tables.
    set +e
    timeout --signal=TERM 2s "$QEMU" \
        -M none -cpu "$cpu" -smp 1 -m 128M -S \
        -display none -serial none -monitor none -nodefaults \
        >"$LOG_DIR/cpu-${cpu}-smoke.log" 2>&1
    smoke_status=$?
    set -e
    if [ "$smoke_status" -ne 124 ] && [ "$smoke_status" -ne 137 ]; then
        echo "QEMU CPU startup smoke test failed for $cpu (exit $smoke_status)." >&2
        cat "$LOG_DIR/cpu-${cpu}-smoke.log" >&2
        exit 1
    fi
done

echo "Verified D22 machine properties, Apple AIC/S5L UART/PMGR/watchdog devices, and Mistral/Monsoon CPU startup."
cat > "$LOG_DIR/BOOT-STATUS.txt" <<'EOF'
D22 runtime boot status: NOT ATTEMPTED.

This job currently builds and instantiates the D22 machine class only.
The D22 machine requires a decrypted/extracted XNU kernelcache, decoded
D22 device tree, ramdisk, trustcache and NVRAM proxy. Its current display
callback is an empty stub, so QEMU has no guest framebuffer to capture.
A screenshot from this build would therefore be blank and would not prove
that iOS booted. A real D22 screenshot requires completing the display
device and connecting the firmware extraction/boot pipeline first.
EOF

# Preserve the tested binary in the workflow artifact for later WSL integration.
mkdir -p "$LOG_DIR/bin"
cp "$QEMU" "$LOG_DIR/bin/qemu-system-aarch64"
ldd "$QEMU" > "$LOG_DIR/bin/ldd.txt" 2>&1 || true
cat > "$LOG_DIR/bin/README.txt" <<'EOF'
Asterion experimental D22 / iPhone X QEMU build

This is a Linux aarch64-softmmu QEMU binary containing the D22 iPhone X
machine and experimental Apple T8015 AIC, S5L UART, PMGR, Mistral and
Monsoon device/CPU models.

This artifact is for developer testing only. The machine currently uses
a direct XNU kernelcache loader; it does not emulate the immutable Apple
BootROM, a complete iBoot chain, USB DFU or a working checkm8 exploit.
The Apple CPU profiles also still use a generic Cortex-A57 TCG execution
engine. A successful build is not evidence that iOS boots on this machine.

Runtime dependencies are listed in ldd.txt.
EOF

# The Windows WSL2 kit distributes QEMU as GPL software. Preserve the
# exact patched source tree (including checked-out submodules), license and
# rebuild recipe alongside the binary, not proprietary Apple firmware.
if [[ "${ASTERION_PACKAGE_QEMU_SOURCE:-0}" == "1" ]]; then
    mkdir -p "$LOG_DIR/sources"
    cp "$SOURCE_DIR/COPYING" "$LOG_DIR/sources/COPYING"
    tar --exclude-vcs --exclude='*.ipsw' --exclude='*.im4p' --exclude='*.img4' \
        --exclude='*.dmg' --exclude='*.trustcache' --exclude='*/sysimage' --exclude='*/sysimage/*' \
        -czf "$LOG_DIR/sources/qemu-corresponding-source.tar.gz" -C "$SOURCE_DIR" .
fi

echo "D22_QEMU_BUILD_SUCCESS"
echo "Binary: $QEMU"
echo "Artifact copy: $LOG_DIR/bin/qemu-system-aarch64"
