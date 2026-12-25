#!/usr/bin/env python3
"""Create a wholly synthetic, freely authored ARM64 fixture for D22 CPU start.

Boot CPU programs RVBAR and powers on exactly CPU1 then CPU4; each secondary
checks its *actual* MPIDR low-byte ID and writes its marker in shared guest RAM.
The primary takes a success-only WFI after both markers, including verifying
CPU4 remained parked before its enable. No Apple kernel/payload is included.
"""
import argparse
import struct
from pathlib import Path

VA = 0xfffffff007004000
PA = 0x47004000  # Existing D22 synthetic Mach-O loader mapping.
CORE1 = PA + 0x1000
CORE4 = PA + 0x2000
MAILBOX = PA + 0x3000
BOOT_VECTOR = PA
RVBAR1 = 0x208150000
RVBAR4 = 0x208450000
START_STATUS = 0x2320d4004
START_REQUEST = 0x2320d4008

class Code:
    def __init__(self):
        self.words = []
        self.labels = {}
        self.fixups = []

    def emit(self, *words):
        self.words.extend(words)

    def label(self, name):
        if name in self.labels:
            raise ValueError(f"duplicate label {name}")
        self.labels[name] = len(self.words)

    def branch(self, name, cond=None):
        self.fixups.append((len(self.words), name, cond))
        self.emit(0x14000000 if cond is None else (0x54000000 | cond))

    def mov(self, reg, value):
        self.emit(0xd2800000 | ((value & 0xffff) << 5) | reg)
        for shift in (16, 32, 48):
            word = (value >> shift) & 0xffff
            if word:
                self.emit(0xf2800000 | ((shift // 16) << 21) | (word << 5) | reg)

    def expect_w2(self, value, fail="fail"):
        if not 0 <= value <= 4095:
            raise ValueError("CMP immediate out of range")
        self.emit(0x7100005f | (value << 10))
        self.branch(fail, 1)  # NE

    def expect_x2_x3(self):
        self.emit(0xeb03005f)
        self.branch("fail", 1)

    def write32(self, address, value):
        self.mov(1, address)
        self.mov(3, value)
        self.emit(0xb9000023)  # str w3,[x1]

    def read32(self, address):
        self.mov(1, address)
        self.emit(0xb9400022)  # ldr w2,[x1]

    def rvbar64(self, address, value):
        self.mov(1, address)
        self.mov(3, value)
        self.emit(0xf9000023, 0xf9400022)  # str x3; ldr x2
        self.expect_x2_x3()

    def expect_marker(self, address, value, label):
        self.mov(1, address)
        self.mov(4, 0x02000000)
        self.label(label)
        self.emit(0xd5033fbf)  # dmb sy: acquire visibility of another CPU's store
        self.emit(0xb9400022)  # ldr w2,[x1]
        self.emit(0x7100005f | (value << 10))  # cmp w2,#value
        self.branch(label + "_done", 0)  # EQ
        self.emit(0xf1000484)  # subs x4,x4,#1
        self.branch(label, 1)  # NE
        self.branch("fail")
        self.label(label + "_done")

    def pack(self):
        for at, name, cond in self.fixups:
            disp = self.labels[name] - at
            bits = 26 if cond is None else 19
            if not -(1 << (bits-1)) <= disp < (1 << (bits-1)):
                raise ValueError("branch out of range")
            imm = disp & ((1 << bits)-1)
            self.words[at] |= imm if cond is None else imm << 5
        return struct.pack(f"<{len(self.words)}I", *self.words)

def secondary(core, marker_addr, marker):
    code = Code()
    code.emit(0xd53800a0)  # mrs x0,MPIDR_EL1
    code.emit(0x53001c02)  # ubfx w2,w0,#0,#8
    code.expect_w2(core)
    code.emit(0x53083c02)  # ubfx w2,w0,#8,#8 (Aff1)
    code.expect_w2(0)
    code.emit(0x53105c02)  # ubfx w2,w0,#16,#8 (Aff2)
    code.expect_w2(1 if core >= 4 else 0)
    code.emit(0xd5380000)  # mrs x0,MIDR_EL1
    code.emit(0x53043c02)  # ubfx w2,w0,#4,#12 (part number)
    code.expect_w2(0x89 if core >= 4 else 0x99)  # Monsoon vs Mistral
    code.write32(marker_addr, marker)
    code.emit(0xd5033f9f)  # dsb sy
    code.label("park")
    code.emit(0xd503207f)  # wfi
    code.branch("park")
    code.label("fail")
    code.branch("fail")
    return code.pack()

def make_fixture(*, skip_initial_rvbar_check=False):
    p = Code()
    p.write32(MAILBOX + 4, 0)
    p.write32(MAILBOX + 16, 0)

    # Verify initial RVBAR came from the synthetic image's entry page.
    if not skip_initial_rvbar_check:
        p.mov(1, RVBAR1)
        p.mov(3, BOOT_VECTOR)
        p.emit(0xf9400022)
        p.expect_x2_x3()
    p.rvbar64(RVBAR1, CORE1)

    # Program CPU4 via the 32-bit aliases, temporarily use a nonzero high
    # word to prove the two read widths see the same register, then restore.
    p.write32(RVBAR4, CORE4 & 0xffffffff)
    p.write32(RVBAR4 + 4, 1)
    p.read32(RVBAR4 + 4)
    p.expect_w2(1)
    p.mov(1, RVBAR4)
    p.mov(3, CORE4 | (1 << 32))
    p.emit(0xf9400022)
    p.expect_x2_x3()
    p.write32(RVBAR4 + 4, 0)
    p.mov(1, RVBAR4)
    p.mov(3, CORE4)
    p.emit(0xf9400022)
    p.expect_x2_x3()

    # Genuine flat DT IDs. Start CPU1 only, then prove CPU4 still parked.
    p.emit(0xd5033f9f)
    p.write32(START_STATUS, 1 << 1)
    p.write32(START_REQUEST, 1 << 1)
    p.expect_marker(MAILBOX + 4, 0x5a, "poll1")
    p.read32(MAILBOX + 16)
    p.expect_w2(0)

    p.write32(START_STATUS, 1 << 4)
    p.write32(START_REQUEST, 1 << 4)
    p.expect_marker(MAILBOX + 16, 0xa5, "poll4")

    # Repeated write to CPU1's request bit must not issue another power-on.
    p.write32(START_REQUEST, 1 << 1)
    p.branch("pass")
    p.label("fail")
    p.branch("fail")
    p.label("pass")
    pass_phys = PA + p.labels["pass"] * 4
    p.emit(0xd503207f)  # success-only WFI
    p.branch("pass")
    primary = p.pack()
    child1 = secondary(1, MAILBOX + 4, 0x5a)
    child4 = secondary(4, MAILBOX + 16, 0xa5)
    if max(map(len, (primary, child1, child4))) > 4096:
        raise ValueError("fixture code exceeds its page")
    payload = (
        primary.ljust(4096, b"\0") +
        child1.ljust(4096, b"\0") +
        child4.ljust(4096, b"\0") +
        bytes(4096)
    )
    segment = struct.pack("<II16sQQQQiiII", 0x19, 72, b"__TEXT",
                          VA, len(payload), 0x1000, len(payload), 7, 7, 0, 0)
    registers = [0] * 34
    registers[32] = VA
    thread = struct.pack("<IIII", 5, 288, 6, 68) + struct.pack("<34Q", *registers)
    header = struct.pack("<IiiIIIII", 0xfeedfacf, 0x0100000c, 0, 2, 2,
                         len(segment) + len(thread), 0, 0)
    return (header + segment + thread).ljust(0x1000, b"\0") + payload, pass_phys

def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument("pass_address", type=Path)
    ap.add_argument("--skip-initial-rvbar-check", action="store_true",
                    help="negative proof: let old generic backing reach the actual startup poll")
    args = ap.parse_args()
    image, marker = make_fixture(skip_initial_rvbar_check=args.skip_initial_rvbar_check)
    args.kernel.write_bytes(image)
    args.pass_address.write_text(f"0x{marker:016x}\n")

if __name__ == "__main__":
    main()
