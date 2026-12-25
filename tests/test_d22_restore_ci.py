"""Offline regressions for the genuine restore observation utilities."""
from __future__ import annotations

import hashlib
import importlib.util
import io
from pathlib import Path
import plistlib
import tempfile
import unittest
import warnings
import zipfile


def load_tool(filename):
    here = Path(__file__).resolve().parent
    path = here / filename
    if not path.is_file():
        path = here.parent / "tools" / filename
    spec = importlib.util.spec_from_file_location(filename.replace("-", "_"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ranges = load_tool("d22-restore-range.py")
reports = load_tool("d22-restore-report.py")


class FakeResponse:
    def __init__(self, status, headers, body, final_url):
        self.status, self.headers, self.body, self.final_url = status, headers, body, final_url

    def geturl(self):
        return self.final_url

    def read(self, count=-1):
        return self.body if count < 0 else self.body[:count]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class FakeOpener:
    def __init__(self, source, *, corruption=None):
        self.source = source
        self.corruption = corruption
        self.calls = []

    def open(self, request, timeout):
        assert request.full_url == ranges.URL
        assert request.get_header("Accept-encoding") == "identity"
        start, end = map(int, request.get_header("Range")[6:].split("-"))
        self.calls.append((start, end))
        assert 0 <= start <= end < len(self.source)
        blob = self.source[start:end + 1]
        headers = {
            "Content-Range": f"bytes {start}-{end}/{len(self.source)}",
            "Content-Length": str(len(blob)),
        }
        status, url = 206, ranges.URL
        if self.corruption == "whole":
            status = 200
        if self.corruption == "range":
            headers["Content-Range"] = f"bytes {start}-{end}/{len(self.source) + 1}"
        if self.corruption == "length":
            headers["Content-Length"] = str(len(blob) + 1)
        if self.corruption == "encoding":
            headers["Content-Encoding"] = "gzip"
        if self.corruption == "short":
            blob = blob[:-1]
        if self.corruption == "oversized":
            blob += b"X"
        if self.corruption == "redirect":
            url = "https://example.invalid/not-the-IPSW"
        return FakeResponse(status, headers, blob, url)


class RangeReaderTests(unittest.TestCase):
    def test_exact_range_and_seek(self):
        opener = FakeOpener(b"abcdefghijklmnop")
        with ranges.RangeIPSW(opener=opener, size=16, max_transfer=64, max_request=3) as reader:
            self.assertEqual(reader.seek(-5, io.SEEK_END), 11)
            self.assertEqual(reader.read(20), b"lmnop")
            self.assertEqual(reader.tell(), 16)
            self.assertEqual(reader.read(), b"")
            self.assertEqual(reader.seek(2), 2)
            self.assertEqual(reader.read(4), b"cdef")
            self.assertEqual(opener.calls, [(11, 13), (14, 15), (2, 4), (5, 5)])
            self.assertEqual(reader.transferred, 9)
            with self.assertRaises(ValueError):
                reader.seek(-1)

    def test_unsafe_responses_are_rejected_without_fallback(self):
        for corruption in ("whole", "range", "length", "encoding", "short", "oversized", "redirect"):
            with self.subTest(corruption=corruption):
                opener = FakeOpener(b"abcde", corruption=corruption)
                with ranges.RangeIPSW(opener=opener, size=5, max_transfer=10) as reader:
                    with self.assertRaises(ranges.RangeValidationError):
                        reader.read(3)
                    self.assertEqual(reader.tell(), 0)
                    self.assertEqual(len(opener.calls), 1)

    def test_download_budget_refuses_broad_read(self):
        opener = FakeOpener(bytes(64))
        with ranges.RangeIPSW(opener=opener, size=64, max_transfer=8) as reader:
            with self.assertRaises(ranges.RangeValidationError):
                reader.read()
            self.assertFalse(opener.calls)


def fixture(*, changed_payload=False, duplicate=False, wrong_manifest=False):
    roles = ranges.REFERENCE_ROLES
    components, manifest, blobs = {}, {}, {}
    for label, role in roles.items():
        path = f"members/{label}.bin"
        data = ("verified asset " + label).encode()
        digest = hashlib.sha384(data).digest()
        manifest[role] = {"Digest": digest, "Info": {"Path": path}}
        components[label] = {
            "manifest_key": role,
            "path": path,
            "digest": digest.hex(),
            "archive_digest": digest.hex(),
            "archive_digest_algorithm": "sha384",
            "archive_digest_matches": True,
        }
        blobs[path] = data
    if changed_payload:
        blobs[components["restore-ramdisk"]["path"]] = b"tampered asset"
    if wrong_manifest:
        manifest["RestoreRamDisk"]["Digest"] = b"x" * 48
    identity = {
        "Info": {"DeviceClass": "d221ap", "Variant": "Customer Erase Install (IPSW)"},
        "Manifest": manifest,
    }
    metadata = {
        "product_build_version": "20F66",
        "device_class": "d221ap",
        "variant": "Customer Erase Install (IPSW)",
        "supported_product_types": sorted(ranges.PRODUCTS),
        "components": components,
    }
    live = {
        "ProductBuildVersion": "20F66",
        "SupportedProductTypes": sorted(ranges.PRODUCTS),
        "BuildIdentities": [identity],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("BuildManifest.plist", plistlib.dumps(live))
        for path, data in blobs.items():
            archive.writestr(path, data)
        archive.writestr("unrelated.bin", b"never extract this")
        if duplicate:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                path = components["restore-ramdisk"]["path"]
                archive.writestr(path, blobs[path])
    return buf.getvalue(), metadata


class ManifestTests(unittest.TestCase):
    def extract(self, data, metadata, destination):
        opener = FakeOpener(data)
        with ranges.RangeIPSW(opener=opener, size=len(data), max_transfer=100 * len(data)) as reader:
            with zipfile.ZipFile(reader) as archive:
                return ranges.extract_selected(archive, metadata, destination)

    def test_only_verified_selected_restore_members(self):
        data, meta = fixture()
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "out"
            report = self.extract(data, meta, dest)
            self.assertEqual(set(report), set(ranges.COMPONENTS))
            self.assertEqual(
                sorted(p.name for p in dest.iterdir()),
                sorted(["buildmanifest-metadata.json"] +
                       [v[1] for v in ranges.COMPONENTS.values()]),
            )
            self.assertTrue(all(r["digest_verified"] for r in report.values()))

    def test_mismatch_duplicate_and_untrusted_metadata_reject_atomically(self):
        for options in ({"changed_payload": True}, {"duplicate": True}, {"wrong_manifest": True}, {}):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as tmp:
                data, metadata = fixture(**options)
                if not options:
                    metadata["components"]["restore-trustcache"]["archive_digest_matches"] = False
                dest = Path(tmp) / "out"
                with self.assertRaises(ValueError):
                    self.extract(data, metadata, dest)
                self.assertFalse(dest.exists())
                self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_unsafe_paths(self):
        for value in ("/absolute/path", "../unsafe", "dir/../evil", "dir\\evil", "", "./file"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    ranges.safe_member_path(value)


class RestoreReportTests(unittest.TestCase):
    header = "Darwin Image4 Validator Version 5.0.0\nIOAccessoryTRM bootedFromRamDisk: YES\n"
    root = "BSD root: md0, major 3, minor 0\napfs_vfsop_mountroot:2188: apfs: mountroot called!\n"
    explicit = ("apfs_vfsop_mount:100: md0 ROSV: apfs mounted RO and is the "
                "system volume of a volume group and mounted as the root fs: creating the shadow fs_root\n")

    def report(self, text, status=124):
        return reports.classify(text, "", status)

    def test_driver_output_does_not_claim_restore_or_root(self):
        result = self.report(self.header + "ApplePMGR: Starting AppleT8015PMGR\nCannot find launchd\n")
        self.assertTrue(result["diagnostic_completed"])
        self.assertFalse(result["restore_userspace_observed"])
        self.assertEqual(result["highest_observed_milestone"], "ramdisk_seen_by_driver")
        self.assertEqual(result["root_mount_status"], "not_observed")

    def test_root_selection_and_mount_attempt_are_not_mount_completion(self):
        result = self.report(self.header + self.root)
        self.assertEqual(result["root_mount_status"], "attempt_only")
        self.assertEqual(result["highest_observed_milestone"], "apfs_mountroot_attempt")
        self.assertFalse(result["restore_userspace_observed"])

    def test_explicit_root_mount_without_pid1_is_not_userspace(self):
        result = self.report(self.header + self.root + self.explicit)
        self.assertEqual(result["root_mount_status"], "explicit_guest_root_mount_log")
        self.assertFalse(result["restore_userspace_observed"])

    def test_pid1_after_root_and_mount_attempt_is_inferred_mount(self):
        result = self.report(self.header + self.root + "launchd[1]: init reached main\nrestored_external[37]: ready\n")
        self.assertEqual(result["root_mount_status"], "inferred_from_pid1_after_md0_and_apfs_mount_attempt")
        self.assertTrue(result["restore_userspace_observed"])
        self.assertTrue(result["restore_userspace_without_observed_panic_or_root_failure"])
        self.assertEqual(result["highest_observed_milestone"], "restore_service_process")
        self.assertFalse(result["normal_ios_boot_verified"])
        self.assertFalse(result["springboard_verified"])
        self.assertFalse(result["signed_boot_verified"])

    restore_volume = ("apfs_log_mount_unmount:2039: md0s1 mounting volume SydneyF20F66.arm64CustomerRamDisk, "
                      "requested by: kernel_task (pid 0); parent: kernel_task (pid 0)\n")
    ignition = ("Darwin Ignition Sequence Version 1.0.0: Mon Apr 24 20:19:10 PDT 2023; "
                "root:libignition-51~1538/libignition_core/RELEASE_ARM64\n"
                "libignition: 1: arguments           :\n"
                "libignition: 1:   ignition level    : 0x5\n")
    def test_ignition_pid1_separate_early_restore_userspace(self):
        result = self.report(self.header + self.root + self.restore_volume + self.ignition)
        self.assertTrue(result["early_ignition_pid1_observed"])
        self.assertTrue(result["restore_userspace_observed"])
        self.assertTrue(result["restore_userspace_without_observed_panic_or_root_failure"])
        self.assertFalse(result["launchd_pid1_observed"])
        self.assertFalse(result["restore_service_process_observed"])
        self.assertEqual(result["highest_observed_milestone"], "ignition_pid1")
        self.assertEqual(result["root_mount_status"], "inferred_from_ignition_pid1_after_restore_volume_mount")
        self.assertFalse(result["normal_ios_boot_verified"])

    def test_ignition_requires_ordered_exact_restore_root_and_pid1(self):
        for text in (
            self.header + self.root + self.ignition,
            self.header + self.root + self.restore_volume + self.ignition.replace("libignition: 1:", "libignition: 2:"),
            self.header + self.root + self.restore_volume + self.ignition.replace("arguments", "unknown"),
            self.header + self.root + self.restore_volume + self.ignition.splitlines()[0],
            self.header + self.root + self.restore_volume + "BSD root: disk0s1\napfs: mountroot called!\n" + self.ignition,
            self.header + self.root + self.restore_volume + "panic(cpu 0 caller 0x1): failed\n" + self.ignition,
            self.header + self.root + self.ignition + self.restore_volume,
        ):
            with self.subTest(text=text):
                result = self.report(text)
                self.assertFalse(result["early_ignition_pid1_observed"])
                self.assertFalse(result["restore_userspace_observed"])

    def test_ignition_later_panic_not_stable(self):
        result = self.report(self.header + self.root + self.restore_volume + self.ignition +
                             "panic(cpu 0 caller 0x1): failed\n")
        self.assertTrue(result["early_ignition_pid1_observed"])
        self.assertTrue(result["restore_userspace_observed"])
        self.assertFalse(result["restore_userspace_without_observed_panic_or_root_failure"])

    def test_real_pid1_without_expected_root_is_retained_not_certified(self):
        result = self.report(self.header + "BSD root: disk0s1\n123.45 com.apple.xpc.launchd[1] <Notice> running\n")
        self.assertIn("launchd_pid1_observed", result["observations"])
        self.assertFalse(result["restore_userspace_observed"])

    def test_md0_attempt_then_fallback_disk_is_not_restore_userspace(self):
        result = self.report(self.header + self.root + "BSD root: disk0s1, major 6, minor 1\n"
                             "apfs: mountroot called!\nlaunchd[1]: main\n")
        self.assertIn("md0_root_selected", result["observations"])
        self.assertIn("other_root_selected", result["observations"])
        self.assertIn("launchd_pid1_observed", result["observations"])
        self.assertFalse(result["restore_userspace_observed"])
        self.assertEqual(result["root_mount_status"], "attempt_only")

    def test_exec_failure_not_process_start(self):
        result = self.report(self.header + self.root + "Process 1 exec of /sbin/launchd failed, errno 1\n")
        self.assertIn("initproc_failure", result["observations"])
        self.assertNotIn("launchd_pid1_observed", result["observations"])
        self.assertFalse(result["restore_userspace_observed"])

    def test_panic_after_userspace_keeps_milestone_but_not_stability(self):
        result = self.report(self.header + self.root + self.explicit +
                             "launchd[1]: main\npanic(cpu 0 caller 0x1): failed\n")
        self.assertTrue(result["restore_userspace_observed"])
        self.assertFalse(result["restore_userspace_without_observed_panic_or_root_failure"])

    def test_post_panic_text_cannot_create_positive_milestones(self):
        result = self.report(self.header + "panic(cpu 0 caller 0x1): failed\n" +
                             self.root + "launchd[1]: main\n")
        self.assertFalse(result["restore_userspace_observed"])
        self.assertIn("guest_panic", result["observations"])

    def test_unexpected_qemu_exit_not_completed_diagnostic(self):
        self.assertFalse(self.report(self.header, status=137)["diagnostic_completed"])
        self.assertFalse(self.report("iBoot version: D22-QEMU loader\n")["diagnostic_completed"])


if __name__ == "__main__":
    unittest.main()
