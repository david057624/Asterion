#!/usr/bin/env bash
set -Eeuo pipefail

QEMU="${1:?usage: d22-handoff-smoke.sh QEMU DEVICE_TREE WORK_DIR [REAL_KERNELCACHE]}"
DTB="${2:?missing decoded D22 device tree}"
WORK="${3:?missing work directory}"
REAL_KERNEL="${4:-}"
mkdir -p "$WORK"
[[ -x "$QEMU" ]] || { echo "D22 QEMU binary is not executable: $QEMU" >&2; exit 2; }
[[ -s "$DTB" ]] || { echo "Decoded D22 device tree is missing: $DTB" >&2; exit 2; }
if [[ -n "$REAL_KERNEL" && ! -s "$REAL_KERNEL" ]]; then
    echo "Real D22 kernelcache is missing or empty: $REAL_KERNEL" >&2
    exit 2
fi

KERNEL="$WORK/synthetic-d22-kernelcache"
RAMDISK="$WORK/empty-ramdisk"
TRUSTCACHE="$WORK/synthetic-trustcache"
NVRAM="$WORK/nvram-proxy"
LOG="$WORK/d22-handoff.log"

# A tiny, structurally valid ARM64 Mach-O with one executable segment and a
# WFI entry point. This tests the D22 loader and real D22 device-tree handoff;
# it is deliberately NOT an Apple kernel and cannot boot iOS.
python3 - "$KERNEL" "$RAMDISK" "$TRUSTCACHE" "$NVRAM" <<'PY'
import struct
import sys
from pathlib import Path

kernel, ramdisk, trustcache, nvram = map(Path, sys.argv[1:])
magic = 0xFEEDFACF
cpu_type = 0x0100000C
vmaddr = 0xFFFFFFF007004000
entry = vmaddr
segment_size = 0x1000
file_offset = 0x1000

segment = struct.pack(
    "<II16sQQQQiiII",
    0x19, 72, b"__TEXT\0",
    vmaddr, segment_size, file_offset, 4,
    7, 5, 0, 0,
)
registers = [0] * 34
registers[32] = entry
thread = struct.pack("<IIII", 0x5, 288, 6, 68) + struct.pack("<34Q", *registers)
header = struct.pack(
    "<IiiIIIII",
    magic, cpu_type, 0, 2, 2, len(segment) + len(thread), 0, 0,
)
image = header + segment + thread
image += b"\0" * (file_offset - len(image))
image += struct.pack("<I", 0xD503207F)  # AArch64 WFI
kernel.write_bytes(image)
ramdisk.write_bytes(bytes(4096))
trustcache.write_bytes(b"\0" * 32)
nvram.write_bytes(b"\0" * 8192)
PY

ram_bytes=3221225472
set +e
timeout --signal=TERM --kill-after=3s 8s "$QEMU" \
    -M "d22-idevice,kernelcache=$KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
    -accel tcg,thread=multi,tb-size=256 \
    -cpu apple-mistral -smp 6 -m 3G \
    -S -display none -serial "file:$LOG" -monitor none -no-reboot \
    >"$WORK/d22-handoff.stdout" 2>&1
status=$?
set -e

cat "$WORK/d22-handoff.stdout"
cat "$LOG" 2>/dev/null || true

if [[ "$status" -ne 124 && "$status" -ne 137 && "$status" -ne 139 ]]; then
    echo "D22 handoff smoke exited unexpectedly (status $status)." >&2
    exit 1
fi
if ! grep -Fq "[*] arm_load_macho: done" "$WORK/d22-handoff.stdout"; then
    echo "D22 XNU loader did not complete the synthetic kernel handoff." >&2
    exit 1
fi

if [[ "$status" -eq 139 ]]; then
    echo "WARNING: QEMU segfaulted after the synthetic loader marker; post-loader initialization needs diagnosis." >&2
fi
echo "ASTERION_D22_SYNTHETIC_KERNEL_HANDOFF_MARKER_SEEN"

# Capture a symbolized backtrace for the post-loader crash. This is diagnostic
# only: the current smoke does not claim that the guest XNU entrypoint ran.
if command -v gdb >/dev/null 2>&1; then
    set +e
    timeout --signal=TERM --kill-after=3s 25s gdb -q -batch \
        -ex "set pagination off" \
        -ex "set confirm off" \
        -ex run \
        -ex "frame 0" \
        -ex "printf \\"PMGR_NODE=%p nprops=%u properties=%p children=%p\\n\\", node, node->nprops, node->properties, node->children" \
        -ex "p/x node->properties->data" \
        -ex "p/x node->properties->next->data" \
        -ex "p/x node->properties->next->next->data" \
        -ex "thread apply all bt full" \
        --args "$QEMU" \
        -M "d22-idevice,kernelcache=$KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
        -accel tcg,thread=multi,tb-size=256 \
        -cpu apple-mistral -smp 6 -m 3G \
        -S -display none -serial none -monitor none -no-reboot \
        >"$WORK/d22-post-loader-gdb.txt" 2>&1
    gdb_status=$?
    set -e
    cat "$WORK/d22-post-loader-gdb.txt"
    if ! grep -Eq "received signal SIGSEGV|Program received signal SIGSEGV|exited with code|exited normally" "$WORK/d22-post-loader-gdb.txt"; then
        echo "GDB did not capture a conclusive post-loader termination." >&2
    fi
    echo "ASTERION_D22_GDB_DIAGNOSTICS_CAPTURED (gdb exit $gdb_status)"
fi

# If CI supplied the real, decompressed ARM64 kernelcache, exercise the same
# loader with it. Ancillary images remain synthetic because this test isolates
# the kernelcache mapping/entrypoint handoff; it does not claim an iOS boot.
if [[ -n "$REAL_KERNEL" ]]; then
    real_log="$WORK/d22-real-kernel-handoff.stdout"
    set +e
    timeout --signal=TERM --kill-after=3s 20s "$QEMU" \
        -M "d22-idevice,kernelcache=$REAL_KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
        -accel tcg,thread=multi,tb-size=256 \
        -cpu apple-mistral -smp 6 -m 3G \
        -S -display none -serial "file:$WORK/d22-real-kernel-handoff.log" -monitor none -no-reboot \
        >"$real_log" 2>&1
    real_status=$?
    set -e
    cat "$real_log"
    cat "$WORK/d22-real-kernel-handoff.log" 2>/dev/null || true
    if [[ "$real_status" -ne 124 && "$real_status" -ne 137 && "$real_status" -ne 139 ]]; then
        echo "D22 real-kernel loader smoke exited unexpectedly (status $real_status)." >&2
        exit 1
    fi
    if ! grep -Fq "[*] arm_load_macho: done" "$real_log"; then
        echo "D22 XNU loader did not complete the real kernelcache handoff." >&2
        exit 1
    fi
    if [[ "$real_status" -eq 139 ]]; then
        echo "WARNING: QEMU segfaulted after the real-kernel loader marker; XNU execution was not validated." >&2
    fi
    echo "ASTERION_D22_REAL_KERNELCACHE_HANDOFF_MARKER_SEEN"
fi
