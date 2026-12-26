/* SPDX-License-Identifier: GPL-3.0-or-later */
/*
 * Legacy isolated QTest caller-key AES fixture, plus explicit virtual
 * ordinary-only profile. V2 FIFO framing and barrier/tag/IRQ register use
 * are corroborated by the stock D22 consumer and public m1n1 experiments;
 * word byte order and bounded token, stop and fault policy are explicitly
 * virtual, not measured A11 reset or timing. No protected key service,
 * nonce/authorization, provider readiness, or default guest capability.
 * Consumer reference: 20F66 XNU driver barrier writer 0x626804c and
 * completion worker 0x62680d0; m1n1 1c6e5d8914628250709350418546f6bdc426f8cd
 * proxyclient/m1n1/hw/aes.py independently corroborates control/IRQ fields.
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/int128.h"
#include "qapi/error.h"
#include "exec/address-spaces.h"
#include "exec/memory.h"
#include "crypto/cipher.h"
#include "hw/arm/apple-t8015-aes-caller-key-probe.h"
#include "hw/arm/apple-t8015-aes-virtual-policy.h"
#include "hw/irq.h"
#include "hw/qdev-core.h"
#include "sysemu/block-backend.h"
#include "sysemu/qtest.h"
#include "sysemu/reset.h"

#define AES_BASE UINT64_C(0x22e008000)
#define AES_PAGE UINT64_C(0x1000)
#define AES_VIRTUAL_APERTURE UINT64_C(0x4000)
#define FIFO 0x200u
#define FIFO_LEVEL 0x24u
#define CONTROL 0x08u
#define IRQ_STATUS 0x18u
#define IRQ_ENABLE 0x1cu
#define COMPLETION 0x30u
#define IRQ_FLAG (1u << 5)
#define COMPLETION_CAPACITY 16u /* explicit virtual bound, not silicon depth */
/* Private synthetic controls, NOT Apple MMIO registers. */
#define FIXTURE_RESULT 0xff0u
#define FIXTURE_RESET 0xff4u
#define MAX_TRANSFER (1024u * 1024u)
#define COMMAND_WORDS 9u
#define KEY_HDR_MASK (UINT32_C(0xf0000000) | (1u<<27) | (3u<<22) | (1u<<20) | (3u<<16))
#define IV_HDR_MASK (UINT32_C(0xf0000000) | (3u<<26))
#define DATA_HDR_MASK (UINT32_C(0xf0000000) | (1u<<27) | (3u<<25) | 0xffffffu)
enum { IDLE, OK, UNSUPPORTED, INVALID, DMA_ERROR, CRYPTO_ERROR };
typedef struct FixtureKey {
    uint8_t bytes[32];
    unsigned length, mode;
    bool encrypt;
} FixtureKey;
typedef struct AESCallerFixture {
    MemoryRegion io, *ram;
    hwaddr ram_base;
    uint64_t ram_size;
    FixtureKey keys[2];
    uint8_t iv[2][16];
    bool iv_valid[2];
    uint32_t words[COMMAND_WORDS];
    unsigned have, want, result;
    bool virtual_mode, started, data_credit;
    qemu_irq irq;
    uint8_t tokens[COMPLETION_CAPACITY];
    unsigned token_head, token_count;
    uint32_t irq_status, irq_enable;
} AESCallerFixture;

static void wipe(void *data, size_t len)
{
    volatile uint8_t *p = data;
    while (len--) {
        *p++ = 0;
    }
}
static bool fixture_allowed(void)
{
    return qtest_enabled() && qtest_driver() && !blk_next(NULL);
}
static bool allowed(AESCallerFixture *s)
{
    return s->virtual_mode ? apple_t8015_aes_virtual_access_allowed() : fixture_allowed();
}
static void update_irq(AESCallerFixture *s)
{
    if (s->virtual_mode) {
        qemu_set_irq(s->irq, !!(s->irq_status & s->irq_enable & IRQ_FLAG));
    }
}
static void clear_virtual_completion(AESCallerFixture *s)
{
    wipe(s->tokens, sizeof(s->tokens));
    s->token_head = s->token_count = 0;
    s->data_credit = false;
    s->irq_status = 0;
    update_irq(s);
}
static void clear_state(AESCallerFixture *s)
{
    wipe(s->keys, sizeof(s->keys));
    wipe(s->iv, sizeof(s->iv));
    wipe(s->iv_valid, sizeof(s->iv_valid));
    wipe(s->words, sizeof(s->words));
    s->have = s->want = 0;
}
static void fixture_reset(void *opaque)
{
    AESCallerFixture *s = opaque;
    clear_state(s);
    if (s->virtual_mode) {
        s->started = false;
        s->irq_enable = 0;
        clear_virtual_completion(s);
    }
    s->result = IDLE;
}
static void fail(AESCallerFixture *s, unsigned result)
{
    clear_state(s);
    if (s->virtual_mode) {
        s->started = false;
        clear_virtual_completion(s);
    }
    s->result = result;
}
static bool dma_range(AESCallerFixture *s, uint64_t addr, size_t len,
                      bool write)
{
    MemoryRegionSection section;
    bool ok;
    const uint64_t limit = UINT64_C(1) << 36;
    if (!allowed(s) || !len || addr >= limit ||
        (uint64_t)len > limit - addr || addr < s->ram_base ||
        addr - s->ram_base >= s->ram_size ||
        (uint64_t)len > s->ram_size - (addr - s->ram_base)) {
        return false;
    }
    section = memory_region_find(get_system_memory(), addr, len);
    if (!section.mr) {
        return false;
    }
    ok = section.mr == s->ram &&
         section.offset_within_address_space == addr &&
         section.offset_within_region == addr - s->ram_base &&
         int128_eq(section.size, int128_make64(len)) &&
         memory_region_is_ram(section.mr) &&
         !memory_region_is_ram_device(section.mr) &&
         !memory_region_is_protected(section.mr) &&
         (!write || !section.readonly);
    memory_region_unref(section.mr);
    return ok;
}
static bool increment_counter(uint8_t counter[16])
{
    int i;
    for (i = 15; i >= 0; --i) {
        if (++counter[i] != 0) {
            return true;
        }
    }
    return false;
}
static unsigned cipher_data(AESCallerFixture *s, const FixtureKey *key,
                            unsigned ivslot, uint64_t src, uint64_t dst,
                            size_t n)
{
    QCryptoCipherAlgorithm alg;
    QCryptoCipherMode mode;
    QCryptoCipher *cipher = NULL;
    Error *err = NULL;
    uint8_t *input = NULL, *output = NULL;
    uint8_t counter[16] = {0}, stream[16] = {0};
    unsigned result = CRYPTO_ERROR;
    size_t off, j;

    if (!key->length || (key->mode && !s->iv_valid[ivslot])) {
        return INVALID;
    }
    if (!dma_range(s, src, n, false) || !dma_range(s, dst, n, true)) {
        return DMA_ERROR;
    }
    alg = key->length == 16 ? QCRYPTO_CIPHER_ALG_AES_128 :
          key->length == 24 ? QCRYPTO_CIPHER_ALG_AES_192 :
                              QCRYPTO_CIPHER_ALG_AES_256;
    /* Built-in QEMU supports actual AES ECB/CBC. CTR uses the same real ECB
     * block cipher with NIST SP 800-38A big-endian 128-bit counter, rather
     * than requiring an optional host crypto library. One-shot aligned
     * transfers only; no claims about physical continuation/register state. */
    mode = key->mode == 1 ? QCRYPTO_CIPHER_MODE_CBC : QCRYPTO_CIPHER_MODE_ECB;
    if (!qcrypto_cipher_supports(alg, mode)) {
        return CRYPTO_ERROR;
    }
    cipher = qcrypto_cipher_new(alg, mode, key->bytes, key->length, &err);
    if (!cipher) {
        goto out;
    }
    if (key->mode == 1 &&
        qcrypto_cipher_setiv(cipher, s->iv[ivslot], 16, &err) < 0) {
        goto out;
    }
    input = g_malloc(n);
    output = g_malloc(n);
    if (address_space_rw(&address_space_memory, src, MEMTXATTRS_UNSPECIFIED,
                         input, n, false) != MEMTX_OK) {
        result = DMA_ERROR;
        goto out;
    }
    if (key->mode == 2) {
        memcpy(counter, s->iv[ivslot], sizeof(counter));
        for (off = 0; off < n; off += 16) {
            if (qcrypto_cipher_encrypt(cipher, counter, stream, 16, &err) < 0) {
                goto out;
            }
            for (j = 0; j < 16; ++j) {
                output[off+j] = input[off+j] ^ stream[j];
            }
            if (off + 16 < n && !increment_counter(counter)) {
                result = INVALID;
                goto out;
            }
        }
    } else if ((key->encrypt ?
                qcrypto_cipher_encrypt(cipher, input, output, n, &err) :
                qcrypto_cipher_decrypt(cipher, input, output, n, &err)) < 0) {
        goto out;
    }
    /* No DMA write until the complete operation and both bounds are valid. */
    if (address_space_rw(&address_space_memory, dst, MEMTXATTRS_UNSPECIFIED,
                         output, n, true) != MEMTX_OK) {
        result = DMA_ERROR;
        goto out;
    }
    result = OK;
out:
    if (cipher) {
        qcrypto_cipher_free(cipher);
    }
    if (err) {
        error_free(err); /* no key/input material logging */
    }
    if (input) {
        wipe(input, n);
        g_free(input);
    }
    if (output) {
        wipe(output, n);
        g_free(output);
    }
    wipe(counter, sizeof(counter));
    wipe(stream, sizeof(stream));
    return result;
}
static void complete(AESCallerFixture *s)
{
    uint32_t h = s->words[0], op = h >> 28;
    unsigned j, slot, ivslot, result = OK;
    if (op == 1) {
        FixtureKey *key = &s->keys[(h >> 27) & 1];
        wipe(key, sizeof(*key));
        key->length = 16 + 8 * ((h >> 22) & 3);
        key->mode = (h >> 16) & 3;
        key->encrypt = (h >> 20) & 1;
        for (j = 0; j < key->length / 4; ++j) {
            stl_be_p(key->bytes + 4*j, s->words[1+j]);
        }
    } else if (op == 2) {
        ivslot = (h >> 26) & 3;
        for (j = 0; j < 4; ++j) {
            stl_be_p(s->iv[ivslot] + 4*j, s->words[1+j]);
        }
        s->iv_valid[ivslot] = true;
    } else if (op == 5) {
        uint32_t high = s->words[1];
        size_t n = h & 0xffffffu;
        uint64_t src = ((uint64_t)((high >> 16) & 0xffu) << 32) | s->words[2];
        uint64_t dst = ((uint64_t)(high & 0xffu) << 32) | s->words[3];
        slot = (h >> 27) & 1;
        ivslot = (h >> 25) & 3;
        if (high & ~UINT32_C(0x00ff00ff)) {
            result = INVALID;
        } else {
            result = cipher_data(s, &s->keys[slot], ivslot, src, dst, n);
            if (result == OK && s->virtual_mode) {
                s->data_credit = true;
            }
            if (result == OK && s->keys[slot].mode) {
                /* Explicit synthetic one-shot IV policy: no guessed chaining. */
                wipe(s->iv[ivslot], 16);
                s->iv_valid[ivslot] = false;
            }
        }
    } else if (op == 8 && s->virtual_mode) {
        /* Barrier token follows actual completed caller-key data only.
         * The tag and irq-request fields are observed stock framing.
         * One or more actual successful DATA commands since the last
         * barrier provide one completion credit (grouped segments).
         * This bounded policy is deliberately virtual, not silicon. */
        if (!s->data_credit || s->token_count == COMPLETION_CAPACITY) {
            result = INVALID;
        } else {
            unsigned tail = (s->token_head + s->token_count) % COMPLETION_CAPACITY;
            s->tokens[tail] = (uint8_t)h;
            s->token_count++;
            s->data_credit = false;
            if (h & (1u << 27)) {
                s->irq_status |= IRQ_FLAG;
            }
            update_irq(s);
        }
    } else {
        result = UNSUPPORTED;
    }
    if (result != OK) {
        fail(s, result);
        return;
    }
    wipe(s->words, sizeof(s->words));
    s->have = s->want = 0;
    s->result = OK;
}
static void fifo_word(AESCallerFixture *s, uint32_t word)
{
    unsigned op = word >> 28;
    if (s->result >= UNSUPPORTED) {
        return; /* terminal synthetic failure until explicit fixture reset */
    }
    if (!s->have) {
        /* Keep last completed synthetic result until a new command completes. */
        if (op == 1) {
            if (word & (7u << 24)) {
                fail(s, UNSUPPORTED); /* every non-caller selector */
                return;
            }
            if ((word & ~KEY_HDR_MASK) ||
                ((word >> 22) & 3) == 3 || ((word >> 16) & 3) == 3) {
                fail(s, INVALID);
                return;
            }
            s->want = 5 + 2 * ((word >> 22) & 3);
        } else if (op == 2) {
            if ((word & ~IV_HDR_MASK) || ((word >> 26) & 3) > 1) {
                fail(s, INVALID);
                return;
            }
            s->want = 5;
        } else if (op == 5) {
            unsigned len = word & 0xffffffu;
            if ((word & ~DATA_HDR_MASK) || ((word >> 25) & 3) > 1 ||
                !len || len > MAX_TRANSFER || (len & 15)) {
                fail(s, INVALID);
                return;
            }
            s->want = 4;
        } else if (op == 8 && s->virtual_mode) {
            if (word & ~UINT32_C(0xf80000ff)) {
                fail(s, INVALID);
                return;
            }
            s->want = 1;
        } else {
            fail(s, UNSUPPORTED);
            return;
        }
    }
    if (s->have >= COMMAND_WORDS || s->have >= s->want) {
        fail(s, INVALID);
        return;
    }
    s->words[s->have++] = word;
    if (s->have == s->want) {
        complete(s);
    }
}
static MemTxResult virtual_fault(AESCallerFixture *s, hwaddr addr,
                                  unsigned size, bool write, unsigned op,
                                  unsigned result)
{
    if (s->result < UNSUPPORTED) {
        fail(s, result);
    }
    apple_t8015_aes_virtual_boundary(AES_BASE + addr, size, write, op);
    return MEMTX_ERROR;
}
static MemTxResult io_read(void *opaque, hwaddr addr, uint64_t *value,
                           unsigned size, MemTxAttrs attrs)
{
    AESCallerFixture *s = opaque;
    (void)attrs;
    *value = 0;
    if (!allowed(s) || size != 4) {
        return s->virtual_mode ? virtual_fault(s, addr, size, false, 0, INVALID) : MEMTX_ERROR;
    }
    switch (addr) {
    case FIFO_LEVEL:
        /* Pending word count; virtual empty bit reflects actual parser state. */
        *value = (s->have << 8) | (s->virtual_mode && !s->have ? 2u : 0u);
        return MEMTX_OK;
    case FIXTURE_RESULT:
        if (!s->virtual_mode || fixture_allowed()) {
            *value = s->result;
            return MEMTX_OK;
        }
        break;
    case IRQ_STATUS:
        if (s->virtual_mode) {
            *value = s->irq_status;
            return MEMTX_OK;
        }
        break;
    case IRQ_ENABLE:
        if (s->virtual_mode) {
            *value = s->irq_enable;
            return MEMTX_OK;
        }
        break;
    case COMPLETION:
        if (s->virtual_mode) {
            if (!s->token_count) {
                *value = 0x100u; /* observed empty-token sentinel */
            } else {
                *value = s->tokens[s->token_head];
                s->tokens[s->token_head] = 0;
                s->token_head = (s->token_head + 1) % COMPLETION_CAPACITY;
                s->token_count--;
            }
            /* IRQ flag is W1C, independent of token consumption. */
            return MEMTX_OK;
        }
        break;
    default:
        break;
    }
    return s->virtual_mode ? virtual_fault(s, addr, size, false, 0, UNSUPPORTED) : MEMTX_ERROR;
}
static MemTxResult io_write(void *opaque, hwaddr addr, uint64_t value,
                            unsigned size, MemTxAttrs attrs)
{
    AESCallerFixture *s = opaque;
    (void)attrs;
    if (!allowed(s) || size != 4 || value > UINT32_MAX) {
        return s->virtual_mode ? virtual_fault(s, addr, size, true, 0, INVALID) : MEMTX_ERROR;
    }
    if (addr == FIXTURE_RESET && value == 1 && (!s->virtual_mode || fixture_allowed())) {
        fixture_reset(s);
        return MEMTX_OK;
    }
    if (addr == FIFO) {
        /* Only the command class is logged on a fault, never its body. */
        unsigned op = s->have ? s->words[0] >> 28 : (uint32_t)value >> 28;
        if (s->virtual_mode && (!s->started || s->result >= UNSUPPORTED)) {
            return virtual_fault(s, addr, size, true, op, INVALID);
        }
        fifo_word(s, (uint32_t)value);
        if (s->virtual_mode && s->result >= UNSUPPORTED) {
            apple_t8015_aes_virtual_boundary(AES_BASE + addr, size, true, op);
            return MEMTX_ERROR;
        }
        return MEMTX_OK;
    }
    if (s->virtual_mode && s->result < UNSUPPORTED) {
        if (addr == CONTROL && value == 1 && !s->started) {
            s->started = true;
            return MEMTX_OK;
        }
        if (addr == CONTROL && value == 2 && s->started && !s->have &&
            !s->data_credit && !s->token_count && !s->irq_status) {
            clear_state(s); /* explicit virtual stop/wipe policy */
            s->started = false;
            return MEMTX_OK;
        }
        if (addr == IRQ_STATUS && !(value & ~IRQ_FLAG)) {
            s->irq_status &= ~(uint32_t)value;
            update_irq(s);
            return MEMTX_OK;
        }
        if (addr == IRQ_ENABLE && !(value & ~IRQ_FLAG)) {
            s->irq_enable = (uint32_t)value;
            update_irq(s);
            return MEMTX_OK;
        }
    }
    return s->virtual_mode ? virtual_fault(s, addr, size, true, 0,
                                           addr == CONTROL && (value == 1 || value == 2) ? INVALID : UNSUPPORTED) : MEMTX_ERROR;
}
static const MemoryRegionOps ops = {
    .read_with_attrs = io_read, .write_with_attrs = io_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 4, .valid.max_access_size = 4,
    .impl.min_access_size = 4, .impl.max_access_size = 4,
};
/* Deliver even unexpected widths to the virtual boundary callback rather
 * than let the memory layer silently reject them before recording/stopping. */
static const MemoryRegionOps virtual_ops = {
    .read_with_attrs = io_read, .write_with_attrs = io_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid.min_access_size = 1, .valid.max_access_size = 8,
    .valid.unaligned = true,
    .impl.min_access_size = 1, .impl.max_access_size = 8,
    .impl.unaligned = true,
};

static XNUDTNode *child(XNUDTNode *parent, const char *name)
{
    XNUDTNode *found = NULL;
    GList *i;
    for (i = parent ? parent->children : NULL; i; i = i->next) {
        XNUDTNode *n = i->data;
        XNUDTProp *p = arm_get_xnu_devicetree_prop(n, "name");
        if (p && p->length == strlen(name)+1 &&
            !memcmp(p->value, name, p->length)) {
            if (found) return NULL;
            found = n;
        }
    }
    return found;
}
static bool word(XNUDTNode *n, const char *name, uint32_t expected)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == 4 && ldl_le_p(p->value) == expected;
}
static bool unique_link(XNUDTNode *parent, uint32_t phandle)
{
    unsigned count = 0;
    GList *it;
    for (it = parent ? parent->children : NULL; it; it = it->next) {
        count += word(it->data, "AAPL,phandle", phandle);
    }
    return count == 1;
}
static bool string(XNUDTNode *n, const char *name, const char *expected)
{
    XNUDTProp *p = n ? arm_get_xnu_devicetree_prop(n, name) : NULL;
    return p && p->length == strlen(expected)+1 &&
           !memcmp(p->value, expected, p->length);
}
static bool range_ok(XNUDTProp *r, uint64_t offset, uint64_t size, uint64_t expect)
{
    unsigned i, count = 0;
    if (!r || !r->length || r->length % 24) return false;
    for (i = 0; i < r->length; i += 24) {
        uint64_t start = ldq_le_p(r->value+i), phys = ldq_le_p(r->value+i+8);
        uint64_t span = ldq_le_p(r->value+i+16), delta;
        if (offset < start) continue;
        delta = offset-start;
        if (delta >= span || size > span-delta || delta > UINT64_MAX-phys ||
            size > UINT64_MAX-(phys+delta)) continue;
        if (phys+delta != expect) return false;
        ++count;
    }
    return count == 1;
}
bool apple_t8015_aes_virtual_topology(XNUDTNode *root, Error **errp)
{
    XNUDTNode *bus, *aes, *aic;
    XNUDTProp *reg, *ranges;
    uint32_t aid, eid;
    bus = child(root, "arm-io"); aes = child(bus, "aes"); aic = child(bus, "aic");
    reg = aes ? arm_get_xnu_devicetree_prop(aes, "reg") : NULL;
    ranges = bus ? arm_get_xnu_devicetree_prop(bus, "ranges") : NULL;
    if (string(root,"model","iPhone10,3") && string(root,"target-type","D22")) {
        aid = 28; eid = 41;
    } else if (string(root,"model","iPhone10,6") && string(root,"target-type","D221")) {
        aid = 30; eid = 43;
    } else {
        goto bad;
    }
    if (!aes || aes->nprops != 9 || aes->children ||
        !string(aes,"compatible","aes,s8000") || !string(aes,"device_type","aes") ||
        !word(aic,"AAPL,phandle",aid) || !unique_link(bus, aid) ||
        !word(aes,"AAPL,phandle",eid) || !unique_link(bus, eid) ||
        !word(aes,"interrupt-parent",aid) || !word(aes,"interrupts",302) ||
        !word(aes,"aes-version",2) || !word(aes,"clock-gates",89) ||
        !reg || reg->length != 32 ||
        ldq_le_p(reg->value) != 0x2e008000 ||
        ldq_le_p(reg->value+8) != 0x4000 ||
        ldq_le_p(reg->value+16) != 0x352d0000 ||
        ldq_le_p(reg->value+24) != 0x4000 ||
        !range_ok(ranges, 0x2e008000, 0x4000, AES_BASE) ||
        !range_ok(ranges, 0x352d0000, 0x4000, UINT64_C(0x2352d0000))) {
        goto bad;
    }
    return true;
bad:
    error_setg(errp, "ASTERION_D22_AES_CALLER_KEY_QTEST_LAYOUT_REJECTED: unexpected exact AES v2 topology");
    return false;
}
bool apple_t8015_aes_caller_key_qtest_prepare(bool requested, XNUDTNode *root,
                                             Error **errp)
{
    if (!requested) return true;
    if (!fixture_allowed()) {
        error_setg(errp, "ASTERION_D22_AES_CALLER_KEY_QTEST_REQUIRED: QTest accelerator and frontend without block backend");
        return false;
    }
    return apple_t8015_aes_virtual_topology(root, errp);
}
static bool create_fixture(bool requested, Object *owner, MemoryRegion *ram,
                           hwaddr base, bool virtual_mode, DeviceState *aic,
                           Error **errp)
{
    AESCallerFixture *s;
    MemoryRegionSection section;
    if (!requested) return true;
    if (!(virtual_mode ? apple_t8015_aes_virtual_access_allowed() : fixture_allowed()) ||
        (virtual_mode && !aic) || !ram || !memory_region_is_ram(ram) ||
        memory_region_is_ram_device(ram) || memory_region_is_protected(ram) ||
        memory_region_is_rom(ram) || !memory_region_size(ram) ||
        base >= (UINT64_C(1) << 36) ||
        memory_region_size(ram) > (UINT64_C(1) << 36)-base) {
        error_setg(errp, "ASTERION_D22_AES_CALLER_KEY_QTEST_CREATE_REJECTED: prerequisites");
        return false;
    }
    section = memory_region_find(get_system_memory(), AES_BASE,
                                 virtual_mode ? AES_VIRTUAL_APERTURE : AES_PAGE);
    if (section.mr) {
        memory_region_unref(section.mr);
        error_setg(errp, "ASTERION_D22_AES_CALLER_KEY_QTEST_CREATE_REJECTED: overlap");
        return false;
    }
    s = g_new0(AESCallerFixture, 1);
    s->virtual_mode = virtual_mode;
    if (virtual_mode) {
        /* Pinned AIC lacks canonical path: direct callbacks, as GPIO/USB. */
        s->irq = qdev_get_gpio_in(aic, 302);
    }
    s->ram = ram; s->ram_base = base; s->ram_size = memory_region_size(ram);
    memory_region_init_io(&s->io, owner, virtual_mode ? &virtual_ops : &ops, s,
                          virtual_mode ? "t8015.aes-virtual-ordinary" : "t8015.aes-caller-key-qtest",
                          virtual_mode ? AES_VIRTUAL_APERTURE : AES_PAGE);
    memory_region_add_subregion(get_system_memory(), AES_BASE, &s->io);
    fixture_reset(s);
    qemu_register_reset(fixture_reset, s);
    if (virtual_mode) {
        fprintf(stderr, "ASTERION_D22_AES_VIRTUAL_MAIN_MODE_ONLY: ordinary caller-key operations, protected classes unavailable\n");
    } else {
        fprintf(stderr, "ASTERION_D22_AES_CALLER_KEY_QTEST_MODE_ONLY: synthetic caller keys, not a guest crypto provider\n");
    }
    return true;
}
bool apple_t8015_aes_caller_key_qtest_create(bool requested, Object *owner,
                                            MemoryRegion *ram, hwaddr base,
                                            Error **errp)
{
    return create_fixture(requested, owner, ram, base, false, NULL, errp);
}
bool apple_t8015_aes_virtual_create(bool requested, Object *owner,
                                   MemoryRegion *ram, hwaddr base,
                                   DeviceState *aic, Error **errp)
{
    return create_fixture(requested, owner, ram, base, true, aic, errp);
}
