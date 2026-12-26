#!/usr/bin/env python3
"""Opt-in stock D22 restore first AES MMIO access; never a crypto provider."""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, os, re, struct, subprocess, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MODE="ASTERION_D22_AES_COLD_MODE_ONLY no_hardware=1 no_dma=1 no_keys=1 max_trace=1"
STOP="ASTERION_D22_AES_COLD_STOP reason=unsupported-mmio"
ACCESS=re.compile(r"ASTERION_D22_AES_COLD_ACCESS seq=1 region=(main|security) addr=0x([0-9a-f]+) width=(1|2|4|8) direction=(read|write) disposition=unsupported")
PREFIX="ASTERION_D22_AES_COLD_"
WINDOWS={"main":(0x22e008000,0x4000),"security":(0x2352d0000,0x4000)}

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def verify_assets(dtb,kernel,prepared,metadata):
    # The prior independent cold profile verifies exact stock board identity,
    # four common input hashes, DT root, archive paths and SHA-384 provenance.
    # Reuse its read-only board verifier, never its machine/transport.
    stock=load("stockboard",ROOT/"ci/d22-usb-cold-discovery.py")
    provenance=stock.verify_assets(dtb,kernel,prepared,metadata)
    if provenance["stock_product"]!="iPhone10,3" or provenance["stock_board"]!="D22AP":
        raise ValueError("actual cold AES diagnostic requires the exact selected D22AP iPhone10,3 board")
    return provenance

def classify(lines):
    markers=[];access=None;stopped=False
    for raw in lines:
        line=raw.rstrip("\r\n")
        if not line.lstrip().startswith(PREFIX):continue
        if line!=line.lstrip() or len(line)>256 or stopped:raise ValueError("invalid AES cold marker order")
        if line==MODE:
            if markers:raise ValueError("duplicate/out-of-order mode")
        elif match:=ACCESS.fullmatch(line):
            if markers!=[MODE] or access:raise ValueError("unexpected access order")
            region,addr,width,direction=match.groups();pa=int(addr,16);n=int(width);base,size=WINDOWS[region]
            if addr!=format(pa,"x") or not (base<=pa and pa-base+n<=size):
                raise ValueError("access outside verified AES window")
            access={"region":region,"address":hex(pa),"width":n,"direction":direction,"disposition":"unsupported"}
        elif line==STOP:
            if len(markers)!=2 or not access:raise ValueError("stop without first access")
            stopped=True
        else:raise ValueError("unexpected AES cold marker")
        markers.append(line)
    if not markers or markers[0]!=MODE or bool(access)!=stopped:raise ValueError("incomplete AES cold evidence")
    return {"profile":"stock AES cold first access, not crypto provider","mapped_profile_observed":True,
            "first_access":access,"stop_reason":"unsupported-mmio" if stopped else None,
            "marker_transcript":markers,
            "marker_transcript_sha256":hashlib.sha256(("\n".join(markers)+"\n").encode("ascii")).hexdigest(),
            "marker_transcript_encoding":"ASCII, LF-joined lines with final LF",
            "actual_guest_aes_verified":False,"crypto_verified":False,"normal_ios_boot_verified":False}

def verify_status(result,status):
    # A no-access negative is meaningful only for a full bounded timeout.
    # A mapped-mode line followed by an early fault/exit is not that proof.
    if result["first_access"] is None:
        if status != {"exit_status":None,"timed_out":True}:
            raise ValueError("no-access run ended before observation timeout")
    elif status != {"exit_status":0,"timed_out":False}:
        raise ValueError("first unsupported access did not stop process cleanly")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for label in ("qemu","dtb","kernel","prepared","report"):p.add_argument(label,type=Path)
    p.add_argument("--seconds",type=int,default=300,choices=range(10,301),metavar="10..300")
    p.add_argument("--metadata",type=Path,required=True,help="Selected board verified BuildManifest component metadata")
    a=p.parse_args();qemu,dt,kernel,prepared,report=(getattr(a,k).resolve() for k in ("qemu","dtb","kernel","prepared","report"))
    if report.exists() or report.is_relative_to(prepared):raise ValueError("report must be fresh and outside input directory")
    if "ASTERION_D22_PID1_WAIT_TRACE" in os.environ:raise ValueError("PID1 wait tracing is mutually exclusive")
    stock=load("stock",ROOT/"ci/d22-ans-discovery.py")
    files={"dt":dt,"kernel":kernel,"ramdisk":prepared/"restore-ramdisk.raw",
           "trustcache":prepared/"restore-trustcache.raw","static_trustcache":prepared/"static-trustcache.raw"}
    metadata=a.metadata.resolve()
    provenance=verify_assets(dt,kernel,prepared,metadata)
    with tempfile.TemporaryDirectory(prefix="asterion-aes-cold-") as tmp:
        d=Path(tmp);virt=d/"virtual.dtb";nvram=d/"nvram";serial=d/"serial";log=d/"host.log"
        subprocess.run(["python3","-B",str(ROOT/"tools/d22-virtual-boot-context.py"),
                        str(dt),"--output",str(virt),"--virtual-bridges","--virtual-fixed-opp","--expect-model",provenance["stock_product"]],
                       check=True,stdout=subprocess.DEVNULL)
        h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
        nvram.write_bytes(h+b"\xff"*(8192-len(h)))
        virtual_digest=stock.sha(virt)
        cmd=stock.command(qemu,files,virt,nvram,serial,enabled=False)
        cmd[cmd.index("-M")+1]+=",usb-cold-discovery=off,usb-gadget-qtest=off,aes-cold-discovery=on"
        status=stock.bounded(cmd,log,a.seconds)
        result=classify(log.read_text(errors="replace").splitlines())
        result.update(provenance)
        result.update(process_status=status,qemu_sha256=stock.sha(qemu),
                      virtual_dt_sha256=virtual_digest,host_log_sha256=stock.sha(log),
                      serial_sha256=stock.sha(serial) if serial.is_file() else None)
        if verify_assets(dt,kernel,prepared,metadata)!=provenance or stock.sha(virt)!=virtual_digest:
            raise ValueError("input unexpectedly changed")
        verify_status(result,status)
        with report.open("x") as f:json.dump(result,f,indent=2);f.write("\n")
        print(json.dumps(result,indent=2))

if __name__=="__main__":main()
