"""Preview validation without opening real sockets or running guest firmware.

The actual D22 guest/Unix-QMP positive lives in ci/d22-bootfb-preview-smoke.py.
This suite remains usable in a host sandbox where Unix socket bind is denied.
"""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("preview", ROOT / "qemu/d22_bootfb_preview.py")
preview = importlib.util.module_from_spec(spec);spec.loader.exec_module(preview)
HEADER = f"P6\n{preview.WIDTH} {preview.HEIGHT}\n255\n".encode()
BLACK = HEADER + bytes(preview.RGB_BYTES)
ONE_PIXEL = HEADER + b"\x00\x01\x02" + bytes(preview.RGB_BYTES - 3)


class NormalizeTests(unittest.TestCase):
    def test_exact_black_stays_black(self):
        normalized, rgb = preview.normalize_ppm(BLACK)
        self.assertEqual(normalized, BLACK)
        self.assertEqual(rgb, bytes(preview.RGB_BYTES))

    def test_odd_width_padded_rows_preserve_every_visible_byte(self):
        row = bytes([7]) * (preview.WIDTH * 3)
        data = HEADER + (row + b"\xff") * preview.HEIGHT
        normalized, rgb = preview.normalize_ppm(data)
        self.assertEqual(normalized, HEADER + row * preview.HEIGHT)
        self.assertEqual(len(rgb), preview.RGB_BYTES)

    def test_invalid_size_dimensions_payload_rejected(self):
        for data in (b"P6\n1 1\n255\n" + b"\0" * 3,
                     BLACK[:-1], BLACK + b"extra", b"P3\n1125 2436\n255\n",
                     b"X" * (preview.MAX_PPM_BYTES + 1)):
            with self.subTest(length=len(data)), self.assertRaises(preview.PreviewError):
                preview.normalize_ppm(data)


class FakeSocket:
    def __init__(self, directory, pixels):
        self.directory = directory
        self.pixels = pixels
        self.commands = []
        self.reply = io.BytesIO(b'{"QMP":{"version":{}}}\n'
                                b'{"event":"RESET"}\n'
                                b'{"return":{},"id":"capabilities"}\n'
                                b'{"return":{},"id":"capture"}\n')
    def settimeout(self, timeout): pass
    def connect(self, target):
        if target != str(self.directory / "qmp.sock"):
            raise AssertionError("Unexpected socket target")
    def makefile(self, mode): return self.reply
    def sendall(self, data):
        request = json.loads(data); self.commands.append(request)
        if request["execute"] == "screendump":
            path = Path(request["arguments"]["filename"])
            if path != self.directory / "screendump.ppm": raise AssertionError("Unexpected screenshot destination")
            path.write_bytes(self.pixels)
    def close(self): pass


class PrivateEndpointTests(unittest.TestCase):
    def test_private_directory_owner_mode_and_path_only(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
            parent = Path(tmp)
            preview.validate_private_socket(parent / "qmp.sock")
            parent.chmod(0o755)
            with self.assertRaisesRegex(preview.PreviewError, "not private"):
                preview.validate_private_socket(parent / "qmp.sock")
            parent.chmod(0o700)
            (parent / "qmp.sock").write_text("not a socket")
            with self.assertRaisesRegex(preview.PreviewError, "not an owned Unix socket"):
                preview.validate_private_socket(parent / "qmp.sock")
            with self.assertRaisesRegex(preview.PreviewError, "Asterion-owned"):
                preview.validate_private_socket(parent / "other.sock")

    def test_narrow_qmp_command_sequence_no_arbitrary_command(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
            parent = Path(tmp); fake = FakeSocket(parent, ONE_PIXEL)
            with mock.patch.object(preview.socket, "socket", return_value=fake) as make:
                with preview.CaptureQMP(parent / "qmp.sock") as conn:
                    with self.assertRaisesRegex(preview.PreviewError, "Unsupported"):
                        conn.call("send-key", {}, "bad")
                    self.assertEqual(conn.screenshot(parent / "screendump.ppm"), ONE_PIXEL)
                make.assert_called_once_with(preview.socket.AF_UNIX, preview.socket.SOCK_STREAM)
            self.assertEqual([c["execute"] for c in fake.commands], ["qmp_capabilities", "screendump"])
            self.assertFalse((parent / "screendump.ppm").exists())


class PreviewStateTests(unittest.TestCase):
    def test_actual_black_frame_not_replaced_and_new_pixels_published(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp, tempfile.TemporaryDirectory() as logs:
            parent = Path(tmp); logs = Path(logs)
            observer = preview.FramePreview(parent / "qmp.sock", logs, "d22-test")
            with mock.patch.object(preview.socket, "socket", side_effect=lambda *args: FakeSocket(parent, BLACK)):
                observer.capture(); observer.capture()
            state = json.loads(observer.meta.read_text())
            self.assertEqual(state["status"], "actual-frame")
            self.assertTrue(state["all_black"])
            self.assertFalse(state["normal_ios_verified"])
            self.assertFalse(state["native_display_verified"])
            self.assertEqual(state["frame_id"], 1)
            self.assertEqual((logs / state["filename"]).read_bytes(), BLACK)
            self.assertEqual(len(list(logs.glob("*.ppm"))), 1)
            with mock.patch.object(preview.socket, "socket", side_effect=lambda *args: FakeSocket(parent, ONE_PIXEL)):
                observer.capture()
            state = json.loads(observer.meta.read_text())
            self.assertFalse(state["all_black"])
            self.assertEqual(state["rgb_sha256"], hashlib.sha256(ONE_PIXEL[len(HEADER):]).hexdigest())
            self.assertEqual((logs / state["filename"]).read_bytes(), ONE_PIXEL)
            self.assertEqual(state["frame_id"], 2)
            observer.close()
            self.assertEqual(json.loads(observer.meta.read_text())["status"], "ended")

    def test_unchanged_pixels_and_many_snapshots_do_not_accumulate(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp, tempfile.TemporaryDirectory() as logs:
            parent=Path(tmp); logs=Path(logs)
            observer=preview.FramePreview(parent/"qmp.sock", logs, "d22-test")
            for value in range(5):
                rgb=HEADER + bytes([value]) + bytes(preview.RGB_BYTES-1)
                with mock.patch.object(preview.socket, "socket", side_effect=lambda *args: FakeSocket(parent, rgb)):
                    observer.capture(); observer.capture()
                state=json.loads(observer.meta.read_text())
                self.assertEqual(state["frame_id"],value+1)
                self.assertLessEqual(len(list(logs.glob("*.ppm"))),2)
            observer.close()

    def test_waiting_no_fabricated_frame_and_worker_stops(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp, tempfile.TemporaryDirectory() as logs:
            observer = preview.FramePreview(Path(tmp) / "qmp.sock", Path(logs), "d22-test", interval=.2)
            with mock.patch.object(preview, "CaptureQMP", side_effect=OSError("no QMP yet")):
                observer.start()
                observer.close()
            self.assertFalse(observer.thread.is_alive())
            state = json.loads(observer.meta.read_text())
            self.assertEqual(state["status"], "ended")
            self.assertNotIn("filename", state)
            self.assertFalse(list(Path(logs).glob("*.ppm")))

    def test_reject_unsafe_session_prefix(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp, tempfile.TemporaryDirectory() as logs:
            with self.assertRaisesRegex(preview.PreviewError, "Invalid diagnostic session"):
                preview.FramePreview(Path(tmp) / "qmp.sock", Path(logs), "d22-../outside")


if __name__ == "__main__":
    unittest.main()
