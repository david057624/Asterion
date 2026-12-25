#!/usr/bin/env python3
"""Synthetic A11 FEAT_UAO and PAN architectural permission regression.

Real D22 CPU0 (Mistral) and CPU4 (Monsoon) execute the same independent
EL1 test with actual stage-1 page tables. Test architectural access rules,
not a stub or a modified Apple kernel. No proprietary executable loaded.
"""
import argparse, importlib.util, json, re, struct, subprocess, time
from pathlib import Path
HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("bootfb_helper",HERE/"d22-bootfb-smoke.py")
fb=importlib.util.module_from_spec(spec);spec.loader.exec_module(fb)

PA=0x47004000
VA=0xfffffff007004000
PAGE=4096
CODE4=PA+PAGE
L1,L2,L3=PA+2*PAGE,PA+3*PAGE,PA+4*PAGE
PRIV0,USER0,PRIV4,USER4=PA+5*PAGE,PA+6*PAGE,PA+7*PAGE,PA+8*PAGE
RESULT=PA+9*PAGE
EL0_0,EL0_4=PA+10*PAGE,PA+11*PAGE
RVBAR4=0x208450000
PMGR_STATUS,PMGR_REQUEST=0x2320d4004,0x2320d4008
UAO=(3,0,4,2,4);PAN=(3,0,4,2,3);ID_MMFR2=(3,0,0,7,2);MPIDR=(3,0,0,0,5);MIDR=(3,0,0,0,0)
TTBR0,TCR,MAIR,SCTLR,VBAR=(3,0,2,0,0),(3,0,2,0,2),(3,0,10,2,0),(3,0,1,0,0),(3,0,12,0,0)
ESR,FAR,ELR,SPSR=(3,0,5,2,0),(3,0,6,0,0),(3,0,4,0,1),(3,0,4,0,0)
OLD_SENTINEL=0x1122334455667788
PSTATE_UAO=1<<23
PRIV_VALUE=0x123456789abcdef0
USER_VALUE=0x0f1e2d3c4b5a6978
PRIV_NEW=0x2468ace013579bdf
USER_NEW=0x876543210fedcba9
FIELDS=("mpidr","midr_part","id_uao","reset_uao","register_one","immediate_zero","fault_count","completion")

def sysop(read,reg,rt):
    op0,op1,crn,crm,op2=reg
    return (0xd5200000 if read else 0xd5000000)|(op0<<19)|(op1<<16)|(crn<<12)|(crm<<8)|(op2<<5)|rt

class Code:
    def __init__(self,base): self.base=base;self.words=[];self.labels={};self.fix=[];self.addrfix=[]
    def emit(self,*words):self.words.extend(words)
    def label(self,n):
        if n in self.labels:raise ValueError(n)
        self.labels[n]=len(self.words)
    def pc(self,n):return self.base+4*self.labels[n]
    def branch(self,n,cond=None):
        self.fix.append((len(self.words),n,cond));self.emit(0x14000000 if cond is None else 0x54000000|cond)
    def mov(self,reg,v):
        self.emit(0xd2800000|((v&0xffff)<<5)|reg)
        for i in (1,2,3):
            if (v>>(16*i))&0xffff:self.emit(0xf2800000|(i<<21)|(((v>>(16*i))&0xffff)<<5)|reg)
    def mov_label(self,reg,n):
        self.addrfix.append((len(self.words),reg,n));self.emit(0,0)
    def mrs(self,reg,rt):self.emit(sysop(True,reg,rt))
    def msr(self,reg,rt):self.emit(sysop(False,reg,rt))
    def setreg(self,reg,v,tmp=9):self.mov(tmp,v);self.msr(reg,tmp)
    def cmp(self,r,v,fail="fail_unexpected"):
        self.mov(3,v);self.emit(0xeb03001f|(r<<5));self.branch(fail,1)
    def ubfx(self,rd,rn,lsb,width):
        self.emit(0xd3400000|(lsb<<16)|((lsb+width-1)<<10)|(rn<<5)|rd)
    def store(self,rt,addr):
        self.mov(1,addr);self.emit(0xf9000020|rt)
    def add1(self,r):self.emit(0x91000400|(r<<5)|r)
    def write32(self,addr,v):
        self.mov(1,addr);self.mov(3,v);self.emit(0xb9000023)
    def pad(self,off):
        if len(self.words)*4>off:raise ValueError("guest program crossed vector slot")
        self.emit(*([0xd503201f]*((off-len(self.words)*4)//4)))
    def pack(self):
        for at,n,cond in self.fix:
            d=self.labels[n]-at;bits=26 if cond is None else 19
            if not -(1<<(bits-1))<=d<(1<<(bits-1)):raise ValueError("branch range")
            self.words[at]|=(d&((1<<bits)-1)) if cond is None else (d&((1<<bits)-1))<<5
        for at,reg,n in self.addrfix:
            v=self.pc(n)
            if v>>32:raise ValueError("fixture address exceeds 32 bits")
            self.words[at]=0xd2800000|((v&0xffff)<<5)|reg
            self.words[at+1]=0xf2a00000|(((v>>16)&0xffff)<<5)|reg
        return struct.pack(f"<{len(self.words)}I",*self.words)

def lane(core):
    base=PA if core==0 else CODE4
    priv,user,el0=(PRIV0,USER0,EL0_0) if core==0 else (PRIV4,USER4,EL0_4)
    out=RESULT+(0 if core==0 else 64)
    p=Code(base)
    p.emit(0xd5034fdf) # daifset #0xf
    if core==0:
        p.mov(1,RVBAR4);p.mov(3,CODE4);p.emit(0xf9000023,0xd5033f9f)
        p.write32(PMGR_STATUS,1<<4);p.write32(PMGR_REQUEST,1<<4)
    p.mrs(MPIDR,2);p.ubfx(2,2,0,24);p.store(2,out);p.cmp(2,0 if core==0 else 0x10004)
    p.mrs(MIDR,2);p.ubfx(2,2,4,12);p.store(2,out+8);p.cmp(2,0x99 if core==0 else 0x89)
    p.mrs(ID_MMFR2,2);p.ubfx(2,2,4,4);p.store(2,out+16)
    p.mov(4,0);p.emit(0xaa0203e4) # mov x4,x2 preserve ID field
    p.mov(2,OLD_SENTINEL);p.mrs(UAO,2);p.store(2,out+24)
    # Old fork's unknown MRS leaves the sentinel unchanged. Both actual CPUs
    # must show their real ID feature and reset state, never a mocked read.
    p.cmp(4,1,"fail_feature");p.cmp(2,0,"fail_reset")
    p.setreg(UAO,PSTATE_UAO);p.mrs(UAO,2);p.store(2,out+32);p.cmp(2,PSTATE_UAO,"fail_register")
    p.emit(0xd500407f);p.mrs(UAO,2);p.store(2,out+40);p.cmp(2,0,"fail_register")
    p.emit(0xd500417f);p.mrs(UAO,2);p.cmp(2,PSTATE_UAO,"fail_register")
    p.setreg(UAO,0);p.mrs(UAO,2);p.cmp(2,0,"fail_register")
    # Independent standard stage-1 identity mapping, permissions differ:
    # EL1-only data AP=00, user RW data AP=01; code RO, EL0 code alone user X.
    p.emit(0xd50041bf) # SPSel=1, EL1h exceptions
    p.mov(10,priv+PAGE-16);p.emit(0x9100015f) # mov sp,x10
    p.setreg(VBAR,base+0x800)
    p.setreg(MAIR,0xff)
    p.setreg(TCR,32|(1<<8)|(1<<10)|(3<<12)|(32<<16)|(1<<23)|(2<<30))
    p.setreg(TTBR0,L1)
    p.emit(0xd5033f9f,0xd5033fdf) # DSB SY; ISB
    p.mrs(SCTLR,2);p.mov(3,1);p.emit(0xaa030042);p.msr(SCTLR,2);p.emit(0xd5033fdf)
    p.mov(22,0) # exception counter, survives test-only exception vectors
    p.emit(0xd500409f,0xd500407f) # PAN=0 UAO=0
    p.mov(20,1);p.mov(1,priv);p.label("priv_fault");p.emit(0xf8400822) # LDTR x2,[x1]
    p.branch("fail_permission")
    p.label("after_priv")
    p.setreg(UAO,PSTATE_UAO);p.mov(1,priv);p.emit(0xf8400822);p.cmp(2,PRIV_VALUE,"fail_permission")
    p.mov(1,priv);p.mov(3,PRIV_NEW);p.emit(0xf8000823,0xf9400022);p.cmp(2,PRIV_NEW,"fail_permission")
    # UAO=1 means ordinary privileged LDTR; PAN must still deny an EL0 page.
    p.emit(0xd500419f);p.mov(20,2);p.mov(1,user);p.label("pan_fault");p.emit(0xf8400822)
    p.branch("fail_permission")
    p.label("after_pan")
    # UAO=0 selects user privilege, including despite PAN=1, on user page.
    p.emit(0xd500407f);p.mov(1,user);p.emit(0xf8400822);p.cmp(2,USER_VALUE,"fail_permission")
    p.mov(1,user);p.mov(3,USER_NEW);p.emit(0xf8000823,0xf8400822);p.cmp(2,USER_NEW,"fail_permission")
    p.emit(0xd500409f);p.mov(20,3)
    p.setreg(ELR,el0);p.setreg(SPSR,0x3c0);p.emit(0xd69f03e0) # EL0t
    p.branch("fail_unexpected")
    p.label("after_el0")
    # The final EL1h ERET explicitly restores SPSR with PAN/UAO cleared.
    # Neither denied EL0 system-register instruction may have changed that.
    p.mrs(UAO,2);p.cmp(2,0,"fail_register")
    p.mrs(PAN,2);p.cmp(2,0,"fail_permission")
    p.cmp(22,4,"fail_permission");p.store(22,out+48)
    p.mov(2,0x600+core);p.store(2,out+56);p.emit(0xd5033f9f)
    p.label("pass");p.emit(0xd503207f);p.branch("pass")
    for n in ("fail_feature","fail_reset","fail_register","fail_permission","fail_unexpected"):
        p.label(n);p.branch(n)
    # EL1h current-level synchronous data abort: exact EC/FSC/FAR/ELR.
    p.label("handler_current")
    p.mrs(ESR,2);p.ubfx(2,2,26,6);p.cmp(2,0x25,"fail_permission")
    p.mrs(ESR,2);p.ubfx(2,2,0,6);p.cmp(2,0x0f,"fail_permission")
    p.mov(3,1);p.emit(0xeb03029f);p.branch("handler_priv",0)
    p.cmp(20,2,"fail_permission")
    p.mrs(FAR,2);p.cmp(2,user,"fail_permission");p.mrs(ELR,2);p.mov_label(3,"pan_fault");p.emit(0xeb03005f);p.branch("fail_permission",1)
    p.mov_label(2,"after_pan");p.msr(ELR,2);p.branch("return_fault")
    p.label("handler_priv")
    p.mrs(FAR,2);p.cmp(2,priv,"fail_permission");p.mrs(ELR,2);p.mov_label(3,"priv_fault");p.emit(0xeb03005f);p.branch("fail_permission",1)
    p.mov_label(2,"after_priv");p.msr(ELR,2)
    p.label("return_fault");p.add1(22);p.emit(0xd69f03e0)
    # Lower EL AArch64 synchronous: actual UAO read/write access must trap.
    p.label("handler_el0")
    p.mrs(ESR,2);p.ubfx(2,2,26,6);p.cmp(2,0,"fail_permission")
    p.mov(3,3);p.emit(0xeb03029f);p.branch("handler_el0_first",0)
    p.cmp(20,4,"fail_permission");p.mrs(ELR,2);p.cmp(2,el0+12,"fail_permission")
    p.mov_label(2,"after_el0");p.msr(ELR,2);p.setreg(SPSR,0x3c5);p.add1(22);p.emit(0xd69f03e0)
    p.label("handler_el0_first");p.mrs(ELR,2);p.cmp(2,el0,"fail_permission")
    p.setreg(ELR,el0+8);p.add1(22);p.emit(0xd69f03e0)
    # 16 vector slots at offsets 0..0x780; all unrelated exceptions fail.
    for i in range(16):
        p.pad(0x800+0x80*i)
        p.branch("handler_current" if i==4 else "handler_el0" if i==8 else "fail_unexpected")
    p.pad(PAGE)
    u=Code(el0);u.mrs(UAO,2);u.label("bad_mrs");u.branch("bad_mrs")
    u.mov(20,4);u.msr(UAO,3);u.label("bad_msr");u.branch("bad_msr")
    u.pad(PAGE)
    return p.pack(),u.pack(),{"pass_pc":p.pc("pass"),"fail_feature_pc":p.pc("fail_feature"),
        "fails":[p.pc(n) for n in ("fail_feature","fail_reset","fail_register","fail_permission","fail_unexpected")]+[u.pc("bad_mrs"),u.pc("bad_msr")]}

def build():
    c0,u0,m0=lane(0);c4,u4,m4=lane(4)
    tables=[bytearray(PAGE) for _ in range(3)]
    struct.pack_into("<Q",tables[0],8*((PA>>30)&511),L2|3)
    struct.pack_into("<Q",tables[1],8*((PA>>21)&511),L3|3)
    for i in range(12):
        addr=PA+i*PAGE
        # AF=1, inner-shareable ordinary RAM, UXN/PXN for data. Only EL0
        # code/user data are user-accessible; EL1 instructions are RO+UXN.
        if i in (0,1):ap=2;pxn=0;uxn=1
        elif i in (10,11):ap=3;pxn=1;uxn=0
        elif i in (6,8):ap=1;pxn=1;uxn=1
        else:ap=0;pxn=1;uxn=1
        d=addr|3|(1<<10)|(3<<8)|(ap<<6)|(pxn<<53)|(uxn<<54)
        struct.pack_into("<Q",tables[2],8*((addr>>12)&511),d)
    def data(v):return struct.pack("<Q",v).ljust(PAGE,b"\0")
    payload=c0+c4+b"".join(tables)+data(PRIV_VALUE)+data(USER_VALUE)+data(PRIV_VALUE)+data(USER_VALUE)+bytes(PAGE)+u0+u4
    assert len(payload)==12*PAGE
    seg=struct.pack("<II16sQQQQiiII",0x19,72,b"__TEXT",VA,len(payload),0x1000,len(payload),7,7,0,0)
    regs=[0]*34;regs[32]=VA
    th=struct.pack("<IIII",5,288,6,68)+struct.pack("<34Q",*regs)
    hdr=struct.pack("<IiiIIIII",0xfeedfacf,0x0100000c,0,2,2,len(seg)+len(th),0,0)
    return (hdr+seg+th).ljust(PAGE,b"\0")+payload,[m0,m4]

class HostQMP(fb.QMP):
    def read(self,seconds=15):return super().read(max(seconds,15))

def trace_has(t,pc):return bool(re.search(rf"0x0*{pc:x}:",t,re.I))
def run(qemu,dtb,work,negative):
    work.mkdir(parents=True,exist_ok=False)
    image,meta=build();(work/"fixture.macho").write_bytes(image)
    (work/"empty-ramdisk").write_bytes(bytes(PAGE));(work/"empty-trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (work/"nvram").write_bytes(h+b"\xff"*(8192-len(h)))
    trace=work/"guest.trace";host=work/"host.stdout"
    args=[str(qemu),"-M",f"d22-idevice,kernelcache={work/'fixture.macho'},devicetree={dtb},ramdisk={work/'empty-ramdisk'},trustcache={work/'empty-trustcache'},nvram={work/'nvram'},bootargs=serial=3,ram-size=3221225472",
          "-accel","tcg,thread=multi,tb-size=256","-cpu","apple-mistral","-smp","6","-m","3G",
          "-display","none","-serial","none","-monitor","none","-no-reboot","-S","-qmp","stdio","-d","in_asm,unimp","-dfilter",f"0x{PA:x}+0xc000","-D",str(trace)]
    problems=[];words=None;success=False
    with host.open("wb") as out:
        proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=out);q=None
        try:
            q=HostQMP(proc,out);q.call("cont")
            until=time.monotonic()+20
            while time.monotonic()<until:
                text=trace.read_text(errors="replace") if trace.exists() else ""
                if all(trace_has(text,m["fail_feature_pc"] if negative else m["pass_pc"]) for m in meta):break
                if not negative and any(trace_has(text,pc) for m in meta for pc in m["fails"]):break
                if proc.poll() is not None:raise RuntimeError("guest exited before proof")
                time.sleep(.05)
            else:problems.append("bounded synthetic execution deadline")
            q.call("stop")
            raw=work/"observed-synthetic-words.bin"
            q.call("pmemsave",{"val":RESULT,"size":128,"filename":str(raw)})
            actual=struct.unpack("<16Q",raw.read_bytes())
            words=[dict(zip(FIELDS,actual[i:i+8])) for i in (0,8)]
        except (RuntimeError,OSError,ValueError) as e:problems.append(str(e))
        finally:
            if q and proc.poll() is None:
                try:q.call("quit")
                except Exception:pass
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            if q:q.close()
    text=trace.read_text(errors="replace") if trace.is_file() else ""
    passes=[m["pass_pc"] for m in meta if trace_has(text,m["pass_pc"])]
    fails=[pc for m in meta for pc in m["fails"] if trace_has(text,pc)]
    old=[m["fail_feature_pc"] for m in meta]
    def lane_ok(i,core):
        d=words[i];return d==dict(zip(FIELDS,(0 if core==0 else 0x10004,0x99 if core==0 else 0x89,1,0,PSTATE_UAO,0,4,0x600+core)))
    def lane_old(i,core):
        d=words[i];return d["mpidr"]==(0 if core==0 else 0x10004) and d["midr_part"]==(0x99 if core==0 else 0x89) and d["id_uao"]==0 and d["reset_uao"]==OLD_SENTINEL and d["completion"]==0
    success=not problems and words is not None and not fails and len(passes)==2 and all(lane_ok(i,core) for i,core in enumerate((0,4)))
    old_negative=not problems and words is not None and sorted(fails)==sorted(old) and not passes and all(lane_old(i,core) for i,core in enumerate((0,4)))
    report={"architectural_uao_permission_verified":success,"old_missing_uao_reproduced":old_negative,
            "actual_cpu_profiles":["Mistral CPU0","Monsoon CPU4"],"pass_pcs":[hex(x) for x in passes],
            "failure_pcs":[hex(x) for x in fails],"old_expected_fail_pcs":[hex(x) for x in old],
            "synthetic_guest_words":words,"problems":problems,"normal_ios_or_springboard_verified":False}
    (work/"result.json").write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report,indent=2))
    if not (old_negative if negative else success):raise RuntimeError("actual UAO architecture/permission regression")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("qemu",type=Path);p.add_argument("dtb",type=Path);p.add_argument("work",type=Path)
    p.add_argument("--expect-old-failure",action="store_true");a=p.parse_args()
    run(a.qemu.resolve(),a.dtb.resolve(),a.work.resolve(),a.expect_old_failure)
