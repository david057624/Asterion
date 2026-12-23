# Architecture notes

## Current implementation

- `devices`: initial target-device profile metadata.
- `firmware`: IPSW archive opening and BuildManifest parsing.
- `main`: desktop UI and application state.
- `device_tree`: read-only flattened-device-tree parser used by the `a11-dtb-inspect` developer command.

The UI and firmware parser are not an emulation layer. The existing HakiOS guest executes on QEMU's generic ARM64 `virt` machine; it does not emulate an Apple A-series SoC.

## Emulator boundaries

The Apple hardware backend must remain a separate component from the Windows UI and the known-working HakiOS guest.

1. **Firmware inventory** — archive validation, manifest parsing, build identity enumeration and component extraction.
2. **Device-tree inventory** — decode the target DTB and map each hardware node, register range and interrupt to a planned device model. The A11 inspection tool currently reports raw interrupt cells; interrupt-controller-specific decoding remains future work.
3. **CPU execution** — ARM64 execution, A11 heterogeneous CPU topology, exceptions, timers and deterministic test harnesses.
4. **Memory system** — address spaces, MMIO regions, RAM map and device memory.
5. **Platform devices** — interrupt controller, power manager, clock/reset, storage, display, input, USB/DFU and other board-specific controllers.
6. **Boot and security** — boot-stage hand-off, SEP interfaces and the boundary between accurate emulation and explicitly documented stubs.
7. **Host integration** — Windows/WSL launch, windowing, rendering, input translation, logs and persistent virtual-device state.

## Development strategy

- Evaluate the existing ChefKiss Inferno QEMU fork as the likely base; its current public documentation targets the iPhone 11/T8030 board, so Asterion needs a separate T8015/D22 port.
- Keep source revisions pinned and build the experimental emulator in a separate WSL workspace.
- Preserve the existing QEMU `virt` path as a fallback and regression control.
- Promote a hardware model only after it has register-level tests and evidence from the target device tree or other reliable reverse-engineering material.

## Constraints

Modern iOS is tightly coupled to Apple silicon, secure boot, proprietary firmware and hardware-backed services. An IPSW alone does not provide a PC-compatible virtual machine. Achieving useful boot progress requires device-specific research and substantial compatibility work. The project must report unsupported functionality honestly rather than presenting a UI mock-up as a running iPhone.
