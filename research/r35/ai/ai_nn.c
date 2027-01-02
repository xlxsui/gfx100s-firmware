#include "ai_nn.h"

#ifdef AI_HOST_C
void smlad_dot4_4oc(const i8 *act,
                    const i8 *w0, const i8 *w1,
                    const i8 *w2, const i8 *w3,
                    u32 n_chunks4, int *out4) {
    int a0 = 0, a1 = 0, a2 = 0, a3 = 0;
    u32 n = n_chunks4 * 4u;
    for (u32 i = 0; i < n; ++i) {
        int x = (int)act[i];
        a0 += x * (int)w0[i];
        a1 += x * (int)w1[i];
        a2 += x * (int)w2[i];
        a3 += x * (int)w3[i];
    }
    out4[0] = a0; out4[1] = a1; out4[2] = a2; out4[3] = a3;
}

void dwconv_acc4_asm(const i8 *sp, const i8 *wp, int *acc, u32 n_chunks4) {
    u32 n = n_chunks4 * 4u;
    for (u32 c = 0; c < n; ++c) acc[c] += (int)sp[c] * (int)wp[c];
}

void pwconv_2px_2oc_asm(const i8 *src, i8 *dst, u32 n_pix,
                        const AiLayer *ly, u32 mode) {
    int cin = (int)ly->cin, cout = (int)ly->cout;
    for (u32 p = 0; p < n_pix; ++p) {
        const i8 *sp = src + p * (u32)cin;
        i8 *dp = dst + p * (u32)cout;
        for (int oc = 0; oc < cout; ++oc) {
            const i8 *wp = ly->w + oc * cin;
            int acc = 0;
            for (int k = 0; k < cin; ++k) acc += (int)sp[k] * (int)wp[k];
            dp[oc] = ai_requant(acc, ly->bias[oc], ly->mult[oc], mode, dp[oc]);
        }
    }
}

void dwconv_9tap_row_asm(const i8 *r0_tl, int row_stride, int x_step,
                         i8 *dst, int n_x, const AiLayer *ly) {
    int ch = (int)ly->cout;
    for (int x = 0; x < n_x; ++x) {
        const i8 *base = r0_tl + x * x_step;
        i8 *dp = dst + x * ch;
        for (int c = 0; c < ch; ++c) {
            int acc = ly->bias[c];
            for (int ky = 0; ky < 3; ++ky) {
                const i8 *sr = base + ky * row_stride;
                for (int kx = 0; kx < 3; ++kx) {
                    acc += (int)sr[kx * ch + c] * (int)ly->w[(ky * 3 + kx) * ch + c];
                }
            }
            dp[c] = ai_requant(acc, 0, ly->mult[c], AI_ACT_RELU6, 0);
        }
    }
}
#endif

static inline __attribute__((always_inline)) void gather_stem3_patch(
    const i8 *src, int in_h, int in_w,
    int stride_row, int iy, int ix,
    int interior_y, i8 *patch) {
    if (interior_y && ix > 0 && ix < in_w - 1) {
        const i8 *r0 = src + (iy - 1) * stride_row + (ix - 1) * 3;
        const i8 *r1 = r0 + stride_row;
        const i8 *r2 = r1 + stride_row;
        patch[0]  = r0[0]; patch[1]  = r0[1]; patch[2]  = r0[2];
        patch[3]  = r0[3]; patch[4]  = r0[4]; patch[5]  = r0[5];
        patch[6]  = r0[6]; patch[7]  = r0[7]; patch[8]  = r0[8];
        patch[9]  = r1[0]; patch[10] = r1[1]; patch[11] = r1[2];
        patch[12] = r1[3]; patch[13] = r1[4]; patch[14] = r1[5];
        patch[15] = r1[6]; patch[16] = r1[7]; patch[17] = r1[8];
        patch[18] = r2[0]; patch[19] = r2[1]; patch[20] = r2[2];
        patch[21] = r2[3]; patch[22] = r2[4]; patch[23] = r2[5];
        patch[24] = r2[6]; patch[25] = r2[7]; patch[26] = r2[8];
        patch[27] = 0;
    } else {
        int idx = 0;
        for (int ky = -1; ky <= 1; ++ky) {
            int sy = iy + ky;
            const i8 *srow = (sy >= 0 && sy < in_h) ? (src + sy * stride_row) : 0;
            for (int kx = -1; kx <= 1; ++kx) {
                int sx = ix + kx;
                if (srow && sx >= 0 && sx < in_w) {
                    const i8 *p = srow + sx * 3;
                    patch[idx]     = p[0];
                    patch[idx + 1] = p[1];
                    patch[idx + 2] = p[2];
                } else {
                    patch[idx] = 0; patch[idx + 1] = 0; patch[idx + 2] = 0;
                }
                idx += 3;
            }
        }
        patch[27] = 0;
    }
}

void ai_conv3x3_s2_in3(const i8 *src, int in_h, int in_w,
                       i8 *dst, int oy0, int oy1,
                       const AiLayer *ly) {
    int out_w = (in_w + 1) >> 1;
    int cout = (int)ly->cout;
    int stride_row = in_w * 3;
    /* V4.6.3: 4-pixel (112 B stack) fused 2px x 2-OC SMLAD+SMMULR GEMM (saves 336 B stack on Core 1 & 3!) */
    AiLayer stem_pw = { ly->w, ly->bias, ly->mult, 28u, ly->cout };
    i8 patches[4 * 28] __attribute__((aligned(4)));

    for (int oy = oy0; oy < oy1; ++oy) {
        int iy = oy * 2;
        i8 *drow = dst + (oy - oy0) * out_w * cout;
        int interior_y = (iy > 0 && iy < in_h - 1);
        int ox = 0;
        while (ox < out_w) {
            int blk = out_w - ox;
            if (blk > 4) blk = 4;
            if (blk >= 2) {
                blk &= ~1;
                for (int b = 0; b < blk; ++b) {
                    gather_stem3_patch(src, in_h, in_w, stride_row, iy, (ox + b) * 2,
                                       interior_y, patches + b * 28);
                }
                pwconv_2px_2oc_asm(patches, drow + ox * cout, (u32)blk, &stem_pw, AI_ACT_RELU6);
                ox += blk;
            } else {
                gather_stem3_patch(src, in_h, in_w, stride_row, iy, ox * 2, interior_y, patches);
                i8 *dp = drow + ox * cout;
                for (int oc = 0; oc < cout; oc += 4) {
                    int a[4];
                    smlad_dot4_4oc(patches,
                                   ly->w + oc * 28, ly->w + (oc + 1) * 28,
                                   ly->w + (oc + 2) * 28, ly->w + (oc + 3) * 28,
                                   7u, a);
                    dp[oc]     = ai_requant(a[0], ly->bias[oc],     ly->mult[oc],     AI_ACT_RELU6, 0);
                    dp[oc + 1] = ai_requant(a[1], ly->bias[oc + 1], ly->mult[oc + 1], AI_ACT_RELU6, 0);
                    dp[oc + 2] = ai_requant(a[2], ly->bias[oc + 2], ly->mult[oc + 2], AI_ACT_RELU6, 0);
                    dp[oc + 3] = ai_requant(a[3], ly->bias[oc + 3], ly->mult[oc + 3], AI_ACT_RELU6, 0);
                }
                ++ox;
            }
        }
    }
}

static void dwconv_border_pix(const i8 *src, int src_h, int in_w, int src_y0, int full_in_h,
                              int iy, int ix, i8 *dp, const AiLayer *ly) {
    int ch = (int)ly->cout;
    u32 n4 = (u32)ch >> 2;
    const i8  *w = ly->w;
    const i32 *b = ly->bias;
    const u32 *m = ly->mult;
    int acc[64] __attribute__((aligned(4)));
    for (int c = 0; c < ch; ++c) acc[c] = b[c];
    for (int ky = -1; ky <= 1; ++ky) {
        int sy = iy + ky;
        if (sy < 0 || sy >= full_in_h) continue;
        int ly_row = sy - src_y0;
        if (ly_row < 0 || ly_row >= src_h) continue;
        const i8 *srow = src + ly_row * in_w * ch;
        for (int kx = -1; kx <= 1; ++kx) {
            int sx = ix + kx;
            if (sx < 0 || sx >= in_w) continue;
            dwconv_acc4_asm(srow + sx * ch, w + ((ky + 1) * 3 + (kx + 1)) * ch, acc, n4);
        }
    }
    for (int c = 0; c < ch; ++c) {
        dp[c] = ai_requant(acc[c], 0, m[c], AI_ACT_RELU6, 0);
    }
}

void ai_dwconv3x3(const i8 *src, int src_h, int in_w, int src_y0, int full_in_h,
                  i8 *dst, int oy0, int oy1, int stride,
                  const AiLayer *ly) {
    int out_w = (stride == 2) ? ((in_w + 1) >> 1) : in_w;
    int ch = (int)ly->cout;
    int row_stride = in_w * ch;
    int max_int_ox = (in_w >= 2) ? ((in_w - 2) / stride) : 0;
    if (max_int_ox >= out_w) max_int_ox = out_w - 1;

    for (int oy = oy0; oy < oy1; ++oy) {
        int iy = oy * stride;
        i8 *drow = dst + (oy - oy0) * out_w * ch;
        int ly_row = iy - src_y0;
        int interior_y = (iy > 0 && iy < full_in_h - 1 && ly_row >= 1 && ly_row + 1 < src_h);

        if (interior_y && max_int_ox >= 1) {
            /* ox = 0 is always left-border (ix = 0) */
            dwconv_border_pix(src, src_h, in_w, src_y0, full_in_h, iy, 0, drow, ly);
            /* Fast fused 9-tap register-resident ASM for all interior ox = 1..max_int_ox */
            const i8 *r0_tl = src + (ly_row - 1) * row_stride + (stride - 1) * ch;
            dwconv_9tap_row_asm(r0_tl, row_stride, stride * ch, drow + ch, max_int_ox, ly);
            /* Right-border tail (only when max_int_ox + 1 < out_w, e.g. stride==1) */
            for (int ox = max_int_ox + 1; ox < out_w; ++ox) {
                dwconv_border_pix(src, src_h, in_w, src_y0, full_in_h, iy, ox * stride, drow + ox * ch, ly);
            }
        } else {
            for (int ox = 0; ox < out_w; ++ox) {
                dwconv_border_pix(src, src_h, in_w, src_y0, full_in_h, iy, ox * stride, drow + ox * ch, ly);
            }
        }
    }
}

void ai_pwconv1x1(const i8 *src, i8 *dst, int n_pix, const AiLayer *ly, u32 mode) {
    int n_even = n_pix & ~1;
    if (n_even >= 2) {
        pwconv_2px_2oc_asm(src, dst, (u32)n_even, ly, mode);
    }
    if (n_pix & 1) {
        int cin  = (int)ly->cin;
        int cout = (int)ly->cout;
        u32 n4   = (u32)cin >> 2;
        const i8 *sp = src + n_even * cin;
        i8 *dp = dst + n_even * cout;
        for (int oc = 0; oc < cout; oc += 4) {
            int a[4];
            smlad_dot4_4oc(sp,
                           ly->w + oc * cin,       ly->w + (oc + 1) * cin,
                           ly->w + (oc + 2) * cin, ly->w + (oc + 3) * cin,
                           n4, a);
            dp[oc]     = ai_requant(a[0], ly->bias[oc],     ly->mult[oc],     mode, dp[oc]);
            dp[oc + 1] = ai_requant(a[1], ly->bias[oc + 1], ly->mult[oc + 1], mode, dp[oc + 1]);
            dp[oc + 2] = ai_requant(a[2], ly->bias[oc + 2], ly->mult[oc + 2], mode, dp[oc + 2]);
            dp[oc + 3] = ai_requant(a[3], ly->bias[oc + 3], ly->mult[oc + 3], mode, dp[oc + 3]);
        }
    }
}

void ai_upsample2x_add_crop(const i8 *src, int sh, int sw, int dh, int dw, int c, i8 *dst) {
    for (int y = 0; y < sh; ++y) {
        const i8 *srow = src + y * sw * c;
        int dy0 = 2 * y;
        int dy1 = dy0 + 1;
        i8 *drow0 = (dy0 < dh) ? (dst + dy0 * dw * c) : 0;
        i8 *drow1 = (dy1 < dh) ? (dst + dy1 * dw * c) : 0;
        for (int x = 0; x < sw; ++x) {
            const i8 *sp = srow + x * c;
            int dx0 = 2 * x;
            int dx1 = dx0 + 1;
            if (drow0) {
                if (dx0 < dw) {
                    i8 *d = drow0 + dx0 * c;
                    for (int k = 0; k < c; ++k) { int v = (int)d[k] + (int)sp[k]; d[k] = (i8)(v > 127 ? 127 : v); }
                }
                if (dx1 < dw) {
                    i8 *d = drow0 + dx1 * c;
                    for (int k = 0; k < c; ++k) { int v = (int)d[k] + (int)sp[k]; d[k] = (i8)(v > 127 ? 127 : v); }
                }
            }
            if (drow1) {
                if (dx0 < dw) {
                    i8 *d = drow1 + dx0 * c;
                    for (int k = 0; k < c; ++k) { int v = (int)d[k] + (int)sp[k]; d[k] = (i8)(v > 127 ? 127 : v); }
                }
                if (dx1 < dw) {
                    i8 *d = drow1 + dx1 * c;
                    for (int k = 0; k < c; ++k) { int v = (int)d[k] + (int)sp[k]; d[k] = (i8)(v > 127 ? 127 : v); }
                }
            }
        }
    }
}

/* Strip-fused 3-channel stem for 160x120x3 -> 80x60x12 -> 40x30x20.
 * Carries over the 1 overlapping L0 boundary row between strips -> ZERO redundant L0 conv!
 * Max L0 rows per strip = 11 rows -> 11 * 80 * 12 = 10,560 B (fits in 12,000 B buf_b).
 */
void ai_stem_strip_in3(const i8 *in_hwc, int in_h, int in_w,
                       i8 *out_l1, i8 *tmp_l0, i8 *tmp_dw,
                       const AiLayer *l0, const AiLayer *l1_dw, const AiLayer *l1_pw) {
    int l0_h = (in_h + 1) >> 1;
    int l0_w = (in_w + 1) >> 1;
    int l1_h = (l0_h + 1) >> 1;
    int l1_w = (l0_w + 1) >> 1;
    int c0   = (int)l0->cout;
    int c1   = (int)l1_pw->cout;
    int l0_row_bytes = l0_w * c0;
    const int STRIP = 5;
    int prev_y0 = 0, prev_y1 = 0;

    for (int oy0 = 0; oy0 < l1_h; oy0 += STRIP) {
        int oy1 = oy0 + STRIP;
        if (oy1 > l1_h) oy1 = l1_h;
        int l0_y0 = oy0 * 2 - 1;
        if (l0_y0 < 0) l0_y0 = 0;
        int l0_y1 = (oy1 - 1) * 2 + 2;
        if (l0_y1 > l0_h) l0_y1 = l0_h;

        int overlap = 0;
        if (prev_y1 > l0_y0 && l0_y0 >= prev_y0) {
            overlap = prev_y1 - l0_y0;
            /* Fast 32-bit word copy of overlapping L0 row(s) from bottom of previous strip */
            const u32 *src_w = (const u32 *)(tmp_l0 + (l0_y0 - prev_y0) * l0_row_bytes);
            u32 *dst_w = (u32 *)tmp_l0;
            int n_words = (overlap * l0_row_bytes) >> 2;
            for (int i = 0; i < n_words; ++i) dst_w[i] = src_w[i];
        }
        if (l0_y0 + overlap < l0_y1) {
            ai_conv3x3_s2_in3(in_hwc, in_h, in_w,
                              tmp_l0 + overlap * l0_row_bytes,
                              l0_y0 + overlap, l0_y1, l0);
        }
        prev_y0 = l0_y0;
        prev_y1 = l0_y1;

        ai_dwconv3x3(tmp_l0, l0_y1 - l0_y0, l0_w, l0_y0, l0_h,
                     tmp_dw, oy0, oy1, 2, l1_dw);
        ai_pwconv1x1(tmp_dw, out_l1 + oy0 * l1_w * c1,
                     (oy1 - oy0) * l1_w, l1_pw, AI_ACT_RELU6);
    }
}
