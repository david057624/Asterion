# iPhone X A11 hardware-emulation plan

## Objective

Develop an experimental QEMU machine for an iPhone X (iPhone10,3; Apple A11) that can eventually boot a compatible iOS 16.5 environment and expose enough of the device's boot and hardware interfaces for research into jailbreak compatibility.

This is a separate emulator backend. The existing HakiOS-on-QEMU-virt boot path must remain available and unchanged as the known-working fallback.

A successful iOS boot on a generic ARM64 machine is not evidence that an iPhone is being emulated. A jailbreak installer UI must not be enabled until the guest exposes and passes the hardware interfaces the jailbreak actually needs.

## Current baseline

Asterion currently launches the pinned HakiOS revision on QEMU's generic ARM64 `virt` machine. HakiOS describes its QEMU target as having no SoC and uses emulated devices such as virtio input, block storage, networking and sound. This is why the existing guest can reach SpringBoard but cannot be treated as an iPhone X.

The HakiOS QEMU target is useful as a control experiment and as a source of reusable guest-side drivers. It is not an A11 hardware model.

## Target hardware and software

- Product: iPhone X, `iPhone10,3`
- SoC: Apple A11 Bionic
- Initial OS target: iOS 16.5, build `20F66`
- Initial jailbreak compatibility target: palera1n/checkm8 research on A11
- Host: Windows x64, WSL2 Linux, QEMU
- Existing fallback: HakiOS guest on generic QEMU `virt`

## Proposed architecture

The A11 work belongs in a dedicated QEMU machine implementation, not in a collection of UI toggles in the Rust frontend.

Proposed layers:

1. **Machine and memory map** — a distinct machine type (working name `asterion-iphone-x`), RAM layout, boot entry, device tree, interrupt controller and timer topology.
2. **CPU topology** — model the A11's heterogeneous CPU cluster and boot CPU behaviour. QEMU's available CPU models must be evaluated; naming a generic ARM CPU "A11" is not sufficient.
3. **Boot ROM / boot stages** — define a documented, testable boot flow and the interfaces between early boot stages, iBoot-like firmware and the kernel. Do not claim BootROM compatibility without a verified implementation.
4. **Platform controllers** — implement only peripherals required by the selected boot stage, then expand from observed guest accesses and device-tree requirements. Every register model needs provenance and tests.
5. **Storage and firmware loading** — provide a reproducible virtual storage model and a clear boundary between user-supplied firmware and emulator-owned code.
6. **USB and DFU** — model the USB controller and DFU transport needed for host-to-device recovery workflows. A USB device that merely prints "DFU" is not sufficient.
7. **Secure hardware boundary** — investigate the Secure Enclave and security-controller interfaces separately. A behavioural stub may support limited boot experiments but must never be described as a real SEP or as equivalent security.
8. **Host integration** — Asterion selects the machine backend per instance, captures serial/QEMU logs, preserves the current virt backend and reports unsupported hardware accurately.

## Jailbreak-specific requirements

For an A11 checkm8/palera1n research target, the critical question is not simply whether iOS boots. The emulator must reproduce the relevant early-boot and USB DFU behaviour closely enough that the exploit's assumptions are actually exercised.

The work must establish, with tests and logs:

- the expected device identity and boot mode transitions;
- USB enumeration and DFU request/response behaviour;
- the BootROM/early-boot memory and control-flow assumptions used by the exploit;
- hand-off into the next boot stage and recovery from failed attempts;
- whether the guest kernel and userspace can boot after the modified boot chain.

If the required vulnerability depends on immutable silicon behaviour that cannot be reproduced faithfully, the emulator may support a research-only simulated boot path but must not claim that the real checkm8 exploit works.

## Milestones and acceptance criteria

### M0 — Baseline and interface inventory
- Keep the existing iOS 16.5 HakiOS guest bootable.
- Record the exact QEMU command line, machine type, devices, firmware inputs and device tree.
- Inventory the A11/iPhone X boot stages and the interfaces each stage requires.
- Separate confirmed facts from hypotheses; cite source or test evidence for register maps and behaviours.

**Done when:** a reviewed hardware/boot dependency matrix exists and the current guest still boots unchanged.

### M1 — Separate machine backend
- Add a dedicated QEMU source/build integration path for the experimental iPhone X machine.
- Start with the minimum machine skeleton and deterministic serial output.
- Add automated smoke tests for reset, memory map, interrupt delivery and timer operation.
- Keep the machine unavailable in the normal UI until the smoke tests pass.

**Done when:** the custom machine starts reproducibly and passes its machine-level tests without affecting the generic `virt` backend.

### M2 — Early boot and device-tree bring-up
- Implement the minimum boot ROM/firmware hand-off model supported by available evidence.
- Generate or load a device tree describing only devices actually implemented.
- Add platform peripherals incrementally, each with unit tests and guest-visible diagnostics.

**Done when:** a controlled test payload can boot through the documented stages and enumerate the implemented platform devices.

### M3 — iOS kernel bring-up
- Adapt the HakiOS guest configuration only where the A11 machine's real interfaces require it.
- Bring up the kernel in stages; capture serial logs and compare expected device discovery.
- Do not reuse virtio devices as silent substitutes for missing Apple hardware.

**Done when:** the kernel reaches a stable userspace on the experimental machine, with unsupported components clearly listed.

### M4 — DFU and exploit compatibility research
- Implement and test USB/DFU state transitions.
- Build a test harness for protocol and memory-behaviour checks.
- Evaluate checkm8 compatibility against documented exploit assumptions.
- Treat a successful protocol handshake as necessary but not sufficient evidence of exploit compatibility.

**Done when:** independent tests demonstrate the required boot/DFU behaviours. Only then should Asterion expose an experimental jailbreak workflow.

### M5 — Jailbreak and IPA workflows
- Test the relevant jailbreak tooling against the experimental machine.
- Add a guided install action only after the tool completes successfully and the resulting guest state persists.
- Add IPA import only after a supported guest-side installation/signing mechanism is demonstrated.
- Persist the guest data volume and keep per-instance backups before modifications.

**Done when:** a jailbreak can be repeated from a clean instance and a test IPA can be installed, launched and retained across a reboot.

## Engineering constraints

- This is a substantial QEMU systems project, mostly C device-model and machine work; the Rust Asterion app is orchestration and UI, not the hardware emulator.
- QEMU TCG will remain slow. CPU translation speed is separate from hardware compatibility.
- The A11's proprietary implementation details and undocumented peripherals require reverse engineering and careful evidence tracking.
- The emulator must not include Apple's copyrighted firmware, keys, certificates or extracted device data. Users supply firmware they are entitled to use; check all upstream and third-party licences before redistributing binaries.
- Never label a stubbed SEP, BootROM, USB controller or device as hardware-accurate.
- Do not replace or delete the existing working HakiOS instance data during development.

## First implementation task

Complete M0 before attempting a custom machine: pin the exact HakiOS QEMU configuration used by Asterion, extract the device-tree and boot-stage assumptions from the pinned source, and produce a dependency table for the iPhone X target. Then create the separate QEMU machine skeleton and its smoke tests. This avoids building a speculative device model against the wrong guest boot contract.
