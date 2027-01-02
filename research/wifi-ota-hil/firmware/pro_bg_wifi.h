/*
 * GFX100S v2.13 Boot-Time Silent Background Wi-Fi STA Auto-Connect (`pro_bg_wifi.h`)
 *
 * Brings up BCM43438 STA + KASAGO DHCP automatically after boot in normal shooting
 * and playback modes (`sys_mode=1`, `ui_mode=3/4`) using the camera's own saved
 * hotspot credentials — without ever entering Fujifilm's "PC 联机拍摄" mode!
 *
 * Strictly freestanding ARMv7-A VFPv4-D16 pure-integer C:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math
 *   - ZERO libc / *UND*, ZERO 64-bit EABI division, ZERO heap / malloc
 *   - ZERO internal NOR writes, ZERO stock BKUP NVRAM writes
 *   - ZERO BCM43438 driver edits (uses 100% stock Fujifilm STA bring-up/teardown)
 *   - Yields to stock PCSS, mobile WLAN and PTP/IP before shared radio initialization.
 */

#ifndef GFX100S_PRO_BG_WIFI_H
#define GFX100S_PRO_BG_WIFI_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Permanent Shared State & Worker Layout (survives Slot A <-> Slot B swaps!)
 * ============================================================================ */

#define PRO_BG_WIFI_SHARED_ADDR         0x0089B400u /* 1 KiB inside permanent 0x0089B000..0x0089B7FF */
#define PRO_BG_WIFI_SCRATCH_ADDR        0x04B20000u /* 4 KiB scratch in verified-free 0x04B20000..0x04B2FFFF */
#define PRO_BG_WIFI_SCRATCH_SIZE        4096u
#define PRO_BG_WIFI_STACK_ADDR          0x04B24000u /* 16 KiB permanent stack for gfx-wifi worker */
#define PRO_BG_WIFI_STACK_SIZE          16384u

#define PRO_BG_WIFI_RTOS_TASK_ID        203u        /* MAX_TASK_ID = 250; 202 = gfx-ota */
#define PRO_BG_WIFI_RTOS_TASK_PRIO      14u         /* Lower priority than gfx-ota (13) and UI tasks */

#define PRO_BG_WIFI_STATE_MAGIC         0x46574742u /* 'BGWF' */

/* Verified GFX100S v2.13 Stock STA API & State Addresses */
#define PRO_BG_WIFI_FW_PCSH_SEM_WAIT    0x02572AFCu /* Z28 sole caller at 0x02572BD0 */
#define PRO_BG_WIFI_FW_PREZERO          0x02575590u /* void prezero(void) */
#define PRO_BG_WIFI_FW_WIFI_INIT        0x025750A8u /* void wifi_init(void *cb) [Hook 1: 1-word B, +4] */
#define PRO_BG_WIFI_FW_WIFI_OPEN        0x025750E4u /* int32_t wifi_open(const void *open_cfg_0x88) */
#define PRO_BG_WIFI_FW_WIFI_CLOSE       0x025751F0u /* int32_t wifi_close(const uint32_t *close_cfg_4B) */
#define PRO_BG_WIFI_FW_WIFI_JOIN_L2     0x02576690u /* int32_t wifi_join_l2(u32 mode, const void *cfg, u8 *bssid, u32 len, u32 r4) */
#define PRO_BG_WIFI_FW_JOIN_ARG4_FN     0x025763A4u /* uint32_t get_join_flag(void) (matches stock 0x02574FB8) */
#define PRO_BG_WIFI_FW_DHD_POOL_CLR     0x0438E5D4u /* void dhd_pool_clr(void) [Hook 2: 2-word LDR PC, +8] */
#define PRO_BG_WIFI_FW_WL_PREINIT       0x043BBA1Cu /* void wl_preinit(uint32_t) */
#define PRO_BG_WIFI_FW_WL_OPEN          0x043BBA2Cu /* int32_t wl_open(uint32_t) */
#define PRO_BG_WIFI_FW_AP_TBL_READ      0x0119EE58u /* int32_t read_saved_ap_table(void *dst_0x540) */
#define PRO_BG_WIFI_FW_GET_TID          0x012B6094u /* uint32_t rtos_get_tid(void) */
#define PRO_BG_WIFI_FW_NOR_READY_ADDR   0x0181B200u /* u8: 1 = NOR flash driver initialized (0x0129DF60) */
#define PRO_BG_WIFI_FW_AP_LOADED_ADDR   0x0186F914u /* u8: 1 = 0x0186F91C AP RAM cache loaded */
#define PRO_BG_WIFI_FW_AP_CACHE_ADDR    0x0186F91Cu /* Z28 0x0119EE94..A0, manager +8 */
#define PRO_BG_WIFI_FW_OVL51_LOADED     0x00E20238u /* Z29 descriptor 3 +0x10 */
#define PRO_BG_WIFI_FW_UI_MODE          0x01CBFC98u
#define PRO_BG_WIFI_FW_NEXT_UI_MODE     0x01CBFC9Bu
#define PRO_BG_WIFI_TIMER_TID           0x35u

/* Verified KASAGO DHCP APIs (from 0x025762D0..0x0257636C) */
#define PRO_BG_WIFI_FW_SET_IF_OPT       0x043BC0C0u /* int32_t tfSetInterfaceOption(u32 hdl, u32 opt, const void *val, u32 len) */
#define PRO_BG_WIFI_FW_START_DHCP       0x043BC0D0u /* int32_t tfStartIp(u32 hdl, u32 a, u32 b, u32 flags, u32 dhcp) */
#define PRO_BG_WIFI_FW_GET_IP_CFG       0x043BC134u /* const uint32_t *tfGetIpConfig(u32 hdl, u32 idx) */
#define PRO_BG_WIFI_FW_WLAN_HDL_ADDR    0x03BC52D8u /* u32: active KASAGO interface handle (0 = down) */

/* Verified Stock STA State & Saved Credential RAM Addresses (READ-ONLY!) */
#define PRO_BG_WIFI_FW_STA_CTX_ADDR     0x032A043Cu /* +0x10 u8 linked, +0x14 join_cfg[0x70] */
#define PRO_BG_WIFI_FW_IF_ACTIVE        0x03362FC4u /* 025761AC set, 02576214 clear */
#define PRO_BG_WIFI_FW_L2_DONE_ADDR     0x034EDC44u /* u8: set to 1 by 0x025763D0 callback */
#define PRO_BG_WIFI_FW_L2_OK_ADDR       0x034EDC4Bu /* u8: 1 = L2 assoc succeeded, 0 = failed/dropped */
#define PRO_BG_WIFI_FW_BKUP_SSID_ADDR   0x01C66BB5u /* 32 B saved SSID (+0x20 sec_mode, +0x21 64 B pass) */
#define PRO_BG_WIFI_FW_USB_MODE_ADDR    0x033814C0u /* u8: !=0 when USB-C data/MTP mode active */
#define PRO_BG_WIFI_FW_USB_LINK_ADDR    0x03381590u /* u8: !=0 when USB-C host data link up */
#define PRO_BG_WIFI_FW_VBUS_ADDR        0x01878F84u /* Z20 0x0120BCFC, bit 4 */
#define PRO_BG_WIFI_FW_CHARGING_ADDR    0x01879066u /* Z20 0x0120B1B4, 0x0120B1FC */
#define PRO_BG_WIFI_FW_BATT_SOC_ADDR    0x01C5F134u /* u32: battery SoC 0..100% */

/* Hook Original Opcodes */
#define PRO_BG_WIFI_HOOK_INIT_ORIG      0xE92D4830u /* @ 0x025750A8: push {r4, r5, fp, lr} */
#define PRO_BG_WIFI_HOOK_DHD_ORIG       0xE3072680u /* @ 0x0438E5D4: movw r2, #0x7680 */

/* Timing Constants (10 ms RTOS ticks) */
#define PRO_BG_WIFI_BOOT_GRACE_TICKS    400u        /* 4.0 s after boot before first radio/NOR touch */
#define PRO_BG_WIFI_BACKOFF_0_TICKS     1500u       /* 15 s after first miss */
#define PRO_BG_WIFI_BACKOFF_1_TICKS     3000u       /* 30 s */
#define PRO_BG_WIFI_BACKOFF_2_TICKS     6000u       /* 60 s steady on battery */
#define PRO_BG_WIFI_BACKOFF_PD_TICKS    2000u       /* 20 s steady on USB power */
#define PRO_BG_WIFI_NOCRED_RETRY_TICKS  3000u       /* 30 s re-scan if no saved creds yet */
#define PRO_BG_WIFI_DHCP_MAX_STEPS      80u         /* 80 * 100 ms = 8.0 s bounded DHCP wait */
#define PRO_BG_WIFI_YIELD_WAIT_STEPS    650u        /* ReAud-2 P2-1: 650 * 20 ms = 13.0 s (> 10.2 s stock wifi_join_l2 + teardown) */
#define PRO_BG_WIFI_STOCK_BUSY_TICKS    1500u       /* ReAud-2 P1-1: 15.0 s stock-active cooldown latch (10 ms ticks) */
#define PRO_BG_WIFI_MIN_BATT_PCT        15u         /* Pause at <=15% absent VBUS or charging */
#define PRO_BG_WIFI_RESUME_BATT_PCT     18u         /* Hysteresis to avoid rapid toggling */

#define PRO_BG_WIFI_MAX_CREDS           12u
#define PRO_BG_WIFI_AP_TBL_BYTES        0x540u
#define PRO_BG_WIFI_AP_ENTRY_STRIDE     0x6Cu
#define PRO_BG_WIFI_AP_ENTRY_COUNT      10u
#define PRO_BG_WIFI_AP_PASS_OFF         0x2Bu
#define PRO_BG_WIFI_AP_SEC_OFF          0x6Bu       /* Verified @ 0x02571088: saved security mode (0..3) */

/* Diagnostic Ring Stage Codes (0x70..0x7F) — NEVER log password bytes! */
#define PRO_BG_WIFI_DLOG_CRED_OK        0x70u /* arg0=(src<<16)|(count<<8)|sec, arg1=ssid_len */
#define PRO_BG_WIFI_DLOG_NO_CRED        0x71u /* arg0=attempts, arg1=last_ap_diag */
#define PRO_BG_WIFI_DLOG_OPEN           0x72u /* arg0=rc, arg1=attempts */
#define PRO_BG_WIFI_DLOG_JOIN           0x73u /* rc/stage or 0/0 on success */
#define PRO_BG_WIFI_DLOG_CLOSE          0x74u /* arg0=reason, arg1=yields_or_drops */
#define PRO_BG_WIFI_DLOG_TASK_START     0x75u /* arg0=tid, arg1=rc */
enum {
    WIFI_TICK = 0x76, WIFI_GATE, WIFI_RADIO, WIFI_NET, WIFI_MEDIA,
    WIFI_CONTROL, WIFI_CALL, WIFI_OTA, WIFI_CURSOR, WIFI_BOOT
};
enum {
    WIFI_CREDENTIALS = 1, WIFI_OPEN, WIFI_CLOSE, WIFI_REFUSED,
    WIFI_DOWN, WIFI_DRAIN, WIFI_L2, WIFI_DHCP, WIFI_SD, WIFI_BACKUP,
    WIFI_AP_TABLE, WIFI_PREZERO, WIFI_INIT
};

/* One implementation in the ARM pair. Host suites also link each TU alone. */
#if defined(__arm__)
#define PRO_WIFI_IMPL __attribute__((noinline, target("no-neon,no-d32")))
#else
#define PRO_WIFI_IMPL static inline
#endif
typedef struct { uint32_t start, used, dropped; } ProWifiBudget;
#if defined(__arm__) && !defined(PRO_WIFI_DEFINE_SHARED)
void pro_wifi_copy_snapshot(void *dst, const void *src, uint32_t n, uint32_t publish);
uint32_t pro_wifi_budget(ProWifiBudget *b, uint32_t now, uint32_t limit);
#else
/* Single CA/CB publisher, multiple asynchronous readers. Keep accesses
 * atomic even when the enclosing sequence check will reject the copy. */
PRO_WIFI_IMPL void pro_wifi_copy_snapshot(void *dst, const void *src, uint32_t n, uint32_t publish) {
    uint8_t *d = dst;
    const uint8_t *s = src;
    for (uint32_t i = 0; i < n; ++i) {
        if (publish) __atomic_store_n(d + i, s[i], __ATOMIC_RELAXED);
        else d[i] = __atomic_load_n(s + i, __ATOMIC_RELAXED);
    }
}

/* Fixed 10 s windows. Workers and concurrent hooks use separate budgets. */
PRO_WIFI_IMPL uint32_t pro_wifi_budget(ProWifiBudget *b, uint32_t now, uint32_t limit) {
    uint32_t start = __atomic_load_n(&b->start, __ATOMIC_RELAXED);
    if (now - start >= 1000u &&
        __atomic_compare_exchange_n(&b->start, &start, now, 0, __ATOMIC_RELAXED, __ATOMIC_RELAXED))
        __atomic_store_n(&b->used, 0u, __ATOMIC_RELAXED);
    if (__atomic_fetch_add(&b->used, 1u, __ATOMIC_RELAXED) < limit) return 1u;
    __atomic_fetch_add(&b->dropped, 1u, __ATOMIC_RELAXED);
    return 0u;
}
#endif

/* ============================================================================
 * 2. State Machine Enums & Wire-Exact Stock Structs
 * ============================================================================ */

enum {
    PRO_BG_WIFI_ST_IDLE         = 0u,
    PRO_BG_WIFI_ST_CONNECTING   = 1u,
    PRO_BG_WIFI_ST_CONNECTED    = 2u,
    PRO_BG_WIFI_ST_BACKOFF      = 3u,
    PRO_BG_WIFI_ST_YIELDED      = 4u,
    PRO_BG_WIFI_ST_PAUSED_SLEEP = 5u,
    PRO_BG_WIFI_ST_PAUSED_BATT  = 6u,
    PRO_BG_WIFI_ST_PAUSED_USB   = 7u,
    PRO_BG_WIFI_ST_DISABLED     = 8u,
    PRO_BG_WIFI_ST_NO_CRED      = 9u
};

enum {
    PRO_BG_WIFI_MENU_AUTO_ON    = 0u, /* Default at boot: connect automatically */
    PRO_BG_WIFI_MENU_OFF        = 1u, /* User disabled background Wi-Fi */
    PRO_BG_WIFI_MENU_RETRY_NOW  = 2u  /* Immediate retry + stays AUTO ON */
};

enum {
    PRO_BG_WIFI_CRED_NONE       = 0u,
    PRO_BG_WIFI_CRED_SD_TXT     = 1u, /* A:\GFX_WIFI.TXT */
    PRO_BG_WIFI_CRED_BKUP       = 2u, /* $BACKUP 0x01C66BB5 */
    PRO_BG_WIFI_CRED_AP_TBL     = 3u  /* Stock saved AP history 0x0119EE58 */
};

enum {
    PRO_BG_WIFI_CLOSE_FAIL      = 1u,
    PRO_BG_WIFI_CLOSE_SLEEP     = 2u,
    PRO_BG_WIFI_CLOSE_BATT      = 3u,
    PRO_BG_WIFI_CLOSE_USB       = 4u,
    PRO_BG_WIFI_CLOSE_MENU_OFF  = 5u,
    PRO_BG_WIFI_CLOSE_POWEROFF  = 6u,
    PRO_BG_WIFI_CLOSE_YIELD     = 7u,
    PRO_BG_WIFI_CLOSE_LINK_DROP = 8u
};

typedef struct {
    uint8_t  src;          /* PRO_BG_WIFI_CRED_* */
    uint8_t  sec_mode;     /* 0=OPEN, 1=WEP, 2=WPA-PSK, 3=WPA2-PSK */
    uint8_t  ssid_len;     /* 1..32 */
    uint8_t  pass_len;     /* 0..64 */
    char     ssid[33];     /* NUL-terminated for safety */
    char     pass[65];     /* NUL-terminated for safety */
} ProBgWifiCred;

/* Exact binary layout expected by 0x025750E4 (0x88 = 136 bytes) */
typedef struct {
    uint8_t  mode;         /* +0x00: 1 = STA */
    uint8_t  static_ip;    /* +0x01: 0 = DHCP, 1 = static */
    uint8_t  pad0[2];      /* +0x02 */
    uint32_t ip_addr;      /* +0x04 */
    uint32_t netmask;      /* +0x08 */
    uint32_t gateway;      /* +0x0C */
    uint8_t  reserved[0x70]; /* +0x10..+0x7F */
    uint32_t open_cb;      /* +0x80 */
    uint32_t link_drop_cb; /* +0x84 */
} ProBgWifiOpenCfg;

/* Exact binary layout expected by 0x02575290 / 0x02576690 (0x70 = 112 bytes) */
typedef struct {
    uint32_t ssid_len;     /* +0x00: 1..32 */
    char     ssid[32];     /* +0x04 */
    uint8_t  sec_mode;     /* +0x24: 0=OPEN, 1=WEP, 2=WPA-PSK, 3=WPA2-PSK */
    uint8_t  pad0[3];      /* +0x25 */
    uint32_t pass_len;     /* +0x28: 0..64 */
    char     pass[64];     /* +0x2C */
    uint32_t join_cb;      /* +0x6C */
} ProBgWifiJoinCfg;

_Static_assert(sizeof(ProBgWifiOpenCfg) == 0x88u, "ProBgWifiOpenCfg must be 0x88 bytes");
_Static_assert(sizeof(ProBgWifiJoinCfg) == 0x70u, "ProBgWifiJoinCfg must be 0x70 bytes");

typedef struct {
    uint32_t magic;            /* 'BGWF' */
    uint32_t task_started;     /* 0=idle, 1=starting, 2=running */
    uint32_t worker_in_tick;   /* 1 while executing inside Slot A/B worker tick */
    uint32_t ab_freeze;        /* 1 while gfx-ota is committing an A/B hot-swap */
    uint32_t state;            /* PRO_BG_WIFI_ST_* */
    uint32_t bg_owned;         /* 1 = our module powered ON BCM43438 */
    uint32_t in_hw_op;         /* 1 while inside open/join/dhcp/close */
    uint32_t internal_call;    /* TID of the worker executing the stock init/open chain */
    uint32_t yield_req;        /* 1 = stock Wi-Fi hook requested immediate yield */
    uint32_t stop_req;         /* 1 = KEY_POWER cold shutdown requested */
    uint32_t retry_now_req;    /* 1 = user selected RETRY NOW in native menu */
    uint32_t boot_tick;        /* First 10 ms tick observed */
    uint32_t next_try_tick;    /* Scheduled 10 ms tick for next attempt */
    uint32_t backoff_step;     /* 0=15s, 1=30s, 2+=60s */
    uint32_t cred_count;       /* Number of valid saved APs discovered */
    uint32_t cred_src;         /* Source of currently active/tried AP */
    uint32_t next_cand_idx;    /* Next candidate index to try */
    uint32_t active_cand_idx;  /* Last connected candidate index */
    uint32_t active_sec_mode;  /* 0..3 */
    uint32_t active_ssid_len;  /* 1..32 */
    uint32_t sta_ip;           /* Acquired IPv4 (network order) */
    uint32_t sta_gw;           /* Acquired Gateway (network order) */
    uint32_t attempts_total;
    uint32_t connects_ok;
    uint32_t open_fails;
    uint32_t join_fails;
    uint32_t dhcp_fails;
    uint32_t link_drops;
    uint32_t yields_to_stock;
    uint32_t sleep_pauses;
    int32_t  last_rc;
    uint32_t last_close_reason;
    uint32_t last_menu_val;
    uint32_t ota_fail_streak;  /* Consecutive TCP connect errors reported by OTA */
    char     active_ssid_tag[8]; /* Legacy ABI. No SSID retained for diagnostics. */
    int32_t  last_ap_rc;         /* v0.4.17: last return code from 0x0119EE58 */
    uint32_t last_ap_diag;       /* v0.4.17: (rc<<16)|(nor_ready<<8)|ap_loaded */
    uint32_t stock_busy_until_tick; /* ReAud-2 P1-1: 15.0 s stock-active cooldown deadline (0 = disarmed) */
    uint32_t yield_timed_out; /* Sticky across void hooks and subsequent open gates */
    uint32_t task_flag_created_mask; /* +0xA0, bit k owns flag 203+k across cre_tsk retries */
    union {
        uint32_t reserved[3];
        struct {
            uint32_t stock_seen; /* actual interface or hardware handoff */
            uint16_t boot_seen, stock_zero; /* tick zero is valid */
            uint32_t resume_state;
        };
    };
} ProBgWifiSharedState;

_Static_assert(sizeof(ProBgWifiSharedState) == 0xb0u, "BG shared ABI");

/* The task_started CAS serializes this loop. Only a successful cre_flg
 * establishes ownership. E_OBJ may belong to a different task. */
typedef int32_t (*ProBgWifiCreateFn)(uint32_t, const void *);
static inline int32_t pro_bg_wifi_create_worker(ProBgWifiSharedState *st, const uint32_t desc[6],
                                                ProBgWifiCreateFn create_flag, ProBgWifiCreateFn create_task,
                                                uint32_t *tid, int32_t *flag_rc) {
    const uint32_t flag_desc[2] = {4u, 0u};
    int32_t rc = -1;
    for (uint32_t k = 0u; k < 8u; ++k) {
        *tid = PRO_BG_WIFI_RTOS_TASK_ID + k;
        uint32_t bit = 1u << k;
        *flag_rc = 0;
        if (!(st->task_flag_created_mask & bit)) {
            *flag_rc = create_flag(*tid, flag_desc);
            if (*flag_rc != 0) continue;
            st->task_flag_created_mask |= bit;
        }
        rc = create_task(*tid, desc);
        if (rc == 0) break;
    }
    return rc;
}

/* The hook adapter reserves -2 for contexts where neither waiting nor
 * posting a PCSS completion is safe. A task-context refusal returns -1. */
enum { PRO_BG_WIFI_HOOK_NON_TASK = -2, PRO_BG_WIFI_HOOK_REFUSED = -1 };

static inline int32_t pro_bg_wifi_hook_context(uint32_t tid) {
    return (!tid || tid == PRO_BG_WIFI_TIMER_TID) ? PRO_BG_WIFI_HOOK_NON_TASK : 0;
}

static inline uint32_t pro_bg_wifi_notify_refusal(int32_t rc) {
    return rc == PRO_BG_WIFI_HOOK_REFUSED;
}

/* Shared policy for the worker, manual retry and passive OTA. Read only
 * resident state here. Custom task IDs exceed Z29's abort limit of 0xB2. */
typedef struct {
    uint32_t ptpip_owner;
    uint8_t ovl51_loaded, tether, pcss, mobile_wlan;
    uint8_t ui, next_ui, drive, dmex_state, interval, netdrv_inited;
} ProBgWifiRadioStatus;

/* Zero is reserved for disarmed in the original ABI. One can encode
 * either tick one or tick zero using the spare halfword. */
static inline uint32_t pro_bg_wifi_deadline(const ProBgWifiSharedState *st, uint32_t raw) {
    return raw == 1u && __atomic_load_n(&st->stock_zero, __ATOMIC_SEQ_CST) ? 0u : raw;
}

/* Reason n uses bit n-1. Order matches worker precedence for simultaneous
 * blockers. The final two codes describe operation outcomes. */
enum {
    BG_OK, BG_FREEZE, BG_UNLOADED, BG_STOP, BG_FIXED, BG_WIRELESS, BG_PCSS,
    BG_UI7, BG_NEXT7, BG_OWNER, BG_MOBILE, BG_UI8, BG_NEXT8, BG_YIELD,
    BG_MENU, BG_SLEEP, BG_USB, BG_BATTERY, BG_PIXEL, BG_DMEX, BG_INTERVAL,
    BG_HANDLE, BG_TIMEOUT, BG_CLOSING, BG_LATCH, BG_GRACE, BG_BACKOFF,
    BG_MEDIA, BG_SCREEN, BG_RECMVR, BG_BURST, BG_ABORT, BG_NO_CRED
};
#define BG_BIT(n) (1u << ((n) - 1u))
typedef struct {
    uint32_t version, tick, state, reason, blockers, deadline, dropped;
    ProBgWifiRadioStatus radio;
    uint32_t wlan_hdl, recmvr, flags;
    uint16_t screen, media;
    uint8_t menu, sleep, usb_mtp, batt, usb_mode, usb_link, vbus, charging;
    uint8_t gauge_valid, power, burst, slots;
} ProBgWifiDiag;
_Static_assert(sizeof(ProBgWifiDiag) <= 80u, "BG snapshot budget");
uint32_t gfx_pro_bg_wifi_get_diag_snapshot(ProBgWifiDiag *out);
uint32_t gfx_pro_bg_wifi_get_first_block(ProBgWifiDiag *out, uint32_t acknowledge);
void pro_bg_wifi_mark_closed(ProBgWifiSharedState *st, uint32_t now);
void gfx_pro_bg_wifi_stock_closed(uint32_t now);

static inline uint32_t pro_bg_wifi_recording(uint32_t p) {
    return p >= 0x02F3BDF0u && p < 0x03100000u && (p & 3u) == 0u;
}
static inline uint32_t pro_bg_wifi_capture_screen(uint16_t s) {
    return s == 0x0208u || s == 0x015Au || s == 0x0509u || s == 0x0141u;
}

enum {
    PRO_BG_WIFI_RADIO_READY,
    PRO_BG_WIFI_RADIO_UNLOADED,
    PRO_BG_WIFI_RADIO_STOCK,
    PRO_BG_WIFI_RADIO_CAPTURE
};

static inline void pro_bg_wifi_signal_pcsh(ProBgWifiSharedState *st, uint8_t next_ui) {
    if (next_ui == 7u && st &&
        __atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) == PRO_BG_WIFI_STATE_MAGIC) {
        __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
    }
}

/* 0x028EC754 (TSK_MOBILEWLAN state machine, table 0x02862294):
 * 0 = uninit, 1 = IDLE/standby (set after OVL51 ready @ 0x02578598 -> 0x025789F8,
 * restored on close @ 0x02578700; confirmed on real HW in v0427_hw_gfxdiag_20261227.log),
 * 2..4 = active mobile WLAN (connecting/closing/running), 5 = shutdown. */
static inline uint32_t pro_bg_wifi_mobile_active(uint8_t st) {
    return st >= 2u && st <= 4u;
}

static inline uint32_t pro_bg_wifi_radio_policy(ProBgWifiSharedState *st,
                                                const ProBgWifiRadioStatus *s,
                                                uint32_t passive_stock_link) {
    /* Signal an in-progress join/DHCP even when another gate is already active. */
    pro_bg_wifi_signal_pcsh(st, s->next_ui);
    if (s->ovl51_loaded != 1u) return PRO_BG_WIFI_RADIO_UNLOADED;
    if (s->tether == 3u || s->tether == 4u || s->pcss ||
        s->ui == 7u || s->next_ui == 7u) return PRO_BG_WIFI_RADIO_STOCK;
    /* S10 initializes the owner at 0x0439A378, publishes NETDRV state at
     * 0x04396BF4 and clears it at 0x04396DFC. Zero is a valid live owner. */
    if (s->netdrv_inited != 0u && s->ptpip_owner != UINT32_MAX) return PRO_BG_WIFI_RADIO_STOCK;
    if (!passive_stock_link && (pro_bg_wifi_mobile_active(s->mobile_wlan) || s->ui == 8u || s->next_ui == 8u))
        return PRO_BG_WIFI_RADIO_STOCK;
    /* S03 0x0115D740 stores the selected eMultiExposureMode. Use live
     * DMEX state instead. Of the drive selections only Pixel Shift gates. */
    if (s->drive == 12u || s->dmex_state || (s->interval & 0x20u)) return PRO_BG_WIFI_RADIO_CAPTURE;
    return PRO_BG_WIFI_RADIO_READY;
}

static inline uint32_t pro_bg_wifi_radio_gate(ProBgWifiSharedState *st,
                                               const ProBgWifiRadioStatus *s) {
    return pro_bg_wifi_radio_policy(st, s, 0u);
}

static inline uint32_t pro_bg_wifi_usb_power(uint8_t vbus, uint8_t charging) {
    return (vbus & 0x10u) != 0u || charging != 0u;
}

static inline uint32_t pro_bg_wifi_cold_ap_allowed(uint8_t ui, uint8_t next_ui) {
    return (ui < 5u || ui > 7u) && next_ui != 7u;
}

#if defined(__arm__) && !defined(PRO_BG_WIFI_HOST_TEST) && !defined(PRO_OTA_HOST_TEST)
static inline uint8_t pro_bg_wifi_read8(uintptr_t addr) {
    return *(const volatile uint8_t *)addr;
}

static inline uint32_t pro_bg_wifi_ovl51_ready(void) {
    return __atomic_load_n((const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_OVL51_LOADED,
                           __ATOMIC_ACQUIRE) == 1u;
}

static inline uint32_t pro_bg_wifi_hw_usb_power(void) {
    return pro_bg_wifi_usb_power(pro_bg_wifi_read8(PRO_BG_WIFI_FW_VBUS_ADDR),
                                 pro_bg_wifi_read8(PRO_BG_WIFI_FW_CHARGING_ADDR));
}

uint32_t pro_wifi_media_bits(void);
uint32_t pro_wifi_mount_id(uint32_t slot);
#ifdef PRO_WIFI_DEFINE_SHARED
PRO_WIFI_IMPL ProBgWifiRadioStatus pro_bg_wifi_hw_radio_status(void) {
    /* Sample the NETDRV state before consulting the cold-BSS owner word. */
    uint8_t netdrv = __atomic_load_n((const volatile uint8_t *)0x03B7ADACu, __ATOMIC_ACQUIRE);
    const ProBgWifiRadioStatus s = {
        .next_ui = pro_bg_wifi_read8(PRO_BG_WIFI_FW_NEXT_UI_MODE),
        .ovl51_loaded = __atomic_load_n((const volatile uint8_t *)PRO_BG_WIFI_FW_OVL51_LOADED,
                                        __ATOMIC_ACQUIRE),
        /* r1=0 at 02130D30 and 02130E2C. Getter 01137490 saves r1 in
         * r5, indexing 4628-byte banks at 0114FE30 and 0113BE70. */
        .tether = pro_bg_wifi_read8(0x01C735A5u),
        .pcss = pro_bg_wifi_read8(0x0399A9B0u),
        .mobile_wlan = pro_bg_wifi_read8(0x028EC754u),
        .ui = pro_bg_wifi_read8(PRO_BG_WIFI_FW_UI_MODE),
        .netdrv_inited = netdrv,
        .ptpip_owner = netdrv ? *(const volatile uint32_t *)(uintptr_t)0x03B11524u : 0u,
        .drive = pro_bg_wifi_read8(0x01C97EBCu),
        .dmex_state = pro_bg_wifi_read8(0x01870DB4u),
        .interval = pro_bg_wifi_read8(0x01C733A0u)
    };
    return s;
}
#else
ProBgWifiRadioStatus pro_bg_wifi_hw_radio_status(void);
#endif

static inline uint32_t pro_bg_wifi_hw_radio_gate(ProBgWifiSharedState *st) {
    const ProBgWifiRadioStatus s = pro_bg_wifi_hw_radio_status();
    return pro_bg_wifi_radio_gate(st, &s);
}
#endif

/* ============================================================================
 * 3. Abstract HAL Ops (for 100% Host ASan+UBSan & Bare-Metal ARMv7 Parity)
 * ============================================================================ */

typedef struct {
    uint32_t (*get_tick_10ms)(void *ctx);
    void     (*delay_10ms)(uint32_t ticks, void *ctx);
    uint32_t (*get_menu_val)(void *ctx);       /* 0=AUTO ON, 1=OFF, 2=RETRY NOW */
    uint32_t (*is_sleeping)(void *ctx);
    uint32_t (*is_usb_mtp_active)(void *ctx);
    uint32_t (*is_card_busy)(void *ctx);
    uint32_t (*is_capture_busy)(void *ctx);    /* P1-3: 4K Movie REC (0x0208) / S2 / 4F burst / DMEX */
    void     (*read_battery)(uint8_t *out_soc_pct, uint8_t *out_usb_power, void *ctx);

    /* Read-only 3-tier credential probes */
    int32_t  (*read_sd_wifi_txt)(char *dst, uint32_t cap, void *ctx);
    uint32_t (*read_bkup_wifi)(char out_ssid[32], uint8_t *out_sec, char out_pass[64], void *ctx);
    int32_t  (*read_saved_ap_table)(uint8_t *dst_0x540, void *ctx);

    /* Stock STA hardware control primitives */
    uint32_t (*get_wlan_hdl)(void *ctx);
    uint32_t (*is_l2_linked)(void *ctx);
    uint32_t (*get_ip_cfg)(uint32_t *out_ip, uint32_t *out_gw, void *ctx);
    int32_t  (*wifi_open)(void *ctx);
    int32_t  (*wifi_join_l2)(const ProBgWifiJoinCfg *cfg, void *ctx);
    int32_t  (*wifi_dhcp_wait)(const volatile uint32_t *abort_a,
                               const volatile uint32_t *abort_b,
                               uint32_t *out_ip, uint32_t *out_gw, void *ctx);
    int32_t  (*wifi_close)(void *ctx);

    /* Lifecycle callbacks */
    void     (*on_connected)(uint32_t ip, uint32_t gw, void *ctx);
    void     (*on_disconnected)(uint32_t reason, void *ctx);
    void     (*diag_mark)(uint32_t stage, uint32_t arg0, uint32_t arg1, void *ctx);
    void    *ctx;
    uint32_t (*is_wlan_closing)(void *ctx); /* ReAud-2 P1-1/P1-2: optional live ota->wlan_closing query */
    uint32_t (*radio_gate)(ProBgWifiSharedState *st, void *ctx);
    uint32_t (*is_ota_busy)(void *ctx); /* passive socket or tfGetIpConfig still held */
    void (*sample)(ProBgWifiDiag *d, void *ctx); /* optional resident raw inputs */
} ProBgWifiOps;

/* ============================================================================
 * 4. Pure-Logic & Bare-Metal Public API
 * ============================================================================ */

void     gfx_pro_bg_wifi_init_state(ProBgWifiSharedState *st);
uint32_t gfx_pro_bg_wifi_parse_txt(const char *text, uint32_t len, ProBgWifiCred *out);
uint32_t gfx_pro_bg_wifi_collect_creds(const ProBgWifiOps *ops,
                                       uint8_t *scratch_4k,
                                       ProBgWifiCred *out_list,
                                       uint32_t max_creds);
uint32_t gfx_pro_bg_wifi_step(ProBgWifiSharedState *st,
                              const ProBgWifiOps *ops,
                              uint8_t *scratch_4k);
/* F7: Pure host-testable synchronous yield for stock Wi-Fi startup (0=yielded, -1=busy fail-closed!) */
int32_t  gfx_pro_bg_wifi_yield_sync(ProBgWifiSharedState *st,
                                    const ProBgWifiOps *ops,
                                    void (*begin_close_barrier)(void *ctx),
                                    void (*end_close_barrier)(void *ctx),
                                    uint32_t hook_id);

/* v0.4.20 QA P3: TID-scoped variant so only the task that set internal_call bypasses yield! */
int32_t  gfx_pro_bg_wifi_yield_sync_tid(ProBgWifiSharedState *st,
                                        const ProBgWifiOps *ops,
                                        void (*begin_close_barrier)(void *ctx),
                                        void (*end_close_barrier)(void *ctx),
                                        uint32_t hook_id,
                                        uint32_t caller_tid);

/* Bare-metal runtime & hook entry points */
ProBgWifiSharedState *gfx_pro_bg_wifi_get_state(void);
void     gfx_pro_bg_wifi_ensure_task_started(void);
void     gfx_pro_bg_wifi_worker_tick(void);
void     gfx_pro_bg_wifi_task_entry(uint32_t arg);
void     gfx_pro_bg_wifi_request_stop(uint32_t reason);
void     gfx_pro_bg_wifi_request_retry_now(void);
uint32_t gfx_pro_bg_wifi_get_hud_state(void); /* 0=off/idle, 1=connecting, 2=connected */

/* Stock init and pool clear are void. Keep the legacy four-register C adapter
 * ABI for both. Only the two signed open hooks report an error in r0. */
uint32_t gfx_pro_bg_wifi_hook_wifi_init(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_bg_wifi_hook_dhd_pool_clr(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_bg_wifi_hook_pcsh_sem_wait(void);
void     gfx_pro_bg_wifi_hook_pcss_prezero(void);
void     gfx_pro_bg_wifi_hook_wl_preinit(uint32_t arg0);
int32_t  gfx_pro_bg_wifi_hook_wifi_open(const ProBgWifiOpenCfg *cfg);
int32_t  gfx_pro_bg_wifi_hook_wl_open(uint32_t arg0);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_BG_WIFI_H */
