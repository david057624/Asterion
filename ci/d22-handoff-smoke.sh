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
# ARMv8.1 LSE/PAN self-test. A success-only WFI executes if LDADD and CASAL
# update memory correctly and both MSR PAN instructions complete. This tests
# the loader and real D22 device tree;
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
# In-memory data at +0x48 is initially zero. On successful atomics and PAN
# toggles we branch to the WFI at +0x40; failures branch to a separate loop.
code = struct.pack("<19I",
    0x10000241,  # adr x1, data (+0x48)
    0x52800020,  # mov w0, #1
    0xb8200022,  # ldadd w0, w2, [x1]
    0xb9400023,  # ldr w3, [x1]
    0x7100047f,  # cmp w3, #1
    0x54000181,  # b.ne fail (+0x44)
    0x35000162,  # cbnz w2, fail
    0x52800024,  # mov w4, #1
    0x528000e5,  # mov w5, #7
    0x88e4fc25,  # casal w4, w5, [x1]
    0xb9400023,  # ldr w3, [x1]
    0x71001c7f,  # cmp w3, #7
    0x540000a1,  # b.ne fail
    0xd500419f,  # msr PAN, #1
    0xd500409f,  # msr PAN, #0
    0x14000001,  # b pass
    0xd503207f,  # pass: wfi
    0x14000000,  # fail: b fail
    0x00000000,  # data: .word 0
)

segment = struct.pack(
    "<II16sQQQQiiII",
    0x19, 72, b"__TEXT\0",
    vmaddr, segment_size, file_offset, len(code),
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
image += code
kernel.write_bytes(image)
ramdisk.write_bytes(bytes(4096))
trustcache.write_bytes(b"\0" * 32)
# An empty NVV3 variable store, not device identity or security data.
# XNU rejects a zero-filled proxy; it needs a correctly-sized bank header.
nvram_header = struct.pack("<III4BII", 0x4e565633, 8192, 1,
                           0x7f, 0, 1, 0, 4096, 4096)
nvram.write_bytes(nvram_header + b"\xff" * (8192 - len(nvram_header)))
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

if [[ "$status" -ne 124 && "$status" -ne 137 ]]; then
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
# The real static D22 device tree has no pmgr_mini. Other compatible trees
# may have a direct child. Either way optional lookup must not abort QEMU.
if ! grep -Eq 'D22: optional pmgr_mini node (not present|mapped)' "$WORK/d22-handoff.stdout"; then
    echo "D22 optional PMGR node was not handled safely." >&2
    exit 1
fi
echo "ASTERION_D22_OPTIONAL_PMGR_LOOKUP_TESTED"


# A separate unpaused run proves the guest executes LSE atomics and MSR PAN.
# The only route to the WFI at +0x40 passes both result checks and PAN toggles.
synthetic_base="$(sed -n 's/^\[\*\] kernel phy base: \(0x[[:xdigit:]]*\)$/\1/p' "$WORK/d22-handoff.stdout")"
[[ "$synthetic_base" =~ ^0x[[:xdigit:]]+$ ]] || {
    echo "Could not identify synthetic guest physical entrypoint." >&2
    exit 1
}
printf -v pass_pc '0x%016x' "$((synthetic_base + 0x40))"
synthetic_trace="$WORK/d22-synthetic-execution.trace"
set +e
timeout --signal=TERM --kill-after=3s 8s "$QEMU" \
    -M "d22-idevice,kernelcache=$KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
    -accel tcg,thread=multi,tb-size=256 \
    -cpu apple-mistral -smp 6 -m 3G \
    -display none -serial none -monitor none -no-reboot \
    -d in_asm -dfilter "${synthetic_base}+0x1000" -D "$synthetic_trace" \
    >"$WORK/d22-synthetic-execution.stdout" 2>&1
synthetic_status=$?
set -e
cat "$WORK/d22-synthetic-execution.stdout"
if [[ "$synthetic_status" -ne 124 && "$synthetic_status" -ne 137 ]] ||
   ! grep -Fiq "${pass_pc}:" "$synthetic_trace"; then
    echo "D22 LSE/PAN execution regression: guest did not reach the success WFI." >&2
    cat "$synthetic_trace" || true
    exit 1
fi
echo "ASTERION_D22_LSE_ATOMICS_EXECUTED"
echo "ASTERION_D22_PAN_INSTRUCTIONS_EXECUTED"


# Capture a symbolized backtrace for the post-loader crash. This is diagnostic
# only: the current smoke does not claim that the guest XNU entrypoint ran.
if command -v gdb >/dev/null 2>&1; then
    set +e
    timeout --signal=TERM --kill-after=3s 25s gdb -q -batch \
        -ex "set pagination off" \
        -ex "set confirm off" \
        -ex run \
        -ex "frame 0" \
        -ex 'printf "PMGR_NODE=%p nprops=%u properties=%p children=%p\n", node, node->nprops, node->properties, node->children' \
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
    if [[ "$real_status" -ne 124 && "$real_status" -ne 137 ]]; then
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

    # Unlike the paused loader check, this is a bounded guest execution run.
    # A timeout is not a boot success. Preserve translated blocks, exceptions,
    # and serial output for diagnosing the next real XNU boot blocker.
    execution_trace="$WORK/d22-real-kernel-execution.trace"
    execution_log="$WORK/d22-real-kernel-execution.stdout"
    set +e
    (
        # Cap each diagnostic file at 64 MiB on the Ubuntu CI runner.
        ulimit -f 65536
        timeout --signal=TERM --kill-after=3s 15s "$QEMU" \
            -M "d22-idevice,kernelcache=$REAL_KERNEL,devicetree=$DTB,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=serial=3,ram-size=$ram_bytes" \
            -accel tcg,thread=multi,tb-size=256 \
            -cpu apple-mistral -smp 6 -m 3G \
            -display none -serial "file:$WORK/d22-real-kernel-execution.serial" -monitor none -no-reboot \
            -d in_asm,int,guest_errors,unimp -D "$execution_trace" \
            >"$execution_log" 2>&1
    )
    execution_status=$?
    set -e
    cat "$execution_log"
    echo "D22 genuine XNU execution exit: $execution_status (timeout is not a boot)"
    if [[ -s "$WORK/d22-real-kernel-execution.serial" ]]; then
        echo "D22 genuine guest serial (last 80 lines):"
        tail -n 80 "$WORK/d22-real-kernel-execution.serial"
        echo "ASTERION_D22_REAL_KERNEL_SERIAL_OBSERVED"
    else
        echo "D22 genuine guest serial is still empty."
    fi

    # Match the Mach-O entrypoint mapped into guest physical memory, rather
    # than interpreting the host's loader marker as guest execution.
    python3 - "$execution_log" "$execution_trace" <<'PYTHON'
import re
import sys
from pathlib import Path

host = Path(sys.argv[1]).read_text(errors="replace")
trace = Path(sys.argv[2]).read_text(errors="replace")
low = re.search(r"arm_load_macho: low: (0x[0-9a-f]+)", host)
entry = re.search(r"pc = (0x[0-9a-f]+)", host)
base = re.search(r"kernel phy base: (0x[0-9a-f]+)", host)
if not all((low, entry, base)):
    raise SystemExit("Cannot identify mapped guest entrypoint")
pc = int(base[1], 16) + int(entry[1], 16) - int(low[1], 16)
if not re.search(rf"(?mi)^0x0*{pc:x}:", trace):
    raise SystemExit("Genuine XNU entrypoint was not observed in translated code")
print(f"ASTERION_D22_REAL_KERNEL_ENTRY_OBSERVED pc=0x{pc:x}")
if "Taking exception" in trace:
    exception = trace[trace.index("Taking exception"):].splitlines()[:5]
    print("First reported exception:\n" + "\n".join(exception))
PYTHON
    if [[ "$execution_status" -ne 124 && "$execution_status" -ne 137 ]]; then
        echo "D22 execution stopped unexpectedly (exit $execution_status)." >&2
        exit 1
    fi
    # On the pinned iOS 16.5 kernel this line is emitted only after the
    # early NVRAM handler initializes. Require it to catch NVRAM regressions.
    if ! grep -Fq "Darwin Image4 Validator Version" "$WORK/d22-real-kernel-execution.serial"; then
        echo "D22 did not reach Image4 initialization after NVRAM bring-up." >&2
        exit 1
    fi
    echo "ASTERION_D22_IMAGE4_INIT_OBSERVED"
    echo "D22 execution diagnostics captured; iOS userspace NOT verified."

fi
