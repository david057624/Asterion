# D22 boot integration

For the latest verified milestones and the current AppleImage4/AES provider blocker, see the [current D22 checkpoint](d22-current-status.md). The earlier hardware progression below is historical.

## Backend

Asterion's boot target is the iPhone X D22/D221 (Apple T8015/A11) QEMU machine. The former generic ARM64 guest integration has been removed and is not a supported or fallback boot path.

The current implementation is a development backend, not a working iPhone emulator. The D22 QEMU tree is built in CI from a pinned source revision, and the firmware tools extract the board-specific device tree from a user-supplied iOS IPSW.

## Current verified capabilities

- Build the pinned D22 QEMU fork and register the `d22-idevice` machine.
- Extract the iPhone X device tree from iOS 16.5 build 20F66.
- Inspect Apple's serialized device-tree format and inventory the T8015 CPU and MMIO topology.
- Exercise the direct XNU Mach-O loader with a synthetic ARM64 kernel image.
- CI #334 verified actual iOS 16.5 XNU entry and ARMv8.1 LSE atomics.
- CI #335 verified PAN execution and genuine XNU serial output.
- CI #337 verified NVRAM bring-up and genuine Image4 validator initialization.

These checks are not iOS userspace boot. The synthetic code is only a regression fixture. In a separate local development experiment, a consistent virtual boot nonce advanced the real kernel through Image4 and into Apple driver initialization. The next confirmed panic was `AMFI: No PMGR?`; the older loader actively hid the modeled PMGR from IOKit. CI #338 verified the two power-state register windows and the AIC/PMGR driver-start messages, but PMGR still could not register while its memory cache controller (MCC) dependency was hidden. Exposing the existing MCC aperture in a local diagnostic test let the genuine MCC driver finish startup; CI #340 passed bridge MMIO and progressed past bridge/voltage-state assertions. The next genuine kernel data abort at XNU PC `0xfffffff005677c2c` was translated via QEMU's own guest MMU: physical `0x208e70048` lies within a previously unmapped, overlapping PMGR auxiliary aperture. CI #341 verified the mapped aperture with 32-bit MMIO. The genuine kernel still failed because its instruction at that PC is a 64-bit load; the QEMU trace explicitly recorded `Invalid read at addr 0x50048, size 8, region apple.t8015-pmgr, reason: invalid size (min:4 max:4)`. The auxiliary model now supports aligned 64-bit accesses with coherent 32-bit aliases, while classified power-state registers retain their 32-bit interface. A regression writes a distinct high word and checks both access widths; it fails on the #341 binary. CI #342 passed the 64-bit regression and genuine XNU progressed to the next PMGR assertion, `pFreqMHz > 0`. The type-1 CPU performance-domain table uses a Q16 period (65,536,000 divided by MHz), not a hertz value. The virtual handoff now encodes the 1500 MHz DT hint as 43690; a run using the genuine iPhone X 20F66 restore ramdisk and trust cache confirmed the Apple PMGR driver reported 1500 MHz and passed that assertion. The guest was still in kernel initialization at the bounded timeout; QMP now captures all guest CPU registers in that case. The snapshot and MMIO trace show a poll of the unlisted T8015 PMGR power-state register at `0x232080240`: target 0xf is written, but actual bits remain zero. The model implements the observed target-to-actual handshake for this specific register, without treating arbitrary slots as power-state registers. The genuine restore XNU run on CI #343 advanced beyond that poll and then issued a 32-bit write to physical `0x22b008104` (QMP-translated FAR, PC `0xfffffff00567c8d0`). This is bridge tuple 30, optional bridge 11. Optional initialization data is absent from the static DT, but the physical aperture exists and the driver uses it later. Map the aperture independently of bridge-setting availability; the missing optional settings are still not invented. On #344 the genuine restore kernel progressed to bridge tuple 29 at physical `0x60c000000`, while the model incorrectly mapped it at `0x80c000000`. Apple arm-io declares a low child-offset range and a high identity-mapped range; the PMGR model now translates all declared windows through these triples and coalesces auxiliary physical aliases. The high-range regression uses the precise genuine fault address. CI #345 compiled the fix and its QEMU artifact mapped the parent bus ranges correctly, but exited before guest execution: the pinned upstream path lookup is fatal when optional `pmgr_mini` is absent. This is a host-side regression, not a new XNU panic. Optional PMGR lookup now examines direct children of arm-io without using the fatal path helper; the synthetic handoff also explicitly checks its outcome. With the corrected optional lookup, an archive-digest-verified #346 QEMU binary booted the genuine restore ramdisk and real trustcache past the high bridge through `ApplePPM::start success` and `AppleT8015PPM::start success`. The next data abort at PC `0xfffffff00730b6c8` was a 32-bit store of `0xc5acce55` to physical `0x208010fb0`, CPU0's DT-declared CoreSight software Lock Access Register. The following initialization writes another component at +0x20000. Emulate only the architected LAR/LSR pairs for those two components in each CPU aperture, reset locked, independent per pair, following Arm CoreSight SoC TRM DDI0480 and Linux CoreSight register definitions. These pairs expose no actual debug authentication, run control, trace capture, CPU register access, or memory interface; unmodeled registers remain unmapped. The new synthetic regression tests the exact fault address, lock/unlock/status and isolation. Actual #347 restore execution passed the CoreSight fault and wrote the lock key to both pairs of all six CPUs. A 100-second SHA-verified local restore run proceeded through the real `BSD root: md0, major 3, minor 0`, `apfs: mountroot called!`, APFS mounting the SydneyF20F66.arm64CustomerRamDisk volume, and `Darwin Ignition Sequence Version 1.0.0` with process-tagged `libignition: 1: arguments`. This is observed early restore userspace evidence, **not** a normal iOS, launchd, or SpringBoard certification. The trace also proves that CPU0 writes flat masks 0x10, 0x2, 0x8, 0x4 and 0x20 to PMGR registers 0x2320d4004 and 0x2320d4008, yet all secondaries remain PC=0. The new cold-start overlay derives RVBAR apertures from each CPU's `cpu-impl-reg`, initializes the virtual iBoot reset vector to the loaded XNU entry page (the real driver does not reprogram it), and wakes only the specifically requested CPU objects through QEMU's existing reset/power-on helper. A wholly synthetic fixture must independently execute CPU1 and CPU4, verify their MPIDR affinities and different MIDR part identities, write distinct guest memory markers, keep unrequested cores parked and suppress duplicate starts. No physical power rail, deep sleep, SEP or authenticated boot emulation is claimed. A separate CI diagnostic now downloads only the digest-validated genuine restore archive members from the pinned Apple CDN, runs the real kernel with its matching APFS ramdisk and restore trustcache, and publishes milestone metadata/logs only. The existing synthetic driver probe remains independent. CI #348 passed the secondary marker fixture, including MPIDR and MIDR checks. The independent genuine restore probe issued all five cold-start requests successfully, and itself panicked on CPU2 (the archive-digest-verified local artifact reproduced it on CPU3). This establishes real secondary XNU execution, not successful restore userspace on #348. The new fault at PC `0xfffffff0061291e8` is a 64-bit load at physical `0x208030200` in CI, `0x208130200` in the local run, followed by +8/+16 reads and 47-bit delta calculations. Apple's public XNU `osfmk/arm64/kpc.c` identifies ACC_CPMU_PMC0 offset 0x200 in the per-core CPMU component. Asterion now maps only those three read-only 64-bit counter snapshots per DT CPU. They read zero because Apple-specific event counting, programming and overflow interrupts are not implemented; do not mistake the inactive virtual snapshots for performance measurements. Writes, wrong sizes and other offsets remain unimplemented. The prior #347 ignition observation remains a separate verified milestone. Driver start alone does not prove successful driver registration.

## Required firmware inputs

The D22 runner accepts:
- A suitable decrypted ARM64 XNU kernelcache.
- The decoded D22 Apple device tree.
- A compatible ramdisk.
- A trustcache.
- An NVRAM proxy image.

Extracting an IM4P payload from an IPSW is not decryption or personalization. The standard IPSW may contain encrypted firmware, and the runner must reject inputs that are structurally unsuitable. Never commit Apple firmware, decryption keys, tickets, certificates or device-specific secrets.

### Explicit virtual direct-kernel development context

The static device tree in the 16.5 IPSW has an empty boot nonce and no
`BNCH` manifest property. The real normal kernel panics when Image4
attempts to read the missing value. For **virtual hardware bring-up only**,
create a temporary copy with a fresh virtual nonce and its SHA-384 digest:

```bash
python3 tools/d22-virtual-boot-context.py device-tree.d22ap.bin \
    --output device-tree.development.bin
```

For a further PMGR driver probe on the explicit virtual hardware profile,
add `--virtual-bridges --virtual-fixed-opp` when creating the temporary DT.
The bridge model is reset-zero readable/writable state for the mandatory
DT-described apertures. The virtual CPU has no DVFS, so the development
profile supplies one operating point for each CPU performance domain at
the static clock hint; its nominal voltage is virtual, not real Apple
calibration. These options refuse to replace existing hardware tunables
and do not change the optional-bridge mask or any trust/security settings.
A genuine iBoot-initialized tree is still necessary for physical tuning
or signed-chain fidelity.

Supply that file as `D22_DEVICETREE` to the direct-kernel runner for this
experiment. The helper refuses secure or personalized inputs, preserves
the original file and does not modify the security flags, manifest
authentication or any existing boot manifest. This is not an Apple-signed
ticket, secure-boot validation, device personalization or firmware
authorization. The ordinary static-DT CI test remains separate; the longer
development-only driver probe uses only temporary synthetic ancillary
images. Use authentic matching boot context for an actual signed chain.


## Next boot milestones

1. Pass the synthetic loader handoff test against the real D22 device tree.
2. Establish and verify a legitimate decrypted kernelcache input for D22.
3. Attempt a genuine XNU kernel boot and capture serial output.
4. Fix the first real kernel fault using the device-tree evidence and QEMU traces.
5. Implement the T8015 CPU, AIC, PMGR, clocks/resets, storage, SEP-facing interfaces and other devices demanded by the boot logs.
6. Progress from kernel entry to early userspace and then a stable SpringBoard session.

## Limitations

The current QEMU model is incomplete. It does not implement the complete A11 BootROM/iBoot chain, SEP, USB device mode/DFU, NVMe/ANS, display pipeline or all platform peripherals. It is not a checkm8/palera1n-compatible iPhone emulator. Asterion must not advertise iOS boot support until a genuine kernel and userspace boot are demonstrated on D22.
