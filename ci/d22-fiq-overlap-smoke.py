#!/usr/bin/env python3
"""Original synthetic D22 test for independent AIC/virtual-timer FIQ levels.

Observe actual ARM ISR_EL1.F, CNTV_CTL.ISTATUS and AIC IPI-pending with DAIF
masked. Each of three independently booted guests tests one overlap order.
No firmware code, artificial timeout change, or guest kernel behavior.
"""
import argparse
import json
from pathlib import Path
import re
import struct
import subprocess

VA,PA=0xfffffff007004000,0x47004000
AIC=0x232100000
AIC_INFO=AIC+0x4
AIC_WHOAMI=AIC+0x2000
AIC_IPI_MASK_SET=AIC+0x2024
AIC_CPU0_IPI_SET=AIC+0x5008
AIC_CPU0_IPI_CLR=AIC+0x500c
AIC_CPU0_IPI_MASK_CLR=AIC+0x5028
CNTV_CVAL=(3,3,14,3,2)
CNTV_CTL=(3,3,14,3,1)
ISR=(3,0,12,1,0)
CASES=("idle-aic-update","timer-then-ipi-clear","ipi-then-timer-clear")

class Code:
    def __init__(self):
        self.words=[];self.labels={};self.fixups=[];self.failures=[]
    def emit(self,*w):self.words.extend(w)
    def label(self,name):
        assert name not in self.labels;self.labels[name]=len(self.words)
    def branch(self,name,cond=None):
        self.fixups.append((len(self.words),name,cond))
        self.emit(0x14000000 if cond is None else 0x54000000|cond)
    def mov(self,r,value):
        self.emit(0xd2800000|((value&65535)<<5)|r)
        for j in range(1,4):
            n=(value>>(16*j))&65535
            if n:self.emit(0xf2800000|(j<<21)|(n<<5)|r)
    def sysop(self,read,reg,r):
        op0,op1,crn,crm,op2=reg
        self.emit((0xd5300000 if read else 0xd5100000)|(op0<<19)|(op1<<16)|(crn<<12)|(crm<<8)|(op2<<5)|r)
    def msr(self,reg,value):
        self.mov(3,value);self.sysop(False,reg,3)
        self.emit(0xd5033f9f,0xd5033fdf) # DSB SY; ISB
    def mrs(self,reg): self.sysop(True,reg,2)
    def read32(self,addr):
        self.mov(1,addr);self.emit(0xb9400022)
    def write32(self,addr,val):
        self.mov(1,addr);self.mov(3,val);self.emit(0xb9000023,0xd5033f9f,0xd5033fdf)
    def expect(self,value,stage,mask=None):
        if mask is not None:
            self.mov(3,mask);self.emit(0x8a030042) # AND x2,x2,x3
        self.mov(3,value);self.emit(0xeb03005f) # CMP x2,x3
        label="fail_"+stage;self.failures.append(label);self.branch(label,1)
    def fiq(self,pending,stage):
        self.mrs(ISR);self.expect(0x40 if pending else 0,stage,0x40)
    def timer(self,pending,stage):
        if pending:
            self.msr(CNTV_CVAL,0) # compare against already-expired physical time
        self.msr(CNTV_CTL,1 if pending else 0)
        self.mrs(CNTV_CTL);self.expect(5 if pending else 0,stage,5 if pending else 1)
    def ipi(self,pending,stage):
        # Actual per-CPU MMIO IPI pending register, rather than assuming
        # implementation-defined fast-IPI system register behaviour.
        if pending:
            self.write32(AIC_CPU0_IPI_MASK_CLR,1)
            self.write32(AIC_CPU0_IPI_SET,1)
        else:
            self.write32(AIC_CPU0_IPI_CLR,1)
        self.read32(AIC_CPU0_IPI_SET);self.expect(1 if pending else 0,stage,1)
    def pack(self):
        for at,name,cond in self.fixups:
            dis=self.labels[name]-at;nbits=26 if cond is None else 19
            assert -(1<<(nbits-1))<=dis<(1<<(nbits-1))
            imm=dis&((1<<nbits)-1)
            self.words[at]|=imm if cond is None else imm<<5
        return struct.pack(f"<{len(self.words)}I",*self.words)

def make_fixture(case):
    p=Code()
    p.emit(0xd5034fdf) # MSR DAIFSet,#0xf: test ISR, not exception dispatch
    p.read32(AIC_INFO);p.expect(384,"aic_info") # D22 48-byte ipid-mask => 384 IRQs
    p.read32(AIC_WHOAMI);p.expect(0,"aic_whoami")
    p.timer(False,"disable_timer")
    p.ipi(False,"clear_ipi")
    p.fiq(False,"baseline_no_fiq")

    if case=="idle-aic-update":
        p.timer(True,"timer_expired")
        p.fiq(True,"timer_asserts")
        p.write32(AIC_IPI_MASK_SET,1) # no pending AIC; forces update all outputs
        p.mrs(CNTV_CTL);p.expect(5,"timer_still_expired",5)
        p.fiq(True,"timer_survives_aic_update")
        old_fail="fail_timer_survives_aic_update"
        p.timer(False,"timer_final_disable")
    elif case=="timer-then-ipi-clear":
        p.timer(True,"timer_expired")
        p.fiq(True,"timer_asserts")
        p.ipi(True,"ipi_pending")
        p.fiq(True,"both_asserted")
        p.ipi(False,"ipi_cleared")
        p.mrs(CNTV_CTL);p.expect(5,"timer_still_expired",5)
        p.fiq(True,"timer_survives_ipi_clear")
        old_fail="fail_timer_survives_ipi_clear"
        p.timer(False,"timer_final_disable")
    elif case=="ipi-then-timer-clear":
        p.ipi(True,"ipi_pending")
        p.fiq(True,"ipi_asserts")
        p.timer(True,"timer_expired")
        p.fiq(True,"both_asserted")
        p.timer(False,"timer_cleared")
        p.read32(AIC_CPU0_IPI_SET);p.expect(1,"ipi_still_pending",1)
        p.fiq(True,"ipi_survives_timer_clear")
        old_fail="fail_ipi_survives_timer_clear"
        p.ipi(False,"ipi_final_clear")
    else:raise ValueError(case)
    p.fiq(False,"both_deasserted")
    p.branch("pass")
    p.label("pass");p.emit(0xd503207f);p.branch("pass")
    for label in p.failures:
        p.label(label);p.branch(label)
    payload=p.pack().ljust(4096,b"\0")
    seg=struct.pack("<II16sQQQQiiII",0x19,72,b"__TEXT",VA,len(payload),0x1000,len(payload),7,7,0,0)
    regs=[0]*34;regs[32]=VA
    thread=struct.pack("<IIII",5,288,6,68)+struct.pack("<34Q",*regs)
    header=struct.pack("<IiiIIIII",0xfeedfacf,0x0100000c,0,2,2,len(seg)+len(thread),0,0)
    image=(header+seg+thread).ljust(0x1000,b"\0")+payload
    pc={name:PA+4*i for name,i in p.labels.items()}
    return image,pc,old_fail

def trace_has(trace,pc):
    return bool(re.search(rf"0x0*{pc:x}:",trace,re.I))

def run_case(qemu,dtb,work,case,negative):
    work.mkdir(parents=True,exist_ok=True)
    image,pcs,old_fail=make_fixture(case)
    (work/"fixture.macho").write_bytes(image)
    (work/"empty-ramdisk").write_bytes(bytes(4096))
    (work/"empty-trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (work/"nvram").write_bytes(h+b"\xff"*(8192-len(h)))
    trace=work/"guest.trace"
    args=[str(qemu),"-M",f"d22-idevice,kernelcache={work/'fixture.macho'},devicetree={dtb},ramdisk={work/'empty-ramdisk'},trustcache={work/'empty-trustcache'},nvram={work/'nvram'},bootargs=serial=3,ram-size=3221225472",
          "-accel","tcg,thread=multi,tb-size=256","-cpu","apple-mistral","-smp","6","-m","3G",
          "-display","none","-serial","none","-monitor","none","-no-reboot",
          "-d","in_asm","-dfilter",f"0x{PA:x}+0x1000","-D",str(trace)]
    with (work/"host.stdout").open("wb") as out:
        p=subprocess.Popen(args,stdout=out,stderr=subprocess.STDOUT)
        try:
            code=p.wait(timeout=4)
            raise RuntimeError(f"QEMU unexpectedly exited ({code}) for {case}")
        except subprocess.TimeoutExpired:
            p.terminate()
            try:p.wait(timeout=2)
            except subprocess.TimeoutExpired:p.kill();p.wait()
    text=trace.read_text(errors="replace")
    failures=[n for n,pc in pcs.items() if n.startswith("fail_") and trace_has(text,pc)]
    passed=trace_has(text,pcs["pass"]) and not failures
    bug_reproduced=failures==[old_fail] and not trace_has(text,pcs["pass"])
    result={"case":case,"pass_pc":hex(pcs["pass"]),"pass":passed,"old_bug_failure_pc":hex(pcs[old_fail]),
            "observed_failure":failures,"old_bug_reproduced":bug_reproduced}
    (work/"result.json").write_text(json.dumps(result,indent=2)+"\n")
    print(json.dumps(result),flush=True)
    if negative and not bug_reproduced:raise RuntimeError("old-build negative did not reach intended overlap failure")
    if not negative and not passed:raise RuntimeError("overlapping FIQ sources regression: "+str(failures))

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu",type=Path);p.add_argument("devicetree",type=Path);p.add_argument("work",type=Path)
    p.add_argument("--expect-old-failure",action="store_true",help="only for prior-binary negative proof")
    p.add_argument("--case",choices=CASES)
    a=p.parse_args()
    qemu=a.qemu.resolve();dtb=a.devicetree.resolve();work=a.work.resolve()
    if not qemu.is_file() or not dtb.is_file():p.error("provide actual QEMU and decoded DT")
    for case in (a.case,) if a.case else CASES:run_case(qemu,dtb,work/case,case,a.expect_old_failure)
if __name__=="__main__":main()
