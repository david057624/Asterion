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
# UART probe at the entry point. This tests the D22 loader and real D22 device-tree handoff;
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

# The D22 reset callback supplies boot_args in x0. Only print the marker
# after reading Revision=2 and Version=2 from guest RAM. UART0 is at
# arm-io base 0x200000000 + reg 0x2e600000 on D22AP (UTXH offset 0x20).
code = [
    0xB9400003,  # ldr w3, [x0]
    0x52800044,  # movz w4, #2
    0x72A00044,  # movk w4, #2, lsl #16
    0x6B04007F,  # cmp w3, w4
    0x54000001,  # b.ne park (patched below)
    # Verify the CPU actually implements UAO. The fork silently skips
    # unknown register accesses, so start the readback register at zero.
    0x52A01005,  # movz w5, #0x80, lsl #16 (PSTATE.UAO)
    0xAA1F03E6,  # mov x6, xzr
    0xD5184285,  # msr UAO, x5
    0xD5384286,  # mrs x6, UAO
    0xD518429F,  # msr UAO, xzr
    0x6B0600BF,  # cmp w5, w6
    0x54000001,  # b.ne park
    0xD2C00041,  # movz x1, #2, lsl #32
    0xF2A5CC01,  # movk x1, #0x2e60, lsl #16
]
for byte in b"ASTERION_D22_GUEST_ENTRY_OK\n":
    code.append(0x52800002 | (byte << 5))  # movz w2, #byte
    code.append(0xB9002022)                # str w2, [x1, #0x20]
for branch in (4, 11):
    code[branch] |= (len(code) - branch) << 5
code.extend([0xD503207F, 0x17FFFFFF])  # park: wfi; b park
payload = struct.pack(f"<{len(code)}I", *code)

segment = struct.pack(
    "<II16sQQQQiiII",
    0x19, 72, b"__TEXT\0",
    vmaddr, segment_size, file_offset, len(payload),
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
image += payload
kernel.write_bytes(image)
ramdisk.write_bytes(bytes(4096))
trustcache.write_bytes(b"\0" * 32)
nvram.write_bytes(b"\0" * 8192)
PY

ram_bytes=3221225472
: > "$LOG"
set +e
timeout --signal=TERM --kill-after=3s 8s "$QEMU" \
    -M "d22-idevice,kernelcache=$KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
    -accel tcg,thread=multi,tb-size=256 \
    -cpu apple-mistral -smp 6 -m 3G \
    -display none -serial "file:$LOG" -monitor none -no-reboot \
    >"$WORK/d22-handoff.stdout" 2>&1
status=$?
set -e

cat "$WORK/d22-handoff.stdout"
cat "$LOG" 2>/dev/null || true

if [[ "$status" -ne 124 && "$status" -ne 137 ]]; then
    echo "D22 handoff smoke exited unexpectedly (status $status)." >&2
    exit 1
fi
if ! grep -Fq "[*] arm_load_macho: done" "$WORK/d22-handoff.stdout"; then
    echo "D22 XNU loader did not complete the synthetic kernel handoff." >&2
    exit 1
fi

echo "ASTERION_D22_SYNTHETIC_KERNEL_HANDOFF_MARKER_SEEN"
if ! grep -Fxq "ASTERION_D22_GUEST_ENTRY_OK" "$LOG"; then
    echo "D22 guest did not confirm boot_args, UAO and UART0 execution." >&2
    exit 1
fi

# A CPU trace at LC_UNIXTHREAD proves kernel entry. A panic remains a
# diagnostic result and is never a claim that iOS reached userspace.
if [[ -n "$REAL_KERNEL" ]]; then
    python3 "$(dirname "$0")/../tools/d22-boot.py" \
        --qemu "$QEMU" --kernel "$REAL_KERNEL" --tree "$DTB" --logs "$WORK"
    if ! grep -Fq "iBoot version: D22-QEMU loader" "$WORK/d22-serial.log"; then
        echo "XNU did not report the D22 loader on UART0." >&2
        exit 1
    fi
    echo "ASTERION_D22_REAL_KERNEL_ENTRY_SEEN"
fi
