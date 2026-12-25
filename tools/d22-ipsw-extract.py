#!/usr/bin/env python3
"""Inventory and extract iPhone X (D22AP) boot assets from an IPSW.

This does not decrypt IMG4/IM4P firmware or generate device-specific NVRAM.
It selects the matching BuildIdentity from BuildManifest.plist and extracts
only manifest-referenced files, without unpacking the entire IPSW.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import plistlib
import sys
import zipfile
from pathlib import Path, PurePosixPath

PRODUCT_BOARDS = {"iPhone10,3": "d22ap", "iPhone10,6": "d221ap"}
TARGET_PRODUCTS = set(PRODUCT_BOARDS)
RESTORE_ROLES = ("KernelCache", "DeviceTree", "RestoreRamDisk", "RestoreTrustCache", "StaticTrustCache")
COMPONENTS = {
    "KernelCache": "kernelcache",
    "RestoreKernelCache": "restore-kernelcache",
    "DeviceTree": "devicetree",
    "RestoreDeviceTree": "restore-devicetree",
    "RestoreRamDisk": "restore-ramdisk",
    "iBoot": "iboot",
    "SEP": "sep-firmware",
    "RestoreSEP": "restore-sep-firmware",
    "StaticTrustCache": "static-trustcache",
    "RestoreTrustCache": "restore-trustcache",
    "Cryptex1,AppTrustCache": "cryptex-app-trustcache",
    "Cryptex1,SystemTrustCache": "cryptex-system-trustcache",
}

OUTPUT_SUFFIXES = {
    "restore-ramdisk": ".dmg",
    "static-trustcache": ".trustcache",
    "restore-trustcache": ".trustcache",
    "cryptex-app-trustcache": ".trustcache",
    "cryptex-system-trustcache": ".trustcache",
}


def output_filename(label: str) -> str:
    return f"{label}{OUTPUT_SUFFIXES.get(label, '.im4p')}"


def safe_member_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"Unsafe path in BuildManifest: {value!r}")
    return str(path)


def restore_identity(manifest: dict, product: str) -> dict:
    """Select a single complete restore identity for this instance, regardless of ZIP order."""
    if manifest.get("ProductBuildVersion") != "20F66" or product not in manifest["SupportedProductTypes"]:
        raise ValueError(f"Expected the iOS 16.5 20F66 IPSW for {product}")
    board = PRODUCT_BOARDS[product]
    matches = []
    for identity in manifest.get("BuildIdentities", []):
        info = identity.get("Info", {})
        if (info.get("DeviceClass", "").lower() == board and
                info.get("Variant") == "Customer Erase Install (IPSW)"):
            matches.append(identity)
    if len(matches) != 1:
        raise ValueError(f"Expected one {board} customer erase identity for {product}, found {len(matches)}")
    components = matches[0].get("Manifest", {})
    for role in RESTORE_ROLES:
        component = components.get(role, {})
        digest = component.get("Digest")
        if not component.get("Info", {}).get("Path") or not isinstance(digest, bytes) or len(digest) != 48:
            raise ValueError(f"Missing {board} restore component or SHA-384 digest for {role}")
    return matches[0]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipsw", type=Path)
    parser.add_argument("-o", "--output", type=Path, default=Path("d22-firmware"))
    parser.add_argument("--list", action="store_true", help="list selected assets without extracting")
    parser.add_argument("--restore-product", choices=sorted(TARGET_PRODUCTS),
                        help="extract only the five verified 20F66 restore inputs for this iPhone X product")
    args = parser.parse_args()

    if not args.ipsw.is_file():
        parser.error(f"IPSW not found: {args.ipsw}")

    try:
        with zipfile.ZipFile(args.ipsw) as archive:
            try:
                manifest = plistlib.loads(archive.read("BuildManifest.plist"))
            except KeyError:
                raise ValueError("IPSW has no BuildManifest.plist") from None

            build = manifest.get("ProductBuildVersion", "unknown")
            identities = manifest.get("BuildIdentities", [])
            supported_products = set(manifest.get("SupportedProductTypes", []))
            if not (supported_products & TARGET_PRODUCTS):
                raise ValueError(
                    f"IPSW does not support an iPhone X product "
                    f"({', '.join(sorted(TARGET_PRODUCTS))}); found "
                    f"{', '.join(sorted(supported_products)) or 'no product types'}."
                )

            if args.restore_product:
                identity = restore_identity(manifest, args.restore_product)
            else:
                # Preserve archive order for the general inventory tool.
                matches = [item for item in identities if
                           str(item.get("Info", {}).get("DeviceClass", "")).lower() in PRODUCT_BOARDS.values()]
                if not matches:
                    raise ValueError("No D22 board identity found")
                identity = max(matches, key=lambda item: sum(
                    key in item.get("Manifest", {}) for key in ("KernelCache", "DeviceTree", "RestoreRamDisk")))
            info = identity.get("Info", {})
            print(f"Build: {build}")
            print(f"Supported products: {', '.join(sorted(supported_products & TARGET_PRODUCTS))}")
            print(f"Board: {info.get('DeviceClass')}")
            print(f"Identity: {info.get('Variant', 'unspecified')}")

            selected = {}
            component_manifest = identity.get("Manifest", {})
            metadata = {
                "product_build_version": build,
                "supported_product_types": sorted(supported_products),
                "device_class": info.get("DeviceClass"),
                "variant": info.get("Variant"),
                "components": {},
                "note": (
                    "BuildManifest metadata only; this does not decrypt payloads, "
                    "verify signatures, or provide device-specific personalization."
                ),
            }
            for key, label in COMPONENTS.items():
                if args.restore_product and key not in RESTORE_ROLES:
                    continue
                entry = component_manifest.get(key)
                if not isinstance(entry, dict):
                    continue
                entry_info = entry.get("Info", {})
                path = entry_info.get("Path")
                if path:
                    member = safe_member_path(path)
                    selected.setdefault(label, member)
                    digest = entry.get("Digest")
                    metadata["components"][label] = {
                        "manifest_key": key,
                        "path": member,
                        "digest": digest.hex() if isinstance(digest, bytes) else digest,
                        "digest_type": entry.get("DigestType"),
                        "hash_method": entry_info.get("HashMethod"),
                        "trusted": entry.get("Trusted", entry_info.get("Trusted")),
                        "is_loaded_by_iboot": entry.get(
                            "IsLoadedByiBoot", entry_info.get("IsLoadedByiBoot")
                        ),
                        "personalized": entry.get("Personalized"),
                        "personalize_required": entry_info.get("Personalize"),
                        "info": {
                            name: value for name, value in entry_info.items()
                            if isinstance(value, (str, int, float, bool, type(None)))
                        },
                    }

            if not selected:
                raise ValueError("Selected D22AP identity contains no recognised boot assets")

            # A BuildIdentity can reference one archive member under both its
            # normal and restore roles. The role-specific manifest digest may
            # describe a transformed/personalized restore representation, not
            # the raw ZIP member. Preserve the raw-byte comparison, but explain
            # this distinction instead of presenting it as evidence of damage.
            path_roles = {}
            for label, member in selected.items():
                path_roles.setdefault(member, []).append(label)
            for label, component in metadata["components"].items():
                roles = path_roles.get(component["path"], [])
                if len(roles) > 1:
                    component["archive_path_shared_by"] = roles
                    component["archive_digest_scope_note"] = (
                        "This archive member is shared by multiple BuildManifest "
                        "component roles. A role-specific restore digest may apply "
                        "to a transformed or personalized representation rather "
                        "than these raw archive bytes; a mismatch alone does not "
                        "establish archive corruption."
                    )

            missing = []
            for label, member in selected.items():
                if member not in archive.namelist():
                    missing.append(f"{label}: archive member missing ({member})")
                    continue
                entry = archive.getinfo(member)
                print(f"{label}: {member} ({entry.file_size:,} bytes)")
                manifest_component = metadata["components"].get(label, {})
                expected_hex = manifest_component.get("digest")
                expected = bytes.fromhex(expected_hex) if expected_hex else None
                algorithms = {20: "sha1", 32: "sha256", 48: "sha384"}
                algorithm = algorithms.get(len(expected)) if expected else None
                if expected and not algorithm:
                    raise ValueError(
                        f"{label}: unsupported BuildManifest digest length "
                        f"({len(expected)} bytes); refusing to claim validation"
                    )
                digest = hashlib.new(algorithm or "sha256")
                destination = None
                target_context = None
                if not args.list:
                    args.output.mkdir(parents=True, exist_ok=True)
                    destination = args.output / output_filename(label)
                    target_context = destination.open("wb")
                try:
                    with archive.open(member) as source:
                        while chunk := source.read(1024 * 1024):
                            digest.update(chunk)
                            if target_context:
                                target_context.write(chunk)
                finally:
                    if target_context:
                        target_context.close()
                actual_hex = digest.hexdigest()
                matches_manifest = expected is not None and digest.digest() == expected
                manifest_component["archive_digest_algorithm"] = algorithm or "sha256"
                manifest_component["archive_digest"] = actual_hex
                manifest_component["archive_digest_matches"] = (
                    matches_manifest if expected else None
                )
                if expected and matches_manifest:
                    print(f"  BuildManifest {algorithm.upper()} digest: verified")
                elif args.restore_product:
                    raise ValueError(f"{label}: archive bytes differ from the selected restore identity")
                elif expected:
                    shared_roles = manifest_component.get("archive_path_shared_by")
                    if shared_roles and manifest_component.get("personalize_required"):
                        print(
                            f"  NOTE: raw archive SHA digest differs from the "
                            f"role-specific BuildManifest digest. This path is shared "
                            f"by {', '.join(shared_roles)} and personalization is "
                            "required; the mismatch does not establish corruption."
                        )
                    else:
                        print(
                            f"  WARNING: BuildManifest {algorithm.upper()} digest mismatch; "
                            f"expected {expected.hex()}, archive contains {actual_hex}. "
                            "Retaining the extracted IPSW file; verification is inconclusive."
                        )
                else:
                    print(f"  Archive SHA256: {actual_hex} (no manifest digest to verify)")
                if destination:
                    print(f"  -> {destination}")

            for label in ("kernelcache", "devicetree", "restore-ramdisk"):
                if label not in selected:
                    missing.append(f"{label}: not present in selected BuildIdentity")
            if missing:
                print("\nMissing components:")
                for item in missing:
                    print(f"  - {item}")
            if not args.list:
                metadata_path = args.output / "buildmanifest-metadata.json"
                metadata_path.write_text(
                    json.dumps(metadata, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                print(f"BuildManifest metadata: {metadata_path}")

            print("\nExtraction is not decryption. IMG4/IM4P assets may still require "
                  "legitimate decryption keys before QEMU can load them.")
            print("The IPSW does not provide a ready-to-use device NVRAM proxy.")
            return 0 if not missing else 2
    except (OSError, zipfile.BadZipFile, plistlib.InvalidFileException, ValueError) as exc:
        print(f"IPSW extraction failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
