#ifndef GFX100S_PRO_LIVE_ND_DGO_HOOK_H
#define GFX100S_PRO_LIVE_ND_DGO_HOOK_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * GFX100S 2.13 Live ND & Software DGO Real-Capture Hook Module
 *
 * Strictly freestanding ARMv7 integer C:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31/Q8..Q15
 *   - ZERO libc / *UND*, ZERO 64-bit EABI div leaks
 *   - ZERO flash writes, ZERO stock BKUP NVRAM writes
 *   - 100% fail-open stock passthrough when disarmed (default at boot!)
 *
 * Verified GFX100S 2.13 RAM Addresses & exp_orig Words (0 conflicts):
 *   - recbfCompressRaw:       0x022F7A10  (exp_orig = 0xE92D48F0)
 *       displaced prologue:   push {r4, r5, r6, r7, r11, lr} -> resume 0x022F7A14
 *       single caller:        0x02306F7C
 *       arg r0 = ctx; job = *(u32*)ctx;
 *       input RawBufDesc  = job + 0x698 (48 B, populated by bl 0x022918AC!)
 *       output RawBufDesc = job + 0x38  (48 B, compressed output)
 *       RawBufDesc+0x08 (u64) = 34-bit LPAE PA; [+0x1C/+0x24] = dims/size
 *       job+0xC87 (u8) == 2   = 16-bit flag
 *   - stock raw_buf_resolve:  0x022918AC  (pool=*(job+0x53F0), in=job+0x2C, out=job+0x698) -> 1
 *   - imx461_should_use_hcg:  0x024F6964  (exp_orig = 0xE92D4830)
 *       displaced prologue:   push {r4, r5, r11, lr} -> resume 0x024F6968
 *       5 callers:            0x024FBED0, 0x024FD560, 0x024FD834,
 *                             0x02500CAC, 0x0250194C
 *       args: (int32_t gain_sv_x10, uint32_t flag1, uint32_t flag2) -> 0|1
 *       EEPROM switch: (flag1==1||flag2==1) ? (0x1882+0x1881)*10 : 0x1880*10
 *       live HCG mirror:      *(u8*)0x0337A5FC (prev hysteresis @ 0x0337A5FD)
 *   - stock lpae_map_range:   0x012B931C  (returns 0 on success)
 *       NOTE: Real GFX100S 2.13 silicon uses SHORT-DESCRIPTOR MMU (LPAE=False,
 *       TTBR0=0x00120000, ttbr0_l1_16k.bin: 2304/4096 L1 entries mapped;
 *       0x80000000..0xEFFFFFFF = 1792 MiB FAULT/FREE).
 *       Stock 0x00058964 (0x00058A40..58) uses ARMv7 16 MiB Supersections
 *       (bit 18) ONLY when BOTH `va` AND `size` are 16 MiB (0x01000000) aligned
 *       — otherwise it SILENTLY drops pa_hi=0 and identity-maps PA=VA!
 *       Stock owns 0x86000000..0xDB000000 (0x02743410 + 0x02313B1C).
 *       Our 3 verified-FREE non-colliding 16-MiB-aligned VA windows:
 *         PRO_LND_VA_SRC_WIN  = 0x80000000 (16 MiB chunk window)
 *         PRO_LND_VA_BUF0_WIN = 0x82000000 (32 MiB chunk window, accum_u32)
 *         PRO_LND_VA_BUF1_WIN = 0xDC000000 (16 MiB chunk window, out_raw16)
 *       All 3 are strictly inside 0x80000000..0xE0000000 & outside stock!
 *   - stock eeprom_read_s8:   0x0250A2FC  (0x1881 + 0x1882 -> HCG switch Sv)
 *   - Clean 768 MiB upper-SDRAM arena (mutually exclusive w/ Pre-Shot ES /
 *     Async Clarity): 0x1_3000_0000 .. 0x1_6000_0000
 *       Live ND (102 MP Bayer16 = 101,756,928 samples):
 *         accum_u32: 0x1_3000_0000 (407.0 MiB)
 *         out_raw16: 0x1_4A00_0000 (203.5 MiB)  [total 610.5 MiB <= 768 MiB]
 *       Software DGO (2-frame LCG + HCG Bayer16):
 *         lcg_raw16: 0x1_3000_0000 (203.5 MiB)
 *         out_raw16: 0x1_3E00_0000 (203.5 MiB)  [total 407.0 MiB <= 768 MiB]
 * ========================================================================= */

#define PRO_LND_DGO_MAGIC            0x4C4E4431u /* "LND1" */

/* Verified hook sites & expected original opcodes */
#define PRO_ADDR_RECBF_COMPRESS_RAW  0x022F7A10u
#define PRO_ORIG_RECBF_COMPRESS_RAW  0xE92D48F0u
#define PRO_ADDR_RECBF_RESUME        0x022F7A14u

#define PRO_ADDR_IMX461_HCG_HOOK     0x024F6964u
#define PRO_ORIG_IMX461_HCG_HOOK     0xE92D4830u
#define PRO_ADDR_IMX461_HCG_RESUME   0x024F6968u

#define PRO_ADDR_STOCK_LPAE_MAP      0x012B931Cu
#define PRO_ADDR_STOCK_RAW_RESOLVE   0x022918ACu
#define PRO_ADDR_STOCK_EEPROM_READ   0x0250A2FCu
#define PRO_JOB_POOL_ID_OFF          0x53F0u
#define PRO_JOB_IN_KEY_OFF           0x002Cu
#define PRO_JOB_RAW_IN_DESC_OFF      0x0698u /* Uncompressed input RawBufDesc (NOT +0x38!) */
#define PRO_JOB_FLAG_16B_OFF         0x0C87u
#define PRO_ADDR_IMX461_HCG_MIRROR   0x0337A5FCu
#define PRO_ADDR_IMX461_HCG_PREV     0x0337A5FDu

/* Verified-FREE ARMv7 short-descriptor 16 MiB Supersection VA windows
 * (ttbr0_l1_16k.bin: ALL FAULT(FREE), outside stock 0x86000000..0xDB000000!) */
#define PRO_LND_SUPERSEC_BYTES       0x01000000u /* 16 MiB exact */
#define PRO_LND_SUPERSEC_MASK        0x00FFFFFFu
#define PRO_LND_CHUNK_SAMPLES        (PRO_LND_SUPERSEC_BYTES / 2u) /* 8,388,608 samples/chunk */
#define PRO_LND_VA_SRC_WIN           0x80000000u /* 0x80000000..0x81FFFFFF (up to 32 MiB) */
#define PRO_LND_VA_BUF0_WIN          0x82000000u /* 0x82000000..0x85FFFFFF (up to 64 MiB) */
#define PRO_LND_VA_BUF1_WIN          0xDC000000u /* 0xDC000000..0xDDFFFFFF (up to 32 MiB) */

/* Clean 768 MiB upper-SDRAM arena (34-bit/36-bit PA — NEVER cast to u32 ptr!) */
#define PRO_LND_DGO_ARENA_BASE       0x130000000ULL
#define PRO_LND_DGO_ARENA_LIMIT      0x160000000ULL
#define PRO_LND_DGO_ARENA_SIZE       0x030000000u /* 768 MiB */

#define PRO_LND_ACCUM_PA             0x130000000ULL /* 407.0 MiB */
#define PRO_LND_OUT_PA               0x14A000000ULL /* 203.5 MiB */
#define PRO_DGO_LCG_PA               0x130000000ULL /* 203.5 MiB */
#define PRO_DGO_OUT_PA               0x13E000000ULL /* 203.5 MiB */

/* IMX461 native 102 MP Bayer dimensions & optical black pedestals */
#define PRO_IMX461_FULL_W            11648u
#define PRO_IMX461_FULL_H            8736u
#define PRO_IMX461_FULL_SAMPLES      (PRO_IMX461_FULL_W * PRO_IMX461_FULL_H) /* 101,756,928 */
#define PRO_IMX461_FULL_RAW16_BYTES  (PRO_IMX461_FULL_SAMPLES * 2u)          /* 203,513,856 */

#define PRO_IMX461_OB_14B            1024u
#define PRO_IMX461_SAT_14B           16383u
#define PRO_IMX461_OB_16B            4096u
#define PRO_IMX461_SAT_16B           65535u

/* Operating modes */
#define PRO_LND_DGO_MODE_OFF         0u
#define PRO_LND_DGO_MODE_LIVE_ND     1u
#define PRO_LND_DGO_MODE_SW_DGO      2u
#define PRO_LND_DGO_MODE_LIVE_GND    3u

/* Live GND filter options matching PRO_MENU_LIVE_GND (0x7D6) */
#define PRO_LIVE_GND_OFF             0u
#define PRO_LIVE_GND_2_SOFT          1u /* 1-stop (0.500x sky), soft 30% half-band */
#define PRO_LIVE_GND_4_SOFT          2u /* 2-stop (0.250x sky), soft 30% half-band */
#define PRO_LIVE_GND_8_SOFT          3u /* 3-stop (0.125x sky), soft 30% half-band */
#define PRO_LIVE_GND_4_HARD          4u /* 2-stop (0.250x sky), hard  5% half-band */
#define PRO_LIVE_GND_8_HARD          5u /* 3-stop (0.125x sky), hard  5% half-band */

/* Dual-gain menu values matching PRO_MENU_DUAL_GAIN_SW_DGO (0x7E3) */
#define PRO_DUAL_GAIN_AUTO           0u
#define PRO_DUAL_GAIN_FORCE_LCG      1u
#define PRO_DUAL_GAIN_FORCE_HCG      2u
#define PRO_DUAL_GAIN_SW_DGO         3u

/* Safety clamps for IMX461 relative to stock EEPROM HCG switch Sv*10 (~ISO 640..800) */
#define PRO_HCG_SV10_MIN_BELOW_T     100  /* >= -1.0 EV below stock switch (~ISO 320..400) */
#define PRO_HCG_SV10_MAX_ABOVE_T     100  /* <= +1.0 EV above stock switch (~ISO 1280..1600) */

/* Return codes from recbfCompressRaw hook handler */
#define PRO_RECBF_HOOK_PASSTHROUGH   0u /* Fall through to stock recbfCompressRaw */
#define PRO_RECBF_HOOK_SWALLOW_OK    1u /* Intermediate frame accumulated/stashed; return 0 */

/* RawBufDesc subset at *(u32*)ctx + 0x38 (verified @ 0x0229161C & 0x022F7AD4) */
typedef struct ProRawBufDesc {
    uint32_t meta0;
    uint32_t meta1;
    uint32_t pa_lo;   /* +0x08: 64-bit LPAE PA low 32 bits */
    uint32_t pa_hi;   /* +0x0C: 64-bit LPAE PA high 32 bits */
    uint32_t pad[3];  /* +0x10..+0x1B */
    uint32_t pitch;   /* +0x1C: row bytes or width (0 -> use configured samples) */
    uint32_t pad2;    /* +0x20 */
    uint32_t height;  /* +0x24: row count or byte length */
} ProRawBufDesc;

/* Software DGO Bayer16 fusion parameters (pure integer, zero div64) */
typedef struct ProSwDgoParams {
    uint32_t num_samples;  /* Bayer16 sample count (e.g. W*H) */
    uint16_t ob_level;     /* Optical black pedestal (1024 @ 14b, 4096 @ 16b) */
    uint16_t sat_max;      /* Sensor saturation (16383 @ 14b, 65535 @ 16b) */
    uint16_t ev_gain_q8;   /* HCG/LCG exposure/gain ratio Q8 (1024 = 4x / +2 EV) */
    uint16_t knee_lo;      /* Signal above OB where highlight blend starts */
    uint16_t knee_hi;      /* Signal above OB where LCG weight reaches 100% */
    uint16_t reserved;
} ProSwDgoParams;

/* Optional platform ops for unit testing & live LPAE mapping */
typedef struct ProLndDgoOps {
    /* Resolves stock input RawBufDesc @ job+0x698 (defaults to 0x022918AC); returns 1 on OK. */
    uint32_t (*resolve_raw_in)(uint32_t pool_id, void *in_key, void *out_desc, void *user);
    /* Maps 34-bit PA [pa_lo, pa_hi] of `size` bytes to CPU VA; returns NULL on failure. */
    void *(*map_pa)(uint32_t va_hint, uint32_t pa_lo, uint32_t pa_hi, uint32_t size, void *user);
    void  (*unmap_va)(void *va, uint32_t size, void *user);
    void  (*clean_dcache)(const void *va, uint32_t size, void *user);
    /* Reads camera's calibrated HCG switch Sv*10 (use_pair=1 -> 0x1882+0x1881, else 0x1880). */
    int32_t (*stock_hcg_switch_sv10)(uint32_t use_pair, void *user);
    void *user;
} ProLndDgoOps;

/* Live RAM-resident control & telemetry block (written by menu / HIL, read by hooks) */
typedef struct ProLiveNdDgoState {
    uint32_t magic;            /* PRO_LND_DGO_MAGIC ("LND1") */
    uint32_t armed;            /* 0 = 100% stock passthrough (DEFAULT at boot!) */
    uint32_t mode;             /* PRO_LND_DGO_MODE_{OFF,LIVE_ND,SW_DGO} */
    uint32_t busy;             /* Atomic CAS re-entrancy guard */
    uint32_t target_frames;    /* Live ND pow2 count (2..64); SW DGO = 2 */
    uint32_t frames_done;      /* Completed frames in current sequence */
    uint32_t active_hcg_phase; /* 0 = LCG frame next, 1 = HCG frame next (SW DGO) */
    int32_t  hcg_override;     /* -1 = auto from menu/mode, 0 = force LCG, 1 = force HCG */
    uint32_t va_src_hint;      /* Non-zero CPU VA window slot for source RawBufDesc */
    uint32_t va_buf0_hint;     /* Non-zero CPU VA window slot for accum/lcg buffer */
    uint32_t va_buf1_hint;     /* Non-zero CPU VA window slot for resolved/out buffer */
    uint32_t ob_level;         /* Optical black pedestal (0 -> default 1024/4096) */
    uint32_t ev_gain_q8;       /* SW DGO HCG/LCG gain ratio Q8 (0 -> 1024 = +2 EV) */
    uint32_t knee_lo;          /* SW DGO blend knee start above OB (0 -> auto) */
    uint32_t knee_hi;          /* SW DGO blend knee end above OB (0 -> auto) */
    uint32_t last_samples;     /* Sample count processed on last frame */
    uint32_t last_hl_recov;    /* Highlight samples blended/recovered in last SW DGO */
    uint32_t last_bypass_cnt;  /* Total calls passed straight to stock */
    uint32_t last_swallow_cnt; /* Total intermediate frames accumulated/stashed */
    uint32_t last_resolve_cnt; /* Total completed Live ND / SW DGO merges */
    uint32_t last_map_fail;    /* Total LPAE map failures (fail-open to stock) */
    uint32_t hcg_forced_lcg;   /* Total IMX461 HCG->LCG overrides */
    uint32_t hcg_forced_hcg;   /* Total IMX461 LCG->HCG overrides */
    uint32_t hcg_clamped;      /* Total overrides safely rejected by ISO bounds */
} ProLiveNdDgoState;

extern ProLiveNdDgoState g_pro_lnd_dgo_state;

/* Lifecycle & configuration */
void gfx_pro_lnd_dgo_init(void);
void gfx_pro_lnd_dgo_set_ops(const ProLndDgoOps *ops);
uint32_t gfx_pro_lnd_dgo_arm_live_nd(uint32_t target_frames_pow2);
uint32_t gfx_pro_lnd_dgo_arm_sw_dgo(uint32_t ev_gain_q8, uint32_t ob_level);
uint32_t gfx_pro_lnd_dgo_arm_live_gnd(uint32_t gnd_opt);
void gfx_pro_lnd_dgo_disarm(void);

/* Pure-integer DSP kernels (0 NEON, 0 D16..D31, 0 div64, host-testable) */
uint32_t pro_live_gnd_gain_q15_for_row(uint32_t row_y, uint32_t total_h, uint32_t gnd_opt);
uint32_t pro_live_gnd_apply_raw16(uint16_t *raw16,
                                  uint32_t start_sample,
                                  uint32_t chunk_samples,
                                  uint32_t row_samples,
                                  uint32_t total_h,
                                  uint32_t ob_level,
                                  uint32_t sat_max,
                                  uint32_t gnd_opt);
uint32_t pro_lnd_accum_raw16(const uint16_t *cur_raw16,
                             uint32_t *accum_u32,
                             uint32_t num_samples,
                             uint32_t is_first_frame);

uint32_t pro_lnd_resolve_raw16_pow2(const uint32_t *accum_u32,
                                    uint16_t *out_raw16,
                                    uint32_t num_samples,
                                    uint32_t frame_count_pow2);

uint32_t pro_dgo_fuse_bayer16(const uint16_t *lcg_raw16,
                              const uint16_t *hcg_raw16,
                              uint16_t *dst_raw16,
                              const ProSwDgoParams *p);

/* Pure C hook dispatchers (unit-testable with ASan+UBSan!) */
uint32_t gfx_pro_hook_imx461_hcg(int32_t gain_sv_x10,
                                 uint32_t flag1,
                                 uint32_t flag2,
                                 uint32_t *out_override);

uint32_t gfx_pro_hook_recbf_compress_raw(void *ctx);

/* ARMv7 naked trampolines matching verified 0x022F7A10 & 0x024F6964 prologues */
#if defined(__arm__)
void gfx_pro_tramp_recbf_compress_raw(void);
void gfx_pro_tramp_imx461_should_use_hcg(void);
#endif

/* Weak menu getters (strong definitions live in pro_native_menus.c) */
uint32_t gfx_pro_native_menus_get_dual_gain(void);
uint32_t gfx_pro_native_menus_get_sw_dgo(void);
uint32_t gfx_pro_native_menus_get_val(uint32_t menu_id);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_LIVE_ND_DGO_HOOK_H */
