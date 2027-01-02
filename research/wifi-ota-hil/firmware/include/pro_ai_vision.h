/*
 * GFX100S v2.13 Milestone 2 AI Vision Pipeline & Local Post-Shot Blur Fuse
 * (`pro_ai_vision.h`)
 *
 * Strictly freestanding ARMv7-A VFPv4-D16 pure-integer C:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math
 *   - ZERO libc / *UND*, ZERO 64-bit EABI division, ZERO heap / malloc
 *   - ZERO internal NOR writes, ZERO stock BKUP NVRAM writes
 *
 * Verified GFX100S v2.13 Hardware Facts:
 *   - LCDC1 MMIO @ 0xFFFA9000:
 *       +0x008: LAYER_EN (bit 4 = Video ON, bit 12 = OSD ON)
 *       +0x164: VID_ADDR_HI (34-bit PA high word; 0 = identity-mapped low SDRAM)
 *       +0x168: VID_ADDR_LO (32-bit PA low word)
 *       +0x16C: VID_PITCH   ((reg & 0xFFF) * 8 = stride in bytes)
 *       +0x170: VID_SRC_SIZE ((vid_h << 16) | vid_w)
 *   - XP4 Native Video Format: packed YYCbCr422 ([Y0, Y1, Cb, Cr], 4 bytes per 2 px)
 *   - Permanent NOLOAD RW Scratch Window (`0x04B00000..0x04B0FFFF`, 64 KiB inside
 *     verified-free tail of `0x04930000..0x04B30000`, strictly disjoint from
 *     `.pro_fsim_lut_buf` @ `0x00880000..0x0088FFFF` and `ProV34Runtime` end `0x04ABF53F`;
 *     survives Slot A <-> Slot B hot-swaps!):
 *       0x04B00000..0x04B007FF ( 2 KiB): ProAiSharedState ('GXAI')
 *       0x04B00800..0x04B07FFF (30 KiB): PRO_AI_JPEG_BUF (320x240 baseline JPEG)
 *       0x04B08000..0x04B0FFFF (32 KiB): ProAiHudOverlay (4-bit indexed Chinese HUD)
 */

#ifndef GFX100S_PRO_AI_VISION_H
#define GFX100S_PRO_AI_VISION_H

#include <stdint.h>
#include "pro_media_busy.h"
#include "pro_v47_pro_stills.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Permanent Fixed-VA Layout inside 0x04B00000..0x04B0FFFF (64 KiB)
 * ============================================================================ */

#define PRO_AI_SHARED_ADDR          0x04B00000u /*  2 KiB: ProAiSharedState */
#define PRO_AI_JPEG_BUF_ADDR        0x04B00800u /* 30 KiB: Baseline JPEG output */
#define PRO_AI_JPEG_BUF_CAP         30720u      /* 0x7800 bytes */
#define PRO_AI_HUD_OVERLAY_ADDR     0x04B08000u /* 32 KiB: ProAiHudOverlay */
#define PRO_AI_HUD_PIX_CAP          31744u      /* Up to 63,488 4-bit px (e.g. 640x96 = 61,440 px) */

/* v0.4.25 Cold-Boot SDRAM Zeroing + ABI-Size Guard (HYB2-zeroed 0x00860000..0x0089FFFF,
 * 1,848 B clear past ProM1SharedState end 0x0089B8B8; preserved across A/B hotswaps;
 * strictly disjoint from 0x0089BFF8 [P1HdrCache] & 0x0089BFFC [V34Runtime]!) */
#define PRO_COLD_BOOT_AI_OVL_GATE_ADDR  0x0089BFF0u /* u32: 0=cold, 1=initing, 2=ready */
#define PRO_COLD_BOOT_AI_ABI_SZ_ADDR    0x0089BFF4u /* u32: sizeof(ProAiSharedState)   */

#define PRO_AI_STATE_MAGIC          0x49415847u /* 'GXAI' */
#define PRO_AI_HUD_MAGIC            0x44485847u /* 'GXHD' */

/* Target JPEG preview resolution (native 4:3 GFX aspect, 20x15 = 300 MCUs) */
#define PRO_AI_JPEG_W               320u
#define PRO_AI_JPEG_H               240u

/* Verified GFX100S v2.13 Hardware Addresses */
#define PRO_AI_FW_LCDC1_BASE        0xFFFA9000u
#define PRO_AI_FW_AF_STATUS_ADDR    0x01CC1CF5u /* u8: 0=NONE, 1=SEARCH, 2=LOCK */
#define PRO_AI_FW_IS_MF_MODE_ADDR   0x01C97F22u /* u8 eFocusMode @ 0x0102DC28: 0=MF, 1..4=AF-S, 5..9=AF-C */
#define PRO_AI_FW_BKUP_QUALITY_ADDR 0x01C736A9u /* u8 bQuality @ 0x0106A368: {2,3,4,6}=RAW, {0,1,5}=JPEG-only */
#define PRO_AI_FW_DOTLCD_SS_S32     0x01C74114u /* s32 $BACKUP+0xD78 wDotlcd_ShutterSpeed_Output (<0 => -cs) */
/* R2-P0-1: Dead 0x0186DA30/0x0186DC80 replaced by gfx_pro_is_media_write_busy() in pro_media_busy.h! */
#define PRO_AI_EVT_KEY_EYE_SENSOR   0x002Cu     /* Verified EVF eye sensor event */

/* AI Request Kinds */
enum {
    PRO_AI_REQ_NONE      = 0u,
    PRO_AI_REQ_FAST      = 1u, /* Fast Line (gemini-3.5-flash-lite): Eye / 0.3s steady pre-trigger */
    PRO_AI_REQ_DEEP_LIVE = 2u, /* Deep Line (gemini-4-helium): Fn3 short-press in Still C1 Live View */
    PRO_AI_REQ_DEEP_PLAY = 3u  /* Deep Line (gemini-4-helium): Fn3 short-press in Playback review */
};

/* Scene IDs returned by VM AI Brain */
enum {
    PRO_AI_SCENE_UNKNOWN   = 0u,
    PRO_AI_SCENE_LANDSCAPE = 1u, /* 风光 */
    PRO_AI_SCENE_ARCH      = 2u, /* 建筑 */
    PRO_AI_SCENE_STREET    = 3u, /* 人文 */
    PRO_AI_SCENE_PORTRAIT  = 4u, /* 人像 */
    PRO_AI_SCENE_NIGHT     = 5u, /* 夜景/弱光 */
    PRO_AI_SCENE_PLAYBACK  = 6u  /* 回放精审 */
};

/* Grabber / Encoder diagnostic error codes */
enum {
    PRO_AI_ERR_OK           = 0u,
    PRO_AI_ERR_NO_VIDEO     = 1u, /* LCDC1 video layer bit 4 off or not yet captured */
    PRO_AI_ERR_UPPER_PA     = 2u, /* vid_addr_hi != 0 (34-bit upper SDRAM PA) */
    PRO_AI_ERR_BAD_SPAN     = 3u, /* Invalid address / dims / stride */
    PRO_AI_ERR_JPEG_OVF     = 4u, /* JPEG output exceeded buffer cap */
    PRO_AI_ERR_HUD_BAD_HDR  = 5u, /* Corrupt HUD overlay header */
    PRO_AI_ERR_HUD_BAD_RLE  = 6u  /* Corrupt/overflow HUD RLE payload */
};

/* Local Post-Shot Blur Fuse reason codes */
enum {
    PRO_AI_BLUR_NONE        = 0u,
    PRO_AI_BLUR_IBIS_RAIL   = 1u, /* IBIS slammed >=560/639 rail during S2 */
    PRO_AI_BLUR_IBIS_JERK   = 2u, /* High-velocity jerk (>=180) during S2 */
    PRO_AI_BLUR_SOFT_FRAME  = 3u  /* Post-shot sharpness severely dropped vs pre-shot */
};

/* 0 ms Offline Pure-RAW ETTR ("Expose To The Right") & Highlight-Clip Advisor */
enum {
    PRO_AI_ETTR_OK        = 0u, /* Exposure inside golden RAW headroom (silent) */
    PRO_AI_ETTR_CLIP_WARN = 1u, /* Highlight clipping >= 3% (Y >= 242) -> dial -EV */
    PRO_AI_ETTR_PLUS_ROOM = 2u  /* Highlight headroom (p98 <= 184, 0% clip, dark shadows) -> +EV */
};

/* Overlay mode flags (8-bit field in 88-byte ProAiHudWireHdr — zero wire bloat!) */
#define PRO_AI_HUD_FLAG_ALLOW_LIVE  (1u << 0) /* Draw in ui_mode == 3 (REC Live View) */
#define PRO_AI_HUD_FLAG_ALLOW_PLAY  (1u << 1) /* Draw in ui_mode == 4 (Playback) */
#define PRO_AI_HUD_FLAG_URGENT      (1u << 2) /* High-priority alert */
#define PRO_AI_HUD_FLAG_AUTO_ARM    (1u << 3) /* v0.4.8: Explicit Fn3 Live View AI Director directive! */
#define PRO_AI_HUD_ACT_SHIFT        4u        /* bits 4..6 = PRO_AI_ACT_* (0..7) */
#define PRO_AI_HUD_ACT_MASK         0x70u
#define PRO_AI_HUD_FLAG_IS_BOOST    (1u << 7) /* v0.4.8: Enable fail-closed Static IS MODE BOOST */

/* v0.4.8 C1 One-Touch AI Director capture-mode actions (100% RAM-only, 0 BKUP writes!) */
enum {
    PRO_AI_ACT_SINGLE    = 0u, /* Disarm multi-frame stack -> clean single-shot 16-bit Pure RAW */
    PRO_AI_ACT_SW_DGO    = 1u, /* Arm 16-bit/14-bit Handheld-Aligned SW-DGO (2 shots -> 1 RAF) */
    PRO_AI_ACT_HH_IS_4F  = 2u, /* Arm 4-Frame Handheld-Aligned Multi-RAW IS Stack (+2EV IS+NR) */
    PRO_AI_ACT_LIVE_GND4 = 3u, /* Arm Pure-RAW Live GND4 SOFT (horizon sky attenuation) */
    PRO_AI_ACT_LIVE_ND4  = 4u  /* Arm 4-Frame Handheld-Aligned Live ND4 (water/clouds) */
};

/* Timing & Threshold Constants */
#define PRO_AI_FAST_COOLDOWN_TICKS    400u  /* 4.0 s cooldown for explicit EVF eye-sensor Fast triggers */
#define PRO_AI_FAST_AUTO_COOLDOWN_TKS 1200u /* 12.0 s cooldown for auto-steady Fast triggers (saves batt/API) */
#define PRO_AI_FAST_MIN_SHARPNESS     25u   /* Reject lens-cap / desk / featureless blur frames */
#define PRO_AI_FAST_MIN_CONTRAST      28u   /* Reject flat covered-lens frames */
#define PRO_AI_FAST_MAX_PITCH_DDEG    380   /* Reject +/-38.0 deg carrying / desk-pointed camera */
#define PRO_AI_FAST_MAX_ROLL_DDEG     320   /* Reject +/-32.0 deg sideways carrying camera */
#define PRO_AI_STEADY_HOLD_TICKS      30u   /* 0.30 s steady-after-pan before auto Fast trigger */
#define PRO_AI_DHASH_MIN_DIFF         6u    /* >= 6/64 bits changed to trigger auto Fast line */
#define PRO_AI_BLUR_HOLD_TICKS        600u  /* 6.0 s sticky [RETRY] alert duration */
#define PRO_AI_POST_SHOT_DELAY_TKS    35u   /* 0.35 s after S2 to evaluate post-shot sharpness */

/* ============================================================================
 * 2. Wire & Shared-RAM Structs
 * ============================================================================ */

/* Captured read-only snapshot of LCDC1 Video Plane (published inside LCDC1 ISR) */
typedef struct {
    uint32_t seq;             /* Seqlock: odd=updating, even=stable */
    uint32_t layer_en;        /* LCDC1 +0x008 */
    uint32_t vid_addr_hi;     /* LCDC1 +0x164 */
    uint32_t vid_addr_lo;     /* LCDC1 +0x168 */
    uint32_t vid_pitch_bytes; /* (LCDC1 +0x16C & 0xFFF) * 8 */
    uint16_t vid_w;           /* LCDC1 +0x170 lo16 */
    uint16_t vid_h;           /* LCDC1 +0x170 hi16 */
    uint16_t osd_w;
    uint16_t osd_h;
    uint8_t  ui_mode;
    uint8_t  sys_mode;
    uint8_t  stock_menu;
    uint8_t  vid_active;      /* 1 if (layer_en & 0x10) != 0 */
} ProAiVideoSnap;

/* Pure-integer metrics computed from a live YYCbCr422 frame */
typedef struct {
    uint32_t sharpness;       /* Center-region Tenengrad edge energy (0..10000) */
    uint64_t dhash64;         /* 8x8 perceptual difference hash */
    uint8_t  luma_mean;       /* Mean luminance 0..255 */
    uint8_t  shadow_clip_pct; /* % pixels with Y <= 18 */
    uint8_t  hl_clip_pct;     /* % pixels with Y >= 242 */
    uint8_t  contrast_span;   /* P95-like spread proxy (0..255) */
    uint8_t  luma_p98;        /* 98th-percentile highlight brightness (0..255) */
    uint8_t  ettr_state;      /* PRO_AI_ETTR_* (0=OK, 1=CLIP!, 2=+EV) */
    uint8_t  top_luma;        /* Mean Y of top third (sky zone, 0..255) */
    uint8_t  bot_luma;        /* Mean Y of bottom third (ground zone, 0..255) */
    uint8_t  hist16[16];      /* 16-bin luminance histogram (0..100% per bin) */
} ProAiFrameMetrics;

/* Compact RLE Header transmitted over GXO1 v3 (88 bytes, encrypted + EtM) */
typedef struct {
    uint32_t magic;           /* 'GXHD' (PRO_AI_HUD_MAGIC) */
    uint16_t width;           /* 16..640 (must be even) */
    uint16_t height;          /* 16..112 */
    uint16_t pos_x;           /* Target X on 1024x768 OSD */
    uint16_t pos_y;           /* Target Y on 1024x768 OSD */
    uint16_t ttl_10ms;        /* Auto-hide TTL in 10ms ticks (e.g. 600 = 6.0 s) */
    uint8_t  scene_id;        /* PRO_AI_SCENE_* */
    uint8_t  mode_flags;      /* PRO_AI_HUD_FLAG_* */
    uint32_t seq;             /* Monotonic overlay sequence ID from VM */
    uint32_t rle_bytes;       /* Byte length of compressed RLE stream following header */
    uint32_t palette[16];     /* 16 ABGR8888 colors (index 0 = transparent) */
} ProAiHudWireHdr;

_Static_assert(sizeof(ProAiHudWireHdr) == 88u, "ProAiHudWireHdr must be 88 bytes");

/* Decoded 4-bit indexed Chinese HUD Overlay @ 0x04B08000 (32 KiB) */
#define PRO_AI_GUIDE_MAGIC          0x31475847u /* 'GXG1' optional composition-guide trailer */
#define PRO_AI_GUIDE_MAX            4u

enum {
    PRO_AI_GUIDE_NONE      = 0u,
    PRO_AI_GUIDE_LINE      = 1u, /* Dashed line (x0,y0) -> (x1,y1) inside safe viewport */
    PRO_AI_GUIDE_CROSSHAIR = 2u, /* Target crosshair at (x0,y0), half-radius x1 (12..40) */
    PRO_AI_GUIDE_BOX       = 3u  /* Dashed target frame (x0,y0)..(x1,y1) inside safe viewport */
};

/* Safe composition guide viewport on 1024x768 OSD (0 overlap with Row1/Row2/Blur/AI Card y=134..207/AREA!) */
#define PRO_AI_GUIDE_SAFE_X0        120u
#define PRO_AI_GUIDE_SAFE_X1        888u
#define PRO_AI_GUIDE_SAFE_Y0        216u
#define PRO_AI_GUIDE_SAFE_Y1        540u

typedef struct {
    uint8_t  kind;     /* PRO_AI_GUIDE_* */
    uint8_t  color_id; /* 0=cyan, 1=amber, 2=green, 3=white, 4=red(clutter warn) */
    uint8_t  style;    /* 0=dashed (default), 1=dotted, 2=corner-warn-box */
    uint8_t  pad;
    uint16_t x0;
    uint16_t y0;
    uint16_t x1;
    uint16_t y1;
} ProAiGuidePrim;

_Static_assert(sizeof(ProAiGuidePrim) == 12u, "ProAiGuidePrim must be 12 bytes");

typedef struct {
    uint32_t       magic;                 /* PRO_AI_GUIDE_MAGIC ('GXG1') when active */
    uint8_t        count;                 /* 0..PRO_AI_GUIDE_MAX */
    uint8_t        flags;                 /* Reserved */
    uint16_t       pad;
    ProAiGuidePrim prims[PRO_AI_GUIDE_MAX];
} ProAiGuideSet;

_Static_assert(sizeof(ProAiGuideSet) == 56u, "ProAiGuideSet must be 56 bytes");

typedef struct {
    uint32_t magic;           /* 'GXHD' */
    uint32_t seq_lock;        /* Seqlock: odd=decoding, even=ready */
    uint32_t overlay_seq;     /* VM overlay sequence ID */
    uint32_t expire_tick;     /* 10ms RTOS tick when overlay auto-hides */
    uint16_t width;           /* Even, <= 640 */
    uint16_t height;          /* <= 112 */
    uint16_t pos_x;
    uint16_t pos_y;
    uint8_t  active;          /* 1 = decoded and ready to draw */
    uint8_t  scene_id;
    uint8_t  mode_flags;
    uint8_t  pad;
    uint32_t palette[16];     /* ABGR8888 palette (index 0 = transparent) */
    uint8_t  pixels[PRO_AI_HUD_PIX_CAP]; /* 2 pixels per byte: lo4=even x, hi4=odd x */
    /* v0.4.24: Optional composition guides appended strictly at tail (0 ABI shift!) */
    ProAiGuideSet guides;
} ProAiHudOverlay;

_Static_assert(sizeof(ProAiHudOverlay) <= 32768u, "ProAiHudOverlay must fit 32 KiB");

/* v0.4.8 Handheld-Aligned Multi-Frame Pure-RAW Stack (MF-IS / Handheld Live ND) State */
typedef struct {
    uint32_t stacks_completed;  /* Total completed aligned multi-frame stacks */
    uint32_t frames_kept_total; /* Cumulative accepted & aligned frames */
    uint32_t frames_rej_total;  /* Cumulative auto-rejected shaken/blur frames */
    int16_t  last_dx;           /* Last accepted frame Bayer-even X shift (-32..+32) */
    int16_t  last_dy;           /* Last accepted frame Bayer-even Y shift (-32..+32) */
    uint8_t  active;            /* 1 while a multi-frame handheld stack is armed/in progress */
    uint8_t  target_frames;     /* Target burst frame count (2..64) */
    uint8_t  cur_done;          /* Frames captured so far in current burst */
    uint8_t  cur_kept;          /* Clean frames kept in current burst */
    uint8_t  cur_rejected;      /* Shaken frames auto-rejected in current burst */
    uint8_t  last_kept;         /* Clean frames kept in last completed stack */
    uint8_t  last_rejected;     /* Shaken frames auto-rejected in last completed stack */
    uint8_t  last_reject_reason;/* 0=none, 1=IBIS_RAIL, 2=IBIS_VEL, 3=IBIS_ROLL, 4=SAD_BLUR */
    int16_t  ref_roll_ddeg;     /* Anchor Frame 0 roll angle (0.1 deg) */
    uint8_t  last_is_16b;       /* 1 if last stack was 16-bit RAW */
    uint8_t  pad_mfis;
} ProMfisState;

/* v0.4.11 State: Anti-Ghost/Micro-Rotation + Live ETTR Zebra + Offline Director + Playback Sharpness */
#define PRO_AI_ZEBRA_THRESH             246u  /* >=96.5% luminance -> diagonal magenta ETTR zebra */
#define PRO_AI_OFFLINE_BANNER_TICKS     450u  /* 4.5 s offline director confirmation pill */
#define PRO_AI_OFFLINE_TIMEOUT_TICKS    650u  /* v0.4.23 Block 4: 6.5 s cloud timeout (covers Deep p95!) */
#define PRO_AI_STACK_TOAST_TICKS        500u  /* v0.4.23: 5.0 s post-completion HH/DGO toast on Row 2 */
#define PRO_AI_UX_TOAST_SHORT_TICKS     180u  /* 1.8 s brief UX status toast (STALE/CANCELLED/HH:OFF) */
#define PRO_AI_UX_TOAST_ERR_TICKS       250u  /* 2.5 s error/offline UX status toast */
#define PRO_AI_UX_QUEUE_MAX_TICKS       200u  /* 2.0 s max queue wait before dropping stale queued req */
#define PRO_AI_UX_STALE_DHASH_DROP      18u   /* >= 18/64 Hamming drift on arrival -> drop + AI STALE */
#define PRO_AI_UX_AUTOARM_DHASH_MAX     12u   /* <= 12/64 Hamming required to allow auto-arm HH/DGO */
#define PRO_AI_UX_AUTOARM_PITCH_MAX     80    /* <= 8.0 deg |dpitch| required to allow auto-arm */
#define PRO_AI_UX_STALE_FOCAL_DROP      80u   /* >= 8.0 mm focal change -> drop stale reply */
#define PRO_AI_UX_DISP_PAN_DISMISS      20u   /* >= 20/64 sustained pan while displayed -> auto-dismiss */
#define PRO_AI_UX_DISP_MOVED_MARK       12u   /* >= 12/64 drift while displayed -> badge shows MOVED */
#define PRO_AI_UX_DEEP_SUPPRESS_TICKS   2000u /* 20.0 s suppress Auto-Fast after manual Fn3 Deep */

enum {
    PRO_AI_UX_IDLE     = 0u,
    PRO_AI_UX_INFLIGHT = 1u,
    PRO_AI_UX_RESULT   = 2u,
    PRO_AI_UX_TOAST    = 3u
};

enum {
    PRO_AI_TOAST_NONE      = 0u,
    PRO_AI_TOAST_OFFLINE   = 1u, /* AI OFFLINE (NO WF) */
    PRO_AI_TOAST_STALE     = 2u, /* AI STALE (MOVED) */
    PRO_AI_TOAST_CANCELLED = 3u, /* AI CANCELLED */
    PRO_AI_TOAST_TIMEOUT   = 4u, /* AI TIMEOUT */
    PRO_AI_TOAST_GRAB_ERR  = 5u, /* AI GRAB ERR */
    PRO_AI_TOAST_HH_OFF    = 6u, /* HH:OFF */
    PRO_AI_TOAST_DGO_OFF   = 7u, /* DGO:OFF */
    PRO_AI_TOAST_GND_OFF   = 8u, /* GND:OFF */
    PRO_AI_TOAST_HUD_AUTO  = 9u, /* HUD:AUTO */
    PRO_AI_TOAST_HUD_ON    = 10u,/* HUD:ALWAYS */
    PRO_AI_TOAST_HUD_OFF   = 11u,/* HUD:OFF */
    PRO_AI_TOAST_HDR_OFF   = 12u /* HDR:OFF */
};

/* Gate 5: Read-Only On-Camera Self-Check Watchdog Anomaly Bitmask (0x01..0x80) */
#define PRO_SC_ANOM_ZOOM_DOF_DESYNC    (1u << 0) /* 0x01 */
#define PRO_SC_ANOM_BOOST_PROMISE_MISS (1u << 1) /* 0x02 */
#define PRO_SC_ANOM_DGO_CLAMP_MISMATCH (1u << 2) /* 0x04 */
#define PRO_SC_ANOM_BURST_FIRE_NO_SHOT (1u << 3) /* 0x08 */
#define PRO_SC_ANOM_HUD_STALL_IN_LV    (1u << 4) /* 0x10 */
#define PRO_SC_ANOM_AI_SILENT_DROP     (1u << 5) /* 0x20 */
#define PRO_SC_ANOM_AI_STALE_APPLY     (1u << 6) /* 0x40 */
#define PRO_SC_ANOM_STACK_OR_GUARD     (1u << 7) /* 0x80 */

typedef struct {
    uint64_t cap_dhash64;       /* Scene fingerprint dHash64 at Fn3 / grab */
    uint32_t arm_tick;          /* 10ms tick when Fn3 / AI request armed */
    uint32_t grab_tick;         /* 10ms tick when JPEG grabbed */
    uint32_t cap_shots;         /* shots_checked at arm / grab */
    uint32_t cap_pb_gen;        /* Playback meta_gen at arm / grab */
    uint32_t toast_expire_tick; /* 10ms tick when local toast auto-clears */
    uint32_t deep_suppress_until;/* Suppress Auto-Fast until this tick after Fn3 Deep */
    uint16_t active_req_id;     /* 12-bit monotonic request ID (1..4095) */
    uint16_t disp_req_id;       /* req_id of currently displayed cloud overlay */
    uint16_t cap_focal_x10;     /* Focal length (mm * 10) at arm / grab */
    int16_t  cap_pitch_ddeg;    /* Pitch (0.1 deg) at arm / grab */
    int16_t  cap_roll_ddeg;     /* Roll (0.1 deg) at arm / grab */
    uint8_t  ux_phase;          /* PRO_AI_UX_* */
    uint8_t  active_req_kind;   /* PRO_AI_REQ_* of active inflight request */
    uint8_t  disp_req_kind;     /* PRO_AI_REQ_* of displayed overlay */
    uint8_t  cap_ui_mode;       /* ui_mode at arm / grab */
    uint8_t  toast_code;        /* PRO_AI_TOAST_* */
    uint8_t  disp_moved;        /* 1 if displayed card drifted >= 12 Hamming */
    uint8_t  pan_drift_ticks;   /* Consecutive ticks with dHash >= 20 */
    uint8_t  pb_reviewed_cnt;   /* Photos reviewed in current Playback session (P1-4 BEST guard) */
    uint8_t  disp_is_stale_warn;/* 1 if age/drift warning active */
    uint8_t  pad[3];
} ProV424AiUxState;

/* Gate 5: Strictly Read-Only Self-Check Watchdog state (appended at tail -> 0 ABI shift!) */
typedef struct {
    uint32_t anomalies;          /* Active/latched anomaly bitmask (PRO_SC_ANOM_*) */
    uint16_t counts[8];          /* Per-bit detection counter (bits 0..7) */
    uint32_t hud_render_cnt;     /* Incremented by LCDC1 HUD render hook */
    uint32_t last_hud_render_cnt;/* Baseline for 10 s HUD_STALL_IN_LV check */
    uint32_t lv_stall_ticks;     /* Consecutive ticks in active LV with 0 HUD renders */
    uint32_t prev_zoom_idx;      /* Last observed bis_zoom_idx (0x0181272C) */
    uint16_t prev_focal_x10;     /* Last observed v47_dof.focal_mm_x10 */
    uint16_t zoom_desync_ticks;  /* Ticks zoom changed >=5 steps while focal changed <15 */
    uint32_t prev_burst_aborts;  /* Baseline for BURST_FIRE_NO_SHOT check */
    uint32_t prev_guard_rejects; /* Baseline for STACK_OR_GUARD check */
    uint8_t  boost_seen_active;  /* 1 once bis_active_prof hit boost during S1 window */
    uint8_t  boost_s1_ticks;     /* Ticks boost enabled + S1 active without profile match */
    uint8_t  pad[2];
} ProSelfCheckState;

enum {
    PRO_AI_PB_SHARP_NONE   = 0u,
    PRO_AI_PB_SHARP_EYE    = 1u,
    PRO_AI_PB_SHARP_AF     = 2u,
    PRO_AI_PB_SHARP_CENTER = 3u
};

enum {
    PRO_AI_STACK_TOAST_NONE = 0u,
    PRO_AI_STACK_TOAST_HH   = 1u,
    PRO_AI_STACK_TOAST_DGO  = 2u,
    PRO_AI_STACK_TOAST_HDR  = 3u  /* v0.4.24: AE-BKT 16-bit Handheld HDR RAW completion toast */
};

/* v0.4.24 Shared Feature State (appended strictly at tail of ProAiSharedState -> 0 ABI shift!) */
#define PRO_AI_PB_CULL_RING_CAP     32u

/* UX-2 P1-1: 3-state Fn2 A-B Focus DOF machine (packed in existing uint8_t active -> 0 ABI shift!) */
enum {
    PRO_V424_AB_DOF_IDLE   = 0u, /* Inactive */
    PRO_V424_AB_DOF_LIVE_B = 1u, /* Press 1: Point A locked, live Point B preview */
    PRO_V424_AB_DOF_FROZEN = 2u  /* Press 2: Point A & B locked/frozen for dialing @D_opt */
};

typedef struct {
    uint32_t dist_a_mm;        /* Latched Point A focus distance in mm */
    uint32_t dist_b_mm;        /* Point B focus distance in mm (live in state 1, frozen in state 2) */
    uint32_t opt_dist_mm;      /* Harmonic-mean optimal focus distance 2*A*B/(A+B) */
    uint32_t latch_tick;       /* 10ms tick of Press 1 / Press 2 lock (60s auto-timeout) */
    uint16_t req_fnum_x10;     /* Required aperture F*10 (e.g. 94 = F9.4) */
    uint16_t focal_at_latch;   /* Focal length mm*10 at latch */
    uint8_t  active;           /* PRO_V424_AB_DOF_*: 0=IDLE, 1=LOCK_A_LIVE_B, 2=LOCK_AB_FROZEN */
    uint8_t  valid;            /* 1 = A and B distinct & solution valid */
    uint8_t  diff_warn;        /* 1 = req_fnum_x10 > 110 (>F11 102MP diffraction limit) */
    uint8_t  stack_frames;     /* Recommended F8.0 focus-stack frame count (2..9) */
    uint8_t  no_dist_toast;    /* 1 = brief toast if Fn2 pressed with unknown/scale-only lens dist */
    uint8_t  pad[3];
} ProV424AbDofState;

typedef struct {
    uint32_t face_gen;         /* Monotonic generation counter updated by v34 */
    uint16_t face1_size;       /* Largest visible face box size (px) */
    uint16_t face2_size;       /* Second-largest visible face box size (px) */
    uint16_t rec_fnum_x10;     /* Recommended F*10 to keep both faces sharp (0 if OK) */
    uint8_t  face_count;       /* Visible face count (0..10) */
    uint8_t  warn_active;      /* 1 if 2nd face falls outside current DOF */
} ProV424DualFaceState;

typedef struct {
    uint32_t pb_gen;           /* Playback MakerNote meta_gen identifying this frame */
    uint8_t  score;            /* Normalized 0..99 sharpness score */
    uint8_t  src;              /* PRO_AI_PB_SHARP_* */
    uint8_t  hl_pct;           /* Highlight clip % */
    uint8_t  flags;            /* Reserved */
} ProV424PbCullEntry;

typedef struct {
    ProV424PbCullEntry entries[PRO_AI_PB_CULL_RING_CAP]; /* 256 B */
    uint8_t  count;            /* Unique frames recorded in current playback session (0..32) */
    uint8_t  head;             /* Next write slot (mod 32) */
    uint8_t  cur_idx;          /* Ring index of currently displayed frame */
    uint8_t  best_idx;         /* Ring index of sharpest frame in ring */
    uint8_t  best_score;       /* Sharpest score in ring (0..99) */
    uint8_t  rank_1based;      /* 1-based rank of current frame (1 = sharpest) */
    uint8_t  blur_delta;       /* best_score - cur_score when lagging >= 20 pts, else 0 */
    uint8_t  valid;            /* 1 if ring active in playback */
} ProV424PbCullState;

typedef struct {
    uint32_t hdr_completed;    /* Total completed 16-bit AE-BKT HDR RAW merges */
    uint32_t last_ghost_px;    /* Ghost pixels rejected in last HDR RAW merge */
    uint32_t last_hl_recov;    /* Highlight/shadow samples blended in last HDR merge */
    int16_t  last_dx1;         /* F1->F0 Bayer-even X shift */
    int16_t  last_dy1;         /* F1->F0 Bayer-even Y shift */
    int16_t  last_dx2;         /* F2->F0 Bayer-even X shift (3-frame) */
    int16_t  last_dy2;         /* F2->F0 Bayer-even Y shift (3-frame) */
    uint16_t last_gain1_q8;    /* Measured linear ratio F1/dark in Q8 */
    uint16_t last_gain2_q8;    /* Measured linear ratio F2/dark in Q8 */
    uint8_t  active;           /* 1 while AE-BKT HDR RAW mode is armed */
    uint8_t  target_frames;    /* 2 or 3 */
    uint8_t  cur_done;         /* Frames stashed so far (0..target-1) */
    uint8_t  last_is_16b;      /* 1 if last merge was 16-bit Pure RAW */
} ProV424HdrState;

typedef struct {
    ProV424AbDofState    ab_dof;
    ProV424DualFaceState dual_face;
    ProV424PbCullState   pb_cull;
    ProV424HdrState      hdr;
    int8_t               ettr_ev_thirds;    /* Signed 1/3-EV delta (-6..+6, 0=OK) */
    uint8_t              ai_auto_fast_menu; /* 0=OFF, 1=EYE+STEADY, 2=EYE ONLY */
    uint16_t             safe_ss_min_denom; /* >0 when 102MP pre-shot SS! warning active (e.g. 60 => 1/60) */
} ProV424ExtState;

typedef struct {
    /* 1. Anti-Ghost & Micro-Rotation telemetry (Upgrade 1) */
    int16_t  mfis_last_rot_q16;          /* Last accepted micro-rotation sin(theta)*65536 */
    uint8_t  mfis_anti_ghost_on;         /* 1 if anti-ghosting active on last stack */
    uint8_t  mfis_live_nd_water;         /* 1 if explicit LIVE ND water-blur mode (anti_ghost=0) */
    uint32_t mfis_last_ghost_px;         /* Moving/ghost pixels rejected in last stack */
    uint32_t mfis_total_ghost_px;        /* Cumulative ghost pixels rejected */

    /* 2. Still-Mode Live ETTR Highlight Zebra (Upgrade 3: 32x24 bitmask = 96 B, 0 extra reads!) */
    uint32_t zebra_mask[24];             /* 1 bit per (gx,gy) cell where Y >= PRO_AI_ZEBRA_THRESH */
    uint32_t zebra_gen;                  /* Increments when zebra_mask or zebra_enabled changes */
    uint8_t  zebra_enabled;              /* 1 = draw diagonal magenta zebra on blown highlights */
    uint8_t  zebra_active_cells;         /* Clipped cells count (0..255 clamped) */
    uint8_t  zebra_pad[2];

    /* 3. Offline Local Auto-Director Fallback (Upgrade 2) */
    uint8_t  offline_banner_act;         /* PRO_AI_ACT_* applied locally */
    uint8_t  offline_banner_boost;       /* 1 if IS Boost locally enabled */
    uint8_t  offline_fallback_pending;   /* 1 while awaiting up to 3.5s cloud reply after Fn3 */
    uint8_t  offline_pad;
    uint32_t offline_banner_expire_tick; /* 10ms tick when offline pill auto-hides */
    uint32_t offline_fn3_arm_tick;       /* 10ms tick when online Fn3 was armed */
    uint32_t offline_apply_cnt;          /* Cumulative offline auto-director applications */

    /* 4. Playback Focus/Eye Box 0ms Sharpness Scorer (Upgrade 4) */
    uint32_t pb_sharp_last_gen;          /* Last evaluated Playback MakerNote meta_gen */
    uint32_t pb_sharp_raw;               /* Raw Tenengrad gradient energy inside AF/Eye ROI */
    uint8_t  pb_sharp_score;             /* Normalized 0..99 sharpness score */
    uint8_t  pb_sharp_best;              /* Best score observed in current playback session */
    uint8_t  pb_sharp_is_best;           /* 1 if current photo ties/beats session best */
    uint8_t  pb_sharp_src;               /* PRO_AI_PB_SHARP_* (EYE / AF / CENTER) */
    uint8_t  pb_sharp_valid;             /* 1 if playback sharpness pill ready to render */
    uint8_t  pb_hl_pct;                  /* v0.4.12: Playback frame highlight clip % (Y>=242) */
    uint8_t  pb_sh_pct;                  /* v0.4.12: Playback frame shadow clip % (Y<=18) */
    uint8_t  pb_pad;

    /* 5. v0.4.23 Post-Completion Stack Status Toast (appended at end -> 0 ABI shift!) */
    uint32_t stack_toast_expire_tick;    /* 10ms tick when completion toast auto-clears */
    uint8_t  stack_toast_kind;           /* PRO_AI_STACK_TOAST_* (0=NONE, 1=HH, 2=DGO) */
    uint8_t  stack_toast_kept;           /* Clean frames kept in completed stack */
    uint8_t  stack_toast_total;          /* Total frames in completed stack */
    uint8_t  stack_toast_pad;
} ProV411State;

/* Persistent Milestone 2 + 3 Shared State @ 0x04B00000 (<= 2 KiB) */
typedef struct {
    uint32_t magic;           /* 'GXAI' */
    uint32_t initialized;     /* 2 = fully ready */

    /* Latest read-only LCDC1 video plane snapshot */
    ProAiVideoSnap video;

    /* Pending & completed AI request state */
    uint32_t req_pending;     /* PRO_AI_REQ_* armed for gfx-ota upload */
    uint32_t req_tick;        /* Tick when request was armed */
    uint32_t last_fast_tick;  /* Cooldown timestamp for Fast Line */
    uint32_t steady_start_tick; /* When IBIS entered STEADY after movement */
    uint8_t  was_moving;      /* 1 if IBIS was DRIFT/RAIL before settling */
    uint8_t  auto_fast_enabled; /* 1 = eye/steady auto Fast Line enabled in C1 */
    uint8_t  last_af_status;  /* 0x01CC1CF5 */
    uint8_t  last_mf_mode;    /* 0x01C97F22 */

    /* Counters & Latency Telemetry (exported on EVERY heartbeat!) */
    uint32_t fast_reqs;
    uint32_t deep_live_reqs;
    uint32_t deep_play_reqs;
    uint32_t ai_ok_cnt;
    uint32_t ai_err_cnt;
    uint32_t last_err;        /* PRO_AI_ERR_* */
    uint32_t last_rtt_ms;     /* Last VM AI round-trip time in ms */
    uint32_t last_jpeg_bytes; /* Last encoded baseline JPEG byte size */
    uint32_t last_overlay_seq;
    uint8_t  last_scene_id;
    uint8_t  pad_ai[3];

    /* Latest live image metrics */
    ProAiFrameMetrics metrics;
    uint64_t last_sent_dhash64;

    /* Local Zero-Latency Post-Shot Blur Fuse */
    uint8_t  post_shot_pending;  /* 1 = awaiting post-shot check after S2 */
    uint8_t  blur_alert_active;  /* 1 = sticky [RETRY] alert visible */
    uint8_t  last_blur_reason;   /* PRO_AI_BLUR_* */
    uint8_t  last_card_storing;
    uint32_t s2_fire_tick;
    uint32_t blur_expire_tick;
    uint32_t pre_shot_sharpness;
    uint32_t last_post_sharpness;
    uint32_t s2_ibis_peak;       /* Peak max(|x|,|y|) at S2 release */
    uint32_t s2_ibis_vel;        /* Peak vel_xy at S2 release */
    uint32_t shots_checked;
    uint32_t blur_alerts_total;

    /* Fn3 button long/short press tracker */
    uint32_t fn3_press_tick;
    uint8_t  fn3_held;
    uint8_t  fn3_long_fired;
    uint8_t  eye_sensor_armed;
    uint8_t  pad_fn3;
    uint32_t fn3_short_live_cnt;
    uint32_t fn3_short_play_cnt;
    uint32_t fn3_long_hud_cnt;
    uint32_t eye_trigger_cnt;

    /* Milestone 3 Handheld-Aligned SW-DGO Diagnostics (disarmed at boot) */
    uint32_t dgo_armed;
    uint32_t dgo_frames_fused;
    int16_t  dgo_last_dx;
    int16_t  dgo_last_dy;
    uint32_t dgo_last_sad_before;
    uint32_t dgo_last_sad_after;
    uint32_t dgo_last_hl_recov;

    /* Ping-pong OSD erase & O(1) dirty-sentinel tracker for Chinese AI HUD & Blur Banner */
    struct {
        uint32_t fb_addr;
        uint32_t overlay_seq;
        uint32_t sent_col;
        uint16_t x, y, w, h;
        uint16_t sent_x, sent_y;
        uint8_t  had_overlay;
        uint8_t  had_blur;
        uint8_t  blur_reason;
        uint8_t  valid;
    } hud_trk[4];
    uint8_t  hud_trk_next;
    uint8_t  ettr_tick_div;
    uint8_t  dgo_last_is_16b;
    uint8_t  pad_end;

    /* v0.4.7 Pro Stills: Medium-Format DOF HUD, 40x40 Eye Retry, Fail-Closed IS Boost */
    ProV47DofState       v47_dof;
    ProV47IbisBoostState v47_boost;
    ProV47EyeRetryStats  v47_eye_stats;

    /* v0.4.8 Handheld-Aligned Multi-Frame Pure-RAW IS Stack / Handheld Live ND */
    ProMfisState         mfis;

    /* v0.4.8 C1 One-Touch Gemini AI Auto-Arm Director state (auto-clears off C1!) */
    uint8_t              ai_director_last_act; /* Last PRO_AI_ACT_* applied in C1 */
    uint8_t              ai_director_boost;    /* 1 if AI Director enabled Static IS Boost in C1 */
    uint8_t              ai_director_armed;    /* 1 if current multi-frame mode was armed by AI */
    uint8_t              pad_dir;
    uint32_t             ai_director_apply_cnt;/* Cumulative C1 AI Auto-Arm directives applied */

    /* v0.4.9 One-Press Auto-Burst Shutter Sequencer state */
    ProAutoBurstState    v49_burst;

    /* v0.4.11 Upgrades (STRICTLY appended at end -> ZERO offset shifts for existing fields!) */
    ProV411State         v411;

    /* v0.4.23 Block 4 (AI 0ms/Lane/Freshness UX) & Block 5 (Gate 5 Self-Check Watchdog)
     * STRICTLY appended at tail -> 0 ABI offset shift on all prior fields! */
    ProV424AiUxState     ux;
    ProSelfCheckState    self_check;

    /* v0.4.24 Extensions (Fn2 A-B DOF, Dual-Face DOF, 32F Playback Culling, AE-BKT HDR RAW, Quant ETTR)
     * STRICTLY appended at tail -> 0 ABI offset shift on all prior fields! */
    ProV424ExtState      v424;
} ProAiSharedState;

_Static_assert(sizeof(ProAiSharedState) <= 2048u, "ProAiSharedState must fit 2 KiB");

/* ============================================================================
 * 3. Pure-Integer Deterministic Core API (Host-Testable + Bare-Metal ARMv7)
 * ============================================================================ */

void     gfx_pro_ai_init_state(ProAiSharedState *st, ProAiHudOverlay *ovl);
/* v0.4.25 Race-Free Cold-Boot SDRAM Zeroing + ABI-Size Guard (Host-Testable + ARMv7) */
ProAiSharedState *gfx_pro_ai_ensure_cold_init(ProAiSharedState *st,
                                              ProAiHudOverlay *ovl,
                                              volatile uint32_t *gate,
                                              volatile uint32_t *abi_sz,
                                              uint32_t expected_abi_sz);
uint32_t gfx_pro_ai_scan_stack_free_bytes(const uint32_t *stack_words, uint32_t n_words);

/* Analyze YYCbCr422 ([Y0, Y1, Cb, Cr]) frame -> sharpness, histogram clip %, dHash64 */
uint32_t gfx_pro_ai_analyze_yycbcr422(const uint8_t *src,
                                      uint32_t src_w, uint32_t src_h, uint32_t src_stride_bytes,
                                      ProAiFrameMetrics *out);

uint32_t gfx_pro_ai_dhash_hamming(uint64_t a, uint64_t b);

/* Pure-integer Baseline Color JPEG encoder directly from YYCbCr422 -> JFIF 4:2:0 JPEG
 * Returns encoded byte count (>0) on success, or 0 on error / buffer overflow. */
uint32_t gfx_pro_ai_encode_yycbcr422_jpeg(const uint8_t *src,
                                          uint32_t src_w, uint32_t src_h, uint32_t src_stride_bytes,
                                          uint32_t out_w, uint32_t out_h,
                                          uint8_t *out_buf, uint32_t out_cap);

/* Local Zero-Latency Post-Shot Blur Fuse */
void     gfx_pro_ai_on_s2_fire(ProAiSharedState *st, uint32_t now_tick,
                               int16_t ibis_x, int16_t ibis_y, uint32_t ibis_vel);
uint32_t gfx_pro_ai_eval_post_shot(ProAiSharedState *st, uint32_t now_tick,
                                   uint32_t post_sharpness, uint8_t post_luma_mean);
void     gfx_pro_ai_clear_blur_alert(ProAiSharedState *st);

/* Decode VM-rendered 4-bit RLE Chinese HUD overlay into ProAiHudOverlay */
uint32_t gfx_pro_ai_decode_hud_rle(ProAiHudOverlay *ovl,
                                   const uint8_t *wire_buf, uint32_t wire_len,
                                   uint32_t now_tick);

/* Blit decoded Chinese HUD overlay + sticky Blur Alert onto ABGR8888 OSD framebuffer */
uint32_t gfx_pro_ai_render_hud_abgr(ProAiSharedState *st, const ProAiHudOverlay *ovl,
                                    uint32_t *fb, uint32_t fb_addr,
                                    int stride_px, int w, int h,
                                    uint8_t ui_mode, uint8_t stock_menu_open,
                                    uint32_t now_tick);

/* Stamp compact [ RETRY ] or armed-mode badge onto Top Sub-LCD (304x230 1-bit rotated FB) */
void     gfx_pro_ai_stamp_toplcd_retry(uint8_t *dotlcd_fb);
void     gfx_pro_ai_stamp_toplcd_badge(uint8_t *dotlcd_fb, const char *label);

/* v0.4.11 Deterministic Pure-Integer Core APIs (Host-Testable + Bare-Metal ARMv7) */
uint8_t  gfx_pro_ai_offline_decide(const ProAiFrameMetrics *m,
                                   uint16_t focal_mm_x10,
                                   uint8_t ibis_margin_pct,
                                   uint8_t *out_want_boost);

uint32_t gfx_pro_ai_update_zebra_from_yycbcr422(ProAiSharedState *st,
                                                const uint8_t *src,
                                                uint32_t src_w, uint32_t src_h,
                                                uint32_t src_stride_bytes);

uint32_t gfx_pro_ai_eval_pb_box_sharpness(const uint8_t *src,
                                          uint32_t src_w, uint32_t src_h,
                                          uint32_t src_stride_bytes,
                                          uint32_t box_x, uint32_t box_y,
                                          uint32_t box_w, uint32_t box_h,
                                          uint32_t *out_raw_energy);

/* Bare-metal: immediately run 0ms offline local C1 auto-director & arm chosen mode */
uint32_t gfx_pro_ai_offline_director_run(uint32_t now_tick, uint8_t ibis_margin_pct);

/* v0.4.15 Silicon-Verified Pure-Integer Helpers (Host-Testable + Bare-Metal ARMv7) */
uint32_t gfx_pro_ai_is_raw_quality(uint8_t bkup_q);
uint32_t gfx_pro_ai_fast_intent_ok(uint32_t sharpness, uint8_t contrast_span,
                                   uint8_t level_valid, int16_t roll_ddeg, int16_t pitch_ddeg);

/* v0.4.23 Post-Completion Stack Status Toast (5.0 s Row 2 confirmation badge) */
uint32_t gfx_pro_ai_now_tick_10ms(void);
void     gfx_pro_ai_set_stack_toast(ProAiSharedState *st, uint32_t now_tick,
                                    uint8_t kind, uint8_t kept, uint8_t total);
/* v0.4.23 Block 4 & 5: Host-Testable AI UX Freshness, Staleness Gate & Self-Check Watchdog */
void     gfx_pro_ai_set_ux_toast(ProAiSharedState *st, uint8_t toast_code,
                                 uint32_t now_tick, uint32_t dur_ticks);
void     gfx_pro_ai_dismiss_overlay(ProAiSharedState *st, ProAiHudOverlay *ovl);
uint32_t gfx_pro_ai_bg_eval_display_drift(ProAiSharedState *st, ProAiHudOverlay *ovl,
                                          int16_t cur_pitch_ddeg);
/* v0.4.24 Host-Testable Playback 32-Frame Rolling Culling Leaderboard & Guide Helpers */
void     gfx_pro_ai_pb_cull_reset(ProV424PbCullState *cull);
uint32_t gfx_pro_ai_pb_cull_record(ProV424PbCullState *cull, uint32_t pb_gen,
                                   uint8_t score, uint8_t src, uint8_t hl_pct);
uint32_t gfx_pro_ai_pb_cull_eval_allowed(void);
uint32_t gfx_pro_ai_pb_cull_record_guarded(ProAiSharedState *st, uint32_t pb_gen,
                                           uint8_t score, uint8_t src, uint8_t hl_pct);

#ifdef PRO_AI_HOST_TEST
void     gfx_pro_ai_host_set_pb_single_ok(uint8_t ok);
void     gfx_pro_ai_host_set_m1_state(const void *m1_state);
void     gfx_pro_ai_host_set_dotlcd_ss(int32_t ss_raw);
#endif
uint16_t gfx_pro_ai_next_req_id(ProAiSharedState *st);
uint32_t gfx_pro_ai_cancel_inflight(ProAiSharedState *st, uint32_t now_tick);
/* Returns: 0 = accept full (including auto-arm), 1 = accept display-only (no auto-arm),
 *          2 = drop stale/mismatched/protected (NEVER display, NEVER auto-arm!) */
uint32_t gfx_pro_ai_eval_response_gate(const ProAiSharedState *st,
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
                                       uint32_t now_tick);
void     gfx_pro_ai_self_check_note(ProAiSharedState *st, uint32_t bit_mask);
void     gfx_pro_ai_self_check_eval(ProAiSharedState *st,
                                    uint32_t bis_zoom_idx,
                                    uint8_t bis_active_prof,
                                    uint8_t s1_pressed,
                                    uint8_t ui_mode,
                                    uint8_t stock_menu,
                                    uint8_t is_sleeping,
                                    uint32_t guard_rejects,
                                    uint32_t min_stack_free_bytes,
                                    uint8_t dgo_clamp_mismatch);
uint32_t gfx_pro_ai_dark_frame_skip(const ProAiFrameMetrics *fm);

#ifdef PRO_AI_HOST_TEST
void     gfx_pro_ai_host_set_tick_10ms(uint32_t tick_10ms);
#endif

/* ============================================================================
 * 4. Bare-Metal ARMv7 Integration Helpers (called by pro_m1_copilot & pro_ota_client)
 * ============================================================================ */

ProAiSharedState *gfx_pro_ai_get_state(void);
ProAiHudOverlay  *gfx_pro_ai_get_overlay(void);

typedef struct {
    uint32_t layer_en;
    uint32_t pic_lo;
    uint32_t vid_hi;
    uint32_t vid_lo;
    uint32_t vid_pitch_bytes;
    int      stride_px;
    int      sw;
    int      sh;
    uint16_t vid_w;
    uint16_t vid_h;
    uint8_t  ui_mode;
    uint8_t  sys_mode;
    uint8_t  stock_menu;
    uint8_t  in_rec;
    uint8_t  valid;
    uint8_t  _pad[3];
} ProAiLcdcSnap;

/* Called inside LCDC1 ISR (clock guaranteed active) to snapshot video plane & blit AI HUD */
void     gfx_pro_ai_lcdc1_hook_snap(const ProAiLcdcSnap *snap);
void     gfx_pro_ai_lcdc1_hook(uint32_t layer_en, uint32_t vid_hi, uint32_t vid_lo,
                               uint32_t vid_pitch_bytes, uint16_t vid_w, uint16_t vid_h,
                               uint32_t *osd_fb, uint32_t osd_addr,
                               int osd_stride, int osd_w, int osd_h,
                               uint8_t ui_mode, uint8_t sys_mode, uint8_t stock_menu);

/* Called from background task (gfx-ota, 20 Hz) to run auto-Fast pre-trigger & Post-Shot Blur Fuse */
void     gfx_pro_ai_bg_tick(uint32_t now_tick, uint8_t wifi_up,
                            uint8_t mode_dial, uint8_t ui_mode, uint8_t is_movie,
                            uint8_t ibis_grade);

/* Arm an AI request explicitly (e.g. Fn3 short-press in Live View or Playback, or Eye Sensor) */
void     gfx_pro_ai_arm_request(uint32_t req_kind, uint32_t now_tick);

/* ReAud8 P2-2: Invalidate Zebra slot sentinel when M1 erases/moves overlapping Keystone guides
 * on the same LCDC1 VSYNC so active Zebra stripes heal cleanly with 0 transparent 2px cutouts. */
void     gfx_pro_ai_invalidate_zebra(const ProAiSharedState *st, uint32_t fb_addr);

/* Grab & JPEG-encode current live/playback video plane into PRO_AI_JPEG_BUF_ADDR.
 * Returns JPEG byte length (>0) on success, or 0 on error (st->last_err populated). */
uint32_t gfx_pro_ai_grab_current_jpeg(uint8_t **out_ptr);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_AI_VISION_H */
