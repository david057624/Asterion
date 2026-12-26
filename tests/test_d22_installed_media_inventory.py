import importlib.util
import io
import hashlib
import json
import stat
from pathlib import Path
import plistlib
import tempfile
import unittest
import warnings
from unittest import mock
import zipfile

PATH = Path(__file__).resolve().parents[1] / "tools/d22-installed-media-inventory.py"
SPEC = importlib.util.spec_from_file_location("inventory", PATH)
M = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(M)


def identity(board, os_path=None, *, missing=False):
    roles = {key: {"Info": {"Path": f"boot/{key}.im4p"}, "Digest": b"a"*48}
             for key in M._EXTRACT.RESTORE_ROLES}
    roles["Cryptex1,AppTrustCache"] = {"Info": {"Path": "app.tc"}, "Digest": b"b"*48}
    roles["Cryptex1,SystemTrustCache"] = {"Info": {"Path": "system.tc"}, "Digest": b"c"*48}
    roles["Cryptex1,SystemOS"] = {"Info": {"Path": f"{board}-cryptex.dmg", "Personalize": False}}
    if not missing:
        roles["OS"] = {"Info": {"Path": os_path or f"{board}-os.dmg", "Personalize": False, "HashMethod":"fixture-declared"}, "Digest": b"d"*48, "DigestType":"fixture-type"}
    return {"Info":{"DeviceClass":board,"Variant":"Customer Erase Install (IPSW)"}, "Manifest":roles}


def make_zip(identities=None, *, duplicates=(), omit=(), restore=True):
    identities = identities or [identity("d221ap"), identity("d22ap")]
    manifest = {"ProductBuildVersion":"20F66","SupportedProductTypes":["iPhone10,3","iPhone10,6"],
                "BuildIdentities":identities}
    f = io.BytesIO()
    with zipfile.ZipFile(f,"w") as z:
        z.writestr("BuildManifest.plist",plistlib.dumps(manifest))
        if restore:
            z.writestr("Restore.plist",plistlib.dumps({"SystemRestoreImages":{"User":"d22ap-os.dmg"}}))
        for p in ("app.tc","system.tc","d22ap-cryptex.dmg","d221ap-cryptex.dmg","d22ap-os.dmg","d221ap-os.dmg"):
            if p not in omit:z.writestr(p,b"dummy payload prohibited")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore",UserWarning)
            for p in duplicates:z.writestr(p,b"duplicate")
    f.seek(0)
    return f


class MetadataOnlyZip(zipfile.ZipFile):
    def open(self,name,*args,**kwargs):
        self.opened.append(name.filename if isinstance(name,zipfile.ZipInfo) else name)
        assert self.opened[-1] in ("BuildManifest.plist","Restore.plist"), "payload member read"
        return super().open(name,*args,**kwargs)
    def __init__(self,*args,**kwargs):
        self.opened=[]
        super().__init__(*args,**kwargs)


class Tests(unittest.TestCase):
    def test_exact_board_choice_and_no_payload_reads(self):
        for product,board in (("iPhone10,3","d22ap"),("iPhone10,6","d221ap")):
            with MetadataOnlyZip(make_zip()) as archive:
                r=M.inventory(archive,product)
                self.assertEqual(archive.opened,["BuildManifest.plist","Restore.plist"])
            self.assertEqual(r["device_class"],board)
            self.assertEqual(r["selected_declared_installed_os_components"]["OS"]["path"],f"{board}-os.dmg")
            self.assertEqual(r["selected_declared_installed_os_components"]["OS"]["archive_member_uncompressed_bytes"],len(b"dummy payload prohibited"))
            os_component=r["selected_declared_installed_os_components"]["OS"]
            self.assertIsNone(os_component["manifest_digest_verified_against_member"])
            self.assertEqual(os_component["manifest_key"],"OS")
            self.assertEqual(os_component["manifest_digest_hex"],(b"d"*48).hex())
            self.assertEqual(os_component["manifest_digest_algorithm_by_length"],"sha384")
            self.assertEqual(os_component["manifest_declared_digest_type"],"fixture-type")
            self.assertEqual(os_component["manifest_declared_hash_method"],"fixture-declared")
            self.assertFalse(os_component["member_payload_read"])
            self.assertEqual(r["inventory_status"],"metadata_inventory_only")
            self.assertTrue(all(not r[k] for k in r if k.endswith("_verified")))
            self.assertFalse(r["selected_declared_installed_os_components"]["Cryptex1,SystemOS"]["manifest_flags"]["info.Personalize"])

    def test_missing_roles_and_members(self):
        with MetadataOnlyZip(make_zip([identity("d22ap",missing=True)],omit=("system.tc",),restore=False)) as a:
            r=M.inventory(a,"iPhone10,3")
            self.assertEqual(a.opened,["BuildManifest.plist"])
        self.assertEqual(r["inventory_status"],"incomplete_manifest_inventory")
        self.assertIn("OS",r["missing_inventory_reference_roles"])
        self.assertIn("Cryptex1,SystemTrustCache",r["roles_without_archive_member"])
        self.assertIsNone(r["restore_plist_sha256"])

    def test_identity_and_path_rejection(self):
        for ids in ([identity("d221ap")],[identity("d22ap"),identity("d22ap")]):
            with MetadataOnlyZip(make_zip(ids)) as a,self.assertRaises(ValueError):
                M.inventory(a,"iPhone10,3")
        for p in ("../evil","/absolute","sub//file","foo\\bar","C:foo","./foo","."):
            with MetadataOnlyZip(make_zip([identity("d22ap",p)])) as a,self.assertRaises(ValueError,msg=p):
                M.inventory(a,"iPhone10,3")

    def test_duplicate_members_and_manifest_rejected(self):
        for member in ("d22ap-os.dmg","BuildManifest.plist","Restore.plist"):
            with MetadataOnlyZip(make_zip(duplicates=(member,))) as a,self.assertRaises(ValueError):
                M.inventory(a,"iPhone10,3")

    def test_nonregular_and_bounded_metadata(self):
        with MetadataOnlyZip(make_zip()) as a:
            a.getinfo("d22ap-os.dmg").external_attr=(stat.S_IFLNK|0o777)<<16
            with self.assertRaisesRegex(ValueError,"not a regular"):
                M.inventory(a,"iPhone10,3")
        with MetadataOnlyZip(make_zip()) as a,mock.patch.object(M,"MAX_METADATA",1):
            with self.assertRaisesRegex(ValueError,"exceeds permitted size"):
                M.inventory(a,"iPhone10,3")
            self.assertEqual(a.opened,[])

    def test_fresh_bounded_report(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"result.json"
            M.write_report(p,{"inventory_status":"metadata_inventory_only"})
            before=p.read_bytes()
            self.assertEqual(json.loads(before),{"inventory_status":"metadata_inventory_only"})
            with self.assertRaises(FileExistsError):M.write_report(p,{"different":True})
            self.assertEqual(p.read_bytes(),before)
            with mock.patch.object(M,"MAX_REPORT",1):
                with self.assertRaisesRegex(ValueError,"exceeds permitted size"):
                    M.write_report(Path(td)/"absent.json",{"large":True})
            self.assertFalse((Path(td)/"absent.json").exists())
            self.assertEqual(list(Path(td).iterdir()),[p])

    def test_full_archive_gate(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"fixture.ipsw";p.write_bytes(make_zip().getvalue())
            with self.assertRaisesRegex(ValueError,"size"):
                M.inspect_verified_ipsw(p,"iPhone10,3")
            with mock.patch.object(M,"IPSW_SIZE",p.stat().st_size):
                with self.assertRaisesRegex(ValueError,"SHA256"):
                    M.inspect_verified_ipsw(p,"iPhone10,3")
                with mock.patch.object(M,"IPSW_SHA256",hashlib.sha256(p.read_bytes()).hexdigest()):
                    r=M.inspect_verified_ipsw(p,"iPhone10,3")
                    self.assertTrue(r["whole_ipsw_sha256_verified"])
                    self.assertFalse(r["authorized_boot_verified"])
                    self.assertFalse(r["normal_ios_boot_verified"])


if __name__=="__main__":
    unittest.main()
