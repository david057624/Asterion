import hashlib
import importlib.util
from pathlib import Path
import struct
import unittest

spec = importlib.util.spec_from_file_location(
    "virtual_boot_context",
    Path(__file__).resolve().parents[1] / "tools/d22-virtual-boot-context.py",
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def node(name, props=(), children=()):
    properties = [(b"name", name + b"\0"), *props]
    out = struct.pack("<II", len(properties), len(children))
    for key, value in properties:
        out += struct.pack("<32sI", key, len(value)) + value
        out += bytes((-len(value)) % 4)
    return out + b"".join(children)


def tree(secure=False, manifest=(), nonce=bytes(8), signed=False):
    return node(b"device-tree", children=[node(
        b"chosen",
        [(b"secure-boot", struct.pack("<I", int(secure))),
         (b"boot-manifest-hash", bytes([1 if signed else 0]) * 48),
         (b"boot-nonce", nonce), (b"crypto-hash-method", b"sha2-384\0"),
         (b"unrelated", b"original")],
        [node(b"manifest-properties", [(b"UnusedStringProperty0", bytes(64)),
                                        *manifest])],
    )])


class VirtualContextTests(unittest.TestCase):
    def test_changes_only_nonce_and_its_hash(self):
        nonce = bytes.fromhex("1234567890abcdef")
        original = tree()
        result = module.virtual_context(original, nonce)
        expected = tree(manifest=[(b"BNCH", hashlib.sha384(nonce).digest())],
                        nonce=nonce)
        self.assertEqual(result, expected)
        self.assertEqual(original, tree())

    def test_rejects_secure_or_personalized_context(self):
        for original in (tree(secure=True), tree(signed=True),
                         tree(manifest=[(b"BNCH", bytes(48))]),
                         tree(manifest=[(b"ECID", bytes(8))]),
                         tree(nonce=b"12345678")):
            with self.subTest(original=original[:32]):
                with self.assertRaises(ValueError):
                    module.virtual_context(original, b"87654321")

    def test_rejects_truncated_or_wrong_nonce(self):
        for original, nonce in [(tree()[:-10], b"87654321"), (tree(), b"bad")]:
            with self.assertRaises(ValueError):
                module.virtual_context(original, nonce)


if __name__ == "__main__":
    unittest.main()
