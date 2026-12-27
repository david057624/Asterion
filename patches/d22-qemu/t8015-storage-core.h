/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef ASTERION_T8015_STORAGE_CORE_H
#define ASTERION_T8015_STORAGE_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define T8015_STORAGE_QDEPTH 16u
#define T8015_STORAGE_MAX_XFER (128u * 1024u)
#define T8015_STORAGE_SART_ENTRIES 16u

/* These logical regions must be mapped only on a deliberately enabled
 * storage probe. The DT's complete MMIO windows are larger than the
 * implemented register subsets. Unsupported accesses return false. */
enum T8015StorageRegion {
    T8015_STORAGE_SART, T8015_STORAGE_MBOX, T8015_STORAGE_COPROC,
    T8015_STORAGE_NVME
};
struct T8015StorageOps {
    /* Every DMA must target guest RAM, never MMIO, ROM, or host address space.
     * Both validator and reader/writer are mandatory. Boolean success means
     * the complete requested length was transferred. */
    bool (*ram_valid)(void *, uint64_t, size_t, bool write);
    bool (*ram_read)(void *, uint64_t, void *, size_t);
    bool (*ram_write)(void *, uint64_t, const void *, size_t);
    bool (*disk_read)(void *, uint64_t, void *, size_t);
    bool (*disk_write)(void *, uint64_t, const void *, size_t);
    bool (*disk_flush)(void *);
    /* Physical AIC level routes, not an MSI vector. */
    void (*irq_level)(void *, unsigned irq, bool level);
};
struct T8015StorageQueue {
    uint64_t sq_addr, cq_addr;
    unsigned sq_size, cq_size, sq_head, sq_tail, cq_head, cq_tail, cq_pending;
    bool cq_phase, cq_irq;
};
struct T8015StorageMsg { uint64_t word0; uint32_t word1; };
struct T8015StorageFifo {
    struct T8015StorageMsg entries[16];
    unsigned head, count;
};
struct T8015Storage {
    struct T8015StorageOps ops;
    void *opaque;
    uint64_t bytes;
    unsigned lba_shift;
    bool read_only, transport_ready, write_cache_enabled;
    uint32_t sart_cfg[16], sart_page[16];
    struct T8015StorageFifo tx, rx;
    uint64_t send0;
    bool send0_valid;
    uint32_t coproc_control;
    uint32_t cc, csts, intmask, aqa;
    uint64_t asq, acq;
    struct T8015StorageQueue q[2];
    unsigned page_shift;
    uint8_t transfer[T8015_STORAGE_MAX_XFER];
};
bool t8015_storage_init(struct T8015Storage *, const struct T8015StorageOps *,
                        void *, uint64_t bytes, unsigned lba_shift, bool read_only);
void t8015_storage_reset(struct T8015Storage *);
/* Test-only transport harness, or future independently verified IOP
 * service implementation. This is deliberately not a guest MMIO flag.
 * It does NOT make the ANS firmware boot-status register report success. */
void t8015_storage_set_data_path_ready(struct T8015Storage *, bool ready);
bool t8015_storage_mmio_read(struct T8015Storage *, enum T8015StorageRegion,
                             uint32_t offset, unsigned size, uint64_t *);
bool t8015_storage_mmio_write(struct T8015Storage *, enum T8015StorageRegion,
                              uint32_t offset, unsigned size, uint64_t);
/* IOP service-facing FIFO API. No loopback, invented RTKit acknowledgements,
 * SEP operations, or boot authorization. The consumer/producer is external. */
bool t8015_storage_iop_pop(struct T8015Storage *, struct T8015StorageMsg *);
bool t8015_storage_iop_push(struct T8015Storage *, struct T8015StorageMsg);
bool t8015_storage_sart_allows(const struct T8015Storage *, uint64_t,
                              size_t, bool write);
#endif
