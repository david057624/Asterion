# Architecture notes

## Current implementation

The application is deliberately split into small modules:

- `devices`: initial target-device profile metadata.
- `firmware`: IPSW archive opening and BuildManifest parsing.
- `main`: desktop UI and application state.

The UI and firmware parser are not an emulation layer. No device CPU is currently executed and no Apple boot component is loaded.

## Proposed emulator boundaries

Future work should keep these concerns separate:

1. **Firmware inventory** — archive validation, manifest parsing, build identity enumeration and component extraction.
2. **CPU execution** — ARM64 instruction execution, exceptions, timers and deterministic test harnesses.
3. **Memory system** — address spaces, MMIO regions and device memory.
4. **Platform devices** — interrupt controller, timers, storage, display, input and networking.
5. **Boot research** — documented analysis of the boot stages and the hardware services each stage expects.
6. **Host integration** — windowing, rendering, input translation and persistent virtual-device state.

## Constraints

Modern iOS is tightly coupled to Apple silicon, secure boot, proprietary firmware and hardware-backed services. An IPSW alone does not provide a PC-compatible virtual machine. Achieving useful boot progress will require device-specific research and likely substantial compatibility work. The project must report unsupported functionality honestly rather than presenting a UI mock-up as a running iPhone.
