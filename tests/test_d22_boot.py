import importlib.util
import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib


path = Path(__file__).resolve().parents[1] / "tools/d22-boot.py"
spec = importlib.util.spec_from_file_location("d22_boot", path)
boot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boot)


class BootTests(unittest.TestCase):
    def test_empty_bank(self):
        bank = boot.empty_nvram()
        self.assertEqual(len(bank), 8192)
        for start, expected_size, expected_name in [(0, 32, b"2nvram"), (32, 8160, b"2common")]:
            sig, checksum, blocks, name = struct.unpack_from("<BBH12s", bank, start)
            self.assertEqual(name.rstrip(b"\0"), expected_name)
            self.assertEqual(blocks * 16, expected_size)
            self.assertEqual(checksum, (sig + sum(bank[start+2:start+16])) % 255)
        self.assertEqual(struct.unpack_from("<I", bank, 16)[0], zlib.adler32(bank[20:]))
        self.assertEqual(bank[48:], bytes(8192 - 48))

    def test_capture_keeps_start_and_drains_pipe(self):
        stream = io.BytesIO(b"first" + bytes(2**20) + b"last")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "entry.log"
            boot.capture(stream, log)
            self.assertEqual(log.stat().st_size, 2**20)
            self.assertTrue(log.read_bytes().startswith(b"first"))
            self.assertEqual(stream.tell(), len(stream.getvalue()))

    @patch.object(boot, "entry_address", return_value=0x47004000)
    @patch.object(boot.subprocess, "Popen")
    def test_loader_marker_alone_fails(self, popen, entry):
        proc = popen.return_value.__enter__.return_value
        proc.wait.side_effect = [boot.subprocess.TimeoutExpired("qemu", 5), 0]
        proc.stdout = io.BytesIO(b"[*] arm_load_macho: done\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with self.assertRaisesRegex(ValueError, "No CPU 0 trace"):
                boot.run("qemu", "kernel", "tree", root, root)

    def test_panic_is_not_boot_success(self):
        result = dict(entry_pc="0x471c4570", image4_validator_seen=True,
                      panic="failed to read boot nonce hash", uart_bytes=257)
        message = boot.summary(result)
        self.assertIn("Boot stopped", message)
        self.assertIn("Image4 validation", message)
        self.assertIn(result["panic"], message)

    def test_entry_alone_is_inconclusive(self):
        result = dict(entry_pc="0x471c4570", image4_validator_seen=False,
                      panic=None, uart_bytes=0, qemu_exit_code=None)
        self.assertIn("Boot completion unverified", boot.summary(result))
