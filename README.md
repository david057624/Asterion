# Asterion

Experimental iPhone firmware research and emulation workspace.

## Current functionality
- Select representative iPhone 7, X, 11, 12, 13, 14, 15 and 16 profiles.
- View the chip and Apple product identifier.
- Query IPSW.me for firmware versions for the selected device.
- View signed/unsigned status and a device-specific public jailbreak compatibility indicator.
- Download a selected IPSW into Asterion app data and inspect its BuildManifest.

## Experimental boot integration
Asterion integrates HakiOS's documented Darwin-in-QEMU path through WSL 2. Select **iPhone X (iPhone10,3)**, choose **iOS 16.5 build 20F66**, download the IPSW, and use the iOS boot action. HakiOS's image unpacker accepts this exact firmware build and checks its expected file size (6,165,698,198 bytes).

The first launch installs the Linux dependencies, checks out a pinned HakiOS revision, and runs `make doctor`. Asterion then runs the upstream sequence: `sysimage/unpack.sh <IPSW>`, `PREBUILT=1 REST=1 userland/build.sh`, `make loader`, and `qemu/run-darwin.sh`. The prebuilt userland avoids requiring theos and a full XNU cross-compile toolchain. The custom loader is still built locally from the device-tree identity extracted from the IPSW. The first build can take a while and needs about 12 GB free disk space and at least 7 GB available memory.

This is an experimental integration, not a general iPhone emulator. QEMU emulates the ARM64 virtual machine; HakiOS supplies its XNU port, loader and compatibility drivers. The target is iOS 16.5 on the iPhone X profile; it does not emulate an A-series iPhone SoC or provide all physical iPhone hardware and services. The QEMU screen currently opens in a separate WSLg window, or VNC on localhost:5900 if WSLg is unavailable. In-app display integration is not implemented yet. No Apple firmware is bundled in this repository; Asterion downloads the selected IPSW for the user to process locally.

## Windows requirements
Install WSL 2 with Ubuntu or Debian as the default WSL distribution. The first launch asks for your Linux password to install required packages. Keep the HakiOS checkout in the WSL Linux filesystem, not under /mnt/c, because its extraction process creates filenames that NTFS cannot represent. Ensure WSL has at least 7 GB available memory and around 12 GB free disk space.

Firmware catalogue data comes from the public IPSW.me API. Jailbreak compatibility is a manually maintained reference and may become outdated; verify exact device/build support before relying on it.

## Build
```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
