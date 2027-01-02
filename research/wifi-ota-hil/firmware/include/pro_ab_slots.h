/*
 * GFX100S 2.13 Zero-Human Autonomous A/B Live Mod Replacement ABI (`pro_ab_slots.h`)
 *
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Real-silicon verified memory map (`real_silicon_truth.json`, TTBR0=0x00120000,
 * DACR=0x55555555 Client, LPAE=False, 0x00100000..0x01000000 = SECTION FULL_RW XN=0):
 *
 *   Permanent Immutable / Shared / Menu Region (`0x00860000..0x0089FFFF`, 256 KiB):
 *     - 0x00860000..0x0087FFFF (128 KiB): .pro_menu_arena   (fixed parent/child MenuTable arrays & strings)
 *     - 0x00880000..0x0088FFFF  (64 KiB): .pro_fsim_lut_buf (permanent 64 B aligned ping-pong 2x32 KiB 3D LUT buffer)
 *     - 0x00890000..0x00897FFF  (32 KiB): .pro_staging_buf  (host-writable commit/RO-patch staging)
 *     - 0x00898000..0x00898FFF   (4 KiB): .pro_trampolines  (240 AAPCS + 16 atomic A/B zclob @ 0x898920 + g_active_tbl_ptr @ 0x898FF8)
 *     - 0x00899000..0x00899BFF   (3 KiB): .pro_dispatch_ab  (dispatch_A[256] + dispatch_B[256] + zclob[64] + ProAbHeader @ 0x899900)
 *     - 0x00899C00..0x00899DFF  (512 B):  .pro_icon_descs   (ProAbIconDesc[64], fixed VA for ui_icon_tbl_*_desc)
 *     - 0x0089A000..0x0089EFFF  (20 KiB): .pro_shared_state (ABI-versioned persistent live state, NOLOAD in Slot A/B)
 *     - 0x0089F000..0x0089F6FF (1792 B):  .pro_immutable    (f7 gate, sync_icache_cb, ab_commit_cb, patch_ro_word_cb)
 *     - 0x0089F700..0x0089FFFF (2304 B):  Telemetry & Mailboxes ('HIL1', 'PRF1', 'PROT', 'SYNC', 'PGD1', 'CRSH', 'DLOG')
 *
 *   Double-Buffered A/B Execution Arenas (live-silicon 0-byte verified native RWX):
 *     - Slot A: 0x00E80000..0x00F1FFFF (640 KiB physical; symmetric build cap = 512 KiB)
 *     - Slot B: 0x00F80000..0x00FFFFFF (512 KiB physical; symmetric build cap = 512 KiB)
 *
 *   Explicitly FORBIDDEN / Stock-Owned Low-16-MiB Ranges (NEVER write):
 *     - 0x008A0000..0x008DFFFF: stock language_data
 *     - 0x008E0000..0x00AFFFFF: stock language_fonts + font_resources
 *     - 0x00B00000..0x00C9FFFF: stock flash resource pack [0] (0x0174740C)
 *     - 0x00CA0000..0x00E1FFFF: runtime-occupied on live silicon (449 KB non-zero)
 *     - 0x00E20000..0x00E7FFFF: stock sec[3] (SD Slot 1 module3 code + BSS)
 *     - 0x00F20000..0x00F7FFFF: stock sec[4] (SD Slot 2 module4 code + BSS)
 */

#ifndef GFX100S_PRO_AB_SLOTS_H
#define GFX100S_PRO_AB_SLOTS_H

#include <stdint.h>

/* ============================================================================
 * 1. Locked Physical/Virtual Memory Map (1:1 Identity-Mapped, FULL_RW, XN=0)
 * ============================================================================ */

#define PRO_AB_ABI_VERSION          1u

/* Permanent immutable/shared/menu base region (256 KiB @ 0x00860000..0x0089FFFF) */
#define PRO_AB_MENU_ARENA_BASE      0x00860000u
#define PRO_AB_MENU_ARENA_SIZE      0x00020000u /* 128 KiB: 0x00860000..0x0087FFFF */
#define PRO_AB_MENU_ARENA_MAX       PRO_AB_MENU_ARENA_SIZE
#define PRO_AB_MENU_ARENA_END       (PRO_AB_MENU_ARENA_BASE + PRO_AB_MENU_ARENA_SIZE)

#define PRO_AB_FSIM_LUT_BUF_BASE    0x00880000u /*  64 KiB: 0x00880000..0x0088FFFF (ping-pong 2x32 KiB 3D LUT) */
#define PRO_AB_FSIM_LUT_BUF_SIZE    0x00010000u
#define PRO_AB_FSIM_LUT_BUF_END     (PRO_AB_FSIM_LUT_BUF_BASE + PRO_AB_FSIM_LUT_BUF_SIZE)

#define PRO_AB_STAGING_BASE         0x00890000u
#define PRO_AB_STAGING_SIZE         0x00008000u /*  32 KiB: 0x00890000..0x00897FFF */
#define PRO_AB_STAGING_END          (PRO_AB_STAGING_BASE + PRO_AB_STAGING_SIZE)

#define PRO_AB_TRAMP_BASE           0x00898000u
#define PRO_AB_TRAMP_SIZE           0x00001000u /*   4 KiB: 0x00898000..0x00898FFF */
#define PRO_AB_TRAMP_AAPCS_BASE     0x00898000u /* 256 x 8 B = 0x0800 B (0x00898000..0x008987FF; 0..239 AAPCS, 240..255 A/B zclob slots) */
#define PRO_AB_TRAMP_AAPCS_COUNT    240u        /* Slots 0..239 for AAPCS hooks; 240..255 reserved for atomic A/B zclob! */
#define PRO_AB_TRAMP_AAPCS_STRIDE   8u
#define PRO_AB_TRAMP_ZCLOB_BASE     0x00898800u /*  64 x 4 B = 0x0100 B (0x00898800..0x008988FF; 0..15 -> atomic A/B zclob stubs!) */
#define PRO_AB_TRAMP_ZCLOB_COUNT    64u
#define PRO_AB_TRAMP_ZCLOB_STRIDE   4u
#define PRO_AB_TRAMP_ZCLOB_AB_COUNT 16u         /* 16 atomic A/B zero-clobber stubs using dispatch_{a,b}[240..255] */
#define PRO_AB_TRAMP_ZCLOB_AB_DISP_BASE 240u    /* Dispatch table index 240..255 for atomic A/B zclob[0..15] */
#define PRO_AB_FALLBACK_BASE        0x00898900u /* Fallback / passthrough / atomic A/B zclob stub pool */
#define PRO_AB_FALLBACK_RET0_VA     0x00898900u /* mov r0, #0; bx lr */
#define PRO_AB_FALLBACK_RET1_VA     0x00898908u /* mov r0, #1; bx lr */
#define PRO_AB_FALLBACK_NOP_VA      0x00898910u /* bx lr */
#define PRO_AB_TRAMP_ZCLOB_AB_BASE  0x00898920u /* 16 x 32 B = 512 B (0x00898920..0x00898B1F): zero-clobber A/B stubs! */
#define PRO_AB_TRAMP_ZCLOB_AB_STRIDE 32u
#define PRO_AB_FALLBACK_END         0x00898FF8u
#define PRO_AB_ACTIVE_TBL_PTR_VA    0x00898FF8u /* Single 32-bit atomic flip word (-> 0x899000 or 0x899400) */
#define PRO_AB_TRAMP_MAGIC_VA       0x00898FFCu /* 'ATR1' (0x31525441) */

#define PRO_AB_DISPATCH_A_VA        0x00899000u /* 256 x u32 = 1024 B (0x00899000..0x008993FF) */
#define PRO_AB_DISPATCH_B_VA        0x00899400u /* 256 x u32 = 1024 B (0x00899400..0x008997FF) */
#define PRO_AB_DISPATCH_ZCLOB_VA    0x00899800u /*  64 x u32 =  256 B (0x00899800..0x008998FF) */
#define PRO_AB_HEADER_VA            0x00899900u /*  64 B ProAbHeader  (0x00899900..0x0089993F) */
#define PRO_AB_DISPATCH_END         0x00899C00u

#define PRO_AB_ICON_DESCS_VA        0x00899C00u /*  64 x 8 B = 512 B  (0x00899C00..0x00899DFF) */
#define PRO_AB_ICON_DESCS_COUNT     64u

#define PRO_AB_SHARED_STATE_BASE    0x0089A000u /*  20 KiB persistent state (0x0089A000..0x0089EFFF) */
#define PRO_AB_SHARED_STATE_SIZE    0x00005000u

#define PRO_AB_IMMUTABLE_BASE       0x0089F000u /* 1792 B resident stubs (0x0089F000..0x0089F6FF) */
#define PRO_AB_IMMUTABLE_END        0x0089F700u

/* Double-buffered A/B `.app` execution arenas (real-silicon 0-byte verified native RWX!) */
#define PRO_AB_SLOT_A_BASE          0x00E80000u
#define PRO_AB_SLOT_A_PHYS_SIZE     0x000A0000u /* 640 KiB physical (0x00E80000..0x00F1FFFF) */
#define PRO_AB_SLOT_B_BASE          0x00F80000u
#define PRO_AB_SLOT_B_PHYS_SIZE     0x00080000u /* 512 KiB physical (0x00F80000..0x00FFFFFF) */
#define PRO_AB_SLOT_CAP_BYTES       0x00080000u /* 512 KiB symmetric max payload for both A & B */

/* Well-known fixed trampoline slot indices */
#define PRO_AB_SLOT_IDX_HIL_EXEC    0u          /* 0x00898000: gfx_pro_hil_poll_or_exec (fixed VA forever!) */

/* Trampoline VA helpers */
#define PRO_AB_AAPCS_TRAMP_VA(idx)     (PRO_AB_TRAMP_AAPCS_BASE + ((uint32_t)(idx) * PRO_AB_TRAMP_AAPCS_STRIDE))
#define PRO_AB_ZCLOB_TRAMP_VA(idx)     (PRO_AB_TRAMP_ZCLOB_BASE + ((uint32_t)(idx) * PRO_AB_TRAMP_ZCLOB_STRIDE))
#define PRO_AB_ZCLOB_AB_TRAMP_VA(idx)  (PRO_AB_TRAMP_ZCLOB_AB_BASE + ((uint32_t)(idx) * PRO_AB_TRAMP_ZCLOB_AB_STRIDE))

/* Shared-arena placement attributes (permanent across Slot A <-> Slot B live swaps!).
 * On bare-metal ARMv7 builds, places objects into fixed NOLOAD/permanent sections;
 * on host unit tests (__APPLE__ / x86_64 / arm64), expands cleanly to empty / aligned. */
#if defined(__arm__) && !defined(PRO_AB_HOST_TEST)
#  ifndef PRO_SHARED_STATE
#    define PRO_SHARED_STATE __attribute__((section(".pro_shared_state")))
#  endif
#  ifndef PRO_FSIM_LUT_BUF
#    define PRO_FSIM_LUT_BUF __attribute__((section(".pro_fsim_lut_buf"), aligned(64)))
#  endif
#else
#  ifndef PRO_SHARED_STATE
#    define PRO_SHARED_STATE
#  endif
#  ifndef PRO_FSIM_LUT_BUF
#    define PRO_FSIM_LUT_BUF __attribute__((aligned(64)))
#  endif
#endif

/* Staging buffer sub-allocations inside 0x00890000..0x00897FFF (32 KiB) */
#define PRO_AB_COMMIT_REQ_VA        0x00890000u /* 64 B ProAbCommitReq (first 16 B = live_loop.rs 'ABCM') */
#define PRO_AB_RO_PATCH_REQ_VA      0x00890000u /* 32 B ProRoPatchReq  (first 12 B = live_loop.rs 'PROW') */
#define PRO_AB_STAGED_MENU_BASE     0x00891000u /* 28 KiB staged menu_arena copy source (0x00891000..0x00897FFF) */
#define PRO_AB_STAGED_MENU_MAX      0x00007000u /* 28,672 B */

/* ============================================================================
 * 2. Magic Constants, Flags & Status / Error Codes
 * ============================================================================ */

#define PRO_AB_HEADER_MAGIC         0x314D4241u /* 'ABM1' (LE ASCII in RAM) */
#define PRO_AB_TRAMP_MAGIC          0x31525441u /* 'ATR1' (LE ASCII in RAM) */
#define PRO_AB_COMMIT_MAGIC         0x4142434Du /* 'ABCM' (BE u32, byte-exact w/ live_loop.rs & PRO_SYNC_MAGIC) */
#define PRO_AB_MENU_EXT_MAGIC       0x4D454E55u /* 'MENU' (optional +0x10 menu_arena copy trailer in ProAbCommitReq) */
#define PRO_RO_PATCH_MAGIC          0x50524F57u /* 'PROW' (BE u32, byte-exact w/ live_loop.rs patch-ro-word) */
#define PRO_RO_OLD_GUARD_MAGIC      0x4F4C4431u /* 'OLD1' (optional +0x0C expected old_word guard in ProRoPatchReq) */

/* ProAbCommitReq.menu_flags (used only when menu_magic == PRO_AB_MENU_EXT_MAGIC) */
#define PRO_AB_FLAG_FORCE_MENU      (1u << 0)   /* Allow menu copy even if *(u8*)0x01B08A24 (menu_open) != 0 */

/* Shared status/error codes written to req->status AND ProAbHeader.last_err */
enum {
    PRO_AB_OK                  = 0u,
    PRO_AB_ERR_BAD_MAGIC       = 1u,
    PRO_AB_ERR_BAD_SLOT        = 2u,
    PRO_AB_ERR_BAD_PAYLOAD     = 3u,
    PRO_AB_ERR_BAD_TARGET      = 4u,
    PRO_AB_ERR_BAD_MENU_SPAN   = 5u,
    PRO_AB_ERR_MENU_OPEN       = 6u,
    PRO_AB_ERR_BAD_RO_ADDR     = 7u,
    PRO_AB_ERR_OLD_MISMATCH    = 8u
};

/* ============================================================================
 * 3. Binary-Exact Shared ABI Structs (All Little-Endian 32-bit Words)
 * ============================================================================ */

/* 8-byte icon descriptor pinned at 0x00899C00 (matches stock ui_icon_tbl_*_desc layout) */
typedef struct {
    uint32_t meta;       /* +0x00: stock flags / format word */
    uint32_t raster_ptr; /* +0x04: VA of 4-bit AA bitmap in active Slot A or Slot B */
} ProAbIconDesc;

/* 64-byte (1 Cortex-A7 cache line) live A/B state header @ 0x00899900 */
typedef struct {
    uint32_t magic;          /* +0x00: 'ABM1' (0x314D4241) */
    uint32_t abi_ver;        /* +0x04: PRO_AB_ABI_VERSION (1) */
    uint32_t active_slot;    /* +0x08: 0 = Slot A (0x00E80000), 1 = Slot B (0x00F80000) */
    uint32_t generation;     /* +0x0C: monotonic generation counter (1 at boot, ++ on commit/rollback) */
    uint32_t active_tbl_ptr; /* +0x10: mirror of *(u32 *)0x00898FF8 (0x00899000 or 0x00899400) */
    uint32_t slot_a_base;    /* +0x14: 0x00E80000 */
    uint32_t slot_b_base;    /* +0x18: 0x00F80000 */
    uint32_t slot_cap_bytes; /* +0x1C: 0x00080000 (512 KiB symmetric cap) */
    uint32_t slot_a_size;    /* +0x20: bytes loaded in Slot A */
    uint32_t slot_b_size;    /* +0x24: bytes loaded in Slot B */
    uint32_t slot_a_sha_lo;  /* +0x28: LE u32 prefix of Slot A SHA-256 */
    uint32_t slot_b_sha_lo;  /* +0x2C: LE u32 prefix of Slot B SHA-256 */
    uint32_t commit_count;   /* +0x30: total successful gfx_pro_ab_commit_cb invocations */
    uint32_t ro_patch_count; /* +0x34: total successful words written by gfx_pro_imm_patch_ro_word_cb */
    uint32_t last_err;       /* +0x38: most recent PRO_AB_ERR_* (0 = OK) */
    uint32_t last_err_aux;   /* +0x3C: offending VA / count / value */
} ProAbHeader;

/* 64-byte (1 cache line) host->camera commit mailbox @ 0x00890000.
 * First 16 bytes (+0x00..+0x0F) are 100% byte-identical with
 * `crates/usb/examples/gfx100s_live_loop.rs` (`ab-reload` & `ab-rollback`).
 * Optional `+0x10..+0x23` menu copy is active ONLY when menu_magic == 'MENU' (0x4D454E55);
 * both `magic` and `menu_magic` are cleared to 0 after every invocation. */
typedef struct {
    uint32_t magic;            /* +0x00: PRO_AB_COMMIT_MAGIC (0x4142434D, 'ABCM') */
    uint32_t target_disp_addr; /* +0x04: 0x00899000 (Slot A) or 0x00899400 (Slot B) */
    uint32_t target_slot_addr; /* +0x08: 0x00E80000 (Slot A) or 0x00F80000 (Slot B) */
    uint32_t target_slot_len;  /* +0x0C: 0..PRO_AB_SLOT_CAP_BYTES (0 allowed for fast rollback) */
    uint32_t menu_magic;       /* +0x10: PRO_AB_MENU_EXT_MAGIC ('MENU') if menu copy requested, else 0 */
    uint32_t menu_flags;       /* +0x14: bit 0 = PRO_AB_FLAG_FORCE_MENU */
    uint32_t menu_copy_src;    /* +0x18: source VA in 0x00891000..0x00897FFF (4 B aligned) */
    uint32_t menu_copy_dst;    /* +0x1C: dest VA in 0x00860000..0x0087FFFF (4 B aligned) */
    uint32_t menu_copy_len;    /* +0x20: byte length (multiple of 4, <= 28 KiB) */
    uint32_t reserved[4];      /* +0x24..+0x33: 0 */
    uint32_t status;           /* +0x34: OUT: PRO_AB_OK (0) or PRO_AB_ERR_* */
    uint32_t err_aux;          /* +0x38: OUT: offending address/length on failure */
    uint32_t new_generation;   /* +0x3C: OUT: committed generation on success */
} ProAbCommitReq;

/* 32-byte host->camera DACR-guarded atomic 32-bit RO patch mailbox @ 0x00890000.
 * First 12 bytes (+0x00..+0x0B) are 100% byte-identical with
 * `crates/usb/examples/gfx100s_live_loop.rs` (`patch-ro-word`).
 * Optional `+0x0C..+0x13` expected old-word guard is active ONLY when
 * old_magic == 'OLD1' (0x4F4C4431); both `magic` and `old_magic` are cleared to 0. */
typedef struct {
    uint32_t magic;            /* +0x00: PRO_RO_PATCH_MAGIC (0x50524F57, 'PROW') */
    uint32_t addr;             /* +0x04: 4-byte aligned target VA in 0x00040000..0x0466BFFC */
    uint32_t new_word;         /* +0x08: replacement 32-bit word (single atomic STR) */
    uint32_t old_magic;        /* +0x0C: PRO_RO_OLD_GUARD_MAGIC ('OLD1') to check old_word, else 0 */
    uint32_t expected_old;     /* +0x10: expected *(u32 *)addr before writing (when old_magic=='OLD1') */
    uint32_t status;           /* +0x14: OUT: PRO_AB_OK (0) or PRO_AB_ERR_* */
    uint32_t err_addr;         /* +0x18: OUT: offending VA on failure */
    uint32_t applied;          /* +0x1C: OUT: 1 if written, 0 otherwise */
} ProRoPatchReq;

_Static_assert(sizeof(ProAbIconDesc) == 8u, "ProAbIconDesc must be 8 bytes");
_Static_assert(sizeof(ProAbHeader) == 64u, "ProAbHeader must be 64 bytes (1 cache line)");
_Static_assert(sizeof(ProAbCommitReq) == 64u, "ProAbCommitReq must be 64 bytes (1 cache line)");
_Static_assert(sizeof(ProRoPatchReq) == 32u, "ProRoPatchReq must be 32 bytes");

/* Helper: check whether VA belongs to any Pro Mod arena (menu/immutable + Slot A + Slot B) */
static inline uint32_t gfx_pro_ab_is_in_arena(uint32_t addr) {
    if (addr >= PRO_AB_MENU_ARENA_BASE && addr < 0x008A0000u) {
        return 1u;
    }
    if (addr >= PRO_AB_SLOT_A_BASE && addr < (PRO_AB_SLOT_A_BASE + PRO_AB_SLOT_A_PHYS_SIZE)) {
        return 1u;
    }
    if (addr >= PRO_AB_SLOT_B_BASE && addr < (PRO_AB_SLOT_B_BASE + PRO_AB_SLOT_B_PHYS_SIZE)) {
        return 1u;
    }
    return 0u;
}

#endif /* GFX100S_PRO_AB_SLOTS_H */
