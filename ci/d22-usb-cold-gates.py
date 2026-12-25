#!/usr/bin/env python3
"""Negative compile gates only; no stock guest execution or real USB."""
from __future__ import annotations
import argparse,importlib.util,subprocess,tempfile,struct
from pathlib import Path
from types import SimpleNamespace

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def reduced(cmd):
    cmd[cmd.index("-M")+1]=cmd[cmd.index("-M")+1].replace("ram-size=3221225472","ram-size=1073741824")
    cmd[cmd.index("-m")+1]="1G"
    return cmd

def property_span(data,path,key):
    matches=[]
    def walk(off,parent,depth):
        if depth>64 or off+8>len(data):raise ValueError("bad DT node")
        n,k=struct.unpack_from("<II",data,off);off+=8;props={}
        if n>len(data)//36 or k>len(data)//8:raise ValueError("bad DT counts")
        for _ in range(n):
            if off+36>len(data):raise ValueError("bad DT property")
            name,size=struct.unpack_from("<32sI",data,off);off+=36;size&=0x7fffffff
            name=name.split(b"\0")[0].decode("ascii")
            if off+size>len(data) or name in props:raise ValueError("bad DT property size/name")
            props[name]=(off,size);off+=(size+3)&~3
        pos,size=props["name"];node=data[pos:pos+size].split(b"\0")[0].decode("ascii")
        full=parent+"/"+node
        if full==path and key in props:matches.append(props[key])
        for _ in range(k):off=walk(off,full,depth+1)
        return off
    walk(0,"",0)
    if len(matches)!=1:raise ValueError("missing or duplicate selected DT property")
    return matches[0]

def changed_property(data,path,key,expected,replacement):
    off,n=property_span(data,path,key)
    if len(expected)!=n or len(replacement)!=n or data[off:off+n]!=expected:
        raise ValueError("unexpected original board property: "+key)
    return data[:off]+replacement+data[off+n:]

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("qemu",type=Path);p.add_argument("dtb",type=Path)
    p.add_argument("--old-negative",action="store_true");args=p.parse_args()
    q=load("existing",Path(__file__).resolve().parent/"d22-storage-qtest.py")
    a=SimpleNamespace(qemu=args.qemu.resolve(),dtb=args.dtb.resolve())
    with tempfile.TemporaryDirectory(prefix="usb-cold-gates-") as tmp:
        d=Path(tmp);q.fixture(d)
        for explicit in ([False] if args.old_negative else [False,True]):
            cmd=reduced(q.command_for(a,d,a.dtb,attach=False))
            if explicit:cmd[cmd.index("-M")+1]+=",usb-cold-discovery=off"
            with (d/"off.log").open("wb") as f:
                proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=f)
                try:
                    c=q.QTest(proc);c.rl(0x230000000);c.rl(0x230100000)
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                        try:proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert "ASTERION_D22_USB_COLD_" not in (d/"off.log").read_text(errors="replace")
        print("ASTERION_D22_USB_COLD_DEFAULT_HIDDEN")
        mutated=d/"bad.dtb";raw=a.dtb.read_bytes();marker=b"usb-device,t8015\0"
        assert raw.count(marker)==1;mutated.write_bytes(raw.replace(marker,b"usb-device,wrong\0"))
        root_model=property_span(raw,"/device-tree","model")
        model=raw[root_model[0]:root_model[0]+root_model[1]]
        if model==b"iPhone10,3\0":
            other,target,parent,wrong=b"iPhone10,6\0",b"D22\0",28,30
        elif model==b"iPhone10,6\0":
            other,target,parent,wrong=b"iPhone10,3\0",b"D221\0",30,28
        else:raise ValueError("unexpected selected model")
        bad_model=d/"wrong-model.dtb";bad_model.write_bytes(changed_property(raw,"/device-tree","model",model,other))
        bad_target=d/"wrong-target.dtb";bad_target.write_bytes(changed_property(raw,"/device-tree","target-type",target,b"X"+target[1:]))
        bad_parent=d/"wrong-usb-parent.dtb";bad_parent.write_bytes(changed_property(raw,"/device-tree/arm-io/usb-complex/usb-device","interrupt-parent",struct.pack("<I",parent),struct.pack("<I",wrong)))
        cases=[("QTEST_REJECTED",a.dtb,"qtest",False,False,"", "TCG without QTest frontend or block backend required"),
               ("TCG_QTEST_FRONTEND_REJECTED",a.dtb,"tcg",False,True,"","TCG without QTest frontend or block backend required"),
               ("BACKEND_REJECTED",a.dtb,"tcg",True,False,"","TCG without QTest frontend or block backend required"),
               ("BAD_LAYOUT_REJECTED",mutated,"tcg",False,False,"","unexpected USB layout"),
               ("BAD_MODEL_REJECTED",bad_model,"tcg",False,False,"","unexpected USB layout"),
               ("BAD_TARGET_REJECTED",bad_target,"tcg",False,False,"","unexpected USB layout"),
               ("BAD_IRQ_PARENT_REJECTED",bad_parent,"tcg",False,False,"","unexpected USB layout"),
               ("SYNTHETIC_ASSETS_REJECTED",a.dtb,"tcg",False,False,"","expected stock 20F66 restore inputs and empty virtual NVRAM"),
               ("ANS_PROFILE_CONFLICT",a.dtb,"tcg",False,False,",ans-discovery=on","discovery and QTest profiles are mutually exclusive")]
        if args.old_negative:
            cases=cases[:1]
        else:
            # -M help does not list instance-added machine properties. Probe
            # the conflicting flags directly, still paused with dummy assets.
            cases.append(("USB_QTEST_PROFILE_CONFLICT",a.dtb,"tcg",False,False,",usb-gadget-qtest=on","discovery and QTest profiles are mutually exclusive"))
        for label,dt,accel,attach,frontend,suffix,expected in cases:
            cmd=reduced(q.command_for(a,d,dt,accel,attach=attach,read_only=True))
            i=cmd.index("-M")+1
            cmd[i]=cmd[i].replace("bootargs=serial=3,","bootargs=serial=3 rd=md0 -v,")+",usb-cold-discovery=on"+suffix
            if accel=="tcg":
                if not frontend:
                    j=cmd.index("-qtest");del cmd[j:j+2]
                cmd.append("-nodefaults")
            result=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=45)
            log=result.stderr.decode(errors="replace")
            if args.old_negative:
                assert result.returncode and "usb-cold-discovery" in log
                print("ASTERION_D22_USB_COLD_OLD_BINARY_NEGATIVE")
            else:
                assert result.returncode and ("ASTERION_D22_USB_COLD_REJECTED: "+expected) in log,(label,result.returncode,log[-1000:])
                print("ASTERION_D22_USB_COLD_"+label)
            assert "ASTERION_D22_USB_COLD_MODE_ONLY" not in log
            assert "ASTERION_D22_ANS_DISCOVERY_MODE_ONLY" not in log
            assert "ASTERION_D22_USB_GADGET_QTEST_MODE_ONLY" not in log
            assert (d/"disk.raw").read_bytes()==bytes(256*1024)

if __name__=="__main__":main()
