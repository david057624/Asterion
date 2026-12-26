#!/usr/bin/env python3
"""Metadata-only inventory of selected 20F66 installed-OS and named IOP restore components.

A stock IPSW is neither an installed disk nor signed boot authorization.
Stream the complete ZIP only for its pinned archive SHA256; open only bounded
BuildManifest/Restore metadata members and directory entries. Never extract,
modify, decrypt, mount or attach a referenced image payload.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import stat
import sys
import tempfile
import zipfile
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "d22_ipsw_extract", Path(__file__).with_name("d22-ipsw-extract.py")
)
_EXTRACT = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_EXTRACT)

IPSW_SIZE = 6165698198
IPSW_SHA256 = "c1091c401f67e3aa7cdfeb2cc19e6c79be3c957aae4e097a019e9ccea07d52f2"
MAX_METADATA = 8 * 1024 * 1024
MAX_REPORT = 256 * 1024
INVENTORY_REFERENCE_ROLES = ("OS", "Cryptex1,AppTrustCache", "Cryptex1,SystemTrustCache")


def zip_member(archive, name, *, optional=False):
    if not isinstance(name, str) or not name or name in (".", "..") or "\\" in name or ":" in name or any(ord(c) < 32 for c in name):
        raise ValueError("unsafe manifest member path")
    if _EXTRACT.safe_member_path(name) != name or name.endswith("/"):
        raise ValueError("noncanonical manifest member path")
    matches = [i for i in archive.infolist() if i.filename == name]
    if not matches and optional:
        return None
    if len(matches) != 1:
        raise ValueError(f"missing or duplicate archive member: {name}")
    info = matches[0]
    mode = stat.S_IFMT(info.external_attr >> 16)
    if info.is_dir() or mode not in (0, stat.S_IFREG):
        raise ValueError(f"not a regular archive member: {name}")
    return info


def read_metadata(archive, name, *, optional=False):
    info = zip_member(archive, name, optional=optional)
    if info is None:
        return None, None
    if not 0 < info.file_size <= MAX_METADATA:
        raise ValueError(f"metadata exceeds permitted size: {name}")
    with archive.open(info) as f:
        raw = f.read(MAX_METADATA + 1)
    if len(raw) != info.file_size:
        raise ValueError(f"metadata size mismatch: {name}")
    parsed = plistlib.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError(f"metadata root is not a dictionary: {name}")
    return parsed, hashlib.sha256(raw).hexdigest()


def manifest_role(role):
    # Include actual named entries, not inferred APFS volume mappings.
    return role == "OS" or role.startswith("Cryptex") or "SystemVolume" in role


# Deliberately narrow naming heuristics. A name is only a candidate, never
# proof of actual payload type, device compatibility, availability or boot.
# RestoreANS and ANS/RTKit/IOP forms are distinct from unrelated substrings
# such as "Transport" or "FirmwareUpdater". Search only the selected identity,
# including its own declared paths, never other boards or unreferenced ZIP
# members. Firmware may be packaged under a different role or nested image.
_IOP_ROLE = re.compile(
    r"(?:[A-Za-z][A-Za-z0-9]{0,23},)?(?:Restore)?(?:Apple)?"
    r"(?:(?P<ans>(?:IOP)?R?ANS[0-9]*)|(?P<rtkit>RTKit(?:OS)?)|(?P<iop>IOP))"
    r"(?:[-_,]?(?:Firmware|FW|Image))?(?:,[0-9]{1,3})?",
    re.IGNORECASE)
_IOP_PATH = re.compile(
    r"(?:^|[./_-])(?:(?P<ans>r?ans[0-9]*)|(?P<rtkit>rtkit(?:os)?)|(?P<iop>iop))"
    r"(?:[-_]?(?:firmware|fw|image))?(?=$|[./_-])", re.IGNORECASE)
_T8015_PATH = re.compile(r"(?:^|[./_-])t8015(?=$|[./_-])", re.IGNORECASE)


def iop_name_evidence(key, entry):
    evidence = set()
    if isinstance(key, str):
        match = _IOP_ROLE.fullmatch(key)
        if match:
            evidence.add("manifest_role:" + match.lastgroup)
    info = entry.get("Info") if isinstance(entry, dict) else None
    path = info.get("Path") if isinstance(info, dict) else None
    if isinstance(path, str):
        for match in _IOP_PATH.finditer(path):
            evidence.add("declared_path:" + match.lastgroup)
    return sorted(evidence)


def inventory_named_iop(archive, entries):
    candidates = {}
    for key, entry in sorted(entries.items()):
        evidence = iop_name_evidence(key, entry)
        if not evidence:
            continue
        item = describe_component(archive, key, entry)
        # Separate iBoot-stage declaration seen in the public restore client.
        # As with all flags, this is a manifest claim, not observed loading.
        for scope, declared in (("entry", entry), ("info", entry["Info"])):
            stage = declared.get("IsLoadedByiBootStage1")
            if isinstance(stage, bool):
                item["manifest_flags"][scope + ".IsLoadedByiBootStage1"] = stage
        item["name_match_evidence"] = evidence
        item["path_mentions_t8015"] = bool(
            item["path"] and _T8015_PATH.search(item["path"]))
        candidates[key] = item
    if not candidates:
        status = "no_explicit_named_candidates_in_selected_identity"
    elif any(not item["archive_member_present"] for item in candidates.values()):
        status = "named_candidates_with_missing_archive_members"
    else:
        status = "named_candidate_metadata_only"
    return {
        "selected_identity_named_ans_rtkit_iop_candidates": candidates,
        "named_candidate_status": status,
        "matching_t8015_ans_firmware_availability": "unknown",
        "matching_t8015_ans_firmware_verified": False,
        "ans_firmware_loading_context_verified": False,
        "ans_rtkit_transport_verified": False,
        "scope": "Selected BuildIdentity role and declared path naming only; "
                 "directory entry sizes and manifest declarations, no payload "
                 "read or digest validation. Empty results do not prove absence: "
                 "firmware may use other names or be nested in other restore "
                 "components. No firmware compatibility, loading or authorization verified.",
    }


def describe_component(archive, key, entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("Info"), dict):
        raise ValueError(f"malformed selected manifest role: {key}")
    info = entry["Info"]
    path = info.get("Path")
    member = zip_member(archive, path, optional=True) if path is not None else None
    declared = entry.get("Digest")
    if declared is not None and not isinstance(declared, bytes):
        raise ValueError(f"invalid manifest digest representation for {key}")
    algo = {20: "sha1", 32: "sha256", 48: "sha384"}.get(len(declared or b""))
    flags = {}
    for name in ("Trusted", "Personalized", "IsLoadedByiBoot", "Personalize", "IsFirmwarePayload"):
        for scope, source in (("entry", entry), ("info", info)):
            value = source.get(name)
            if isinstance(value, bool):
                flags[f"{scope}.{name}"] = value
    def scalar(value):
        return value if isinstance(value,(str,int,bool)) else None
    return {
        "manifest_key": key,
        "path": path,
        "archive_member_present": member is not None,
        "archive_member_uncompressed_bytes": member.file_size if member else None,
        "archive_member_compressed_bytes": member.compress_size if member else None,
        "manifest_digest_hex": declared.hex() if declared is not None else None,
        "manifest_digest_algorithm_by_length": algo,
        "manifest_declared_digest_type": scalar(entry.get("DigestType")),
        "manifest_declared_hash_method": scalar(info.get("HashMethod")),
        "manifest_digest_verified_against_member": None,
        "manifest_flags": flags,
        "member_payload_read": False,
    }


def inventory(archive, product):
    manifest, manifest_sha = read_metadata(archive, "BuildManifest.plist")
    identity = _EXTRACT.restore_identity(manifest, product)
    entries = identity["Manifest"]
    components = {key: describe_component(archive, key, entries[key])
                  for key in sorted(entries) if manifest_role(key)}
    restore, restore_sha = read_metadata(archive, "Restore.plist", optional=True)
    restore_images = {}
    if restore is not None:
        images = restore.get("SystemRestoreImages", {})
        if not isinstance(images, dict):
            raise ValueError("invalid Restore.plist SystemRestoreImages")
        for name, path in sorted(images.items()):
            if not isinstance(name, str) or not isinstance(path, str):
                raise ValueError("invalid Restore.plist SystemRestoreImages entry")
            member = zip_member(archive, path, optional=True)
            restore_images[name] = {"path": path, "archive_member_present": member is not None,
                                    "archive_member_uncompressed_bytes": member.file_size if member else None}
    missing = [role for role in INVENTORY_REFERENCE_ROLES if role not in components]
    unavailable = [key for key, info in components.items() if not info["archive_member_present"]]
    return {
        "build": "20F66",
        "product": product,
        "device_class": identity["Info"]["DeviceClass"],
        "variant": identity["Info"]["Variant"],
        "build_manifest_sha256": manifest_sha,
        "restore_plist_sha256": restore_sha,
        "selected_declared_installed_os_components": components,
        "restore_plist_declared_system_images": restore_images,
        "ans_rtkit_iop_firmware_metadata": inventory_named_iop(archive, entries),
        "missing_inventory_reference_roles": missing,
        "roles_without_archive_member": unavailable,
        "inventory_status": "incomplete_manifest_inventory" if missing or unavailable else "metadata_inventory_only",
        "installed_system_disk_verified": False,
        "data_volume_verified": False,
        "preboot_volume_verified": False,
        "cryptex_installation_verified": False,
        "signed_system_seal_verified": False,
        "authorized_boot_verified": False,
        "normal_ios_boot_verified": False,
        "scope": "Only selected archive metadata and declared member sizes; no installed APFS roles, component digests, personalization, seal, signatures, permissions or normal boot verified.",
    }


def inspect_verified_ipsw(path, product):
    with path.open("rb") as file:
        before = os.fstat(file.fileno())
        if before.st_size != IPSW_SIZE:
            raise ValueError("expected exact official iPhone X 20F66 IPSW size")
        digest = hashlib.sha256()
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
        if digest.hexdigest() != IPSW_SHA256:
            raise ValueError("expected exact official iPhone X 20F66 IPSW SHA256")
        file.seek(0)
        with zipfile.ZipFile(file) as archive:
            result = inventory(archive, product)
        after = os.fstat(file.fileno())
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError("IPSW changed during inventory")
    result.update(ipsw_size=IPSW_SIZE, ipsw_sha256=IPSW_SHA256,
                  whole_ipsw_sha256_verified=True)
    return result


def write_report(path, result):
    # Link a fully written bounded metadata file to a fresh final name, so
    # parser/write failures cannot leave a partial publishable JSON report.
    data = (json.dumps(result, sort_keys=True, indent=2) + "\n").encode("utf-8")
    if len(data) > MAX_REPORT:
        raise ValueError("metadata report exceeds permitted size")
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".asterion-inventory-", delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipsw", type=Path)
    parser.add_argument("--product", required=True, choices=sorted(_EXTRACT.TARGET_PRODUCTS))
    parser.add_argument("--output", type=Path, required=True, help="fresh metadata JSON outside IPSW")
    args = parser.parse_args()
    try:
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("output already exists; choose a fresh metadata path")
        result = inspect_verified_ipsw(args.ipsw, args.product)
        write_report(args.output, result)
        print(result["inventory_status"])
        return 0
    except (OSError, ValueError, TypeError, KeyError, zipfile.BadZipFile, plistlib.InvalidFileException) as exc:
        print(f"D22 installed-media inventory: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
