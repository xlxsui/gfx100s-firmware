#ifndef GFX_AI_NN_V4_H
#define GFX_AI_NN_V4_H

typedef signed char        i8;
typedef unsigned char      u8;
typedef signed short       i16;
typedef unsigned short     u16;
typedef signed int         i32;
typedef unsigned int       u32;
typedef signed long long   i64;
typedef unsigned long long u64;

/* Requantization output modes (shift = 24 fixed across all layers) */
#define AI_ACT_RELU6    0u  /* clamp to [0, 127] */
#define AI_ACT_LINEAR   1u  /* clamp to [-128, 127] */
#define AI_ACT_ADD_RELU 2u  /* add existing dst byte, clamp to [0, 127] */

typedef struct {
    const i8  *w;     /* stem3: [cout][28]; dw: [9][cout]; pw: [cout][cin] */
    const i32 *bias;  /* [cout] */
    const u32 *mult;  /* [cout] Q24 fixed-point multiplier */
    u16 cin;
    u16 cout;
} AiLayer;

void pwconv_2px_2oc_asm(const i8 *src, i8 *dst, u32 n_pix,
                        const AiLayer *ly, u32 mode);

void dwconv_9tap_row_asm(const i8 *r0_tl, int row_stride, int x_step,
                         i8 *dst, int n_x, const AiLayer *ly);

void smlad_dot4_4oc(const i8 *act,
                    const i8 *w0, const i8 *w1,
                    const i8 *w2, const i8 *w3,
                    u32 n_chunks4, int *out4);

void dwconv_acc4_asm(const i8 *sp, const i8 *wp, int *acc, u32 n_chunks4);

static inline i8 ai_requant(int acc, i32 bias, u32 mult, u32 mode, i8 prev) {
#if defined(__arm__) && !defined(AI_HOST_C)
    int sum = acc + bias;
    int m8  = (int)(mult << 8);
    int v;
    __asm__("smmulr %0, %1, %2" : "=r"(v) : "r"(sum), "r"(m8));
    if (mode == AI_ACT_ADD_RELU) v += (int)prev;
    if (mode == AI_ACT_LINEAR) {
        __asm__("ssat %0, #8, %1" : "=r"(v) : "r"(v));
    } else {
        __asm__("usat %0, #7, %1" : "=r"(v) : "r"(v));
    }
    return (i8)v;
#else
    i64 sum = (i64)acc + (i64)bias;
    i64 v = (sum * (i64)mult + (1LL << 23)) >> 24;
    if (mode == AI_ACT_ADD_RELU) v += (i64)prev;
    if (mode == AI_ACT_LINEAR) {
        if (v < -128) v = -128;
        else if (v > 127) v = 127;
        return (i8)v;
    }
    if (v < 0) v = 0;
    else if (v > 127) v = 127;
    return (i8)v;
#endif
}

/* Full-color 3-channel 3x3 stride-2 stem (src is H x W x 3 YCbCr int8) */
void ai_conv3x3_s2_in3(const i8 *src, int in_h, int in_w,
                       i8 *dst, int oy0, int oy1,
                       const AiLayer *ly);

/* 3x3 depthwise conv (stride 1 or 2, cin=cout%4==0, fused 9-tap ASM accelerated) */
void ai_dwconv3x3(const i8 *src, int src_h, int in_w, int src_y0, int full_in_h,
                  i8 *dst, int oy0, int oy1, int stride,
                  const AiLayer *ly);

/* 1x1 pointwise conv (cin%4==0, cout%2==0, fused 2px x 2-OC SMLAD+SMMULR ASM) */
void ai_pwconv1x1(const i8 *src, i8 *dst, int n_pix, const AiLayer *ly, u32 mode);

/* Nearest-2x upsample + saturating add into dst[dh x dw x c] (supports odd dh like 15!) */
void ai_upsample2x_add_crop(const i8 *src, int sh, int sw, int dh, int dw, int c, i8 *dst);

/* Strip-fused 3-channel stem for 160x120x3 -> 80x60x12 -> 40x30x20 (zero redundant L0 rows!) */
void ai_stem_strip_in3(const i8 *in_hwc, int in_h, int in_w,
                       i8 *out_l1, i8 *tmp_l0, i8 *tmp_dw,
                       const AiLayer *l0, const AiLayer *l1_dw, const AiLayer *l1_pw);

#endif
