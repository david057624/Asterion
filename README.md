# Asterion

Asterion is an experimental iPhone firmware research and virtualization workspace for Windows.

## Windows installer

The GitHub Actions build produces `Asterion-Setup-x64.exe`. The installer:
- Installs Asterion under `C:\Program Files\Asterion\`.
- Adds an Asterion Start Menu shortcut and offers an optional desktop shortcut.
- Offers WSL 2 and Ubuntu installation for the current experimental HakiOS boot path.
- Configures WSL 2 memory, processor and swap limits based on the host PC while preserving unrelated `.wslconfig` settings.
- Asterion installs its HakiOS/QEMU Linux dependencies automatically on the first iOS boot.
- Offers to launch Asterion when setup finishes.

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
      Logs\                         HakiOS and QEMU logs
      Tools\                        reserved for compatible tools
```

When possible, the instance firmware is hard-linked to the shared download cache to avoid duplicating a multi-gigabyte IPSW. If hard links are unavailable, Asterion copies the file. HakiOS's Linux build workspace is kept under the WSL user's `~/.asterion/instances/<instance-id>` directory so Linux build tools work on the WSL filesystem rather than slowly building on a Windows-mounted drive.

## Firmware

Asterion queries IPSW.me for firmware versions. Signed and unsigned releases can both be shown, downloaded and inspected. Apple signing status is displayed as information; it is not used as a general emulation gate. Boot support is decided by the selected emulator implementation, exact product identifier and build.

Downloading and inspecting an IPSW does not mean Asterion can boot it. Unsupported device/version combinations remain stored as firmware-only instances until a compatible boot implementation exists.

## Booting iOS 16.5

The integrated HakiOS path currently targets:
- Device: iPhone X (`iPhone10,3`)
- Firmware: iOS 16.5, build `20F66`
- Runtime: HakiOS on a generic ARM64 QEMU virtual machine through WSL 2

Create an iPhone X instance, download iOS 16.5 build 20F66, create the instance, and press **Boot iOS**. Asterion validates the exact IPSW checksum and product identity, prepares the HakiOS system images and the per-instance EFI loader, then launches QEMU in a separate WSLg window. The first boot needs about 12 GiB free in the WSL Linux filesystem; subsequent starts reuse the extracted firmware, APFS images and loader instead of rebuilding them each time.

Asterion uses a conservative maximum of 4 guest CPUs under TCG to avoid Darwin SMP lockup panics and uses multi-threaded TCG with a 1536 MiB translated-code cache. The guest retains 7 GiB of RAM. The larger translation cache reduces code-cache churn, while multi-threaded TCG uses separate host threads for guest CPUs. Software emulation remains substantially slower than native hardware virtualization; the guest has no GPU acceleration.

Asterion enables QEMU's virtual Ethernet connection. When WSLg's PulseAudio socket and QEMU's PulseAudio backend are available, guest audio is routed back to Windows. The QEMU session is configured for up to 24 hours; closing the QEMU window ends it sooner.

### Controls

- Hold and drag the mouse in the QEMU window to touch the iOS screen.
- `H` sends the Home button.
- `L` sends the Lock/Power button.
- `Up` and `Down` change volume.

### Phone screen mirroring and control

The launcher also exposes a noVNC browser gateway for the running guest:
- QEMU's VNC server remains bound to WSL loopback (127.0.0.1:5900).
- noVNC/websockify serves the display and forwards pointer input on TCP port 6080.
- On a phone connected to the same trusted Wi-Fi, open `http://<PC-LAN-IP>:6080/vnc.html?autoconnect=true&resize=scale`. Tap and drag on the guest display to send touch-style input.

**First-time WSL2 NAT setup (Windows PowerShell as Administrator):**

```powershell
$wslIp = (wsl.exe hostname -I).Trim().Split(' ')[0]
netsh interface portproxy delete v4tov4 listenaddress=0.0.0.0 listenport=6080 2>$null
netsh interface portproxy add v4tov4 listenaddress=0.0.0.0 listenport=6080 connectaddress=$wslIp connectport=6080
New-NetFirewallRule -DisplayName "Asterion phone remote control" -Direction Inbound -Profile Private -Protocol TCP -LocalPort 6080 -Action Allow
```

Find the PC's Wi-Fi IPv4 address with `ipconfig`, then use that address in the phone URL. If the WSL IP changes after a restart, rerun the portproxy commands. This gateway has no login in this experimental version: use it only on a trusted private Wi-Fi network, remove the firewall rule when finished, and never expose port 6080 to the internet.

### What works, and what does not

The pinned HakiOS QEMU profile documents a working display, mouse-as-touch input, keyboard buttons, virtual storage, virtio-net networking and virtio sound. Its QEMU device uses software rendering; it has no GPU acceleration.

This is not a complete iPhone emulator. It does not emulate an Apple A-series SoC, Secure Enclave, cellular modem, camera, Bluetooth, Face ID, haptics or the full physical boot chain. Apple activation, Apple ID, iCloud and the App Store are not supported. The current QEMU profile also does not preserve `/private/var` across sessions, so guest settings and application data may reset when QEMU exits. In-app display integration is not implemented; iOS opens in a separate QEMU window.

The GitHub Actions boot test has captured the iOS 16.5 Home Screen in QEMU. Interactive app coverage and long-session stability still need testing on end-user Windows/WSL2 installations.

## Experimental iPhone X hardware emulation
Asterion also has an experimental, isolated D22 QEMU build path and a preliminary AIC v2 controller patch. The patch maps both AIC register windows from the iPhone X tree, but remains single-CPU and is not yet validated against XNU or physical hardware. It is an engineering milestone, not a working iPhone emulator or jailbreak implementation.


A separate A11 hardware-emulation effort is planned for the iPhone X / iOS 16.5 target. It requires a dedicated QEMU machine and verified boot, platform-device and USB/DFU models; the current generic `virt` guest cannot run physical-device jailbreaks. See [the A11 hardware-emulation plan](docs/a11-hardware-emulation.md) for scope, milestones and acceptance criteria. This is research work, not a claim that checkm8 or palera1n already works in Asterion.

## A11 device-tree inspection (developer tool)

Asterion includes a read-only inspector for the iPhone X device tree. HakiOS extracts `DeviceTree.d22ap.im4p` from the iOS 16.5 IPSW. The IM4P payload is LZFSE-compressed and contains Apple's own flattened device-tree format (not a standard FDT/DTB), so decode it before inspecting:

```sh
# Run from the pinned HakiOS checkout after sysimage/unpack.sh.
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

The inspector understands Apple's serialized device-tree format and standard FDT/DTB. The report lists the board identity, compatible device identifiers, MMIO register regions, raw ranges and interrupt cells. It preserves each raw Apple `reg` property and only interprets 16-byte-or-larger multiples as little-endian 64-bit base/size pairs (the layout consumed by the D22 QEMU machine). Other `reg` layouts, including CPU IDs and memory descriptors, remain available as raw hex instead of causing parse failure. It does not emulate those devices or decrypt firmware. Apple interrupt-controller-specific decoding is not yet implemented. The CI boot job now performs this extraction and attaches `a11-device-tree.json` to its logs artifact, so the hardware inventory can be reviewed against the actual D22 image.

## Signing and jailbreak tools

The Tools page distinguishes physical-device utilities from tools that can run in the HakiOS guest. Existing jailbreaks and signing workflows depend on real Apple hardware, the genuine iOS boot/security environment and, in some cases, Secure Enclave or USB/DFU interactions. They cannot simply be installed into the current generic QEMU guest. Asterion therefore links to official project documentation but does not pretend to install an incompatible tool into a virtual instance.

## Updating

Asterion checks the project's GitHub Releases for a newer `Asterion-Setup-x64.exe`. The updater downloads and launches the installer silently. The Inno Setup installer replaces application files under Program Files; instances, IPSWs and other app data remain under `%LOCALAPPDATA%\Asterion\`.

The updater requires a published GitHub Release with an asset named exactly `Asterion-Setup-x64.exe`. No release is published automatically by this change.

## Build from source

```sh
cargo check --all-targets
cargo test --all-targets
cargo build --release
```
