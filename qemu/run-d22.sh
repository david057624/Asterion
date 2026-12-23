#!/usr/bin/env bash
set -Eeuo pipefail

# Launch the experimental D22/T8015 machine with user-supplied, already
# extracted firmware components. This is a direct XNU kernel hand-off, not
# BootROM/iBoot/DFU emulation. No Apple firmware is bundled with Asterion.

if [[ "${1:-}" == "--help" ]]; then
    cat <<'EOF'
Asterion D22 direct-kernel runner

Required environment variables:
  D22_QEMU         Built qemu-system-aarch64 from the D22 CI artifact
  D22_KERNELCACHE  Decrypted 64-bit XNU kernelcache Mach-O
  D22_DEVICETREE   Decoded D22AP Apple device tree
  D22_RAMDISK      D22 ramdisk image
  D22_TRUSTCACHE   Trust-cache payload expected by the D22 loader
  D22_NVRAM        NVRAM proxy blob (at least 8192 bytes)

Optional:
  D22_RAM_SIZE     RAM size, e.g. 3G (default: 3G)
  D22_BOOTARGS     XNU boot arguments

Run from the repository root. This is direct-kernel bring-up only.
The current D22 display/DCP model is absent, so this runner is serial-console
only and cannot provide an FPS measurement or a graphical iPhone screen.
EOF
    exit 0
fi

QEMU="${D22_QEMU:-$(pwd)/d22-qemu-logs/bin/qemu-system-aarch64}"
KERNELCACHE="${D22_KERNELCACHE:-}"
DEVICETREE="${D22_DEVICETREE:-}"
RAMDISK="${D22_RAMDISK:-}"
TRUSTCACHE="${D22_TRUSTCACHE:-}"
NVRAM="${D22_NVRAM:-}"
RAM_SIZE="${D22_RAM_SIZE:-3G}"
RAM_BYTES="$(python3 -c 'import re,sys; s=sys.argv[1].strip().upper(); m=re.fullmatch(r"([0-9]+)([KMG]?)",s); assert m, "D22_RAM_SIZE must be bytes or K/M/G"; n=int(m.group(1))*{"":1,"K":1024,"M":1024**2,"G":1024**3}[m.group(2)]; assert n>=1024**3, "D22 requires at least 1 GiB RAM"; print(n)' "$RAM_SIZE")"
BOOTARGS="${D22_BOOTARGS:-}"

fail() { printf 'D22 preflight: %s\n' "$*" >&2; exit 2; }
require_file() {
    local label="$1" path="$2"
    [[ -n "$path" ]] || fail "$label is not set."
    [[ -f "$path" && -r "$path" ]] || fail "$label is not a readable file: $path"
    [[ -s "$path" ]] || fail "$label is empty: $path"
}
require_file "QEMU binary" "$QEMU"
[[ -x "$QEMU" ]] || fail "QEMU binary is not executable: $QEMU"
require_file "decrypted XNU kernelcache" "$KERNELCACHE"
require_file "decoded D22 device tree" "$DEVICETREE"
require_file "ramdisk" "$RAMDISK"
require_file "trust cache" "$TRUSTCACHE"
require_file "NVRAM proxy" "$NVRAM"

nvram_bytes="$(wc -c < "$NVRAM" | tr -d ' ')"
[[ "$nvram_bytes" -ge 8192 ]] || fail "NVRAM proxy must contain at least 8192 bytes (found $nvram_bytes)."

# The D22 loader scans for a 64-bit Mach-O header. Reject obviously wrong
# input before entering the legacy loader, which assumes a valid kernelcache.
python3 - "$KERNELCACHE" <<'PY'
from pathlib import Path
import sys

data = Path(sys.argv[1]).read_bytes()
magic = b"\xcf\xfa\xed\xfe"  # MH_MAGIC_64, little-endian
if data.find(magic) < 0:
    raise SystemExit("D22 preflight: kernelcache has no 64-bit Mach-O header; supply a decrypted kernelcache.")
PY

printf 'D22 machine: iPhone X / T8015 direct-kernel bring-up\n'
printf 'CPU topology: 4 Mistral + 2 Monsoon (A57 TCG execution backend)\n'
printf 'RAM: %s bytes; TCG: multi-threaded; translation cache: 2048 MiB\n' "$RAM_BYTES"
printf 'Display: disabled in this bring-up runner; the D22 display/DCP model is not implemented.\n'
printf 'This run cannot validate BootROM, iBoot, USB DFU, SEP or checkm8.\n'

exec "$QEMU" \
    -M "d22-idevice,kernelcache=$KERNELCACHE,devicetree=$DEVICETREE,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=$BOOTARGS,ram-size=$RAM_BYTES" \
    -accel tcg,thread=multi,tb-size=2048 \
    -cpu apple-mistral \
    -smp 6 \
    -m "$RAM_BYTES" \
    -display none \
    -serial stdio \
    -monitor none \
    -no-reboot
