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
  D22_NVRAM        NVRAM proxy bank (exactly 8192 bytes)

Optional:
  D22_RAM_SIZE     RAM size, e.g. 3G (default: 3G)
  D22_BOOTARGS     XNU boot arguments
  D22_TB_SIZE      TCG translation cache in MiB (64–2048, default: 2048)
  D22_BOOTFB_PREVIEW  0 off (default), 1 graphics, text for XNU's own video console
                      For text use D22_BOOTARGS='rd=md0 -v' without serial redirection.
  D22_QMP_SOCKET      Asterion-owned /tmp/asterion-qmp-*/qmp.sock (only preview mode)

Run from the repository root. This is direct-kernel bring-up only.
The current native display/DCP model is absent. Default is serial only.
Optional private-QMP ramfb captures actual guest RAM boot-console pixels;
it is not a graphical iPhone home screen, input device or FPS benchmark.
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
TB_SIZE="${D22_TB_SIZE:-2048}"
BOOTFB_PREVIEW="${D22_BOOTFB_PREVIEW:-0}"
QMP_SOCKET="${D22_QMP_SOCKET:-}"

fail() { printf 'D22 preflight: %s\n' "$*" >&2; exit 2; }
require_file() {
    local label="$1" path="$2"
    [[ -n "$path" ]] || fail "$label is not set."
    [[ -f "$path" && -r "$path" ]] || fail "$label is not a readable file: $path"
    [[ -s "$path" ]] || fail "$label is empty: $path"
}
[[ "$TB_SIZE" =~ ^[1-9][0-9]{1,3}$ && "$TB_SIZE" -ge 64 && "$TB_SIZE" -le 2048 ]] || fail "D22_TB_SIZE must be 64–2048 MiB."
require_file "QEMU binary" "$QEMU"
[[ -x "$QEMU" ]] || fail "QEMU binary is not executable: $QEMU"
require_file "decrypted XNU kernelcache" "$KERNELCACHE"
require_file "decoded D22 device tree" "$DEVICETREE"
require_file "ramdisk" "$RAMDISK"
require_file "trust cache" "$TRUSTCACHE"
require_file "NVRAM proxy" "$NVRAM"

# Old QEMU -M is a comma-delimited option list. Reject ambiguous paths
# instead of allowing a filename to be interpreted as a machine property.
for machine_value in "$KERNELCACHE" "$DEVICETREE" "$RAMDISK" "$TRUSTCACHE" "$NVRAM" "$BOOTARGS"; do
    case "$machine_value" in
        *','*|*$'\r'*|*$'\n'*) fail "D22 -M input paths/bootargs cannot contain commas or line breaks." ;;
    esac
done

# Preview mode is intentionally private: no listening TCP monitor/VNC port,
# and no arbitrary host socket target. The Python owner creates mode-0700
# per-run directories in Linux /tmp and removes them when the probe ends.
QMP_ARGS=()
RAMFB_PROP=""
if [[ "$BOOTFB_PREVIEW" == "1" || "$BOOTFB_PREVIEW" == "text" ]]; then
    [[ "$QMP_SOCKET" =~ ^/tmp/asterion-qmp-[A-Za-z0-9_-]+/qmp\.sock$ && "${#QMP_SOCKET}" -lt 100 ]] || fail "Invalid private QMP socket path."
    socket_parent="${QMP_SOCKET%/*}"
    [[ -d "$socket_parent" && ! -L "$socket_parent" && ! -e "$QMP_SOCKET" && ! -L "$QMP_SOCKET" ]] || fail "Private QMP socket directory is missing or already used."
    [[ "$(stat -c '%a:%u' "$socket_parent")" == "700:$(id -u)" ]] || fail "QMP directory must be owned by this user with mode 0700."
    QMP_ARGS=(-qmp "unix:$QMP_SOCKET,server=on,wait=off")
    RAMFB_PROP=",ramfb=on"
    if [[ "$BOOTFB_PREVIEW" == "text" ]]; then
        # XNU serial output takes the console away from the video surface.
        [[ ! "$BOOTARGS" =~ (^|[[:space:]])serial= ]] || fail "Omit serial= in boot text mode."
        RAMFB_PROP=",ramfb=text"
    fi
elif [[ "$BOOTFB_PREVIEW" != "0" || -n "$QMP_SOCKET" ]]; then
    fail "QMP boot framebuffer preview must be explicitly enabled."
fi

nvram_bytes="$(wc -c < "$NVRAM" | tr -d ' ')"
[[ "$nvram_bytes" -eq 8192 ]] || fail "NVRAM proxy must contain exactly 8192 bytes (found $nvram_bytes)."

# Validate the exact thin Mach-O structure consumed by the pinned loader.
# Unknown encryption metadata is reported as a warning, never as proof of plaintext.
python3 tools/d22-macho-inspect.py "$KERNELCACHE" --check-d22-loader >/dev/null

printf 'D22 machine: iPhone X / T8015 direct-kernel bring-up\n'
printf 'CPU topology: 4 Mistral + 2 Monsoon (A57 TCG execution backend)\n'
printf 'RAM: %s bytes; TCG: multi-threaded; translation cache: %s MiB\n' "$RAM_BYTES" "$TB_SIZE"
if [[ "$BOOTFB_PREVIEW" == "text" ]]; then
    printf 'Display: XNU video console via private QMP. Use the serial probe for milestone logs.\n'
elif [[ "$BOOTFB_PREVIEW" == "1" ]]; then
    printf 'Display: private-QMP actual guest RAM boot framebuffer preview, not native DCP or normal iOS.\n'
else
    printf 'Display: disabled in this bring-up runner; the D22 display/DCP model is not implemented.\n'
fi
printf 'This run cannot validate BootROM, iBoot, USB DFU, SEP or checkm8.\n'

# QEMU treats bare -m integers as MiB even though the machine property
# is bytes. Qualify the normalized size so both values describe the same RAM.
exec "$QEMU" \
    -M "d22-idevice,kernelcache=$KERNELCACHE,devicetree=$DEVICETREE,ramdisk=$RAMDISK,trustcache=$TRUSTCACHE,nvram=$NVRAM,bootargs=$BOOTARGS,ram-size=$RAM_BYTES$RAMFB_PROP" \
    -accel "tcg,thread=multi,tb-size=$TB_SIZE" \
    -cpu apple-mistral \
    -smp 6 \
    -m "${RAM_BYTES}B" \
    -display none \
    -serial stdio \
    -monitor none \
    "${QMP_ARGS[@]}" \
    -no-reboot
