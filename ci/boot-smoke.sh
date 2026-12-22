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
PREBUILT=1 REST=1 userland/build.sh 2>&1 | tee "$ARTIFACT_DIR/userland.log"
test -s userland/root.apfs
test -s userland/system.apfs

echo "== Build the per-device loader =="
xnuloader/mkidentity.sh sysimage/DeviceTree.d22ap.im4p 2>&1 | tee "$ARTIFACT_DIR/identity.log"
make loader 2>&1 | tee "$ARTIFACT_DIR/loader.log"
test -s xnuloader/loader.efi

echo "== Boot Darwin in headless QEMU =="
QEMU_RAM_GB=7 QEMU_NET=1 qemu/run-darwin.sh 1200 -display none \
    > "$ARTIFACT_DIR/qemu.log" 2>&1 &
QEMU_PID=$!

deadline=$((SECONDS + 1050))
springboard_seen=0
while (( SECONDS < deadline )); do
    if grep -Eqi '(SpringBoard|com\.apple\.SpringBoard).*(spawned|started|running|pid)|(spawned|started|running).*(SpringBoard|com\.apple\.SpringBoard)' "$ARTIFACT_DIR/qemu.log"; then
        springboard_seen=1
        break
    fi
    if ! kill -0 "$QEMU_PID" 2>/dev/null; then
        break
    fi
    sleep 10
done

if [[ "$springboard_seen" -ne 1 ]]; then
    echo "The boot test did not observe SpringBoard starting. Last QEMU output:" >&2
    tail -n 160 "$ARTIFACT_DIR/qemu.log" >&2 || true
    exit 1
fi

echo "SpringBoard startup observed; allowing the display to settle..."
sleep 30
qemu/screendump.sh "$ARTIFACT_DIR/qemu-screen.png"
screen_size="$(stat -c %s "$ARTIFACT_DIR/qemu-screen.png")"
if [[ "$screen_size" -lt 10000 ]]; then
    echo "Guest screenshot is unexpectedly small ($screen_size bytes)." >&2
    exit 1
fi

echo "ASTERION_IOS_16_5_QEMU_BOOT_SMOKE_SUCCESS"
echo "Screenshot: $ARTIFACT_DIR/qemu-screen.png ($screen_size bytes)"
