#!/usr/bin/env python3
"""Explicit stock virtual ordinary AES observation; never protected authorization."""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, os, re, struct, subprocess, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PREFIX="ASTERION_D22_AES_VIRTUAL_"
MAIN=PREFIX+"MAIN_MODE_ONLY: ordinary caller-key operations, protected classes unavailable"
STOCK=PREFIX+"STOCK_MODE_ONLY no_protected_keys=1 ordinary_crypto=1 max_boundary=1"
AVAILABILITY=PREFIX+"AVAILABILITY_READ addr=0x2352d0000 width=4 protected_classes=unavailable"
STOP=PREFIX+"STOP reason=unsupported-boundary"
ACCESS=re.compile(PREFIX+r"ACCESS seq=1 addr=0x([0-9a-f]+) width=(1|2|4|8) direction=(read|write) op=(0|[1-9]|1[0-5]) disposition=unsupported")
WINDOWS={"main":(0x22e008000,0x4000),"security":(0x2352d0000,0x4000)}
STARTUP_MARKER=PREFIX+"STARTUP_ONLY_VERIFIED"

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def classify(lines,status,startup_only=False):
    markers=[];availability=False;boundary=None;stopped=False
    for raw in lines:
        line=raw.rstrip("\r\n")
        if not line.lstrip().startswith(PREFIX):continue
        if line!=line.lstrip() or len(line)>256 or stopped:raise ValueError("invalid virtual ordinary AES marker order")
        if line==MAIN:
            if markers:raise ValueError("duplicate/out-of-order main mode")
        elif line==STOCK:
            if markers!=[MAIN]:raise ValueError("stock mode without main construction")
        elif line==AVAILABILITY:
            if markers!=[MAIN,STOCK] or availability or boundary:raise ValueError("invalid availability order")
            availability=True
        elif match:=ACCESS.fullmatch(line):
            if markers not in ([MAIN,STOCK],[MAIN,STOCK,AVAILABILITY]) or boundary:
                raise ValueError("unexpected unsupported access order")
            addr,width,direction,op=match.groups();pa=int(addr,16);n=int(width)
            region=next((r for r,(base,size) in WINDOWS.items() if base<=pa and pa-base+n<=size),None)
            if region is None or addr!=format(pa,"x"):raise ValueError("access outside verified virtual AES window")
            boundary={"region":region,"address":hex(pa),"width":n,"direction":direction,"opcode":int(op),"disposition":"unsupported"}
        elif line==STOP:
            if not boundary or markers[-1]==STOP:raise ValueError("stop without unsupported access")
            stopped=True
        else:raise ValueError("unexpected virtual ordinary AES marker")
        markers.append(line)
        if len(markers)>5:raise ValueError("virtual ordinary AES marker bound exceeded")
    if markers[:2]!=[MAIN,STOCK] or bool(boundary)!=stopped:
        raise ValueError("incomplete virtual ordinary AES evidence")
    if startup_only and (availability or boundary or markers!=[MAIN,STOCK]):
        raise ValueError("paused startup unexpectedly observed guest access")
    expected={"exit_status":0,"timed_out":False} if stopped else {"exit_status":None,"timed_out":True}
    if status!=expected:raise ValueError("virtual ordinary AES process ended outside declared diagnostic boundary")
    return {"profile":"explicit virtual ordinary AES; no protected keys or Apple authorization",
            "diagnostic_mode":"startup-only-paused" if startup_only else "guest-boundary",
            "startup_only_verified":bool(startup_only),"cpu_execution_requested":not startup_only,
            "mapped_profile_observed":True,"protected_unavailable_read_observed":availability,
            "first_unsupported_access":boundary,"stop_reason":"unsupported-boundary" if stopped else None,
            "marker_transcript":markers,
            "marker_transcript_sha256":hashlib.sha256(("\n".join(markers)+"\n").encode("ascii")).hexdigest(),
            "marker_transcript_encoding":"ASCII, LF-joined lines with final LF",
            "actual_guest_ordinary_crypto_verified":False,"protected_authorization_verified":False,"normal_ios_boot_verified":False}

def profile_command(command,startup_only):
    cmd=list(command);i=cmd.index("-M")+1
    if "-S" in cmd or "ans-discovery=off" not in cmd[i] or "aes-virtual-ordinary=" in cmd[i]:
        raise ValueError("unexpected baseline cold command")
    cmd[i]+=",usb-cold-discovery=off,usb-gadget-qtest=off,aes-cold-discovery=off,aes-caller-key-qtest=off,gpio-qtest=off,ramfb=off,aes-virtual-ordinary=on"
    if startup_only:cmd.append("-S")
    return cmd

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for label in ("qemu","dtb","kernel","prepared","report"):p.add_argument(label,type=Path)
    p.add_argument("--seconds",type=int,default=300,choices=(10,300))
    p.add_argument("--startup-only",action="store_true",help="Paused -S construction only; no guest resume")
    p.add_argument("--metadata",type=Path,required=True)
    a=p.parse_args();qemu,dt,kernel,prepared,report=(getattr(a,k).resolve() for k in ("qemu","dtb","kernel","prepared","report"))
    if a.seconds!=(10 if a.startup_only else 300):raise ValueError("fixed 10s startup or 300s guest observation required")
    if report.exists() or report.is_relative_to(prepared):raise ValueError("report must be fresh and outside inputs")
    if "ASTERION_D22_PID1_WAIT_TRACE" in os.environ:raise ValueError("PID1 wait tracing is mutually exclusive")
    cold=load("cold",ROOT/"ci/d22-aes-cold-discovery.py")
    stock=load("stock",ROOT/"ci/d22-ans-discovery.py")
    files={"dt":dt,"kernel":kernel,"ramdisk":prepared/"restore-ramdisk.raw",
           "trustcache":prepared/"restore-trustcache.raw","static_trustcache":prepared/"static-trustcache.raw"}
    metadata=a.metadata.resolve()
    provenance=cold.verify_assets(dt,kernel,prepared,metadata)
    binary_digest=stock.sha(qemu)
    with tempfile.TemporaryDirectory(prefix="asterion-aes-virtual-ordinary-") as tmp:
        d=Path(tmp);virt=d/"virtual.dtb";nvram=d/"nvram";serial=d/"serial";log=d/"host.log"
        subprocess.run(["python3","-B",str(ROOT/"tools/d22-virtual-boot-context.py"),
                        str(dt),"--output",str(virt),"--virtual-bridges","--virtual-fixed-opp","--expect-model",provenance["stock_product"]],
                       check=True,stdout=subprocess.DEVNULL)
        h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
        nvram.write_bytes(h+b"\xff"*(8192-len(h)))
        virtual_digest=stock.sha(virt)
        cmd=profile_command(stock.command(qemu,files,virt,nvram,serial,enabled=False),a.startup_only)
        status=stock.bounded(cmd,log,a.seconds)
        result=classify(log.read_text(errors="replace").splitlines(),status,a.startup_only)
        if cold.verify_assets(dt,kernel,prepared,metadata)!=provenance or stock.sha(virt)!=virtual_digest or stock.sha(qemu)!=binary_digest:
            raise ValueError("input or runtime unexpectedly changed")
        result.update(provenance,process_status=status,qemu_sha256=binary_digest,
                      virtual_dt_sha256=virtual_digest,host_log_sha256=stock.sha(log),
                      serial_sha256=stock.sha(serial) if serial.is_file() else None,bounded_seconds=a.seconds)
        with report.open("x") as f:json.dump(result,f,indent=2);f.write("\n")
        print(json.dumps(result,indent=2))
        if a.startup_only:print(STARTUP_MARKER)

if __name__=="__main__":main()
