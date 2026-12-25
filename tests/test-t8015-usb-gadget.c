/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "t8015-usb-gadget-core.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>
#define BASE UINT64_C(0x40000000)
#define RAM_SIZE 4096u
#define IRQ_BITS (DG_USBRST|DG_ENUMDONE|DG_IEPINT|DG_OEPINT)
typedef struct { uint8_t ram[RAM_SIZE]; unsigned calls; bool fail; } memory;
static bool dma(void *opaque,bool from_guest,uint64_t addr,uint8_t *bytes,size_t len)
{
    memory *m=opaque;
    assert(addr>=BASE && addr-BASE<=RAM_SIZE && len<=RAM_SIZE-(addr-BASE));
    m->calls++;
    if(m->fail)return false;
    if(from_guest)memcpy(bytes,m->ram+(size_t)(addr-BASE),len);
    else memcpy(m->ram+(size_t)(addr-BASE),bytes,len);
    return true;
}
static uint32_t readr(dg_fixture *s,uint32_t reg){uint32_t val=0;assert(dg_mmio_read(s,reg,&val));return val;}
static void wr(dg_fixture *s,uint32_t reg,uint32_t val){assert(dg_mmio_write(s,reg,val));}
static void epclear(dg_fixture *s,bool in,unsigned ep){wr(s,DG_EP_INT(in,ep),UINT32_MAX);}
static void arm(dg_fixture *s,bool in,unsigned ep,uint32_t addr,uint32_t size,uint32_t packets,uint32_t setup)
{
    wr(s,DG_EP_DMA(in,ep),addr);wr(s,DG_EP_SIZE(in,ep),size|DG_PKTCNT(packets)|DG_SUPCNT(setup));
    wr(s,DG_EP_CTL(in,ep),DG_EPACT|DG_EPENA|DG_CNAK|(ep?(DG_BULK|512u):0u));
}
static void configure(dg_fixture *s,memory *m)
{
    assert(dg_init(s,BASE,RAM_SIZE,dma,m));
    assert(dg_bus_reset(s)==DG_DISCONNECTED);
    dg_attach(s,true);assert(dg_bus_reset(s)==DG_DISCONNECTED);
    wr(s,DG_DCTL,0);assert(dg_enum_done(s)==DG_BAD_PACKET);wr(s,DG_GINTMSK,IRQ_BITS);
    assert(dg_bus_reset(s)==DG_ACK);assert(!dg_irq(s));
    wr(s,DG_GAHBCFG,DG_DMA_ENABLE|DG_IRQ_ENABLE);assert(dg_irq(s));
    assert(readr(s,DG_GINTSTS)==DG_USBRST);
    wr(s,DG_GINTSTS,DG_USBRST);assert(!dg_irq(s));
    assert(dg_enum_done(s)==DG_ACK);assert(dg_irq(s));
    wr(s,DG_GINTSTS,DG_ENUMDONE);assert(!dg_irq(s));
    wr(s,DG_DIEPMSK,DG_XFERCOMPL|DG_AHBERR|DG_EPDISBLD);
    wr(s,DG_DOEPMSK,DG_XFERCOMPL|DG_SETUP|DG_AHBERR|DG_EPDISBLD);
    wr(s,DG_DAINTMSK,0x000f000fu);
}
static void control(dg_fixture *s,memory *m)
{
    /* Host submits standard GET_DESCRIPTOR. Synthetic guest RAM provides
     * all response bytes; neither the controller nor host manufactures them. */
    uint8_t setup[8]={0x80,6,0,1,0,0,18,0},rx[DG_MAX_PACKET]={0};
    uint8_t response[18]={18,1,0,2,0,0,0,64,0x09,0x12,0xef,0xbe,0,1,0,0,0,1};
    size_t actual=123;
    assert(dg_setup(s,setup)==DG_NAK);assert(dg_in(s,0,rx,sizeof(rx),&actual)==DG_NAK&&actual==0);
    arm(s,false,0,(uint32_t)BASE,24,1,3);
    assert(dg_setup(s,setup)==DG_ACK);assert(memcmp(m->ram,setup,8)==0);
    assert(readr(s,DG_EP_INT(false,0))==DG_SETUP);assert(dg_irq(s));
    assert((readr(s,DG_EP_SIZE(false,0))&(3u<<29))==DG_SUPCNT(2));
    assert(readr(s,DG_DAINT)==(1u<<16));
    wr(s,DG_GINTSTS,DG_OEPINT);assert(dg_irq(s)); /* derived level not W1C */
    wr(s,DG_DAINTMSK,0);assert(!dg_irq(s));wr(s,DG_DAINTMSK,0x000f000fu);assert(dg_irq(s));
    epclear(s,false,0);assert(!dg_irq(s));
    assert(dg_in(s,0,rx,sizeof(rx),&actual)==DG_NAK&&actual==0);
    memcpy(m->ram+128,response,sizeof(response));
    arm(s,true,0,(uint32_t)BASE+128u,18,1,0);
    assert(dg_in(s,0,rx,17,&actual)==DG_BAD_PACKET&&actual==0);
    assert(dg_in(s,0,rx,sizeof(rx),&actual)==DG_ACK&&actual==18&&memcmp(rx,response,18)==0);
    assert(s->phase==DG_CONTROL_STATUS_OUT&&dg_irq(s));
    epclear(s,true,0);
    arm(s,false,0,(uint32_t)BASE+256u,0,1,0);
    assert(dg_out(s,0,NULL,0)==DG_ACK&&s->phase==DG_CONTROL_IDLE);
    epclear(s,false,0);assert(!dg_irq(s));
    /* OUT data from the host followed by guest-controlled zero-length IN. */
    uint8_t os[8]={0x40,0x12,0,0,0,0,3,0},payload[3]={1,9,7};
    arm(s,false,0,(uint32_t)BASE,24,1,3);assert(dg_setup(s,os)==DG_ACK);epclear(s,false,0);
    arm(s,false,0,(uint32_t)BASE+512u,3,1,0);
    assert(dg_out(s,0,payload,3)==DG_ACK&&memcmp(m->ram+512,payload,3)==0);
    assert(s->phase==DG_CONTROL_STATUS_IN);epclear(s,false,0);
    arm(s,true,0,(uint32_t)BASE+256u,0,1,0);
    assert(dg_in(s,0,NULL,0,&actual)==DG_ACK&&actual==0&&s->phase==DG_CONTROL_IDLE);epclear(s,true,0);
    /* New SET_ADDRESS setup does not impersonate guest DCFG. */
    uint8_t addr[8]={0,5,42,0,0,0,0,0};
    arm(s,false,0,(uint32_t)BASE,24,1,3);assert(dg_setup(s,addr)==DG_ACK);
    assert((readr(s,DG_DCFG)&(0x7fu<<4))==0);
    wr(s,DG_DCFG,42u<<4);assert((readr(s,DG_DCFG)&(0x7fu<<4))==(42u<<4));
    epclear(s,false,0);arm(s,true,0,(uint32_t)BASE+256u,0,1,0);
    assert(dg_in(s,0,NULL,0,&actual)==DG_ACK);epclear(s,true,0);
    puts("DWC2_SYNTHETIC_GUEST_OWNED_EP0_SETUP_DATA_STATUS_OK");
}
static void bulk(dg_fixture *s,memory *m)
{
    uint8_t bytes[DG_MAX_PACKET],r[DG_MAX_PACKET];size_t actual=0;
    for(size_t i=0;i<sizeof(bytes);i++)bytes[i]=(uint8_t)(i*41u+3u);
    assert(dg_out(s,1,bytes,sizeof(bytes))==DG_NAK);
    arm(s,false,1,(uint32_t)BASE+1024u,700,2,0);
    assert(!dg_mmio_write(s,DG_EP_DMA(false,1),(uint32_t)BASE+123u));
    assert(!dg_mmio_write(s,DG_EP_CTL(false,1),DG_EPACT|DG_BULK|2047u|DG_CNAK));
    assert((readr(s,DG_EP_CTL(false,1))&0x7ffu)==512u);
    wr(s,DG_EP_CTL(false,1),DG_EPACT|DG_BULK|512u|DG_SNAK);
    assert(dg_out(s,1,bytes,512)==DG_NAK);
    wr(s,DG_EP_CTL(false,1),DG_EPACT|DG_BULK|512u|DG_CNAK);
    assert(dg_out(s,1,bytes,512)==DG_ACK&&memcmp(m->ram+1024,bytes,512)==0);
    assert(readr(s,DG_EP_INT(false,1))==0&&!dg_irq(s));
    assert(dg_out(s,1,bytes,189)==DG_BAD_PACKET);
    assert(dg_out(s,1,bytes,188)==DG_ACK&&memcmp(m->ram+1536,bytes,188)==0);
    assert(dg_irq(s));epclear(s,false,1);
    arm(s,true,1,(uint32_t)BASE+1024u,700,2,0);
    assert(dg_in(s,1,r,sizeof(r),&actual)==DG_ACK&&actual==512&&memcmp(r,bytes,512)==0);
    assert(dg_in(s,1,r,sizeof(r),&actual)==DG_ACK&&actual==188&&memcmp(r,bytes,188)==0);
    assert(readr(s,DG_EP_SIZE(true,1))==0&&dg_irq(s));epclear(s,true,1);
    assert(dg_in(s,1,r,sizeof(r),&actual)==DG_NAK&&actual==0);
    wr(s,DG_EP_CTL(true,1),DG_EPACT|DG_BULK|512u|DG_STALL);
    assert(dg_in(s,1,r,sizeof(r),&actual)==DG_TOKEN_STALL);
    wr(s,DG_EP_CTL(true,1),DG_EPACT|DG_BULK|512u|DG_CNAK);
    arm(s,false,1,(uint32_t)BASE+2048u,512,1,0);
    wr(s,DG_EP_CTL(false,1),DG_EPACT|DG_BULK|512u|DG_EPDIS);
    assert(dg_out(s,1,bytes,512)==DG_NAK&&readr(s,DG_EP_INT(false,1))==DG_EPDISBLD);epclear(s,false,1);
    puts("DWC2_SYNTHETIC_BULK_DMA_PACKET_NAK_STALL_IRQ_OK");
}
static void bounds(dg_fixture *s,memory *m)
{
    uint8_t bytes[8]={0};size_t actual=0;unsigned before=m->calls;
    arm(s,false,2,(uint32_t)BASE+RAM_SIZE-4u,8,1,0);
    assert(dg_out(s,2,bytes,8)==DG_DMA_ERROR&&m->calls==before);
    assert(readr(s,DG_EP_INT(false,2))==DG_AHBERR&&dg_irq(s));
    epclear(s,false,2);
    arm(s,true,2,UINT32_MAX-3u,8,1,0);
    assert(dg_in(s,2,bytes,8,&actual)==DG_DMA_ERROR&&actual==0&&m->calls==before);
    epclear(s,true,2);
    m->fail=true;arm(s,false,2,(uint32_t)BASE,8,1,0);
    assert(dg_out(s,2,bytes,8)==DG_DMA_ERROR&&m->calls==before+1);m->fail=false;
    epclear(s,false,2);
    assert(dg_out(s,DG_EP_COUNT,bytes,8)==DG_UNSUPPORTED);
    assert(!dg_mmio_write(s,0x40u,0xdeadbeefu)); /* no invented hardware ID */
    uint32_t ignored;assert(!dg_mmio_read(s,0x40u,&ignored));
    assert(!dg_mmio_write(s,1u,0));
    assert(dg_bus_reset(s)==DG_ACK);assert(readr(s,DG_DCFG)==0);
    assert(dg_in(s,0,bytes,8,&actual)==DG_DISCONNECTED);
    dg_attach(s,false);assert(dg_enum_done(s)==DG_DISCONNECTED);
    assert(!dg_init(s,UINT64_MAX-1u,2,dma,m));
    puts("DWC2_SYNTHETIC_DMA_BOUNDS_RESET_DISCONNECT_OK");
}
int main(void)
{
    memory m={0};dg_fixture s;
    configure(&s,&m);control(&s,&m);bulk(&s,&m);bounds(&s,&m);
    puts("DWC2_GADGET_HOST_FIXTURE_ONLY_NOT_IOS_OR_RESTORE");
    return 0;
}
