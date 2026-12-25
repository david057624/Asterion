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
      System\                       generated APFS images and identity loader
      Logs\                         D22 QEMU logs
      Tools\                        reserved for compatible tools
```

When possible, the instance firmware is hard-linked to the shared download cache to avoid duplicating a multi-gigabyte IPSW. If hard links are unavailable, Asterion copies the file. The D22 QEMU build workspace is kept separate from saved firmware instances.

## Firmware

Asterion queries IPSW.me for firmware versions. Signed and unsigned releases can both be shown, downloaded and inspected. Apple signing status is displayed as information; it is not used as a general emulation gate. Boot support is decided by the selected emulator implementation, exact product identifier and build.

Downloading and inspecting an IPSW does not mean Asterion can boot it. Unsupported device/version combinations remain stored as firmware-only instances until a compatible boot implementation exists.

## Current boot status

Asterion is developing a native D22/T8015 QEMU machine for the iPhone X. The previous generic ARM64 guest path has been removed; it was not an iPhone emulator and is not part of the project.

The current D22 work includes a reproducible QEMU build, a partial T8015 device model, Apple device-tree extraction and inspection, and a synthetic XNU Mach-O loader handoff test. These are development milestones only: **Asterion has not yet verified an installed iOS userspace or home-screen boot**.

The direct-kernel loader requires suitable decrypted firmware inputs. An IPSW download or extracting an IM4P payload does not decrypt firmware. Genuine XNU has executed in development tests. Continue resolving hardware-driver blockers, establish real restore and installed system/data volume boot, then implement and verify guest display scanout and input. Passing host/launcher/kernel tests is not a home-screen boot. The opt-in guest-RAM boot framebuffer has a synthetic guest-pixel/ADT regression; it defaults off and does not implement CLCD/DCP or normal iOS output. The Windows diagnostic launcher defaults to serial-only; a separate explicit boot framebuffer preview can show exact QEMU guest RAM screenshots through private Unix QMP with no network listener or input. Black stays black; this is not a native display or SpringBoard.

## Experimental iPhone X hardware emulation
Asterion also has an experimental, isolated D22 QEMU build path and a preliminary AIC v2 controller patch. The patch maps both AIC register windows from the iPhone X tree, but remains single-CPU and is not yet validated against XNU or physical hardware. It is an engineering milestone, not a working iPhone emulator or jailbreak implementation.


A separate A11 hardware-emulation effort is planned for the iPhone X / iOS 16.5 target. It requires a dedicated QEMU machine and verified boot, platform-device and USB/DFU models; the current generic `virt` guest cannot run physical-device jailbreaks. See [the A11 hardware-emulation plan](docs/a11-hardware-emulation.md) for scope, milestones and acceptance criteria. This is research work, not a claim that checkm8 or palera1n already works in Asterion.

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
