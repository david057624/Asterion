# Asterion

Experimental iPhone firmware research and emulation workspace.

## Current functionality
- Select representative iPhone 7, X, 11, 12, 13, 14, 15 and 16 profiles.
- View the chip and Apple product identifier.
- Query IPSW.me for firmware versions for the selected device.
- View signed/unsigned status and a device-specific public jailbreak compatibility indicator.
- Download a selected IPSW into Asterion app data and inspect its BuildManifest.

## Important limitation
Asterion currently selects, downloads and inspects firmware. It does **not** yet emulate an Apple SoC or boot iOS. A real bootable implementation still needs an ARM64 execution engine, Apple boot-chain support, and models of device hardware and OS services. The firmware selector is a preparation step, not a claim that iOS already boots.

Firmware catalogue data comes from the public IPSW.me API. Jailbreak compatibility is a manually maintained reference and may become outdated; verify exact device/build support before relying on it.

## Build
```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
