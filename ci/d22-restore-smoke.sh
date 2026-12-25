#!/usr/bin/env bash
set -Eeuo pipefail

QEMU="${1:?usage: d22-restore-smoke.sh QEMU DTB KERNEL PREPARED_INPUTS LOG_DIR [EXPECTED_REPORT]}"
DTB="${2:?missing decoded D22 device tree}"
KERNEL="${3:?missing genuine D22 kernelcache}"
PREPARED="${4:?missing verified restore inputs directory}"
LOG="${5:?missing diagnostics directory}"
REFERENCE="${6:-$PREPARED/restore-inputs.json}"
SEC="${D22_RESTORE_SECONDS:-180}"
[[ "$SEC" =~ ^[0-9]+$ ]] && (( SEC >= 10 && SEC <= 600 )) ||
    { echo "D22_RESTORE_SECONDS must be 10..600" >&2; exit 2; }
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO="${ASTERION_ROOT:-$(cd -- "$HERE/.." && pwd)}"
REPORT_TOOL="$REPO/tools/d22-restore-report.py"
# Permit running the isolated draft without changing repo files.
[[ -f "$REPORT_TOOL" ]] || REPORT_TOOL="$HERE/d22-restore-report.py"

QEMU="$(realpath -e "$QEMU")"
DTB="$(realpath -e "$DTB")"
KERNEL="$(realpath -e "$KERNEL")"
PREPARED="$(realpath -e "$PREPARED")"
REFERENCE="$(realpath -e "$REFERENCE")"
LOG="$(realpath -m "$LOG")"
[[ -x "$QEMU" && -s "$DTB" && -s "$KERNEL" ]] || exit 2
for path in "$QEMU" "$DTB" "$KERNEL" "$PREPARED" "$LOG"; do
    [[ "$path" != *,* && "$path" != *$'\n'* ]] ||
        { echo "QEMU property path contains unsupported comma/newline" >&2; exit 2; }
done
[[ ! -e "$LOG" ]] || { echo "Use a fresh diagnostics directory: $LOG" >&2; exit 2; }
# Raw firmware must never live inside the uploadable diagnostic directory.
case "$PREPARED/" in "$LOG/"*) echo "Prepared firmware cannot be inside log directory" >&2; exit 2;; esac
case "$LOG/" in "$PREPARED/"*) echo "Logs cannot be inside prepared firmware directory" >&2; exit 2;; esac
mkdir -p "$LOG"
scratch="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/d22-restore-inputs.XXXXXXXX")"
trap 'rm -rf -- "$scratch"' EXIT

# Recheck every prepared payload against the reference report from the
# full-IPSW SHA256-verified firmware job; no synthetic ancillary images.
python3 -B - "$PREPARED" "$REFERENCE" "$scratch/nvram-proxy" <<'PY'
from pathlib import Path
import hashlib, json, struct, sys
prepared, reference, nvram = map(Path, sys.argv[1:])
actual = json.loads((prepared / "restore-inputs.json").read_text())
expected = json.loads(reference.read_text())
if actual != expected:
    raise SystemExit("Prepared restore report differs from reference metadata")
if actual.get("build") != "20F66" or actual.get("device_class") not in ("d22ap", "d221ap"):
    raise SystemExit("Unexpected restore input identity")
for label, filename in (
    ("restore-ramdisk", "restore-ramdisk.raw"),
    ("restore-trustcache", "restore-trustcache.raw"),
    ("static-trustcache", "static-trustcache.raw"),
):
    component = actual["components"][label]
    path = prepared / filename
    if component.get("output") != filename or path.stat().st_size != component["payload_size"]:
        raise SystemExit(f"Incorrect prepared size/path for {label}")
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    if h.hexdigest() != component["payload_sha256"]:
        raise SystemExit(f"Prepared SHA256 mismatch: {label}")
# Empty virtual NVRAM bank; no device identity or real key material.
header = struct.pack("<III4BII", 0x4e565633, 8192, 1, 0x7f, 0, 1, 0, 4096, 4096)
nvram.write_bytes(header + b"\xff" * (8192 - len(header)))
PY
cp "$PREPARED/restore-inputs.json" "$LOG/restore-inputs.json"
python3 -B "$REPO/tools/d22-macho-inspect.py" "$KERNEL" --check-d22-loader >/dev/null
python3 -B "$REPO/tools/d22-virtual-boot-context.py" "$DTB" \
    --output "$scratch/dev.dtb" --virtual-bridges --virtual-fixed-opp

# Bounded diagnostic; guest serial is the source of all milestone markers.
# A normal iOS system disk/SpringBoard is not present in this image.
set +e
(
    ulimit -f 65536
    python3 -B "$REPO/tools/d22-qmp-diagnostic.py" \
        --serial "$LOG/restore.serial" --host-log "$LOG/restore.stdout" \
        --seconds "$SEC" -- "$QEMU" \
        -M "d22-idevice,kernelcache=$KERNEL,devicetree=$scratch/dev.dtb,ramdisk=$PREPARED/restore-ramdisk.raw,trustcache=$PREPARED/restore-trustcache.raw,nvram=$scratch/nvram-proxy,bootargs=serial=3 rd=md0 -v,ram-size=3221225472" \
        -accel tcg,thread=multi,tb-size=256 -cpu apple-mistral -smp 6 -m 3G \
        -display none -serial "file:$LOG/restore.serial" -monitor none -no-reboot \
        -d guest_errors,unimp -D "$LOG/restore.trace"
)
status=$?
set -e
if [[ -f "$LOG/restore.stdout" ]]; then tail -n 100 "$LOG/restore.stdout"; fi
if [[ -f "$LOG/restore.serial" ]]; then tail -n 120 "$LOG/restore.serial"; fi
gate=()
if [[ "${D22_REQUIRE_RESTORE_USERSPACE:-0}" == 1 ]]; then gate+=(--require-userspace); fi
python3 -B "$REPORT_TOOL" --serial "$LOG/restore.serial" \
    --host-log "$LOG/restore.stdout" --status "$status" \
    --output "$LOG/restore-milestones.json" "${gate[@]}"

# The video console redirects output away from serial. Use a fresh guest
# with the same verified restore inputs, leaving the serial evidence intact.
if [[ "${D22_CHECK_BOOT_TEXT:-0}" == 1 ]]; then
    D22_QEMU="$QEMU" D22_KERNELCACHE="$KERNEL" D22_DEVICETREE="$scratch/dev.dtb" \
    D22_RAMDISK="$PREPARED/restore-ramdisk.raw" D22_TRUSTCACHE="$PREPARED/restore-trustcache.raw" \
    D22_NVRAM="$scratch/nvram-proxy" python3 -B "$REPO/ci/d22-restore-text.py"
fi
