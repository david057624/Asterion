#!/usr/bin/env python3
"""Synthetic D22 QTest USB peripheral test: no vCPU, real host USB or Apple reply."""
from __future__ import annotations
import argparse, importlib.util, json, struct, subprocess, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
BASE=0x230100000
HOST=BASE+0xf000
MAGIC=0x51474246
RAM=0x50000000
AIC_HW=0x232100000+0x3000+1024*4+4*(1024//8)+4*(324//32)
AIC_BIT=1<<(324%32)
ACK,NAK,STALL,DISCONNECTED,UNSUPPORTED,DMA_ERROR,BAD_PACKET=range(7)
ATTACH,DETACH,RESET,ENUM,SETUP,OUT,IN=range(1,8)
AHB,STS,MASK=0x008,0x014,0x018
DCFG,DCTL,IMSK,OMSK,DAINT,DAINTMSK=0x800,0x804,0x810,0x814,0x818,0x81c
USBRST,ENUMDONE,IEPINT,OEPINT=1<<12,1<<13,1<<18,1<<19
ACTIVE,ENABLE,CNAK,SNAK,HALT,EPDIS=1<<15,1<<31,1<<26,1<<27,1<<21,1<<30
BULK=2<<18

def module(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def dt_check(path):
    parser=module("adt",ROOT/"ci/d22-bootfb-smoke.py")
    a=parser.parse_adt(path.read_bytes())
    w=a["/device-tree/arm-io/usb-complex"];d=a["/device-tree/arm-io/usb-complex/usb-device"]
    assert w["compatible"]==b"usb-complex,t8015\0usb-complex,t8011\0"
    assert d["compatible"]==b"usb-device,t8015\0usb-device,t7000\0usb-device,s5l8900x\0"
    assert struct.unpack("<QQ",w["reg"])==(0x30000000,0x100)
    assert struct.unpack("<QQQ",w["ranges"])==(0,0x30000000,0x700000)
    assert struct.unpack("<QQ",d["reg"])==(0x100000,0x10000)
    assert struct.unpack("<I",d["interrupts"])==(324,)
    ranges=list(struct.iter_unpack("<QQQ",a["/device-tree/arm-io"]["ranges"]))
    def translate(off,length):
        results=[dst+off-src for src,dst,span in ranges if src<=off and off-src+length<=span]
        assert len(results)==1
        return results[0]
    assert translate(0x30000000,0x100)==0x230000000
    assert translate(0x30100000,0x10000)==BASE
    return {"wrapper_pa":"0x230000000","device_pa":hex(BASE),"device_aperture":0x10000,"irq":324}

def reg(in_,ep,part=0):
    return BASE+(0x900 if in_ else 0xb00)+0x20*ep+part

def arm(q,in_,ep,pa,length,packets=1,setup=0):
    q.wl(reg(in_,ep,0x14),pa)
    q.wl(reg(in_,ep,0x10),length|(packets<<19)|(setup<<29))
    q.wl(reg(in_,ep),ACTIVE|ENABLE|CNAK|(BULK|512 if ep else 0))

def host(q,cmd,ep=0,buf=b"",length=None):
    q.wl(HOST+8,ep);q.wl(HOST+12,len(buf) if length is None else length)
    if buf:
        pad=buf+b"\0"*((-len(buf))%4)
        for i in range(0,len(pad),4):q.wl(HOST+0x100+i,int.from_bytes(pad[i:i+4],"little"))
    q.wl(HOST+4,cmd);status=q.rl(HOST+16);actual=q.rl(HOST+20)
    out=b""
    if cmd==IN and actual:
        assert actual<=512
        out=b"".join(q.rl(HOST+0x100+i).to_bytes(4,"little") for i in range(0,actual,4))[:actual]
    return status,actual,out

def test(q):
    assert q.rl(HOST)==MAGIC
    def irq(level):assert bool(q.rl(AIC_HW)&AIC_BIT)==level
    assert host(q,RESET)[0]==DISCONNECTED
    assert host(q,ATTACH)[0]==ACK and host(q,RESET)[0]==DISCONNECTED
    q.wl(BASE+DCTL,0);q.wl(BASE+AHB,0x21);q.wl(BASE+MASK,USBRST|ENUMDONE|IEPINT|OEPINT)
    assert host(q,ENUM)[0]==BAD_PACKET
    assert host(q,RESET)[0]==ACK;irq(True);q.wl(BASE+STS,USBRST);irq(False)
    assert host(q,ENUM)[0]==ACK;irq(True);q.wl(BASE+STS,ENUMDONE);irq(False)
    q.wl(BASE+IMSK,7);q.wl(BASE+OMSK,15);q.wl(BASE+DAINTMSK,0xf000f)
    setup=bytes([0x80,6,0,1,0,0,18,0])
    assert host(q,SETUP,buf=setup)[0]==NAK
    arm(q,False,0,RAM,24,setup=3)
    assert host(q,SETUP,buf=setup)[0]==ACK and q.rd(RAM,8)==setup
    assert q.rl(reg(False,0,8))==8 and q.rl(BASE+DAINT)==1<<16
    irq(True);q.wl(BASE+STS,OEPINT);irq(True);q.wl(BASE+DAINTMSK,0);irq(False)
    q.wl(BASE+DAINTMSK,0xf000f);irq(True);q.wl(reg(False,0,8),8);irq(False)
    assert host(q,IN,length=64)==(NAK,0,b"")
    descriptor=bytes([18,1,0,2,0,0,0,64,9,0x12,0xef,0xbe,0,1,0,0,0,1])
    q.wr(RAM+128,descriptor);arm(q,True,0,RAM+128,18)
    assert host(q,IN,length=64)==(ACK,18,descriptor);irq(True)
    q.wl(reg(True,0,8),1);irq(False);arm(q,False,0,RAM+256,0)
    assert host(q,OUT)==(ACK,0,b"");q.wl(reg(False,0,8),1)
    # Guest DCFG only; no controller-created Apple address/identity.
    addr=bytes([0,5,42,0,0,0,0,0]);arm(q,False,0,RAM,24,setup=3)
    assert host(q,SETUP,buf=addr)[0]==ACK and q.rl(BASE+DCFG)==0
    q.wl(BASE+DCFG,42<<4);q.wl(reg(False,0,8),8);arm(q,True,0,RAM+256,0)
    assert host(q,IN,length=0)==(ACK,0,b"");q.wl(reg(True,0,8),1)
    # Actually copied synthetic OUT and IN bytes via host token mailbox.
    payload=bytes((i*41+3)&255 for i in range(700))
    arm(q,False,1,RAM+1024,700,2)
    q.wl(reg(False,1),ACTIVE|BULK|512|SNAK)
    assert host(q,OUT,1,payload[:512])[0]==NAK
    q.wl(reg(False,1),ACTIVE|BULK|512|CNAK)
    assert host(q,OUT,1,payload[:512])[0]==ACK;irq(False)
    assert host(q,OUT,1,payload[512:]+b"X")[0]==BAD_PACKET
    assert host(q,OUT,1,payload[512:])[0]==ACK and q.rd(RAM+1024,700)==payload
    irq(True);q.wl(reg(False,1,8),1);irq(False)
    arm(q,True,1,RAM+1024,700,2)
    assert host(q,IN,1,length=512)==(ACK,512,payload[:512])
    assert host(q,IN,1,length=512)==(ACK,188,payload[512:]);irq(True)
    q.wl(reg(True,1,8),1);irq(False)
    q.wl(reg(True,1),ACTIVE|BULK|512|HALT)
    assert host(q,IN,1,length=512)==(STALL,0,b"")
    assert q.rl(HOST+0x100)==0 # no stale IN payload
    q.wl(reg(True,1),ACTIVE|BULK|512|CNAK)
    # Boundary of 1GiB system RAM; no write to either side of boundary.
    q.wr(0x7ffffffc,b"KEEP");arm(q,False,2,0x7ffffffc,8)
    assert host(q,OUT,2,b"BADBAD!!")[0]==DMA_ERROR and q.rd(0x7ffffffc,4)==b"KEEP"
    assert q.rl(reg(False,2,8))==4;irq(True);q.wl(reg(False,2,8),4);irq(False)
    assert host(q,OUT,4,b"x")[0]==BAD_PACKET
    assert host(q,OUT,1,length=513)[0]==BAD_PACKET
    arm(q,False,2,RAM+2048,8);q.wl(reg(False,2),ACTIVE|BULK|512|EPDIS)
    assert host(q,OUT,2,b"12345678")[0]==NAK
    assert host(q,RESET)[0]==ACK and q.rl(BASE+DCFG)==0
    assert host(q,DETACH)[0]==ACK and host(q,IN,length=0)[0]==DISCONNECTED
    print(json.dumps({"qtest_only_no_guest_cpu":True,"synthetic_ep0_setup_data_status":True,
                      "synthetic_bulk_guest_ram_roundtrip":True,"irq324_levels":True,
                      "dma_boundary_rejected":True,"actual_apple_usb_or_restore_verified":False}))

def cmdline(a,d,dtb,enabled,accel="qtest"):
    machine="d22-idevice,"+",".join([f"kernelcache={d/'kernel'}",f"devicetree={dtb}",
          f"ramdisk={d/'ramdisk'}",f"trustcache={d/'trustcache'}",f"nvram={d/'nvram'}",
          "bootargs=serial=3","ram-size=1073741824"]+(["usb-gadget-qtest=on"] if enabled else []))
    return [str(a.qemu.resolve()),"-M",machine,"-accel",accel,"-qtest","stdio",
            "-cpu","apple-mistral","-smp","6","-m","1G","-display","none",
            "-serial","none","-monitor","none","-S","-no-reboot"]

def qtest(a,d,enabled,transport):
    with (d/"stderr").open("wb") as log:
        p=subprocess.Popen(cmdline(a,d,a.dtb.resolve(),enabled),stdin=subprocess.PIPE,
                           stdout=subprocess.PIPE,stderr=log)
        try:
            q=transport.QTest(p)
            if enabled:test(q)
            else:
                assert q.rl(HOST)!=MAGIC,"USB fixture unexpectedly visible with opt-in absent"
                print("ASTERION_D22_USB_GADGET_QTEST_DEFAULT_HIDDEN")
        except Exception:
            log.flush();print((d/"stderr").read_text(errors="replace")[-5000:]);raise
        finally:
            if p.poll() is None:
                p.terminate()
                try:p.wait(timeout=5)
                except subprocess.TimeoutExpired:p.kill();p.wait()
    s=(d/"stderr").read_text(errors="replace")
    assert ("ASTERION_D22_USB_GADGET_QTEST_MODE_ONLY" in s)==enabled,s[-2000:]

def reject(a,d,dtb,accel,marker):
    p=subprocess.run(cmdline(a,d,dtb,True,accel),stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=25)
    error=p.stderr.decode(errors="replace")
    assert p.returncode and marker in error,(p.returncode,error[-4000:])
    assert "ASTERION_D22_USB_GADGET_QTEST_MODE_ONLY" not in error
    return error.splitlines()[-1]

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("qemu",type=Path)
    p.add_argument("dtb",type=Path);p.add_argument("--negative",action="store_true")
    a=p.parse_args()
    print(json.dumps(dt_check(a.dtb)))
    # Reuse existing, original synthetic loader fixture and QTest stdio helper.
    transport=module("synthetic_transport",ROOT/"ci/d22-storage-qtest.py")
    with tempfile.TemporaryDirectory(prefix="asterion-usb-qtest-") as tmp:
        d=Path(tmp);transport.fixture(d);qtest(a,d,False,transport)
        if a.negative:
            print(reject(a,d,a.dtb.resolve(),"qtest","usb-gadget-qtest"))
            print("ASTERION_D22_USB_GADGET_OLD_BINARY_NEGATIVE");return
        print(reject(a,d,a.dtb.resolve(),"tcg","ASTERION_D22_USB_QTEST_REQUIRED"))
        bad=d/"bad-dt.bin";raw=a.dtb.read_bytes()
        assert raw.count(b"usb-device,t8015\0")==1
        bad.write_bytes(raw.replace(b"usb-device,t8015\0",b"usb-device,wrong\0"))
        print(reject(a,d,bad,"qtest","ASTERION_D22_USB_QTEST_LAYOUT_REJECTED"))
        qtest(a,d,True,transport)
        print("ASTERION_D22_USB_GADGET_QTEST_SYNTHETIC_TRANSPORT_OK")

if __name__=="__main__":main()
