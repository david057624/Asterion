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


def make_zip(identities=None, *, duplicates=(), omit=(), restore=True, extra_members=()):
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
        for p in extra_members:
            if p not in omit:z.writestr(p,b"dummy IOP payload prohibited")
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

    def test_named_iop_candidates_are_selected_board_and_metadata_only(self):
        d22=identity("d22ap");d221=identity("d221ap")
        a=d22["Manifest"];b=d221["Manifest"]
        a["RestoreANS"]={"Info":{"Path":"Firmware/rans.t8015.release.im4p",
                                 "IsLoadedByiBoot":True,"IsLoadedByiBootStage1":False,"Personalize":True},"Digest":b"a"*48}
        a["Ap,RTKitFirmware"]={"Info":{"Path":"Firmware/rtkit.release.im4p"}}
        a["Rap,RTKitOS"]={"Info":{"Path":"Firmware/rap-rtkitos.im4p"}}
        a["Timer,RestoreRTKitOS,1"]={"Info":{"Path":"Firmware/timer.im4p"}}
        a["OtherRole"]={"Info":{"Path":"Firmware/iop-ans2.t8015.release.im4p"}}
        a["Transport"]={"Info":{"Path":"Firmware/transport.im4p"}}
        a["Unrelated"]={"Info":{"Path":"Firmware/other/transcript.im4p"}}
        a["IOP"]={"Info":{"Path":"Firmware/iop.t8015.release.im4p"}}
        b["RestoreANS"]={"Info":{"Path":"Firmware/rans-d221.t8015.release.im4p"}}
        members=("Firmware/rans.t8015.release.im4p","Firmware/rtkit.release.im4p",
                 "Firmware/iop-ans2.t8015.release.im4p","Firmware/iop.t8015.release.im4p",
                 "Firmware/rans-d221.t8015.release.im4p","Firmware/ans-unreferenced.im4p",
                 "Firmware/rap-rtkitos.im4p","Firmware/timer.im4p")
        with MetadataOnlyZip(make_zip([d221,d22],extra_members=members)) as arc:
            r=M.inventory(arc,"iPhone10,3")
            self.assertEqual(arc.opened,["BuildManifest.plist","Restore.plist"])
        i=r["ans_rtkit_iop_firmware_metadata"]; c=i["selected_identity_named_ans_rtkit_iop_candidates"]
        self.assertEqual(set(c),{"RestoreANS","Ap,RTKitFirmware","Rap,RTKitOS","Timer,RestoreRTKitOS,1","OtherRole","IOP"})
        self.assertEqual(c["RestoreANS"]["name_match_evidence"],["declared_path:ans","manifest_role:ans"])
        self.assertEqual(c["OtherRole"]["name_match_evidence"],["declared_path:ans","declared_path:iop"])
        self.assertTrue(c["RestoreANS"]["path_mentions_t8015"])
        self.assertTrue(c["RestoreANS"]["manifest_flags"]["info.IsLoadedByiBoot"])
        self.assertTrue(c["RestoreANS"]["manifest_flags"]["info.Personalize"])
        self.assertFalse(c["RestoreANS"]["manifest_flags"]["info.IsLoadedByiBootStage1"])
        self.assertEqual(c["Timer,RestoreRTKitOS,1"]["name_match_evidence"],["manifest_role:rtkit"])
        self.assertEqual(c["Rap,RTKitOS"]["name_match_evidence"],["declared_path:rtkit","manifest_role:rtkit"])
        self.assertEqual(c["RestoreANS"]["manifest_digest_algorithm_by_length"],"sha384")
        self.assertEqual(c["RestoreANS"]["archive_member_uncompressed_bytes"],len(b"dummy IOP payload prohibited"))
        self.assertTrue(all(not x["member_payload_read"] and x["manifest_digest_verified_against_member"] is None for x in c.values()))
        self.assertEqual(i["named_candidate_status"],"named_candidate_metadata_only")
        self.assertEqual(i["matching_t8015_ans_firmware_availability"],"unknown")
        self.assertTrue(all(not i[k] for k in i if k.endswith("_verified")))
        self.assertEqual(r["inventory_status"],"metadata_inventory_only")
        with MetadataOnlyZip(make_zip([d221,d22],extra_members=members)) as arc:
            j=M.inventory(arc,"iPhone10,6")["ans_rtkit_iop_firmware_metadata"]
            self.assertEqual(set(j["selected_identity_named_ans_rtkit_iop_candidates"]),{"RestoreANS"})
            self.assertEqual(j["selected_identity_named_ans_rtkit_iop_candidates"]["RestoreANS"]["path"],members[4])

    def test_iop_no_named_candidates_unknown_not_absence(self):
        with MetadataOnlyZip(make_zip(extra_members=("Firmware/rans.t8015.release.im4p",))) as arc:
            i=M.inventory(arc,"iPhone10,3")["ans_rtkit_iop_firmware_metadata"]
            self.assertEqual(arc.opened,["BuildManifest.plist","Restore.plist"])
        self.assertEqual(i["selected_identity_named_ans_rtkit_iop_candidates"],{})
        self.assertEqual(i["named_candidate_status"],"no_explicit_named_candidates_in_selected_identity")
        self.assertEqual(i["matching_t8015_ans_firmware_availability"],"unknown")
        self.assertFalse(i["matching_t8015_ans_firmware_verified"])

    def test_iop_missing_or_unsafe_candidate_member(self):
        d=identity("d22ap");d["Manifest"]["Ap,RestoreANS"]={"Info":{"Path":"Firmware/rans.t8015.release.im4p"}}
        with MetadataOnlyZip(make_zip([d])) as arc:
            r=M.inventory(arc,"iPhone10,3");i=r["ans_rtkit_iop_firmware_metadata"]
            self.assertEqual(i["named_candidate_status"],"named_candidates_with_missing_archive_members")
            self.assertEqual(i["matching_t8015_ans_firmware_availability"],"unknown")
            self.assertFalse(i["selected_identity_named_ans_rtkit_iop_candidates"]["Ap,RestoreANS"]["archive_member_present"])
            self.assertEqual(r["inventory_status"],"metadata_inventory_only")
        for path in ("../rans.t8015.release.im4p","/rans.t8015.release.im4p","Firmware//ans2.im4p"):
            d["Manifest"]["Ap,RestoreANS"]["Info"]["Path"]=path
            with MetadataOnlyZip(make_zip([d])) as arc,self.assertRaises(ValueError):
                M.inventory(arc,"iPhone10,3")
        d["Manifest"]["Ap,RestoreANS"]["Info"]["Path"]="Firmware/rans.t8015.release.im4p"
        path=d["Manifest"]["Ap,RestoreANS"]["Info"]["Path"]
        with MetadataOnlyZip(make_zip([d],extra_members=(path,),duplicates=(path,))) as arc,self.assertRaises(ValueError):
            M.inventory(arc,"iPhone10,3")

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
