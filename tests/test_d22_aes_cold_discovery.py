import importlib.util,unittest
from pathlib import Path
from unittest import mock
s=importlib.util.spec_from_file_location("cold",Path(__file__).resolve().parents[1]/"ci/d22-aes-cold-discovery.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
A="ASTERION_D22_AES_COLD_ACCESS seq=1 region=main addr=0x22e008004 width=4 direction=read disposition=unsupported"
B="ASTERION_D22_AES_COLD_ACCESS seq=1 region=security addr=0x2352d3ff8 width=8 direction=write disposition=unsupported"
class AESColdClassifier(unittest.TestCase):
    def test_no_access(self):
        r=m.classify([m.MODE]);self.assertIsNone(r["first_access"])
        self.assertFalse(r["actual_guest_aes_verified"]);self.assertFalse(r["crypto_verified"])
        m.verify_status(r,{"exit_status":None,"timed_out":True})
        with self.assertRaises(ValueError):m.verify_status(r,{"exit_status":0,"timed_out":False})
    def test_both_windows(self):
        for line,region,address,width,direction in [(A,"main","0x22e008004",4,"read"),(B,"security","0x2352d3ff8",8,"write")]:
            r=m.classify(["noise",m.MODE,line,m.STOP])
            self.assertEqual(r["first_access"],{"region":region,"address":address,"width":width,"direction":direction,"disposition":"unsupported"})
            self.assertFalse(r["normal_ios_boot_verified"])
            m.verify_status(r,{"exit_status":0,"timed_out":False})
            for status in ({"exit_status":None,"timed_out":True},{"exit_status":1,"timed_out":False}):
                with self.assertRaises(ValueError):m.verify_status(r,status)
    def test_bad_transcripts(self):
        for lines in ([A,m.STOP],[m.MODE,A],[m.MODE,m.STOP],[m.MODE,A,A,m.STOP],
                      [m.MODE,A,m.STOP,A],[m.MODE,A.replace("0x22e008004","0x22e00c000"),m.STOP],
                      [m.MODE,B.replace("0x2352d3ff8","0x2352d3ffc"),m.STOP],
                      [m.MODE,A.replace("unsupported","ready"),m.STOP],
                      [m.MODE,A+" value=0x1234",m.STOP],[m.MODE," "+A,m.STOP],
                      [m.MODE,A.replace("seq=1","seq=2"),m.STOP],
                      [m.MODE,A.replace("region=main","region=security"),m.STOP]):
            with self.subTest(lines=lines),self.assertRaises(ValueError):m.classify(lines)
    def test_paused_startup_is_distinct_and_no_access_only(self):
        command=["qemu","-M","fake", "-no-reboot"]
        self.assertEqual(m.startup_command(command,True),command+["-S"])
        self.assertEqual(m.startup_command(command,False),command)
        with self.assertRaises(ValueError):m.startup_command(command+["-S"],False)
        paused=m.verify_mode(m.classify([m.MODE]),{"exit_status":None,"timed_out":True},True)
        self.assertEqual(paused,{"diagnostic_mode":"startup-only-paused","startup_only_verified":True,"cpu_execution_requested":False})
        with self.assertRaises(ValueError):m.verify_mode(m.classify([m.MODE,A,m.STOP]),{"exit_status":0,"timed_out":False},True)
        with self.assertRaises(ValueError):m.verify_mode(m.classify([m.MODE]),{"exit_status":0,"timed_out":False},True)
        actual=m.verify_mode(m.classify([m.MODE,A,m.STOP]),{"exit_status":0,"timed_out":False},False)
        self.assertEqual(actual,{"diagnostic_mode":"guest-first-access","startup_only_verified":False,"cpu_execution_requested":True})
    def test_rejection_reason_allowlist_only(self):
        for reason in m.REJECT_REASONS:
            with self.assertRaises(ValueError) as ctx:m.classify(["private preceding log",m.REJECT_PREFIX+reason])
            self.assertEqual(str(ctx.exception),m.REJECT_PREFIX+reason)
            with self.assertRaises(ValueError) as ctx:m.classify(["qemu-system-aarch64: "+m.REJECT_PREFIX+reason])
            self.assertEqual(str(ctx.exception),m.REJECT_PREFIX+reason)
        for line in (m.REJECT_PREFIX+"secret value",m.REJECT_PREFIX+"existing MMIO overlap 0x123", " "+m.REJECT_PREFIX+"existing MMIO overlap"):
            with self.assertRaises(ValueError) as ctx:m.classify([line])
            self.assertNotIn(line.strip(),str(ctx.exception))
        with self.assertRaisesRegex(ValueError,"unexpected AES cold marker"):m.classify([m.MODE,m.REJECT_PREFIX+"existing MMIO overlap"])
    def test_only_exact_selected_d22_for_actual_profile(self):
        for product,board in (("iPhone10,3","D22AP"),("iPhone10,6","D221AP"),("iPhone10,3","D221AP")):
            provenance={"stock_product":product,"stock_board":board}
            with mock.patch.object(m,"load",return_value=mock.Mock(verify_assets=mock.Mock(return_value=provenance))):
                if product=="iPhone10,3" and board=="D22AP":self.assertEqual(m.verify_assets(None,None,None,None),provenance)
                else:
                    with self.assertRaises(ValueError):m.verify_assets(None,None,None,None)
if __name__=="__main__":unittest.main()
