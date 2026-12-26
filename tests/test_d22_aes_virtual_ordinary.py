import importlib.util,unittest
from pathlib import Path
s=importlib.util.spec_from_file_location("ordinary",Path(__file__).resolve().parents[1]/"ci/d22-aes-virtual-ordinary.py")
m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
TIMEOUT={"exit_status":None,"timed_out":True}
EXIT={"exit_status":0,"timed_out":False}
A=m.PREFIX+"ACCESS seq=1 addr=0x22e00800c width=4 direction=read op=0 disposition=unsupported"
B=m.PREFIX+"ACCESS seq=1 addr=0x2352d3ff8 width=8 direction=write op=15 disposition=unsupported"
MODES=[m.MAIN,m.STOCK]
class Tests(unittest.TestCase):
    def test_paused_only(self):
        r=m.classify(MODES,TIMEOUT,True);self.assertTrue(r["startup_only_verified"])
        self.assertFalse(r["cpu_execution_requested"])
        self.assertFalse(r["protected_unavailable_read_observed"])
        for lines,status in [(MODES+[m.AVAILABILITY],TIMEOUT),(MODES+[A,m.STOP],EXIT),(MODES,EXIT)]:
            with self.assertRaises(ValueError):m.classify(lines,status,True)
    def test_actual_boundary_and_no_crypto_claim(self):
        r=m.classify(["noise"]+MODES+[m.AVAILABILITY,A,m.STOP],EXIT)
        self.assertTrue(r["protected_unavailable_read_observed"])
        self.assertEqual(r["first_unsupported_access"],{"region":"main","address":"0x22e00800c","width":4,"direction":"read","opcode":0,"disposition":"unsupported"})
        self.assertFalse(r["actual_guest_ordinary_crypto_verified"])
        self.assertFalse(r["protected_authorization_verified"])
        self.assertFalse(r["normal_ios_boot_verified"])
        self.assertEqual(m.classify(MODES+[B,m.STOP],EXIT)["first_unsupported_access"]["region"],"security")
    def test_actual_timeout(self):
        r=m.classify(MODES+[m.AVAILABILITY],TIMEOUT)
        self.assertTrue(r["protected_unavailable_read_observed"])
        self.assertIsNone(r["first_unsupported_access"])
        self.assertFalse(r["actual_guest_ordinary_crypto_verified"])
    def test_malformed_transcripts_fail_closed(self):
        cases=([m.STOCK,m.MAIN],MODES+[A],MODES+[m.STOP],MODES+[m.AVAILABILITY,m.AVAILABILITY],
               MODES+[A,A,m.STOP],MODES+[A,m.STOP,m.AVAILABILITY],MODES+[A+" value=0x11",m.STOP],
               MODES+[A.replace("22e00800c","22e00c000"),m.STOP],MODES+[B.replace("2352d3ff8","2352d3ffc"),m.STOP],
               MODES+[A.replace("op=0","op=16"),m.STOP],MODES+[" "+m.AVAILABILITY],
               MODES+[m.PREFIX+"QTEST_MODE_ONLY no_protected_keys=1"])
        for lines in cases:
            with self.subTest(lines=lines),self.assertRaises(ValueError):m.classify(lines,EXIT)
        for status in (TIMEOUT,{"exit_status":1,"timed_out":False}):
            with self.assertRaises(ValueError):m.classify(MODES+[A,m.STOP],status)
        with self.assertRaises(ValueError):m.classify(MODES,EXIT)
    def test_exclusive_command_no_inherited_profile(self):
        cmd=["qemu","-M","d22-idevice,ans-discovery=off","-no-reboot"]
        paused=m.profile_command(cmd,True);guest=m.profile_command(cmd,False)
        self.assertEqual(paused,guest+["-S"]);self.assertNotIn("-S",guest)
        for prop in ("ans-discovery=off","usb-cold-discovery=off","usb-gadget-qtest=off","aes-cold-discovery=off",
                     "aes-caller-key-qtest=off","gpio-qtest=off","ramfb=off","aes-virtual-ordinary=on"):
            self.assertEqual(guest[2].split(",").count(prop),1)
        self.assertEqual(cmd,["qemu","-M","d22-idevice,ans-discovery=off","-no-reboot"])
        with self.assertRaises(ValueError):m.profile_command(cmd+["-S"],False)
if __name__=="__main__":unittest.main()
