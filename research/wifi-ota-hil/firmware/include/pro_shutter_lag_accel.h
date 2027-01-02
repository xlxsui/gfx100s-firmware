#ifndef GFX100S_PRO_SHUTTER_LAG_ACCEL_H
#define GFX100S_PRO_SHUTTER_LAG_ACCEL_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * GFX100S 2.13 Hardware-Safe Shutter Release Lag Accelerator
 *
 * Strictly integer + atomic operations (ZERO VFP/NEON, ZERO D16..D31) via
 * target("no-neon,no-d32") on ARMv7, safe in ThreadX tasks and IRQ/FIQ
 * callbacks with small stack footprint (< 192 B).
 *
 * Verified Stock 2.13 Addresses:
 *   - S1/S2 GIC 167/168 edge ISR (0 ms press debounce): 0x0123d4a8
 *   - TSK_IMGDC -> TSK_LENSDC (0x1661) serial block:    0x024caaac / 0x024db810
 *   - TSK_LENSDC serial prep -> BIS_BO_S:               0x013584a8 / 0x012393c0
 *   - IMX461 VD #1 (old LV end) & VD #2 (mode settle):  0x024dba20 / 0x024dba38
 *   - Shutter rail GPIO 44 + 5000 us busy-spin:         0x024dbe28..0x024dbe34,
 *                                                       0x024dc714..0x024dc720
 *   - IMX461 SPI4 packet builder / batch / 10x poll:    0x024f6f58 / 0x024fc10c /
 *                                                       0x0250a428 / 0x023939d8
 *   - IMX461 23-mode x 255-register ROM table:          0x028dfc4c
 *
 * HARDWARE SAFETY INVARIANTS (Verified in 2.13 Disassembly):
 *   1. IMX461 VD #2 (0x024dba38) IS PRESERVED BY DEFAULT on any LV->Still
 *      mode switch (mandatory SLVS-EC optical-black / CDS settle frame).
 *   2. 0x02393af0 (`cmp r4, #9` 10x zero-read confirm on 0xfff6c204) IS
 *      PRESERVED INTACT (< 0.5 us XP4 CS-high bus-bridge deglitch guard).
 *   3. Differential SPI4 filter is WHITELIST-ONLY: every register < 0x0100
 *      (standby, mode-select, hold, PLL, VMAX/HMAX, SHR, gain, EFCS timing)
 *      and every dynamic calibration reg (0x0A37..0x0A3B, 0x0A84..0x0A87)
 *      plus all read opcodes (0x82) are ALWAYS transmitted unconditionally.
 *   4. PASS-2 LIVE-HOOK HAZARDS (Verified in 2.13 Disassembly):
 *      - `0x023936b0` (7 callers, incl. generic `0x024fc0e0`) is a SECOND
 *        IMX461 SPI4 write path (`0x028f2000`) sharing DMA handle `0x02a5f4d4`
 *        that bypasses `0x0250a428` — NEVER hook `0x0250a428` alone!
 *      - `0x023939d8` starts async DMA directly from `r0` (`0x028f2940`) —
 *        filtering MUST be in-place (or static BSS), NEVER on the stack!
 *      - GPIO 44 is driven LOW only at `0x02208a44` (param 165 != 0, 12 ms
 *        sleep) and HIGH at `0x022087d4`, `0x024dbe2c`, `0x024dc718`.
 * ========================================================================= */

/* Shutter modes matching GFX100S capture paths */
#define GFX_PRO_SHUTTER_MS    0u /* Mechanical Front + Rear Curtain */
#define GFX_PRO_SHUTTER_EFCS  1u /* Electronic Front Curtain + Mechanical Rear */
#define GFX_PRO_SHUTTER_ES    2u /* Full Electronic Shutter (no curtain/rail) */

/* =========================================================================
 * 1. S1 Pre-Energize Shutter Rail (GPIO 44, 5000 us settle)
 * ========================================================================= */

#define GFX_PRO_SHUTTER_RAIL_GPIO        44u
#define GFX_PRO_SHUTTER_RAIL_SETTLE_US   5000u   /* Exact 0x1388 @ 0x024dbe30 */
#define GFX_PRO_SHUTTER_RAIL_IDLE_OFF_US 250000u /* Auto cool-down after S1 up */

typedef void (*gfx_pro_gpio_write_fn)(uint32_t pin, uint32_t level, void *ctx);
typedef void (*gfx_pro_usleep_fn)(uint32_t usec, void *ctx);
typedef uint32_t (*gfx_pro_now_us_fn)(void *ctx);

typedef struct GfxProRailOps {
    gfx_pro_gpio_write_fn gpio_write;
    gfx_pro_usleep_fn     usleep_us;
    gfx_pro_now_us_fn     now_us;
    void                 *ctx;
} GfxProRailOps;

typedef struct GfxProShutterRailState {
    volatile uint32_t energized;           /* 1 if GPIO 44 is currently driven HIGH (atomic) */
    volatile uint32_t s1_held;             /* 1 while S1 half-press is active (atomic) */
    volatile uint32_t s2_hold;             /* 1 while S2 capture overlap owns GPIO 44 (atomic!) */
    volatile uint32_t energize_ts_us;      /* Wrapping u32 timestamp when rail turned ON */
    volatile uint32_t release_ts_us;       /* Wrapping u32 timestamp when S1/S2 released */
    volatile uint32_t lock_word;           /* Bounded spinlock protecting GPIO 44 transitions */
    uint32_t fast_skip_count;              /* Shots that skipped full 5000 us spin */
    uint32_t partial_sleep_count;          /* Cold-mash shots that slept only remainder */
    uint32_t cold_sleep_count;             /* Shots without S1 pre-energize (full 5000 us) */
    uint32_t total_us_saved;               /* Cumulative microseconds saved */
} GfxProShutterRailState;

void gfx_pro_rail_init(GfxProShutterRailState *st);

/* Call on S1 half-press (GIC 167 -> TSK_UI/RECCONT). Energizes GPIO 44 early
 * for MS/EFCS (no-op for ES). Returns 1 if rail is energized, 0 otherwise. */
uint32_t gfx_pro_rail_on_s1_press(GfxProShutterRailState *st,
                                  const GfxProRailOps *ops,
                                  uint32_t shutter_mode);

/* Call on S1 release. Starts idle cool-down timer so rail powers down cleanly
 * if no S2 shot occurs within GFX_PRO_SHUTTER_RAIL_IDLE_OFF_US. */
void gfx_pro_rail_on_s1_release(GfxProShutterRailState *st,
                                const GfxProRailOps *ops);

/* Periodic housekeeping tick (e.g. 25 ms key timer). Safely powers off GPIO 44
 * after S1 release + IDLE_OFF_US if no capture is active. Returns 1 if turned off. */
uint32_t gfx_pro_rail_tick(GfxProShutterRailState *st,
                           const GfxProRailOps *ops);

/* Drop-in replacement for 0x024dbe28..0x024dbe34 & 0x024dc714..0x024dc720.
 * Guarantees >= 5000 us of continuous GPIO 44 settle time before returning:
 *   - ES mode:               0 us (does not energize GPIO 44)
 *   - S1 held >= 5000 us:    0 us slept (saves full 5000 us!)
 *   - Cold S1+S2 (< 5000 us): sleeps exact remainder (5000 - elapsed_us)
 *   - Rail OFF:              turns ON + sleeps full 5000 us
 * Returns actual microseconds slept. */
uint32_t gfx_pro_rail_ensure_ready(GfxProShutterRailState *st,
                                   const GfxProRailOps *ops,
                                   uint32_t shutter_mode);

/* Immediate safe de-energize (post-shot completion, sleep, power-off, abort). */
void gfx_pro_rail_power_off(GfxProShutterRailState *st,
                            const GfxProRailOps *ops);

/* =========================================================================
 * 2. S2 Concurrent Overlap Coordinator (Lens + IBIS + LV-VD + Rail Barrier)
 * ========================================================================= */

#define GFX_PRO_S2_STAGE_LENS  (1u << 0) /* TSK_LENSDC (0x1661) iris/focus ACK */
#define GFX_PRO_S2_STAGE_IBIS  (1u << 1) /* BIS_BO_S (0x012393c0) IBIS lock ACK */
#define GFX_PRO_S2_STAGE_VD    (1u << 2) /* IMX461 LV-VD #1 (+ mandatory VD #2) */
#define GFX_PRO_S2_STAGE_RAIL  (1u << 3) /* Shutter rail GPIO 44 >= 5000 us */

/* VD #2 (0x024dba38) silicon safety policy */
#define GFX_PRO_VD_PRESERVE_SILICON_DUMMY 1u /* SAFE DEFAULT: keep VD #2 on mode change */
#define GFX_PRO_VD_SINGLE_SAME_MODE_ONLY  2u /* 1 VD only when sensor mode unchanged */

/* Status codes returned by join barrier */
#define GFX_PRO_S2_OK             0u
#define GFX_PRO_S2_PENDING        1u
#define GFX_PRO_S2_ERR_ABORTED    2u
#define GFX_PRO_S2_ERR_TIMEOUT    3u
#define GFX_PRO_S2_ERR_STAGE_FAIL 4u
#define GFX_PRO_S2_ERR_INVALID    5u

typedef uint32_t (*gfx_pro_s2_launch_fn)(void *ctx);
typedef void (*gfx_pro_s2_wait_step_fn)(void *ctx);

typedef struct GfxProS2LaunchOps {
    gfx_pro_s2_launch_fn    launch_lens_async; /* Dispatch TSK_LENSDC 0x1661 */
    gfx_pro_s2_launch_fn    launch_ibis_async; /* Dispatch BIS_BO_S 0x012393c0 */
    gfx_pro_s2_launch_fn    launch_vd_async;   /* Arm CCDTG_TRIG + VD ISR */
    gfx_pro_s2_wait_step_fn wait_step;         /* Yield / WFE / event wait */
    gfx_pro_now_us_fn       now_us;            /* Monotonic u32 us clock */
    void                   *ctx;
} GfxProS2LaunchOps;

typedef struct GfxProS2ShotConfig {
    uint32_t shutter_mode;      /* MS / EFCS / ES */
    uint32_t ibis_enabled;      /* *(u8*)0x01be6480 == 1 */
    uint32_t ibis_already_ready;/* *(u8*)0x01be6494 != 0 (Continuous IS!) */
    uint32_t lens_needs_stop;   /* 1 if aperture/focus command needed at S2 */
    uint32_t same_sensor_mode;  /* 1 ONLY if IMX461 readout mode is unchanged */
    uint32_t vd_policy;         /* GFX_PRO_VD_PRESERVE_SILICON_DUMMY default */
    uint32_t timeout_us;        /* Barrier safety timeout (0 -> 500,000 us) */
} GfxProS2ShotConfig;

typedef struct GfxProS2Coordinator {
    volatile uint32_t active;
    volatile uint32_t required_mask;
    volatile uint32_t completed_mask;
    volatile uint32_t failed_mask;
    volatile uint32_t aborted;
    volatile uint32_t vd_target_count;
    volatile uint32_t vd_seen_count;
    uint32_t          start_ts_us;
    uint32_t          timeout_us;
    uint32_t          shutter_mode;
    uint32_t          shots_completed;
    uint32_t          shots_aborted;
} GfxProS2Coordinator;

void gfx_pro_s2_init(GfxProS2Coordinator *coord);

/* Compute mandatory IMX461 VD wait count honestly from hardware safety rules:
 *   - Mode change (LV -> 102MP Still): ALWAYS 2 (VD #1 latch + VD #2 settle)
 *   - Same mode (no IMX461 mode switch): 1 (current frame end only) */
uint32_t gfx_pro_s2_required_vd_count(const GfxProS2ShotConfig *cfg);

/* Start concurrent S2 preparation at S2 +0 ms.
 * Fires Lens + IBIS + LV-VD concurrently instead of TSK_IMGDC's serial chain.
 * Automatically marks IBIS ready (0 ms) when IBIS is Off or already locked
 * (Continuous IS), and marks Rail ready immediately if S1 pre-energized >= 5 ms.
 * Returns GFX_PRO_S2_OK on successful launch, or error code on launch failure. */
uint32_t gfx_pro_s2_begin_overlap(GfxProS2Coordinator *coord,
                                  GfxProShutterRailState *rail,
                                  const GfxProRailOps *rail_ops,
                                  const GfxProS2LaunchOps *s2_ops,
                                  const GfxProS2ShotConfig *cfg);

/* Thread/ISR-safe completion signalers called from TSK_LENSDC reply (0x154d),
 * BIS_BO_S ready callback, and VD ISR (0x024f6dc8). */
void gfx_pro_s2_signal_stage_done(GfxProS2Coordinator *coord, uint32_t stage_bit);
void gfx_pro_s2_signal_stage_failed(GfxProS2Coordinator *coord, uint32_t stage_bit);
void gfx_pro_s2_signal_vd_irq(GfxProS2Coordinator *coord);
void gfx_pro_s2_request_abort(GfxProS2Coordinator *coord);

/* Non-blocking check: returns 1 ONLY when ALL required stages are complete
 * AND no abort/failure occurred. Never returns 1 early! */
uint32_t gfx_pro_s2_can_fire_exposure(const GfxProS2Coordinator *coord);

/* Blocking atomic join barrier right before exposure trigger (0x02508f20 /
 * 0x02534040). Completes any remaining GPIO 44 rail settle if needed, waits
 * for all required stages, and enforces timeout/abort safety.
 * Returns GFX_PRO_S2_OK ONLY when 100% safe to fire exposure! */
uint32_t gfx_pro_s2_join_before_exposure(GfxProS2Coordinator *coord,
                                         GfxProShutterRailState *rail,
                                         const GfxProRailOps *rail_ops,
                                         const GfxProS2LaunchOps *s2_ops);

/* =========================================================================
 * 3. Safe Whitelist-Only Differential IMX461 SPI4 Filter
 *    Exact 8-byte wire packet format from 0x024f6f58 / 0x034ef37a:
 *      pkt[0] = opcode (0x81 = write, 0x82 = read)
 *      pkt[1] = reg_addr[15:8]
 *      pkt[2] = reg_addr[7:0]
 *      pkt[3] = reg_val[7:0]
 *      pkt[4..7] = 0
 * ========================================================================= */

#define GFX_PRO_IMX461_OP_WRITE      0x81u
#define GFX_PRO_IMX461_OP_READ       0x82u
#define GFX_PRO_IMX461_SHADOW_MAX    0x0B00u /* Covers 0x0000..0x0AFF */
#define GFX_PRO_IMX461_VALID_WORDS   (GFX_PRO_IMX461_SHADOW_MAX / 32u) /* 88 words */
#define GFX_PRO_IMX461_MAX_BATCH     256u    /* 2048 B DMA buffer @ 0x028f2940 */
#define GFX_PRO_SPI4_ERR_OVERFLOW    0xFFFFFFFFu /* Returned by filter_batch if out_cap exceeded */

typedef struct GfxProImx461Shadow {
    uint32_t valid_bits[GFX_PRO_IMX461_VALID_WORDS]; /* 352 B */
    uint8_t  values[GFX_PRO_IMX461_SHADOW_MAX];      /* 2816 B */
    uint32_t total_in_packets;
    uint32_t total_out_packets;
    uint32_t total_skipped_packets;
    uint32_t total_forced_packets;
    uint32_t invalidation_count;
} GfxProImx461Shadow;

void gfx_pro_spi4_shadow_init(GfxProImx461Shadow *sh);

/* Full invalidation — MUST be called on sensor power-cycle, hard reset,
 * sleep/wake, or any standby entry. Also auto-triggered on reg 0x0000 writes. */
void gfx_pro_spi4_shadow_invalidate(GfxProImx461Shadow *sh);

/* Returns 1 ONLY for proven-idempotent static IMX461 config/timing/bias/LUT
 * registers. Returns 0 (FORCE WRITE) for:
 *   - ALL reg < 0x0100 (Standby, Mode, Hold, PLL, VMAX/HMAX, SHR, Gain, EFCS)
 *   - Dynamic per-body cal regs 0x0A37..0x0A3B & mode-timing 0x0A84..0x0A87
 *   - Anything outside proven static banks (0x0100..0x02FF, 0x0400..0x07FF, 0x0A00..0x0AFF) */
uint32_t gfx_pro_spi4_is_whitelisted_reg(uint16_t reg_addr);

/* Filters an incoming batch of `in_count` 8-byte SPI4 packets (`in_pkts`)
 * into `out_pkts` (may alias `in_pkts` for in-place compaction at 0x028f2940!).
 * Updates shadow state ONLY for packets kept/verified; automatically invalidates
 * shadow on any standby/reset write to reg 0x0000 (val != 0x04).
 * Returns filtered packet count `out_count <= in_count`. */
uint32_t gfx_pro_spi4_filter_batch(GfxProImx461Shadow *sh,
                                   const uint8_t *in_pkts,
                                   uint32_t in_count,
                                   uint8_t *out_pkts,
                                   uint32_t out_cap);

/* Drop-in hook wrapper matching stock 0x0250a428(buf, count, async_flag).
 * Filters in-place into caller's scratch buffer `work_pkts` (never mutates
 * ROM inputs), calls `stock_send_fn` only if filtered count > 0, and preserves
 * stock 0x02393af0 (`cmp r4, #9`) intact inside `stock_send_fn`. */
typedef uint32_t (*gfx_pro_stock_spi4_send_fn)(const uint8_t *pkts,
                                               uint32_t count,
                                               uint32_t async_flag,
                                               void *ctx);

uint32_t gfx_pro_spi4_send_filtered(GfxProImx461Shadow *sh,
                                    const uint8_t *in_pkts,
                                    uint32_t in_count,
                                    uint32_t async_flag,
                                    uint8_t *work_pkts,
                                    uint32_t work_cap,
                                    gfx_pro_stock_spi4_send_fn stock_send_fn,
                                    void *ctx);

/* =========================================================================
 * 4. Verified GFX100S 2.13 Live GPIO 44 Rail BL Hooks (VD #2 Preserved!)
 *    Exhaustive scan across 0x01000000..0x02800000 confirmed ONLY 4 sites:
 *      - 0x024dbe34 (exp 0xebb939a2 -> bl 0x0132a4c4(5000)) -> rail_wait_5ms_hook
 *      - 0x024dc720 (exp 0xebb93767 -> bl 0x0132a4c4(5000)) -> rail_wait_5ms_hook
 *      - 0x022087dc (exp 0xebc48738 -> bl 0x0132a4c4(5000)) -> rail_wait_5ms_hook
 *      - 0x02208a44 (exp 0xebc47d02 -> bl 0x01327e54(44,0)) -> rail_gpio_off_hook
 * ========================================================================= */
#define GFX_PRO_FW_GPIO_WRITE_ADDR       0x01327E54u
#define GFX_PRO_FW_USLEEP_ADDR           0x0132A4C4u

extern GfxProShutterRailState g_pro_shutter_rail;

void gfx_pro_shutter_rail_wait_5ms_hook(uint32_t usec);
void gfx_pro_shutter_rail_gpio_off_hook(uint32_t pin, uint32_t level);
void gfx_pro_shutter_rail_s1_press_hw(uint32_t shutter_mode);
void gfx_pro_shutter_rail_s1_release_hw(void);
void gfx_pro_shutter_rail_tick_hw(void);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_SHUTTER_LAG_ACCEL_H */
