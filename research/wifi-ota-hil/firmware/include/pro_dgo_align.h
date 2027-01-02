/*
 * GFX100S v2.13 Milestone 3 Pure-Integer Handheld-Aligned SW-DGO Core
 * (`pro_dgo_align.h`)
 *
 * Performs Bayer-phase-preserving (strictly even 2px-step!) coarse-to-fine SAD
 * block-matching alignment between an LCG (high-headroom) and HCG (low-noise)
 * Bayer16 frame pair, followed by ghost-free highlight/shadow Bayer16 fusion.
 *
 * STRICT SAFETY INVARIANTS:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math
 *   - ZERO libc / *UND*, ZERO 64-bit EABI division, ZERO heap / malloc
 *   - Disarmed by default at boot; ZERO intrusive RAW capture hooks in v0.4.0!
 */

#ifndef GFX100S_PRO_DGO_ALIGN_H
#define GFX100S_PRO_DGO_ALIGN_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PRO_DGO_ALIGN_MAX_SHIFT   16   /* +/- 16 px even-step search window */

typedef struct {
    uint32_t width;        /* Must be even, >= 64 */
    uint32_t height;       /* Must be even, >= 64 */
    uint32_t stride_px;    /* Row stride in uint16_t samples (>= width) */
    uint16_t ob_level;     /* Optical black pedestal (1024 @ 14b, 4096 @ 16b) */
    uint16_t sat_max;      /* Sensor saturation (16383 @ 14b, 65535 @ 16b) */
    uint16_t ev_gain_q8;   /* HCG/LCG exposure/gain ratio Q8 (1024 = 4x / +2 EV) */
    uint16_t knee_lo;      /* Signal above OB where highlight blend starts */
    uint16_t knee_hi;      /* Signal above OB where LCG reaches 100% */
    uint16_t pad;
} ProDgoAlignParams;

typedef struct {
    int16_t  dx;           /* Optimal even Bayer-phase X shift applied to LCG (lcg[x+dx, y+dy] ~ hcg[x,y]) */
    int16_t  dy;           /* Optimal even Bayer-phase Y shift applied to LCG */
    uint32_t sad_before;   /* Unaligned (0,0) green-channel SAD */
    uint32_t sad_after;    /* Aligned (dx,dy) green-channel SAD */
    uint32_t hl_recovered; /* Number of highlight Bayer samples recovered/blended from LCG */
    uint32_t valid;        /* 1 on success, 0 on bad args */
} ProDgoAlignResult;

/* X = read-only F0 including clamped margins. Y = DMA F1/output.
 * At Y(x,y) sample X(x-dx,lead+y-dy). Nonzero gain selects bright
 * F0 / dark F1 HDR with a CPU-private F0. All other anchors are DMA. */
typedef struct ProRaw16Grid {
    const uint16_t *x;
    uint16_t *y;
    uint32_t rows, cols, span, lead;
    int32_t dx, dy;
    uint16_t ob, gain_q8, knee_lo, knee_hi;
    uint8_t ag, clean_out;
} ProRaw16Grid;

uint32_t gfx_pro_hdr16_rows(const ProRaw16Grid *g, uint32_t r, uint32_t n);
uint32_t gfx_pro_hdr16_align(const uint16_t *bright, const uint16_t *dark,
                             const ProDgoAlignParams *p, ProDgoAlignResult *out);

/* Counter deltas are unsigned so a wrap is harmless. A request alone
 * is not evidence that the sensor used HCG for the second exposure. */
static inline uint32_t pro_dgo_bracket_gain_q8(uint32_t request, uint32_t clamps,
                                                uint32_t forced_hcg) {
    if (clamps || !forced_hcg) return 256u;
    return request ? request : 1024u;
}

uint32_t gfx_pro_dgo_gain_matches(const uint16_t *lcg, const uint16_t *hcg,
                                   const ProDgoAlignParams *p, const ProDgoAlignResult *shift);

/* Pure-integer Bayer-phase-preserving (even 2px step) coarse-to-fine alignment */
uint32_t gfx_pro_dgo_estimate_shift_bayer16(const uint16_t *lcg_raw16,
                                            const uint16_t *hcg_raw16,
                                            const ProDgoAlignParams *p,
                                            ProDgoAlignResult *out);

/* Pure-integer aligned Bayer16 highlight/shadow fusion (handles dx/dy in-place or out-of-place) */
uint32_t gfx_pro_dgo_align_and_fuse_bayer16(const uint16_t *lcg_raw16,
                                            const uint16_t *hcg_raw16,
                                            uint16_t *dst_raw16,
                                            const ProDgoAlignParams *p,
                                            ProDgoAlignResult *out);

/* v0.4.7 Streaming Chunked 16-bit / 14-bit Handheld-Aligned Dual-Gain Pure-RAW Fusion:
 * Fuses HCG rows [hcg_row0 .. hcg_row0 + hcg_rows) against overlapping LCG window
 * [lcg_row0 .. lcg_row0 + lcg_rows) shifted by Bayer-phase-even (dx, dy) in [-16,+16].
 * Output stays on LCG exposure scale (shadows = HCG/gain, highlights = aligned LCG)
 * so 16-bit (OB=4096, SAT=65535) and 14-bit (OB=1024, SAT=16383) .RAF files retain
 * full highlight headroom AND low-noise HCG shadows with zero ghosting! */
uint32_t gfx_pro_dgo_fuse_chunk_shifted_bayer16(const uint16_t *lcg_chunk,
                                                uint32_t lcg_row0, uint32_t lcg_rows,
                                                const uint16_t *hcg_chunk,
                                                uint16_t *dst_chunk,
                                                uint32_t hcg_row0, uint32_t hcg_rows,
                                                uint32_t row_samples, uint32_t total_height,
                                                int32_t dx, int32_t dy,
                                                uint16_t ob_level, uint16_t sat_max,
                                                uint16_t ev_gain_q8,
                                                uint16_t knee_lo, uint16_t knee_hi);

/* Snapshot F00A-order pedestals under the capture lock, before dispatch.
 * phase is the stock CFA selector, or pass NULL for nominal black. */
void gfx_pro_dgo_frame_black(unsigned frame, const int32_t *q9, unsigned phase,
                             unsigned raw14, uint16_t fallback);

/* Publish live handheld-aligned SW-DGO telemetry to ProAiSharedState for diag_ext */
void     gfx_pro_dgo_publish_telemetry(int16_t dx, int16_t dy,
                                       uint32_t sad_before, uint32_t sad_after,
                                       uint32_t hl_recov, uint8_t is_16b);

/* ============================================================================
 * v0.4.8 Handheld-Aligned Multi-Frame Pure-RAW IS Stack & Handheld Live ND
 *
 * Compensates handheld inter-frame translation across [-32, +32]^2 in strict
 * Bayer-even 2px steps (sacrificing <=0.5% border with zero-seam running-mean
 * edge fill), auto-rejects shaken frames via live IBIS rail/velocity/roll
 * telemetry + SAD quality gate, and resolves arbitrary N (1..64) frames with
 * exact 1-umull Q32 reciprocal (ZERO div64, ZERO NEON, 16-bit & 14-bit RAW!).
 * ============================================================================ */

#define PRO_MFIS_ALIGN_MAX_SHIFT   32            /* +/- 32 px Bayer-even search window */
#define PRO_MFIS_REF_STRIP_PA      0x13E000000ULL /* 32 MiB -> 0x140000000, 16 MiB Supersection-aligned */

#define PRO_MFIS_REJECT_NONE       0u
#define PRO_MFIS_REJECT_IBIS_RAIL  1u
#define PRO_MFIS_REJECT_IBIS_VEL   2u
#define PRO_MFIS_REJECT_IBIS_ROLL  3u
#define PRO_MFIS_REJECT_SAD_BLUR   4u

typedef struct {
    int16_t  dx;             /* Optimal Bayer-even X shift applied to current frame */
    int16_t  dy;             /* Optimal Bayer-even Y shift applied to current frame */
    uint32_t sad_before;     /* Unaligned (0,0) G0 SAD */
    uint32_t sad_after;      /* Aligned (dx,dy) G0 SAD */
    uint32_t ref_contrast;   /* Reference strip G0 local edge contrast */
    uint8_t  quality_reject; /* 1 if frame failed motion-blur / boundary SAD gate */
    uint8_t  valid;          /* 1 on valid estimation */
    uint16_t pad;
} ProMfisAlignResult;

/* 2-stage anti-aliased coarse-to-fine [-32,+32]^2 Bayer-even global alignment (same exposure) */
uint32_t gfx_pro_mfis_estimate_shift_bayer16(const uint16_t *ref_raw16,
                                             const uint16_t *cur_raw16,
                                             uint32_t width, uint32_t height, uint32_t stride_px,
                                             uint16_t ob_level, uint16_t sat_max,
                                             ProMfisAlignResult *out);

/* Live IBIS rail / velocity / inter-frame roll twist bad-frame gate (returns PRO_MFIS_REJECT_*) */
uint32_t gfx_pro_mfis_ibis_should_reject(uint32_t is_first_frame,
                                         uint8_t ibis_grade,
                                         int16_t ibis_x, int16_t ibis_y,
                                         uint32_t ibis_vel,
                                         int16_t roll_ddeg, int16_t ref_roll_ddeg);

/* Streaming row-band Bayer-even shifted accumulation into u32 accumulator with zero-seam border */
uint32_t gfx_pro_mfis_accum_chunk_shifted_bayer16(const uint16_t *cur_chunk,
                                                  uint32_t cur_row0, uint32_t cur_rows,
                                                  uint32_t *accum_chunk,
                                                  uint32_t out_row0, uint32_t out_rows,
                                                  uint32_t row_samples, uint32_t total_height,
                                                  int32_t dx, int32_t dy,
                                                  uint32_t frames_kept_before);

/* Exact arbitrary-N (1..64) Bayer16 stack resolver via 1-umull Q32 reciprocal (ZERO div64!) */
uint32_t gfx_pro_mfis_resolve_arbitrary_n_bayer16(const uint32_t *accum_u32,
                                                  uint16_t *out_raw16,
                                                  uint32_t num_samples,
                                                  uint32_t frames_kept,
                                                  uint16_t sat_max);

/* ============================================================================
 * v0.4.11 Micro-Rotation (4-Zone Affine) + Per-Pixel Robust Anti-Ghosting Merge
 *
 * - Estimates small hand-twist roll (rot_q16 = sin(theta) * 65536, +/-0.9 deg)
 *   across wide left/right Bayer zones; only accepts non-zero rotation if it
 *   genuinely reduces 4-zone verification SAD by >= 5% (tripod stays rot_q16=0!).
 * - Robust Huber/Tukey Bayer-pair coupled ghost rejection uses the running mean
 *   in accum_u32 (ZERO extra SDRAM buffers!): static scenes get 100% +2EV SNR,
 *   while moving pedestrians / blowing leaves / cars snap cleanly to Reference 0!
 * - Controlled via `anti_ghost`: 1 for 4F HH IS (anti-ghosting), 0 for explicit
 *   LIVE ND water-blur mode (keeps silky motion blur while still fixing shake!).
 * ============================================================================ */

#define PRO_MFIS_ROT_MAX_Q16       1024  /* +/- 0.015625 rad (~ +/- 0.895 deg) */

typedef struct {
    int16_t  dx;             /* Center Bayer-even X shift (-32..+32) */
    int16_t  dy;             /* Center Bayer-even Y shift (-32..+32) */
    int32_t  rot_q16;        /* Small-angle rotation sin(theta) in Q16 ([-1024..+1024]) */
    int16_t  dx_left;        /* Left-zone local Bayer-even X shift */
    int16_t  dy_left;        /* Left-zone local Bayer-even Y shift */
    int16_t  dx_right;       /* Right-zone local Bayer-even X shift */
    int16_t  dy_right;       /* Right-zone local Bayer-even Y shift */
    uint32_t sad_before;     /* Unaligned (0,0) G0 SAD */
    uint32_t sad_trans;      /* Translation-only (dx,dy) G0 SAD */
    uint32_t sad_after;      /* Final affine (dx,dy,rot_q16) G0 SAD */
    uint32_t ref_contrast;   /* Reference strip G0 local edge contrast */
    uint8_t  quality_reject; /* 1 if frame failed motion-blur / boundary SAD gate */
    uint8_t  rot_active;     /* 1 if non-zero micro-rotation accepted */
    uint8_t  valid;          /* 1 on valid estimation */
    uint8_t  pad;
} ProMfisAffineResult;

/* Estimate center (dx, dy) + small-angle hand-twist rot_q16 across wide left/right zones */
uint32_t gfx_pro_mfis_estimate_affine_bayer16(const uint16_t *ref_raw16,
                                              const uint16_t *cur_raw16,
                                              uint32_t width, uint32_t height, uint32_t stride_px,
                                              uint16_t ob_level, uint16_t sat_max,
                                              ProMfisAffineResult *out);

/* Streaming tile-banded micro-rotation + Bayer-pair anti-ghosting accumulation (ZERO extra RAM!) */
uint32_t gfx_pro_mfis_accum_chunk_robust_bayer16(const uint16_t *cur_chunk,
                                                 uint32_t cur_row0, uint32_t cur_rows,
                                                 uint32_t *accum_chunk,
                                                 uint32_t out_row0, uint32_t out_rows,
                                                 uint32_t row_samples, uint32_t total_height,
                                                 int32_t dx0, int32_t dy0, int32_t rot_q16,
                                                 uint32_t frames_kept_before,
                                                 uint16_t ob_level, uint16_t sat_max,
                                                 uint8_t anti_ghost,
                                                 uint32_t *out_ghost_px);

/* Publish v0.4.11 anti-ghost & micro-rotation diagnostics to ProAiSharedState */
void     gfx_pro_mfis_publish_v411_stats(int32_t rot_q16, uint32_t ghost_px, uint8_t anti_ghost);

/* Query/set anti-ghost mode: 1 = 4F HH IS anti-ghost (default), 0 = explicit LIVE ND water blur */
uint8_t  gfx_pro_mfis_want_anti_ghost(void);
void     gfx_pro_mfis_set_water_mode(uint8_t water_blur);

/* Read current live IBIS state from ProM1SharedState (0x0089B800) for bad-frame gate */
uint32_t gfx_pro_mfis_read_live_ibis(uint8_t *out_grade, int16_t *out_x, int16_t *out_y,
                                     uint32_t *out_vel, int16_t *out_roll_ddeg);

/* Live progress & completion telemetry hooks into ProAiSharedState */
void     gfx_pro_mfis_update_progress(uint8_t active, uint8_t target_frames,
                                      uint8_t cur_done, uint8_t cur_kept, uint8_t cur_rejected,
                                      uint8_t last_reject_reason, int16_t ref_roll_ddeg);

void     gfx_pro_mfis_publish_telemetry(int16_t last_dx, int16_t last_dy,
                                        uint32_t sad_before, uint32_t sad_after,
                                        uint8_t kept, uint8_t rejected,
                                        uint8_t reject_reason, uint8_t is_16b);

/* v0.4.20 KB-Gem-1: Drop-in bit-accurate ARMv7 scalar-SIMD RAW16 kernels (0 NEON / 0 VFP, <=48 B stack) */
void     gfx_pro_lnd_copy_raw16_fast(uint16_t *dst, const uint16_t *src, uint32_t npix);
uint32_t gfx_pro_lnd_accum_raw16_fast(const uint16_t *cur_raw16, uint32_t *accum_u32,
                                      uint32_t num_samples, uint32_t is_first_frame);
uint32_t gfx_pro_lnd_resolve_pow2_fast(const uint32_t *accum_u32, uint16_t *out_raw16,
                                       uint32_t num_samples, uint32_t frame_count_pow2);
uint32_t gfx_pro_mfis_sad_u8_fast(const uint8_t *ref, const uint8_t *cur, uint32_t n_bytes);

/* v0.4.21 P5: 14-Bit Zero-Loss Packed uadd16/uqadd16 Ultra-Fast 4-Frame 102MP Path
 * Active ONLY for 14-bit RAW (<=16383, N<=4: 4*16383=65532 <= 65535 -> 0 overflow, 0 precision loss,
 * 2x less RAM bandwidth!). 16-bit Pure RAW (job+0x0E90 != 0x29 && != 0x15) and N>4 ALWAYS stay on lossless 32-bit! */
uint32_t gfx_pro_lnd_accum_raw14_uadd16_fast(const uint16_t *cur_raw14, uint16_t *accum_u16,
                                             uint32_t num_samples, uint32_t is_first_frame);
uint32_t gfx_pro_lnd_resolve_raw14_pow2_fast(const uint16_t *accum_u16, uint16_t *out_raw14,
                                             uint32_t num_samples, uint32_t frames_kept,
                                             uint16_t sat_max);
uint32_t gfx_pro_mfis_accum_chunk_raw14_uadd16(const uint16_t *cur_chunk,
                                               uint32_t cur_row0, uint32_t cur_rows,
                                               uint16_t *accum_chunk,
                                               uint32_t out_row0, uint32_t out_rows,
                                               uint32_t row_samples, uint32_t total_height,
                                               int32_t dx0, int32_t dy0, int32_t rot_q16,
                                               uint32_t frames_kept_before,
                                               uint16_t ob_level, uint16_t sat_max,
                                               uint8_t anti_ghost,
                                               uint32_t *out_ghost_px);

/* v0.4.23 P1-W3 + P1-W4:
 *   1. F0-u16 direct Frame 0+1 -> ACCUM_u32 merge (-413.5 MB DRAM on 16-bit Pure RAW 4F!)
 *   2. Fused single-pass Frame N-1 Accumulate + Resolve (-827 MB DRAM on 16-bit Pure RAW 4F!)
 *   3. Vectorized ARMv7 Live GND row-attenuation kernel (compiled at -O3, 0 NEON / 0 VFP!) */
uint32_t gfx_pro_mfis_accum_chunk_f0u16_bayer16(const uint16_t *cur_chunk,
                                                uint32_t cur_row0, uint32_t cur_rows,
                                                const uint16_t *f0_chunk,
                                                uint32_t *accum_chunk,
                                                uint32_t out_row0, uint32_t out_rows,
                                                uint32_t row_samples, uint32_t total_height,
                                                int32_t dx0, int32_t dy0, int32_t rot_q16,
                                                uint16_t ob_level, uint16_t sat_max,
                                                uint8_t anti_ghost,
                                                uint32_t *out_ghost_px);

uint32_t gfx_pro_mfis_accum_and_resolve_chunk_bayer16(const uint16_t *cur_chunk,
                                                      uint32_t cur_row0, uint32_t cur_rows,
                                                      const uint32_t *accum_chunk,
                                                      uint16_t *out_chunk,
                                                      uint32_t out_row0, uint32_t out_rows,
                                                      uint32_t row_samples, uint32_t total_height,
                                                      int32_t dx0, int32_t dy0, int32_t rot_q16,
                                                      uint32_t frames_kept_before,
                                                      uint16_t ob_level, uint16_t sat_max,
                                                      uint8_t anti_ghost,
                                                      uint32_t *out_ghost_px);

uint32_t gfx_pro_mfis_f0u16_and_resolve_chunk_bayer16(const uint16_t *cur_chunk,
                                                      uint32_t cur_row0, uint32_t cur_rows,
                                                      const uint16_t *f0_chunk,
                                                      uint16_t *out_chunk,
                                                      uint32_t out_row0, uint32_t out_rows,
                                                      uint32_t row_samples, uint32_t total_height,
                                                      int32_t dx0, int32_t dy0, int32_t rot_q16,
                                                      uint16_t ob_level, uint16_t sat_max,
                                                      uint8_t anti_ghost,
                                                      uint32_t *out_ghost_px);

void     gfx_pro_live_gnd_apply_row_fast(uint16_t *row, uint32_t run,
                                         uint32_t ob, uint32_t sat, uint32_t gain_q15);

/* ============================================================================
 * v0.4.24 Stream A: 16-bit & 14-bit Handheld Multi-Exposure HDR RAW DSP
 *
 * Pure-integer, 0-NEON, 0-VFP, 0-div64, 0-*UND*, 0-spill ARMv7 kernels for
 * stock AE-BKT 2-frame and 3-frame brackets in ANY order (0,-,+, -,0,+, +,0,-):
 *   - Exact EV-thirds -> Q8 linear gain LUT (2^(d/3) across -12..+12 [ext -18..+18])
 *   - Robust midtone linear ratio estimator (log2-binned median + hint guard)
 *   - Exposure-normalized Bayer-even [-32,+32]^2 coarse-to-fine global alignment
 *     (scales brighter frame down to darker scale & masks clipped highlights!)
 *   - Streaming row-band order-agnostic 2-frame & 3-frame linear HDR fusion onto
 *     the darkest frame's linear Bayer16 scale with smooth highlight knees,
 *     Bayer-pair coupled anti-ghosting, and zero-seam border handling!
 * ============================================================================ */

#define PRO_HDR_ALIGN_MAX_SHIFT   32
#define PRO_HDR_F0_PA             0x11A000000ULL /* 203.5 MiB -> 0x126B80000, 16 MiB aligned */
#define PRO_HDR_F1_PA             0x127000000ULL /* 203.5 MiB -> 0x133B80000, 16 MiB aligned */

/* Exact Q8 linear gain LUT for 2^(ev_diff_thirds / 3):
 *   -12..+12 thirds -> 16..4096 (0 -> 256, +3 -> 512, +6 -> 1024, +9 -> 2048);
 *   extends cleanly across -18..+18 thirds (4..16384) for +/-3 EV 3-frame brackets. */
uint16_t gfx_pro_hdr_ev_thirds_to_gain_q8(int32_t ev_diff_thirds);

/* Order-agnostic robust linear exposure ratio (cur - OB) / (ref - OB) in Q8
 * measured over unsaturated midtone green sites (log2-binned median + IQR check),
 * safely cross-checked/bounded against hint_gain_q8 (falls back to hint if <64 samples). */
uint16_t gfx_pro_hdr_measure_gain_ratio_q8(const uint16_t *ref_strip,
                                           const uint16_t *cur_strip,
                                           uint32_t width, uint32_t height,
                                           uint32_t stride_px,
                                           uint16_t ob_level, uint16_t sat_max,
                                           uint16_t hint_gain_q8);

/* Exposure-normalized Bayer-even [-32,+32]^2 coarse-to-fine global alignment.
 * Scales the brighter frame down to the darker frame's linear exposure scale and masks
 * clipped pixels in both frames before G0 SAD (works identically for all bracket orders!).
 * Output (dx, dy) satisfies cur[x + dx, y + dy] ~ ref[x, y]. */
uint32_t gfx_pro_hdr_estimate_shift_expnorm_bayer16(const uint16_t *ref_raw16,
                                                    const uint16_t *cur_raw16,
                                                    uint32_t width, uint32_t height,
                                                    uint32_t stride_px,
                                                    uint16_t ob_level, uint16_t sat_max,
                                                    uint16_t cur_over_ref_q8,
                                                    ProMfisAlignResult *out);

/* Streaming row-band order-agnostic 2-frame linear HDR fusion (16-bit & 14-bit Bayer RAW).
 * Output is strictly on the darkest frame's linear Bayer16 scale (OB + linear_sig).
 * Safe for in-place dst_chunk aliasing f1_chunk (or f0_chunk) across all (dx1,dy1) in [-32,+32].
 * Returns highlight/knee-protected sample count; writes Bayer-pair rejected ghost count to *out_ghost_px. */
uint32_t gfx_pro_hdr_fuse2_chunk_bayer16(const uint16_t *f0_chunk,
                                         uint32_t f0_row0, uint32_t f0_rows,
                                         const uint16_t *f1_chunk,
                                         uint32_t f1_row0, uint32_t f1_rows,
                                         uint16_t *dst_chunk,
                                         uint32_t out_row0, uint32_t out_rows,
                                         uint32_t row_samples, uint32_t total_height,
                                         int32_t dx1, int32_t dy1,
                                         uint16_t g0_q8, uint16_t g1_q8,
                                         uint16_t ob_level, uint16_t sat_max,
                                         uint8_t anti_ghost,
                                         uint32_t *out_ghost_px);

/* Streaming row-band order-agnostic 3-frame linear HDR fusion (16-bit & 14-bit Bayer RAW).
 * Output is strictly on the darkest frame's linear Bayer16 scale (OB + linear_sig).
 * Safe for in-place dst_chunk aliasing f2_chunk (or f0/f1) across all shifts in [-32,+32].
 * Returns highlight/knee-protected sample count; writes Bayer-pair rejected ghost count to *out_ghost_px. */
uint32_t gfx_pro_hdr_fuse3_chunk_bayer16(const uint16_t *f0_chunk,
                                         uint32_t f0_row0, uint32_t f0_rows,
                                         const uint16_t *f1_chunk,
                                         uint32_t f1_row0, uint32_t f1_rows,
                                         const uint16_t *f2_chunk,
                                         uint32_t f2_row0, uint32_t f2_rows,
                                         uint16_t *dst_chunk,
                                         uint32_t out_row0, uint32_t out_rows,
                                         uint32_t row_samples, uint32_t total_height,
                                         int32_t dx1, int32_t dy1,
                                         int32_t dx2, int32_t dy2,
                                         uint16_t g0_q8, uint16_t g1_q8, uint16_t g2_q8,
                                         uint16_t ob_level, uint16_t sat_max,
                                         uint8_t anti_ghost,
                                         uint32_t *out_ghost_px);

/* Update live AE-BKT HDR RAW progress in ProAiSharedState.v424.hdr */
void     gfx_pro_hdr_update_progress(uint8_t active, uint8_t target_frames, uint8_t cur_done);

/* Publish completed HDR RAW telemetry into ProAiSharedState.v424.hdr + PRO_AI_STACK_TOAST_HDR */
void     gfx_pro_hdr_publish_telemetry(int16_t dx1, int16_t dy1,
                                       int16_t dx2, int16_t dy2,
                                       uint16_t g1_q8, uint16_t g2_q8,
                                       uint32_t ghost_px, uint32_t hl_recov,
                                       uint8_t target_frames, uint8_t is_16b);

/* ============================================================================
 * v0.4.25 Track 1B Pillar A: Adaptive Noise-Scaled ghost_floor & clz Blend API
 *
 * - Adaptive ghost_floor derived from aligned G0 MAD (`sad_after >> 4`):
 *     clamp(max(base, (sad_after >> 4) * 3), base, sat_max >> 3)
 *   Prevents high-ISO stationary shadow noise from falsely tripping anti-ghosting
 *   (restoring real shadow SNR AND slashing ghost-branch rate from ~40-50% -> <3%).
 * - Override defaults to 0 (uses exact legacy base floor 768/192 for MFIS, 384/96
 *   for HDR), preserving 100% backwards compatibility with all existing callers.
 * ============================================================================ */

uint32_t gfx_pro_mfis_compute_adaptive_ghost_floor(uint32_t sad_after,
                                                   uint16_t ob_level,
                                                   uint16_t sat_max);
void     gfx_pro_mfis_set_adaptive_ghost_floor(uint32_t ghost_floor_override);
uint32_t gfx_pro_mfis_get_adaptive_ghost_floor(void);

uint32_t gfx_pro_hdr_compute_adaptive_ghost_floor(uint32_t sad_after,
                                                  uint16_t ob_level,
                                                  uint16_t sat_max);
void     gfx_pro_hdr_set_adaptive_ghost_floor(uint32_t ghost_floor_override);
uint32_t gfx_pro_hdr_get_adaptive_ghost_floor(void);

/* Exposed division-free pure-integer clz exact dividers for host parity & verification:
 * - gfx_pro_mfis_clz_div256_exact: exact ((diff << 8) / tl) for 1 <= tl <= 65535, 0 <= diff < tl.
 * - gfx_pro_hdr_clz_div_u32: exact floor(n / q) for all n < 2^31, q >= 1 (ZERO udiv, ZERO div64!). */
uint32_t gfx_pro_mfis_clz_div256_exact(uint32_t diff, uint32_t tl);
uint32_t gfx_pro_hdr_clz_div_u32(uint32_t n, uint32_t q);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_DGO_ALIGN_H */
