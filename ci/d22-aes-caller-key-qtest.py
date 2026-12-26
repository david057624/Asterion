#!/usr/bin/env python3
"""Synthetic QTest caller-key AES regression; never boots an iOS guest.

FIFO format is limited to ordinary commands observed in stock A11 v2.
The result/reset registers are *fixture-only*, not Apple registers.
Known-answer vectors: NIST SP 800-38A, Appendix F.
"""
from __future__ import annotations
import argparse
import importlib.util
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = 0x22e008000
FIFO, QSTATUS = BASE + 0x200, BASE + 0x24
RESULT, RESET = BASE + 0xff0, BASE + 0xff4
RAM, SRC, DST = 0x50000000, 0x50000000, 0x50001000
MODE = "ASTERION_D22_AES_CALLER_KEY_QTEST_MODE_ONLY"
REQUIRED = "ASTERION_D22_AES_CALLER_KEY_QTEST_REQUIRED"
LAYOUT_REJECTED = "ASTERION_D22_AES_CALLER_KEY_QTEST_LAYOUT_REJECTED"
OK, UNSUPPORTED, INVALID, DMA_ERROR, CRYPTO_ERROR = 1, 2, 3, 4, 5
ECB, CBC, CTR = 0, 1, 2
P = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a"
                  "ae2d8a571e03ac9c9eb76fac45af8e51"
                  "30c81c46a35ce411e5fbc1191a0a52ef"
                  "f69f2445df4f9b17ad2b417be66c3710")
IV = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
COUNTER = bytes.fromhex("f0f1f2f3f4f5f6f7f8f9fafbfcfdfeff")
KEYS = (
    bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c"),
    bytes.fromhex("8e73b0f7da0e6452c810f32b809079e562f8ead2522c6b7b"),
    bytes.fromhex("603deb1015ca71be2b73aef0857d77811f352c073b6108d72d9810a30914dff4"),
)
VECTORS = [
    (0, ECB, None, "3ad77bb40d7a3660a89ecaf32466ef97"
                   "f5d3d58503b9699de785895a96fdbaaf"
                   "43b1cd7f598ece23881b00e3ed030688"
                   "7b0c785e27e8ad3f8223207104725dd4"),
    (0, CBC, IV, "7649abac8119b246cee98e9b12e9197d"
                 "5086cb9b507219ee95db113a917678b2"
                 "73bed6b8e3c1743b7116e69e22229516"
                 "3ff1caa1681fac09120eca307586e1a7"),
    (0, CTR, COUNTER, "874d6191b620e3261bef6864990db6ce"
                      "9806f66b7970fdff8617187bb9fffdff"
                      "5ae4df3edbd5d35e5b4f09020db03eab"
                      "1e031dda2fbe03d1792170a0f3009cee"),
    (1, ECB, None, "bd334f1d6e45f25ff712a214571fa5cc"),
    (1, CBC, IV, "4f021db243bc633d7178183a9fa071e8"),
    (1, CTR, COUNTER, "1abc932417521ca24f2b0459fe7e6e0b"),
    (2, ECB, None, "f3eed1bdb5d2a03c064b5a7e3db181f8"),
    (2, CBC, IV, "f58c4c04d6e5f1ba779eabfb5f7bfbd6"),
    (2, CTR, COUNTER, "601ec313775789a5b7a7f504bbf3d228"),
]

def load_storage():
    spec = importlib.util.spec_from_file_location("storage_qtest", ROOT / "ci/d22-storage-qtest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def fifo(q, words):
    for word in words:
        q.wl(FIFO, word)

def bewords(data):
    assert len(data) % 4 == 0
    return struct.unpack(">" + "I" * (len(data) // 4), data)

def reset(q):
    q.wl(RESET, 1)
    assert q.rl(RESULT) == 0
    assert (q.rl(QSTATUS) >> 8) & 0xff == 0

def set_key(q, key, mode, encrypt=True, keyctx=0):
    length = {16: 0, 24: 1, 32: 2}[len(key)]
    fifo(q, ((1 << 28) | (keyctx << 27) | (length << 22) |
             (int(encrypt) << 20) | (mode << 16), *bewords(key)))

def set_iv(q, iv, ivctx=0):
    fifo(q, ((2 << 28) | (ivctx << 26), *bewords(iv)))

def data_cmd(q, src, dst, length, keyctx=0, ivctx=0):
    assert 0 <= length <= 0xffffff
    assert 0 <= src < 1 << 40 and 0 <= dst < 1 << 40
    fifo(q, ((5 << 28) | (keyctx << 27) | (ivctx << 25) | length,
             ((src >> 32) << 16) | (dst >> 32),
             src & 0xffffffff, dst & 0xffffffff))

def known_answers(q):
    for idx, mode, iv, hex_out in VECTORS:
        cipher = bytes.fromhex(hex_out)
        plaintext = P[:len(cipher)]
        for encrypt in (True, False):
            reset(q)
            # Select nonzero contexts on some vectors as well.
            keyctx, ivctx = idx % 2, (idx + 1) % 2
            set_key(q, KEYS[idx], mode, encrypt, keyctx)
            if iv is not None:
                set_iv(q, iv, ivctx)
            src, expected = (plaintext, cipher) if encrypt else (cipher, plaintext)
            sentinel = bytes([0xa7]) * (len(src) + 16)
            q.wr(SRC, src)
            q.wr(DST, sentinel)
            data_cmd(q, SRC, DST, len(src), keyctx, ivctx)
            assert q.rl(RESULT) == OK, (idx, mode, encrypt, q.rl(RESULT))
            assert q.rd(DST, len(src)) == expected, (idx, mode, encrypt)
            assert q.rd(DST + len(src), 16) == sentinel[-16:]
            assert q.rd(SRC, len(src)) == src
            assert (q.rl(QSTATUS) >> 8) & 0xff == 0
    print("ASTERION_D22_AES_CALLER_KEY_QTEST_NIST_KNOWN_ANSWERS")

def negative(q):
    sentinel = bytes([0xa5]) * 64
    def check_error(expected, operation):
        reset(q)
        q.wr(DST, sentinel)
        operation()
        assert q.rl(RESULT) == expected, (expected, q.rl(RESULT))
        assert q.rd(DST, len(sentinel)) == sentinel
    for selector in range(1, 8):
        check_error(UNSUPPORTED, lambda: fifo(q, ((1 << 28) | (selector << 24),)))
    check_error(UNSUPPORTED, lambda: fifo(q, (0xf << 28,)))
    check_error(INVALID, lambda: fifo(q, ((1 << 28) | (3 << 22),)))
    check_error(INVALID, lambda: fifo(q, ((1 << 28) | (3 << 16),)))
    for bit in (0, 15, 18, 19, 21):
        check_error(INVALID, lambda: fifo(q, ((1 << 28) | (1 << bit),)))
    check_error(INVALID, lambda: data_cmd(q, SRC, DST, 16))
    def do_data(src=SRC, dst=DST, n=16):
        set_key(q, KEYS[0], ECB)
        data_cmd(q, src, dst, n)
    check_error(INVALID, lambda: do_data(n=15))
    check_error(INVALID, lambda: do_data(n=0))
    check_error(DMA_ERROR, lambda: do_data(src=0x3ffffff0))
    check_error(DMA_ERROR, lambda: do_data(src=0xfffffff8))
    check_error(DMA_ERROR, lambda: do_data(src=0xfffffffff))
    check_error(INVALID, lambda: do_data(n=0x100010))
    # Reject reserved IV contexts and high-address bits outside the default 36-bit width.
    check_error(INVALID, lambda: fifo(q, ((2 << 28) | (2 << 26),)))
    check_error(DMA_ERROR, lambda: do_data(dst=0x100000000))
    print("ASTERION_D22_AES_CALLER_KEY_QTEST_REJECTED_UNSUPPORTED_INVALID_DMA")

def lifecycle(q):
    sentinel = bytes([0xc7]) * 32
    # Partial key header/payload stays pending; reset discards it.
    reset(q)
    fifo(q, (1 << 28, 0x12345678))
    assert (q.rl(QSTATUS) >> 8) & 0xff == 2
    reset(q)
    q.wr(DST, sentinel)
    data_cmd(q, SRC, DST, 16)
    assert q.rl(RESULT) == INVALID
    assert q.rd(DST, len(sentinel)) == sentinel
    # A valid, complete command sequence cannot clear a sticky fault.
    q.wr(SRC, P[:16])
    set_key(q, KEYS[0], ECB)
    data_cmd(q, SRC, DST, 16)
    assert q.rl(RESULT) == INVALID
    assert q.rd(DST, len(sentinel)) == sentinel
    reset(q)
    # A partial DMA command has no effect before its fourth word.
    set_key(q, KEYS[0], ECB)
    before = q.rl(RESULT)
    q.wr(SRC, P[:16])
    q.wr(DST, sentinel)
    partial = ((5 << 28) | 16, 0, SRC)
    for count, word in enumerate(partial, 1):
        fifo(q, (word,))
        assert (q.rl(QSTATUS) >> 8) & 0xff == count
        assert q.rl(RESULT) == before
        assert q.rd(DST, len(sentinel)) == sentinel
        assert q.rd(SRC, 16) == P[:16]
    fifo(q, (DST,))
    assert q.rl(RESULT) == OK
    assert q.rd(DST, 16) == bytes.fromhex(VECTORS[0][3])[:16]
    assert q.rd(DST + 16, 16) == sentinel[16:]
    assert (q.rl(QSTATUS) >> 8) & 0xff == 0
    # Synthetic one-shot IV policy: explicitly provide a fresh IV for
    # each CBC/CTR transfer. This is not a hardware chaining claim.
    for _, mode, iv, hex_out in VECTORS[1:3]:
        reset(q)
        set_key(q, KEYS[0], mode)
        set_iv(q, iv)
        q.wr(SRC, P[:16])
        q.wr(DST, sentinel)
        data_cmd(q, SRC, DST, 16)
        assert q.rl(RESULT) == OK
        assert q.rd(DST, 16) == bytes.fromhex(hex_out)[:16]
        q.wr(DST, sentinel)
        data_cmd(q, SRC, DST, 16)
        assert q.rl(RESULT) == INVALID
        assert q.rd(DST, len(sentinel)) == sentinel
        reset(q)
    print("ASTERION_D22_AES_CALLER_KEY_QTEST_PARTIAL_STICKY_ONE_SHOT_IV")

def command(storage, a, d, *, enabled=False, accel="qtest", frontend=True, dtb=None,
            attach=False, extra=""):
    cmd = storage.command_for(a, d, (dtb or a.dtb).resolve(), accel=accel, attach=attach)
    if enabled:
        cmd[cmd.index("-M") + 1] += ",aes-caller-key-qtest=on" + extra
    if not frontend:
        i = cmd.index("-qtest")
        del cmd[i:i+2]
    return cmd + ["-nodefaults"]

def run_qtest(storage, a, d, enabled):
    path = d / ("on.stderr" if enabled else "off.stderr")
    with path.open("wb") as log:
        p = subprocess.Popen(command(storage, a, d, enabled=enabled),
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        try:
            q = storage.QTest(p)
            if enabled:
                known_answers(q)
                negative(q)
                lifecycle(q)
            else:
                # Main aperture is unmapped with property off: fixture reset/
                # results must not behave as the enabled fixture.
                q.wl(RESET, 1)
                fifo(q, (0xf << 28,))
                assert q.rl(RESULT) != UNSUPPORTED, "AES fixture exposed by default"
        except Exception:
            log.flush()
            print(path.read_text(errors="replace")[-6000:])
            raise
        finally:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
    assert (MODE in path.read_text(errors="replace")) == enabled
    if not enabled:
        print("ASTERION_D22_AES_CALLER_KEY_QTEST_DEFAULT_DISABLED")

def reject(storage, a, d, accel, frontend, *, dtb=None, marker=REQUIRED, attach=False, extra=""):
    result = subprocess.run(command(storage, a, d, enabled=True, accel=accel, frontend=frontend,
                                    dtb=dtb, attach=attach, extra=extra),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=25)
    log = result.stderr.decode(errors="replace")
    assert result.returncode and marker in log and MODE not in log, (result.returncode, log[-4000:])

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu", type=Path)
    p.add_argument("dtb", type=Path)
    a = p.parse_args()
    storage = load_storage()
    with tempfile.TemporaryDirectory(prefix="asterion-aes-caller-key-qtest-") as tmp:
        d = Path(tmp)
        storage.fixture(d)
        run_qtest(storage, a, d, False)
        reject(storage, a, d, "tcg,thread=single", True)
        reject(storage, a, d, "qtest", False)
        reject(storage, a, d, "qtest", True, attach=True)
        reject(storage, a, d, "qtest", True, extra=",usb-gadget-qtest=on")
        reject(storage, a, d, "qtest", True, extra=",aes-cold-discovery=on")
        print("ASTERION_D22_AES_CALLER_KEY_QTEST_ISOLATION")
        bad = d / "bad-aes-dt.bin"
        raw = a.dtb.read_bytes()
        assert raw.count(b"aes,s8000\0") == 1
        bad.write_bytes(raw.replace(b"aes,s8000\0", b"aes,wrong\0"))
        reject(storage, a, d, "qtest", True, dtb=bad, marker=LAYOUT_REJECTED)
        print(LAYOUT_REJECTED)
        run_qtest(storage, a, d, True)

if __name__ == "__main__":
    main()
