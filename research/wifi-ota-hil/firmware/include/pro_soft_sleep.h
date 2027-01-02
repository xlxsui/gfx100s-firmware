/*
 * GFX100S (Firmware 2.13) DRAM-Preserving Soft-Sleep Engine (`pro_soft_sleep.h`)
 *
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Intercepts ONLY the stock Auto Power Off inactivity timeout (`0xA002` ->
 * `TSK_UI` FSM 0 Symbol 42) so RAM-booted patched firmware transitions into
 * DRAM-preserving Soft-Sleep (Rear LCD + EVF panels/backlights OFF via
 * `TSK_LCDEVF`, `RECCONT` live-view sensor/ISP throttled via stock
 * `eStudioPowerSave`, thread-safe queued Top Sub-LCD refresh via `0x0124BF54`
 * so `TSK_DOTLCD` stamps `[ SOFT SLEEP ]` on its own thread, and Cortex-A7
 * cores idling in ThreadX `WFI`) instead of cutting LPDDR4 DRAM power via
 * `TSK_SYSCONT` -> `0x011D9FE4` and cold-booting stock NAND flash.
 *
 * Wakes in < 0.5 s on Shutter `S1` half-press (passing `S1` straight through
 * so AF/AE metering engages immediately) or any physical button, command dial,
 * eye-sensor, or playback button routed to `TSK_UI`.
 *
 * STRICT HARDWARE & SAFETY LAWS (IMMUTABLE):
 *   1. VFPv4-D16 / Pure Integer ONLY:
 *      - ZERO NEON (`0xF2/F3/F4`), ZERO `D16..D31` / `Q8..Q15`, ZERO VFP usage
 *      - ZERO libc / `*UND*`, ZERO 64-bit EABI division (`__aeabi_uldivmod`)
 *      - ZERO NAND/NOR flash writes, ZERO stock BKUP NVRAM writes
 *   2. Physical ON/OFF Switch Invariant:
 *      - `KEY_POWER` (`ev_id == 6` / `0x2004`, FSM 0 Symbol 2, reason flag
 *        `0x01CC0036`) ALWAYS executes 100% untouched stock cold power-off,
 *        both when awake AND if flipped to OFF while soft-sleeping.
 *   3. Critical Low-Battery & Thermal Cutoff Invariant:
 *      - `UI_EVT_TO_BATTERY_END` (`0xA00B`) and `PWBTEMP_LIMIT` (`0xA05D`)
 *        (FSM 0 Symbol 14 -> `UI_MODE_ACT_FORCE_POWOFF = 20`), active-slot
 *        (body/grip stride 16) `BATT_STS_PREEND` / `BATT_STS_END`, low battery
 *        SOC (<= `min_safe_batt_pct` unless `usbc_valid && usbc_pd`), and
 *        PWB/battery thermal warnings ALWAYS execute 100% untouched stock
 *        cold power-off — including automatic mid-sleep `ACT_FORCE_POWOFF (20)`
 *        escalation if battery or temperature crosses a limit while sleeping.
 *   4. SD Card Sync, Capture & Lens Safety Invariant:
 *      - Active SD card write (`REC_CONT_CRD_STORING_F` across Slot 1 / Slot 2),
 *        active still capture / burst / bulb / sub-dialog (`0x01F51394 != -1`),
 *        active movie recording, or `UI_SUBMODE_LOCK` ALWAYS defers Soft-Sleep
 *        and re-arms the stock Auto Power Off timer (`0x020AF1A8`).
 */

#ifndef GFX100S_PRO_SOFT_SLEEP_H
#define GFX100S_PRO_SOFT_SLEEP_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * Disassembly-Verified GFX100S v2.13 Firmware Addresses & Hook Words
 * ========================================================================= */

/*
 * Hook Group A: 4 Pure-C Word Patches in `TSK_UI` FSM 0 Action Table
 * (`0x026F34BC + act_idx * 4`) for Symbol 42 (`UI_EVT_TO_AUTO_POWER_OFF`).
 * Stock functions remain untouched in RAM for zero-trampoline cold pass-through.
 */
#define PRO_SS_FW_FSM0_ACT_BASE             0x026F34BCu
#define PRO_SS_FW_FSM0_APO_SLOT_REC         0x026F36C0u /* act_idx 129 (UI_MODE 3 REC) */
#define PRO_SS_FW_FSM0_APO_SLOT_PLAY        0x026F36C4u /* act_idx 130 (UI_MODE 4 PLAY) */
#define PRO_SS_FW_FSM0_APO_SLOT_SETUP_REC   0x026F36C8u /* act_idx 131 (UI_MODE 5 SETUP_REC) */
#define PRO_SS_FW_FSM0_APO_SLOT_SETUP_PLAY  0x026F36CCu /* act_idx 132 (UI_MODE 6 SETUP_PLAY) */

#define PRO_SS_FW_STOCK_APO_REC_FN          0x01F77260u /* push {r11, lr} = 0xE92D4800 */
#define PRO_SS_FW_STOCK_APO_PLAY_FN         0x01F772ECu /* push {r11, lr} = 0xE92D4800 */
#define PRO_SS_FW_STOCK_APO_SETUP_REC_FN    0x01F77330u /* push {r11, lr} = 0xE92D4800 */
#define PRO_SS_FW_STOCK_APO_SETUP_PLAY_FN   0x01F77374u /* push {r11, lr} = 0xE92D4800 */

/* Stock mode-specific idle checks called at top of 0x01F77260..0x01F77374 (-1 == idle) */
#define PRO_SS_FW_IDLE_CHECK_REC_FN         0x01F51394u
#define PRO_SS_FW_IDLE_CHECK_PLAY_FN        0x01F491ACu
#define PRO_SS_FW_IDLE_CHECK_SETUP_REC_FN   0x01F56718u
#define PRO_SS_FW_IDLE_CHECK_SETUP_PLAY_FN  0x01F6D488u

/* Stock BT / remote / interval hold check inside 0x01F77260 */
#define PRO_SS_FW_UI_GET_SETTING_FN         0x01021470u /* r0=0x3F6, r1=0 -> 1 if active */
#define PRO_SS_FW_APO_BT_ALLOW_FN           0x020CD710u /* returns 0 -> defer & re-arm */
#define PRO_SS_FW_SETTING_BT_HOLD_ID        0x000003F6u

/*
 * Hook Group B: Single-Word `BL` Hook inside `TSK_UI` Event Dequeue `0x020ACA6C`
 * (`0x020ACB0C: ebfffeb9  bl 0x020ac5f8`). Zero collision with `touch_ui_recv`
 * (`0x020ACA9C`), converged on by all normal + debug-logged dequeued events.
 */
#define PRO_SS_FW_UI_EVENT_HOOK_ADDR        0x020ACB0Cu
#define PRO_SS_FW_UI_EVENT_HOOK_EXP_ORIG    0xEBFFFEB9u /* bl 0x020ac5f8 */
#define PRO_SS_FW_UI_EVENT_STOCK_CALLEE     0x020AC5F8u /* void sub_020ac5f8(void) */

/* `TSK_UI` Dequeued Event Buffer (`0x01CB6B70`) */
#define PRO_SS_FW_UI_EVENT_BUF_ADDR         0x01CB6B70u /* +0:u32 id, +4:u32 sub, +8:u16 mod */

/* Stock Auto Power Off Timer Management (`TSK_UI` Timer ID 3) */
#define PRO_SS_FW_APO_TIMER_CANCEL_FN       0x020AE2F0u /* void apo_timer_cancel(void) */
#define PRO_SS_FW_APO_TIMER_ARM_FN          0x020AE304u /* void apo_timer_arm(void) */
#define PRO_SS_FW_APO_REARM_ACTIVITY_FN     0x020AF1A8u /* void apo_rearm_on_activity(void) */
#define PRO_SS_FW_APO_TIMER_CB_FN           0x020ADDACu /* posts 0xA002 via 0x0115A664 */

/* Stock `TSK_UI` Context & Shutdown Escalation Entrypoints */
#define PRO_SS_FW_UI_CTX_BASE               0x01CBFB70u
#define PRO_SS_FW_UI_MODE_ADDR              0x01CBFC98u /* u8 [0x01CBFB70 + 0x128] */
#define PRO_SS_FW_UI_SUBMODE_LOCK_ADDR      0x01CBFCA2u /* u8 [0x01CBFB70 + 0x132] */
#define PRO_SS_FW_REASON_APO_FLAG_ADDR      0x01CC0035u /* u8 [0x01CBFB70 + 0x4C5] */
#define PRO_SS_FW_REASON_KEY_PWR_FLAG_ADDR  0x01CC0036u /* u8 [0x01CBFB70 + 0x4C6] */
#define PRO_SS_FW_UI_PRE_POWOFF_FN          0x02124124u /* void ui_pre_powoff(uint32_t act) */
#define PRO_SS_FW_UI_ACT_TRANSITION_FN      0x0211E39Cu /* void ui_act_transition(uint32_t act) */
#define PRO_SS_FW_UI_ACT_POWOFF             18u         /* Normal APO / KEY_POWER transition */
#define PRO_SS_FW_UI_ACT_FORCE_POWOFF       20u         /* Critical batt/thermal (0x01F757E4) */

/* Stock Display / Backlight (`TSK_LCDEVF` TID 66) & Built-In `eStudioPowerSave` */
#define PRO_SS_FW_LCDEVF_CTRL_FN            0x01252A40u /* int(u32 tgt, u32 st, void(*cb)(void)) */
#define PRO_SS_FW_LCDEVF_STATE_BASE         0x018A4150u
#define PRO_SS_FW_LCDEVF_LCD_ON_ADDR        0x018A4186u /* u8 [0x018A4150 + 0x36]: 1=LCD on */
#define PRO_SS_FW_LCDEVF_EVF_ON_ADDR        0x018A4188u /* u8 [0x018A4150 + 0x38]: 1=EVF on */
#define PRO_SS_FW_STUDIO_ECO_SET_FN         0x0115D498u /* void eStudioPowerSave_set(int en) */
#define PRO_SS_FW_STUDIO_ECO_FLAG_ADDR      0x01C9845Du /* u8 [0x01C97EB8 + 0x5A5] */

/* `TSK_LCDEVF` target & state constants (`0x01252A40`) */
#define PRO_SS_LCDEVF_TARGET_LCD            1u
#define PRO_SS_LCDEVF_TARGET_EVF            2u
#define PRO_SS_LCDEVF_TARGET_BOTH           3u
#define PRO_SS_LCDEVF_STATE_OFF             0u
#define PRO_SS_LCDEVF_STATE_ON              2u
#define PRO_SS_LCDEVF_STATE_POWERDOWN       6u

/* Stock SD Card Write / Media Storing & Movie Recording Busy Flags (Read-Only) */
#define PRO_SS_FW_CRD_STORING_SLOT1_ADDR    0x0186DA30u /* u8 REC_CONT_CRD_STORING_F slot 0 */
#define PRO_SS_FW_CRD_STORING_SLOT2_ADDR    0x0186DC80u /* u8 REC_CONT_CRD_STORING_F slot 1 */
#define PRO_SS_FW_CRD_STORING_MIR1_ADDR     0x01C76D2Cu /* u8 RECCONT mirror slot 0 */
#define PRO_SS_FW_CRD_STORING_MIR2_ADDR     0x01C76F7Cu /* u8 RECCONT mirror slot 1 */
/* Verified Movie Switch & Active Recording State (#399: 0x01C65B6C was eMfexpandmagVal!) */
#define PRO_SS_FW_MOVIE_SW_WORD_ADDR        0x01CBF518u /* u32 TSK_UI keymask, bit 26 = MOVIE */
#define PRO_SS_FW_MOVIE_SW_BIT              0x04000000u
#define PRO_SS_FW_LAST_SCR_NO_ADDR          0x01CC6424u /* u16 eLastScrNo */
#define PRO_SS_SCR_MOVIE_REC                0x0208u     /* Active movie recording screen */

/*
 * Verified Live Battery (Body + VG-GFX100S Grip Slot Stride 16), USB-C PD &
 * Thermal RAM Addresses (`0x0121555C` active-slot layout; Read-Only)
 */
#define PRO_SS_FW_USBC_VALID_ADDR           0x01878F68u /* u8: 1 = SubCPU batt/USB-C telem valid */
#define PRO_SS_FW_BATT_PRESENT_ADDR         0x01878F6Cu /* u8: 1 = smart NP-W235 present */
#define PRO_SS_FW_USBC_PD_PWR_ADDR          0x01878F72u /* u8: 1 = USB-C PD external supply */
#define PRO_SS_FW_BATT_CTX_ADDR             0x01C5F0E0u
#define PRO_SS_FW_BATT_SLOT_OFF             0x0051u     /* u8: active slot 0=body, 1=grip */
#define PRO_SS_FW_BATT_SOC_PCT_OFF          0x0054u     /* u32: 0..100 % */
#define PRO_SS_FW_BATT_STS_OFF              0x005Cu     /* u8: +slot*16 -> BATT_STS_* */
#define PRO_SS_FW_BATT_THERM_STS_OFF        0x005Du     /* u8: +slot*16 -> 0=NORM,1=HIGH,2=LIMIT */
#define PRO_SS_FW_BATT_TEMP_C_S16_OFF       0x00C8u     /* s16: battery deg C */
#define PRO_SS_FW_THERM_WARN_PTR_ADDR       0x01A45F60u /* *(u32*) -> +0x6A7 PWB, +0x6B1 BAT */
#define PRO_SS_FW_THERM_PWB_WARN_OFF        0x06A7u
#define PRO_SS_FW_THERM_BAT_WARN_OFF        0x06B1u

/*
 * Thread-Safe Top Sub-LCD (`TSK_DOTLCD`, Queue #158 msg `0x18F9`) Refresh API:
 * `0x0124BF54(x, y, w, h, flag, cb)` posts to `TSK_DOTLCD` without racing on
 * `TSK_DOTLCD`-private `0x0124C9F4` or lock-free SPI DMA buffer `0x0189F418`.
 */
#define PRO_SS_FW_DOTLCD_BG_FLAG_ADDR       0x0187AFB3u /* u8: 1=Black BG, 0=White BG */
#define PRO_SS_FW_DOTLCD_FB_ADDR            0x0187AFB4u /* 38 * 230 = 8,740 B (TSK_DOTLCD-owned) */
#define PRO_SS_FW_DOTLCD_UPDATE_RECT_FN     0x0124BF54u /* int32_t(x,y,w,h,flag,cb) -> Q#158 */
#define PRO_SS_DOTLCD_WIDTH                 304u
#define PRO_SS_DOTLCD_HEIGHT                230u
#define PRO_SS_DOTLCD_STRIDE                38u

/* Verified `TSK_UI` Modes (`0x01CBFC98`) */
enum {
    PRO_SS_UI_MODE_REC          = 3u,
    PRO_SS_UI_MODE_PLAY         = 4u,
    PRO_SS_UI_MODE_SETUP_REC    = 5u,
    PRO_SS_UI_MODE_SETUP_PLAY   = 6u,
    PRO_SS_UI_MODE_WIFI         = 7u,
    PRO_SS_UI_MODE_SLEEP        = 13u,
    PRO_SS_UI_MODE_POWOFF       = 14u,
    PRO_SS_UI_MODE_FORCE_POWOFF = 15u
};

/* Verified `TSK_UI` Event IDs (`*(u32*)0x01CB6B70`) */
enum {
    PRO_SS_EVT_NONE                 = 0x0000u,
    PRO_SS_EVT_KEY_EXE_OK           = 0x0001u,
    PRO_SS_EVT_KEY_POWER            = 0x0006u, /* Physical ON/OFF switch! */
    PRO_SS_EVT_KEY_S1               = 0x0007u, /* Shutter S1 half-press! */
    PRO_SS_EVT_KEY_S2               = 0x0008u, /* Shutter S2 full-press! */
    PRO_SS_EVT_KEY_DISP_BACK        = 0x0009u,
    PRO_SS_EVT_KEY_EVF_LCD          = 0x001Fu, /* VIEW MODE button (31) */
    PRO_SS_EVT_KEY_EYE_SENSOR       = 0x002Cu, /* EVF proximity eye sensor (44) */
    PRO_SS_EVT_KEY_POWER_ALT        = 0x2004u, /* Physical ON/OFF alt code! */
    PRO_SS_EVT_KEY_PLAY             = 0x3000u, /* Playback button (12288) */
    PRO_SS_EVT_TO_AUTO_POWER_OFF    = 0xA002u, /* Stock Auto Power Off timeout! */
    PRO_SS_EVT_TO_ZOOM_AUTO_PWROFF  = 0xA004u, /* Zoom + Auto Power Off timeout */
    PRO_SS_EVT_TO_BATTERY_END       = 0xA00Bu, /* Critical low-battery cutoff! */
    PRO_SS_EVT_TO_STUDIO_ECO_START  = 0xA02Du, /* Stock STUDIO_ECO timer */
    PRO_SS_EVT_TO_THERMAL_LIMIT     = 0xA05Du  /* Critical PWBTEMP/BATTTEMP cutoff! */
};

/* Event `mod_flags` (`*(u16*)0x01CB6B78`) */
#define PRO_SS_MOD_KEY_PRESS                0x0000u
#define PRO_SS_MOD_KEY_RELEASE              0x0800u

/* Stock `BATT_STS_*` values (`0x01C5F0E0 + 0x5C + slot*16`) */
enum {
    PRO_SS_BATT_STS_PREEND = 5u,
    PRO_SS_BATT_STS_END    = 6u,
    PRO_SS_BATT_STS_AC     = 10u /* Guarded: boot init 0x01214690 writes 10 before sample! */
};

/* Default Safety Thresholds */
#define PRO_SS_DEFAULT_MIN_SAFE_BATT_PCT    10u /* <= 10% on battery -> stock cold off */
#define PRO_SS_DEFAULT_CRIT_ESCALATE_PCT    5u  /* <=  5% mid-sleep  -> stock cold off */
#define PRO_SS_MAX_SAFE_BAT_TEMP_C          50  /* >= 50 C battery   -> stock cold off */

/* =========================================================================
 * State Machine & Decision Types
 * ========================================================================= */
typedef enum GfxProSoftSleepState {
    PRO_SS_STATE_AWAKE         = 0, /* Normal operation */
    PRO_SS_STATE_SLEEPING      = 1, /* DRAM-preserving Soft-Sleep active */
    PRO_SS_STATE_COLD_SHUTDOWN = 2  /* Escalated / passed through to stock cold off */
} GfxProSoftSleepState;

typedef enum GfxProSoftSleepApoAction {
    PRO_SS_APO_ENTERED_SOFT_SLEEP = 0, /* Intercepted 0xA002 -> Soft-Sleep active */
    PRO_SS_APO_ALREADY_SLEEPING   = 1, /* Idempotent no-op (already sleeping) */
    PRO_SS_APO_DEFERRED_BUSY      = 2, /* Busy (SD/capture/movie/UI) -> timer re-armed */
    PRO_SS_APO_PASSTHROUGH_COLD   = 3  /* Disabled or unsafe -> 100% stock cold off */
} GfxProSoftSleepApoAction;

typedef enum GfxProSoftSleepEventAction {
    PRO_SS_EV_PASS_AWAKE          = 0, /* Not sleeping -> untouched event */
    PRO_SS_EV_IGNORE_WHILE_ASLEEP = 1, /* Non-wake background tick while sleeping */
    PRO_SS_EV_WAKE_PASSTHROUGH    = 2, /* Instant wake + pass event (e.g. S1/PLAY/EYE) */
    PRO_SS_EV_WAKE_SWALLOW        = 3, /* Instant wake + swallow wake-only tap */
    PRO_SS_EV_COLD_OFF_SWITCH     = 4, /* Physical ON/OFF switch -> stock cold off! */
    PRO_SS_EV_COLD_OFF_CRITICAL   = 5  /* Battery/thermal critical -> stock cold off! */
} GfxProSoftSleepEventAction;

typedef enum GfxProSoftSleepBypassReason {
    PRO_SS_BYPASS_NONE            = 0,
    PRO_SS_BYPASS_DISABLED        = 1,
    PRO_SS_BYPASS_PHYSICAL_SWITCH = 2,
    PRO_SS_BYPASS_LOW_BATTERY     = 3,
    PRO_SS_BYPASS_THERMAL_LIMIT   = 4,
    PRO_SS_BYPASS_UNSUPPORTED_UI  = 5
} GfxProSoftSleepBypassReason;

/* =========================================================================
 * Configuration, Hardware Snapshot, HAL & Diagnostics (Zero BKUP Writes!)
 * ========================================================================= */
typedef struct GfxProSoftSleepConfig {
    uint8_t enabled;                  /* 1 = intercept Auto Power Off -> Soft-Sleep */
    uint8_t enable_studio_eco_lv;     /* 1 = throttle LV via stock eStudioPowerSave in REC */
    uint8_t show_toplcd_badge;        /* 1 = request TSK_DOTLCD refresh for [SOFT SLEEP] */
    uint8_t swallow_non_s1_wake_key;  /* 1 = swallow non-S1 wake button tap; S1 always passes */
    uint8_t wake_on_eye_sensor;       /* 1 = EVF eye sensor (ev_id=44) wakes camera */
    uint8_t min_safe_batt_pct;        /* Battery % floor to enter Soft-Sleep (default 10%) */
    uint8_t crit_escalate_batt_pct;   /* Mid-sleep auto-cold-off floor (default 5%) */
    uint8_t reserved;
} GfxProSoftSleepConfig;

typedef struct GfxProSoftSleepHwSnapshot {
    uint8_t  ui_mode;                 /* 0x01CBFC98 (3=REC, 4=PLAY, 5=SETUP_REC, 6=SETUP_PLAY) */
    uint8_t  ui_submode_lock;         /* 0x01CBFCA2 (!=0 during submode transition) */
    uint8_t  key_power_off_latched;   /* 0x01CC0036 (!=0 when physical OFF switch used) */
    uint8_t  sd_write_active;         /* REC_CONT_CRD_STORING_F (Slot 1 | Slot 2) */
    uint8_t  movie_rec_active;        /* 1 when movie state != idle (0 / 12) */
    uint8_t  ui_mode_busy;            /* 1 when stock mode idle check != -1 or BT hold */
    uint8_t  lcd_panel_on;            /* 0x018A4186 (1 = Rear LCD active before sleep) */
    uint8_t  evf_panel_on;            /* 0x018A4188 (1 = EVF OLED active before sleep) */
    uint8_t  studio_eco_active;       /* 0x01C9845D current eStudioPowerSave state */
    uint8_t  external_power_active;   /* 1 = verified usbc_valid && usbc_pd external power */
    uint8_t  batt_gauge_valid;        /* 1 = usbc_valid && batt_present && soc <= 100 */
    uint8_t  batt_slot;               /* 0 = body battery, 1 = VG-GFX100S battery grip */
    uint8_t  batt_soc_pct;            /* 0..100 % */
    uint8_t  batt_sts;                /* active-slot BATT_STS_* (+0x5C + slot*16) */
    uint8_t  batt_therm_sts;          /* active-slot BATT_THERM_STS_* (+0x5D + slot*16) */
    uint8_t  pwb_therm_warn;          /* *(0x01A45F60)+0x6A7 (1 = board temp warn/limit) */
    uint8_t  bat_therm_warn;          /* *(0x01A45F60)+0x6B1 (1 = batt temp warn/limit) */
    uint8_t  reserved_u8;
    int16_t  batt_temp_c;             /* 0x01C5F1A8 deg C */
} GfxProSoftSleepHwSnapshot;

typedef struct GfxProSoftSleepHalOps {
    void (*read_snapshot)(uint8_t apo_ui_mode, GfxProSoftSleepHwSnapshot *out);
    int  (*call_stock_apo_handler)(uint8_t apo_ui_mode);
    void (*rearm_apo_timer)(void);
    int  (*lcdevf_set_power)(uint32_t target, uint32_t state);
    void (*set_studio_eco)(int enable);
    void (*trigger_stock_cold_powoff)(uint8_t bypass_reason);
    void (*request_toplcd_refresh)(void);
} GfxProSoftSleepHalOps;

typedef struct GfxProSoftSleepStats {
    uint32_t soft_sleep_enter_count;
    uint32_t wake_count;
    uint32_t wake_s1_count;
    uint32_t deferred_busy_count;
    uint32_t cold_passthrough_count;
    uint32_t physical_switch_off_count;
    uint32_t critical_battery_off_count;
    uint32_t critical_thermal_off_count;
    uint32_t double_trigger_ignored_count;
    uint32_t last_wake_ev_id;
    uint8_t  last_bypass_reason;      /* GfxProSoftSleepBypassReason */
    uint8_t  saved_panel_mask;        /* 1=LCD, 2=EVF, 3=BOTH (never 0 while sleeping) */
    uint8_t  studio_eco_owned;        /* 1 if Soft-Sleep enabled eStudioPowerSave */
    uint8_t  toplcd_refresh_pending;  /* 1 if [SOFT SLEEP] badge active for TSK_DOTLCD */
} GfxProSoftSleepStats;

/* =========================================================================
 * Public Control, Inspection & Test API
 * ========================================================================= */
void gfx_pro_soft_sleep_init(void);
void gfx_pro_soft_sleep_set_config(const GfxProSoftSleepConfig *cfg);
void gfx_pro_soft_sleep_get_config(GfxProSoftSleepConfig *out_cfg);
void gfx_pro_soft_sleep_set_enabled(uint8_t enabled);
uint8_t gfx_pro_soft_sleep_is_enabled(void);

GfxProSoftSleepState gfx_pro_soft_sleep_get_state(void);
int gfx_pro_soft_sleep_is_sleeping(void);
int gfx_pro_soft_sleep_should_draw_toplcd_badge(void);
void gfx_pro_soft_sleep_get_stats(GfxProSoftSleepStats *out_stats);

/* Override HAL ops for deterministic host ASan+UBSan testing (NULL restores default) */
void gfx_pro_soft_sleep_set_hal(const GfxProSoftSleepHalOps *hal);

/* Core deterministic state-machine entrypoints */
GfxProSoftSleepApoAction gfx_pro_soft_sleep_handle_apo_timeout(uint8_t apo_ui_mode);
GfxProSoftSleepEventAction gfx_pro_soft_sleep_handle_ui_event(uint32_t *ev_id_inout,
                                                              uint32_t ev_sub,
                                                              uint16_t mod_flags);

/*
 * Thread-safe helper to be called ONLY on `TSK_DOTLCD` (inside
 * `gfx_pro_toplcd_flush_hook`) when `gfx_pro_soft_sleep_should_draw_toplcd_badge()`
 * returns non-zero: stamps `[ SOFT SLEEP ]` onto `0x0187AFB4` with zero cross-task
 * SPI DMA race and zero stale snapshot restore.
 */
void gfx_pro_soft_sleep_stamp_toplcd_badge(uint8_t *fb_rot180);

/* =========================================================================
 * Live Firmware Zero-Assembly Hook Entrypoints (GFX100S v2.13)
 * ========================================================================= */
int  gfx_pro_soft_sleep_wrap_apo_rec(void);        /* Word patch @ 0x026F36C0 */
int  gfx_pro_soft_sleep_wrap_apo_play(void);       /* Word patch @ 0x026F36C4 */
int  gfx_pro_soft_sleep_wrap_apo_setup_rec(void);  /* Word patch @ 0x026F36C8 */
int  gfx_pro_soft_sleep_wrap_apo_setup_play(void); /* Word patch @ 0x026F36CC */
void gfx_pro_soft_sleep_ui_event_hook(void);       /* BL hook    @ 0x020ACB0C */

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_SOFT_SLEEP_H */
