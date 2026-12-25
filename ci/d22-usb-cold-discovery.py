#!/usr/bin/env python3
"""Opt-in stock restore first USB MMIO access; no USB, SEP, disk or readiness."""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, re, struct, subprocess, tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MODE="ASTERION_D22_USB_COLD_MODE_ONLY no_hardware=1 no_dma=1 no_usb=1 no_sep=1 max_trace=1"
STOP="ASTERION_D22_USB_COLD_STOP reason=first_unimplemented_access"
ACCESS=re.compile(r"ASTERION_D22_USB_COLD_ACCESS seq=1 kind=(wrapper|peripheral) addr=0x([0-9a-f]+) width=(1|2|4|8) direction=(read|write) disposition=unsupported")
PREFIX="ASTERION_D22_USB_COLD_"
WINDOWS={"wrapper":(0x230000000,0x100),"peripheral":(0x230100000,0x10000)}

# Exact original per-board stock decoded tree hashes and archive identities.
# Other four archive members and decoded payload digests are shared.
STOCK_USB_TREES = {
    (186040, "561439e7c3682e226a9e9955c219a8a3ef65a733dbb1e1839a741cab376f5863"): ("iPhone10,3","D22AP","D22"),
    (187244, "190639379c543425e23968c85ed2a19df811fe9a719b6adc0ebe27dbcf1370a6"): ("iPhone10,6","D221AP","D221"),
}
COMMON_ARCHIVE = {'kernelcache': ('kernelcache.release.iphone10b', 'fe08a722ce479a1adb4704f52fcf43e34dbd6f56759f15a5e6e66dd8983eca158226ab8e401a294ea0e1b7833696e091'), 'restore-ramdisk': ('096-03566-084.dmg', 'e8c465df186c212683a39bf86fdf44ff108cb495a9d9e7406d27f5a940136bb1dba66c3f2f119859869e52bb57b7e0b1'), 'restore-trustcache': ('Firmware/096-03566-084.dmg.trustcache', '5883c32f350dec48e676e0e1592dee30d015ba59351fb812f84f9c64c8efe72f82c20531bd82c20e4599d50f23881bec'), 'static-trustcache': ('Firmware/096-04088-077.dmg.trustcache', 'ec3696f897cd016d36d75dd8b47da4113b74744efc6ed67ea2c74440176bf2eb6f8a2bf6e625ac06800988ee6ddaf0db')}
BOARD_TREES = {'iPhone10,3': ('Firmware/all_flash/DeviceTree.d22ap.im4p', 'd1449ee019ffc3cc6aa7e547ed32b7c43e06384b164616c483940788c7a17ca21e1bf4a3ddc164882d7426334b06365f'), 'iPhone10,6': ('Firmware/all_flash/DeviceTree.d221ap.im4p', 'f082abe2604b3bc35d5123876ae5f735ffbe26994f10c3c9aef784806b705180a290edbc77b95712962d1593c175099e')}

def load(name,path):
    s=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(s);s.loader.exec_module(m);return m

def verify_board_metadata(path, product):
    metadata=json.loads(path.read_text())
    board={"iPhone10,3":"d22ap","iPhone10,6":"d221ap"}[product]
    if (metadata.get("device_class","").lower()!=board or
            metadata.get("variant")!="Customer Erase Install (IPSW)" or
            metadata.get("product_build_version")!="20F66" or
            product not in metadata.get("supported_product_types",[])):
        raise ValueError("expected matching stock 20F66 customer erase board metadata")
    for role,(member,digest) in {**COMMON_ARCHIVE,"devicetree":BOARD_TREES[product]}.items():
        e=metadata.get("components",{}).get(role,{})
        if (e.get("path")!=member or e.get("digest")!=digest or
                e.get("archive_digest")!=digest or e.get("archive_digest_algorithm")!="sha384" or
                e.get("archive_digest_matches") is not True):
            raise ValueError("unexpected verified board component identity: "+role)

def verify_assets(dtb,kernel,prepared,metadata):
    stock=load("stock",ROOT/"ci/d22-ans-discovery.py")
    files={"dt":dtb,"kernel":kernel,"ramdisk":prepared/"restore-ramdisk.raw",
           "trustcache":prepared/"restore-trustcache.raw","static_trustcache":prepared/"static-trustcache.raw"}
    digests=stock.verify_inputs(files)
    key=(dtb.stat().st_size,digests["dt"])
    if key not in STOCK_USB_TREES:
        raise ValueError("unexpected USB stock DT size/hash")
    product,board,target=STOCK_USB_TREES[key]
    if stock.STOCK_TREES.get(key)!=product:
        raise ValueError("independent stock board pin mismatch")
    parser=load("adt",ROOT/"ci/d22-bootfb-smoke.py")
    root=parser.parse_adt(dtb.read_bytes())["/device-tree"]
    if root.get("model")!=product.encode("ascii")+b"\0" or root.get("target-type")!=target.encode("ascii")+b"\0":
        raise ValueError("stock root model/target-type mismatch")
    verify_board_metadata(metadata,product)
    return {"stock_product":product,"stock_board":board,"input_sha256":digests,"metadata_sha256":stock.sha(metadata)}

def classify(lines):
    markers=[];access=None;stopped=False
    for raw in lines:
        line=raw.rstrip("\r\n")
        if not line.lstrip().startswith(PREFIX):continue
        if line!=line.lstrip() or len(line)>256 or stopped:raise ValueError("invalid USB cold marker order")
        if line==MODE:
            if markers:raise ValueError("duplicate/out-of-order mode")
        elif match:=ACCESS.fullmatch(line):
            if markers!=[MODE] or access:raise ValueError("unexpected access order")
            kind,addr,width,direction=match.groups();pa=int(addr,16);n=int(width);base,size=WINDOWS[kind]
            if addr!=format(pa,"x") or not (base<=pa and pa-base+n<=size):
                raise ValueError("access outside verified USB window")
            access={"kind":kind,"address":hex(pa),"width":n,"direction":direction,"disposition":"unsupported"}
        elif line==STOP:
            if len(markers)!=2 or not access:raise ValueError("stop without first access")
            stopped=True
        else:raise ValueError("unexpected USB cold marker")
        markers.append(line)
    if not markers or markers[0]!=MODE or bool(access)!=stopped:raise ValueError("incomplete USB cold evidence")
    return {"profile":"stock USB cold first access, not USB controller","mapped_profile_observed":True,
            "first_access":access,"stop_reason":"first_unimplemented_access" if stopped else None,
            "marker_transcript":markers,
            "marker_transcript_sha256":hashlib.sha256(("\n".join(markers)+"\n").encode("ascii")).hexdigest(),
            "marker_transcript_encoding":"ASCII, LF-joined lines with final LF",
            "actual_guest_usb_verified":False,"sep_verified":False,"normal_ios_boot_verified":False}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    for label in ("qemu","dtb","kernel","prepared","report"):p.add_argument(label,type=Path)
    p.add_argument("--seconds",type=int,default=180,choices=range(10,301),metavar="10..300")
    p.add_argument("--metadata",type=Path,required=True,help="Selected board verified BuildManifest component metadata")
    a=p.parse_args();qemu,dt,kernel,prepared,report=(getattr(a,k).resolve() for k in ("qemu","dtb","kernel","prepared","report"))
    if report.exists() or report.is_relative_to(prepared):raise ValueError("report must be fresh and outside input directory")
    stock=load("stock",ROOT/"ci/d22-ans-discovery.py")
    files={"dt":dt,"kernel":kernel,"ramdisk":prepared/"restore-ramdisk.raw",
           "trustcache":prepared/"restore-trustcache.raw","static_trustcache":prepared/"static-trustcache.raw"}
    metadata=a.metadata.resolve()
    provenance=verify_assets(dt,kernel,prepared,metadata)
    with tempfile.TemporaryDirectory(prefix="asterion-usb-cold-") as tmp:
        d=Path(tmp);virt=d/"virtual.dtb";nvram=d/"nvram";serial=d/"serial";log=d/"host.log"
        subprocess.run(["python3","-B",str(ROOT/"tools/d22-virtual-boot-context.py"),
                        str(dt),"--output",str(virt),"--virtual-bridges","--virtual-fixed-opp","--expect-model",provenance["stock_product"]],
                       check=True,stdout=subprocess.DEVNULL)
        h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
        nvram.write_bytes(h+b"\xff"*(8192-len(h)))
        virtual_digest=stock.sha(virt)
        cmd=stock.command(qemu,files,virt,nvram,serial,enabled=False)
        cmd[cmd.index("-M")+1]+=",usb-cold-discovery=on"
        status=stock.bounded(cmd,log,a.seconds)
        result=classify(log.read_text(errors="replace").splitlines())
        result.update(provenance)
        result.update(process_status=status,qemu_sha256=stock.sha(qemu),
                      virtual_dt_sha256=virtual_digest,host_log_sha256=stock.sha(log),
                      serial_sha256=stock.sha(serial) if serial.is_file() else None)
        if verify_assets(dt,kernel,prepared,metadata)!=provenance or stock.sha(virt)!=virtual_digest:
            raise ValueError("input unexpectedly changed")
        with report.open("x") as f:json.dump(result,f,indent=2);f.write("\n")
        print(json.dumps(result,indent=2))

if __name__=="__main__":main()
