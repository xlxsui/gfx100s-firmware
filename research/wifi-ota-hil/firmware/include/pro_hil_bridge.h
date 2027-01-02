/*
 * GFX100S 2.13 Real-Camera Autonomous HIL Bridge Endpoint (`0x0089F700`, 'HIL1')
 * + Hardware Microsecond Timing / Perf Ring (`0x0089F740..0x0089F7FF`, 'PRF1')
 *
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Strictly freestanding ARMv7 Cortex-A7 (`-mcpu=cortex-a7 -mfpu=vfpv4-d16`):
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math, ZERO libc *UND*, ZERO div64.
 *   - ZERO flash writes, ZERO stock BKUP NVRAM writes.
 *   - Memory map (100% disjoint):
 *       0x0089F090         gfx_pro_sync_icache_cb
 *       0x0089F700..0x73F  ProHilMailbox ('HIL1', 64 B)
 *       0x0089F740..0x7FF  ProPerfRing   ('PRF1', 192 B, 11 timestamp slots)
 *       0x0089F800..0x83F  ProLcdcShadow ('PROT', 64 B)
 *       0x0089F900..0x97F  Dynamic dirty-hook list
 *       0x0089F980..0x9FF  ProGuardTelem ('PGD1', 128 B)
 *       0x0089FA00..0xA7F  ProDiagCrash  ('CRSH', 128 B)
 *       0x0089FB00..0xF3F  ProDiagRing   ('DLOG', 1,088 B)
 */

#ifndef GFX100S_PRO_HIL_BRIDGE_H
#define GFX100S_PRO_HIL_BRIDGE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * 1. Fixed Mailbox & Perf Ring Addresses, Magics & Opcodes
 * ========================================================================= */

#define PRO_HIL_MAILBOX_ADDR      0x0089F700u /* Exact 64 B (1 cache line) */
#define PRO_HIL_MAGIC             0x314C4948u /* 'HIL1' little-endian */
#define PRO_HIL_VERSION           2u

#define PRO_PERF_RING_ADDR        0x0089F740u /* Exact 192 B (ends 0x0089F7FF) */
#define PRO_PERF_MAGIC            0x31465250u /* 'PRF1' little-endian */
#define PRO_PERF_SLOT_COUNT       11u         /* 16 B hdr + 11 * 16 B = 192 B exact */

/* Perf Ring Event Tags */
#define PRO_PERF_TAG_S1_DOWN      0x10u
#define PRO_PERF_TAG_AF_LOCK      0x11u
#define PRO_PERF_TAG_S2_DOWN      0x12u
#define PRO_PERF_TAG_CARD_BUSY    0x13u
#define PRO_PERF_TAG_CARD_DONE    0x14u
#define PRO_PERF_TAG_RELEASE      0x15u
#define PRO_PERF_TAG_USER         0x20u

/* Opcodes (`ProHilMailbox.op`) */
#define PRO_HIL_OP_NOP            0u
#define PRO_HIL_OP_PING           1u
#define PRO_HIL_OP_PRESS_KEY      2u
#define PRO_HIL_OP_TOUCH          3u
#define PRO_HIL_OP_SYNC_ICACHE    4u
#define PRO_HIL_OP_FB_INFO        5u
#define PRO_HIL_OP_SHUTTER        6u
#define PRO_HIL_OP_PERF_NOW       7u
#define PRO_HIL_OP_SET_MOVIE_MODE 8u
#define PRO_HIL_OP_IMX461_DUMP    9u

/* IMX461 read-only dump flags (`PRO_HIL_OP_IMX461_DUMP` arg2) */
#define PRO_HIL_IMX461_FLAG_SHADOW    (1u << 0) /* Read live 0x02FED698 shadow RAM (0 SPI4 traffic) */
#define PRO_HIL_IMX461_FLAG_TBL255    (1u << 1) /* Index the 255 unique regs of 0x028DFC4C table 0 */
#define PRO_HIL_IMX461_MAX_COUNT      64u
#define PRO_HIL_FW_IMX461_READ_FN       0x024F718Cu /* Stock wrapper (clobbers 0x004F->0x00! DO NOT USE) */
#define PRO_HIL_FW_IMX461_SPI4_READ_FN  0x023937C0u /* i32 spi4_read(Imx461ReadReq *req) (pure cmd 0x82!) */
#define PRO_HIL_FW_IMX461_SPI4_FLUSH_FN 0x02393B14u /* void spi4_flush(void) */
#define PRO_HIL_FW_IMX461_SHADOW_ADDR 0x02FED698u /* Live BSS shadow cache */
#define PRO_HIL_FW_IMX461_TBL0_ADDR   0x028DFC4Cu /* ROM table 0: 255 x {u32 reg, u32 val} */
#define PRO_HIL_FW_IMX461_TBL0_COUNT  255u

/* Status codes (`ProHilMailbox.status`) */
#define PRO_HIL_OK                0u
#define PRO_HIL_ERR_BAD_MAGIC     1u
#define PRO_HIL_ERR_BAD_OP        2u
#define PRO_HIL_ERR_BAD_ARG       3u
#define PRO_HIL_ERR_BUSY          4u
#define PRO_HIL_ERR_NO_CALLBACK   5u
#define PRO_HIL_ERR_STOCK_FAIL    6u

/* Key actions (`PRO_HIL_OP_PRESS_KEY` arg1) */
#define PRO_HIL_KEY_RELEASE       0u
#define PRO_HIL_KEY_PRESS         1u
#define PRO_HIL_KEY_TAP           2u
#define PRO_HIL_KEY_RAW_FLAG      0x8000u
#define PRO_HIL_KEY_DEFAULT_HOLD  2u
#define PRO_HIL_KEY_MAX_HOLD      60u
#define PRO_HIL_KEY_IMMEDIATE     0xFFFFFFFFu

/* Shutter modes (`PRO_HIL_OP_SHUTTER` arg0) */
#define PRO_HIL_SHUTTER_COLD      0u /* Cold S1+S2 mash (no pre-hold) */
#define PRO_HIL_SHUTTER_WARM      1u /* Pre-hold S1 (arg1 ms, def 400 ms), then S2 */
#define PRO_HIL_SHUTTER_HALF      2u /* S1 half-press only (leave held) */
#define PRO_HIL_SHUTTER_FULL      3u /* S2 full-press only */
#define PRO_HIL_SHUTTER_RELEASE   4u /* Release S2 + S1 */
#define PRO_HIL_SHUTTER_NOWAIT    0xFFFFFFFFu /* Return immediately without blocking polls */
#define PRO_HIL_SHUTTER_MAX_WAIT_US 2000000u  /* Hard <=2.0s cap (<5.0s USB FF80 timeout) */
#define PRO_HIL_DELTA_NONE        0xFFFFFFFFu

/* Verified GFX100S 2.13 logical key IDs (`control-ids.generated.json` & `control-links.json`) */
typedef enum {
    PRO_HIL_KEY_NONE       = 0,
    PRO_HIL_KEY_MENU       = 1,  /* phys 22 (EXE_M / menu_ok_button) */
    PRO_HIL_KEY_OK         = 2,  /* phys 22 (EXE_M / menu_ok_button) */
    PRO_HIL_KEY_UP         = 3,  /* phys 72 (8DIR_U) */
    PRO_HIL_KEY_DOWN       = 4,  /* phys 73 (8DIR_D) */
    PRO_HIL_KEY_LEFT       = 5,  /* phys 75 (8DIR_L) */
    PRO_HIL_KEY_RIGHT      = 6,  /* phys 74 (8DIR_R) */
    PRO_HIL_KEY_STICK_PUSH = 7,  /* phys 71 (8DIR_PUSH) */
    PRO_HIL_KEY_BACK       = 8,  /* phys 23 (DISP_B / disp_back_button) */
    PRO_HIL_KEY_DISP       = 9,  /* phys 23 (DISP_B / disp_back_button) */
    PRO_HIL_KEY_DRIVE      = 10, /* phys 38 (DRIVE) */
    PRO_HIL_KEY_Q          = 11, /* phys 25 (K_Q) */
    PRO_HIL_KEY_PLAY       = 12, /* phys 11 (K_PLAY) */
    PRO_HIL_KEY_S1         = 13, /* phys 2  (S1) */
    PRO_HIL_KEY_S2         = 14, /* phys 3  (S2) */
    PRO_HIL_KEY_AFON       = 15, /* phys 49 (KEY_CODE_AF_ON) */
    PRO_HIL_KEY_AEL        = 16, /* phys 47 (AE-LOCK) */
    PRO_HIL_KEY_FN1        = 17, /* phys 30 (FUNCTION) */
    PRO_HIL_KEY_FN2        = 18, /* phys 31 (FUNCTION2) */
    PRO_HIL_KEY_FN3        = 19, /* phys 32 (KEY_CODE_FUNCTION3) */
    PRO_HIL_KEY_FN4        = 20, /* phys 33 (KEY_CODE_FUNCTION4) */
    PRO_HIL_KEY_MOVIE_REC  = 21, /* phys 218 (MOVIE_REC) */
    PRO_HIL_KEY_DELETE     = 22, /* phys 24 (DELETE) */
    PRO_HIL_KEY_VIEW       = 23, /* phys 35 (VIEW) */
    PRO_HIL_KEY_COUNT      = 24
} ProHilKeyId;

/* Verified GFX100S 2.13 stock runtime & hardware addresses */
#define PRO_HIL_FW_KEY_POST_ADDR      0x0123D2D8u /* void key_post(u32 phys_key, u32 pressed) */
#define PRO_HIL_FW_TP_POST_ADDR       0x012CB064u /* i32 tp_post(const u32 ev56[14]) */
#define PRO_HIL_FW_SYNC_ICACHE_ADDR   0x0089F090u /* gfx_pro_sync_icache_cb */
#define PRO_HIL_FW_SYNC_MAILBOX_ADDR  0x0354CAB0u /* 'SYNC' dynamic dirty-hook list header */
#define PRO_HIL_FW_SYNC_MAGIC         0x53594E43u /* 'SYNC' */
#define PRO_HIL_FW_TELEM_PROT_ADDR    0x0089F800u /* ProLcdcShadow ('PROT', 64 B) */
#define PRO_HIL_FW_TELEM_PROT_MAGIC   0x544F5250u /* 'PROT' */
#define PRO_HIL_FW_LCDC1_BASE         0xFFFA9000u
#define PRO_HIL_FW_UI_MODE_ADDR       0x01CBFC98u /* u8 */
#define PRO_HIL_FW_SYS_MODE_ADDR      0x01CBFC9Du /* u8 */
#define PRO_HIL_FW_LAST_SCR_NO_ADDR   0x01CC6424u /* u16 */
#define PRO_HIL_FW_MENU_TBL_ADDR      0x01B07E7Cu /* u32 */
#define PRO_HIL_FW_MENU_CUR_IDX_ADDR  0x01B07E88u /* u32 */
#define PRO_HIL_FW_AF_STATUS_ADDR     0x01CC1CF5u /* u8: 0=NONE, 1=SEARCH, 2=LOCK */
#define PRO_HIL_FW_CARD_STORING_0     0x0186DA30u /* u8: slot 1 storing */
#define PRO_HIL_FW_CARD_STORING_1     0x0186DC80u /* u8: slot 2 storing */

/* Movie switch override modes (`PRO_HIL_OP_SET_MOVIE_MODE` arg0, #399) */
#define PRO_HIL_MOVIE_RESTORE     0u /* Restore stock GPIO(7,5) lever callbacks */
#define PRO_HIL_MOVIE_STILL       1u /* Force STILL (Row 32 active, Row 31 off) */
#define PRO_HIL_MOVIE_MOVIE       2u /* Force MOVIE (Row 31 active, Row 32 off) */
#define PRO_HIL_MOVIE_QUERY       3u /* Read-only query (0 writes) */

/* Verified GFX100S 2.13 SW_STILL_MOVIE scanner rows (RW data @ 0x01812000, #399) */
#define PRO_HIL_FW_SW_ROW31_FN    0x01812BB0u /* MOVIE row fn_ptr (stock 0x0123C7D4) */
#define PRO_HIL_FW_SW_ROW31_EXP   0x01812BB8u /* MOVIE row expected (stock 1) */
#define PRO_HIL_FW_SW_ROW31_ST    0x01812BBDu /* u8 stable active */
#define PRO_HIL_FW_SW_ROW32_FN    0x01812BD0u /* STILL row fn_ptr (stock 0x0123C7B0) */
#define PRO_HIL_FW_SW_ROW32_EXP   0x01812BD8u /* STILL row expected (stock 1) */
#define PRO_HIL_FW_SW_ROW32_ST    0x01812BDDu /* u8 stable active */
#define PRO_HIL_FW_SW_RET0_FN     0x0123C768u /* stock always-return-0 stub */
#define PRO_HIL_FW_SW_ROW31_STOCK 0x0123C7D4u /* !gpio_read(7,5) */
#define PRO_HIL_FW_SW_ROW32_STOCK 0x0123C7B0u /*  gpio_read(7,5) */
#define PRO_HIL_FW_MOVIE_SW_WORD  0x01CBF518u /* u32 TSK_UI keymask, bit 26 = MOVIE */
#define PRO_HIL_FW_MOVIE_SW_BIT   0x04000000u
#define PRO_HIL_FW_RECCONT_04     0x01C97EBCu /* u32 reccont[+0x04] */

/* Verified GFX100S 2.13 screen IDs (`eLastScrNo` @ 0x01CC6424) for 60 Hz shutter observer */
#define PRO_HIL_SCR_REC_ALT           0x0100u
#define PRO_HIL_SCR_REC               0x0102u
#define PRO_HIL_SCR_S1                0x011Cu
#define PRO_HIL_SCR_S1_ALT            0x011Du
#define PRO_HIL_SCR_S2                0x0509u

/* Verified GFX100S 2.13 54 MHz Hardware Free-Running Timer (0x012B7148 / 0x0005A7BC / 0x0005A8D8):
 *   - Timer ch 7 current count (DOWN-counter: reload -> 0 every 10,000 us): 0xFFF3C348
 *   - Timer ch 7 reload (539,999 @ 54 MHz = 54 counts/us):                   0xFFF3C34C
 *   - 10 ms ThreadX tick counter:                                            0x0005C104 */
#define PRO_HIL_HW_TICK10MS_ADDR      0x0005C104u
#define PRO_HIL_HW_TMR7_CUR_ADDR      0xFFF3C348u
#define PRO_HIL_HW_TMR7_RELOAD_ADDR   0xFFF3C34Cu
#define PRO_HIL_HW_TMR7_54MHZ_RELOAD  539999u

/* Stock TP_GESTURE_* range (verified @ 0x0124E9A0..0x0124EC40) */
#define PRO_HIL_TP_EV_MIN             0xB00Cu
#define PRO_HIL_TP_EV_TAP             0xB00Fu
#define PRO_HIL_TP_EV_MAX             0xB016u
#define PRO_HIL_LCD_MAX_X             1023u
#define PRO_HIL_LCD_MAX_Y             767u

/* =========================================================================
 * 2. Exact 64-Byte Mailbox (`0x0089F700`) & 192-Byte Perf Ring (`0x0089F740`)
 * ========================================================================= */

typedef struct {
    uint32_t magic;    /* +0x00: PRO_HIL_MAGIC ('HIL1') */
    uint32_t version;  /* +0x04: PRO_HIL_VERSION (2) */
    uint32_t op;       /* +0x08: PRO_HIL_OP_* */
    uint32_t seq_req;  /* +0x0C: monotonically incremented by host */
    uint32_t arg0;     /* +0x10 */
    uint32_t arg1;     /* +0x14 */
    uint32_t arg2;     /* +0x18 */
    uint32_t status;   /* +0x1C: PRO_HIL_OK or PRO_HIL_ERR_* */
    uint32_t seq_ack;  /* +0x20: set equal to seq_req after res[]/status barrier */
    uint32_t res[7];   /* +0x24..+0x3F */
} ProHilMailbox;

typedef struct {
    uint32_t tag;      /* PRO_PERF_TAG_* */
    uint32_t t_us;     /* 32-bit wrapping hardware us timestamp */
    uint32_t delta_us; /* Elapsed us since phase start (or 0) */
    uint32_t arg0;     /* Event metadata (mode/af/card) */
} ProPerfSlot;

typedef struct {
    uint32_t    magic;     /* +0x00: PRO_PERF_MAGIC ('PRF1') */
    uint32_t    seq;       /* +0x04: monotonic write counter */
    uint32_t    t_now_us;  /* +0x08: last sampled hardware us (lo32) */
    uint32_t    slot_cap;  /* +0x0C: PRO_PERF_SLOT_COUNT (11) */
    ProPerfSlot slots[PRO_PERF_SLOT_COUNT]; /* +0x10..+0xBF */
} ProPerfRing;

_Static_assert(sizeof(ProHilMailbox) == 64u, "ProHilMailbox must be exactly 64 bytes");
_Static_assert(sizeof(ProPerfRing) == 192u, "ProPerfRing must fit 0x0089F740..0x0089F7FF");

/* Response layouts (`res[0..6]`):
 *
 *  PRO_HIL_OP_PING (1):
 *    res[0] = PRO_HIL_VERSION (2)
 *    res[1] = MVFR0 (0xDEAD0000 if CP10/11 disabled)
 *    res[2] = MVFR1 (0xDEAD0000 if CP10/11 disabled)
 *    res[3] = (eLastScrNo << 16) | (ui_mode << 8) | sys_mode
 *    res[4] = MenuCtx.tbl     (*(u32*)0x01B07E7C)
 *    res[5] = MenuCtx.cur_idx (*(u32*)0x01B07E88)
 *    res[6] = lcdc1_hits      (from 'PROT' @ 0x0089F800)
 *
 *  PRO_HIL_OP_PRESS_KEY (2):
 *    arg0   = ProHilKeyId (1..23) or (0x8000 | raw_phys_key)
 *    arg1   = action (0=release, 1=press, 2=tap)
 *    arg2   = hold_ticks (0->2 for tap; 0xFFFFFFFF->press+release immediately)
 *    res[0] = phys_key delivered
 *    res[1] = action executed
 *    res[2] = pending_release_ticks
 *
 *  PRO_HIL_OP_TOUCH (3):
 *    arg0   = ev_id (0 -> 0xB00F TAP; valid 0xB00C..0xB016)
 *    arg1   = (cur_y << 16) | cur_x
 *    arg2   = (prev_y << 16) | prev_x
 *    res[0] = ev_id posted
 *    res[1] = (cur_y << 16) | cur_x (clamped 0..1023 x 0..767)
 *    res[2] = stock tp_post return code
 *
 *  PRO_HIL_OP_SYNC_ICACHE (4):
 *    res[0] = 1 (called 0x0089F090)
 *    res[1] = dirty hook count (from 0x0354C674 if 'SYNC', else 0)
 *
 *  PRO_HIL_OP_FB_INFO (5):
 *    res[0] = pic_lo, res[1] = width, res[2] = height, res[3] = stride_px,
 *    res[4] = yuv_lo, res[5] = (yuv_h << 16) | yuv_w, res[6] = layer_en
 *
 *  PRO_HIL_OP_SHUTTER (6):
 *    arg0   = mode (0=cold, 1=warm, 2=half, 3=full, 4=release)
 *    arg1   = s1_prehold_ms (0 -> default 0ms cold / 400ms warm; capped 1000ms; 0xFFFFFFFF=no-wait)
 *    arg2   = s2_hold_ms    (0 -> default 80ms; capped 500ms; 0xFFFFFFFF=no-wait)
 *    Note: Total blocking time per call is strictly capped <= 2,000 ms (< 5.0 s USB timeout);
 *    unobserved AF_LOCK/CARD_BUSY/CARD_DONE transitions continue non-blockingly in background
 *    polls (PRO_HIL_OP_PERF_NOW / 60 Hz poll) and stamp directly into 'PRF1'.
 *    res[0] = t_start_us (lo32)
 *    res[1] = dt_s1_to_af_us        (0xFFFFFFFF if not locked)
 *    res[2] = dt_s1_to_s2_us        (0xFFFFFFFF if no S2)
 *    res[3] = dt_s2_to_card_busy_us (0xFFFFFFFF if not seen)
 *    res[4] = dt_card_busy_to_done_us (0xFFFFFFFF if not seen)
 *    res[5] = (card_storing << 16) | (af_status << 8) | mode
 *    res[6] = perf_ring->seq
 *
 *  PRO_HIL_OP_PERF_NOW (7):
 *    res[0] = t_now_us_lo32
 *    res[1] = t_now_us_hi32
 *    res[2] = lcdc1_hits
 *    res[3] = (card_storing << 24) | (af_status << 16) | (ui_mode << 8) | sys_mode
 *    res[4] = last_scr_no
 *    res[5] = perf_ring->seq
 *    res[6] = tmr7_reload (539999 @ 54 MHz)
 *
 *  PRO_HIL_OP_SET_MOVIE_MODE (8):
 *    arg0   = mode (0=HW_RESTORE, 1=FORCE_STILL, 2=FORCE_MOVIE, 3=QUERY)
 *    res[0] = (row31_st << 16) | (row32_st << 8) | ui_movie_bit
 *    res[1] = (last_scr_no << 16) | (ui_mode << 8) | sys_mode
 *    res[2] = reccont_0x04
 *    res[3] = mode executed
 *
 *  PRO_HIL_OP_IMX461_DUMP (9):
 *    arg0   = start register (0..0x0FFF), shadow byte offset (0..0x0FFF),
 *             or 0x028DFC4C table-0 index (0..254 when FLAG_TBL255 set)
 *    arg1   = count (clamped 1..64 bytes per call)
 *    arg2   = flags (0=pure read-only SPI4 cmd 0x82 via 0x023937C0+0x02393B14 [0 writes to 0x004F!],
 *                    bit0=FLAG_SHADOW 0x02FED698 RAM [0 SPI4 traffic],
 *                    bit1=FLAG_TBL255 index 255 unique regs of 0x028DFC4C)
 *    res[0] = byte count written (1..64)
 *    res[1] = VA of 64-byte slot-local dump buffer (read via read_mem)
 *    res[2] = (flags << 16) | (start & 0xFFFF)
 *    res[3..6] = first count bytes packed LE when count <= 16 (else 0)
 */

/* =========================================================================
 * 3. Host-Decoupled Ops & Public API
 * ========================================================================= */

typedef struct {
    uint32_t mvfr0;
    uint32_t mvfr1;
    uint32_t ui_mode;
    uint32_t sys_mode;
    uint32_t last_scr_no;
    uint32_t menu_tbl;
    uint32_t menu_cur_idx;
    uint32_t lcdc1_hits;
    uint32_t af_status;
    uint32_t card_storing;
    uint32_t tmr7_reload;
} ProHilSysSnapshot;

typedef struct {
    uint32_t pic_lo;
    uint32_t width;
    uint32_t height;
    uint32_t stride_px;
    uint32_t yuv_lo;
    uint32_t yuv_w;
    uint32_t yuv_h;
    uint32_t layer_en;
} ProHilFbSnapshot;

typedef struct {
    void     (*key_post)(uint32_t phys_key, uint32_t pressed, void *ctx);
    int32_t  (*tp_post)(const uint32_t ev56[14], void *ctx);
    uint32_t (*sync_icache)(uint32_t *out_hook_count, void *ctx);
    void     (*read_sys)(ProHilSysSnapshot *out, void *ctx);
    void     (*read_fb)(ProHilFbSnapshot *out, void *ctx);
    uint64_t (*now_us)(void *ctx);
    void     (*clean_dcache_line)(void *addr, void *ctx);
    void      *ctx;
    uint32_t (*set_movie_mode)(uint32_t mode, uint32_t res[4], void *ctx);
    uint32_t (*imx461_dump)(uint32_t start, uint32_t count, uint32_t flags,
                            uint32_t res[7], void *ctx);
} ProHilOps;

/* Map logical ProHilKeyId (or 0x8000|raw) to GFX100S 2.13 physical key code (0 = invalid). */
uint32_t gfx_pro_hil_resolve_phys_key(uint32_t key_arg);

/* Initialize mailbox ('HIL1') and perf ring ('PRF1'). */
void gfx_pro_hil_init_mailbox(ProHilMailbox *mb);
void gfx_pro_perf_init_ring(ProPerfRing *ring);

/* Append one timestamped sample to `ring` (lock-free atomic fetch_add on `seq`). */
void gfx_pro_perf_record(ProPerfRing *ring, uint32_t tag, uint32_t t_us,
                         uint32_t delta_us, uint32_t arg0);

/* Reset pending auto-release & observer state (for tests or re-init). */
void gfx_pro_hil_reset_state(void);

/* Non-blocking, lock-free shutter-transition state-machine step (host-testable core).
 * Watches eLastScrNo (0x0102/0x0100 REC -> 0x011C/0x011D S1 -> 0x0509 S2 -> REC ready),
 * af_status (0x01CC1CF5), and card_storing (0x0186DA30/0x0186DC80).
 * Returns count of PerfRing events stamped (0 when steady-state idle). */
uint32_t gfx_pro_hil_obs_step(ProPerfRing *ring, uint32_t now_us,
                              uint32_t scr_no, uint32_t af_status,
                              uint32_t card_storing);

/* Hardware-direct, ZERO-LOCK, ISR-safe 60 Hz shutter-transition observer.
 * Safe to invoke directly from the LCDC1 hook (`pro_osd_abgr_hook.c`).
 * Reads eLastScrNo / af_status / card_storing and samples 54 MHz Timer 7 ONLY on transitions. */
void gfx_pro_hil_obs_tick(void);

/* Execute one mailbox command if pending and advance any auto-release timer.
 * `ring` may be NULL (skips perf logging). Returns 1 if a command was processed. */
uint32_t gfx_pro_hil_service_with_ops(ProHilMailbox *mb, ProPerfRing *ring,
                                      const ProHilOps *ops);

/* Convert a GFX100S 2.13 Timer ch 7 down-counter sample into monotonic 64-bit microseconds.
 * If t0 != t1 (tick rollover tore during read), zeroes sub-tick offset to prevent jumps. */
uint64_t gfx_pro_hil_tmr7_to_us(uint32_t t0, uint32_t t1, uint32_t tmr7_cur, uint32_t reload);

/* Read GFX100S 2.13 real-silicon 54 MHz timer ch 7 as monotonic 64-bit microseconds. */
uint64_t gfx_pro_hil_hw_now_us(void);

/* Hardware-direct entry point for fixed mailbox 0x0089F700 + perf ring 0x0089F740.
 * Safe to invoke directly via USB FF80 OR polled at 60 Hz from task context. */
uint32_t gfx_pro_hil_poll_or_exec(void);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_HIL_BRIDGE_H */
