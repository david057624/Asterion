#!/usr/bin/env python3
"""Synthetic QTest virtual ordinary AES barrier/protocol regression.
No stock guest, physical device, UID or registered-key requests are executed.
"""
from __future__ import annotations
import argparse
import importlib.util
import os
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = 0x22e008000
START = BASE + 0x08
IRQ_STATUS = BASE + 0x18
IRQ_ENABLE = BASE + 0x1c
FIFO_STATUS = BASE + 0x24
TOKENS = BASE + 0x30
SECURITY_DISABLE = 0x2352d0000
AIC_HW_STATE = 0x232100000 + 0x4200 + 4 * (302 // 32)
AIC_IRQ = 1 << (302 % 32)
COMPLETION_IRQ = 1 << 5
EMPTY = 0x100
MODE = "ASTERION_D22_AES_VIRTUAL_MAIN_MODE_ONLY"
QTEST_MODE = "ASTERION_D22_AES_VIRTUAL_QTEST_MODE_ONLY no_protected_keys=1"
REJECT = "ASTERION_D22_AES_VIRTUAL_REJECTED: "


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def irq(q, expected):
    assert bool(q.rl(AIC_HW_STATE) & AIC_IRQ) == expected


def begin(q, aes):
    aes.reset(q)
    assert q.rl(TOKENS) == EMPTY
    assert q.rl(FIFO_STATUS) == 2
    assert q.rl(IRQ_STATUS) == 0
    assert q.rl(IRQ_ENABLE) == 0
    irq(q, False)
    q.wl(START, 1)


def barrier(q, aes, tag, request_irq=False, extra=0):
    assert 0 <= tag <= 255
    aes.fifo(q, ((8 << 28) | (int(request_irq) << 27) | tag | extra,))


def real_data(q, aes):
    # Actual standard AES known answer, not a completion fabricated by the fixture.
    plaintext = aes.P[:16]
    ciphertext = bytes.fromhex(aes.VECTORS[0][3])[:16]
    sentinel = bytes([0x6d]) * 32
    q.wr(aes.SRC, plaintext)
    q.wr(aes.DST, sentinel)
    aes.set_key(q, aes.KEYS[0], aes.ECB)
    aes.data_cmd(q, aes.SRC, aes.DST, 16)
    assert q.rl(aes.RESULT) == aes.OK
    assert q.rd(aes.DST, 16) == ciphertext
    assert q.rd(aes.DST + 16, 16) == sentinel[16:]
    assert q.rd(aes.SRC, 16) == plaintext
    assert q.rl(FIFO_STATUS) & 2


def positive(q, aes):
    begin(q, aes)
    assert q.rl(SECURITY_DISABLE) == 0xf
    q.wl(SECURITY_DISABLE, 0)  # protected availability cannot be changed
    assert q.rl(SECURITY_DISABLE) == 0xf
    q.rl(SECURITY_DISABLE + 4)  # unsupported register, no value claim
    assert q.rl(SECURITY_DISABLE) == 0xf
    # Incomplete FIFO words change occupancy, not data or completion.
    aes.set_key(q, aes.KEYS[0], aes.ECB)
    q.wr(aes.SRC, aes.P[:16])
    sentinel = bytes([0xa6]) * 32
    q.wr(aes.DST, sentinel)
    words = ((5 << 28) | 16, 0, aes.SRC)
    for n, word in enumerate(words, 1):
        aes.fifo(q, (word,))
        state = q.rl(FIFO_STATUS)
        assert not state & 2 and ((state >> 8) & 0xff) == n
        assert q.rd(aes.DST, 32) == sentinel
        assert q.rl(TOKENS) == EMPTY
        irq(q, False)
    aes.fifo(q, (aes.DST,))
    assert q.rl(aes.RESULT) == aes.OK
    assert q.rd(aes.DST, 16) == bytes.fromhex(aes.VECTORS[0][3])[:16]
    assert q.rd(aes.DST + 16, 16) == sentinel[16:]
    assert q.rl(FIFO_STATUS) & 2
    assert q.rl(TOKENS) == EMPTY
    assert q.rl(IRQ_STATUS) == 0
    barrier(q, aes, 0)
    assert q.rl(aes.RESULT) == aes.OK
    assert q.rl(TOKENS) == 0
    assert q.rl(TOKENS) == EMPTY
    assert q.rl(IRQ_STATUS) == 0
    irq(q, False)
    q.wl(START, 2)  # quiescent stop only
    assert q.rl(aes.RESULT) == aes.OK
    q.wl(START, 1)
    aes.data_cmd(q, aes.SRC, aes.DST, 16)
    assert q.rl(aes.RESULT) == aes.INVALID  # quiescent stop wiped the key
    assert q.rl(TOKENS) == EMPTY
    # Exercise both other ordinary modes with independently fixed NIST KATs,
    # in both directions, through the virtual profile and a fresh barrier.
    for _, mode, iv, hex_out in aes.VECTORS[1:3]:
        for encrypt in (True, False):
            begin(q, aes)
            ciphertext = bytes.fromhex(hex_out)
            plaintext = aes.P[:len(ciphertext)]
            src, expected = (plaintext, ciphertext) if encrypt else (ciphertext, plaintext)
            aes.set_key(q, aes.KEYS[0], mode, encrypt)
            aes.set_iv(q, iv)
            q.wr(aes.SRC, src)
            q.wr(aes.DST, bytes([0xa6]) * (len(src) + 16))
            aes.data_cmd(q, aes.SRC, aes.DST, len(src))
            assert q.rl(aes.RESULT) == aes.OK
            assert q.rd(aes.DST, len(src)) == expected
            assert q.rd(aes.DST + len(src), 16) == bytes([0xa6]) * 16
            assert q.rd(aes.SRC, len(src)) == src
            barrier(q, aes, 0x5a)
            assert q.rl(TOKENS) == 0x5a
            assert q.rl(TOKENS) == EMPTY
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_DATA_COMPLETION", flush=True)

    begin(q, aes)
    real_data(q, aes)
    barrier(q, aes, 0xff, True)
    assert q.rl(aes.RESULT) == aes.OK
    assert q.rl(IRQ_STATUS) == COMPLETION_IRQ
    irq(q, False)  # IRQ enable is initially zero
    q.wl(IRQ_ENABLE, COMPLETION_IRQ)
    assert q.rl(IRQ_ENABLE) == COMPLETION_IRQ
    irq(q, True)
    q.wl(IRQ_ENABLE, 0)
    irq(q, False)
    q.wl(IRQ_ENABLE, COMPLETION_IRQ)
    irq(q, True)
    assert q.rl(TOKENS) == 0xff
    assert q.rl(TOKENS) == EMPTY
    assert q.rl(IRQ_STATUS) == COMPLETION_IRQ
    irq(q, True)
    q.wl(IRQ_STATUS, COMPLETION_IRQ)
    assert q.rl(IRQ_STATUS) == 0
    irq(q, False)
    # Reset removes all previous credits, masks, tokens, and pending IRQs.
    real_data(q, aes)
    barrier(q, aes, 0x42, True)
    irq(q, True)
    begin(q, aes)
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_IRQ_W1C", flush=True)

    begin(q, aes)
    # Multiple independent successful data operations and barriers fill the
    # synthetic 16-entry token FIFO. Drain in enqueue order.
    tags = tuple(range(0x80, 0x90))
    for tag in tags:
        real_data(q, aes)
        barrier(q, aes, tag)
        assert q.rl(aes.RESULT) == aes.OK
    for tag in tags:
        assert q.rl(TOKENS) == tag
    assert q.rl(TOKENS) == EMPTY
    assert q.rl(IRQ_STATUS) == 0
    irq(q, False)
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_TOKEN_ORDER", flush=True)


def negatives(q, aes):
    def no_token_after_failure(expected):
        assert q.rl(aes.RESULT) == expected
        assert q.rl(TOKENS) == EMPTY
        assert q.rl(IRQ_STATUS) == 0
        irq(q, False)

    begin(q, aes)
    q.wl(IRQ_ENABLE, COMPLETION_IRQ)
    aes.set_key(q, aes.KEYS[0], aes.ECB)
    barrier(q, aes, 0x20, True)  # key installation is not data completion
    no_token_after_failure(aes.INVALID)

    begin(q, aes)
    real_data(q, aes)
    real_data(q, aes)  # multiple ordinary DATA successes coalesce to one credit
    barrier(q, aes, 0x21)
    assert q.rl(TOKENS) == 0x21
    barrier(q, aes, 0x22, True)  # no second successful DMA credit
    no_token_after_failure(aes.INVALID)

    begin(q, aes)
    real_data(q, aes)
    barrier(q, aes, 0x23, True, extra=1 << 8)  # reserved bit
    no_token_after_failure(aes.INVALID)

    begin(q, aes)
    # Synthetic unsupported selector header only; no key material follows.
    aes.fifo(q, ((1 << 28) | (1 << 24),))
    barrier(q, aes, 0x24, True)
    no_token_after_failure(aes.UNSUPPORTED)

    begin(q, aes)
    aes.set_key(q, aes.KEYS[0], aes.ECB)
    aes.data_cmd(q, 0x3ffffff0, aes.DST, 16)
    barrier(q, aes, 0x25, True)
    no_token_after_failure(aes.DMA_ERROR)

    begin(q, aes)
    for tag in range(16):
        real_data(q, aes)
        barrier(q, aes, tag)
        assert q.rl(aes.RESULT) == aes.OK
    real_data(q, aes)
    barrier(q, aes, 0xee, True)
    assert q.rl(aes.RESULT) == aes.INVALID
    assert q.rl(IRQ_STATUS) == 0
    irq(q, False)
    # Fail closed: no stale completion tokens remain after overflow.
    assert q.rl(TOKENS) == EMPTY
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_NO_FALSE_COMPLETION", flush=True)

    # Stop is accepted only when no partial command, credit, token or IRQ
    # remains; an invalid stop cannot silently discard protocol state.
    begin(q, aes)
    aes.fifo(q, (1 << 28,))
    q.wl(START, 2)
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    real_data(q, aes)
    q.wl(START, 2)
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    real_data(q, aes)
    barrier(q, aes, 0x31)
    q.wl(START, 2)
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    real_data(q, aes)
    q.wl(IRQ_ENABLE, COMPLETION_IRQ)
    barrier(q, aes, 0x32, True)
    irq(q, True)
    assert q.rl(TOKENS) == 0x32
    assert q.rl(TOKENS) == EMPTY
    q.wl(START, 2)
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    q.wl(START, 1)  # duplicate start
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    q.wl(START, 3)  # unsupported control value
    no_token_after_failure(aes.UNSUPPORTED)
    begin(q, aes)
    q.wl(BASE + 0x0c, 0)  # unsupported main offset, no guessed behavior
    no_token_after_failure(aes.UNSUPPORTED)
    begin(q, aes)
    q.rl(BASE + 0x0c)  # unknown readiness read may not fabricate value
    no_token_after_failure(aes.UNSUPPORTED)
    begin(q, aes)
    q.cmd(f"readb {FIFO_STATUS:#x}")  # unsupported width reaches boundary
    no_token_after_failure(aes.INVALID)
    begin(q, aes)
    q.rl(BASE + 0x3000)  # full virtual aperture rejects unmapped registers
    no_token_after_failure(aes.UNSUPPORTED)
    begin(q, aes)
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_QUIESCENT_STOP", flush=True)


def command(storage, a, d, *, enabled=True, dtb=None, accel="qtest",
            frontend=True, attach=False, extra=""):
    cmd = storage.command_for(a, d, (dtb or a.dtb).resolve(),
                              accel=accel, attach=attach, read_only=True)
    if enabled:
        i = cmd.index("-M") + 1
        cmd[i] += ",aes-virtual-ordinary=on" + extra
        if accel.startswith("tcg"):
            cmd[i] = cmd[i].replace("bootargs=serial=3,", "bootargs=serial=3 rd=md0 -v,")
    if not frontend:
        i = cmd.index("-qtest")
        del cmd[i:i+2]
    return cmd + ["-nodefaults"]


def qtest(storage, aes, a, d, env, enabled):
    log = d / ("on.log" if enabled else "off.log")
    with log.open("wb") as err:
        p = subprocess.Popen(command(storage, a, d, enabled=enabled), env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err)
        try:
            q = storage.QTest(p)
            if enabled:
                positive(q, aes)
                negatives(q, aes)
            else:
                # Default fixture remains absent, with no mode marker.
                assert q.rl(FIFO_STATUS) != 2
        except Exception:
            err.flush()
            print(log.read_text(errors="replace")[-8000:])
            raise
        finally:
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
    content = log.read_text(errors="replace")
    assert (MODE in content) == enabled, content[-2000:]
    assert (QTEST_MODE in content) == enabled, content[-2000:]


def reject(storage, a, d, env, label, reason, **kwargs):
    run = subprocess.run(command(storage, a, d, **kwargs), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, timeout=45)
    log = run.stderr.decode(errors="replace")
    assert run.returncode and REJECT + reason in log and MODE not in log and QTEST_MODE not in log, (
        label, run.returncode, log[-3000:])
    print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_" + label, flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("qemu", type=Path)
    ap.add_argument("dtb", type=Path)
    a = ap.parse_args()
    aes = load("legacy_aes", "d22-aes-caller-key-qtest.py")
    storage = load("storage", "d22-storage-qtest.py")
    env = dict(os.environ)
    env.pop("ASTERION_D22_PID1_WAIT_TRACE", None)
    with tempfile.TemporaryDirectory(prefix="asterion-aes-virtual-qtest-") as tmp:
        d = Path(tmp)
        storage.fixture(d)
        qtest(storage, aes, a, d, env, False)
        print("ASTERION_D22_AES_VIRTUAL_ORDINARY_QTEST_DEFAULT_DISABLED", flush=True)
        reject(storage, a, d, env, "NO_FRONTEND_REJECTED", "QTest accelerator and frontend without block backend required", frontend=False)
        reject(storage, a, d, env, "BACKEND_REJECTED", "QTest accelerator and frontend without block backend required", attach=True)
        reject(storage, a, d, env, "TCG_FRONTEND_REJECTED", "stock single-thread TCG without QTest frontend or block backend required", accel="tcg,thread=single")
        reject(storage, a, d, env, "SYNTHETIC_TCG_REJECTED", "exact stock restore inputs required", accel="tcg,thread=single", frontend=False)
        for prop in ("aes-caller-key-qtest", "aes-cold-discovery", "gpio-qtest",
                     "ans-discovery", "usb-cold-discovery", "usb-gadget-qtest"):
            reject(storage, a, d, env, prop.upper().replace("-", "_") + "_CONFLICT",
                   "diagnostic modes are mutually exclusive", extra="," + prop + "=on")
        reject(storage, a, d, dict(env, ASTERION_D22_PID1_WAIT_TRACE="1"),
               "WAIT_CONFLICT", "diagnostic modes are mutually exclusive")
        bad = d / "wrong-aes-layout.dtb"
        raw = a.dtb.read_bytes()
        assert raw.count(b"aes,s8000\0") == 1
        bad.write_bytes(raw.replace(b"aes,s8000\0", b"aes,wrong\0"))
        reject(storage, a, d, env, "LAYOUT_REJECTED", "unexpected exact AES v2 topology", dtb=bad)
        qtest(storage, aes, a, d, env, True)


if __name__ == "__main__":
    main()
