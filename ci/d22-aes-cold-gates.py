#!/usr/bin/env python3
"""AES cold compiled negative gates only; no guest crypto or stock execution."""
from __future__ import annotations
import argparse,importlib.util,os,subprocess,tempfile,struct
from pathlib import Path
from types import SimpleNamespace

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("qemu",type=Path);p.add_argument("dtb",type=Path)
    args=p.parse_args()
    root=Path(__file__).resolve().parent
    q=load("existing",root/"d22-storage-qtest.py")
    usb=load("mutate",root/"d22-usb-cold-gates.py")
    a=SimpleNamespace(qemu=args.qemu.resolve(),dtb=args.dtb.resolve())
    env=dict(os.environ);env.pop("ASTERION_D22_PID1_WAIT_TRACE",None)
    with tempfile.TemporaryDirectory(prefix="aes-cold-gates-") as tmp:
        d=Path(tmp);q.fixture(d)
        for explicit in (False,True):
            cmd=usb.reduced(q.command_for(a,d,a.dtb,attach=False))
            if explicit:cmd[cmd.index("-M")+1]+=",aes-cold-discovery=off"
            with (d/"off.log").open("wb") as f:
                proc=subprocess.Popen(cmd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=f)
                try:
                    c=q.QTest(proc);c.rl(0x22e008000);c.rl(0x2352d0000)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert "ASTERION_D22_AES_COLD_" not in (d/"off.log").read_text(errors="replace")
        print("ASTERION_D22_AES_COLD_DEFAULT_HIDDEN",flush=True)
        raw=a.dtb.read_bytes()
        root_model=usb.property_span(raw,"/device-tree","model")
        model=raw[root_model[0]:root_model[0]+root_model[1]]
        if model==b"iPhone10,3\0":
            other,target,parent,wrong=b"iPhone10,6\0",b"D22\0",28,30
        elif model==b"iPhone10,6\0":
            other,target,parent,wrong=b"iPhone10,3\0",b"D221\0",30,28
        else:raise ValueError("unexpected selected model")
        mutated=d/"bad-layout.dtb"
        mutated.write_bytes(usb.changed_property(raw,"/device-tree/arm-io/aes","aes-version",struct.pack("<I",2),struct.pack("<I",3)))
        bad_model=d/"wrong-model.dtb";bad_model.write_bytes(usb.changed_property(raw,"/device-tree","model",model,other))
        bad_target=d/"wrong-target.dtb";bad_target.write_bytes(usb.changed_property(raw,"/device-tree","target-type",target,b"X"+target[1:]))
        bad_irq=d/"wrong-aes-parent.dtb"
        bad_irq.write_bytes(usb.changed_property(raw,"/device-tree/arm-io/aes","interrupt-parent",struct.pack("<I",parent),struct.pack("<I",wrong)))
        prereq="TCG without QTest frontend or block backend required"
        layout="invalid exact stock AES layout or board"
        conflict="discovery and QTest profiles are mutually exclusive"
        # Every command uses tiny synthetic assets and is paused before any
        # CPU execution; no actual crypto values, keys or guest traffic.
        cases=[("QTEST_REJECTED",a.dtb,"qtest",False,False,"",False,prereq),
               ("TCG_QTEST_FRONTEND_REJECTED",a.dtb,"tcg,thread=single",False,True,"",False,prereq),
               ("BACKEND_REJECTED",a.dtb,"tcg,thread=single",True,False,"",False,prereq),
               ("BAD_LAYOUT_REJECTED",mutated,"tcg,thread=single",False,False,"",False,layout),
               ("BAD_MODEL_REJECTED",bad_model,"tcg,thread=single",False,False,"",False,layout),
               ("BAD_TARGET_REJECTED",bad_target,"tcg,thread=single",False,False,"",False,layout),
               ("BAD_IRQ_PARENT_REJECTED",bad_irq,"tcg,thread=single",False,False,"",False,layout),
               ("SYNTHETIC_ASSETS_REJECTED",a.dtb,"tcg,thread=single",False,False,"",False,"exact stock restore inputs required"),
               ("ANS_PROFILE_CONFLICT",a.dtb,"tcg,thread=single",False,False,",ans-discovery=on",False,conflict),
               ("USB_COLD_PROFILE_CONFLICT",a.dtb,"tcg,thread=single",False,False,",usb-cold-discovery=on",False,conflict),
               ("USB_QTEST_PROFILE_CONFLICT",a.dtb,"tcg,thread=single",False,False,",usb-gadget-qtest=on",False,conflict),
               ("PID1_WAIT_PROFILE_CONFLICT",a.dtb,"tcg,thread=single",False,False,"",True,"PID1 wait tracing is mutually exclusive")]
        for label,dt,accel,attach,frontend,suffix,wait,expected in cases:
            cmd=usb.reduced(q.command_for(a,d,dt,accel,attach=attach,read_only=True))
            i=cmd.index("-M")+1
            cmd[i]=cmd[i].replace("bootargs=serial=3,","bootargs=serial=3 rd=md0 -v,")+",aes-cold-discovery=on"+suffix
            if accel.startswith("tcg"):
                if not frontend:
                    j=cmd.index("-qtest");del cmd[j:j+2]
                cmd.append("-nodefaults")
            local=dict(env)
            if wait:local["ASTERION_D22_PID1_WAIT_TRACE"]="1"
            result=subprocess.run(cmd,env=local,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
            log=result.stderr.decode(errors="replace")
            assert result.returncode and ("ASTERION_D22_AES_COLD_REJECTED: "+expected) in log,(label,result.returncode,log[-600:])
            for forbidden in ("ASTERION_D22_AES_COLD_MODE_ONLY","ASTERION_D22_ANS_DISCOVERY_MODE_ONLY",
                              "ASTERION_D22_USB_COLD_MODE_ONLY","ASTERION_D22_USB_GADGET_QTEST_MODE_ONLY","ASTERION_D22_PID1_WAIT_TRACE {"):
                assert forbidden not in log
            assert (d/"disk.raw").read_bytes()==bytes(256*1024)
            print("ASTERION_D22_AES_COLD_"+label,flush=True)

if __name__=="__main__":main()
