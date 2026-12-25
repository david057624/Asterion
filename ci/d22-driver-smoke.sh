#!/usr/bin/env bash
set -Eeuo pipefail
QEMU="${1:?usage: d22-driver-smoke.sh QEMU DEVICE_TREE WORK_DIR REAL_KERNELCACHE}"
DTB="${2:?missing decoded D22 device tree}"
WORK="${3:?missing work directory from d22-handoff-smoke.sh}"
KERNEL="${4:?missing real kernelcache}"
[[ -x "$QEMU" && -s "$DTB" && -s "$KERNEL" ]] || exit 2
for input in empty-ramdisk synthetic-trustcache nvram-proxy; do
    [[ -s "$WORK/$input" ]] || { echo "Missing handoff fixture: $input" >&2; exit 2; }
done
REPO="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

# Boot a tiny synthetic guest that checks real PMGR state transitions on
# the UART0 and SPMI registers from the pinned D22's ps-regs/devices tables.
# The success WFI is a separate basic block reached only after both tests.
python3 - "$WORK/d22-pmgr-mmio-kernel" "$WORK/d22-pmgr-pass-offset" <<'PY'
import struct
import sys
from pathlib import Path

code = []
branches = []

def emit(*instructions):
    code.extend(instructions)

def assert_equal(expected):
    emit(0x7100005f | (expected << 10))  # cmp w2, #expected
    branches.append(len(code))
    emit(0x54000001)  # b.ne fail; immediate is fixed below

def test_window(address):
    # movz/movk x1, address; ldr w2, [x1]; ubfx w2,w2,#0,#8
    emit(0xd2800001 | ((address & 0xffff) << 5),
         0xf2a00001 | (((address >> 16) & 0xffff) << 5),
         0xf2c00001 | (((address >> 32) & 0xffff) << 5),
         0xb9400022, 0x53001c42)
    assert_equal(0xff)  # reset target/actual both active
    emit(0x52800083, 0xb9000023, 0xb9400022, 0x53001c42)
    assert_equal(0x44)  # clock-gate request: actual follows target
    emit(0x528001e3, 0xb9000023, 0xb9400022, 0x53001c42)
    assert_equal(0xff)  # restore active state

test_window(0x2320801e8)  # UART0, window 0
test_window(0x235280058)  # SPMI, window 1

# The real T8015 driver polls this specific unlisted power-state register
# after writing target 0xf. Reset remains off; actual follows target.
address = 0x232080240
emit(0xd2800001 | ((address & 0xffff) << 5),
     0xf2a00001 | (((address >> 16) & 0xffff) << 5),
     0xf2c00001 | (((address >> 32) & 0xffff) << 5),
     0xb9400022, 0x53001c42)
assert_equal(0)
emit(0x528001e3, 0xb9000023, 0xb9400022, 0x53001c42)
assert_equal(0xff)
emit(0x52800083, 0xb9000023, 0xb9400022, 0x53001c42)
assert_equal(0x44)
emit(0xb900003f, 0xb9400022, 0x53001c42)
assert_equal(0)

def test_bridge(address):
    emit(0xd2800001 | ((address & 0xffff) << 5),
         0xf2a00001 | (((address >> 16) & 0xffff) << 5),
         0xf2c00001 | (((address >> 32) & 0xffff) << 5),
         0xb9400022)
    assert_equal(0)
    emit(0x52800b43, 0xb9000023, 0xb9400022)  # write 0x5a/read back
    assert_equal(0x5a)
    emit(0xb900003f, 0xb9400022)  # restore reset-zero word
    assert_equal(0)

test_bridge(0x21c000000)  # bridge 0, reg tuple 19
test_bridge(0x226000000)  # bridge 12, reg tuple 31
test_bridge(0x22b008104)  # optional bridge 11, exact later real XNU write address
test_bridge(0x60c000000)  # bridge 10, high identity-mapped arm-io range
test_bridge(0x208e70048) # exact guest-physical address from real XNU fault; auxiliary tuple 6

# Real XNU uses a 64-bit register-offset LDR here (0xf8734900).
# Test a distinct high word and coherent 32-bit aliases before reset.
emit(0xd2800b43, 0xf2c014a3, 0xf9000023, 0xf9400022,
     0xeb03005f)  # movz x3,#0x5a; movk x3,#0xa5,lsl #32; str/ldr x; cmp
branches.append(len(code))
emit(0x54000001)
emit(0xb9400022)
assert_equal(0x5a)
emit(0xb9400422)
assert_equal(0xa5)
emit(0xf900003f, 0xf9400022, 0xf100005f)
branches.append(len(code))
emit(0x54000001)
# CPU0's genuine CoreSight LAR fault was 0x208010fb0. Each software
# lock exposes LSR bit0 (exists) and bit1 (locked). Test the real key,
# wrong-key relock, read-only status and isolation across components/CPUs.
def select_lock(address):
    emit(0xd2800001 | ((address & 0xffff) << 5),
         0xf2a00001 | (((address >> 16) & 0xffff) << 5),
         0xf2c00001 | (((address >> 32) & 0xffff) << 5))

def test_coresight_lock(address, independent):
    select_lock(address)
    emit(0xb9400422)  # ldr w2, [x1, #4] (LSR)
    assert_equal(3)   # lock exists, locked
    emit(0x5299caa3, 0x72b8b583, 0xb9000023, 0xb9400422)
    assert_equal(1)   # LAR key 0xc5acce55 unlocks this only
    emit(0xb900043f, 0xb9400422)  # LSR itself is read-only
    assert_equal(1)
    select_lock(independent)
    emit(0xb9400422)
    assert_equal(3)   # unrelated component/CPU stayed locked
    select_lock(address)
    emit(0xb900003f, 0xb9400422)  # write zero to LAR relocks
    assert_equal(3)

test_coresight_lock(0x208010fb0, 0x208030fb0)
test_coresight_lock(0x208030fb0, 0x208110fb0)
test_coresight_lock(0x208110fb0, 0x208530fb0)
test_coresight_lock(0x208530fb0, 0x208010fb0)

# Real #348 multicore XNU loads three 64-bit CPMU snapshots per core
# (GPA 0x208030200 in CI; a different core in the local actual restore).
# No Apple counting engine exists yet: these exact snapshots are inactive.
for cpu in range(6):
    select_lock(0x208030200 + cpu * 0x100000)
    for read in (0xf9400022, 0xf9400422, 0xf9400822):  # LDR X2 at 0, 8, 16
        emit(read, 0xf100005f)  # cmp x2, #0
        branches.append(len(code))
        emit(0x54000001)

emit(0x14000001)        # branch to a distinct success block
passed = len(code)
emit(0xd503207f)        # success: WFI
failed = len(code)
emit(0x14000000)        # failure: loop
for index in branches:
    code[index] |= (failed - index) << 5
payload = struct.pack(f"<{len(code)}I", *code)
entry = 0xfffffff007004000
segment = struct.pack("<II16sQQQQiiII", 0x19, 72, b"__TEXT",
                      entry, 0x1000, 0x1000, len(payload), 7, 5, 0, 0)
registers = [0] * 34
registers[32] = entry
thread = struct.pack("<IIII", 5, 288, 6, 68) + struct.pack("<34Q", *registers)
header = struct.pack("<IiiIIIII", 0xfeedfacf, 0x0100000c, 0, 2, 2,
                     len(segment) + len(thread), 0, 0)
image = header + segment + thread
image += bytes(0x1000 - len(image)) + payload
Path(sys.argv[1]).write_bytes(image)
Path(sys.argv[2]).write_text(str(passed * 4))
PY
set +e
timeout --signal=TERM --kill-after=3s 8s "$QEMU" \
    -M "d22-idevice,kernelcache=$WORK/d22-pmgr-mmio-kernel,devicetree=$DTB,ramdisk=$WORK/empty-ramdisk,trustcache=$WORK/synthetic-trustcache,nvram=$WORK/nvram-proxy,bootargs=serial=3,ram-size=3221225472" \
    -accel tcg,thread=multi,tb-size=256 -cpu apple-mistral -smp 6 -m 3G \
    -display none -serial none -monitor none -no-reboot \
    -d in_asm -dfilter 0x47004000+0x1000 -D "$WORK/d22-pmgr-mmio.trace" \
    >"$WORK/d22-pmgr-mmio.stdout" 2>&1
pmgr_status=$?
set -e
cat "$WORK/d22-pmgr-mmio.stdout"
base="$(sed -n 's/^\[\*\] kernel phy base: \(0x[[:xdigit:]]*\)$/\1/p' "$WORK/d22-pmgr-mmio.stdout")"
[[ "$base" == 0x47004000 ]] || { echo "Unexpected PMGR test entry: $base" >&2; exit 1; }
printf -v pass_pc '0x%016x' "$((base + $(cat "$WORK/d22-pmgr-pass-offset")))"
if [[ "$pmgr_status" -ne 124 && "$pmgr_status" -ne 137 ]] ||
   ! grep -Fqi "${pass_pc}:" "$WORK/d22-pmgr-mmio.trace"; then
    echo "D22 PMGR two-window read/write regression failed" >&2
    cat "$WORK/d22-pmgr-mmio.trace" || true
    exit 1
fi
echo "ASTERION_D22_PMGR_TWO_WINDOWS_TESTED"
echo "ASTERION_D22_PMGR_BRIDGE_MMIO_TESTED"
echo "ASTERION_D22_PMGR_OPTIONAL_BRIDGE_TESTED"
echo "ASTERION_D22_PMGR_HIGH_BUS_RANGE_TESTED"
echo "ASTERION_D22_PMGR_AUX_MMIO_TESTED"
echo "ASTERION_D22_PMGR_AUX_64BIT_TESTED"
echo "ASTERION_D22_PMGR_AUX_POWER_STATE_TESTED"
echo "ASTERION_D22_CORESIGHT_LOCK_PAIRS_TESTED"
echo "ASTERION_D22_CORESIGHT_INACTIVE_PMC_READS_TESTED"

DEV_DTB="$WORK/d22-virtual-nonce.dtb"
python3 "$REPO/tools/d22-virtual-boot-context.py" "$DTB" --output "$DEV_DTB" --virtual-bridges --virtual-fixed-opp
cp "$WORK/nvram-proxy" "$WORK/d22-virtual-nonce.nvram"

# An explicit DEVELOPMENT direct-kernel run: no signed boot context, no
# real ramdisk/trustcache, no claim of successful iOS or userspace boot.
# The normal static-DT test remains separate and unmodified.
set +e
(
    ulimit -f 65536
    python3 "$REPO/tools/d22-qmp-diagnostic.py" \
        --serial "$WORK/d22-driver-execution.serial" \
        --host-log "$WORK/d22-driver-execution.stdout" --seconds 90 -- "$QEMU" \
        -M "d22-idevice,kernelcache=$KERNEL,devicetree=$DEV_DTB,ramdisk=$WORK/empty-ramdisk,trustcache=$WORK/synthetic-trustcache,nvram=$WORK/d22-virtual-nonce.nvram,bootargs=serial=3,ram-size=3221225472" \
        -accel tcg,thread=multi,tb-size=256 -cpu apple-mistral -smp 6 -m 3G \
        -display none -serial "file:$WORK/d22-driver-execution.serial" -monitor none -no-reboot \
        -d guest_errors,unimp -D "$WORK/d22-driver-execution.trace"
)
status=$?
set -e
cat "$WORK/d22-driver-execution.stdout"
serial="$WORK/d22-driver-execution.serial"
if [[ -s "$serial" ]]; then
    echo "D22 development driver serial output (last 120 lines):"
    tail -n 120 "$serial"
fi
if [[ "$status" -ne 124 && "$status" -ne 137 ]]; then
    echo "D22 development guest exited unexpectedly: $status" >&2
    exit 1
fi
# These are observed start messages from real Apple drivers, not synthetic
# test markers injected into XNU and not proof of full device functionality.
grep -Fq 'AppleInterruptController::start' "$serial" ||
    { echo "D22 AIC driver start not observed" >&2; exit 1; }
grep -Fq 'ApplePMGR: Starting AppleT8015PMGR' "$serial" ||
    { echo "D22 PMGR driver start not observed" >&2; exit 1; }
if grep -Fq 'AMFI: No PMGR?' "$serial"; then
    echo "D22 PMGR started, but AMFI still could not find the service; registration is not verified." >&2
fi
echo "ASTERION_D22_AIC_PMGR_DRIVER_START_OBSERVED"
# The PMGR platform function depends on the MCC driver; the mapped MCC
# register aperture is currently a RAM-backed placeholder, not a full model.
if grep -Fq "AppleT8015MemCacheController::start: finished" "$serial"; then
    echo "ASTERION_D22_MCC_DRIVER_START_FINISHED"
else
    echo "D22 memory-cache controller driver completion not observed." >&2
    exit 1
fi
if grep -Fq '_optionalBridges & (0x1 << i)' "$serial"; then
    echo "D22 virtual bridge initialization did not clear the prior missing-property assertion." >&2
    exit 1
fi
if grep -Eq 'voltage-states(1|5) not found' "$serial"; then
    echo "D22 virtual fixed CPU operating-point initialization regressed." >&2
    exit 1
fi
grep -Fq 'ApplePMGR: mcx-fast-pcpu-frequency set to 1500 MHz' "$serial" ||
    { echo "D22 fixed CPU period was not decoded as 1500 MHz" >&2; exit 1; }
echo "ASTERION_D22_PMGR_FIXED_CLOCK_DECODED"
echo "Development guest probe completed; iOS userspace NOT verified."
