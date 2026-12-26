#!/usr/bin/env python3
"""Validate metadata of an explicitly authorized, existing raw disk image.

No mount, repair, attachment, decryption, keybag or file-content reads. A
checksum-verified APFS volume role is NOT a bootable/authorized installation.
Requires an independent expected SHA256, distinguishes whole-disk GPT from
container-only APFS and archive/disk-image carriers; supports only bounded
ordinary contiguous checkpoints and physical fixed-KV container object maps.
"""
from __future__ import annotations
import argparse
import bisect
import hashlib
import json
import os
import re
import stat
import struct
import sys
import tempfile
import uuid
import zlib
from pathlib import Path

APFS_GPT = uuid.UUID("7C3457EF-0000-11AA-AA11-00306543ECAC").bytes_le
MAX_DISK = 512 * 1024**3
MAX_METADATA = 64 * 1024**2
MAX_CHECKPOINTS = 1024
MAX_VOLUMES = 100
MAX_DEPTH = 16
MAX_GPT_ENTRIES = 4096
ROLE = {0:"none", 1:"system", 2:"user", 4:"recovery", 8:"vm", 16:"preboot",
        32:"installer", 64:"data", 128:"baseband", 192:"update",
        256:"xart", 320:"hardware", 384:"backup", 576:"enterprise", 704:"prelogin"}
def need(ok, msg):
    if not ok: raise ValueError(msg)
def u16(b,o): return struct.unpack_from("<H",b,o)[0]
def u32(b,o): return struct.unpack_from("<I",b,o)[0]
def u64(b,o): return struct.unpack_from("<Q",b,o)[0]

class Image:
    def __init__(self, f):
        self.f=f; self.size=os.fstat(f.fileno()).st_size; self.metadata_bytes=0
    def read(self, off, n):
        need(0<=off<=self.size and 0<=n<=self.size-off,"metadata outside image")
        self.metadata_bytes+=n
        need(self.metadata_bytes<=MAX_METADATA,"metadata read budget exceeded")
        self.f.seek(off); b=self.f.read(n)
        need(len(b)==n,"truncated metadata")
        return b

def crc(b): return zlib.crc32(b)&0xffffffff
def apfs_checksum(b):
    # Apple APFS Reference Fletcher-64: check words are processed last.
    if len(b)%4 or b[:8] in (bytes(8),b"\xff"*8): return False
    a=c=0
    for (w,) in struct.iter_unpack("<I",b[8:]+b[:8]):
        a=(a+w)%0xffffffff; c=(c+a)%0xffffffff
    return a==c==0

def gpt_header(im,lba,sector):
    b=im.read(lba*sector,sector)
    need(b[:8]==b"EFI PART","GPT signature missing")
    rev,size,stored,reserved=struct.unpack_from("<IIII",b,8)
    need(rev==0x10000 and 92<=size<=sector and reserved==0,"unsupported GPT header")
    head=bytearray(b[:size]);head[16:20]=bytes(4)
    need(crc(head)==stored,"GPT header CRC mismatch")
    cur,alt,first,last=struct.unpack_from("<QQQQ",b,24)
    table,count,entrysize,array_crc=struct.unpack_from("<QIII",b,72)
    end=im.size//sector-1
    need(cur==lba and alt in (1,end) and alt!=cur and 2<=first<=last<end,"GPT LBA bounds")
    need(1<=count<=MAX_GPT_ENTRIES and entrysize>=128 and entrysize<=1024 and entrysize%8==0,"GPT entry geometry")
    sectors=(count*entrysize+sector-1)//sector
    need(2<=table and table+sectors<=end and
         (table+sectors<=first if cur==1 else table>last),"GPT partition table overlaps usable region")
    data=im.read(table*sector,count*entrysize)
    need(crc(data)==array_crc,"GPT partition table CRC mismatch")
    return (alt,first,last,b[56:72],count,entrysize,data)

def gpt(im,sector):
    need(im.size%sector==0 and im.size>=sector*6,"invalid raw disk geometry")
    mbr=im.read(0,512)
    need(mbr[510:512]==b"\x55\xaa" and
         sum(mbr[446+i*16+4]==0xee for i in range(4))==1 and
         all(mbr[446+i*16+4] in (0,0xee) for i in range(4)),
         "not a protective GPT MBR")
    protective=[mbr[446+i*16:462+i*16] for i in range(4) if mbr[446+i*16+4]==0xee][0]
    need(struct.unpack_from("<II",protective,8)==(1,min(im.size//sector-1,0xffffffff)),
         "protective MBR extent mismatch")
    primary=gpt_header(im,1,sector)
    backup=gpt_header(im,im.size//sector-1,sector)
    need(primary[0]==im.size//sector-1 and backup[0]==1 and primary[1:]==backup[1:],
         "primary/backup GPT disagree")
    _,first,last,_,count,entrysize,data=primary
    parts=[]; unique_ids=set()
    for i in range(count):
        e=data[i*entrysize:(i+1)*entrysize]
        if e[:16]==bytes(16): continue
        unique=e[16:32]
        need(unique!=bytes(16) and unique not in unique_ids,"invalid or duplicate GPT partition identifier")
        unique_ids.add(unique)
        a,b=struct.unpack_from("<QQ",e,32)
        need(first<=a<=b<=last,"GPT partition outside usable region")
        parts.append((a,b,i+1,e[:16]==APFS_GPT))
    parts.sort()
    need(all(x[1]<y[0] for x,y in zip(parts,parts[1:])),"GPT partitions overlap")
    return [(idx,a*sector,(b-a+1)*sector) for a,b,idx,apfs in parts if apfs]

class Container:
    def __init__(self,im,base,length):
        self.im=im;self.base=base;self.length=length
        head=im.read(base,40)
        need(head[32:36]==b"NXSB","APFS NXSB magic missing")
        self.bs=u32(head,36)
        need(self.bs in (4096,8192,16384,32768,65536),"unsupported APFS block size")
        self.count=length//self.bs
        self.cache={}
        first=self.block(0)
        need(apfs_checksum(first),"APFS block-zero checksum mismatch")
        self.count=u64(first,40)
        need(1<=self.count<=length//self.bs,"APFS container outside supplied extent")
        need(self.nx_geometry(first),"invalid APFS block-zero superblock")
        self.original=first
    def block(self,p):
        need(0<=p<self.count,"APFS metadata block outside container")
        if p not in self.cache:
            self.cache[p]=self.im.read(self.base+p*self.bs,self.bs)
        return self.cache[p]
    def obj(self,p,kind,subtype=None):
        b=self.block(p)
        need(apfs_checksum(b),"APFS object checksum mismatch")
        typ=u32(b,24)
        need((typ&0xffff)==kind and not typ&0x38000000,"unsupported APFS object type/flags")
        if subtype is not None: need((u32(b,28)&0xffff)==subtype,"unexpected APFS object subtype")
        return b
    def nx_geometry(self,b):
        return (b[32:36]==b"NXSB" and u32(b,36)==self.bs and u64(b,40)==self.count
                and u32(b,24)==0x80000001 and u64(b,8)==1 and u64(b,16)>0
                and (u64(b,64)&~3)==0)
    def select_nx(self):
        b=self.original; n=u32(b,104); p=u64(b,112)
        need(0<n<=MAX_CHECKPOINTS and 0<p<self.count and n<=self.count-p,
             "unsupported or out-of-bounds checkpoint descriptor area")
        best=b; observed=False
        for i in range(p,p+n):
            candidate=self.block(i)
            if candidate[32:36]!=b"NXSB" or not apfs_checksum(candidate): continue
            need(self.nx_geometry(candidate) and candidate[72:88]==b[72:88] and
                 u32(candidate,104)==n and u64(candidate,112)==p,"conflicting checkpoint geometry")
            xid=u64(candidate,16)
            if xid>u64(best,16) or (xid==u64(best,16) and not observed):
                best=candidate;observed=True
            elif xid==u64(best,16) and observed:
                need(candidate==best,"conflicting same-transaction checkpoint superblocks")
        return best,("checkpoint_descriptor" if observed else "block_zero_copy")
    def lookup(self,root,oid,xid):
        p=root; visited=set(); prev_level=None; lower=None; upper=None
        for depth in range(MAX_DEPTH):
            need(p not in visited,"object map cycle");visited.add(p)
            b=self.obj(p,2 if depth==0 else 3,11)
            need(u64(b,8)==p and u64(b,16)<=xid and u32(b,24)==(0x40000002 if depth==0 else 0x40000003),
                 "invalid physical object map node")
            flags,level,count,off,toc=struct.unpack_from("<HHIHH",b,32)
            need(flags==(5 if depth==0 else 4)+(2 if level==0 else 0)
                 and (prev_level is None or level==prev_level-1)
                 and level<MAX_DEPTH and off==0 and 0<count<=toc//4,
                 "unsupported object map B-tree node")
            keybase=56+toc; valbase=self.bs-(40 if depth==0 else 0)
            need(keybase<valbase,"invalid object map node layout")
            if depth==0:
                treeflags,nodesize,keysize,valsize=struct.unpack_from("<IIII",b,valbase)
                need(treeflags&0x10 and not treeflags&~0x53 and
                     (nodesize,keysize,valsize)==(self.bs,16,16),"unsupported object map tree footer")
            keys=[]; vals=[]; intervals=[]
            width=16 if level==0 else 8
            for i in range(count):
                ko,vo=struct.unpack_from("<HH",b,56+i*4)
                k=keybase+ko;v=valbase-vo
                need(vo!=0xffff and keybase<=k<=valbase-16 and keybase<=v<=valbase-width,
                     "object map entry outside node")
                keys.append(struct.unpack_from("<QQ",b,k)); vals.append(b[v:v+width])
                intervals.extend(((k,k+16),(v,v+width)))
            intervals.sort()
            need(all(a[1]<=b[0] for a,b in zip(intervals,intervals[1:])) and
                 all(a<b for a,b in zip(keys,keys[1:])),"overlapping or unordered object map entries")
            need((lower is None or keys[0]==lower) and
                 (upper is None or keys[-1]<upper),"invalid object map child key range")
            i=bisect.bisect_right(keys,(oid,xid))-1
            need(i>=0,"volume OID not in object map")
            if level:
                lower=keys[i]
                if i+1<len(keys): upper=keys[i+1]
                p=u64(vals[i],0);prev_level=level
            else:
                need(keys[i][0]==oid,"volume OID not in object map")
                v=vals[i];flags,size,pa=struct.unpack("<IIQ",v)
                need(flags==0 and size==self.bs,"unsupported deleted/encrypted/nonstandard volume mapping")
                return pa,keys[i][1]
        raise ValueError("object map depth exceeded")
    def inspect(self):
        nx,source=self.select_nx();xid=u64(nx,16);om=u64(nx,160)
        block=self.obj(om,11)
        need(u32(block,24)==0x4000000b and u64(block,8)==om and u64(block,16)<=xid
             and u32(block,40)==0x40000002,"unsupported container object map")
        root=u64(block,48)
        maxfs=u32(nx,180)
        need(0<maxfs<=MAX_VOLUMES,"unsupported APFS volume count")
        ids=[u64(nx,184+i*8) for i in range(MAX_VOLUMES)]
        need(all(o==0 for o in ids[maxfs:]) and len(set(o for o in ids if o))==sum(bool(o) for o in ids),
             "invalid APFS volume list")
        vols=[];groups={};errors=[]
        for index,oid in enumerate(ids[:maxfs]):
            if not oid: continue
            try:
                pa,mapped_xid=self.lookup(root,oid,xid)
                b=self.obj(pa,13)
                need(u32(b,24)==13 and u64(b,8)==oid and u64(b,16)==mapped_xid and
                     b[32:36]==b"APSB" and u32(b,36)==index,"volume superblock identity mismatch")
                role=u16(b,964);group=b[1008:1024]
                if group!=bytes(16): groups.setdefault(group,set()).add(role)
                vols.append({"role":ROLE.get(role,"unrecognized"),"role_code":role,
                    "declares_sealed_volume_feature":bool(u64(b,56)&0x20),
                    "declares_incomplete_restore_feature":bool(u64(b,56)&0x10),
                    "declares_unencrypted_volume_flag":(u64(b,264)&3)==1})
            except ValueError as exc:
                errors.append(str(exc))
        roles={v["role"] for v in vols}
        return {"container_block_size":self.bs,"container_block_count":self.count,
                "checkpoint_transaction":xid,"superblock_source":source,"checkpoint_consistency_verified":False,
                "volume_superblock_roles":vols,"listed_volume_count":sum(bool(o) for o in ids),
                "all_listed_volume_superblocks_read":not errors,"volume_metadata_errors":errors,
                "system_data_preboot_roles_present":{"system","data","preboot"}<=roles,
                "system_data_shared_nonzero_group_metadata":any({1,64}<=v for v in groups.values()),
                "filesystem_integrity_verified":False}

def inspect(im,sector):
    result={"installed_system_disk_verified":False,"signed_system_seal_verified":False,
            "authorized_boot_verified":False,"cryptex_installation_verified":False,
            "normal_ios_boot_verified":False,"media_attachment_performed":False,
            "scope":"Raw geometry and checksummed metadata only. No filesystem contents, keys, seals, restore authorization or guest boot verified."}
    head=im.read(0,min(512,im.size))
    if head.startswith((b"PK\x03\x04",b"PK\x05\x06",b"PK\x07\x08")):
        return dict(result,carrier="zip_archive_not_raw_disk")
    if im.size>=512 and im.read(im.size-512,4)==b"koly":
        return dict(result,carrier="udif_dmg_not_raw_disk")
    if head[32:36]==b"NXSB":
        return dict(result,carrier="raw_apfs_container_only",containers=[Container(im,0,im.size).inspect()])
    if im.size>=sector+8 and im.read(sector,8)==b"EFI PART":
        containers=[]
        for idx,base,length in gpt(im,sector):
            containers.append(dict(Container(im,base,length).inspect(),gpt_partition_index=idx))
        return dict(result,carrier="raw_gpt_disk",gpt_primary_backup_crc_verified=True,containers=containers)
    raise ValueError("unsupported input carrier; raw APFS/GPT, ZIP or UDIF DMG expected")

def inspect_verified(path,expected,sector):
    need(re.fullmatch(r"[0-9a-fA-F]{64}",expected) is not None,"expected SHA256 must be 64 hex digits")
    flags=os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0)|getattr(os,"O_BINARY",0)
    fd=os.open(path,flags)
    with os.fdopen(fd,"rb") as f:
        before=os.fstat(f.fileno());need(stat.S_ISREG(before.st_mode) and 0<before.st_size<=MAX_DISK,"regular image file required, max 512 GiB")
        need(not path.is_symlink(),"symlink input rejected")
        digest=hashlib.sha256()
        for chunk in iter(lambda:f.read(1024*1024),b""):digest.update(chunk)
        need(digest.hexdigest()==expected.lower(),"input SHA256 mismatch")
        im=Image(f);result=inspect(im,sector);after=os.fstat(f.fileno())
        attrs=("st_dev","st_ino","st_size","st_mtime_ns","st_ctime_ns")
        need(all(getattr(before,k)==getattr(after,k) for k in attrs),"input changed during inspection")
        return dict(result,input_sha256=digest.hexdigest(),whole_image_sha256_verified=True,input_size=im.size,
                    metadata_bytes_read=im.metadata_bytes,logical_sector_size=sector)

def write_report(path,result):
    data=(json.dumps(result,indent=2,sort_keys=True)+"\n").encode()
    need(len(data)<=256*1024,"metadata report too large")
    tmp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".asterion-raw-",delete=False) as f:
            tmp=Path(f.name);f.write(data);f.flush();os.fsync(f.fileno())
        os.link(tmp,path)
    finally:
        if tmp is not None:tmp.unlink()

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("image",type=Path,help="existing user-authorized image file, never a physical drive")
    p.add_argument("--sha256",required=True,help="independent expected SHA256 of complete input")
    p.add_argument("--logical-sector-size",type=int,choices=(512,4096),default=512)
    p.add_argument("--output",type=Path,required=True,help="fresh metadata JSON")
    p.add_argument("--authorized-input",action="store_true",required=True,
                   help="confirm you are authorized to inspect this existing input; not proof of signed boot authorization")
    a=p.parse_args()
    try:
        need(not a.output.exists() and not a.output.is_symlink(),"output exists")
        result=inspect_verified(a.image,a.sha256,a.logical_sector_size)
        write_report(a.output,result);print(result["carrier"]);return 0
    except (OSError,ValueError,struct.error) as exc:
        print(f"D22 raw media: {exc}",file=sys.stderr);return 1
if __name__=="__main__":raise SystemExit(main())
