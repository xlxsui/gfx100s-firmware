/*
 * GFX100S Pro v0.1 — Hardware 3D LUT (RECC 0xFFF90000 + Live-View 0xFFF60000),
 * 14-bit Wide Gamut C / OpenLog-14 Tone Stage, Streaming .cube/.cub Parser, and
 * Fast In-Camera RAW Conversion Preview & Ultra HDR / HLG .HIF Hook Glue.
 *
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Verified against GFX100S firmware v2.13 (stock v2.13 RAM):
 *   - 0x011D5E14 : stock_get_3d_lut_count(void) -> u32 (stock = 4 @ 0x01811C8C)
 *   - 0x011D5DD0 : stock_get_3d_lut_ptr(void **out_ptr, u32 lut_id) -> u32
 *                  (stock base 0x017F1C8C, stride 0x8000 = 32 KiB, u16[4096][4] 12-bit RGB)
 *   - 0x0219907C : stock_film_sim_to_lut_id(const void *ctx, u32 is_liveview,
 *                                           u8 *out_bypass, u8 *out_lut_id)
 *                  NOTE: polarity verified in caller 0x02199404:
 *                        *out_bypass == 0 copies the LUT, nonzero takes a transform path.
 *   - 0x02199994 : stock_lut_enabled(const void *ctx, u32 is_liveview) -> u32
 *   - 0x011D1D10 : RECC Tone stage packer -> 0x029EA134 + slot*308
 *                  (+0x40 enable, +0x44 6w Q10 CCM, +0x5C 2w widths, +0x64/+0xA4/+0xE4 3x16w Bezier)
 *   - 0xFFF68300 : Live-View Tone CCM (6w Q10) + 0xFFF68400 (2w widths + 3x16w Bezier)
 *   - 0x023078C0 : RecbfDlm stage jump table (LIST 40/41/42/44..46):
 *                  23=DecodeRaw, 24=CopyCropRaw, 16=ConvertToYC, 25/26=ResizeYC,
 *                  29/30=YCC422ToRGB, 31=DistortionCorrect, 43=Main102MP_JPEG,
 *                  45=ThumbJPEG, 49=PreviewJPEG, 57=CreateExifTag, 61=SaveToMedia, 63=CreateXmp
 *   - 0x042F3938 : recbfCompress multi-pass +/-5% JPEG RC loop (HW JPEG 0x021E1AF0)
 *   - 0x0229951C : recbfSaveToMedia backend (DCFCC 0x012B4594, ext buffer [r11-0x30])
 *   - 0x02312128 : recbf full L1+L2 D-cache nuke wrapper (bl 0x012B92F0)
 *
 * Strictly freestanding, zero libc/malloc, zero D16..D31/Q8..Q15, zero 64-bit div,
 * zero BKUP/flash writes, strict DCCIMVAC on unaligned head/tail 64 B cache lines.
 */

#ifndef PRO_HW_LUT_RAWCONV_H
#define PRO_HW_LUT_RAWCONV_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Verified GFX100S v2.13 Firmware & Hardware MMIO Constants
 * ============================================================================ */

#define PRO_HWLUT_STOCK_LUT_BASE        0x017F1C8Cu
#define PRO_HWLUT_STOCK_LUT_COUNT_ADDR  0x01811C8Cu
#define PRO_HWLUT_STOCK_LUT_COUNT       4u
#define PRO_HWLUT_NODE_COUNT            4096u   /* 16 * 16 * 16 */
#define PRO_HWLUT_GRID_DIM              16u
#define PRO_HWLUT_SLOT_BYTES            32768u  /* 4096 * 4 * sizeof(uint16_t) */
#define PRO_HWLUT_MAX_SLOTS             8u      /* Pro IDs 4..11 */
#define PRO_HWLUT_TITLE_MAX             32u

/* Matches gfx_pro_native_menus_get_film_sim_pro() 1:1 (0x20..0x24 -> 1..5) */
#define PRO_FSIM_PRO_NONE               0u
#define PRO_FSIM_PRO_REALA_ACE          1u      /* slot 0 */
#define PRO_FSIM_PRO_FORTE_CHROME       2u      /* slot 1 */
#define PRO_FSIM_PRO_NOSTALGIC_PLUS     3u      /* slot 2 */
#define PRO_FSIM_PRO_USER_CUBE          4u      /* slot 3 (fail-open if empty) */
#define PRO_FSIM_PRO_NATURAL_COLOR      5u      /* slot 4 (IMX461 Natural Color) */
#define PRO_FSIM_PRO_NATURAL            6u      /* film 0x24, all four stages */
#define PRO_FSIM_PRO_NATURAL_REPRO      7u      /* film 0x25, all four stages */

/* Stock hook targets */
#define PRO_HWLUT_HOOK_GET_COUNT        0x011D5E14u
#define PRO_HWLUT_HOOK_GET_PTR          0x011D5DD0u
#define PRO_HWLUT_HOOK_FILM_SIM_TO_LUT  0x0219907Cu
#define PRO_HWLUT_HOOK_RECC_TONE_PACK   0x011D1D10u
#define PRO_HWLUT_HOOK_RECBF_CACHE_NUKE 0x02312128u
#define PRO_HWLUT_HOOK_RECBF_DLM_EXEC   0x023053F4u
#define PRO_HWLUT_HOOK_RECBF_JPEG_RC    0x042F3938u
#define PRO_HWLUT_HOOK_RECBF_SAVE_MEDIA 0x0229951Cu

/* Verified XP4 ISP MMIO addresses */
#define PRO_HWLUT_RECC_LUT_MMIO         0xFFF90000u
#define PRO_HWLUT_RECC_CTRL_MMIO        0xFFF98000u
#define PRO_HWLUT_RECC_TONE_CTRL_MMIO   0xFFF86200u
#define PRO_HWLUT_RECC_TONE_CCM_MMIO    0xFFF86204u
#define PRO_HWLUT_RECC_TONE_WIDTH_MMIO  0xFFF8621Cu
#define PRO_HWLUT_RECC_TONE_R_MMIO      0xFFF86224u
#define PRO_HWLUT_RECC_TONE_G_MMIO      0xFFF86264u
#define PRO_HWLUT_RECC_TONE_B_MMIO      0xFFF862A4u

#define PRO_HWLUT_LV_LUT_MMIO           0xFFF60000u
#define PRO_HWLUT_LV_CTRL_MMIO          0xFFF68B00u
#define PRO_HWLUT_LV_TONE_CCM_MMIO      0xFFF68300u
#define PRO_HWLUT_LV_TONE_WIDTH_MMIO    0xFFF68400u
#define PRO_HWLUT_LV_TONE_R_MMIO        0xFFF68408u
#define PRO_HWLUT_LV_TONE_G_MMIO        0xFFF68448u
#define PRO_HWLUT_LV_TONE_B_MMIO        0xFFF68488u

/* RECC Tone staging struct (0x029EA134 + slot * 308) byte offsets */
#define PRO_RECC_TONE_STAGE_BYTES       308u
#define PRO_RECC_TONE_OFF_CTRL          0x0040u
#define PRO_RECC_TONE_OFF_CCM           0x0044u
#define PRO_RECC_TONE_OFF_WIDTHS        0x005Cu
#define PRO_RECC_TONE_OFF_CURVE_R       0x0064u
#define PRO_RECC_TONE_OFF_CURVE_G       0x00A4u
#define PRO_RECC_TONE_OFF_CURVE_B       0x00E4u

/* RecbfDlm stage IDs (jump table 0x023078C0) */
#define PRO_RECBF_STAGE_WB_FINETUNE     5u
#define PRO_RECBF_STAGE_CONVERT_YC      16u
#define PRO_RECBF_STAGE_DECODE_RAW      23u
#define PRO_RECBF_STAGE_COPY_CROP_RAW   24u
#define PRO_RECBF_STAGE_RESIZE_YC       25u
#define PRO_RECBF_STAGE_RESIZE_YC_CLR   26u
#define PRO_RECBF_STAGE_YCC_TO_RGB_0    29u
#define PRO_RECBF_STAGE_YCC_TO_RGB_1    30u
#define PRO_RECBF_STAGE_DISTORTION      31u
#define PRO_RECBF_STAGE_COMP_MAIN       43u
#define PRO_RECBF_STAGE_COMP_THUMB      45u
#define PRO_RECBF_STAGE_COMP_PREVIEW    49u
#define PRO_RECBF_STAGE_CREATE_EXIF_HD  52u
#define PRO_RECBF_STAGE_CREATE_EXIF_TAG 57u
#define PRO_RECBF_STAGE_SAVE_MEDIA_0    61u
#define PRO_RECBF_STAGE_SAVE_MEDIA_1    62u
#define PRO_RECBF_STAGE_CREATE_XMP      63u
#define PRO_RECBF_STAGE_SAVE_MEDIA_2    66u

/* RecbfDlm context pixel buffer offsets (r4 = [r5]) */
#define PRO_RECBF_CTX_OFF_BAYER_RAW     0x0038u
#define PRO_RECBF_CTX_OFF_MAIN_YCC422   0x0128u
#define PRO_RECBF_CTX_OFF_MAIN_JPEG     0x0338u
#define PRO_RECBF_CTX_OFF_MAIN_RGB      0x03F8u

/* Cortex-A7 D-cache line size */
#define PRO_DCACHE_LINE_BYTES           64u
#define PRO_RAWCONV_MAX_SYNC_BYTES      (256u * 1024u * 1024u)

/* ============================================================================
 * 2. Enums & State Structs
 * ============================================================================ */

typedef enum {
    PRO_HWLUT_ROUTE_OFF          = 0u, /* Pass-through to stock 0x0219907C */
    PRO_HWLUT_ROUTE_BAKE_ALL     = 1u, /* Apply bake_slot to BOTH Live View & RECC */
    PRO_HWLUT_ROUTE_MONITOR_ONLY = 2u, /* Apply monitor_slot ONLY when is_liveview != 0 */
    PRO_HWLUT_ROUTE_SPLIT_DUAL   = 3u  /* monitor_slot -> Live View; bake_slot -> RECC */
} ProHwLutRouteMode;

typedef enum {
    PRO_TONE_MODE_STOCK          = 0u, /* Stock RECC/LV tone stage untouched */
    PRO_TONE_MODE_FLOG2_STD      = 1u, /* 14-bit Wide Gamut + OpenLog-14 (x_max = 1.0) */
    PRO_TONE_MODE_FLOG2_C_STD    = 2u, /* 14-bit Wide Gamut C + OpenLog-14 (x_max = 1.0) */
    PRO_TONE_MODE_FLOG2_C_DR10   = 3u  /* 14-bit Wide Gamut C + OpenLog-15inema (x_max = 10.0) */
} ProToneStageMode;

typedef enum {
    PRO_RAWCONV_EXPORT_STD_JPG   = 0u, /* Stock .JPG */
    PRO_RAWCONV_EXPORT_ULTRAHDR  = 1u, /* ISO 21496-1 Gain Map .JPG */
    PRO_RAWCONV_EXPORT_PQ_HIF    = 4u, /* 10-bit BT.2100 PQ .HIF */
    PRO_RAWCONV_EXPORT_HLG_HIF   = 2u  /* 10-bit Rec.2100 HLG .HIF */
} ProRawConvExportMode;

typedef enum {
    PRO_CACHE_DIR_TO_DEVICE      = 0u, /* CPU wrote -> HW reads (DCCMVAC) */
    PRO_CACHE_DIR_FROM_DEVICE    = 1u, /* HW wrote -> CPU reads (DCCIMVAC head/tail + DCIMVAC mid) */
    PRO_CACHE_DIR_BIDIR          = 2u  /* Clean + Invalidate all lines (DCCIMVAC) */
} ProCacheSyncDir;

/* Return codes for .cube/.cub parser */
typedef enum {
    PRO_CUBE_OK                  =  0,
    PRO_CUBE_ERR_ARG             = -1,
    PRO_CUBE_ERR_UNSUPPORTED_DIM = -2,
    PRO_CUBE_ERR_SYNTAX          = -3,
    PRO_CUBE_ERR_TRUNCATED       = -4,
    PRO_CUBE_ERR_OVERFLOW        = -5
} ProCubeStatus;

/* Cache-sync telemetry (verified in host & ARMv7 unit tests) */
typedef struct {
    uint32_t clean_lines;
    uint32_t inv_lines;
    uint32_t clean_inv_lines;
    uint32_t calls;
    uint32_t rejected_calls;
} ProCacheSyncStats;

/* Single 16x16x16 12-bit hardware LUT slot */
typedef struct {
    uint16_t *lut_buf;                  /* Caller-owned 32 KiB (4096 * 4 * u16), 64B aligned */
    char      title[PRO_HWLUT_TITLE_MAX];
    uint32_t  crc32;
    uint16_t  src_dim;                  /* 16, 17, 33, or 65 */
    uint8_t   valid;
    uint8_t   reserved;
} ProHwLutSlot;

/* Stock fallback function pointer for 0x0219907C */
typedef void (*ProStockFilmSimToLutFn)(const void *ctx, uint32_t is_liveview,
                                       uint8_t *out_bypass, uint8_t *out_lut_id);

/* Stock fallback function pointer for 0x011D1D10 */
typedef void (*ProStockReccTonePackFn)(const void *src, void *dst_stage);

/* Central HW 3D LUT + Tone manager (all RAM, zero BKUP/flash) */
typedef struct {
    ProHwLutSlot slots[PRO_HWLUT_MAX_SLOTS];
    uint32_t     stock_lut_base;        /* Default PRO_HWLUT_STOCK_LUT_BASE (overridable in test) */
    uint32_t     stock_lut_count;       /* Default PRO_HWLUT_STOCK_LUT_COUNT (4) */
    uint8_t      route_mode;            /* ProHwLutRouteMode */
    uint8_t      bake_slot;             /* 0..PRO_HWLUT_MAX_SLOTS-1 */
    uint8_t      monitor_slot;          /* 0..PRO_HWLUT_MAX_SLOTS-1 */
    uint8_t      tone_mode_recc;        /* ProToneStageMode for RECC (stills/video/RAW conv) */
    uint8_t      tone_mode_lv;          /* ProToneStageMode for Live View (EVF/LCD) */
    uint8_t      reserved[3];
    ProStockFilmSimToLutFn stock_film_sim_fn;
    ProStockReccTonePackFn stock_recc_tone_fn;
} ProHwLutManager;

/* Streaming .cube / .cub parser state (~240 B, zero malloc!) */
typedef struct {
    uint16_t *dst_lut;                  /* 32 KiB buffer (used in-place as 21b x 3 accum!) */
    uint32_t  src_dim;                  /* Parsed LUT_3D_SIZE (16, 17, 33, 65) */
    uint32_t  total_nodes;              /* src_dim^3 */
    uint32_t  parsed_nodes;             /* Number of RGB triplets ingested so far */
    uint32_t  r_idx;
    uint32_t  g_idx;
    uint32_t  b_idx;
    int32_t   dom_min_q16[3];           /* Default {0, 0, 0} */
    int32_t   dom_max_q16[3];           /* Default {65536, 65536, 65536} */
    int32_t   dom_inv_span_q16[3];      /* Computed once on first triplet */
    char      title[PRO_HWLUT_TITLE_MAX];
    uint32_t  any_line;                 /* The first line may begin with a UTF-8 mark */
    char      line_buf[96];             /* Partial line carry across arbitrary feed chunks */
    uint32_t  line_len;
    uint8_t   line_overflow;
    uint8_t   has_size;
    uint8_t   dom_ready;
    uint8_t   finished;
    uint8_t   error_code;
    uint8_t   reserved[3];
} ProCubeStream;

/* Decoded 14-bit linear Bayer cache entry for Fast RAW Conversion Preview */
typedef struct {
    uint32_t raf_key_hash;              /* Hash of RAF header / path / size */
    uint32_t raf_bytes;
    uint32_t bayer_pa;                  /* [r4 + 0x38] decoded 14-bit linear Bayer address */
    uint32_t bayer_bytes;
    uint16_t crop_w;
    uint16_t crop_h;
    uint8_t  aspect_mode;
    uint8_t  valid;
    uint8_t  reserved[2];
} ProRawConvBayerCache;

/* Buffer descriptor passed to Ultra HDR / HLG .HIF export hooks */
typedef struct {
    uint32_t bayer14_pa;                /* [r4 + 0x38] */
    uint32_t bayer14_bytes;
    uint32_t ycc422_pa;                 /* [r4 + 0x128] */
    uint32_t ycc422_bytes;
    uint32_t main_jpeg_pa;              /* [r4 + 0x338] */
    uint32_t main_jpeg_bytes;
    uint32_t main_jpeg_cap;
    uint32_t rgb_pa;                    /* [r4 + 0x3F8] */
    uint32_t rgb_bytes;
    uint16_t width;
    uint16_t height;
    uint8_t  bit_depth;                 /* 14 or 16 */
    uint8_t  export_mode;               /* ProRawConvExportMode */
    uint8_t  reserved[2];
} ProRawConvExportDesc;

typedef int32_t (*ProRawConvExportCb)(ProRawConvExportDesc *desc, void *user_ctx,
                                      uint32_t *out_final_bytes);

/* Fast In-Camera RAW Conversion state (all RAM, zero BKUP/flash) */
typedef struct {
    ProRawConvBayerCache bayer_cache;
    uint8_t  fast_preview_enable;       /* 1: skip 43/57/63 during preview */
    uint8_t  save_pending;              /* 0: interactive preview, 1: full save */
    uint8_t  clarity_elide_resz;        /* 1: skip redundant 26:ResizeYC on Clarity L-size */
    uint8_t  fast_jpeg_rc_mode;         /* 0: stock +/-5%, 1: single-pass cap, 2: +/-15% */
    uint8_t  export_mode;               /* ProRawConvExportMode */
    uint8_t  reserved[3];
    ProRawConvExportCb ultrahdr_cb;
    ProRawConvExportCb hlg_hif_cb;
    void    *cb_user_ctx;
    /* Counters for verification / HUD */
    uint32_t stages_skipped;
    uint32_t bayer_cache_hits;
    uint32_t bayer_cache_misses;
    uint32_t rc_retries_saved;
    uint32_t exports_completed;
    ProRawConvExportCb pq_hif_cb;
} ProRawConvState;

/* ============================================================================
 * 3. Public APIs
 * ============================================================================ */

/* --- Cache Sync Primitives (strict DCCIMVAC on unaligned head/tail!) --- */
void pro_hwlut_cache_stats_reset(ProCacheSyncStats *stats);
void pro_hwlut_dcache_clean_range(const void *addr, uint32_t len, ProCacheSyncStats *stats);
void pro_hwlut_dcache_inv_range(void *addr, uint32_t len, ProCacheSyncStats *stats);
void pro_hwlut_dcache_clean_inv_range(void *addr, uint32_t len, ProCacheSyncStats *stats);
int32_t pro_rawconv_sync_buffer(void *addr, uint32_t len, uint32_t dir, ProCacheSyncStats *stats);

/* --- SD Unified Path Helper (/LT1/ primary, /GFXPRO/LUTS/ fallback) --- */
uint32_t pro_hwlut_build_sd_path(char *out_path, uint32_t out_cap,
                                 const char *filename, uint32_t use_fallback);

/* --- 2-Leaf HW 3D LUT Manager & Hooks --- */
void pro_hwlut_mgr_init(ProHwLutManager *mgr,
                        ProStockFilmSimToLutFn stock_film_sim_fn,
                        ProStockReccTonePackFn stock_recc_tone_fn);
int32_t pro_hwlut_mgr_register_slot(ProHwLutManager *mgr, uint32_t slot_idx,
                                    uint16_t *aligned_32k_buf);
void pro_hwlut_mgr_set_routing(ProHwLutManager *mgr, uint8_t route_mode,
                               uint8_t bake_slot, uint8_t monitor_slot);
void pro_hwlut_mgr_set_tone_modes(ProHwLutManager *mgr, uint8_t recc_mode, uint8_t lv_mode);

/* Exact ABI hooks for 0x011D5E14, 0x011D5DD0, 0x0219907C */
uint32_t pro_hwlut_get_count_hook(const ProHwLutManager *mgr);
uint32_t pro_hwlut_get_ptr_hook(const ProHwLutManager *mgr, void **out_ptr, uint32_t lut_id);
void pro_hwlut_film_sim_to_lut_hook(const ProHwLutManager *mgr,
                                    const void *ctx, uint32_t is_liveview,
                                    uint8_t *out_bypass, uint8_t *out_lut_id);
/* Routes native Film Sim Pro (0x20..0x23 -> film_sim_pro_mode 1..4) into XP4 HW 3D LUT */
void pro_hwlut_film_sim_pro_route_hook(ProHwLutManager *mgr,
                                       const void *ctx, uint32_t is_liveview,
                                       uint8_t *out_bypass, uint8_t *out_lut_id,
                                       uint32_t film_sim_pro_mode);

/* Optional application-slot assets. */
uint32_t gfx_pro_hwlut_has_user_cube(void);
uint32_t gfx_pro_hwlut_cube_supported(void);
uint32_t gfx_pro_hwlut_has_user_flog(void);
uint32_t gfx_pro_hwlut_user_flog_vui(uint8_t *prim, uint8_t *xfer, uint8_t *mat);

#if defined(PRO_HWLUT_ENABLE_LIVE_HOOKS) || defined(PRO_HWLUT_HOST_TEST)
/* Zero-barrier relaxed telemetry struct (24 B, 6x u32) for USB-C HIL verification */
typedef struct {
    uint32_t route_hits;
    uint32_t get_ptr_hits;
    uint32_t get_count_hits;
    uint32_t last_mode;
    uint32_t last_lut_idx;
    uint32_t last_ptr;
} GfxProHwLutStats;

extern volatile GfxProHwLutStats g_pro_hwlut_stats;

/* Limits of a LUT file and the reasons to refuse one */
#define PRO_HWLUT_SD_MAX_CUBE_BYTES     (8u * 1024u * 1024u)
#define PRO_HWLUT_SD_FIND_ENTRY_BYTES   160u
#define PRO_HWLUT_SD_FIND_MAX           32u     /* files looked at in the chosen LT folder */

typedef enum {
    PRO_HWLUT_SD_ERR_BUSY       = -10,
    PRO_HWLUT_SD_ERR_NO_CARD    = -11,
    PRO_HWLUT_SD_ERR_NOT_FOUND  = -12,
    PRO_HWLUT_SD_ERR_LOCKED     = -13,
    PRO_HWLUT_SD_ERR_BAD_CTX    = -14,
    PRO_HWLUT_SD_ERR_IO         = -15
} ProHwLutSdError;

uint32_t gfx_pro_hwlut_live_get_count(void);
#if defined(__arm__) && !defined(PRO_HWLUT_HOST_TEST)
uint32_t gfx_pro_hwlut_live_enabled(const void *ctx, uint32_t is_liveview);
#endif
uint32_t gfx_pro_hwlut_live_get_ptr(void **out_ptr, uint32_t lut_id);
void gfx_pro_hwlut_live_film_sim_to_lut(const void *ctx, uint32_t is_liveview,
                                        uint8_t *out_bypass, uint8_t *out_lut_id);
/* The path of a LUT in a folder entry of stock's file search, 0 when it is something else. */
uint32_t pro_hwlut_cube_entry(char *out_path, uint32_t out_cap, char drive, const uint8_t *entry);
uint32_t pro_hwlut_flog_entry(char *out_path, uint32_t out_cap, char drive, const uint8_t *entry);
/* The LUT from the card: 16 x 16 x 16 nodes. Setting this one pointer is the whole change of look. */
const uint16_t *gfx_pro_hwlut_card_lut(void);
void gfx_pro_hwlut_set_card_lut(const uint16_t *lut);
#if !defined(__arm__) || defined(PRO_HWLUT_HOST_TEST)
void gfx_pro_hwlut_live_set_host_shims(uint32_t (*get_mode_fn)(void),
                                       ProStockFilmSimToLutFn stock_fn);
void gfx_pro_hwlut_live_set_host_log_shim(uint32_t (*get_log_mode_fn)(void));
void gfx_pro_hwlut_live_set_host_custom_lut_shim(uint32_t (*get_custom_lut_fn)(void));
#endif
#endif

/* Built-in 16x16x16 12-bit hardware LUT generators (pure integer, zero .rodata bloat) */
void pro_hwlut_build_identity(uint16_t *dst_4096x4);
void pro_hwlut_build_reala_ace(uint16_t *dst_4096x4);
void pro_hwlut_build_forte_chrome(uint16_t *dst_4096x4);
void pro_hwlut_build_nostalgic_plus(uint16_t *dst_4096x4);
void pro_hwlut_build_natural_color(uint16_t *dst_4096x4);
void pro_hwlut_build_flog2_to_rec709(uint16_t *dst_4096x4);
uint32_t pro_hwlut_crc32(const void *data, uint32_t len);

/* --- Freestanding Streaming .cube / .cub Parser (16^3 / 17^3 / 33^3 / 65^3 -> 16^3 12-bit) --- */
int32_t pro_cube_stream_init(ProCubeStream *st, uint16_t *dst_4096x4);
int32_t pro_cube_stream_feed(ProCubeStream *st, const char *chunk, uint32_t chunk_len);
int32_t pro_cube_stream_finish(ProCubeStream *st, ProCacheSyncStats *cache_stats);
int32_t pro_cube_parse_to_slot(ProHwLutManager *mgr, uint32_t slot_idx,
                               const char *cube_text, uint32_t cube_len,
                               ProCacheSyncStats *cache_stats);

/* --- 14-bit Wide Gamut C + 31-pt Cubic Bezier OpenLog-14 Tone Stage Hooks --- */
void pro_hwlut_recc_tone_pack_hook(const ProHwLutManager *mgr,
                                   const void *stock_src, void *dst_recc_stage);
void pro_hwlut_lv_tone_write_mmio(const ProHwLutManager *mgr,
                                  volatile uint32_t *lv_ccm_mmio,
                                  volatile uint32_t *lv_gamma_mmio);
uint16_t pro_hwlut_eval_bezier14(const uint8_t nibs[10], const uint16_t pts[31], uint16_t x14);

/* --- Fast In-Camera RAW Conversion Preview & Pro Export Glue --- */
void pro_rawconv_init(ProRawConvState *rc);
void pro_rawconv_invalidate_bayer_cache(ProRawConvState *rc);
uint32_t pro_rawconv_hash_raf_key(const void *raf_hdr_136b, uint32_t raf_bytes,
                                  uint16_t crop_w, uint16_t crop_h, uint8_t aspect_mode);
uint32_t pro_rawconv_bayer_cache_check(ProRawConvState *rc, uint32_t raf_key,
                                       uint32_t raf_bytes, uint16_t crop_w,
                                       uint16_t crop_h, uint8_t aspect_mode,
                                       uint32_t *out_bayer_pa);
void pro_rawconv_bayer_cache_store(ProRawConvState *rc, uint32_t raf_key,
                                   uint32_t raf_bytes, uint32_t bayer_pa,
                                   uint32_t bayer_bytes, uint16_t crop_w,
                                   uint16_t crop_h, uint8_t aspect_mode);
uint32_t pro_rawconv_should_skip_stage(ProRawConvState *rc, uint32_t stage_id,
                                       uint32_t clarity_active, uint32_t is_full_l_size,
                                       uint32_t bayer_hit);
uint32_t pro_rawconv_jpeg_rc_should_retry(ProRawConvState *rc,
                                          uint32_t actual_bytes, uint32_t target_bytes,
                                          uint32_t buf_cap, uint32_t pass_idx,
                                          uint32_t max_passes);
void pro_rawconv_save_ext_override(const ProRawConvState *rc, char ext_out[5]);
int32_t pro_rawconv_run_pro_export(ProRawConvState *rc, ProRawConvExportDesc *desc,
                                   ProCacheSyncStats *cache_stats,
                                   uint32_t *out_final_bytes);

#ifdef __cplusplus
}
#endif

#endif /* PRO_HW_LUT_RAWCONV_H */
