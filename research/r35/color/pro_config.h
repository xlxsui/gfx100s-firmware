/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef GFX100S_PRO_CONFIG_H
#define GFX100S_PRO_CONFIG_H

typedef unsigned char u8;
typedef signed char i8;
typedef unsigned short u16;
typedef signed short i16;
typedef unsigned int u32;
typedef signed int i32;
typedef unsigned long long u64;

#define PRO_CFG_MAGIC 0x4F525047u /* 'GPRO' */
#define PRO_CFG_VER   3u

/* Button/Key event codes passed from GFX100S TSK_UI hook */
enum {
    PRO_KEY_NONE   = 0,
    PRO_KEY_UP     = 1,
    PRO_KEY_DOWN   = 2,
    PRO_KEY_LEFT   = 3,
    PRO_KEY_RIGHT  = 4,
    PRO_KEY_OK     = 5,
    PRO_KEY_BACK   = 6,
    PRO_KEY_TOGGLE = 7  /* e.g. DISP/BACK long-press or Fn button to open/close PRO MOD menu */
};

/* Anamorphic De-Squeeze ratios (HW LCDC1 Q12 scaler + NEON preview) */
enum {
    PRO_DESQ_OFF  = 0,  /* 1.00x */
    PRO_DESQ_133X = 1,  /* 1.33x (4:3 -> 16:9 / 1.78:1) */
    PRO_DESQ_150X = 2,  /* 1.50x (4:3 -> 2.00:1) */
    PRO_DESQ_180X = 3,  /* 1.80x (4:3 -> 2.40:1) */
    PRO_DESQ_200X = 4   /* 2.00x (4:3 -> 2.66:1) */
};

/* Unified Persistent Configuration Shared Across All GFX100S Pro Modules */
typedef struct {
    u32 magic;
    u32 version;
    u8  menu_open;            /* 0=Live-View HUD, 1=PRO MOD Menu Open */
    u8  active_tab;           /* 0=AF/MF, 1=SHOOT, 2=EVF/LCD, 3=SYS */
    u8  active_row;           /* 0..5 selected row in active tab */
    u8  reserved0;

    /* Tab 0: AF/MF (5 rows) */
    u8  ai_subject_mode;      /* 0=OFF, 1=AUTO(80), 2=HUMAN+EYE, 3=BIRD, 4=ANIMAL, 5=VEHICLE */
    u8  ai_speed_profile;     /* 0=LIVE(45/12FPS), 1=HIRES(19/4FPS) */
    u8  neon_eye_af_boost;    /* 0=STOCK, 1=NEON(-92% CPU) */
    u8  focus_stack_mode;     /* 0=OFF, 1=LIVE PREVIEW, 2=IN-CAM PRO STACK */
    u8  mf_subject_green;     /* 0=OFF, 1=ON (ALL MF LENSES), 2=EYE ONLY (MF) */

    /* Tab 1: SHOOT (5 rows — IMX461 & In-Camera Computational) */
    u8  es_fast_readout;      /* 0=STOCK 14b, 1=12b 102MP 8.7FPS, 2=12b 74.8MP 11.9FPS, 3=10b 102MP 10FPS */
    u8  preshot_es_ring;      /* 0=OFF, 1=11.4MP 30FPS, 2=74.8MP 11.9FPS, 3=102MP 8.7FPS */
    u8  software_live_nd;     /* 0=OFF, 1=ND4(2EV), 2=ND8(3EV), 3=ND16(4EV), 4=ND32(5EV), 5=ND64(6EV) */
    u8  star_trail_mode;      /* 0=OFF, 1=STAR MAX+DARK, 2=STAR COMET TAIL */
    u8  computational_mode;   /* 0=OFF, 1=4F HANDHELD NR, 2=SW-DGO DUAL-ISO HDR */

    /* Tab 2: EVF/LCD (6 rows — Cinema Monitoring, EVF Boost / 120Hz & Anamorphic) */
    u8  evf_boost_lock;       /* 0=AUTO 60/85, 1=85.7HZ 2-BUF, 2=100HZ 2-BUF, 3=120HZ 2-BUF+S18 */
    u8  cinema_scopes;        /* 0=OFF, 1=WAVEFORM, 2=VECTORSCOPE, 3=HISTOGRAM, 4=ALL SCOPES */
    u8  false_color_ire;      /* 0=OFF, 1=10-Band IRE */
    u8  neon_peaking;         /* 0=OFF, 1=CYAN, 2=RED, 3=YELLOW, 4=GREEN */
    u8  zebra_ire;            /* 0=OFF, 1=70% SKIN, 2=90%, 3=95%, 4=100% */
    u8  anamorphic_desqueeze; /* 0=OFF, 1=1.33X, 2=1.5X, 3=1.8X, 4=2.0X */

    /* Tab 3: SYS (5 rows) */
    u8  zero_blackout_es;     /* 0=OFF, 1=ON (keep LCDC1 unblanked + 2-buf swap) */
    u8  lcdc1_overlay_mode;   /* 0=MIDDLE PLANE(+0x130), 1=OSD DIRECT */
    u8  preshot_pool_size;    /* 0=2.0 GiB SAFE, 1=3.5 GiB MAX (capped <= 0x1_E000_0000!) */
    u8  live_telemetry_bar;   /* 0=OFF, 1=ON */
    u8  reset_trigger;        /* 0=IDLE, 1=RESET ALL */
    u8  mf_focus_locked;      /* Live status: 0=SEARCH, 1=APPROACHING, 2=PRO GREEN LOCK */

    /* Live runtime telemetry written by worker cores */
    u32 last_evf_insns;
    u32 last_ai_insns;
    u32 active_imx_slot;
    u32 preshot_ring_frames;
    u32 sdram_free_mib;
    u32 mf_sharpness_q8;
} ProModConfig;

#endif
