# D22 direct-kernel bring-up

Asterion now includes `qemu/run-d22.sh`, a guarded launcher for the experimental D22/T8015 QEMU machine.

## Required inputs

The launcher expects user-supplied, already extracted firmware files:

- A decrypted 64-bit XNU kernelcache Mach-O.
- The decoded D22AP device tree.
- A ramdisk image.
- The trust-cache payload in the format expected by the D22 loader.
- An NVRAM proxy bank of exactly 8192 bytes. A zero-filled image is not a valid NVRAM bank; use an initialized bank for your test guest.

No Apple firmware, decryption keys, tickets, or device-specific data are included in the repository. The launcher checks that all files exist and are non-empty, then runs the D22 Mach-O inspector in strict loader-preflight mode. This requires a thin ARM64 Mach-O, an `LC_UNIXTHREAD` entry point inside a mapped segment, valid file/virtual segment ranges, and no encryption command explicitly marking the image encrypted. If encryption metadata is absent, the preflight warns that plaintext status is unknown; it does not claim the image is decrypted.

## Run

From the repository root in WSL/Linux, after downloading and extracting the `asterion-d22-qemu-build` CI artifact:

```sh
export D22_QEMU="$PWD/d22-qemu-logs/bin/qemu-system-aarch64"
export D22_KERNELCACHE="/path/to/decrypted-kernelcache"
export D22_DEVICETREE="/path/to/DeviceTree.d22ap"
export D22_RAMDISK="/path/to/ramdisk"
export D22_TRUSTCACHE="/path/to/trustcache"
export D22_NVRAM="/path/to/nvram-proxy"
export D22_RAM_SIZE=3G
bash qemu/run-d22.sh
```

Use `bash qemu/run-d22.sh --help` for the input list.

## Runtime configuration and limits

The runner selects six vCPUs, 3 GiB RAM by default, multi-threaded TCG, and a 2 GiB translation-block cache. RAM size suffixes are converted to bytes before being passed to the D22 machine's custom `ram-size` property; the upstream setter uses `strtoull` and does not understand suffixes itself.

This is a direct XNU kernel hand-off. It does not emulate the immutable BootROM, a complete iBoot chain, USB DFU, SEP or the native display controller. The default console uses serial output.

## Windows boot text

In the Windows diagnostic installer, select **Run virtual probe + XNU boot text** in the instance details. The WSL launcher pairs `ramfb=text` with `rd=md0 -v` so XNU draws into boot video memory. The scrollable view displays QEMU's actual 1125 × 2436 guest framebuffer. Use the ordinary serial probe for root and PID 1 milestone logs. The graphics preview keeps `ramfb=on` and can remain black.

For a prepared WSL instance, the equivalent launcher options are `run INSTANCE --virtual-driver-probe --boot-text-preview`. The launcher owns and removes the private Unix QMP socket. With `D22_CHECK_BOOT_TEXT=1`, the restore smoke test starts a second guest after the serial test and compares the first two lines of rendered pixels with the verified 20F66 banner. The check discards the screenshots and makes no claim about native display drivers or SpringBoard.

The six CPU profiles currently use the Cortex-A57 TCG execution backend with Apple identity overlays. Multi-threaded TCG is a host performance setting, not cycle-accurate A11 emulation. Actual guest performance must be measured after a successful kernel boot.

## Extracting iPhone X IPSW assets

The shared 20F66 IPSW has two iPhone X boards. The Windows launcher selects
`d22ap` for `iPhone10,3` and `d221ap` for `iPhone10,6`. For a manual restore
probe, use a fresh directory and specify the matching product.

```sh
python3 tools/d22-ipsw-extract.py /path/to/firmware.ipsw --restore-product iPhone10,3 -o d22-firmware
```

This requires a unique customer erase identity and checks the archive
digests of the kernelcache, device tree, restore ramdisk and both trust
caches. Omit `--restore-product` for the general inventory mode, which
can select the other board based on manifest order. The tool does not unpack unrelated
firmware, decrypt IMG4/IM4P payloads, or create a device-specific NVRAM proxy.
A successful extraction is therefore only the firmware-preparation stage;
the extracted kernelcache may still need legitimate decryption before it can
be passed to `qemu/run-d22.sh`.


## Unwrapping IM4P payloads and decoding the device tree

The extractor preserves each archive member's raw bytes and uses `.im4p`,
`.dmg`, and `.trustcache` extensions according to the component type. Use
Asterion's read-only unwrapping tool only on the IM4P firmware components to
extract the OCTET STRING payload without changing or decrypting it:

```sh
python3 tools/d22-img4-extract.py d22-firmware/devicetree.im4p
```

For the D22 device tree, the payload begins with the LZFSE stream signature
`bvx2`. To decode it, install the optional Python decoder and run:

```sh
python3 -m pip install lzfse
python3 tools/d22-img4-extract.py d22-firmware/devicetree.im4p --lzfse
python3 tools/d22-img4-extract.py d22-firmware/kernelcache.im4p --lzfse
```

This produces `devicetree.im4p.decoded` and `kernelcache.im4p.decoded`.
Pass the decoded device tree to the existing inspector:

```sh
cargo run --manifest-path tools/a11-dtb-inspect/Cargo.toml --release --bin a11-dtb-inspect -- d22-firmware/devicetree.im4p.decoded > d22-firmware/device-tree.json
```

Then inspect the decoded kernelcache header:

```sh
file d22-firmware/kernelcache.im4p.decoded
xxd -l 16 d22-firmware/kernelcache.im4p.decoded
```

If the kernelcache decodes to a valid 64-bit Mach-O, it may already be in
loadable plaintext form; confirm this from the actual output rather than
assuming that every IM4P component needs the same decryption treatment. The
same unwrapping command can inspect other IM4P payloads, but `--lzfse`
should only be used when the payload has a recognised LZFSE stream signature. This operation does not decrypt encrypted
firmware, personalize it, or validate its Apple signature.

## Inspecting and extracting the ARM64 kernelcache slice

The decompressed iPhone X kernelcache is a universal/FAT Mach-O. Inspect its
architecture table and validate the ARM64 Mach-O header and load commands:

```sh
python3 tools/d22-macho-inspect.py d22-firmware/kernelcache.im4p.decoded
```

Extract the ARM64 slice as a thin Mach-O for the D22 QEMU loader:

```sh
python3 tools/d22-macho-inspect.py d22-firmware/kernelcache.im4p.decoded \
  --extract-arm64 d22-firmware/kernelcache.arm64
file d22-firmware/kernelcache.arm64
```

The inspector checks FAT slice bounds, ARM64 CPU type, the 64-bit Mach-O
header, and load-command bounds. It does not decrypt or modify the kernel.

The inspector also reports the pinned D22 loader's additional assumptions:
an `LC_UNIXTHREAD` ARM64 entry point, whether that entry point lies
inside a mapped segment, and whether segment file ranges and sizes are safe
for the loader's copy loop. It reports Mach-O encryption metadata when present.
If no encryption-info command exists, encryption status is reported as
unknown—not as proof that the kernel is decrypted. A passing structural
check is not a bootability guarantee.



## Genuine restore ramdisk preparation (iOS 16.5, 20F66)

The D22/D221 IPSW contains an unencrypted raw APFS restore ramdisk inside
an IM4P `rdsk` wrapper and distinct restore/static trust caches. The
preparation utility verifies each BuildManifest archive digest, rejects
unexpected encryption/compression fields, unwraps the original payload,
and checks APFS geometry and cache record lengths. It does not sign,
personalize, or alter any Apple payload.

```bash
python3 tools/d22-prepare-restore.py d22-firmware --output d22-restore-inputs
```

For a **restore-environment development probe**, not a normal iOS home
screen boot, supply the originals to the runner with the memory disk root:

```bash
export D22_RAMDISK="$PWD/d22-restore-inputs/restore-ramdisk.raw"
export D22_TRUSTCACHE="$PWD/d22-restore-inputs/restore-trustcache.raw"
export D22_BOOTARGS="serial=3 rd=md0 -v"
bash qemu/run-d22.sh
```

Also provide the required kernelcache, device tree and NVRAM paths above.
For an explicitly unsigned virtual driver probe, the separate
`d22-virtual-boot-context.py` helper can create a disposable development
DT; this is not signed iBoot handoff. The restore environment does not
contain the installed normal iOS system/data volumes and cannot by itself
demonstrate a SpringBoard boot. CI retains only the new preparation
report, not additional raw Apple firmware artifacts.
