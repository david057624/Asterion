/* SPDX-License-Identifier: GPL-3.0-or-later */
#define _POSIX_C_SOURCE 200809L
#include "t8015-storage-core.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define RAM_BASE UINT64_C(0x800000000)
#define RAM_LEN (512u * 1024u)
#define DISK_LEN (256u * 1024u)
#define PAGE 4096u
#define ASQ (RAM_BASE + 0x0000u)
#define ACQ (RAM_BASE + 0x1000u)
#define IOSQ (RAM_BASE + 0x2000u)
#define IOCQ (RAM_BASE + 0x3000u)
#define IDENT (RAM_BASE + 0x4000u)
#define TX1 (RAM_BASE + 0x8000u)
#define RX1 (RAM_BASE + 0x9000u)
#define TX2 (RAM_BASE + 0xa000u)
#define TX3 (RAM_BASE + 0xb000u)
#define PRPLIST (RAM_BASE + 0xc000u)
#define DISALLOWED (RAM_BASE + 0x40000u)
#define MMIO UINT64_C(0x259cc0000)

struct Host {
    uint8_t ram[RAM_LEN];
    FILE *disk;
    bool irq[384];
    unsigned read_calls, write_calls, flush_calls, ram_read_calls, ram_write_calls;
    bool fail_disk;
};
struct Fixture {
    struct T8015Storage s;
    struct Host h;
    unsigned h_sq[2], h_cq[2];
    bool h_phase[2];
};
static bool ram_valid(void *o, uint64_t addr, size_t len, bool write)
{
    (void)o; (void)write;
    return addr >= RAM_BASE && addr - RAM_BASE < RAM_LEN &&
           len && len <= RAM_LEN - (addr - RAM_BASE);
}
static uint8_t *ram_at(struct Host *h, uint64_t addr, size_t len)
{
    assert(ram_valid(h, addr, len, true));
    return h->ram + (addr - RAM_BASE);
}
static bool ram_read(void *o, uint64_t addr, void *p, size_t len)
{
    struct Host *h = o;
    if (!ram_valid(o, addr, len, false)) return false;
    ++h->ram_read_calls;
    memcpy(p, ram_at(h, addr, len), len);
    return true;
}
static bool ram_write(void *o, uint64_t addr, const void *p, size_t len)
{
    struct Host *h = o;
    if (!ram_valid(o, addr, len, true)) return false;
    ++h->ram_write_calls;
    memcpy(ram_at(h, addr, len), p, len);
    return true;
}
static bool disk_read(void *o, uint64_t off, void *p, size_t len)
{
    struct Host *h = o;
    ++h->read_calls;
    return !h->fail_disk && off < DISK_LEN && len <= DISK_LEN - off &&
           fseeko(h->disk, (off_t)off, SEEK_SET) == 0 &&
           fread(p, 1, len, h->disk) == len;
}
static bool disk_write(void *o, uint64_t off, const void *p, size_t len)
{
    struct Host *h = o;
    ++h->write_calls;
    return !h->fail_disk && off < DISK_LEN && len <= DISK_LEN - off &&
           fseeko(h->disk, (off_t)off, SEEK_SET) == 0 &&
           fwrite(p, 1, len, h->disk) == len;
}
static bool disk_flush(void *o)
{
    struct Host *h = o;
    ++h->flush_calls;
    return !h->fail_disk && fflush(h->disk) == 0;
}
static void irq_level(void *o, unsigned irq, bool level)
{
    struct Host *h = o;
    assert(irq < sizeof(h->irq) / sizeof(h->irq[0]));
    h->irq[irq] = level;
}
static const struct T8015StorageOps ops = {
    ram_valid, ram_read, ram_write, disk_read, disk_write, disk_flush, irq_level
};
static void out(struct Fixture *f, enum T8015StorageRegion r, uint32_t off,
                unsigned size, uint64_t val)
{
    assert(t8015_storage_mmio_write(&f->s, r, off, size, val));
}
static uint64_t in(struct Fixture *f, enum T8015StorageRegion r, uint32_t off,
                   unsigned size)
{
    uint64_t v;
    assert(t8015_storage_mmio_read(&f->s, r, off, size, &v));
    return v;
}
static void reject_write(struct Fixture *f, enum T8015StorageRegion r,
                         uint32_t off, unsigned size, uint64_t val)
{
    assert(!t8015_storage_mmio_write(&f->s, r, off, size, val));
}
static void reject_read(struct Fixture *f, enum T8015StorageRegion r,
                        uint32_t off, unsigned size)
{
    uint64_t v;
    assert(!t8015_storage_mmio_read(&f->s, r, off, size, &v));
}
static void put16(uint8_t *p, unsigned v) { p[0]=(uint8_t)v; p[1]=(uint8_t)(v>>8); }
static void put32(uint8_t *p, uint32_t v) { put16(p,v); put16(p+2,v>>16); }
static void put64(uint8_t *p, uint64_t v) { put32(p,(uint32_t)v); put32(p+4,(uint32_t)(v>>32)); }
static uint16_t le16(const uint8_t *p) { return (uint16_t)(p[0] | (unsigned)p[1]<<8); }
static uint32_t le32(const uint8_t *p) { return (uint32_t)le16(p) | (uint32_t)le16(p+2)<<16; }
static uint64_t le64(const uint8_t *p) { return (uint64_t)le32(p) | (uint64_t)le32(p+4)<<32; }
static void allow(struct Fixture *f, unsigned slot, uint64_t base, size_t len, unsigned flags)
{
    assert(!(base & (PAGE-1u)) && !(len & (PAGE-1u)) && slot<16);
    out(f,T8015_STORAGE_SART,0x40+4u*slot,4,base>>12);
    out(f,T8015_STORAGE_SART,4u*slot,4,((uint64_t)flags<<24) | (len>>12));
}
static void setup(struct Fixture *f, bool read_only)
{
    static const uint8_t initial[PAGE] = {0};
    memset(f, 0, sizeof(*f));
    f->h.disk = tmpfile();
    assert(f->h.disk);
    for (unsigned i=0;i<DISK_LEN/PAGE;++i) {
        assert(fwrite(initial, 1, PAGE, f->h.disk) == PAGE);
    }
    assert(fflush(f->h.disk) == 0);
    assert(t8015_storage_init(&f->s,&ops,&f->h,DISK_LEN,12,read_only));
    f->h_phase[0]=f->h_phase[1]=true;
}
static void finish(struct Fixture *f) { assert(fclose(f->h.disk)==0); }
static void fill_pattern(uint8_t *d, size_t len, unsigned salt)
{
    for (size_t i=0;i<len;++i) d[i]=(uint8_t)(i*29u+(i>>4)+salt);
}
static void start_nvme(struct Fixture *f)
{
    allow(f,0,RAM_BASE,0x20000,15);
    /* Guest cannot set service readiness by poking RUN; boot status never
     * claims firmware boot success in this transport-only milestone. */
    out(f,T8015_STORAGE_COPROC,0x44,4,0x10);
    assert(in(f,T8015_STORAGE_COPROC,0x44,4)==0x10);
    assert(in(f,T8015_STORAGE_NVME,0x1300,4)==0);
    out(f,T8015_STORAGE_NVME,0x24,4,0x10001);
    out(f,T8015_STORAGE_NVME,0x28,4,(uint32_t)ASQ);
    out(f,T8015_STORAGE_NVME,0x2c,4,ASQ>>32);
    out(f,T8015_STORAGE_NVME,0x30,8,ACQ);
    assert(in(f,T8015_STORAGE_NVME,0x28,8)==ASQ);
    assert(in(f,T8015_STORAGE_NVME,0x30,8)==ACQ);
    reject_write(f,T8015_STORAGE_NVME,0x14,4,0x00460001);
    assert((in(f,T8015_STORAGE_NVME,0x1c,4)&3u)==2u);
    out(f,T8015_STORAGE_NVME,0x14,4,0);
    t8015_storage_set_data_path_ready(&f->s,true);
    assert(in(f,T8015_STORAGE_NVME,0x1300,4)==0);
    out(f,T8015_STORAGE_NVME,0x14,4,0x00460001);
    assert(in(f,T8015_STORAGE_NVME,0x1c,4)==1);
    assert((in(f,T8015_STORAGE_NVME,0,8)&0xffffu)==15u);
    reject_write(f,T8015_STORAGE_NVME,0x24,4,0xffffffff);
}
static unsigned queue_depth(unsigned id) { return id?4u:2u; }
static uint64_t sqbase(unsigned id) { return id?IOSQ:ASQ; }
static uint64_t cqbase(unsigned id) { return id?IOCQ:ACQ; }
static void submit(struct Fixture *f,unsigned id,const uint8_t cmd[64])
{
    unsigned stride=id?128u:64u;
    memcpy(ram_at(&f->h,sqbase(id)+f->h_sq[id]*stride,64),cmd,64);
    f->h_sq[id]=(f->h_sq[id]+1u)%queue_depth(id);
    out(f,T8015_STORAGE_NVME,id?0x1008:0x1000,4,f->h_sq[id]);
}
static unsigned reap(struct Fixture *f,unsigned id,unsigned cid)
{
    const uint8_t *p=ram_at(&f->h,cqbase(id)+f->h_cq[id]*16u,16);
    unsigned status=le16(p+14);
    assert((status&1u)==(unsigned)f->h_phase[id]);
    assert(le16(p+12)==cid && le16(p+10)==id);
    assert(le16(p+8)<queue_depth(id));
    if(++f->h_cq[id]==queue_depth(id)) { f->h_cq[id]=0; f->h_phase[id]=!f->h_phase[id]; }
    out(f,T8015_STORAGE_NVME,id?0x100c:0x1004,4,f->h_cq[id]);
    return status>>1;
}
static void cmd_init(uint8_t cmd[64],uint8_t opcode,unsigned cid,uint32_t nsid)
{
    memset(cmd,0,64);cmd[0]=opcode;put16(cmd+2,cid);put32(cmd+4,nsid);
}
static unsigned command(struct Fixture *f,unsigned id,uint8_t cmd[64])
{
    submit(f,id,cmd);
    assert(f->h.irq[270]);
    unsigned status=reap(f,id,le16(cmd+2));
    assert(!f->h.irq[270]);
    return status;
}
static void create_io(struct Fixture *f)
{
    uint8_t cmd[64];
    cmd_init(cmd,0x05,20,0);put64(cmd+24,IOCQ);put32(cmd+40,0x00030001);put32(cmd+44,3);
    assert(command(f,0,cmd)==0);
    cmd_init(cmd,0x01,21,0);put64(cmd+24,IOSQ);put32(cmd+40,0x00030001);put32(cmd+44,0x10001);
    assert(command(f,0,cmd)==0);
}
static void rw_cmd(uint8_t c[64],unsigned op,unsigned cid,uint64_t lba,unsigned nlb,
                   uint64_t prp1,uint64_t prp2)
{
    cmd_init(c,(uint8_t)op,cid,1);
    put64(c+24,prp1);put64(c+32,prp2);put64(c+40,lba);put32(c+48,nlb-1u);
}

static void test_mailbox_sart(void)
{
    static struct Fixture f;
    struct T8015StorageMsg m;
    setup(&f,false);
    assert(f.h.irq[265]&&!f.h.irq[266]&&f.h.irq[267]&&!f.h.irq[268]);
    assert(in(&f,T8015_STORAGE_MBOX,0x108,4)==(1u<<17));
    reject_write(&f,T8015_STORAGE_MBOX,0x808,8,3);
    for(unsigned i=0;i<16;i++){
        out(&f,T8015_STORAGE_MBOX,0x800,8,UINT64_C(0x123456789abcdef0)+i);
        out(&f,T8015_STORAGE_MBOX,0x808,8,23u+i);
    }
    assert(in(&f,T8015_STORAGE_MBOX,0x108,4)==(1u<<16));
    reject_write(&f,T8015_STORAGE_MBOX,0x800,8,17);
    assert(!f.h.irq[265]&&f.h.irq[266]&&f.h.irq[267]&&!f.h.irq[268]);
    assert(in(&f,T8015_STORAGE_MBOX,0x10c,4)==(1u<<17)); /* no fabricated response */
    for(unsigned i=0;i<16;i++){
        assert(t8015_storage_iop_pop(&f.s,&m));
        assert(m.word0==UINT64_C(0x123456789abcdef0)+i&&m.word1==23u+i);
    }
    assert(!t8015_storage_iop_pop(&f.s,&m));
    assert(f.h.irq[265]&&!f.h.irq[266]);
    assert(t8015_storage_iop_push(&f.s,(struct T8015StorageMsg){UINT64_C(0xcafef00dfeedbeef),31}));
    assert(!f.h.irq[267]&&f.h.irq[268]);
    assert(in(&f,T8015_STORAGE_MBOX,0x830,8)==UINT64_C(0xcafef00dfeedbeef));
    assert(in(&f,T8015_STORAGE_MBOX,0x830,8)==UINT64_C(0xcafef00dfeedbeef)); /* no pop yet */
    assert(in(&f,T8015_STORAGE_MBOX,0x838,8)==31);
    assert(f.h.irq[267]&&!f.h.irq[268]);
    reject_read(&f,T8015_STORAGE_MBOX,0x838,8);
    reject_write(&f,T8015_STORAGE_MBOX,0x830,8,1);

    assert(!t8015_storage_sart_allows(&f.s,RAM_BASE,1,true));
    allow(&f,0,RAM_BASE,PAGE,15);
    allow(&f,1,RAM_BASE+PAGE,PAGE,15);
    assert(in(&f,T8015_STORAGE_SART,0,4)==0x0f000001u);
    assert(in(&f,T8015_STORAGE_SART,0x40,4)==RAM_BASE>>12);
    assert(t8015_storage_sart_allows(&f.s,RAM_BASE+PAGE-4u,4u,false));
    assert(!t8015_storage_sart_allows(&f.s,RAM_BASE+PAGE-4u,8u,false)); /* no cross-entry */
    assert(!t8015_storage_sart_allows(&f.s,RAM_BASE,0,true));
    assert(!t8015_storage_sart_allows(&f.s,UINT64_MAX-1u,8,true));
    allow(&f,2,DISALLOWED,PAGE,1); /* unknown flag */
    assert(!t8015_storage_sart_allows(&f.s,DISALLOWED,1,true));
    allow(&f,3,MMIO,PAGE,15); /* SART alone cannot turn MMIO into RAM */
    assert(!t8015_storage_sart_allows(&f.s,MMIO,4,true));
    reject_write(&f,T8015_STORAGE_SART,0,4,0xf0000001u);
    reject_read(&f,T8015_STORAGE_SART,0x80,4);
    t8015_storage_reset(&f.s);
    assert(!t8015_storage_sart_allows(&f.s,RAM_BASE,4,true));
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==0);
    finish(&f);
    puts("T8015_STORAGE_SART_AND_MAILBOX_TESTED");
}

static void test_nvme_roundtrip(void)
{
    static struct Fixture f;
    uint8_t cmd[64], disk_sector[PAGE], expected[PAGE];
    setup(&f,false);
    start_nvme(&f);
    /* Two admin slots at 64-byte stride; identify controller then namespace. */
    cmd_init(cmd,0x06,1,0);put64(cmd+24,IDENT);put32(cmd+40,1);
    assert(command(&f,0,cmd)==0);
    assert(memcmp(ram_at(&f.h,IDENT+24,30),"Asterion virtual NVM transport",30)==0);
    assert(le32(ram_at(&f.h,IDENT+516,4))==1);
    assert(*ram_at(&f.h,IDENT+525,1)==1);
    cmd_init(cmd,0x06,2,1);put64(cmd+24,IDENT);put32(cmd+40,0);
    assert(command(&f,0,cmd)==0);
    assert(le64(ram_at(&f.h,IDENT,8))==DISK_LEN/PAGE);
    assert(*ram_at(&f.h,IDENT+130,1)==12);
    create_io(&f);
    /* I/O queue slot zero, write 1 APFS-sized logical block to real temp
     * disk then read it back through I/O slot one (128-byte stride). */
    fill_pattern(expected,PAGE,11);
    memcpy(ram_at(&f.h,TX1,PAGE),expected,PAGE);
    memset(ram_at(&f.h,IOSQ+64,64),0xee,64); /* poison padding */
    rw_cmd(cmd,1,30,7,1,TX1,0);put32(cmd+48,1u<<30); /* FUA */
    assert(command(&f,1,cmd)==0);
    assert(f.h.write_calls==1&&f.h.flush_calls==1);
    assert(fseeko(f.h.disk,7*PAGE,SEEK_SET)==0);
    assert(fread(disk_sector,1,PAGE,f.h.disk)==PAGE);
    assert(memcmp(disk_sector,expected,PAGE)==0);
    rw_cmd(cmd,2,31,7,1,RX1,0);
    assert(command(&f,1,cmd)==0);
    assert(f.h.read_calls==1);
    assert(memcmp(ram_at(&f.h,RX1,PAGE),expected,PAGE)==0);

    /* Multi-page PRP list, first fragment 2KiB then full-page and tail.
     * Two logical sectors = 8192 bytes across three physical segments. */
    fill_pattern(ram_at(&f.h,TX1+2048,2048),2048,2);
    fill_pattern(ram_at(&f.h,TX2,PAGE),PAGE,3);
    fill_pattern(ram_at(&f.h,TX3,2048),2048,4);
    put64(ram_at(&f.h,PRPLIST,16),TX2);put64(ram_at(&f.h,PRPLIST+8,8),TX3);
    rw_cmd(cmd,1,32,9,2,TX1+2048,PRPLIST);
    assert(command(&f,1,cmd)==0);
    /* Verify backing bytes, not just guest memory. */
    assert(fseeko(f.h.disk,9*PAGE,SEEK_SET)==0);
    assert(fread(disk_sector,1,2048,f.h.disk)==2048);
    assert(memcmp(disk_sector,ram_at(&f.h,TX1+2048,2048),2048)==0);
    assert(fread(disk_sector,1,PAGE,f.h.disk)==PAGE);
    assert(memcmp(disk_sector,ram_at(&f.h,TX2,PAGE),PAGE)==0);
    assert(fread(disk_sector,1,2048,f.h.disk)==2048);
    assert(memcmp(disk_sector,ram_at(&f.h,TX3,2048),2048)==0);
    rw_cmd(cmd,2,33,9,2,RX1,TX2); /* 2 direct pages */
    assert(command(&f,1,cmd)==0);
    assert(memcmp(ram_at(&f.h,RX1,2048),ram_at(&f.h,TX1+2048,2048),2048)==0);
    assert(memcmp(ram_at(&f.h,TX2+2048,2048),ram_at(&f.h,TX3,2048),2048)==0);

    /* CQ phase toggles after wrap. Invalid requests produce real error
     * completions and do not mutate the backing file. */
    unsigned writes=f.h.write_calls, reads=f.h.read_calls;
    rw_cmd(cmd,1,34,DISK_LEN/PAGE,1,TX1,0);
    assert(command(&f,1,cmd)==0x80&&f.h.write_calls==writes);
    rw_cmd(cmd,1,35,8,1,DISALLOWED,0);
    assert(command(&f,1,cmd)==0x04&&f.h.write_calls==writes);
    allow(&f,3,MMIO,PAGE,15);
    rw_cmd(cmd,2,36,8,1,MMIO,0);
    assert(command(&f,1,cmd)==0x04&&f.h.read_calls==reads);
    rw_cmd(cmd,1,37,8,1,IOSQ,0);
    assert(command(&f,1,cmd)==0x04&&f.h.write_calls==writes);
    put64(ram_at(&f.h,PRPLIST+8,8),DISALLOWED);
    rw_cmd(cmd,1,38,8,2,TX1+2048,PRPLIST);
    assert(command(&f,1,cmd)==0x04&&f.h.write_calls==writes);
    put64(ram_at(&f.h,PRPLIST+8,8),TX2); /* duplicate segment forbidden */
    rw_cmd(cmd,1,39,8,2,TX1+2048,PRPLIST);
    assert(command(&f,1,cmd)==0x04&&f.h.write_calls==writes);
    rw_cmd(cmd,2,40,8,1,RX1,0);
    f.h.fail_disk=true;
    assert(command(&f,1,cmd)==0x06); /* backend I/O failure not success */
    f.h.fail_disk=false;
    cmd_init(cmd,0xd8,41,0);
    assert(command(&f,0,cmd)==0x01); /* unimplemented vendor/firmware command */

    /* INTMS/INTMC level mask, pending completion remains while masked. */
    out(&f,T8015_STORAGE_NVME,0x0c,4,1);
    rw_cmd(cmd,2,42,7,1,RX1,0);submit(&f,1,cmd);
    assert(!f.h.irq[270]);
    out(&f,T8015_STORAGE_NVME,0x10,4,1);
    assert(f.h.irq[270]);
    assert(reap(&f,1,42)==0&&!f.h.irq[270]);
    reject_write(&f,T8015_STORAGE_NVME,0x100c,4,(f.h_cq[1]+1u)%4u);
    reject_write(&f,T8015_STORAGE_NVME,0x1008,4,4);

    /* Three pending completions use a full depth-four ring. Fourth SQ
     * remains pending until CQ head acknowledges space; no overwrite. */
    for(unsigned i=0;i<4;i++){
        rw_cmd(cmd,2,50+i,7,1,RX1,0);submit(&f,1,cmd);
    }
    assert(f.s.q[1].cq_pending==3u&&f.s.q[1].sq_head!=f.s.q[1].sq_tail);
    assert(f.h.irq[270]);
    for(unsigned i=0;i<4;i++) assert(reap(&f,1,50+i)==0);
    assert(f.s.q[1].cq_pending==0u&&f.s.q[1].sq_head==f.s.q[1].sq_tail&&!f.h.irq[270]);

    /* Disallow the live queue's SART region. Fatal queue DMA, no completion
     * and no disk read/write. Reset returns to not ready. */
    out(&f,T8015_STORAGE_SART,0,4,0);
    rw_cmd(cmd,2,61,7,1,RX1,0);
    memcpy(ram_at(&f.h,IOSQ+f.h_sq[1]*128u,64),cmd,64);
    f.h_sq[1]=(f.h_sq[1]+1u)%4u;
    reject_write(&f,T8015_STORAGE_NVME,0x1008,4,f.h_sq[1]);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)&2u);
    out(&f,T8015_STORAGE_NVME,0x14,4,0);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==0);
    finish(&f);
    puts("T8015_STORAGE_NVME_FILE_SECTOR_ROUNDTRIP_TESTED");
    puts("T8015_STORAGE_PRP_SART_BOUNDS_PHASE_IRQ_FAILURES_TESTED");
}
static void test_prp_lists(void)
{
    static struct Fixture f;
    uint8_t cmd[64], expected[2 * PAGE];
    /* A 256-byte pool allocation, and two entries exactly at page end. */
    const uint64_t pool = PRPLIST + 0x100;
    const uint64_t end = PRPLIST + PAGE - 16;
    const uint64_t next = PRPLIST + 3 * PAGE;
    setup(&f,false);
    start_nvme(&f);
    create_io(&f);
    fill_pattern(expected, sizeof(expected), 19);
    memcpy(ram_at(&f.h,TX1+2048,2048),expected,2048);
    memcpy(ram_at(&f.h,TX2,PAGE),expected+2048,PAGE);
    memcpy(ram_at(&f.h,TX3,2048),expected+6144,2048);
    put64(ram_at(&f.h,pool,8),TX2);
    put64(ram_at(&f.h,pool+8,8),TX3);
    rw_cmd(cmd,1,80,5,2,TX1+2048,pool);
    assert(command(&f,1,cmd)==0 && f.h.write_calls==1);
    put64(ram_at(&f.h,end,8),TX3);
    put64(ram_at(&f.h,end+8,8),TX2);
    rw_cmd(cmd,2,81,5,2,RX1+2048,end);
    assert(command(&f,1,cmd)==0);
    assert(!memcmp(ram_at(&f.h,RX1+2048,2048),expected,2048));
    assert(!memcmp(ram_at(&f.h,TX3,PAGE),expected+2048,PAGE));
    assert(!memcmp(ram_at(&f.h,TX2,2048),expected+6144,2048));

    /* A lone slot at the end holds only the link. The next list page
     * is non-contiguous. The unaligned first segment has four bytes. */
    put64(ram_at(&f.h,end+8,8),next);
    put64(ram_at(&f.h,next,8),TX2);
    put64(ram_at(&f.h,next+8,8),TX3);
    rw_cmd(cmd,2,82,5,2,RX1+PAGE-4,end+8);
    assert(command(&f,1,cmd)==0);
    assert(!memcmp(ram_at(&f.h,RX1+PAGE-4,4),expected,4));
    assert(!memcmp(ram_at(&f.h,TX2,PAGE),expected+4,PAGE));
    assert(!memcmp(ram_at(&f.h,TX3,PAGE-4),expected+PAGE+4,PAGE-4));

    /* A full 128 KiB transfer spans 33 segments. The first list contains
     * one data pointer followed by the link. Distinguish every page. */
    const uint64_t data = RAM_BASE + 0x10000;
    allow(&f,0,RAM_BASE,0x40000,15);
    put64(ram_at(&f.h,end,8),data);
    for (unsigned i=0;i<32;i++) {
        if (i) put64(ram_at(&f.h,next+(i-1u)*8u,8),data+i*PAGE);
        memset(ram_at(&f.h,data+i*PAGE,PAGE),(int)i+1,PAGE);
    }
    *ram_at(&f.h,TX1+PAGE-4,1)=0x5a;
    rw_cmd(cmd,1,83,32,32,TX1+PAGE-4,end);
    assert(command(&f,1,cmd)==0);
    memset(ram_at(&f.h,data,32*PAGE),0,32*PAGE);
    rw_cmd(cmd,2,84,32,32,RX1+PAGE-4,end);
    assert(command(&f,1,cmd)==0);
    assert(*ram_at(&f.h,RX1+PAGE-4,1)==0x5a);
    for (unsigned i=0;i<32;i++) {
        assert(*ram_at(&f.h,data+i*PAGE,1)==i+1);
    }
    assert(*ram_at(&f.h,data+32*PAGE-5,1)==32);
    assert(*ram_at(&f.h,data+32*PAGE-4,1)==0);

    /* Reject before disk I/O or payload DMA. Only CQEs may be written. */
    const unsigned writes=f.h.write_calls, reads=f.h.read_calls;
    const uint64_t bad_links[]={0, next+8, PRPLIST, IOSQ, DISALLOWED, MMIO};
    for (unsigned i=0;i<sizeof(bad_links)/sizeof(bad_links[0]);i++) {
        put64(ram_at(&f.h,end+8,8),bad_links[i]);
        rw_cmd(cmd,1,90+i,1,3,TX1+2048,end);
        assert(command(&f,1,cmd)==4);
    }
    put64(ram_at(&f.h,end+8,8),next);
    const uint64_t bad_data[]={0, TX3+8, next, data, IOCQ, DISALLOWED};
    for (unsigned i=0;i<sizeof(bad_data)/sizeof(bad_data[0]);i++) {
        unsigned before=f.h.ram_write_calls;
        put64(ram_at(&f.h,next+8,8),bad_data[i]);
        rw_cmd(cmd,2,100+i,1,3,TX1+2048,end);
        assert(command(&f,1,cmd)==4 && f.h.ram_write_calls==before+1);
    }
    put64(ram_at(&f.h,next,8),PRPLIST); /* full page overlaps first list */
    put64(ram_at(&f.h,next+8,8),TX3);
    rw_cmd(cmd,1,109,1,3,TX1+2048,end);
    assert(command(&f,1,cmd)==4);
    put64(ram_at(&f.h,pool+4,8),TX2);
    put64(ram_at(&f.h,pool+12,8),TX3);
    rw_cmd(cmd,1,110,1,2,TX1+2048,pool+4);
    assert(command(&f,1,cmd)==4);
    rw_cmd(cmd,1,111,1,1,TX1+2048,pool); /* direct PRP2 still page aligned */
    assert(command(&f,1,cmd)==4);
    assert(f.h.write_calls==writes && f.h.read_calls==reads);
    finish(&f);
    puts("T8015_STORAGE_OFFSET_AND_CHAINED_PRP_TESTED");
}

static void test_queue_deletion(void)
{
    static struct Fixture f;
    uint8_t cmd[64];
    setup(&f,false);
    start_nvme(&f);
    create_io(&f);
    rw_cmd(cmd,2,120,0,1,RX1,0);
    submit(&f,1,cmd);
    cmd_init(cmd,0x00,121,0);put32(cmd+40,1);
    submit(&f,0,cmd);
    assert(reap(&f,0,121)==0 && f.h.irq[270]);
    reject_write(&f,T8015_STORAGE_NVME,0x1008,4,1);
    reject_write(&f,T8015_STORAGE_NVME,0x100c,4,2);
    assert(reap(&f,1,120)==0 && !f.h.irq[270]);
    cmd_init(cmd,0x04,122,0);put32(cmd+40,1);
    assert(command(&f,0,cmd)==0);
    reject_write(&f,T8015_STORAGE_NVME,0x100c,4,0);
    assert(command(&f,0,cmd)==0x101); /* nonexistent CQ */

    f.h_sq[1]=f.h_cq[1]=0;
    f.h_phase[1]=true;
    memset(ram_at(&f.h,IOCQ,64),0,64);
    create_io(&f);
    assert(command(&f,0,cmd)==0x10c); /* SQ still attached */
    for (unsigned i=0;i<3;i++) {
        rw_cmd(cmd,2,130+i,0,1,RX1,0);
        submit(&f,1,cmd);
    }
    /* CQ full. The unprocessed write must be implicitly aborted, never
     * replayed when SQ deletion is followed by CQ acknowledgments. */
    rw_cmd(cmd,1,133,0,1,TX1,0);
    submit(&f,1,cmd);
    assert(f.s.q[1].sq_head!=f.s.q[1].sq_tail && !f.h.write_calls);
    cmd_init(cmd,0x00,134,0);put32(cmd+40,1);
    submit(&f,0,cmd);
    assert(reap(&f,0,134)==0);
    for (unsigned i=0;i<3;i++) {
        assert(f.h.irq[270] && reap(&f,1,130+i)==0);
    }
    assert(!f.h.irq[270] && !f.h.write_calls && f.h.read_calls==4);
    assert(command(&f,0,cmd)==0x101); /* nonexistent SQ */
    cmd_init(cmd,0x04,135,0);put32(cmd+40,1);
    assert(command(&f,0,cmd)==0);

    /* Explicitly deleting the detached CQ also retires its IRQ source. */
    f.h_sq[1]=f.h_cq[1]=0;
    f.h_phase[1]=true;
    memset(ram_at(&f.h,IOCQ,64),0,64);
    create_io(&f);
    rw_cmd(cmd,2,140,0,1,RX1,0);
    submit(&f,1,cmd);
    cmd_init(cmd,0x00,141,0);put32(cmd+40,1);
    submit(&f,0,cmd);
    assert(reap(&f,0,141)==0 && f.h.irq[270]);
    cmd_init(cmd,0x04,142,0);put32(cmd+40,1);
    assert(command(&f,0,cmd)==0);
    reject_write(&f,T8015_STORAGE_NVME,0x100c,4,1);
    finish(&f);
    puts("T8015_STORAGE_SQ_DELETE_CQ_DRAIN_TESTED");
}

static void test_read_only(void)
{
    static struct Fixture f;
    uint8_t cmd[64];
    setup(&f,true);
    start_nvme(&f);create_io(&f);
    rw_cmd(cmd,1,1,7,1,TX1,0);
    assert(command(&f,1,cmd)==0x20&&f.h.write_calls==0);
    rw_cmd(cmd,2,2,7,1,RX1,0);
    assert(command(&f,1,cmd)==0&&f.h.read_calls==1);
    finish(&f);
    puts("T8015_STORAGE_READ_ONLY_POLICY_TESTED");
}

static void test_max_queue_and_16k_pages(void)
{
    static struct Fixture f;
    uint8_t cmd[64];
    const uint64_t admin_sq=RAM_BASE, admin_cq=RAM_BASE+0x4000;
    const uint64_t io_sq=RAM_BASE+0x8000, io_cq=RAM_BASE+0xc000;
    const uint64_t prp0=RAM_BASE+0x13800, prp1=RAM_BASE+0x18000;
    setup(&f,false);
    allow(&f,0,RAM_BASE,0x20000,15);
    t8015_storage_set_data_path_ready(&f.s,true);
    out(&f,T8015_STORAGE_NVME,0x24,4,0x000f000f);
    out(&f,T8015_STORAGE_NVME,0x28,8,admin_sq);
    out(&f,T8015_STORAGE_NVME,0x30,8,admin_cq);
    out(&f,T8015_STORAGE_NVME,0x14,4,0x00460101); /* MPS=2, 16KiB */
    assert(f.s.page_shift==14 && f.s.q[0].sq_size==16 && f.s.q[0].cq_size==16);
    cmd_init(cmd,0x05,70,0);put64(cmd+24,io_cq);put32(cmd+40,0xf0001);put32(cmd+44,3);
    memcpy(ram_at(&f.h,admin_sq,64),cmd,64);
    out(&f,T8015_STORAGE_NVME,0x1000,4,1);
    assert(le16(ram_at(&f.h,admin_cq+14,2))==1);
    out(&f,T8015_STORAGE_NVME,0x1004,4,1);
    cmd_init(cmd,0x01,71,0);put64(cmd+24,io_sq);put32(cmd+40,0xf0001);put32(cmd+44,0x10001);
    memcpy(ram_at(&f.h,admin_sq+64,64),cmd,64);
    out(&f,T8015_STORAGE_NVME,0x1000,4,2);
    assert(le16(ram_at(&f.h,admin_cq+16+14,2))==1);
    out(&f,T8015_STORAGE_NVME,0x1004,4,2);
    assert(f.s.q[1].sq_size==16 && f.s.q[1].cq_size==16);
    fill_pattern(ram_at(&f.h,prp0,2048),2048,40);
    fill_pattern(ram_at(&f.h,prp1,2048),2048,41);
    rw_cmd(cmd,1,72,1,1,prp0,prp1);
    memcpy(ram_at(&f.h,io_sq,64),cmd,64);
    out(&f,T8015_STORAGE_NVME,0x1008,4,1);
    assert(le16(ram_at(&f.h,io_cq+14,2))==1);
    assert(le16(ram_at(&f.h,io_cq+12,2))==72);
    out(&f,T8015_STORAGE_NVME,0x100c,4,1);
    assert(f.h.write_calls==1);
    rw_cmd(cmd,1,73,1,1,prp0,prp1+PAGE); /* 4KiB aligned, not 16KiB */
    memcpy(ram_at(&f.h,io_sq+128,64),cmd,64);
    out(&f,T8015_STORAGE_NVME,0x1008,4,2);
    assert((le16(ram_at(&f.h,io_cq+16+14,2))>>1)==4 && f.h.write_calls==1);
    out(&f,T8015_STORAGE_NVME,0x100c,4,2);
    /* A list can cross a 4 KiB boundary without chaining at MPS=16 KiB. */
    const uint64_t list=RAM_BASE+0x14000+PAGE-8, tail=RAM_BASE+0x1c000;
    put64(ram_at(&f.h,list,8),prp1);
    put64(ram_at(&f.h,list+8,8),tail);
    *ram_at(&f.h,tail,1)=0xff;
    rw_cmd(cmd,2,74,8,5,prp0,list);
    memcpy(ram_at(&f.h,io_sq+256,64),cmd,64);
    out(&f,T8015_STORAGE_NVME,0x1008,4,3);
    assert(le16(ram_at(&f.h,io_cq+32+14,2))==1 && f.h.read_calls==1);
    assert(*ram_at(&f.h,tail,1)==0);
    out(&f,T8015_STORAGE_NVME,0x100c,4,3);
    reject_write(&f,T8015_STORAGE_NVME,0x1008,4,16);
    finish(&f);
    puts("T8015_STORAGE_16K_PAGES_AND_MAX_DEPTH_TESTED");
}

static void test_normal_shutdown(void)
{
    static struct Fixture f;
    uint8_t cmd[64], expected[PAGE], actual[PAGE];
    setup(&f,false);
    start_nvme(&f);
    create_io(&f);
    fill_pattern(expected,PAGE,55);
    memcpy(ram_at(&f.h,TX1,PAGE),expected,PAGE);
    rw_cmd(cmd,1,150,7,1,TX1,0);
    submit(&f,1,cmd);
    assert(f.h.write_calls==1 && f.h.flush_calls==0 && f.h.irq[270]);
    reject_write(&f,T8015_STORAGE_NVME,0x14,4,0x00468001); /* abrupt unsupported */
    out(&f,T8015_STORAGE_NVME,0x14,4,0x00464001);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==9 && f.h.flush_calls==1);
    assert(f.h.irq[270] && reap(&f,1,150)==0 && !f.h.irq[270]);
    out(&f,T8015_STORAGE_NVME,0x14,4,0x00464001); /* idempotent */
    assert(f.h.flush_calls==1);
    reject_write(&f,T8015_STORAGE_NVME,0x1008,4,2);
    reject_write(&f,T8015_STORAGE_NVME,0x14,4,0x00460001);
    assert(f.h.write_calls==1);
    assert(fseeko(f.h.disk,7*PAGE,SEEK_SET)==0);
    assert(fread(actual,1,PAGE,f.h.disk)==PAGE && !memcmp(expected,actual,PAGE));
    out(&f,T8015_STORAGE_NVME,0x14,4,0);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==0);
    out(&f,T8015_STORAGE_NVME,0x14,4,0x00460001);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==1);
    f.h.fail_disk=true;
    reject_write(&f,T8015_STORAGE_NVME,0x14,4,0x00464001);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==3 && f.h.flush_calls==2);
    reject_write(&f,T8015_STORAGE_NVME,0x14,4,0x00464001);
    assert(f.h.flush_calls==2);
    out(&f,T8015_STORAGE_NVME,0x14,4,0);
    finish(&f);

    setup(&f,false);
    start_nvme(&f);
    create_io(&f);
    for (unsigned i=0;i<4;i++) {
        rw_cmd(cmd,2,160+i,0,1,RX1,0);
        submit(&f,1,cmd);
    }
    assert(f.s.q[1].sq_head!=f.s.q[1].sq_tail);
    reject_write(&f,T8015_STORAGE_NVME,0x14,4,0x00464001);
    assert(f.h.flush_calls==0 && in(&f,T8015_STORAGE_NVME,0x1c,4)==1);
    for(unsigned i=0;i<4;i++) assert(reap(&f,1,160+i)==0);
    out(&f,T8015_STORAGE_NVME,0x14,4,0x00464001);
    assert(in(&f,T8015_STORAGE_NVME,0x1c,4)==9 && f.h.flush_calls==1);
    finish(&f);
    puts("T8015_STORAGE_NORMAL_SHUTDOWN_FLUSH_TESTED");
}

static void test_write_cache(void)
{
    static struct Fixture f;
    uint8_t cmd[64], expected[PAGE];
    setup(&f, false); start_nvme(&f); create_io(&f);
    cmd_init(cmd, 0x0a, 180, 0); put32(cmd+40, 6);
    submit(&f,0,cmd);
    assert(le32(ram_at(&f.h,ACQ+16*f.h_cq[0],4))==1 && reap(&f,0,180)==0);
    fill_pattern(expected,PAGE,77);
    memcpy(ram_at(&f.h,TX1,PAGE),expected,PAGE);
    rw_cmd(cmd,1,181,7,1,TX1,0); assert(command(&f,1,cmd)==0);
    assert(f.h.flush_calls==0);
    cmd_init(cmd,0x09,182,0); put32(cmd+40,6);
    f.h.fail_disk=true; assert(command(&f,0,cmd)==6);
    assert(f.s.write_cache_enabled && f.h.flush_calls==1);
    f.h.fail_disk=false; assert(command(&f,0,cmd)==0);
    assert(!f.s.write_cache_enabled && f.h.flush_calls==2);
    cmd_init(cmd,0x0a,183,0); put32(cmd+40,6);
    submit(&f,0,cmd);
    assert(le32(ram_at(&f.h,ACQ+16*f.h_cq[0],4))==0 && reap(&f,0,183)==0);
    rw_cmd(cmd,1,184,8,1,TX1,0); assert(command(&f,1,cmd)==0);
    assert(f.h.flush_calls==3);
    cmd_init(cmd,0x09,185,0); put32(cmd+40,6); put32(cmd+44,1);
    assert(command(&f,0,cmd)==0);
    rw_cmd(cmd,1,186,9,1,TX1,0); assert(command(&f,1,cmd)==0);
    assert(f.h.flush_calls==3);
    cmd_init(cmd,0x09,187,0); put32(cmd+40,0x80000006u);
    assert(command(&f,0,cmd)==2 && f.s.write_cache_enabled);
    out(&f,T8015_STORAGE_NVME,0x14,4,0);
    assert(f.s.write_cache_enabled);
    finish(&f);

    setup(&f,true); start_nvme(&f);
    cmd_init(cmd,0x06,188,0); put64(cmd+24,IDENT); put32(cmd+40,1);
    assert(command(&f,0,cmd)==0 && *ram_at(&f.h,IDENT+525,1)==0);
    cmd_init(cmd,0x09,189,0); put32(cmd+40,6); put32(cmd+44,1);
    assert(command(&f,0,cmd)==2 && !f.s.write_cache_enabled && f.h.flush_calls==0);
    finish(&f);
    puts("T8015_STORAGE_VOLATILE_WRITE_CACHE_TESTED");
}

int main(void)
{
    test_mailbox_sart();
    test_nvme_roundtrip();
    test_prp_lists();
    test_queue_deletion();
    test_read_only();
    test_normal_shutdown();
    test_write_cache();
    test_max_queue_and_16k_pages();
    return 0;
}
