# D22 storage transport diagnostic, not installed-root boot

This is an original narrow T8015 mailbox/SART/NVMe register and block
transport implementation. Its only board integration is a named QTest
backend (`asterion-storage-fixture`) with QEMU's dummy-CPU accelerator.
Without that backend it changes no guest-visible hardware. With the
backend but TCG (including a QTest frontend), initialization fails
before the kernel loader. It snapshots the selected D22 or D221 ADT layout before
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

These tests use a synthetic kernel and a disposable file.
Core tests cover bounded SART authorization, completion queue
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

## NVMe transfer and queue rules

[NVMe 1.3c](https://www.nvmexpress.org/wp-content/uploads/NVM-Express-1_3c-2018.05.24-Ratified.pdf)
§4.3 permits a Qword-aligned initial PRP list within a page. The
[Linux Apple NVMe host driver](https://github.com/torvalds/linux/blob/master/drivers/nvme/host/apple.c)
uses a 256-byte pool for lists of up to 32 entries and includes T8015
ANS2. This establishes a useful test layout without assuming which
allocation policy the stock iOS driver uses.

Direct PRP2 data, subsequent data pages and continuation pointers must
remain aligned to the controller page size. If the remaining entries
cannot fit, the last slot links to the next list. The 128 KiB transfer
limit bounds this to two list spans and 33 data segments. The model checks
both lists and all payload ranges against board RAM, SART, queue regions
and each other before touching the disk. SGLs remain unsupported.

Under §§5.5–5.6 the host deletes the submission queue first. Unprocessed
entries blocked by a full completion queue are implicitly aborted.
Posted completions remain available until acknowledged or the host deletes
the completion queue. IRQ 270 reflects both admin and I/O completions.

## Volatile write cache

The writable fixture explicitly advertises a volatile write cache, matching
ordinary NVMe host cache-control semantics. Get/Set Features FID 6 reports
the actual policy; disabling requires a successful backend flush, and
writes then flush before completion even without FUA. Reset restores the
default enabled policy. Read-only fixtures advertise no writable cache.
Portable tests check the callback counts and error path; QTest checks
the reported policy and backing-file content, not power-loss durability.
See [Linux NVMe Identify controller layout](https://github.com/torvalds/linux/blob/master/include/linux/nvme.h)
and [block writeback cache control](https://github.com/torvalds/linux/blob/master/Documentation/block/writeback_cache_control.rst).

## Normal controller shutdown

The public [Linux Apple NVMe host driver](https://github.com/torvalds/linux/blob/master/drivers/nvme/host/apple.c)
uses the generic NVMe normal shutdown path, which writes CC.SHN and
polls CSTS.SHST. This synchronous test transport accepts normal shutdown
only after submission queues are quiescent; it completes after a successful
backend flush, leaves posted completions available for acknowledgement,
and blocks new submissions until controller reset. Flush failure sets
fatal status without reporting shutdown complete. Abrupt shutdown remains
unsupported. Portable tests cover flush failure, busy queues, reset and
completion draining; compiled QTest verifies backing-file bytes after
normal shutdown. This is storage lifecycle behavior, not an IOP startup
or stock guest boot claim.

## Read-only restore media regression

After the independent serial boot observation, CI reuses the same prepared
20F66 APFS ramdisk. To run the storage check alone with those inputs, use

```sh
python3 -B ci/d22-storage-qtest.py /path/to/qemu-system-aarch64 \
  /path/to/decoded-device-tree.bin \
  --restore-ramdisk /path/to/verified/restore-ramdisk.raw
```

The runner pins the size and SHA-256 from the
[verified 20F66 extraction](https://github.com/david057624/Asterion/actions/runs/51979288579/job/160711875774)
and attaches only a temporary read-only copy to the dummy-CPU backend.
It issues 816 reads of 128 KiB, alternates offset and chained PRP lists,
checks guard bytes, phase, interrupt levels, queue teardown and namespace
geometry, and compares the reassembled 106,954,752 bytes against the
pinned digest. QTest payload logging is disabled. No firmware is uploaded
by this check.

This verifies transport of a restore image. XNU still selects its independent
`md0` ramdisk. The test executes no guest driver and establishes no ANS
firmware startup, APFS mount, installed storage or boot authorization.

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
