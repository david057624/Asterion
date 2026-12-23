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

# Apply Asterion's GPL-3.0-or-later AIC v1 implementation only to the
# disposable upstream source checkout used by this build. The main Asterion
# repository keeps the replacement as a patch file, not a bundled QEMU fork.
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-aic-v2.c" \
    "$SOURCE_DIR/hw/arm/apple-aic.c"
install -m 0644 "$GITHUB_WORKSPACE/patches/d22-qemu/apple-aic-v2.h" \
    "$SOURCE_DIR/include/hw/arm/apple-aic.h"

python3 - "$SOURCE_DIR/hw/arm/t8015-idevice.c" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
source = path.read_text()
old = """    memory_region_add_subregion_overlap(
        get_system_memory(), aic->mapping_base, aic->chip.iomem, 0);
"""
new = old + """    memory_region_add_subregion_overlap(
        get_system_memory(), aic->event_mapping_base,
        aic->chip.event_iomem, 0);
"""
if old not in source:
    raise SystemExit("Could not locate the D22 AIC core-window mapping")
if "aic->event_mapping_base" not in source:
    source = source.replace(old, new, 1)
path.write_text(source)
PY
echo "Applied Asterion Apple AIC v2 core/event-window patch." | tee -a "$LOG_DIR/local-build-adjustments.txt"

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

echo "D22_QEMU_BUILD_SUCCESS"
echo "Binary: $QEMU"
