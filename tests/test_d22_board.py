import plistlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


class BoardSelection(unittest.TestCase):
    def extract(self, boards):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ipsw = root / "shared.ipsw"
            identities = []
            with zipfile.ZipFile(ipsw, "w") as archive:
                for board in boards:
                    archive.writestr(board, board.encode())
                    identities.append({
                        "Info": {"DeviceClass": board},
                        "Manifest": {
                            key: {"Info": {"Path": board}}
                            for key in ("DeviceTree", "KernelCache", "RestoreRamDisk")
                        },
                    })
                archive.writestr("BuildManifest.plist", plistlib.dumps({
                    "SupportedProductTypes": ["iPhone10,3", "iPhone10,6"],
                    "BuildIdentities": identities,
                }))
            tool = Path(__file__).resolve().parents[1] / "tools/d22-ipsw-extract.py"
            result = subprocess.run(
                [sys.executable, tool, ipsw, "--board", "d22ap", "-o", root],
                capture_output=True, text=True,
            )
            tree = root / "devicetree.im4p"
            return result, tree.read_bytes() if tree.exists() else None

    def test_shared_ipsw(self):
        result, tree = self.extract(["d221ap", "d22ap"])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(tree, b"d22ap")

    def test_no_silent_fallback(self):
        result, tree = self.extract(["d221ap"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("d22ap", result.stderr)
        self.assertIsNone(tree)
