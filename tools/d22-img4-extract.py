#!/usr/bin/env python3
"""Extract the raw IM4P payload from an Apple IMG4/IM4P container.

This only unwraps the DER container. It does not decrypt, personalize, or
verify Apple firmware. Optional LZFSE decoding requires the Python 'lzfse'
module (pip install lzfse).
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
        if data[offset] == 0:
            raise ValueError("non-minimal ASN.1 length")
        length = int.from_bytes(data[offset:offset + count], "big")
        if length < 0x80:
            raise ValueError("non-minimal long-form ASN.1 length")
        offset += count
    else:
        length = first
    end = offset + length
    if end > len(data):
        raise ValueError("ASN.1 value extends beyond its container")
    return tag, data[offset:end], end


def extract_payload(raw: bytes) -> tuple[str, str, bytes]:
    tag, sequence, end = read_tlv(raw, 0)
    if tag != 0x30 or end != len(raw):
        raise ValueError("file is not one complete DER SEQUENCE")
    fields = []
    cursor = 0
    while cursor < len(sequence):
        field_tag, value, cursor = read_tlv(sequence, cursor)
        fields.append((field_tag, value))
    if not fields or fields[0][0] != 0x16:
        raise ValueError("not a recognised IM4P sequence")
    magic = fields[0][1].decode("ascii", "replace")
    if magic != "IM4P":
        raise ValueError(f"expected IM4P, found {magic!r}")
    if len(fields) < 4:
        raise ValueError("truncated IM4P sequence: missing type, description, or payload")
    if fields[1][0] != 0x16 or fields[2][0] != 0x16:
        raise ValueError("IM4P type and description must be IA5String values")
    fourcc = fields[1][1].decode("ascii", "replace")
    description = fields[2][1].decode("ascii", "replace")
    if fields[3][0] != 0x04:
        raise ValueError(f"expected OCTET STRING payload, found tag 0x{fields[3][0]:02x}")
    return fourcc, description, fields[3][1]


def decode_lzfse(payload: bytes) -> bytes:
    if not payload.startswith((b"bvx-", b"bvx1", b"bvx2", b"bvxn", b"bvx$")):
        raise ValueError("payload does not have a recognised LZFSE stream signature")
    try:
        import lzfse
    except ImportError as exc:
        raise ValueError(
            "LZFSE decoder is not installed; run: python3 -m pip install lzfse"
        ) from exc
    try:
        return lzfse.decompress(payload)
    except Exception as exc:
        raise ValueError(f"LZFSE decompression failed: {exc}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="extracted .img4/.im4p file")
    parser.add_argument("-o", "--output", type=Path,
                        help="output path (default: INPUT.payload or INPUT.decoded)")
    parser.add_argument("--lzfse", action="store_true",
                        help="also decompress an LZFSE payload (requires Python lzfse)")
    args = parser.parse_args()
    try:
        raw = args.input.read_bytes()
        fourcc, description, payload = extract_payload(raw)
        output = decode_lzfse(payload) if args.lzfse else payload
        suffix = ".decoded" if args.lzfse else ".payload"
        destination = args.output or args.input.with_name(args.input.name + suffix)
        destination.write_bytes(output)
        print(f"IM4P type: {fourcc}")
        print(f"Description: {description}")
        print(f"Container bytes: {len(raw):,}")
        print(f"Payload bytes: {len(payload):,}")
        print(f"Output bytes: {len(output):,}")
        print(f"Payload prefix: {payload[:16].hex(' ')}")
        print(f"Decryption: not performed")
        print(f"Output: {destination}")
        return 0
    except (OSError, ValueError) as exc:
        print(f"IMG4 extraction failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
