#ifndef GFX100S_PRO_PLAYBACK_FS_ACCEL_H
#define GFX100S_PRO_PLAYBACK_FS_ACCEL_H

#include "pro_config.h"

/*
 * GFX100S 2.13 Playback Accelerator, Safe FS Cache Expander & Pro-Style
 * Toggleable Playback Focus-Box Overlay.
 *
 * Strictly freestanding, ThreadX VFPv3-D16 safe (`-mfpu=vfpv3-d16`, zero
 * D16..D31 registers touched), zero dynamic malloc, ASan/UBSan-clean.
 *
 * Upper-SDRAM Partition (768 MiB exact: 0x1_0000_0000 .. 0x1_3000_0000):
 *   - 0x1_0000_0000 .. 0x1_12C0_0000 (300.00 MiB): 128-frame decoded 1280x960 4:2:2 ring
 *   - 0x1_12C0_0000 .. 0x1_1770_0000 ( 75.00 MiB):  32-frame pre-decoded 1:1 AF/Eye ROI cache
 *   - 0x1_1770_0000 .. 0x1_2F70_0000 (384.00 MiB):  12-frame compressed JPG/RAF stream cache
 *   - 0x1_2F70_0000 .. 0x1_2FB2_0000 (  4.125 MiB): Dual-slot 1 MiB FAT + 1 MiB Dir FS pools
 *   - 0x1_2FB2_0000 .. 0x1_3000_0000 (  4.875 MiB): Sidecar AF metadata & alignment headroom
 *
 * Leaves 0x1_3000_0000 .. 0x1_6000_0000 (768 MiB) completely free for Pre-Shot ES Ring
 * and stays strictly below stock still/movie (0x1_6B00_0000) & JPEG (0x1_B000_0000) pools.
 */

/* ============================================================================
 * 1. Firmware-Verified GFX100S 2.13 Addresses & Constants
 * ============================================================================ */

/* SDHCI / UHS-II Dual-Slot Hardware */
#define GFX_SD0_UHS1_BASE           0xFFFC4000u
#define GFX_SD0_UHS2_PHY_BASE       0xFFFC6000u
#define GFX_SD0_UHS2_HOST_BASE      0xFFFC6200u
#define GFX_SD1_UHS1_BASE           0xFFFC8000u
#define GFX_SD1_UHS2_PHY_BASE       0xFFFCA000u
#define GFX_SD1_UHS2_HOST_BASE      0xFFFCA200u
#define GFX_SD0_DMA_HI_BASE         0xFFF4A880u
#define GFX_SD1_DMA_HI_BASE         0xFFF4A88Cu

/* Proprietary Dual-Instance FAT/exFAT Cache Slot-Count Tables (u8[2]: {FAT, DIR}) */
#define GFX_FS_SLOT1_CACHE_CNT_ADDR 0x00E44AC4u /* stock: {4, 2} -> 32 KiB FAT + 32 KiB Dir */
#define GFX_FS_SLOT2_CACHE_CNT_ADDR 0x00F44AC4u /* stock: {4, 2} -> 32 KiB FAT + 32 KiB Dir */
#define GFX_FS_FAT_BLOCK_BYTES      8192u       /* 0x00E3DDB8: mov r3, #8192 */
#define GFX_FS_DIR_BLOCK_MAX_BYTES  16384u      /* 0x00E3DE0C: min(cluster, 16384) */
#define GFX_FS_CACHE_HDR_BYTES      40u         /* 0x00E425B8: 40B pool header */
#define GFX_FS_CACHE_ENTRY_OH_BYTES 20u         /* 0x00E425C0: 20B descriptor per slot */

#define GFX_FS_STOCK_FAT_SLOTS      4u
#define GFX_FS_STOCK_DIR_SLOTS      2u
#define GFX_FS_PRO_FAT_SLOTS        128u        /* 128 x 8 KiB  = 1.00 MiB FAT cache */
#define GFX_FS_PRO_DIR_SLOTS        64u         /*  64 x 16 KiB = 1.00 MiB Dir cache */

/* Stock Playback & MakerNote Addresses */
#define GFX_PLAY_ACTIVE_SLOT_ADDR   0x03AB842Cu /* 2-slot ping-pong index (0/1) */
#define GFX_PLAY_SLOTS_DESC_ADDR    0x03AB889Cu /* 2 x 336B descriptors */
#define GFX_PLAY_JDEC_JOB_ADDR      0x02D7ABC8u /* Playback HW JDEC descriptor */
#define GFX_PLAY_JDEC_SEM_ID        9u          /* 0x021E131C: HW JPEG decoder global sem */
#define GFX_MAKERNOTE_SCHEMA_ADDR   0x015974D0u /* 0x1021..0x4284 Stock tag table */
#define GFX_MAKERNOTE_AF_PARSER     0x011A5728u /* Parses 0x1022/0x1023 -> +0x774/+0x776 */

/* Upper-SDRAM 768 MiB Playback & FS Pool Layout (64-byte aligned throughout) */
#define PRO_PB_UPPER_BASE           0x100000000ULL
#define PRO_PB_UPPER_LIMIT          0x130000000ULL /* 768 MiB exact; Pre-Shot ES starts here */

#define PRO_PB_SCREEN_W             1280u
#define PRO_PB_SCREEN_H             960u
#define PRO_PB_SCREEN_BYTES         (PRO_PB_SCREEN_W * PRO_PB_SCREEN_H * 2u) /* 2,457,600 B */
#define PRO_PB_SCREEN_SLOTS         128u
#define PRO_PB_SCREEN_HASH_SIZE     256u        /* power of 2, load factor <= 0.5 */
#define PRO_PB_SCREEN_POOL_BASE     0x100000000ULL
#define PRO_PB_SCREEN_POOL_BYTES    ((u64)PRO_PB_SCREEN_SLOTS * (u64)PRO_PB_SCREEN_BYTES) /* 300 MiB */

#define PRO_PB_ROI_SLOTS            32u
#define PRO_PB_ROI_HASH_SIZE        64u
#define PRO_PB_ROI_POOL_BASE        (PRO_PB_SCREEN_POOL_BASE + PRO_PB_SCREEN_POOL_BYTES)  /* 0x112C00000 */
#define PRO_PB_ROI_POOL_BYTES       ((u64)PRO_PB_ROI_SLOTS * (u64)PRO_PB_SCREEN_BYTES)    /* 75 MiB */

#define PRO_PB_STREAM_SLOT_BYTES    (32ULL * 1024ULL * 1024ULL) /* 32 MiB per stream */
#define PRO_PB_STREAM_SLOTS         12u
#define PRO_PB_STREAM_HASH_SIZE     32u
#define PRO_PB_STREAM_POOL_BASE     (PRO_PB_ROI_POOL_BASE + PRO_PB_ROI_POOL_BYTES)        /* 0x117700000 */
#define PRO_PB_STREAM_POOL_BYTES    ((u64)PRO_PB_STREAM_SLOTS * PRO_PB_STREAM_SLOT_BYTES) /* 384 MiB */

#define PRO_FS_POOL_STRIDE_BYTES    0x00210000ULL /* 2.0625 MiB per card slot (64B aligned) */
#define PRO_FS_SLOT1_POOL_BASE      (PRO_PB_STREAM_POOL_BASE + PRO_PB_STREAM_POOL_BYTES)  /* 0x12F700000 */
#define PRO_FS_SLOT2_POOL_BASE      (PRO_FS_SLOT1_POOL_BASE + PRO_FS_POOL_STRIDE_BYTES)   /* 0x12F910000 */
#define PRO_PB_META_POOL_BASE       (PRO_FS_SLOT2_POOL_BASE + PRO_FS_POOL_STRIDE_BYTES)   /* 0x12FB20000 */

/* Playback Focus Box Display Mode (native PLAY BACK MENU: FOCUS POINT DISP) */
enum {
    PRO_PB_FOCUS_OFF        = 0, /* Stock behavior: no overlay */
    PRO_PB_FOCUS_AF_ONLY    = 1, /* Pro-Style red active AF point box only */
    PRO_PB_FOCUS_AF_FACE_EYE = 2 /* Active AF box + detected Face & Eye rectangles */
};

/* Stock MakerNote Tag IDs (verified in GFX100S 2.13 @ 0x015974D0..0x01598670) */
#define FUJI_MN_TAG_FOCUS_MODE          0x1021u /* SHORT[1]: 0=Auto, 1=Manual */
#define FUJI_MN_TAG_AF_MODE             0x1022u /* SHORT[1]: 0=No, 1=Single, 256=Zone, 512=Wide/Track */
#define FUJI_MN_TAG_FOCUS_PIXEL         0x1023u /* SHORT[2]: (x, y) in full-res image pixels */
#define FUJI_MN_TAG_FOCUS_SETTINGS      0x102Du /* LONG[1]:  AF mode / point size bitfield */
#define FUJI_MN_TAG_FACES_DETECTED      0x4100u /* SHORT[1]: face count (0..60) */
#define FUJI_MN_TAG_FACE_POSITIONS      0x4103u /* SHORT[4*N]: [top, left, bottom, right] */
#define FUJI_MN_TAG_NUM_FACE_ELEMENTS   0x4200u /* SHORT[1]: face+eye element count (0..60) */
#define FUJI_MN_TAG_FACE_ELEMENT_TYPES  0x4201u /* SHORT[N]: 1=Face, 2=Left Eye, 3=Right Eye */
#define FUJI_MN_TAG_FACE_ELEMENT_POS    0x4203u /* SHORT[4*N]: [top, left, bottom, right] */
#define FUJI_MN_TAG_FACE_ELEMENT_SEL    0x4282u /* UNDEF[8]: selected face/eye index/box */

#define PRO_PB_MAX_FACE_BOXES           16u

/* ============================================================================
 * 2. Safe FS Cache Expansion Descriptor
 * ============================================================================ */

typedef struct {
    u8  slot_index;         /* 0 = SD Slot 1, 1 = SD Slot 2 */
    u8  fat_slots;          /* 4..128 (stock 4 -> pro 128 = 1 MiB) */
    u8  dir_slots;          /* 2..64  (stock 2 -> pro 64  = 1 MiB) */
    u8  preserve_sync_close;/* Always 1: never defer FAT/dir flush past file close */
    u32 fat_block_bytes;    /* 8192 */
    u32 dir_block_bytes;    /* min(cluster_bytes, 16384) */
    u32 fat_pool_bytes;     /* exact 0x00E42580 requirement + 4B align */
    u32 dir_pool_bytes;     /* exact 0x00E42580 requirement */
    u32 total_pool_bytes;   /* 64-byte aligned total backing buffer size */
    u64 backing_pa;         /* 64-byte aligned SDRAM backing buffer address */
    u32 fw_cnt_table_addr;  /* 0x00E44AC4 (Slot 1) or 0x00F44AC4 (Slot 2) */
} ProFsCachePlan;

/*
 * Computes and validates a safe FAT+Dir cache expansion plan for SD Slot 0 or 1.
 * Returns 0 on success, negative error code on invalid parameters.
 */
i32 gfx_pro_fs_cache_plan_build(u8 slot_index,
                                u8 fat_slots,
                                u8 dir_slots,
                                u32 cluster_bytes,
                                u64 backing_pa,
                                u64 backing_cap_bytes,
                                ProFsCachePlan *out_plan);

/*
 * Applies a validated plan's {fat_slots, dir_slots} pair into a 2-byte target
 * cache-count table (in firmware RAM @ 0x00E44AC4 / 0x00F44AC4, or a host mock
 * buffer for verification). Preserves flush-on-close semantics 100% untouched.
 * Returns 0 on success, negative on invalid plan/pointer.
 */
i32 gfx_pro_fs_cache_apply_table(const ProFsCachePlan *plan, u8 out_cnt_pair[2]);

/* ============================================================================
 * 3. Stock MakerNote AF / Face / Eye Parser & Pro-Style Playback Overlay
 * ============================================================================ */

enum {
    PRO_PB_ELEM_FACE      = 1,
    PRO_PB_ELEM_LEFT_EYE  = 2,
    PRO_PB_ELEM_RIGHT_EYE = 3
};

typedef struct {
    u16 left;
    u16 top;
    u16 right;
    u16 bottom;
    u8  kind;      /* PRO_PB_ELEM_FACE / LEFT_EYE / RIGHT_EYE */
    u8  selected;  /* 1 if primary AF-selected face/eye */
    u16 reserved;
} ProPbFaceBox;

typedef struct {
    u8  valid;            /* 1 if EXIF/MakerNote parsed cleanly */
    u8  is_raf;           /* 1 if parsed from .RAF embedded preview JPEG */
    u8  orientation;      /* EXIF 0x0112 orientation (1..8, default 1) */
    u8  focus_mode;       /* 0x1021: 0=Auto, 1=Manual */
    u16 af_mode;          /* 0x1022: 0=No, 1=Single, 256=Zone, 512=Wide/Track */
    u16 img_w;            /* Full-res image width (e.g. 11648) */
    u16 img_h;            /* Full-res image height (e.g. 8736) */
    u8  has_focus_pixel;  /* 1 if 0x1023 FocusPixel present */
    u8  af_point_size;    /* 1..6 derived from 0x102D / af_mode (default 2) */
    u16 focus_x;          /* 0x1023 FocusPixel X in image coords */
    u16 focus_y;          /* 0x1023 FocusPixel Y in image coords */
    u32 focus_settings;   /* raw 0x102D FocusSettings */
    u8  face_count;       /* 0..PRO_PB_MAX_FACE_BOXES */
    u8  eye_count;        /* count of eye boxes inside boxes[] */
    u8  selected_idx;     /* 0xFF if none, else index into boxes[] */
    u8  reserved;
    ProPbFaceBox boxes[PRO_PB_MAX_FACE_BOXES];
} ProPbFocusMeta;

/* Playback display viewport + zoom/pan crop descriptor */
typedef struct {
    u32 fb_w;        /* OSD framebuffer width (1024 LCD or 1280 EVF) */
    u32 fb_h;        /* OSD framebuffer height (768 LCD or 960 EVF) */
    u32 fb_stride;   /* OSD stride in pixels (>= fb_w) */
    u32 vp_x;        /* Active image area top-left X on OSD (letterbox/pillarbox) */
    u32 vp_y;        /* Active image area top-left Y on OSD */
    u32 vp_w;        /* Active image area width on OSD */
    u32 vp_h;        /* Active image area height on OSD */
    u32 crop_x;      /* Displayed source-image crop X (0 for full frame) */
    u32 crop_y;      /* Displayed source-image crop Y (0 for full frame) */
    u32 crop_w;      /* Displayed source-image crop W (0 => full oriented img W) */
    u32 crop_h;      /* Displayed source-image crop H (0 => full oriented img H) */
    u8  display_mode;/* PRO_PB_FOCUS_OFF / AF_ONLY / AF_FACE_EYE */
    u8  af_color_green; /* 0 = PRO Red (default), 1 = Green */
    u8  show_badge;  /* 1 = draw subtle "AF" / "EYE" micro-label next to box */
    u8  reserved;
} ProPbViewport;

typedef struct {
    i32 x0;
    i32 y0;
    i32 x1;
    i32 y1;
    u8  visible;
    u8  kind;      /* 0=AF box, 1=Face, 2=Left Eye, 3=Right Eye */
    u8  selected;
    u8  reserved;
} ProPbOsdRect;

/*
 * Parses Stock MakerNote AF FocusPixel (0x1023) + FocusMode/AFMode/Settings
 * (0x1021/0x1022/0x102D) + Face/Eye boxes (0x4100/0x4103/0x4200/0x4201/0x4203/0x4282)
 * from either a .JPG file (FF D8) or a .RAF file ("FUJIFILMCCD-RAW ").
 * Completely bounds-checked and endian-safe against malformed/truncated inputs.
 * Returns 0 on success (meta->valid=1), negative error code if not a valid JPG/RAF/EXIF.
 */
i32 gfx_pro_play_parse_makernote_af(const u8 *file_bytes,
                                    u32 file_len,
                                    ProPbFocusMeta *out_meta);

/*
 * Projects a rectangle from raw image coordinates into OSD pixel coordinates,
 * accounting for EXIF orientation (1..8), zoom/pan crop, and OSD aspect viewport.
 * Returns 1 if any part intersects the viewport, 0 if clipped completely outside.
 */
i32 gfx_pro_play_project_rect(const ProPbFocusMeta *meta,
                              const ProPbViewport *vp,
                              i32 src_x0, i32 src_y0, i32 src_x1, i32 src_y1,
                              ProPbOsdRect *out_rect);

/*
 * Computes the recommended 1:1 zoom ROI crop window (centered on the selected
 * eye, active AF point, or face center) for pre-decoding into the 75 MiB ROI cache.
 * Coordinates are returned in raw (unrotated) full-res image pixels.
 */
void gfx_pro_play_compute_1to1_roi(const ProPbFocusMeta *meta,
                                   u32 roi_w, u32 roi_h,
                                   u32 *out_x, u32 *out_y);

/*
 * Renders the toggleable Pro-Style playback Focus Box + Face/Eye overlay onto
 * an XP4 ABGR8888 OSD framebuffer (byte0=A, byte1=B, byte2=G, byte3=R).
 * Returns the number of boxes drawn (0 if display_mode==OFF or invalid input).
 */
i32 gfx_pro_play_draw_focus_overlay(u32 *osd_abgr,
                                    const ProPbFocusMeta *meta,
                                    const ProPbViewport *vp,
                                    ProPbOsdRect *out_rects,
                                    u32 max_out_rects);

/* ============================================================================
 * 3b. Live GFX100S 2.13 Playback MakerNote EXIF Hook (0x011A8C74)
 * ============================================================================ */

#define PRO_PB_EXIF_TIFF_HOOK_ADDR   0x011A8C74u /* Universal JPG+RAF EXIF TIFF parser entry */
#define PRO_PB_EXIF_TIFF_ORIG_WORD   0xE92D4FF0u /* push {r4-r11, lr} */
#define PRO_PB_EXIF_TIFF_RESUME_ADDR 0x011A8C84u /* After 4-word prologue replay */
/* ABI-stable getter gfx_pro_native_menus_get_pb_focus_point() from pro_native_menus.h */

/* Direct TIFF EXIF+MakerNote parser (II*\0 / MM\0* buffer, bounds-checked). */
i32 gfx_pro_play_parse_exif_tiff(const u8 *tiff_buf,
                                 u32 tiff_len,
                                 ProPbFocusMeta *out_meta);

/* Builds an aspect-correct letterbox/pillarbox ProPbViewport for oriented photo inside (fb_w, fb_h). */
void gfx_pro_pb_compute_aspect_viewport(const ProPbFocusMeta *meta,
                                        u32 fb_w, u32 fb_h, u32 fb_stride,
                                        u8 display_mode,
                                        ProPbViewport *out_vp);

/* Live hook invoked from gfx_pro_tramp_exif_tiff_parse before stock 0x011A8C74 runs. */
void gfx_pro_pb_hook_exif_tiff(const u8 *tiff_buf, const void *exif_ctx);

/* Non-blocking ISR-safe seqlock read of latest live playback photo AF/Face/Eye metadata.
 * Returns 1 if a valid snapshot was copied into *out_meta, 0 if none or write in progress. */
i32 gfx_pro_pb_get_live_meta(ProPbFocusMeta *out_meta, u32 *out_gen);

/* Resets live playback metadata store (e.g. for unit tests or media change). */
void gfx_pro_pb_reset_live_meta(void);

/*
 * Verified GFX100S 2.13 playback screen ID state (disassembly + 4-core emu proven):
 *   - 0x01CBFB70 + 0x464 = 0x01CBFFD4 (u32, eUiLibDispID): written by 0x011663F0 during
 *     transitions, then CLEARED to 0 by 0x0212407C once the transition completes!
 *   - 0x01CC5B70 + 0x8B4 = 0x01CC6424 (u16, eLastScrNo): persistent screen ID written by
 *     0x02123F58 -> 0x01178894 (skipped for 0x050A UI_LIB_DISP_LAST_SCR).
 *     Live 4-core emu verified: REC = 0x0100, single-photo playback = 0x0300
 *     (UI_LIB_PLAY_START), PLAY BACK MENU = 0x0403 (UI_LIB_MENU_PLAY).
 * Enum names verified from 0x010793A4 in stock v2.13 RAM:
 *   0x0300 UI_LIB_PLAY_START           0x0309..0x030E MULTI / MICRO / DATE_MULTI
 *   0x0301 UI_LIB_PLAY_MODE            0x030F PLAY_FRAME_SEARCH / 0x0310 FACE_MARKING
 *   0x0302 UI_LIB_PLAY_DISP_MODE       0x0311 UI_LIB_ZOOM_MODE / 0x0312 ZOOM_STANDBY
 *   0x0305 UI_LIB_PLAY_INFO            0x0399..0x039B MULTI/MICRO/ZOOM RATING
 *   0x0306..0x0308 MOVIE_READ/PLAY/STOP
 *   0x0403 UI_LIB_MENU_PLAY            0x0506 UI_LIB_LCD_OFF (stale in real PLAY)
 *   0x0509 UI_LIB_CONT_SAVE (post-shot review / save)
 *   0x050A UI_LIB_DISP_LAST_SCR
 */
#define PRO_PB_UI_MODE_ADDR          0x01CBFC98u /* u8: 3=REC, 4=PLAY, 5=MENU */
#define PRO_PB_UI_MODE_PLAY          4u
#define PRO_PB_UILIB_DISP_ID_ADDR    0x01CBFFD4u
#define PRO_PB_LAST_SCR_NO_ADDR      0x01CC6424u
#define PRO_PB_UILIB_PLAY_START      0x0300u
#define PRO_PB_UILIB_PLAY_MODE       0x0301u
#define PRO_PB_UILIB_PLAY_DISP_MODE  0x0302u
#define PRO_PB_UILIB_PLAY_INFO       0x0305u
#define PRO_PB_UILIB_MOVIE_READ      0x0306u
#define PRO_PB_UILIB_MOVIE_PLAY      0x0307u
#define PRO_PB_UILIB_MOVIE_PLAY_STOP 0x0308u
#define PRO_PB_UILIB_MULTI_START     0x0309u
#define PRO_PB_UILIB_MULTI_MODE      0x030Au
#define PRO_PB_UILIB_MULTI_MICRO     0x030Bu
#define PRO_PB_UILIB_ZOOM_MODE       0x0311u
#define PRO_PB_UILIB_ZOOM_STANDBY    0x0312u
#define PRO_PB_UILIB_MULTI_RATING    0x0399u
#define PRO_PB_UILIB_MICRO_RATING    0x039Au
#define PRO_PB_UILIB_ZOOM_RATING     0x039Bu
#define PRO_PB_UILIB_MENU_PLAY       0x0403u
#define PRO_PB_UILIB_LCD_OFF         0x0506u
#define PRO_PB_UILIB_CONT_SAVE       0x0509u
#define PRO_PB_UILIB_DISP_LAST_SCR   0x050Au

static inline u32 gfx_pro_pb_resolve_screen_id(u32 disp_id, u32 last_scr_no) {
    /* Prefer live transient disp_id when transitioning to a concrete screen;
     * fall back to persistent eLastScrNo once 0x0212407C clears disp_id to 0 (or 0x050A). */
    return (disp_id != 0u && disp_id != PRO_PB_UILIB_DISP_LAST_SCR) ? disp_id : last_scr_no;
}

static inline u32 gfx_pro_pb_is_single_photo_unzoomed_id(u32 disp_id) {
    return (disp_id == PRO_PB_UILIB_PLAY_START     ||
            disp_id == PRO_PB_UILIB_PLAY_MODE      ||
            disp_id == PRO_PB_UILIB_PLAY_DISP_MODE ||
            disp_id == PRO_PB_UILIB_PLAY_INFO      ||
            disp_id == PRO_PB_UILIB_LCD_OFF        ||
            disp_id == PRO_PB_UILIB_CONT_SAVE) ? 1u : 0u;
}

/* Returns 1 ONLY when active screen ID (eUiLibDispID @ 0x01CBFFD4, falling back to
 * persistent eLastScrNo @ 0x01CC6424 u16) is unzoomed single-photo playback
 * (0x300/0x301/0x302/0x305, plus 0x506/0x509 observed on real GFX100S 2.13 silicon
 * when ui_mode == 4 PLAY); returns 0 on 1:1 zoom, 9/100-grid/micro/date multi-frame,
 * .MOV video read/play/stop, PLAY BACK MENU (0x403), REC (0x100), etc. */
u32 gfx_pro_pb_is_single_photo_unzoomed(void);

#if defined(__arm__)
/* Naked ARMv7 VFPv4-D16 (integer-only) prologue trampoline for 0x011A8C74 -> 0x011A8C84 */
void gfx_pro_tramp_exif_tiff_parse(void);
#endif

/* ============================================================================
 * 4. 768 MiB Upper-SDRAM Async N-Frame Playback Cache Engine
 * ============================================================================ */

enum {
    PRO_PB_JOB_NONE   = 0,
    PRO_PB_JOB_SCREEN = 1, /* Decode + RESZ to 1280x960 4:2:2 screen ring */
    PRO_PB_JOB_ROI    = 2, /* HW JDEC crop 1:1 AF/Eye ROI to 1280x960 4:2:2 */
    PRO_PB_JOB_STREAM = 3  /* Read raw compressed JPG/RAF stream into 32 MiB slot */
};

typedef struct {
    u64 key;        /* ((u64)slot_id << 32) | dcf_id */
    u64 buf_pa;     /* 64-byte aligned upper-SDRAM buffer address */
    u32 seq;        /* Seqlock: even=stable, odd=writer active */
    u32 lru_tick;
    u32 data_bytes; /* Valid payload size (screen/ROI bytes or stream bytes) */
    u16 width;
    u16 height;
    u16 roi_x;      /* For ROI slots: top-left X in source image */
    u16 roi_y;      /* For ROI slots: top-left Y in source image */
    u8  valid;
    u8  has_meta;
    u8  slot_id;
    u8  in_flight;  /* 1 while reserved for async JDEC/SD DMA; never returned as HIT */
    ProPbFocusMeta meta;
} ProPbCacheEntry;

typedef struct {
    u8  kind;      /* PRO_PB_JOB_* */
    u8  slot_id;
    u16 reserved;
    u32 dcf_id;
    u32 entry_idx;
    u64 dst_pa;
    u32 dst_cap;
} ProPbPrefetchJob;

typedef struct {
    u32 magic;
    u32 lru_clock;
    u32 cur_slot_id;
    u32 cur_dcf_id;
    u32 min_dcf_id;
    u32 max_dcf_id;
    volatile u32 input_epoch;
    volatile u32 yield_requested;
    volatile u32 lock_word; /* Bounded CAS spinlock protecting ht[] / lru_clock / in_flight */

    /* Telemetry counters */
    u32 screen_hits;
    u32 screen_misses;
    u32 roi_hits;
    u32 roi_misses;
    u32 stream_hits;
    u32 stream_misses;
    u32 worker_yields;

    /* Tombstone counters for amortized O(1) hash compaction */
    u16 screen_tombs;
    u16 roi_tombs;
    u16 stream_tombs;
    u16 pad_tomb;

    /* Hash indices: 0xFFFF = empty, 0xFFFE = tombstone */
    u16 screen_hash[PRO_PB_SCREEN_HASH_SIZE];
    u16 roi_hash[PRO_PB_ROI_HASH_SIZE];
    u16 stream_hash[PRO_PB_STREAM_HASH_SIZE];

    ProPbCacheEntry screen[PRO_PB_SCREEN_SLOTS];
    ProPbCacheEntry roi[PRO_PB_ROI_SLOTS];
    ProPbCacheEntry stream[PRO_PB_STREAM_SLOTS];
} ProPlaybackCache;

#define PRO_PB_CACHE_MAGIC 0x43425047u /* 'GPBC' */

void gfx_pro_pb_cache_init(ProPlaybackCache *c);

/* Called from TSK_UI / TSK_PLAYCONT on every dial/key click: signals worker to yield sem #9 */
void gfx_pro_pb_signal_user_input(ProPlaybackCache *c,
                                  u8 slot_id,
                                  u32 cur_dcf_id,
                                  u32 min_dcf_id,
                                  u32 max_dcf_id);

/* Cooperative check called by background prefetch worker before acquiring HW JDEC sem #9 */
i32 gfx_pro_pb_worker_should_yield(ProPlaybackCache *c, u32 started_epoch);

/* O(1) lock-free seqlock lookups (return entry index >= 0 on HIT, -1 on MISS) */
i32 gfx_pro_pb_lookup_screen(ProPlaybackCache *c, u8 slot_id, u32 dcf_id, ProPbCacheEntry *out_snap);
i32 gfx_pro_pb_lookup_roi(ProPlaybackCache *c, u8 slot_id, u32 dcf_id, ProPbCacheEntry *out_snap);
i32 gfx_pro_pb_lookup_stream(ProPlaybackCache *c, u8 slot_id, u32 dcf_id, ProPbCacheEntry *out_snap);

/* O(1) amortized insert/update (evicts LRU entry when full; seqlock-protected) */
i32 gfx_pro_pb_commit_screen(ProPlaybackCache *c, u8 slot_id, u32 dcf_id,
                             u16 w, u16 h, u32 bytes, const ProPbFocusMeta *meta);
i32 gfx_pro_pb_commit_roi(ProPlaybackCache *c, u8 slot_id, u32 dcf_id,
                          u16 w, u16 h, u16 roi_x, u16 roi_y, u32 bytes, const ProPbFocusMeta *meta);
i32 gfx_pro_pb_commit_stream(ProPlaybackCache *c, u8 slot_id, u32 dcf_id,
                             u32 bytes, const ProPbFocusMeta *meta);

/* Selects the next highest-priority async prefetch work item around cur_dcf_id
 * and atomically reserves/evicts its target entry_idx before returning dst_pa. */
i32 gfx_pro_pb_next_prefetch_job(ProPlaybackCache *c, ProPbPrefetchJob *out_job);

/* Releases a reserved prefetch slot cleanly if the worker yields/aborts before commit. */
void gfx_pro_pb_abort_prefetch_job(ProPlaybackCache *c, const ProPbPrefetchJob *job);

/* Adaptive UI_REPEAT_PLAY interval (ms): 16ms / 33ms on RAM hit, 100ms stock on miss */
u32 gfx_pro_pb_recommend_repeat_ms(ProPlaybackCache *c);

#endif /* GFX100S_PRO_PLAYBACK_FS_ACCEL_H */
