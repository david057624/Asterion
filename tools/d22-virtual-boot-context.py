#!/usr/bin/env python3
"""Create a disposable virtual nonce handoff for D22 direct-kernel bring-up.

This is NOT an Apple-signed boot manifest or ticket. It only provides a
self-consistent boot nonce and its SHA-384 digest for an explicitly unsigned,
unpersonalized device-tree template in a virtual test machine. Never use it
with an actual device or to modify an authenticated boot context.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import secrets
import struct
import sys

CHOSEN = "/device-tree/chosen"
MANIFEST = CHOSEN + "/manifest-properties"
PROPERTY = struct.Struct("<32sI")
NODE = struct.Struct("<II")
MAX_DEPTH = 128


def virtual_context(source: bytes, nonce: bytes) -> bytes:
    if len(nonce) != 8:
        raise ValueError("virtual boot nonce must contain 8 bytes")
    # The original byte string remains unchanged. Track only the positions
    # of the two required nodes/properties and insert the new exact TLV once.
    data = bytearray(source)
    found = {}
    manifest_props = None
    all_paths = set()

    def read_node(offset: int, parent: str, depth: int) -> int:
        nonlocal manifest_props
        if depth > MAX_DEPTH or offset + NODE.size > len(data):
            raise ValueError("truncated or excessively nested device tree")
        start = offset
        count, children = NODE.unpack_from(data, offset)
        offset += NODE.size
        if count > (len(data) - offset) // PROPERTY.size:
            raise ValueError("invalid property count")
        props = {}
        for _ in range(count):
            if offset + PROPERTY.size > len(data):
                raise ValueError("truncated property header")
            key, raw_len = PROPERTY.unpack_from(data, offset)
            offset += PROPERTY.size
            name = key.split(b"\0", 1)[0]
            length = raw_len & 0x7fffffff
            padded = (length + 3) & ~3
            if not name or name in props or offset + padded > len(data):
                raise ValueError("invalid, duplicate or truncated property")
            props[name] = (offset, length)
            offset += padded
        if b"name" not in props:
            raise ValueError("device-tree node missing name")
        pos, length = props[b"name"]
        name = bytes(data[pos:pos + length]).split(b"\0", 1)[0].decode("ascii")
        if not name or "/" in name:
            raise ValueError("invalid node name")
        path = parent + "/" + name
        if path in all_paths:
            raise ValueError("duplicate device-tree node path")
        all_paths.add(path)
        if path == CHOSEN:
            found.update(props)
        if path == MANIFEST:
            manifest_props = (start, count, offset, props)
        if children > (len(data) - offset) // NODE.size:
            raise ValueError("invalid child count")
        for _ in range(children):
            offset = read_node(offset, path, depth + 1)
        return offset

    end = read_node(0, "", 0)
    if any(data[end:]):
        raise ValueError("nonzero trailing bytes after device tree")

    def chosen_value(key: bytes) -> bytes:
        if key not in found:
            raise ValueError(f"chosen node missing {key.decode()}")
        pos, length = found[key]
        return bytes(data[pos:pos + length])

    if chosen_value(b"secure-boot") != bytes(4):
        raise ValueError("refusing to modify a secure-boot device tree")
    if chosen_value(b"boot-manifest-hash") != bytes(48):
        raise ValueError("refusing to modify a personalized manifest context")
    if chosen_value(b"boot-nonce") != bytes(8):
        raise ValueError("refusing to replace existing boot nonce")
    if chosen_value(b"crypto-hash-method").rstrip(b"\0") != b"sha2-384":
        raise ValueError("unsupported virtual nonce hash method")
    if manifest_props is None:
        raise ValueError("missing manifest-properties node")
    node_start, count, insert_at, props = manifest_props
    # A static IPSW template has only name/phandle and unused slots. Reject
    # all existing manifest content, including an existing BNCH.
    if any(k not in (b"name", b"AAPL,phandle") and not k.startswith(b"Unused")
           for k in props):
        raise ValueError("refusing to modify existing manifest properties")
    nonce_pos, _ = found[b"boot-nonce"]
    data[nonce_pos:nonce_pos + 8] = nonce
    digest = hashlib.sha384(nonce).digest()
    struct.pack_into("<I", data, node_start, count + 1)
    data[insert_at:insert_at] = PROPERTY.pack(b"BNCH", len(digest)) + digest
    return bytes(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = virtual_context(args.input.read_bytes(), secrets.token_bytes(8))
        # Do not overwrite any input or previously generated context.
        with args.output.open("xb") as destination:
            destination.write(result)
        print("Created virtual D22 nonce handoff (development only; not signed).")
        return 0
    except (OSError, UnicodeError, ValueError, struct.error) as exc:
        print(f"D22 virtual boot context: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
