# Optional cold ANS discovery for D22 and D221 restore bring-up

This is an **observation profile**, not an ANS NVMe controller, RTKit
implementation, disk, firmware loader, signed boot, or installed iOS.
Normal boot and the existing synthetic storage QTest retain their original
behavior; the original ANS/SART compatible properties remain hidden unless
the startup-only `ans-discovery=on` diagnostic passes all gates.

The profile exposes precisely the stock 20F66 ANS and sart-ans compatible
nodes only. It requires TCG, no QTest, no block backend, known stock
kernel/restore ramdisk/restore trustcache SHA256 digests, known empty virtual
NVRAM, and existing md0 restore boot arguments. The private runner separately
requires the exact original 20F66 D22AP or D221AP device-tree size and SHA256,
the corresponding root model and the static trustcache digest. The
derived temporary virtual DT uses the ordinary restore context
constructor. Direct flag use outside the runner is not a stock-DT provenance
claim. No real device identity, personalized ticket, physical disk,
authorization bypass, SEP, arbitrary DMA, USB or secure storage is used.
No raw firmware, raw host log, serial, data writes or guest memory are retained
by the discovery runner. The report retains only the bounded original allowlisted
ANS marker transcript and SHA256 of its ASCII LF-joined lines (including final
LF), so another reader can independently reconstruct the same classifier result.

## Behavior

Both device trees contain six distinct nonempty ANS MMIO apertures
(0x257000000/0xc000, 0x259d20000/0x2000, 0x259cc0000/0x60000,
0x258000000/0x10000, 0x259b90000/0x8000, 0x259d43c00/0x400),
a nested CPU RUN register at 0x259d20044, and two zero tuples. The separate
SART aperture is 0x259c50000/0x8000. The DT specifies IRQs in exact order
266,265,268,267,270, IOP version 1, clock/power gate 154, clock IDs 311/312
and NVMe index 4. The ANS, SART and AIC phandles are local to each board.

| Model | Target | ANS | SART (iommu-parent) | AIC (interrupt-parent) |
| --- | --- | --- | --- | --- |
| iPhone10,3 | D22 | 73 | 75 | 28 |
| iPhone10,6 | D221 | 75 | 77 | 30 |

QEMU checks that each reference resolves uniquely to the expected node
under arm-io for the selected model. The existing packed PMGR table
resolves ANS2 id1 154, group4,index5 to 0x232080328. Validate these against
actual temporary DT before making nodes visible and reject any overlapping
existing MMIO region before mapping. No IRQ wiring/ready state is inferred
from the DT, and no unmodeled clock register is assigned a value.

Known public register descriptions: Linux
[Apple mailbox](https://github.com/torvalds/linux/blob/master/drivers/soc/apple/mailbox.c)
(blob 9770ef4fb7b48832aa2accaa740619a8049fe466), Linux
[Apple SART](https://github.com/torvalds/linux/blob/master/drivers/soc/apple/sart.c)
(blob b85ca751df655110bed854bb61befd08c68615e8), Linux
[Apple NVMe host](https://github.com/torvalds/linux/blob/master/drivers/nvme/host/apple.c)
(blob 7e104f43ecc9604aef06ab5e492d7e1fc8b6465a) and
[m1n1 PMGR](https://github.com/AsahiLinux/m1n1/blob/main/src/pmgr.c)
(blob c74acac2c8e25771e2806ea491d876974b857291). Used as interface/layout
facts, not copied driver code. Host-side protocol documentation is not
firmware and does not establish silicon reset values of reserved fields.

Minimal explicitly cold virtual state: 32-bit reads at mailbox control
0x257008108/0x25700810c report EMPTY, IOP CPU RUN at 0x259d20044 reports
stopped, 16 SART config/address entries are deny-all/zero. These are
observer state semantics, not measurements of physical powered-on silicon.
Every write (including SART programming and CPU RUN), FIFO payload access,
NVMe register access, unknown read, or invalid width is rejected with
MEMTX_ERROR and asks QEMU to stop with host error. No queue or IRQ is
implemented, no hardware reply, boot/status cookie, HELLO/ACK/READY, or
successful DMA path is emitted. The observer records only direction, width,
physical address and bounded disposition; existing PMGR reads/writes at gate
154 record selected raw reset/target/actual *bits*, not actual rails or IOP
power completion. It never changes the existing PMGR model. At most 128
entries are retained and then the diagnostic terminates. Unsupported
accesses are evidence of a missing model, not guest boot failures to mask.

## Reproducible gates

In normal handoff CI, the original five storage core and five real QTest
markers remain intact. The additional synthetic policy test exhaustively
checks each aligned 32-bit read/write throughout the seven windows, bad
width/address and no DMA/disk interface. Compiled negative tests prove
default and explicit off hide the observer, QTest and attached fixture disk
cannot enable it, and the observer rejects a changed IRQ list, mismatched
model, incorrect SART reference or synthetic kernel.
These tests execute no guest code. A full actual QEMU build/negative-gate
result is required before enabling any real guest observation; portable C
test and pinned source anchors are not a compiled QEMU result.

To run the actual stock discovery privately after passing compiled gates:

```sh
python3 -B ci/d22-ans-discovery.py /path/to/qemu-system-aarch64 \
  /path/to/verified/device-tree.d22ap.bin /path/to/verified/kernelcache.arm64 \
  /path/to/verified/restore-prepared /fresh/path/ans-discovery.json --seconds 180
```

Uses one bounded controlled single-thread TCG run of actual Apple kernel and
restore ramdisk, no QMP guest memory access. CI supports explicitly selecting
`ans_discovery: true` by manual workflow dispatch. A push to main also
selects this isolated profile only if one of nine exact ANS observer
source/installer, runner, gate or test files changes; no documentation-only,
CI/build-only, unrelated or pull-request event selects it. This supports
bounded discovery on the initial integration push without rerunning it
for unrelated work. The independent restore job first runs the compiled
negative gates on that exact downloaded QEMU executable and DT, regardless
of concurrent handoff-job status. The normal restore observation remains
unchanged and always runs without ANS exposure. The report records whether an actual guest
MMIO access was observed, first access, stop reason, immutable input hashes,
host and serial digests, process exit/timeout, and the explicit false firmware,
RTKit, disk, DMA, and normal iOS states. A mapped mode without actual MMIO is
not a driver probe; a PMGR gate access is not an ANS mailbox access. No guest
probe result has yet been obtained from the draft.

## Real next blocker

A power-on request, mailbox send, SART setup, firmware status or NVMe access
requires actual modeled behavior beyond this cold observer. Determine which
operation the actual guest first attempts; record it without accepting an
unimplemented value. The public host RTKit code does not provide an IOP
implementation, and the official stock restore inputs used here have not
established any matching T8015 ANS firmware, firmware loading context,
authorized startup material, namespace layout, or working controller.
A legitimately supplied matching firmware/startup context from the
official build or independently implemented ordinary virtual storage service
with documented behavior and real bounded I/O is required for later work.
Do not infer service readiness, authorization or successful signed boot from
the observer. Don't add canned firmware/secure responses.
