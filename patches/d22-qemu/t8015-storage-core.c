/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Original Asterion T8015 storage transport draft, tested independently of
 * QEMU. Implements a small NVMe 1.x NVM command subset on A11 circular queues.
 * Not a physical IOP firmware implementation or secure storage emulator.
 */
#include "t8015-storage-core.h"

#include <limits.h>
#include <string.h>

#define BIT(n) (UINT32_C(1) << (n))
#define SART_FLAGS_MASK UINT32_C(0x1f000000)
#define SART_SIZE_MASK UINT32_C(0x0007ffff)
#define SART_VALID UINT32_C(0x0f000000)
#define NVME_READY BIT(0)
#define NVME_FATAL BIT(1)
#define NVME_SHST_COMPLETE BIT(3)
#define NVME_SHN_MASK (3u << 14)
#define NVME_SHN_NORMAL BIT(14)
#define FIFO_FULL BIT(16)
#define FIFO_EMPTY BIT(17)

/* Generic NVMe completion status codes (not pre-shifted). */
#define SC_OK 0x00u
#define SC_OPCODE 0x01u
#define SC_FIELD 0x02u
#define SC_TRANSFER 0x04u
#define SC_INTERNAL 0x06u
#define SC_NS 0x0bu
#define SC_QUEUE 0x101u /* invalid I/O queue identifier (command specific) */
#define SC_QSIZE 0x102u
#define SC_QUEUE_DELETE 0x10cu
#define SC_LBA 0x80u
#define SC_WRITE_PROTECT 0x20u

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)((unsigned)p[0] | ((unsigned)p[1] << 8));
}
static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)get16(p) | ((uint32_t)get16(p + 2) << 16);
}
static uint64_t get64(const uint8_t *p)
{
    return (uint64_t)get32(p) | (uint64_t)get32(p + 4) << 32;
}
static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
}
static void put32(uint8_t *p, uint32_t v)
{
    put16(p, (uint16_t)v); put16(p + 2, (uint16_t)(v >> 16));
}
static void put64(uint8_t *p, uint64_t v)
{
    put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32));
}
static bool span_valid(uint64_t addr, size_t len)
{
    return len && (uint64_t)len <= UINT64_MAX - addr;
}
static bool within(uint64_t addr, size_t len, uint64_t start, uint64_t size)
{
    return span_valid(addr, len) && size && size <= UINT64_MAX - start &&
           addr >= start && addr - start < size &&
           (uint64_t)len <= size - (addr - start);
}
bool t8015_storage_sart_allows(const struct T8015Storage *s, uint64_t addr,
                              size_t len, bool write)
{
    unsigned i;
    if (!span_valid(addr, len) || !s->ops.ram_valid(s->opaque, addr, len, write)) {
        return false;
    }
    for (i = 0; i < T8015_STORAGE_SART_ENTRIES; ++i) {
        /* Other flag encodings are not understood. Do not widen permission. */
        if ((s->sart_cfg[i] & SART_FLAGS_MASK) == SART_VALID &&
            within(addr, len, (uint64_t)s->sart_page[i] << 12,
                   (uint64_t)(s->sart_cfg[i] & SART_SIZE_MASK) << 12)) {
            return true;
        }
    }
    return false;
}
static bool dma_read(struct T8015Storage *s, uint64_t addr, void *p, size_t n)
{
    return t8015_storage_sart_allows(s, addr, n, false) &&
           s->ops.ram_read(s->opaque, addr, p, n);
}
static bool dma_write(struct T8015Storage *s, uint64_t addr, const void *p, size_t n)
{
    return t8015_storage_sart_allows(s, addr, n, true) &&
           s->ops.ram_write(s->opaque, addr, p, n);
}

static void refresh_irq(struct T8015Storage *s)
{
    bool nvme_pending = (s->q[0].cq_pending && s->q[0].cq_irq) ||
                        (s->q[1].cq_pending && s->q[1].cq_irq);
    s->ops.irq_level(s->opaque, 265, !s->tx.count);
    s->ops.irq_level(s->opaque, 266, s->tx.count != 0);
    s->ops.irq_level(s->opaque, 267, !s->rx.count);
    s->ops.irq_level(s->opaque, 268, s->rx.count != 0);
    s->ops.irq_level(s->opaque, 270, nvme_pending && !(s->intmask & 1u));
}
static bool fifo_put(struct T8015StorageFifo *f, struct T8015StorageMsg m)
{
    if (f->count == 16u) {
        return false;
    }
    f->entries[(f->head + f->count) & 15u] = m;
    ++f->count;
    return true;
}
static bool fifo_get(struct T8015StorageFifo *f, struct T8015StorageMsg *m)
{
    if (!f->count) {
        return false;
    }
    *m = f->entries[f->head];
    f->head = (f->head + 1u) & 15u;
    --f->count;
    return true;
}
bool t8015_storage_iop_pop(struct T8015Storage *s, struct T8015StorageMsg *m)
{
    bool ok = fifo_get(&s->tx, m);
    refresh_irq(s);
    return ok;
}
bool t8015_storage_iop_push(struct T8015Storage *s, struct T8015StorageMsg m)
{
    bool ok = fifo_put(&s->rx, m);
    refresh_irq(s);
    return ok;
}
static void nvme_disable(struct T8015Storage *s)
{
    memset(s->q, 0, sizeof(s->q));
    s->cc = 0; s->csts = 0; s->intmask = 0;
    s->write_cache_enabled = !s->read_only;
    refresh_irq(s);
}
void t8015_storage_reset(struct T8015Storage *s)
{
    s->transport_ready = false;
    memset(s->sart_cfg, 0, sizeof(s->sart_cfg));
    memset(s->sart_page, 0, sizeof(s->sart_page));
    memset(&s->tx, 0, sizeof(s->tx));
    memset(&s->rx, 0, sizeof(s->rx));
    memset(s->transfer, 0, sizeof(s->transfer));
    s->send0 = 0; s->send0_valid = false; s->coproc_control = 0;
    s->asq = 0; s->acq = 0; s->aqa = 0; s->page_shift = 12;
    nvme_disable(s);
}
bool t8015_storage_init(struct T8015Storage *s, const struct T8015StorageOps *ops,
                        void *opaque, uint64_t bytes, unsigned lba_shift,
                        bool read_only)
{
    if (!s || !ops || !ops->ram_valid || !ops->ram_read || !ops->ram_write ||
        !ops->disk_read || (!read_only && !ops->disk_write) || !ops->disk_flush ||
        !ops->irq_level || (lba_shift != 9 && lba_shift != 12) ||
        !bytes || bytes > INT64_MAX || bytes % (UINT64_C(1) << lba_shift)) {
        return false;
    }
    memset(s, 0, sizeof(*s));
    s->ops = *ops; s->opaque = opaque; s->bytes = bytes;
    s->lba_shift = lba_shift; s->read_only = read_only;
    t8015_storage_reset(s);
    return true;
}
void t8015_storage_set_data_path_ready(struct T8015Storage *s, bool ready)
{
    s->transport_ready = ready;
    if (!ready) {
        nvme_disable(s);
    }
}
static bool queue_region(struct T8015Storage *s, uint64_t base, unsigned depth,
                         unsigned stride, bool write)
{
    return depth >= 2u && depth <= T8015_STORAGE_QDEPTH && base &&
           !(base & ((UINT64_C(1) << s->page_shift) - 1u)) &&
           t8015_storage_sart_allows(s, base, depth * stride, write);
}
static bool intersects(uint64_t a, size_t alen, uint64_t b, size_t blen)
{
    return span_valid(a, alen) && span_valid(b, blen) &&
           a < b + (uint64_t)blen && b < a + (uint64_t)alen;
}
static bool avoids_queues(struct T8015Storage *s, uint64_t addr, size_t len)
{
    unsigned j;
    for (j = 0; j < 2u; ++j) {
        const struct T8015StorageQueue *q = &s->q[j];
        if (intersects(addr, len, q->sq_addr, q->sq_size * (j ? 128u : 64u)) ||
            intersects(addr, len, q->cq_addr, q->cq_size * 16u)) {
            return false;
        }
    }
    return true;
}
static bool enable_controller(struct T8015Storage *s, uint32_t cc)
{
    unsigned mps = (cc >> 7) & 15u;
    unsigned iosqes = (cc >> 16) & 15u, iocqes = (cc >> 20) & 15u;
    unsigned sq = (s->aqa & 0xfffu) + 1u;
    unsigned cq = ((s->aqa >> 16) & 0xfffu) + 1u;
    /* Only NVM command set, round robin, 4/8/16 KiB page sizes and
     * standard 16-byte completion entries. T8015 I/O stride fixed 128 B
     * regardless of the host command size field (Linux uses 64B commands).
     */
    s->page_shift = 12u + mps;
    if (!s->transport_ready || mps > 2u || ((cc >> 4) & 7u) ||
        ((cc >> 11) & 7u) || ((cc >> 14) & 3u) || (iosqes != 6u && iosqes != 7u) ||
        iocqes != 4u || (s->aqa & UINT32_C(0xf000f000)) ||
        !queue_region(s, s->asq, sq, 64, false) ||
        !queue_region(s, s->acq, cq, 16, true) ||
        intersects(s->asq, sq * 64u, s->acq, cq * 16u)) {
        s->cc = cc; s->csts = NVME_FATAL;
        return false;
    }
    s->q[0].sq_addr = s->asq; s->q[0].sq_size = sq;
    s->q[0].cq_addr = s->acq; s->q[0].cq_size = cq;
    s->q[0].cq_phase = true; s->q[0].cq_irq = true;
    s->cc = cc; s->csts = NVME_READY;
    return true;
}

/* At most 32 more data pages after an unaligned first PRP. Even if
 * PRP2 points to the last slot in its page, one continuation suffices. */
#define MAX_LIST_ENTRIES (T8015_STORAGE_MAX_XFER / 4096u)
#define MAX_SEGMENTS (1u + MAX_LIST_ENTRIES)
struct Segment { uint64_t addr; size_t len; };

/* NVMe 1.3c 4.3. Only the initial list may start at a nonzero offset.
 * Snapshot exactly the used slots, including any link, in one checked
 * DMA per list. Keep both spans for the payload overlap checks below. */
static bool prp_list(struct T8015Storage *s, uint64_t addr, size_t rem,
                     struct Segment *seg, unsigned *n,
                     struct Segment lists[2], unsigned *list_count)
{
    const size_t page = (size_t)1 << s->page_shift;
    const uint64_t mask = page - 1u;
    uint8_t raw[MAX_LIST_ENTRIES * 8u];

    while (rem) {
        size_t needed = (rem + page - 1u) / page;
        size_t slots = (page - (size_t)(addr & mask)) / 8u;
        bool chained = needed > slots;
        size_t used = chained ? slots : needed;
        size_t len = used * 8u;
        size_t i;

        if (!addr || (addr & 7u) || *list_count >= 2u ||
            (*list_count && addr == (lists[0].addr & ~mask)) ||
            !used || len > sizeof(raw) || !avoids_queues(s, addr, len) ||
            !dma_read(s, addr, raw, len)) {
            return false;
        }
        lists[(*list_count)++] = (struct Segment){addr, len};
        for (i = 0; i < used; ++i) {
            uint64_t entry = get64(raw + 8u * i);
            size_t piece = rem < page ? rem : page;
            if (!entry || (entry & mask)) {
                return false;
            }
            if (chained && i == used - 1u) {
                addr = entry;
                break;
            }
            if (*n >= MAX_SEGMENTS) {
                return false;
            }
            seg[(*n)++] = (struct Segment){entry, piece};
            rem -= piece;
        }
    }
    return true;
}

/* Preflight every descriptor and payload before any disk-side effect.
 * Each span requires one SART allow entry and explicit guest RAM. */
static bool prp_segments(struct T8015Storage *s, const uint8_t *cmd, size_t bytes,
                         bool write_guest, struct Segment seg[MAX_SEGMENTS],
                         unsigned *count)
{
    uint64_t page = UINT64_C(1) << s->page_shift;
    uint64_t prp = get64(cmd + 24), second = get64(cmd + 32);
    size_t first, rem;
    unsigned n = 0, list_count = 0, i;
    struct Segment lists[2];
    *count = 0;
    if (!bytes || bytes > T8015_STORAGE_MAX_XFER || !prp ||
        (cmd[1] & 0xc0u) || (prp & 3u)) {
        return false;
    }
    first = (size_t)(page - (prp & (page - 1u)));
    if (first > bytes) {
        first = bytes;
    }
    seg[n++] = (struct Segment){prp, first};
    rem = bytes - first;
    if (rem > page) {
        if (!prp_list(s, second, rem, seg, &n, lists, &list_count)) {
            return false;
        }
    } else if (rem) {
        if (!second || (second & (page - 1u))) {
            return false;
        }
        seg[n++] = (struct Segment){second, rem};
    }
    for (i = 0; i < n; ++i) {
        unsigned j;
        if (!avoids_queues(s, seg[i].addr, seg[i].len) ||
            !t8015_storage_sart_allows(s, seg[i].addr, seg[i].len, write_guest)) {
            return false;
        }
        for (j = 0; j < list_count; ++j) {
            if (intersects(seg[i].addr, seg[i].len, lists[j].addr, lists[j].len)) {
                return false;
            }
        }
        for (j = 0; j < i; ++j) {
            if (intersects(seg[i].addr, seg[i].len, seg[j].addr, seg[j].len)) {
                return false;
            }
        }
    }
    *count = n;
    return true;
}
static bool transfer_prps(struct T8015Storage *s, const struct Segment *seg,
                          unsigned n, bool write_guest)
{
    size_t offset = 0;
    unsigned i;
    for (i = 0; i < n; ++i) {
        bool ok = write_guest ?
            dma_write(s, seg[i].addr, s->transfer + offset, seg[i].len) :
            dma_read(s, seg[i].addr, s->transfer + offset, seg[i].len);
        if (!ok) {
            return false;
        }
        offset += seg[i].len;
    }
    return true;
}

static unsigned identify(struct T8015Storage *s, const uint8_t *cmd)
{
    struct Segment seg[MAX_SEGMENTS];
    unsigned count, cns = get32(cmd + 40) & 0xffu;
    uint32_t nsid = get32(cmd + 4);
    uint8_t *id = s->transfer;
    uint64_t sectors = s->bytes >> s->lba_shift;
    memset(id, 0, 4096);
    if (cns == 0u) {
        if (nsid != 1u) {
            return SC_NS;
        }
        put64(id, sectors); put64(id + 8, sectors); put64(id + 16, sectors);
        /* One LBA format, no metadata. */
        id[25] = 0; id[26] = 0; id[130] = (uint8_t)s->lba_shift;
        if (s->read_only) {
            id[99] = 1; /* NSATTR write protection */
        }
    } else if (cns == 1u && nsid == 0u) {
        /* Explicitly virtual identity; do not invent Apple serial numbers. */
        memset(id + 4, ' ', 20 + 40 + 8);
        memcpy(id + 4, "ASTERION-TEST", 13);
        memcpy(id + 24, "Asterion virtual NVM transport", 30);
        memcpy(id + 64, "DRAFT", 5);
        id[77] = 5; /* MDTS: 4KiB minimum << 5 = 128 KiB */
        put32(id + 80, UINT32_C(0x00010300));
        id[512] = 0x66; id[513] = 0x44; /* 64-byte command + 16-byte CQE */
        put32(id + 516, 1); /* NN: one namespace */
        id[525] = s->read_only ? 0 : 1; /* VWC present on writable backend */
    } else if (cns == 2u) {
        if (nsid == 0u) {
            put32(id, 1);
        }
    } else {
        return SC_FIELD;
    }
    if (!prp_segments(s, cmd, 4096, true, seg, &count) ||
        !transfer_prps(s, seg, count, true)) {
        return SC_TRANSFER;
    }
    return SC_OK;
}
static unsigned run_admin(struct T8015Storage *s, const uint8_t *cmd,
                          uint32_t *result)
{
    struct T8015StorageQueue *q = &s->q[1];
    uint32_t cdw10 = get32(cmd + 40), cdw11 = get32(cmd + 44);
    unsigned id = cdw10 & 0xffffu, size = (cdw10 >> 16) + 1u;
    uint64_t addr = get64(cmd + 24);
    if (cmd[1] & 0xc3u) {
        return SC_FIELD; /* no fused/SGL */
    }
    switch (cmd[0]) {
    case 0x06: /* Identify */
        return identify(s, cmd);
    case 0x05: /* Create I/O Completion Queue */
        if (id != 1u || q->cq_size) return SC_QUEUE;
        if (size < 2u || size > T8015_STORAGE_QDEPTH) return SC_QSIZE;
        if (!(cdw11 & 1u) || (cdw11 >> 16) || (cdw11 & 0xfffcu) ||
            !queue_region(s, addr, size, 16, true) ||
            !avoids_queues(s, addr, size * 16u)) return SC_FIELD;
        q->cq_addr = addr; q->cq_size = size;
        q->cq_phase = true; q->cq_irq = (cdw11 & 2u) != 0;
        return SC_OK;
    case 0x01: /* Create I/O Submission Queue */
        if (id != 1u || q->sq_size || !q->cq_size || (cdw11 >> 16) != 1u)
            return SC_QUEUE;
        if (size < 2u || size > T8015_STORAGE_QDEPTH) return SC_QSIZE;
        if (!(cdw11 & 1u) || (cdw11 & 0xfff8u) ||
            !queue_region(s, addr, size, 128, false) ||
            !avoids_queues(s, addr, size * 128u)) return SC_FIELD;
        q->sq_addr = addr; q->sq_size = size;
        return SC_OK;
    case 0x00: /* Delete I/O Submission Queue */
        if (id != 1u || !q->sq_size) return SC_QUEUE;
        /* Synchronous transport: any unconsumed SQEs are implicitly
         * aborted (NVMe 1.3c 5.6). Already posted CQEs remain visible. */
        q->sq_size = q->sq_head = q->sq_tail = 0; q->sq_addr = 0;
        return SC_OK;
    case 0x04: /* Delete I/O Completion Queue */
        if (id != 1u || !q->cq_size) return SC_QUEUE;
        if (q->sq_size) return SC_QUEUE_DELETE;
        memset(q, 0, sizeof(*q));
        return SC_OK;
    case 0x09: /* Set Features */
    case 0x0a: /* Get Features */
        if ((cdw10 & 0xffu) == 6u) { /* Volatile Write Cache */
            if (s->read_only || get32(cmd + 4)) return SC_FIELD;
            if (cmd[0] == 0x09) {
                if (cdw10 != 6u || cdw11 > 1u) return SC_FIELD;
                /* Do not acknowledge cache disable until pending writes flush. */
                if (!cdw11 && s->write_cache_enabled &&
                    !s->ops.disk_flush(s->opaque)) return SC_INTERNAL;
                s->write_cache_enabled = cdw11 != 0;
            } else {
                if (cdw11) return SC_FIELD;
                switch (cdw10) {
                case 6u: *result = s->write_cache_enabled; break;
                case 0x106u: *result = 1; break; /* default enabled */
                case 0x306u: *result = BIT(2); break; /* changeable, not saveable */
                default: return SC_FIELD;
                }
            }
            return SC_OK;
        }
        if ((cdw10 & 0xffu) != 7u) return SC_FIELD;
        /* Queue number fields are zero-based. Never promise >one. */
        *result = 0; return SC_OK;
    default:
        return SC_OPCODE; /* incl. Apple-specific and security commands */
    }
}
static unsigned run_io(struct T8015Storage *s, const uint8_t *cmd)
{
    uint32_t nsid = get32(cmd + 4), cdw12 = get32(cmd + 48);
    uint64_t lba = get64(cmd + 40), nlb = (cdw12 & 0xffffu) + 1u;
    uint64_t sectors = s->bytes >> s->lba_shift;
    uint64_t len = nlb << s->lba_shift, off;
    struct Segment seg[MAX_SEGMENTS];
    unsigned count;
    bool is_write = cmd[0] == 1u;
    if (cmd[1] & 0xc3u) return SC_FIELD;
    if (cmd[0] == 0u) {
        if (nsid != 1u && nsid != UINT32_MAX) return SC_NS;
        return s->ops.disk_flush(s->opaque) ? SC_OK : SC_INTERNAL;
    }
    if (cmd[0] != 1u && cmd[0] != 2u) return SC_OPCODE;
    if (nsid != 1u) return SC_NS;
    if (lba >= sectors || nlb > sectors - lba) return SC_LBA;
    /* No metadata, protection information, encryption, hints or directives.
     * Only the standard force-unit-access flag is implemented. */
    if (len > T8015_STORAGE_MAX_XFER || get64(cmd + 16) ||
        (cdw12 & UINT32_C(0xbfff0000)) || get32(cmd + 52) ||
        get32(cmd + 56) || get32(cmd + 60)) return SC_FIELD;
    if (is_write && s->read_only) return SC_WRITE_PROTECT;
    if (!prp_segments(s, cmd, (size_t)len, !is_write, seg, &count)) return SC_TRANSFER;
    off = lba << s->lba_shift;
    if (is_write) {
        if (!transfer_prps(s, seg, count, false)) return SC_TRANSFER;
        if (!s->ops.disk_write(s->opaque, off, s->transfer, (size_t)len) ||
            ((!s->write_cache_enabled || (cdw12 & BIT(30))) &&
             !s->ops.disk_flush(s->opaque))) return SC_INTERNAL;
    } else {
        if (!s->ops.disk_read(s->opaque, off, s->transfer, (size_t)len)) return SC_INTERNAL;
        if (!transfer_prps(s, seg, count, true)) return SC_TRANSFER;
    }
    return SC_OK;
}

static bool process_queue(struct T8015Storage *s, unsigned id)
{
    struct T8015StorageQueue *q = &s->q[id];
    unsigned stride = id ? 128u : 64u;
    /* At most one full queue worth of entries; queue geometry never changes
     * inside I/O completion. Admin commands only affect queue 1. */
    while ((s->csts & (NVME_READY | NVME_FATAL | NVME_SHST_COMPLETE)) == NVME_READY &&
           q->sq_head != q->sq_tail && q->cq_pending < q->cq_size - 1u) {
        uint8_t cmd[64], cqe[16] = {0};
        uint64_t sqaddr = q->sq_addr + q->sq_head * stride;
        uint64_t cqaddr = q->cq_addr + q->cq_tail * 16u;
        uint32_t result = 0;
        unsigned status;
        if (!dma_read(s, sqaddr, cmd, sizeof(cmd)) ||
            !t8015_storage_sart_allows(s, cqaddr, sizeof(cqe), true)) {
            s->csts |= NVME_FATAL; refresh_irq(s); return false;
        }
        status = id ? run_io(s, cmd) : run_admin(s, cmd, &result);
        q->sq_head = (q->sq_head + 1u) % q->sq_size;
        put32(cqe, result);
        put16(cqe + 8, (uint16_t)q->sq_head);
        put16(cqe + 10, (uint16_t)id);
        put16(cqe + 12, get16(cmd + 2));
        put16(cqe + 14, (uint16_t)((status << 1) | (q->cq_phase ? 1u : 0u)));
        if (!dma_write(s, cqaddr, cqe, sizeof(cqe))) {
            s->csts |= NVME_FATAL; refresh_irq(s); return false;
        }
        ++q->cq_pending;
        if (++q->cq_tail == q->cq_size) {
            q->cq_tail = 0; q->cq_phase = !q->cq_phase;
        }
    }
    refresh_irq(s);
    return true;
}
static bool doorbell(struct T8015Storage *s, unsigned id, bool completion,
                     uint32_t index)
{
    struct T8015StorageQueue *q = &s->q[id];
    unsigned delta, pending;
    if ((s->csts & (NVME_READY | NVME_FATAL)) != NVME_READY ||
        !q->cq_size || (!completion && !q->sq_size) ||
        index >= (completion ? q->cq_size : q->sq_size) ||
        (!completion && (s->csts & NVME_SHST_COMPLETE))) return false;
    if (completion) {
        delta = (index + q->cq_size - q->cq_head) % q->cq_size;
        if (delta > q->cq_pending) return false;
        q->cq_head = index; q->cq_pending -= delta;
        if (!q->sq_size) {
            refresh_irq(s);
            return true;
        }
    } else {
        pending = (q->sq_tail + q->sq_size - q->sq_head) % q->sq_size;
        delta = (index + q->sq_size - q->sq_tail) % q->sq_size;
        if (delta > q->sq_size - 1u - pending) return false;
        q->sq_tail = index;
    }
    return process_queue(s, id);
}

static bool nvme_read(struct T8015Storage *s, uint32_t off, unsigned size, uint64_t *out)
{
    /* Advertise a contiguous NVM queue, 4..16KiB pages, timeout 500ms,
     * no LSQ/NVMMU, no additional queues or command sets. */
    const uint64_t cap = 15u | (UINT64_C(1) << 16) |
                         (UINT64_C(1) << 24) | (UINT64_C(1) << 37) |
                         (UINT64_C(2) << 52);
    if (size == 8) {
        if (off == 0) *out = cap;
        else if (off == 0x28) *out = s->asq;
        else if (off == 0x30) *out = s->acq;
        else return false;
        return true;
    }
    if (size != 4) return false;
    switch (off) {
    case 0x00: *out = (uint32_t)cap; break;
    case 0x04: *out = (uint32_t)(cap >> 32); break;
    case 0x08: *out = UINT32_C(0x00010300); break;
    case 0x0c: case 0x10: *out = s->intmask; break;
    case 0x14: *out = s->cc; break;
    case 0x1c: *out = s->csts; break;
    case 0x24: *out = s->aqa; break;
    case 0x28: *out = (uint32_t)s->asq; break;
    case 0x2c: *out = s->asq >> 32; break;
    case 0x30: *out = (uint32_t)s->acq; break;
    case 0x34: *out = s->acq >> 32; break;
    case 0x1300: *out = 0; break; /* no firmware boot-status claim */
    default: return false;
    }
    return true;
}
static bool nvme_write(struct T8015Storage *s, uint32_t off, unsigned size, uint64_t value)
{
    uint32_t v = (uint32_t)value;
    if (size == 8) {
        if (s->cc & 1u) return false;
        if (off == 0x28) s->asq = value;
        else if (off == 0x30) s->acq = value;
        else return false;
        return true;
    }
    if (size != 4) return false;
    switch (off) {
    case 0x0c: s->intmask |= v; refresh_irq(s); return true;
    case 0x10: s->intmask &= ~v; refresh_irq(s); return true;
    case 0x14:
        if (!(v & 1u)) { nvme_disable(s); return true; }
        if (s->cc & 1u) {
            if ((s->csts & (NVME_READY | NVME_FATAL)) != NVME_READY) return false;
            if (s->cc == v) return true;
            /* The host quiesces submissions before normal shutdown. Only
             * SHN may change; do not execute blocked SQEs or pretend an
             * abrupt shutdown is implemented. Posted CQEs may still drain. */
            if ((s->cc & NVME_SHN_MASK) ||
                v != (s->cc | NVME_SHN_NORMAL) ||
                s->q[0].sq_head != s->q[0].sq_tail ||
                s->q[1].sq_head != s->q[1].sq_tail) return false;
            s->cc = v;
            if (!s->ops.disk_flush(s->opaque)) {
                s->csts |= NVME_FATAL;
                return false;
            }
            s->csts |= NVME_SHST_COMPLETE;
            return true;
        }
        return enable_controller(s, v);
    case 0x1000: return doorbell(s, 0, false, v);
    case 0x1004: return doorbell(s, 0, true, v);
    case 0x1008: return doorbell(s, 1, false, v);
    case 0x100c: return doorbell(s, 1, true, v);
    default: break;
    }
    if (s->cc & 1u) return false;
    switch (off) {
    case 0x24: s->aqa = v; break;
    case 0x28: s->asq = (s->asq & UINT64_C(0xffffffff00000000)) | v; break;
    case 0x2c: s->asq = (s->asq & UINT32_MAX) | ((uint64_t)v << 32); break;
    case 0x30: s->acq = (s->acq & UINT64_C(0xffffffff00000000)) | v; break;
    case 0x34: s->acq = (s->acq & UINT32_MAX) | ((uint64_t)v << 32); break;
    default: return false;
    }
    return true;
}
bool t8015_storage_mmio_read(struct T8015Storage *s, enum T8015StorageRegion region,
                             uint32_t off, unsigned size, uint64_t *out)
{
    struct T8015StorageMsg msg;
    if (!out || (size != 4 && size != 8) || (off & (size - 1u))) return false;
    *out = 0;
    switch (region) {
    case T8015_STORAGE_SART:
        if (size != 4) return false;
        if (off < 0x40) *out = s->sart_cfg[off / 4u];
        else if (off < 0x80) *out = s->sart_page[(off - 0x40) / 4u];
        else return false;
        return true;
    case T8015_STORAGE_MBOX:
        if (size == 4 && off == 0x108) {
            *out = !s->tx.count ? FIFO_EMPTY : s->tx.count == 16u ? FIFO_FULL : 0;
            return true;
        }
        if (size == 4 && off == 0x10c) {
            *out = !s->rx.count ? FIFO_EMPTY : s->rx.count == 16u ? FIFO_FULL : 0;
            return true;
        }
        if (size == 8 && off == 0x830 && s->rx.count) {
            *out = s->rx.entries[s->rx.head].word0; return true;
        }
        if (size == 8 && off == 0x838 && fifo_get(&s->rx, &msg)) {
            *out = msg.word1; refresh_irq(s); return true;
        }
        return false;
    case T8015_STORAGE_COPROC:
        if (size == 4 && off == 0x44) {
            *out = s->coproc_control; return true;
        }
        return false;
    case T8015_STORAGE_NVME: return nvme_read(s, off, size, out);
    }
    return false;
}
bool t8015_storage_mmio_write(struct T8015Storage *s, enum T8015StorageRegion region,
                              uint32_t off, unsigned size, uint64_t value)
{
    if ((size != 4 && size != 8) || (off & (size - 1u)) ||
        (size == 4 && value > UINT32_MAX)) return false;
    switch (region) {
    case T8015_STORAGE_SART:
        if (size != 4) return false;
        if (off < 0x40) {
            if (value & ~(uint64_t)(SART_FLAGS_MASK | SART_SIZE_MASK)) return false;
            s->sart_cfg[off / 4u] = (uint32_t)value;
        } else if (off < 0x80) {
            s->sart_page[(off - 0x40) / 4u] = (uint32_t)value;
        } else return false;
        return true;
    case T8015_STORAGE_MBOX:
        if (size != 8) return false;
        if (off == 0x800) {
            if (s->tx.count == 16u) return false;
            s->send0 = value; s->send0_valid = true; return true;
        }
        if (off == 0x808 && s->send0_valid && value <= UINT32_MAX &&
            fifo_put(&s->tx, (struct T8015StorageMsg){s->send0, (uint32_t)value})) {
            s->send0_valid = false; refresh_irq(s); return true;
        }
        return false;
    case T8015_STORAGE_COPROC:
        if (size != 4 || off != 0x44 || (value & ~UINT64_C(0x10))) return false;
        s->coproc_control = (uint32_t)value;
        if (!value) t8015_storage_set_data_path_ready(s, false);
        /* RUN is a request only. No invented firmware boot reply. */
        return true;
    case T8015_STORAGE_NVME: return nvme_write(s, off, size, value);
    }
    return false;
}
