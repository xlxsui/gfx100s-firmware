/*
 * GFX100S v2.13 Milestone 1 Co-Pilot Engine (`pro_m1_copilot.h`)
 *
 * Combines user-approved Milestone 1 features in one pure-integer ARMv7 module:
 *   1. KEY_LIGHT (`ev_id == 0x0046`, dedicated Top Sub-LCD Backlight button) Ergonomic Soft-Sleep:
 *      - Short press (< 0.45 s) -> DRAM-preserving Soft-Sleep (wake < 0.5 s on S1/eye/keys)
 *      - Long hold (>= 0.55 s)  -> Stock Top Sub-LCD backlight toggle (`0x020AE264`)
 *      - Physical ON/OFF switch (`KEY_POWER = 0x0006`) -> ALWAYS 100% stock cold power-off
 *      - Auto cold power-off after 1 hour idle sleeping OR battery <= 15% (unless VBUS present or charging)
 *      - Thread-safe Top Sub-LCD `[ SOFT SLEEP ]` stamp on `TSK_DOTLCD` (stock untouched awake)
 *   2. Real-Time IBIS ±639 Stroke Telemetry & Zero-Shake S2 Gate:
 *      - Live readout of silicon-verified `0x01C66B44` (mode), `0x01C66B48` (s16 X/Y/Roll ±639),
 *        `0x01C66B2A..2F` (stillness/rail flags), `0x01C66B32` (NTC ADC), `0x018798D0` (LEVELSENS)
 *      - Optional C1 S2 micro-wait (six delays maximum, exposure >= 1/30 s) to fire inside
 *        the centered IBIS golden window instead of slamming the ±639 rail
 *   3. C1 Super-Auto Local Baseline & Minimal EVF/LCD HUD:
 *      - Mode Dial readout @ `0x01CC0AA7` (`5 == C1`), real physical `Fn3` button (`0x0037`,
 *        verified in v2.13 Fn master table @ `0x014125A8`, fn_id=3) cycles HUD & marks AI trigger
 *      - Translucent top-left pill: IBIS stability dot & headroom %, 0.1 deg Roll/Pitch + >6 deg
 *        architectural tilt warning & subtle perspective-crop brackets, exact Battery % & deg C
 *
 * STRICT SAFETY INVARIANTS:
 *   - ZERO NEON, ZERO D16..D31, ZERO VFP, ZERO libc / *UND*, ZERO 64-bit EABI division
 *   - ZERO internal NOR flash writes, ZERO stock BKUP NVRAM writes
 */

#ifndef GFX100S_PRO_M1_COPILOT_H
#define GFX100S_PRO_M1_COPILOT_H

#include <stdint.h>
#include "pro_ai_vision.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Disassembly- & Silicon-Verified GFX100S v2.13 Addresses
 * ============================================================================ */

/* Fixed-VA shared state inside OTA/M1 shared window (survives Slot A <-> Slot B hot-swaps!) */
#define PRO_M1_SHARED_ADDR               0x0089B800u /* 2 KiB: ProM1SharedState */
#define PRO_M1_STATE_MAGIC               0x314D5847u /* 'GXM1' */

/* Verified TSK_UI Event IDs & APIs (cross-checked with official GFX100S manual + 0x014125A8) */
#define PRO_M1_EVT_NONE                  0x0000u
#define PRO_M1_EVT_KEY_POWER             0x0006u     /* ON/OFF switch (always stock untouched) */
#define PRO_M1_EVT_KEY_S1                0x0007u     /* Shutter half-press */
#define PRO_M1_EVT_KEY_S2                0x0008u     /* Shutter full-press */
#define PRO_M1_EVT_KEY_FN1               0x0021u     /* Physical Fn1 (Exposure Comp ±, fn_id=1) */
#define PRO_M1_EVT_KEY_FN2               0x203Fu     /* Physical Fn2 (Face/Eye, fn_id=2) */
#define PRO_M1_EVT_KEY_FN3               0x0037u     /* Physical Fn3 (Sub-LCD Mode, fn_id=3) -> AI/HUD */
#define PRO_M1_EVT_KEY_FN4               0x0038u     /* Physical Fn4 (Performance, fn_id=4) */
#define PRO_M1_EVT_KEY_AE_LOCK           0x2026u     /* Physical Rear AEL button (fn_id=9) */
#define PRO_M1_EVT_KEY_LIGHT             0x0046u     /* Dedicated Top Sub-LCD backlight button (70) */
#define PRO_M1_EVT_KEY_POWER_ALT         0x2004u     /* Physical ON/OFF alt code (always stock untouched) */
#define PRO_M1_EVT_TO_AUTO_POWER_OFF     0xA002u
#define PRO_M1_EVT_TO_STUDIO_ECO_START   0xA02Du     /* Stock eStudioPowerSave timer */
#define PRO_M1_MOD_KEY_RELEASE           0x0800u

/* Verified v2.13 Hardware Functions & State Addresses */
#define PRO_M1_FW_UI_EVENT_BUF_ADDR      0x01CB6B70u /* +0:u32 id, +4:u32 sub, +8:u16 mod */
#define PRO_M1_FW_UI_EVENT_STOCK_CALLEE  0x020AC5F8u
#define PRO_M1_FW_UI_POST_EVENT_FN       0x0115A664u /* void ui_post_event(u32 ev_id, u32 sub) */
#define PRO_M1_FW_UI_TOGGLE_BL_FN        0x020AE264u /* void ui_toggle_dotlcd_backlight(void) */
#define PRO_M1_FW_TOUCH_LOCKOUT_FN       0x0124D720u /* Z19 u32 (u32), 0 posts flag 0x200 */
#define PRO_M1_FW_UI_MODE_ADDR           0x01CBFC98u /* u8: 3=REC, 4=PLAY, 5=SETUP_REC, 6=SETUP_PLAY */
#define PRO_M1_FW_SYS_MODE_ADDR          0x01CBFC9Du /* u8: eUiModeAct (1=REC, 4..7=SETUP_OFF_*, 9..11=WIFI_OFF*, 13=USB_OFF) */

/* v0.4.22 Real-Silicon Fix: 0x01CBFC9D is eUiModeAct (last transition action), NOT a steady-state flag!
 * Exiting MENU leaves sys_mode=4..7 (SETUP_OFF_*); Wi-Fi off/reload leaves 9..11; USB off leaves 13. */
static inline uint8_t is_live_rec_act(uint8_t sys_mode) {
    return (sys_mode == 1u ||
            (sys_mode >= 4u && sys_mode <= 7u) ||
            (sys_mode >= 9u && sys_mode <= 11u) ||
            sys_mode == 13u) ? 1u : 0u;
}
#define PRO_M1_FW_STOCK_MENU_ADDR        0x01B08A24u /* u8: 0=no stock menu open */
#define PRO_M1_FW_MODE_DIAL_ADDR         0x01CC0AA7u /* u8: [0x01CBFB70+0xF37], 5=C1 */
#define PRO_M1_MODE_DIAL_C1              5u
#define PRO_M1_FW_MOVIE_SW_WORD_ADDR     0x01CBF518u /* u32 bit26 = physical MOVIE switch */
#define PRO_M1_FW_MOVIE_SW_BIT           0x04000000u
/* F6 FIX: Verified stock debounced key bitmap @ $UI_MASTER+0x8990 (0x01158E40 / 0x0141102C) */
#define PRO_M1_FW_KEY_BITMAP_ADDR        0x01CBF500u /* u32 word 0: bit7=KEY_S1(0x0007), bit8=KEY_S2(0x0008) */
#define PRO_M1_KEY_BIT_S1                (1u << 7u)  /* 0x00000080u */
#define PRO_M1_KEY_BIT_S2                (1u << 8u)  /* 0x00000100u */
/* Z4 0x01158D38 table at 0x0141102C maps [1,0x56) directly. */
#define PRO_M1_KEY_FN3_WORD              (PRO_M1_EVT_KEY_FN3 >> 5u)
#define PRO_M1_KEY_FN3_MASK              (1u << (PRO_M1_EVT_KEY_FN3 & 31u))
#define PRO_M1_KEY_LIGHT_WORD            (PRO_M1_EVT_KEY_LIGHT >> 5u)
#define PRO_M1_KEY_LIGHT_MASK            (1u << (PRO_M1_EVT_KEY_LIGHT & 31u))
#define PRO_M1_FW_IN_SHUTTER_TYPE_ADDR   0x01C97F42u /* $INPUT eShutterType @ 0x0102FA0C: 0=MS, 1=ES, 2=AUTO, 3=EFCS, 4=EFCS+MS, 5=EFCS+MS+ES */
#define PRO_M1_S2_DEDUP_TICKS            15u         /* 150 ms dedup between UI-event S2 & HW-bitmap S2 */

/* Verified stock $INPUT eShutterType @ 0x01C97F42 (0x0102FA0C + real silicon) */
enum {
    PRO_M1_SHUTTER_RAW_MS          = 0u,
    PRO_M1_SHUTTER_RAW_ES          = 1u,
    PRO_M1_SHUTTER_RAW_AUTO        = 2u,
    PRO_M1_SHUTTER_RAW_EFCS        = 3u,
    PRO_M1_SHUTTER_RAW_EFCS_MS     = 4u,
    PRO_M1_SHUTTER_RAW_EFCS_MS_ES  = 5u
};

/* v0.4.22 P1-2: Decode stock eShutterType (0x01C97F42) -> 0=MS/Auto, 1=EFCS/EFCS+MS, 2=ES */
static inline uint32_t gfx_pro_m1_decode_shutter_type(uint8_t raw_shutter_type) {
    switch (raw_shutter_type) {
        case PRO_M1_SHUTTER_RAW_ES:         return 2u; /* Pure Electronic Shutter */
        case PRO_M1_SHUTTER_RAW_EFCS:
        case PRO_M1_SHUTTER_RAW_EFCS_MS:    return 1u; /* EFCS / EFCS+MS */
        case PRO_M1_SHUTTER_RAW_MS:
        case PRO_M1_SHUTTER_RAW_AUTO:
        case PRO_M1_SHUTTER_RAW_EFCS_MS_ES:
        default:                            return 0u; /* MS / Auto / EFCS+MS+ES */
    }
}

/* Verified v2.13 RTOS & Top-LCD Addresses */
#define PRO_M1_FW_TICK_GET_FN            0x012B7148u /* void tick_get(u32 *lo, u32 *hi) 10ms */
#define PRO_M1_FW_DLY_TSK_FN             0x012B7B58u /* void rtos_dly_tsk(u32 ticks_10ms) */
#define PRO_M1_FW_DOTLCD_FLUSH_FN        0x0124C9F4u /* i32 dotlcd_flush(u32 arg) */
#define PRO_M1_FW_DOTLCD_REFRESH_FN      0x0124BEF0u /* i32 (u8 flag, callback), sub-op 7 */
#define PRO_M1_FW_DOTLCD_FB_ADDR         0x0187AFB4u /* 304x230 1-bit rotated FB */

/* v0.4.25 Dynamic S1 / AF-C System Fabric /3 DVFS (cid 0x2B = 0x102 via 0x011F7820):
 * Client 0x1D (29/34) verified 0 callers across S01..S10 on cid 0x2B, strictly disjoint from
 * stock {0x00, 0x15, 0x16, 0x17 [TSK_PLAYCONT]} AND custom 0x1E [v423_pa1]! */
#define PRO_M1_FW_BUS_DVFS_FN            0x011F7820u /* int bus_dvfs(u32 client_id, u32 rate_code) */
#define PRO_M1_DVFS_FAB_S1_CLIENT_ID     0x1Du       /* Slot 29/34: dedicated to S1/AF-C Fabric /3 */
#define PRO_M1_FAB_VOTE_DIV3             0x002B0002u /* cid 0x2B -> 0x102 (/3 ~443 MHz fabric) */
#define PRO_M1_FAB_VOTE_RELEASE          0x002B000Au /* cid 0x2B -> 0x10A (/11 release, 0 mW idle) */

/* Real-Silicon Verified IBIS & Level Addresses (2026-12-22 GFX100S Hardware Capture) */
#define PRO_M1_FW_BIS_STILL_FLAGS_ADDR   0x01C66B2Au /* u8[6]: +0/+2 rail, +1/+4/+5 stillness */
#define PRO_M1_FW_BIS_NTC_ADC_ADDR       0x01C66B32u /* u16: IBIS/sensor thermistor ADC */
#define PRO_M1_FW_BIS_MODE_ADDR          0x01C66B44u /* u8: 0=OFF/Menu, 1=Cont, 2=ShootOnly */
#define PRO_M1_FW_BIS_XYZ_ADDR           0x01C66B48u /* s16[3]: X, Y, Roll (clamped ±639) */
#define PRO_M1_FW_LEVEL_ROLL_ADDR        0x018798E8u /* s32: Roll 0.1 deg (0..3599, -1=inv) */
#define PRO_M1_FW_LEVEL_PITCH_ADDR       0x0187991Cu /* s32: Pitch 0.1 deg (0..3599, -1=inv) */

/* Verified Power & Thermal Addresses */
#define PRO_M1_FW_BATT_VALID_ADDR        0x01878F68u /* u8 */
#define PRO_M1_FW_BATT_PRESENT_ADDR      0x01878F6Cu /* u8 */
#define PRO_M1_FW_USBC_VBUS_ADDR         0x01878F84u /* bit 4, 0x0120BCFC */
#define PRO_M1_FW_USBC_CHARGING_ADDR     0x01879066u /* u8 */
#define PRO_M1_FW_BATT_SOC_PCT_ADDR      0x01C5F134u /* u32 downward latch */
#define PRO_M1_FW_BATT_LIVE_SOC_ADDR     0x01C5F1C0u /* u16 live slot 0 */
#define PRO_M1_FW_BATT_TEMP_C_ADDR       0x01C5F1A8u /* s16 deg C */

/* LCDC1 MMIO for Safe ABGR8888 EVF/LCD HUD */
#define PRO_M1_LCDC1_MMIO_BASE           0xFFFA9000u

/* ============================================================================
 * 2. Tuned Ergonomic & Stability Thresholds
 * ============================================================================ */

#define PRO_M1_LIGHT_SHORT_MAX_TICKS     50u         /* < 0.50 s unified short/long threshold (no dead zone!) */
#define PRO_M1_LIGHT_LONG_HOLD_TICKS     50u         /* >= 0.50 s hold -> Toggle Backlight / Cycle HUD */
#define PRO_M1_LIGHT_STUCK_TICKS         500u        /* 5.0 s stuck-release safety reset */
#define PRO_M1_SLEEP_MAX_TICKS           360000u     /* 1 hour (3600 s) -> auto cold off */
#define PRO_M1_MIN_SAFE_BATT_PCT         15u         /* <= 15% on battery -> auto cold off */

#define PRO_M1_IBIS_RAIL_LIMIT           639         /* Verified physical max stroke (±639) */
#define PRO_M1_IBIS_RAIL_WARN            560         /* Near-rail alert threshold */
#define PRO_M1_IBIS_CENTER_GOOD          180         /* Centered golden window |x|,|y| < 180 */
#define PRO_M1_IBIS_S2_WAIT_MAX_TICKS    6u          /* P3-W3: Max 60..120 ms bounded S2 Zero-Shake wait */
#define PRO_M1_IBIS_S2_GOOD_XY           220         /* S2 release early-exit threshold */
#define PRO_M1_IBIS_S2_GOOD_VEL          30          /* S2 release low-velocity threshold */
#define PRO_M1_TILT_WARN_DECIDEG         100         /* v0.4.23 P1-1: >= 10.0 deg pitch -> arch tilt guide */
#define PRO_M1_AB_DOF_NODIST_TICKS       250u        /* v0.4.24: 2.5 s auto-clear for Fn2 no-dist toast */

/* P2-OPT-4E: Single shared 5x7 ASCII 32..95 bitmap font (dedups M1/AI/OSD copies, -896 B RODATA) */
extern const uint8_t g_pro_hud_font5x7[64][7];

/* Stability grades */
enum {
    PRO_M1_STAB_RAIL   = 0u, /* Near ±639 rail or high-velocity jerk */
    PRO_M1_STAB_DRIFT  = 1u, /* Mid-stroke drift; caution for slow shutter */
    PRO_M1_STAB_STEADY = 2u, /* Centered & smooth; Zero-Shake golden window */
    PRO_M1_STAB_STILL  = 3u  /* Tripod / braced dead-still */
};

/* HUD display modes (cycled by Red Movie Rec Button in Still C1) */
enum {
    PRO_M1_HUD_OFF     = 0u, /* Disabled */
    PRO_M1_HUD_AUTO    = 1u, /* Default: active in C1, or on IBIS rail / tilt warn */
    PRO_M1_HUD_ALWAYS  = 2u  /* Always show compact telemetry pill in REC Live View */
};

/* ============================================================================
 * 3. Shared Persistent State & Host-Testable HAL
 * ============================================================================ */

typedef struct {
    int16_t  x;               /* Live IBIS X stroke (-639..+639) */
    int16_t  y;               /* Live IBIS Y stroke (-639..+639) */
    int16_t  roll;            /* Live IBIS Roll offset */
    uint16_t ntc_adc;         /* Live IBIS/sensor thermistor ADC */
    uint32_t ibis_mode;       /* 0=OFF/Menu, 1=Continuous, 2=Shooting-Only */
    uint8_t  still_flags;     /* 1 if IBIS sub-MCU reports stillness (+0x1b7/+0x1ba/+0x1bb) */
    uint8_t  margin_pct;      /* 0..100 % remaining mechanical stroke headroom */
    uint8_t  grade;           /* PRO_M1_STAB_* (0..3) */
    uint8_t  rail_active;     /* 1 if |x| >= 560 or |y| >= 560 */
    uint32_t vel_xy;          /* |dx| + |dy| per sample */
    uint32_t jitter_ema;      /* Smoothed handheld jitter EMA (0..2000) */
    uint32_t rail_hit_count;  /* Cumulative near-rail warnings */
    int16_t  level_roll_ddeg; /* Signed Roll in 0.1 deg (-1800..+1800), -32768=invalid */
    int16_t  level_pitch_ddeg;/* Signed Pitch in 0.1 deg (-900..+900), -32768=invalid */
    uint8_t  level_valid;     /* 1 if LEVELSENS roll/pitch valid */
    uint8_t  tilt_warn;       /* 1 if |pitch| >= 6.0 deg */
    uint8_t  has_prev;        /* 1 after first sample (prevents boot-tick vel spike!) */
    uint8_t  ois_sw_off;      /* v0.4.25 (was pad, 0 ABI shift): 1 = menu IS!=OFF, in_blur==0, lens OIS SW OFF */
} ProM1IbisState;

typedef struct {
    uint32_t fb_addr;
    uint32_t pill_hash;
    uint32_t sent_col;
    uint16_t sent_x;
    uint16_t sent_y;
    uint8_t  had_pill;
    uint8_t  had_tilt_guides;
    uint8_t  valid;
    uint8_t  pad;
} ProM1OsdBufTrack;

typedef struct {
    uint32_t magic;
    uint32_t initialized;

    /* KEY_LIGHT short-flick Soft-Sleep / long-hold Backlight state */
    uint32_t light_press_tick;
    uint8_t  light_held;
    uint8_t  light_long_fired;
    uint8_t  hud_mode;              /* PRO_M1_HUD_* (default AUTO) */
    uint8_t  zero_shake_enabled;    /* opt-in, C1 only, exposure >= 1/30 s */

    /* 1-hour idle + <=15% battery Soft-Sleep watchdog */
    uint32_t sleep_enter_tick;
    uint32_t force_cold_off_req;    /* 1 = watchdog requested stock cold power-off */
    uint32_t cold_off_posted_tick;

    /* Counters & Telemetry */
    uint32_t light_sleep_triggers;
    uint32_t light_bl_toggles;
    uint32_t sleep_timeout_offs;
    uint32_t sleep_lowbatt_offs;
    uint32_t zero_shake_waits;
    uint32_t zero_shake_improved;
    uint32_t last_s2_wait_ms;
    uint32_t ai_trigger_seq;        /* Incremented by configured real GFX100S AI button in Still C1 */
    uint8_t  last_mode_dial;        /* Live Mode Dial byte (5 = C1) */
    uint8_t  last_batt_pct;
    int16_t  last_batt_temp_c;

    /* Real-time IBIS & Level telemetry */
    ProM1IbisState ibis;

    /* Ping-pong OSD tracker (4 slots) */
    ProM1OsdBufTrack osd_trk[4];
    uint8_t          osd_trk_next;
    uint8_t          pad_align;
    uint16_t         ai_btn_ev_id;  /* Real GFX100S button ev_id (default PRO_M1_EVT_KEY_FN3 = 0x0037) */
} ProM1SharedState;

_Static_assert(PRO_M1_SHARED_ADDR + sizeof(ProM1SharedState) <= PRO_COLD_BOOT_AI_OVL_GATE_ADDR,
               "ProM1SharedState must not overlap 0x0089BFF0..0x0089BFFF cold-boot gates");

/* v0.4.25 Refcounted S1 / AF-C Dynamic System Fabric /3 state (R3-1A-P2-1: A/B-shared SDRAM 0x0089BFD0) */
#define PRO_M1_S1_FAB_STATE_ADDR     0x0089BFD0u
typedef struct {
    volatile uint32_t active;        /* 0=released, 1=voted, 2=voting, 3=release pending/running */
    uint32_t          boost_count;   /* Total 0->1 transitions */
    uint32_t          release_count; /* Total 1->0 transitions */
    int32_t           last_rc;
} ProM1FabBoostState;
_Static_assert(sizeof(ProM1FabBoostState) == 16u, "ProM1FabBoostState must fit 0x0089BFD0..0x0089BFDF");
_Static_assert(0x0089B800u + sizeof(ProM1SharedState) <= PRO_M1_S1_FAB_STATE_ADDR,
               "ProM1SharedState must not overlap 0x0089BFD0 ProM1FabBoostState");

void     gfx_pro_m1_s1_fab_force_release(void);

uint8_t  gfx_pro_m1_s1_fab_eval_want(uint8_t ui_mode, uint8_t stock_menu, uint8_t is_movie,
                                     uint8_t is_sleeping, uint8_t s1_held,
                                     uint8_t focus_mode, uint8_t af_status);
uint32_t gfx_pro_m1_s1_fab_sync(ProM1FabBoostState *fb, uint8_t want_boost,
                                int (*bus_dvfs_fn)(uint32_t, uint32_t));
uint8_t  gfx_pro_m1_boost_should_post(uint8_t want_b, uint8_t cur_prof,
                                      uint8_t ui_mode, uint8_t is_mov,
                                      uint8_t sleeping, uint8_t stock_menu,
                                      uint8_t in_blur, uint8_t faulted,
                                      uint16_t sm2d_state);

typedef struct {
    uint32_t (*get_tick_10ms)(void *ctx);
    void     (*delay_10ms)(uint32_t ticks, void *ctx);
    void     (*toggle_backlight)(void *ctx);
    void     (*post_ui_event)(uint32_t ev_id, uint32_t sub, void *ctx);
    uint8_t  (*get_ui_mode)(void *ctx);
    uint8_t  (*get_mode_dial)(void *ctx);
    uint8_t  (*is_movie_switch)(void *ctx);
    void     (*read_ibis_hw)(int16_t *x, int16_t *y, int16_t *r, uint32_t *mode,
                             uint8_t *still, uint16_t *ntc,
                             int32_t *roll_raw, int32_t *pitch_raw, void *ctx);
    void     (*read_power_hw)(uint8_t *batt_valid, uint8_t *soc_pct,
                              int16_t *temp_c, uint8_t *usbc_pd, void *ctx);
    int      (*enter_soft_sleep_mode)(uint8_t ui_mode, void *ctx);
    int      (*is_sleeping)(void *ctx);
    int      (*call_stock_cold_apo)(uint8_t ui_mode, void *ctx);
    int      (*handle_apo_timeout)(uint8_t apo_ui_mode, void *ctx);
    void     *ctx;
} ProM1HalOps;

/* ============================================================================
 * 4. Public Deterministic Core API (Host-Testable + Bare-Metal ARMv7)
 * ============================================================================ */

void     gfx_pro_m1_init_state(ProM1SharedState *st);
uint8_t  gfx_pro_m1_slow_shutter(int32_t dotlcd_ss);
uint8_t  gfx_pro_m1_claim_boost_post(uint32_t *last_tick, uint32_t now);
uint8_t  gfx_pro_m1_swallow_sleep_touch(volatile uint32_t *ev_buf, uint32_t action,
                                        uint32_t (*lockout)(uint32_t));
void     gfx_pro_m1_poll_aux_keys(ProM1SharedState *st, const ProM1HalOps *hal,
                                   const volatile uint32_t *words, uint32_t ev_id);
uint32_t gfx_pro_m1_ibis_update(ProM1SharedState *st, const ProM1HalOps *hal);
uint32_t gfx_pro_m1_process_ui_event(ProM1SharedState *st, const ProM1HalOps *hal,
                                     uint32_t *ev_id_inout, uint32_t ev_sub,
                                     uint16_t mod_flags);
uint32_t gfx_pro_m1_watchdog_tick(ProM1SharedState *st, const ProM1HalOps *hal);
uint32_t gfx_pro_m1_handle_apo_override(ProM1SharedState *st, const ProM1HalOps *hal,
                                        uint8_t apo_ui_mode);

/* Pure ABGR8888 HUD renderer (host-testable on mock canvas + live LCDC1!) */
uint32_t gfx_pro_m1_render_hud_abgr(ProM1SharedState *st, uint32_t *fb,
                                    uint32_t fb_addr, int stride_px, int w, int h,
                                    uint8_t in_rec_live, uint8_t stock_menu_open);

uint32_t gfx_pro_m1_eval_mid_stack_abort(uint32_t frames_done, uint32_t busy,
                                         uint8_t cur_dial, uint8_t *stack_dial_inout,
                                         uint8_t ui_mode, uint8_t stock_menu,
                                         uint8_t is_mov, uint8_t sleeping);

/* v0.4.24 Host-Testable 20 Hz Telemetry, A-B DOF, Safe-SS, Dual-Face & AI AUTO FAST Sync */
void     gfx_pro_m1_v424_sync_telemetry(ProM1SharedState *st,
                                        ProAiSharedState *ai,
                                        uint32_t now_tick,
                                        uint8_t ui_mode,
                                        uint8_t stock_menu,
                                        uint8_t is_movie,
                                        uint8_t sleeping,
                                        int32_t dotlcd_ss_out,
                                        uint8_t ai_auto_fast_menu_val);
/* KB-Aud-5A P0-3 (V9): Drain any deferred disarm latched while g_pro_lnd_dgo_state.busy==1u.
 * Returns 1 if a pending disarm executed now (busy==0), 0 if none pending or still busy. */
uint32_t gfx_pro_m1_service_pending_disarm(void);

#ifdef PRO_M1_HOST_TEST
void     gfx_pro_m1_host_set_shutter(int32_t dotlcd_ss);
void     gfx_pro_m1_host_set_wf_hud(uint8_t wf_hud);
void     gfx_pro_m1_host_set_tick_10ms(uint32_t tick_10ms);
void     gfx_pro_m1_host_set_pb_single_ok(uint8_t ok);
void     gfx_pro_m1_host_set_stock_menu(uint8_t open);
void     gfx_pro_m1_host_set_no_raw(uint8_t no_raw);
void     gfx_pro_m1_host_set_ae_bkt_frames(uint8_t bkt_frames);
const char *gfx_pro_m1_host_last_row2_line(void);
#endif

/* v0.4.12 Optical Keystone safe-crop inset (px per side on osd_w) from pitch & focal length */
uint32_t gfx_pro_m1_keystone_inset_px(int16_t pitch_ddeg, uint16_t focal_mm_x10, int32_t osd_w);

/* F6 + P1-4: Host-testable debounced HW key-bitmap ([0x01CBF500]) S1/S2 edge & sleep-wake detector */
typedef struct {
    uint8_t  prev_s1;
    uint8_t  prev_s2;
    uint8_t  was_sleeping;     /* 1 once sleep-entry S1 baseline has been latched */
    uint8_t  sleep_s1_latched; /* Debounced S1 level tracked while sleeping */
    uint32_t last_s2_fire_tick;
} ProM1HwShutterEdgeState;

typedef struct {
    void (*on_s1_press)(uint32_t shutter_mode, void *ctx);
    void (*on_s1_release)(void *ctx);
    void (*on_s2_rise)(uint32_t now_tick, void *ctx);
    void (*on_sleep_s1_wake)(void *ctx);
    void *ctx;
} ProM1HwShutterOps;

uint32_t gfx_pro_m1_poll_hw_shutter_bits(ProM1HwShutterEdgeState *es,
                                         uint32_t key_word0,
                                         uint32_t now_tick,
                                         uint8_t ui_mode,
                                         uint8_t is_movie,
                                         uint8_t is_sleeping,
                                         uint32_t shutter_mode,
                                         const ProM1HwShutterOps *ops);

/* Telemetry summary packed into 32-bit word for GXO1 v3 heartbeats */
uint32_t gfx_pro_m1_pack_telem_u32(void);
uint32_t gfx_pro_m1_is_sleeping(void);
uint32_t gfx_pro_m1_read_shutter_mode(void);
uint32_t gfx_pro_m1_is_burst_or_stack_busy(void);
void     gfx_pro_m1_bg_tick(void);

/* ============================================================================
 * 5. Live Firmware Hook Entrypoints (A/B Trampoline Targets)
 * ============================================================================ */
int      gfx_pro_m1_wrap_apo_rec(void);
int      gfx_pro_m1_wrap_apo_play(void);
int      gfx_pro_m1_wrap_apo_setup_rec(void);
int      gfx_pro_m1_wrap_apo_setup_play(void);
void     gfx_pro_m1_ui_event_hook(void);
int32_t  gfx_pro_m1_toplcd_flush_hook(uint32_t arg);
void     gfx_pro_m1_lcdc1_trampoline(void);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_M1_COPILOT_H */
