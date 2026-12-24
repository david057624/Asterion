#!/usr/bin/env python3
"""Inspect a Mach-O kernelcache and extract its ARM64 slice from a FAT binary."""
from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path

CPU_TYPE_ARM64 = 0x0100000C
MH_MAGIC_64 = 0xFEEDFACF
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
FAT_CIGAM = 0xBEBAFECA
FAT_CIGAM_64 = 0xBFBAFECA
LC_SEGMENT_64 = 0x19
LC_UNIXTHREAD = 0x5
LC_ENCRYPTION_INFO = 0x21
LC_ENCRYPTION_INFO_64 = 0x2C


def parse_fat(data: bytes) -> list[dict]:
    if len(data) < 8:
        raise ValueError("truncated FAT header")
    magic_be = struct.unpack_from(">I", data)[0]
    if magic_be in (FAT_MAGIC, FAT_MAGIC_64):
        endian = ">"
        is_64 = magic_be == FAT_MAGIC_64
    elif magic_be in (FAT_CIGAM, FAT_CIGAM_64):
        endian = "<"
        is_64 = magic_be == FAT_CIGAM_64
    else:
        raise ValueError("input is not a supported universal/FAT Mach-O")
    count = struct.unpack_from(endian + "I", data, 4)[0]
    entry_size = 32 if is_64 else 20
    if count == 0 or count > 128 or 8 + count * entry_size > len(data):
        raise ValueError("invalid or truncated FAT architecture table")
    result = []
    for i in range(count):
        pos = 8 + i * entry_size
        if is_64:
            cputype, subtype, offset, size, align, _reserved = struct.unpack_from(
                endian + "iiQQII", data, pos
            )
        else:
            cputype, subtype, offset, size, align = struct.unpack_from(
                endian + "iiIII", data, pos
            )
        if size == 0 or offset > len(data) or size > len(data) - offset:
            raise ValueError(f"FAT architecture {i} has an invalid slice range")
        result.append({
            "index": i, "cputype": cputype, "cpusubtype": subtype,
            "offset": offset, "size": size, "align": align,
            "is_arm64": cputype == CPU_TYPE_ARM64,
        })
    return result


def inspect_thin(data: bytes) -> dict:
    if len(data) < 32:
        raise ValueError("truncated 64-bit Mach-O header")
    magic, cputype, subtype, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from(
        "<IiiIIIII", data
    )
    if magic != MH_MAGIC_64:
        raise ValueError(f"ARM64 slice does not start with MH_MAGIC_64 (0x{magic:08x})")
    if cputype != CPU_TYPE_ARM64:
        raise ValueError(f"slice CPU type is 0x{cputype & 0xffffffff:08x}, not ARM64")
    if ncmds > 65535 or sizeofcmds > len(data) - 32:
        raise ValueError("Mach-O load-command table is out of bounds")
    cursor = 32
    commands = []
    segments = []
    entrypoint = None
    encryption = []
    for index in range(ncmds):
        if cursor + 8 > 32 + sizeofcmds:
            raise ValueError("truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from("<II", data, cursor)
        if cmdsize < 8 or cursor + cmdsize > 32 + sizeofcmds:
            raise ValueError(f"invalid Mach-O load command size at index {index}")
        commands.append({"cmd": f"0x{cmd:08x}", "size": cmdsize})
        if cmd == LC_SEGMENT_64:
            if cmdsize < 72:
                raise ValueError("truncated LC_SEGMENT_64")
            raw_name = data[cursor + 8:cursor + 24].split(b"\0", 1)[0]
            name = raw_name.decode("ascii", "replace")
            vmaddr, vmsize, fileoff, filesize = struct.unpack_from("<QQQQ", data, cursor + 24)
            file_range_valid = fileoff <= len(data) and filesize <= len(data) - fileoff
            segments.append({
                "name": name, "vmaddr": vmaddr, "vmsize": vmsize,
                "fileoff": fileoff, "filesize": filesize,
                "file_range_valid": file_range_valid,
                "size_valid": filesize <= vmsize,
                "vm_range_valid": vmaddr <= 0xFFFFFFFFFFFFFFFF - vmsize,
            })
        elif cmd == LC_UNIXTHREAD:
            # The pinned D22 loader reads the ARM64 PC from cmd + 0x10 + 32*8.
            if cmdsize < 0x10 + 33 * 8:
                raise ValueError("LC_UNIXTHREAD is too small for the D22 loader's ARM64 PC read")
            entrypoint = struct.unpack_from("<Q", data, cursor + 0x10 + 32 * 8)[0]
        elif cmd in (LC_ENCRYPTION_INFO, LC_ENCRYPTION_INFO_64):
            if cmdsize < 20:
                raise ValueError("truncated Mach-O encryption-info command")
            cryptoff, cryptsize, cryptid = struct.unpack_from("<III", data, cursor + 8)
            encryption.append({
                "cryptoff": cryptoff, "cryptsize": cryptsize, "cryptid": cryptid,
                "encrypted": cryptid != 0,
                "crypt_range_valid": cryptoff <= len(data) and cryptsize <= len(data) - cryptoff,
            })
        cursor += cmdsize
    if cursor != 32 + sizeofcmds:
        raise ValueError("Mach-O load commands do not consume sizeofcmds exactly")
    segment_ranges_valid = all(
        seg["file_range_valid"] and seg["size_valid"] and seg["vm_range_valid"] for seg in segments
    )
    entrypoint_in_segment = (
        entrypoint is not None and any(
            seg["vmaddr"] <= entrypoint < seg["vmaddr"] + seg["vmsize"]
            for seg in segments
        )
    )
    encrypted = any(item["encrypted"] for item in encryption)
    encryption_status = (
        "encrypted" if encrypted else
        "not-marked-encrypted" if encryption else "unknown-no-encryption-command"
    )
    structural_checks_pass = (
        entrypoint is not None and entrypoint_in_segment and segment_ranges_valid
    )
    return {
        "format": "thin 64-bit Mach-O",
        "cputype": f"0x{cputype & 0xffffffff:08x}",
        "cpusubtype": subtype,
        "filetype": filetype,
        "ncmds": ncmds,
        "sizeofcmds": sizeofcmds,
        "flags": f"0x{flags:08x}",
        "reserved": reserved,
        "file_bytes": len(data),
        "load_commands": commands,
        "segments": segments,
        "encryption_info": encryption,
        "d22_loader_check": {
            "has_unixthread": entrypoint is not None,
            "entrypoint_vmaddr": entrypoint,
            "entrypoint_in_segment": entrypoint_in_segment,
            "segment_ranges_valid": segment_ranges_valid,
            "encrypted": encrypted if encryption else None,
            "encryption_status": encryption_status,
            "structural_checks_pass": structural_checks_pass,
            "loader_compatible": (
                structural_checks_pass and not encrypted if encryption else None
            ),
            "note": (
                "Structural compatibility only; this does not prove that XNU "
                "will boot or that the device tree and machine model are correct."
            ),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--extract-arm64", type=Path, metavar="OUTPUT",
                        help="extract the ARM64 slice from a universal binary")
    parser.add_argument("--json", type=Path, help="also write the inspection report")
    parser.add_argument("--check-d22-loader", action="store_true",
                        help="fail unless input is a structurally safe thin ARM64 Mach-O for the pinned D22 loader")
    args = parser.parse_args()
    try:
        raw = args.input.read_bytes()
        report = {"input": str(args.input), "input_bytes": len(raw)}
        is_fat = len(raw) >= 4 and raw[:4] in (
            b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf",
            b"\xbe\xba\xfe\xca", b"\xbf\xba\xfe\xca",
        )
        if args.check_d22_loader and is_fat:
            raise ValueError("--check-d22-loader requires the extracted thin ARM64 Mach-O, not a universal/FAT file")
        if is_fat:
            arches = parse_fat(raw)
            report["format"] = "universal/FAT Mach-O"
            report["architectures"] = arches
            arm = [a for a in arches if a["is_arm64"]]
            if not arm:
                raise ValueError("universal binary contains no ARM64 slice")
            if len(arm) != 1:
                raise ValueError("universal binary contains multiple ARM64 slices; selection is ambiguous")
            selected = arm[0]
            slice_bytes = raw[selected["offset"]:selected["offset"] + selected["size"]]
            report["selected_arm64"] = selected
            report["arm64"] = inspect_thin(slice_bytes)
            if args.extract_arm64:
                args.extract_arm64.write_bytes(slice_bytes)
                report["extracted_arm64"] = str(args.extract_arm64)
        else:
            report["arm64"] = inspect_thin(raw)
            if args.extract_arm64:
                raise ValueError("--extract-arm64 is only valid for a universal/FAT binary")
        if args.check_d22_loader:
            check = report["arm64"]["d22_loader_check"]
            if not check["structural_checks_pass"]:
                raise ValueError("D22 loader preflight failed: missing/invalid LC_UNIXTHREAD entrypoint or invalid segment ranges")
            if check["encryption_status"] == "encrypted":
                raise ValueError("D22 loader preflight failed: Mach-O is marked encrypted")
            if check["encryption_status"] == "unknown-no-encryption-command":
                print("D22 loader preflight: WARNING: no encryption-info command; plaintext status remains unverified.", file=sys.stderr)
            else:
                print("D22 loader preflight: structural checks passed; encryption metadata says not marked encrypted.", file=sys.stderr)
        rendered = json.dumps(report, indent=2)
        print(rendered)
        if args.json:
            args.json.write_text(rendered + "\n", encoding="utf-8")
        return 0
    except (OSError, ValueError, struct.error) as exc:
        print(f"D22 Mach-O inspection failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
