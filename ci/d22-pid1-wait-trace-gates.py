#!/usr/bin/env python3
"""Exact reason-labelled opt-in PID1 wait-trace negatives; no guest runs.

Uses tiny dummy assets and -S; no real firmware is needed or retrieved.
Normal existing synthetic/default gate logs can be checked separately.
"""
import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile

PREFIX="D22 PID1 wait trace refused: "
REPORT="ASTERION_D22_PID1_WAIT_TRACE {"

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--qemu",type=Path,required=True)
    p.add_argument("--default-log",action="append",type=Path,default=[])
    a=p.parse_args()
    q=a.qemu.resolve()
    with tempfile.TemporaryDirectory(prefix="d22-wait-ci-negative-") as scratch:
        work=Path(scratch)
        # All assets deliberately invalid, existing files. Only wrong-stock-
        # input case should reach the digest gate. Every other rejection must
        # have its own exact reason before any loader/firmware execution.
        dummy=work/"dummy";dummy.write_bytes(b"not the pinned stock input")
        nv=work/"nvram"
        h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
        nv.write_bytes(h+b"\xff"*(8192-len(h)))
        base=(f"d22-idevice,kernelcache={dummy},devicetree={dummy},ramdisk={dummy},"
              f"trustcache={dummy},nvram={nv},bootargs=serial=3 rd=md0 -v,"
              "ram-size=3221225472")
        def command(accel,props="",extra=(),bootargs="serial=3 rd=md0 -v"):
            profile=base.replace("bootargs=serial=3 rd=md0 -v",f"bootargs={bootargs}")
            return [str(q),"-nodefaults","-M",profile+props,"-cpu","apple-mistral",
                    "-smp","6","-m","3G","-display","none","-serial","none",
                    "-monitor","none","-S","-accel",accel,*extra]
        tests=[
            ("INVALID_OPT","bad","invalid-opt",command("tcg,thread=single")),
            ("WRONG_STOCK_INPUT","1","wrong-stock-input",command("tcg,thread=single")),
            ("MTTCG","1","mttcg",command("tcg,thread=multi")),
            ("QTEST_ACCEL","1","qtest-or-non-tcg",command("qtest")),
            ("QTEST_FRONTEND","1","qtest-or-non-tcg",command("tcg,thread=single",extra=("-qtest","stdio"))),
            ("BLOCK_BACKEND","1","block-backend",command("tcg,thread=single",extra=("-drive",f"if=none,file={dummy},format=raw,readonly=on"))),
            ("WRONG_BOOTARGS","1","wrong-profile",command("tcg,thread=single",bootargs="serial=3 rd=md0")),
            ("ANS_MODE","1","competing-mode",command("tcg,thread=single",props=",ans-discovery=on")),
            ("USB_COLD_MODE","1","competing-mode",command("tcg,thread=single",props=",usb-cold-discovery=on")),
            ("USB_QTEST_MODE","1","competing-mode",command("tcg,thread=single",props=",usb-gadget-qtest=on")),
        ]
        for label,opt,reason,cmd in tests:
            env=dict(os.environ,ASTERION_D22_PID1_WAIT_TRACE=opt)
            r=subprocess.run(cmd,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60)
            combined=(r.stdout+r.stderr).decode(errors="replace")
            if r.returncode==0 or PREFIX+reason not in combined or REPORT in combined:
                raise RuntimeError(f"{label} expected [{reason}] before guest execution, exit={r.returncode}: {combined[-1200:]}")
            print("ASTERION_PID1_WAIT_NEGATIVE_"+label,flush=True)
    for path in a.default_log:
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError("missing/empty default gate log: "+str(path))
        if REPORT in path.read_text(errors="replace"):
            raise RuntimeError("diagnostic report in default gate log: "+str(path))
        print("ASTERION_PID1_WAIT_DEFAULT_NO_TRACE "+path.name,flush=True)
    return 0

if __name__=="__main__":
    raise SystemExit(main())
