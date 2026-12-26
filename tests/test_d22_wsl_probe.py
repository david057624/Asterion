"""Host/runtime integrity tests: no Apple firmware or genuine guest execution."""
import contextlib
import importlib.util
import io
import hashlib
import tarfile
import json
import os
from pathlib import Path
import plistlib
import signal
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


probe = module("d22_probe", ROOT / "qemu/d22-wsl-probe.py")
packager = module("d22_pack", ROOT / "ci/package-d22-wsl.py")
extractor = module("d22_extract", ROOT / "tools/d22-ipsw-extract.py")


def write(path, data=b"placeholder\n"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def fixture_instance(root):
    instance = root / "User Name & quoted'" / "iPhone10-3-20F66-123"
    write(instance / "instance.json", json.dumps({
        "id": instance.name, "product_type": "iPhone10,3", "ios_version": "16.5", "build": "20F66"
    }).encode())
    write(instance / "Firmware/firmware.ipsw", b"fake-fixture-not-Apple")
    return instance


def fixture_package(root):
    source, artifact, wheels, dest = [root / name for name in ("source", "artifact", "wheels", "kit")]
    for name in packager.FILES:
        write(source / name)
    write(source / "ci/build-d22-qemu.sh")
    write(source / "LICENSE")
    write(source / "patches/d22-qemu/model.c")
    # Unrelated protected-looking source asset must NOT be copied.
    write(source / "firmware/kernelcache.arm64", b"synthetic fixture, not Apple")
    write(artifact / "bin/qemu-system-aarch64", b"\x7fELF\x02\x01" + bytes(12) + struct.pack("<H", 62))
    write(artifact / "bin/ldd.txt")
    write(artifact / "sources/COPYING")
    with tarfile.open(artifact / "sources/qemu-corresponding-source.tar.gz", "w:gz") as archive:
        for name in ("COPYING", "configure", "hw/arm/t8015-idevice.c", "hw/misc/apple-pmgr.c"):
            data = b"placeholder\n"
            info = tarfile.TarInfo("./" + name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    write(wheels / packager.LZFSE_WHEEL)
    packager.package(source, artifact, wheels, dest, "a" * 40)
    return dest


class RuntimeIntegrityTests(unittest.TestCase):
    def setUp(self):
        # The tiny test wheel is just a fixture, not the real package. Keep
        # production pins strict and substitute its hash only in this test.
        fixture_hash = hashlib.sha256(b"placeholder\n").hexdigest()
        for module in (packager, probe):
            patch = mock.patch.object(module, "LZFSE_SHA256", fixture_hash)
            patch.start(); self.addCleanup(patch.stop)

    def test_packaging_same_runtime_and_no_apple_firmware(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = fixture_package(Path(tmp))
            entries, wheel = probe.runtime_files(dest)
            self.assertTrue(probe.REQUIRED.issubset(entries))
            self.assertIn("tools/d22-installed-media-inventory.py", entries)
            self.assertIn("tools/d22-raw-media-validate.py", entries)
            self.assertTrue(wheel.is_file())
            self.assertIn("sources/rebuild/patches/d22-qemu/model.c", entries)
            self.assertNotIn("firmware/kernelcache.arm64", entries)
            self.assertIn("Asterion source revision: " + "a" * 40, (dest / "BUILD.txt").read_text())

    def test_tampered_file_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = fixture_package(Path(tmp))
            for name in ("d22-img4-extract.py", "d22-installed-media-inventory.py", "d22-raw-media-validate.py"):
                path = dest / "tools" / name
                original = path.read_bytes()
                path.write_text("modified")
                with self.assertRaisesRegex(probe.ProbeError, "checksum mismatch"):
                    probe.runtime_files(dest)
                path.write_bytes(original)

    def test_invalid_manifest_traversal_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = fixture_package(Path(tmp))
            (dest / "SHA256SUMS").write_text("a" * 64 + "  ../../escape\n")
            with self.assertRaisesRegex(probe.ProbeError, "Unsafe"):
                probe.runtime_files(dest)

    def test_source_archive_rejects_missing_patched_sources_and_firmware(self):
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp)
            write(artifact / "sources/COPYING")
            source = artifact / "sources/qemu-corresponding-source.tar.gz"
            with tarfile.open(source, "w:gz"):
                pass
            with self.assertRaisesRegex(ValueError, "missing required"):
                packager.verify_source_archive(artifact)
            with tarfile.open(source, "w:gz") as archive:
                info = tarfile.TarInfo("file.ipsw"); info.size = 1
                archive.addfile(info, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ValueError, "Firmware asset unexpectedly"):
                packager.verify_source_archive(artifact)

    def test_missing_runtime_package_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(probe.ProbeError, "runtime kit missing"):
                probe.runtime_files(Path(tmp))

    def test_pinned_wheel_rejected_even_with_matching_manifest_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = fixture_package(Path(tmp))
            wheel = dest / "wheels" / probe.LZFSE_WHEEL
            old = probe.sha256(wheel)
            wheel.write_bytes(b"modified")
            manifest = dest / "SHA256SUMS"
            manifest.write_text(manifest.read_text().replace(f"{old}  wheels/{probe.LZFSE_WHEEL}", f"{probe.sha256(wheel)}  wheels/{probe.LZFSE_WHEEL}"))
            with self.assertRaisesRegex(probe.ProbeError, "pinned official"):
                probe.runtime_files(dest)

    def test_wrong_architecture_rejected_even_with_matching_checksum(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = fixture_package(Path(tmp))
            binary = dest / "bin/qemu-system-aarch64"
            old = probe.sha256(binary)
            binary.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + struct.pack("<H", 183))
            manifest = dest / "SHA256SUMS"
            manifest.write_text(manifest.read_text().replace(old, probe.sha256(binary)))
            with self.assertRaisesRegex(probe.ProbeError, "not an x86_64"):
                probe.runtime_files(dest)


class InstalledMediaCommandTests(unittest.TestCase):
    @staticmethod
    def valid_report(product):
        return {
            "build": "20F66", "product": product,
            "device_class": {"iPhone10,3":"d22ap","iPhone10,6":"d221ap"}[product],
            "ipsw_size": probe.IPSW_SIZE, "ipsw_sha256": probe.IPSW_SHA256,
            "whole_ipsw_sha256_verified": True,
            "inventory_status": "metadata_inventory_only",
            **{key: False for key in ("installed_system_disk_verified", "data_volume_verified",
              "preboot_volume_verified", "cryptex_installation_verified", "signed_system_seal_verified",
              "authorized_boot_verified", "normal_ios_boot_verified")},
        }

    def test_selected_board_metadata_no_boot_and_preserves_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance = fixture_instance(Path(tmp))
            state = instance / "Logs/d22-status.json"
            write(state,b'{"stage":"restore-probe-running"}')
            for product in ("iPhone10,3", "iPhone10,6"):
                config = json.loads((instance / "instance.json").read_text())
                config["product_type"] = product
                write(instance / "instance.json",json.dumps(config).encode())
                def tool(args):
                    self.assertEqual(args[:4],[sys.executable,"-I","-B",str(probe.RUNTIME_ROOT / "tools/d22-installed-media-inventory.py")])
                    self.assertEqual(args[4:8],[str(instance / "Firmware/firmware.ipsw"),"--product",product,"--output"])
                    Path(args[-1]).write_text(json.dumps(self.valid_report(product)))
                    return subprocess.CompletedProcess(args,0)
                with mock.patch.object(probe,"check_host") as check, \
                     mock.patch.object(probe,"runtime_files") as kit, \
                     mock.patch.object(probe,"install_runtime", side_effect=AssertionError("runtime install forbidden")), \
                     mock.patch.object(probe,"run_process", side_effect=AssertionError("guest launch forbidden")), \
                     mock.patch.object(probe.subprocess,"run",side_effect=tool) as run:
                    report=probe.inspect_installed_media(instance)
                    check.assert_called_once();kit.assert_called_once();run.assert_called_once()
                self.assertEqual(json.loads(report.read_text()),self.valid_report(product))
                self.assertEqual(state.read_bytes(),b'{"stage":"restore-probe-running"}')
            self.assertEqual(len(list((instance/"Logs").glob("d22-installed-media-*.json"))),2)

    def test_wrong_board_invalid_capability_and_tool_failure_publish_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance=fixture_instance(Path(tmp))
            for data,status in ((self.valid_report("iPhone10,6"),0),
                                (dict(self.valid_report("iPhone10,3"),normal_ios_boot_verified=True),0),
                                (self.valid_report("iPhone10,3"),1),
                                (None,0)):
                def tool(args):
                    if data is not None: Path(args[-1]).write_text(json.dumps(data))
                    return subprocess.CompletedProcess(args,status)
                with mock.patch.object(probe,"check_host"),mock.patch.object(probe,"runtime_files"), \
                     mock.patch.object(probe.subprocess,"run",side_effect=tool),self.assertRaises(probe.ProbeError):
                    probe.inspect_installed_media(instance)
                self.assertEqual(list((instance/"Logs").iterdir()),[])

    def test_cli_inventory_only_and_run_flags_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance=fixture_instance(Path(tmp))
            with mock.patch.object(probe,"inspect_installed_media") as inspect, \
                 mock.patch.object(probe.sys,"argv",["probe","inventory",str(instance)]):
                self.assertEqual(probe.main(),0)
                inspect.assert_called_once_with(instance.resolve())
            with mock.patch.object(probe,"inspect_installed_media") as inspect, \
                 mock.patch.object(probe.sys,"argv",["probe","inventory",str(instance),"--virtual-driver-probe"]):
                self.assertEqual(probe.main(),2)
                inspect.assert_not_called()


class RestoreBoardTests(unittest.TestCase):
    def setUp(self):
        self.members = {}
        self.identities = []
        for board in ("d221ap", "d22ap"):
            roles = {}
            for role in (*extractor.RESTORE_ROLES, "SEP"):
                path = f"{board}/{role}"
                payload = path.encode()
                self.members[path] = payload
                roles[role] = {"Info": {"Path": path}, "Digest": hashlib.sha384(payload).digest()}
            self.identities.append({"Info": {"DeviceClass": board, "Variant": "Customer Erase Install (IPSW)"},
                                    "Manifest": roles})
        self.manifest = {"SupportedProductTypes": ["iPhone10,3", "iPhone10,6"],
                         "ProductBuildVersion": "20F66", "BuildIdentities": self.identities}

    def extract(self, product, output):
        path = output.with_suffix(".ipsw")
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("BuildManifest.plist", plistlib.dumps(self.manifest))
            for name, data in self.members.items():
                archive.writestr(name, data)
        return subprocess.run([sys.executable, str(ROOT / "tools/d22-ipsw-extract.py"), str(path),
                               "--restore-product", product, "--output", str(output)],
                              capture_output=True, text=True, timeout=10)

    def test_explicit_board_beats_archive_order_and_only_extracts_restore_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            for product, board in (("iPhone10,3", "d22ap"), ("iPhone10,6", "d221ap")):
                dest = Path(tmp) / board
                result = self.extract(product, dest)
                self.assertEqual(result.returncode, 0, result.stderr)
                metadata = json.loads((dest / "buildmanifest-metadata.json").read_text())
                self.assertEqual(metadata["device_class"], board)
                self.assertEqual(len(metadata["components"]), 5)
                self.assertFalse((dest / "sep-firmware.im4p").exists())
                for label, item in metadata["components"].items():
                    self.assertTrue(item["archive_digest_matches"])
                    self.assertEqual((dest / extractor.output_filename(label)).read_bytes(),
                                     f"{board}/{item['manifest_key']}".encode())
                self.identities.reverse()

    def test_wrong_variant_unknown_board_and_ambiguous_or_incomplete_identity_never_fall_back(self):
        def select():
            return extractor.restore_identity(self.manifest, "iPhone10,3")
        identity = self.identities[1]
        self.identities.append(identity)
        with self.assertRaisesRegex(ValueError, "found 2"):
            select()
        self.identities.pop()
        for key, value in (("DeviceClass", "d22ap-extra"), ("Variant", "Customer Upgrade Install (IPSW)")):
            with mock.patch.dict(identity["Info"], {key: value}), self.assertRaisesRegex(ValueError, "found 0"):
                select()
        with mock.patch.dict(self.manifest, {"SupportedProductTypes": ["iPhone10,6"]}), self.assertRaises(ValueError):
            select()
        del identity["Manifest"]["RestoreTrustCache"]
        with self.assertRaisesRegex(ValueError, "RestoreTrustCache"):
            select()

    def test_mismatched_device_tree_digest_stops_extraction(self):
        self.members["d22ap/DeviceTree"] = self.members["d221ap/DeviceTree"]
        with tempfile.TemporaryDirectory() as tmp:
            result = self.extract("iPhone10,3", Path(tmp) / "out")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("devicetree: archive bytes differ", result.stderr)


class HostAndFirmwareTests(unittest.TestCase):
    def test_non_wsl_and_wsl1_rejected(self):
        with mock.patch.object(probe.platform, "system", return_value="Linux"), \
             mock.patch.object(probe.platform, "machine", return_value="x86_64"):
            for release in ("6.1.0", "4.4.0-microsoft"):
                with mock.patch.object(probe.platform, "release", return_value=release), \
                     self.assertRaisesRegex(probe.ProbeError, "WSL2"):
                    probe.check_host()

    def test_wrong_distribution_rejected(self):
        with mock.patch.object(probe.platform, "system", return_value="Linux"), \
             mock.patch.object(probe.platform, "machine", return_value="x86_64"), \
             mock.patch.object(probe.platform, "release", return_value="5.15-microsoft-standard-WSL2"), \
             mock.patch.object(Path, "read_text", return_value='ID=ubuntu\nVERSION_ID="24.04"\n'):
            with self.assertRaisesRegex(probe.ProbeError, "Ubuntu 22.04"):
                probe.check_host()

    def test_valid_distribution_and_path_with_metacharacters(self):
        with mock.patch.object(probe.platform, "system", return_value="Linux"), \
             mock.patch.object(probe.platform, "machine", return_value="x86_64"), \
             mock.patch.object(probe.platform, "release", return_value="5.15-microsoft-standard-WSL2"), \
             mock.patch.object(Path, "read_text", return_value='ID=ubuntu\nVERSION_ID="22.04"\n'), \
             mock.patch.object(probe.sys, "version_info", (3, 10)), \
             mock.patch.object(probe.os, "getuid", return_value=1000):
            probe.check_host()
        with tempfile.TemporaryDirectory() as tmp:
            instance = fixture_instance(Path(tmp))
            self.assertEqual(probe.instance_config(instance)["id"], instance.name)

    def test_wrong_instance_or_ipsw_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            instance = fixture_instance(Path(tmp))
            ipsw = instance / "Firmware/firmware.ipsw"
            with self.assertRaisesRegex(probe.ProbeError, "size"):
                probe.verify_ipsw(ipsw)
            with mock.patch.object(probe, "IPSW_SIZE", ipsw.stat().st_size):
                with self.assertRaisesRegex(probe.ProbeError, "SHA-256"):
                    probe.verify_ipsw(ipsw)
                with mock.patch.object(probe, "IPSW_SHA256", probe.sha256(ipsw)):
                    probe.verify_ipsw(ipsw)
            config = json.loads((instance / "instance.json").read_text())
            config["build"] = "wrong"
            (instance / "instance.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(probe.ProbeError, "only supports"):
                probe.instance_config(instance)
            config["id"] = "../other"
            (instance / "instance.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(probe.ProbeError, "ID is unsafe"):
                probe.instance_config(instance)

    def test_prepare_keeps_host_path_single_argument_and_virtual_mode_explicit(self):
        for virtual in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                instance = fixture_instance(root)
                work = root / "native Linux work"
                work.mkdir()
                with mock.patch.object(probe, "verify_ipsw"), mock.patch.object(probe, "checked") as checked:
                    fields = probe.prepare(instance, work, root / "Program Files/Asterion", Path(sys.executable),
                                           virtual, product="iPhone10,3", log=None)
                calls = [call.args[0] for call in checked.call_args_list]
                self.assertEqual(calls[0][2], str(instance / "Firmware/firmware.ipsw"))
                self.assertEqual(calls[0][5:], ["--restore-product", "iPhone10,3"])
                self.assertEqual(any("--virtual-bridges" in args for args in calls), virtual)
                if virtual:
                    self.assertEqual(calls[-1][calls[-1].index("--expect-model") + 1], "iPhone10,3")
                self.assertEqual(fields["D22_BOOTARGS"], "serial=3 rd=md0 -v")
                self.assertEqual(fields["D22_TB_SIZE"], "256")
                self.assertEqual((work / "nvram-proxy").stat().st_size, 8192)


class RunnerMemoryTests(unittest.TestCase):
    """Exercise the Linux shell runner's exact QEMU argv, without guest files."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        qemu = root / "qemu-stub"
        qemu.write_text("#!/usr/bin/env python3\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n")
        qemu.chmod(0o755)
        # Tiny original ARM64 fixture exercises actual Mach-O preflight.
        fixture = module("runner_fixture", ROOT / "ci/d22-bootfb-smoke.py")
        write(root / "kernel", fixture.fixture()[0])
        write(root / "dt"); write(root / "ramdisk"); write(root / "trustcache")
        write(root / "nvram", bytes(8192))
        self.env = {key: val for key, val in os.environ.items() if not key.startswith("D22_")}
        self.env.update(D22_QEMU=str(qemu), D22_KERNELCACHE=str(root / "kernel"),
                        D22_DEVICETREE=str(root / "dt"), D22_RAMDISK=str(root / "ramdisk"),
                        D22_TRUSTCACHE=str(root / "trustcache"), D22_NVRAM=str(root / "nvram"))

    def run_helper(self, ram, preview_socket=None, preview_mode="1"):
        env = self.env.copy()
        if ram is not None:
            env["D22_RAM_SIZE"] = ram
        if preview_socket is not None:
            env.update(D22_BOOTFB_PREVIEW=preview_mode, D22_QMP_SOCKET=str(preview_socket))
        result = subprocess.run(["bash", str(ROOT / "qemu/run-d22.sh")], cwd=ROOT,
                                env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.splitlines()[-1])

    def test_exact_qemu_memory_units_for_default_and_supported_inputs(self):
        for ram, expected in ((None, 3 * 1024**3), ("1G", 1024**3),
                              ("1024M", 1024**3), ("1048576K", 1024**3),
                              ("1073741824", 1024**3), (" 3g ", 3 * 1024**3)):
            with self.subTest(ram=ram):
                args = self.run_helper(ram)
                self.assertEqual(args[args.index("-m") + 1], f"{expected}B")
                self.assertIn(f"ram-size={expected}", args[args.index("-M") + 1].split(","))
                self.assertNotIn("-qmp", args)

    def test_preview_uses_same_exact_memory_units_and_private_socket(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
            endpoint = Path(tmp) / "qmp.sock"
            args = self.run_helper("1G", endpoint)
            self.assertEqual(args[args.index("-m") + 1], "1073741824B")
            machine = args[args.index("-M") + 1].split(",")
            self.assertIn("ram-size=1073741824", machine)
            self.assertIn("ramfb=on", machine)
            self.assertEqual(args[args.index("-qmp") + 1], f"unix:{endpoint},server=on,wait=off")

    def test_text_console_uses_guest_video_and_rejects_serial_redirection(self):
        with tempfile.TemporaryDirectory(prefix="asterion-qmp-", dir="/tmp") as tmp:
            endpoint = Path(tmp) / "qmp.sock"
            self.env["D22_BOOTARGS"] = "rd=md0 -v"
            args = self.run_helper("3G", endpoint, "text")
            machine = args[args.index("-M") + 1].split(",")
            self.assertIn("ramfb=text", machine)
            self.assertIn("bootargs=rd=md0 -v", machine)
            self.assertEqual(args[args.index("-qmp") + 1], f"unix:{endpoint},server=on,wait=off")
            self.env.update(D22_BOOTARGS="rd=md0 serial=3 -v", D22_BOOTFB_PREVIEW="text",
                            D22_QMP_SOCKET=str(endpoint))
            result = subprocess.run(["bash", "qemu/run-d22.sh"], cwd=ROOT, env=self.env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 2)
            self.assertIn("Omit serial=", result.stderr)


class ProcessAndFailureTests(unittest.TestCase):
    def test_duplicate_instance_lock_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = Path(tmp) / "run.lock"
            with probe.held_lock(lock), self.assertRaisesRegex(probe.ProbeError, "existing D22 diagnostic"):
                with probe.held_lock(lock):
                    pass

    def test_host_failure_writes_log_and_truthful_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            instance = fixture_instance(root)
            with mock.patch.object(probe, "cache_base", return_value=root / "cache"), \
                 mock.patch.object(probe, "check_host", side_effect=probe.ProbeError("WSL2 required")):
                self.assertEqual(probe.run(instance, virtual=True), 2)
            state = json.loads((instance / "Logs/d22-status.json").read_text())
            self.assertEqual(state["stage"], "failed")
            self.assertFalse(state["verified_normal_ios"])
            self.assertIn("WSL2 required", state["detail"])
            self.assertTrue((instance / "Logs" / state["log"]).is_file())
            self.assertFalse((root / "cache/instances" / instance.name / "owner.json").exists())

    def test_missing_runtime_writes_diagnostic_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            instance = fixture_instance(root)
            with mock.patch.object(probe, "cache_base", return_value=root / "cache"), \
                 mock.patch.object(probe, "check_host"), mock.patch.object(probe, "RUNTIME_ROOT", root / "empty"):
                self.assertEqual(probe.run(instance, virtual=False), 2)
            status = json.loads((instance / "Logs/d22-status.json").read_text())
            self.assertEqual(status["stage"], "failed")
            self.assertIn("runtime kit missing", status["detail"])
            self.assertFalse(status["virtual_driver_probe"])

    def test_default_serial_probe_clears_inherited_preview_switches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); instance=fixture_instance(root)
            env={"D22_BOOTFB_PREVIEW":"1","D22_QMP_SOCKET":"/tmp/inherited.sock"}
            with mock.patch.object(probe, "cache_base", return_value=root/"cache"), \
                 mock.patch.object(probe, "check_host"), mock.patch.object(probe, "runtime_files", return_value=({}, root/"wheel")), \
                 mock.patch.object(probe, "install_runtime", return_value=(root/"qemu", root/"python")), \
                 mock.patch.object(probe, "prepare", return_value={}), mock.patch.dict(os.environ,env), \
                 mock.patch.object(probe, "run_process", return_value=0) as child:
                self.assertEqual(probe.run(instance,virtual=True),0)
            actual=child.call_args.kwargs["env"]
            self.assertEqual(actual["D22_BOOTFB_PREVIEW"],"0")
            self.assertEqual(actual["D22_QMP_SOCKET"],"")
            state=json.loads((instance/"Logs/d22-status.json").read_text())
            self.assertFalse(state["bootfb_preview"])
            self.assertNotIn("preview_metadata",state)

    def test_preview_not_available_outside_explicit_virtual_probe(self):
        with self.assertRaisesRegex(probe.ProbeError, "requires explicit virtual"):
            probe.run(Path("/not-a-real-instance"),virtual=False,bootfb_preview=True)
        with self.assertRaisesRegex(probe.ProbeError, "requires explicit virtual"):
            probe.run(Path("/not-a-real-instance"), virtual=False, boot_text_preview=True)
        with self.assertRaisesRegex(probe.ProbeError, "only one preview"):
            probe.run(Path("/not-a-real-instance"), virtual=True, bootfb_preview=True, boot_text_preview=True)

    def test_text_preview_selects_video_console_and_closes_private_endpoint(self):
        for text in (False, True):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                instance = fixture_instance(root)
                preview = mock.Mock()
                serial = "serial=3 rd=md0 -v"
                with mock.patch.object(probe, "cache_base", return_value=root / "cache"), \
                     mock.patch.object(probe, "check_host"), \
                     mock.patch.object(probe, "runtime_files", return_value=({}, root / "wheel")), \
                     mock.patch.object(probe, "install_runtime", return_value=(root / "qemu", root / "python")), \
                     mock.patch.object(probe, "prepare", return_value={"D22_BOOTARGS": serial}), \
                     mock.patch.dict(sys.modules, {"d22_bootfb_preview": preview}), \
                     mock.patch.object(probe, "run_process", return_value=0) as child:
                    self.assertEqual(probe.run(instance, virtual=True, bootfb_preview=not text,
                                               boot_text_preview=text), 0)
                env = child.call_args.kwargs["env"]
                self.assertEqual(env["D22_BOOTFB_PREVIEW"], "text" if text else "1")
                self.assertEqual(env["D22_BOOTARGS"], "rd=md0 -v" if text else serial)
                state = json.loads((instance / "Logs/d22-status.json").read_text())
                self.assertTrue(state["bootfb_preview"])
                self.assertEqual(state["boot_text_preview"], text)
                self.assertFalse(state["verified_normal_ios"])
                endpoint = Path(env["D22_QMP_SOCKET"])
                preview.FramePreview.assert_called_once_with(endpoint, instance / "Logs", state["session"])
                preview.FramePreview.return_value.close.assert_called_once()
                self.assertFalse(endpoint.parent.exists())

    def test_stale_pid_record_without_lock_never_signals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            instance = fixture_instance(root)
            slot = root / "cache/instances" / instance.name
            write(slot / "owner.json", json.dumps({"pid": os.getpid()}).encode())
            with mock.patch.object(probe, "cache_base", return_value=root / "cache"), mock.patch.object(signal, "pidfd_send_signal") as send:
                self.assertEqual(probe.stop(instance), 0)
                send.assert_not_called()

    @unittest.skipUnless(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "requires Linux pidfd")
    def test_owned_pidfd_target_only_and_wrong_start_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            instance = fixture_instance(root)
            slot = root / "cache/instances" / instance.name
            slot.mkdir(parents=True)
            script = root / "owner.py"
            script.write_text('''import fcntl, json, os, pathlib, signal, sys, time
slot=pathlib.Path(sys.argv[3]); instance=str(pathlib.Path(sys.argv[2]).resolve())
lock=(slot/'run.lock').open('a'); fcntl.flock(lock, fcntl.LOCK_EX)
start=pathlib.Path(f'/proc/{os.getpid()}/stat').read_text().rsplit(')',1)[1].split()[19]
signal.signal(signal.SIGTERM, lambda *args: sys.exit(7))
(slot/'owner.json').write_text(json.dumps(dict(pid=os.getpid(), instance=instance, launcher=str(pathlib.Path(__file__).resolve()), start=start)))
time.sleep(30)
''')
            child = subprocess.Popen([sys.executable, str(script), "run", str(instance), str(slot)])
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not (slot / "owner.json").is_file():
                    time.sleep(0.02)
                owner = json.loads((slot / "owner.json").read_text())
                wrong = dict(owner, start="".join(["not-", owner["start"]]))
                (slot / "owner.json").write_text(json.dumps(wrong))
                with mock.patch.object(probe, "cache_base", return_value=root / "cache"), mock.patch.object(probe, "__file__", str(script)):
                    with self.assertRaisesRegex(probe.ProbeError, "PID was reused"):
                        probe.stop(instance)
                    self.assertIsNone(child.poll())
                    (slot / "owner.json").write_text(json.dumps(owner))
                    self.assertEqual(probe.stop(instance), 0)
                self.assertEqual(child.wait(timeout=5), 7)
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
