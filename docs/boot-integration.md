# D22 boot integration

## Verified on Windows x64

The native D22 machine runs a headless direct-kernel test for iPhone10,3, iOS 16.5 build 20F66. The synthetic guest reads the boot argument header through x0, checks UAO register readback and writes a marker to UART0. The real XNU test checks the CPU 0 trace against the physical address calculated from LC_UNIXTHREAD. The trace reached 0x471c4570. XNU printed the loader version and Darwin Image4 Validator version, then panicked with "failed to read boot nonce hash". Userspace and SpringBoard have not started.

The direct loader uses a synthetic empty CHRP bank, ramdisk and trust cache. It does not reproduce the Apple boot chain or supply personalized boot state. A successful entry check can therefore include a panic. Inspect the serial log for the actual outcome. The next milestone requires a legitimate source of boot state compatible with Image4 validation.

## Run the entry test

In the Windows app, open Instances and choose **Test XNU boot** for an iPhone10,3 instance on build 20F66. The app requires Python 3 with lzfse on PATH. Place the native QEMU build and its DLLs in a D22 directory beside asterion.exe, or set D22_QEMU to the native executable. The installer does not bundle QEMU. The app saves d22-entry.log and d22-serial.log in the instance Logs directory and replaces them on the next run. The test stops QEMU after five seconds.

From the repository root the same test can run independently.

```powershell
python -m pip install lzfse
python tools/d22-boot.py --qemu .\d22-qemu-logs\D22\qemu-system-aarch64.exe --ipsw "C:\path\firmware.ipsw" --logs .\d22-qemu-logs\entry
```

The runner writes d22-result.json alongside the logs. It distinguishes a kernel panic, an early QEMU exit after entry, and an entry-only observation. Add `--fail-on-panic` to return exit code 2 for a kernel panic. The default CI check tests kernel entry only.

The extractor requires the exact d22ap identity in the shared IPSW and matches the kernel and tree against their manifest digests. It decodes the LZFSE payloads in temporary storage. No firmware decryption is performed. Use only local firmware you are authorized to run. Keep firmware, keys, tickets and device-specific data out of Git.

## Build QEMU on Windows

Use the MSYS2 UCRT64 shell with Git, curl, tar, make, GCC, Python, Meson, Ninja, pkgconf, GLib, pixman and dtc. Use UCRT64 packages for the compiler, Python and libraries. From the repository root, run the following in a fresh build directory each time.

```bash
export RUNNER_TEMP="$(mktemp -d)"
bash ci/build-d22-qemu.sh
```

The script checks out the pinned fork, applies the same machine changes as Linux CI, and builds qemu-system-aarch64.exe. Copy the resulting d22-qemu-logs/D22 directory beside the app for local testing. The normal Linux build continues to produce its own binary. See [the direct runner](d22-runner.md) for running with separately supplied images.

## Machine changes

- The Apple CPU profiles use QEMU's implementation of LSE atomics, Privileged Access Never and User Access Override (UAO). XNU executes LDADD and MSR PAN during early initialization.
- The six boot video fields use fixed 64-bit widths. The loader checks that deviceTreeP is at byte 96 on Windows and Linux.
- The device tree describes a single 8192-byte NVRAM bank. The test creates an empty CHRP v2 image with a header checksum and Adler-32, following [the XNU CHRP reader](https://github.com/apple-oss-distributions/xnu/blob/xnu-8796.121.2/iokit/Kernel/IONVRAMCHRPHandler.cpp).
- The entry trace is filtered to the expected physical PC. Exception diagnostics share a 1 MiB capture limit. An early QEMU exit or a missing entry trace fails the test.

The device model remains incomplete, including storage, display, SEP, USB and the full BootROM/iBoot path.
