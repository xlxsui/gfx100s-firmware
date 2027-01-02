/*
 * GFX100S v2.13 Pro Stills Suite (`pro_v47_pro_stills.h`)
 *
 * Adds three photographer-requested pure-integer features tailored for
 * 16-bit Pure-RAW still photography with FUJINON GF 45-100mm F4 R LM OIS WR:
 *   1. Medium-Format Real-Time DOF & Hyperfocal HUD (43.8x32.9mm, CoC = 36 um):
 *      - Strictly read-only hardware readout of verified v2.13 RAM addresses:
 *          * Focal Length : 0x01CC04FE ($INFO uhFocalLength, mm),
 *                           *(u32*)0x01A45F60 + 0x1A50 (mm x10),
 *                           0x01C983EC ($INPUT uwFocalLength)
 *          * Aperture     : 0x01C7415C ($BACKUP uhDotlcd_FNumber_Output, F x100),
 *                           0x01C734C8 ($BACKUP hFNumber, F x100)
 *          * Focus Dist   : *(u32*)0x02D63ED8 + 0x19A4 (uwTargetPos),
 *                           +0x19A8 (uwNearPos), +0x19AC (uwFarPos),
 *                           0x01CC2738 ($INFO_REC boMfDistFlag)
 *      - Pure-integer 64/32 restoring division (ZERO __aeabi_uldivmod, ZERO VFP/NEON)
 *   2. Pure-2.13 40x40 Missing-Eye Retry (`v25` @ 0x025A7B34 + 0x025A7A90):
 *      - 36x36 primary eye search (19% faster) with automatic 40x40 / 0.35-radius
 *        retry via stock 0x025A7840 (gfx_single_eye_search_fast) when primary fails
 *   3. Fail-Closed Static IS MODE BOOST Half-Press S1 Gate (default OFF at boot!):
 *      - Switches verified BISCOM profile 1 (Still Normal) -> 6 (Still IS MODE BOOST,
 *        BIS MCU cmd=6, GF OIS cmd=1) ONLY during Still S1 half-press via 0x0123BC78,
 *        immediately restoring profile 1 on S1 release / S2 / mode exit / 15s timeout,
 *        and permanently self-disarming if 0x0123BC78 != 0 or boBisErr / boBisCommErr!
 *
 * STRICT SAFETY INVARIANTS:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP, ZERO libc / *UND*, ZERO div64
 *   - ZERO NOR writes, ZERO BKUP NVRAM writes, ZERO Wi-Fi hooks
 */

#ifndef GFX100S_PRO_V47_PRO_STILLS_H
#define GFX100S_PRO_V47_PRO_STILLS_H

#include <stdint.h>
#include "pro_media_busy.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Verified GFX100S v2.13 Pure-2.13 Hardware Addresses
 * ============================================================================ */

/* Live Lens / DOF Telemetry (100% Read-Only!) */
#define PRO_V47_FW_INFO_FOCAL_U16       0x01CC04FEu /* $INFO uhFocalLength (u16, mm, e.g. 45..100) */
#define PRO_V47_FW_INPUT_FOCAL_U32      0x01C983ECu /* $INPUT uwFocalLength (u32) */
#define PRO_V47_FW_BKUP_FNUM_DOTLCD_U16 0x01C7415Cu /* $BACKUP[0] uhDotlcd_FNumber_Output (F*100) */
#define PRO_V47_FW_BKUP_FNUM_U16        0x01C734C8u /* $BACKUP[0] hFNumber (F*100) */
#define PRO_V47_FW_REC_INFO_PTR_ADDR    0x01A45F60u /* *(u32*) -> UI RecInfo struct */
#define PRO_V47_FW_DIST_REC_PTR_ADDR    0x02D63ED8u /* Z20 publisher 0x0226BC78 */
#define PRO_V47_FW_DIST_LUT_U16         0x01C5EE88u /* Z20 object_mm, u16[101] mm */
#define PRO_V47_FW_CROP_U8              0x01C98445u /* Z17 $INPUT+0x58D */
#define PRO_V47_REC_INFO_TARGET_OFF     0x19A4u     /* u32 uwTargetPos (0..100 scale bar) */
#define PRO_V47_REC_INFO_NEAR_OFF       0x19A8u     /* u32 uwNearPos */
#define PRO_V47_REC_INFO_FAR_OFF        0x19ACu     /* u32 uwFarPos */
#define PRO_V47_REC_INFO_DIST_MM_U16_OFF 0x19B0u    /* u16 calibrated object distance in exact mm (0xFFFF=INF, S10 0x03C5162C!) */
#define PRO_V47_REC_INFO_FOCAL_X10_OFF  0x1A50u     /* u32 focal_mm * 10 (divided by 10 @ 0x03C38A98) */
#define PRO_V47_FW_MF_DIST_FLAG_U8      0x01CC2738u /* $INFO_REC boMfDistFlag (u8) */
/* Fix 14 (LENS_MOUNT_AND_IBIS_OIS.md): Live zoom focal length from $CFG 0x00722050 + z0*3 (0.01 mm 24-bit LE) */
#define PRO_V47_FW_CFGDATA_PTR_U32      0x018C3CF0u /* *(u32*) -> $CFG RAM mirror base (e.g. 0x04E08000) */
#define PRO_V47_CFG_ZOOM_STEPS_OFF      0x00720210u /* u8 zoom step count (0x0132EDB0, clamped 1..100) */
#define PRO_V47_CFG_ZOOM_NORM_OFF       0x00720212u /* u8 focus/dist zone count (0x0132D410 -> $CFG+0x73C400, NOT zoom!) */
#define PRO_V47_CFG_FOCAL_TBL_OFF       0x00722050u /* u24 LE[steps] in 0.01 mm units (0x0132EE98, indexed by bis_zoom-1) */
#define PRO_V47_CFG_TC_DEN_OFF          0x00005800u /* u16 LE CoC 0.1 um (413=41.3um @ 0x0132FB64; dead 0x0132EEE4 unused!) */
#define PRO_V47_CFG_TC_NUM_OFF          0x00005804u /* u16 LE (dead 0x0132EEE4 unused!) */
#define PRO_V47_FW_LENS_ZOOM_IDX_U8     0x01A3C250u /* u8 22-step iris/aperture step code (NOT zoom — NEVER index $CFG+0x722050!) */
#define PRO_V47_FW_BIS_ZOOM_IDX_U32     0x0181272Cu /* u32 ONLY verified live 1-based zoom step (1..40, 0x0123BA2C) */

/* Medium-Format IMX461 Optical Constants (43.8 x 32.9 mm, 54.8 mm diag) */
#define PRO_V47_CROP_COC_UM             29u
#define PRO_V47_MF_COC_UM               36u         /* Standard MF CoC = 0.036 mm (d / 1500) */
#define PRO_V47_DIST_INF_MM             0xFFFFFFFFu /* Infinity sentinel */

/* Pure-2.13 Eye Detector Hook & Callee Addresses (verified @ 0x025A7A4C..0x025A7B94) */
#define PRO_V47_FW_EYE_WIN_INSN_ADDR    0x025A7A90u /* exp 0xE3A03028 (mov r3,#40) -> #36 */
#define PRO_V47_FW_EYE_EPILOGUE_ADDR    0x025A7B34u /* exp 0xE1A00003 (mov r0,r3), resume 0x025A7B38 */
#define PRO_V47_FW_EYE_SEARCH_FN        0x025A7840u /* single_eye_search (calls gfx_single_eye_search_fast!) */
#define PRO_V47_FW_EYE_ROLL_LUT         0x028ED7D0u /* u16[12]: 0,30,60,...,330 deg */

/* Pure-2.13 BISCOM Static IS MODE BOOST Hardware Addresses (verified @ 0x0123B1AC & 0x0226469C) */
#define PRO_V47_FW_BISCOM_SET_PROF_FN   0x0123BC78u /* int biscom_set_profile(u32 pan, u32 lens, u32 prof, void *cb) */
#define PRO_V47_FW_BIS_ACTIVE_PROF_U8   0x01812729u /* u8 active profile: 1=Still Shoot-Only, 2=Still Cont/OIS, 6=Still Boost, 4=Mov, 7=Mov Boost */
#define PRO_V47_FW_BIS_APP_STRUCT_ADDR  0x0338039Cu /* +0x10 app_mode, +0x19 pan_flag, +0x1A lens_flag */
#define PRO_V47_FW_BIS_ERR_U8           0x01CC280Bu /* $INFO_REC boBisErr (u8) */
#define PRO_V47_FW_BIS_COMM_ERR_U8      0x01CC280Cu /* $INFO_REC boBisCommunicationErr (u8) */
#define PRO_V47_FW_LENS_OIS_ERR_U8      0x01CC0489u /* $INFO boErrLensOisErr (u8) */
#define PRO_V47_FW_BISCOM_APPLY_BL_ADDR 0x02264750u /* Stock serialized IBIS task BL 0x0123BC78 (exp 0xEBBF5D48) */
#define PRO_V47_FW_RECCONT_MSG_BL_ADDR  0x02225E08u /* TSK_RECCONT main loop BL 0x022BA634 (exp 0xEB025209) */
#define PRO_V47_FW_RECCONT_MSG_STOCK_FN 0x022BA634u /* Stock TSK_RECCONT msg pre-handler */
#define PRO_V47_FW_BIS_MSG_POST_FN      0x022595B4u /* void bis_msg_post(u32 msg_id, u32 a1, u32 a2) -> MBX 0x0E */
#define PRO_V47_FW_BIS_CONSUME_FN       0x0226445Cu /* Z2 u32 bis_consume(void), reads REC_MSG */
#define PRO_V47_FW_REC_MSG_U16          0x02D60748u
#define PRO_V47_FW_BIS_CALLBACK_U32     0x01879D44u /* A8 completion target */
#define PRO_V47_FW_BIS_POST_PROFILE_FN  0x0226432Cu
#define PRO_V47_BIS_COMPLETE_MSG_ID     0x120Au
#define PRO_V47_FW_BIS_CMD_DISPATCH_FN  0x022644A8u /* u32 bis_cmd_dispatch(cmd,a1,app,a3,pan,lens,a6,out) */
#define PRO_V47_FW_SM2D_STATE_U16       0x032B9882u /* SM 0x2D (REC_M_IMG_STABI) cur_state (5=LV idle, 3=wait 0x120A) */
#define PRO_V47_FW_IN_BLUR_MODE_U8      0x01C97F79u /* $INPUT+0xC1 in_blur_mode: 0=OFF/OIS-SW-OFF, 1=Cont, 2=ShootOnly, 6=Boost */
#define PRO_V47_FW_BKUP_BLUR_MODE_U8    0x01C73527u /* $BACKUP[0] bkup_blur_mode: 0=Cont, 1=ShootOnly, 2=OFF (inverted!) */
#define PRO_V47_FW_IN_LENS_OIS_U8       0x01C98423u /* $INPUT+0x56B in_lens_ois_mode: 0=OFF, 1=ON, 2=NONE */
#define PRO_V47_FW_IN_REC_MODE_U8       0x01C97EB8u /* $INPUT[0] rec_cfg[0]: 0x2C=Movie, 0x1D=non-still */
#define PRO_V47_FW_BIS_HAS_OIS_U8       0x01879D23u /* u8: 0=non-OIS lens, 1=OIS lens (latched @ 0x0123B1DC) */
#define PRO_V47_FW_BIS_BARRIER_U8       0x01879D2Bu /* u8: completion counter (0=in-flight, >=1 non-OIS idle, >=2 OIS idle) */
#define PRO_V47_FW_BIS_APP_PAN_U8       0x033803B5u /* bis_app_struct + 0x19 pan_flag */
#define PRO_V47_FW_BIS_APP_LENS_U8      0x033803B6u /* bis_app_struct + 0x1A lens_flag */
#define PRO_V47_RECCONT_BOOST_MSG_ID    0x7E7Fu     /* Verified 0 occurrences in S07; arg1=0, arg2=0 */
#define PRO_V47_BOOST_POST_MIN_TICKS    15u         /* 150 ms rate limit between TSK_RECCONT posts */
#define PRO_V47_FW_MOVIE_SW_WORD_U32    0x01CBF518u /* u32 bit26 = physical MOVIE switch */
#define PRO_V47_FW_MOVIE_SW_BIT         0x04000000u

#define PRO_V47_BOOST_MODE_OFF          0u          /* Fail-closed OFF (stock) */
#define PRO_V47_BOOST_MODE_SHOOT_S1     1u          /* Upgrade req_prof==1 (Shooting-Only S1) -> 6 */
#define PRO_V47_BOOST_MODE_CONT_S1      2u          /* Upgrade req_prof==1 OR 2 (Cont+S1) -> 6 */

#define PRO_V47_BIS_PROF_STILL_NORMAL   1u          /* Verified @ 0x0226469C: Still Shoot-Only IBIS */
#define PRO_V47_BIS_PROF_STILL_CONT     2u          /* Verified @ 0x0226469C: Still Continuous IBIS / GF 45-100 OIS */
#define PRO_V47_BIS_PROF_STILL_BOOST    6u          /* Verified @ 0x0225AB54 -> 0x022646E4 -> 0x0123B21C */
#define PRO_V47_BIS_BOOST_MAX_TICKS     1500u       /* 15.0 s hard auto-restore safety cap */

/* ============================================================================
 * 2. Data Structures
 * ============================================================================ */

typedef struct {
    uint16_t focal_mm_x10;     /* e.g. 450 = 45.0 mm, 1000 = 100.0 mm; 0 = invalid */
    uint16_t fnum_x10;         /* e.g. 40 = F4.0, 80 = F8.0, 110 = F11.0; 0 = invalid */
    uint32_t focus_dist_mm;    /* Focus distance in mm (0 = unknown, 0xFFFFFFFF = INF) */
    uint32_t hyperfocal_mm;    /* Medium-format hyperfocal distance in mm */
    uint32_t dof_near_mm;      /* Near sharp limit in mm (0 if focus_dist_mm unknown) */
    uint32_t dof_far_mm;       /* Far sharp limit in mm (0xFFFFFFFF = INF, 0 if unknown) */
    uint8_t  valid;            /* 1 if focal & fnum valid (hyperfocal valid) */
    uint8_t  dist_valid;       /* 1 if focus_dist_mm & near/far valid */
    uint8_t  is_hyperfocal;    /* 1 if far limit reaches infinity */
    uint8_t  dist_is_scale;    /* 1 if focus distance came from 0..100 normalized bar */

    /* Raw hardware register mirrors for 1st real-camera GF 45-100 telemetry audit */
    uint16_t raw_fl_info;
    uint16_t raw_fl_x10;
    uint16_t raw_fnum_dotlcd;
    uint16_t raw_fnum_bkup;
    uint32_t raw_dist_target;
    uint32_t raw_dist_near;
    uint32_t raw_dist_far;
} ProV47DofState;

typedef struct {
    uint8_t  enabled;          /* Default 0 (OFF) at boot! Opt-in fail-closed gate */
    uint8_t  active;           /* 1 while BISCOM profile 6 (Still Boost) is engaged */
    uint8_t  faulted;          /* 1 = permanently disarmed after BISCOM error */
    uint8_t  saved_profile;    /* Saved stock profile (expected 1) */
    uint8_t  saved_r0;         /* Saved pan/ois flag */
    uint8_t  saved_r1;         /* Saved lens_type arg (0/1/2) */
    uint8_t  last_hw_profile;  /* Last observed *(u8*)0x01812729 */
    uint8_t  want_boost;       /* v0.4.25 (was pad0, 0 ABI shift): 1=TSK_RECCONT apply prof 6, 0=prof 2 */
    uint16_t last_bis_err_bits;/* bit0=boBisErr, bit1=boBisCommErr, bit8..15=last rc */
    uint8_t  pending_120a;     /* RECCONT owns one command 7 completion */
    uint8_t  pad1;
    uint32_t engage_tick;      /* 10ms tick when Boost engaged */
    uint32_t engage_count;     /* Total successful Boost engages */
    uint32_t restore_count;    /* Total restores back to stock Still Normal */
} ProV47IbisBoostState;
_Static_assert(sizeof(ProV47IbisBoostState) == 24u, "preserve shared boost offsets");

typedef struct {
    uint32_t attempts;         /* Number of primary-miss frames retried at 40x40/0.35r */
    uint32_t hits;             /* Number of eyes/frames recovered by retry */
    uint32_t fast_skips;       /* Number of primary-hit frames bypassed immediately */
} ProV47EyeRetryStats;

/* Host-testable HAL for IS MODE BOOST (defaults to real v2.13 MMIO/BISCOM on ARM) */
typedef struct {
    int      (*biscom_set_profile)(uint32_t r0_pan, uint32_t r1_lens,
                                   uint32_t r2_prof, void *cb, void *ctx);
    uint8_t  (*read_active_profile)(void *ctx);
    void     (*read_bis_app_args)(uint32_t *out_r0, uint32_t *out_r1, void *ctx);
    void     (*read_bis_err_flags)(uint8_t *out_bis_err, uint8_t *out_comm_err, void *ctx);
    void    *ctx;
} ProV47BisHal;

/* Host-testable HAL for 40x40 Missing-Eye Retry */
typedef uint32_t (*ProV47EyeSearchFn)(uint16_t *xy_inout, const uint8_t *img,
                                      uint32_t w, uint32_t h, uint32_t radius,
                                      const uint16_t *cfg5, uint32_t roll_deg,
                                      uint32_t eye_mode);

/* ============================================================================
 * 3. Public Pure-Integer APIs (Host-Testable + Bare-Metal ARMv7)
 * ============================================================================ */

/* Feature #2: Medium-Format DOF & Hyperfocal Math + HUD Formatting */
uint32_t gfx_pro_v47_dof_compute(uint16_t focal_mm_x10, uint16_t fnum_x10,
                                 uint32_t focus_dist_mm, uint32_t coc_um,
                                 ProV47DofState *out);

uint16_t gfx_pro_v47_decode_cfg_focal_x10(const uint8_t *cfg_base,
                                          uint8_t raw_zoom_u8,
                                          uint32_t bis_zoom_1based);

uint32_t gfx_pro_v47_decode_lens_raw_ex(uint16_t raw_fl_info, uint32_t raw_fl_input,
                                        uint32_t raw_fl_x10, uint16_t cfg_fl_x10,
                                        uint16_t raw_fnum_dotlcd, uint16_t raw_fnum_bkup,
                                        uint16_t rec_dist_mm_u16,
                                        uint32_t raw_dist_target, uint32_t raw_dist_near,
                                        uint32_t raw_dist_far, uint8_t mf_dist_flag,
                                        ProV47DofState *out);

uint32_t gfx_pro_v47_decode_lens_raw(uint16_t raw_fl_info, uint32_t raw_fl_input,
                                     uint32_t raw_fl_x10,
                                     uint16_t raw_fnum_dotlcd, uint16_t raw_fnum_bkup,
                                     uint32_t raw_dist_target, uint32_t raw_dist_near,
                                     uint32_t raw_dist_far, uint8_t mf_dist_flag,
                                     ProV47DofState *out);

uint32_t gfx_pro_v47_format_dof_hud(const ProV47DofState *dof,
                                    uint8_t dgo_armed, uint8_t dgo_phase,
                                    uint8_t boost_active, uint8_t boost_enabled,
                                    char *buf, uint32_t buf_cap);

/* Feature #4A: 40x40 / 0.35r Missing-Eye Retry Core */
uint32_t gfx_pro_v47_eye_missing_retry_core(const uint8_t *desc, const uint8_t *img,
                                            uint32_t w, uint32_t h, uint16_t *out_xy4,
                                            uint32_t orig_status,
                                            const uint16_t *roll_lut12,
                                            ProV47EyeSearchFn search_fn,
                                            ProV47EyeRetryStats *stats);

/* Feature #4B: Fail-Closed Static IS MODE BOOST (v0.4.19: Serialized via Stock IBIS SM @ 0x02264750!) */
void     gfx_pro_v47_boost_init(ProV47IbisBoostState *st);
uint32_t gfx_pro_v47_boost_set_enabled(ProV47IbisBoostState *st, uint8_t enable);
uint32_t gfx_pro_v47_boost_filter_profile_ex(ProV47IbisBoostState *st, uint32_t req_prof,
                                             uint8_t is_movie, uint8_t bis_err,
                                             uint8_t comm_err, uint8_t lens_ois_err);
uint32_t gfx_pro_v47_boost_filter_profile(ProV47IbisBoostState *st, uint32_t req_prof,
                                          uint8_t is_movie, uint8_t bis_err, uint8_t comm_err);
uint32_t gfx_pro_v47_boost_on_s1(ProV47IbisBoostState *st, const ProV47BisHal *hal,
                                 uint8_t pressed, uint32_t now_tick,
                                 uint8_t ui_mode, uint8_t is_movie,
                                 uint8_t is_sleeping, uint32_t ibis_mode);
uint32_t gfx_pro_v47_boost_tick(ProV47IbisBoostState *st, const ProV47BisHal *hal,
                                uint32_t now_tick, uint8_t ui_mode,
                                uint8_t is_movie, uint8_t is_sleeping);
uint32_t gfx_pro_v47_boost_force_restore(ProV47IbisBoostState *st, const ProV47BisHal *hal);
uint8_t  gfx_pro_v47_boost_eval_want(uint8_t boost_mode, uint8_t in_blur_mode, uint8_t s1_held,
                                     uint8_t ui_mode, uint8_t is_movie, uint8_t is_sleeping,
                                     uint8_t drive_still, uint8_t faulted);
int      gfx_pro_v47_biscom_prof_hook(uint32_t r0_pan, uint32_t r1_lens,
                                      uint32_t r2_prof, void *r3_cb);
uint32_t gfx_pro_v47_reccont_msg_hook(void *msg_hdr);

/* Live Global State Accessors (backed inside ProAiSharedState @ 0x00880000!) */
void     gfx_pro_v47_poll_lens_hw(void);
void     gfx_pro_v47_hw_boost_on_s1(uint8_t pressed, uint32_t now_tick,
                                    uint8_t ui_mode, uint8_t is_movie,
                                    uint8_t is_sleeping, uint32_t ibis_mode);
void     gfx_pro_v47_hw_boost_tick(uint32_t now_tick, uint8_t ui_mode,
                                   uint8_t is_movie, uint8_t is_sleeping);
void     gfx_pro_v47_hw_boost_force_restore(void);

/* ============================================================================
 * 4. v0.4.9 / v0.4.23 One-Press Auto-Burst Shutter Sequencer
 *
 * v0.4.23 Disassembly-Proven Real-Silicon Fix (replaces broken key_post 0x0123D2D8!):
 *   - 0x0123D2D8(3,1) corrupted hw_key_matrix_table[slot_S1][+0x19] (0x0181285D,
 *     toggled by physical GPIO ISR 0x0123D4E0 -> inverted S1 polarity!) and cleared
 *     [0x01CBF500] bits 7/8 mid-AF-S at 400 ms, aborting capture.
 *   - Stock canonical programmatic shutter trigger is ui_post_event(0xA049, 0)
 *     @ 0x0115A664 -> TSK_UI -> SM 0x46 ev=0xCD -> 0x0201278C (st=4/6/28) ->
 *     0x020C7A98() pushing (7,0x100,0),(8,0x100,0),(8,0x100,0x800),(7,0x100,0x800)
 *     onto PriorityEvf (0x0211F354==1: NEVER mutates [0x01CBF500] or slot_S1!).
 *   - If user still holds physical S1 (SM 0x46 state 0x02D6A898 == 13), posts
 *     (0x0008, 0x100) + (0x0808, 0x100) directly into 0x01FBEA70 -> ui_state_post(0x8A)!
 *   - Dynamic long-exposure per-shot timeout scales with $BACKUP+0xD78 (0x01C74114)
 *     and resets on rising scr in {0x015A, 0x0509} with bounded active grace.
 * ============================================================================ */

#define PRO_V49_FW_KEY_POST_FN        0x0123D2D8u /* Legacy reference only — NEVER called on ARM! */
/* Z4 ROW(i) = 0x018127C4 + 32*i, stable byte +0x19. */
#define PRO_V49_FW_BLE_S1_STABLE_U8  0x01812E1Du
#define PRO_V49_FW_BLE_S2_STABLE_U8  0x01812E3Du
#define PRO_V49_FW_CONT_MODE_U8      0x01C97EBCu /* $INPUT+4 */
#define PRO_V49_FW_MULTI_EXP_U8      0x01C97F38u /* $INPUT+0x80 */
#define PRO_V49_FW_INTERVAL_U8       0x01C733A0u /* $BACKUP[0]+4 bit 5, read only */
#define PRO_V49_FW_BLE_KEY_SET_FN     0x0123E5D8u /* v0.4.25: void ble_remote_key_set(u32 mode): 0=rel, 1=S1, 2=S1+S2 */
#define PRO_V49_FW_UI_POST_EVENT_FN   0x0115A664u /* Legacy v0.4.23 reference (host tests only) */
#define PRO_V49_EVT_AUTO_SHUTTER      0x0000A049u /* Legacy v0.4.23 (failed in AF-S; retired on ARM in v0.4.25) */
#define PRO_V49_EVT_KEY_S1            0x00000007u /* KEY_S1 press */
#define PRO_V49_EVT_KEY_S2            0x00000008u /* KEY_S2 press */
#define PRO_V49_EVT_KEY_REL_BIT       0x00000800u /* Release modifier OR'd into ev_id */
#define PRO_V49_EVT_SUB_SYNTH_SAFE    0x00000100u /* 0x0211F354==1: ZERO [0x01CBF500] mutation! */
#define PRO_V49_FW_SM46_STATE_U16     0x02D6A898u /* SM 0x46 state (0x02D6A80C+0x46*2): 4/6/28=IDLE, 7=AF, 13=S1 */
#define PRO_V49_SM46_STATE_UNKNOWN    0xFFFFu
#define PRO_V49_FW_DOTLCD_SS_S32      0x01C74114u /* $BACKUP+0xD78 wDotlcd_ShutterSpeed_Output (<0 => -cs, -1=BULB) */
#define PRO_V49_FW_DRIVE_STILL_U8     0x01C73842u /* $BACKUP bMenuDriveStill: 0=Single, 3/4=CH/CL, 5/7=BKT, 14=PS */
#define PRO_V49_FW_SELF_TIMER_U8      0x01C97F7Fu /* $INPUT+0xC7 eModeSelfTimer: 0=OFF, 1=10s, 2=2s */
#define PRO_V49_FW_FOCUS_MODE_U8      0x01C97F22u /* $INPUT eFocusMode: 0=MF, 1..4=AF-S, 5..9=AF-C */
#define PRO_V49_FW_AF_STATUS_U8       0x01CC1CF5u /* u8: 0=NONE, 1=SEARCH, 2=AF-S LOCK */
#define PRO_V49_PHYS_KEY_S1           2u
#define PRO_V49_PHYS_KEY_S2           3u
#define PRO_V49_FW_LAST_SCR_NO_U16    0x01CC6424u /* 0x0102=LV idle; 0x015A / 0x0509 = active S2 shutter capture */
#define PRO_V49_SCR_LV_IDLE           0x0102u
#define PRO_V49_SCR_S2_ACTIVE         0x0509u
#define PRO_V49_SCR_S2_ACTIVE_ALT     0x015Au     /* Verified real-silicon GFX100S 2.13 S2 screen! */
/* R2-P0-1: Dead 0x0186DA30/0x0186DC80 replaced by gfx_pro_is_media_write_busy() in pro_media_busy.h! */

#define PRO_V49_BURST_IDLE            0u
#define PRO_V49_BURST_COOLDOWN        1u
#define PRO_V49_BURST_HOLD_S2         2u
#define PRO_V49_BURST_WAIT_SHOT       3u
#define PRO_V49_BURST_HOLD_S1         4u          /* v0.4.25 BLE virtual key mode=1 (AF-S lock wait) */
#define PRO_V49_BURST_RELEASE_S2      5u          /* v0.4.25 BLE virtual key 2->1 (strict S2 release BEFORE S1!) */
#define PRO_V49_BURST_RELEASE_S1      6u          /* v0.4.25 BLE virtual key 1->0 (clean S1 release debounce) */

#define PRO_V49_FIRST_SETTLE_TICKS    12u  /* 120 ms after user's Shot 0 tap before Shot 1 */
#define PRO_V49_INTER_SETTLE_TICKS    15u  /* 150 ms settle between subsequent auto shots */
#define PRO_V49_AFS_LOCK_MAX_TICKS    25u  /* 250 ms max AF-S lock wait in COOLDOWN (legacy) */
#define PRO_V49_COOLDOWN_MAX_TICKS    40u  /* 400 ms COOLDOWN sticky-0x015A watchdog */
#define PRO_V49_COOLDOWN_SM46_TICKS   100u /* 1.0 s max wait for SM 0x46 to return to {4,6,28,13} */
#define PRO_V49_S2_HOLD_MIN_TICKS      4u  /*  40 ms min pulse before accepting rising 0x015A */
#define PRO_V49_S2_HOLD_TICKS         15u  /* 150 ms standard hold (legacy) */
#define PRO_V49_S2_HOLD_AFS_TICKS     40u  /* 400 ms hold ceiling (legacy) */
#define PRO_V49_SHOT_TIMEOUT_TICKS    800u /* 8.0 s base per-shot watchdog (fractional SS) */
#define PRO_V49_EXP_ACTIVE_GRACE_TKS  1200u/* +12.0 s bounded grace while scr in {0x015A,0x0509} or busy */
#define PRO_V49_MAX_AUTO_FIRES        63u  /* Hard runaway ceiling */

/* v0.4.25 BLE Remote Virtual Key (0x0123E5D8) timing constants (10 ms RTOS tick units) */
#define PRO_V49_BLE_DEB_TICKS          10u /* Fallback for two 25 ms scans plus scheduler jitter */
#define PRO_V49_BLE_COOLDOWN_MAX_TKS  200u /* 2.0 s max COOLDOWN settle wait (40 ticks @ 20 Hz) */
#define PRO_V49_BLE_AFS_HOLD_MAX_TKS  150u /* 1.5 s max AF-S lock wait in HOLD_S1 (30 ticks @ 20 Hz) */
#define PRO_V49_BLE_S2_MAX_TKS         20u /* 200 ms max HOLD_S2 cap (4 ticks @ 20 Hz) when locked/MF/AF-C */
#define PRO_V49_BLE_S2_AFS_DEF_TKS    150u /* 1.5 s max HOLD_S2 cap if AF-S deferred without lock */

/* Internal bitflags packed inside ProAutoBurstState.s2_held (preserves 20 B struct size!) */
#define PRO_V49_FLAG_S2_HELD          (1u << 0) /* Legacy synthetic S2=1 / v0.4.25 BLE virtual key owned (!=0) */
#define PRO_V49_FLAG_S1_SYNTH_HELD    (1u << 1) /* Legacy slot[S1]=1 / v0.4.25 BLE virtual S2 asserted (mode==2) */
#define PRO_V49_FLAG_BLE_OWNED        PRO_V49_FLAG_S2_HELD
#define PRO_V49_FLAG_BLE_S2_ON        PRO_V49_FLAG_S1_SYNTH_HELD
#define PRO_V49_FLAG_SAW_NON_S2_SCR   (1u << 2) /* Observed scr != 0x015A/0x0509 before rising edge */
#define PRO_V49_FLAG_SAW_ACTIVE_SCR   (1u << 3) /* Observed rising scr in {0x015A,0x0509} */
#define PRO_V49_FLAG_CANCEL_PENDING   (1u << 4) /* v0.4.25: Completing ordered 2->1->0 release before abort */
#define PRO_V49_FLAG_SETTLE_MASK      0x60u     /* v0.4.25: 2-bit consecutive LV-idle settle counter (0..2, COOLDOWN only) */
#define PRO_V49_FLAG_SETTLE_SHIFT     5u
#define PRO_V49_FLAG_S1_SYNC_BACK     (1u << 5) /* v0.4.25 P1-3: Exited HOLD_S1 on stale lnd_done/busy -> return to COOLDOWN */
#define PRO_V49_FLAG_SHOT_TRIG        (1u << 7) /* v0.4.25: Shot trigger detected during HOLD_S2 */

/* v0.4.23 / v0.4.25 dlog 0x56 transition stage codes */
enum {
    PRO_V49_DLOG_ENTER_COOLDOWN     = 1u,
    PRO_V49_DLOG_FIRE_A049          = 2u,
    PRO_V49_DLOG_FIRE_S2_DIRECT     = 3u,
    PRO_V49_DLOG_FIRE_SYNTH_FALLBK  = 4u,
    PRO_V49_DLOG_SAW_ACTIVE_SCR     = 5u,
    PRO_V49_DLOG_FRAME_ADVANCE      = 6u,
    PRO_V49_DLOG_COMPLETE           = 7u,
    PRO_V49_DLOG_ABORT              = 8u,
    PRO_V49_DLOG_BLE_HOLD_S1        = 9u,
    PRO_V49_DLOG_BLE_HOLD_S2        = 10u,
    PRO_V49_DLOG_BLE_REL_S2         = 11u,
    PRO_V49_DLOG_BLE_REL_S1         = 12u
};

typedef struct {
    uint8_t  state;             /* PRO_V49_BURST_* */
    uint8_t  s2_held;           /* Bitmask: PRO_V49_FLAG_* (bits 0..1 ALWAYS 0 in v0.4.23!) */
    uint8_t  expected_done;     /* frames_done observed before firing current shot */
    uint8_t  fires_in_burst;    /* Synthetic fires issued in current burst */
    uint32_t state_tick;        /* 10ms tick of last state transition */
    uint32_t bursts_completed;  /* Total auto-bursts cleanly finished */
    uint32_t total_auto_fires;  /* Cumulative synthetic shutter fires */
    uint32_t aborts_total;      /* Cumulative user cancels / safety aborts */
} ProAutoBurstState;

_Static_assert(sizeof(ProAutoBurstState) == 20u, "ProAutoBurstState must stay 20 bytes");

typedef struct {
    void     (*key_post)(uint32_t phys_key, uint32_t pressed, void *ctx);
    uint16_t (*read_last_scr)(void *ctx);
    uint8_t  (*read_card_storing)(void *ctx);
    void    *ctx;
} ProAutoBurstHal;

/* v0.4.23 Disassembly-Proven Programmatic Shutter HAL (ui_post_event 0x0115A664 + SM 0x46 + SS) */
typedef struct {
    void     (*ui_post_event)(uint32_t ev_id, uint32_t sub, void *ctx);
    uint16_t (*read_last_scr)(void *ctx);
    uint8_t  (*read_card_storing)(void *ctx);
    uint16_t (*read_sm46_state)(void *ctx);
    int32_t  (*read_dotlcd_ss_out)(void *ctx);
    void     (*diag_mark)(uint32_t stage, uint32_t arg0, uint32_t arg1, void *ctx);
    void    *ctx;
} ProAutoBurstV423Hal;

/* v0.4.25 BLE Remote Virtual Key (0x0123E5D8) Auto-Burst HAL (works with BLE OFF & AF-S!) */
typedef struct {
    void     (*ble_key_set)(uint32_t mode, void *ctx); /* 0x0123E5D8: 0=rel, 1=S1, 2=S1+S2 */
    uint16_t (*read_last_scr)(void *ctx);
    uint8_t  (*read_card_storing)(void *ctx);
    uint16_t (*read_sm46_state)(void *ctx);
    int32_t  (*read_dotlcd_ss_out)(void *ctx);
    uint8_t  (*read_drive_still)(void *ctx);           /* 0x01C73842: 0=Single */
    uint8_t  (*read_self_timer)(void *ctx);            /* 0x01C97F7F: 0=OFF */
    uint8_t  (*read_focus_mode)(void *ctx);            /* 0x01C97F22: 0=MF, 1..4=AF-S, 5..9=AF-C */
    uint8_t  (*read_af_status)(void *ctx);             /* 0x01CC1CF5: 2=AF-S LOCK */
    void     (*diag_mark)(uint32_t stage, uint32_t arg0, uint32_t arg1, void *ctx);
    void    *ctx;
} ProAutoBurstV425Hal;

/* Stock MOBILEBT reset / shutter writer BLs only. Auto-burst owns the direct setter. */
void     gfx_pro_v49_ble_key_guard(uint32_t mode);
uint32_t gfx_pro_v49_shot_timeout_ticks(int32_t dotlcd_ss_out);
uint32_t gfx_pro_v49_autoburst_tick_v425(ProAutoBurstState *st, const ProAutoBurstV425Hal *hal,
                                         uint32_t now_tick,
                                         uint8_t ui_mode, uint8_t sys_mode, uint8_t stock_menu,
                                         uint8_t is_movie, uint8_t is_sleeping,
                                         uint32_t lnd_armed, uint32_t lnd_mode, uint32_t lnd_busy,
                                         uint32_t lnd_target, uint32_t lnd_done);
uint32_t gfx_pro_v49_autoburst_cancel_v425(ProAutoBurstState *st, const ProAutoBurstV425Hal *hal,
                                           uint32_t now_tick, uint32_t reason, uint8_t immediate);
uint32_t gfx_pro_v49_autoburst_tick_v423(ProAutoBurstState *st, const ProAutoBurstV423Hal *hal,
                                         uint32_t now_tick,
                                         uint8_t ui_mode, uint8_t sys_mode, uint8_t stock_menu,
                                         uint8_t is_movie, uint8_t is_sleeping,
                                         uint32_t lnd_armed, uint32_t lnd_mode, uint32_t lnd_busy,
                                         uint32_t lnd_target, uint32_t lnd_done);
uint32_t gfx_pro_v49_autoburst_cancel_v423(ProAutoBurstState *st, const ProAutoBurstV423Hal *hal,
                                           uint32_t reason);

uint32_t gfx_pro_v49_autoburst_tick_ex(ProAutoBurstState *st, const ProAutoBurstHal *hal,
                                       uint32_t now_tick,
                                       uint8_t ui_mode, uint8_t sys_mode, uint8_t stock_menu,
                                       uint8_t is_movie, uint8_t is_sleeping,
                                       uint8_t focus_mode, uint8_t af_status,
                                       uint32_t lnd_armed, uint32_t lnd_mode, uint32_t lnd_busy,
                                       uint32_t lnd_target, uint32_t lnd_done);
uint32_t gfx_pro_v49_autoburst_tick(ProAutoBurstState *st, const ProAutoBurstHal *hal,
                                    uint32_t now_tick,
                                    uint8_t ui_mode, uint8_t sys_mode, uint8_t stock_menu,
                                    uint8_t is_movie, uint8_t is_sleeping,
                                    uint32_t lnd_armed, uint32_t lnd_mode, uint32_t lnd_busy,
                                    uint32_t lnd_target, uint32_t lnd_done);

uint32_t gfx_pro_v49_autoburst_cancel(ProAutoBurstState *st, const ProAutoBurstHal *hal);

struct ProLiveNdDgoState;
/* KB-Aud-5B P1-1: Host-testable cancel helper guarding disarm_fn on lnd_st->busy == 0! */
uint32_t gfx_pro_v49_autoburst_cancel_guarded(ProAutoBurstState *st,
                                              const ProAutoBurstV423Hal *hal,
                                              uint32_t reason,
                                              uint8_t disarm_lnd,
                                              const struct ProLiveNdDgoState *lnd_st,
                                              void (*disarm_fn)(void));

void     gfx_pro_v49_hw_autoburst_tick(uint32_t now_tick, uint8_t ui_mode, uint8_t sys_mode,
                                       uint8_t stock_menu, uint8_t is_movie, uint8_t is_sleeping);
void     gfx_pro_v49_hw_autoburst_cancel(uint8_t disarm_lnd);
void     gfx_pro_v49_hw_autoburst_cancel_ex(uint8_t disarm_lnd, uint8_t force_immediate);

#ifdef PRO_V47_HOST_TEST
typedef struct {
    uint32_t cold_boot_gate;    /* PRO_COLD_BOOT_AI_OVL_GATE_ADDR (2 = ready) */
    uint16_t sm2d_state;        /* PRO_V47_FW_SM2D_STATE_U16 (5 = LV idle) */
    uint8_t  in_blur_mode;      /* PRO_V47_FW_IN_BLUR_MODE_U8 */
    uint8_t  in_rec_mode;       /* PRO_V47_FW_IN_REC_MODE_U8 */
    uint32_t movie_sw_word;     /* PRO_V47_FW_MOVIE_SW_WORD_U32 */
    uint8_t  bis_has_ois;       /* PRO_V47_FW_BIS_HAS_OIS_U8 (0x01879D23: 0=non-OIS, 1=OIS) */
    uint8_t  bis_done_cnt;      /* PRO_V47_FW_BIS_BARRIER_U8 (0x01879D2B: completion counter) */
    uint8_t  bis_err;           /* PRO_V47_FW_BIS_ERR_U8 */
    uint8_t  bis_comm_err;      /* PRO_V47_FW_BIS_COMM_ERR_U8 */
    uint8_t  lens_ois_err;      /* PRO_V47_FW_LENS_OIS_ERR_U8 */
    uint8_t  active_prof;       /* PRO_V47_FW_BIS_ACTIVE_PROF_U8 */
    uint8_t  app_pan;           /* PRO_V47_FW_BIS_APP_PAN_U8 */
    uint8_t  app_lens;          /* PRO_V47_FW_BIS_APP_LENS_U8 */
    uint32_t dispatch_calls;
    uint32_t last_cmd;
    uint32_t last_want_app;
    uint32_t last_pan;
    uint32_t last_lens;
    uint32_t stock_msg_calls;
    uint32_t consume_calls;
    uint32_t callback;
    uint8_t  app_mode;
    uint8_t  reject_dispatch;
    uint16_t rec_msg;
} ProV47ReccontHostMock;

typedef struct {
    const ProAutoBurstV425Hal *hal;
    uint32_t now_tick;
    uint8_t  ui_mode;
    uint32_t lnd_armed;
    uint32_t lnd_mode;
    uint32_t lnd_busy;
    uint32_t lnd_target;
    uint32_t lnd_done;
    void   (*disarm_fn)(void);
    uint32_t lock_acquires;
    uint32_t lock_releases;
    uint32_t lock_held;
    uint32_t cancel_ex_calls;
    uint8_t  last_cancel_disarm;
    uint8_t  last_cancel_immediate;
    uint8_t  stable_valid, stable_s1, stable_s2;
    uint8_t  cont_mode, multi_exp, interval_byte;
    uint8_t  crop;
    const uint16_t *dist_lut;
} ProV49HwHostMock;

ProV47ReccontHostMock *gfx_pro_v47_host_reccont_mock(void);
void                   gfx_pro_v47_host_reccont_mock_reset(void);
ProV49HwHostMock      *gfx_pro_v49_host_hw_mock(void);
void                   gfx_pro_v49_host_hw_mock_reset(void);
uint32_t               gfx_pro_v49_host_lock_is_held(void);
#endif

/* v0.4.24 Optical, Metering & 102MP Safe-Shutter Pure-Integer APIs
 * (Locked Phase-0 prototypes shared between Eng-2 implementation & Eng-3 M1 HUD!) */
#define PRO_V424_AB_DOF_DIFF_LIMIT_F10   110u   /* F11.0 102MP diffraction limit */
#define PRO_V424_AB_DOF_SWEET_F10         80u   /* F8.0 focus-stack sweet spot */
#define PRO_V424_AB_DOF_TIMEOUT_TICKS   6000u   /* 60.0 s auto-clear inactivity cap */
#define PRO_V424_HDR_BKT_MODE_ID           4u   /* Matches PRO_LND_DGO_MODE_HDR_BKT */

uint32_t gfx_pro_v47_ab_dof_compute(uint16_t focal_mm_x10,
                                    uint32_t dist_a_mm,
                                    uint32_t dist_b_mm,
                                    uint32_t coc_um,
                                    uint32_t *out_opt_dist_mm,
                                    uint16_t *out_req_fnum_x10,
                                    uint8_t  *out_diff_warn,
                                    uint8_t  *out_stack_frames);

uint32_t gfx_pro_v47_format_ab_dof_hud(uint8_t  active,
                                       uint8_t  valid,
                                       uint8_t  diff_warn,
                                       uint8_t  stack_frames,
                                       uint8_t  no_dist_toast,
                                       uint32_t dist_a_mm,
                                       uint32_t dist_b_mm,
                                       uint32_t opt_dist_mm,
                                       uint16_t req_fnum_x10,
                                       char    *buf,
                                       uint32_t buf_cap);

/* Quantitative 1/3-stop ETTR delta (-6..+6 thirds; 0 = OK/silent) */
int8_t   gfx_pro_v47_ettr_ev_thirds(uint8_t ettr_state,
                                    uint8_t luma_mean,
                                    uint8_t luma_p98,
                                    uint8_t hl_clip_pct,
                                    uint8_t shadow_clip_pct,
                                    uint8_t zebra_cells,
                                    uint8_t slow_ss);

uint32_t gfx_pro_v47_format_ettr_badge(int8_t ev_thirds, char *buf, uint32_t buf_cap);

/* v34 Dual-Face DOF difference warning (returns 1 + snapped rec F*10 when 2nd face OOF) */
uint32_t gfx_pro_v47_eval_dual_face_dof(const ProV47DofState *dof,
                                        uint8_t  face_count,
                                        uint16_t face1_size,
                                        uint16_t face2_size,
                                        uint16_t *out_rec_fnum_x10);

/* 102MP Dynamic Safe-Shutter Pre-Shot Blur Predictor
 * NOTE: Disassembly-proven 0x01C74114 scale (S10 0x03C4B23C):
 *   dotlcd_ss_out > 0 => fractional shutter 1/(val/100) s (e.g. 1500 = 1/15 s, 12500 = 1/125 s)
 *   dotlcd_ss_out < -1 => long exposure (-val)/100 s (e.g. -400 = 4.00 s; -1 = Bulb)
 * Returns 1 if handheld shutter is slower than 102MP safe threshold (*out_min_denom = e.g. 60). */
uint32_t gfx_pro_v47_eval_safe_shutter(uint16_t focal_mm_x10,
                                       int32_t  dotlcd_ss_out,
                                       uint8_t  ibis_mode,
                                       uint8_t  ibis_grade,
                                       uint32_t ibis_vel,
                                       uint8_t  boost_en,
                                       uint32_t *out_min_denom);

#if defined(__arm__) && !defined(PRO_V47_HOST_TEST)
/* Naked ARMv7 single-word epilogue hook @ 0x025A7B34 (exp 0xE1A00003, resume 0x025A7B38) */
void     gfx_pro_v47_eye_retry_tramp(void);
#endif

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_V47_PRO_STILLS_H */
