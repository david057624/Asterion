#!/usr/bin/env python3
"""Original guest test of T8015 RR_GLOBAL flat CPU target / Aff1 semantics.

The real D22 kernel sends low8 CPU IDs 4/5 (no Aff2 bits). Both P cores
have real MPIDR Aff2=1, Aff1=0. Test cold start, sender-completed rendezvous,
direct actual IPI_SR and ISR_EL1.F readbacks, reciprocal 128 rounds and
invalid cluster/CPU fields. No kernel patches, timeout bypass, or fake UI.
"""
import argparse,importlib.util,json,re,struct,subprocess,time
from pathlib import Path
HERE=Path(__file__).resolve().parent
path=HERE/"d22-fast-ipi-smoke.py"
if not path.exists():path=HERE.parent/"fast-ipi-draft/d22-fast-ipi-smoke.py"
spec=importlib.util.spec_from_file_location("fast_helper",path)
f=importlib.util.module_from_spec(spec);spec.loader.exec_module(f)
PA,VA,DATA,SECOND,N=f.PA,f.VA,f.DATA,f.CPU1,f.N
SR,RR,ISR,MPIDR=f.SR,f.RR,f.ISR,f.MPIDR
OFF={"ready0":0,"ready1":4,"sent0":8,"sent1":12,"done0":16,"done1":20,
     "complete0":24,"complete1":28,"mpidr0":32,"mpidr1":36,
     "sr0":40,"sr1":44,"isr0":48,"isr1":52,"second_sr":56,"second_isr":60}
CASES=("literal4","literal5","reciprocal4","reciprocal5","invalid4","invalid-low8")

class Code(f.Code):
    def set_word(self,name,value):
        self.mov(3,value);self.store32(3,DATA+OFF[name])
    def read_word(self,name):self.read32(DATA+OFF[name])
    def word_wait(self,name,stage,value=None):
        if value is not None:self.mov(4,value)
        self.poll_word(DATA+OFF[name],stage)
    def capture_status(self,lane,second=False):
        self.mov(2,f.SENTINEL);self.sysop(True,SR,2)
        self.store32(2,DATA+OFF["second_sr" if second else f"sr{lane}"])
        self.mov(2,f.SENTINEL);self.sysop(True,ISR,2)
        self.store32(2,DATA+OFF["second_isr" if second else f"isr{lane}"])
    def check_status(self,lane,pending,stage,second=False):
        self.read_word("second_sr" if second else f"sr{lane}")
        self.expect(1 if pending else 0,stage+"_sr")
        self.read_word("second_isr" if second else f"isr{lane}")
        self.expect(0x40 if pending else 0,stage+"_isr",0x40)
    def setup(self,lane,phys,other_phys=None):
        self.emit(0xd5034fdf)
        self.mov(2,f.SENTINEL);self.sysop(True,MPIDR,2)
        self.mov(3,0xffffff);self.emit(0x8a030042)
        self.store32(2,DATA+OFF[f"mpidr{lane}"])
        self.expect(0x10000|phys if phys>=4 else phys,"mpidr")
        self.msr(f.fiq.CNTV_CTL,0);self.msr(SR,1)
        if other_phys is not None:
            rvbar=0x208050000+other_phys*0x100000
            self.mov(1,rvbar);self.mov(3,SECOND);self.emit(0xf9000023,0xd5033f9f)
            self.write32(f.PMGR_STATUS,1<<other_phys);self.write32(f.PMGR_START,1<<other_phys)
    def complete(self,lane,phys):
        self.set_word(f"complete{lane}",0x600+phys)
        self.finish()

def build(case):
    p0=Code();p1=None;p=4 if case.endswith("4") else 5
    expected_bad_lane=None;expected_bad_label=None
    if case=="invalid-low8":
        p0.setup(0,0)
        p0.send(0x10) # invalid 8-bit CPU target: must not alias Aff0=0
        p0.set_word("sent0",1)
        p0.capture_status(0);p0.check_status(0,False,"alias_cpu0")
        expected_bad_lane=0;expected_bad_label="fail_alias_cpu0_sr"
        p0.complete(0,0)
        expected={"mpidr0":0,"sent0":1,"sr0":0,"isr0":0,"complete0":0x600}
        old_values={"mpidr0":0,"sent0":1,"sr0":1,"isr0":0x40}
    elif case.startswith("literal") or case=="invalid4":
        if case=="invalid4":p=4
        p1=Code();p0.setup(0,0,p);p1.setup(1,p)
        p0.set_word("ready0",1);p1.set_word("ready1",1)
        p0.word_wait("ready1","peer_ready",1)
        p1.word_wait("sent0","peer_sent",1)
        if case=="invalid4":
            p0.send(0x10004) # nonexistent Aff1=1 (Aff2 is not a target field)
        else:p0.send(p) # exact real XNU flat low8 target
        p0.set_word("sent0",1)
        p1.capture_status(1);p1.check_status(1,case!="invalid4","literal_delivery")
        expected_bad_lane=1;expected_bad_label="fail_literal_delivery_sr"
        if case=="invalid4":
            p1.set_word("done1",1)
            p0.word_wait("done1","first_invalid_observed",1)
            p0.send(0x14) # invalid low8 CPU number must not alias CPU4
            p0.set_word("sent0",2)
            p1.word_wait("sent0","second_invalid_sent",2)
            p1.capture_status(1,second=True);p1.check_status(1,False,"invalid_low8",second=True)
            expected={"mpidr0":0,"mpidr1":0x10004,"ready0":1,"ready1":1,"sent0":2,"done1":1,
                      "sr1":0,"isr1":0,"second_sr":0,"second_isr":0,"complete0":0x600,"complete1":0x604}
            old_values={"mpidr1":0x10004,"ready1":1,"sent0":1,"sr1":1,"isr1":0x40}
        else:
            p1.msr(SR,1);p1.mov(2,f.SENTINEL);p1.sysop(True,SR,2);p1.expect(0,"literal_ack")
            p1.fiq(False,"literal_fiq_cleared")
            expected={"mpidr0":0,"mpidr1":0x10000|p,"ready0":1,"ready1":1,"sent0":1,
                      "sr1":1,"isr1":0x40,"complete0":0x600,"complete1":0x600+p}
            old_values={"mpidr1":0x10000|p,"ready1":1,"sent0":1,"sr1":0,"isr1":0}
        p0.complete(0,0);p1.complete(1,p)
    elif case.startswith("reciprocal"):
        p1=Code()
        for lane,phys,other,prog in ((0,0,p,p0),(1,p,0,p1)):
            peer=1-lane
            prog.setup(lane,phys,p if lane==0 else None)
            prog.mov(4,1);prog.label("round")
            prog.store32(4,DATA+OFF[f"ready{lane}"])
            prog.word_wait(f"ready{peer}","peer_ready")
            prog.send(other) # T8015 real flat CPU target
            prog.store32(4,DATA+OFF[f"sent{lane}"])
            # Actual MSR callback complete prior to peer's sent marker;
            # no arbitrary spin-delay before checking pending state.
            prog.word_wait(f"sent{peer}","peer_sent")
            prog.capture_status(lane);prog.check_status(lane,True,"reciprocal_delivery")
            prog.msr(SR,1);prog.mov(2,f.SENTINEL);prog.sysop(True,SR,2);prog.expect(0,"reciprocal_ack")
            prog.fiq(False,"reciprocal_fiq_cleared")
            prog.store32(4,DATA+OFF[f"done{lane}"])
            prog.word_wait(f"done{peer}","peer_done")
            prog.emit(0x91000484);prog.mov(3,N+1);prog.emit(0xeb03009f);prog.branch("round",1)
            prog.complete(lane,phys)
        expected_bad_lane=1;expected_bad_label="fail_reciprocal_delivery_sr"
        expected={"mpidr0":0,"mpidr1":0x10000|p,"ready0":N,"ready1":N,"sent0":N,"sent1":N,
                  "sr0":1,"isr0":0x40,"sr1":1,"isr1":0x40,"done0":N,"done1":N,
                  "complete0":0x600,"complete1":0x600+p}
        old_values={"mpidr1":0x10000|p,"ready0":1,"ready1":1,"sent0":1,"sent1":1,"sr1":0,"isr1":0}
    else:raise ValueError(case)
    parts=[(PA,p0)]+([(SECOND,p1)] if p1 is not None else [])
    data=p0.pack().ljust(4096,b"\0")+(p1.pack().ljust(4096,b"\0") if p1 is not None else bytes(4096))+bytes(4096)
    assert len(data)==12288
    bad_base,bad_prog=parts[expected_bad_lane]
    meta={"case":case,"passes":[base+4*q.labels["pass"] for base,q in parts],
          "fails":[base+4*q.labels[name] for base,q in parts for name in q.failures],
          "sends":[base+x for base,q in parts for x in q.sends],
          "expected_bad_pc":bad_base+4*bad_prog.labels[expected_bad_label],
          "expected":expected,"old_expected":old_values}
    return f.macho(data),meta

def run(qemu,dtb,work,case,negative):
    work.mkdir(parents=True,exist_ok=True)
    image,meta=build(case)
    (work/"fixture.macho").write_bytes(image)
    (work/"empty-ramdisk").write_bytes(bytes(4096));(work/"empty-trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (work/"nvram").write_bytes(h+b"\xff"*(8192-len(h)))
    host=work/"host.stdout";trace=work/"guest.trace";record=work/"guest-observed.bin"
    args=[str(qemu),"-M",f"d22-idevice,kernelcache={work/'fixture.macho'},devicetree={dtb},ramdisk={work/'empty-ramdisk'},trustcache={work/'empty-trustcache'},nvram={work/'nvram'},bootargs=serial=3,ram-size=3221225472",
          "-accel","tcg,thread=multi,tb-size=256","-cpu","apple-mistral","-smp","6","-m","3G","-display","none","-serial","none","-monitor","none","-no-reboot",
          "-S","-qmp","stdio","-d","in_asm,unimp","-dfilter",f"0x{PA:x}+0x2000","-D",str(trace)]
    with host.open("wb") as out:
        proc=subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=out);q=None;problem=None;values=None
        try:
            q=f.fb.QMP(proc,out);q.call("cont")
            until=time.monotonic()+15
            while time.monotonic()<until:
                t=trace.read_text(errors="replace") if trace.exists() else ""
                if any(f.trace_has(t,pc) for pc in meta["fails"]):break
                if all(f.trace_has(t,pc) for pc in meta["passes"]):break
                if proc.poll() is not None:raise RuntimeError("QEMU exited before actual target observation")
                time.sleep(.025)
            else:raise RuntimeError("guest target observation deadline exceeded")
            q.call("stop")
            q.call("pmemsave",{"val":DATA,"size":64,"filename":str(record)})
            words=struct.unpack("<16I",record.read_bytes())
            values={k:words[v//4] for k,v in OFF.items()}
        except Exception as e:problem=str(e)
        finally:
            if q and proc.poll() is None:
                try:q.call("quit")
                except Exception:pass
            try:proc.wait(timeout=3)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            if q:q.close()
    t=trace.read_text(errors="replace") if trace.exists() else ""
    failures=[pc for pc in meta["fails"] if f.trace_has(t,pc)]
    passes=[pc for pc in meta["passes"] if f.trace_has(t,pc)]
    sends=[pc for pc in meta["sends"] if f.trace_has(t,pc)]
    old=not problem and failures==[meta["expected_bad_pc"]] and bool(sends) and values is not None and all(values[k]==v for k,v in meta["old_expected"].items())
    ok=not problem and not failures and len(passes)==len(meta["passes"]) and values is not None and all(values[k]==v for k,v in meta["expected"].items())
    report={"case":case,"actual_guest_target_verified":ok,"old_wrong_target_behavior_reproduced":old,
            "pass_pcs":[hex(x) for x in passes],"failure_pcs":[hex(x) for x in failures],
            "old_expected_failure_pc":hex(meta["expected_bad_pc"]),"send_pcs":[hex(x) for x in sends],
            "actual_guest_words":{k:hex(v) for k,v in values.items()} if values else None,"problem":problem}
    (work/"result.json").write_text(json.dumps(report,indent=2)+"\n");print(json.dumps(report),flush=True)
    if negative and not old:raise RuntimeError("old build did not reach exact wrong-target observation")
    if not negative and not ok:raise RuntimeError("actual guest flat/cross-cluster routing regression")
if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("qemu",type=Path);p.add_argument("devicetree",type=Path);p.add_argument("work",type=Path)
    p.add_argument("--case",choices=CASES);p.add_argument("--expect-old-failure",action="store_true")
    a=p.parse_args()
    for case in (a.case,) if a.case else CASES:
        run(a.qemu.resolve(),a.devicetree.resolve(),a.work.resolve()/case,case,a.expect_old_failure)
