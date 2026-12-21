# Asterion

Experimental iPhone firmware research and emulation workspace.

## Current functionality
- Select representative iPhone 7, X, 11, 12, 13, 14, 15 and 16 profiles.
- View the chip and Apple product identifier.
- Query IPSW.me for firmware versions for the selected device.
- View signed/unsigned status and a device-specific public jailbreak compatibility indicator.
- Download a selected IPSW into Asterion app data and inspect its BuildManifest.

## Experimental boot integration
Asterion can launch the open-kernel QEMU test from HakiOS through WSL 2. For the experimental iOS boot path, select **iPhone X (iPhone10,3)**, choose **iOS 16.5 build 20F66**, download the IPSW, and use the iOS boot action. HakiOS's current Darwin image builder is specific to that firmware build.

The first launch installs Linux build dependencies in Ubuntu under WSL 2 and checks out a pinned HakiOS revision. The iOS path unpacks the selected IPSW, builds the APFS images and identity-aware loader, then launches QEMU. It can take a long time and requires substantial free disk space and memory.

This is an experimental integration, not a general iPhone emulator. QEMU emulates the ARM64 virtual machine; HakiOS supplies its XNU port, loader and compatibility drivers. The open-kernel test does not boot iOS. The iOS path targets the documented iOS 16.5 build and does not provide full iPhone hardware, cellular, Bluetooth, activation, Apple ID or App Store support. No Apple firmware is included in this repository; Asterion downloads the selected IPSW for the user to process locally.

## Windows requirements
Install WSL 2 with Ubuntu and make sure it can start before using either boot action. The first launch asks for your Ubuntu password to install required packages. Keep the HakiOS checkout in the WSL Linux filesystem, not under /mnt/c, because its extraction process creates filenames that NTFS cannot represent.

Firmware catalogue data comes from the public IPSW.me API. Jailbreak compatibility is a manually maintained reference and may become outdated; verify exact device/build support before relying on it.

## Build
```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
