#!/usr/bin/env python3
"""Bound a QEMU guest probe and translate a reported ARM kernel fault.

QMP uses the emulator's stdio, so no listening socket is required. Translate
the emulated CPU's reported fault address and snapshot registers on timeout;
no guest memory is modified. Exit 124 means a bounded diagnostic, not boot.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time


def panic_fault(serial: Path):
    try:
        with serial.open("rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 128 * 1024))
            text = f.read().decode(errors="replace")
    except FileNotFoundError:
        return None
    pattern = (r"panic\(cpu (\d+)[^\n]*Kernel data abort\..*?"
               r"\bpc:\s+0x([0-9a-f]+)\s+cpsr:[^\n]*far:\s+0x([0-9a-f]+)")
    match = re.search(pattern, text, re.I | re.S)
    if match:
        return int(match[1]), int(match[2], 16), int(match[3], 16)
    return None


def run(command, serial: Path, host_path: Path, seconds: int) -> int:
    deadline = time.monotonic() + seconds
    lines = queue.Queue()
    with host_path.open("wb") as host:
        proc = subprocess.Popen(command + ["-qmp", "stdio"],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=host)
        def reader():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)
        thread = threading.Thread(target=reader, daemon=True)
        thread.start()

        def log(text):
            host.write((text + "\n").encode())
            host.flush()

        def read_message(limit):
            while time.monotonic() < limit:
                try:
                    line = lines.get(timeout=max(0.01, limit - time.monotonic()))
                except queue.Empty:
                    return None
                if line is None:
                    return None
                try:
                    value = json.loads(line)
                except (ValueError, UnicodeError):
                    host.write(line)
                    host.flush()
                    continue
                if isinstance(value, dict):
                    return value
            return None

        def qmp(name, args=None):
            request = {"execute": name, "id": "diagnostic"}
            if args is not None:
                request["arguments"] = args
            proc.stdin.write((json.dumps(request) + "\n").encode())
            proc.stdin.flush()
            limit = time.monotonic() + 3
            while True:
                response = read_message(limit)
                if response is None:
                    raise RuntimeError(f"QMP response missing: {name}")
                if response.get("id") == "diagnostic":
                    if "error" in response:
                        raise RuntimeError(str(response["error"]))
                    return response.get("return")

        bounded = False
        try:
            message = read_message(min(deadline, time.monotonic() + 10))
            if not message or "QMP" not in message:
                raise RuntimeError("QMP greeting missing")
            qmp("qmp_capabilities")
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    return proc.returncode
                fault = panic_fault(serial)
                if fault:
                    cpu, pc, far = fault
                    qmp("stop")
                    qmp("human-monitor-command", {"command-line": f"cpu {cpu}"})
                    translation = qmp("human-monitor-command",
                                      {"command-line": f"gva2gpa 0x{far:x}"})
                    log(f"D22 guest fault cpu={cpu} pc=0x{pc:x} va=0x{far:x}")
                    log(f"D22 guest fault translation: {str(translation).strip()}")
                    bounded = True
                    break
                # Drain the QMP/stdout stream while waiting for serial output.
                read_message(min(deadline, time.monotonic() + .25))
            else:
                bounded = True
                log("D22 bounded diagnostic time elapsed")
                qmp("stop")
                snapshot = qmp("human-monitor-command",
                               {"command-line": "info registers -a"})
                log("D22 guest CPU snapshot:\n" + str(snapshot).strip())
        except (RuntimeError, OSError, ValueError) as exc:
            log(f"D22 QMP diagnostic unavailable: {exc}")
            # Keep the original bounded boot test useful if QMP only fails
            # to provide diagnostics. A crashed emulator remains a failure.
            while proc.poll() is None and time.monotonic() < deadline:
                read_message(min(deadline, time.monotonic() + .25))
            bounded = proc.poll() is None
        finally:
            if proc.poll() is None:
                try:
                    qmp("quit")
                except (RuntimeError, OSError):
                    proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            thread.join(timeout=1)
            # Preserve any ordinary buffered stdout (loader markers).
            while not lines.empty():
                line = lines.get_nowait()
                if line:
                    try:
                        json.loads(line)
                    except (ValueError, UnicodeError):
                        host.write(line)
        return 124 if bounded else (
            128 - proc.returncode if proc.returncode < 0 else proc.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", type=Path, required=True)
    parser.add_argument("--host-log", type=Path, required=True)
    parser.add_argument("--seconds", type=int, default=90)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or args.seconds < 1:
        parser.error("supply a QEMU command and positive timeout")
    return run(command, args.serial, args.host_log, args.seconds)


if __name__ == "__main__":
    sys.exit(main())
