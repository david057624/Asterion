import importlib.util
import struct
import tempfile
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "d22-macho-inspect.py"
SPEC = importlib.util.spec_from_file_location("d22_macho_inspect", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)


def thin_arm64():
    # 64-bit ARM Mach-O header with no load commands.
    return struct.pack("<IiiIIIII", MODULE.MH_MAGIC_64, MODULE.CPU_TYPE_ARM64,
                       0, 2, 0, 0, 0x200000, 0)


def fat_arm64():
    thin = thin_arm64()
    offset = 0x100
    header = struct.pack(">IIiiIII", MODULE.FAT_MAGIC, 1,
                         MODULE.CPU_TYPE_ARM64, 0, offset, len(thin), 8)
    return header + bytes(offset - len(header)) + thin


class D22MachOTests(unittest.TestCase):
    def test_parse_universal_arm64_slice(self):
        raw = fat_arm64()
        arches = MODULE.parse_fat(raw)
        self.assertEqual(len(arches), 1)
        self.assertTrue(arches[0]["is_arm64"])
        self.assertEqual(MODULE.inspect_thin(raw[arches[0]["offset"]:])["cputype"],
                         "0x0100000c")

    def test_reject_invalid_slice_range(self):
        raw = struct.pack(">IIiiIII", MODULE.FAT_MAGIC, 1,
                          MODULE.CPU_TYPE_ARM64, 0, 0x100, 0x1000, 8) + bytes(32)
        with self.assertRaisesRegex(ValueError, "invalid slice range"):
            MODULE.parse_fat(raw)

    def test_reject_non_arm64_thin(self):
        bad = struct.pack("<IiiIIIII", MODULE.MH_MAGIC_64, 0x01000007,
                          3, 2, 0, 0, 0, 0)
        with self.assertRaisesRegex(ValueError, "not ARM64"):
            MODULE.inspect_thin(bad)


    def test_report_d22_loader_entrypoint(self):
        vmaddr = 0xFFFFFFF007004000
        segment = struct.pack("<II16sQQQQiiII", MODULE.LC_SEGMENT_64, 72,
                              b"__TEXT", vmaddr, 0x1000, 0x180, 4,
                              5, 5, 0, 0)
        thread_size = 0x10 + 33 * 8
        thread = bytearray(thread_size)
        struct.pack_into("<II", thread, 0, MODULE.LC_UNIXTHREAD, thread_size)
        struct.pack_into("<II", thread, 8, 6, 68)
        struct.pack_into("<Q", thread, 0x10 + 32 * 8, vmaddr + 0x100)
        commands = segment + thread
        header = struct.pack("<IiiIIIII", MODULE.MH_MAGIC_64,
                             MODULE.CPU_TYPE_ARM64, 0, 2, 2,
                             len(commands), 0, 0)
        report = MODULE.inspect_thin(header + commands + bytes(4))
        check = report["d22_loader_check"]
        self.assertTrue(check["has_unixthread"])
        self.assertTrue(check["entrypoint_in_segment"])
        self.assertTrue(check["segment_ranges_valid"])
        self.assertTrue(check["structural_checks_pass"])
        self.assertIsNone(check["loader_compatible"])
        self.assertEqual(check["encryption_status"], "unknown-no-encryption-command")

    def test_reject_bad_load_command(self):
        header = struct.pack("<IiiIIIII", MODULE.MH_MAGIC_64,
                             MODULE.CPU_TYPE_ARM64, 0, 2, 1, 8, 0, 0)
        with self.assertRaisesRegex(ValueError, "invalid Mach-O load command size"):
            MODULE.inspect_thin(header + struct.pack("<II", 1, 4))


    def test_vm_range_overflow_fails_loader_structure(self):
        vmaddr = 0xFFFFFFFFFFFFFFF0
        segment = struct.pack("<II16sQQQQiiII", MODULE.LC_SEGMENT_64, 72,
                              b"__TEXT", vmaddr, 0x100, 0x180, 4,
                              5, 5, 0, 0)
        thread_size = 0x10 + 33 * 8
        thread = bytearray(thread_size)
        struct.pack_into("<II", thread, 0, MODULE.LC_UNIXTHREAD, thread_size)
        struct.pack_into("<II", thread, 8, 6, 68)
        struct.pack_into("<Q", thread, 0x10 + 32 * 8, vmaddr + 8)
        commands = segment + thread
        header = struct.pack("<IiiIIIII", MODULE.MH_MAGIC_64,
                             MODULE.CPU_TYPE_ARM64, 0, 2, 2,
                             len(commands), 0, 0)
        report = MODULE.inspect_thin(header + commands + bytes(4))
        self.assertFalse(report["d22_loader_check"]["segment_ranges_valid"])
        self.assertFalse(report["d22_loader_check"]["structural_checks_pass"])

if __name__ == "__main__":
    unittest.main()
