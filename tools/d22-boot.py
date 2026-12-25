"""Run a bounded D22 XNU entry test. All auxiliary boot images are synthetic."""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import zlib


def tool(name, *args):
    script = Path(__file__).with_name(f"d22-{name}.py")
    result = subprocess.run([sys.executable, "-X", "utf8", script, *args],
                            stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if result.returncode:
        raise ValueError(f"{script.name} failed\n{result.stdout[-500:]}")
    return result.stdout


def empty_nvram():
    """Construct a blank 8 KiB CHRP v2 bank for the entry test."""
    bank = bytearray(8192)
    for start, length, name in ((0, 32, b"2nvram"), (32, 8160, b"2common")):
        struct.pack_into("<BBH12s", bank, start, 0x70, 0, length // 16, name)
        checksum = sum(bank[start:start + 16])
        while checksum > 255:
            checksum = (checksum & 255) + (checksum >> 8)
        bank[start + 1] = checksum
    # Generation and all variable storage start empty.
    struct.pack_into("<I", bank, 16, zlib.adler32(bank[20:]))
    return bank


def prepare(ipsw, work):
    tool("ipsw-extract", ipsw, "--board", "d22ap", "--output", work)
    meta = json.loads((work / "buildmanifest-metadata.json").read_bytes())
    if meta["product_build_version"] != "20F66":
        raise ValueError("This test requires iOS 16.5 build 20F66.")
    for component in ("devicetree", "kernelcache"):
        if meta["components"][component].get("archive_digest_matches") is not True:
            raise ValueError(f"Missing or mismatched manifest digest for {component}")
        tool("img4-extract", work / f"{component}.im4p", "--lzfse",
             "--output", work / component)
    kernel = work / "kernel.arm64"
    tool("macho-inspect", work / "kernelcache", "--extract-arm64", kernel)
    return kernel, work / "devicetree"


def entry_address(kernel):
    info = json.loads(tool("macho-inspect", kernel, "--check-d22-loader"))["arm64"]
    # Match macho_file_highest_lowest and the D22 machine's loader_start.
    base = min(seg["vmaddr"] for seg in info["segments"]) & ~0x3fffffff
    return 0x40000000 + info["d22_loader_check"]["entrypoint_vmaddr"] - base


def capture(stream, log):
    # An exception loop can produce hundreds of MB. Keep only the beginning
    # and drain the pipe until QEMU stops, even after the log reaches the cap.
    with log.open("wb") as out:
        while chunk := stream.read(65536):
            if out.tell() < 2**20:
                out.write(chunk[:2**20 - out.tell()])


def run(qemu, kernel, tree, work, logs):
    expected = entry_address(kernel)
    logs.mkdir(parents=True, exist_ok=True)
    trace = logs / "d22-entry.log"
    uart = logs / "d22-serial.log"
    uart.write_bytes(b"")
    inputs = {"kernelcache": kernel, "devicetree": tree}
    for name, size in (("ramdisk", 4096), ("trustcache", 32), ("nvram", 8192)):
        inputs[name] = work / name
        inputs[name].write_bytes(empty_nvram() if name == "nvram" else bytes(size))
    images = ",".join(k + "=" + str(v).replace(",", ",,") for k, v in inputs.items())
    cmd = [qemu, "-M", f"d22-idevice,{images},bootargs=serial=3,ram-size=3221225472",
           "-accel", "tcg,thread=multi,tb-size=256", "-cpu", "apple-mistral",
           "-smp", "6", "-m", "3G", "-display", "none", "-monitor", "none",
           "-serial", f"file:{uart}", "-no-reboot", "-d", "exec,int,guest_errors,unimp",
           "-dfilter", f"{expected:#x}+4"]
    with ThreadPoolExecutor(max_workers=1) as pool, subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
    ) as proc:
        reader = pool.submit(capture, proc.stdout, trace)
        try:
            status = proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            status = None
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            reader.result()
    text = trace.read_text(errors="replace")
    if status is not None and not text:
        raise ValueError(f"QEMU exited early ({status}). See {trace}")
    if not re.search(rf"^Trace 0: \S+ \[[0-9a-f]+/{expected:016x}/", text, re.M):
        raise ValueError(f"No CPU 0 trace at {expected:#x}. See {trace}")
    serial = uart.read_text(errors="replace")
    panic = re.search(r"^panic\(cpu [^\n]+", serial, re.M)
    reason = None
    if panic:
        reason = panic[0].partition("): ")[2] or panic[0]
    report = {
        "entry_pc": hex(expected),
        "image4_validator_seen": "Darwin Image4 Validator Version" in serial,
        "panic": reason,
        "uart_bytes": uart.stat().st_size,
        "qemu_exit_code": status,
        "result": "kernel_panic" if panic else "early_exit" if status is not None else "entry_only",
    }
    (logs / "d22-result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(summary(report))
    if status is not None:
        raise ValueError(f"QEMU exited early ({status}). See {trace}")
    return report


def summary(report):
    stage = "Image4 validation" if report["image4_validator_seen"] else "kernel entry"
    if report["panic"]:
        detail = f"Boot stopped after reaching {stage}. Kernel panic: {report['panic'][:180]}"
    elif report["qemu_exit_code"] is not None:
        detail = "QEMU exited early"
    else:
        detail = f"Reached {stage}. Boot completion unverified"
    return f"XNU entry {report['entry_pc']} reached. {detail}. UART: {report['uart_bytes']} bytes."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", required=True, type=Path)
    parser.add_argument("--logs", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--ipsw", type=Path)
    source.add_argument("--kernel", type=Path)
    parser.add_argument("--tree", type=Path)
    parser.add_argument("--fail-on-panic", action="store_true",
                        help="exit 2 if XNU panics after entry")
    args = parser.parse_args()
    if bool(args.kernel) != bool(args.tree):
        parser.error("--kernel and --tree must be supplied together")
    if not args.qemu.is_file():
        parser.error(f"D22 QEMU executable missing: {args.qemu}")
    (args.logs / "d22-result.json").unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="asterion-d22-") as directory:
        work = Path(directory)
        kernel, tree = prepare(args.ipsw, work) if args.ipsw else (args.kernel, args.tree)
        report = run(args.qemu.resolve(), kernel, tree, work, args.logs)
        if args.fail_on_panic and report["panic"]:
            sys.exit(2)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as exc:
        sys.exit(f"D22 boot test failed: {exc}")
