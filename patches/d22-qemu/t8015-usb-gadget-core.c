/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "t8015-usb-gadget-core.h"
#include <string.h>
#define EP0_XFER_MASK 0x7fu
#define EP_XFER_MASK 0x7ffffu
#define EP0_PKT_MASK 3u
#define EP_PKT_MASK 0x3ffu
#define EP_CTL_MASK (DG_EPACT|DG_STALL|0x7ffu|(3u<<18))
static uint32_t xfer_mask(unsigned ep) { return ep ? EP_XFER_MASK : EP0_XFER_MASK; }
static uint32_t pkt_mask(unsigned ep) { return ep ? EP_PKT_MASK : EP0_PKT_MASK; }
static bool connected(const dg_fixture *s)
{
    return s->attached && !(s->dctl & DG_SOFT_DISCONNECT);
}
static uint32_t mps(const dg_endpoint *e, unsigned ep)
{
    if (ep) return e->ctl & 0x7ffu;
    switch (e->ctl & 3u) { case 0: return 64; case 1: return 32; case 2: return 16; default: return 8; }
}
static uint32_t daint(const dg_fixture *s)
{
    uint32_t result=0;
    for(unsigned i=0;i<DG_EP_COUNT;i++){
        if(s->ep[1][i].interrupt & s->in_mask) result |= 1u<<i;
        if(s->ep[0][i].interrupt & s->out_mask) result |= 1u<<(16u+i);
    }
    return result;
}
static uint32_t gintsts(const dg_fixture *s)
{
    const uint32_t active=daint(s)&s->daint_mask;
    return s->global_pending | ((active&0xffffu)?DG_IEPINT:0u) | ((active>>16)?DG_OEPINT:0u);
}
bool dg_irq(const dg_fixture *s)
{
    return (s->ahbcfg&DG_IRQ_ENABLE)!=0 && (gintsts(s)&s->global_mask)!=0;
}
bool dg_init(dg_fixture *s,uint64_t base,uint64_t size,dg_dma access,void *opaque)
{
    if(!s || !access || !size || base>UINT64_MAX-size) return false;
    memset(s,0,sizeof(*s));s->access=access;s->opaque=opaque;s->ram_base=base;s->ram_size=size;
    s->dctl=DG_SOFT_DISCONNECT;
    return true;
}
static bool decode(uint32_t off,unsigned *in,unsigned *ep,uint32_t *reg)
{
    uint32_t start;
    if(off>=0x900u && off<0x900u+DG_EP_COUNT*0x20u){*in=1;start=0x900u;}
    else if(off>=0xb00u && off<0xb00u+DG_EP_COUNT*0x20u){*in=0;start=0xb00u;}
    else return false;
    *ep=(off-start)/0x20u;*reg=(off-start)%0x20u;return true;
}
bool dg_mmio_read(const dg_fixture *s,uint32_t off,uint32_t *value)
{
    unsigned in,ep;uint32_t reg;
    if(!value || (off&3u))return false;
    switch(off){
    case DG_GAHBCFG:*value=s->ahbcfg;return true;
    case DG_GINTSTS:*value=gintsts(s);return true;
    case DG_GINTMSK:*value=s->global_mask;return true;
    case DG_DCFG:*value=s->dcfg;return true;
    case DG_DCTL:*value=s->dctl;return true;
    case DG_DIEPMSK:*value=s->in_mask;return true;
    case DG_DOEPMSK:*value=s->out_mask;return true;
    case DG_DAINT:*value=daint(s);return true;
    case DG_DAINTMSK:*value=s->daint_mask;return true;
    default:break;
    }
    if(!decode(off,&in,&ep,&reg))return false;
    const dg_endpoint *e=&s->ep[in][ep];
    switch(reg){
    case 0:*value=e->ctl|(e->armed?DG_EPENA:0u)|(e->nak?DG_NAKSTS:0u);return true;
    case 8:*value=e->interrupt;return true;
    case 0x10:*value=e->size;return true;
    case 0x14:*value=e->dma;return true;
    default:return false;
    }
}
static void sync_size(dg_endpoint *e,unsigned in,unsigned ep)
{
    uint32_t mask=xfer_mask(ep)|(pkt_mask(ep)<<19);
    if(!in&&!ep) mask|=3u<<29;
    e->size=(e->size&~mask)|e->remaining|DG_PKTCNT(e->packets);
    if(!in&&!ep)e->size|=DG_SUPCNT(e->setup_count);
}
bool dg_mmio_write(dg_fixture *s,uint32_t off,uint32_t value)
{
    unsigned in,ep;uint32_t reg;
    if(off&3u)return false;
    switch(off){
    case DG_GAHBCFG:s->ahbcfg=value&(DG_DMA_ENABLE|DG_IRQ_ENABLE);return true;
    case DG_GINTSTS:s->global_pending&=~(value&(DG_USBRST|DG_ENUMDONE));return true;
    case DG_GINTMSK:s->global_mask=value;return true;
    case DG_DCFG:s->dcfg=value;return true; /* guest owns address and config */
    case DG_DCTL:
        s->dctl=value&DG_SOFT_DISCONNECT;
        if(!connected(s)){s->enumerated=false;s->reset_seen=false;s->phase=DG_CONTROL_IDLE;for(unsigned i=0;i<2;i++)for(unsigned j=0;j<DG_EP_COUNT;j++)s->ep[i][j].armed=false;}
        return true;
    case DG_DIEPMSK:s->in_mask=value;return true;
    case DG_DOEPMSK:s->out_mask=value;return true;
    case DG_DAINTMSK:s->daint_mask=value;return true;
    default:break;
    }
    if(!decode(off,&in,&ep,&reg))return false;
    dg_endpoint *e=&s->ep[in][ep];
    switch(reg){
    case 0: {
        const uint32_t newctl=value&EP_CTL_MASK;
        const dg_endpoint candidate={.ctl=newctl};
        if(value&DG_EPDIS){e->armed=false;e->interrupt|=DG_EPDISBLD;return true;}
        /* An armed transfer may change only flow control. Reject changes to
         * packet size/type/active or a second enable before altering state. */
        if(e->armed && ((value&DG_EPENA)||((newctl^e->ctl)&~DG_STALL)))return false;
        if(value&DG_EPENA){
            if(!(value&DG_EPACT))return false;
            if(ep && ((value&(3u<<18))!=DG_BULK || !mps(&candidate,ep) || mps(&candidate,ep)>DG_MAX_PACKET))return false;
            if(!ep && (value&(3u<<18)))return false;
            e->remaining=e->size&xfer_mask(ep);e->packets=(e->size>>19)&pkt_mask(ep);
            e->setup_count=(!in&&!ep)?(e->size>>29)&3u:0u;
            e->cursor=0;e->armed=true;
        }
        e->ctl=newctl;
        if(value&DG_SNAK)e->nak=true;
        if(value&DG_CNAK)e->nak=false;
        return true;
    }
    case 8:e->interrupt&=~value;return true;
    case 0x10:if(e->armed)return false;e->size=value;return true;
    case 0x14:if(e->armed)return false;e->dma=value;return true;
    default:return false;
    }
}
void dg_attach(dg_fixture *s,bool attached)
{
    s->attached=attached;
    if(!attached){s->enumerated=false;s->reset_seen=false;s->phase=DG_CONTROL_IDLE;for(unsigned i=0;i<2;i++)for(unsigned j=0;j<DG_EP_COUNT;j++)s->ep[i][j].armed=false;}
}
dg_result dg_bus_reset(dg_fixture *s)
{
    if(!connected(s))return DG_DISCONNECTED;
    memset(s->ep,0,sizeof(s->ep));s->dcfg&=~(0x7fu<<4);
    s->phase=DG_CONTROL_IDLE;s->control_remaining=0;s->enumerated=false;s->reset_seen=true;s->global_pending=DG_USBRST;
    return DG_ACK;
}
dg_result dg_enum_done(dg_fixture *s)
{
    if(!connected(s))return DG_DISCONNECTED;
    if(!s->reset_seen||s->enumerated)return DG_BAD_PACKET;
    s->enumerated=true;s->global_pending|=DG_ENUMDONE;return DG_ACK;
}
static dg_result access_dma(dg_fixture *s,dg_endpoint *e,bool from_guest,uint8_t *data,size_t len)
{
    uint64_t addr=(uint64_t)e->dma+e->cursor;
    if(!(s->ahbcfg&DG_DMA_ENABLE)){e->interrupt|=DG_AHBERR;e->armed=false;return DG_DMA_ERROR;}
    if(!len)return DG_ACK;
    if(addr>UINT32_MAX||len>UINT32_MAX-addr+1u||
       addr<s->ram_base||addr-s->ram_base>s->ram_size||len>s->ram_size-(addr-s->ram_base)||
       !s->access(s->opaque,from_guest,addr,data,len)){
        e->interrupt|=DG_AHBERR;e->armed=false;return DG_DMA_ERROR;
    }
    return DG_ACK;
}
static dg_result token_ready(const dg_fixture *s,unsigned in,unsigned ep)
{
    if(ep>=DG_EP_COUNT)return DG_UNSUPPORTED;
    if(!connected(s)||!s->enumerated)return DG_DISCONNECTED;
    const dg_endpoint *e=&s->ep[in][ep];
    if(e->ctl&DG_STALL)return DG_TOKEN_STALL;
    if(!e->armed||e->nak)return DG_NAK;
    return DG_ACK;
}
dg_result dg_setup(dg_fixture *s,const uint8_t setup[8])
{
    if(!setup)return DG_BAD_PACKET;
    /* Explicit synthetic host SETUP event. No request parsing except length/
     * direction; descriptors, configuration and device identity are guest-owned. */
    if(!connected(s)||!s->enumerated)return DG_DISCONNECTED;
    dg_endpoint *e=&s->ep[0][0];
    if(!e->armed||!e->setup_count||e->remaining<8u)return DG_NAK;
    uint8_t temporary[8];memcpy(temporary,setup,sizeof(temporary));
    dg_result ret=access_dma(s,e,false,temporary,sizeof(temporary));if(ret!=DG_ACK)return ret;
    s->ep[1][0].armed=false;s->ep[1][0].ctl&=~DG_STALL;e->ctl&=~DG_STALL;
    e->remaining-=8u;e->setup_count--;e->armed=false;e->interrupt|=DG_SETUP;sync_size(e,0,0);
    s->control_remaining=(uint16_t)((uint16_t)setup[6]|((uint16_t)setup[7]<<8));
    if(s->control_remaining)s->phase=(setup[0]&0x80u)?DG_CONTROL_DATA_IN:DG_CONTROL_DATA_OUT;
    else s->phase=DG_CONTROL_STATUS_IN;
    return DG_ACK;
}
static bool check_control(const dg_fixture *s,bool in,size_t len)
{
    if(in && s->phase==DG_CONTROL_DATA_IN)return len<=s->control_remaining;
    if(!in && s->phase==DG_CONTROL_DATA_OUT)return len<=s->control_remaining;
    if(in && s->phase==DG_CONTROL_STATUS_IN)return len==0;
    if(!in && s->phase==DG_CONTROL_STATUS_OUT)return len==0;
    return false;
}
static void update_control(dg_fixture *s,bool in,size_t len,bool short_packet)
{
    if(s->phase==DG_CONTROL_DATA_IN||s->phase==DG_CONTROL_DATA_OUT){
        s->control_remaining=(uint16_t)(s->control_remaining-len);
        if(!s->control_remaining||short_packet){
            s->control_remaining=0;s->phase=in?DG_CONTROL_STATUS_OUT:DG_CONTROL_STATUS_IN;
        }
    }else s->phase=DG_CONTROL_IDLE;
}
static void done_packet(dg_endpoint *e,unsigned in,unsigned ep,size_t len,bool short_packet)
{
    e->remaining-=(uint32_t)len;e->cursor+=(uint32_t)len;e->packets--;
    if(!e->packets||!e->remaining||short_packet){e->armed=false;e->interrupt|=DG_XFERCOMPL;}
    sync_size(e,in,ep);
}
dg_result dg_out(dg_fixture *s,unsigned ep,const uint8_t *bytes,size_t len)
{
    dg_result ret=token_ready(s,0,ep);if(ret!=DG_ACK)return ret;
    dg_endpoint *e=&s->ep[0][ep];uint32_t packet=mps(e,ep);
    if(!packet||packet>DG_MAX_PACKET||len>packet||len>e->remaining||!e->packets||(len&&!bytes)||(!ep&&!check_control(s,false,len)))return DG_BAD_PACKET;
    uint8_t temp[DG_MAX_PACKET];if(len)memcpy(temp,bytes,len);
    ret=access_dma(s,e,false,temp,len);if(ret!=DG_ACK)return ret;
    bool short_packet=len<packet;done_packet(e,0,ep,len,short_packet);
    if(!ep)update_control(s,false,len,short_packet);
    return DG_ACK;
}
dg_result dg_in(dg_fixture *s,unsigned ep,uint8_t *bytes,size_t capacity,size_t *actual)
{
    if(!actual)return DG_BAD_PACKET;
    *actual=0;dg_result ret=token_ready(s,1,ep);if(ret!=DG_ACK)return ret;
    dg_endpoint *e=&s->ep[1][ep];uint32_t packet=mps(e,ep),len=e->remaining<packet?e->remaining:packet;
    if(!packet||packet>DG_MAX_PACKET||!e->packets||len>capacity||(len&&!bytes)||(!ep&&!check_control(s,true,len)))return DG_BAD_PACKET;
    uint8_t temp[DG_MAX_PACKET];ret=access_dma(s,e,true,temp,len);if(ret!=DG_ACK)return ret;
    if(len)memcpy(bytes,temp,len);
    bool short_packet=len<packet;done_packet(e,1,ep,len,short_packet);*actual=len;
    if(!ep)update_control(s,true,len,short_packet);
    return DG_ACK;
}
