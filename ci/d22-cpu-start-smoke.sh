#!/usr/bin/env bash
set -Eeuo pipefail
QEMU="${1:?usage: d22-cpu-start-smoke.sh QEMU DEVICE_TREE WORK_DIR}"
DTB="${2:?missing decoded D22 device tree}"
WORK="${3:?missing work directory}"
MODE="${4:-}"
if [[ -n "$MODE" && "$MODE" != "--skip-initial-rvbar-check" ]]; then exit 2; fi
extra=()
if [[ -n "$MODE" ]]; then extra+=("$MODE"); fi
[[ -x "$QEMU" && -s "$DTB" ]] || exit 2
mkdir -p "$WORK"
HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python3 "$HERE/d22-cpu-start-fixture.py" "$WORK/cpu-start-kernel" "$WORK/cpu-start-pass" "${extra[@]}"
python3 - "$WORK" <<'PY'
import struct, sys
from pathlib import Path
p=Path(sys.argv[1])
(p/'empty-ramdisk').write_bytes(bytes(4096))
(p/'synthetic-trustcache').write_bytes(bytes(32))
h=struct.pack('<III4BII',0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
(p/'nvram-proxy').write_bytes(h+b'\xff'*(8192-len(h)))
PY
set +e
timeout --signal=TERM --kill-after=3s 10s "$QEMU" \
    -M "d22-idevice,kernelcache=$WORK/cpu-start-kernel,devicetree=$DTB,ramdisk=$WORK/empty-ramdisk,trustcache=$WORK/synthetic-trustcache,nvram=$WORK/nvram-proxy,bootargs=serial=3,ram-size=3221225472" \
    -accel tcg,thread=multi,tb-size=256 -cpu apple-mistral -smp 6 -m 3G \
    -display none -serial none -monitor none -no-reboot \
    -d in_asm -dfilter 0x47004000+0x3000 -D "$WORK/cpu-start.trace" \
    >"$WORK/cpu-start.stdout" 2>&1
status=$?
set -e
cat "$WORK/cpu-start.stdout"
pass_pc="$(cat "$WORK/cpu-start-pass")"
if [[ "$status" -ne 124 && "$status" -ne 137 ]] ||
   ! grep -Fqi "${pass_pc}:" "$WORK/cpu-start.trace" ||
   [[ "$(grep -c 'D22_CPU_START: core=1 ' "$WORK/cpu-start.stdout" || true)" -ne 1 ]] ||
   [[ "$(grep -c 'D22_CPU_START: core=4 ' "$WORK/cpu-start.stdout" || true)" -ne 1 ]]; then
    echo "T8015 CPU-start regression failed: no independently executed secondary markers" >&2
    tail -n 80 "$WORK/cpu-start.trace" || true
    exit 1
fi
echo ASTERION_D22_SECONDARY_CPU_EXECUTION_TESTED
