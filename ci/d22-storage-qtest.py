#!/usr/bin/env python3
"""QTest dummy-CPU file-sector regression for the opt-in storage adapter.
Creates a fresh synthetic Mach-O, scratch disk, and boot fixtures.
An optional read-only mode checks the exact 20F66 restore APFS bytes.
No actual iOS kernel or guest CPU execution in either mode."""
from __future__ import annotations
import argparse
import base64
import hashlib
import queue
import struct
import subprocess
import tempfile
import threading
from pathlib import Path

RAM=0x50000000 # diagnostic-only scratch in 0x40000000 + 3GiB board RAM
ASQ,ACQ,IOSQ,IOCQ,TX,RX=(RAM+i*4096 for i in range(6))
SART=0x259c50000
NVME=0x259cc0000
MBOX=0x257008000
# TARGET_CPU[1024] then four 1024-bit bitmaps before HW_STATE.
AIC_HW_STATE=0x3000+1024*4+4*(1024//8)
AIC_HW_WORD_8=0x232100000+AIC_HW_STATE+4*(270//32)
AIC_NVME=1<<(270%32)
RESTORE_BYTES = 106954752
RESTORE_SHA256 = "abf6d0281cffd6fdead38043e0a6291189164d2c06383218adcb95d8dc25efc8"

def fixture(d):
    entry=0xFFFFFFF007004000
    seg=struct.pack("<II16sQQQQiiII",0x19,72,b"__TEXT",entry,4096,4096,4,7,5,0,0)
    regs=[0]*34;regs[32]=entry
    thread=struct.pack("<IIII",5,288,6,68)+struct.pack("<34Q",*regs)
    h=struct.pack("<IiiIIIII",0xFEEDFACF,0x0100000C,0,2,2,len(seg)+len(thread),0,0)
    image=h+seg+thread
    (d/"kernel").write_bytes(image+bytes(4096-len(image))+struct.pack("<I",0xd503207f))
    (d/"ramdisk").write_bytes(bytes(4096))
    (d/"trustcache").write_bytes(bytes(32))
    h=struct.pack("<III4BII",0x4e565633,8192,1,0x7f,0,1,0,4096,4096)
    (d/"nvram").write_bytes(h+b"\xff"*(8192-len(h)))
    (d/"disk.raw").write_bytes(bytes(256*1024))

class QTest:
    def __init__(self,p):
        self.p=p;self.items=queue.Queue()
        def reader():
            for raw in p.stdout:
                self.items.put(raw.decode(errors="replace").strip())
            self.items.put(None)
        threading.Thread(target=reader,daemon=True).start()
    def cmd(self,s):
        self.p.stdin.write(s.encode()+b"\n");self.p.stdin.flush()
        while True:
            l=self.items.get(timeout=45)
            if l is None: raise RuntimeError("QEMU exited: "+s)
            if l.startswith("OK"): return l.split(maxsplit=1)[1] if " " in l else ""
            if l.startswith("FAIL"): raise RuntimeError(f"{s}: {l}")
    def wl(self,a,v): self.cmd(f"writel {a:#x} {v:#x}")
    def wq(self,a,v): self.cmd(f"writeq {a:#x} {v:#x}")
    def rl(self,a): return int(self.cmd(f"readl {a:#x}"),16)
    def wr(self,a,p): self.cmd(f"write {a:#x} {len(p):#x} 0x{p.hex()}")
    def rd(self,a,n): return bytes.fromhex(self.cmd(f"read {a:#x} {n:#x}").removeprefix("0x"))

def sqe(op,cid,nsid=0,prp=0,c10=0,c11=0,c12=0):
    c=bytearray(64)
    struct.pack_into("<BBHI",c,0,op,0,cid,nsid);struct.pack_into("<Q",c,24,prp)
    struct.pack_into("<III",c,40,c10,c11,c12)
    return c

def start_queues(q, sart_pages):
    cap=q.rl(NVME)
    assert (cap&0xffff)==15,f"Missing T8015 QTest NVMe model CAP={cap:#x}"
    assert q.rl(NVME+0x1300)==0 # no firmware boot claim
    assert q.rl(MBOX+0x108)&(1<<17)
    q.wq(MBOX+0x800,0x1234567812345678);q.wq(MBOX+0x808,0x0f)
    assert q.rl(MBOX+0x10c)&(1<<17) # no fake IOP response
    q.wl(SART+0x40,RAM>>12);q.wl(SART,0x0f000000 | sart_pages)
    q.wl(NVME+0x24,0x10001);q.wq(NVME+0x28,ASQ);q.wq(NVME+0x30,ACQ)
    q.wl(NVME+0x14,0x00460001);assert q.rl(NVME+0x1c)==1
    q.wr(ASQ,sqe(0x05,11,prp=IOCQ,c10=0x30001,c11=3));q.wl(NVME+0x1000,1)
    assert struct.unpack_from("<HH",q.rd(ACQ,16),12)==(11,1)
    assert q.rl(AIC_HW_WORD_8)&AIC_NVME, "IRQ270 did not assert"
    q.wl(NVME+0x0c,1);assert not q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wl(NVME+0x10,1);assert q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wl(NVME+0x1004,1);assert not q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wr(ASQ+64,sqe(0x01,12,prp=IOSQ,c10=0x30001,c11=0x10001));q.wl(NVME+0x1000,0)
    assert struct.unpack_from("<HH",q.rd(ACQ+16,16),12)==(12,1);q.wl(NVME+0x1004,0)

def test(q,d,negative,read_only=False):
    if negative:
        assert (q.rl(NVME)&0xffff)!=15, "Unexpected storage model on negative baseline"
        print("ASTERION_D22_STORAGE_QTEST_OLD_BINARY_NEGATIVE");return
    start_queues(q, 16)
    p=bytes((i*31+17)&255 for i in range(4096))
    if read_only:
        # The explicit read-only image contains known, distinct data. The
        # write must fail with WRITE_PROTECT (status 0x20, phase bit 1),
        # the read must still work, and no byte of the file may change.
        original=(d/"disk.raw").read_bytes()
        initial=bytes(v^0xff for v in p)
        assert original[7*4096:8*4096]==initial
        q.wr(TX,p);q.wr(IOSQ,sqe(1,31,nsid=1,prp=TX,c10=7))
        q.wl(NVME+0x1008,1)
        assert struct.unpack_from("<HH",q.rd(IOCQ,16),12)==(31,0x41)
        q.wl(NVME+0x100c,1)
        q.wr(IOSQ+128,sqe(2,32,nsid=1,prp=RX,c10=7))
        q.wl(NVME+0x1008,2)
        assert struct.unpack_from("<HH",q.rd(IOCQ+16,16),12)==(32,1)
        q.wl(NVME+0x100c,2)
        assert q.rd(RX,4096)==initial
        assert (d/"disk.raw").read_bytes()==original
        print("ASTERION_D22_STORAGE_QTEST_READONLY_POLICY")
        return
    def admin(slot,phase,cmd,cid):
        q.wr(ASQ+64*slot,cmd);q.wl(NVME+0x1000,1-slot)
        cqe=q.rd(ACQ+16*slot,16)
        assert struct.unpack_from("<HH",cqe,12)==(cid,phase)
        q.wl(NVME+0x1004,1-slot)
        return struct.unpack_from("<I",cqe)[0]
    admin(0,0,sqe(6,101,prp=TX,c10=1),101)
    assert q.rd(TX,526)[525]==1
    assert admin(1,0,sqe(0x0a,102,c10=6),102)==1
    admin(0,1,sqe(0x09,103,c10=6),103)
    assert admin(1,1,sqe(0x0a,104,c10=6),104)==0
    # No FUA: disabled cache requires persistence callback before completion.
    q.wr(TX,p);q.wr(IOSQ,sqe(1,21,nsid=1,prp=TX,c10=7));q.wl(NVME+0x1008,1)
    assert struct.unpack_from("<HH",q.rd(IOCQ,16),12)==(21,1)
    assert q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wl(NVME+0x100c,1);assert not q.rl(AIC_HW_WORD_8)&AIC_NVME
    assert (d/"disk.raw").read_bytes()[7*4096:8*4096]==p
    q.wr(IOSQ+128,sqe(2,22,nsid=1,prp=RX,c10=7));q.wl(NVME+0x1008,2)
    assert struct.unpack_from("<HH",q.rd(IOCQ+16,16),12)==(22,1);q.wl(NVME+0x100c,2)
    assert q.rd(RX,4096)==p
    # Unauthorized SART address: data-transfer error, no disk write.
    q.wr(IOSQ+256,sqe(1,23,nsid=1,prp=RAM+0x20000,c10=8));q.wl(NVME+0x1008,3)
    assert struct.unpack_from("<HH",q.rd(IOCQ+32,16),12)==(23,9);q.wl(NVME+0x100c,3)
    assert (d/"disk.raw").read_bytes()[8*4096:9*4096]==bytes(4096)
    print("ASTERION_D22_STORAGE_QTEST_BLOCK_BACKEND_ROUNDTRIP")
    admin(0,0,sqe(0x09,105,c10=6,c11=1),105)
    assert admin(1,0,sqe(0x0a,106,c10=6),106)==1
    print("ASTERION_D22_STORAGE_QTEST_VOLATILE_WRITE_CACHE")
    # Write without FUA, then request real normal shutdown/flush.
    q.wr(IOSQ+384,sqe(1,24,nsid=1,prp=TX,c10=8));q.wl(NVME+0x1008,0)
    assert struct.unpack_from("<HH",q.rd(IOCQ+48,16),12)==(24,1)
    assert q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wl(NVME+0x14,0x00464001)
    assert q.rl(NVME+0x1c)==9
    assert q.rl(AIC_HW_WORD_8)&AIC_NVME
    q.wl(NVME+0x100c,0);assert not q.rl(AIC_HW_WORD_8)&AIC_NVME
    assert (d/"disk.raw").read_bytes()[8*4096:9*4096]==p
    q.wl(NVME+0x14,0);assert q.rl(NVME+0x1c)==0
    print("ASTERION_D22_STORAGE_QTEST_NORMAL_SHUTDOWN")

def stage_restore(source, disk):
    # Never pass the original firmware path to QEMU. Only the pinned,
    # decoded 20F66 restore ramdisk is eligible for this scratch copy.
    if source.is_symlink() or not source.is_file() or source.stat().st_size != RESTORE_BYTES:
        raise ValueError("expected a regular 20F66 restore ramdisk file")
    digest = hashlib.sha256()
    with source.open("rb") as src, disk.open("wb") as dst:
        while dst.tell() < RESTORE_BYTES:
            chunk = src.read(min(1024 * 1024, RESTORE_BYTES - dst.tell()))
            if not chunk:
                raise ValueError("truncated 20F66 restore ramdisk")
            digest.update(chunk)
            dst.write(chunk)
        if src.read(1) or digest.hexdigest() != RESTORE_SHA256:
            raise ValueError("unexpected 20F66 restore ramdisk digest")
    disk.chmod(0o400)

def readback_restore(q):
    # A 128 KiB read starts halfway through one page, then scatters
    # backwards through 32 pages. Alternate an offset PRP list with a
    # separate continuation page. Nothing in this test executes a vCPU.
    page = 4096
    half = page // 2
    base = RAM + 8 * page
    start_queues(q, 8 + 33)
    pages = [base + i * page for i in range(32, 0, -1)]
    pool = RAM + 4 * page + 256
    link = RAM + 6 * page - 16
    continuation = RAM + 7 * page
    q.wr(pool, struct.pack("<32Q", *pages))
    q.wr(link, struct.pack("<QQ", pages[0], continuation))
    q.wr(continuation, struct.pack("<31Q", *pages[1:]))
    digest = hashlib.sha256()
    transfers, remainder = divmod(RESTORE_BYTES, 32 * page)
    assert not remainder
    for i in range(transfers):
        slot = i % 4
        head = (slot + 1) % 4
        cid = 100 + i
        q.cmd(f"memset {base:#x} {33 * page:#x} 0xa5")
        cmd = sqe(2, cid, nsid=1, prp=base+half, c10=i*32, c12=31)
        struct.pack_into("<Q", cmd, 32, link if i % 2 else pool)
        q.wr(IOSQ + slot*128, cmd)
        q.wl(NVME+0x1008, head)
        cqe = struct.unpack_from("<4H", q.rd(IOCQ + slot*16, 16), 8)
        assert cqe == (head, 1, cid, 1 ^ ((i // 4) & 1)), (i, cqe)
        assert q.rl(AIC_HW_WORD_8) & AIC_NVME
        raw = base64.b64decode(q.cmd(f"b64read {base:#x} {33 * page:#x}"), validate=True)
        assert len(raw) == 33 * page
        assert raw[:half] == raw[page+half:2*page] == b"\xa5" * half
        digest.update(raw[half:page])
        for j in range(32, 1, -1):
            digest.update(raw[j*page:(j+1)*page])
        digest.update(raw[page:page+half])
        if i == transfers - 1:
            # Delete SQ1 with its last posted completion still unacknowledged.
            q.wr(ASQ, sqe(0, 13, c10=1))
            q.wl(NVME+0x1000, 1)
            assert struct.unpack_from("<HH", q.rd(ACQ, 16), 12) == (13, 0)
            q.wl(NVME+0x1004, 1)
            assert q.rl(AIC_HW_WORD_8) & AIC_NVME
        q.wl(NVME+0x100c, head)
        assert not q.rl(AIC_HW_WORD_8) & AIC_NVME
    q.wr(ASQ+64, sqe(4, 14, c10=1))
    q.wl(NVME+0x1000, 0)
    assert struct.unpack_from("<HH", q.rd(ACQ+16, 16), 12) == (14, 0)
    q.wl(NVME+0x1004, 0)
    assert not q.rl(AIC_HW_WORD_8) & AIC_NVME
    # Check the actual namespace presented by the block adapter, including
    # write protection. No write command is sent to this fixture.
    q.wr(ASQ, sqe(6, 15, nsid=1, prp=TX))
    q.wl(NVME+0x1000, 1)
    assert struct.unpack_from("<HH", q.rd(ACQ, 16), 12) == (15, 1)
    ns = q.rd(TX, 132)
    assert ns[99] & 1 and ns[130] == 12
    assert struct.unpack_from("<Q", ns)[0] * page == RESTORE_BYTES
    q.wl(NVME+0x1004, 1)
    assert not q.rl(AIC_HW_WORD_8) & AIC_NVME
    assert q.rl(NVME+0x1300) == 0
    if digest.hexdigest() != RESTORE_SHA256:
        raise RuntimeError("NVMe readback did not match the stock restore APFS digest")
    return transfers

def command_for(a,d,dtb,accel="qtest",attach=True,read_only=False):
    machine="d22-idevice,"+",".join([f"kernelcache={d/'kernel'}",
        f"devicetree={dtb}",f"ramdisk={d/'ramdisk'}",
        f"trustcache={d/'trustcache'}",f"nvram={d/'nvram'}",
        "bootargs=serial=3","ram-size=3221225472"])
    command=[str(a.qemu.resolve()),"-M",machine,"-accel",accel,
             "-qtest","stdio","-cpu","apple-mistral","-smp","6",
             "-m","3G","-display","none","-serial","none","-monitor",
             "none","-S","-no-reboot"]
    if attach:
        drive=f"file={d/'disk.raw'},if=none,id=asterion-storage-fixture,format=raw"
        if read_only:
            drive += ",readonly=on"
        command += ["-drive",drive]
    return command

def run_qtest(a,d,negative,attach,read_only=False):
    restore = a.restore_ramdisk is not None
    if restore:
        if negative or not attach or not read_only:
            raise ValueError("restore readback requires an isolated read-only QTest")
        stage_restore(a.restore_ramdisk, d/"disk.raw")
    elif read_only:
        p=bytes(((i*31+17)&255)^0xff for i in range(4096))
        raw=bytearray((d/"disk.raw").read_bytes())
        raw[7*4096:8*4096]=p
        (d/"disk.raw").write_bytes(raw)
    command = command_for(a,d,a.dtb.resolve(),attach=attach,read_only=read_only)
    if restore:
        command += ["-qtest-log", "none"]  # never log firmware-bearing responses
    with (d/"stderr.log").open("wb") as log:
        p=subprocess.Popen(command,
                           stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log)
        try:
            if restore:
                transfers = readback_restore(QTest(p))
            elif attach:
                test(QTest(p),d,negative,read_only)
            else:
                assert (QTest(p).rl(NVME)&0xffff)!=15, "storage exposed by default"
                print("ASTERION_D22_STORAGE_QTEST_DEFAULT_DISABLED")
        except Exception:
            log.flush()
            if not restore:
                print((d/"stderr.log").read_text(errors="replace")[-6000:])
            raise
        finally:
            p.terminate()
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait()
    log_data=(d/"stderr.log").read_text(errors="replace")
    expected=attach and not negative
    assert ("ASTERION_D22_STORAGE_QTEST_MODE_ONLY" in log_data)==expected, (
        "unexpected storage mode" if restore else log_data[-2000:])
    if restore:
        print(f"ASTERION_D22_STORAGE_QTEST_RESTORE_READBACK bytes={RESTORE_BYTES} "
              f"reads={transfers} sha256={RESTORE_SHA256} guest_execution=false")

def reject(a,d,dtb,accel,marker):
    p=subprocess.run(command_for(a,d,dtb,accel),stdin=subprocess.DEVNULL,
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=25)
    log=p.stderr.decode(errors="replace")
    assert p.returncode and marker in log, (p.returncode,log[-4000:])
    assert "ASTERION_D22_STORAGE_QTEST_MODE_ONLY" not in log
    assert (d/"disk.raw").read_bytes()==bytes(256*1024)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("qemu",type=Path);ap.add_argument("dtb",type=Path)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--negative",action="store_true",help="check old binary without adapter")
    mode.add_argument("--restore-ramdisk",type=Path,help="only read back the verified stock 20F66 APFS fixture")
    a=ap.parse_args()
    if not __debug__:
        ap.error("QTest checks require Python assertions")
    with tempfile.TemporaryDirectory(prefix="asterion-storage-qtest-") as temp:
        d=Path(temp);fixture(d)
        if a.restore_ramdisk is not None:
            run_qtest(a,d,negative=False,attach=True,read_only=True)
            return
        run_qtest(a,d,a.negative,attach=False)
        if not a.negative:
            # Even a QTest frontend on TCG must fail; only dummy CPUs qualify.
            reject(a,d,a.dtb.resolve(),"tcg","ASTERION_D22_STORAGE_QTEST_REQUIRED")
            print("ASTERION_D22_STORAGE_QTEST_TCG_REJECTED")
            bad=d/"bad-dt.bin"
            raw=a.dtb.read_bytes()
            assert raw.count(b"iop-ans2,t8015\0")==1
            bad.write_bytes(raw.replace(b"iop-ans2,t8015\0",b"iop-ans2,wrong\0"))
            reject(a,d,bad,"qtest","unexpected D22 T8015 storage probe device-tree layout")
            print("ASTERION_D22_STORAGE_QTEST_LAYOUT_REJECTED")
        run_qtest(a,d,a.negative,attach=True)
        if not a.negative:
            fixture(d)
            run_qtest(a,d,negative=False,attach=True,read_only=True)

if __name__=="__main__": main()
