# Asterion boot integration

## Current backend

Asterion delegates the experimental boot environment to [HakiOS](https://github.com/oosexgang/hakios-xnu-kernel), pinned to revision `63fc2b4633bac3af8e57dadab9f5a8d4cb940438`. It does not reimplement XNU, UEFI or QEMU.

The Windows desktop application launches HakiOS inside Ubuntu on WSL 2. The checkout lives under `$HOME/asterion-hakios` in the WSL filesystem; do not move it to `/mnt/c`, because the IPSW extraction creates colon-containing filenames.

## Boot paths

### Open-kernel smoke test

The **Build and boot open-kernel test** action installs the Linux build tools, checks the HakiOS prerequisites, and runs `make qemu-open`. This boots HakiOS's open kernel and tiny test userspace. It is not iOS.

### Experimental iOS 16.5 QEMU path

The **Prepare and boot iOS 16.5 in QEMU** action is enabled only for iPhone X product identifier `iPhone10,3`, iOS `16.5`, build `20F66`, after the IPSW is downloaded.

It runs the documented HakiOS sequence:

1. `sysimage/unpack.sh <user IPSW>`
2. `PREBUILT=1 REST=1 userland/build.sh`
3. `make loader`
4. `qemu/run-darwin.sh 1200 -display gtk`

The unpacker checks for the expected 20F66 IPSW size and can reject a different build. The QEMU guest is a virtual ARM64 machine; this is not an emulated A-series iPhone SoC. The HakiOS QEMU target has no physical iPhone cameras, Bluetooth or cellular hardware. The iOS userland is experimental.

## Host requirements and limitations

- Windows 10/11 with WSL 2 and an Ubuntu distribution.
- Working internet connection; the first launch installs build dependencies with `sudo apt-get`.
- Several GB of temporary disk space for extraction and APFS images.
- QEMU and ARM64 UEFI firmware packages available in Ubuntu.
- For the iOS path, the matching iPhone X iOS 16.5 (20F66) IPSW.

The WSL terminal stays open to show build output and QEMU logs. Close it to stop the current session. No firmware is bundled in Asterion or HakiOS; firmware is obtained separately from Apple.

HakiOS source and licensing: its XNU-derived portions are APSL-2.0 and other portions MIT, with third-party notices. Asterion invokes the upstream project rather than copying its implementation into this repository.
