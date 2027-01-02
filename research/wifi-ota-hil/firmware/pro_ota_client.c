/*
 * GFX100S v2.13 Lightweight Wireless OTA Client & SD Diagnostic Logger (`pro_ota_client.c`)
 *
 * Direct-to-VM GXO1 v3 client with Stealth Knock + SHA-256-CTR + Encrypt-then-MAC verification.
 * Strictly freestanding ARMv7-A VFPv4-D16 pure-integer C:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math
 *   - ZERO libc / *UND*, ZERO 64-bit EABI division
 *   - ZERO internal NOR writes, ZERO stock BKUP NVRAM writes
 */

#include "pro_ota_client.h"
#ifdef PRO_STILLS
#include "pro_stills_hil.h"
#endif
#include "pro_bg_wifi.h"
#include "pro_ab_slots.h"
#include "pro_hw_diag_log.h"
#include "pro_hil_bridge.h"
#include "pro_native_menus.h"

#if defined(__has_include)
#  if __has_include("pro_ota_secret.h")
#    include "pro_ota_secret.h"
#  endif
#endif

#if defined(__arm__) && defined(__clang__) && !defined(PRO_OTA_HOST_TEST)
#  define OTA_NO_NEON  __attribute__((target("no-neon,no-d32")))
#  define OTA_NOINLINE __attribute__((noinline, target("no-neon,no-d32")))
#else
#  define OTA_NO_NEON
#  define OTA_NOINLINE __attribute__((noinline))
#endif

#ifndef PRO_OTA_BUILD_TAG
#  define PRO_OTA_BUILD_TAG 0x00000204u /* v0.2.4 */
#endif

/* F9 FIX: Must precede gfx_pro_ota_run_session() so --no-hw-probe strips GXO1_CMD_PUSH_HW_PROBE & "HWP1" completely! */
#ifndef PRO_OTA_ENABLE_HW_PROBE
#  define PRO_OTA_ENABLE_HW_PROBE 1
#endif

#ifndef PRO_OTA_DEFAULT_HOST_IP_BE
/* Fallback RFC 5737 TEST-NET-1 192.0.2.10 in network byte order (overridden by pro_ota_secret.h) */
#  define PRO_OTA_DEFAULT_HOST_IP_BE 0x0A0200C0u
#endif

#ifndef PRO_OTA_DEFAULT_HOST_PORT
#  define PRO_OTA_DEFAULT_HOST_PORT 18765u
#endif

#ifndef PRO_OTA_DEVICE_SECRET_INIT
#  define PRO_OTA_DEVICE_SECRET_INIT { 0u }
#endif

/* ============================================================================
 * 1. Pure-Integer Utilities, IEEE CRC-32, SHA-256 & HMAC-SHA256
 * ============================================================================ */

OTA_NOINLINE static void ota_memclr(void *dst, uint32_t len) {
    volatile uint8_t *p = (volatile uint8_t *)dst;
    for (uint32_t i = 0u; i < len; ++i) p[i] = 0u;
}

OTA_NOINLINE static void ota_memcpy(void *dst, const void *src, uint32_t len) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    if ((((uintptr_t)d | (uintptr_t)s) & 3u) == 0u) {
        uint32_t *dw = (uint32_t *)dst;
        const uint32_t *sw = (const uint32_t *)src;
        while (len >= 16u) {
            uint32_t w0 = sw[0], w1 = sw[1], w2 = sw[2], w3 = sw[3];
            dw[0] = w0; dw[1] = w1; dw[2] = w2; dw[3] = w3;
            dw += 4; sw += 4; len -= 16u;
            __asm__ volatile("" ::: "memory");
        }
        while (len >= 4u) {
            *dw++ = *sw++;
            len -= 4u;
            __asm__ volatile("" ::: "memory");
        }
        d = (uint8_t *)dw;
        s = (const uint8_t *)sw;
    }
    while (len > 0u) {
        *d++ = *s++;
        --len;
        __asm__ volatile("" ::: "memory");
    }
}

OTA_NO_NEON static uint32_t ota_ct_eq(const uint8_t *a, const uint8_t *b, uint32_t len) {
    uint32_t diff = 0u;
    for (uint32_t i = 0u; i < len; ++i) diff |= (uint32_t)(a[i] ^ b[i]);
    return (diff == 0u) ? 1u : 0u;
}

OTA_NO_NEON uint32_t gfx_pro_ota_crc32_init(void) { return 0xFFFFFFFFu; }

OTA_NO_NEON uint32_t gfx_pro_ota_crc32_update(uint32_t crc, const uint8_t *data, uint32_t len) {
    static const uint32_t k_crc32_tbl[256] = {
        0x00000000u,0x77073096u,0xEE0E612Cu,0x990951BAu,0x076DC419u,0x706AF48Fu,0xE963A535u,0x9E6495A3u,
        0x0EDB8832u,0x79DCB8A4u,0xE0D5E91Eu,0x97D2D988u,0x09B64C2Bu,0x7EB17CBDu,0xE7B82D07u,0x90BF1D91u,
        0x1DB71064u,0x6AB020F2u,0xF3B97148u,0x84BE41DEu,0x1ADAD47Du,0x6DDDE4EBu,0xF4D4B551u,0x83D385C7u,
        0x136C9856u,0x646BA8C0u,0xFD62F97Au,0x8A65C9ECu,0x14015C4Fu,0x63066CD9u,0xFA0F3D63u,0x8D080DF5u,
        0x3B6E20C8u,0x4C69105Eu,0xD56041E4u,0xA2677172u,0x3C03E4D1u,0x4B04D447u,0xD20D85FDu,0xA50AB56Bu,
        0x35B5A8FAu,0x42B2986Cu,0xDBBBC9D6u,0xACBCF940u,0x32D86CE3u,0x45DF5C75u,0xDCD60DCFu,0xABD13D59u,
        0x26D930ACu,0x51DE003Au,0xC8D75180u,0xBFD06116u,0x21B4F4B5u,0x56B3C423u,0xCFBA9599u,0xB8BDA50Fu,
        0x2802B89Eu,0x5F058808u,0xC60CD9B2u,0xB10BE924u,0x2F6F7C87u,0x58684C11u,0xC1611DABu,0xB6662D3Du,
        0x76DC4190u,0x01DB7106u,0x98D220BCu,0xEFD5102Au,0x71B18589u,0x06B6B51Fu,0x9FBFE4A5u,0xE8B8D433u,
        0x7807C9A2u,0x0F00F934u,0x9609A88Eu,0xE10E9818u,0x7F6A0DBBu,0x086D3D2Du,0x91646C97u,0xE6635C01u,
        0x6B6B51F4u,0x1C6C6162u,0x856530D8u,0xF262004Eu,0x6C0695EDu,0x1B01A57Bu,0x8208F4C1u,0xF50FC457u,
        0x65B0D9C6u,0x12B7E950u,0x8BBEB8EAu,0xFCB9887Cu,0x62DD1DDFu,0x15DA2D49u,0x8CD37CF3u,0xFBD44C65u,
        0x4DB26158u,0x3AB551CEu,0xA3BC0074u,0xD4BB30E2u,0x4ADFA541u,0x3DD895D7u,0xA4D1C46Du,0xD3D6F4FBu,
        0x4369E96Au,0x346ED9FCu,0xAD678846u,0xDA60B8D0u,0x44042D73u,0x33031DE5u,0xAA0A4C5Fu,0xDD0D7CC9u,
        0x5005713Cu,0x270241AAu,0xBE0B1010u,0xC90C2086u,0x5768B525u,0x206F85B3u,0xB966D409u,0xCE61E49Fu,
        0x5EDEF90Eu,0x29D9C998u,0xB0D09822u,0xC7D7A8B4u,0x59B33D17u,0x2EB40D81u,0xB7BD5C3Bu,0xC0BA6CADu,
        0xEDB88320u,0x9ABFB3B6u,0x03B6E20Cu,0x74B1D29Au,0xEAD54739u,0x9DD277AFu,0x04DB2615u,0x73DC1683u,
        0xE3630B12u,0x94643B84u,0x0D6D6A3Eu,0x7A6A5AA8u,0xE40ECF0Bu,0x9309FF9Du,0x0A00AE27u,0x7D079EB1u,
        0xF00F9344u,0x8708A3D2u,0x1E01F268u,0x6906C2FEu,0xF762575Du,0x806567CBu,0x196C3671u,0x6E6B06E7u,
        0xFED41B76u,0x89D32BE0u,0x10DA7A5Au,0x67DD4ACCu,0xF9B9DF6Fu,0x8EBEEFF9u,0x17B7BE43u,0x60B08ED5u,
        0xD6D6A3E8u,0xA1D1937Eu,0x38D8C2C4u,0x4FDFF252u,0xD1BB67F1u,0xA6BC5767u,0x3FB506DDu,0x48B2364Bu,
        0xD80D2BDAu,0xAF0A1B4Cu,0x36034AF6u,0x41047A60u,0xDF60EFC3u,0xA867DF55u,0x316E8EEFu,0x4669BE79u,
        0xCB61B38Cu,0xBC66831Au,0x256FD2A0u,0x5268E236u,0xCC0C7795u,0xBB0B4703u,0x220216B9u,0x5505262Fu,
        0xC5BA3BBEu,0xB2BD0B28u,0x2BB45A92u,0x5CB36A04u,0xC2D7FFA7u,0xB5D0CF31u,0x2CD99E8Bu,0x5BDEAE1Du,
        0x9B64C2B0u,0xEC63F226u,0x756AA39Cu,0x026D930Au,0x9C0906A9u,0xEB0E363Fu,0x72076785u,0x05005713u,
        0x95BF4A82u,0xE2B87A14u,0x7BB12BAEu,0x0CB61B38u,0x92D28E9Bu,0xE5D5BE0Du,0x7CDCEFB7u,0x0BDBDF21u,
        0x86D3D2D4u,0xF1D4E242u,0x68DDB3F8u,0x1FDA836Eu,0x81BE16CDu,0xF6B9265Bu,0x6FB077E1u,0x18B74777u,
        0x88085AE6u,0xFF0F6A70u,0x66063BCAu,0x11010B5Cu,0x8F659EFFu,0xF862AE69u,0x616BFFD3u,0x166CCF45u,
        0xA00AE278u,0xD70DD2EEu,0x4E048354u,0x3903B3C2u,0xA7672661u,0xD06016F7u,0x4969474Du,0x3E6E77DBu,
        0xAED16A4Au,0xD9D65ADCu,0x40DF0B66u,0x37D83BF0u,0xA9BCAE53u,0xDEBB9EC5u,0x47B2CF7Fu,0x30B5FFE9u,
        0xBDBDF21Cu,0xCABAC28Au,0x53B39330u,0x24B4A3A6u,0xBAD03605u,0xCDD70693u,0x54DE5729u,0x23D967BFu,
        0xB3667A2Eu,0xC4614AB8u,0x5D681B02u,0x2A6F2B94u,0xB40BBE37u,0xC30C8EA1u,0x5A05DF1Bu,0x2D02EF8Du
    };
    for (uint32_t i = 0u; i < len; ++i) {
        crc = (crc >> 8u) ^ k_crc32_tbl[(crc ^ (uint32_t)data[i]) & 0xFFu];
    }
    return crc;
}

OTA_NO_NEON uint32_t gfx_pro_ota_crc32_final(uint32_t crc) { return crc ^ 0xFFFFFFFFu; }

OTA_NO_NEON uint32_t gfx_pro_ota_crc32(const void *data, uint32_t len) {
    return gfx_pro_ota_crc32_final(
        gfx_pro_ota_crc32_update(gfx_pro_ota_crc32_init(), (const uint8_t *)data, len)
    );
}

/* ---- Compact Pure-Integer FIPS 180-4 SHA-256 (0 NEON, 0 div64, ~1.4 KB ARM) ---- */

OTA_NO_NEON static inline uint32_t sha_rotr(uint32_t x, uint32_t n) {
    return (x >> n) | (x << (32u - n));
}

OTA_NOINLINE static void sha256_transform(OtaSha256Ctx *ctx, const uint8_t blk[64]) {
    static const uint32_t K[64] = {
        0x428a2f98u,0x71374491u,0xb5c0fbcfu,0xe9b5dba5u,0x3956c25bu,0x59f111f1u,0x923f82a4u,0xab1c5ed5u,
        0xd807aa98u,0x12835b01u,0x243185beu,0x550c7dc3u,0x72be5d74u,0x80deb1feu,0x9bdc06a7u,0xc19bf174u,
        0xe49b69c1u,0xefbe4786u,0x0fc19dc6u,0x240ca1ccu,0x2de92c6fu,0x4a7484aau,0x5cb0a9dcu,0x76f988dau,
        0x983e5152u,0xa831c66du,0xb00327c8u,0xbf597fc7u,0xc6e00bf3u,0xd5a79147u,0x06ca6351u,0x14292967u,
        0x27b70a85u,0x2e1b2138u,0x4d2c6dfcu,0x53380d13u,0x650a7354u,0x766a0abbu,0x81c2c92eu,0x92722c85u,
        0xa2bfe8a1u,0xa81a664bu,0xc24b8b70u,0xc76c51a3u,0xd192e819u,0xd6990624u,0xf40e3585u,0x106aa070u,
        0x19a4c116u,0x1e376c08u,0x2748774cu,0x34b0bcb5u,0x391c0cb3u,0x4ed8aa4au,0x5b9cca4fu,0x682e6ff3u,
        0x748f82eeu,0x78a5636fu,0x84c87814u,0x8cc70208u,0x90befffau,0xa4506cebu,0xbef9a3f7u,0xc67178f2u
    };
    uint32_t w[16];
    for (uint32_t i = 0u; i < 16u; ++i) {
        w[i] = ((uint32_t)blk[i * 4u] << 24u) |
               ((uint32_t)blk[i * 4u + 1u] << 16u) |
               ((uint32_t)blk[i * 4u + 2u] << 8u) |
               ((uint32_t)blk[i * 4u + 3u]);
    }
    uint32_t a = ctx->h[0], b = ctx->h[1], c = ctx->h[2], d = ctx->h[3];
    uint32_t e = ctx->h[4], f = ctx->h[5], g = ctx->h[6], h = ctx->h[7];
    for (uint32_t i = 0u; i < 64u; ++i) {
        uint32_t wi;
        if (i < 16u) {
            wi = w[i];
        } else {
            uint32_t s0 = sha_rotr(w[(i - 15u) & 15u], 7u) ^ sha_rotr(w[(i - 15u) & 15u], 18u) ^ (w[(i - 15u) & 15u] >> 3u);
            uint32_t s1 = sha_rotr(w[(i - 2u) & 15u], 17u) ^ sha_rotr(w[(i - 2u) & 15u], 19u) ^ (w[(i - 2u) & 15u] >> 10u);
            wi = w[i & 15u] = w[i & 15u] + s0 + w[(i - 7u) & 15u] + s1;
        }
        uint32_t S1 = sha_rotr(e, 6u) ^ sha_rotr(e, 11u) ^ sha_rotr(e, 25u);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + K[i] + wi;
        uint32_t S0 = sha_rotr(a, 2u) ^ sha_rotr(a, 13u) ^ sha_rotr(a, 22u);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->h[0] += a; ctx->h[1] += b; ctx->h[2] += c; ctx->h[3] += d;
    ctx->h[4] += e; ctx->h[5] += f; ctx->h[6] += g; ctx->h[7] += h;
}

OTA_NO_NEON void gfx_pro_ota_sha256_init(OtaSha256Ctx *ctx) {
    ctx->h[0] = 0x6a09e667u; ctx->h[1] = 0xbb67ae85u;
    ctx->h[2] = 0x3c6ef372u; ctx->h[3] = 0xa54ff53au;
    ctx->h[4] = 0x510e527fu; ctx->h[5] = 0x9b05688cu;
    ctx->h[6] = 0x1f83d9abu; ctx->h[7] = 0x5be0cd19u;
    ctx->total_lo = 0u;
    ctx->total_hi = 0u;
    ctx->buf_len  = 0u;
}

OTA_NO_NEON void gfx_pro_ota_sha256_update(OtaSha256Ctx *ctx, const uint8_t *data, uint32_t len) {
    uint32_t prev = ctx->total_lo;
    ctx->total_lo += len;
    if (ctx->total_lo < prev) ctx->total_hi += 1u;
    uint32_t off = 0u;
    if (ctx->buf_len > 0u) {
        while (off < len && ctx->buf_len < 64u) {
            ctx->buf[ctx->buf_len++] = data[off++];
        }
        if (ctx->buf_len == 64u) {
            sha256_transform(ctx, ctx->buf);
            ctx->buf_len = 0u;
        }
    }
    while (off + 64u <= len) {
        sha256_transform(ctx, data + off);
        off += 64u;
    }
    while (off < len) {
        ctx->buf[ctx->buf_len++] = data[off++];
    }
}

OTA_NO_NEON void gfx_pro_ota_sha256_final(OtaSha256Ctx *ctx, uint8_t out32[32]) {
    uint32_t bits_lo = ctx->total_lo << 3u;
    uint32_t bits_hi = (ctx->total_hi << 3u) | (ctx->total_lo >> 29u);
    ctx->buf[ctx->buf_len++] = 0x80u;
    if (ctx->buf_len > 56u) {
        while (ctx->buf_len < 64u) ctx->buf[ctx->buf_len++] = 0u;
        sha256_transform(ctx, ctx->buf);
        ctx->buf_len = 0u;
    }
    while (ctx->buf_len < 56u) ctx->buf[ctx->buf_len++] = 0u;
    ctx->buf[56] = (uint8_t)(bits_hi >> 24u); ctx->buf[57] = (uint8_t)(bits_hi >> 16u);
    ctx->buf[58] = (uint8_t)(bits_hi >> 8u);  ctx->buf[59] = (uint8_t)(bits_hi);
    ctx->buf[60] = (uint8_t)(bits_lo >> 24u); ctx->buf[61] = (uint8_t)(bits_lo >> 16u);
    ctx->buf[62] = (uint8_t)(bits_lo >> 8u);  ctx->buf[63] = (uint8_t)(bits_lo);
    sha256_transform(ctx, ctx->buf);
    for (uint32_t i = 0u; i < 8u; ++i) {
        out32[i * 4u + 0u] = (uint8_t)(ctx->h[i] >> 24u);
        out32[i * 4u + 1u] = (uint8_t)(ctx->h[i] >> 16u);
        out32[i * 4u + 2u] = (uint8_t)(ctx->h[i] >> 8u);
        out32[i * 4u + 3u] = (uint8_t)(ctx->h[i]);
    }
}

OTA_NOINLINE void gfx_pro_ota_hmac_sha256(const uint8_t key[32],
                                          const uint8_t *a, uint32_t a_len,
                                          const uint8_t *b, uint32_t b_len,
                                          uint8_t out32[32]) {
    uint8_t pad[64];
    OtaSha256Ctx ctx;
    for (uint32_t i = 0u; i < 64u; ++i) pad[i] = (i < 32u ? key[i] : 0u) ^ 0x36u;
    gfx_pro_ota_sha256_init(&ctx);
    gfx_pro_ota_sha256_update(&ctx, pad, 64u);
    if (a && a_len) gfx_pro_ota_sha256_update(&ctx, a, a_len);
    if (b && b_len) gfx_pro_ota_sha256_update(&ctx, b, b_len);
    uint8_t inner[32];
    gfx_pro_ota_sha256_final(&ctx, inner);

    for (uint32_t i = 0u; i < 64u; ++i) pad[i] = (i < 32u ? key[i] : 0u) ^ 0x5Cu;
    gfx_pro_ota_sha256_init(&ctx);
    gfx_pro_ota_sha256_update(&ctx, pad, 64u);
    gfx_pro_ota_sha256_update(&ctx, inner, 32u);
    gfx_pro_ota_sha256_final(&ctx, out32);
    ota_memclr(pad, 64u);
    ota_memclr(inner, 32u);
}

OTA_NO_NEON static void ota_put_le32(uint8_t dst[4], uint32_t v) {
    dst[0] = (uint8_t)(v & 0xFFu);
    dst[1] = (uint8_t)((v >> 8u) & 0xFFu);
    dst[2] = (uint8_t)((v >> 16u) & 0xFFu);
    dst[3] = (uint8_t)((v >> 24u) & 0xFFu);
}

/* Optional KB-Gem-2 DVFS peak-clock bracket (weak so standalone host builds link cleanly) */
extern void gfx_pro_dvfs_boost_begin(void) __attribute__((weak));
extern void gfx_pro_dvfs_boost_end(void) __attribute__((weak));
#if PRO_OTA_ENABLE_HW_PROBE
extern void gfx_pro_hw_probe_note_peak_cal_once(void) __attribute__((weak));
#endif

OTA_NO_NEON static inline uint32_t ota_bswap32(uint32_t x) {
    return __builtin_bswap32(x);
}

/* Pure-integer SHA-256-CTR stream cipher (0 NEON, 0 div64, v0.4.20 S5 fast 32-bit word XOR):
 * keystream_block(blk_idx) = SHA256(key[32] || le32(stream_id) || le32(blk_idx)) */
OTA_NOINLINE void gfx_pro_ota_ctr_xor(const uint8_t key[32],
                                      uint32_t stream_id,
                                      uint32_t byte_offset,
                                      uint8_t *buf,
                                      uint32_t len) {
    if (!buf || len == 0u) return;
    /* v0.4.23 S-2: Raise DVFS boost threshold 256 B -> 4,096 B (-85% spurious 665 MHz boosts!) */
    uint8_t boosted = (len >= PRO_OTA_CTR_DVFS_MIN_BYTES && gfx_pro_dvfs_boost_begin != (void (*)(void))0) ? 1u : 0u;
    if (boosted != 0u) {
        gfx_pro_dvfs_boost_begin();
#if PRO_OTA_ENABLE_HW_PROBE
        /* v0.4.21 I1: Piggyback once-per-boot zero-write peak MHz calibration while 0x1E is held */
        if (gfx_pro_hw_probe_note_peak_cal_once != (void (*)(void))0) {
            gfx_pro_hw_probe_note_peak_cal_once();
        }
#endif
    }
    /* Single 64-byte FIPS 180-4 padded block for 40-byte CTR seed (40 * 8 = 320 = 0x0140 bits). */
    uint8_t blk[64];
    ota_memclr(blk, 64u);
    ota_memcpy(blk, key, 32u);
    ota_put_le32(blk + 32u, stream_id);
    blk[40] = 0x80u;
    blk[62] = 0x01u;
    blk[63] = 0x40u;

    uint32_t ks_w[8];
    uint8_t  ks_b[32];
    uint32_t cur_blk = 0xFFFFFFFFu;
    uint32_t i = 0u;

    while (i < len) {
        uint32_t abs_pos = byte_offset + i;
        uint32_t blk_idx = abs_pos >> 5u;
        uint32_t blk_off = abs_pos & 31u;

        if (blk_idx != cur_blk) {
            ota_put_le32(blk + 36u, blk_idx);
            OtaSha256Ctx sctx;
            gfx_pro_ota_sha256_init(&sctx);
            sha256_transform(&sctx, blk);
            for (uint32_t w = 0u; w < 8u; ++w) {
                uint32_t hv = sctx.h[w];
                ks_w[w] = ota_bswap32(hv);
                ks_b[w * 4u + 0u] = (uint8_t)(hv >> 24u);
                ks_b[w * 4u + 1u] = (uint8_t)(hv >> 16u);
                ks_b[w * 4u + 2u] = (uint8_t)(hv >> 8u);
                ks_b[w * 4u + 3u] = (uint8_t)(hv);
            }
            cur_blk = blk_idx;
        }

        uint32_t take = 32u - blk_off;
        if (take > (len - i)) take = len - i;

        /* Fast 32-bit word XOR when whole 32-byte keystream block & 4B-aligned dst */
        if (blk_off == 0u && take == 32u && (((uintptr_t)(buf + i)) & 3u) == 0u) {
            uint32_t *dw = (uint32_t *)(void *)(buf + i);
            dw[0] ^= ks_w[0]; dw[1] ^= ks_w[1]; dw[2] ^= ks_w[2]; dw[3] ^= ks_w[3];
            dw[4] ^= ks_w[4]; dw[5] ^= ks_w[5]; dw[6] ^= ks_w[6]; dw[7] ^= ks_w[7];
            i += 32u;
        } else {
            for (uint32_t k = 0u; k < take; ++k) {
                buf[i + k] ^= ks_b[blk_off + k];
            }
            i += take;
        }
    }
    ota_memclr(blk, 64u);
    ota_memclr(ks_w, 32u);
    ota_memclr(ks_b, 32u);
    if (boosted != 0u && gfx_pro_dvfs_boost_end != (void (*)(void))0) gfx_pro_dvfs_boost_end();
}

OTA_NO_NEON static uint32_t ota_ipv4_be(uint8_t a, uint8_t b, uint8_t c, uint8_t d) {
    return ((uint32_t)a) | ((uint32_t)b << 8u) | ((uint32_t)c << 16u) | ((uint32_t)d << 24u);
}

OTA_NO_NEON uint32_t gfx_pro_ota_parse_endpoint(const char *text, uint32_t len,
                                                uint32_t *out_ip_be, uint16_t *out_port) {
    if (!text || len == 0u || !out_ip_be || !out_port) return 0u;
    uint32_t pos = 0u;
    while (pos < len) {
        char ch = text[pos];
        if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n') { ++pos; continue; }
        if (ch == '#') { while (pos < len && text[pos] != '\n') ++pos; continue; }
        break;
    }
    uint8_t oct[4] = { 0u, 0u, 0u, 0u };
    for (uint32_t part = 0u; part < 4u; ++part) {
        uint32_t val = 0u, digits = 0u;
        while (pos < len && text[pos] >= '0' && text[pos] <= '9') {
            val = val * 10u + (uint32_t)(text[pos] - '0');
            if (val > 255u) return 0u;
            ++digits; ++pos;
        }
        if (digits == 0u) return 0u;
        oct[part] = (uint8_t)val;
        if (part < 3u) {
            if (pos >= len || text[pos] != '.') return 0u;
            ++pos;
        }
    }
    uint32_t port = PRO_OTA_DEFAULT_HOST_PORT;
    if (pos < len && text[pos] == ':') {
        ++pos;
        uint32_t pval = 0u, digits = 0u;
        while (pos < len && text[pos] >= '0' && text[pos] <= '9') {
            pval = pval * 10u + (uint32_t)(text[pos] - '0');
            if (pval > 65535u) return 0u;
            ++digits; ++pos;
        }
        if (digits == 0u || pval == 0u) return 0u;
        port = pval;
    }
    *out_ip_be = ota_ipv4_be(oct[0], oct[1], oct[2], oct[3]);
    *out_port  = (uint16_t)port;
    return 1u;
}

OTA_NO_NEON static char *ota_put_hex8(char *p, uint32_t v) {
    static const char k_hex[] = "0123456789ABCDEF";
    for (int sh = 28; sh >= 0; sh -= 4) *p++ = k_hex[(v >> (uint32_t)sh) & 0xFu];
    return p;
}

OTA_NO_NEON static void ota_build_path(char *dst, uint8_t drive, const char *rel) {
    dst[0] = (char)((drive >= 'A' && drive <= 'Z') ? drive : 'A');
    dst[1] = ':';
    dst[2] = '\\';
    uint32_t i = 0u;
    while (rel[i] != '\0' && i < 24u) { dst[3u + i] = rel[i]; ++i; }
    dst[3u + i] = '\0';
}

/* ============================================================================
 * 2. Wire Framing Helpers (GXO1)
 * ============================================================================ */

/* v0.4.20 S5 / v0.4.21 P2-4: Coalesced single-send TX staging buffer (24 B Gxo1Header + 4096 B chunk)
 * eliminates the 2-send Nagle + Delayed-ACK 200 ms stall on every GXO1 frame!
 * On bare-metal ARM, placed in verified-free Bank-0 SDRAM @ 0x04B18000 (+4,120 B Slot A/B headroom!). */
#if defined(__arm__) && !defined(PRO_OTA_HOST_TEST)
#  define ota_tx_coalesce_buf() ((uint8_t *)(uintptr_t)PRO_OTA_TX_COALESCE_ADDR)
#else
static uint8_t s_ota_tx_coalesce[sizeof(Gxo1Header) + GXO1_MAX_CHUNK];
#  define ota_tx_coalesce_buf() (s_ota_tx_coalesce)
#endif

typedef struct {
    ProOtaSharedState *st;
    const ProOtaHalOps *hal;
    int32_t fd;
    uint8_t *buf;
    uint32_t cap;
    const uint8_t *enc, *mac;
} OtaSession;

OTA_NOINLINE static int32_t ota_send_frame(OtaSession *s, uint16_t cmd, uint16_t flags,
                                          uint32_t seq, uint32_t total_len,
                                          const void *payload, uint32_t chunk_len) {
    const ProOtaHalOps *hal = s->hal;
    int32_t fd = s->fd;
    if (fd < 0) return -1;
    volatile uint32_t *wifi_up = &s->st->wifi_up;
    Gxo1Header hdr;
    hdr.magic     = GXO1_MAGIC;
    hdr.cmd       = cmd;
    hdr.flags     = flags;
    hdr.seq       = seq;
    hdr.total_len = total_len;
    hdr.chunk_len = chunk_len;
    hdr.crc32     = (chunk_len > 0u && payload) ? gfx_pro_ota_crc32(payload, chunk_len) : 0u;

    if (chunk_len == 0u || !payload) {
        return (hal->sock_send_all(fd, &hdr, (uint32_t)sizeof(hdr), wifi_up, hal->ctx) == 0) ? 0 : -1;
    }
    if (chunk_len <= GXO1_MAX_CHUNK) {
        uint8_t *tbuf = ota_tx_coalesce_buf();
        ota_memcpy(tbuf, &hdr, (uint32_t)sizeof(hdr));
        ota_memcpy(tbuf + sizeof(hdr), payload, chunk_len);
        return (hal->sock_send_all(fd, tbuf,
                                   (uint32_t)sizeof(hdr) + chunk_len,
                                   wifi_up, hal->ctx) == 0) ? 0 : -1;
    }
    if (hal->sock_send_all(fd, &hdr, (uint32_t)sizeof(hdr), wifi_up, hal->ctx) != 0) return -1;
    if (hal->sock_send_all(fd, payload, chunk_len, wifi_up, hal->ctx) != 0) return -1;
    return 0;
}

OTA_NOINLINE static int32_t ota_recv_frame(OtaSession *s, Gxo1Header *out_hdr, uint32_t *out_err) {
    const ProOtaHalOps *hal = s->hal;
    int32_t fd = s->fd;
    uint8_t *payload_buf = s->buf;
    uint32_t payload_cap = s->cap;
    volatile uint32_t *wifi_up = &s->st->wifi_up;
    if (hal->sock_recv_all(fd, out_hdr, (uint32_t)sizeof(*out_hdr), wifi_up, hal->ctx) != 0) {
        *out_err = GXO1_ERR_IO_TIMEOUT;
        return -1;
    }
    if (out_hdr->magic != GXO1_MAGIC) { *out_err = GXO1_ERR_BAD_MAGIC; return -1; }
    if (out_hdr->chunk_len > payload_cap) { *out_err = GXO1_ERR_BAD_LEN; return -1; }
    if (out_hdr->chunk_len > 0u) {
        if (hal->sock_recv_all(fd, payload_buf, out_hdr->chunk_len, wifi_up, hal->ctx) != 0) {
            *out_err = GXO1_ERR_IO_TIMEOUT;
            return -1;
        }
        if (gfx_pro_ota_crc32(payload_buf, out_hdr->chunk_len) != out_hdr->crc32) {
            *out_err = GXO1_ERR_BAD_CRC;
            return -1;
        }
    }
    *out_err = GXO1_OK;
    return 0;
}

/* ============================================================================
 * 3. SD Diagnostic Log Persistence (`A:\GFXDIAG.LOG`)
 * ============================================================================ */

/* Only CA writes these snapshots. Hook counters live in the permanent
 * state. Never block an ISR reader waiting for a preempted producer. */
static ProOtaDiag ota_diag, ota_live;
static uint32_t ota_seq, ota_tick;
static ProWifiBudget ota_events, ota_hooks;

#define OTA_LOAD(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)
#define OTA_PIN(x) __atomic_load_n(&(x), __ATOMIC_SEQ_CST)
#define OTA_STORE(x,v) __atomic_store_n(&(x), (v), __ATOMIC_SEQ_CST)

OTA_NOINLINE static void ota_snapshot(const ProOtaSharedState *st) {
    ota_diag.version = 1u;
    ota_diag.depth = OTA_LOAD(st->wlan_closing);
    ota_diag.generation = OTA_LOAD(st->generation);
    ota_diag.up = OTA_LOAD(st->wifi_up);
    ota_diag.mode = st->wifi_mode;
    ota_diag.link_kind = st->link_kind;
    ota_diag.settle = st->settle;
    ota_diag.drain_timeouts = OTA_LOAD(st->drain_timeouts);
    ota_diag.cursor = st->last_dlog_seq;
    ota_diag.pending = st->sdlog_bytes - st->sdlog_sent_off;
    ota_diag.log_epoch = st->log_epoch;
    ota_diag.dropped = ota_events.dropped + OTA_LOAD(ota_hooks.dropped);
    __atomic_fetch_add(&ota_seq, 1u, __ATOMIC_ACQ_REL);
    pro_wifi_copy_snapshot(&ota_live, &ota_diag, sizeof(ota_live), 1u);
    __atomic_fetch_add(&ota_seq, 1u, __ATOMIC_RELEASE);
}

OTA_NO_NEON uint32_t gfx_pro_ota_get_diag_snapshot(ProOtaDiag *out) {
    uint32_t seq = __atomic_load_n(&ota_seq, __ATOMIC_ACQUIRE);
    if (!out || (seq & 1u)) return 0u;
    pro_wifi_copy_snapshot(out, &ota_live, sizeof(*out), 0u);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (seq != __atomic_load_n(&ota_seq, __ATOMIC_RELAXED)) return 0u;
    out->tick = __atomic_load_n(&ota_tick, __ATOMIC_RELAXED);
    return out->version == 1u;
}

OTA_NOINLINE static uint32_t ota_report(ProOtaSharedState *st, uint32_t phase,
                                         uint32_t reason, uint32_t path) {
    ota_diag.phase = phase;
    ota_diag.reason = reason;
    ota_diag.path = path;
    ota_snapshot(st);
#if defined(__arm__) && !defined(PRO_OTA_HOST_TEST)
    static uint32_t last, generation, at;
    uint32_t key = reason | (path << 8) | ((uint32_t)ota_diag.link_kind << 12);
    if (key != last || ota_diag.generation != generation || ota_diag.tick - at >= 1000u) {
        at = ota_diag.tick;
        generation = ota_diag.generation;
        last = key;
        if (pro_wifi_budget(&ota_events, ota_diag.tick, 8u)) {
            gfx_pro_diag_mark(WIFI_OTA, generation, key | (phase << 16) |
                              ((uint32_t)ota_diag.up << 20) | ((uint32_t)ota_diag.mode << 21) |
                              ((uint32_t)ota_diag.flags << 24));
        }
    }
#endif
    return path;
}

/* Only OTA_POLL (once per worker iteration) can advance stability. The
 * probe, publication and every live operation must match that same token.
 * Never reinterpret a departing PCSS interface as a generic passive link. */
OTA_NOINLINE uint32_t pro_ota_radio_allowed(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                                            const ProOtaLinkOps *ops, uint32_t phase) {
    uint32_t gen = OTA_LOAD(st->generation);
    ProOtaRadio s;
    ops->sample(&s, ops->ctx);
    const ProBgWifiRadioStatus *r = &s.radio;
    pro_bg_wifi_signal_pcsh(bg, r->next_ui);
    uint32_t magic = OTA_LOAD(bg->magic);
    uint32_t valid = magic == PRO_BG_WIFI_STATE_MAGIC;
    uint32_t state = OTA_LOAD(bg->state);
    uint32_t hw = OTA_PIN(bg->in_hw_op);
    uint32_t owned = valid && OTA_LOAD(bg->bg_owned);
    uint32_t up = OTA_LOAD(st->wifi_up);
    uint32_t passive = up && !owned;
    uint32_t pcss = r->tether == 4u || r->pcss;
    uint32_t kind = pcss ? OTA_LINK_PCSS : owned ? OTA_LINK_BG : OTA_LINK_LEGACY;
    uint32_t same = gen == st->link_generation && s.handle == st->link_handle &&
                    kind == st->link_kind && (!pcss || r->ui == st->link_ui);
    uint32_t why;
    ota_diag.tick = s.now;
#if !defined(__arm__) || defined(PRO_OTA_HOST_TEST)
    __atomic_store_n(&ota_tick, s.now, __ATOMIC_RELAXED);
#endif
    ota_diag.media = (uint16_t)s.media;
    ota_diag.flags = !!s.active | (!!s.linked << 1) | (!!s.l2 << 2) | (!!s.handle << 3) |
                     (st->validated == 3u ? 0x10u : 0u) | (!!s.sta_ok << 5);
#define DENY_IF(cond, code) do { if (cond) { why = code; goto deny; } } while (0)
    DENY_IF(r->ovl51_loaded != 1u, OTA_UNLOADED);
    DENY_IF(OTA_PIN(st->wlan_closing), OTA_CLOSING);
    DENY_IF(valid && OTA_LOAD(bg->stop_req), OTA_STOP);

    DENY_IF(valid && OTA_LOAD(bg->yield_timed_out), OTA_TIMEOUT);
    DENY_IF(r->netdrv_inited && r->ptpip_owner != UINT32_MAX, OTA_OWNER);
    DENY_IF(s.sleeping, OTA_ASLEEP);
    DENY_IF(r->tether == 3u, OTA_FIXED);
    if (pcss) {
        DENY_IF(!valid || owned || r->tether != 4u || r->pcss != 1u ||
                pro_bg_wifi_mobile_active(r->mobile_wlan) || r->ui == 8u, OTA_STOCK);
        /* Real HW (0x01CBFC9B): steady state is 0 (no pending transition) or == ui. */
        DENY_IF(r->next_ui != 0u && r->next_ui != r->ui, OTA_MODE);
        DENY_IF(s.active != 1u || s.linked != 1u || s.l2 != 1u, OTA_ASSOC);
    } else {
        DENY_IF(!owned && st->link_kind == OTA_LINK_PCSS && gen == st->link_generation, OTA_MODE);
        DENY_IF(r->ui == 7u || r->next_ui == 7u ||
                (!passive && (pro_bg_wifi_mobile_active(r->mobile_wlan) || r->ui == 8u || r->next_ui == 8u)), OTA_STOCK);
        if (valid && !passive) {
            DENY_IF(OTA_LOAD(bg->yield_req), OTA_YIELD);
            uint32_t until = OTA_LOAD(bg->stock_busy_until_tick);
            DENY_IF(until && (int32_t)(pro_bg_wifi_deadline(bg, until) - s.now) > 0, OTA_LATCH);
        }
    }
    DENY_IF(!gfx_pro_ota_passive_sta_allowed(st, magic, state, owned, hw, s.handle),
            valid && hw ? OTA_HW : OTA_HANDLE);
    DENY_IF(gen != OTA_LOAD(st->generation) || OTA_PIN(st->wlan_closing), OTA_CHANGED);
    DENY_IF(phase != OTA_POLL && (!same || st->validated < 2u), OTA_CHANGED);
    /* MEDIA signals the caller at 00E27784 before clearing FileX at
     * 00E32D14. These gates pause admission, never invalidate a token
     * or interrupt a pinned socket. Real radio vetoes above take priority. */
    if (phase != OTA_SOCKET) {
        uint32_t capture = s.capture || r->drive == 12u || r->dmex_state || (r->interval & 32u);
        if (capture || s.media) {
            DENY_IF(!same && st->validated, OTA_CHANGED);
            if (pcss && !same) {
                st->link_kind = OTA_LINK_PCSS;
                st->link_generation = gen;
            }
            return ota_report(st, phase, capture ? OTA_CAPTURE : OTA_MEDIA, OTA_DENIED);
        }
    }
    if (phase == OTA_POLL) {
        if (!same || !st->validated) {
            st->link_generation = gen;
            st->link_handle = s.handle;
            st->link_kind = kind;
            st->link_ui = r->ui;
            st->settle = 0u;
            st->validated = pcss ? 1u : 2u;
            if (pcss) {
                OTA_STORE(st->wifi_up, 0u);
                return ota_report(st, phase, OTA_UNSTABLE, OTA_DENIED);
            }
        } else if (st->validated == 1u) st->validated = 2u;
        if (st->settle) {
            --st->settle;
            return ota_report(st, phase, OTA_SETTLE, OTA_DENIED);
        }
    } else if (phase >= OTA_SESSION) {
        DENY_IF(!up || st->validated != 3u || st->settle, OTA_NOT_UP);
    }
    return ota_report(st, phase, OTA_OK, owned ? OTA_BG :
                      st->validated == 3u && up ? OTA_STOCK_ESTABLISHED : OTA_STOCK_DISCOVERY);
deny:
    /* Only hard vetoes reach this point. Keep legacy AP announcements
     * across unavailable BG state. PCSS requires fresh proof. */
    if (pcss && !owned && s.handle) {
        /* Remember the scope even if the very first poll saw a live
         * owner. Mode exit alone is not a new generic STA interface. */
        st->link_kind = OTA_LINK_PCSS;
        st->link_generation = gen;
    }
    if (pcss || st->link_kind == OTA_LINK_PCSS || why == OTA_CHANGED || why == OTA_HANDLE) {
        st->validated = 0u;
        OTA_STORE(st->wifi_up, 0u);
    }
    return ota_report(st, phase, why, OTA_DENIED);
#undef DENY_IF
}

/* A reply may race only the FileX tail. Never wait through capture,
 * controller activity, a live owner or a generation change. */
OTA_NOINLINE uint32_t pro_ota_install_ready(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                                           const ProOtaLinkOps *ops,
                                           void (*delay)(uint32_t, void *)) {
    for (unsigned i = 0; ; ++i) {
        if (pro_ota_radio_allowed(st, bg, ops, OTA_INSTALL)) return 1u;
        if (i == 3u || ota_diag.reason != OTA_MEDIA ||
            (ota_diag.media & ~(PRO_MEDIA_BUSY_BIT_FILEX_0 | PRO_MEDIA_BUSY_BIT_FILEX_1))) return 0u;
        delay(1u, ops->ctx);
    }
}

/* KASAGO returns network-order words in little-endian ARM memory. */
static uint32_t ota_unicast(uint32_t addr) {
    uint32_t first = addr & 255u;
    return first && first != 127u && first < 224u && (addr & 0xffffu) != 0xfea9u;
}

OTA_NOINLINE uint32_t gfx_pro_ota_probe_link(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                                            const ProOtaLinkOps *ops) {
    uint32_t ip = 0u, gw = 0u, ok = 0u;
    OTA_STORE(st->in_sock_io, 1u);
    if (!pro_ota_radio_allowed(st, bg, ops, OTA_PROBE)) goto done;
    uint32_t dispatcher = ops->ip_config(st->link_handle, &ip, &gw, ops->ctx);
    if (!pro_ota_radio_allowed(st, bg, ops, OTA_PUBLISH)) goto done;
    uint32_t pcss = st->link_kind == OTA_LINK_PCSS;
    uint32_t fresh = !OTA_LOAD(st->wifi_up) || (pcss && st->validated != 3u);
    if ((pcss && (!ota_unicast(ip) || !ota_unicast(gw) || ip == gw)) ||
        (fresh && (!ip || (!gw && !dispatcher))) ||
        (!fresh && st->wifi_mode == 2u && !ip)) {
        if (pcss) OTA_STORE(st->wifi_up, 0u);
        st->validated = 2u;
        (void)ota_report(st, OTA_PUBLISH, OTA_NO_IP, OTA_DENIED);
        goto done;
    }
    st->validated = 3u;
    if (fresh) {
        st->wifi_mode = 2u;
        st->cfg_loaded = 0u;
        st->cooldown_ticks = 0u;
        st->settle = 15u;
        OTA_STORE(st->wifi_up, 1u);
    }
    /* If a transition started between the precheck and publication,
     * withdraw our store before releasing the reference to its drainer. */
    uint32_t published = pro_ota_radio_allowed(st, bg, ops, OTA_PUBLISH);
    if ((!published && ota_diag.reason != OTA_MEDIA && ota_diag.reason != OTA_CAPTURE) ||
        OTA_LOAD(st->generation) != st->link_generation || OTA_PIN(st->wlan_closing)) {
        OTA_STORE(st->wifi_up, 0u);
        st->validated = 0u;
        goto done;
    }
#if defined(__arm__) && !defined(PRO_OTA_HOST_TEST)
    if (fresh) gfx_pro_diag_mark(0x43u, 0u, 0u);
#endif
    ok = published && !fresh && !st->settle;
done:
    OTA_STORE(st->in_sock_io, 0u);
    return ok;
}

/* Wave 2 producer invalidates seq with ~ticket (wrong low six bits for
 * this slot), fills the payload, then release-publishes ticket. Verify
 * twice, including ticket zero. Never skip an in-flight reservation. */
OTA_NOINLINE static uint32_t ota_read_entry(const ProDiagRing *ring, uint32_t seq, ProDiagEntry *out) {
    const ProDiagEntry *e = &ring->entries[seq & (PRO_DIAG_RING_CAP - 1u)];
    if (__atomic_load_n(&e->seq, __ATOMIC_ACQUIRE) != seq) return 0u;
    out->seq = seq;
    out->stage = __atomic_load_n(&e->stage, __ATOMIC_RELAXED);
    out->arg0 = __atomic_load_n(&e->arg0, __ATOMIC_RELAXED);
    out->arg1 = __atomic_load_n(&e->arg1, __ATOMIC_RELAXED);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    return out->stage && __atomic_load_n(&e->seq, __ATOMIC_RELAXED) == seq;
}

static uint32_t ota_log_result(ProOtaSharedState *st, uint32_t rc, uint32_t count) {
    ota_diag.log_rc = (uint8_t)rc;
    if (rc >= OTA_LOG_OPEN && rc <= OTA_LOG_MOUNT) ++ota_diag.log_failures;
    ota_snapshot(st);
    return count;
}

static uint8_t ota_drive(const ProOtaHalOps *hal) {
    return hal->fs_drive_letter ? hal->fs_drive_letter(hal->ctx) : (uint8_t)'A';
}
static uint32_t ota_mount(const ProOtaHalOps *hal, uint8_t drive) {
    return hal->mount_id ? hal->mount_id(drive, hal->ctx) : 1u;
}

OTA_NOINLINE static uint32_t ota_flush(ProOtaSharedState *st, uint8_t *io_buf,
                                       const ProOtaHalOps *hal, uint32_t *touched) {
    if (!st || !io_buf || !hal || !hal->fs_open || !hal->fs_write || !hal->fs_close) return 0u;
    const void *ptr = (const void *)0;
    if (!hal->get_dlog_ring || !hal->get_dlog_ring(&ptr, hal->ctx) || !ptr)
        return ota_log_result(st, OTA_LOG_NO_RING, 0u);
    const ProDiagRing *ring = (const ProDiagRing *)ptr;
    if (__atomic_load_n(&ring->magic, __ATOMIC_ACQUIRE) != PRO_DIAG_RING_MAGIC)
        return ota_log_result(st, OTA_LOG_NO_RING, 0u);
    uint32_t head = __atomic_load_n(&ring->write_seq, __ATOMIC_ACQUIRE);
    ota_diag.head = head;
    uint32_t start = st->last_dlog_seq;
    if (head == start) return ota_log_result(st, OTA_LOG_OK, 0u);
    if (hal->is_card_busy && hal->is_card_busy(hal->ctx))
        return ota_log_result(st, OTA_LOG_BUSY, 0u);
    if (head - start > PRO_DIAG_RING_CAP) start = head - PRO_DIAG_RING_CAP;
    char *out = (char *)io_buf;
    uint32_t count = 0u;
    _Static_assert(PRO_DIAG_RING_CAP * 38u <= PRO_OTA_IO_BUF_SIZE, "DLOG buffer");
    while (start + count != head) {
        ProDiagEntry e;
        if (!ota_read_entry(ring, start + count, &e)) {
            ++ota_diag.log_retries;
            break;
        }
        *out++ = 'D'; *out++ = ',';
        out = ota_put_hex8(out, e.seq);   *out++ = ',';
        out = ota_put_hex8(out, e.stage); *out++ = ',';
        out = ota_put_hex8(out, e.arg0);  *out++ = ',';
        out = ota_put_hex8(out, e.arg1);  *out++ = '\n';
        ++count;
    }
    if (!count) return ota_log_result(st, OTA_LOG_SLOT, 0u);
    uint32_t bytes = (uint32_t)(out - (char *)io_buf);
    char path[32];
    uint8_t drv = ota_drive(hal);
    ota_diag.drive = drv;
    uint32_t mount = ota_mount(hal, drv);
    if (!mount || (drv != 'A' && drv != 'B')) {
        return ota_log_result(st, OTA_LOG_MOUNT, 0u);
    }
    ota_build_path(path, drv, "GFXDIAG.LOG");
    uint32_t changed = st->log_drive && (drv != st->log_drive || mount != st->log_mount);
    uint32_t offset = changed || st->sdlog_bytes > PRO_OTA_SDLOG_MAX_BYTES - bytes ?
                      0u : st->sdlog_bytes;
    /* Create only at boot, explicit clear, rollover or a new volume. An
     * append failure never falls back to create/truncate. */
    *touched = 1u;
    uint32_t h = hal->fs_open(path, offset ? 2u : 1u, hal->ctx);
    if (!h) return ota_log_result(st, OTA_LOG_OPEN, 0u);
    uint32_t rc = OTA_LOG_OK;
    if (offset && (!hal->fs_seek || hal->fs_seek(h, offset, 0u, hal->ctx)))
        rc = OTA_LOG_SEEK;
    else if (hal->fs_write(h, bytes, io_buf, hal->ctx) != (int32_t)bytes)
        rc = OTA_LOG_WRITE;
    if (hal->fs_close(h, hal->ctx) != 0) rc = OTA_LOG_CLOSE;
    if (drv != ota_drive(hal) || mount != ota_mount(hal, drv)) rc = OTA_LOG_MOUNT;
    if (rc != OTA_LOG_OK) return ota_log_result(st, rc, 0u);
    if (!offset) {
        st->sdlog_sent_off = 0u;
        ++st->log_epoch;
    }
    st->log_mount = mount;
    st->log_drive = drv;
    st->sdlog_bytes = offset + bytes;
    ota_diag.log_lost += start - st->last_dlog_seq;
    st->last_dlog_seq = start + count;
    return ota_log_result(st, start + count == head ? OTA_LOG_OK : OTA_LOG_SLOT, count);
}

OTA_NO_NEON uint32_t gfx_pro_ota_flush_sdlog(ProOtaSharedState *st, uint8_t *buf,
                                             const ProOtaHalOps *hal) {
    uint32_t touched;
    return ota_flush(st, buf, hal, &touched);
}

/* Nonzero means defer network work until the next worker tick, even
 * on an open error. A no-op flush does not cost a polling interval. */
OTA_NOINLINE uint32_t pro_ota_defer_file_io(ProOtaSharedState *st, uint8_t *buf,
                                            const ProOtaHalOps *hal, uint32_t config) {
    if (!config) {
        uint32_t touched = 0u;
        (void)ota_flush(st, buf, hal, &touched);
        return touched;
    }
    if (st->cfg_loaded) return 0u;
    if (hal->is_card_busy && hal->is_card_busy(hal->ctx)) return 1u;
    st->cfg_loaded = 1u;
    char path[32];
    ota_build_path(path, ota_drive(hal), "GFXOTA.CFG");
    uint32_t h = hal->fs_open(path, 0u, hal->ctx);
    if (h) {
        int32_t rd = hal->fs_read(h, 255u, buf, hal->ctx);
        if (!hal->fs_close(h, hal->ctx) && rd > 0)
            (void)gfx_pro_ota_parse_endpoint((const char *)buf, (uint32_t)rd,
                                             &st->cfg_ip_be, &st->cfg_port);
    }
    return 1u;
}

/* SD OTA staging and verified local installation. */
OTA_NOINLINE static uint32_t ota_open_write_trunc(const char *path, const ProOtaHalOps *hal) {
    if (!hal || !hal->fs_open) return 0u;
    uint32_t h = hal->fs_open(path, 1u, hal->ctx);
    if (h == 0u) {
        h = hal->fs_open(path, 2u, hal->ctx);
        if (h && (!hal->fs_seek || hal->fs_seek(h, 0u, 0u, hal->ctx))) {
            (void)hal->fs_close(h, hal->ctx);
            return 0u;
        }
    }
    return h;
}

/* The descriptor remains pinned through close. A verified local install
 * may outlive the radio, but must never use that descriptor again. */
OTA_NOINLINE static void ota_release(OtaSession *s) {
    if (s->fd < 0) return;
    s->hal->sock_close(s->fd, s->hal->ctx);
    s->fd = -1;
    __atomic_store_n(&s->st->in_sock_io, 0u, __ATOMIC_RELEASE);
}

OTA_NOINLINE static void ota_release_withdrawn(OtaSession *s) {
    if (!OTA_LOAD(s->st->wifi_up) || OTA_LOAD(s->st->wlan_closing)) ota_release(s);
}

OTA_NOINLINE static int32_t ota_ack(OtaSession *s, uint16_t action, uint32_t seq, uint32_t len) {
    return ota_send_frame(s, GXO1_CMD_ACK, action, seq, len, 0, 0u);
}

/* All four telemetry packets have the same trailing 16-byte MAC layout. */
OTA_NOINLINE static int32_t ota_telemetry(OtaSession *s, uint32_t stream, uint16_t cmd,
                                         uint32_t len, const char *tag) {
    uint32_t body = len - GXO1_MAC_LEN;
    uint8_t mac[32];
    gfx_pro_ota_ctr_xor(s->enc, stream, 0u, s->buf, body);
    gfx_pro_ota_hmac_sha256(s->mac, (const uint8_t *)tag, 4u, s->buf, body, mac);
    ota_memcpy(s->buf + body, mac, GXO1_MAC_LEN);
    ota_memclr(mac, sizeof(mac));
    return ota_send_frame(s, cmd, 0u, s->st->sessions_ok, len, s->buf, len);
}

typedef struct {
    uint32_t len, crc;
    const uint8_t *sha;
} OtaImage;

/* One chunk receiver for slot, HUD and staged SD files. Keep the original
 * stream IDs, offsets and verification order for all destinations. */
OTA_NOINLINE static uint32_t ota_receive_image(OtaSession *s, const OtaImage *im,
                                              uint32_t stream, uint8_t *dst, uint32_t h) {
    uint32_t crc = gfx_pro_ota_crc32_init(), off = 0u, err;
    OtaSha256Ctx sha;
    gfx_pro_ota_sha256_init(&sha);
    while (off < im->len) {
        Gxo1Header ch;
        if (ota_recv_frame(s, &ch, &err)) return err;
        uint32_t n = ch.chunk_len;
        if (ch.cmd != GXO1_CMD_DATA_CHUNK || ch.seq != off || !n || n > im->len - off)
            return GXO1_ERR_BAD_LEN;
        gfx_pro_ota_ctr_xor(s->enc, stream, off, s->buf, n);
        if (dst) ota_memcpy(dst + off, s->buf, n);
        else if (s->hal->fs_write(h, n, s->buf, s->hal->ctx) != (int32_t)n)
            return GXO1_ERR_SD_IO;
        crc = gfx_pro_ota_crc32_update(crc, s->buf, n);
        gfx_pro_ota_sha256_update(&sha, s->buf, n);
        off += n;
    }
    if (gfx_pro_ota_crc32_final(crc) != im->crc)
        return dst ? GXO1_ERR_VERIFY_FAIL : GXO1_ERR_BAD_CRC;
    uint8_t actual[32];
    gfx_pro_ota_sha256_final(&sha, actual);
    return ota_ct_eq(actual, im->sha, 32u) ? GXO1_OK : GXO1_ERR_VERIFY_FAIL;
}

/* With a destination, copy. Otherwise independently read back and
 * verify the file. A close failure cannot authorize the live pair. */
OTA_NOINLINE static uint32_t ota_sd_pass(OtaSession *s, const OtaImage *im,
                                        const char *src, const char *dst, uint32_t boot) {
    const ProOtaHalOps *hal = s->hal;
    ota_release_withdrawn(s);
    uint32_t hs = hal->fs_open(src, 0u, hal->ctx);
    if (!hs) return GXO1_ERR_SD_OPEN;
    uint32_t hd = dst ? ota_open_write_trunc(dst, hal) : 0u;
    uint32_t err = dst && !hd ? GXO1_ERR_SD_OPEN : GXO1_OK;
    uint32_t crc = gfx_pro_ota_crc32_init(), off = 0u, hyb = !boot;
    OtaSha256Ctx sha;
    gfx_pro_ota_sha256_init(&sha);
    while (!err && off < im->len) {
        ota_release_withdrawn(s);
        uint32_t n = im->len - off;
        if (n > s->cap) n = s->cap;
        if (hal->fs_read(hs, n, s->buf, hal->ctx) != (int32_t)n) {
            err = GXO1_ERR_SD_IO;
            break;
        }
        if (hd) {
            if (hal->fs_write(hd, n, s->buf, hal->ctx) != (int32_t)n) err = GXO1_ERR_SD_IO;
        } else {
            if (boot && off <= PRO_OTA_HYB2_OFFSET && off + n >= PRO_OTA_HYB2_OFFSET + 4u) {
                uint32_t magic;
                ota_memcpy(&magic, s->buf + (PRO_OTA_HYB2_OFFSET - off), 4u);
                hyb = magic == PRO_OTA_HYB2_MAGIC;
            }
            crc = gfx_pro_ota_crc32_update(crc, s->buf, n);
            gfx_pro_ota_sha256_update(&sha, s->buf, n);
        }
        off += n;
    }
    if (hd && hal->fs_close(hd, hal->ctx)) err = GXO1_ERR_SD_IO;
    if (hal->fs_close(hs, hal->ctx)) err = GXO1_ERR_SD_IO;
    if (err || dst) return err;
    if (!hyb) return GXO1_ERR_HYB2_MAGIC;
    if (gfx_pro_ota_crc32_final(crc) != im->crc) return GXO1_ERR_VERIFY_FAIL;
    uint8_t actual[32];
    gfx_pro_ota_sha256_final(&sha, actual);
    return ota_ct_eq(actual, im->sha, 32u) ? GXO1_OK : GXO1_ERR_VERIFY_FAIL;
}

#ifdef PRO_OTA_HOST_TEST
uint32_t pro_ota_test_sd_pass(ProOtaSharedState *st, const ProOtaHalOps *hal,
                              uint32_t copy, uint32_t crc, const uint8_t sha[32]) {
    uint8_t buf[16];
    OtaSession tx = {st, hal, 42, buf, sizeof(buf), 0, 0};
    const OtaImage image = {32u, crc, sha};
    uint32_t err = ota_sd_pass(&tx, &image, "A:\\FFINIT.TMP",
                               copy ? "A:\\FFINIT.BIN" : 0, 0u);
    ota_release(&tx);
    return err;
}
#endif

OTA_NOINLINE static uint32_t ota_sd_pair(OtaSession *s, const Gxo1SdOtaMeta *meta) {
    const ProOtaHalOps *hal = s->hal;
    const OtaImage images[] = {
        {meta->ffboot_len, meta->ffboot_crc32, meta->ffboot_sha256},
        {meta->ffinit_len, meta->ffinit_crc32, meta->ffinit_sha256}
    };
    uint8_t drive = ota_drive(hal);
    uint32_t mount = ota_mount(hal, drive);
    if (!mount || (drive != 'A' && drive != 'B')) return GXO1_ERR_CARD_BUSY;
    char tmp[2][32], live[32];
    for (unsigned i = 0; i < 2; ++i) {
        const OtaImage *im = images + i;
        if (ota_ack(s, GXO1_ACT_SD_OTA, i, im->len)) {
            ota_release(s);
            return GXO1_ERR_IO_TIMEOUT;
        }
        s->st->last_stage = 21u + i;
        ota_build_path(tmp[i], drive, i ? "FFINIT.TMP" : "FFBOOT.TMP");
        uint32_t h = ota_open_write_trunc(tmp[i], hal);
        if (!h) return GXO1_ERR_SD_OPEN;
        uint32_t err = ota_receive_image(s, im, i ? GXO1_STREAM_DATA_FFINIT :
                                         GXO1_STREAM_DATA_PRIMARY, 0, h);
        if (hal->fs_close(h, hal->ctx)) return GXO1_ERR_SD_IO;
        if (err) return err;
        err = ota_sd_pass(s, im, tmp[i], 0, !i);
        if (err) return err;
        if (s->fd < 0) return GXO1_ERR_IO_TIMEOUT;
    }
    /* Reject a takeover while staging. Once approved, finish both files
     * locally even if the descriptor is withdrawn at the copy boundary. */
    if ((hal->link_alive && !hal->link_alive(hal->ctx)) ||
        !OTA_LOAD(s->st->wifi_up) || OTA_LOAD(s->st->wlan_closing) ||
        drive != ota_drive(hal) || mount != ota_mount(hal, drive) ||
        (hal->is_card_busy && hal->is_card_busy(hal->ctx))) return GXO1_ERR_CARD_BUSY;
    for (unsigned i = 0; i < 2; ++i) {
        s->st->last_stage = 23u + i;
        ota_build_path(live, drive, i ? "FFINIT.BIN" : "FFBOOT.BIN");
        uint32_t err = ota_sd_pass(s, images + i, tmp[i], live, !i);
        if (err) return err;
        err = ota_sd_pass(s, images + i, live, 0, !i);
        if (err) return err;
    }
    ota_release_withdrawn(s);
    return GXO1_OK;
}

/* ============================================================================
 * 5. Core GXO1 v3 Stealth-Knock + E2E Encrypted Client Session State Machine
 * ============================================================================ */

OTA_NO_NEON uint32_t gfx_pro_ota_run_session(ProOtaSharedState *st, uint8_t *io_buf,
                                             uint32_t io_cap, const ProOtaHalOps *hal,
                                             uint32_t ip_be, uint16_t port) {
    if (!st || !io_buf || io_cap < sizeof(Gxo1HelloPayload) || !hal) return 0u;
    st->connect_attempts += 1u;
    st->last_stage = 1u;

    /* v0.4.17 Dekker barrier with wlan_down / ap_stop / bgw_wifi_close:
     * Publish in_sock_io=1 BEFORE reading wifi_up so KASAGO teardown NEVER frees
     * 0x18982000 or spins inside tfCloseInterface while our socket fd is open! */
    __atomic_store_n(&st->in_sock_io, 1u, __ATOMIC_SEQ_CST);
    if (__atomic_load_n(&st->wifi_up, __ATOMIC_SEQ_CST) == 0u ||
        __atomic_load_n(&st->wlan_closing, __ATOMIC_SEQ_CST) != 0u) {
        __atomic_store_n(&st->in_sock_io, 0u, __ATOMIC_RELEASE);
        st->last_stage = 2u;
        return 0u;
    }

    int32_t fd = hal->sock_connect(ip_be, port, &st->wifi_up, hal->ctx);
    if (fd < 0) {
        __atomic_store_n(&st->in_sock_io, 0u, __ATOMIC_RELEASE);
        st->last_stage = 2u;
        return 0u;
    }

    uint32_t ret_commit = 0u;
    uint32_t err = GXO1_OK;
    uint8_t secret[32], k_enc[32], k_mac[32], mac_full[32];
    OtaSession tx = {st, hal, fd, io_buf, io_cap, k_enc, k_mac};
    uint8_t client_nonce[16], server_nonce[16];
    ota_memclr(secret, 32u);
    ota_memclr(k_enc, 32u);
    ota_memclr(k_mac, 32u);
    ota_memclr(mac_full, 32u);
    ota_memclr(client_nonce, 16u);
    ota_memclr(server_nonce, 16u);
    if (hal->get_secret) hal->get_secret(secret, hal->ctx);

    /* 0A. Send 32-byte Stealth Knock (client_nonce[16] || HMAC(secret, "GXO1v3-KNK" || client_nonce)[:16]) */
    {
        uint32_t nonce_seed[4];
        st->nonce_seq += 1u;
        nonce_seed[0] = st->nonce_seq;
        nonce_seed[1] = hal->get_entropy32 ? hal->get_entropy32(hal->ctx) : st->connect_attempts;
        nonce_seed[2] = st->sessions_ok ^ (st->poll_divider << 16u);
        nonce_seed[3] = hal->get_entropy32 ? hal->get_entropy32(hal->ctx) : 0xA55A1234u;
        gfx_pro_ota_hmac_sha256(secret, (const uint8_t *)"GXO1v3-RNG", 10u,
                                (const uint8_t *)nonce_seed, 16u, mac_full);
        ota_memcpy(client_nonce, mac_full, 16u);
        ota_memclr(nonce_seed, 16u);

        uint8_t knock_pkt[GXO1_KNOCK_LEN];
        ota_memcpy(knock_pkt, client_nonce, 16u);
        gfx_pro_ota_hmac_sha256(secret, (const uint8_t *)"GXO1v3-KNK", 10u,
                                client_nonce, 16u, mac_full);
        ota_memcpy(knock_pkt + 16u, mac_full, 16u);
        if (hal->sock_send_all(fd, knock_pkt, GXO1_KNOCK_LEN, &st->wifi_up, hal->ctx) != 0) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
    }

    /* 0B. Receive & verify 32-byte Server Challenge (server_nonce[16] || chal_mac[16]) */
    {
        uint8_t chal_pkt[GXO1_CHALLENGE_LEN];
        if (hal->sock_recv_all(fd, chal_pkt, GXO1_CHALLENGE_LEN, &st->wifi_up, hal->ctx) != 0) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
        ota_memcpy(server_nonce, chal_pkt, 16u);
        uint8_t both_nonces[32];
        ota_memcpy(both_nonces, client_nonce, 16u);
        ota_memcpy(both_nonces + 16u, server_nonce, 16u);
        gfx_pro_ota_hmac_sha256(secret, (const uint8_t *)"GXO1v3-CHL", 10u,
                                both_nonces, 32u, mac_full);
        if (!ota_ct_eq(chal_pkt + 16u, mac_full, 16u)) {
            err = GXO1_ERR_AUTH_FAIL;
            goto cleanup;
        }

        /* Derive independent ephemeral 256-bit session keys (k_enc, k_mac) */
        uint8_t kdf_nonces[32];
        ota_memcpy(kdf_nonces, server_nonce, 16u);
        ota_memcpy(kdf_nonces + 16u, client_nonce, 16u);
        gfx_pro_ota_hmac_sha256(secret, (const uint8_t *)"GXO1v3-ENC", 10u, kdf_nonces, 32u, k_enc);
        gfx_pro_ota_hmac_sha256(secret, (const uint8_t *)"GXO1v3-MAC", 10u, kdf_nonces, 32u, k_mac);
        ota_memclr(both_nonces, 32u);
        ota_memclr(kdf_nonces, 32u);
    }

    /* 1. Build, Encrypt (SHA-256-CTR), & Encrypt-then-MAC HELLO */
    st->last_stage = 3u;
    Gxo1HelloPayload *hello = (Gxo1HelloPayload *)io_buf;
    ota_memclr(hello, (uint32_t)sizeof(*hello));
    if (hal->fill_hello) hal->fill_hello(hello, st, hal->ctx);
    hello->proto_ver = GXO1_PROTO_VER;
    ota_memcpy(hello->session_nonce, client_nonce, 16u);

    if (ota_telemetry(&tx, GXO1_STREAM_HELLO, GXO1_CMD_HELLO,
                      sizeof(*hello), "HLLO") != 0) {
        err = GXO1_ERR_IO_TIMEOUT;
        goto cleanup;
    }

    /* 1B. Optional Read-Only BISCOM + LEVELSENS Snapshot (Encrypted + EtM) */
    if (hal->fill_bis_snap) {
        Gxo1BisSnapPayload *bis = (Gxo1BisSnapPayload *)io_buf;
        ota_memclr(bis, (uint32_t)sizeof(*bis));
        bis->magic = GXO1_BIS_SNAP_MAGIC;
        hal->fill_bis_snap(bis, hal->ctx);
        if (ota_telemetry(&tx, GXO1_STREAM_BIS_SNAP, GXO1_CMD_PUSH_BIS,
                          sizeof(*bis), "BISS") != 0) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
    }

    /* 1C. Optional Extended M1 + M2 + M3 Diagnostics Snapshot (Encrypted + EtM) */
    if (hal->fill_diag_ext && io_cap >= sizeof(Gxo1DiagExtPayload)) {
        Gxo1DiagExtPayload *dext = (Gxo1DiagExtPayload *)io_buf;
        ota_memclr(dext, (uint32_t)sizeof(*dext));
        dext->magic = GXO1_DIAG_EXT_MAGIC;
        if (hal->fill_diag_ext(dext, hal->ctx) != 0u) {
            if (ota_telemetry(&tx, GXO1_STREAM_DIAG_EXT, GXO1_CMD_PUSH_DIAG_EXT,
                              sizeof(*dext), "DXT1") != 0) {
                err = GXO1_ERR_IO_TIMEOUT;
                goto cleanup;
            }
        }
    }

#if PRO_OTA_ENABLE_HW_PROBE
    /* 1D. [TEMP-HW-PROBE] Optional One-Shot / Delta Read-Only HW & FW Capability Probe (4,096 B "HWP2", 1 Coalesced Frame) */
    if (hal->fill_hw_probe && io_cap >= (uint32_t)sizeof(Gxo1HwProbePayload)) {
        Gxo1HwProbePayload *hwp = (Gxo1HwProbePayload *)io_buf;
        if (hal->fill_hw_probe(hwp, hal->ctx) != 0u) {
            if (ota_telemetry(&tx, GXO1_STREAM_HW_PROBE, GXO1_CMD_PUSH_HW_PROBE,
                              sizeof(*hwp), "HWP2") != 0) {
                err = GXO1_ERR_IO_TIMEOUT;
                goto cleanup;
            }
        }
    }
#endif

#ifdef PRO_STILLS
    const Gxo1HilTestRes *hil = gfx_pro_stills_hil_has_unsent_result();
    uint8_t receipt[32];
    if (hil) {
        ota_memcpy(io_buf, hil, 64);
        if (ota_telemetry(&tx, GXO1_STREAM_HIL_RES, GXO1_CMD_PUSH_HIL_RES,
                          sizeof(*hil), "HILR")) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
        gfx_pro_ota_hmac_sha256(k_mac, (const uint8_t *)"HACK", 4, io_buf+64, 16, receipt);
    }
#endif

    /* 2. Stream encrypted unread bytes of A:\GFXDIAG.LOG + authenticated SDLOG_END MAC */
    st->last_stage = 4u;
    OtaSha256Ctx sdlog_sha;
    gfx_pro_ota_sha256_init(&sdlog_sha);
    uint32_t sdlog_tx_bytes = 0u;
    if (hal->skip_sdlog == 0u &&
        st->sdlog_bytes > st->sdlog_sent_off &&
        hal->fs_open && hal->fs_read && hal->fs_close &&
        (!hal->is_card_busy || hal->is_card_busy(hal->ctx) == 0u)) {
        char path[32];
        uint8_t drv = hal->fs_drive_letter ? hal->fs_drive_letter(hal->ctx) : (uint8_t)'A';
        ota_build_path(path, drv, "GFXDIAG.LOG");
        uint32_t same = !st->log_drive || (drv == st->log_drive && st->log_mount &&
                                          st->log_mount == ota_mount(hal, drv));
        uint32_t h = same ? hal->fs_open(path, 0u, hal->ctx) : 0u;
        if (h != 0u) {
            uint32_t off = st->sdlog_sent_off;
            uint32_t ready = !off || (hal->fs_seek && !hal->fs_seek(h, off, 0u, hal->ctx));
            while (ready && off < st->sdlog_bytes) {
                uint32_t want = st->sdlog_bytes - off;
                if (want > io_cap) want = io_cap;
                int32_t rd = hal->fs_read(h, want, io_buf, hal->ctx);
                if (rd <= 0) break;
                gfx_pro_ota_sha256_update(&sdlog_sha, io_buf, (uint32_t)rd);
                gfx_pro_ota_ctr_xor(k_enc, GXO1_STREAM_SDLOG, sdlog_tx_bytes, io_buf, (uint32_t)rd);
                if (ota_send_frame(&tx, GXO1_CMD_PUSH_SDLOG, 0u, sdlog_tx_bytes, st->sdlog_bytes,
                                   io_buf, (uint32_t)rd) != 0) {
                    (void)hal->fs_close(h, hal->ctx);
                    err = GXO1_ERR_IO_TIMEOUT;
                    goto cleanup;
                }
                off += (uint32_t)rd;
                sdlog_tx_bytes += (uint32_t)rd;
            }
            if (!hal->fs_close(h, hal->ctx)) st->sdlog_sent_off = off;
        }
    }
    {
        uint8_t sdlog_hdr[8];
        sdlog_hdr[0] = 'S'; sdlog_hdr[1] = 'D'; sdlog_hdr[2] = 'L'; sdlog_hdr[3] = 'G';
        ota_put_le32(sdlog_hdr + 4u, sdlog_tx_bytes);
        uint8_t sdlog_dig[32];
        gfx_pro_ota_sha256_final(&sdlog_sha, sdlog_dig);
        gfx_pro_ota_hmac_sha256(k_mac, sdlog_hdr, 8u, sdlog_dig, 32u, mac_full);
        if (ota_send_frame(&tx, GXO1_CMD_SDLOG_END, 0u, sdlog_tx_bytes,
                           st->sdlog_bytes, mac_full, GXO1_MAC_LEN) != 0) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
    }

    /* 2B. Optional Encrypted Live/Playback AI Preview JPEG Upload (Fast / Deep Line) */
#ifndef PRO_STILLS
    uint32_t ai_tx_start_tick = hal->get_tick_10ms ? hal->get_tick_10ms(hal->ctx) : 0u;
    if (hal->take_ai_frame) {
        uint32_t ai_req_kind = 0u, jpeg_len = 0u;
        uint8_t *jpeg_ptr = (uint8_t *)0;
        uint32_t take_rc = hal->take_ai_frame(&ai_req_kind, &jpeg_ptr, &jpeg_len, hal->ctx);
        if (take_rc != 0u) {
            OtaSha256Ctx ai_sha;
            gfx_pro_ota_sha256_init(&ai_sha);
            uint32_t off = 0u;
            if (take_rc == 1u && ai_req_kind != 0u && jpeg_ptr != (uint8_t *)0 && jpeg_len > 0u) {
                while (off < jpeg_len) {
                    uint32_t want = jpeg_len - off;
                    if (want > io_cap) want = io_cap;
                    ota_memcpy(io_buf, jpeg_ptr + off, want);
                    gfx_pro_ota_sha256_update(&ai_sha, io_buf, want);
                    gfx_pro_ota_ctr_xor(k_enc, GXO1_STREAM_AI_FRAME, off, io_buf, want);
                    if (ota_send_frame(&tx, GXO1_CMD_AI_FRAME, (uint16_t)ai_req_kind,
                                       off, jpeg_len, io_buf, want) != 0) {
                        err = GXO1_ERR_IO_TIMEOUT;
                        goto cleanup;
                    }
                    off += want;
                }
            } else {
                ai_req_kind = 0u;
                jpeg_len    = 0u;
            }
            uint8_t ai_hdr[12];
            ai_hdr[0] = 'A'; ai_hdr[1] = 'I'; ai_hdr[2] = 'F'; ai_hdr[3] = 'R';
            ota_put_le32(ai_hdr + 4u, ai_req_kind);
            ota_put_le32(ai_hdr + 8u, jpeg_len);
            uint8_t ai_dig[32];
            gfx_pro_ota_sha256_final(&ai_sha, ai_dig);
            gfx_pro_ota_hmac_sha256(k_mac, ai_hdr, 12u, ai_dig, 32u, mac_full);
            if (ota_send_frame(&tx, GXO1_CMD_AI_END, (uint16_t)ai_req_kind,
                               jpeg_len, jpeg_len, mac_full, GXO1_MAC_LEN) != 0) {
                err = GXO1_ERR_IO_TIMEOUT;
                goto cleanup;
            }
        }
    }

#endif
    /* 3. Receive, verify Encrypt-then-MAC (k_mac), and decrypt Server DECISION (k_enc) */
    st->last_stage = 5u;
    Gxo1Header dhdr;
#ifdef PRO_STILLS
    if (hil) {
        if (ota_recv_frame(&tx, &dhdr, &err)) goto cleanup;
        if (dhdr.cmd != GXO1_CMD_ACK || dhdr.flags != GXO1_CMD_PUSH_HIL_RES ||
            dhdr.seq != hil->test_id || dhdr.chunk_len != 16 || dhdr.total_len != 16 ||
            !ota_ct_eq(io_buf, receipt, 16)) {
            err = GXO1_ERR_AUTH_FAIL;
            goto send_err;
        }
        gfx_pro_stills_hil_mark_sent();
    }
#endif
    if (ota_recv_frame(&tx, &dhdr, &err) != 0) goto cleanup;
    if (dhdr.cmd != GXO1_CMD_DECISION || dhdr.chunk_len < GXO1_MAC_LEN) {
        err = GXO1_ERR_BAD_MAGIC;
        goto send_err;
    }
    {
        uint8_t auth_prefix[8];
        auth_prefix[0] = 'D'; auth_prefix[1] = 'E'; auth_prefix[2] = 'C'; auth_prefix[3] = 'N';
        auth_prefix[4] = (uint8_t)(dhdr.cmd & 0xFFu);
        auth_prefix[5] = (uint8_t)(dhdr.cmd >> 8u);
        auth_prefix[6] = (uint8_t)(dhdr.flags & 0xFFu);
        auth_prefix[7] = (uint8_t)(dhdr.flags >> 8u);
        uint32_t body_len = dhdr.chunk_len - GXO1_MAC_LEN;
        gfx_pro_ota_hmac_sha256(k_mac, auth_prefix, 8u,
                                io_buf + GXO1_MAC_LEN, body_len, mac_full);
        if (!ota_ct_eq(io_buf, mac_full, GXO1_MAC_LEN)) {
            err = GXO1_ERR_AUTH_FAIL;
            goto send_err;
        }
        if (body_len > 0u) {
            gfx_pro_ota_ctr_xor(k_enc, GXO1_STREAM_DECISION, 0u, io_buf + GXO1_MAC_LEN, body_len);
        }
    }

    const uint8_t *dbody = io_buf + GXO1_MAC_LEN;
    uint32_t dbody_len   = dhdr.chunk_len - GXO1_MAC_LEN;

    if (dhdr.flags == GXO1_ACT_IDLE) {
        st->last_decision_active = 0u;
        st->sessions_ok += 1u;
        st->last_err = GXO1_OK;
        st->last_stage = 6u;
        goto cleanup;
    }
    st->last_decision_active = 1u;

#ifdef PRO_STILLS
    if (dhdr.flags == GXO1_ACT_HIL_TEST) {
        Gxo1HilTestReq req;
        if (dbody_len != sizeof(req)) { err = GXO1_ERR_BAD_LEN; goto send_err; }
        ota_memcpy(&req, dbody, sizeof(req));
        uint32_t rc = gfx_pro_stills_hil_submit(&req);
        if (ota_ack(&tx, GXO1_ACT_HIL_TEST, req.test_id, rc)) err = GXO1_ERR_IO_TIMEOUT;
        else { ++st->sessions_ok; st->last_err = GXO1_OK; }
        goto cleanup;
    }
#endif
    if (dhdr.flags == GXO1_ACT_CLEAR_SDLOG) {
        st->sdlog_bytes = 0u;
        st->sdlog_sent_off = 0u;
        (void)ota_ack(&tx, GXO1_ACT_CLEAR_SDLOG, 0u, 0u);
        st->sessions_ok += 1u;
        st->last_err = GXO1_OK;
        goto cleanup;
    }

    /* 4A. Encrypted & Authenticated Instant RAM A/B Hot-Swap */
    if (dhdr.flags == GXO1_ACT_HOTSWAP) {
        st->last_stage = 10u;
        if (dbody_len != (uint32_t)sizeof(Gxo1HotSwapMeta)) { err = GXO1_ERR_BAD_LEN; goto send_err; }

        uint32_t m_words[4];
        uint8_t  expected_sha[32];
        ota_memcpy(m_words, dbody, 16u);
        ota_memcpy(expected_sha, dbody + 16u, 32u);
        uint32_t target_slot = m_words[0];
        uint32_t slot_len    = m_words[1];
        uint32_t slot_crc    = m_words[2];
        uint32_t disp_crc    = m_words[3];
        uint32_t active_slot = hal->get_active_slot ? hal->get_active_slot(hal->ctx) : 0u;

        if (target_slot > 1u || target_slot == active_slot) { err = GXO1_ERR_BAD_SLOT; goto send_err; }
        if (slot_len == 0u || slot_len > PRO_AB_SLOT_CAP_BYTES) { err = GXO1_ERR_BAD_LEN; goto send_err; }

        const uint8_t *disp_src = dbody + 64u;
        if (gfx_pro_ota_crc32(disp_src, 1024u) != disp_crc) { err = GXO1_ERR_BAD_CRC; goto send_err; }

        void *slot_dst = hal->get_slot_ptr ? hal->get_slot_ptr(target_slot, hal->ctx) : (void *)0;
        void *disp_dst = hal->get_disp_ptr ? hal->get_disp_ptr(target_slot, hal->ctx) : (void *)0;
        void *req_ptr  = hal->get_commit_req_ptr ? hal->get_commit_req_ptr(hal->ctx) : (void *)0;
        if (!slot_dst || !disp_dst || !req_ptr) { err = GXO1_ERR_BAD_SLOT; goto send_err; }
        ota_memcpy(disp_dst, disp_src, 1024u);

        if (ota_ack(&tx, GXO1_ACT_HOTSWAP, 0u, slot_len) != 0) {
            err = GXO1_ERR_IO_TIMEOUT; goto cleanup;
        }

        const OtaImage slot = {slot_len, slot_crc, expected_sha};
        err = ota_receive_image(&tx, &slot, GXO1_STREAM_DATA_PRIMARY, slot_dst, 0u);
        if (err) goto send_err;

        if (hal->link_alive && !hal->link_alive(hal->ctx)) {
            err = GXO1_ERR_IO_TIMEOUT;
            goto cleanup;
        }
        ProAbCommitReq *req = (ProAbCommitReq *)req_ptr;
        ota_memclr(req, (uint32_t)sizeof(*req));
        req->target_disp_addr = (target_slot == 0u) ? PRO_AB_DISPATCH_A_VA : PRO_AB_DISPATCH_B_VA;
        req->target_slot_addr = (target_slot == 0u) ? PRO_AB_SLOT_A_BASE   : PRO_AB_SLOT_B_BASE;
        req->target_slot_len  = slot_len;
        req->menu_magic       = 0u;
        req->magic            = PRO_AB_COMMIT_MAGIC;
        if (hal->dcache_clean) {
            hal->dcache_clean(slot_dst, slot_len, hal->ctx);
            hal->dcache_clean(disp_dst, 1024u, hal->ctx);
            hal->dcache_clean(req, (uint32_t)sizeof(*req), hal->ctx);
        }

        st->hotswaps_ok += 1u;
        st->sessions_ok += 1u;
        st->last_err     = GXO1_OK;
        st->last_stage   = 19u;
        (void)ota_ack(&tx, GXO1_ACT_HOTSWAP, slot_len, slot_len);
        ret_commit = PRO_AB_COMMIT_MAGIC;
        goto cleanup;
    }

    /* 4B. Encrypted & Authenticated Paired Persistent SD OTA */
    if (dhdr.flags == GXO1_ACT_SD_OTA) {
        st->last_stage = 20u;
        if (!hal->fs_open || !hal->fs_read || !hal->fs_write || !hal->fs_close) {
            err = GXO1_ERR_SD_OPEN; goto send_err;
        }
        /* An immediate decision can follow the last SDLOG close. Use
         * the same bounded settle as the final gate if FileX is busy. */
        if (hal->is_card_busy && hal->is_card_busy(hal->ctx) &&
            (!hal->link_alive || !hal->link_alive(hal->ctx) || hal->is_card_busy(hal->ctx))) {
            err = GXO1_ERR_CARD_BUSY;
            goto send_err;
        }
        if (dbody_len != (uint32_t)sizeof(Gxo1SdOtaMeta)) { err = GXO1_ERR_BAD_LEN; goto send_err; }
        Gxo1SdOtaMeta smeta;
        ota_memcpy(&smeta, dbody, (uint32_t)sizeof(smeta));

        if (smeta.ffboot_len <= (PRO_OTA_HYB2_OFFSET + 0x60u) ||
            smeta.ffboot_len > PRO_OTA_FFBOOT_MAX_BYTES ||
            smeta.ffinit_len < 0x4800u ||
            smeta.ffinit_len > PRO_OTA_FFINIT_MAX_BYTES) {
            err = GXO1_ERR_BAD_LEN; goto send_err;
        }
        err = ota_sd_pair(&tx, &smeta);
        if (err) {
            if (tx.fd < 0 || (err == GXO1_ERR_CARD_BUSY && st->last_stage != 20u)) goto cleanup;
            goto send_err;
        }

        st->sd_otas_ok  += 1u;
        st->sessions_ok += 1u;
        st->last_err     = GXO1_OK;
        st->last_stage   = 29u;
        (void)ota_ack(&tx, GXO1_ACT_SD_OTA, 2u, smeta.ffboot_len + smeta.ffinit_len);
        goto cleanup;
    }

#ifndef PRO_STILLS
    /* 4C. Encrypted & Authenticated Server-Rendered Chinese HUD Overlay (4-bit RLE) */
    if (dhdr.flags == GXO1_ACT_HUD_OVERLAY) {
        st->last_stage = 30u;
        if (dbody_len != (uint32_t)sizeof(Gxo1HudOtaMeta)) { err = GXO1_ERR_BAD_LEN; goto send_err; }
        Gxo1HudOtaMeta hmeta;
        ota_memcpy(&hmeta, dbody, (uint32_t)sizeof(hmeta));

        uint32_t stage_cap = 0u;
        uint8_t *stage_buf = hal->get_hud_stage_buf ? hal->get_hud_stage_buf(&stage_cap, hal->ctx) : (uint8_t *)0;
        if (!stage_buf || hmeta.ovl_len == 0u || hmeta.ovl_len > stage_cap) {
            err = GXO1_ERR_BAD_LEN; goto send_err;
        }
        if (ota_ack(&tx, GXO1_ACT_HUD_OVERLAY, 0u, hmeta.ovl_len) != 0) {
            err = GXO1_ERR_IO_TIMEOUT; goto cleanup;
        }

        const OtaImage hud = {hmeta.ovl_len, hmeta.ovl_crc32, hmeta.ovl_sha256};
        err = ota_receive_image(&tx, &hud, GXO1_STREAM_HUD_OVERLAY, stage_buf, 0u);
        if (err) goto send_err;

        uint32_t now_tk = hal->get_tick_10ms ? hal->get_tick_10ms(hal->ctx) : ai_tx_start_tick;
        uint32_t rtt_ms = (now_tk >= ai_tx_start_tick) ? ((now_tk - ai_tx_start_tick) * 10u) : 0u;
        st->last_hud_meta_reserved = hmeta.reserved;
        if (hal->apply_hud_overlay) {
            uint32_t rc = hal->apply_hud_overlay(stage_buf, hmeta.ovl_len, hmeta.scene_id, rtt_ms, hal->ctx);
            if (rc != 0u) { err = GXO1_ERR_VERIFY_FAIL; goto send_err; }
        }

        st->sessions_ok += 1u;
        st->last_err     = GXO1_OK;
        st->last_stage   = 39u;
        (void)ota_ack(&tx, GXO1_ACT_HUD_OVERLAY, hmeta.ovl_len, hmeta.ovl_len);
        goto cleanup;
    }

#endif
send_err:
    st->last_err = err;
    (void)ota_send_frame(&tx, GXO1_CMD_ERR, (uint16_t)err, st->last_stage, 0u,
                         (const void *)0, 0u);

cleanup:
    ota_memclr(secret, 32u);
    ota_memclr(k_enc, 32u);
    ota_memclr(k_mac, 32u);
    ota_memclr(mac_full, 32u);
    if (err != GXO1_OK) st->last_err = err;
    ota_release(&tx);
    return ret_commit;
}

/* F4 FIX: Pure host-testable passive STA gate — prevents prio-13 ota_task from
 * calling tfGetIpConfig() on a freeing KASAGO interface or re-arming wifi_up = 1
 * during prio-14 bgw_hw_wifi_close() or stock ap_stop/wlan_down teardown! */
OTA_NO_NEON uint32_t gfx_pro_ota_passive_sta_allowed(const ProOtaSharedState *st,
                                                     uint32_t bgw_magic,
                                                     uint32_t bgw_state,
                                                     uint32_t bgw_owned,
                                                     uint32_t bgw_in_hw_op,
                                                     uint32_t wlan_hdl) {
    if (!st || wlan_hdl == 0u) return 0u;
    if (__atomic_load_n(&st->wlan_closing, __ATOMIC_SEQ_CST) != 0u) return 0u;
    if (bgw_magic == PRO_BG_WIFI_STATE_MAGIC) {
        /* Step 9 can nest its read-only health query. Actual teardown
         * withdraws ownership or takes wlan_closing before touching KASAGO. */
        return bgw_owned ? bgw_state == PRO_BG_WIFI_ST_CONNECTED : !bgw_in_hw_op;
    }
    return 1u;
}

/* ============================================================================
 * 6. Bare-Metal ARMv7 GFX100S v2.13 HAL Implementation & Live Hooks
 * ============================================================================ */

/* Report the 75-slice deadline once per attempt. A timeout grants no
 * permission to free. BG can retry, a stock down caller must stay pinned. */
OTA_NOINLINE uint32_t gfx_pro_ota_drain(ProOtaSharedState *st,
                                        void (*delay)(uint32_t, void *), void *ctx) {
    uint32_t w = 0u;
    while (w < 75u && OTA_PIN(st->in_sock_io)) {
        delay(2u, ctx);
        ++w;
    }
    if (OTA_PIN(st->in_sock_io)) {
        __atomic_fetch_add(&st->drain_timeouts, 1u, __ATOMIC_RELAXED);
        return UINT32_MAX;
    }
    return w;
}

/* v0.4.22 P1-1: Pure host-testable OTA tick policy gate */
OTA_NO_NEON uint32_t gfx_pro_ota_tick_policy(uint32_t is_sleeping,
                                             uint32_t v49_burst_state,
                                             uint32_t lnd_armed,
                                             uint32_t lnd_busy,
                                             uint32_t lnd_frames_done,
                                             uint16_t last_scr_no,
                                             uint32_t card_storing) {
    if (is_sleeping != 0u) {
        return 0u; /* Sleeping: NEVER flush GFXDIAG.LOG to SD or touch TCP! */
    }
    if (v49_burst_state != 0u ||
        lnd_busy != 0u ||
        (lnd_armed != 0u && lnd_frames_done > 0u) ||
        last_scr_no == 0x0141u || /* multi-exposure inter-frame screen */
        last_scr_no == 0x015Au ||
        last_scr_no == 0x0509u ||
        last_scr_no == 0x0208u ||
        card_storing != 0u) {
        return 1u; /* Active capture / 4F burst / RAW stack: DEFER blocking TCP! */
    }
    return 2u;
}

/* v0.4.23 S-2: Pure host-testable adaptive OTA polling cooldown (20 Hz ticks):
 *   - urgent / active decision -> 40 ticks (2.0 s active burst)
 *   - Playback idle (ui_mode == 4) -> 300 ticks (15.0 s -> lets BCM43438 enter PM2!)
 *   - Still LV idle -> 200 ticks (10.0 s -> 70-80% fewer Wi-Fi wakeups!) */
/* P4-6 (v0.4.23): Pure validator for pre-grabbed AI JPEG freshness (host-testable!) */
OTA_NO_NEON uint32_t gfx_pro_ota_pregrab_matches(uint8_t pregrab_valid,
                                                 uint32_t pregrab_raw_req,
                                                 uint16_t pregrab_req_id,
                                                 uint8_t pregrab_ui_mode,
                                                 uint32_t cur_raw_req,
                                                 uint16_t cur_req_id,
                                                 uint8_t cur_ui_mode) {
    if (pregrab_valid == 0u || cur_raw_req == 0u) return 0u;
    if (pregrab_raw_req != cur_raw_req) return 0u;
    if (pregrab_req_id != cur_req_id) return 0u;
    if (pregrab_ui_mode != cur_ui_mode) return 0u;
    return 1u;
}

/* UX2-P1-2: Evaluate hw_take_ai_frame() delivery policy (host-testable!):
 *   1 = serve matching fresh t~0ms pre-grabbed JPEG (survives 2.1..4.0s cellular connect & 1.0s retry!)
 *   0 = grab live JPEG now (non-pregrabbed, within <= 2.0s queue max)
 *   2 = queue timeout -> return 2u (0ms empty AI_END to server, NO 4.0s stall!) + offline director fallback */
OTA_NO_NEON uint32_t gfx_pro_ota_eval_take_ai_policy(uint8_t pregrab_matches,
                                                     uint32_t req_tick,
                                                     uint32_t pregrab_tick,
                                                     uint32_t now_tick,
                                                     uint32_t queue_max_ticks,
                                                     uint32_t offline_timeout_ticks) {
    if (pregrab_matches != 0u) {
        uint32_t grab_delay = (req_tick != 0u && pregrab_tick >= req_tick) ? (pregrab_tick - req_tick) : 0u;
        uint32_t total_wait = (req_tick != 0u && now_tick >= req_tick) ? (now_tick - req_tick) : 0u;
        if (grab_delay <= queue_max_ticks && total_wait < offline_timeout_ticks) {
            return 1u;
        }
        return 2u;
    }
    if (req_tick != 0u && now_tick >= req_tick && (now_tick - req_tick) > queue_max_ticks) {
        return 2u;
    }
    return 0u;
}

OTA_NO_NEON uint32_t gfx_pro_ota_adaptive_cooldown_ticks(uint32_t urgent,
                                                         uint32_t last_decision_active,
                                                         uint32_t ui_mode) {
    if (urgent != 0u || last_decision_active != 0u) return 40u;
    if (ui_mode == 4u) return 300u;
    return 200u;
}

/* v0.4.24 KB-Aud-4 P1-5 & P2-3: Pack v0.4.24 telemetry into Gxo1DiagExtPayload.self_check_reserved:
 *   bits [7:0]   = (uint32_t)(uint8_t)ettr_ev_thirds (int8_t two's complement -6..+6)
 *   bits [14:8]  = (uint32_t)(pb_cull_best_score & 0x7Fu)
 *   bit  [15]    = (pb_cull_valid != 0u) ? 1u : 0u
 *   bits [20:16] = (uint32_t)((pb_cull_rank_1based > 31u ? 31u : pb_cull_rank_1based) & 0x1Fu)
 *   bits [25:21] = (uint32_t)((pb_cull_count > 31u ? 31u : pb_cull_count) & 0x1Fu)
 *   bits [29:26] = (uint32_t)((pb_cull_blur_delta >= 60u ? 15u : (pb_cull_blur_delta >> 2u)) & 0x0Fu)
 *   bits [31:30] = (uint32_t)(auto_fast_enabled & 3u) (0=OFF, 1=EYE+STEADY, 2=EYE_ONLY) */
OTA_NO_NEON uint32_t gfx_pro_ota_pack_v424_diag_ext(int8_t ettr_ev_thirds,
                                                    uint8_t pb_cull_best_score,
                                                    uint8_t pb_cull_valid,
                                                    uint8_t pb_cull_rank_1based,
                                                    uint8_t pb_cull_count,
                                                    uint8_t pb_cull_blur_delta,
                                                    uint8_t auto_fast_enabled) {
    uint32_t rank = (pb_cull_rank_1based > 31u) ? 31u : (uint32_t)pb_cull_rank_1based;
    uint32_t cnt  = (pb_cull_count > 31u) ? 31u : (uint32_t)pb_cull_count;
    uint32_t bdel = (pb_cull_blur_delta >= 60u) ? 15u : ((uint32_t)pb_cull_blur_delta >> 2u);
    return ((uint32_t)(uint8_t)ettr_ev_thirds) |
           (((uint32_t)pb_cull_best_score & 0x7Fu) << 8u) |
           (((pb_cull_valid != 0u) ? 1u : 0u) << 15u) |
           ((rank & 0x1Fu) << 16u) |
           ((cnt & 0x1Fu) << 21u) |
           ((bdel & 0x0Fu) << 26u) |
           (((uint32_t)auto_fast_enabled & 3u) << 30u);
}

/* QA-3 P2-1: Host-testable accessor for fallback OTA host IPv4 (RFC 5737 TEST-NET-1 when unconfigured) */
OTA_NO_NEON uint32_t gfx_pro_ota_default_host_ip_be(void) {
    return PRO_OTA_DEFAULT_HOST_IP_BE;
}

/* UX-2 P1-2 + ReAud5-Pack2 P2-1: Host-testable C1 AI Director multi-frame menu flag synchronizer.
 * Clears ALL non-selected multi-frame menu flags (LIVE_ND, LIVE_GND, HIGH_ISO_AI_NR, STAR_TRAILS,
 * and DUAL_GAIN_SW_DGO) without flickering LIVE_GND (single atomic store) and preserving single-frame
 * FORCE_LCG(1)/FORCE_HCG(2) on non-SW-DGO acts (while clearing 1/2/3 -> 0 on SW_DGO so HCG hook
 * does not override SW-DGO!). */
OTA_NO_NEON void gfx_pro_ota_sync_c1_director_menus(uint8_t *menu_vals, uint32_t menu_cap,
                                                    uint8_t act) {
    if (!menu_vals || menu_cap <= (uint32_t)PRO_MENU_STAR_TRAILS) return;
    __atomic_store_n(&menu_vals[PRO_MENU_LIVE_ND],        0u, __ATOMIC_RELEASE);
    __atomic_store_n(&menu_vals[PRO_MENU_LIVE_GND],       (act == 3u /* PRO_AI_ACT_LIVE_GND4 */) ? 2u : 0u,
                     __ATOMIC_RELEASE);
    __atomic_store_n(&menu_vals[PRO_MENU_HIGH_ISO_AI_NR], 0u, __ATOMIC_RELEASE);
    if (act == 1u /* PRO_AI_ACT_SW_DGO */ ||
        __atomic_load_n(&menu_vals[PRO_MENU_DUAL_GAIN_SW_DGO], __ATOMIC_ACQUIRE) == 3u) {
        __atomic_store_n(&menu_vals[PRO_MENU_DUAL_GAIN_SW_DGO], 0u, __ATOMIC_RELEASE);
    }
    __atomic_store_n(&menu_vals[PRO_MENU_STAR_TRAILS],    0u, __ATOMIC_RELEASE);
}

/* UX-2 P2-4(2): Host-testable stale-drop toast gate for hw_apply_hud_overlay().
 * When gate >= 2u and resp_req_id == 0u while a manual Deep Live result is currently displayed
 * (ux_phase == PRO_AI_UX_RESULT(2) && disp_req_kind == PRO_AI_REQ_DEEP_LIVE(2)), return 0u to
 * drop silently without overwriting ux_phase or clearing active_req_kind! */
OTA_NO_NEON uint32_t gfx_pro_ota_should_toast_stale_drop(uint32_t gate,
                                                         uint16_t resp_req_id,
                                                         uint16_t active_req_id,
                                                         uint8_t ux_phase,
                                                         uint8_t disp_req_kind) {
    if (gate < 2u) return 0u;
    if (resp_req_id == 0u && ux_phase == 2u && disp_req_kind == 2u) {
        return 0u;
    }
    return (resp_req_id == 0u || resp_req_id == active_req_id) ? 1u : 0u;
}

/* KASAGO 2.13. SACK and window scaling require state zero (044A13FC).
 * Each option is independent. A rejected hint must never abort a dial. */
OTA_NO_NEON void pro_ota_tune_tcp(int fd, ProOtaSetSockOpt set_opt) {
    static const struct { uint16_t level, name; int32_t value; } options[] = {
        {6, 0x40, 1},              /* TCP_SEL_ACK, kind 4 at 0449A9AC */
        {6, 1, 1},                 /* TCP_NODELAY */
        {6, 0x200, 0},             /* TCP_SLOW_START */
        {6, 0x4009, 200},          /* TCP_RTO_MIN, ms */
        {6, 0x80, 1},              /* TCP_WND_SCALE */
        {0xffff, 0x1001, 131072},  /* SO_SNDBUF, stock 043A10B4 */
        {0xffff, 0x1002, 131072},  /* SO_RCVBUF, pre-connect 044A12A4 */
    };
    for (unsigned i = 0; i < sizeof(options) / sizeof(options[0]); ++i)
        (void)set_opt(fd, options[i].level, options[i].name, &options[i].value, 4);
}

#if defined(__arm__) && !defined(PRO_OTA_HOST_TEST)

typedef struct {
    uint8_t  sin_len;
    uint8_t  sin_family;
    uint16_t sin_port;
    uint32_t sin_addr;
    uint8_t  sin_zero[8];
} KasagoSockAddrIn;

typedef struct {
    int32_t tv_sec;
    int32_t tv_usec;
} KasagoTimeval;

OTA_NOINLINE static void hw_dcache_clean(void *addr, uint32_t len, void *ctx) {
    (void)ctx;
    uint32_t cur = ((uint32_t)(uintptr_t)addr) & ~63u;
    uint32_t end = ((uint32_t)(uintptr_t)addr) + len;
    __asm__ volatile("dmb sy" ::: "memory");
    while (cur < end) {
        __asm__ volatile("mcr p15, 0, %0, c7, c10, 1" :: "r"(cur) : "memory");
        if (cur >= 0xFFFFFFC0u) break;
        cur += 64u;
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

OTA_NO_NEON static uint32_t hw_get_tick_10ms(void *ctx);

OTA_NOINLINE static void hw_radio_sample(ProOtaRadio *s, void *ctx);
OTA_NOINLINE static uint32_t hw_ip_config(uint32_t handle, uint32_t *ip, uint32_t *gw, void *ctx) {
    (void)ctx;
    const volatile uint32_t *cfg =
        ((const uint32_t *(*)(uint32_t, uint32_t))PRO_OTA_FW_GET_IP_CFG)(handle, 0u);
    if (cfg) {
        *ip = cfg[3];
        *gw = cfg[5];
    }
    return pro_bg_wifi_read8(PRO_OTA_FW_STA_CONN_FLAG);
}
static const ProOtaLinkOps hw_link = {hw_radio_sample, hw_ip_config, 0};

OTA_NOINLINE static uint32_t hw_radio_allowed(uint32_t phase) {
    return pro_ota_radio_allowed((ProOtaSharedState *)PRO_OTA_SHARED_ADDR,
                                 (ProBgWifiSharedState *)PRO_BG_WIFI_SHARED_ADDR, &hw_link, phase);
}
OTA_NO_NEON static uint32_t hw_wlan_alive(volatile uint32_t *wifi_up) {
    return wifi_up && hw_radio_allowed(OTA_SOCKET) && OTA_LOAD(*wifi_up);
}
static void hw_down_wait(uint32_t ticks, void *ctx);
OTA_NO_NEON static uint32_t hw_install_allowed(void *ctx) {
    (void)ctx;
    return pro_ota_install_ready((ProOtaSharedState *)PRO_OTA_SHARED_ADDR,
                                  (ProBgWifiSharedState *)PRO_BG_WIFI_SHARED_ADDR,
                                  &hw_link, hw_down_wait);
}
OTA_NO_NEON static uint32_t hw_mount_id(uint8_t drive, void *ctx) {
    (void)ctx;
    uint32_t slot = drive - 'A';
    return pro_wifi_mount_id(slot);
}

extern void     gfx_pro_m1_bg_tick(void) __attribute__((weak));
extern void     gfx_pro_m1_chime_drain(void) __attribute__((weak));
extern void     gfx_pro_m1_s1_fab_force_release(void) __attribute__((weak));
extern void     gfx_pro_p1_hdr_cache_on_ui_mode(uint32_t ui_mode) __attribute__((weak));
extern uint32_t gfx_pro_m1_is_sleeping(void) __attribute__((weak));

static uint32_t ota_sleep_blocked(void) {
    if (!gfx_pro_m1_is_sleeping || !gfx_pro_m1_is_sleeping()) return 0;
#ifdef PRO_STILLS
    return !gfx_pro_stills_hil_desk_standby_poll_ok();
#else
    return 1;
#endif
}

OTA_NOINLINE static int32_t hw_sock_wait(int32_t fd, uint32_t is_write,
                                         uint32_t max_slices_20ms,
                                         volatile uint32_t *wifi_up) {
    typedef int (*select_fn)(int, void *, void *, void *, void *);
    if (fd < 0 || fd >= 512) return -1;
    for (uint32_t s = 0u; s < max_slices_20ms; ++s) {
        if (!hw_wlan_alive(wifi_up)) return -1;
        if (ota_sleep_blocked()) {
            return -1; /* Abort blocking socket wait immediately if Soft-Sleep engages */
        }
        uint32_t fds[16];
        ota_memclr(fds, (uint32_t)sizeof(fds));
        fds[(uint32_t)fd >> 5u] |= (1u << ((uint32_t)fd & 31u));
        KasagoTimeval tv;
        tv.tv_sec  = 0;
        tv.tv_usec = 20000; /* v0.4.17: 20 ms slices -> <=20 ms socket drain on wlan_down! */
        int rc = ((select_fn)PRO_OTA_FW_SELECT)(
            fd + 1,
            is_write ? (void *)0 : (void *)fds,
            is_write ? (void *)fds : (void *)0,
            (void *)0,
            &tv
        );
        if (rc > 0) return hw_wlan_alive(wifi_up) ? 1 : -1;
        if (rc < 0) return -1;
        /* P1-1: Pump M1/v49_autoburst/offline-AI tick every ~60 ms during blocking WAN waits
         * so 4-15 s TCP/Gemini stalls NEVER starve v49_autoburst or 3.5 s offline fallback! */
        if ((s % 3u) == 2u) {
            if (gfx_pro_m1_bg_tick != (void (*)(void))0) {
                gfx_pro_m1_bg_tick();
            }
            if (gfx_pro_p1_hdr_cache_on_ui_mode != (void (*)(uint32_t))0) {
                gfx_pro_p1_hdr_cache_on_ui_mode((uint32_t)(*(const volatile uint8_t *)(uintptr_t)0x01CBFC98u));
            }
        }
    }
    return 0;
}

OTA_NO_NEON static int hw_option(int fd, int level, int name, const void *value, int length) {
    if (!hw_radio_allowed(OTA_SOCKET)) return -1;
    return ((ProOtaSetSockOpt)PRO_OTA_FW_SETSOCKOPT)(fd, level, name, value, length);
}

OTA_NOINLINE static int32_t hw_sock_connect(uint32_t ip_be, uint16_t port,
                                            volatile uint32_t *wifi_up, void *ctx) {
    (void)ctx;
    if (!hw_wlan_alive(wifi_up)) return -1;
    int fd = ((int (*)(int, int, int))PRO_OTA_FW_SOCKET)(PRO_OTA_AF_INET, PRO_OTA_SOCK_STREAM, 0);
    if (fd < 0) return -1;
    if (!hw_wlan_alive(wifi_up)) goto drop;
    pro_ota_tune_tcp(fd, hw_option);
    if (!hw_wlan_alive(wifi_up)) goto drop;
    (void)((int (*)(int, int))PRO_OTA_FW_SET_BLOCKING)(fd, 0);

    if (!hw_wlan_alive(wifi_up)) goto drop;
    KasagoSockAddrIn sa;
    ota_memclr(&sa, (uint32_t)sizeof(sa));
    sa.sin_len    = 16u;
    sa.sin_family = (uint8_t)PRO_OTA_AF_INET;
    sa.sin_port   = ((uint16_t (*)(uint16_t))PRO_OTA_FW_HTONS)(port);
    sa.sin_addr   = ip_be;

    if (!hw_wlan_alive(wifi_up)) goto drop;
    int rc = ((int (*)(int, const void *, int))PRO_OTA_FW_CONNECT)(fd, &sa, 16);
    if (!hw_wlan_alive(wifi_up)) goto drop;
    if (rc < 0) {
        int err = ((int (*)(int))PRO_OTA_FW_GET_SOCK_ERR)(fd);
        if (err != PRO_OTA_ERR_WOULDBLOCK && err != PRO_OTA_ERR_INPROGRESS) {
            gfx_pro_diag_mark(0x45u, (uint32_t)err, 0u);
            goto drop;
        }
        /* 4.0 s cellular/WAN connect budget (aborts in <=20 ms if Wi-Fi drops) */
        if (hw_sock_wait(fd, 1u, 200u, wifi_up) <= 0) {
            if (!hw_wlan_alive(wifi_up)) goto drop;
            int err2 = ((int (*)(int))PRO_OTA_FW_GET_SOCK_ERR)(fd);
            gfx_pro_diag_mark(0x46u, (uint32_t)err2, 0u);
            goto drop;
        }
    }
    if (!hw_wlan_alive(wifi_up)) goto drop;
    gfx_pro_diag_mark(0x47u, (uint32_t)fd, 0u);
    return (int32_t)fd;
drop:
    /* The descriptor is still pinned by in_sock_io until cleanup. */
    if (pro_bg_wifi_ovl51_ready()) (void)((int (*)(int))PRO_OTA_FW_CLOSE_SOCK)(fd);
    return -1;
}

OTA_NOINLINE static int32_t hw_sock_send_all(int32_t fd, const void *buf, uint32_t len,
                                             volatile uint32_t *wifi_up, void *ctx) {
    (void)ctx;
    const uint8_t *p = (const uint8_t *)buf;
    uint32_t off = 0u;
    while (off < len) {
        if (!hw_wlan_alive(wifi_up)) return -1;
        int n = ((int (*)(int, const void *, int, int))PRO_OTA_FW_SEND)(
            (int)fd, p + off, (int)(len - off), PRO_OTA_MSG_DONTWAIT
        );
        if (!hw_wlan_alive(wifi_up)) return -1;
        if (n > 0) { off += (uint32_t)n; continue; }
        int err = ((int (*)(int))PRO_OTA_FW_GET_SOCK_ERR)((int)fd);
        if (err == PRO_OTA_ERR_WOULDBLOCK) {
            if (hw_sock_wait(fd, 1u, 500u, wifi_up) > 0) continue; /* 10 s WAN budget */
        }
        return -1;
    }
    return 0;
}

OTA_NOINLINE static int32_t hw_sock_recv_all(int32_t fd, void *buf, uint32_t len,
                                             volatile uint32_t *wifi_up, void *ctx) {
    (void)ctx;
    uint8_t *p = (uint8_t *)buf;
    uint32_t off = 0u;
    while (off < len) {
        if (!hw_wlan_alive(wifi_up)) return -1;
        int n = ((int (*)(int, void *, int, int))PRO_OTA_FW_RECV)(
            (int)fd, p + off, (int)(len - off), PRO_OTA_MSG_DONTWAIT
        );
        if (!hw_wlan_alive(wifi_up)) return -1;
        if (n > 0) { off += (uint32_t)n; continue; }
        if (n == 0) return -1;
        int err = ((int (*)(int))PRO_OTA_FW_GET_SOCK_ERR)((int)fd);
        if (err == PRO_OTA_ERR_WOULDBLOCK) {
            if (hw_sock_wait(fd, 0u, 750u, wifi_up) > 0) continue; /* 15 s WAN/AI budget */
        }
        return -1;
    }
    return 0;
}

OTA_NOINLINE static void hw_sock_close(int32_t fd, void *ctx) {
    (void)ctx;
    /* Drain while yielding to stock, but never branch into an unmapped overlay. */
    if (fd >= 0 && pro_bg_wifi_ovl51_ready()) {
        /* v0.4.17: Non-blocking close so tearing down a dying link NEVER lingers! */
        (void)((int (*)(int, int))PRO_OTA_FW_SET_BLOCKING)((int)fd, 0);
        (void)((int (*)(int))PRO_OTA_FW_CLOSE_SOCK)((int)fd);
    }
}

OTA_NO_NEON static uint32_t hw_fs_open(const char *path, uint32_t mode, void *ctx) {
    (void)ctx; return ((uint32_t (*)(const char *, uint32_t))PRO_OTA_FW_FS_OPEN)(path, mode);
}
OTA_NO_NEON static int32_t hw_fs_read(uint32_t h, uint32_t len, void *buf, void *ctx) {
    (void)ctx; return ((int32_t (*)(uint32_t, uint32_t, void *))PRO_OTA_FW_FS_READ)(h, len, buf);
}
OTA_NO_NEON static int32_t hw_fs_write(uint32_t h, uint32_t len, const void *buf, void *ctx) {
    (void)ctx; return ((int32_t (*)(uint32_t, uint32_t, const void *))PRO_OTA_FW_FS_WRITE)(h, len, buf);
}
OTA_NO_NEON static int32_t hw_fs_seek(uint32_t h, uint64_t off, uint32_t whence, void *ctx) {
    (void)ctx; return ((int32_t (*)(uint32_t, uint64_t, uint32_t))PRO_OTA_FW_FS_SEEK)(h, off, whence);
}
OTA_NO_NEON static int32_t hw_fs_close(uint32_t h, void *ctx) {
    (void)ctx; return ((int32_t (*)(uint32_t, uint32_t, uint32_t))PRO_OTA_FW_FS_CLOSE)(h, 0u, 0u);
}
OTA_NO_NEON static uint8_t hw_fs_drive(void *ctx) {
    (void)ctx;
    uint32_t c = ((uint32_t (*)(uint32_t))PRO_OTA_FW_FS_DRIVE_LETTER)(0u);
    return (c >= 'A' && c <= 'Z') ? (uint8_t)c : (uint8_t)'A';
}
OTA_NO_NEON static uint32_t hw_card_busy(void *ctx) {
    (void)ctx;
    /* R2-P0-1: Verified live SD/media write busy indicator (replaces dead 0x0186DA30!) */
    return pro_wifi_media_bits() != 0u;
}
OTA_NO_NEON static void hw_get_secret(uint8_t out_secret[32], void *ctx) {
    (void)ctx;
    static const uint8_t k_secret[32] = PRO_OTA_DEVICE_SECRET_INIT;
    ota_memcpy(out_secret, k_secret, 32u);
}
OTA_NO_NEON static uint32_t hw_get_entropy32(void *ctx) {
    (void)ctx;
    uint32_t ticks = 0u;
    ((void (*)(uint32_t *, uint32_t *))PRO_OTA_FW_TICK_GET)(&ticks, (uint32_t *)0);
    uint32_t tmr7 = *(volatile uint32_t *)PRO_OTA_FW_TMR7_CUR;
    return (ticks << 13u) ^ tmr7 ^ (ticks >> 7u);
}
OTA_NO_NEON static uint32_t hw_get_active_slot(void *ctx) {
    (void)ctx;
    return (*(volatile uint32_t *)PRO_AB_ACTIVE_TBL_PTR_VA == PRO_AB_DISPATCH_B_VA) ? 1u : 0u;
}
OTA_NO_NEON static void *hw_get_slot_ptr(uint32_t slot_idx, void *ctx) {
    (void)ctx;
    return (void *)(uintptr_t)((slot_idx == 0u) ? PRO_AB_SLOT_A_BASE : PRO_AB_SLOT_B_BASE);
}
OTA_NO_NEON static void *hw_get_disp_ptr(uint32_t slot_idx, void *ctx) {
    (void)ctx;
    return (void *)(uintptr_t)((slot_idx == 0u) ? PRO_AB_DISPATCH_A_VA : PRO_AB_DISPATCH_B_VA);
}
OTA_NO_NEON static void *hw_get_commit_req_ptr(void *ctx) {
    (void)ctx; return (void *)(uintptr_t)PRO_AB_COMMIT_REQ_VA;
}
OTA_NO_NEON static uint32_t hw_get_dlog_ring(const void **out_ring, void *ctx) {
    (void)ctx; *out_ring = (const void *)(uintptr_t)PRO_DIAG_RING_ADDR; return 1u;
}

OTA_NOINLINE static void hw_fill_hello(Gxo1HelloPayload *h, const ProOtaSharedState *st, void *ctx) {
    (void)ctx;
    const ProAbHeader *ab = (const ProAbHeader *)(uintptr_t)PRO_AB_HEADER_VA;
    h->proto_ver    = GXO1_PROTO_VER;
    h->build_tag    = PRO_OTA_BUILD_TAG;
    h->active_slot  = hw_get_active_slot((void *)0);
    h->generation   = (ab->magic == PRO_AB_HEADER_MAGIC) ? ab->generation : 1u;
    h->slot_a_base  = PRO_AB_SLOT_A_BASE;
    h->slot_b_base  = PRO_AB_SLOT_B_BASE;
    h->slot_cap     = PRO_AB_SLOT_CAP_BYTES;
    h->wifi_mode    = st->wifi_mode;
    h->batt_soc_pct = *(volatile uint32_t *)PRO_OTA_FW_BATT_SOC_PCT;
    h->batt_temp_c  = (int32_t)(*(volatile int16_t *)PRO_OTA_FW_BATT_TEMP_C);
    h->usbc_pd      = pro_bg_wifi_hw_usb_power();
    h->ui_sys_mode  = (((uint32_t)(*(volatile uint8_t *)PRO_OTA_FW_UI_MODE)) << 8u) |
                      ((uint32_t)(*(volatile uint8_t *)PRO_OTA_FW_SYS_MODE));
    h->ota_sessions = st->sessions_ok;
    h->ota_hotswaps = st->hotswaps_ok;
    h->ota_sd_writes= st->sd_otas_ok;
    h->ota_last_err = st->last_err;
    h->sdlog_bytes  = st->sdlog_bytes;
    uint32_t ticks = 0u;
    ((void (*)(uint32_t *, uint32_t *))PRO_OTA_FW_TICK_GET)(&ticks, (uint32_t *)0);
    h->tick_10ms    = ticks;

    ota_memcpy(h->abm1_raw, (const void *)(uintptr_t)PRO_AB_HEADER_VA, 64u);
    ota_memcpy(h->crsh_raw, (const void *)(uintptr_t)PRO_DIAG_CRASH_ADDR, 128u);
    ota_memcpy(h->prot_raw, (const void *)(uintptr_t)PRO_HIL_FW_TELEM_PROT_ADDR, 64u);
    ota_memcpy(h->prf1_raw, (const void *)(uintptr_t)PRO_PERF_RING_ADDR, 192u);
    /* Keep HELLO layout unchanged. Never forward a partially filled slot. */
    const ProDiagRing *ring = (const ProDiagRing *)PRO_DIAG_RING_ADDR;
    ota_memcpy(h->dlog_raw, ring, 64u);
    uint32_t head = __atomic_load_n(&ring->write_seq, __ATOMIC_ACQUIRE);
    h->dlog_raw[1] = head;
    /* Only the wire copy uses these reserved words. The producer owns
     * words 9..11 (try-lock, dropped marks, commit version). */
    h->dlog_raw[12] = st->last_dlog_seq;
    h->dlog_raw[13] = st->sdlog_bytes - st->sdlog_sent_off;
    h->dlog_raw[14] = ota_diag.log_failures;
    h->dlog_raw[15] = ota_diag.log_rc | ((uint32_t)ota_diag.drive << 8) |
                      ((ota_diag.log_retries & 255u) << 16) | (ota_diag.log_lost << 24);
    for (uint32_t i = 0u; i < PRO_DIAG_RING_CAP; ++i) {
        uint32_t seq = head - i - 1u;
        ProDiagEntry e;
        if (ota_read_entry(ring, seq, &e))
            ota_memcpy(h->dlog_raw + 16u + 4u * (seq & 63u), &e, sizeof(e));
    }
}

/* Optional Milestone 1, 2 & Pro hooks (weak so ota_minimal builds cleanly without M1/M2/Pro) */
#include "pro_m1_copilot.h"
#include "pro_ai_vision.h"
#include "pro_playback_fs_accel.h"
#include "pro_shutter_lag_accel.h"
#include "pro_live_nd_dgo_hook.h"

_Static_assert(PRO_AI_ACT_LIVE_GND4 == 3u && PRO_AI_UX_RESULT == 2u &&
               PRO_AI_REQ_DEEP_LIVE == 2u,
               "PRO_AI_* constants must match OTA host-testable policy helpers");

#ifndef PRO_OTA_PRO_FLAGS
#define PRO_OTA_PRO_FLAGS 0u
#endif

extern ProNativeMenuState g_pro_menu_state __attribute__((weak));
extern void              gfx_pro_ai_set_ux_toast(ProAiSharedState *st, uint8_t toast_code,
                                                 uint32_t now_tick, uint32_t dur_ticks) __attribute__((weak));
extern uint16_t          gfx_pro_ai_next_req_id(ProAiSharedState *st) __attribute__((weak));
extern uint32_t          gfx_pro_ai_eval_response_gate(const ProAiSharedState *st,
                                                       const ProAiHudOverlay *cur_ovl,
                                                       uint16_t resp_req_id,
                                                       uint8_t resp_req_kind,
                                                       uint8_t cur_ui_mode,
                                                       uint8_t cur_stock_menu,
                                                       uint32_t cur_shots,
                                                       uint32_t cur_pb_gen,
                                                       uint64_t cur_dhash64,
                                                       int16_t cur_pitch_ddeg,
                                                       uint16_t cur_focal_x10,
                                                       uint32_t now_tick) __attribute__((weak));
extern void              gfx_pro_ai_self_check_note(ProAiSharedState *st, uint32_t bit_mask) __attribute__((weak));

extern void              gfx_pro_bg_wifi_ensure_task_started(void) __attribute__((weak));
extern uint32_t          gfx_pro_m1_pack_telem_u32(void) __attribute__((weak));
extern ProLiveNdDgoState g_pro_lnd_dgo_state __attribute__((weak));
extern uint32_t          gfx_pro_lnd_dgo_arm_sw_dgo(uint32_t ev_gain_q8, uint32_t ob_level) __attribute__((weak));
extern uint32_t          gfx_pro_lnd_dgo_arm_live_nd(uint32_t target_frames_pow2) __attribute__((weak));
extern uint32_t          gfx_pro_lnd_dgo_arm_live_gnd(uint32_t gnd_opt) __attribute__((weak));
extern void              gfx_pro_lnd_dgo_disarm(void) __attribute__((weak));
extern uint32_t          gfx_pro_v47_boost_set_enabled(ProV47IbisBoostState *st, uint8_t enable) __attribute__((weak));
extern ProAiSharedState *gfx_pro_ai_get_state(void) __attribute__((weak));
extern ProAiHudOverlay  *gfx_pro_ai_get_overlay(void) __attribute__((weak));
extern uint32_t          gfx_pro_ai_grab_current_jpeg(uint8_t **out_ptr) __attribute__((weak));
extern uint32_t          gfx_pro_ai_decode_hud_rle(ProAiHudOverlay *ovl,
                                                   const uint8_t *wire_buf, uint32_t wire_len,
                                                   uint32_t now_tick) __attribute__((weak));
extern uint32_t          gfx_pro_ai_is_raw_quality(uint8_t bkup_q) __attribute__((weak));
extern i32               gfx_pro_pb_get_live_meta(ProPbFocusMeta *out_meta, u32 *out_gen) __attribute__((weak));
extern GfxProShutterRailState g_pro_shutter_rail __attribute__((weak));
extern uint32_t          gfx_pro_native_menus_get_lcd_refresh(void) __attribute__((weak));
#if PRO_OTA_ENABLE_HW_PROBE
/* [TEMP-HW-PROBE] Compiled out completely (0 bytes, 0 *UND*) when --no-hw-probe! */
extern uint32_t          gfx_pro_hw_probe_collect_hw(Gxo1HwProbePayload *out, uint32_t tick_10ms);
#endif

OTA_NO_NEON static uint32_t hw_get_tick_10ms(void *ctx) {
    (void)ctx;
    uint32_t lo = 0u;
    ((void (*)(uint32_t *, uint32_t *))PRO_OTA_FW_TICK_GET)(&lo, (uint32_t *)0);
    return lo;
}

OTA_NOINLINE static uint32_t hw_fill_diag_ext(Gxo1DiagExtPayload *d, void *ctx) {
    (void)ctx;
    if (gfx_pro_ai_get_state == (ProAiSharedState *(*)(void))0) return 0u;
    ProAiSharedState *ai = gfx_pro_ai_get_state();
#ifdef PRO_STILLS
    if (__atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE)) return 0;
    uint32_t before = __atomic_load_n(&stills_epoch, __ATOMIC_ACQUIRE);
    d->tick_10ms = hw_get_tick_10ms(0);
    d->ui_mode = *(volatile uint8_t *)PRO_OTA_FW_UI_MODE;
    d->sys_mode = *(volatile uint8_t *)PRO_OTA_FW_SYS_MODE;
    d->stock_menu = *(volatile uint8_t *)PRO_M1_FW_STOCK_MENU_ADDR;
    d->mode_dial = *(volatile uint8_t *)PRO_M1_FW_MODE_DIAL_ADDR;
    d->af_status = *(volatile uint8_t *)PRO_V49_FW_AF_STATUS_U8;
    d->mf_mode = *(const volatile uint8_t *)PRO_AI_FW_IS_MF_MODE_ADDR; /* DIAG_EXT.focus_mode */
    uint32_t lnd_armed = __atomic_load_n(&g_pro_lnd_dgo_state.armed, __ATOMIC_ACQUIRE);
    uint32_t lnd_mode  = __atomic_load_n(&g_pro_lnd_dgo_state.mode, __ATOMIC_ACQUIRE);
    d->dgo_armed = (uint8_t)((lnd_armed && lnd_mode == 2u) ? 1u : 0u);
    d->dgo_frames_fused = ai->dgo_frames_fused;
    d->dgo_last_dx = ai->dgo_last_dx;
    d->dgo_last_dy = ai->dgo_last_dy;
    d->dgo_last_sad_before = ai->dgo_last_sad_before;
    d->dgo_last_sad_after = ai->dgo_last_sad_after;
    d->dgo_last_hl_recov = ai->dgo_last_hl_recov;
    d->dgo_last_is_16b = ai->dgo_last_is_16b;
    d->self_check_anomalies = ai->self_check.anomalies;
    d->self_check_counts[7] = ai->self_check.counts[7];
    d->mfis_kept_rej = ai->mfis.last_kept | ((uint16_t)ai->mfis.last_rejected << 8);
    d->dof_flags = ((lnd_armed && lnd_mode == 1u) ? 128 : 0) | ((ai->mfis.last_reject_reason & 7) << 4);
    if (!stills_snapshot(d->stills_wire)) return 0;
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (__atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE) ||
        before != __atomic_load_n(&stills_epoch,__ATOMIC_ACQUIRE)) return 0;
#else
    ProM1SharedState *m1 = (ProM1SharedState *)(uintptr_t)PRO_M1_SHARED_ADDR;

    d->magic              = GXO1_DIAG_EXT_MAGIC;
    d->tick_10ms          = hw_get_tick_10ms((void *)0);
    d->layer_en           = ai->video.layer_en;
    d->vid_addr_hi        = ai->video.vid_addr_hi;
    d->vid_addr_lo        = ai->video.vid_addr_lo;
    d->vid_pitch_bytes    = ai->video.vid_pitch_bytes;
    d->vid_w              = ai->video.vid_w;
    d->vid_h              = ai->video.vid_h;
    d->osd_w              = ai->video.osd_w;
    d->osd_h              = ai->video.osd_h;
    d->ui_mode            = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE;
    d->sys_mode           = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_SYS_MODE;
    d->stock_menu         = *(const volatile uint8_t *)(uintptr_t)PRO_M1_FW_STOCK_MENU_ADDR;
    d->mode_dial          = *(const volatile uint8_t *)(uintptr_t)PRO_M1_FW_MODE_DIAL_ADDR;
    d->af_status          = ai->last_af_status;
    d->mf_mode            = ai->last_mf_mode;

    if (m1->magic == PRO_M1_STATE_MAGIC) {
        d->hud_mode             = m1->hud_mode;
        d->ibis_grade           = m1->ibis.grade;
        d->ibis_x               = m1->ibis.x;
        d->ibis_y               = m1->ibis.y;
        d->ibis_roll            = m1->ibis.roll;
        d->ibis_margin_pct      = m1->ibis.margin_pct;
        d->tilt_warn            = m1->ibis.tilt_warn;
        d->level_roll_ddeg      = m1->ibis.level_roll_ddeg;
        d->level_pitch_ddeg     = m1->ibis.level_pitch_ddeg;
        d->light_sleep_triggers = m1->light_sleep_triggers;
        d->light_bl_toggles     = m1->light_bl_toggles;
        d->zero_shake_waits     = m1->zero_shake_waits;
        d->zero_shake_improved  = m1->zero_shake_improved;
        d->last_s2_wait_ms      = m1->last_s2_wait_ms;
    }

    d->sharpness          = ai->metrics.sharpness;
    d->luma_mean          = ai->metrics.luma_mean;
    d->shadow_clip_pct    = ai->metrics.shadow_clip_pct;
    d->hl_clip_pct        = ai->metrics.hl_clip_pct;
    d->contrast_span      = ai->metrics.contrast_span;
    d->shots_checked      = ai->shots_checked;
    d->blur_alerts_total  = ai->blur_alerts_total;
    d->blur_alert_active  = ai->blur_alert_active;
    d->last_blur_reason   = ai->last_blur_reason;
    d->s2_ibis_peak       = (uint16_t)ai->s2_ibis_peak;
    d->pre_shot_sharpness = ai->pre_shot_sharpness;
    d->last_post_sharpness= ai->last_post_sharpness;

    {
        uint32_t req_p = __atomic_load_n(&ai->req_pending, __ATOMIC_ACQUIRE);
        if (req_p != 0u) {
            /* v0.4.25: Pack live in_blur_mode, in_lens_ois_mode, bkup_blur_mode, & ois_sw_off into
             * bits [31:16] ONLY during active AI requests (idle heartbeats stay 0u; 0 wire bloat!) */
            uint8_t in_blur = *(const volatile uint8_t *)(uintptr_t)PRO_V47_FW_IN_BLUR_MODE_U8;
            uint8_t in_ois  = *(const volatile uint8_t *)(uintptr_t)PRO_V47_FW_IN_LENS_OIS_U8;
            uint8_t bkup_bl = *(const volatile uint8_t *)(uintptr_t)PRO_V47_FW_BKUP_BLUR_MODE_U8;
            uint8_t ois_off = (bkup_bl != 2u && in_blur == 0u && in_ois == 0u) ? 1u : 0u;
            req_p = (req_p & 0x0Fu) |
                    0xA1000000u |
                    (((uint32_t)(in_blur & 0x07u)) << 16u) |
                    (((uint32_t)(in_ois  & 0x03u)) << 19u) |
                    (((uint32_t)(bkup_bl & 0x03u)) << 21u) |
                    (((uint32_t)(ois_off & 0x01u)) << 23u);
        }
        d->ai_req_pending = req_p;
    }
    d->ai_fast_reqs       = ai->fast_reqs;
    d->ai_deep_live_reqs  = ai->deep_live_reqs;
    d->ai_deep_play_reqs  = ai->deep_play_reqs;
    d->ai_ok_cnt          = ai->ai_ok_cnt;
    d->ai_err_cnt         = ai->ai_err_cnt;
    d->ai_last_err        = ai->last_err;
    d->ai_last_rtt_ms     = ai->last_rtt_ms;
    d->ai_last_jpeg_bytes = ai->last_jpeg_bytes;
    d->ai_last_overlay_seq= ai->last_overlay_seq;
    d->ai_last_scene_id   = ai->last_scene_id;
    d->ai_auto_fast_en    = (uint8_t)(((ai->auto_fast_enabled != 0u) ? 1u : 0u) |
                                      ((ai->v411.pb_sharp_score & 0x7Fu) << 1u));
    d->s2_ibis_vel        = (uint16_t)ai->s2_ibis_vel;
    d->fn3_short_live_cnt = ai->fn3_short_live_cnt;
    d->fn3_short_play_cnt = ai->fn3_short_play_cnt;
    d->fn3_long_hud_cnt   = ai->fn3_long_hud_cnt;
    d->eye_trigger_cnt    = ai->eye_trigger_cnt;

    d->dgo_armed          = ai->dgo_armed;
    d->dgo_frames_fused   = ai->dgo_frames_fused;
    d->dgo_last_dx        = ai->dgo_last_dx;
    d->dgo_last_dy        = ai->dgo_last_dy;
    d->dgo_last_sad_before= ai->dgo_last_sad_before;
    d->dgo_last_sad_after = ai->dgo_last_sad_after;
    d->dgo_last_hl_recov  = ai->dgo_last_hl_recov;
    d->dhash_lo           = (uint32_t)(ai->metrics.dhash64 & 0xFFFFFFFFu);
    d->dhash_hi           = (uint32_t)(ai->metrics.dhash64 >> 32u);

    /* v0.4.2 Pro Telemetry: 16-bin histogram, ETTR, Playback MakerNote AF, Shutter Rail, 60Hz LCD */
    for (uint32_t b = 0u; b < 16u; ++b) {
        d->hist16[b] = ai->metrics.hist16[b];
    }
    d->luma_p98   = ai->metrics.luma_p98;
    d->ettr_state = ai->metrics.ettr_state;

    if (gfx_pro_pb_get_live_meta != (i32 (*)(ProPbFocusMeta *, u32 *))0) {
        ProPbFocusMeta pbm;
        u32 pb_gen = 0u;
        if (gfx_pro_pb_get_live_meta(&pbm, &pb_gen) != 0 && pbm.valid != 0u) {
            d->pb_af_valid   = 1u;
            d->pb_focus_mode = pbm.focus_mode;
            d->pb_af_mode    = pbm.af_mode;
            d->pb_focus_x    = pbm.has_focus_pixel ? pbm.focus_x : 0u;
            d->pb_focus_y    = pbm.has_focus_pixel ? pbm.focus_y : 0u;
            d->pb_img_w      = pbm.img_w;
            d->pb_img_h      = pbm.img_h;
            d->pb_face_cnt   = pbm.face_count;
            d->pb_eye_cnt    = pbm.eye_count;
            d->pb_meta_gen   = pb_gen;
        }
    }
    if (&g_pro_shutter_rail != (GfxProShutterRailState *)0) {
        d->rail_fast_skips = g_pro_shutter_rail.fast_skip_count;
        d->rail_us_saved   = g_pro_shutter_rail.total_us_saved;
    }
    if (gfx_pro_native_menus_get_lcd_refresh != (uint32_t (*)(void))0) {
        d->lcd60_mode = (uint8_t)gfx_pro_native_menus_get_lcd_refresh();
    }
    d->pro_flags     = (uint8_t)(PRO_OTA_PRO_FLAGS & 0xFFu);
    d->mfis_kept_rej = (uint16_t)((uint32_t)ai->mfis.last_kept | ((uint32_t)ai->mfis.last_rejected << 8u));

    /* v0.4.7 Pro Stills Telemetry (MF DOF/Hyperfocal, Raw Lens Regs, Eye Retry, IS Boost) */
    d->focal_mm_x10        = ai->v47_dof.focal_mm_x10;
    d->fnum_x10            = ai->v47_dof.fnum_x10;
    d->focus_dist_mm       = ai->v47_dof.focus_dist_mm;
    d->dof_near_mm         = ai->v47_dof.dof_near_mm;
    d->dof_far_mm          = ai->v47_dof.dof_far_mm;
    d->hyperfocal_mm       = ai->v47_dof.hyperfocal_mm;
    d->raw_fl_info         = ai->v47_dof.raw_fl_info;
    d->raw_fl_x10          = ai->v47_dof.raw_fl_x10;
    d->raw_fnum_dotlcd     = ai->v47_dof.raw_fnum_dotlcd;
    d->raw_fnum_bkup       = ai->v47_dof.raw_fnum_bkup;
    d->raw_dist_target     = ai->v47_dof.raw_dist_target;
    d->raw_dist_near       = ai->v47_dof.raw_dist_near;
    d->raw_dist_far        = ai->v47_dof.raw_dist_far;
    d->eye_retry_attempts  = ai->v47_eye_stats.attempts;
    d->eye_retry_hits      = ai->v47_eye_stats.hits;
    d->ibis_boost_enabled  = ai->v47_boost.enabled;
    d->ibis_boost_active   = ai->v47_boost.active;
    d->ibis_boost_faulted  = ai->v47_boost.faulted;
    d->ibis_active_profile = ai->v47_boost.last_hw_profile;
    d->ibis_boost_engages  = ai->v47_boost.engage_count;
    d->ibis_boost_restores = ai->v47_boost.restore_count;
    d->bis_err_bits        = ai->v47_boost.last_bis_err_bits;
    d->dgo_last_is_16b     = ai->dgo_last_is_16b;
    d->dof_flags           = (uint8_t)((ai->v47_dof.valid ? 1u : 0u) |
                                       (ai->v47_dof.dist_valid ? 2u : 0u) |
                                       (ai->v47_dof.is_hyperfocal ? 4u : 0u) |
                                       (ai->v47_dof.dist_is_scale ? 8u : 0u) |
                                       (((uint32_t)(ai->mfis.last_reject_reason & 7u)) << 4u) |
                                       (ai->mfis.active ? 128u : 0u));
    /* Gate 5: Read-Only Self-Check Watchdog & Block 4 AI UX telemetry */
    d->self_check_anomalies = ai->self_check.anomalies;
    for (uint32_t sc_i = 0u; sc_i < 8u; ++sc_i) {
        d->self_check_counts[sc_i] = ai->self_check.counts[sc_i];
    }
    d->ai_ux_packed = ((uint32_t)ai->ux.active_req_id & 0x0FFFu) |
                      (((uint32_t)ai->ux.ux_phase & 0x0Fu) << 12u) |
                      (((uint32_t)ai->ux.toast_code & 0xFFu) << 16u) |
                      (((uint32_t)ai->ux.disp_req_kind & 0xFFu) << 24u);
    d->self_check_hud_cnt  = ai->self_check.hud_render_cnt;
    d->self_check_reserved = gfx_pro_ota_pack_v424_diag_ext(
        ai->v424.ettr_ev_thirds,
        ai->v424.pb_cull.best_score,
        ai->v424.pb_cull.valid,
        ai->v424.pb_cull.rank_1based,
        ai->v424.pb_cull.count,
        ai->v424.pb_cull.blur_delta,
        ai->auto_fast_enabled);
#endif
    return 1u;
}

/* [TEMP-HW-PROBE] Optional bare-metal wrapper (zero bytes & zero *UND* when --no-hw-probe!) */
#if PRO_OTA_ENABLE_HW_PROBE
OTA_NOINLINE static uint32_t hw_fill_hw_probe(Gxo1HwProbePayload *out, void *ctx) {
    (void)ctx;
    return gfx_pro_hw_probe_collect_hw(out, hw_get_tick_10ms((void *)0));
}
#endif

#ifndef PRO_STILLS
/* P4-6 (v0.4.23): 1-slot pre-grabbed AI JPEG cache populated BEFORE sock_connect() on urgent Fn3
 * sessions so Live-View framing is captured at t=0ms with zero motion drift during TCP handshake!
 * BUG-P4-6A/C/D FIX:
 *   - hw_pregrab_ai_frame_live() is STRICTLY NON-DESTRUCTIVE (leaves ai->req_pending intact so
 *     hw_fill_diag_ext() reports d->ai_req_pending != 0 AND connect failure retries cleanly!).
 *   - hw_take_ai_frame() atomically consumes ai->req_pending ONLY after TCP+HELLO+DIAG_EXT succeed,
 *     and serves the pre-grab ONLY if (raw_req, req_id, ui_mode) still match; else grabs live! */
static uint8_t  s_ota_pregrab_valid      = 0u;
static uint32_t s_ota_pregrab_rc         = 0u;
static uint32_t s_ota_pregrab_raw_req    = 0u;
static uint16_t s_ota_pregrab_req_id     = 0u;
static uint8_t  s_ota_pregrab_ui_mode    = 0u;
static uint32_t s_ota_pregrab_wire_flags = 0u;
static uint8_t *s_ota_pregrab_ptr        = (uint8_t *)0;
static uint32_t s_ota_pregrab_len        = 0u;
static uint32_t s_ota_pregrab_tick       = 0u;
static uint64_t s_ota_pregrab_dhash64    = 0ULL;
static uint32_t s_ota_pregrab_shots      = 0u;
static uint16_t s_ota_pregrab_focal_x10  = 0u;
static int16_t  s_ota_pregrab_pitch_ddeg = (int16_t)-32768;
static uint32_t s_ota_pregrab_pb_gen     = 0u;

static uint8_t  s_ota_ai_retry_backoff   = 0u;
static uint16_t s_ota_ai_retry_req_id    = 0u;

OTA_NOINLINE static void hw_pregrab_ai_frame_live(void) {
    if (gfx_pro_ai_get_state == (ProAiSharedState *(*)(void))0 ||
        gfx_pro_ai_grab_current_jpeg == (uint32_t (*)(uint8_t **))0) {
        s_ota_pregrab_valid = 0u;
        return;
    }
    ProAiSharedState *ai = gfx_pro_ai_get_state();
    uint32_t req = __atomic_load_n(&ai->req_pending, __ATOMIC_ACQUIRE);
    if (req == PRO_AI_REQ_NONE) {
        s_ota_pregrab_valid = 0u;
        return;
    }

    uint16_t req_id = ai->ux.active_req_id;
    if (req_id == 0u && gfx_pro_ai_next_req_id != (uint16_t (*)(ProAiSharedState *))0) {
        req_id = gfx_pro_ai_next_req_id(ai);
    }
    uint8_t cur_ui = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE;

    /* UX2-P1-2: Preserve already-captured t~0ms JPEG across a 1.0s BUG-P4-6C connect retry! */
    if (gfx_pro_ota_pregrab_matches(s_ota_pregrab_valid, s_ota_pregrab_raw_req,
                                    s_ota_pregrab_req_id, s_ota_pregrab_ui_mode,
                                    req, req_id, cur_ui) != 0u &&
        s_ota_pregrab_rc == 1u && s_ota_pregrab_ptr != (uint8_t *)0 && s_ota_pregrab_len > 0u) {
        return;
    }

    s_ota_pregrab_valid = 0u;
    uint32_t now_t = hw_get_tick_10ms((void *)0);
    if (ai->req_tick != 0u && now_t >= ai->req_tick &&
        (now_t - ai->req_tick) > PRO_AI_UX_QUEUE_MAX_TICKS) {
        return; /* Let hw_take_ai_frame() emit empty AI_END + offline fallback cleanly */
    }

    uint8_t *jptr = (uint8_t *)0;
    uint32_t jlen = gfx_pro_ai_grab_current_jpeg(&jptr);
    if (jlen == 0u || !jptr) {
        return; /* Leave req_pending intact so hw_take_ai_frame() reports GRAB_ERR / retries live */
    }

    const ProM1SharedState *m1 = (const ProM1SharedState *)(uintptr_t)PRO_M1_SHARED_ADDR;
    s_ota_pregrab_raw_req    = req;
    s_ota_pregrab_req_id     = req_id;
    s_ota_pregrab_ui_mode    = cur_ui;
    s_ota_pregrab_wire_flags = (req & 0x0Fu) | (((uint32_t)req_id & 0x0FFFu) << 4u);
    s_ota_pregrab_ptr        = jptr;
    s_ota_pregrab_len        = jlen;
    s_ota_pregrab_rc         = 1u;
    s_ota_pregrab_tick       = now_t;
    s_ota_pregrab_dhash64    = ai->metrics.dhash64;
    s_ota_pregrab_shots      = ai->shots_checked;
    s_ota_pregrab_focal_x10  = (ai->v47_dof.valid != 0u) ? ai->v47_dof.focal_mm_x10 : 0u;
    s_ota_pregrab_pitch_ddeg = (m1->magic == PRO_M1_STATE_MAGIC && m1->ibis.level_valid != 0u)
                               ? m1->ibis.level_pitch_ddeg : (int16_t)-32768;
    s_ota_pregrab_pb_gen     = 0u;
    if (cur_ui == 4u && gfx_pro_pb_get_live_meta != (i32 (*)(ProPbFocusMeta *, u32 *))0) {
        ProPbFocusMeta pbm;
        u32 pb_gen = 0u;
        if (gfx_pro_pb_get_live_meta(&pbm, &pb_gen) != 0 && pb_gen != 0u) {
            s_ota_pregrab_pb_gen = pb_gen;
        }
    }
    s_ota_pregrab_valid = 1u;
}

OTA_NOINLINE static uint32_t hw_take_ai_frame(uint32_t *out_req_kind, uint8_t **out_jpeg_ptr,
                                              uint32_t *out_jpeg_len, void *ctx) {
    (void)ctx;
    extern uint32_t gfx_pro_ai_offline_director_run(uint32_t now_tick, uint8_t ibis_margin_pct) __attribute__((weak));
    uint8_t had_pregrab = s_ota_pregrab_valid;
    s_ota_pregrab_valid = 0u;

    if (gfx_pro_ai_get_state == (ProAiSharedState *(*)(void))0 ||
        gfx_pro_ai_grab_current_jpeg == (uint32_t (*)(uint8_t **))0) {
        return 0u;
    }
    ProAiSharedState *ai = gfx_pro_ai_get_state();
    uint32_t req = __atomic_exchange_n(&ai->req_pending, PRO_AI_REQ_NONE, __ATOMIC_ACQ_REL);
    if (req == PRO_AI_REQ_NONE) return 0u;

    uint32_t now_t = hw_get_tick_10ms((void *)0);
    uint16_t req_id = ai->ux.active_req_id;
    if (req_id == 0u && gfx_pro_ai_next_req_id != (uint16_t (*)(ProAiSharedState *))0) {
        req_id = gfx_pro_ai_next_req_id(ai);
    }
    uint8_t cur_ui = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE;

    /* UX2-P1-2 + BUG-P4-6D: Check matching pre-grab BEFORE 2.0s queue timeout so cellular
     * 2.1..4.0s connect & 1.0s BUG-P4-6C retries still deliver the exact t~0ms JPEG! */
    uint8_t pregrab_ok = (gfx_pro_ota_pregrab_matches(had_pregrab, s_ota_pregrab_raw_req,
                                                      s_ota_pregrab_req_id, s_ota_pregrab_ui_mode,
                                                      req, req_id, cur_ui) != 0u &&
                          s_ota_pregrab_rc == 1u &&
                          s_ota_pregrab_ptr != (uint8_t *)0 &&
                          s_ota_pregrab_len > 0u) ? 1u : 0u;
    uint32_t pol = gfx_pro_ota_eval_take_ai_policy(pregrab_ok, ai->req_tick, s_ota_pregrab_tick,
                                                   now_t, PRO_AI_UX_QUEUE_MAX_TICKS,
                                                   PRO_AI_OFFLINE_TIMEOUT_TICKS);
    if (pol == 1u) {
        ai->ux.grab_tick      = s_ota_pregrab_tick;
        ai->ux.cap_dhash64    = s_ota_pregrab_dhash64;
        ai->ux.cap_shots      = s_ota_pregrab_shots;
        ai->ux.cap_ui_mode    = s_ota_pregrab_ui_mode;
        ai->ux.cap_focal_x10  = s_ota_pregrab_focal_x10;
        ai->ux.cap_pitch_ddeg = s_ota_pregrab_pitch_ddeg;
        if (s_ota_pregrab_ui_mode == 4u && s_ota_pregrab_pb_gen != 0u) {
            ai->ux.cap_pb_gen = s_ota_pregrab_pb_gen;
        }
        *out_req_kind = s_ota_pregrab_wire_flags;
        *out_jpeg_ptr = s_ota_pregrab_ptr;
        *out_jpeg_len = s_ota_pregrab_len;
        gfx_pro_diag_mark(0x62u, *out_req_kind, s_ota_pregrab_len);
        return 1u;
    }
    if (pol == 2u) {
        /* Genuine queue timeout -> send empty AI_END (return 2u: 0ms server stall!)
         * AND invoke offline Local AI Director for DEEP_LIVE instead of bare AI TIMEOUT! */
        if (gfx_pro_ai_next_req_id != (uint16_t (*)(ProAiSharedState *))0) {
            (void)gfx_pro_ai_next_req_id(ai);
        }
        ai->ux.active_req_kind            = 0u;
        ai->v411.offline_fallback_pending = 0u;
        if (req == PRO_AI_REQ_DEEP_LIVE &&
            gfx_pro_ai_offline_director_run != (uint32_t (*)(uint32_t, uint8_t))0) {
            const ProM1SharedState *m1 = (const ProM1SharedState *)(uintptr_t)PRO_M1_SHARED_ADDR;
            uint8_t margin = (m1->magic == PRO_M1_STATE_MAGIC) ? m1->ibis.margin_pct : 100u;
            ai->ux.ux_phase = (uint8_t)PRO_AI_UX_IDLE;
            (void)gfx_pro_ai_offline_director_run(now_t, margin);
        } else {
            ai->ux.ux_phase = (uint8_t)PRO_AI_UX_TOAST;
            if (gfx_pro_ai_set_ux_toast != (void (*)(ProAiSharedState *, uint8_t, uint32_t, uint32_t))0) {
                gfx_pro_ai_set_ux_toast(ai, (uint8_t)PRO_AI_TOAST_TIMEOUT, now_t, PRO_AI_UX_TOAST_ERR_TICKS);
            }
        }
        *out_req_kind = 0u;
        *out_jpeg_ptr = (uint8_t *)0;
        *out_jpeg_len = 0u;
        return 2u;
    }

    uint8_t *jptr = (uint8_t *)0;
    uint32_t jlen = gfx_pro_ai_grab_current_jpeg(&jptr);
    if (jlen == 0u || !jptr) {
        ai->ai_err_cnt++;
        ai->ux.active_req_kind            = 0u;
        ai->v411.offline_fallback_pending = 0u;
        ai->ux.ux_phase                   = (uint8_t)PRO_AI_UX_TOAST;
        if (gfx_pro_ai_set_ux_toast != (void (*)(ProAiSharedState *, uint8_t, uint32_t, uint32_t))0) {
            gfx_pro_ai_set_ux_toast(ai, (uint8_t)PRO_AI_TOAST_GRAB_ERR, now_t, PRO_AI_UX_TOAST_ERR_TICKS);
        }
        gfx_pro_diag_mark(0x61u, req, ai->last_err);
        *out_req_kind = 0u;
        *out_jpeg_ptr = (uint8_t *)0;
        *out_jpeg_len = 0u;
        return 2u; /* Signal server immediately with empty AI_END (0 ms delay) */
    }
    /* Tightly couple exact capture scene fingerprint at JPEG grab time! */
    {
        const ProM1SharedState *m1 = (const ProM1SharedState *)(uintptr_t)PRO_M1_SHARED_ADDR;
        ai->ux.grab_tick      = now_t;
        ai->ux.cap_dhash64    = ai->metrics.dhash64;
        ai->ux.cap_shots      = ai->shots_checked;
        ai->ux.cap_ui_mode    = cur_ui;
        ai->ux.cap_focal_x10  = (ai->v47_dof.valid != 0u) ? ai->v47_dof.focal_mm_x10 : 0u;
        ai->ux.cap_pitch_ddeg = (m1->magic == PRO_M1_STATE_MAGIC && m1->ibis.level_valid != 0u)
                                ? m1->ibis.level_pitch_ddeg : (int16_t)-32768;
        if (ai->ux.cap_ui_mode == 4u &&
            gfx_pro_pb_get_live_meta != (i32 (*)(ProPbFocusMeta *, u32 *))0) {
            ProPbFocusMeta pbm;
            u32 pb_gen = 0u;
            if (gfx_pro_pb_get_live_meta(&pbm, &pb_gen) != 0 && pb_gen != 0u) {
                ai->ux.cap_pb_gen = pb_gen;
            }
        }
    }
    /* Block 4 zero-bloat wire packing: GXO1_CMD_AI_END.flags = (req_kind & 0xF) | (req_id << 4) */
    *out_req_kind = (req & 0x0Fu) | (((uint32_t)req_id & 0x0FFFu) << 4u);
    *out_jpeg_ptr = jptr;
    *out_jpeg_len = jlen;
    gfx_pro_diag_mark(0x62u, *out_req_kind, jlen);
    return 1u;
}

OTA_NO_NEON static uint8_t *hw_get_hud_stage_buf(uint32_t *out_cap, void *ctx) {
    (void)ctx;
    if (out_cap) *out_cap = PRO_AI_JPEG_BUF_CAP;
    return (uint8_t *)(uintptr_t)PRO_AI_JPEG_BUF_ADDR;
}

/* v0.4.8 C1 One-Touch Gemini AI Auto-Arm Director:
 * Strictly gated behind:
 *   1. Authenticated E2E-encrypted HUD header with PRO_AI_HUD_FLAG_AUTO_ARM (Fn3 Live View ONLY!)
 *   2. Active Still C1 Live View (ui_mode==3, is_live_rec_act(sys_mode), mode_dial==5, stock_menu==0)
 *   3. 100% RAM-only, zero BKUP writes, zero NOR writes; fail-closed IS Boost cannot bypass fault! */
OTA_NOINLINE uint32_t gfx_pro_ai_apply_c1_director(uint8_t mode_flags) {
    if ((mode_flags & PRO_AI_HUD_FLAG_AUTO_ARM) == 0u) return 0u;
    if (gfx_pro_ai_get_state == (ProAiSharedState *(*)(void))0) return 0u;
    ProAiSharedState *ai = gfx_pro_ai_get_state();
    if (!ai || ai->magic != PRO_AI_STATE_MAGIC) return 0u;

    uint8_t ui_mode    = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE;
    uint8_t sys_mode   = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_SYS_MODE;
    uint8_t stock_menu = *(const volatile uint8_t *)(uintptr_t)PRO_M1_FW_STOCK_MENU_ADDR;
    uint8_t mode_dial  = *(const volatile uint8_t *)(uintptr_t)PRO_M1_FW_MODE_DIAL_ADDR;
    if (ui_mode != 3u || is_live_rec_act(sys_mode) == 0u || stock_menu != 0u || mode_dial != PRO_M1_MODE_DIAL_C1) {
        return 0u;
    }

    uint8_t act        = (uint8_t)((mode_flags & PRO_AI_HUD_ACT_MASK) >> PRO_AI_HUD_ACT_SHIFT);
    uint8_t want_boost = ((mode_flags & PRO_AI_HUD_FLAG_IS_BOOST) != 0u) ? 1u : 0u;
    /* ReAud5-Pack2 P1: Fail-closed on unknown/reserved act values (> PRO_AI_ACT_LIVE_ND4)! */
    if (act > PRO_AI_ACT_LIVE_ND4) {
        return 0u;
    }

    /* v0.4.15 Pure-JPEG Guard: multi-frame RAW stacks require RAW enabled in bQuality (0x01C736A9) */
    uint8_t jpeg_downgraded = 0u;
    if (act != PRO_AI_ACT_SINGLE && gfx_pro_ai_is_raw_quality != (uint32_t (*)(uint8_t))0) {
        uint8_t bkup_q = *(const volatile uint8_t *)(uintptr_t)PRO_AI_FW_BKUP_QUALITY_ADDR;
        if (!gfx_pro_ai_is_raw_quality(bkup_q)) {
            act             = (uint8_t)PRO_AI_ACT_SINGLE;
            jpeg_downgraded = 1u;
        }
    }

    uint8_t menu_ok = (&g_pro_menu_state != (ProNativeMenuState *)0 &&
                       g_pro_menu_state.magic == PRO_MENU_STATE_MAGIC) ? 1u : 0u;

    if (act == PRO_AI_ACT_SINGLE) {
        if (gfx_pro_lnd_dgo_disarm != (void (*)(void))0) gfx_pro_lnd_dgo_disarm();
        /* ReAud5-Pack2 P1: If TSK_recbf is mid-merge (busy!=0), disarm deferred via Dekker
         * pending_disarm — skip mutating menus / mfis_live_nd_water until lnd_do_disarm_locked() runs! */
        uint32_t lnd_busy = (&g_pro_lnd_dgo_state != (ProLiveNdDgoState *)0 &&
                             g_pro_lnd_dgo_state.magic == PRO_LND_DGO_MAGIC)
                            ? __atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE) : 0u;
        if (lnd_busy == 0u) {
            if (menu_ok != 0u) {
                gfx_pro_ota_sync_c1_director_menus(g_pro_menu_state.values, PRO_DGRP_COUNT, act);
                if (__atomic_load_n(&g_pro_menu_state.pro_raw_bit_mode, __ATOMIC_ACQUIRE) == 0x20u) {
                    __atomic_store_n(&g_pro_menu_state.pro_raw_bit_mode, 0u, __ATOMIC_RELEASE);
                }
            }
            ai->v411.mfis_live_nd_water = 0u;
        }
        ai->ai_director_armed = 0u;
    } else if (act == PRO_AI_ACT_SW_DGO) {
        /* ReAud5-Pack2 P1: Require arm_*() != 0u before mutating menus/director/water state! */
        if (gfx_pro_lnd_dgo_arm_sw_dgo == (uint32_t (*)(uint32_t, uint32_t))0 ||
            gfx_pro_lnd_dgo_arm_sw_dgo(1024u, 0u) == 0u) {
            return 0u;
        }
        if (menu_ok != 0u) {
            gfx_pro_ota_sync_c1_director_menus(g_pro_menu_state.values, PRO_DGRP_COUNT, act);
            /* ReAud5-Pack2 P2-2: Clear stale 16-BIT(DGO) (0x20) when AI Director owns SW-DGO! */
            if (__atomic_load_n(&g_pro_menu_state.pro_raw_bit_mode, __ATOMIC_ACQUIRE) == 0x20u) {
                __atomic_store_n(&g_pro_menu_state.pro_raw_bit_mode, 0u, __ATOMIC_RELEASE);
            }
        }
        ai->ai_director_armed      = 1u;
        ai->v411.mfis_live_nd_water = 0u;
    } else if (act == PRO_AI_ACT_HH_IS_4F || act == PRO_AI_ACT_LIVE_ND4) {
        if (gfx_pro_lnd_dgo_arm_live_nd == (uint32_t (*)(uint32_t))0 ||
            gfx_pro_lnd_dgo_arm_live_nd(4u) == 0u) {
            return 0u;
        }
        if (menu_ok != 0u) {
            gfx_pro_ota_sync_c1_director_menus(g_pro_menu_state.values, PRO_DGRP_COUNT, act);
            if (__atomic_load_n(&g_pro_menu_state.pro_raw_bit_mode, __ATOMIC_ACQUIRE) == 0x20u) {
                __atomic_store_n(&g_pro_menu_state.pro_raw_bit_mode, 0u, __ATOMIC_RELEASE);
            }
        }
        ai->ai_director_armed      = 1u;
        /* Explicit LIVE_ND4 preserves silky water blur (anti_ghost=0); HH_IS_4F anti-ghosts! */
        ai->v411.mfis_live_nd_water = (act == PRO_AI_ACT_LIVE_ND4) ? 1u : 0u;
    } else if (act == PRO_AI_ACT_LIVE_GND4) {
        if (gfx_pro_lnd_dgo_arm_live_gnd == (uint32_t (*)(uint32_t))0 ||
            gfx_pro_lnd_dgo_arm_live_gnd(2u) == 0u) {
            return 0u;
        }
        /* P0-3 + UX-2 P1-2: Clear all other multi-frame menu flags & set LIVE_GND=2 so horizon line renders! */
        if (menu_ok != 0u) {
            gfx_pro_ota_sync_c1_director_menus(g_pro_menu_state.values, PRO_DGRP_COUNT, act);
            if (__atomic_load_n(&g_pro_menu_state.pro_raw_bit_mode, __ATOMIC_ACQUIRE) == 0x20u) {
                __atomic_store_n(&g_pro_menu_state.pro_raw_bit_mode, 0u, __ATOMIC_RELEASE);
            }
        }
        ai->ai_director_armed      = 2u;
        ai->v411.mfis_live_nd_water = 0u;
    }

    /* P0-2 (v0.4.23) + v0.4.25 OIS-Off Guard: Honestly wire ai_director_boost -> v47_boost
     * ONLY when IBIS/OIS is physically active (in_blur_mode != 0)! */
    if (*(const volatile uint8_t *)(uintptr_t)PRO_V47_FW_IN_BLUR_MODE_U8 == 0u) {
        want_boost = 0u;
    }
    ai->ai_director_boost    = (want_boost != 0u && act != PRO_AI_ACT_SINGLE) ? 1u : 0u;
    ai->ai_director_last_act = act;
    ai->ai_director_apply_cnt += 1u;
    gfx_pro_diag_mark(0x65u, (uint32_t)act | ((uint32_t)ai->ai_director_boost << 8u), 0u);
    /* v0.4.25 P1-5 Honest HUD: If Pure-JPEG guard downgraded a multi-frame act to SINGLE,
     * return 0u after disarming so hw_apply_hud_overlay() latches disp_is_stale_warn=1u and
     * paints the honest amber "NO ARM" / "REF ONLY - NOT ARMED" banner over stale [已启:...]! */
    return (jpeg_downgraded != 0u) ? 0u : 1u;
}

OTA_NOINLINE static uint32_t hw_apply_hud_overlay(const uint8_t *wire_buf, uint32_t wire_len,
                                                  uint32_t scene_id, uint32_t rtt_ms, void *ctx) {
    (void)ctx;
    if (gfx_pro_ai_get_state == (ProAiSharedState *(*)(void))0 ||
        gfx_pro_ai_get_overlay == (ProAiHudOverlay *(*)(void))0 ||
        gfx_pro_ai_decode_hud_rle == (uint32_t (*)(ProAiHudOverlay *, const uint8_t *, uint32_t, uint32_t))0) {
        return 1u;
    }
    ProAiSharedState *ai = gfx_pro_ai_get_state();
    ProAiHudOverlay  *ov = gfx_pro_ai_get_overlay();
    uint32_t now_tk = hw_get_tick_10ms((void *)0);

    /* Block 4: Enforce arrival req_id + scene/mode/shot/swipe/dHash freshness & Deep-protect gate! */
    const ProOtaSharedState *ota = (const ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    uint32_t meta_res      = (ota->magic == PRO_OTA_STATE_MAGIC) ? ota->last_hud_meta_reserved : 0u;
    uint16_t resp_req_id   = (uint16_t)(meta_res & 0x0FFFu);
    uint8_t  resp_req_kind = (uint8_t)((meta_res >> 16u) & 0x0Fu);
    uint8_t  cur_ui        = *(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE;
    uint8_t  cur_menu      = *(const volatile uint8_t *)(uintptr_t)PRO_M1_FW_STOCK_MENU_ADDR;
    const ProM1SharedState *m1 = (const ProM1SharedState *)(uintptr_t)PRO_M1_SHARED_ADDR;
    int16_t  cur_pitch     = (m1->magic == PRO_M1_STATE_MAGIC && m1->ibis.level_valid != 0u)
                             ? m1->ibis.level_pitch_ddeg : (int16_t)-32768;
    uint16_t cur_focal     = (ai->v47_dof.valid != 0u) ? ai->v47_dof.focal_mm_x10 : 0u;
    uint32_t cur_pb_gen    = ai->v411.pb_sharp_last_gen;
    if (cur_ui == 4u && gfx_pro_pb_get_live_meta != (i32 (*)(ProPbFocusMeta *, u32 *))0) {
        ProPbFocusMeta pbm;
        u32 pg = 0u;
        if (gfx_pro_pb_get_live_meta(&pbm, &pg) != 0 && pg != 0u) cur_pb_gen = pg;
    }

    uint32_t gate = 0u;
    if (gfx_pro_ai_eval_response_gate !=
            (uint32_t (*)(const ProAiSharedState *, const ProAiHudOverlay *, uint16_t, uint8_t,
                          uint8_t, uint8_t, uint32_t, uint32_t, uint64_t, int16_t, uint16_t, uint32_t))0) {
        gate = gfx_pro_ai_eval_response_gate(ai, ov, resp_req_id, resp_req_kind,
                                             cur_ui, cur_menu, ai->shots_checked, cur_pb_gen,
                                             ai->metrics.dhash64, cur_pitch, cur_focal, now_tk);
    }
    if (gate >= 2u) {
        /* Stale / mismatched / protected against Auto-Fast -> NEVER display, NEVER auto-arm!
         * UX-2 P2-4(2): Legacy/untagged (resp_req_id==0) drop while manual Deep Live result is
         * displayed drops silently without overwriting ux_phase or clearing active_req_kind! */
        if (gfx_pro_ota_should_toast_stale_drop(gate, resp_req_id, ai->ux.active_req_id,
                                                ai->ux.ux_phase, ai->ux.disp_req_kind) != 0u) {
            ai->v411.offline_fallback_pending = 0u;
            ai->ux.active_req_kind            = 0u;
            ai->ux.ux_phase                   = (uint8_t)PRO_AI_UX_TOAST;
            if (gfx_pro_ai_set_ux_toast != (void (*)(ProAiSharedState *, uint8_t, uint32_t, uint32_t))0) {
                gfx_pro_ai_set_ux_toast(ai, (uint8_t)PRO_AI_TOAST_STALE, now_tk, PRO_AI_UX_TOAST_SHORT_TICKS);
            }
            if (gfx_pro_ai_self_check_note != (void (*)(ProAiSharedState *, uint32_t))0) {
                gfx_pro_ai_self_check_note(ai, PRO_SC_ANOM_AI_STALE_APPLY);
            }
        }
        gfx_pro_diag_mark(0x67u, ((uint32_t)resp_req_id << 16u) | gate, rtt_ms);
        return 0u; /* Clean ACK to server (intentionally dropped stale response) */
    }

    uint32_t rc = gfx_pro_ai_decode_hud_rle(ov, wire_buf, wire_len, now_tk);
    if (rc == PRO_AI_ERR_OK) {
        ai->ai_ok_cnt++;
        ai->last_rtt_ms      = rtt_ms;
        ai->last_scene_id    = (uint8_t)scene_id;
        ai->last_overlay_seq = ov->overlay_seq;
        ai->last_err         = PRO_AI_ERR_OK;
        /* Cloud overlay arrived -> cancel any pending offline timeout & clear offline pill */
        ai->v411.offline_fallback_pending   = 0u;
        ai->v411.offline_banner_expire_tick = 0u;
        ai->ux.active_req_kind              = 0u;
        ai->ux.ux_phase                     = (uint8_t)PRO_AI_UX_RESULT;
        ai->ux.disp_req_id                  = resp_req_id;
        ai->ux.disp_req_kind                = resp_req_kind;
        ai->ux.disp_moved                   = (gate == 1u) ? 1u : 0u;
        ai->ux.pan_drift_ticks              = 0u;
        {
            uint8_t wants_arm = ((ov->mode_flags & PRO_AI_HUD_FLAG_AUTO_ARM) != 0u &&
                                 ((ov->mode_flags & PRO_AI_HUD_ACT_MASK) >> PRO_AI_HUD_ACT_SHIFT) !=
                                     PRO_AI_ACT_SINGLE) ? 1u : 0u;
            uint32_t armed_ok = 0u;
            if (gate == 0u) {
                armed_ok = gfx_pro_ai_apply_c1_director(ov->mode_flags);
            }
            /* v0.4.25 P0-4 Honest HUD: If the card promised [已启:...] yet gate==1 skipped arming
             * (or director refused), latch disp_is_stale_warn=1 so renderer covers line2 with amber
             * "REF ONLY - NOT ARMED" + "NO ARM" badge — NEVER show a lying auto-arm promise! */
            ai->ux.disp_is_stale_warn = (wants_arm != 0u && armed_ok == 0u) ? 1u : 0u;
        }
        gfx_pro_diag_mark(0x64u, ov->overlay_seq, rtt_ms);
    } else {
        ai->ai_err_cnt++;
        ai->last_err = rc;
    }
    return rc;
}

#endif
/* Strictly READ-ONLY snapshot of verified section5 BSS IBIS/Level structs (zero writes!) */
OTA_NOINLINE static void hw_fill_bis_snap(Gxo1BisSnapPayload *b, void *ctx) {
    (void)ctx;
    uint32_t ticks = 0u;
    ((void (*)(uint32_t *, uint32_t *))PRO_OTA_FW_TICK_GET)(&ticks, (uint32_t *)0);
    b->magic      = GXO1_BIS_SNAP_MAGIC;
    b->tick_10ms  = ticks;
    b->tmr7_54mhz = *(volatile uint32_t *)PRO_OTA_FW_TMR7_CUR;
#ifdef PRO_STILLS
    b->flags = 15;
#else
    b->flags      = (gfx_pro_m1_pack_telem_u32 != (uint32_t (*)(void))0)
                        ? gfx_pro_m1_pack_telem_u32()
                        : 0x0Fu; /* bits 0..3: bis_ctrl..bis_live; bits 4..31: M1 telem */
#endif
    ota_memcpy(b->bis_ctrl_raw,  (const void *)(uintptr_t)PRO_OTA_FW_BIS_CTRL_ADDR,  64u);
    ota_memcpy(b->bis_flags_raw, (const void *)(uintptr_t)PRO_OTA_FW_BIS_FLAGS_ADDR, 128u);
    ota_memcpy(b->levelsens_raw, (const void *)(uintptr_t)PRO_OTA_FW_LEVELSENS_ADDR, 304u);
    ota_memcpy(b->bis_live_raw,  (const void *)(uintptr_t)PRO_OTA_FW_BIS_LIVE_ADDR,  512u);
}

OTA_NO_NEON static ProOtaSharedState *ota_state(void) {
    ProOtaSharedState *st = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (st->magic != PRO_OTA_STATE_MAGIC) {
        ota_memclr(st, (uint32_t)sizeof(*st));
        __asm__ volatile("dmb sy" ::: "memory");
        st->magic = PRO_OTA_STATE_MAGIC;
    }
    return st;
}

OTA_NOINLINE ProOtaSharedState *gfx_pro_ota_transition_begin(void) {
    ProOtaSharedState *st = ota_state();
    pro_ota_wlan_close_begin(st);
    return st;
}

OTA_NOINLINE static uint32_t hw_pick_target(ProOtaSharedState *st, uint16_t *out_port) {
    if (st->cfg_ip_be != 0u) {
        *out_port = (st->cfg_port != 0u) ? st->cfg_port : PRO_OTA_DEFAULT_HOST_PORT;
        return st->cfg_ip_be;
    }
    if (st->wifi_mode == 1u) {
        /* Camera AP mode fallback (192.168.0.1 -> phone .2) */
        *out_port = PRO_OTA_DEFAULT_HOST_PORT;
        return ota_ipv4_be(192u, 168u, 0u, 2u);
    }
    /* Primary mode (STA via phone hotspot or home Wi-Fi): connect directly to baked-in VM! */
    *out_port = PRO_OTA_DEFAULT_HOST_PORT;
    return PRO_OTA_DEFAULT_HOST_IP_BE;
}

static uint32_t hw_burst;
OTA_NOINLINE static void hw_radio_sample(ProOtaRadio *s, void *ctx) {
    s->radio = pro_bg_wifi_hw_radio_status();
    s->now = hw_get_tick_10ms(ctx);
    s->handle = *(const volatile uint32_t *)PRO_OTA_FW_WLAN_HANDLE_ADDR;
    s->active = pro_bg_wifi_read8(PRO_BG_WIFI_FW_IF_ACTIVE);
    s->linked = pro_bg_wifi_read8(PRO_BG_WIFI_FW_STA_CTX_ADDR + 0x10u);
    s->l2 = pro_bg_wifi_read8(PRO_BG_WIFI_FW_L2_OK_ADDR);
    s->sta_ok = pro_bg_wifi_read8(PRO_OTA_FW_STA_CONN_FLAG);
    s->sleeping = ota_sleep_blocked();
    s->media = pro_wifi_media_bits();
    ProAiSharedState *ai = gfx_pro_ai_get_state ? gfx_pro_ai_get_state() : 0;
    hw_burst = ai && ai->magic == PRO_AI_STATE_MAGIC ? ai->v49_burst.state : 0u;
    s->capture = hw_burst || pro_bg_wifi_capture_screen(*(const volatile uint16_t *)0x01CC6424u) ||
                 pro_bg_wifi_recording(*(const volatile uint32_t *)0x02F3BDECu) ||
                 (&g_pro_lnd_dgo_state && g_pro_lnd_dgo_state.magic == PRO_LND_DGO_MAGIC &&
                  (OTA_LOAD(g_pro_lnd_dgo_state.busy) ||
                   (OTA_LOAD(g_pro_lnd_dgo_state.armed) && OTA_LOAD(g_pro_lnd_dgo_state.frames_done))));
}

OTA_NOINLINE static uint32_t ota_run_tick(void) {
    ProOtaSharedState *st = ota_state();
    uint8_t *io_buf = (uint8_t *)(uintptr_t)PRO_OTA_IO_BUF_ADDR;

    static const ProOtaHalOps k_hw_hal = {
        hw_sock_connect, hw_sock_send_all, hw_sock_recv_all, hw_sock_close,
        hw_fs_open, hw_fs_read, hw_fs_write, hw_fs_seek, hw_fs_close,
        hw_fs_drive, hw_card_busy, hw_fill_hello, hw_fill_bis_snap,
#ifdef PRO_STILLS
        hw_fill_diag_ext,
#if PRO_OTA_ENABLE_HW_PROBE
        hw_fill_hw_probe,
#else
        0,
#endif
        0, 0, 0, hw_get_tick_10ms,
#else
#if PRO_OTA_ENABLE_HW_PROBE
        hw_fill_diag_ext, hw_fill_hw_probe, hw_take_ai_frame, hw_get_hud_stage_buf,
#else
        hw_fill_diag_ext, (uint32_t (*)(Gxo1HwProbePayload *, void *))0, hw_take_ai_frame, hw_get_hud_stage_buf,
#endif
        hw_apply_hud_overlay, hw_get_tick_10ms,
#endif
        hw_get_secret, hw_get_entropy32,
        hw_get_slot_ptr, hw_get_disp_ptr, hw_get_commit_req_ptr, hw_dcache_clean,
        hw_get_active_slot, hw_get_dlog_ring, (void *)0, 0u, hw_install_allowed, hw_mount_id
    };

    st->poll_divider += 1u;
    ProBgWifiSharedState *bg = (ProBgWifiSharedState *)PRO_BG_WIFI_SHARED_ADDR;
    pro_bg_wifi_signal_pcsh(bg, pro_bg_wifi_read8(PRO_BG_WIFI_FW_NEXT_UI_MODE));

    /* Unfreeze gfx-wifi worker cleanly after any A/B hot-swap commit */
    {
        ProBgWifiSharedState *bgw = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
        if (bgw->magic == PRO_BG_WIFI_STATE_MAGIC &&
            __atomic_load_n(&bgw->ab_freeze, __ATOMIC_ACQUIRE) != 0u) {
            __atomic_store_n(&bgw->ab_freeze, 0u, __ATOMIC_RELEASE);
        }
    }

    /* Run 20 Hz Milestone 1 IBIS telemetry & Soft-Sleep 1h/15% cold-off watchdog */
    if (gfx_pro_m1_bg_tick != (void (*)(void))0) {
        gfx_pro_m1_bg_tick();
    }
    /* v0.4.21 P0-2: Always-running 20 Hz leave-Playback / card-swap / timeout invalidator */
    if (gfx_pro_p1_hdr_cache_on_ui_mode != (void (*)(uint32_t))0) {
        gfx_pro_p1_hdr_cache_on_ui_mode((uint32_t)(*(const volatile uint8_t *)(uintptr_t)0x01CBFC98u));
    }

    /* v0.4.22 P1-1: Pause BOTH GFXDIAG.LOG SD flush AND Wi-Fi OTA heartbeats while Soft-Sleeping!
     * Strictly BEFORE gfx_pro_ota_flush_sdlog() so Soft-Sleep performs 0 SD writes! */
#ifdef PRO_STILLS
    extern uint32_t gfx_pro_native_menus_get_val(uint32_t);
    /* gfx-ota owns the FSM. Never let a TCP session stall an S1 release or timeout. */
    if (gfx_pro_stills_hil_running()) return gfx_pro_m1_is_burst_or_stack_busy() ? 1u : 0u;
    uint32_t desk = gfx_pro_m1_is_sleeping();
    /* Count down the radio settle window at 20 Hz even in standby.
     * On USB-C PD, poll every 2 s (40 ticks) idle, 300 ms during 10 s HIL burst, and immediately on unsent HIL result. */
    static uint16_t s_hil_burst_ticks;
    if (s_hil_burst_ticks > 0u) --s_hil_burst_ticks;
    uint32_t hil_unsent = gfx_pro_stills_hil_has_unsent_result() != (const Gxo1HilTestRes *)0 ? 1u : 0u;
    if (hil_unsent) s_hil_burst_ticks = 200u; /* 10 s active HIL burst window */
    uint32_t desk_mod = (s_hil_burst_ticks > 0u) ? 6u : 40u;
    if (desk && (!gfx_pro_stills_hil_desk_standby_poll_ok() ||
                 (!st->settle && !hil_unsent && (st->poll_divider % desk_mod)))) return 0u;
    if (gfx_pro_native_menus_get_val(48) == PRO_BG_WIFI_MENU_OFF) {
        if (!desk && (st->poll_divider % 10u) == 0u) {
            (void)pro_ota_defer_file_io(st, io_buf, &k_hw_hal, 0u);
        }
        return (gfx_pro_m1_is_burst_or_stack_busy && gfx_pro_m1_is_burst_or_stack_busy()) ? 1u : 0u;
    }
#endif
#ifndef PRO_STILLS
    const uint32_t desk = 0;
#endif
    uint32_t path = hw_radio_allowed(OTA_POLL);
    if (!desk && gfx_pro_m1_is_sleeping && gfx_pro_m1_is_sleeping()) return 0u;
    if (!desk && (st->poll_divider % 10u) == 0u &&
        pro_ota_defer_file_io(st, io_buf, &k_hw_hal, 0u)) path = OTA_DENIED;
    if (!path) return hw_burst ? 1u : 0u;

    /* Diagnostic traffic never requests an urgent network wakeup.
     * BUG-P4-6C: Respect bounded 1.0 s retry cooldown after a failed connect for the SAME req_id
     * so transient network drops retry cleanly without 50 ms spin-loop OR 10-15 s stall! */
    uint32_t cur_ui_mode = (uint32_t)(*(const volatile uint8_t *)(uintptr_t)PRO_OTA_FW_UI_MODE);
#ifndef PRO_STILLS
    uint32_t ai_pending  = 0u;
    uint16_t ai_req_id   = 0u;
    uint32_t cur_shots   = st->last_shot_seq;
    if (gfx_pro_ai_get_state != (ProAiSharedState *(*)(void))0) {
        ProAiSharedState *ai = gfx_pro_ai_get_state();
        if (ai && ai->magic == PRO_AI_STATE_MAGIC) {
            ai_pending = __atomic_load_n(&ai->req_pending, __ATOMIC_ACQUIRE);
            ai_req_id  = ai->ux.active_req_id;
            cur_shots  = ai->shots_checked;
        }
    }
    if (ai_pending == PRO_AI_REQ_NONE || ai_req_id != s_ota_ai_retry_req_id) {
        s_ota_ai_retry_backoff = 0u;
    }
    uint32_t ai_instant = (ai_pending != PRO_AI_REQ_NONE && s_ota_ai_retry_backoff == 0u) ? 1u : 0u;
    uint32_t urgent = (ai_instant != 0u ||
                       st->sessions_ok < 3u ||
                       cur_shots != st->last_shot_seq) ? 1u : 0u;
#endif
#ifdef PRO_STILLS
    uint32_t urgent = (st->sessions_ok < 3u || hil_unsent != 0u) ? 1u : 0u;
    uint32_t cur_shots = st->last_shot_seq;
#endif
    if (urgent != 0u && __atomic_load_n(&st->wifi_up, __ATOMIC_ACQUIRE) != 0u) {
        st->cooldown_ticks = 0u;
    }

    if (!desk && st->cooldown_ticks > 0u) {
        st->cooldown_ticks -= 1u;
        ota_diag.reason = OTA_BACKOFF;
        return 0u;
    }

    if (!gfx_pro_ota_probe_link(st, bg, &hw_link)) return 0u;
    if (!desk && pro_ota_defer_file_io(st, io_buf, &k_hw_hal, 1u)) return 0u;
    uint16_t port = PRO_OTA_DEFAULT_HOST_PORT;
    uint32_t ip_be = hw_pick_target(st, &port);
    /* S-2 + P4-6: Optimize session payload & latency!
     * - Idle Playback: skip 1,040 B BIS_SNAP.
     * - Urgent Fn3/AI session: non-destructively pre-grab/encode JPEG BEFORE sock_connect()
     *   (zero motion drift, ai->req_pending kept intact for DIAG_EXT & retry!), defer BIS_SNAP,
     *   HW_PROBE, and SDLOG upload via skip_sdlog=1 (NEVER nulling fs_open so SD OTA stays safe!). */
    ProOtaHalOps session_hal;
    ota_memcpy(&session_hal, &k_hw_hal, sizeof(session_hal));
    if (desk) {
        session_hal.skip_sdlog = 1;
        session_hal.fs_open = 0;
        session_hal.fs_write = 0;
        session_hal.fill_hw_probe = 0;
        session_hal.fill_bis_snap = 0;
    }
#ifndef PRO_STILLS
    if (ai_pending != PRO_AI_REQ_NONE) {
        hw_pregrab_ai_frame_live();
        session_hal.fill_bis_snap = (void (*)(Gxo1BisSnapPayload *, void *))0;
        session_hal.fill_hw_probe = (uint32_t (*)(Gxo1HwProbePayload *, void *))0;
        session_hal.skip_sdlog    = 1u;
    } else
#endif
    if (cur_ui_mode == 4u) {
        session_hal.fill_bis_snap = (void (*)(Gxo1BisSnapPayload *, void *))0;
    }
    if (!hw_radio_allowed(OTA_SESSION)) return 0u;
    st->last_shot_seq = cur_shots;
    uint32_t pre_sessions_ok = st->sessions_ok;
    uint32_t commit_magic = gfx_pro_ota_run_session(st, io_buf, PRO_OTA_IO_BUF_SIZE,
                                                    &session_hal, ip_be, port);
    gfx_pro_diag_mark(0x48u, (st->last_stage << 16u) | (st->last_err & 0xFFFFu), st->sessions_ok);
    /* S-2 + BUG-P4-6C/6C-2 + UX2-P1-2: Adaptive idle backoff; if AI request still pending after
     * connect/wifi fail (sessions_ok unchanged!), cap retry cooldown to 1.0 s (20 ticks) AND
     * preserve s_ota_pregrab_* so the t~0ms JPEG survives the 1.0 s retry! */
    uint32_t post_urgent = (st->sessions_ok < 3u) ? 1u : 0u;
#ifndef PRO_STILLS
    uint32_t post_ai_pend = 0u;
    uint16_t post_ai_id   = 0u;
    if (gfx_pro_ai_get_state != (ProAiSharedState *(*)(void))0) {
        ProAiSharedState *ai = gfx_pro_ai_get_state();
        if (ai && ai->magic == PRO_AI_STATE_MAGIC) {
            post_ai_pend = __atomic_load_n(&ai->req_pending, __ATOMIC_ACQUIRE);
            post_ai_id   = ai->ux.active_req_id;
        }
    }
    if (post_ai_pend != PRO_AI_REQ_NONE &&
        (st->last_err != GXO1_OK || st->sessions_ok == pre_sessions_ok)) {
        s_ota_ai_retry_backoff = 1u;
        s_ota_ai_retry_req_id  = post_ai_id;
        st->cooldown_ticks     = PRO_OTA_AI_RETRY_COOLDOWN;
    } else {
        s_ota_pregrab_valid    = 0u;
        s_ota_ai_retry_backoff = 0u;
        if (post_ai_pend != PRO_AI_REQ_NONE) post_urgent = 1u;
        st->cooldown_ticks = gfx_pro_ota_adaptive_cooldown_ticks(post_urgent, st->last_decision_active, cur_ui_mode);
    }

#endif
#ifdef PRO_STILLS
    if (st->last_decision_active || hil_unsent ||
        gfx_pro_stills_hil_has_unsent_result() != (const Gxo1HilTestRes *)0) {
        s_hil_burst_ticks = 200u; /* keep 300 ms inter-step cadence for 10 s */
    }
    if (gfx_pro_stills_hil_has_unsent_result() != (const Gxo1HilTestRes *)0) {
        st->cooldown_ticks = 1u; /* 50 ms immediate HIL result return */
    } else if (gfx_pro_stills_hil_usbc_pd()) {
        st->cooldown_ticks = (s_hil_burst_ticks > 0u) ? 6u : 40u; /* USB-C PD: 300 ms HIL burst / 2 s idle */
    } else {
        st->cooldown_ticks = gfx_pro_ota_adaptive_cooldown_ticks(post_urgent, st->last_decision_active, cur_ui_mode);
    }
#endif
    /* Park gfx-wifi worker cleanly inside .pro_immutable before committing Slot A <-> Slot B!
     * ReAud3-3 P1-1 + R3-1A-P1-1 + R3-1A-P2-1: Verify multi-frame RAW stack, auto-burst FSM,
     * and Core-0 cancel critical section are ALL idle BOTH before and AFTER bgw->worker_in_tick
     * freeze, and release any active S1 Fabric /3 vote before returning 'ABCM'! */
    if (commit_magic == 0x4142434Du) {
        if (&g_pro_lnd_dgo_state != (ProLiveNdDgoState *)0 &&
            g_pro_lnd_dgo_state.magic == PRO_LND_DGO_MAGIC) {
            for (uint32_t w = 0u; w < 300u; ++w) {
                if (__atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE) == 0u) break;
                ((void (*)(uint32_t))PRO_OTA_FW_DLY_TSK)(1u);
            }
            if (__atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE) != 0u ||
                __atomic_load_n(&g_pro_lnd_dgo_state.frames_done, __ATOMIC_ACQUIRE) != 0u) {
                return 0u;
            }
        }
        ProBgWifiSharedState *bgw = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
        uint32_t bgw_froze = 0u;
        if (bgw->magic == PRO_BG_WIFI_STATE_MAGIC) {
            __atomic_store_n(&bgw->ab_freeze, 1u, __ATOMIC_SEQ_CST);
            bgw_froze = 1u;
            for (uint32_t w = 0u; w < 100u; ++w) {
                if (__atomic_load_n(&bgw->worker_in_tick, __ATOMIC_ACQUIRE) == 0u) break;
                ((void (*)(uint32_t))PRO_OTA_FW_DLY_TSK)(1u);
            }
        }
        uint32_t unsafe_ab = (bgw_froze && OTA_PIN(bgw->worker_in_tick)) ||
                             !hw_radio_allowed(OTA_INSTALL);
        if (&g_pro_lnd_dgo_state != (ProLiveNdDgoState *)0 &&
            g_pro_lnd_dgo_state.magic == PRO_LND_DGO_MAGIC &&
            (__atomic_load_n(&g_pro_lnd_dgo_state.busy, __ATOMIC_ACQUIRE) != 0u ||
             __atomic_load_n(&g_pro_lnd_dgo_state.frames_done, __ATOMIC_ACQUIRE) != 0u)) {
            unsafe_ab = 1u;
        }
        if (unsafe_ab == 0u && gfx_pro_ai_get_state != (ProAiSharedState *(*)(void))0) {
            ProAiSharedState *ai_ab = gfx_pro_ai_get_state();
            if (ai_ab && ai_ab->magic == PRO_AI_STATE_MAGIC &&
                __atomic_load_n(&ai_ab->v49_burst.state, __ATOMIC_ACQUIRE) != PRO_V49_BURST_IDLE) {
                unsafe_ab = 1u;
            }
        }
        if (unsafe_ab == 0u &&
            __atomic_load_n((const volatile uint32_t *)(uintptr_t)0x0089BFE4u, __ATOMIC_ACQUIRE) != 0u) {
            unsafe_ab = 1u;
        }
        if (unsafe_ab != 0u) {
            if (bgw_froze != 0u) {
                __atomic_store_n(&bgw->ab_freeze, 0u, __ATOMIC_RELEASE);
            }
            return 0u;
        }
#ifndef PRO_STILLS
        if (gfx_pro_m1_chime_drain) gfx_pro_m1_chime_drain();
#endif
        if (gfx_pro_m1_s1_fab_force_release != (void (*)(void))0) {
            gfx_pro_m1_s1_fab_force_release();
        }
    }
    return commit_magic;
}

/* Weak, output-only latch contract. The loader never calls DLOG. */
typedef struct {
    uint32_t publish_r0;
    uint8_t fast, failed, initial_ready, version;
} WifiBootDiag;
_Static_assert(sizeof(WifiBootDiag) == 8, "W3 boot diagnostic ABI");
extern _Bool gfx_pro_v426_boot_get_diag(WifiBootDiag *out) __attribute__((weak));

OTA_NO_NEON uint32_t gfx_pro_ota_tick(void) {
    static uint32_t started, at, ready, boot_logged;
    uint32_t now = hw_get_tick_10ms(0);
    __atomic_store_n(&ota_tick, now, __ATOMIC_RELAXED);
    uint32_t entry = !started || now - at >= 1000u;
    if (entry) {
        at = now;
        gfx_pro_diag_mark(WIFI_TICK, now, 0xcau);
    }
    uint32_t loaded = pro_bg_wifi_read8(PRO_BG_WIFI_FW_OVL51_LOADED);
    if ((!started || ready != loaded || (!boot_logged && entry)) &&
        pro_wifi_budget(&ota_events, now, 8u)) {
        WifiBootDiag boot = {0};
        uint32_t valid = gfx_pro_v426_boot_get_diag && gfx_pro_v426_boot_get_diag(&boot) &&
                         boot.version == 1u;
        /* W3 BT1. Zero version is an absent/unknown latch. */
        uint32_t meta = loaded << 17;
        if (valid) meta |= 1u | ((uint32_t)!!boot.fast << 4) |
                           ((uint32_t)(boot.failed & 15u) << 5) |
                           ((uint32_t)boot.initial_ready << 9);
        gfx_pro_diag_mark(WIFI_BOOT, now, meta);
        if (valid && boot.fast && !boot_logged)
            gfx_pro_diag_mark(WIFI_BOOT, boot.publish_r0, meta | (1u << 31));
        ready = loaded;
        boot_logged = valid || !gfx_pro_v426_boot_get_diag;
    }
    started = 1u;
    uint32_t result = ota_run_tick();
    const ProDiagRing *ring = (const ProDiagRing *)PRO_DIAG_RING_ADDR;
    ota_diag.head = OTA_LOAD(ring->write_seq);
    ota_snapshot(ota_state());
    if (entry) {
        gfx_pro_diag_mark(WIFI_CURSOR, ota_diag.head, ota_diag.cursor);
        gfx_pro_diag_mark(WIFI_TICK, now, 0x1cau | (ota_diag.log_rc << 16) |
                          ((uint32_t)ota_diag.drive << 24));
    }
    return result;
}

OTA_NO_NEON void gfx_pro_ota_ensure_task_started(void) {
    ProOtaSharedState *st = ota_state();
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&st->task_started, &expected, 1u,
                                     0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        /* A previous BG launch may have failed after OTA started. Its own
         * task_started CAS keeps a later AP/STA notification idempotent. */
        if (expected == 2u && gfx_pro_bg_wifi_ensure_task_started) {
            gfx_pro_bg_wifi_ensure_task_started();
        }
        return;
    }
    uint32_t desc[6];
    desc[0] = 2u;
    desc[1] = 0u;
    desc[2] = (uint32_t)(uintptr_t)&gfx_pro_ota_task_entry;
    desc[3] = PRO_OTA_RTOS_TASK_PRIO;
    desc[4] = PRO_OTA_STACK_SIZE;
    desc[5] = PRO_OTA_STACK_ADDR;
    int32_t rc = pro_ota_create_worker(st, desc, (ProOtaCreateFn)PRO_OTA_FW_FLG_CREATE,
                                     (ProOtaCreateFn)PRO_OTA_FW_TASK_CREATE);
    if (rc == 0) {
        (void)((int (*)(uint32_t, const char *))PRO_OTA_FW_TASK_NAME)(PRO_OTA_RTOS_TASK_ID, "gfx-ota");
        /* v0.4.20 S1: Pin custom gfx-ota worker (TID 202) to underutilized Core 2 (mask 0x4) */
        (void)((int (*)(uint32_t, uint32_t))PRO_OTA_FW_TASK_AFFINITY)(PRO_OTA_RTOS_TASK_ID, 0x4u);
        __atomic_store_n(&st->task_started, 2u, __ATOMIC_RELEASE);
        gfx_pro_diag_mark(0x40u, PRO_OTA_RTOS_TASK_ID, PRO_OTA_BUILD_TAG);
        /* Also launch silent boot-time background Wi-Fi STA worker (Task 203, prio 14) */
        if (gfx_pro_bg_wifi_ensure_task_started != (void (*)(void))0) {
            gfx_pro_bg_wifi_ensure_task_started();
        }
    }
}

__attribute__((naked)) static uint32_t replay_ui_boot(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r4, r5, r6, r7, r11, lr}\n\tldr pc, [pc, #-4]\n\t.word 0x020AC5FC\n\t");
}
__attribute__((naked)) static uint32_t replay_ap_start(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r4, r5, r6, r11, lr}\n\tadd r11, sp, #16\n\tldr pc, [pc, #-4]\n\t.word 0x0439596C\n\t");
}
__attribute__((naked)) static uint32_t replay_ap_stop(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r11, lr}\n\tadd r11, sp, #4\n\tldr pc, [pc, #-4]\n\t.word 0x04395A4C\n\t");
}
__attribute__((naked)) static uint32_t replay_sta_join(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r4, r5, r6, r7, r8, r9, r10, r11, lr}\n\tadd r11, sp, #32\n\tldr pc, [pc, #-4]\n\t.word 0x0438EF5C\n\t");
}
__attribute__((naked)) static uint32_t replay_wlan_down_apsta(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r11, lr}\n\tadd r11, sp, #4\n\tldr pc, [pc, #-4]\n\t.word 0x043BC29C\n\t");
}
__attribute__((naked)) static uint32_t replay_wlan_down(
    uint32_t r0 __attribute__((unused)), uint32_t r1 __attribute__((unused)),
    uint32_t r2 __attribute__((unused)), uint32_t r3 __attribute__((unused))) {
    __asm__ volatile("push {r11, lr}\n\tadd r11, sp, #4\n\tldr pc, [pc, #-4]\n\t.word 0x043BC2D4\n\t");
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_ui_boot(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
#ifdef PRO_STILLS
    /* UI dispatch is recurrent. This profile has no LCDC1 callback. */
    static uint8_t initialized __attribute__((section(".pro_shared_state")));
    if (!initialized) {
        ProAiSharedState *state = gfx_pro_ai_get_state();
        ota_memclr(state, sizeof(*state));
        __atomic_store_n(&state->magic, PRO_AI_STATE_MAGIC, __ATOMIC_RELEASE);
        __atomic_store_n((uint32_t *)PRO_COLD_BOOT_AI_OVL_GATE_ADDR,2,__ATOMIC_RELEASE);
        initialized=1;
    }
    ProOtaSharedState *st = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (*(volatile uint8_t *)PRO_OTA_FW_UI_MODE >= 3u &&
        (st->magic != PRO_OTA_STATE_MAGIC || st->task_started != 2u)) {
        gfx_pro_ota_ensure_task_started();
    }
#else
    ProOtaSharedState *st = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (__builtin_expect(st->magic != PRO_OTA_STATE_MAGIC || st->task_started == 0u, 0)) {
        const ProDiagRing *ring = (const ProDiagRing *)(uintptr_t)PRO_DIAG_RING_ADDR;
        if (ring->magic == PRO_DIAG_RING_MAGIC && ring->lcdc1_hits > 0u) {
            gfx_pro_ota_ensure_task_started();
        }
    }
#endif
    return replay_ui_boot(r0, r1, r2, r3);
}

/* A legacy announcement must not publish across a nested close or
 * masquerade as validation of a PCSS interface. */
OTA_NOINLINE static void hw_announce(ProOtaSharedState *st, uint32_t gen,
                                      uint32_t mode, uint32_t ok) {
    gfx_pro_ota_ensure_task_started();
    if (!pro_bg_wifi_ovl51_ready() || pro_bg_wifi_read8(0x01C735A5u) == 4u ||
        pro_bg_wifi_read8(0x0399A9B0u) || OTA_LOAD(st->generation) != gen ||
        OTA_LOAD(st->wlan_closing)) return;
    st->wifi_mode = mode;
    st->cfg_loaded = 0u;
    st->cooldown_ticks = mode == 1u ? 20u : 15u;
    OTA_STORE(st->wifi_up, 1u);
    if (OTA_LOAD(st->generation) != gen || OTA_LOAD(st->wlan_closing))
        OTA_STORE(st->wifi_up, 0u);
    else gfx_pro_diag_mark(0x41u, mode, ok);
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_ap_start(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    if (!pro_bg_wifi_ovl51_ready()) return UINT32_MAX;
    ProOtaSharedState *st = ota_state();
    uint32_t gen = OTA_LOAD(st->generation);
    uint32_t rc = replay_ap_start(r0, r1, r2, r3);
    if (!rc) hw_announce(st, gen, 1u, 0u);
    return rc;
}

static void hw_down_wait(uint32_t ticks, void *ctx) {
    (void)ctx;
    ((void (*)(uint32_t))PRO_OTA_FW_DLY_TSK)(ticks);
}

typedef uint32_t (*DownReplay)(uint32_t, uint32_t, uint32_t, uint32_t);
OTA_NOINLINE static uint32_t hw_down(uint32_t id, DownReplay replay,
                                     uint32_t a, uint32_t b, uint32_t c, uint32_t d) {
    ProOtaSharedState *st = gfx_pro_ota_transition_begin();
    uint32_t tid = ((uint32_t (*)(void))PRO_BG_WIFI_FW_GET_TID)();
    if (pro_bg_wifi_hook_context(tid) || !pro_bg_wifi_ovl51_ready()) {
        if (pro_wifi_budget(&ota_hooks, OTA_LOAD(ota_tick), 12u))
            gfx_pro_diag_mark(WIFI_CALL, WIFI_REFUSED | ((id + 6u) << 16) | (tid << 24), UINT32_MAX);
        pro_ota_wlan_close_end(st);
        return UINT32_MAX;
    }
    uint32_t waited = gfx_pro_ota_drain(st, hw_down_wait, 0);
    if (waited == UINT32_MAX) {
        if (pro_wifi_budget(&ota_hooks, hw_get_tick_10ms(0), 12u))
            gfx_pro_diag_mark(WIFI_CALL, WIFI_DRAIN | (id << 16), OTA_LOAD(st->drain_timeouts));
        /* 02576204 ignores r0 and 02576214 clears the active byte.
         * Retry the drain here, in the original task with the barrier
         * held. Never assume the caller will repeat a skipped close. */
        waited = 75u;
        while (OTA_PIN(st->in_sock_io)) {
            hw_down_wait(2u, 0);
            ++waited;
        }
    }
    uint32_t rc = UINT32_MAX;
    if (pro_bg_wifi_ovl51_ready()) {
        gfx_pro_diag_mark(0x42u, id, waited);
        rc = replay(a, b, c, d);
        /* AP server stop is DHCP only. The other two paths free KASAGO
         * without clearing the handle. Withdraw it before unpinning. */
        if (id != 1u) {
            *(volatile uint32_t *)PRO_OTA_FW_WLAN_HANDLE_ADDR = 0u;
            gfx_pro_bg_wifi_stock_closed(hw_get_tick_10ms(0));
        }
    }
    pro_ota_wlan_close_end(st);
    if (pro_wifi_budget(&ota_hooks, hw_get_tick_10ms(0), 12u))
        gfx_pro_diag_mark(WIFI_CALL, WIFI_DOWN | 0x100u | (id << 16) |
                          (OTA_LOAD(st->wlan_closing) << 24), rc);
    return rc;
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_ap_stop(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    return hw_down(1u, replay_ap_stop, r0, r1, r2, r3);
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_sta_join(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    if (!pro_bg_wifi_ovl51_ready()) return UINT32_MAX;
    ProOtaSharedState *st = ota_state();
    uint32_t gen = OTA_LOAD(st->generation);
    uint32_t rc = replay_sta_join(r0, r1, r2, r3);
    if (!pro_bg_wifi_ovl51_ready() || gen != OTA_LOAD(st->generation)) return rc;
    const uint32_t *cb_ptr = *(const uint32_t *const *)(uintptr_t)0x03B0F9E0u;
    uint8_t  sta_ok     = *(const volatile uint8_t  *)(uintptr_t)PRO_OTA_FW_STA_CONN_FLAG;
    uint32_t dhcp_abort = *(const volatile uint32_t *)(uintptr_t)PRO_OTA_FW_DHCP_ABORT_ADDR;
    if (dhcp_abort == 0u &&
        (sta_ok != 0u || (cb_ptr != (const uint32_t *)0 && (*(const uint16_t *)cb_ptr) == 0u))) {
        hw_announce(st, gen, 2u, sta_ok);
    }
    return rc;
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_wlan_down_apsta(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    return hw_down(3u, replay_wlan_down_apsta, r0, r1, r2, r3);
}

OTA_NO_NEON uint32_t gfx_pro_ota_hook_wlan_down(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3) {
    return hw_down(2u, replay_wlan_down, r0, r1, r2, r3);
}

#endif /* defined(__arm__) && !defined(PRO_OTA_HOST_TEST) */
