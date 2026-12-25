#!/usr/bin/env python3
"""Original D22 fast-IPI system-register regression.

Directly exercises actual IPI_SR/RR_GLOBAL/countdown callbacks through
AArch64 MSR/MRS, not software-model calls. Runs self IPI and two independently
executing CPU cores for 128 synchronized mutual sends/ACKs. The old build
negative must reproduce the exact device-lock assertion at real RR_GLOBAL
instruction. No guest lock timeout or security settings changed.
"""
import argparse,importlib.util,json,re,struct,subprocess,time
from pathlib import Path
HERE=Path(__file__).resolve().parent
def load(name,filename,fallback):
    path=HERE/filename
    if not path.is_file():path=HERE.parent/fallback
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m
fiq=load("fiq_helper","d22-fiq-overlap-smoke.py","fiq-or-draft/d22-fiq-overlap-smoke.py")
fb=load("fb_helper","d22-bootfb-smoke.py","bootfb-draft/d22-bootfb-smoke.py")
PA,VA=fiq.PA,fiq.VA
CPU1=PA+0x1000
DATA=PA+0x2000
RVBAR1=0x208150000
PMGR_STATUS=0x2320d4004
PMGR_START=0x2320d4008
RR=(3,5,15,0,1);SR=(3,5,15,1,1);CR=(3,5,15,3,1)
ISR=fiq.ISR;MPIDR=(3,0,0,0,5)
SENTINEL=0xfeedfaceabcdef01
N=128

class Code(fiq.Code):
    def __init__(self):
        super().__init__();self.sends=[]
    def send(self,target):
        self.mov(3,target)
        self.sends.append(len(self.words)*4)
        self.sysop(False,RR,3)
        self.emit(0xd5033f9f,0xd5033fdf)
    def store32(self,reg,addr):
        self.mov(1,addr);self.emit(0xb9000020|reg,0xd5033f9f)
    def poll_word(self,addr,stage,reg=4):
        self.mov(1,addr);self.mov(6,0x02000000)
        loop="poll_"+stage;done=loop+"_done"
        self.label(loop);self.emit(0xd5033fbf,0xb9400022,0xeb00005f|(reg<<16))
        self.branch(done,0);self.emit(0xf10004c6);self.branch(loop,1)
        fail="fail_"+stage;self.failures.append(fail);self.branch(fail)
        self.label(done)
    def poll_sr(self,stage):
        self.mov(6,0x02000000);self.mov(3,1)
        loop="poll_"+stage;done=loop+"_done"
        self.label(loop);self.mov(2,SENTINEL);self.sysop(True,SR,2)
        self.emit(0xeb03005f);self.branch(done,0)
        self.emit(0xf10004c6);self.branch(loop,1)
        fail="fail_"+stage;self.failures.append(fail);self.branch(fail);self.label(done)
    def finish(self):
        self.branch("pass");self.label("pass");self.emit(0xd503207f);self.branch("pass")
        for fail in self.failures:self.label(fail);self.branch(fail)

def macho(payload):
    seg=struct.pack("<II16sQQQQiiII",0x19,72,b"__TEXT",VA,len(payload),0x1000,len(payload),7,7,0,0)
    regs=[0]*34;regs[32]=VA
    thread=struct.pack("<IIII",5,288,6,68)+struct.pack("<34Q",*regs)
    header=struct.pack("<IiiIIIII",0xfeedfacf,0x0100000c,0,2,2,len(seg)+len(thread),0,0)
    return (header+seg+thread).ljust(0x1000,b"\0")+payload

def self_case():
    p=Code();fields=[];expected=[]
    p.emit(0xd5034fdf)
    def log(name,reg,value):
        p.mov(2,SENTINEL);p.sysop(True,reg,2)
        p.mov(1,DATA+8*len(fields));p.emit(0xf9000022)
        fields.append(name);expected.append(value)
    p.msr(fiq.CNTV_CTL,0)
    log("initial_isr",ISR,0);log("initial_sr",SR,0)
    p.msr(SR,1);log("cleared_sr",SR,0);log("cleared_isr",ISR,0)
    log("initial_cr",CR,0);p.msr(CR,0x1234);log("written_cr",CR,0x1234)
    p.msr(CR,0);log("reset_cr",CR,0)
    # Actual host abort on this instruction in the old MTTCG binary.
    p.send(0);log("sent_self_sr",SR,1);log("sent_self_isr",ISR,0x40)
    log("rr_writeonly_read",RR,0)
    p.msr(SR,1);log("ack_sr",SR,0);log("ack_isr",ISR,0)
    p.send(0);log("second_self_sr",SR,1)
    p.send(0x10000000);log("retracted_sr",SR,0);log("retracted_isr",ISR,0)
    p.emit(0xd5033f9f);p.finish()
    data=p.pack().ljust(8192,b"\0")+bytes(4096)
    metadata={"case":"self","pass":[PA+4*p.labels["pass"]],"fail":[],"sends":[PA+x for x in p.sends],
              "fields":fields,"expected":expected,"record_size":8*len(fields),"word_size":8}
    return macho(data),metadata

def cross_core():
    def code(core):
        p=Code();other=1-core
        p.emit(0xd5034fdf)
        p.mrs(MPIDR);p.expect(core,"aff0",0xff)
        p.msr(fiq.CNTV_CTL,0);p.msr(SR,1)
        if core==0:
            p.mov(1,RVBAR1);p.mov(3,CPU1);p.emit(0xf9000023,0xd5033f9f)
            p.write32(PMGR_STATUS,2);p.write32(PMGR_START,2)
        p.mov(4,1);p.label("iteration")
        # Synchronize before each pair of reciprocal sends, then wait for
        # each reciprocal ACK before letting either core enter next round.
        p.store32(4,DATA+4*core)
        p.poll_word(DATA+4*other,"peer_ready")
        p.send(other)
        p.poll_sr("receiver_ipi")
        p.fiq(True,"receiver_fiq_asserted")
        p.msr(SR,1)
        p.mov(2,SENTINEL);p.sysop(True,SR,2);p.expect(0,"receiver_ack")
        p.fiq(False,"receiver_fiq_cleared")
        p.store32(4,DATA+8+4*core)
        p.poll_word(DATA+8+4*other,"peer_done")
        p.emit(0x91000484);p.mov(3,N+1);p.emit(0xeb03009f);p.branch("iteration",1)
        p.mov(3,0x600+core);p.store32(3,DATA+16+4*core)
        if core==0:
            p.mov(5,0x601);p.poll_word(DATA+20,"peer_completed",reg=5)
        p.finish()
        return p,p.pack()
    p0,b0=code(0);p1,b1=code(1)
    assert max(len(b0),len(b1))<4096
    payload=b0.ljust(4096,b"\0")+b1.ljust(4096,b"\0")+bytes(4096)
    metadata={"case":"cross-core","pass":[PA+4*p0.labels["pass"],CPU1+4*p1.labels["pass"]],
              "fail":[base+4*p.labels[name] for p,base in ((p0,PA),(p1,CPU1)) for name in p.failures],
              "sends":[base+x for p,base in ((p0,PA),(p1,CPU1)) for x in p.sends],
              "fields":["ready_cpu0","ready_cpu1","done_cpu0","done_cpu1","complete_cpu0","complete_cpu1"],
              "expected":[N,N,N,N,0x600,0x601],"record_size":24,"word_size":4}
    return macho(payload),metadata

def trace_has(text,pc):return bool(re.search(rf"0x0*{pc:x}:",text,re.I))

def run(qemu,dtb,work,case,negative):
    work.mkdir(parents=True,exist_ok=True)
    image,meta=self_case() if case=="self" else cross_core()
    (work/"fixture.macho").write_bytes(image);(work/"empty-ramdisk").write_bytes(bytes(4096));(work/"empty-trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (work/"nvram").write_bytes(h+b"\xff"*(8192-len(h)))
    trace=work/"guest.trace";host=work/"host.stdout";guest_record=work/"guest-observed.bin"
    args=[str(qemu),"-M",f"d22-idevice,kernelcache={work/'fixture.macho'},devicetree={dtb},ramdisk={work/'empty-ramdisk'},trustcache={work/'empty-trustcache'},nvram={work/'nvram'},bootargs=serial=3,ram-size=3221225472",
          "-accel","tcg,thread=multi,tb-size=256","-cpu","apple-mistral","-smp","6","-m","3G","-display","none","-serial","none","-monitor","none","-no-reboot",
          "-S","-qmp","stdio","-d","in_asm,unimp","-dfilter",f"0x{PA:x}+0x2000","-D",str(trace)]
    failure=None;observed=None;returncode=None
    with host.open("wb") as out:
        proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=out);q=None
        try:
            q=fb.QMP(proc,out);q.call("cont")
            end=time.monotonic()+15
            while time.monotonic()<end:
                t=trace.read_text(errors="replace") if trace.exists() else ""
                if any(trace_has(t,pc) for pc in meta["fail"]):raise RuntimeError("guest reached a protocol failure PC")
                if all(trace_has(t,pc) for pc in meta["pass"]):break
                if proc.poll() is not None:raise RuntimeError("QEMU exited before protocol completion")
                time.sleep(.1)
            else:raise RuntimeError("guest protocol completion deadline")
            q.call("stop")
            q.call("pmemsave",{"val":DATA,"size":meta["record_size"],"filename":str(guest_record)})
            typ="Q" if meta["word_size"]==8 else "I"
            observed=list(struct.unpack("<"+typ*len(meta["fields"]),guest_record.read_bytes()))
        except Exception as e:failure=str(e)
        finally:
            returncode=proc.poll()
            if q and proc.poll() is None:
                try:q.call("quit")
                except Exception:pass
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            if q:q.close()
    t=trace.read_text(errors="replace") if trace.exists() else ""
    stdout=host.read_text(errors="replace")
    sent=[hex(pc) for pc in meta["sends"] if trace_has(t,pc)]
    reached=[hex(pc) for pc in meta["pass"] if trace_has(t,pc)]
    bad=[hex(pc) for pc in meta["fail"] if trace_has(t,pc)]
    abort=("tcg_handle_interrupt: assertion failed: (qemu_mutex_iothread_locked())" in stdout)
    old_bug=abort and bool(sent) and not reached and returncode not in (None,0)
    verified=not failure and observed==meta["expected"] and len(reached)==len(meta["pass"]) and not bad
    report={"case":case,"actual_guest_fast_ipi_verified":verified,"old_missing_bql_abort_reproduced":old_bug,
            "old_abort_message_observed":abort,"send_pcs_observed":sent,"pass_pcs_observed":reached,
            "failure_pcs_observed":bad,"guest_observed":dict(zip(meta["fields"],map(hex,observed))) if observed is not None else None,
            "expected":dict(zip(meta["fields"],map(hex,meta["expected"]))),"problem":failure}
    (work/"result.json").write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report),flush=True)
    if negative and not old_bug:raise RuntimeError("prior build did not reproduce exact BQL assert at real send instruction")
    if not negative and not verified:raise RuntimeError("fast IPI callback protocol did not complete")

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu",type=Path);p.add_argument("devicetree",type=Path);p.add_argument("work",type=Path)
    p.add_argument("--expect-old-failure",action="store_true");p.add_argument("--case",choices=("self","cross-core"))
    a=p.parse_args()
    for case in (a.case,) if a.case else ("self","cross-core"):
        run(a.qemu.resolve(),a.devicetree.resolve(),a.work.resolve()/case,case,a.expect_old_failure)
