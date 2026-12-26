# Asterion

Asterion is an experimental iPhone firmware research and virtualization workspace for Windows.

## Windows installer

The GitHub Actions build produces `Asterion-Setup-x64.exe`. The installer:
- Installs Asterion under `C:\Program Files\Asterion\`.
- Adds an Asterion Start Menu shortcut and offers an optional desktop shortcut.
- Leaves WSL installation, distribution configuration and host resource limits untouched.
- Offers to launch Asterion when setup finishes.

The separate **Build Windows D22 WSL2 diagnostic installer** workflow runs on Windows-delivery changes or manual dispatch and produces `asterion-windows-d22-wsl2-diagnostic-x64`, which packages a matching D22 Linux runtime, source/rebuild materials, and offline Python wheel. It adds an explicitly labeled virtual restore probe, not normal iOS boot. Install Ubuntu-22.04 x86_64 under WSL2 manually and follow `installer/Windows-D22.txt` for the runtime prerequisites. The `asterion-windows-x64` basic installer remains a GUI/firmware-management build. Do not mix runtime and application versions. Stop diagnostics before upgrading.

Application data is stored separately under `%LOCALAPPDATA%\Asterion\`. Updating or uninstalling the application does not remove saved instances or downloaded firmware.

## Instance storage

Asterion creates no instance folders during initial application setup. A folder is created only when the user presses **Create instance**:

```text
%LOCALAPPDATA%\Asterion\
  Firmware\                         shared IPSW download cache
  Instances\
    <instance-id>\
      instance.json                 device, firmware and boot metadata
      Firmware\firmware.ipsw        instance firmware
      System\                       reserved for future provisioned system images
      Logs\                         D22 QEMU logs
      Tools\                        reserved for compatible tools
```

When possible, the instance firmware is hard-linked to the shared download cache to avoid duplicating a multi-gigabyte IPSW. If hard links are unavailable, Asterion copies the file. The D22 QEMU build workspace is kept separate from saved firmware instances.

## Firmware

Asterion queries IPSW.me for firmware versions. Signed and unsigned releases can both be shown, downloaded and inspected. Apple signing status is displayed as information; it is not used as a general emulation gate. Boot support is decided by the selected emulator implementation, exact product identifier and build.

Downloading and inspecting an IPSW does not mean Asterion can boot it. Unsupported device/version combinations remain stored as firmware-only instances until a compatible boot implementation exists.

## Current boot status

**Asterion has verified genuine iOS 16.5 (20F66) restore-kernel execution, APFS restore-ramdisk mounting and early Ignition PID 1. It has not verified installed iOS, a working restore daemon, signed boot or the SpringBoard home screen.**

The current iPhone X target is D22AP / iPhone10,3 (Apple A11/T8015), with a partial six-core QEMU machine rather than a generic ARM guest. Hardware and synthetic regression tests exercise CPU startup, AIC v1 interrupts, timer/IPI behavior, and other modeled peripherals. These tests are not a normal iOS boot.

- [CI #366](https://github.com/david057624/Asterion/actions/runs/51872490473) independently observed the real restore kernel select `md0`, mount the APFS restore volume and reach early Ignition without an observed panic in its bounded run.
- A separate exact-stock local diagnostic of the [CI #364](https://github.com/david057624/Asterion/actions/runs/51868034388) build confirmed PID 1's kernel exec metadata matches stock `/sbin/launchd`, but its one active thread was waiting in AppleImage4's ignition gate, with no direct children at the sampled time. This is not proof the launchd userland startup sequence or restore service completed.
- AppleImage4's legitimate initialization depends on an AES accelerator provider. The [CI #366](https://github.com/david057624/Asterion/actions/runs/51872490473) opt-in cold AES diagnostic reached the stock driver's actual first 32-bit read of the AES security-state aperture and deliberately stopped with an unsupported access. It supplies no AES register values, hardware keys, crypto, signature or authorization. A correct implementation still needs the documented security-state and hardware/provider contract; ordinary AES alone is not a demonstrated solution to this gate.

The direct-kernel development handoff is not an authenticated BootROM/iBoot chain. IPSW extraction and digest checks are not decryption, device personalization, signature verification or system-volume installation. In particular, neither a virtual test nonce nor ordinary software AES supplies Apple-authorized device identity. Never commit physical hardware keys, signing tickets or other device-specific secrets to the repository or public diagnostic artifacts.

For Windows bring-up, use the matching diagnostic installer and the ordinary serial probe, or explicitly select **Run virtual probe + XNU boot text** to see actual guest-rendered XNU boot text. This is an opt-in guest-RAM framebuffer preview, not native CLCD/DCP or SpringBoard, and it does not forward input.

See [the current D22 checkpoint and remaining prerequisites](docs/d22-current-status.md) and [the A11 hardware-emulation plan](docs/a11-hardware-emulation.md). The normal installed system/data volumes, full display/input pipeline, and legitimate hardware/security provider remain unverified. Physical-device tools such as jailbreaks and DFU are not implemented or certified by these diagnostics.

## A11 device-tree inspection (developer tool)

Asterion includes a read-only inspector for the iPhone X device tree. The D22 firmware extractor reads `DeviceTree.d22ap.im4p` from the iOS 16.5 IPSW. The IM4P payload is LZFSE-compressed and contains Apple's own flattened device-tree format (not a standard FDT/DTB), so decode it before inspecting:

```sh
# Extract the IM4P payload with tools/d22-img4-extract.py before decoding LZFSE.
python3 xnuloader/im4p.py sysimage/DeviceTree.d22ap.im4p /tmp/device-tree.d22ap.lzfse

if command -v lzfse >/dev/null 2>&1; then
  lzfse -decode -i /tmp/device-tree.d22ap.lzfse -o /tmp/device-tree.d22ap.bin
elif python3 -c 'import lzfse' 2>/dev/null; then
  python3 -c 'import lzfse; open("/tmp/device-tree.d22ap.bin","wb").write(lzfse.decompress(open("/tmp/device-tree.d22ap.lzfse","rb").read()))'
else
  xnu-deps/host/bin/lzfse -decode -i /tmp/device-tree.d22ap.lzfse -o /tmp/device-tree.d22ap.bin
fi

# Run from the Asterion repository root.
cargo run --manifest-path tools/a11-dtb-inspect/Cargo.toml --release --bin a11-dtb-inspect -- /tmp/device-tree.d22ap.bin > a11-device-tree.json
```

The inspector understands Apple's serialized device-tree format and standard FDT/DTB. The report lists the board identity, compatible device identifiers, MMIO register regions, raw ranges and interrupt cells. It preserves each raw Apple `reg` property and only interprets 16-byte-or-larger multiples as little-endian 64-bit base/size pairs (the layout consumed by the D22 QEMU machine). Other `reg` layouts, including CPU IDs and memory descriptors, remain available as raw hex instead of causing parse failure. It does not emulate those devices or decrypt firmware. Apple interrupt-controller-specific decoding is not yet implemented. The D22 firmware CI job extracts the device tree directly from the IPSW; the inspector can then produce a report for review.

## Signing and jailbreak tools

The Tools page distinguishes physical-device utilities from features implemented by Asterion. Existing jailbreaks and signing workflows depend on real Apple hardware, the genuine iOS boot/security environment and, in some cases, Secure Enclave or USB/DFU interactions. They cannot simply be installed into Asterion's unfinished D22 backend. Asterion therefore links to official project documentation but does not pretend to install an incompatible tool into a virtual instance.

## Updating

Asterion checks the project's GitHub Releases for a newer `Asterion-Setup-x64.exe`. The updater downloads and launches the installer silently. The Inno Setup installer replaces application files under Program Files; instances, IPSWs and other app data remain under `%LOCALAPPDATA%\Asterion\`.

The updater requires a published GitHub Release with an asset named exactly `Asterion-Setup-x64.exe`. No release is published automatically by this change.

## Build from source

```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
