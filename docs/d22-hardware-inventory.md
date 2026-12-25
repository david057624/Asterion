# D22 hardware inventory — iPhone X / iOS 16.5

This is a working inventory of the decompressed `DeviceTree.d22ap.im4p` extracted from the iOS 16.5 (20F66) IPSW selected as the initial D22 firmware reference. It is based on the actual 186,040-byte Apple flattened device tree extracted from the IPSW firmware artifact, inspected independently after the initial Rust parser rejected mixed `reg` payload lengths. Asterion's native Apple parser now retains those raw payloads and exposes the CPU/AIC fields; a fresh CI artifact is still required to confirm the Rust report end-to-end.

This file records what the device tree declares. A declared device or register range is not evidence that the device has been emulated.

## Board identity

- Root identity: `D22AP`, `iPhone10,3`, `AppleARM`
- Board: D22 / iPhone X
- SoC family: T8015 / A11 Bionic

## CPU complex

The tree declares six CPU nodes:

| CPU node | Compatible | Cluster type | Cluster ID | Cluster-core ID | Initial state |
|---|---|---|---:|---:|---|
| cpu0 | `apple,mistral`, `ARM,v8` | E | 0 | 0 | running |
| cpu1 | `apple,mistral`, `ARM,v8` | E | 0 | 1 | waiting |
| cpu2 | `apple,mistral`, `ARM,v8` | E | 0 | 2 | waiting |
| cpu3 | `apple,mistral`, `ARM,v8` | E | 0 | 3 | waiting |
| cpu4 | `apple,monsoon`, `ARM,v8` | P | 1 | 0 | waiting |
| cpu5 | `apple,monsoon`, `ARM,v8` | P | 1 | 1 | waiting |

This is four Mistral efficiency cores plus two Monsoon performance cores. The current upstream D22 QEMU machine instead creates one generic Cortex-A57 CPU. That is not an adequate model of this topology. A faithful implementation needs an A11 CPU model or a clearly labelled architectural approximation, cluster-aware reset and power sequencing, and guest-visible secondary-core startup.

The CPU nodes also expose Apple-specific properties such as `cpu-impl-reg`, `cpm-impl-reg`, `acc-impl-reg`, `function-enable_core`, `function-cpu_idle`, `function-ipi_dispatch` and `function-ipi_dispatch_other`. These must be preserved and investigated; they are not ordinary ARM PSCI descriptions.

## Interrupt controller

The `/device-tree/arm-io/aic` node reports:

- `compatible = aic,1`
- `aic-version = 2`
- `#main-cpus = 6`
- `#interrupt-cells = 1`
- `ipid-mask` length: 48 bytes (12 32-bit words)
- `target-destinations` length: 48 bytes
- `reg` contains two little-endian 64-bit base/size pairs: `(0x32100000, 0x8000)` and `(0x32108000, 0x1000)`

The D22 QEMU implementation derives a 384-interrupt capacity from the 48-byte `ipid-mask` property. The tree's full values must be used, not an assumed generic interrupt count.

There is an unresolved version/layout ambiguity in the extracted tree: it reports both `compatible = aic,1` and `aic-version = 2`. The latter property must not be interpreted as proof that the controller uses the later AIC v2 register layout; the compatible string and actual T8015 register behaviour must be reconciled against authoritative driver/source evidence or guest traces.

The current Asterion CI build replaces upstream `apple-aic.c` with `patches/d22-qemu/apple-aic-v1.c`, a single-aperture T8015 AIC v1 behavioural model. It derives a 384-IRQ count from the 48-byte `ipid-mask`, maps the first 0x8000-byte window, and does not implement the second 0x1000-byte range as a separate event aperture. It includes experimental Apple fast-IPI hooks, but IRQ routing and fast-IPI semantics remain incomplete and unverified. There is currently no AIC v2 model staged in this patch directory. Compilation does not prove register-level accuracy.

## Power management and clocks

The tree declares `/device-tree/arm-io/pmgr` with `compatible = pmgr1,t8015` and a 512-byte `reg` property (32 64-bit base/size pairs under the D22 parser's interpretation). It also contains CPU power-gating, clock-gating, frequency, bridge and voltage properties.

The PMGR is a critical dependency for bringing the five waiting cores out of reset and supporting cluster power/idle transitions. The current D22 QEMU build now includes an experimental T8015 PMGR MMIO model for the two declared windows. It exposes register storage and a simplified target-to-actual power-state transition; it does not physically gate clocks, assert/deassert reset lines, or switch power rails. The model is not yet validated against XNU register traces and is not sufficient on its own to start the secondary CPUs. Clock/reset sequencing and hardware-accurate domain semantics remain required for a stable boot.

## USB and DFU-relevant hardware

The tree contains an Apple USB hierarchy under `/device-tree/arm-io`:

- `otgphyctrl`
- `usb-complex`
- `usb-device`
- `usb-ehci0`
- `usb-ohci0`

The current D22 QEMU machine does not provide an iPhone X USB device-mode controller or a usable host-facing DFU implementation. An EHCI/OHCI host controller is not a replacement for the device-mode controller needed for recovery and checkm8 research. The USB-device, PHY and power-management path must be modelled and tested.

## Storage, security and display

The same tree declares, among others:

- `ans` and `sart-ans` for Apple storage and its address-translation/security path;
- `sep` for the Secure Enclave;
- `disp0`, `dart-disp0`, `mipi-dsim`, scaler and image-processing devices;
- `gpio`, `spmi`, `i2c*`, `uart*`, watchdog, AES, audio and thermal devices.

The current D22 QEMU baseline does not emulate this complete platform. A working XNU kernel loader is only a development shortcut; it does not provide the Apple boot ROM/iBoot/SEP chain or the hardware-backed services required for an iPhone-like runtime.

## Implementation order

1. Build and verify the isolated D22 QEMU baseline.
2. Resolve the AIC binding/version ambiguity; validate the actual T8015 register windows and IRQ semantics, add MMIO/qtests, then implement six CPU contexts and Apple fast-IPI behaviour.
3. Implement T8015 PMGR, clocks/resets and secondary CPU power-up.
4. Model storage/ANS and the required DMA/address translation path for a stable XNU boot.
5. Implement Apple USB device mode, OTG PHY, DFU and host transport.
6. Implement the SEP contract to the level required by the target boot and OS, clearly separating stubs from real security emulation.
7. Add display, touch, audio, sensors and remaining peripherals from actual guest traces.

The jailbreak milestone is not met by reaching SpringBoard. It requires the boot/DFU and immutable-ROM behaviours relied upon by the actual A11 exploit to be represented and independently tested.
