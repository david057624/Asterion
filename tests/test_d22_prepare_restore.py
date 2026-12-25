import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "restore_prepare",
    Path(__file__).resolve().parents[1] / "tools/d22-prepare-restore.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def tlv(tag, value):
    length = len(value)
    if length < 128:
        encoded = bytes([length])
    else:
        data = length.to_bytes((length.bit_length() + 7) // 8, "big")
        encoded = bytes([0x80 | len(data)]) + data
    return bytes([tag]) + encoded + value


def wrap(fourcc, payload, extra=b""):
    return tlv(0x30, tlv(0x16, b"IM4P") + tlv(0x16, fourcc) +
               tlv(0x16, b"1") + tlv(0x04, payload) + extra)


def image():
    data = bytearray(4096)
    data[32:36] = b"NXSB"
    struct.pack_into("<IQ", data, 36, 4096, 1)
    return bytes(data)


def cache(version):
    return struct.pack("<I16sI", version, bytes(16), 1) + bytes({1: 22, 2: 24}[version])


class RestoreTests(unittest.TestCase):
    def test_plain_apfs_and_trustcache_types(self):
        self.assertEqual(module.unwrap_plain_im4p(wrap(b"rdsk", image()), "rdsk"), image())
        self.assertEqual(module.apfs_geometry(image())["blocks"], 1)
        self.assertEqual(module.trustcache_info(cache(1))["entry_size"], 22)
        self.assertEqual(module.trustcache_info(cache(2))["entry_size"], 24)

    def test_reject_bad_geometry_wrong_type_extra_fields_and_trustcache(self):
        for callback in (
            lambda: module.apfs_geometry(image()[:-1]),
            lambda: module.unwrap_plain_im4p(wrap(b"rdsk", image(), tlv(0x04, bytes(16))), "rdsk"),
            lambda: module.unwrap_plain_im4p(wrap(b"trst", cache(2)), "rtsc"),
            lambda: module.trustcache_info(cache(1)[:-1]),
        ):
            with self.assertRaises(ValueError):
                callback()

    def test_digest_and_prepare_complete_pair(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            firmware = directory / "firmware"
            firmware.mkdir()
            metadata = {"product_build_version": "20F66", "device_class": "d221ap", "components": {}}
            for label, data in [("restore-ramdisk", wrap(b"rdsk", image())),
                                ("restore-trustcache", wrap(b"rtsc", cache(1))),
                                ("static-trustcache", wrap(b"trst", cache(2)))]:
                filename, _, _ = module.COMPONENTS[label]
                (firmware / filename).write_bytes(data)
                metadata["components"][label] = {"digest": hashlib.sha384(data).hexdigest(),
                                                 "archive_digest_matches": True}
            (firmware / "buildmanifest-metadata.json").write_text(json.dumps(metadata))
            output = directory / "prepared"
            self.assertEqual(module.prepare(firmware, output)["components"]["restore-ramdisk"]["format"], "APFS")
            self.assertEqual((output / "restore-trustcache.raw").read_bytes(), cache(1))
            with self.assertRaises(ValueError):
                module.prepare(firmware, output)
            (firmware / "restore-trustcache.trustcache").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                module.prepare(firmware, directory / "other")


if __name__ == "__main__":
    unittest.main()
