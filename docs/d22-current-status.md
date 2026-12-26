# Current D22 boot checkpoint

**Target:** iPhone X iPhone10,3 / D22AP / A11 (T8015), genuine iOS 16.5 build 20F66.
**Verified milestone:** direct XNU handoff, APFS restore ramdisk and early Ignition. **Not verified:** installed iOS or SpringBoard.

This checkpoint distinguishes actual guest behavior from synthetic hardware regressions and development-only diagnostics.

## Reproducible evidence

| Evidence | Result | Limitation |
| --- | --- | --- |
| [CI #366 genuine restore diagnostic](https://github.com/david057624/Asterion/actions/runs/51872490473) | Genuine XNU serial reached BSD root `md0`, APFS restore volume and Darwin Ignition PID 1 within a bounded run; no observed panic or root failure. | The serial report does not establish completed launchd startup, a listening restore service, or installed iOS. |
| Bounded local stock D22AP diagnosis of the digest-verified [CI #364 build](https://github.com/david057624/Asterion/actions/runs/51868034388) | PID 1 kernel exec flag and Mach-O UUID matched the original restore image's `/sbin/launchd`. One active thread was in `TH_WAIT` and there were zero direct children at the final paused snapshot. The same target thread's recorded linked call chain attributed that outstanding block to AppleImage4's ignition gate. | This establishes the current wait location, not userland instruction completion, absence of every service, or the cause of all possible boot stalls. |
| [CI #366 cold AES diagnostic](https://github.com/david057624/Asterion/actions/runs/51872490473) | All 13 compiled isolation negatives, six classifier tests and a separate paused startup gate passed. One actual selected-stock guest reached the first AES security-window access: 32-bit read at physical `0x2352d0000`; the observer reported it as unsupported and stopped. | No successful AES access, register value, hardware key, DMA, IRQ or cryptographic operation was supplied. It does not establish a ready crypto provider or an open ignition gate. |

The ordinary boot profile does not expose the cold AES observer or the target-only wait diagnostic. Its normal restore milestone is reported independently of these experiments. The CI diagnostic artifacts contain bounded logs and metadata, not an installed system disk or private device secrets.

## Current blocker

The exact release kernel's AppleImage4 initialization waits for an `IOAESAccelerator` provider before nonce-management finalization. The stock D22 `AppleS8000AESAccelerator` driver matches the `aes,s8000` device-tree node and has two physical MMIO apertures. The pinned QEMU backend has not implemented this provider. The first actual access is to its security/key-availability state, not simply an ordinary AES data queue.

The known nonce-domain descriptors in the stock Image4 producer use a registered, protected hardware-key class. The cold observer did not establish a live protected-key request or successful operation. Implementing ordinary guest-supplied-key AES alone has not been shown sufficient to satisfy Image4. No guessed status bits, fake keys, synthetic authorization, forced gate wake or changes to guest security checks are part of this checkpoint.

The direct-kernel profile uses the existing explicitly unsigned virtual bring-up context. An IPSW archive digest verifies the downloaded bytes, not Apple device-specific personalization. Apple explains [secure software update personalization](https://support.apple.com/en-gb/guide/security/secf683e0b36/web) and [hardware-bound key protection](https://support.apple.com/en-gb/guide/security/sec59b0b31ff/web). Apple's documented [Virtualization framework](https://developer.apple.com/documentation/virtualization) and [virtual Mac identifier](https://developer.apple.com/documentation/virtualization/vzmacmachineidentifier) concern supported macOS/Linux VMs on Mac hosts, not a documented D22 iOS UID interface on Windows. A valid virtual identity for this target is not currently established.

Examples of useful lawful, non-secret evidence for further engineering are exact A11 AES version 2 register documentation (including security-state/availability semantics, reset behavior, DMA and IRQ contracts), a supported cryptographic-provider interface, or Apple-authorized compatible firmware/virtual-hardware context. Do not attempt to extract a physical device's UID key or publish device-specific credentials. Do not substitute arbitrary data for authentication or key management.

## Remaining independent prerequisites

- A legitimate restore flow that actually starts the stock restore process and provisions matching installed system, data, boot metadata and cryptex volumes. The Windows diagnostic presently boots the restore ramdisk, not a provisioned installed system disk. Metadata inventory of firmware components is not an installed volume or verified signature/seal.
- Hardware-correct storage/ANS and any necessary firmware/service lifecycle. Synthetic QTest transport regressions do not establish production guest disk operation.
- Native display and guest input sufficient to verify real SpringBoard rendering and interaction. The available explicit guest-RAM boot text preview shows XNU-rendered boot text, not the native display pipeline or home screen.

Use the matching Windows D22 diagnostic installer and [runner instructions](d22-runner.md) for the current serial and boot-text probes. A successful install of the Asterion application or a green synthetic CI job is not a successfully booted iPhone.
