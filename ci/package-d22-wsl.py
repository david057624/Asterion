#!/usr/bin/env python3
"""Build a Windows-installable WSL2 D22 runtime kit from one CI build.

No Apple firmware belongs in this kit. Only explicit launcher/tools, the
built Linux QEMU binary, corresponding source/rebuild materials and the
matching offline Linux CPython wheel are copied.
"""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import re
import shutil
import sys
import tarfile

LZFSE_WHEEL = "lzfse-0.4.2.post1-cp310-cp310-manylinux2014_x86_64.manylinux_2_17_x86_64.manylinux_2_28_x86_64.whl"
LZFSE_SHA256 = "c0c383a8ddf31c8300646622802584e180d96476d3728ea91ee57be8fe4ec3e6"

FILES = (
    "qemu/run-d22.sh", "qemu/d22-wsl-probe.py", "qemu/d22_bootfb_preview.py",
    "tools/d22-ipsw-extract.py", "tools/d22-img4-extract.py",
    "tools/d22-macho-inspect.py", "tools/d22-prepare-restore.py",
    "tools/d22-virtual-boot-context.py", "tools/d22-installed-media-inventory.py",
    "tools/d22-raw-media-validate.py",
)


def checksum(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def copy(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        raise ValueError(f"Missing/unsafe runtime source: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def verify_source_archive(artifact: Path) -> None:
    # Corresponding GPL source must actually be present, not a URL or a
    # placeholder. Do not extract or execute the source tar. The patched
    # machine and PMGR model are mandatory, and Apple payloads are excluded.
    required = {"COPYING", "configure", "hw/arm/t8015-idevice.c", "hw/misc/apple-pmgr.c"}
    seen = set()
    with tarfile.open(artifact / "sources/qemu-corresponding-source.tar.gz", "r:gz") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            parts = Path(name).parts
            if Path(name).is_absolute() or ".." in parts:
                raise ValueError(f"Unsafe corresponding-source member: {name}")
            if Path(name).suffix.lower() in {".ipsw", ".im4p", ".img4", ".dmg", ".trustcache"} or "sysimage" in parts:
                raise ValueError(f"Firmware asset unexpectedly present in QEMU source archive: {name}")
            if name in required:
                if not member.isfile() or member.size == 0:
                    raise ValueError(f"Incomplete corresponding-source member: {name}")
                seen.add(name)
                if name == "COPYING":
                    f = archive.extractfile(member)
                    if not f or f.read() != (artifact / "sources/COPYING").read_bytes():
                        raise ValueError("QEMU source and packaged license disagree")
    if seen != required:
        raise ValueError("QEMU corresponding-source tar is missing required patched build sources")


def package(root: Path, artifact: Path, wheels: Path, destination: Path, revision: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Expected exact source Git revision")
    if destination.exists():
        raise ValueError("Destination must not exist")
    candidates = [p for p in wheels.glob("lzfse-*.whl") if re.fullmatch(r"lzfse-[A-Za-z0-9_.+-]+\.whl", p.name)]
    if len(candidates) != 1 or candidates[0].name != LZFSE_WHEEL or checksum(candidates[0]) != LZFSE_SHA256:
        raise ValueError("Offline lzfse wheel does not match pinned official CPython 3.10 x86_64 wheel")
    verify_source_archive(artifact)
    destination.mkdir(parents=True)
    for name in (*FILES, "LICENSE"):
        copy(root / name, destination / name)
    for name in ("bin/qemu-system-aarch64", "bin/ldd.txt", "sources/qemu-corresponding-source.tar.gz", "sources/COPYING"):
        copy(artifact / name, destination / name)
    # Full rebuild recipe from the same checkout, rather than linking to a
    # moving branch. The corresponding-source tar already contains the
    # patched QEMU tree and the submodule content used by its build.
    copy(root / "ci/build-d22-qemu.sh", destination / "sources/rebuild/ci/build-d22-qemu.sh")
    copy(root / "qemu/run-d22.sh", destination / "sources/rebuild/qemu/run-d22.sh")
    for path in sorted((root / "patches/d22-qemu").rglob("*")):
        if path.is_file():
            copy(path, destination / "sources/rebuild" / path.relative_to(root))
    copy(candidates[0], destination / "wheels" / candidates[0].name)
    (destination / "BUILD.txt").write_text(
        f"Asterion source revision: {revision}\n"
        "Platform: Windows 11 with WSL2 Ubuntu-22.04 x86_64 (Linux ELF)\n"
        "QEMU source: sources/qemu-corresponding-source.tar.gz\n"
        "Build instructions and overlays: sources/rebuild/\n"
        "No Apple IPSW, kernelcache, ramdisk, device tree or trust cache is packaged.\n"
        "Experimental restore diagnostic; not an installed-system or signed boot.\n", encoding="utf-8")
    entries = [p for p in destination.rglob("*") if p.is_file()]
    (destination / "SHA256SUMS").write_text("".join(
        f"{checksum(path)}  {path.relative_to(destination).as_posix()}\n"
        for path in sorted(entries)), encoding="ascii")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "artifact", "wheels", "destination"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    try:
        package(args.root, args.artifact, args.wheels, args.destination, args.revision)
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"D22 runtime packaging: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
