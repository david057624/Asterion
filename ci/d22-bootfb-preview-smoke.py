#!/usr/bin/env python3
"""Actual D22 synthetic guest pixel proof through private Unix-QMP preview.

No real iOS executable, display certification or input. This exercises the
same runner/QMP capture worker used by the opt-in Windows diagnostic mode.
Requires an environment that permits AF_UNIX (ordinary Ubuntu CI / WSL2).
"""
from __future__ import annotations
import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def smoke(qemu: Path, dtb: Path, work: Path) -> dict:
    fixture = load("bootfb_fixture", ROOT / "ci/d22-bootfb-smoke.py")
    preview = load("bootfb_preview", ROOT / "qemu/d22_bootfb_preview.py")
    work = work.resolve(); work.mkdir(parents=True, exist_ok=True)
    image, pc = fixture.fixture()
    (work / "synthetic.macho").write_bytes(image)
    (work / "empty-ramdisk").write_bytes(bytes(4096))
    (work / "empty-trustcache").write_bytes(bytes(32))
    header = struct.pack("<III4BII", 0x4e565633, 8192, 1, 0x7f, 0, 1, 0, 4096, 4096)
    (work / "nvram").write_bytes(header + b"\xff" * (8192 - len(header)))
    logs = work / "logs"; logs.mkdir(exist_ok=True)
    prefix = "d22-synthetic-unix-qmp"; meta = logs / (prefix + "-bootfb.json")
    expected = fixture.expected_pixels(); expected_hash = hashlib.sha256(expected).hexdigest()
    observed = None; proc = None
    with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
        private = Path(tmp); endpoint = private / "qmp.sock"
        assert private.stat().st_mode & 0o777 == 0o700
        observer = preview.FramePreview(endpoint, logs, prefix, interval=.25)
        observer.start()
        # Synthetic guest only: the pinned loader and exact pixel fixture
        # verified at 1 GiB; avoid host allocation pressure after other CI tests.
        # Real iPhone X diagnostic defaults remain 3 GiB.
        env = os.environ.copy()
        env.update(D22_QEMU=str(qemu.resolve()), D22_KERNELCACHE=str(work / "synthetic.macho"), D22_DEVICETREE=str(dtb.resolve()),
                   D22_RAMDISK=str(work / "empty-ramdisk"), D22_TRUSTCACHE=str(work / "empty-trustcache"),
                   D22_NVRAM=str(work / "nvram"), D22_RAM_SIZE="1G", D22_TB_SIZE="256", D22_BOOTARGS="serial=3",
                   D22_BOOTFB_PREVIEW="1", D22_QMP_SOCKET=str(endpoint))
        try:
            with (work / "qemu.stdout").open("wb") as out:
                proc = subprocess.Popen(["bash", str(ROOT / "qemu/run-d22.sh")], cwd=ROOT, env=env,
                                        stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                        start_new_session=True)
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        raise RuntimeError(f"Synthetic QEMU exited {proc.returncode}; see qemu.stdout")
                    state = json.loads(meta.read_text())
                    if state.get("rgb_sha256") == expected_hash:
                        observed = state
                        break
                    time.sleep(.2)
                if observed is None:
                    raise RuntimeError("Private-QMP capture did not observe the synthetic exact guest pixel pattern")
                actual_path = logs / observed["filename"]
                _, actual_pixels = preview.normalize_ppm(actual_path.read_bytes())
                assert actual_pixels == expected
                assert endpoint.is_socket() and observed["status"] == "actual-frame"
                assert not observed["all_black"] and not observed["normal_ios_verified"] and not observed["native_display_verified"]
                # Keep the exact normalized synthetic screenshot only.
                (work / "synthetic-guest-packed.ppm").write_bytes(actual_path.read_bytes())
        finally:
            if proc is not None and proc.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()
            observer.close()
    assert not private.exists()
    assert proc is not None and proc.poll() is not None, "Synthetic QEMU process did not exit"
    assert observer.thread is not None and not observer.thread.is_alive(), "Capture worker did not stop"
    final = json.loads(meta.read_text()); assert final["status"] == "ended"
    return {"synthetic_guest_scanout_verified": True, "private_unix_qmp": True, "socket_directory_cleaned": True,
            "qemu_process_exited": True, "capture_worker_stopped": True, "session_status": "ended",
            "synthetic_ram_bytes": 1073741824,
            "width": preview.WIDTH, "height": preview.HEIGHT, "pixel_sha256": expected_hash,
            "matches_every_rgb_byte": True, "normal_ios_or_springboard_verified": False,
            "native_display_verified": False, "pass_pc": hex(pc)}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu", type=Path); p.add_argument("devicetree", type=Path); p.add_argument("work", type=Path)
    a = p.parse_args()
    print(json.dumps(smoke(a.qemu, a.devicetree, a.work), indent=2))
