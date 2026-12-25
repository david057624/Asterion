import importlib.util,unittest,tempfile,json,copy
from pathlib import Path
s=importlib.util.spec_from_file_location("cold",Path(__file__).resolve().parents[1]/"ci/d22-usb-cold-discovery.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
A="ASTERION_D22_USB_COLD_ACCESS seq=1 kind=wrapper addr=0x230000004 width=4 direction=read disposition=unsupported"
class USBColdClassifier(unittest.TestCase):
    def test_no_access(self):
        self.assertIsNone(m.classify([m.MODE])["first_access"])
    def test_first_access(self):
        r=m.classify(["noise",m.MODE,A,m.STOP]);self.assertEqual(r["first_access"]["address"],"0x230000004")
        self.assertFalse(r["actual_guest_usb_verified"]);self.assertFalse(r["sep_verified"])
    def test_exact_selected_board_archive_metadata(self):
        self.assertEqual({v[0] for v in m.STOCK_USB_TREES.values()}, {"iPhone10,3","iPhone10,6"})
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"meta.json"
            for product,board in (("iPhone10,3","d22ap"),("iPhone10,6","d221ap")):
                other="iPhone10,6" if product=="iPhone10,3" else "iPhone10,3"
                good={"device_class":board,"variant":"Customer Erase Install (IPSW)",
                      "product_build_version":"20F66","supported_product_types":["iPhone10,3","iPhone10,6"],
                      "components":{role:{"path":path,"digest":digest,"archive_digest":digest,"archive_digest_algorithm":"sha384","archive_digest_matches":True}
                                    for role,(path,digest) in {**m.COMMON_ARCHIVE,"devicetree":m.BOARD_TREES[product]}.items()}}
                p.write_text(json.dumps(good));m.verify_board_metadata(p,product)
                with self.assertRaises(ValueError):m.verify_board_metadata(p,other)
                for key,value in (("device_class","other"),("variant","Customer Upgrade Install (IPSW)"),
                                  ("product_build_version","20F67"),("supported_product_types",[other])):
                    bad=copy.deepcopy(good);bad[key]=value;p.write_text(json.dumps(bad))
                    with self.subTest(key=key,product=product),self.assertRaises(ValueError):m.verify_board_metadata(p,product)
                for key,value in (("archive_digest_matches",False),("archive_digest","bad"),("path","other"),
                                  ("digest","bad"),("archive_digest_algorithm","sha256")):
                    bad=copy.deepcopy(good);bad["components"]["devicetree"][key]=value;p.write_text(json.dumps(bad))
                    with self.subTest(component=key,product=product),self.assertRaises(ValueError):m.verify_board_metadata(p,product)
                path,digest=m.BOARD_TREES[other]
                bad=copy.deepcopy(good);bad["components"]["devicetree"].update(path=path,digest=digest,archive_digest=digest)
                p.write_text(json.dumps(bad))
                with self.assertRaises(ValueError):m.verify_board_metadata(p,product)
    def test_bad_transcripts(self):
        for lines in ([A,m.STOP],[m.MODE,A],[m.MODE,m.STOP],[m.MODE,A,A,m.STOP],
                      [m.MODE,A,m.STOP,A],[m.MODE,A.replace("0x230000004","0x230000100"),m.STOP],
                      [m.MODE,A.replace("unsupported","ready"),m.STOP],[m.MODE," "+A,m.STOP]):
            with self.subTest(lines=lines),self.assertRaises(ValueError):m.classify(lines)
if __name__=="__main__":unittest.main()
