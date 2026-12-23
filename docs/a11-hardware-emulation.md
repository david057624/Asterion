# iPhone X A11 hardware-emulation plan

## Objective

Develop an experimental QEMU machine for an iPhone X (iPhone10,3; Apple A11/T8015) that can boot a compatible iOS environment and expose the hardware interfaces needed for serious jailbreak-compatibility research.

This is a separate emulator backend. The existing HakiOS-on-QEMU-virt boot path remains the known-working fallback and must not be overwritten.

A successful iOS boot on a generic ARM64 machine is not evidence that an iPhone is being emulated. A jailbreak installer must not be enabled until the guest exposes and passes the relevant hardware and boot tests.

## What research has established

### Existing Apple SoC emulator to build on

[ChefKiss Inferno](https://github.com/ChefKissInc/Inferno) is a QEMU fork with an Apple SoC machine, SEP-related components, Apple-specific storage and USB/restore plumbing. It is a much better technical starting point than writing a complete iPhone board from zero.

Its publicly documented board is **iPhone 11 / n104ap / T8030 (A13)**, not the iPhone X / T8015. Its own issue/discussion history asked about support for older chips and did not provide an A11 machine at that point. A report from August 2026 shows an iOS 16.5.1 kernel progressing on the T8030 board, while USB/restore bring-up was still being debugged. Therefore:
- use Inferno as the first QEMU codebase to evaluate and build;
- do not select its T8030 machine for an iPhone X and call it A11;
- port or implement a dedicated T8015 machine and board profile;
- carry forward its SEP, NVMe and USB code only after checking what is T8030-specific;
- review its GPL-3.0/AGPL-3.0 and inherited QEMU licensing before copying code or distributing emulator binaries.

References:
- Inferno source and licence: https://github.com/ChefKissInc/Inferno
- Inferno moved its active development to https://git.chefkiss.dev/AppleHax/Inferno
- iPhone 11/T8030 scope and restore layout: https://chronic8000.github.io/aqemu/docs/ios-apple-soc-guide.html
- Inferno iOS 16.5.1 progress and remaining USB issue: https://github.com/ChefKissInc/Inferno/discussions/312
- Discussion of adding older SoCs: https://github.com/ChefKissInc/Inferno/discussions/231

### A11 hardware identity

The target is Apple A11 / T8015 / board D22 (iPhone X). A11 has two performance cores and four efficiency cores; a single generic Cortex-A CPU is not a faithful CPU model. Linux Apple-platform work provides public D22/T8015 device-tree descriptions and a useful list of documented SoC blocks. These are reference material for addresses and topology, not proof that a Linux driver model will satisfy Apple's iOS drivers.

Useful references:
- A11/T8015 overview: https://theapplewiki.com/wiki/T8015
- Linux Apple A11 device-tree patch, including D22/D221: https://lkml.iu.edu/2410.2/10136.html
- A11 hardware-block support inventory: https://github.com/HoolockLinux/docs/blob/master/features/A11.md
- D22 platform device identity: https://github.com/OrchardLinux/orchard

### Why the current Asterion guest is not enough

The existing guest is HakiOS on QEMU's generic ARM64 `virt` machine. Its virtual devices include virtio input, block, network and sound. Those are PC/emulator transports and do not reproduce Apple's SoC, BootROM, PMGR, USB controller, NVMe topology or Secure Enclave. The current path is useful as a control build and as a way to inspect iOS userspace, but it is not a jailbreak-capable iPhone model.

## Target

- Product: iPhone X, `iPhone10,3`
- Board: D22 / D22AP
- SoC: Apple A11 / T8015
- Initial OS target: iOS 16.5, build `20F66`
- Initial jailbreak target: palera1n/checkm8 compatibility research on A11
- Host: Windows x64, WSL2 Linux, QEMU TCG
- Fallback: current HakiOS guest on QEMU `virt`

## Work completed in Asterion

### Device-tree inventory tool

Asterion now has a read-only FDT parser and an inspection command:

```sh
cargo run --release --bin a11-dtb-inspect -- path/to/DeviceTree.d22ap.im4p > a11-device-tree.json
```

It finds an uncompressed flattened-device-tree payload inside an input file, checks the DTB header and structure boundaries, walks the nodes, and reports:
- root model and compatible strings;
- node paths and compatible identifiers;
- MMIO base/size tuples decoded using parent address/size-cell counts;
- raw interrupt cells, status, interrupt-parent and phandle values.

This tool does not decrypt or decompress a firmware component, resolve interrupt-controller-specific encodings, or emulate any device. If an IPSW component is encrypted/compressed, it must first be decoded with a compatible firmware tool. The parser has synthetic tests for nested FDT data, 64-bit register ranges, interrupts and malformed headers. It still needs to be run against the actual D22 iOS 16.5 DeviceTree extracted from the user's IPSW.

## Proposed architecture

The A11 work belongs in a dedicated QEMU machine implementation, not in UI toggles in the Rust frontend.

1. **QEMU base** — pin and build a compatible Inferno revision in a separate development workspace; keep it isolated from the current generic guest.
2. **T8015 machine** — add a D22/T8015 machine and device-tree profile. Do not reuse the T8030 identifier or board name.
3. **CPU topology** — model the two performance and four efficiency cores and the boot/secondary CPU start-up contract. Evaluate QEMU TCG CPU support; generic CPU naming is not enough.
4. **Memory and interrupts** — use the real D22 device tree to establish RAM layout, MMIO ranges, interrupt routing and timers. Add tests for each implemented region.
5. **Boot chain** — implement/document the boot-stage boundary and firmware hand-off. Do not claim immutable BootROM compatibility without evidence.
6. **Platform controllers** — implement the minimum devices required by early boot, then expand from observed guest accesses. Every device model needs register provenance, reset values, side effects and tests.
7. **Storage** — model the A11 device's expected storage controller and partition layout; do not silently substitute virtio if the iOS driver expects an Apple controller.
8. **USB and DFU** — model the actual D22 USB device-mode controller and DFU state transitions. USB enumeration alone is not enough.
9. **SEP and security** — investigate the A11 SEP/ROM/firmware contract. A behavioural stub may support limited experiments but must never be called a real Secure Enclave or equivalent security.
10. **Host integration** — Asterion selects the backend per instance, captures serial/QEMU logs, and keeps the current `virt` backend selectable.

## Jailbreak-specific acceptance tests

For A11 checkm8/palera1n research, iOS reaching SpringBoard is only one milestone. The emulator must reproduce the relevant early-boot and USB DFU behaviour closely enough that exploit assumptions are actually exercised.

Required evidence:
- D22 device identity and boot-mode transitions match the expected platform contract;
- DFU USB enumeration, control requests and state transitions are tested byte-for-byte;
- early-boot memory, register and control-flow assumptions are validated against known T8015 behaviour;
- the altered boot hand-off can continue into the expected next stage;
- the guest kernel and userspace boot after a modified boot chain;
- repeated cold boots and recoveries are deterministic.

If the exploit relies on immutable silicon behaviour that cannot be reproduced accurately, the emulator may support a research-only simulated boot path but must not claim the real checkm8 exploit works.

## Milestones

### M0 — Baseline and device-tree inventory
- Preserve the existing iOS 16.5 HakiOS guest.
- Record its QEMU command line, machine type, virtual devices, firmware inputs and boot logs.
- Run `a11-dtb-inspect` on the real D22 DeviceTree and save the resulting inventory as a development artifact.
- Build a dependency matrix mapping each D22 device-tree node to an implemented, partially implemented or missing QEMU model.
- Review Inferno source, its build system, device models and licences.

**Done when:** the actual D22 MMIO/interrupt/device inventory and a reviewed porting matrix exist.

### M1 — Buildable experimental emulator
- Pin a known Inferno source revision in an isolated workspace.
- Build the Apple SoC emulator for Linux x86_64/WSL2.
- Run its existing T8030 smoke test or a controlled test payload.
- Keep all A11 changes in a distinct patch series.

**Done when:** the known T8030 baseline builds and runs reproducibly on the Windows/WSL2 host.

### M2 — T8015 machine skeleton
- Add a new T8015/D22 machine type and machine-level tests.
- Implement the verified memory map, interrupt controller and timer behaviour.
- Add the A11 heterogeneous CPU topology.
- Keep unsupported devices explicit and fail fast on unsupported boot paths.

**Done when:** the A11 machine starts test payloads and passes reset, memory-map, interrupt, timer and SMP tests.

### M3 — Early boot and kernel
- Implement the minimum T8015 platform controller models required by the boot stages.
- Bring up the early boot chain, then XNU kernel, then userspace.
- Compare guest device discovery against the actual D22 device tree and logs.

**Done when:** iOS 16.5 reaches stable userspace on the T8015 machine without pretending that unimplemented hardware exists.

### M4 — DFU and exploit compatibility
- Implement and test the USB controller and DFU device-mode protocol.
- Validate the relevant checkm8 assumptions with repeatable protocol and memory tests.
- Do not equate a successful DFU handshake with a working exploit.

**Done when:** independent tests demonstrate the required early-boot/DFU behaviour and a checkm8 research attempt reaches the expected stages.

### M5 — Jailbreak and IPA workflows
- Test the appropriate A11 jailbreak tooling against the emulated device.
- Add an in-app jailbreak action only after the tool succeeds and state persists.
- Add IPA import only after a guest-side install/signing path is demonstrated.
- Persist guest user data and create restore points before jailbreak operations.

**Done when:** a clean instance can be jailbroken repeatedly, and a test IPA installs, launches and survives a reboot.

## Engineering constraints

- This is a substantial QEMU systems project, mainly C device-model and machine work. The Rust application handles orchestration and UI; it is not the hardware emulator.
- QEMU TCG will be slow. CPU translation performance and Apple hardware compatibility are separate problems.
- The A11's undocumented peripherals require reverse engineering and evidence tracking.
- Do not include Apple's copyrighted firmware, keys, tickets, ROMs, certificates or extracted device data in source control or releases. Users supply firmware they are entitled to use.
- Review upstream and third-party licences before copying, modifying or distributing emulator code or binaries. Inferno's licensing is not the same as Asterion's MIT licence.
- Never label a stubbed SEP, BootROM, USB controller or device as hardware-accurate.
- Do not replace or delete the existing working HakiOS instance data during development.
