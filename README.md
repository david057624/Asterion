# Asterion

Asterion is an experimental iPhone firmware research and virtualization workspace for Windows.

## Windows installer

The GitHub Actions build produces \`Asterion-Setup-x64.exe\`. The installer:
- Installs Asterion under \`C:\Program Files\Asterion\`.
- Adds an Asterion Start Menu shortcut and offers an optional desktop shortcut.
- Offers WSL 2 and Ubuntu installation for the current experimental HakiOS boot path.
- Offers to launch Asterion when setup finishes.

Application data is stored separately under \`%LOCALAPPDATA%\Asterion\`. Updating or uninstalling the application does not remove saved instances or downloaded firmware.

## Instance storage

Asterion creates no instance folders during initial application setup. A folder is created only when the user presses **Create instance**:

\`\`\`text
%LOCALAPPDATA%\Asterion\
  Firmware\                         shared IPSW download cache
  Instances\
    <instance-id>\
      instance.json                 device, firmware and boot metadata
      Firmware\firmware.ipsw        instance firmware
      System\                       generated APFS images and loader
      Logs\                         HakiOS and QEMU logs
      Tools\                        reserved for compatible tools
\`\`\`

When possible, the instance firmware is hard-linked to the shared download cache to avoid duplicating a multi-gigabyte IPSW. If hard links are unavailable, Asterion copies the file.

## Firmware

Asterion queries IPSW.me for firmware versions. Signed and unsigned releases can both be shown, downloaded and inspected. Apple signing status is displayed as information; it is not used as a general emulation gate. Boot support is decided by the selected emulator implementation, exact product identifier and build.

Downloading and inspecting an IPSW does not mean Asterion can boot it. Unsupported device/version combinations remain stored as firmware-only instances until a compatible boot implementation exists.

## Experimental boot integration

The integrated HakiOS path currently targets:
- Device: iPhone X (\`iPhone10,3\`)
- Firmware: iOS 16.5, build \`20F66\`
- Runtime: HakiOS on a generic ARM64 QEMU virtual machine through WSL 2

For a supported instance, **Boot iOS** runs the HakiOS extraction, APFS image build, device identity/EFI loader build and QEMU launch. Build outputs and logs are copied into that instance's \`System\` and \`Logs\` folders.

This is not a general iPhone emulator. QEMU emulates an ARM64 virtual machine; HakiOS provides a modified XNU/Darwin environment and compatibility components. It does not emulate an Apple A-series SoC, Secure Enclave, complete Apple boot chain or all iPhone hardware. The QEMU screen opens in a separate WSLg window, or VNC on localhost:5900 when WSLg is unavailable. In-app display integration is not implemented.

The GitHub Actions smoke test checks the boot stages and guest display output, but a complete interactive iOS home-screen experience must still be verified before Asterion is described as fully bootable.

## Signing and jailbreak tools

The Tools page distinguishes physical-device utilities from tools that can run in the HakiOS guest. Existing jailbreaks and signing workflows depend on real Apple hardware, the genuine iOS boot/security environment and, in some cases, Secure Enclave or USB/DFU interactions. They cannot simply be installed into the current generic QEMU guest. Asterion therefore links to official project documentation but does not pretend to install an incompatible tool into a virtual instance.

## Updating

Asterion checks the project's GitHub Releases for a newer \`Asterion-Setup-x64.exe\`. The updater downloads and launches the installer silently. The Inno Setup installer replaces application files under Program Files; instances, IPSWs and other app data remain under \`%LOCALAPPDATA%\Asterion\`.

The updater requires a published GitHub Release with an asset named exactly \`Asterion-Setup-x64.exe\`. No release is published automatically by this change.

## Build from source

\`\`\`sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
\`\`\`
