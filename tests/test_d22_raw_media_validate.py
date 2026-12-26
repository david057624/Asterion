import hashlib
import importlib.util
import io
import json
import pathlib
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

P=pathlib.Path(__file__).resolve().parents[1]/"tools/d22-raw-media-validate.py"
S=importlib.util.spec_from_file_location("raw",P); M=importlib.util.module_from_spec(S); S.loader.exec_module(M)
BS=4096
def setv(b,off,fmt,*v):struct.pack_into("<"+fmt,b,off,*v)
def seal(b):
    b[:8]=bytes(8);a=c=0;mod=0xffffffff
    for (n,) in struct.iter_unpack("<I",b[8:]):
        a=(a+n)%mod;c=(c+a)%mod
    v=(-a-c)%mod;w=(-a-v)%mod
    setv(b,0,"II",v,w);assert M.apfs_checksum(b);return bytes(b)
def obj(oid,xid,typ,sub=0):
    b=bytearray(BS);setv(b,8,"QQII",oid,xid,typ,sub);return b
def nx(xid=7):
    b=obj(1,xid,0x80000001);b[32:36]=b"NXSB";setv(b,36,"IQQQQ",BS,16,0,0,2);b[72:88]=b"A"*16
    setv(b,104,"IIQQ",2,1,1,3);setv(b,160,"Q",4);setv(b,180,"I",3)
    setv(b,184,"QQQ",100,200,300);return seal(b)
def omap():
    b=obj(4,7,0x4000000b);setv(b,40,"I",0x40000002);setv(b,48,"Q",5);return seal(b)
def node(physical,level,root,entries):
    b=obj(physical,7,0x40000002 if root else 0x40000003,11)
    flags=4+(1 if root else 0)+(2 if level==0 else 0);toc=4*len(entries);kb=56+toc;vb=BS-(40 if root else 0)
    setv(b,32,"HHIHH",flags,level,len(entries),0,toc)
    for i,(oid,xid,value) in enumerate(entries):
        ko=i*16;vo=(i+1)*len(value);setv(b,56+i*4,"HH",ko,vo);setv(b,kb+ko,"QQ",oid,xid);b[vb-vo:vb-vo+len(value)]=value
    if root:setv(b,vb,"IIII",0x10,BS,16,16)
    return seal(b)
def vol(oid,index,role):
    b=obj(oid,7,13);b[32:36]=b"APSB";setv(b,36,"I",index);setv(b,56,"Q",0x20 if role==1 else 0);setv(b,264,"Q",1)
    setv(b,964,"H",role);b[1008:1024]=b"G"*16 if role in (1,64) else bytes(16);return seal(b)
def fixture(internal=False):
    blocks=[bytes(BS) for _ in range(16)];blocks[0]=nx(6);blocks[1]=nx()
    blocks[4]=omap()
    entries=[(100+i*100,7,struct.pack("<IIQ",0,BS,8+i)) for i in range(3)]
    if internal:
        blocks[5]=node(5,1,True,[(100,7,struct.pack("<Q",6)),(300,7,struct.pack("<Q",7))])
        blocks[6]=node(6,0,False,entries[:2]);blocks[7]=node(7,0,False,entries[2:])
    else:blocks[5]=node(5,0,True,entries)
    for i,r in enumerate((1,64,16)):blocks[8+i]=vol((i+1)*100,i,r)
    return b"".join(blocks)
def gpt(apfs):
    sec=512;count=128;size=128;arr=bytearray(count*size);first=34;endpart=first+len(apfs)//sec-1;total=endpart+35
    arr[:16]=M.APFS_GPT;arr[16:32]=b"P"*16;setv(arr,32,"QQ",first,endpart)
    crc=zlib.crc32(arr)&0xffffffff
    def header(cur,alt,table):
        b=bytearray(sec);b[:8]=b"EFI PART";setv(b,8,"IIII",0x10000,92,0,0)
        setv(b,24,"QQQQ",cur,alt,first,endpart);b[56:72]=b"D"*16
        setv(b,72,"QIII",table,count,size,crc);setv(b,16,"I",zlib.crc32(b[:92])&0xffffffff);return b
    b=bytearray(total*sec);b[510:512]=b"\x55\xaa";b[450]=0xee;setv(b,454,"II",1,total-1)
    b[sec:2*sec]=header(1,total-1,2);b[2*sec:34*sec]=arr
    b[first*sec:(endpart+1)*sec]=apfs;back=total-33
    b[back*sec:(total-1)*sec]=arr;b[(total-1)*sec:]=header(total-1,1,back)
    return b
class Test(unittest.TestCase):
    def check(self,data,sector=512):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"disk";p.write_bytes(data);sha=hashlib.sha256(data).hexdigest()
            r=M.inspect_verified(p,sha,sector);self.assertEqual(p.read_bytes(),data)
            for key in ("installed_system_disk_verified","signed_system_seal_verified","authorized_boot_verified","cryptex_installation_verified","normal_ios_boot_verified","media_attachment_performed"):
                self.assertIs(r[key],False)
            return r
    def test_raw_roles_leaf_and_internal(self):
        for internal in (False,True):
            r=self.check(fixture(internal));self.assertEqual(r["carrier"],"raw_apfs_container_only")
            v=r["containers"][0];self.assertTrue(v["all_listed_volume_superblocks_read"],v)
            self.assertEqual(v["checkpoint_transaction"],7)
            self.assertTrue(v["system_data_preboot_roles_present"]);self.assertTrue(v["system_data_shared_nonzero_group_metadata"])
            self.assertEqual([x["role"] for x in v["volume_superblock_roles"]],["system","data","preboot"])
    def test_same_xid_block_zero_copy(self):
        b=bytearray(fixture());first=bytearray(nx());setv(first,984,"Q",1);b[:BS]=seal(first)
        v=self.check(b)["containers"][0]
        self.assertEqual(v["checkpoint_transaction"],7);self.assertEqual(v["superblock_source"],"checkpoint_descriptor")
        self.assertTrue(v["all_listed_volume_superblocks_read"])
    def test_conflicting_actual_checkpoint_copies(self):
        b=bytearray(fixture());other=bytearray(nx());setv(other,984,"Q",1);b[2*BS:3*BS]=seal(other)
        with self.assertRaisesRegex(ValueError,"conflicting same-transaction checkpoint"):self.check(b)
    def test_gpt(self):
        r=self.check(gpt(fixture()));self.assertEqual(r["carrier"],"raw_gpt_disk");self.assertTrue(r["gpt_primary_backup_crc_verified"])
        self.assertEqual(r["containers"][0]["gpt_partition_index"],1)
    def test_archive_dmg(self):
        self.assertEqual(self.check(b"PK\x03\x04"+bytes(600))["carrier"],"zip_archive_not_raw_disk")
        self.assertEqual(self.check(bytes(512)+b"koly"+bytes(508))["carrier"],"udif_dmg_not_raw_disk")
    def test_bad_checksum(self):
        b=bytearray(fixture());b[40]^=1
        with self.assertRaisesRegex(ValueError,"checksum"): self.check(b)
    def test_bad_volume(self):
        b=bytearray(fixture());b[8*BS+80]^=1
        r=self.check(b);v=r["containers"][0];self.assertFalse(v["all_listed_volume_superblocks_read"])
        self.assertFalse(v["system_data_preboot_roles_present"])
    def test_bad_backup_crc(self):
        b=gpt(fixture());b[-512+16]^=1
        with self.assertRaisesRegex(ValueError,"CRC"): self.check(b)
    def test_bad_mbr_extent(self):
        b=gpt(fixture());setv(b,454,"I",2)
        with self.assertRaisesRegex(ValueError,"MBR extent"): self.check(b)
    def test_encrypted_mapping(self):
        b=bytearray(fixture());entries=[(100+i*100,7,struct.pack("<IIQ",4 if i==0 else 0,BS,8+i)) for i in range(3)]
        b[5*BS:6*BS]=node(5,0,True,entries)
        r=self.check(b);v=r["containers"][0]
        self.assertFalse(v["all_listed_volume_superblocks_read"]);self.assertFalse(v["system_data_preboot_roles_present"])
        self.assertIn("encrypted",v["volume_metadata_errors"][0])
    def test_bad_child_range(self):
        b=bytearray(fixture(True))
        b[6*BS:7*BS]=node(6,0,False,[(101,7,struct.pack("<IIQ",0,BS,8)),(200,7,struct.pack("<IIQ",0,BS,9))])
        r=self.check(b);v=r["containers"][0];self.assertFalse(v["all_listed_volume_superblocks_read"])
        self.assertIn("child key range",v["volume_metadata_errors"][0])
    def test_wrong_hash_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"image";p.write_bytes(fixture());q=p.with_name("link");q.symlink_to(p)
            with self.assertRaisesRegex(ValueError,"SHA256"):M.inspect_verified(p,"0"*64,512)
            with self.assertRaises((OSError,ValueError)):M.inspect_verified(q,hashlib.sha256(p.read_bytes()).hexdigest(),512)
    def test_cli_fresh_output(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/"disk";q=p.with_name("report.json");p.write_bytes(gpt(fixture()));sha=hashlib.sha256(p.read_bytes()).hexdigest()
            cmd=[sys.executable,"-B",str(P),str(p),"--sha256",sha,"--output",str(q),"--authorized-input"]
            result=subprocess.run(cmd,capture_output=True);self.assertEqual(result.returncode,0,result.stderr)
            data=q.read_bytes();self.assertEqual(json.loads(data)["carrier"],"raw_gpt_disk")
            self.assertEqual(subprocess.run(cmd,capture_output=True).returncode,1);self.assertEqual(q.read_bytes(),data)
            self.assertEqual(subprocess.run(cmd[:-1],capture_output=True).returncode,2)
if __name__=="__main__":unittest.main()
