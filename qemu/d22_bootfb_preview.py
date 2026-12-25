#!/usr/bin/env python3
"""Private Unix-QMP actual guest boot-RAM framebuffer snapshots.

The opt-in QEMU ramfb mode is only boot scanout, not CLCD/DCP or installed
normal iOS. Never create substitute pixels. Only QMP screendump is exposed
by this client; there is no TCP listener or input injection.
"""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import threading
import time

WIDTH, HEIGHT = 1125, 2436
RGB_BYTES = WIDTH * HEIGHT * 3
PADDED_ROW = (WIDTH * 3 + 3) & ~3
MAX_PPM_BYTES = PADDED_ROW * HEIGHT + 256
MAX_QMP_LINE = 1024 * 1024
SOURCE = "qemu-screendump-guest-ram-bootfb"


class PreviewError(RuntimeError):
    pass


def normalize_ppm(data: bytes) -> tuple[bytes, bytes]:
    """Accept only exact pinned D22 P6 dimensions and packed/aligned rows."""
    if len(data) > MAX_PPM_BYTES:
        raise PreviewError("QMP screenshot exceeds bounded D22 dimensions")
    header = re.match(rb"P6\s+([0-9]{1,5})\s+([0-9]{1,5})\s+255\s", data)
    if not header or (int(header[1]), int(header[2])) != (WIDTH, HEIGHT):
        raise PreviewError("QMP screenshot is not expected D22 1125x2436 RGB24 PPM")
    pixels = data[header.end():]
    # Pinned QEMU 6.1.94 PPM writer can emit Pixman's one-byte odd-width
    # row padding. Remove only this documented padding, not guest pixels.
    if len(pixels) == PADDED_ROW * HEIGHT:
        packed = WIDTH * 3
        pixels = b"".join(pixels[y * PADDED_ROW:y * PADDED_ROW + packed] for y in range(HEIGHT))
    if len(pixels) != RGB_BYTES:
        raise PreviewError("QMP screenshot has a truncated or oversized pixel payload")
    return f"P6\n{WIDTH} {HEIGHT}\n255\n".encode("ascii") + pixels, pixels


def validate_private_socket(socket_path: Path) -> None:
    """Only a socket within our own UID's private, local per-run directory."""
    parent = socket_path.parent
    if parent.parent != Path("/tmp") or not re.fullmatch(r"asterion-qmp-[A-Za-z0-9_-]+", parent.name) or socket_path.name != "qmp.sock":
        raise PreviewError("Expected Asterion-owned /tmp private Unix socket")
    if parent.is_symlink():
        raise PreviewError("QMP directory is a symlink")
    info = parent.stat()
    if info.st_uid != os.getuid() or not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
        raise PreviewError("QMP directory is not private to the current user")
    if socket_path.exists():
        info = socket_path.lstat()
        if info.st_uid != os.getuid() or not stat.S_ISSOCK(info.st_mode):
            raise PreviewError("QMP endpoint is not an owned Unix socket")


class CaptureQMP:
    """Narrow QMP client, reconnecting each capture; never accepts arbitrary commands."""
    def __init__(self, socket_path: Path):
        validate_private_socket(socket_path)
        self.socket_path = socket_path
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.settimeout(2)
        self.reader = None
        try:
            self.socket.connect(str(socket_path))
            self.reader = self.socket.makefile("rb")
            if "QMP" not in self.read():
                raise PreviewError("Missing QMP greeting")
            self.call("qmp_capabilities", {}, "capabilities")
        except BaseException:
            self.close()
            raise

    def read(self) -> dict:
        line = self.reader.readline(MAX_QMP_LINE + 1)
        if not line or len(line) > MAX_QMP_LINE or not line.endswith(b"\n"):
            raise PreviewError("Invalid or oversized private QMP response")
        try:
            value = json.loads(line)
        except (ValueError, TypeError) as exc:
            raise PreviewError("Invalid QMP JSON") from exc
        if not isinstance(value, dict):
            raise PreviewError("Invalid QMP reply type")
        return value

    def call(self, name: str, args: dict, request_id: str) -> None:
        # Internal callers only. The two commands are intentionally explicit;
        # never bridge host/user-provided arbitrary commands to QEMU.
        if name not in ("qmp_capabilities", "screendump"):
            raise PreviewError("Unsupported boot framebuffer QMP command")
        self.socket.sendall(json.dumps({"execute": name, "arguments": args, "id": request_id}).encode() + b"\n")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            value = self.read()
            if value.get("id") != request_id:
                continue
            if "error" in value:
                raise PreviewError("QEMU has not produced a usable boot framebuffer screenshot")
            if "return" not in value:
                raise PreviewError("Malformed QMP command reply")
            return
        raise PreviewError("QMP capture timed out")

    def screenshot(self, path: Path) -> bytes:
        if path != self.socket_path.parent / "screendump.ppm":
            raise PreviewError("Screenshot target must be the owned private QMP directory")
        if path.exists() or path.is_symlink():
            path.unlink()
        self.call("screendump", {"filename": str(path)}, "capture")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > MAX_PPM_BYTES:
            raise PreviewError("Unsafe or oversized QMP screenshot")
        try:
            with path.open("rb") as screenshot:
                return screenshot.read(MAX_PPM_BYTES + 1)
        finally:
            path.unlink(missing_ok=True)

    def close(self) -> None:
        if self.reader is not None:
            self.reader.close()
        self.socket.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def atomic_write(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".bootfb-", delete=False) as f:
        temporary = Path(f.name)
        f.write(data)
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class FramePreview:
    """Per-run snapshots to app-owned Logs with one atomic metadata pointer.

    Unique frame names avoid racing Windows file reads with overwrite. Only the
    latest two actual frames are retained; an unchanged frame is not rewritten.
    """
    def __init__(self, socket_path: Path, logs: Path, prefix: str, *, interval=1.0):
        validate_private_socket(socket_path)
        if not re.fullmatch(r"d22-[A-Za-z0-9-]+", prefix):
            raise PreviewError("Invalid diagnostic session prefix")
        if not logs.is_dir():
            raise PreviewError("Diagnostic Logs directory missing")
        self.socket_path = socket_path
        self.logs = logs
        self.prefix = prefix
        self.meta = logs / (prefix + "-bootfb.json")
        self.interval = max(0.2, float(interval))
        self.frames: list[Path] = []
        self.known_hash = None
        self.counter = 0
        self.event = threading.Event()
        self.thread = None
        self.last_meta = None

    def status(self, state: str, detail: str, **frame) -> None:
        value = {"source": SOURCE, "session": self.prefix, "status": state,
                 "detail": detail, "normal_ios_verified": False,
                 "native_display_verified": False, **frame}
        if value != self.last_meta:
            atomic_write(self.meta, (json.dumps(value, indent=2) + "\n").encode())
            self.last_meta = value

    def start(self) -> None:
        self.status("waiting", "Waiting for an actual guest boot framebuffer screenshot")
        self.thread = threading.Thread(target=self.loop, name="d22-bootfb-preview", daemon=True)
        self.thread.start()

    def capture(self) -> None:
        with CaptureQMP(self.socket_path) as qmp:
            raw = qmp.screenshot(self.socket_path.parent / "screendump.ppm")
        if self.event.is_set():
            return
        normalized, pixels = normalize_ppm(raw)
        digest = hashlib.sha256(pixels).hexdigest()
        all_black = pixels.count(0) == len(pixels)
        if digest != self.known_hash:
            # If Windows still holds obsolete frames open, do not accumulate
            # unbounded files. Preserve the last published frame and retry.
            for old in tuple(self.frames[:-1]):
                try:
                    old.unlink(missing_ok=True)
                    self.frames.remove(old)
                except OSError:
                    pass
            if len(self.frames) >= 3:
                raise PreviewError("Old Windows preview files are still open")
            self.counter += 1
            filename = f"{self.prefix}-bootfb-{self.counter:08d}.ppm"
            destination = self.logs / filename
            atomic_write(destination, normalized)
            self.frames.append(destination)
            self.known_hash = digest
        else:
            filename = self.frames[-1].name
        detail = "Actual guest RAM boot framebuffer; all pixels black" if all_black else "Actual guest RAM boot framebuffer; nonblack pixels observed"
        self.status("actual-frame", detail, filename=filename, frame_id=self.counter,
                    width=WIDTH, height=HEIGHT, rgb_sha256=digest, all_black=all_black)
        # Allow a previous frame to remain while Windows opens it. Bound
        # normal retained snapshots, and retry deleting transient busy files.
        for old in tuple(self.frames[:-2]):
            try:
                old.unlink(missing_ok=True)
                self.frames.remove(old)
            except OSError:
                pass

    def loop(self) -> None:
        while not self.event.is_set():
            try:
                self.capture()
            except (OSError, PreviewError, ValueError) as exc:
                if self.event.is_set():
                    break
                # A black frame is success, not an error/synthetic image. If
                # QEMU is still starting, leave the last exact frame available
                # in Logs but explicitly mark preview unavailable in metadata.
                try:
                    self.status("waiting", f"No current boot framebuffer snapshot: {str(exc)[:160]}")
                except OSError:
                    pass
            self.event.wait(self.interval)

    def close(self) -> None:
        self.event.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
        # Retained frames are explicitly no longer live. Capture checks the
        # event before publishing, and daemon client reads are time-bounded.
        if self.last_meta and self.last_meta.get("status") == "actual-frame":
            last = {k: v for k, v in self.last_meta.items() if k in ("filename", "frame_id", "width", "height", "rgb_sha256", "all_black")}
        else:
            last = {}
        try:
            self.status("ended", "Diagnostic ended; any retained exact frame is not live", **last)
        except OSError:
            pass
