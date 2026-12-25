# D22 storage transport diagnostic, not installed-root boot

This is an original narrow T8015 mailbox/SART/NVMe register and block
transport implementation. Its only board integration is a named QTest
backend (`asterion-storage-fixture`) with QEMU's dummy-CPU accelerator.
Without that backend it changes no guest-visible hardware. With the
backend but TCG (including a QTest frontend), initialization fails
before the kernel loader. It snapshots the real D221 ADT layout before
the existing loader hides unimplemented device compatibility strings
and maps the limited diagnostic register windows after board wiring.
It leaves that normal guest device-tree filtering untouched.

```sh
cc -std=c11 -O2 -g -Wall -Wextra -Werror -Wconversion -Wshadow \
  -Wstrict-prototypes -Wmissing-prototypes -I patches/d22-qemu \
  patches/d22-qemu/t8015-storage-core.c tests/test-t8015-storage.c \
  -o /tmp/test-t8015-storage
/tmp/test-t8015-storage
python3 ci/d22-storage-dt-check.py /path/to/decoded-d221-device-tree.bin
python3 ci/d22-storage-qtest.py /path/to/qemu-system-aarch64 /path/to/decoded-d221-device-tree.bin
```

Tests use a synthetic kernel and disposable file, not iOS or a physical
drive. Core tests cover bounded SART authorization, completion queue
semantics, denied DMA, real sector persistence and errors. Adapter CI
requires default-disabled, TCG rejection, wrong-DT rejection and actual
file/guest-memory round-trip including IRQ270 level/mask transitions.
The boot-status register deliberately never reports ANS firmware ready.

No real guest can select this transport. No actual ANS/RTKit IOP service,
SEP, encrypted storage, installed APFS boot, restore authorization,
activation, or home screen is provided. Normal-guest integration needs
measured IOP startup, valid DMA/IRQ, asynchronous block requests and
device reset/migration lifecycle. Existing restore ramdisk PID1 is a
separate result, not normal installed iOS.

## Future explicitly authorized disk input

An already-restored APFS disk can be a future normal-boot *input* if the
user lawfully provides one that is actually authorized for the same
modeled device and firmware context. That avoids reconstructing
system/data/preboot/Cryptex from distribution DMGs, not Apple
authorization or secure-storage requirements. No such image or matching
authorization has been demonstrated here. A physical phone's NAND
cannot be assumed portable: device binding, SEP/user data protection,
SSV seal and Cryptex metadata must verify in the original supported
context. User possession or a matching SHA-256 alone is not authorization.

Keep original image read-only and local; make a uniquely named scratch
overlay only after explicit selection. Do not autodetect or open raw
host disks, physical phones or unrelated images. Verify source/provenance,
declared format, virtual size, image SHA-256 and bounds, reject backing
paths/external references outside the explicit input, and inspect GPT/APFS
partition/container/volume metadata and checksums read-only. Require
matching iOS 16.5 20F66 / D221 system root, data, preboot and Cryptex
identities and actual valid signed system seal and authorized boot
context independently; do not generate fake signatures, root hashes,
keybags, SEP replies or activation. If keys, verified authorization or
required firmware are unavailable, stop at the reported blocker.
The QTest-only adapter does not accept or mount such an image as a
production guest disk. Do not upload device data, tickets, secrets or
firmware to GitHub. See Apple's [secure software updates](https://support.apple.com/guide/security/secure-software-updates-secf683e0b36/web),
[signed system volume](https://support.apple.com/guide/security/signed-system-volume-security-secd698747c9/web)
and [data protection](https://support.apple.com/en-gb/guide/security/sece8608431d/web).
