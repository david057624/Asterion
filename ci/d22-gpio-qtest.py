#!/usr/bin/env python3
"""QTest-only synthetic GPIO regression, no stock kernel or CPU execution."""
from __future__ import annotations

import argparse
import importlib.util
import os
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BASE = 0x233100000
AIC_HW = 0x232100000 + 0x4200 + 4 * (50 // 32)
IRQ_MASK = sum(1 << (i % 32) for i in range(50, 57))
MODE = "ASTERION_D22_GPIO_QTEST_MODE_ONLY"
REJECT = "ASTERION_D22_GPIO_QTEST_REJECTED: "
PREREQ = "QTest accelerator and frontend without block backend required"
CONFLICT = "diagnostic modes are mutually exclusive"
LAYOUT = "unexpected exact AP GPIO topology"
INPUT, OUTPUT, HIGH, LOW, RISING, FALLING, BOTH, DISABLED = range(8)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def pin_reg(pin):
    assert 0 <= pin < 223
    return BASE + 4 * pin


def irq_reg(group, pin):
    assert 0 <= group < 7 and 0 <= pin < 223
    return BASE + 0x800 + 0x40 * group + 4 * (pin // 32)


def bit(pin):
    return 1 << (pin % 32)


def config(q, pin, mode, group=0, *, data=0, enable=True, mux=0):
    value = data | (mode << 1) | (mux << 5) | (int(enable) << 9) | (group << 16)
    q.wl(pin_reg(pin), value)
    # Input data may reflect the external fixture sample, not the written latch.
    assert q.rl(pin_reg(pin)) & ~1 == value & ~1
    return value


def drive(q, pin, level):
    q.cmd(f"set_irq_in /machine/gpio-fixture input {pin} {level}")


def status(q, group, pin):
    return bool(q.rl(irq_reg(group, pin)) & bit(pin))


def ack(q, group, pin):
    q.wl(irq_reg(group, pin), bit(pin))


def irq_groups(q, *groups):
    expected = sum(1 << ((50 + i) % 32) for i in groups)
    observed = q.rl(AIC_HW) & IRQ_MASK
    assert observed == expected, (groups, hex(observed))


def positive(q):
    # Exact synthetic reset state, including final pin in the partial word.
    for p in (0, 1, 31, 32, 63, 64, 221, 222):
        assert q.rl(pin_reg(p)) == (DISABLED << 1)
    irq_groups(q)

    # Independent output latches and no IRQ merely from output writes.
    config(q, 0, OUTPUT, data=1, enable=False)
    config(q, 1, OUTPUT, data=0, enable=False)
    assert q.rl(pin_reg(0)) & 1
    assert not q.rl(pin_reg(1)) & 1
    config(q, 1, OUTPUT, data=1, enable=False)
    config(q, 0, OUTPUT, data=0, enable=False)
    assert not q.rl(pin_reg(0)) & 1
    assert q.rl(pin_reg(1)) & 1
    irq_groups(q)
    # Explicit synthetic input levels and configuration readback.
    config(q, 31, INPUT)
    drive(q, 31, 1)
    assert q.rl(pin_reg(31)) & 1
    drive(q, 31, 0)
    assert not q.rl(pin_reg(31)) & 1
    assert q.rl(pin_reg(1)) & 1
    irq_groups(q)
    print("ASTERION_D22_GPIO_QTEST_INDEPENDENT_PINS", flush=True)

    # First external sample establishes the edge baseline, not an edge.
    config(q, 17, RISING, 2)
    drive(q, 17, 1)
    assert not status(q, 2, 17)
    drive(q, 17, 0)
    assert not status(q, 2, 17)
    drive(q, 17, 1)
    assert status(q, 2, 17)
    assert not status(q, 1, 17)
    irq_groups(q, 2)
    drive(q, 17, 0)
    assert status(q, 2, 17)  # latched across deassert

    config(q, 18, FALLING, 2)
    drive(q, 18, 0)
    assert not status(q, 2, 18)
    drive(q, 18, 1)
    assert not status(q, 2, 18)
    drive(q, 18, 0)
    assert status(q, 2, 18)
    ack(q, 2, 17)
    assert not status(q, 2, 17)
    assert status(q, 2, 18)
    irq_groups(q, 2)

    config(q, 222, BOTH, 6)
    drive(q, 222, 0)
    assert not status(q, 6, 222)
    drive(q, 222, 1)
    assert status(q, 6, 222)
    irq_groups(q, 2, 6)
    ack(q, 6, 222)
    assert not status(q, 6, 222)
    irq_groups(q, 2)
    drive(q, 222, 0)
    assert status(q, 6, 222)
    irq_groups(q, 2, 6)
    ack(q, 2, 18)
    irq_groups(q, 6)
    ack(q, 6, 222)
    irq_groups(q)
    print("ASTERION_D22_GPIO_QTEST_EDGE_W1C", flush=True)

    # Level IRQs are live in this synthetic fixture rather than latched.
    for p, mode, group, active in ((64, HIGH, 3, 1), (65, LOW, 4, 0)):
        config(q, p, mode, group)
        assert not status(q, group, p)
        drive(q, p, active)
        assert status(q, group, p)
        irq_groups(q, group)
        ack(q, group, p)
        assert status(q, group, p)  # still active
        irq_groups(q, group)
        drive(q, p, 1 - active)
        assert not status(q, group, p)
        irq_groups(q)
    print("ASTERION_D22_GPIO_QTEST_LIVE_LEVEL", flush=True)

    # Exercise every physically wired AIC input, one group at a time.
    for group in range(7):
        p = 100 + group
        config(q, p, RISING, group)
        drive(q, p, 0)
        drive(q, p, 1)
        assert status(q, group, p)
        irq_groups(q, group)
        ack(q, group, p)
        irq_groups(q)
    print("ASTERION_D22_GPIO_QTEST_ALL_SEVEN_AIC_LINES", flush=True)

    # The pinned QTest writel transport discards MemTxResult and replies OK.
    # Verify rejected transactions leave valid pin registers/pending IRQ state
    # unchanged; never infer a direct hardware bus error from the transport.
    p = 222
    drive(q, p, 1)  # prior sample is 0, BOTH still configured for group 6
    assert status(q, 6, p)
    irq_groups(q, 6)
    original = q.rl(pin_reg(p))
    neighbor = q.rl(pin_reg(221))
    for value in ((original & ~(7 << 16)) | (7 << 16),
                  original | (1 << 21),  # unsupported lock
                  original | (1 << 31),  # unsupported reserved bit
                  (original & ~(7 << 16)) | (5 << 16)):  # latched group migration
        q.wl(pin_reg(p), value)
        assert q.rl(pin_reg(p)) == original
        assert q.rl(pin_reg(221)) == neighbor
        assert status(q, 6, p) and not status(q, 5, p)
        irq_groups(q, 6)
    # Pin 223, the unimplemented gap, and nonexistent bank/group.
    for addr in (BASE + 4 * 223, BASE + 0x400, BASE + 0x800 + 7 * 0x40):
        q.wl(addr, 0xffffffff)
        assert q.rl(pin_reg(p)) == original
        assert q.rl(pin_reg(221)) == neighbor
        assert status(q, 6, p)
        irq_groups(q, 6)
    # Last bank only supports bits 0..30. A mixed valid/invalid W1C write
    # must reject the entire transaction, retaining the valid edge as well.
    q.wl(irq_reg(6, p), bit(p) | (1 << 31))
    assert status(q, 6, p)
    irq_groups(q, 6)
    # In the fixture a same-group mode change retains an existing latch;
    # it stops future triggers, and only valid W1C clears that latch.
    config(q, p, DISABLED, 6)
    assert status(q, 6, p)
    irq_groups(q, 6)
    drive(q, p, 0)
    assert status(q, 6, p)
    ack(q, 6, p)
    assert not status(q, 6, p)
    irq_groups(q)
    drive(q, p, 1)
    drive(q, p, 0)
    assert not status(q, 6, p)
    irq_groups(q)
    # After acknowledgment, reconfiguration to a different group succeeds.
    config(q, p, RISING, 5)
    drive(q, p, 1)
    assert status(q, 5, p) and not status(q, 6, p)
    irq_groups(q, 5)
    ack(q, 5, p)
    irq_groups(q)
    print("ASTERION_D22_GPIO_QTEST_BOUNDARY_RECONFIG", flush=True)


def command(qmod, a, d, *, gpio=None, dtb=None, accel="qtest",
            frontend=True, attach=False, suffix=""):
    cmd = qmod.command_for(a, d, (dtb or a.dtb).resolve(),
                           accel=accel, attach=attach, read_only=True)
    index = cmd.index("-M") + 1
    if gpio is not None:
        cmd[index] += ",gpio-qtest=" + gpio
    cmd[index] += suffix
    if not frontend:
        j = cmd.index("-qtest")
        del cmd[j:j + 2]
    return cmd + ["-nodefaults"]


def run_qtest(qmod, a, d, gpio, env):
    path = d / f"gpio-{gpio}.log"
    with path.open("wb") as out:
        p = subprocess.Popen(command(qmod, a, d, gpio=gpio), env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=out)
        try:
            q = qmod.QTest(p)
            if gpio == "on":
                positive(q)
            else:
                # A default/off profile must not expose the fixture reset state.
                assert q.rl(BASE) != DISABLED << 1
                irq_groups(q)
        except Exception:
            out.flush()
            print(path.read_text(errors="replace")[-8000:])
            raise
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
    log = path.read_text(errors="replace")
    assert (MODE in log) == (gpio == "on"), log[-2000:]


def reject(qmod, a, d, env, label, expected, **kwargs):
    result = subprocess.run(command(qmod, a, d, gpio="on", **kwargs),
                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=45)
    log = result.stderr.decode(errors="replace")
    assert result.returncode and REJECT + expected in log, (label, result.returncode, log[-2000:])
    assert MODE not in log
    assert (d / "disk.raw").read_bytes() == bytes(256 * 1024)
    print("ASTERION_D22_GPIO_QTEST_" + label, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu", type=Path)
    p.add_argument("dtb", type=Path)
    a = p.parse_args()
    qmod = load("storage_qtest", "d22-storage-qtest.py")
    usb = load("dt_mutation", "d22-usb-cold-gates.py")
    env = dict(os.environ)
    env.pop("ASTERION_D22_PID1_WAIT_TRACE", None)
    with tempfile.TemporaryDirectory(prefix="asterion-gpio-qtest-") as tmp:
        d = Path(tmp)
        qmod.fixture(d)
        run_qtest(qmod, a, d, None, env)
        run_qtest(qmod, a, d, "off", env)
        print("ASTERION_D22_GPIO_QTEST_DEFAULT_DISABLED", flush=True)

        reject(qmod, a, d, env, "TCG_REJECTED", PREREQ, accel="tcg,thread=single")
        reject(qmod, a, d, env, "NO_FRONTEND_REJECTED", PREREQ, frontend=False)
        reject(qmod, a, d, env, "BACKEND_REJECTED", PREREQ, attach=True)

        for prop in ("aes-caller-key-qtest", "aes-cold-discovery", "ans-discovery",
                     "usb-cold-discovery", "usb-gadget-qtest"):
            reject(qmod, a, d, env, prop.upper().replace("-", "_") + "_CONFLICT",
                   CONFLICT, suffix="," + prop + "=on")
        wait_env = dict(env, ASTERION_D22_PID1_WAIT_TRACE="1")
        reject(qmod, a, d, wait_env, "PID1_WAIT_CONFLICT", CONFLICT)

        raw = a.dtb.read_bytes()
        old = struct.pack("<7I", *range(50, 57))
        new = struct.pack("<7I", 49, *range(51, 57))
        bad = d / "bad-gpio-irq.dtb"
        bad.write_bytes(usb.changed_property(raw, "/device-tree/arm-io/gpio",
                                             "interrupts", old, new))
        reject(qmod, a, d, env, "LAYOUT_REJECTED", LAYOUT, dtb=bad)
        run_qtest(qmod, a, d, "on", env)


if __name__ == "__main__":
    main()
