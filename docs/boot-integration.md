# Asterion boot integration

## Backend

Asterion delegates the Darwin boot environment to [HakiOS](https://github.com/oosexgang/hakios-xnu-kernel), pinned to revision `63fc2b4633bac3af8e57dadab9f5a8d4cb940438`. The application does not reimplement XNU, the EFI loader or QEMU.

The Windows app launches the Linux build in the default Ubuntu/Debian WSL 2 distribution. The HakiOS checkout lives at `$HOME/asterion-hakios` inside the WSL filesystem. Do not place it under `/mnt/c`: the IPSW unpacker creates filenames containing colons, which NTFS does not support.

## Supported experimental target

- Device profile: iPhone X (`iPhone10,3`)
- Firmware: iOS 16.5, build `20F66`
- IPSW expected size: `6,165,698,198` bytes
- Runtime: HakiOS Darwin port under QEMU AArch64 `virt`

The application rejects a file whose size does not match the IPSW expected by HakiOS before starting the build.

## Actual boot sequence

1. Install Linux build dependencies with apt (`7zip` 23+, clang, lld, QEMU AArch64, AArch64 UEFI firmware, `lz4`, Python, compiler and utilities).
2. Clone or update the pinned HakiOS checkout.
3. Run `make doctor` to check host prerequisites, memory, disk space, QEMU display and UEFI firmware.
4. Run `sysimage/unpack.sh <IPSW>` to extract the iOS 16.5 system components and device tree.
5. Run `PREBUILT=1 REST=1 userland/build.sh` to create `userland/root.apfs` and `userland/system.apfs` without requiring the full theos cross-toolchain.
6. Run `make loader` to build `xnuloader/loader.efi` with the iPhone identity extracted from the user's IPSW.
7. Run `qemu/run-darwin.sh 1200` with GTK via WSLg, or VNC on `127.0.0.1:5900` when no WSLg display is present.

The terminal stays open and records the QEMU output in `logs/qemu.log`. The guest screen may remain black for several minutes while the kernel and launch services start. The QEMU display is currently a separate window; embedding the screen inside Asterion is a later milestone.

## Host requirements and limitations

- Windows 10/11 with WSL 2 and Ubuntu or Debian as the default distribution.
- Around 12 GB free in the WSL filesystem for extraction and images.
- At least 7 GB available memory inside WSL for the guest.
- Working internet connection for packages and the HakiOS checkout.
- Matching iPhone X iOS 16.5 (20F66) IPSW downloaded through Asterion.

This is an experimental ARM64 virtual machine, not an emulated Apple A-series SoC. It does not provide complete iPhone hardware, cellular, Bluetooth, activation, Apple ID or App Store support. No Apple firmware is included in Asterion or HakiOS; the user supplies the IPSW.

HakiOS source and licensing: consult its `THIRD_PARTY_LICENSES.md` and file headers. Asterion invokes the upstream project rather than copying its implementation into this repository.
