#!/usr/bin/env python3
"""Compiled negative gates for cold ANS profile; dummy CPU, no guest code."""
from __future__ import annotations
import argparse
import importlib.util
from pathlib import Path
import struct
import subprocess
import tempfile
from types import SimpleNamespace

def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu",type=Path)
    p.add_argument("dtb",type=Path)
    args=p.parse_args()
    here=Path(__file__).resolve().parent
    q=load("existing_storage_qtest",here/"d22-storage-qtest.py")
    a=SimpleNamespace(qemu=args.qemu.resolve(),dtb=args.dtb.resolve())
    with tempfile.TemporaryDirectory(prefix="ans-discovery-gates-") as name:
        d=Path(name)
        q.fixture(d)
        # Run the old actual storage test separately (same binary), then prove
        # the new explicit discovery property fails closed. Its off/default
        # test uses only the old host-side QTest fixture; no guest runs.
        for explicit in (False, True):
            cmd=q.command_for(a,d,a.dtb,attach=False)
            if explicit: cmd[cmd.index("-M")+1]+=",ans-discovery=off"
            with (d/"default.log").open("wb") as log:
                proc=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
                try:
                    client=q.QTest(proc)
                    assert client.rl(0x257008108) != 1 << 17, "cold mailbox exposed without opt-in"
                    assert (client.rl(0x259cc0000)&0xffff)!=15, "old transport leaked into default"
                finally:
                    proc.terminate()
                    try: proc.wait(timeout=5)
                    except subprocess.TimeoutExpired: proc.kill();proc.wait()
            assert "ASTERION_D22_ANS_DISCOVERY_MODE_ONLY" not in (d/"default.log").read_text(errors="replace")
        print("ASTERION_ANS_DISCOVERY_DEFAULT_AND_OFF_HIDDEN")
        mutated=d/"bad.dtb"
        data=a.dtb.read_bytes(); irq=struct.pack("<5I",266,265,268,267,270)
        assert data.count(irq)==1, "ANS IRQ test mutation not unique"
        mutated.write_bytes(data.replace(irq,struct.pack("<5I",266,265,268,267,269),1))
        # A valid interrupt list must not hide cross-board node references.
        model = struct.pack("<32sI", b"model", 11)
        d22 = model + b"iPhone10,3\0"
        d221 = model + b"iPhone10,6\0"
        assert data.count(d22) + data.count(d221) == 1, "Expected one stock iPhone X root model"
        source, other, parent, wrong = (d22, d221, 75, 77) if d22 in data else (d221, d22, 77, 75)
        bad_model = d / "wrong-model.dtb"
        bad_model.write_bytes(data.replace(source, other, 1))
        link = struct.pack("<32sII", b"iommu-parent", 4, parent)
        assert data.count(link) == 1, "Expected one ANS to SART link"
        bad_parent = d / "wrong-parent.dtb"
        bad_parent.write_bytes(data.replace(link, struct.pack("<32sII", b"iommu-parent", 4, wrong), 1))
        # TCG dummy input is valid only for the old tests; deliberately reject
        # it here before its first vCPU instruction. -S and no actual guest.
        for name, dt, accel, attach, expected in (
            ("QTEST_REJECTED",a.dtb,"qtest",False,"TCG with no block backend required"),
            ("BACKEND_REJECTED",a.dtb,"tcg",True,"TCG with no block backend required"),
            ("LAYOUT_REJECTED",mutated,"tcg",False,"unexpected ANS layout"),
            ("MODEL_REJECTED",bad_model,"tcg",False,"unexpected ANS layout"),
            ("SART_LINK_REJECTED",bad_parent,"tcg",False,"unexpected ANS layout"),
            ("SYNTHETIC_KERNEL_REJECTED",a.dtb,"tcg",False,
             "expected stock 20F66 restore inputs and empty virtual NVRAM"),
        ):
            cmd=q.command_for(a,d,dt,accel,attach=attach,read_only=True)
            i=cmd.index("-M")+1
            cmd[i]=cmd[i].replace("bootargs=serial=3,","bootargs=serial=3 rd=md0 -v,")+",ans-discovery=on"
            # Existing fixture uses -qtest stdio to collect QTest responses.
            # For TCG use no QTest channel, avoiding any ambiguity about
            # qtest_enabled() while paused.
            if accel=="tcg":
                idx=cmd.index("-qtest")
                del cmd[idx:idx+2]
                # QEMU otherwise creates an implicit empty block backend.
                # Discovery still rejects every block backend, including an
                # explicitly attached scratch fixture; do not weaken C gate.
                cmd.append("-nodefaults")
            result=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE,timeout=45)
            log=result.stderr.decode(errors="replace")
            assert result.returncode and ("ASTERION_D22_ANS_DISCOVERY_REJECTED: "+expected) in log, (name,result.returncode,log[-1000:])
            assert "ASTERION_D22_ANS_DISCOVERY_MODE_ONLY" not in log
            assert "ASTERION_D22_STORAGE_QTEST_MODE_ONLY" not in log
            assert (d/"disk.raw").read_bytes()==bytes(256*1024)
            print("ASTERION_ANS_DISCOVERY_"+name)

if __name__=="__main__":
    main()
