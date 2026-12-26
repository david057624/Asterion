#!/usr/bin/env python3
"""Synthetic one-SID JPEG0 DART QTest regression; no guest or JPEG codec."""
from __future__ import annotations
import argparse
import importlib.util
import json
import os
import socket
import struct
import subprocess
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = 0x222004000
CMD, SELECT = BASE + 0x20, BASE + 0x34
FAULT, AXI_ID, FAULT_IOVA = BASE + 0x40, BASE + 0x4c, BASE + 0x50
TCR, TTBR0 = BASE + 0x100, BASE + 0x200
AIC_HW = 0x232100000 + 0x4200 + 4 * (272 // 32)
IRQ = 1 << (272 % 32)
ROOT1, L2_1, PAGE_A, PAGE_B = (0x50000000 + 0x1000*i for i in range(4))
ROOT3, L2_3, PAGE_C = (0x50000000 + 0x1000*i for i in range(4, 7))
IOVA1, IOVA3 = 0x41234abc, 0xf1234abc
INVALID_ROOT, INVALID_TABLE, INVALID_LEAF = 1, 2, 4
WRITE_DENIED, READ_DENIED = 8, 16
READ, WRITE = 1, 2
SUCCESS, REJECTED = 1, 2
MODE = "ASTERION_D22_DART_JPEG0_QTEST_MODE_ONLY"
REJECT = "ASTERION_D22_DART_JPEG0_QTEST_REJECTED: "
FIXTURE = "/machine/dart-jpeg0-fixture"


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class QMP:
    """Private Unix-domain QMP, no TCP, no guest execution commands."""
    def __init__(self, path, process):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(45)
        deadline = time.monotonic() + 45
        while True:
            try:
                self.sock.connect(str(path))
                break
            except (FileNotFoundError, ConnectionRefusedError):
                if process.poll() is not None or time.monotonic() >= deadline:
                    self.sock.close()
                    raise
                time.sleep(0.05)
        self.file = self.sock.makefile("rwb")
        self.id = 0
        assert "QMP" in self.read()
        self.command("qmp_capabilities")

    def read(self):
        raw = self.file.readline()
        if not raw:
            raise RuntimeError("QMP unexpectedly closed")
        return json.loads(raw)

    def command(self, name, arguments=None, *, error=False):
        self.id += 1
        request = {"execute": name, "id": self.id}
        if arguments is not None:
            request["arguments"] = arguments
        self.file.write(json.dumps(request).encode() + b"\n")
        self.file.flush()
        while True:
            result = self.read()
            if "event" in result:
                continue
            assert result.get("id") == self.id, result
            if error:
                assert "error" in result, result
                return result["error"]
            assert "return" in result, result
            return result["return"]

    def get(self, prop, *, error=False):
        return self.command("qom-get", {"path": FIXTURE, "property": prop}, error=error)

    def set(self, prop, value, *, error=False):
        self.command("qom-set", {"path": FIXTURE, "property": prop, "value": value}, error=error)

    def close(self):
        try:
            self.file.close()
        finally:
            self.sock.close()


def put32(q, addr, value):
    q.wr(addr, struct.pack("<I", value))


def get32(q, addr):
    return struct.unpack("<I", q.rd(addr, 4))[0]


def put64(q, addr, value):
    q.wr(addr, struct.pack("<Q", value))


def l1_entry(root, iova):
    return root + 8 * ((iova >> 21) & 0x1ff)


def l2_entry(table, iova):
    return table + 8 * ((iova >> 12) & 0x1ff)


def map_page(q, root, table, iova, page, flags=0):
    put64(q, l1_entry(root, iova), table | 3)
    put64(q, l2_entry(table, iova), page | 3 | flags)


def set_root(q, index, root):
    q.wl(TTBR0 + 4*index, 0x80000000 | (root >> 12))


def invalidate(q):
    q.wl(SELECT, 1)
    q.wl(CMD, 0x1002)
    assert q.rl(CMD) == 0


def fault_line(q, active):
    assert bool(q.rl(AIC_HW) & IRQ) == active


def clean(q):
    assert q.rl(FAULT) == 0
    fault_line(q, False)


def transfer(m, iova, op, expected, data=None):
    m.set("fixture-iova", iova)
    before = m.get("fixture-data") if op == READ and expected == REJECTED else None
    if data is not None:
        m.set("fixture-data", data)
    m.set("fixture-transfer", op)
    assert m.get("fixture-result") == expected
    if before is not None:
        assert m.get("fixture-data") == before


def fetch(m, iova, expected):
    transfer(m, iova, READ, SUCCESS)
    assert m.get("fixture-data") == expected


def expect_fault(q, iova, cause, write=False):
    expected = 0x80000000 | (0x400 if write else 0) | cause
    assert q.rl(FAULT) == expected
    assert q.rl(AXI_ID) == 0x4a
    assert q.rl(FAULT_IOVA) == iova
    fault_line(q, True)
    return expected


def ack(q, value):
    q.wl(FAULT, value)
    clean(q)


def positive(q, m):
    # Scratch pages are synthetic board RAM, not actual user or firmware storage.
    for page in (ROOT1, L2_1, PAGE_A, PAGE_B, ROOT3, L2_3, PAGE_C):
        q.wr(page, bytes(4096))
    assert m.get("fixture-result") == 0
    assert q.rl(TCR) == 0
    clean(q)
    off = IOVA1 & 0xfff
    a, b, c = PAGE_A + off, PAGE_B + off, PAGE_C + off
    # Direct PA data exists, but translation must not bypass when disabled.
    put32(q, a, 0x11223344)
    transfer(m, IOVA1, READ, REJECTED)
    clean(q)

    map_page(q, ROOT1, L2_1, IOVA1, PAGE_A)
    map_page(q, ROOT3, L2_3, IOVA3, PAGE_C)
    set_root(q, 1, ROOT1)
    set_root(q, 3, ROOT3)
    assert q.rl(TTBR0 + 4) == 0x80000000 | (ROOT1 >> 12)
    assert q.rl(TTBR0 + 12) == 0x80000000 | (ROOT3 >> 12)
    q.wl(TCR, 0x80)
    assert q.rl(TCR) == 0x80
    # Unsupported TCR bit and foreign root writes cannot alter configuration.
    q.wl(TCR, 0x100)
    assert q.rl(TCR) == 0x80
    original_root = q.rl(TTBR0 + 4)
    set_root(q, 1, 0x232100000)
    assert q.rl(TTBR0 + 4) == original_root
    put32(q, c, 0x33445566)
    fetch(m, IOVA1, 0x11223344)
    fetch(m, IOVA3, 0x33445566)
    # Actual translated four-byte write, adjacent data and other root unchanged.
    q.wr(a - 4, bytes.fromhex("012345674433221189abcdef"))
    transfer(m, IOVA1, WRITE, SUCCESS, 0xa1b2c3d4)
    assert q.rd(a - 4, 12) == bytes.fromhex("01234567d4c3b2a189abcdef")
    assert get32(q, c) == 0x33445566
    clean(q)
    print("ASTERION_D22_DART_JPEG0_QTEST_TRANSLATED_DMA", flush=True)

    # Real TLB cache: table edit alone must not replace an existing translation.
    put32(q, b, 0x55667788)
    put64(q, l2_entry(L2_1, IOVA1), PAGE_B | 3)
    fetch(m, IOVA1, 0xa1b2c3d4)
    invalidate(q)
    fetch(m, IOVA1, 0x55667788)
    fetch(m, IOVA3, 0x33445566)
    clean(q)
    print("ASTERION_D22_DART_JPEG0_QTEST_TLB_INVALIDATION", flush=True)


def faults(q, m):
    off = IOVA1 & 0xfff
    a, b = PAGE_A + off, PAGE_B + off
    old_a, old_b = get32(q, a), get32(q, b)

    # Permission changes require invalidate just like address changes.
    put64(q, l2_entry(L2_1, IOVA1), PAGE_B | 3 | (1 << 7))
    invalidate(q)
    fetch(m, IOVA1, old_b)
    transfer(m, IOVA1, WRITE, REJECTED, 0x01234567)
    value = expect_fault(q, IOVA1, WRITE_DENIED, write=True)
    assert get32(q, b) == old_b
    # Wrong ACK and a different subsequent fault cannot overwrite first fault.
    q.wl(FAULT, value ^ 1)
    assert expect_fault(q, IOVA1, WRITE_DENIED, write=True) == value
    transfer(m, IOVA1 & 0x3fffffff, READ, REJECTED)
    assert expect_fault(q, IOVA1, WRITE_DENIED, write=True) == value
    fetch(m, IOVA3, 0x33445566)  # other valid DMA still works while latch is set
    assert expect_fault(q, IOVA1, WRITE_DENIED, write=True) == value
    ack(q, value)

    put64(q, l2_entry(L2_1, IOVA1), PAGE_B | 3 | (1 << 8))
    invalidate(q)
    transfer(m, IOVA1, READ, REJECTED)
    value = expect_fault(q, IOVA1, READ_DENIED)
    ack(q, value)
    transfer(m, IOVA1, WRITE, SUCCESS, old_b)
    clean(q)
    print("ASTERION_D22_DART_JPEG0_QTEST_PERMISSIONS", flush=True)

    # Missing root (root slot 0 deliberately unset), invalid intermediate and leaf.
    iova0 = IOVA1 & 0x3fffffff
    transfer(m, iova0, READ, REJECTED)
    value = expect_fault(q, iova0, INVALID_ROOT)
    ack(q, value)
    put64(q, l1_entry(ROOT1, IOVA1), 0)
    invalidate(q)
    transfer(m, IOVA1, READ, REJECTED)
    value = expect_fault(q, IOVA1, INVALID_TABLE)
    ack(q, value)
    put64(q, l1_entry(ROOT1, IOVA1), L2_1 | 3)
    put64(q, l2_entry(L2_1, IOVA1), 0)
    invalidate(q)
    transfer(m, IOVA1, READ, REJECTED)
    value = expect_fault(q, IOVA1, INVALID_LEAF)
    ack(q, value)

    # Reserved leaf descriptor bits are not silently accepted.
    put64(q, l2_entry(L2_1, IOVA1), PAGE_B | 3 | (1 << 63))
    invalidate(q)
    transfer(m, IOVA1, READ, REJECTED)
    value = expect_fault(q, IOVA1, INVALID_LEAF)
    ack(q, value)

    # Out-of-RAM leaf and table must fault, never access physical device memory.
    put64(q, l2_entry(L2_1, IOVA1), 0x232100000 | 3)
    invalidate(q)
    transfer(m, IOVA1, WRITE, REJECTED, 0xffffffff)
    value = expect_fault(q, IOVA1, INVALID_LEAF, write=True)
    ack(q, value)
    put64(q, l1_entry(ROOT1, IOVA1), 0x232100000 | 3)
    invalidate(q)
    transfer(m, IOVA1, READ, REJECTED)
    value = expect_fault(q, IOVA1, INVALID_TABLE)
    ack(q, value)

    assert get32(q, a) == old_a and get32(q, b) == old_b
    map_page(q, ROOT1, L2_1, IOVA1, PAGE_B)
    invalidate(q)
    fetch(m, IOVA1, old_b)
    clean(q)
    print("ASTERION_D22_DART_JPEG0_QTEST_WALK_FAULTS_IRQ", flush=True)

    # Unsupported private transport requests are not DMA or manufactured faults.
    for bad in ((1 << 32) | IOVA1, (IOVA1 & ~0xfff) | 0xffe):
        transfer(m, bad, READ, REJECTED)
        clean(q)
    prior = m.get("fixture-result"), m.get("fixture-data")
    m.set("fixture-transfer", 3, error=True)
    assert (m.get("fixture-result"), m.get("fixture-data")) == prior
    clean(q)
    q.wl(TCR, 0)
    transfer(m, IOVA1, WRITE, REJECTED, 0x12345678)
    assert get32(q, b) == old_b
    clean(q)
    print("ASTERION_D22_DART_JPEG0_QTEST_TRANSPORT_BOUNDS", flush=True)


def command(storage, a, d, *, enabled=True, dtb=None, accel="qtest",
            frontend=True, attach=False, extra="", qmp=None):
    cmd = storage.command_for(a, d, (dtb or a.dtb).resolve(),
                              accel=accel, attach=attach, read_only=True)
    if enabled:
        cmd[cmd.index("-M") + 1] += ",dart-jpeg0-qtest=on" + extra
    if not frontend:
        i = cmd.index("-qtest")
        del cmd[i:i+2]
    if qmp is not None:
        cmd += ["-qmp", f"unix:{qmp},server=on,wait=off"]
    return cmd + ["-nodefaults"]


def run_qtest(storage, a, d, env, enabled):
    log = d / ("on.log" if enabled else "off.log")
    sock = d / ("on.sock" if enabled else "off.sock")
    with log.open("wb") as err:
        p = subprocess.Popen(command(storage, a, d, enabled=enabled, qmp=sock),
                             env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=err)
        m = None
        try:
            q = storage.QTest(p)
            m = QMP(sock, p)
            if enabled:
                positive(q, m)
                faults(q, m)
            else:
                m.get("fixture-result", error=True)
                fault_line(q, False)
        except Exception:
            err.flush()
            print(log.read_text(errors="replace")[-8000:])
            raise
        finally:
            if m is not None:
                m.close()
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
    content = log.read_text(errors="replace")
    assert (MODE in content) == enabled, content[-2000:]


def reject(storage, a, d, env, label, expected, **kwargs):
    run = subprocess.run(command(storage, a, d, **kwargs), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, timeout=45)
    log = run.stderr.decode(errors="replace")
    assert run.returncode and REJECT + expected in log and MODE not in log, (
        label, run.returncode, log[-3000:])
    assert (d / "disk.raw").read_bytes() == bytes(256 * 1024)
    print("ASTERION_D22_DART_JPEG0_QTEST_" + label, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("qemu", type=Path)
    ap.add_argument("dtb", type=Path)
    a = ap.parse_args()
    storage = load("storage", "d22-storage-qtest.py")
    dt = load("dt_mutation", "d22-usb-cold-gates.py")
    env = dict(os.environ)
    env.pop("ASTERION_D22_PID1_WAIT_TRACE", None)
    with tempfile.TemporaryDirectory(prefix="asterion-dart-jpeg0-qtest-") as tmp:
        d = Path(tmp)
        storage.fixture(d)
        run_qtest(storage, a, d, env, False)
        print("ASTERION_D22_DART_JPEG0_QTEST_DEFAULT_DISABLED", flush=True)
        reject(storage, a, d, env, "TCG_REJECTED", "QTest accelerator and frontend without block backend required", accel="tcg,thread=single")
        reject(storage, a, d, env, "NO_FRONTEND_REJECTED", "QTest accelerator and frontend without block backend required", frontend=False)
        reject(storage, a, d, env, "BACKEND_REJECTED", "QTest accelerator and frontend without block backend required", attach=True)
        for prop in ("gpio-qtest", "aes-caller-key-qtest", "aes-cold-discovery",
                     "aes-virtual-ordinary", "ans-discovery", "usb-cold-discovery",
                     "usb-gadget-qtest"):
            reject(storage, a, d, env, prop.upper().replace("-", "_") + "_CONFLICT",
                   "diagnostic modes are mutually exclusive", extra="," + prop + "=on")
        reject(storage, a, d, dict(env, ASTERION_D22_PID1_WAIT_TRACE="1"),
               "WAIT_CONFLICT", "diagnostic modes are mutually exclusive")
        raw = a.dtb.read_bytes()
        pos, size = dt.property_span(raw, "/device-tree", "model")
        model = raw[pos:pos + size]
        if model == b"iPhone10,3\0":
            mapper, dart = 135, 134
        elif model == b"iPhone10,6\0":
            mapper, dart = 137, 136
        else:
            raise ValueError("unexpected selected board")
        bad = d / "bad-jpeg-parent.dtb"
        bad.write_bytes(dt.changed_property(raw, "/device-tree/arm-io/jpeg0",
                                            "iommu-parent", struct.pack("<I", mapper),
                                            struct.pack("<I", dart)))
        reject(storage, a, d, env, "LAYOUT_REJECTED", "unexpected exact D22/D221 JPEG0 DART topology", dtb=bad)
        run_qtest(storage, a, d, env, True)


if __name__ == "__main__":
    main()
