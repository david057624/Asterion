/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Narrow, translated-only T8015 primary DART core. No physical reset,
 * bypass, fault reflection, SMMU, or secure provider claim. */
#ifndef ASTERION_T8015_DART_CORE_H
#define ASTERION_T8015_DART_CORE_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define T8015_DART_MAX_SIDS 16u
#define T8015_DART_CACHE_SLOTS 16u
#define T8015_DART_PAGE_SIZE 4096u
#define T8015_DART_REGION_SIZE 0x4000u

/* Callback touches only this fixture's board RAM, never host/MMIO. */
typedef bool (*T8015DartRam)(void *opaque, uint64_t pa, void *buf,
                            size_t len, bool write);
typedef void (*T8015DartIrq)(void *opaque, bool level);

typedef struct T8015DartCache {
    uint32_t page;
    uint64_t leaf;
    bool valid;
} T8015DartCache;
typedef struct T8015DartCore {
    uint64_t ram_base, ram_size;
    T8015DartRam ram;
    T8015DartIrq irq;
    void *opaque;
    unsigned sid_count;
    uint32_t select;
    uint32_t tcr[T8015_DART_MAX_SIDS];
    uint32_t ttbr[T8015_DART_MAX_SIDS][4];
    T8015DartCache tlb[T8015_DART_MAX_SIDS][T8015_DART_CACHE_SLOTS];
    uint32_t error, fault_iova, fault_axi_id;
} T8015DartCore;

/* Fixture cold reset means no translated DMA until explicitly configured.
 * This is intentionally not a measured physical T8015 reset state. */
bool t8015_dart_init(T8015DartCore *d, unsigned sid_count, uint64_t ram_base,
                     uint64_t ram_size, T8015DartRam ram, T8015DartIrq irq,
                     void *opaque);
void t8015_dart_reset(T8015DartCore *d);
bool t8015_dart_mmio_read(T8015DartCore *d, uint32_t off, unsigned width,
                           uint32_t *value);
bool t8015_dart_mmio_write(T8015DartCore *d, uint32_t off, unsigned width,
                            uint32_t value);
/* A caller-supplied ordinary client identity is only fault metadata.
 * Access is restricted to one 4 KiB translated span; clients must split
 * at page boundaries. No DMA occurs on any rejected request. */
bool t8015_dart_transfer(T8015DartCore *d, unsigned sid, uint32_t axi_id,
                          uint64_t iova, void *data, size_t len, bool write);
#endif
