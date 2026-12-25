# iPhone X A11 hardware-emulation plan

## Objective

Develop an experimental QEMU machine that behaves like an iPhone X (iPhone10,3; D22/D22AP; Apple A11/T8015) closely enough to boot iOS and support meaningful hardware and jailbreak research.

This is the sole iPhone X boot backend. The former generic ARM64 guest path has been removed.

“Looks like an iPhone” is not sufficient. The emulator must implement the platform contracts that iOS and low-level tools actually use. A jailbreak action must remain disabled until the relevant boot and USB/DFU behaviours are demonstrated by tests.

## Most relevant existing QEMU work

### KpwnZ/d22-qemu — exact iPhone X board, incomplete device model

Repository: https://github.com/KpwnZ/d22-qemu  
Latest reviewed commit: `4d7ed4c98fd9f0ac8b28e02392fa21f0123d35e1` (19 March 2024)  
QEMU version string: `6.1.94`

This is the closest existing starting point because it contains a `d22-idevice` machine explicitly described as D22/D221 iPhone X. Its source includes:
- XNU Mach-O kernelcache loading and boot-argument construction;
- parsing and rewriting Apple's flattened device tree;
- an Apple AIC device stub;
- UART wiring using an existing Exynos UART model;
- a minimal display console device.

But source inspection shows it is **not a complete iPhone hardware emulator**:
- it creates one generic Cortex-A57 CPU rather than modeling A11's two performance and four efficiency cores;
- the Apple AIC read/write and interrupt behaviour is mostly stub/logging code;
- the display update callback is empty;
- its boot path loads the XNU kernelcache directly rather than implementing Apple's BootROM and iBoot chain;
- the inspected machine does not provide the full A11 USB/DFU, SEP, NVMe, PMGR, power/clock and peripheral set;
- some machine functions are unfinished (for example, the display setup and kernel patch hooks).

So it is valuable as a **D22 kernel-loader and device-tree reference**, but it is not ready to run palera1n/checkm8 or to be passed off as a real iPhone. Its QEMU base is old and its repository licence metadata is not a simple permissive licence. Custom source files contain GPL-3.0-or-later notices. Do not copy or distribute its code until the licence and dependency obligations have been reviewed.

### ChefKiss Inferno — newer Apple-SoC QEMU reference

Repository: https://github.com/ChefKissInc/Inferno  
Inferno is a newer QEMU fork with Apple-SoC-specific work, but its documented board target is iPhone 11 / T8030 (A13), not D22/T8015. It can be evaluated as a source of newer Apple device-model ideas, but its machine cannot simply be selected for the iPhone X. Review its current active repository, exact revision and licences before importing code.

## Hardware target

- Product: iPhone X, `iPhone10,3`
- Board: D22 / D22AP (also D221AP family)
- SoC: Apple A11 Bionic / T8015
- CPU topology: two performance cores and four efficiency cores
- Initial OS target: iOS 16.5, build `20F66`
- Jailbreak research target: A11 checkm8 / palera1n compatibility
- Host: Windows x64, WSL2 Linux, QEMU TCG
- No generic-virt fallback; all iPhone X boot work targets D22/T8015

## Work completed in Asterion

### Device-tree inspection

Asterion now has a read-only inspector for Apple's flattened device-tree serialization. The iOS IPSW component is an IM4P container whose payload is LZFSE-compressed; after extracting and decompressing it, run:

```sh
cargo run --manifest-path tools/a11-dtb-inspect/Cargo.toml --release --bin a11-dtb-inspect -- /path/to/DeviceTree.d22ap.bin > a11-device-tree.json
```

The inspector handles Apple's native little-endian recursive format (32-byte property names, length/value pairs and child nodes), as well as standard FDT/DTB. It preserves raw `reg` payloads for CPU IDs, memory descriptors and non-MMIO properties, while only interpreting 16-byte multiples as the u64 base/size pairs consumed by the D22 machine. It reports:
- root model and compatible strings;
- node paths and compatible identifiers;
- MMIO `reg` base/size tuples using parent address/size-cell values;
- raw `ranges`, interrupt cells, status, interrupt-parent and phandle values.

Synthetic tests cover nested Apple nodes, D22-style 64-bit ranges/registers, 32-bit CPU `reg` values and malformed/truncated input. A first CI boot artifact confirmed the real tree contains mixed `reg` layouts; the initial parser rejected the memory node, and the parser has since been corrected to retain those properties. A successful fresh CI inventory is still required before using it as the board specification. The parser preserves raw interrupt cells and AIC-specific interrupt decoding is still outstanding.


### T8015 interrupt-controller correction and first replacement model

The iPhone X's T8015 is identified by the public Linux device-tree binding as `apple,t8015-aic`, which selects **AIC v1**, not AIC v2. The AIC v1 register block has `INFO`, `WHOAMI`, `EVENT`, `TARGET_CPU`, software-pending, mask and hardware-state registers in a single MMIO aperture. AIC v2's `IRQ_CFG` array and separate event aperture are used by later Apple SoCs.

Asterion's first experimental patch had treated the D22 controller as AIC v2. That assumption was wrong for T8015 and also expected a second device-tree register range that the public T8015 binding does not define. The build now uses a separate AIC v1 model instead. It implements the core register layout, target-CPU routing, level-triggered and software-pending IRQs, mask set/clear, read-to-ack event delivery, CPU identity and basic legacy IPI MMIO registers.

**This is still a partial device model.** The D22 QEMU machine instantiates six CPU profiles. A11 fast-IPI system registers and independent AIC/timer FIQ levels have actual synthetic guest regressions, but full interrupt priority, power/reset interactions and hardware-accurate multicore behaviour remain outstanding. A successful QEMU compile or synthetic regression does not prove installed iOS boot.



### Apple S5L UART replacement

The T8015 device tree declares the console-compatible UART as `apple,s5l-uart`, with 32-bit register access, a 16 KiB MMIO window at the SoC-relative UART base, and AIC interrupt source 282. The previous D22 machine wired this node to QEMU's Exynos4210 UART model.

Asterion now builds a separate `apple.s5l-uart` QEMU device for that node. The initial model covers the standard Samsung-derived register offsets used by the Linux driver, a 16-byte RX FIFO, console transmission through QEMU's chardev, receive timeout/threshold status, Apple-specific UCON interrupt enables, W1C status flags, and a dedicated AIC interrupt output. The D22 machine's UART constructor is patched to instantiate this device in place of `exynos4210_uart_create`.

**Known limitations:** the model currently has no DMA, exact clock/power-manager coupling, full modem-control implementation, migration state, or hardware-verified baud/timeout timing. The first target is reliable boot/console I/O and guest-visible interrupt behaviour, not a claim of complete UART fidelity. Runtime testing against the actual D22 XNU device tree remains required.



### T8015 PMGR register model

The genuine iOS 16.5 D22 device tree exposes 32 PMGR `reg` tuples. The 11 entries in `ps-regs` refer to two 1 MiB windows at SoC-relative offsets `0x32000000` and `0x35200000`. The packed `devices` property contains 142 48-byte descriptors; 37 virtual devices have no MMIO power-state register and 105 unique physical power-state registers belong to the first (97) and second (8) windows. Linux-style labelled child nodes are a separate representation.

Asterion maps only the main window and additional windows referenced by these power-state groups, at a lower MMIO priority than concrete peripheral devices such as the watchdog. The upstream loader previously hid the PMGR from the real kernel despite creating the emulator device. Preserve its compatible property and discover the packed Apple power-state register addresses, rather than assuming they are Linux-style subnodes. Power-state target writes complete immediately by updating the emulated ACTUAL state to the requested TARGET state. The separate synthetic PMGR test checks reset, clock-gate and active state transitions in both windows; successful IOKit registration still requires genuine boot testing.

The D221 template also declares 13 bridge register apertures beginning at
`bridge-reg-index` 19; bridge 11 is optional. The virtual backend exposes
the mandatory apertures as reset-zero writable/readable state. The
explicit development DT helper supplies reset-value setup for those
virtual bridges and a single clock point for the ECPU/PCPU domains,
because the static template omits iBoot's physical tuning tables. Actual
QoS, voltage sequencing and runtime DVFS are not emulated, and the
helper does not replace authentic hardware tuning data.

**This is a behavioural PMGR register model, not physical power management.** It does not gate clocks, toggle real power rails, sequence the CPU clusters, or implement every undocumented PMGR register. It is intended to let the guest's driver exercise the right address map and basic control protocol while later hardware models are added. Full PMGR semantics and runtime boot behaviour remain unverified.




### T8015 watchdog block

The public T8015 device tree maps the Apple watchdog at SoC-relative `0x0352b0000`, size `0x4000`, and routes its WD0 bark interrupt to AIC source 172. The upstream Linux `apple-wdt` driver documents three watchdog channels, 24 MHz reference-clock counters, the WD0 bark interrupt and WD1/WD2 reset controls.

Asterion now builds a dedicated `apple.t8015-wdt` device and maps it from the D22 device tree. It provides the WD0/WD1/WD2 counter, bite-time and control registers; schedules bark/bite deadlines against QEMU's virtual clock at 24 MHz; raises the WD0 bark IRQ with write-one-to-clear status; and requests a guest reset when an enabled bite deadline expires.

**Known limitations:** WD0's recovery-mode reset destination is not modeled separately from a normal guest reset. Exact reset-domain sequencing, clock gating, watchdog migration state and behaviour under every firmware configuration remain unverified. Runtime testing with the iOS 16.5 kernel is required before marking this component complete.


### A11 CPU identity and topology profile

The D22 build now registers `apple-mistral` and `apple-monsoon` CPU profile names. Their MIDR values use Apple's documented implementer/part-number encoding: Mistral part 9 and Monsoon part 8. The profiles also report the XNU `APPLEMONSOON` cache geometry: Mistral has 32 KiB data / 48 KiB instruction L1 and 1 MiB L2; Monsoon has 64 KiB data / 96 KiB instruction L1 and 8 MiB L2. All six CPU objects expose a 24 MHz `CNTFRQ_EL0` system-counter frequency, and the D22 XNU device-tree hand-off now publishes the same 24 MHz timebase instead of the fork's previous 2 MHz workaround. The D22 machine instantiates four Mistral identities and two Monsoon identities with T8015 hardware MPIDR affinities (`0x0`–`0x3`, `0x10004`, `0x10005`) corroborated by the upstream Linux T8015 device tree; Apple's D22 boot tree uses the logical `reg` IDs 0–5. The machine's default CPU count is six, and the AIC and virtual timer outputs are wired for all six CPU interfaces.

**This is not yet an Apple CPU core emulator.** Both profiles inherit QEMU's Cortex-A57 TCG execution model and feature registers, with Apple identities overlaid. Secondary CPU objects start powered off and are released only by the modeled T8015 PMGR start request and per-core RVBAR reset vector. Independent synthetic tests and genuine XNU have exercised all six virtual cores. Genuine restore APFS and early Ignition PID1 have been observed, but scheduler ticket-lock panics remain nondeterministic and normal installed iOS has not booted.

The CPU profiles now register three A11-specific system registers used by T8015 fast IPIs: `SYS_APL_IPI_RR_GLOBAL_EL1` (request/retract), `SYS_APL_IPI_SR_EL1` (pending status, write-one-to-clear), and `SYS_APL_IPI_CR_EL1` (global deferred-IPI countdown in reference-clock ticks). The counter is stored as a 16-bit value. A11's local fast-IPI request register is intentionally not registered because it is not present on T8015. The T8015 controller decodes the full eight-bit CPU (Aff0) and cluster (Aff1) fields and routes requests to the matching AIC FIQ output. All six T8015 CPUs have Aff1 zero; the Monsoon cores' raw MPIDR Aff2=1 remains preserved and is not the fast-IPI cluster field. This matches the upstream Linux Apple AIC register definitions and the genuine D22 XNU flat logical CPU IDs. A synthetic cross-cluster and invalid-target regression distinguishes this routing from the older Aff2/low-nibble decoder. It also reports the fast IPI through the AIC `EVENT` register with the IPI event type, while the system-register pending bit remains set until the guest acknowledges it. Immediate requests assert the FIQ immediately; retract cancels an asserted or scheduled request; deferred requests schedule an emulated timer using the 24 MHz reference clock; and nowake requests are suppressed while the target CPU is halted.

This is still a partial interrupt path: deferred timing accuracy, wake/sleep races, interrupt priority, and real A11 core behaviour have not been validated against hardware. Neither synthetic interprocessor interrupt delivery nor bounded restore userspace proves a stable installed iOS home-screen boot.


## Architecture

The emulator belongs in a separate QEMU backend, not in Rust UI toggles.

1. **Base and toolchain** — pin the D22 QEMU source for a reproducible baseline, review all licences, build it separately, and compare it with current QEMU/Inferno before choosing what to maintain.
2. **Board model** — create a maintained D22/T8015 machine with a versioned hardware description; do not label a generic CPU as A11.
3. **CPU complex** — model CPU clusters, reset and secondary-core startup, timers, exception routing and shared memory coherency.
4. **Memory and SoC fabric** — map RAM, Apple SoC MMIO, address translation, DMA and interrupt routing from measured device-tree/platform evidence.
5. **Boot chain** — implement the relevant BootROM/iBoot hand-off and boot-mode transitions. Direct kernel loading can be retained as a development shortcut, but must not be called physical boot-chain emulation.
6. **Platform devices** — implement PMGR, clocks/resets, AIC, GPIO, watchdog, I2C/SPMI and other hardware required by the boot trace. Each model needs known reset values, register semantics and tests.
7. **Storage** — model the iPhone's expected storage controller and boot/system/data partition layout; do not silently replace Apple hardware with virtio when iOS expects an Apple driver.
8. **USB and DFU** — model D22 USB device mode and its control-transfer/state behaviour, then integrate a host-side USB view and recovery workflow.
9. **SEP and security** — research A11 SEP/ROM/firmware interfaces. Any placeholder must be named a stub, have a defined scope, and never claim to be a genuine Secure Enclave.
10. **Other hardware** — display/DCP, touch, sensors, audio, power, battery and radios can be added in layers after the core boot path.
11. **Asterion integration** — select the backend per instance, capture logs, preserve snapshots and keep the D22/T8015 backend as the sole iPhone X target.

## Current D22 boot path: direct kernel hand-off, not BootROM

The pinned D22 QEMU machine currently takes paths for a kernelcache, device tree, ramdisk, trust cache and NVRAM proxy. Its `xnu_init_memory` routine scans the supplied kernelcache for a Mach-O image, loads the segments into guest RAM, patches the Apple device tree and constructs XNU boot arguments. It then enters the XNU kernel directly.

That is useful for kernel and driver bring-up, but it bypasses the immutable A11 BootROM and the normal iBoot/DFU stages. It therefore cannot exercise checkm8's BootROM vulnerability, and it cannot be described as an iPhone X booting through Apple's real secure-boot chain. The next boot work must add a separate early-boot/USB-DFU path rather than disguising this direct kernel loader as BootROM emulation.

The CI build now retains the compiled experimental D22 QEMU binary, runtime-library report and an explicit capability/limitation note in its workflow artifact. This makes it possible to test the machine independently of the removed generic ARM64 guest, but the artifact is still a developer build, not an end-user iPhone emulator.

## Jailbreak acceptance requirements

For an A11 checkm8/palera1n target, booting iOS userspace is not enough. The emulator must demonstrate:
- accurate D22 device and boot-mode identity;
- USB device-mode enumeration and DFU request/response behaviour;
- correct early-boot memory, register and control-flow behaviour;
- transition through the boot stages expected by the exploit;
- successful modified boot hand-off into the kernel and userspace;
- repeatable cold boot, recovery and state restore.

A successful USB handshake is not proof that the immutable BootROM behaviour is accurate. If the exploit relies on silicon behaviour that cannot be replicated faithfully, Asterion may still provide a research simulator, but must not claim compatibility with the real exploit.

## Milestones

### M0 — Verify the real D22 hardware inventory
- Keep boot work focused on the native D22/T8015 machine.
- Complete the CI run that extracts the iOS 16.5 D22 device tree and produces the inventory.
- Decode interrupt-controller-specific cells and identify device-tree nodes with register ranges.
- Map each required node to an existing QEMU model, a partial model, or a missing model.
- Review `KpwnZ/d22-qemu` machine code, dependencies, build system and licence obligations.

**Acceptance:** a checked-in or CI-attached D22 device inventory and a reviewed porting/gap matrix.

### M1 — Reproducible D22 QEMU baseline
- Pin the reviewed D22 QEMU revision and all submodules.
- Build it in an isolated WSL workspace; do not replace the installed QEMU or current guest.
- Verify `-M help` exposes the D22 machine and run its documented minimal kernel-loader path.
- Record every hardware stub and unsupported device.

**Acceptance:** reproducible build and a controlled D22 kernel boot attempt with saved logs.

### M2 — Make the D22 machine technically sound
- Fix unsafe assumptions and machine lifecycle issues from the old fork.
- Replace the one-core generic CPU configuration with a tested A11 cluster model or document the closest supported CPU approximation.
- Implement and test the actual AIC, timers, PMGR, clocks/resets and memory map from evidence.
- Add QEMU qtests for reset, MMIO, interrupts, timers and multicore startup.

**Acceptance:** deterministic CPU/memory/interrupt/platform tests without falsely reporting unimplemented devices as functional.

### M3 — Boot iOS on the D22 machine
- Load the correct iOS 16.5 components and device tree.
- Progress from kernel-loader bring-up to early userspace and stable SpringBoard.
- Compare the guest's hardware probes and logs against the D22 device tree.
- Add storage, display and input models as demanded by actual boot traces.

**Acceptance:** stable iOS userspace on the D22 machine, with unsupported hardware explicitly reported.

### M4 — Realistic recovery/DFU and jailbreak research
- Implement the D22 USB controller and host-visible DFU states.
- Validate protocol behaviour and relevant memory/boot assumptions.
- Test the checkm8 path only when the relevant immutable boot and USB behaviour is represented.
- If exploit behaviour cannot be reproduced, document the exact gap rather than simulating a successful jailbreak.

**Acceptance:** repeatable, independently tested DFU/boot behaviour and a verifiable jailbreak-tool run.

### M5 — User-facing jailbreak and IPA features
- Add an in-app jailbreak action only after the relevant A11 tool succeeds end-to-end.
- Add IPA import only after an actual guest signing/installation mechanism is demonstrated.
- Persist virtual storage and user data, with restore points before modifying the guest.

**Acceptance:** repeatable jailbreak, IPA installation/launch and state persistence across reboots.

## Engineering and licensing constraints

- This is a major systems project. The QEMU machine and device models are largely C; the Rust application coordinates builds and presents controls.
- QEMU TCG on an x86-64 host will be slow; more realistic emulation does not become hardware-accelerated merely by adding a machine model.
- Undocumented A11 peripherals need reverse engineering and clear evidence records.
- Never commit Apple firmware, ROMs, keys, tickets, certificates or private device data. Firmware remains user-supplied.
- Review GPL and per-file licensing before copying code from D22 QEMU, Inferno or upstream QEMU. Asterion's MIT licence does not override their licences.
- Never describe a stubbed SEP, BootROM, USB controller or display as hardware-accurate.
- Do not introduce a generic ARM64 guest as a substitute for the D22/T8015 target.
