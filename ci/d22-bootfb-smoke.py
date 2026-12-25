#!/usr/bin/env python3
"""Original synthetic ARM64 D22 boot-framebuffer regression.
No Apple executable/payload; screenshot must contain all guest-written pixels.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import queue
import threading
import struct
import subprocess
import time

W,H,STRIDE=1125,2436,4544
FB_SIZE=STRIDE*H
FB_ALLOC=(FB_SIZE+65535)&~65535
VA,PA=0xfffffff007004000,0x47004000
COLORS=((0xC51321,0x2979A1,0x11B760),
        (0x5A268C,0xEFCC21,0x035B69),
        (0xDF6D28,0x2450E2,0xB8D8B0))

class Code:
    def __init__(self):
        self.words=[]; self.labels={}; self.fixups=[]
    def emit(self,*words): self.words.extend(words)
    def label(self,name):
        assert name not in self.labels
        self.labels[name]=len(self.words)
    def branch(self,name,cond=None):
        self.fixups.append((len(self.words),name,cond))
        self.emit(0x14000000 if cond is None else 0x54000000|cond)
    def mov(self,reg,value):
        self.emit(0xd2800000|((value&0xffff)<<5)|reg)
        for j in range(1,4):
            n=(value>>(16*j))&0xffff
            if n: self.emit(0xf2800000|(j<<21)|(n<<5)|reg)
    def ldr(self,reg,offset):
        assert offset%8==0
        self.emit(0xf9400000 | ((offset//8)<<10) | reg) # ldr xN,[x0,#offset]
    def eq(self,reg,value):
        self.mov(3,value)
        self.emit(0xeb03001f | (reg<<5)) # cmp xN,x3
        self.branch("fail",1)
    def dec(self,reg):
        self.emit(0xf1000400|(reg<<5)|reg) # subs xN,xN,#1
    def pack(self):
        for i,label,cond in self.fixups:
            d=self.labels[label]-i; bits=26 if cond is None else 19
            assert -(1<<(bits-1))<=d<(1<<(bits-1))
            n=d&((1<<bits)-1)
            self.words[i]|=n if cond is None else n<<5
        return struct.pack(f"<{len(self.words)}I",*self.words)

def fixture(display=1):
    p=Code()
    # The actual x0 is the handoff physical boot-args pointer. Check every
    # Video field before trusting its dynamic framebuffer base.
    for off,val in [(48,display),(56,STRIDE),(64,W),(72,H),(80,32)]:
        p.ldr(2,off); p.eq(2,val)
    p.ldr(1,40)
    p.mov(3,0xffff)
    p.emit(0x8a030022) # and x2,x1,x3
    p.eq(2,1)
    p.emit(0xd1000421) # sub x1,x1,#1 (remove phys tag)
    p.mov(3,PA+0x10000)
    p.emit(0xeb03003f) # cmp x1,x3
    p.branch("fail",3) # unsigned lower
    p.mov(3,FB_ALLOC)
    p.emit(0x8b030022,0xeb00005f) # add x2,x1,x3; cmp x2,x0
    p.branch("fail",8) # unsigned higher
    # Paint 9 swatches, with per-row real stride. Padding isn't drawn.
    for by,row in enumerate(COLORS):
        p.mov(4,H//3)
        p.label(f"row{by}")
        for bx,color in enumerate(row):
            label=f"pixel{by}_{bx}"
            p.mov(2,W//3); p.mov(3,color)
            p.label(label)
            p.emit(0xb8004423) # str w3,[x1],#4
            p.dec(2); p.branch(label,1)
        p.emit(0x9100b021) # add x1,x1,#44 (stride - visible bytes)
        p.dec(4); p.branch(f"row{by}",1)
    p.emit(0xd5033f9f) # dsb sy
    p.branch("pass")
    p.label("fail"); p.branch("fail")
    p.label("pass"); pass_pc=PA+4*p.labels["pass"]
    p.emit(0xd503207f); p.branch("pass")
    data=p.pack()
    payload=data.ljust(4096,b"\0")
    seg=struct.pack("<II16sQQQQiiII",0x19,72,b"__TEXT",VA,len(payload),0x1000,len(payload),7,7,0,0)
    regs=[0]*34; regs[32]=VA
    thread=struct.pack("<IIII",5,288,6,68)+struct.pack("<34Q",*regs)
    hdr=struct.pack("<IiiIIIII",0xfeedfacf,0x0100000c,0,2,2,len(seg)+len(thread),0,0)
    return (hdr+seg+thread).ljust(0x1000,b"\0")+payload,pass_pc

def expected_pixels():
    return b"".join(b"".join(c.to_bytes(3,"big")*(W//3) for c in row)*(H//3) for row in COLORS)

def verify_ppm(path):
    data=path.read_bytes()
    m=re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s",data)
    if not m or (int(m[1]),int(m[2]))!=(W,H):
        raise ValueError("screendump has wrong dimensions or format")
    pixels=data[m.end():]; exp=expected_pixels()
    # QEMU 6.1.94 ppm_save() (ui/console.c) writes the 4-byte-aligned
    # Pixman RGB24 line stride rather than width*3. For this odd-width mode
    # that is exactly one padding byte per line. Accept only the exact
    # expected packed/padded sizes and compare every visible pixel.
    packed=W*3; padded=(packed+3)&~3
    if len(pixels)==padded*H and padded!=packed:
        pixels=b"".join(pixels[y*padded:y*padded+packed] for y in range(H))
    if pixels!=exp:
        ix=next((i for i,(a,b) in enumerate(zip(pixels,exp)) if a!=b),min(len(pixels),len(exp)))
        raise ValueError(f"guest pattern mismatch at byte {ix}; screen bytes {len(pixels)}, expected {len(exp)}")
    # Normalize only the pinned converter's row padding, retaining every
    # guest-produced RGB byte and making the retained screenshot a valid PPM.
    path.with_name(path.stem+"-packed.ppm").write_bytes(f"P6\n{W} {H}\n255\n".encode()+pixels)
    return hashlib.sha256(pixels).hexdigest()

def parse_adt(b):
    offset=0; result={}
    def unpack_node(parent):
        nonlocal offset
        n,k=struct.unpack_from("<II",b,offset); offset+=8
        if n>len(b)//36 or k>len(b)//8: raise ValueError("invalid ADT node")
        props={}
        for _ in range(n):
            key,size=struct.unpack_from("<32sI",b,offset); offset+=36
            size&=0x7fffffff
            if offset+size>len(b): raise ValueError("ADT property truncated")
            props[key.split(b"\0")[0].decode()]=b[offset:offset+size]
            offset+=(size+3)&~3
        name=props["name"].split(b"\0")[0].decode()
        path=parent+"/"+name; result[path]=props
        for _ in range(k): unpack_node(path)
    unpack_node("")
    return result

class QMP:
    # Use stdio, not a listening socket. Keep mixed pinned-loader diagnostics.
    def __init__(self,process,log):
        self.process=process;self.log=log;self.lines=queue.Queue()
        def read_pipe():
            for line in process.stdout: self.lines.put(line)
            self.lines.put(None)
        self.thread=threading.Thread(target=read_pipe,daemon=True);self.thread.start()
        if "QMP" not in self.read(10): raise RuntimeError("QMP greeting missing")
        self.call("qmp_capabilities")
    def read(self,seconds=3):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            try: line=self.lines.get(timeout=max(.01,deadline-time.monotonic()))
            except queue.Empty: break
            if line is None: break
            self.log.write(line);self.log.flush()
            try: return json.loads(line)
            except ValueError: continue
        raise RuntimeError("QMP response missing")
    def call(self,command,args=None):
        request={"execute":command,"arguments":args or {},"id":"bootfb"}
        self.process.stdin.write(json.dumps(request).encode()+b"\n");self.process.stdin.flush()
        while True:
            r=self.read()
            if r.get("id")!="bootfb": continue
            if "error" in r: raise RuntimeError(f"{command}: {r['error']}")
            if "return" in r: return r["return"]
    def close(self):
        self.thread.join(timeout=1)
        while not self.lines.empty():
            line=self.lines.get_nowait()
            if line: self.log.write(line)
        self.log.flush()

def run(qemu,dtb,work,mode="on"):
    work=work.resolve(); work.mkdir(parents=True,exist_ok=True)
    if not (qemu.is_file() and dtb.is_file()): raise ValueError("QEMU and decoded DT required")
    display = 0 if mode == "text" else 1
    enabled = mode in ("on", "text")
    image,pass_pc=fixture(display)
    expected_pc = pass_pc if enabled else pass_pc - 4
    mode_option = "" if mode == "default" else f",ramfb={mode}"
    (work/"fixture.macho").write_bytes(image)
    (work/"empty-ramdisk").write_bytes(bytes(4096))
    (work/"empty-trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (work/"nvram-proxy").write_bytes(h+b"\xff"*(8192-len(h)))
    with (work/"qemu.stdout").open("wb") as out:
        process=subprocess.Popen([str(qemu.resolve()),"-M",
            f"d22-idevice,kernelcache={work/'fixture.macho'},devicetree={dtb.resolve()},ramdisk={work/'empty-ramdisk'},trustcache={work/'empty-trustcache'},nvram={work/'nvram-proxy'},bootargs=serial=3,ram-size=3221225472{mode_option}",
            "-accel","tcg,thread=multi,tb-size=256","-cpu","apple-mistral","-smp","6","-m","3G",
            "-display","none","-serial","none","-monitor","none","-no-reboot",
            "-qmp","stdio","-d","in_asm","-dfilter",f"0x{PA:x}+0x1000","-D",str(work/"qemu.trace")],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=out)
        q=None
        try:
            q=QMP(process,out)
            for _ in range(100):
                trace=work/"qemu.trace"
                if trace.exists() and re.search(rf"0x0*{expected_pc:x}:",trace.read_text(errors="replace"),re.I): break
                if process.poll() is not None: raise RuntimeError("QEMU exited before guest pattern")
                time.sleep(.1)
            else: raise RuntimeError(f"guest did not reach expected {mode} path; inspect qemu.trace")
            q.call("stop")
            # Boot args and DT are read from guest RAM, not host staging files.
            regs=q.call("human-monitor-command",{"command-line":"info registers"})
            match=re.search(r"\bX00=([0-9a-f]+)",regs,re.I)
            if not match: raise ValueError("cannot read x0 handoff address")
            args_pa=int(match[1],16)
            def save(pa,size,name):
                dst=work/name
                q.call("pmemsave",{"val":pa,"size":size,"filename":str(dst)})
                return dst.read_bytes()
            args=save(args_pa,384,"guest-bootargs.bin")
            vbase,pbase,_,top=struct.unpack_from("<4Q",args,8)
            video=struct.unpack_from("<6Q",args,40)
            if not enabled:
                if video!=(0,)*6:
                    raise ValueError(f"{mode} unexpectedly enabled video: {video}")
                print(json.dumps({"synthetic_bootfb_disabled_verified":True,
                                  "mode":mode,"video_bootargs_zero":True,
                                  "normal_ios_or_springboard_verified":False},indent=2))
                return
            fb=video[0]&~3
            if video!=(fb|1,display,STRIDE,W,H,32) or fb%65536 or not (pbase<=fb and fb+FB_ALLOC<=args_pa<top):
                raise ValueError(f"inconsistent guest Video boot args: {video}")
            dtva=struct.unpack_from("<Q",args,96)[0]; dtlen=struct.unpack_from("<I",args,104)[0]
            if not (8<=dtlen<=4*1024*1024): raise ValueError("Invalid guest DT size")
            dtpa=dtva-vbase+pbase
            if not fb+FB_ALLOC<=dtpa<dtpa+dtlen<=args_pa: raise ValueError("guest DT placement overlaps framebuffer or boot args")
            adt=parse_adt(save(dtpa,dtlen,"guest-virtual-dt.bin"))
            if adt["/device-tree/vram"]["reg"]!=struct.pack("<QQ",fb,FB_ALLOC):
                raise ValueError("guest ADT /vram/reg does not match boot args")
            q.call("screendump",{"filename":str(work/"guest.ppm")})
            digest=verify_ppm(work/"guest.ppm")
            result={"synthetic_guest_scanout_verified":True,"native_clcd_verified":False,
                "normal_ios_or_springboard_verified":False,"guest_framebuffer_pa":hex(fb),"width":W,
                "height":H,"stride":STRIDE,"expected_pixels_sha256":digest,"pass_pc":hex(pass_pc)}
            if mode == "text":
                result.update({"mode":mode,"virtual_boot_video_display_code":display})
            print(json.dumps(result,indent=2))
        finally:
            if q:
                try: q.call("quit")
                except Exception: pass
                q.close()
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired: process.kill();process.wait()

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("qemu",type=Path);p.add_argument("devicetree",type=Path);p.add_argument("work",type=Path)
    p.add_argument("--mode",choices=("on","off","default","text"),default="on")
    a=p.parse_args();run(a.qemu,a.devicetree,a.work,a.mode)

