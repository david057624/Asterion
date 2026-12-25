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


def tree(secure=False, manifest=(), nonce=bytes(8), signed=False, root_props=()):
    return node(b"device-tree", root_props, children=[node(
        b"chosen",
        [(b"secure-boot", struct.pack("<I", int(secure))),
         (b"boot-manifest-hash", bytes([1 if signed else 0]) * 48),
         (b"boot-nonce", nonce), (b"crypto-hash-method", b"sha2-384\0"),
         (b"unrelated", b"original")],
        [node(b"manifest-properties", [(b"UnusedStringProperty0", bytes(64)),
                                        *manifest])],
    )])


class VirtualContextTests(unittest.TestCase):
    def test_expected_model_must_be_an_exact_root_property(self):
        original = tree(root_props=[(b"model", b"iPhone10,3\0")])
        self.assertEqual(module.virtual_context(original, bytes(8), expect_model="iPhone10,3"),
                         module.virtual_context(original, bytes(8)))
        for data in (tree(), tree(root_props=[(b"model", b"iPhone10,6\0")]),
                     tree(root_props=[(b"model", b"iPhone10,3\0other")])):
            with self.assertRaisesRegex(ValueError, "does not match"):
                module.virtual_context(data, bytes(8), expect_model="iPhone10,3")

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

    def test_virtual_bridge_topology_and_refusal(self):
        chosen = [(b"secure-boot", bytes(4)), (b"boot-manifest-hash", bytes(48)),
                  (b"boot-nonce", bytes(8)), (b"crypto-hash-method", b"sha2-384\0")]
        bridge_props = [(b"compatible", b"pmgr1,t8015\0"),
                        (b"#bridges", struct.pack("<I", 13)),
                        (b"bridge-reg-index", struct.pack("<I", 19)),
                        (b"optional-bridge-mask", struct.pack("<I", 0x800)),
                        (b"reg", b"".join(struct.pack("<QQ", i * 0x1000, 0x1000)
                                         for i in range(32))),
                        (b"perf-domains", bytes([1,1,1,2])+bytes(8)+b"ECPU"+bytes(12)+
                                           bytes([5,1,1,5])+bytes(8)+b"PCPU"+bytes(12)),
                        (b"mcx-fast-pcpu-frequency", struct.pack("<I", 1500))]
        def whole(extra=(), nonce=bytes(8), manifest=()):
            p = list(chosen)
            p[2] = (b"boot-nonce", nonce)
            return node(b"device-tree", children=[
                node(b"chosen", p, [node(b"manifest-properties", manifest)]),
                node(b"arm-io", children=[node(b"pmgr", [*bridge_props, *extra])]),
            ])
        base = whole()
        nonce = b"87654321"
        result = module.virtual_context(base, nonce, virtual_bridges=True)
        entries = [(f"bridge-settings-{i}".encode(), bytes(8))
                   for i in range(13) if i != 11]
        self.assertEqual(result, whole(entries, nonce,
                                       [(b"BNCH", hashlib.sha384(nonce).digest())]))
        self.assertNotIn(b"bridge-settings-11", result)
        fixed = module.virtual_context(base, nonce, virtual_bridges=True,
                                       virtual_fixed_opp=True)
        opp = struct.pack("<II", 43690, 1000)
        self.assertEqual(65_536_000 // 43690, 1500)
        self.assertEqual(fixed, whole(entries + [(b"voltage-states1", opp),
                                      (b"voltage-states5", opp)], nonce,
                                      [(b"BNCH", hashlib.sha384(nonce).digest())]))
        with self.assertRaises(ValueError):
            module.virtual_context(whole([(b"bridge-settings-0", bytes(8))]),
                                   nonce, virtual_bridges=True)

    def test_rejects_truncated_or_wrong_nonce(self):
        for original, nonce in [(tree()[:-10], b"87654321"), (tree(), b"bad")]:
            with self.assertRaises(ValueError):
                module.virtual_context(original, nonce)


if __name__ == "__main__":
    unittest.main()
