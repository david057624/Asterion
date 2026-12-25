# D22 boot integration

## Backend

Asterion's boot target is the iPhone X D22/D221 (Apple T8015/A11) QEMU machine. The former generic ARM64 guest integration has been removed and is not a supported or fallback boot path.

The current implementation is a development backend, not a working iPhone emulator. The D22 QEMU tree is built in CI from a pinned source revision, and the firmware tools extract the board-specific device tree from a user-supplied iOS IPSW.

## Current verified capabilities

- Build the pinned D22 QEMU fork and register the `d22-idevice` machine.
- Extract the iPhone X device tree from iOS 16.5 build 20F66.
- Inspect Apple's serialized device-tree format and inventory the T8015 CPU and MMIO topology.
- Exercise the direct XNU Mach-O loader with a synthetic ARM64 kernel image.

These checks do not prove that a real iOS kernel boots. The synthetic image is not Apple's kernel and is used only to test loader mechanics.

## Required firmware inputs

The D22 runner accepts:
- A suitable decrypted ARM64 XNU kernelcache.
- The decoded D22 Apple device tree.
- A compatible ramdisk.
- A trustcache.
- An NVRAM proxy image.

Extracting an IM4P payload from an IPSW is not decryption or personalization. The standard IPSW may contain encrypted firmware, and the runner must reject inputs that are structurally unsuitable. Never commit Apple firmware, decryption keys, tickets, certificates or device-specific secrets.

## Next boot milestones

1. Pass the synthetic loader handoff test against the real D22 device tree.
2. Establish and verify a legitimate decrypted kernelcache input for D22.
3. Attempt a genuine XNU kernel boot and capture serial output.
4. Fix the first real kernel fault using the device-tree evidence and QEMU traces.
5. Implement the T8015 CPU, AIC, PMGR, clocks/resets, storage, SEP-facing interfaces and other devices demanded by the boot logs.
6. Progress from kernel entry to early userspace and then a stable SpringBoard session.

## Limitations

The current QEMU model is incomplete. It does not implement the complete A11 BootROM/iBoot chain, SEP, USB device mode/DFU, NVMe/ANS, display pipeline or all platform peripherals. It is not a checkm8/palera1n-compatible iPhone emulator. Asterion must not advertise iOS boot support until a genuine kernel and userspace boot are demonstrated on D22.
