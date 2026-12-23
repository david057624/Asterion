import importlib.util
from pathlib import Path
import unittest

MODULE_PATH = Path(__file__).resolve().parents[1] / "tools" / "d22-img4-extract.py"
SPEC = importlib.util.spec_from_file_location("d22_img4_extract", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def tlv(tag: int, value: bytes) -> bytes:
    length = len(value)
    if length < 0x80:
        encoded_length = bytes([length])
    else:
        raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
        encoded_length = bytes([0x80 | len(raw)]) + raw
    return bytes([tag]) + encoded_length + value


def sample(payload: bytes) -> bytes:
    body = (
        tlv(0x16, b"IM4P")
        + tlv(0x16, b"dtre")
        + tlv(0x16, b"DeviceTree")
        + tlv(0x04, payload)
    )
    return tlv(0x30, body)


class Img4ExtractTests(unittest.TestCase):
    def test_extracts_im4p_octet_payload(self):
        fourcc, description, payload = MODULE.extract_payload(sample(b"bvx2example"))
        self.assertEqual(fourcc, "dtre")
        self.assertEqual(description, "DeviceTree")
        self.assertEqual(payload, b"bvx2example")

    def test_rejects_non_im4p(self):
        with self.assertRaisesRegex(ValueError, "expected IM4P"):
            MODULE.extract_payload(tlv(0x30, tlv(0x16, b"IMG4")))

    def test_rejects_truncated_der(self):
        with self.assertRaises(ValueError):
            MODULE.extract_payload(b"\x30\x82\x01")


    def test_lzfse_round_trip_when_module_available(self):
        try:
            import lzfse
        except ImportError:
            self.skipTest("optional lzfse module is not installed")
        original = (b"D22 device-tree test payload " * 128)
        compressed = lzfse.compress(original)
        self.assertTrue(compressed.startswith((b"bvx-", b"bvx1", b"bvx2", b"bvxn", b"bvx$")))
        self.assertEqual(MODULE.decode_lzfse(compressed), original)

    def test_lzfse_requires_stream_signature(self):
        with self.assertRaisesRegex(ValueError, "signature"):
            MODULE.decode_lzfse(b"not-compressed")


if __name__ == "__main__":
    unittest.main()
