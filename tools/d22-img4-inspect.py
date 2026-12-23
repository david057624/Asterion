#!/usr/bin/env python3
"""Inspect Apple IMG4/IM4P DER containers without decrypting their payloads.

This tool reports the IM4P FourCC, description, payload length and leading
bytes. It deliberately does not attempt firmware decryption or signature
verification.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys


def read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    if offset >= len(data):
        raise ValueError("truncated ASN.1 tag")
    tag = data[offset]
    offset += 1
    if offset >= len(data):
        raise ValueError("truncated ASN.1 length")
    first = data[offset]
    offset += 1
    if first & 0x80:
        count = first & 0x7F
        if count == 0:
            raise ValueError("indefinite ASN.1 lengths are unsupported")
        if count > 8 or offset + count > len(data):
            raise ValueError("invalid or truncated ASN.1 length")
        length = int.from_bytes(data[offset:offset + count], "big")
        offset += count
    else:
        length = first
    end = offset + length
    if end > len(data):
        raise ValueError("ASN.1 value extends beyond its container")
    return tag, data[offset:end], end


def inspect(path: Path) -> None:
    raw = path.read_bytes()
    tag, sequence, end = read_tlv(raw, 0)
    if tag != 0x30 or end != len(raw):
        raise ValueError("file is not one complete DER SEQUENCE")

    fields = []
    cursor = 0
    while cursor < len(sequence):
        field_tag, value, cursor = read_tlv(sequence, cursor)
        fields.append((field_tag, value))

    if len(fields) < 4 or fields[0][0] != 0x16:
        raise ValueError("not a recognised IM4P sequence")
    magic = fields[0][1].decode("ascii", "replace")
    if magic != "IM4P":
        raise ValueError(f"expected IM4P, found {magic!r}")
    fourcc = fields[1][1].decode("ascii", "replace")
    description = fields[2][1].decode("ascii", "replace")
    payload_tag, payload = fields[3]
    if payload_tag != 0x04:
        raise ValueError(f"expected OCTET STRING payload, found tag 0x{payload_tag:02x}")

    print(f"{path}:")
    print(f"  container: {magic}")
    print(f"  payload type: {fourcc}")
    print(f"  description: {description}")
    print(f"  payload bytes: {len(payload):,}")
    print(f"  payload prefix: {payload[:24].hex(' ')}")
    if len(fields) > 4:
        print(f"  trailing ASN.1 fields: {len(fields) - 4}")
    print("  decryption: not performed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            inspect(path)
        except (OSError, ValueError) as exc:
            failed = True
            print(f"{path}: ERROR: {exc}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
