#!/usr/bin/env python3
"""Windows/WSL2 D22 restore diagnostic, not an installed-system boot.

Runs only with a same-build Asterion runtime kit under Ubuntu 22.04 x86_64
WSL2. All Apple firmware is supplied by the local instance. No host packages,
WSL services or security settings are changed by this launcher.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import uuid
import venv

BUILD = "20F66"
IPSW_SIZE = 6165698198
IPSW_SHA256 = "c1091c401f67e3aa7cdfeb2cc19e6c79be3c957aae4e097a019e9ccea07d52f2"
RUNTIME_ROOT = Path(__file__).resolve().parent.parent
LZFSE_WHEEL = "lzfse-0.4.2.post1-cp310-cp310-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl"
LZFSE_SHA256 = "c0c383a8ddf31c8300646622802584e180d96476d3728ea91ee57be8fe4ec3e6"
REQUIRED = {
    "bin/qemu-system-aarch64", "qemu/run-d22.sh", "qemu/d22-wsl-probe.py", "qemu/d22_bootfb_preview.py",
    "tools/d22-ipsw-extract.py", "tools/d22-img4-extract.py",
    "tools/d22-macho-inspect.py", "tools/d22-prepare-restore.py",
    "tools/d22-installed-media-inventory.py", "tools/d22-raw-media-validate.py",
    "tools/d22-virtual-boot-context.py", "sources/qemu-corresponding-source.tar.gz",
    "sources/COPYING", "sources/rebuild/ci/build-d22-qemu.sh",
    "sources/rebuild/qemu/run-d22.sh", "LICENSE", "BUILD.txt",
}


class ProbeError(RuntimeError):
    pass


class StopRequested(BaseException):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def runtime_files(root: Path) -> tuple[dict[str, str], Path]:
    """Verify all packaged files. This is integrity, not installer signing."""
    manifest = root / "SHA256SUMS"
    require(manifest.is_file(), "D22 runtime kit missing; install the matching experimental runtime package")
    members: dict[str, str] = {}
    for line in manifest.read_text(encoding="ascii").splitlines():
        match = re.fullmatch(r"([0-9a-f]{64})  ([A-Za-z0-9_./+-]+)", line)
        require(match is not None, "Malformed D22 runtime checksum manifest")
        digest, name = match.groups()
        rel = PurePosixPath(name)
        require(not rel.is_absolute() and ".." not in rel.parts and str(rel) == name,
                f"Unsafe D22 runtime member: {name}")
        require(name not in members, f"Duplicate runtime member: {name}")
        path = root.joinpath(*rel.parts)
        require(path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve()),
                f"D22 runtime file missing or unsafe: {name}")
        require(sha256(path) == digest, f"D22 runtime checksum mismatch: {name}")
        members[name] = digest
    require(REQUIRED.issubset(members), "Incomplete D22 runtime checksum manifest")
    wheels = [name for name in members if re.fullmatch(r"wheels/lzfse-[A-Za-z0-9_.+-]+\.whl", name)]
    require(wheels == ["wheels/" + LZFSE_WHEEL] and members[wheels[0]] == LZFSE_SHA256,
            "D22 offline lzfse wheel does not match the pinned official PyPI wheel")
    with (root / "bin/qemu-system-aarch64").open("rb") as f:
        eh = f.read(20)
    require(len(eh) == 20 and eh[:6] == b"\x7fELF\x02\x01" and
            struct.unpack_from("<H", eh, 18)[0] == 62,
            "D22 runtime is not an x86_64 Linux ELF (Windows must use WSL2)")
    return members, root / wheels[0]


def check_host() -> None:
    require(platform.system() == "Linux" and platform.machine() == "x86_64" and
            "wsl2" in platform.release().lower(),
            "Install/enable WSL2 manually and use its x86_64 Ubuntu-22.04 distribution")
    release = Path("/etc/os-release").read_text(encoding="utf-8")
    require(re.search(r'^ID="?ubuntu"?$', release, re.M) and
            re.search(r'^VERSION_ID="?22\.04"?$', release, re.M),
            "The bundled QEMU runtime requires Ubuntu 22.04 (WSL2), not WSL1 or another distro")
    require(sys.version_info[:2] == (3, 10), "Ubuntu-22.04 system Python 3.10 is required")
    require(os.getuid() != 0, "Run Asterion as your regular Ubuntu user, not root")


def instance_config(instance: Path) -> dict:
    require(instance.is_absolute() and instance.is_dir(), "Select an existing absolute instance directory")
    config = json.loads((instance / "instance.json").read_text(encoding="utf-8"))
    identity = config.get("id")
    require(isinstance(identity, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", identity) is not None
            and instance.name == identity, "Instance folder and ID do not match or ID is unsafe")
    require(config.get("product_type") in ("iPhone10,3", "iPhone10,6") and
            config.get("ios_version") == "16.5" and config.get("build") == BUILD,
            "This diagnostic only supports the iPhone X iOS 16.5 build 20F66 instance")
    return config


def cache_base() -> Path:
    root = Path.home() / ".local/share/asterion-d22"
    # The old QEMU machine consumes comma-delimited -M arguments. Do not let
    # a host path be parsed as an extra machine property.
    require(not any(c in str(root) for c in (",", "\r", "\n")),
            "The Linux home directory may not contain commas or line breaks")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


def verify_ipsw(path: Path) -> None:
    require(path.is_file() and path.stat().st_size == IPSW_SIZE,
            "Local IPSW is missing or differs from the known iPhone X iOS 16.5 size")
    require(sha256(path) == IPSW_SHA256,
            "Local IPSW SHA-256 differs from the verified official 20F66 restore archive")


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        json.dump(value, f, indent=2)
        f.write("\n")
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def process_start(pid: int) -> str:
    # /proc/<pid>/stat comm may contain spaces and parentheses. Field 22 is
    # index 19 after the final closing parenthesis (the first item is field 3).
    raw = Path(f"/proc/{pid}/stat").read_text()
    return raw[raw.rfind(")") + 1:].split()[19]


@contextlib.contextmanager
def held_lock(path: Path, *, wait: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise ProbeError("An existing D22 diagnostic owns this instance or runtime lock") from exc
        yield lock


def run_process(args: list[str], *, log, env=None, cwd=None) -> int:
    """An owned, separate process group; stop only the launched group."""
    print(f"Running {Path(args[0]).name} …", file=sys.stdout, flush=True)
    with subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT,
                          stdin=subprocess.DEVNULL, env=env, cwd=cwd,
                          start_new_session=True) as proc:
        try:
            return proc.wait()
        except (StopRequested, KeyboardInterrupt):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            raise


def checked(args: list[str], *, log, env=None, cwd=None) -> None:
    result = run_process(args, log=log, env=env, cwd=cwd)
    require(result == 0, f"{Path(args[0]).name} failed (exit {result}); see diagnostic log")


def install_runtime(root: Path, cache: Path, members: dict[str, str], wheel: Path, *, log) -> tuple[Path, Path]:
    # Copy the verified ELF out of Windows Program Files/DrvFS; the installed
    # runtime is read-only and Linux executable permissions are explicit.
    version = sha256(root / "SHA256SUMS")
    local = cache / "runtimes" / version
    local.mkdir(parents=True, exist_ok=True)
    with held_lock(local / "setup.lock", wait=True):
        binary = local / "qemu-system-aarch64"
        if not binary.is_file() or sha256(binary) != members["bin/qemu-system-aarch64"]:
            temporary = local / ("qemu-" + uuid.uuid4().hex)
            try:
                shutil.copyfile(root / "bin/qemu-system-aarch64", temporary)
                require(sha256(temporary) == members["bin/qemu-system-aarch64"], "Copied QEMU failed integrity verification")
                temporary.chmod(0o700)
                os.replace(temporary, binary)
            finally:
                temporary.unlink(missing_ok=True)
        binary.chmod(0o700)
        link = subprocess.run(["ldd", str(binary)], capture_output=True, text=True)
        log.write((link.stdout + link.stderr).encode())
        require(link.returncode == 0 and "not found" not in link.stdout,
                "Ubuntu QEMU runtime libraries missing; install the documented Ubuntu-22.04 prerequisites manually")
        machines = subprocess.run([str(binary), "-M", "help"], capture_output=True, text=True)
        require(machines.returncode == 0 and re.search(r"^d22-idevice\s", machines.stdout, re.M),
                "The installed QEMU does not register the D22 machine")
        python = local / "venv/bin/python"
        marker = local / "offline-python.ready"
        if not marker.is_file() or not python.is_file():
            # Only modify this Asterion-owned versioned application cache.
            env_dir = local / "venv"
            require(not env_dir.is_symlink(), "Unsafe runtime environment path")
            if env_dir.exists():
                shutil.rmtree(env_dir)
            checked([sys.executable, "-m", "venv", str(env_dir)], log=log)
            checked([str(python), "-m", "pip", "install", "--disable-pip-version-check", "--no-index", "--no-deps", str(wheel)], log=log)
            marker.write_text(members[wheel.relative_to(root).as_posix()] + "\n")
        checked([str(python), "-c", "import lzfse"], log=log)
    return binary, python


def prepare(instance: Path, work: Path, root: Path, python: Path, virtual: bool, *,
            product: str, log) -> dict[str, str]:
    ipsw = instance / "Firmware/firmware.ipsw"
    print("Verifying local official IPSW (6.2 GB SHA-256)…", flush=True)
    verify_ipsw(ipsw)
    assets = work / "firmware"
    restore = work / "restore"
    tools = root / "tools"
    py = str(python)
    checked([py, str(tools / "d22-ipsw-extract.py"), str(ipsw), "--output", str(assets),
             "--restore-product", product], log=log)
    dtb, fat, kernel = work / "device-tree.bin", work / "kernelcache.fat", work / "kernelcache.arm64"
    checked([py, str(tools / "d22-img4-extract.py"), str(assets / "devicetree.im4p"), "--lzfse", "--output", str(dtb)], log=log)
    checked([py, str(tools / "d22-img4-extract.py"), str(assets / "kernelcache.im4p"), "--lzfse", "--output", str(fat)], log=log)
    checked([py, str(tools / "d22-macho-inspect.py"), str(fat), "--extract-arm64", str(kernel)], log=log)
    checked([py, str(tools / "d22-macho-inspect.py"), str(kernel), "--check-d22-loader"], log=log)
    checked([py, str(tools / "d22-prepare-restore.py"), str(assets), "--output", str(restore)], log=log)
    if virtual:
        virtual_dtb = work / "virtual-device-tree.bin"
        checked([py, str(tools / "d22-virtual-boot-context.py"), str(dtb), "--output", str(virtual_dtb),
                 "--expect-model", product, "--virtual-bridges", "--virtual-fixed-opp"], log=log)
        dtb = virtual_dtb
    # Same empty NVV3 bank format as the genuine direct-kernel CI handoff;
    # no device-specific identity or signing material is synthesized.
    header = struct.pack("<III4BII", 0x4e565633, 8192, 1, 0x7f, 0, 1, 0, 4096, 4096)
    nvram = work / "nvram-proxy"
    nvram.write_bytes(header + b"\xff" * (8192 - len(header)))
    return {
        "D22_KERNELCACHE": str(kernel), "D22_DEVICETREE": str(dtb),
        "D22_RAMDISK": str(restore / "restore-ramdisk.raw"),
        "D22_TRUSTCACHE": str(restore / "restore-trustcache.raw"), "D22_NVRAM": str(nvram),
        "D22_RAM_SIZE": "3G", "D22_TB_SIZE": "256", "D22_BOOTARGS": "serial=3 rd=md0 -v",
    }


def inspect_installed_media(instance: Path) -> Path:
    """Explicit read-only IPSW inventory; never install runtime or launch QEMU."""
    config = instance_config(instance)
    check_host()
    runtime_files(RUNTIME_ROOT)
    ipsw = instance / "Firmware/firmware.ipsw"
    require(ipsw.is_file() and not ipsw.is_symlink(), "Local instance IPSW is missing or unsafe")
    logs = instance / "Logs"
    logs.mkdir(exist_ok=True)
    require(logs.is_dir() and not logs.is_symlink(), "Instance Logs directory is unsafe")
    product = config["product_type"]
    board = {"iPhone10,3": "d22ap", "iPhone10,6": "d221ap"}[product]
    report = logs / ("d22-installed-media-" + uuid.uuid4().hex + ".json")
    # Same verified stock helper as firmware CI, with the selected instance
    # product. It verifies the whole local archive before reading only its
    # metadata members. No Linux runtime cache, VENV, device or guest process.
    print("Inspecting local official IPSW metadata only (6.2 GB SHA-256)…", flush=True)
    with tempfile.TemporaryDirectory(prefix=".d22-inventory-", dir=logs) as scratch:
        candidate = Path(scratch) / "inventory.json"
        result = subprocess.run([
            sys.executable, "-I", "-B",
            str(RUNTIME_ROOT / "tools/d22-installed-media-inventory.py"),
            str(ipsw), "--product", product, "--output", str(candidate)
        ])
        require(result.returncode == 0,
                f"Installed-media metadata inventory failed (exit {result.returncode}); no report published")
        require(candidate.is_file() and not candidate.is_symlink() and
                0 < candidate.stat().st_size <= 256 * 1024,
                "Missing, unsafe or oversized installed-media metadata report")
        receipt = json.loads(candidate.read_text(encoding="utf-8"))
        require(isinstance(receipt, dict) and receipt.get("build") == BUILD and
                receipt.get("product") == product and receipt.get("device_class") == board and
                receipt.get("ipsw_size") == IPSW_SIZE and receipt.get("ipsw_sha256") == IPSW_SHA256 and
                receipt.get("whole_ipsw_sha256_verified") is True,
                "Installed-media report does not match the selected official 20F66 IPSW and board")
        require(receipt.get("inventory_status") in ("metadata_inventory_only", "incomplete_manifest_inventory") and
                all(receipt.get(k) is False for k in (
                    "installed_system_disk_verified", "data_volume_verified", "preboot_volume_verified",
                    "cryptex_installation_verified", "signed_system_seal_verified",
                    "authorized_boot_verified", "normal_ios_boot_verified")),
                "Installed-media report has an invalid capability status")
        # Fresh, atomic and separate from the actual diagnostic process state.
        os.link(candidate, report)
    print(f"Metadata only for {product} ({board}); installed iOS media, authorization and normal boot are NOT verified.")
    print(f"Inventory report: {report}")
    return report


def run(instance: Path, *, virtual: bool, bootfb_preview: bool = False,
        boot_text_preview: bool = False) -> int:
    require(not (bootfb_preview and boot_text_preview), "Select only one preview mode")
    bootfb_preview = bootfb_preview or boot_text_preview
    require(not bootfb_preview or virtual, "Boot framebuffer preview requires explicit virtual restore diagnostic mode")
    config = instance_config(instance)
    logs = instance / "Logs"
    logs.mkdir(exist_ok=True)
    state = logs / "d22-status.json"
    prefix = "d22-" + time.strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:8]
    log_path = logs / (prefix + ".log")
    session = {"session": prefix, "pid": os.getpid(), "start": process_start(os.getpid()),
               "instance": str(instance), "launcher": str(Path(__file__).resolve()),
               "log": log_path.name, "virtual_driver_probe": virtual, "verified_normal_ios": False,
               "product_type": config["product_type"], "bootfb_preview": bootfb_preview,
               "boot_text_preview": boot_text_preview}
    if bootfb_preview:
        session["preview_metadata"] = prefix + "-bootfb.json"
    def stage(name: str, detail: str) -> None:
        atomic_json(state, dict(session, stage=name, detail=detail))
        print(f"{name}: {detail}", flush=True)

    cache = cache_base()
    slot = cache / "instances" / config["id"]
    with held_lock(slot / "run.lock"):
        stopping = False
        def on_stop(_signum, _frame):
            nonlocal stopping
            if not stopping:
                stopping = True
                raise StopRequested()
        old = signal.signal(signal.SIGTERM, on_stop)
        try:
            atomic_json(slot / "owner.json", session)
            with log_path.open("xb", buffering=0) as log:
                stage("checking-runtime", "Checking WSL2 and the verified runtime kit; never installs host software.")
                check_host()
                members, wheel = runtime_files(RUNTIME_ROOT)
                binary, python = install_runtime(RUNTIME_ROOT, cache, members, wheel, log=log)
                stage("preparing-firmware", f"Preparing local 20F66 restore inputs for {config['product_type']}.")
                with tempfile.TemporaryDirectory(prefix="run-", dir=slot) as tmp:
                    fields = prepare(instance, Path(tmp), RUNTIME_ROOT, python, virtual,
                                     product=config["product_type"], log=log)
                    env = os.environ.copy()
                    # Ignore inherited display switches. Only this explicit
                    # diagnostic mode owns a private QMP endpoint.
                    env.update(fields, D22_QEMU=str(binary), PATH=str(python.parent) + os.pathsep + env.get("PATH", ""),
                               D22_BOOTFB_PREVIEW="0", D22_QMP_SOCKET="")
                    stage("restore-probe-running", "QEMU diagnostic running; normal installed iOS userspace and display are NOT verified.")
                    command = ["bash", str(RUNTIME_ROOT / "qemu/run-d22.sh")]
                    if bootfb_preview:
                        # Import only after the runtime kit checksum manifest
                        # has verified every file, including this module.
                        from d22_bootfb_preview import FramePreview
                        # Linux Unix sockets have a short path limit; use an
                        # owned mode-0700 native /tmp directory, never DrvFS.
                        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as private:
                            socket_path = Path(private) / "qmp.sock"
                            env.update(D22_BOOTFB_PREVIEW="text" if boot_text_preview else "1",
                                       D22_QMP_SOCKET=str(socket_path))
                            if boot_text_preview:
                                # Let XNU send its own verbose console to boot Video.
                                # The serial diagnostic remains independently selectable.
                                env["D22_BOOTARGS"] = "rd=md0 -v"
                            observer = FramePreview(socket_path, logs, prefix)
                            observer.start()
                            try:
                                status = run_process(command, cwd=RUNTIME_ROOT, env=env, log=log)
                            finally:
                                observer.close()
                    else:
                        status = run_process(command, cwd=RUNTIME_ROOT, env=env, log=log)
                stage("exited", f"Diagnostic process exited ({status}); no normal installed iOS boot certification.")
                return status if status >= 0 else 128 - status
        except (StopRequested, KeyboardInterrupt):
            stage("stopped", "Stopped the owned D22 diagnostic process.")
            return 130
        except (OSError, ValueError, RuntimeError, ImportError, subprocess.SubprocessError) as exc:
            stage("failed", str(exc))
            return 2
        finally:
            signal.signal(signal.SIGTERM, old)
            (slot / "owner.json").unlink(missing_ok=True)


def stop(instance: Path) -> int:
    config = instance_config(instance)
    slot = cache_base() / "instances" / config["id"]
    # No lock held means the probe is not running. Do not signal any numeric
    # PID from stale metadata; a different program might now own that number.
    try:
        with held_lock(slot / "run.lock"):
            print("No D22 diagnostic is running.")
            return 0
    except ProbeError:
        pass
    owner = json.loads((slot / "owner.json").read_text())
    pid = owner.get("pid")
    require(isinstance(pid, int) and pid > 1 and owner.get("instance") == str(instance), "Invalid owner record")
    require(owner.get("launcher") == str(Path(__file__).resolve()), "Owner belongs to a different runtime launcher")
    # A pidfd binds to a process rather than its reusable numeric PID.
    require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "This WSL2 kernel/Python lacks safe stop support")
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        print("No D22 diagnostic is running.")
        return 0
    try:
        require(process_start(pid) == owner.get("start"), "Owner PID was reused; no signal sent")
        require(Path(f"/proc/{pid}").stat().st_uid == os.getuid(), "Owner UID mismatch")
        args = [x.decode(errors="surrogateescape") for x in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if x]
        require(len(args) >= 4 and Path(args[1]).resolve() == Path(__file__).resolve() and args[2] == "run"
                and Path(args[3]).resolve() == instance, "Owner command does not match this diagnostic; no signal sent")
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    finally:
        os.close(fd)
    print("Stop requested for the owned diagnostic; wait for exit.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("run", "stop", "status", "check", "package-check", "inventory"))
    parser.add_argument("instance", nargs="?", type=Path)
    parser.add_argument("--virtual-driver-probe", action="store_true",
                        help="Disposable unsigned virtual DT context; not signed boot or an installed iOS system")
    previews = parser.add_mutually_exclusive_group()
    previews.add_argument("--boot-framebuffer-preview", action="store_true",
                          help="Private-QMP boot framebuffer snapshots with serial console")
    previews.add_argument("--boot-text-preview", action="store_true",
                          help="Route XNU verbose text to the guest framebuffer. Serial milestone logs will be unavailable.")
    args = parser.parse_args()
    try:
        require(args.command == "run" or not (args.boot_framebuffer_preview or args.boot_text_preview or args.virtual_driver_probe),
                "Virtual driver and boot framebuffer preview flags are only run modes")
        if args.command == "package-check":
            runtime_files(RUNTIME_ROOT)
            print("D22 runtime package integrity verified (no host check or guest boot attempted)")
            return 0
        if args.command == "check":
            check_host()
            runtime_files(RUNTIME_ROOT)
            print("WSL2 platform and D22 runtime package integrity verified (no guest boot attempted)")
            return 0
        require(args.instance is not None, "Instance directory required")
        instance = args.instance.resolve(strict=True)
        if args.command == "run":
            return run(instance, virtual=args.virtual_driver_probe, bootfb_preview=args.boot_framebuffer_preview,
                       boot_text_preview=args.boot_text_preview)
        if args.command == "stop":
            return stop(instance)
        if args.command == "inventory":
            inspect_installed_media(instance)
            return 0
        instance_config(instance)
        state = instance / "Logs/d22-status.json"
        print(state.read_text() if state.exists() else '{"stage":"not-run","verified_normal_ios":false}')
        return 0
    except (OSError, ValueError, ProbeError, subprocess.SubprocessError) as exc:
        print(f"D22 diagnostic error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
