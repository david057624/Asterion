# Asterion

Experimental iPhone firmware research and emulation workspace.

## Windows installer

The GitHub Actions build produces `Asterion-Setup-x64.exe`. The installer:
- Installs Asterion under `C:\Program Files\Asterion`.
- Adds an Asterion Start Menu shortcut.
- Offers an optional desktop shortcut.
- Offers to install WSL 2 and Ubuntu, which are required by the experimental HakiOS boot path.
- Offers to launch Asterion when setup finishes.
- Includes an uninstaller that removes the Asterion installation directory.

The first iOS boot also installs the required Linux build packages inside Ubuntu. This can take time and requires an internet connection. User firmware downloads and other app data are stored separately under the Windows user's local application data and are not removed by uninstalling the program.

## Current functionality
- Select representative iPhone 7, X, 11, 12, 13, 14, 15 and 16 profiles.
- View the chip and Apple product identifier.
- Query IPSW.me for firmware versions for the selected device.
- View signed/unsigned status and a device-specific public jailbreak compatibility indicator.
- Download a selected IPSW into Asterion app data and inspect its BuildManifest.

## Experimental boot integration
Asterion integrates HakiOS's documented Darwin-in-QEMU path through WSL 2. Select **iPhone X (iPhone10,3)**, choose **iOS 16.5 build 20F66**, download the IPSW, and use the iOS boot action. HakiOS's image unpacker accepts this exact firmware build and checks its expected file size (6,165,698,198 bytes).

The first boot installs Linux dependencies, checks out a pinned HakiOS revision, and runs `make doctor`. Asterion then runs the upstream sequence: `sysimage/unpack.sh <IPSW>`, `PREBUILT=1 REST=1 SYSTEM=1 userland/build.sh`, `make loader`, and `qemu/run-darwin.sh`. The custom loader is built locally from the device-tree identity extracted from the IPSW. The first build can take a while and needs about 12 GB free disk space and at least 7 GB available memory.

This is an experimental integration, not a general iPhone emulator. QEMU emulates an ARM64 virtual machine; HakiOS supplies its XNU port, loader and compatibility drivers. It does not emulate an A-series iPhone SoC or provide all physical iPhone hardware and services. The QEMU screen currently opens in a separate WSLg window, or VNC on localhost:5900 if WSLg is unavailable. In-app display integration is not implemented yet. No Apple firmware is bundled in this repository; Asterion downloads the selected IPSW for the user to process locally. A successful iOS boot has not yet been verified.

## Build from source
```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
