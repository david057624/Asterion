#!/usr/bin/env bash
set -Eeuo pipefail

# Same host, same checkout and firmware inputs. This is intentionally a
# diagnostic only; never publish these experimental binaries as a Windows kit.
repo="$(realpath -e "${GITHUB_WORKSPACE:?}")"
cd "$repo"
export GITHUB_WORKSPACE="$repo"
temp="$(realpath -e "${RUNNER_TEMP:?}")"
work="$(mktemp -d "$temp/d22-opt.XXXXXX")"
diagnostics="$temp/d22-optimization-diagnostics"
[[ ! -e "$diagnostics" && ! -e "$repo/d22-qemu-logs" ]]
mkdir -p "$diagnostics"/{build,regressions,restore}
trap 'rm -rf -- "$work"' EXIT
git rev-parse HEAD > "$diagnostics/asterion-commit.txt"
{
    uname -a
    lscpu
    free -h
    cc --version
    meson --version
    ninja --version
} > "$diagnostics/host.txt"

# Build twice sequentially on the same runner. Discard source/build trees
# after checking real compile commands and copying the executable locally.
for opt in 0 2; do
    profile="$work/O$opt"
    mkdir -p "$profile" "$diagnostics/build/O$opt"
    set +e
    RUNNER_TEMP="$profile" ASTERION_QEMU_OPTIMIZATION="$opt" \
      ASTERION_PACKAGE_QEMU_SOURCE=0 bash ci/build-d22-qemu.sh
    status=$?
    set -e
    if [[ -d "$repo/d22-qemu-logs" ]]; then
        mv "$repo/d22-qemu-logs" "$profile/build-logs"
        for name in build-environment.txt configure.log build.log version.txt machines.txt \
                    d22-machine-properties.txt cpus.txt devices.txt \
                    local-build-adjustments.txt submodules-before.txt; do
            [[ ! -f "$profile/build-logs/$name" ]] || cp "$profile/build-logs/$name" "$diagnostics/build/O$opt/"
        done
    fi
    printf '%s\n' "$status" > "$diagnostics/build/O$opt/exit-status.txt"
    (( status == 0 )) || exit "$status"
    binary="$profile/build-logs/bin/qemu-system-aarch64"
    test -x "$binary"
    python3 -B ci/d22-optimization-flags.py check \
        "$profile/asterion-d22-qemu-build/compile_commands.json" \
        "$profile" "$opt" "$binary" "$diagnostics/build/O$opt/flags.json"
    sha256sum "$binary" > "$diagnostics/build/O$opt/binary-sha256.txt"
    mkdir -p "$profile/layout/d22-artifact/bin" "$profile/fixture"
    cp "$binary" "$profile/layout/d22-artifact/bin/qemu-system-aarch64"
    cmp "$binary" "$profile/layout/d22-artifact/bin/qemu-system-aarch64"
    rm -rf -- "$profile/asterion-d22-qemu-src" "$profile/asterion-d22-qemu-build" "$profile/build-logs"
done
python3 -B ci/d22-optimization-flags.py compare \
    "$diagnostics/build/O0/flags.json" "$diagnostics/build/O2/flags.json" \
    "$diagnostics/build/controlled-flags.json"

# The one official fully SHA256-verified IPSW is extracted locally once.
# Never upload the IPSW, raw DT/kernel, restore filesystem or trust caches.
export RUNNER_TEMP="$work"
export IPSW_URL="https://updates.cdn-apple.com/2023SpringFCS/fullrestores/032-85130/6AB0D10A-8AF9-4F6C-8CF5-A1B315CABE88/iPhone10,3,iPhone10,6_16.5_20F66_Restore.ipsw"
export IPSW_SHA256="c1091c401f67e3aa7cdfeb2cc19e6c79be3c957aae4e097a019e9ccea07d52f2"
export IPSW_SIZE="6165698198"

curl --fail --location --retry 5 --retry-all-errors --retry-delay 5 "$IPSW_URL" -o "$RUNNER_TEMP/d22-16.5.ipsw"
test "$(stat -c %s "$RUNNER_TEMP/d22-16.5.ipsw")" = "$IPSW_SIZE"
echo "$IPSW_SHA256  $RUNNER_TEMP/d22-16.5.ipsw" | sha256sum --check -

python3 tools/d22-ipsw-extract.py "$RUNNER_TEMP/d22-16.5.ipsw" --output "$RUNNER_TEMP/d22-firmware"
.venv/bin/python tools/d22-img4-extract.py "$RUNNER_TEMP/d22-firmware/devicetree.im4p" --lzfse --output "$RUNNER_TEMP/d22-firmware/device-tree.d22ap.bin"
.venv/bin/python tools/d22-img4-extract.py "$RUNNER_TEMP/d22-firmware/kernelcache.im4p" --lzfse --output "$RUNNER_TEMP/d22-firmware/kernelcache.fat"
python3 tools/d22-macho-inspect.py "$RUNNER_TEMP/d22-firmware/kernelcache.fat" --extract-arm64 "$RUNNER_TEMP/d22-firmware/kernelcache.arm64" --json "$RUNNER_TEMP/d22-firmware/kernelcache-inspection.json"
python3 tools/d22-macho-inspect.py "$RUNNER_TEMP/d22-firmware/kernelcache.arm64" --check-d22-loader --json "$RUNNER_TEMP/d22-firmware/kernelcache-arm64-inspection.json"
test -s "$RUNNER_TEMP/d22-firmware/device-tree.d22ap.bin"
test -s "$RUNNER_TEMP/d22-firmware/kernelcache.arm64"

python3 tools/d22-prepare-restore.py "$RUNNER_TEMP/d22-firmware" \
  --output "$RUNNER_TEMP/d22-restore-inputs"
# Keep the verified metadata only; do not distribute the raw
# restore ramdisk and trustcache as additional public artifacts.
cp "$RUNNER_TEMP/d22-restore-inputs/restore-inputs.json" \
  "$RUNNER_TEMP/d22-firmware/restore-inputs.json"

rm -f -- "$work/d22-16.5.ipsw"
sha256sum "$work/d22-firmware/device-tree.d22ap.bin" \
          "$work/d22-firmware/kernelcache.arm64" > "$diagnostics/firmware-sha256.txt"
cp "$work/d22-firmware/restore-inputs.json" "$diagnostics/restore-inputs.json"
for opt in 0 2; do
    ln -s "$work/d22-firmware" "$work/O$opt/layout/firmware-artifact"
done

# Each fixture is the exact #352 CI step body, except dependency installation
# is already done once in the workflow. These run on both real executables.
# All fixture failures are retained, with no early exit suppressing later tests.
gate_fail=0
run_gate() {
    local gate="$1" status
    set +e
    env GITHUB_WORKSPACE="$profile/layout" RUNNER_TEMP="$profile/fixture" \
        bash -euo pipefail 2>&1 | tee "$diagnostics/regressions/O$opt/$gate.stdout"
    status=${PIPESTATUS[0]}
    set -e
    printf '%s\t%s\t%s\n' "$opt" "$gate" "$status" >> "$diagnostics/regressions/status.tsv"
    (( status == 0 )) || gate_fail=1
}
for opt in 0 2; do
    profile="$work/O$opt"
    mkdir -p "$diagnostics/regressions/O$opt"
    run_gate loader-lse-pan <<'ASTERION_GATE'
chmod +x "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64"
bash -n ci/d22-handoff-smoke.sh
bash ci/d22-handoff-smoke.sh \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$RUNNER_TEMP/d22-handoff" \
  "$GITHUB_WORKSPACE/firmware-artifact/kernelcache.arm64"
ASTERION_GATE
    run_gate cpu-start <<'ASTERION_GATE'
bash -n ci/d22-cpu-start-smoke.sh
bash ci/d22-cpu-start-smoke.sh \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$RUNNER_TEMP/d22-handoff/cpu-start"
ASTERION_GATE
    run_gate fiq-overlap <<'ASTERION_GATE'
logs="$RUNNER_TEMP/d22-handoff/fiq-overlap"
work="$RUNNER_TEMP/d22-fiq-overlap-work"
mkdir -p "$logs" "$work"
retain_fiq_logs() {
  for case in idle-aic-update timer-then-ipi-clear ipi-then-timer-clear; do
    for name in result.json host.stdout guest.trace; do
      if [[ -f "$work/$case/$name" ]]; then
        cp "$work/$case/$name" "$logs/$case-$name"
      fi
    done
  done
}
trap retain_fiq_logs EXIT
python3 ci/d22-fiq-overlap-smoke.py \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$work"
ASTERION_GATE
    run_gate fast-ipi <<'ASTERION_GATE'
logs="$RUNNER_TEMP/d22-handoff/fast-ipi"
work="$RUNNER_TEMP/d22-fast-ipi-work"
mkdir -p "$logs" "$work"
retain_fast_ipi_logs() {
  for case in self cross-core; do
    for name in result.json host.stdout guest.trace; do
      if [[ -f "$work/$case/$name" ]]; then
        cp "$work/$case/$name" "$logs/$case-$name"
      fi
    done
  done
}
trap retain_fast_ipi_logs EXIT
python3 ci/d22-fast-ipi-smoke.py \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$work"
ASTERION_GATE
    run_gate fast-ipi-affinity <<'ASTERION_GATE'
set -euo pipefail
logs="$RUNNER_TEMP/d22-handoff/fast-ipi-affinity"
work="$(mktemp -d "$RUNNER_TEMP/d22-fast-ipi-affinity-work.XXXXXX")"
mkdir -p "$logs" "$work"
retain_affinity_logs() {
  for case in literal4 literal5 reciprocal4 reciprocal5 invalid4 invalid-low8; do
    for name in result.json host.stdout guest.trace; do
      if [[ -f "$work/$case/$name" ]]; then
        cp "$work/$case/$name" "$logs/$case-$name"
      fi
    done
  done
}
trap retain_affinity_logs EXIT
python3 ci/d22-fast-ipi-affinity-smoke.py \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$work"
python3 - "$work" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
for case in ("literal4", "literal5", "reciprocal4", "reciprocal5", "invalid4", "invalid-low8"):
    r = json.loads((p / case / "result.json").read_text())
    assert r["case"] == case and r["actual_guest_target_verified"] is True
    assert not r["old_wrong_target_behavior_reproduced"] and not r["failure_pcs"] and r["pass_pcs"]
PY
ASTERION_GATE
    run_gate bootfb <<'ASTERION_GATE'
set -euo pipefail
logs="$RUNNER_TEMP/d22-handoff/bootfb"
work="$RUNNER_TEMP/d22-bootfb-work"
mkdir -p "$logs" "$work"
retain_bootfb_logs() {
  for mode in on default off; do
    for name in qemu.stdout qemu.trace guest-packed.ppm; do
      if [[ -f "$work/$mode/$name" ]]; then
        cp "$work/$mode/$name" "$logs/$mode-$name"
      fi
    done
  done
}
trap retain_bootfb_logs EXIT
for mode in default off on; do
  python3 ci/d22-bootfb-smoke.py \
    "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
    "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
    "$work/$mode" --mode "$mode" | tee "$logs/$mode-result.json"
  test -s "$logs/$mode-result.json"
done
python3 - "$logs" "$work" <<'PY'
import hashlib, json, sys
from pathlib import Path
logs, work = map(Path, sys.argv[1:])
for mode in ("default", "off"):
    result = json.loads((logs / f"{mode}-result.json").read_text())
    assert result["mode"] == mode and result["synthetic_bootfb_disabled_verified"] is True
    assert result["video_bootargs_zero"] is True and result["normal_ios_or_springboard_verified"] is False
result = json.loads((logs / "on-result.json").read_text())
data = (work / "on" / "guest-packed.ppm").read_bytes()
header = b"P6\n1125 2436\n255\n"
expected = "fae38d9317ed8a7670b01f5a6f6b6535d8f56ca6fb2caac5f67eecc603ef7d94"
assert result["synthetic_guest_scanout_verified"] is True and result["normal_ios_or_springboard_verified"] is False
assert result["native_clcd_verified"] is False and result["width"] == 1125 and result["height"] == 2436
assert data.startswith(header) and len(data) == len(header) + 1125 * 2436 * 3
assert hashlib.sha256(data[len(header):]).hexdigest() == expected == result["expected_pixels_sha256"]
PY
ASTERION_GATE
    run_gate storage <<'ASTERION_GATE'
set -o pipefail
logs="$RUNNER_TEMP/d22-handoff/storage"
mkdir -p "$logs"
cc -std=c11 -O2 -g -Wall -Wextra -Werror -Wconversion -Wshadow \
  -Wstrict-prototypes -Wmissing-prototypes -I patches/d22-qemu \
  patches/d22-qemu/t8015-storage-core.c tests/test-t8015-storage.c \
  -o "$RUNNER_TEMP/test-t8015-storage"
"$RUNNER_TEMP/test-t8015-storage" | tee "$logs/core.txt"
python3 ci/d22-storage-dt-check.py \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" | tee "$logs/dt.json"
python3 ci/d22-storage-qtest.py \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" | tee "$logs/qtest.txt"
ASTERION_GATE
    run_gate preview <<'ASTERION_GATE'
set -euo pipefail
work="$(mktemp -d "$RUNNER_TEMP/d22-bootfb-preview-work.XXXXXX")"
logs="$RUNNER_TEMP/d22-handoff/bootfb-preview"
mkdir -p "$work" "$logs"
retain_preview_logs() {
  for name in qemu.stdout synthetic-guest-packed.ppm; do
    if [[ -f "$work/$name" ]]; then cp "$work/$name" "$logs/$name"; fi
  done
}
trap retain_preview_logs EXIT
python3 ci/d22-bootfb-preview-smoke.py \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$work" | tee "$logs/result.json"
test -s "$logs/result.json"
test -s "$work/synthetic-guest-packed.ppm"
python3 - "$logs/result.json" "$work/synthetic-guest-packed.ppm" <<'PY'
import hashlib, json, sys
from pathlib import Path
result = json.loads(Path(sys.argv[1]).read_text())
data = Path(sys.argv[2]).read_bytes()
header = b"P6\n1125 2436\n255\n"
expected = "fae38d9317ed8a7670b01f5a6f6b6535d8f56ca6fb2caac5f67eecc603ef7d94"
assert data.startswith(header) and len(data) == len(header) + 1125 * 2436 * 3
assert hashlib.sha256(data[len(header):]).hexdigest() == expected == result["pixel_sha256"]
for key in ("synthetic_guest_scanout_verified", "private_unix_qmp", "socket_directory_cleaned", "qemu_process_exited", "capture_worker_stopped", "matches_every_rgb_byte"):
    assert result[key] is True, key
assert result["session_status"] == "ended" and result["synthetic_ram_bytes"] == 1073741824
assert result["width"] == 1125 and result["height"] == 2436
assert result["normal_ios_or_springboard_verified"] is False and result["native_display_verified"] is False
PY
ASTERION_GATE
    run_gate genuine-driver <<'ASTERION_GATE'
bash -n ci/d22-driver-smoke.sh
bash ci/d22-driver-smoke.sh \
  "$GITHUB_WORKSPACE/d22-artifact/bin/qemu-system-aarch64" \
  "$GITHUB_WORKSPACE/firmware-artifact/device-tree.d22ap.bin" \
  "$RUNNER_TEMP/d22-handoff" \
  "$GITHUB_WORKSPACE/firmware-artifact/kernelcache.arm64"
ASTERION_GATE

    # Copy diagnostic text only, not guest memory, synthetic kernel binaries,
    # disk images or QMP screenshot buffers. Exact pixel digests are in JSON.
    logs="$profile/fixture/d22-handoff"
    if [[ -d "$logs" ]]; then
        while IFS= read -r -d '' f; do
            dest="$diagnostics/regressions/O$opt/${f#"$logs/"}"
            mkdir -p "$(dirname "$dest")"
            cp -- "$f" "$dest"
        done < <(find "$logs" -type f \( -name '*.stdout' -o -name '*.log' -o \
            -name '*.trace' -o -name '*.serial' -o -name '*.txt' -o \
            -name '*result.json' -o -name 'dt.json' \) -print0)
    fi
done
if (( gate_fail )); then
    echo "At least one required regression failed; no valid optimization comparison."
    exit 1
fi

# Counterbalance order, exactly the same restore smoke and 180s budget each.
# No concurrent QEMU processes, no guest timer/lock/debug/security changes.
# Never infer successful normal iOS or SpringBoard from early Ignition.
round=0
for opt in 0 2 2 0 0 2; do
    ((++round))
    profile="$work/O$opt"
    run="$diagnostics/restore/round-$round-O$opt"
    set +e
    env RUNNER_TEMP="$profile/fixture" D22_RESTORE_SECONDS=180 D22_REQUIRE_RESTORE_USERSPACE=0 \
        /usr/bin/time -f 'elapsed=%e user=%U system=%S maxrss_kib=%M' \
        -o "$diagnostics/restore/round-$round-O$opt-host-time.txt" \
        bash ci/d22-restore-smoke.sh "$profile/layout/d22-artifact/bin/qemu-system-aarch64" \
          "$work/d22-firmware/device-tree.d22ap.bin" "$work/d22-firmware/kernelcache.arm64" \
          "$work/d22-restore-inputs" "$run" "$work/d22-firmware/restore-inputs.json" \
          > "$diagnostics/restore/round-$round-O$opt-console.stdout" 2>&1
    status=$?
    set -e
    printf '%s\t%s\t%s\n' "$round" "$opt" "$status" >> "$diagnostics/restore/status.tsv"
done
python3 -B - "$diagnostics" <<'PYRESULT'
import json,sys
from pathlib import Path
p=Path(sys.argv[1])
runs=[]
for line in (p/"restore/status.tsv").read_text().splitlines():
    index,opt,code=map(int,line.split("\t"))
    f=p/"restore"/f"round-{index}-O{opt}"/"restore-milestones.json"
    r=json.loads(f.read_text()) if f.is_file() else {}
    obs=r.get("observations",{})
    runs.append({"index":index,"host_optimization":opt,"smoke_exit":code,
        "diagnostic_completed":r.get("diagnostic_completed",False),
        "highest_observed_milestone":r.get("highest_observed_milestone","missing"),
        "root_mount_status":r.get("root_mount_status","missing"),
        "stable_restore_userspace":r.get("restore_userspace_without_observed_panic_or_root_failure",False),
        "guest_panic":obs.get("guest_panic"),"launchd_pid1_observed":r.get("launchd_pid1_observed",False),
        "restore_service_process_observed":r.get("restore_service_process_observed",False)})
result={"scope":"same-runner host compiler optimization diagnostic; not normal iOS boot",
    "same_guest_parameters":True,"restore_seconds_per_run":180,"runs":runs,
    "stable_restore_userspace_counts":{f"O{opt}":sum(r["stable_restore_userspace"] for r in runs if r["host_optimization"]==opt) for opt in (0,2)},
    "normal_ios_boot_verified":False,"signed_boot_verified":False,"springboard_verified":False}
(p/"comparison.json").write_text(json.dumps(result,indent=2)+"\n")
print(json.dumps(result,indent=2))
PYRESULT
