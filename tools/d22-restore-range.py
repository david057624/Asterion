#!/usr/bin/env python3
"""Retrieve only 20F66 D22 restore inputs, via validated HTTPS ZIP ranges.

The trusted metadata argument comes from Asterion's full-IPSW SHA256-checked
firmware job. Re-read the official archive's BuildManifest and require the
same identity, member paths, and archive digests before streaming the three
selected assets. There is no full-download fallback, no personalization,
no extraction of unrelated members, and no claim of Apple signature validity.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import io
import json
import plistlib
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile

URL = (
    "https://updates.cdn-apple.com/2023SpringFCS/fullrestores/032-85130/"
    "6AB0D10A-8AF9-4F6C-8CF5-A1B315CABE88/"
    "iPhone10,3,iPhone10,6_16.5_20F66_Restore.ipsw"
)
IPSW_SIZE = 6165698198
BUILD = "20F66"
PRODUCTS = {"iPhone10,3", "iPhone10,6"}
BOARDS = {"d22ap", "d221ap"}
MIB = 1024 * 1024
MAX_TRANSFER = 192 * MIB
MAX_REQUEST = 16 * MIB
CHUNK = 8 * MIB
COMPONENTS = {
    "restore-ramdisk": ("RestoreRamDisk", "restore-ramdisk.dmg", 128 * MIB),
    "restore-trustcache": ("RestoreTrustCache", "restore-trustcache.trustcache", MIB),
    # Existing preparation helper validates both caches. The static cache
    # is only validated here; the restore guest is passed the restore cache.
    "static-trustcache": ("StaticTrustCache", "static-trustcache.trustcache", MIB),
}
REFERENCE_ROLES = {
    "kernelcache": "KernelCache",
    "devicetree": "DeviceTree",
    **{label: fields[0] for label, fields in COMPONENTS.items()},
}
ALGORITHMS = {20: "sha1", 32: "sha256", 48: "sha384"}


class RangeValidationError(ValueError):
    """A response does not match the exact authorized byte range."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """The pinned Apple CDN URL is used directly; no other host is authorized."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RangeValidationError(f"unexpected redirect from pinned IPSW: HTTP {code}")


class RangeIPSW(io.RawIOBase):
    """Seekable, bounded range reader for Python zipfile.

    ZIP end structures, central directory, BuildManifest and selected members
    are fetched on demand. Every response must be exact HTTP 206; if a CDN or
    proxy ignores Range, abort rather than consume a full 6.16 GB IPSW.
    """

    def __init__(self, *, opener=None, size=IPSW_SIZE, max_transfer=MAX_TRANSFER,
                 max_request=MAX_REQUEST, timeout=60, retries=2):
        super().__init__()
        if size < 1 or max_transfer < 1 or max_request < 1:
            raise ValueError("invalid Range reader bounds")
        self.size = size
        self.pos = 0
        self.max_transfer = max_transfer
        self.max_request = max_request
        self.timeout = timeout
        self.retries = retries
        self.transferred = 0
        self.requests = 0
        self.opener = opener or urllib.request.build_opener(NoRedirect())

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        if self.closed:
            raise ValueError("I/O on closed IPSW")
        return self.pos

    def seek(self, offset, whence=io.SEEK_SET):
        if self.closed:
            raise ValueError("I/O on closed IPSW")
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self.pos + offset
        elif whence == io.SEEK_END:
            pos = self.size + offset
        else:
            raise ValueError("invalid seek whence")
        if pos < 0:
            raise ValueError("negative IPSW seek")
        self.pos = pos
        return pos

    def _fetch(self, start, size):
        if size <= 0 or start < 0 or start + size > self.size:
            raise RangeValidationError("request outside pinned IPSW size")
        end = start + size - 1
        wanted = f"bytes {start}-{end}/{self.size}"
        for attempt in range(self.retries + 1):
            # Count requested bytes including retries, so a bad endpoint
            # cannot evade the budget through repeated transient failures.
            if size > self.max_transfer - self.transferred:
                raise RangeValidationError("IPSW Range transfer budget exceeded")
            self.transferred += size
            self.requests += 1
            request = urllib.request.Request(
                URL,
                headers={
                    "Range": f"bytes={start}-{end}",
                    "Accept-Encoding": "identity",
                    "User-Agent": "Asterion-D22-restore/1",
                },
            )
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    if response.geturl() != URL:
                        raise RangeValidationError("response URL differs from pinned Apple CDN")
                    if response.status != 206:
                        raise RangeValidationError(f"expected HTTP 206, got {response.status}")
                    if response.headers.get("Content-Range") != wanted:
                        raise RangeValidationError("unexpected Content-Range")
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise RangeValidationError("encoded Range response refused")
                    length = response.headers.get("Content-Length")
                    if length is not None and length != str(size):
                        raise RangeValidationError("unexpected Content-Length")
                    data = response.read(size + 1)
                    if len(data) != size:
                        raise RangeValidationError("short or oversized Range response")
                    return data
            except urllib.error.HTTPError as exc:
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == self.retries:
                    raise
            except RangeValidationError:
                raise
            except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
                if attempt == self.retries:
                    raise
            time.sleep(min(2 ** attempt, 4))
        raise AssertionError("unreachable retry loop")

    def read(self, size=-1):
        if self.closed:
            raise ValueError("I/O on closed IPSW")
        available = max(0, self.size - self.pos)
        size = available if size < 0 else min(size, available)
        if not size:
            return b""
        # Reject a broad read before allocating; ZIP central-directory
        # reads and our streaming member extraction are much smaller.
        if size > self.max_transfer - self.transferred:
            raise RangeValidationError("IPSW Range read budget exceeded")
        chunks = []
        start = self.pos
        remaining = size
        while remaining:
            count = min(remaining, self.max_request)
            chunks.append(self._fetch(start, count))
            start += count
            remaining -= count
        self.pos = start
        return b"".join(chunks)

    def readinto(self, buffer):
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


def safe_member_path(path):
    if not isinstance(path, str) or not path or "\\" in path:
        raise ValueError("invalid BuildManifest member path")
    parsed = PurePosixPath(path)
    if parsed.is_absolute() or ".." in parsed.parts or str(parsed) != path:
        raise ValueError("unsafe BuildManifest member path")
    return path


def unique_member(archive, path, max_size):
    matches = [m for m in archive.infolist() if m.filename == path]
    if len(matches) != 1:
        raise ValueError(f"missing or duplicate ZIP member: {path}")
    info = matches[0]
    if info.is_dir() or info.flag_bits & 1:
        raise ValueError(f"directory or encrypted ZIP member: {path}")
    if not 0 < info.file_size <= max_size:
        raise ValueError(f"unreasonable ZIP member size for {path}")
    return info


def expected_digest(component):
    if component.get("archive_digest_matches") is not True:
        raise ValueError("full-IPSW metadata did not verify archive member")
    try:
        digest = bytes.fromhex(component["digest"])
        archive_digest = bytes.fromhex(component["archive_digest"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid expected archive digest") from exc
    algorithm = ALGORITHMS.get(len(digest))
    if (not algorithm or component.get("archive_digest_algorithm") != algorithm or
            archive_digest != digest):
        raise ValueError("full-IPSW metadata digest mismatch")
    return algorithm, digest


def selected_components(archive, trusted):
    if trusted.get("product_build_version") != BUILD:
        raise ValueError("unexpected build in verified metadata")
    board = trusted.get("device_class")
    if board not in BOARDS or set(trusted.get("supported_product_types", [])) != PRODUCTS:
        raise ValueError("metadata is not the pinned D22 IPSW identity")
    live = plistlib.loads(archive.read(unique_member(archive, "BuildManifest.plist", 8 * MIB)))
    if (live.get("ProductBuildVersion") != BUILD or
            set(live.get("SupportedProductTypes", [])) != PRODUCTS):
        raise ValueError("live BuildManifest differs from pinned build/products")
    roles = trusted["components"]
    # Validate kernelcache and DT references too; this ties the selected
    # restore inputs to the exact previously decoded kernel/DT identity.
    candidates = []
    for identity in live.get("BuildIdentities", []):
        info = identity.get("Info", {})
        if info.get("DeviceClass") != board or info.get("Variant") != trusted.get("variant"):
            continue
        manifest = identity.get("Manifest", {})
        matches = True
        for label, role in REFERENCE_ROLES.items():
            known = roles[label]
            _, digest = expected_digest(known)
            path = safe_member_path(known["path"])
            component = manifest.get(role, {})
            if (known.get("manifest_key") != role or
                    component.get("Info", {}).get("Path") != path or
                    component.get("Digest") != digest):
                matches = False
                break
        if matches:
            candidates.append(manifest)
    if len(candidates) != 1:
        raise ValueError("no unique live BuildIdentity matching fully verified metadata")
    selected = []
    for label, (role, filename, max_size) in COMPONENTS.items():
        known = roles[label]
        path = safe_member_path(known["path"])
        algorithm, digest = expected_digest(known)
        info = unique_member(archive, path, max_size)
        selected.append((label, filename, info, algorithm, digest))
    return selected


def extract_selected(archive, trusted, destination):
    """All-or-nothing extraction; destination must be new."""
    destination = Path(destination)
    if destination.exists():
        raise ValueError("output already exists; choose a fresh directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    selected = selected_components(archive, trusted)
    staging = Path(tempfile.mkdtemp(prefix=".d22-restore-", dir=destination.parent))
    results = {}
    try:
        for label, filename, info, algorithm, expected in selected:
            digest = hashlib.new(algorithm)
            size = 0
            with archive.open(info) as source, (staging / filename).open("xb") as target:
                while chunk := source.read(CHUNK):
                    size += len(chunk)
                    if size > info.file_size:
                        raise ValueError(f"ZIP expanded beyond expected size: {label}")
                    digest.update(chunk)
                    target.write(chunk)
            if size != info.file_size or digest.digest() != expected:
                raise ValueError(f"official archive member size/digest mismatch: {label}")
            results[label] = {
                "archive_member": info.filename,
                "archive_bytes": size,
                "archive_digest_algorithm": algorithm,
                "archive_digest": digest.hexdigest(),
                "digest_verified": True,
            }
        (staging / "buildmanifest-metadata.json").write_text(json.dumps(trusted, indent=2) + "\n")
        staging.rename(destination)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--metadata", type=Path, required=True,
                        help="metadata from full-IPSW SHA256-verified extraction job")
    parser.add_argument("--output", type=Path, required=True,
                        help="new ephemeral directory for raw selected members")
    parser.add_argument("--report", type=Path, required=True,
                        help="metadata-only diagnostic report, no IPSW bytes")
    args = parser.parse_args()
    try:
        trusted = json.loads(args.metadata.read_text())
        if args.report.exists():
            raise ValueError("report already exists")
        with RangeIPSW() as reader, zipfile.ZipFile(reader) as archive:
            results = extract_selected(archive, trusted, args.output)
            report = {
                "build": BUILD,
                "device_class": trusted["device_class"],
                "archive_size": IPSW_SIZE,
                "range_requests": reader.requests,
                "requested_bytes_including_retries": reader.transferred,
                "components": results,
                "scope": "verified selected archive digests against full-IPSW verified metadata; not a signature or personalization check",
            }
        args.report.parent.mkdir(parents=True, exist_ok=True)
        with args.report.open("x") as f:
            json.dump(report, f, indent=2)
            f.write("\n")
        print(json.dumps(report, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, http.client.HTTPException) as exc:
        print(f"D22 restore Range retrieval: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
