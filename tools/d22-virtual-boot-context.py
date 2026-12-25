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


def virtual_context(source: bytes, nonce: bytes, *, virtual_bridges: bool = False,
                    virtual_fixed_opp: bool = False, expect_model: str | None = None) -> bytes:
    if len(nonce) != 8:
        raise ValueError("virtual boot nonce must contain 8 bytes")
    if virtual_fixed_opp and not virtual_bridges:
        raise ValueError("virtual fixed OPP requires the virtual bridge profile")
    # The original byte string remains unchanged. Track only the positions
    # of the two required nodes/properties and insert the new exact TLV once.
    data = bytearray(source)
    found = {}
    manifest_props = None
    pmgr_props = None
    all_paths = set()

    def read_node(offset: int, parent: str, depth: int) -> int:
        nonlocal manifest_props, pmgr_props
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
        if depth == 0 and expect_model is not None:
            pos, length = props.get(b"model", (0, 0))
            model = bytes(data[pos:pos + length]).rstrip(b"\0")
            if path != "/device-tree" or model != expect_model.encode("ascii"):
                raise ValueError(f"Decoded device tree does not match {expect_model}")
        if path == CHOSEN:
            found.update(props)
        if path == MANIFEST:
            manifest_props = (start, count, offset, props)
        if path == "/device-tree/arm-io/pmgr":
            pmgr_props = (start, count, offset, props)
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
    insertions = [(insert_at, PROPERTY.pack(b"BNCH", len(digest)) + digest)]

    if virtual_bridges:
        # The virtual PMGR bridge backing model has reset-zero registers
        # and no physical clock/fabric training. Publish one reset-value
        # write for each mandatory bridge, without changing the original
        # optional mask or pretending to have captured Apple tunables.
        if pmgr_props is None:
            raise ValueError("missing D22 PMGR node")
        start, nprops, insertion, pmgr = pmgr_props
        def pmgr_value(key: bytes) -> bytes:
            if key not in pmgr:
                raise ValueError(f"PMGR node missing {key.decode()}")
            pos, length = pmgr[key]
            return bytes(data[pos:pos + length])
        if pmgr_value(b"compatible") != b"pmgr1,t8015\0":
            raise ValueError("virtual bridges require the T8015 topology")
        if any(key.startswith(b"bridge-settings") for key in pmgr):
            raise ValueError("refusing to modify existing PMGR bridge configuration")
        count, = struct.unpack("<I", pmgr_value(b"#bridges"))
        first, = struct.unpack("<I", pmgr_value(b"bridge-reg-index"))
        optional, = struct.unpack("<I", pmgr_value(b"optional-bridge-mask"))
        regs = pmgr_value(b"reg")
        if len(regs) % 16 or count != 13 or first != 19 or optional != 0x800 or first + count > len(regs) // 16:
            raise ValueError("unexpected iOS 16.5 D22 bridge topology")
        records = []
        for bridge in range(count):
            if optional & (1 << bridge):
                continue
            _, size = struct.unpack_from("<QQ", regs, (first + bridge) * 16)
            if size < 4 or size % 4:
                raise ValueError("invalid bridge MMIO aperture")
            # A single offset/value pair selecting the virtual reset state.
            value = struct.pack("<II", 0, 0)
            key = f"bridge-settings-{bridge}".encode("ascii")
            records.append(PROPERTY.pack(key, len(value)) + value)
        if virtual_fixed_opp:
            # This virtual backend does not perform DVFS. Provide one
            # explicit virtual operating point for the two CPU domains
            # which iBoot normally populates. The advertised fixed clock
            # derives from the template; nominal voltage is virtual only,
            # not an Apple silicon characterization or hardware setting.
            domains = pmgr_value(b"perf-domains")
            if len(domains) % 28:
                raise ValueError("invalid D22 performance-domain descriptors")
            names = {domains[i]: (domains[i+2], domains[i+12:i+28].split(b"\0", 1)[0])
                     for i in range(0, len(domains), 28)
                     if domains[i] in (1, 5)}
            if names != {1: (1, b"ECPU"), 5: (1, b"PCPU")}:
                raise ValueError("unexpected virtual CPU performance-domain topology")
            mhz, = struct.unpack("<I", pmgr_value(b"mcx-fast-pcpu-frequency"))
            if not 100 <= mhz <= 4000:
                raise ValueError("unexpected static CPU clock hint")
            # Type-1 CPU domains use a Q16 nanosecond period, not hertz.
            # XNU's T8015 PMGR parser decodes MHz as 65536000 / period.
            # The previous hertz encoding rounded to 0 MHz and caused
            # the genuine pFreqMHz > 0 assertion.
            period = 65_536_000 // mhz
            if 65_536_000 // period != mhz:
                raise ValueError("unrepresentable virtual CPU clock hint")
            for domain in (1, 5):
                key = f"voltage-states{domain}".encode("ascii")
                if key in pmgr:
                    raise ValueError("refusing to replace existing voltage-state data")
                value = struct.pack("<II", period, 1000)
                records.append(PROPERTY.pack(key, len(value)) + value)
        struct.pack_into("<I", data, start, nprops + len(records))
        insertions.append((insertion, b"".join(records)))

    # Apply from the back to keep all offsets in the original tree valid.
    for offset, value in sorted(insertions, reverse=True):
        data[offset:offset] = value
    return bytes(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--expect-model", choices=("iPhone10,3", "iPhone10,6"),
                        help="check the decoded root model before creating the virtual context")
    parser.add_argument("--virtual-bridges", action="store_true",
                        help="also describe the modeled reset-zero virtual bridge registers (not physical tunables)")
    parser.add_argument("--virtual-fixed-opp", action="store_true",
                        help="also provide a single virtual CPU operating point; requires --virtual-bridges")
    args = parser.parse_args()
    try:
        result = virtual_context(args.input.read_bytes(), secrets.token_bytes(8),
                                 virtual_bridges=args.virtual_bridges,
                                 virtual_fixed_opp=args.virtual_fixed_opp, expect_model=args.expect_model)
        # Do not overwrite any input or previously generated context.
        with args.output.open("xb") as destination:
            destination.write(result)
        print("Created virtual D22 nonce handoff (development only; not signed).")
        if args.expect_model:
            print(f"Verified decoded device tree model {args.expect_model}.")
        if args.virtual_bridges:
            print("Added reset-value virtual bridge setup only; no physical calibration.")
        if args.virtual_fixed_opp:
            print("Added one virtual CPU clock point; no physical DVFS model or calibration.")
        return 0
    except (OSError, UnicodeError, ValueError, struct.error) as exc:
        print(f"D22 virtual boot context: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
