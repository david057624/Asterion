"""Check actual 20F66 guest video pixels separately from restore serial evidence."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qemu"))
from d22_bootfb_preview import FramePreview, WIDTH, normalize_ppm

# First two 16-pixel lines rendered by the pinned XNU kernel on D22AP and
# D221AP. This covers the loader version and Image4 validator banner before
# driver messages start interleaving. A blinking cursor alone cannot pass.
BOOT_LINES_SHA256 = "2b22dc850aec0082d528c0ab339b04b533b113ebed61bcaaa292f2450bd57104"


def matches_boot_text(ppm: bytes, expected_digest: str) -> bool:
    _, pixels = normalize_ppm(ppm)
    return (hashlib.sha256(pixels).hexdigest() == expected_digest and
            hashlib.sha256(pixels[:32 * WIDTH * 3]).hexdigest() == BOOT_LINES_SHA256)


def main():
    # All frames and the socket remain inside this private temporary directory.
    with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
        private = Path(tmp)
        socket = private / "qmp.sock"
        preview = FramePreview(socket, private, "d22-restore-text", interval=0.5)
        env = dict(os.environ, D22_RAM_SIZE="3G", D22_TB_SIZE="256", D22_BOOTARGS="rd=md0 -v",
                   D22_BOOTFB_PREVIEW="text", D22_QMP_SOCKET=str(socket))
        preview.start()
        try:
            with subprocess.Popen(["bash", "qemu/run-d22.sh"], cwd=ROOT, env=env,
                                  stdin=subprocess.DEVNULL) as guest:
                try:
                    deadline = time.monotonic() + 60
                    while time.monotonic() < deadline:
                        if guest.poll() is not None:
                            raise RuntimeError(f"Boot text guest exited early ({guest.returncode})")
                        state = json.loads(preview.meta.read_text())
                        if state["status"] == "actual-frame" and not state["all_black"]:
                            path = private / state["filename"]
                            if matches_boot_text(path.read_bytes(), state["rgb_sha256"]):
                                print(f"Verified guest-rendered 20F66 XNU boot text SHA256 {BOOT_LINES_SHA256}")
                                return
                        time.sleep(0.25)
                    raise RuntimeError(f"Missing XNU boot text on the guest framebuffer. Last capture {state['detail']}")
                finally:
                    if guest.poll() is None:
                        guest.terminate()
                        try:
                            guest.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            guest.kill()
        finally:
            preview.close()


if __name__ == "__main__":
    main()
