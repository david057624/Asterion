/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Standalone synthetic DWC2 peripheral transport milestone, NOT a T8015
 * device model. Register subset follows public DWC2 definitions; host tokens
 * are explicit test inputs, and all payload originates at guest DMA or host.
 */
#ifndef ASTERION_DWC2_GADGET_FIXTURE_H
#define ASTERION_DWC2_GADGET_FIXTURE_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define DG_EP_COUNT 4u
#define DG_MAX_PACKET 512u
#define DG_GAHBCFG 0x008u
#define DG_GINTSTS 0x014u
#define DG_GINTMSK 0x018u
#define DG_DCFG 0x800u
#define DG_DCTL 0x804u
#define DG_DIEPMSK 0x810u
#define DG_DOEPMSK 0x814u
#define DG_DAINT 0x818u
#define DG_DAINTMSK 0x81cu
#define DG_EP_CTL(in,ep) ((in) ? (0x900u+0x20u*(ep)) : (0xb00u+0x20u*(ep)))
#define DG_EP_INT(in,ep) (DG_EP_CTL(in,ep)+8u)
#define DG_EP_SIZE(in,ep) (DG_EP_CTL(in,ep)+0x10u)
#define DG_EP_DMA(in,ep) (DG_EP_CTL(in,ep)+0x14u)
#define DG_DMA_ENABLE (1u<<5)
#define DG_IRQ_ENABLE 1u
#define DG_USBRST (1u<<12)
#define DG_ENUMDONE (1u<<13)
#define DG_IEPINT (1u<<18)
#define DG_OEPINT (1u<<19)
#define DG_SOFT_DISCONNECT (1u<<1)
#define DG_EPACT (1u<<15)
#define DG_NAKSTS (1u<<17)
#define DG_BULK (2u<<18)
#define DG_STALL (1u<<21)
#define DG_CNAK (1u<<26)
#define DG_SNAK (1u<<27)
#define DG_EPDIS (1u<<30)
#define DG_EPENA (1u<<31)
#define DG_XFERCOMPL 1u
#define DG_EPDISBLD (1u<<1)
#define DG_AHBERR (1u<<2)
#define DG_SETUP (1u<<3)
#define DG_PKTCNT(n) ((uint32_t)(n)<<19)
#define DG_SUPCNT(n) ((uint32_t)(n)<<29)
typedef enum { DG_ACK, DG_NAK, DG_TOKEN_STALL, DG_DISCONNECTED, DG_UNSUPPORTED, DG_DMA_ERROR, DG_BAD_PACKET } dg_result;
typedef enum { DG_CONTROL_IDLE, DG_CONTROL_DATA_IN, DG_CONTROL_DATA_OUT, DG_CONTROL_STATUS_IN, DG_CONTROL_STATUS_OUT } dg_phase;
/* from_guest=true: read the caller-owned guest address into bytes;
 * false: write bytes to guest address. Called only after RAM range checks. */
typedef bool (*dg_dma)(void *opaque, bool from_guest, uint64_t addr, uint8_t *bytes, size_t len);
typedef struct {
    uint32_t ctl, interrupt, size, dma;
    uint32_t remaining, packets, cursor, setup_count;
    bool armed, nak;
} dg_endpoint;
typedef struct {
    dg_dma access;
    void *opaque;
    uint64_t ram_base, ram_size;
    uint32_t ahbcfg, global_pending, global_mask, dcfg, dctl, in_mask, out_mask, daint_mask;
    bool attached, reset_seen, enumerated;
    dg_phase phase;
    uint16_t control_remaining;
    dg_endpoint ep[2][DG_EP_COUNT];
} dg_fixture;
bool dg_init(dg_fixture *s, uint64_t base, uint64_t size, dg_dma access, void *opaque);
bool dg_mmio_read(const dg_fixture *s, uint32_t off, uint32_t *value);
bool dg_mmio_write(dg_fixture *s, uint32_t off, uint32_t value);
bool dg_irq(const dg_fixture *s);
void dg_attach(dg_fixture *s, bool attached);
dg_result dg_bus_reset(dg_fixture *s);
dg_result dg_enum_done(dg_fixture *s);
dg_result dg_setup(dg_fixture *s, const uint8_t setup[8]);
dg_result dg_out(dg_fixture *s, unsigned ep, const uint8_t *bytes, size_t len);
dg_result dg_in(dg_fixture *s, unsigned ep, uint8_t *bytes, size_t capacity, size_t *actual);
#endif
