extern volatile unsigned char pet_model;
/*
 * GFX100S V4.0 Dual-Core Lock-Free Tracker (Core 1: TSK_FACE + Core 3: TSK_EYES)
 *
 * Features:
 *   1) Full-Color YCbCr (FaceHeadDet-V4 160x120x3 on Core 1 + EyeHead-V4 64x64x3 on Core 3)
 *   2) True Dual-Core Pipeline (Core 1 submits face/head box -> Core 3 runs 64x64 EyeHead-V4
 *      directly before PDAF & writes lock-free dmb feedback to Core 1; auto single-core fallback!)
 *   3) Seamless 360-deg Head / Back-of-Head Tracking:
 *        - Eye visible -> feeds exact 64x64 eye coords to PDAF
 *        - Subject turns away / back of head / eyes occluded -> stays smoothly locked on Head Box
 *          (output[0..3]=0) with ZERO drop to background, snaps back to eye in 1 frame!
 *   4) HRAP-inspired 2px Eye Deadband Pixel-Lock + Strong Eye-Switch Hysteresis (+34)
 *   5) Instant 3x3 Color/Luma Scene-Cut Detector + Weak-Lock Anti-Stick Purge
 */
#include "ai_models.h"

Core1ToCore3 g_c1_to_c3;
Core3ToCore1 g_c3_to_c1;

static inline void dmb_ish(void) {
    __asm__ volatile("dmb ish" ::: "memory");
}

static inline int abs_i(int v) { return v < 0 ? -v : v; }
static inline int clamp_i(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

typedef struct {
    u8  locked;
    u8  pending;
    u8  miss_cnt;
    u8  weak_cnt;
    u8  head_only_cnt; /* consecutive head-only (no-eye) frames */
    u8  chosen_eye;    /* 0=eye0 (img-right/subj-left), 1=eye1 (img-left/subj-right) */
    u8  scan_phase;
    u8  luma_valid;
    u8  c3_active;     /* 1 = Core 3 confirmed active on previous locked frame */
    u8  last_luma[9];
    i16 pend_cx, pend_cy, pend_h;
    u16 pend_conf;
    int cx_q4, cy_q4, h_q4;
    int vx_q4, vy_q4;
    int e0x_q4, e0y_q4, e1x_q4, e1y_q4;
    u16 vis0, vis1, face_q8, head_q8;
    int ax_anchor, ay_anchor;
    u32 frame_seq;
    u32 last_pub_seq;
    /* HRAP deadband last-submitted eye pixel */
    u16 dead_ex, dead_ey;
    u8  dead_eye_id;
    u8  dead_valid;
} AiTrkC1;

typedef struct {
    u8  chosen_eye;
    u8  dead_valid;
    u8  dead_eye_id;
    u8  eye_hist_valid;
    u16 dead_ex, dead_ey;
    int e0x_q4, e0y_q4, e1x_q4, e1y_q4;
    u32 last_seq;
} AiTrkC3;

static AiTrkC1 g_c1;
static AiTrkC3 g_c3;

static int eye_geom_ok(const AiEyeHeadRes *eh) {
    int h = (int)eh->h;
    if (h < 28 || h > 430) return 0;
    int pet = (pet_model != 0u) ? 1 : 0;
    int dx = (int)eh->e0x - (int)eh->e1x;
    int dy = abs_i((int)eh->e0y - (int)eh->e1y);
    int min_dx = pet ? -10 : -4;
    int max_dx = pet ? (h * 84) / 100 : (h * 78) / 100;
    int max_dy = pet ? (h * 50) / 100 : (h * 40) / 100;
    if (dx < min_dx || dx > max_dx) return 0;
    if (dy > max_dy) return 0;
    int emy = ((int)eh->e0y + (int)eh->e1y) >> 1;
    int max_hi = pet ? 50 : 48;
    int max_lo = pet ? 42 : 24;
    if (emy < (int)eh->cy - (h * max_hi) / 100 || emy > (int)eh->cy + (h * max_lo) / 100) return 0;
    return 1;
}

/* Sample 3x3 luma fingerprint inside box for instant scene-cut detection */
static int update_luma_cut(const u8 *yyuv, int cx, int cy, int h, int record_only) {
    u8 cur[9];
    int idx = 0, diff_sum = 0;
    for (int j = -1; j <= 1; ++j) {
        int py = clamp_i(cy + (j * h) / 4, 0, 479);
        const u8 *row = yyuv + py * 1280;
        for (int i = -1; i <= 1; ++i) {
            int px = clamp_i(cx + (i * h) / 4, 0, 639);
            u8 y = row[((px & ~1) << 1) + (px & 1)];
            cur[idx] = y;
            if (!record_only && g_c1.luma_valid) {
                diff_sum += abs_i((int)y - (int)g_c1.last_luma[idx]);
            }
            ++idx;
        }
    }
    for (int k = 0; k < 9; ++k) g_c1.last_luma[k] = cur[k];
    int had = g_c1.luma_valid;
    g_c1.luma_valid = 1u;
    return (!record_only && had) ? (diff_sum / 9) : 0;
}

/* Lightweight blown-spotlight / lens-cap rejection (V4.6.4: never rejects -3..-4 EV backlit faces!) */
static int box_luma_plausible(const u8 *yyuv, int cx, int cy, int h) {
    if (h < 30 || h > 430) return 0;
    int blown = 0, dark = 0;
    static const i8 offs[5] = {-3, -1, 0, 1, 3};
    for (int j = 0; j < 5; ++j) {
        int py = clamp_i(cy + (offs[j] * h) / 10, 0, 479);
        const u8 *row = yyuv + py * 1280;
        for (int i = 0; i < 5; ++i) {
            int px = clamp_i(cx + (offs[i] * h) / 10, 0, 639);
            int y = row[((px & ~1) << 1) + (px & 1)];
            if (y >= 250) ++blown;
            if (y <= 4)   ++dark;
        }
    }
    if (blown >= 22 || dark >= 24) return 0;
    return 1;
}

/* Select single eye with strong hysteresis (+34) and HRAP 2-px anti-jitter deadband */
static u8 select_and_stabilize_eye(u8 eye_mode, u16 v0, u16 v1,
                                   int e0x, int e0y, int e1x, int e1y,
                                   int face_h, int fast_motion,
                                   u8 *chosen_io, u8 *dead_valid_io, u8 *dead_id_io,
                                   u16 *dead_ex_io, u16 *dead_ey_io,
                                   u16 out_e[4]) {
    const u16 VIS_MIN = 88u;
    out_e[0] = out_e[1] = out_e[2] = out_e[3] = 0u;
    if (v0 < VIS_MIN && v1 < VIS_MIN) {
        *dead_valid_io = 0u;
        return 0u;
    }

    u8 pick = *chosen_io;
    if (eye_mode == 2u) { /* Right eye priority (img-left = e1) */
        if (v1 >= VIS_MIN) pick = 1u;
        else if (v0 >= VIS_MIN) pick = 0u;
    } else if (eye_mode == 3u) { /* Left eye priority (img-right = e0) */
        if (v0 >= VIS_MIN) pick = 0u;
        else if (v1 >= VIS_MIN) pick = 1u;
    } else { /* Auto: nearer eye with strong +34 hysteresis against double-eye depth bounce */
        if (pick == 0u) {
            if (v1 > v0 + 34u && v1 >= VIS_MIN) pick = 1u;
            else if (v0 < VIS_MIN && v1 >= VIS_MIN) pick = 1u;
        } else {
            if (v0 > v1 + 34u && v0 >= VIS_MIN) pick = 0u;
            else if (v1 < VIS_MIN && v0 >= VIS_MIN) pick = 0u;
        }
    }
    *chosen_io = pick;

    u16 ex = (u16)clamp_i(pick == 0u ? e0x : e1x, 1, 638);
    u16 ey = (u16)clamp_i(pick == 0u ? e0y : e1y, 1, 478);

    /* HRAP-style 2-px deadband pixel-lock when target is calm -> eliminates AF-C micro-hunting! */
    /* 人眼按脸高使用二至四像素防抖，宠物保留原窗口，快速移动仍立即更新。 */
    int tol = (pet_model) ? 2 : 2 + (face_h >= 48) + (face_h >= 80);
    if (*dead_valid_io && *dead_id_io == pick && !fast_motion) {
        if (abs_i((int)ex - (int)*dead_ex_io) <= tol && abs_i((int)ey - (int)*dead_ey_io) <= tol) {
            ex = *dead_ex_io;
            ey = *dead_ey_io;
        }
    }
    *dead_ex_io = ex;
    *dead_ey_io = ey;
    *dead_id_io = pick;
    *dead_valid_io = 1u;

    if (pick == 0u) {
        out_e[0] = ex; out_e[1] = ey;
        return 4u;
    } else {
        out_e[2] = ex; out_e[3] = ey;
        return 8u;
    }
}

void ai_tracker_v4_reset(int ax, int ay) {
    g_c1.locked = 0; g_c1.pending = 0;
    g_c1.miss_cnt = 0; g_c1.weak_cnt = 0; g_c1.head_only_cnt = 0;
    g_c1.luma_valid = 0; g_c1.c3_active = 0; g_c1.dead_valid = 0;
    g_c1.scan_phase = 0; g_c1.vx_q4 = 0; g_c1.vy_q4 = 0;
    g_c1.ax_anchor = ax; g_c1.ay_anchor = ay;
    g_c1_to_c3.valid = 0u;
    g_c1_to_c3.mode_flags = 0u;
    g_c1_to_c3.face_q8 = 0u;
    g_c1_to_c3.head_q8 = 0u;
    dmb_ish();
    g_c1_to_c3.seq = ++g_c1.frame_seq;
}

static void c1_clear_handoff(u32 now_tick, u8 scanned) {
    g_c1_to_c3.tick = now_tick;
    g_c1_to_c3.valid = 0u;
    g_c1_to_c3.face_q8 = 0u;
    g_c1_to_c3.head_q8 = 0u;
    g_c1_to_c3.out_eye[0] = g_c1_to_c3.out_eye[1] = 0u;
    g_c1_to_c3.out_eye[2] = g_c1_to_c3.out_eye[3] = 0u;
    g_c1_to_c3.mode_flags = scanned ? 2u : 0u;
    g_c1_to_c3.c1_ran_eye = 1u;
    dmb_ish();
    g_c1.last_pub_seq = ++g_c1.frame_seq;
    g_c1_to_c3.seq = g_c1.last_pub_seq;
}

static void c1_publish(u32 now_tick, u8 eye_mode, u8 scanned, u8 c1_ran_eye, u8 head_only) {
    int cx = clamp_i((g_c1.cx_q4 + 8) >> 4, 0, 639);
    int cy = clamp_i((g_c1.cy_q4 + 8) >> 4, 0, 479);
    int fh = clamp_i((g_c1.h_q4  + 8) >> 4, 24, 430);
    u16 out_e[4] = {0, 0, 0, 0};
    u8 flags = (u8)(1u | (scanned ? 2u : 0u) | (g_c1.c3_active ? 32u : 0u));

    if (c1_ran_eye) {
        if (!head_only) {
            int fast = (abs_i(g_c1.vx_q4) > 48 || abs_i(g_c1.vy_q4) > 48);
            u8 eb = select_and_stabilize_eye(
                eye_mode, g_c1.vis0, g_c1.vis1,
                (g_c1.e0x_q4 + 8) >> 4, (g_c1.e0y_q4 + 8) >> 4,
                (g_c1.e1x_q4 + 8) >> 4, (g_c1.e1y_q4 + 8) >> 4,
                fh, fast, &g_c1.chosen_eye, &g_c1.dead_valid, &g_c1.dead_eye_id,
                &g_c1.dead_ex, &g_c1.dead_ey, out_e);
            if (eb) flags |= eb;
            else    flags |= 16u; /* head-only */
        } else {
            flags |= 16u;
        }
    }

    g_c1_to_c3.tick = now_tick;
    g_c1_to_c3.face_cx = (i16)cx;
    g_c1_to_c3.face_cy = (i16)cy;
    g_c1_to_c3.face_h  = (i16)fh;
    g_c1_to_c3.face_q8 = g_c1.face_q8;
    g_c1_to_c3.head_q8 = g_c1.head_q8;
    g_c1_to_c3.out_eye[0] = out_e[0]; g_c1_to_c3.out_eye[1] = out_e[1];
    g_c1_to_c3.out_eye[2] = out_e[2]; g_c1_to_c3.out_eye[3] = out_e[3];
    g_c1_to_c3.vis0 = g_c1.vis0;
    g_c1_to_c3.vis1 = g_c1.vis1;
    g_c1_to_c3.eye_mode = eye_mode;
    g_c1_to_c3.c1_ran_eye = c1_ran_eye;
    g_c1_to_c3.mode_flags = flags;
    g_c1_to_c3.valid = 1u;
    dmb_ish();
    g_c1.last_pub_seq = ++g_c1.frame_seq;
    g_c1_to_c3.seq = g_c1.last_pub_seq;
}

static void init_locked(const u8 *yyuv, const AiEyeHeadRes *eh, u32 now_tick, u8 eye_mode, u8 scanned, u8 head_only) {
    g_c1.locked = 1u; g_c1.pending = 0u;
    g_c1.miss_cnt = 0u; g_c1.weak_cnt = 0u;
    g_c1.head_only_cnt = head_only ? 1u : 0u;
    g_c1.c3_active = 0u; /* wait for Core 3 to ACK first locked frame before delegating! */
    g_c1.dead_valid = 0u;
    g_c1.vx_q4 = 0; g_c1.vy_q4 = 0;
    g_c1.cx_q4 = (int)eh->cx << 4; g_c1.cy_q4 = (int)eh->cy << 4;
    g_c1.h_q4  = (int)eh->h  << 4;
    g_c1.e0x_q4 = (int)eh->e0x << 4; g_c1.e0y_q4 = (int)eh->e0y << 4;
    g_c1.e1x_q4 = (int)eh->e1x << 4; g_c1.e1y_q4 = (int)eh->e1y << 4;
    g_c1.vis0 = eh->vis0_q8; g_c1.vis1 = eh->vis1_q8;
    g_c1.face_q8 = eh->face_q8; g_c1.head_q8 = eh->head_q8;
    g_c1.scan_phase = 0u;
    update_luma_cut(yyuv, eh->cx, eh->cy, eh->h, 1);
    c1_publish(now_tick, eye_mode, scanned, 1u, head_only);
}

static int score_det(const AiDetV4 *d, int ax, int ay) {
    int dist = abs_i(d->cx - ax) + abs_i(d->cy - ay);
    int size_bonus = (d->h > 200 ? 200 : d->h) >> 1;
    int best_c = d->face_q8 > d->head_q8 ? (int)d->face_q8 : (int)d->head_q8;
    /* Mild preference (+32) for visible faces over back-of-head when equally close */
    int face_pref = (d->face_q8 >= 120u) ? 32 : 0;
    return dist * 2 - size_bonus - (best_c >> 1) - face_pref;
}

/* ==================== CORE 1 ENTRY (TSK_FACE) ==================== */
void ai_tracker_v4_c1_step(const u8 *yyuv, int ax, int ay, u32 now_tick, u8 eye_mode) {
    int joy_moved = (abs_i(ax - g_c1.ax_anchor) > 20 || abs_i(ay - g_c1.ay_anchor) > 20);
    if (joy_moved) {
        g_c1.ax_anchor = ax; g_c1.ay_anchor = ay;
        g_c1.locked = 0; g_c1.pending = 0;
        g_c1.miss_cnt = 0; g_c1.weak_cnt = 0; g_c1.head_only_cnt = 0;
        g_c1.luma_valid = 0; g_c1.c3_active = 0; g_c1.dead_valid = 0;
        g_c1.scan_phase = 0;
    }

    const u16 FACE_LOCK = 142u, HEAD_LOCK = 172u;
    const u16 FACE_KEEP = 114u, HEAD_KEEP = 142u;

    /* 1) Ingest Core 3's lock-free feedback if Core 3 processed our previous frame! */
    if (g_c1.locked && g_c1.last_pub_seq != 0u) {
        u32 ack_seq = g_c3_to_c1.seq;
        dmb_ish();
        if (ack_seq == g_c1.last_pub_seq) {
            u8 st = g_c3_to_c1.status;
            /* Core 3 responded on previous frame -> enable Dual-Core delegation! */
            if (g_c1.c3_active) {
                /* Core 3 ran EyeHead-V4 for us on the previous frame! */
                if (st == 1u || st == 2u) {
                    int ncx = (int)g_c3_to_c1.cx << 4;
                    int ncy = (int)g_c3_to_c1.cy << 4;
                    g_c1.vx_q4 = clamp_i((g_c1.vx_q4 + (ncx - g_c1.cx_q4)) >> 1, -24 * 16, 24 * 16);
                    g_c1.vy_q4 = clamp_i((g_c1.vy_q4 + (ncy - g_c1.cy_q4)) >> 1, -24 * 16, 24 * 16);
                    g_c1.cx_q4 = (g_c1.cx_q4 * 2 + ncx * 6 + 4) >> 3;
                    g_c1.cy_q4 = (g_c1.cy_q4 * 2 + ncy * 6 + 4) >> 3;
                    g_c1.h_q4  = (g_c1.h_q4  * 4 + ((int)g_c3_to_c1.h << 4) * 4 + 4) >> 3;
                    g_c1.face_q8 = g_c3_to_c1.face_q8;
                    g_c1.head_q8 = g_c3_to_c1.head_q8;
                    g_c1.vis0 = g_c3_to_c1.vis0;
                    g_c1.vis1 = g_c3_to_c1.vis1;
                    g_c1.miss_cnt = 0u;
                    u16 best_c = g_c1.face_q8 > g_c1.head_q8 ? g_c1.face_q8 : g_c1.head_q8;
                    if (best_c < 162u) {
                        if (++g_c1.weak_cnt >= 18u) {
                            g_c1.locked = 0; g_c1.weak_cnt = 0; g_c1.c3_active = 0; g_c1.luma_valid = 0;
                            c1_clear_handoff(now_tick, 0u);
                            return;
                        }
                    } else {
                        g_c1.weak_cnt = 0u;
                    }
                    g_c1.head_only_cnt = (st == 2u) ? (u8)(g_c1.head_only_cnt < 250u ? g_c1.head_only_cnt + 1u : 250u) : 0u;
                } else {
                    /* Core 3 rejected! Allow 2-frame blink grace before unlocking */
                    if (++g_c1.miss_cnt > 2u) {
                        g_c1.locked = 0; g_c1.miss_cnt = 0; g_c1.weak_cnt = 0; g_c1.c3_active = 0; g_c1.luma_valid = 0;
                        c1_clear_handoff(now_tick, 0u);
                        return;
                    }
                }
            } else {
                /* Core 3 ACK'd our initial C1-verified frame -> promote to Dual-Core mode if box >= 42px! */
                if (((g_c1.h_q4 + 8) >> 4) >= 42) g_c1.c3_active = 1u;
            }
        } else {
            /* Core 3 did not run on previous frame (e.g. tiny box or single-core test) -> fallback C1 */
            g_c1.c3_active = 0u;
        }
    }

    /* 2) Locked Tracking Path */
    if (g_c1.locked) {
        int pred_cx_q4 = clamp_i(g_c1.cx_q4 + g_c1.vx_q4, 16 * 16, 624 * 16);
        int pred_cy_q4 = clamp_i(g_c1.cy_q4 + g_c1.vy_q4, 16 * 16, 464 * 16);
        int pred_cx = (pred_cx_q4 + 8) >> 4;
        int pred_cy = (pred_cy_q4 + 8) >> 4;
        int pred_h  = (g_c1.h_q4 + 8) >> 4;

        int luma_jump = update_luma_cut(yyuv, pred_cx, pred_cy, pred_h, 0);
        int is_cut = (luma_jump >= 40);

        /* TRUE DUAL-CORE FAST PATH: Core 1 hands off EyeHead-V4 to Core 3 in < 0.1 ms! */
        if (g_c1.c3_active && !is_cut && pred_h >= 42 && box_luma_plausible(yyuv, pred_cx, pred_cy, pred_h)) {
            g_c1.cx_q4 = pred_cx_q4;
            g_c1.cy_q4 = pred_cy_q4;
            /* Lightly damp velocity while waiting for Core 3's exact update */
            g_c1.vx_q4 = (g_c1.vx_q4 * 3) >> 2;
            g_c1.vy_q4 = (g_c1.vy_q4 * 3) >> 2;
            c1_publish(now_tick, eye_mode, 0u, 0u, (g_c1.head_only_cnt > 0u) ? 1u : 0u);
            return;
        }

        /* Single-Core Fallback / Scene-Cut Immediate Verification on Core 1 (using g_ws_c1.eye) */
        AiEyeHeadRes eh;
        ai_run_eyehead_v4(yyuv, pred_cx, pred_cy, pred_h, &eh, &g_ws_c1.eye);
        int f_ok = (eh.face_q8 >= (is_cut ? FACE_LOCK : FACE_KEEP)) && eye_geom_ok(&eh);
        int h_ok = (eh.head_q8 >= (is_cut ? HEAD_LOCK : HEAD_KEEP)) && eh.h >= 34 && eh.h <= 320;

        if ((f_ok || h_ok) && box_luma_plausible(yyuv, eh.cx, eh.cy, eh.h)) {
            u16 best_c = eh.face_q8 > eh.head_q8 ? eh.face_q8 : eh.head_q8;
            if (best_c < 162u) {
                if (++g_c1.weak_cnt >= 18u) {
                    g_c1.locked = 0; g_c1.weak_cnt = 0; g_c1.c3_active = 0; g_c1.luma_valid = 0;
                    c1_clear_handoff(now_tick, 0u);
                    return;
                }
            } else {
                g_c1.weak_cnt = 0u;
            }
            int ncx = (int)eh.cx << 4, ncy = (int)eh.cy << 4;
            g_c1.vx_q4 = clamp_i((g_c1.vx_q4 + (ncx - g_c1.cx_q4)) >> 1, -24 * 16, 24 * 16);
            g_c1.vy_q4 = clamp_i((g_c1.vy_q4 + (ncy - g_c1.cy_q4)) >> 1, -24 * 16, 24 * 16);
            g_c1.cx_q4 = (g_c1.cx_q4 * 2 + ncx * 6 + 4) >> 3;
            g_c1.cy_q4 = (g_c1.cy_q4 * 2 + ncy * 6 + 4) >> 3;
            g_c1.h_q4  = (g_c1.h_q4  * 4 + ((int)eh.h << 4) * 4 + 4) >> 3;
            g_c1.e0x_q4 = (g_c1.e0x_q4 * 2 + ((int)eh.e0x << 4) * 6 + 4) >> 3;
            g_c1.e0y_q4 = (g_c1.e0y_q4 * 2 + ((int)eh.e0y << 4) * 6 + 4) >> 3;
            g_c1.e1x_q4 = (g_c1.e1x_q4 * 2 + ((int)eh.e1x << 4) * 6 + 4) >> 3;
            g_c1.e1y_q4 = (g_c1.e1y_q4 * 2 + ((int)eh.e1y << 4) * 6 + 4) >> 3;
            g_c1.vis0 = eh.vis0_q8; g_c1.vis1 = eh.vis1_q8;
            g_c1.face_q8 = eh.face_q8; g_c1.head_q8 = eh.head_q8;
            g_c1.miss_cnt = 0u;
            u8 head_only = (!f_ok || (eh.vis0_q8 < 88u && eh.vis1_q8 < 88u)) ? 1u : 0u;
            g_c1.head_only_cnt = head_only ? (u8)(g_c1.head_only_cnt < 250u ? g_c1.head_only_cnt + 1u : 250u) : 0u;
            c1_publish(now_tick, eye_mode, 0u, 1u, head_only);
            return;
        }

        if (is_cut) {
            g_c1.locked = 0; g_c1.miss_cnt = 0; g_c1.weak_cnt = 0; g_c1.c3_active = 0; g_c1.luma_valid = 0;
            g_c1.scan_phase = 0;
        } else {
            g_c1.miss_cnt++;
            g_c1.vx_q4 = (g_c1.vx_q4 * 3) >> 2;
            g_c1.vy_q4 = (g_c1.vy_q4 * 3) >> 2;
            g_c1.cx_q4 = pred_cx_q4;
            g_c1.cy_q4 = pred_cy_q4;
            if (g_c1.miss_cnt <= 2u) {
                c1_publish(now_tick, eye_mode, 0u, 1u, (g_c1.head_only_cnt > 0u) ? 1u : 0u);
                return;
            }
            g_c1.locked = 0; g_c1.miss_cnt = 0; g_c1.weak_cnt = 0; g_c1.c3_active = 0; g_c1.luma_valid = 0;
            c1_clear_handoff(now_tick, 0u);
            return;
        }
    }

    /* 3) Invisible 2nd-frame EyeHead-V4 verification for pending candidate.
     *    - Human Mode: strict FACE-FIRST rule prevents locking onto faceless arches/clothes.
     *    - Pet Mode (V4.6.4): ALSO allows high-confidence 90-deg side-profile dog/cat heads (head_q8 >= 152)!
     */
    int pet_mode = (pet_model != 0u) ? 1 : 0;
    if (g_c1.pending) {
        AiEyeHeadRes eh;
        ai_run_eyehead_v4(yyuv, (int)g_c1.pend_cx, (int)g_c1.pend_cy, (int)g_c1.pend_h, &eh, &g_ws_c1.eye);
        int max_shift = (int)g_c1.pend_h / 2;
        if (max_shift < 28) max_shift = 28;
        int f_ok = (eh.face_q8 >= 118u && ((u32)eh.face_q8 + (u32)g_c1.pend_conf) >= 238u && eye_geom_ok(&eh));
        int pet_prof_ok = (pet_mode && eh.head_q8 >= 152u && ((u32)eh.head_q8 + (u32)g_c1.pend_conf) >= 290u &&
                           eh.h >= 30 && eh.h <= 340);
        if ((f_ok || pet_prof_ok) && box_luma_plausible(yyuv, eh.cx, eh.cy, eh.h) &&
            abs_i((int)eh.cx - (int)g_c1.pend_cx) <= max_shift &&
            abs_i((int)eh.cy - (int)g_c1.pend_cy) <= max_shift) {
            u16 vis_min = pet_mode ? 76u : 88u;
            u8 head_only = (!f_ok || (eh.vis0_q8 < vis_min && eh.vis1_q8 < vis_min)) ? 1u : 0u;
            init_locked(yyuv, &eh, now_tick, eye_mode, 0u, head_only);
            return;
        }
        g_c1.pending = 0u;
    }

    /* 4) Unlocked Full-Frame Color Face Search (every 2nd frame = 15 Hz; NEVER stacks EyeHead in same frame!) */
    if ((g_c1.scan_phase++ & 1u) != 0u && !joy_moved) {
        c1_clear_handoff(now_tick, 0u);
        return;
    }

    AiDetV4 *dets = g_ws_c1.fd.dets;
    int n = ai_run_faceheaddet_v4(yyuv, dets, AI_MAX_DETS);
    if (n <= 0) {
        c1_clear_handoff(now_tick, 1u);
        return;
    }

    /* Human: FACE-FIRST (face_q8 >= 102); Pet (V4.6.4): face_q8 >= 102 OR 90-deg profile head_q8 >= 140! */
    int best_i = -1, best_sc = 0x7FFFFFFF;
    for (int i = 0; i < n; ++i) {
        int cand_ok = (dets[i].face_q8 >= 102u) || (pet_mode && dets[i].head_q8 >= 140u);
        if (!cand_ok) continue;
        if (!box_luma_plausible(yyuv, dets[i].cx, dets[i].cy, dets[i].h)) continue;
        int sc = score_det(&dets[i], ax, ay);
        if (sc < best_sc) { best_sc = sc; best_i = i; }
    }
    if (best_i >= 0) {
        const AiDetV4 *d = &dets[best_i];
        /* Anti-stall split: queue EyeHead-V4 verification on the VERY NEXT frame (avoids 80-130ms double-model stall!) */
        g_c1.pending = 1u;
        g_c1.pend_cx = d->cx; g_c1.pend_cy = d->cy; g_c1.pend_h = d->h;
        g_c1.pend_conf = (pet_mode && d->head_q8 > d->face_q8) ? d->head_q8 : d->face_q8;
    }
    c1_clear_handoff(now_tick, 1u);
}

/* ==================== CORE 3 ENTRY (TSK_EYES) ==================== */
int ai_tracker_v4_c3_step(const u8 *yyuv, const u8 *descriptor, u16 *output, u32 now_tick) {
    /* Pure Autonomous Mode: unconditionally clear stock eye search output! */
    output[0] = 0u; output[1] = 0u; output[2] = 0u; output[3] = 0u;

    u32 seq = g_c1_to_c3.seq;
    dmb_ish();
    if (!g_c1_to_c3.valid) return 1;
    if ((now_tick - g_c1_to_c3.tick) > 20u) return 1;

    /* Snapshot Core 1 handoff fields */
    i16 fcx = g_c1_to_c3.face_cx;
    i16 fcy = g_c1_to_c3.face_cy;
    i16 fh  = g_c1_to_c3.face_h;
    u8 eye_mode = g_c1_to_c3.eye_mode;
    u8 c1_ran_eye = g_c1_to_c3.c1_ran_eye;

    /* Verify descriptor matches our submitted box */
    const u16 *box = (const u16 *)descriptor;
    int tol = (int)fh;
    if (tol < 44) tol = 44;
    if (abs_i((int)box[3] - (int)fcx) > tol || abs_i((int)box[4] - (int)fcy) > tol) {
        return 1;
    }

    if (c1_ran_eye || !yyuv) {
        /* Core 1 already ran EyeHead-V4 on this frame -> copy result & ACK so Core 1 promotes to Dual-Core! */
        output[0] = g_c1_to_c3.out_eye[0];
        output[1] = g_c1_to_c3.out_eye[1];
        output[2] = g_c1_to_c3.out_eye[2];
        output[3] = g_c1_to_c3.out_eye[3];

        g_c3_to_c1.tick = now_tick;
        g_c3_to_c1.cx = fcx; g_c3_to_c1.cy = fcy; g_c3_to_c1.h = fh;
        g_c3_to_c1.face_q8 = g_c1_to_c3.face_q8;
        g_c3_to_c1.head_q8 = g_c1_to_c3.head_q8;
        g_c3_to_c1.vis0 = g_c1_to_c3.vis0;
        g_c3_to_c1.vis1 = g_c1_to_c3.vis1;
        g_c3_to_c1.out_eye[0] = output[0]; g_c3_to_c1.out_eye[1] = output[1];
        g_c3_to_c1.out_eye[2] = output[2]; g_c3_to_c1.out_eye[3] = output[3];
        g_c3_to_c1.status = (output[0] || output[2]) ? 1u : 2u;
        g_c3.eye_hist_valid = 0u;
        g_c3.dead_valid = 0u;
        g_c3.last_seq = seq;
        dmb_ish();
        g_c3_to_c1.seq = seq;
        return 1;
    }

    /* TRUE DUAL-CORE EXECUTION ON CORE 3: run 64x64x3 Color EyeHead-V4 on Core 3's g_ws_c3! */
    AiEyeHeadRes eh;
    ai_run_eyehead_v4(yyuv, (int)fcx, (int)fcy, (int)fh, &eh, &g_ws_c3);

    int f_ok = (eh.face_q8 >= 114u && eye_geom_ok(&eh));
    int h_ok = (eh.head_q8 >= 142u && eh.h >= 34 && eh.h <= 320);
    u8 status = 0u;
    u16 out_e[4] = {0, 0, 0, 0};

    if ((f_ok || h_ok) && box_luma_plausible(yyuv, eh.cx, eh.cy, eh.h)) {
        if (g_c3.eye_hist_valid && g_c3.last_seq + 1u == seq) {
            g_c3.e0x_q4 = (g_c3.e0x_q4 * 2 + ((int)eh.e0x << 4) * 6 + 4) >> 3;
            g_c3.e0y_q4 = (g_c3.e0y_q4 * 2 + ((int)eh.e0y << 4) * 6 + 4) >> 3;
            g_c3.e1x_q4 = (g_c3.e1x_q4 * 2 + ((int)eh.e1x << 4) * 6 + 4) >> 3;
            g_c3.e1y_q4 = (g_c3.e1y_q4 * 2 + ((int)eh.e1y << 4) * 6 + 4) >> 3;
        } else {
            g_c3.e0x_q4 = (int)eh.e0x << 4; g_c3.e0y_q4 = (int)eh.e0y << 4;
            g_c3.e1x_q4 = (int)eh.e1x << 4; g_c3.e1y_q4 = (int)eh.e1y << 4;
            g_c3.eye_hist_valid = 1u;
            g_c3.dead_valid = 0u;
        }
        if (f_ok && (eh.vis0_q8 >= 88u || eh.vis1_q8 >= 88u)) {
            int fast = (abs_i((int)eh.cx - (int)fcx) > 5 || abs_i((int)eh.cy - (int)fcy) > 5);
            u8 eb = select_and_stabilize_eye(
                eye_mode, eh.vis0_q8, eh.vis1_q8,
                (g_c3.e0x_q4 + 8) >> 4, (g_c3.e0y_q4 + 8) >> 4,
                (g_c3.e1x_q4 + 8) >> 4, (g_c3.e1y_q4 + 8) >> 4,
                eh.h, fast, &g_c3.chosen_eye, &g_c3.dead_valid, &g_c3.dead_eye_id,
                &g_c3.dead_ex, &g_c3.dead_ey, out_e);
            status = eb ? 1u : 2u;
        } else {
            /* Head-only lock (turned away / back-of-head / occluded eyes) -> output[0..3]=0, keeps box! */
            g_c3.dead_valid = 0u;
            status = 2u;
        }
    } else {
        g_c3.eye_hist_valid = 0u;
        g_c3.dead_valid = 0u;
        status = 0u;
    }

    output[0] = out_e[0]; output[1] = out_e[1];
    output[2] = out_e[2]; output[3] = out_e[3];

    g_c3_to_c1.tick = now_tick;
    g_c3_to_c1.cx = eh.cx; g_c3_to_c1.cy = eh.cy; g_c3_to_c1.h = eh.h;
    g_c3_to_c1.e0x = eh.e0x; g_c3_to_c1.e0y = eh.e0y;
    g_c3_to_c1.e1x = eh.e1x; g_c3_to_c1.e1y = eh.e1y;
    g_c3_to_c1.face_q8 = eh.face_q8;
    g_c3_to_c1.head_q8 = eh.head_q8;
    g_c3_to_c1.vis0 = eh.vis0_q8;
    g_c3_to_c1.vis1 = eh.vis1_q8;
    g_c3_to_c1.out_eye[0] = out_e[0]; g_c3_to_c1.out_eye[1] = out_e[1];
    g_c3_to_c1.out_eye[2] = out_e[2]; g_c3_to_c1.out_eye[3] = out_e[3];
    g_c3_to_c1.status = status;
    g_c3_to_c1.chosen_eye = g_c3.chosen_eye;
    g_c3.last_seq = seq;
    dmb_ish();
    g_c3_to_c1.seq = seq;
    return 1;
}
