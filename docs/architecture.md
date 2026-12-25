# Architecture notes

## Current implementation

- `devices`: supported device-profile metadata.
- `firmware`: IPSW archive inspection and BuildManifest parsing.
- `main`: Windows desktop UI and instance orchestration.
- `device_tree`: standard flattened device-tree (FDT/DTB) parser.
- `apple_device_tree`: Apple-native flattened device-tree parser.
- `a11-dtb-inspect`: developer CLI that reports the actual iPhone X board's device-tree nodes, registers, ranges and raw interrupts.
- `qemu/run-d22.sh`: launches the experimental D22 QEMU machine with explicitly supplied firmware inputs.

The previous generic ARM64 guest path has been removed. Asterion has not yet booted a genuine iOS kernel on D22.

## Candidate Apple hardware backend

The closest discovered board-specific QEMU project is [KpwnZ/d22-qemu](https://github.com/KpwnZ/d22-qemu). It has a D22/D221 iPhone X machine and an XNU kernelcache loader, but source review found only a small subset of the platform is modeled. Its single Cortex-A57 CPU, mostly stubbed Apple AIC, empty display-update callback and direct kernel loading do not constitute a full A11/BootROM/SEP/DFU implementation.

Asterion has an isolated CI build check pinned to commit `4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1`. This verifies whether the old D22 machine can still be built and registered by its QEMU build. It does not certify hardware accuracy or iOS boot support.

[ChefKiss Inferno](https://github.com/ChefKissInc/Inferno) is a secondary reference for newer Apple-SoC QEMU work, but its documented target is the iPhone 11/T8030, not D22/T8015. Its devices must not be treated as interchangeable with A11 hardware.

## Required emulator layers

The full Apple-platform backend must be implemented and tested in a separate QEMU development tree:

1. **Firmware inventory** — validate the user-supplied IPSW and identify the correct board-specific firmware components.
2. **Device tree** — parse Apple's serialized tree and map all device nodes, register ranges, interrupts and power relationships.
3. **CPU complex** — model A11's heterogeneous CPU clusters, reset behaviour, timers, exceptions and secondary CPU startup.
4. **Memory and SoC fabric** — memory map, MMIO, DMA, interrupt routing, address translation and coherency.
5. **Platform devices** — Apple interrupt controller, PMGR, clocks/resets, GPIO, UART, I2C/SPMI, watchdog and other boot-required hardware.
6. **Boot and security** — boot-stage hand-off, relevant ROM behaviour, SEP interfaces and clearly isolated security stubs.
7. **Storage and USB** — Apple storage controller and partition layout, USB device mode, DFU and host-visible recovery state.
8. **Display and input** — display pipeline, framebuffer, touch controller and input routing.
9. **Host integration** — WSL launch, rendering, input, snapshots, logs, and a clear backend selection per virtual device.

## Development strategy

- Keep all boot work on the native D22/T8015 machine; do not reintroduce a generic ARM64 guest as an iPhone substitute.
- Build the pinned D22 QEMU baseline in isolation; do not replace the installed QEMU or copy third-party source into Asterion before reviewing its per-file licence obligations.
- Use the actual D22 iOS 16.5 device-tree inventory and boot logs to drive implementation. Do not guess register addresses or silently map unknown hardware to virtio.
- Keep every device model behind tests for reset values, reads/writes, interrupts, timers, DMA and guest-visible behaviour.
- Add the in-app Apple-hardware backend only after a repeatable kernel boot path exists.

## Constraints

The iPhone's boot and runtime environment is strongly coupled to Apple silicon, proprietary firmware and hardware-backed services. A firmware archive is not itself a PC-compatible virtual machine. Full compatibility requires substantial reverse engineering and detailed device models. QEMU TCG will also remain slower than native hardware. Unsupported devices and security features must be reported accurately rather than presented as working.
