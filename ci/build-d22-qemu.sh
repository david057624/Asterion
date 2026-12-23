#!/usr/bin/env bash
set -Eeuo pipefail

# Build the upstream D22/D221 QEMU research machine in an isolated CI workspace.
# This does not install or replace the system QEMU binary.
readonly REPO_URL="https://github.com/KpwnZ/d22-qemu.git"
readonly PINNED_COMMIT="4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1"
readonly SOURCE_DIR="${RUNNER_TEMP:-/tmp}/asterion-d22-qemu-src"
readonly BUILD_DIR="${RUNNER_TEMP:-/tmp}/asterion-d22-qemu-build"
readonly LOG_DIR="${GITHUB_WORKSPACE:-$PWD}/d22-qemu-logs"

mkdir -p "$LOG_DIR"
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

# Install the two T8015 PMGR windows and the power-domain register model.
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
    apple_pmgr_create(s->soc_base_pa,
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/pmgr"));
    apple_pmgr_create(s->soc_base_pa,
        arm_get_xnu_devicetree_node_by_path(devicetree, "/device-tree/arm-io/pmgr_mini"));"""
if "apple_pmgr_create(s->soc_base_pa" not in machine:
    if marker not in machine:
        raise SystemExit("Could not locate D22 XNU memory initialization point")
    machine = machine.replace(marker, calls, 1)
machine_path.write_text(machine)
PY
echo "Installed and wired both Apple T8015 PMGR windows." | tee -a "$LOG_DIR/local-build-adjustments.txt"


# The fork includes a reference to a display header missing from this revision.
# The display callback is an empty placeholder and the source is not built by meson.
if [[ ! -f "$SOURCE_DIR/include/hw/display/d22-display.h" ]]; then
    sed -i '/#include "hw\/display\/d22-display.h"/d' "$SOURCE_DIR/hw/arm/t8015-idevice.c"
    echo "Removed unused include for missing D22 display stub." | tee "$LOG_DIR/local-build-adjustments.txt"
fi

mkdir -p "$BUILD_DIR"
cd "$BUILD_DIR"

# D22's original fork is based on QEMU 6.1.94. Disable optional host UI and
# integration libraries to make this a deterministic headless build check.
"$SOURCE_DIR/configure" \
    --target-list=aarch64-softmmu \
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

"$QEMU" -device help | tee "$LOG_DIR/devices.txt"
for device in apple.aic apple.s5l-uart apple.t8015-pmgr; do
    if ! grep -Fq "$device" "$LOG_DIR/devices.txt"; then
        echo "The built QEMU binary did not register required Apple device: $device" >&2
        exit 1
    fi
done

echo "Verified D22 machine and Apple AIC, S5L UART and T8015 PMGR device registration."
echo "D22_QEMU_BUILD_SUCCESS"
echo "Binary: $QEMU"
