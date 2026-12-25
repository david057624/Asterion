#!/usr/bin/env python3
"""Prepare genuine D22 restore ramdisk/trustcache payloads for direct boot.

Use the manifest-referenced assets produced by d22-ipsw-extract.py. Verify
their raw archive digests, strictly unwrap the plain IM4P containers and
validate the APFS image and trust-cache record sizes. This tool does not
decrypt, personalize, sign, or modify a trust cache or Apple payload.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys

_SPEC = importlib.util.spec_from_file_location(
    "d22_img4_extract", Path(__file__).with_name("d22-img4-extract.py")
)
_IMG4 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_IMG4)

COMPONENTS = {
    "restore-ramdisk": ("restore-ramdisk.dmg", "rdsk", "restore-ramdisk.raw"),
    "restore-trustcache": ("restore-trustcache.trustcache", "rtsc", "restore-trustcache.raw"),
    "static-trustcache": ("static-trustcache.trustcache", "trst", "static-trustcache.raw"),
}


def unwrap_plain_im4p(raw: bytes, expected_type: str) -> bytes:
    # Refuse trailing keybags, compression descriptors and other fields
    # until explicitly supported; the verified 20F66 assets are plain.
    tag, contents, end = _IMG4.read_tlv(raw, 0)
    if tag != 0x30 or end != len(raw):
        raise ValueError("not a complete IM4P container")
    fields = []
    cursor = 0
    while cursor < len(contents):
        field_tag, value, cursor = _IMG4.read_tlv(contents, cursor)
        fields.append((field_tag, value))
    if len(fields) != 4 or [f[0] for f in fields] != [0x16, 0x16, 0x16, 0x04]:
        raise ValueError("unexpected IM4P fields; encrypted/compressed inputs require separate preparation")
    if fields[0][1] != b"IM4P" or fields[1][1] != expected_type.encode("ascii"):
        raise ValueError(f"expected IM4P type {expected_type}")
    return fields[3][1]


def verify_component(raw: bytes, component: dict) -> None:
    digest = bytes.fromhex(component.get("digest") or "")
    algorithm = {20: "sha1", 32: "sha256", 48: "sha384"}.get(len(digest))
    if algorithm is None or not component.get("archive_digest_matches"):
        raise ValueError("no verified BuildManifest archive digest")
    if hashlib.new(algorithm, raw).digest() != digest:
        raise ValueError("component does not match BuildManifest archive digest")


def apfs_geometry(payload: bytes) -> dict:
    if len(payload) < 4096 or payload[32:36] != b"NXSB":
        raise ValueError("restore ramdisk is not a raw APFS container")
    blocksize, blocks = struct.unpack_from("<IQ", payload, 36)
    if blocksize not in (4096, 8192, 16384, 32768, 65536) or blocks == 0:
        raise ValueError("invalid APFS container geometry")
    if blocksize * blocks != len(payload):
        raise ValueError("APFS container geometry does not match payload length")
    return {"format": "APFS", "block_size": blocksize, "blocks": blocks}


def trustcache_info(payload: bytes) -> dict:
    if len(payload) < 24:
        raise ValueError("trustcache header truncated")
    version = struct.unpack_from("<I", payload, 0)[0]
    count = struct.unpack_from("<I", payload, 20)[0]
    entry_size = {1: 22, 2: 24}.get(version)
    if entry_size is None or not count or 24 + count * entry_size != len(payload):
        raise ValueError("invalid or unsupported trustcache layout")
    return {"version": version, "entries": count, "entry_size": entry_size}


def prepare(firmware: Path, output: Path) -> dict:
    metadata = json.loads((firmware / "buildmanifest-metadata.json").read_text())
    if metadata.get("product_build_version") != "20F66":
        raise ValueError("currently verified only for iOS 16.5 build 20F66")
    if metadata.get("device_class", "").lower() not in ("d22ap", "d221ap"):
        raise ValueError("not a D22-family BuildIdentity")
    output.mkdir(parents=True, exist_ok=True)
    report = {"build": "20F66", "device_class": metadata["device_class"],
              "components": {}, "scope": "structural and archive-digest verification; not signed boot authorization"}
    # Validate everything before writing any output.
    prepared = []
    for label, (filename, fourcc, destination) in COMPONENTS.items():
        raw = (firmware / filename).read_bytes()
        verify_component(raw, metadata["components"][label])
        payload = unwrap_plain_im4p(raw, fourcc)
        info = apfs_geometry(payload) if fourcc == "rdsk" else trustcache_info(payload)
        report["components"][label] = {
            **info, "payload_size": len(payload),
            "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "output": destination,
        }
        prepared.append((output / destination, payload))
    if any(path.exists() for path, _ in prepared) or (output / "restore-inputs.json").exists():
        raise ValueError("output already exists; choose a fresh directory")
    for path, payload in prepared:
        with path.open("xb") as f:
            f.write(payload)
    (output / "restore-inputs.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path, help="directory from d22-ipsw-extract.py")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        report = prepare(args.firmware, args.output)
        print(json.dumps(report, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, struct.error) as exc:
        print(f"D22 restore preparation: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
