extern volatile unsigned char pet_model;
/*
 * GFX100S V4.0 Dual-Core Full-Color AI Model Forward Runners
 *   - Core 1 (TSK_FACE): FaceHeadDet-V4 (160x120x3 YCbCr -> Face + Head/Back-of-Head)
 *   - Core 3 (TSK_EYES): EyeHead-V4     (64x64x3   YCbCr -> High-Res Eyes + 360-deg Head)
 *
 * Pure integer ARMv7 DSP 4-OC SMLAD + ASM DWConv3x3 — 0 VFP/NEON, 0 libm, 0 heap!
 * Physically isolated workspaces: g_ws_c1 (.bss.c1) & g_ws_c3 (.bss.c3) -> lock-free parallel!
 */
#include "ai_models.h"
#include "ai_weights_v4.h"
#include "ai_weights_pet_v4.h"

#define AI_PET_MODE (pet_model)

typedef struct {
    const AiLayer *l0, *l1_dw, *l1_pw, *l2_dw, *l2_pw, *l3_dw, *l3_pw,
                  *l4_dw, *l4_pw, *l5_dw, *l5_pw, *fpn_lat, *p3_dw, *p3_pw,
                  *head_p3, *head_p4;
} AiFdSet;

typedef struct {
    const AiLayer *e0, *e1_dw, *e1_pw, *e2_dw, *e2_pw, *e3_dw, *e3_pw,
                  *e4_dw, *e4_pw, *e5_dw, *e5_pw, *e5b_dw, *e5b_pw,
                  *up4to8, *up8to16, *e6_dw, *e6_pw, *head;
} AiEhSet;

static const AiFdSet g_fd_human = {
    &fd_l0, &fd_l1_dw, &fd_l1_pw, &fd_l2_dw, &fd_l2_pw, &fd_l3_dw, &fd_l3_pw,
    &fd_l4_dw, &fd_l4_pw, &fd_l5_dw, &fd_l5_pw, &fd_fpn_lat, &fd_p3_dw, &fd_p3_pw,
    &fd_head_p3, &fd_head_p4
};
static const AiFdSet g_fd_pet = {
    &pet_fd_l0, &pet_fd_l1_dw, &pet_fd_l1_pw, &pet_fd_l2_dw, &pet_fd_l2_pw, &pet_fd_l3_dw, &pet_fd_l3_pw,
    &pet_fd_l4_dw, &pet_fd_l4_pw, &pet_fd_l5_dw, &pet_fd_l5_pw, &pet_fd_fpn_lat, &pet_fd_p3_dw, &pet_fd_p3_pw,
    &pet_fd_head_p3, &pet_fd_head_p4
};
static const AiEhSet g_eh_human = {
    &eh_e0, &eh_e1_dw, &eh_e1_pw, &eh_e2_dw, &eh_e2_pw, &eh_e3_dw, &eh_e3_pw,
    &eh_e4_dw, &eh_e4_pw, &eh_e5_dw, &eh_e5_pw, &eh_e5b_dw, &eh_e5b_pw,
    &eh_up4to8, &eh_up8to16, &eh_e6_dw, &eh_e6_pw, &eh_head
};
static const AiEhSet g_eh_pet = {
    &pet_eh_e0, &pet_eh_e1_dw, &pet_eh_e1_pw, &pet_eh_e2_dw, &pet_eh_e2_pw, &pet_eh_e3_dw, &pet_eh_e3_pw,
    &pet_eh_e4_dw, &pet_eh_e4_pw, &pet_eh_e5_dw, &pet_eh_e5_pw, &pet_eh_e5b_dw, &pet_eh_e5b_pw,
    &pet_eh_up4to8, &pet_eh_up8to16, &pet_eh_e6_dw, &pet_eh_e6_pw, &pet_eh_head
};

AiCore1Ws g_ws_c1 __attribute__((section(".ws_c1")));
AiEyeWs   g_ws_c3 __attribute__((section(".ws_c3")));

static inline int clamp_i(int v, int lo, int hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

static inline int abs_i(int v) { return v < 0 ? -v : v; }

/* V4.6.4 Shared 256-byte Shadow-Lift LUT: round(255 * (y/255)^0.62) — bit-exact with training!
 * Expands -3..-4 EV backlit shadow faces (Y in [4..32]) by 2.3x..4.8x in INT8 with ZERO CPU overhead!
 */
static const u8 g_shadow_lut[256] = {
      0u,   8u,  13u,  16u,  19u,  22u,  25u,  27u,  30u,  32u,  34u,  36u,  38u,  40u,  42u,  44u,
     46u,  48u,  49u,  51u,  53u,  54u,  56u,  57u,  59u,  60u,  62u,  63u,  65u,  66u,  68u,  69u,
     70u,  72u,  73u,  74u,  76u,  77u,  78u,  80u,  81u,  82u,  83u,  85u,  86u,  87u,  88u,  89u,
     91u,  92u,  93u,  94u,  95u,  96u,  97u,  99u, 100u, 101u, 102u, 103u, 104u, 105u, 106u, 107u,
    108u, 109u, 110u, 111u, 112u, 113u, 114u, 115u, 116u, 117u, 118u, 119u, 120u, 121u, 122u, 123u,
    124u, 125u, 126u, 127u, 128u, 129u, 130u, 131u, 132u, 133u, 134u, 135u, 136u, 136u, 137u, 138u,
    139u, 140u, 141u, 142u, 143u, 144u, 144u, 145u, 146u, 147u, 148u, 149u, 150u, 151u, 151u, 152u,
    153u, 154u, 155u, 156u, 156u, 157u, 158u, 159u, 160u, 161u, 161u, 162u, 163u, 164u, 165u, 166u,
    166u, 167u, 168u, 169u, 170u, 170u, 171u, 172u, 173u, 173u, 174u, 175u, 176u, 177u, 177u, 178u,
    179u, 180u, 180u, 181u, 182u, 183u, 184u, 184u, 185u, 186u, 187u, 187u, 188u, 189u, 190u, 190u,
    191u, 192u, 192u, 193u, 194u, 195u, 195u, 196u, 197u, 198u, 198u, 199u, 200u, 200u, 201u, 202u,
    203u, 203u, 204u, 205u, 205u, 206u, 207u, 208u, 208u, 209u, 210u, 210u, 211u, 212u, 212u, 213u,
    214u, 215u, 215u, 216u, 217u, 217u, 218u, 219u, 219u, 220u, 221u, 221u, 222u, 223u, 223u, 224u,
    225u, 225u, 226u, 227u, 227u, 228u, 229u, 229u, 230u, 231u, 231u, 232u, 233u, 233u, 234u, 235u,
    235u, 236u, 237u, 237u, 238u, 239u, 239u, 240u, 240u, 241u, 242u, 242u, 243u, 244u, 244u, 245u,
    246u, 246u, 247u, 247u, 248u, 249u, 249u, 250u, 251u, 251u, 252u, 253u, 253u, 254u, 254u, 255u,
};

/* Sigmoid LUT: int8 q in [-128..127] (q/16.0) -> u16 [0..255] */
static u16 sigmoid_q8(int q) {
    static const u8 lut[33] = {
          5,   6,   7,   9,  12,  15,  19,  25,
         30,  38,  47,  57,  69,  82,  96, 111,
        128, 144, 159, 173, 186, 198, 208, 217,
        225, 230, 236, 240, 243, 246, 248, 249, 250
    };
    if (q <= -64) return 2u;
    if (q >=  64) return 253u;
    int idx = (q + 64) >> 2;
    int frac = (q + 64) & 3;
    int v0 = lut[idx], v1 = lut[idx + 1];
    return (u16)(v0 + (((v1 - v0) * frac + 2) >> 2));
}

/* Exp LUT in Q8 (256 = 1.0): int8 q in [-24..+24] (q/16.0 in [-1.5..+1.5]) */
static u32 exp_q8(int q) {
    static const u16 lut[17] = {
         57,  69,  83, 100, 121, 146, 176, 212,
        256, 309, 373, 450, 543, 655, 790, 954, 1147
    };
    if (q < -24) q = -24;
    if (q >  24) q =  24;
    int s = q + 24;
    int idx = s / 3;
    int rem = s - idx * 3;
    if (idx >= 16) return lut[16];
    return (u32)(lut[idx] + ((int)(lut[idx + 1] - lut[idx]) * rem + 1) / 3);
}

/* Fast 4-tap anti-aliased 4x downsample: 640x480 YYUV -> 160x120x3 int8 [Y-128, Cb-128, Cr-128].
 * GFX100S YYUV layout: stride=1280, every 4 bytes = [Y0, Y1, Cb, Cr] covering x=2k, 2k+1.
 */
static void downsample_160x120_ycbcr(const u8 *yyuv, i8 *dst) {
    for (int r = 0; r < 120; ++r) {
        const u8 *row1 = yyuv + (r * 4 + 1) * 1280;
        const u8 *row3 = yyuv + (r * 4 + 3) * 1280;
        i8 *dp = dst + r * (160 * 3);
        for (int c = 0; c < 160; ++c) {
            /* Two 4-byte YYUV cells per 4 horizontal pixels: x=4c+0..1 (off=8c) and x=4c+2..3 (off=8c+4) */
            int off0 = c * 8;
            const u8 *a0 = row1 + off0;
            const u8 *a1 = a0 + 4;
            const u8 *b0 = row3 + off0;
            const u8 *b1 = b0 + 4;
            int y  = ((int)a0[1] + (int)a1[1] + (int)b0[1] + (int)b1[1] + 2) >> 2;
            int cb = ((int)a0[2] + (int)a1[2] + (int)b0[2] + (int)b1[2] + 2) >> 2;
            int cr = ((int)a0[3] + (int)a1[3] + (int)b0[3] + (int)b1[3] + 2) >> 2;
            dp[0] = (i8)((int)g_shadow_lut[y] - 128);
            dp[1] = (i8)(cb - 128);
            dp[2] = (i8)(cr - 128);
            dp += 3;
        }
    }
}

/* Bilinear 64x64x3 YCbCr crop from 640x480 YYUV matching cv.warpAffine(side = max(40, 64*h/28)). */
static void crop_64x64_ycbcr(const u8 *yyuv, int cx, int cy, int h, i8 *dst, int *out_side_q4) {
    int side_q4 = (64 * 16 * h + 14) / 28;
    if (side_q4 < 40 * 16) side_q4 = 40 * 16;
    *out_side_q4 = side_q4;

    /* step_q8 = (side_q4 * 16) / 64 = side_q4 >> 2 */
    int step_q8 = (side_q4 + 2) >> 2;
    int x0_q8 = (cx << 8) - ((step_q8 * 63) >> 1);
    int y0_q8 = (cy << 8) - ((step_q8 * 63) >> 1);

    for (int j = 0; j < 64; ++j) {
        int sy_q8 = y0_q8 + j * step_q8;
        int iy = sy_q8 >> 8;
        int fy = sy_q8 & 255;
        int ify = 256 - fy;
        int iy0 = clamp_i(iy, 0, 479);
        int iy1 = clamp_i(iy + 1, 0, 479);
        const u8 *r0 = yyuv + iy0 * 1280;
        const u8 *r1 = yyuv + iy1 * 1280;
        i8 *dp = dst + j * (64 * 3);
        int sx_q8 = x0_q8;
        for (int i = 0; i < 64; ++i, sx_q8 += step_q8) {
            int ix = sx_q8 >> 8;
            int fx = sx_q8 & 255;
            int ifx = 256 - fx;
            int ix0 = clamp_i(ix, 0, 639);
            int ix1 = clamp_i(ix + 1, 0, 639);
            int o0 = (ix0 & ~1) << 1;
            int o1 = (ix1 & ~1) << 1;
            const u8 *c00 = r0 + o0;
            const u8 *c01 = r0 + o1;
            const u8 *c10 = r1 + o0;
            const u8 *c11 = r1 + o1;

            int y_top = (int)c00[ix0 & 1] * ifx + (int)c01[ix1 & 1] * fx;
            int y_bot = (int)c10[ix0 & 1] * ifx + (int)c11[ix1 & 1] * fx;
            int y_val = (y_top * ify + y_bot * fy + 32768) >> 16;

            /* Chroma on GFX100S YYUV is already 4:2:2 smooth -> nearest cell saves ~65% crop ALU! */
            dp[0] = (i8)((int)g_shadow_lut[y_val] - 128);
            dp[1] = (i8)((int)c00[2] - 128);
            dp[2] = (i8)((int)c00[3] - 128);
            dp += 3;
        }
    }
}

/* Decode one FaceHeadDetV4 head grid (P3: 15x20 s=8 h_ref=16, P4: 8x10 s=16 h_ref=42) */
static int decode_fd_v4_head(const i8 *head, int gh, int gw, int stride, int h_ref,
                             int min_logit, AiDetV4 *raw, int n_raw, int max_raw) {
    int dx_mul = stride >> 2;  /* stride=8 -> 2, stride=16 -> 4 (exact 160x120 -> 640x480!) */
    int ex_mul = stride >> 1;  /* stride=8 -> 4, stride=16 -> 8 */
    for (int r = 0; r < gh; ++r) {
        int gy_640 = (2 * r + 1) * stride * 2;
        for (int c = 0; c < gw; ++c) {
            const i8 *v = head + (r * gw + c) * 12;
            int f_log = (int)v[0];
            int h_log = (int)v[1];
            int best_log = f_log > h_log ? f_log : h_log;
            if (best_log < min_logit) continue;

            int gx_640 = (2 * c + 1) * stride * 2;
            int cx = gx_640 + (int)v[2] * dx_mul;
            int cy = gy_640 + (int)v[3] * dx_mul;
            int bh = (int)((exp_q8((int)v[4]) * (u32)(h_ref * 4) + 128u) >> 8);
            if (cx < 0 || cx >= 640 || cy < 0 || cy >= 480 || bh < 20 || bh > 460) continue;

            AiDetV4 cand;
            cand.cx = (i16)cx;
            cand.cy = (i16)cy;
            cand.h  = (i16)bh;
            cand.face_q8 = sigmoid_q8(f_log);
            cand.head_q8 = sigmoid_q8(h_log);
            cand.e0x = (i16)clamp_i(gx_640 + (int)v[5] * ex_mul, 0, 639);
            cand.e0y = (i16)clamp_i(gy_640 + (int)v[6] * ex_mul, 0, 479);
            cand.e1x = (i16)clamp_i(gx_640 + (int)v[7] * ex_mul, 0, 639);
            cand.e1y = (i16)clamp_i(gy_640 + (int)v[8] * ex_mul, 0, 479);
            cand.vis0_q8 = sigmoid_q8((int)v[9]);
            cand.vis1_q8 = sigmoid_q8((int)v[10]);

            u16 c_sc = cand.face_q8 > cand.head_q8 ? cand.face_q8 : cand.head_q8;
            if (n_raw < max_raw) {
                raw[n_raw++] = cand;
            } else {
                int min_i = 0;
                u16 min_sc = raw[0].face_q8 > raw[0].head_q8 ? raw[0].face_q8 : raw[0].head_q8;
                for (int k = 1; k < max_raw; ++k) {
                    u16 sc = raw[k].face_q8 > raw[k].head_q8 ? raw[k].face_q8 : raw[k].head_q8;
                    if (sc < min_sc) { min_sc = sc; min_i = k; }
                }
                if (c_sc > min_sc) raw[min_i] = cand;
            }
        }
    }
    return n_raw;
}

/* Core 1: Full-Frame Color 160x120x3 Human OR Cat/Dog Face + Head Detector */
int ai_run_faceheaddet_v4(const u8 *yyuv640, AiDetV4 *out_dets, int max_dets) {
    const AiFdSet *M = (AI_PET_MODE != 0u) ? &g_fd_pet : &g_fd_human;
    i8 *b_in   = g_ws_c1.fd.buf_in;
    i8 *b_a    = g_ws_c1.fd.buf_a;
    i8 *b_b    = g_ws_c1.fd.buf_b;
    i8 *b_c    = g_ws_c1.fd.buf_c;
    i8 *b_d    = g_ws_c1.fd.buf_d;
    i8 *b_e    = g_ws_c1.fd.buf_e;
    i8 *b_head = g_ws_c1.fd.buf_head;

    downsample_160x120_ycbcr(yyuv640, b_in);

    /* Strip-fused 160x120x3 -> 80x60x12 -> 40x30x20 in b_a */
    ai_stem_strip_in3(b_in, 120, 160, b_a, b_b, b_c, M->l0, M->l1_dw, M->l1_pw);

    /* L2: 40x30x20 -> 20x15x36 in b_b (P3 base) */
    ai_dwconv3x3(b_a, 30, 40, 0, 30, b_c, 0, 15, 2, M->l2_dw);
    ai_pwconv1x1(b_c, b_b, 300, M->l2_pw, AI_ACT_RELU6);

    /* L3 (residual): 20x15x36 -> P3 in b_b */
    ai_dwconv3x3(b_b, 15, 20, 0, 15, b_c, 0, 15, 1, M->l3_dw);
    ai_pwconv1x1(b_c, b_b, 300, M->l3_pw, AI_ACT_ADD_RELU);

    /* L4: 20x15x36 -> 10x8x56 in b_d */
    ai_dwconv3x3(b_b, 15, 20, 0, 15, b_e, 0, 8, 2, M->l4_dw);
    ai_pwconv1x1(b_e, b_d, 80, M->l4_pw, AI_ACT_RELU6);

    /* L5 (residual): 10x8x56 -> P4 in b_d */
    ai_dwconv3x3(b_d, 8, 10, 0, 8, b_e, 0, 8, 1, M->l5_dw);
    ai_pwconv1x1(b_e, b_d, 80, M->l5_pw, AI_ACT_ADD_RELU);

    /* Head P4: 10x8x56 -> 10x8x12 */
    ai_pwconv1x1(b_d, b_head, 80, M->head_p4, AI_ACT_LINEAR);
    AiDetV4 *raw = g_ws_c1.fd.raw;
    int n_raw = decode_fd_v4_head(b_head, 8, 10, 16, 42, -6, raw, 0, 24);

    /* FPN: P4 (10x8x56) -> 10x8x36 in b_e -> upsample 2x (crop to 20x15) + P3 (b_b) */
    ai_pwconv1x1(b_d, b_e, 80, M->fpn_lat, AI_ACT_RELU6);
    ai_upsample2x_add_crop(b_e, 8, 10, 15, 20, 36, b_b);

    /* P3 refine -> Head P3 (20x15x12) */
    ai_dwconv3x3(b_b, 15, 20, 0, 15, b_c, 0, 15, 1, M->p3_dw);
    ai_pwconv1x1(b_c, b_b, 300, M->p3_pw, AI_ACT_RELU6);
    ai_pwconv1x1(b_b, b_head, 300, M->head_p3, AI_ACT_LINEAR);
    n_raw = decode_fd_v4_head(b_head, 15, 20, 8, 16, -6, raw, n_raw, 24);

    /* Sort by max(face_q8, head_q8) descending + NMS */
    for (int i = 0; i < n_raw; ++i) {
        int best = i;
        u16 best_s = raw[i].face_q8 > raw[i].head_q8 ? raw[i].face_q8 : raw[i].head_q8;
        for (int j = i + 1; j < n_raw; ++j) {
            u16 sj = raw[j].face_q8 > raw[j].head_q8 ? raw[j].face_q8 : raw[j].head_q8;
            if (sj > best_s) { best_s = sj; best = j; }
        }
        if (best != i) { AiDetV4 tmp = raw[i]; raw[i] = raw[best]; raw[best] = tmp; }
    }

    int n_out = 0;
    for (int i = 0; i < n_raw && n_out < max_dets; ++i) {
        int dup = 0;
        for (int k = 0; k < n_out; ++k) {
            int dx = abs_i((int)raw[i].cx - (int)out_dets[k].cx);
            int dy = abs_i((int)raw[i].cy - (int)out_dets[k].cy);
            int thr = ((int)raw[i].h + (int)out_dets[k].h) * 3 / 8;
            if (dx < thr && dy < thr) { dup = 1; break; }
        }
        if (!dup) out_dets[n_out++] = raw[i];
    }
    return n_out;
}

/* Reentrant High-Res 64x64x3 Color Eye + 360-deg Head Tracker (Human OR Cat/Dog on Core 2!) */
void ai_run_eyehead_v4(const u8 *yyuv640, int cx, int cy, int h, AiEyeHeadRes *res, AiEyeWs *ws) {
    const AiEhSet *M = (AI_PET_MODE != 0u) ? &g_eh_pet : &g_eh_human;
    int side_q4 = 0;
    crop_64x64_ycbcr(yyuv640, cx, cy, h, ws->buf_in, &side_q4);

    /* E0: 64x64x3 -> 32x32x16 in buf_a */
    ai_conv3x3_s2_in3(ws->buf_in, 64, 64, ws->buf_a, 0, 32, M->e0);

    /* E1: 32x32x16 -> 16x16x32 in buf_b */
    ai_dwconv3x3(ws->buf_a, 32, 32, 0, 32, ws->buf_c, 0, 16, 2, M->e1_dw);
    ai_pwconv1x1(ws->buf_c, ws->buf_b, 256, M->e1_pw, AI_ACT_RELU6);

    /* E2 (residual): 16x16x32 -> F16 in buf_b */
    ai_dwconv3x3(ws->buf_b, 16, 16, 0, 16, ws->buf_c, 0, 16, 1, M->e2_dw);
    ai_pwconv1x1(ws->buf_c, ws->buf_b, 256, M->e2_pw, AI_ACT_ADD_RELU);

    /* E3: 16x16x32 -> 8x8x48 in buf_d */
    ai_dwconv3x3(ws->buf_b, 16, 16, 0, 16, ws->buf_e, 0, 8, 2, M->e3_dw);
    ai_pwconv1x1(ws->buf_e, ws->buf_d, 64, M->e3_pw, AI_ACT_RELU6);

    /* E4 (residual): 8x8x48 -> F8 in buf_d */
    ai_dwconv3x3(ws->buf_d, 8, 8, 0, 8, ws->buf_e, 0, 8, 1, M->e4_dw);
    ai_pwconv1x1(ws->buf_e, ws->buf_d, 64, M->e4_pw, AI_ACT_ADD_RELU);

    /* E5: 8x8x48 -> 4x4x64 in buf_f */
    ai_dwconv3x3(ws->buf_d, 8, 8, 0, 8, ws->buf_e, 0, 4, 2, M->e5_dw);
    ai_pwconv1x1(ws->buf_e, ws->buf_f, 16, M->e5_pw, AI_ACT_RELU6);

    /* E5b (residual): 4x4x64 -> F4 in buf_f */
    ai_dwconv3x3(ws->buf_f, 4, 4, 0, 4, ws->buf_e, 0, 4, 1, M->e5b_dw);
    ai_pwconv1x1(ws->buf_e, ws->buf_f, 16, M->e5b_pw, AI_ACT_ADD_RELU);

    /* FPN: F4 (4x4x64) -> 4x4x48 -> up2x + F8 (buf_d) */
    ai_pwconv1x1(ws->buf_f, ws->buf_e, 16, M->up4to8, AI_ACT_RELU6);
    ai_upsample2x_add_crop(ws->buf_e, 4, 4, 8, 8, 48, ws->buf_d);

    /* FPN: U8 (8x8x48) -> 8x8x32 -> up2x + F16 (buf_b) */
    ai_pwconv1x1(ws->buf_d, ws->buf_e, 64, M->up8to16, AI_ACT_RELU6);
    ai_upsample2x_add_crop(ws->buf_e, 8, 8, 16, 16, 32, ws->buf_b);

    /* E6 + Head: 16x16x32 -> 16x16x12 */
    ai_dwconv3x3(ws->buf_b, 16, 16, 0, 16, ws->buf_c, 0, 16, 1, M->e6_dw);
    ai_pwconv1x1(ws->buf_c, ws->buf_b, 256, M->e6_pw, AI_ACT_RELU6);
    ai_pwconv1x1(ws->buf_b, ws->buf_head, 256, M->head, AI_ACT_LINEAR);

    /* Pick peak cell by max(face_logit, head_logit) across 16x16 grid (slight center preference) */
    int best_r = 8, best_c = 8, best_score = -10000;
    for (int r = 1; r < 15; ++r) {
        for (int c = 1; c < 15; ++c) {
            const i8 *v = ws->buf_head + (r * 16 + c) * 12;
            int sc = (int)v[0] > (int)v[1] ? (int)v[0] : (int)v[1];
            /* Tiny center tie-breaker (~0.06 logit) */
            int dist = abs_i(r - 7) + abs_i(c - 7);
            int rank = sc * 16 - dist;
            if (rank > best_score) {
                best_score = rank;
                best_r = r;
                best_c = c;
            }
        }
    }

    const i8 *v = ws->buf_head + (best_r * 16 + best_c) * 12;
    res->face_q8 = sigmoid_q8((int)v[0]);
    res->head_q8 = sigmoid_q8((int)v[1]);

    /* Decode in 64x64 Q4 space (stride=4 -> cell center = (2*idx + 1)*32) */
    int gx_q4 = (2 * best_c + 1) * 32;
    int gy_q4 = (2 * best_r + 1) * 32;
    int fcx_q4 = gx_q4 + (int)v[2] * 4;
    int fcy_q4 = gy_q4 + (int)v[3] * 4;
    int fh_q4  = (int)((exp_q8((int)v[4]) * 28u + 8u) >> 4);
    int e0x_q4 = gx_q4 + (int)v[5] * 16;
    int e0y_q4 = gy_q4 + (int)v[6] * 16;
    int e1x_q4 = gx_q4 + (int)v[7] * 16;
    int e1y_q4 = gy_q4 + (int)v[8] * 16;

    /* 人像双眼可信时沿双眼向量调整，保留斜脸方向。以输入脸高的约 37% 作软参考。 */
    if (!AI_PET_MODE && v[9] >= 0 && v[10] >= 0) {
        int dx = e0x_q4 - e1x_q4, dy = e0y_q4 - e1y_q4;
        int span = dx + (abs_i(dy) >> 1);
        int gain = span < 160 ? 1 : (span > 192 ? -1 : 0);
        int sx = gain * ((dx + 8) >> 4);
        int sy = gain * ((dy + 8) >> 4);
        e0x_q4 += sx; e1x_q4 -= sx;
        e0y_q4 += sy; e1y_q4 -= sy;
    }
    /* 人眼横纵轴分别校正 3/8 个局部采样格，仅在投回图像时舍入。 */
    int ymid = AI_PET_MODE ? 504 : 510;
    int xmid = 1008 - ymid;
    /* Map 64x64 Q4 -> 640x480 pixels: x640 = cx + ((p_q4 - 504) * side_q4) / 16384 */
    res->cx  = (i16)clamp_i(cx + (((fcx_q4 - 504) * side_q4 + 8192) >> 14), 0, 639);
    res->cy  = (i16)clamp_i(cy + (((fcy_q4 - 504) * side_q4 + 8192) >> 14), 0, 479);
    res->h   = (i16)clamp_i((fh_q4 * side_q4 + 8192) >> 14, 18, 440);
    res->e0x = (i16)clamp_i(cx + (((e0x_q4 - xmid) * side_q4 + 8192) >> 14), 0, 639);
    res->e0y = (i16)clamp_i(cy + (((e0y_q4 - ymid) * side_q4 + 8192) >> 14), 0, 479);
    res->e1x = (i16)clamp_i(cx + (((e1x_q4 - xmid) * side_q4 + 8192) >> 14), 0, 639);
    res->e1y = (i16)clamp_i(cy + (((e1y_q4 - ymid) * side_q4 + 8192) >> 14), 0, 479);
    res->vis0_q8 = sigmoid_q8((int)v[9]);
    res->vis1_q8 = sigmoid_q8((int)v[10]);
}
