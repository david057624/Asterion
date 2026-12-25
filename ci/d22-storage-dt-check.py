#!/usr/bin/env python3
"""Independently verify exact ADT storage layout for the isolated probe."""
from __future__ import annotations
import argparse
import json
import struct
from pathlib import Path

def parse(data: bytes):
    found = {}
    def node(off, parent, depth):
        if depth > 64 or off + 8 > len(data):
            raise ValueError("truncated/deep ADT")
        count, children = struct.unpack_from("<II", data, off)
        off += 8
        if count > 1024 or children > 4096:
            raise ValueError("invalid ADT count")
        props = {}
        for _ in range(count):
            if off + 36 > len(data):
                raise ValueError("truncated property")
            name, raw_len = struct.unpack_from("<32sI", data, off)
            off += 36
            size = raw_len & 0x7fffffff
            padded = (size + 3) & ~3
            if off + padded > len(data):
                raise ValueError("truncated value")
            key = name.split(b"\0", 1)[0].decode("ascii")
            if key in props:
                raise ValueError("duplicate property")
            props[key] = data[off:off+size]
            off += padded
        name = props["name"].split(b"\0", 1)[0].decode("ascii")
        path = parent + "/" + name
        if path in found:
            raise ValueError("duplicate node")
        found[path] = props
        for _ in range(children):
            off = node(off, path, depth + 1)
        return off
    node(0, "", 0)
    return found

def check(data: bytes):
    nodes = parse(data)
    root = nodes["/device-tree/arm-io"]
    ans = nodes["/device-tree/arm-io/ans"]
    sart = nodes["/device-tree/arm-io/sart-ans"]
    assert ans["compatible"] == b"iop-ans2,t8015\0"
    assert sart["compatible"] == b"sart,t8015\0"
    ranges = list(struct.iter_unpack("<QQQ", root["ranges"]))
    def trans(props, idx, want_len):
        off, ln = list(struct.iter_unpack("<QQ", props["reg"]))[idx]
        assert ln == want_len
        fits = [target + (off-base) for base, target, span in ranges
                if base <= off and ln <= span - (off-base)]
        assert len(fits) == 1 and fits[0] + ln < (1 << 64)
        return fits[0]
    ans_base = trans(ans,0,0xc000)
    coproc = trans(ans,1,0x2000)
    control = trans(ans,2,4)
    nvme = trans(ans,3,0x60000)
    sart_base = trans(sart,0,0x8000)
    irq = [v[0] for v in struct.iter_unpack("<I", ans["interrupts"])]
    assert (ans_base,coproc,control,nvme,sart_base) == (0x257000000,0x259d20000,
                                                            0x259d20044,0x259cc0000,0x259c50000)
    assert sorted(irq) == [265,266,267,268,270]
    return {
        "ans_bus": hex(ans_base), "mailbox": hex(ans_base+0x8000),
        "control": hex(control), "nvme": hex(nvme), "sart": hex(sart_base),
        "adt_interrupt_order": irq, "linux_mailbox_irq_names": {
            "send_empty": 265, "send_not_empty": 266, "recv_empty": 267,
            "recv_not_empty": 268, "nvme": 270
        },
        "mapping_scope": "structural DT validation; no actual device functionality",
    }

if __name__ == "__main__":
    ap=argparse.ArgumentParser();ap.add_argument("dtb", type=Path)
    args=ap.parse_args()
    print(json.dumps(check(args.dtb.read_bytes()),indent=2))
