import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest import mock
p = Path(__file__).resolve().parents[1] / "ci/d22-ans-discovery.py"
spec = importlib.util.spec_from_file_location("discovery", p)
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)

P=d.PREFIX
PMGR_ACCESS=P+"ACCESS seq=1 kind=pmgr_virtual_gate154 addr=0x232080328 width=4 direction=write disposition=existing_model"
PMGR_BITS=P+"PMGR seq=1 reset_bit=0 target_bits=15 actual_bits=0"
MBOX_ACCESS=P+"ACCESS seq=2 kind=ans_mmio addr=0x257008108 width=4 direction=read disposition=cold_read"
RUN_ACCESS=P+"ACCESS seq=3 kind=ans_mmio addr=0x259d20044 width=4 direction=write disposition=unsupported"
STOP=P+"STOP reason=unsupported_ans_access no_firmware=1 no_dma=1 no_disk=1"
BUDGET_STOP=P+"STOP reason=trace_budget no_firmware=1 no_dma=1 no_disk=1"

class Tests(unittest.TestCase):
    def test_both_stock_trees_require_exact_size_and_digest(self):
        self.assertEqual(set(d.STOCK_TREES.values()), {"iPhone10,3", "iPhone10,6"})
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "board.dtb"
            for size, digest in d.STOCK_TREES:
                tree.write_bytes(bytes(size))
                with self.assertRaisesRegex(ValueError, "stock payload: dt"):
                    d.verify_inputs({"dt": tree})
                with mock.patch.object(d, "sha", return_value=digest):
                    self.assertEqual(d.verify_inputs({"dt": tree}), {"dt": digest})
                    tree.write_bytes(bytes(size - 1))
                    with self.assertRaisesRegex(ValueError, "stock payload: dt"):
                        d.verify_inputs({"dt": tree})

    def test_no_probe(self):
        r=d.classify([d.MODE])
        self.assertFalse(r["ans_mmio_observed"])
        self.assertFalse(r["firmware_running_verified"])
        self.assertEqual(r["marker_transcript"], [d.MODE])

    def test_actual_metadata_shape_and_replay(self):
        expected=[d.MODE,PMGR_ACCESS,PMGR_BITS,MBOX_ACCESS,RUN_ACCESS,STOP]
        lines=expected+["unrelated opaque payload SHOULD_NOT_PERSIST"]
        r=d.classify(lines)
        self.assertTrue(r["ans_mmio_observed"])
        self.assertEqual(r["first_ans_access"]["address"],"0x257008108")
        self.assertFalse(r["rtkit_handshake_verified"])
        self.assertNotIn("SHOULD_NOT_PERSIST",str(r))
        self.assertEqual(r["stop_reason"],"unsupported_ans_access")
        self.assertEqual(r["marker_transcript"],expected)
        self.assertEqual(r["marker_transcript_sha256"],
                         hashlib.sha256(("\n".join(expected)+"\n").encode("ascii")).hexdigest())
        self.assertEqual(d.classify(r["marker_transcript"]),r)
        self.assertEqual(d.classify([v+"\r\n" for v in expected]),r)

    def test_invalid_sequences_and_malformed_markers(self):
        for invalid in (
            [d.MODE,d.MODE], [PMGR_ACCESS], [d.MODE,PMGR_BITS],
            [d.MODE,PMGR_ACCESS],
            [d.MODE,PMGR_ACCESS,MBOX_ACCESS],
            [d.MODE,PMGR_ACCESS,PMGR_BITS,PMGR_BITS],
            [d.MODE,PMGR_ACCESS,PMGR_BITS,MBOX_ACCESS,RUN_ACCESS],
            [d.MODE,PMGR_ACCESS,PMGR_BITS,MBOX_ACCESS,RUN_ACCESS,BUDGET_STOP],
            [d.MODE,PMGR_ACCESS,PMGR_BITS,MBOX_ACCESS,RUN_ACCESS,STOP,MBOX_ACCESS],
            [d.MODE,PMGR_ACCESS,PMGR_BITS,MBOX_ACCESS,STOP],
            [d.MODE,BUDGET_STOP], [d.MODE," "+PMGR_ACCESS],
            [d.MODE,PMGR_ACCESS.replace("seq=1","seq=01")],
            [d.MODE,PMGR_ACCESS.replace("width=4","width=04")],
            [d.MODE,PMGR_ACCESS.replace("addr=0x232","addr=0x0232")],
            [d.MODE,PMGR_ACCESS,PMGR_BITS.replace("target_bits=15","target_bits=16")],
            [d.MODE,PMGR_ACCESS,PMGR_BITS.replace("target_bits=15","target_bits=015")],
            [d.MODE,P+"MALFORMED"],
            [d.MODE,P+"ACCESS "+("A"*300)],
        ):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError): d.classify(invalid)

    def test_never_accept_write_as_cold(self):
        with self.assertRaises(ValueError):
            d.classify([d.MODE, P+"ACCESS seq=1 kind=ans_mmio addr=0x259d20044 width=4 direction=write disposition=cold_read"])

    def test_trace_limit(self):
        lines=[d.MODE]
        for seq in range(1,129):
            lines += [PMGR_ACCESS.replace("seq=1",f"seq={seq}"),
                      PMGR_BITS.replace("seq=1",f"seq={seq}")]
        complete=lines+[BUDGET_STOP]
        r=d.classify(complete)
        self.assertEqual(len(r["accesses"]),128)
        self.assertEqual(len(r["marker_transcript"]),258)
        self.assertFalse(r["ans_mmio_observed"])
        self.assertEqual(r["stop_reason"],"trace_budget")
        for invalid in (complete+[BUDGET_STOP], lines+[PMGR_ACCESS.replace("seq=1","seq=129")], lines[:-2]+[BUDGET_STOP]):
            with self.assertRaises(ValueError): d.classify(invalid)

if __name__ == "__main__":
    unittest.main()
