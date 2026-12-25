#!/usr/bin/env python3
"""Classify *observed* genuine D22 restore-ramdisk milestones.

Kernel entry/driver-start, BSD root selection, an APFS mountroot call, an
explicit root mount, and PID 1 executing are deliberately separate. A generic
mention of launchd or a mountroot call cannot prove userspace boot. This tool
does not assert normal iOS/SpringBoard boot or signed iBoot handoff.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

# Success strings are deliberately conservative. The pinned 20F66 binary
# contains "BSD root: %s, major %d, minor %d", "apfs: mountroot called!",
# "apfs: mountroot failed, error: %d" and "mounted as the root fs". Do not
# count the raw APFS container initialization log as a completed mount.
ROOT = re.compile(r"\bBSD root:\s*([a-zA-Z0-9_.-]+)(?:\s*,\s*major\s+\d+\s*,\s*minor\s+\d+)?\s*$", re.I)
ROOT_MD0 = re.compile(r"md0(?:s\d+)*$", re.I)
RAMDISK_DRIVER = re.compile(r"\bbootedFromRamDisk:\s*YES\b", re.I)
APFS_MOUNT_ATTEMPT = re.compile(r"\bapfs:\s*mountroot called!", re.I)
APFS_MOUNT_EXPLICIT = re.compile(
    r"\bROSV:\s*apfs mounted RO and is the system volume of a volume group and mounted as the root fs\b",
    re.I,
)
MOUNT_FAILURE = re.compile(
    r"apfs:\s*mountroot failed\b|\bfailed to mount root\b|vfs_mountroot\(\) failed", re.I
)
INIT_FAILURE = re.compile(
    r"\bProcess\s+1\s+exec\s+of\s+.+\s+failed\b|\binitproc (?:failed to start|exited)\b",
    re.I,
)
PANIC = re.compile(r"\bpanic\(cpu\s+\d+\s+caller\b", re.I)
# Require a process-tagged log from PID 1, not a kernel mentioning launchd.
# Permit standard numeric/ISO timestamp prefixes, and either common log
# punctuation style. A generic string "launchd" is never evidence.
TIMESTAMP = r"(?:(?:\[\d+(?:\.\d+)?\]|\d+(?:\.\d+)?|\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)\s+)?"
PID1 = re.compile(
    r"^\s*" + TIMESTAMP + r"(?:com\.apple\.xpc\.)?launchd\[\s*1\s*\]\s*(?::|<[^>]{1,24}>)\s*\S",
    re.I,
)
# Actual 20F66 restore serial has an initial Darwin Ignition Sequence banner
# and PID 1 libignition argument/level logs, before any launchd or restore
# service log. Require that ordered sequence after the exact D221 restore
# volume mount evidence. Do not equate this with launchd or normal iOS.
RESTORE_VOLUME_MOUNT = re.compile(
    r"\bmd0s\d+ mounting volume SydneyF20F66\.arm64CustomerRamDisk, requested by: kernel_task \(pid 0\);",
    re.I,
)
IGNITION_BANNER = re.compile(r"^\s*Darwin Ignition Sequence Version [0-9.]+: .*root:libignition-[^/]+/libignition_core/RELEASE_ARM64\s*$")
IGNITION_ARGUMENTS = re.compile(r"^\s*libignition:\s*1:\s*arguments\s*:\s*$")
IGNITION_LEVEL = re.compile(r"^\s*libignition:\s*1:\s*ignition level\s*:\s*0x[0-9a-f]+\s*$", re.I)
RESTORE_PROCESS = re.compile(
    r"^\s*" + TIMESTAMP + r"restored(?:_external)?\[\s*([1-9]\d*)\s*\]\s*(?::|<[^>]{1,24}>)\s*\S",
    re.I,
)
XNU_SERIAL = re.compile(
    r"Darwin Image4 Validator Version|Darwin Kernel Version|\bBSD root:|\bpanic\(cpu\s+\d+\s+caller\b",
    re.I,
)


def classify(serial: str, host: str, returncode: int):
    observations = {}
    later = {}
    panic_seen = False
    selected_root = None
    apfs_attempt_for_root = False
    pid1_after_md0_apfs = False
    restore_volume_seen = False
    ignition_banner_seen = False
    ignition_arguments_seen = False
    ignition_pid1_after_md0_apfs = False

    def add(key, line, index):
        # Retain exact, bounded evidence, not injected/artificial boot text.
        observations.setdefault(key, {"line_number": index, "line": line.strip()[:400]})

    for index, line in enumerate(serial.splitlines(), 1):
        if PANIC.search(line):
            add("guest_panic", line, index)
            panic_seen = True
        if XNU_SERIAL.search(line):
            add("real_xnu_serial", line, index)
        if MOUNT_FAILURE.search(line):
            add("root_mount_failure", line, index)
        if INIT_FAILURE.search(line):
            add("initproc_failure", line, index)
        if panic_seen:
            # Post-panic chatter is not positive evidence of progressing boot.
            continue
        if RAMDISK_DRIVER.search(line):
            add("ramdisk_driver_observed", line, index)
        root = ROOT.search(line)
        if root:
            selected_root = root.group(1)
            apfs_attempt_for_root = False
            restore_volume_seen = ignition_banner_seen = ignition_arguments_seen = False
            if ROOT_MD0.fullmatch(selected_root):
                add("md0_root_selected", line, index)
            else:
                add("other_root_selected", line, index)
        if APFS_MOUNT_ATTEMPT.search(line):
            add("apfs_mountroot_called", line, index)
            apfs_attempt_for_root = bool(selected_root and ROOT_MD0.fullmatch(selected_root))
        # Mount evidence must be for the most recently selected memory-disk
        # root, not an earlier md0 attempt followed by a fallback disk.
        if (apfs_attempt_for_root and APFS_MOUNT_EXPLICIT.search(line)):
            add("apfs_root_mount_explicit", line, index)
        if apfs_attempt_for_root and RESTORE_VOLUME_MOUNT.search(line):
            restore_volume_seen = True
            add("restore_ramdisk_volume_mount_observed", line, index)
        if ignition_banner_seen and not ignition_arguments_seen and IGNITION_ARGUMENTS.search(line):
            ignition_arguments_seen = True
            add("ignition_pid1_arguments_observed", line, index)
        if apfs_attempt_for_root and restore_volume_seen and IGNITION_BANNER.search(line):
            ignition_banner_seen = True
            ignition_arguments_seen = False
            add("ignition_banner_observed", line, index)
        if apfs_attempt_for_root and restore_volume_seen and ignition_banner_seen and ignition_arguments_seen and IGNITION_LEVEL.search(line):
            ignition_pid1_after_md0_apfs = True
            add("ignition_pid1_after_md0_apfs", line, index)
        if PID1.search(line):
            add("launchd_pid1_observed", line, index)
            if apfs_attempt_for_root:
                pid1_after_md0_apfs = True
                add("launchd_pid1_after_md0_apfs", line, index)
        process = RESTORE_PROCESS.search(line)
        if process and int(process.group(1)) > 1:
            add("restore_service_process_observed", line, index)

    explicit = "apfs_root_mount_explicit" in observations
    # A real userspace log *after* md0 selection and an APFS mountroot call
    # implies a functional root; record that inference independently of
    # whether the kernel actually printed its definitive mount message.
    inferred = (pid1_after_md0_apfs or ignition_pid1_after_md0_apfs) and not explicit and "root_mount_failure" not in observations
    if explicit:
        mount_status = "explicit_guest_root_mount_log"
    elif inferred:
        mount_status = ("inferred_from_pid1_after_md0_and_apfs_mount_attempt"
                        if pid1_after_md0_apfs else
                        "inferred_from_ignition_pid1_after_restore_volume_mount")
    elif "apfs_mountroot_called" in observations:
        mount_status = "attempt_only"
    else:
        mount_status = "not_observed"

    ordered = [
        ("restore_service_process_observed", "restore_service_process"),
        ("launchd_pid1_observed", "launchd_pid1"),
        ("ignition_pid1_after_md0_apfs", "ignition_pid1"),
        ("apfs_root_mount_explicit", "explicit_apfs_root_mount"),
        ("apfs_mountroot_called", "apfs_mountroot_attempt"),
        ("md0_root_selected", "bsd_root_selection"),
        ("ramdisk_driver_observed", "ramdisk_seen_by_driver"),
        ("real_xnu_serial", "kernel_execution"),
    ]
    highest = next((label for key, label in ordered if key in observations), "none")
    for line in host.splitlines():
        if "D22 guest fault translation:" in line:
            later.setdefault("guest_fault_translation", line.strip()[:400])
        if "D22 bounded diagnostic time elapsed" in line:
            later["bounded_timeout"] = True

    diagnostic_ok = returncode == 124 and "real_xnu_serial" in observations
    restore_userspace = (pid1_after_md0_apfs or ignition_pid1_after_md0_apfs) and (explicit or inferred)
    stable_probe = diagnostic_ok and restore_userspace and not any(
        key in observations for key in ("guest_panic", "initproc_failure", "root_mount_failure")
    )
    return {
        "scope": "genuine iOS 16.5 restore ramdisk under explicit virtual direct-kernel handoff",
        "qemu_diagnostic_status": returncode,
        "diagnostic_completed": diagnostic_ok,
        "highest_observed_milestone": highest,
        "root_mount_status": mount_status,
        "restore_userspace_observed": restore_userspace,
        "early_ignition_pid1_observed": ignition_pid1_after_md0_apfs,
        "launchd_pid1_observed": "launchd_pid1_observed" in observations,
        "restore_service_process_observed": "restore_service_process_observed" in observations,
        "restore_userspace_without_observed_panic_or_root_failure": stable_probe,
        "normal_ios_boot_verified": False,
        "signed_boot_verified": False,
        "springboard_verified": False,
        "observations": observations,
        "host_diagnostics": later,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--serial", type=Path, required=True)
    p.add_argument("--host-log", type=Path, required=True)
    p.add_argument("--status", type=int, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--require-userspace", action="store_true",
                   help="strict future gate, only after the milestone is achieved")
    args = p.parse_args()
    serial = args.serial.read_text(errors="replace") if args.serial.is_file() else ""
    host = args.host_log.read_text(errors="replace") if args.host_log.is_file() else ""
    report = classify(serial, host, args.status)
    with args.output.open("x") as f:
        json.dump(report, f, indent=2)
        f.write("\n")

    markers = {
        "real_xnu_serial": "ASTERION_D22_RESTORE_XNU_EXECUTION_OBSERVED",
        "ramdisk_driver_observed": "ASTERION_D22_RESTORE_RAMDISK_DRIVER_OBSERVED",
        "md0_root_selected": "ASTERION_D22_RESTORE_MD0_ROOT_SELECTED",
        "apfs_mountroot_called": "ASTERION_D22_RESTORE_APFS_MOUNTROOT_CALLED",
        "apfs_root_mount_explicit": "ASTERION_D22_RESTORE_ROOT_MOUNT_EXPLICIT",
        "restore_ramdisk_volume_mount_observed": "ASTERION_D22_RESTORE_RAMDISK_VOLUME_MOUNT_OBSERVED",
        "ignition_pid1_after_md0_apfs": "ASTERION_D22_RESTORE_EARLY_IGNITION_PID1_OBSERVED",
        "launchd_pid1_observed": "ASTERION_D22_RESTORE_LAUNCHD_PID1_OBSERVED",
        "restore_service_process_observed": "ASTERION_D22_RESTORE_SERVICE_PROCESS_OBSERVED",
    }
    for key, marker in markers.items():
        if key in report["observations"]:
            print(marker)
    if report["root_mount_status"] == "inferred_from_pid1_after_md0_and_apfs_mount_attempt":
        print("ASTERION_D22_RESTORE_ROOT_MOUNT_INFERRED_FROM_PID1")
    if report["root_mount_status"] == "inferred_from_ignition_pid1_after_restore_volume_mount":
        print("ASTERION_D22_RESTORE_ROOT_MOUNT_INFERRED_FROM_EARLY_IGNITION_PID1")
    if report["restore_userspace_observed"]:
        print("ASTERION_D22_RESTORE_USERSPACE_OBSERVED")
    else:
        print("D22 genuine restore userspace: NOT VERIFIED")
    print(f"Highest observed milestone: {report['highest_observed_milestone']}")
    print("Normal iOS/SpringBoard and Apple-signed boot: NOT VERIFIED")
    print(json.dumps(report, indent=2))

    if not report["diagnostic_completed"]:
        return 1
    if args.require_userspace and not report["restore_userspace_without_observed_panic_or_root_failure"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
