#!/usr/bin/env bash
set -Eeuo pipefail

HAKIOS_URL="https://github.com/oosexgang/hakios-xnu-kernel.git"
HAKIOS_REV="63fc2b4633bac3af8e57dadab9f5a8d4cb940438"
IPSW_URL="https://updates.cdn-apple.com/2023SpringFCS/fullrestores/032-85130/6AB0D10A-8AF9-4F6C-8CF5-A1B315CABE88/iPhone10,3,iPhone10,6_16.5_20F66_Restore.ipsw"
IPSW_SHA256="c1091c401f67e3aa7cdfeb2cc19e6c79be3c957aae4e097a019e9ccea07d52f2"
IPSW_SIZE="6165698198"

WORK_ROOT="$RUNNER_TEMP/asterion-ios-boot"
HAKIOS_DIR="$WORK_ROOT/hakios"
IPSW="$WORK_ROOT/iPhone10,3,iPhone10,6_16.5_20F66_Restore.ipsw"
ARTIFACT_DIR="$GITHUB_WORKSPACE/boot-logs"
QEMU_PID=""

mkdir -p "$WORK_ROOT" "$ARTIFACT_DIR"
cleanup() {
    if [[ -n "$QEMU_PID" ]] && kill -0 "$QEMU_PID" 2>/dev/null; then
        pkill -TERM -f '[q]emu-system-aarch64' 2>/dev/null || true
        kill "$QEMU_PID" 2>/dev/null || true
        wait "$QEMU_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT

cd "$WORK_ROOT"
echo "== Clone the pinned HakiOS source =="
git clone --no-checkout "$HAKIOS_URL" "$HAKIOS_DIR"
git -C "$HAKIOS_DIR" fetch --depth 1 origin "$HAKIOS_REV"
git -C "$HAKIOS_DIR" checkout --detach FETCH_HEAD
test "$(git -C "$HAKIOS_DIR" rev-parse HEAD)" = "$HAKIOS_REV"

cd "$HAKIOS_DIR"
# Exercise the same multi-vCPU, multi-threaded TCG profile used by the Windows launcher.
python3 - <<'PY'
from pathlib import Path
p = Path("qemu/run.sh")
s = p.read_text()
base = "-accel tcg,tb-size=${QEMU_TB_MB:-384}"
legacy = base + ",thread=multi"
optimized = "-accel tcg,tb-size=${QEMU_TB_MB:-384},thread=multi"
if optimized not in s:
    if legacy in s:
        s = s.replace(legacy, optimized, 1)
    elif base in s:
        s = s.replace(base, optimized, 1)
    else:
        raise SystemExit("Could not locate QEMU TCG accelerator option in " + str(p))
p.write_text(s)
if optimized not in p.read_text():
    raise SystemExit("Optimized TCG configuration verification failed.")
PY
# Keep HakiOS's touch swipe, then use its documented notification as a fallback
# in case the virtual touch device does not dismiss the first-boot lock screen.
cp userland/rc.jobs.unlock userland/rc.jobs.asterion
printf '\n# Fallback for QEMU: ask SpringBoard to dismiss the lock screen.\n/redwood/bin/rwtouch wait 50 notify com.hakios.unlock &\n' >> userland/rc.jobs.asterion
# Ubuntu may provide 7zz; HakiOS sysimage/unpack.sh requires the legacy 7z command.
if ! command -v 7z >/dev/null 2>&1 && command -v 7zz >/dev/null 2>&1; then
    sudo ln -sf "$(command -v 7zz)" /usr/local/bin/7z
fi
mkdir -p logs
echo "== Verify build prerequisites =="
make doctor 2>&1 | tee "$ARTIFACT_DIR/doctor.log"
free_kb="$(df -Pk "$WORK_ROOT" | awk 'NR == 2 {print $4}')"
if [[ -z "$free_kb" || "$free_kb" -lt 12582912 ]]; then
    echo "Not enough free space for the iOS image extraction." >&2
    exit 1
fi

echo "== Download the iPhone X iOS 16.5 (20F66) IPSW from Apple's CDN =="
curl --fail --location --retry 5 --retry-all-errors --retry-delay 5 \
    "$IPSW_URL" --output "$IPSW"
actual_size="$(stat -c %s "$IPSW")"
[[ "$actual_size" = "$IPSW_SIZE" ]] || {
    echo "IPSW size mismatch: got $actual_size, expected $IPSW_SIZE" >&2
    exit 1
}
echo "$IPSW_SHA256  $IPSW" | sha256sum --check -

echo "== Extract the Darwin 16.5 system files =="
sysimage/unpack.sh "$IPSW" 2>&1 | tee "$ARTIFACT_DIR/unpack.log"
for marker in sysimage/.done-rootfs sysimage/.done-cryptex sysimage/.done-cryptex-app; do
    test -f "$marker" || { echo "HakiOS unpack marker missing: $marker" >&2; exit 1; }
done
test -s sysimage/DeviceTree.d22ap.im4p
for directory in sysimage/rootfs sysimage/cryptex sysimage/cryptex-app; do
    test -d "$directory" || { echo "HakiOS output directory missing: $directory" >&2; exit 1; }
done
rm -f "$IPSW"

echo "== Build the APFS root and system images =="
PREBUILT=1 REST=1 RC_JOBS=rc.jobs.asterion userland/build.sh 2>&1 | tee "$ARTIFACT_DIR/userland.log"
test -s userland/root.apfs
test -s userland/system.apfs

echo "== Build the per-device loader =="
xnuloader/mkidentity.sh sysimage/DeviceTree.d22ap.im4p 2>&1 | tee "$ARTIFACT_DIR/identity.log"

echo "== Decode and inventory the actual iPhone X device tree =="
DT_PAYLOAD="$ARTIFACT_DIR/device-tree.d22ap.lzfse"
APPLE_DT="$ARTIFACT_DIR/device-tree.d22ap.bin"
python3 xnuloader/im4p.py sysimage/DeviceTree.d22ap.im4p "$DT_PAYLOAD"
if command -v lzfse >/dev/null 2>&1; then
    lzfse -decode -i "$DT_PAYLOAD" -o "$APPLE_DT"
elif python3 -c 'import lzfse' 2>/dev/null; then
    python3 -c 'import lzfse,sys; open(sys.argv[2],"wb").write(lzfse.decompress(open(sys.argv[1],"rb").read()))' "$DT_PAYLOAD" "$APPLE_DT"
elif [[ -x xnu-deps/host/bin/lzfse ]]; then
    xnu-deps/host/bin/lzfse -decode -i "$DT_PAYLOAD" -o "$APPLE_DT"
else
    echo "No usable LZFSE decoder was available after HakiOS identity preparation." >&2
    exit 1
fi
test -s "$APPLE_DT"
(
    cd "$GITHUB_WORKSPACE"
    cargo run --manifest-path tools/a11-dtb-inspect/Cargo.toml --release --bin a11-dtb-inspect -- "$APPLE_DT"
) > "$ARTIFACT_DIR/a11-device-tree.json"
test -s "$ARTIFACT_DIR/a11-device-tree.json"
echo "D22 device-tree inventory saved to $ARTIFACT_DIR/a11-device-tree.json"

make loader 2>&1 | tee "$ARTIFACT_DIR/loader.log"
test -s xnuloader/loader.efi

echo "== Boot Darwin in headless QEMU =="
ASTERION_VCPUS="$(nproc)"
(( ASTERION_VCPUS > 4 )) && ASTERION_VCPUS=4
(( ASTERION_VCPUS < 4 )) && ASTERION_VCPUS=4
echo "QEMU profile: ${ASTERION_VCPUS} vCPUs, 384 MiB TCG translation cache"
QEMU_SMP="$ASTERION_VCPUS" CMDLINE="cpus=$ASTERION_VCPUS" QEMU_TCG_THREAD=multi QEMU_RAM_GB=7 QEMU_NET=1 qemu/run-darwin.sh 1200 -display none \
    > "$ARTIFACT_DIR/qemu.log" 2>&1 &
QEMU_PID=$!

echo "== Wait for SpringBoard and WindowServer to initialise =="
boot_deadline=$((SECONDS + 600))
springboard_seen=0
windowserver_seen=0
while (( SECONDS < boot_deadline )); do
    if grep -Eqi 'Successfully spawned SpringBoard\[[0-9]+\]' "$ARTIFACT_DIR/qemu.log"; then
        springboard_seen=1
    fi
    if grep -Eqi 'StartWindowServer: main display info:.*1125x2436' "$ARTIFACT_DIR/qemu.log"; then
        windowserver_seen=1
    fi
    if (( springboard_seen && windowserver_seen )); then
        break
    fi
    if ! kill -0 "$QEMU_PID" 2>/dev/null; then
        break
    fi
    sleep 5
done
if (( ! springboard_seen || ! windowserver_seen )); then
    echo "SpringBoard or the iPhone-sized WindowServer display did not initialise." >&2
    tail -n 180 "$ARTIFACT_DIR/qemu.log" >&2 || true
    exit 1
fi

echo "SpringBoard and the 1125x2436 WindowServer display are running."
echo "Allowing up to 9 minutes for SpringBoard to finish its first launch and draw the lock/home interface."
echo "The Apple logo is only an intermediate boot screen and does not count as success."
ui_deadline=$((SECONDS + 540))
sample=0
last_visible_pixels=0
last_average_luma=0
while (( SECONDS < ui_deadline )); do
    if ! kill -0 "$QEMU_PID" 2>/dev/null; then
        echo "QEMU exited before the iOS interface finished starting." >&2
        break
    fi

    qemu/screendump.sh "$ARTIFACT_DIR/qemu-screen.png" \
        > "$ARTIFACT_DIR/screendump.log" 2>&1 || {
        echo "Guest screen capture failed; retrying..."
        sleep 15
        continue
    }

    sample=$((sample + 1))
    stats="$(python3 - "$ARTIFACT_DIR/qemu-screen.png" <<'PY'
from PIL import Image
import sys
image = Image.open(sys.argv[1]).convert("L").resize((225, 487))
pixels = list(image.getdata())
visible = sum(pixel > 18 for pixel in pixels)
average = sum(pixels) / len(pixels)
print(visible, f"{average:.2f}")
PY
)"
    read -r last_visible_pixels last_average_luma <<< "$stats"
    echo "UI sample $sample at +$((sample * 60))s: $last_visible_pixels visible pixels, average luminance $last_average_luma"

    # Keep periodic screen captures so a stalled boot can be diagnosed after the run.
    cp "$ARTIFACT_DIR/qemu-screen.png" "$ARTIFACT_DIR/qemu-screen-sample-$sample.png"
    sleep 60
done

# The Apple boot logo alone is a small bright region (~1,200 pixels after downsampling).
# A usable iOS lock/home interface should draw a substantially larger amount of content.
qemu/screendump.sh "$ARTIFACT_DIR/qemu-screen.png" > "$ARTIFACT_DIR/screendump-final.log" 2>&1
stats="$(python3 - "$ARTIFACT_DIR/qemu-screen.png" <<'PY'
from PIL import Image
import sys
image = Image.open(sys.argv[1]).convert("L").resize((225, 487))
pixels = list(image.getdata())
visible = sum(pixel > 18 for pixel in pixels)
average = sum(pixels) / len(pixels)
print(visible, f"{average:.2f}")
PY
)"
read -r last_visible_pixels last_average_luma <<< "$stats"
echo "Final UI screen: $last_visible_pixels visible pixels, average luminance $last_average_luma"
if [[ "$last_visible_pixels" -lt 2000 ]]; then
    echo "SpringBoard and WindowServer started, but the guest never advanced beyond a sparse boot screen." >&2
    echo "Last QEMU output:" >&2
    tail -n 240 "$ARTIFACT_DIR/qemu.log" >&2 || true
    exit 1
fi
cp "$ARTIFACT_DIR/qemu-screen.png" "$ARTIFACT_DIR/qemu-screen-visible.png"
screen_size="$(stat -c %s "$ARTIFACT_DIR/qemu-screen.png")"
echo "Guest framebuffer contains a full iOS interface, beyond the Apple boot logo."
echo "ASTERION_IOS_16_5_QEMU_BOOT_SMOKE_SUCCESS"
echo "Screenshot: $ARTIFACT_DIR/qemu-screen.png ($screen_size bytes)"
