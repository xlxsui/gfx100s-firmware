/* Hardware-RSZ 0.5s Postview Digital Crop for GFX100S (V1.9.3).
 *
 * Hooked at 0x022D0370 inside 0x022D0284 (Postview ready dispatcher) via a
 * single 4-byte `bl crop_postview_tramp` replacing `movw r6, #0x6c50`.
 *
 * At 0x022D0370:
 *   r4 = frame_idx (0..0x7F)
 *   r5 = recf pointer
 *   sl = &[recf + 0x638] (48-byte YUV422 Postview descriptor from ycpro_2_post), or 0
 *   r6, r7, r8, r0..r3 are dead (about to be overwritten).
 *
 * When Digital Crop is active (Full Frame, 35mm OFF, bLcdCustomGuide == 0,
 * bOsdFrame in {0=60M, 3=40M, 1=24M}), crops the center FOV of [recf + 0x638]
 * in-place using Fujifilm's own Display RSZ hardware engine (0x022A0B1C) and
 * scratch YUV buffer (resource 0x29, 1600x1200 = 3.66 MB) under canonical
 * RECFDI lock hierarchy: sem 0x06020300 -> res 0x29 -> res 0x18.
 */

typedef unsigned char u8;
typedef unsigned int  u32;

extern void sem_lock_02311fa8(u32 sem_id);
extern void sem_unlock_02311fb8(u32 sem_id);
extern void res_alloc_022937a0(u32 res_id, u32 a1, u32 a2, u32 *handle, u32 a4, u32 a5);
extern void res_free_022927c0(u32 *handle);
extern int  rsz_disp_022a0b1c(const u32 *src64, u32 *dst48, u32 tmp, u32 mode35);

static inline void copy_words(u32 *dst, const u32 *src, u32 n) {
    volatile u32 *d = dst;
    for (u32 i = 0; i < n; i++) {
        d[i] = src[i];
    }
}

__attribute__((noinline, section(".text.crop_postview_body")))
void crop_postview_body(u32 recf, u32 *desc, u32 frame_idx) {
    if (!recf || !desc) return;

    /* 1. Mode guards: must be Full Frame (35mm OFF), Guideline ON, valid 60M/40M/24M mode */
    if (*(volatile u8 *)(recf + 0x8d8u) == 4u) return;
    if (*(volatile u8 *)0x01C98445u != 0u) return;
    if (*(volatile u8 *)0x01C73747u != 0u) return; /* bLcdCustomGuide: 0 = ON */

    u32 osd = *(volatile u8 *)0x01C7373Au;         /* bOsdFrame */
    u32 scale_q10;
    if      (osd == 0u) scale_q10 = 788u;          /* GRID 9     -> 60MP (1.300x) */
    else if (osd == 3u) scale_q10 = 641u;          /* GRID 24    -> 40MP (1.596x) */
    else if (osd == 1u) scale_q10 = 498u;          /* HD FRAMING -> 24MP (2.057x) */
    else return;

    /* 2. Anti-double-crop guard: bit 0 of frame postview-sent flags at g_reccf+frame*0x1478+0xbb38 */
    if (frame_idx <= 0x7Fu) {
        u32 flg_addr = 0x038E6C50u + frame_idx * 0x1478u + 0xbb38u;
        if ((*(volatile u32 *)flg_addr & 1u) != 0u) return;
    }

    /* 3. Validate YUV422 Postview descriptor (fits safely inside res 0x29 1600x1200 scratch) */
    if ((desc[2] | desc[3]) == 0u) return;
    if ((desc[10] & 2u) == 0u) return;
    u32 sz      = desc[6];
    u32 stride  = desc[7];
    u32 w_bytes = desc[8];
    u32 h       = desc[9];
    u32 w_px    = w_bytes >> 1;
    if (w_px < 128u || w_px > 1600u || h < 128u || h > 1200u) return;
    if (stride < w_bytes || sz == 0u || sz > 0x3A9800u) return;

    u32 cw = ((w_px * scale_q10) >> 10) & ~7u;
    u32 ch = ((h    * scale_q10) >> 10) & ~3u;
    if (cw < 64u || ch < 64u || cw >= w_px || ch >= h) return;
    u32 x2 = w_px - cw;
    u32 y2 = h    - ch;

    /* 4. Acquire canonical RECFDI locks: sem 0x06020300 -> res 0x29 -> res 0x18 */
    sem_lock_02311fa8(0x06020300u);

    u32 res29[2];
    res29[0] = 0u;
    res29[1] = 0u;
    res_alloc_022937a0(0x29u, 0u, 4u, res29, 0u, 4u);
    const u32 *tmp_base = (const u32 *)res29[1];
    if (!tmp_base || (tmp_base[2] | tmp_base[3]) == 0u || tmp_base[6] < sz) {
        if (res29[0] != 0u) res_free_022927c0(res29);
        sem_unlock_02311fb8(0x06020300u);
        return;
    }

    u32 res18[2];
    res18[0] = 0u;
    res18[1] = 0u;
    res_alloc_022937a0(0x18u, 0u, 4u, res18, 0u, 4u);

    /* 5. Pass 1: Hardware RSZ center-crop & upscale desc -> tmp48 */
    u32 src64[16];
    u32 tmp48[12];
    copy_words(src64, desc, 12u);
    src64[10] |= 0x01000000u;
    src64[12]  = x2;
    src64[13]  = y2;
    src64[14]  = cw;
    src64[15]  = ch;

    copy_words(tmp48, tmp_base, 12u);
    tmp48[6]  = sz;
    tmp48[7]  = stride;
    tmp48[8]  = w_bytes;
    tmp48[9]  = h;
    tmp48[10] = desc[10];
    tmp48[11] = 0u;

    int rc = rsz_disp_022a0b1c(src64, tmp48, 0u, 0u);
    /* 0x022A0B1C / 0x022B81A0 returns 1 on hardware RSZ success, 0 on error! */
    if (rc != 0) {
        /* 6. Pass 2: Hardware RSZ 1:1 copy tmp48 -> desc (via stack dst48 so desc metadata stays untouched) */
        u32 tmp64[16];
        u32 dst48[12];
        copy_words(tmp64, tmp48, 12u);
        tmp64[10] |= 0x01000000u;
        tmp64[12]  = 0u;
        tmp64[13]  = 0u;
        tmp64[14]  = 0u;
        tmp64[15]  = 0u;
        copy_words(dst48, desc, 12u);
        rsz_disp_022a0b1c(tmp64, dst48, 0u, 0u);
    }

    /* 7. Release in exact reverse order */
    res_free_022927c0(res18);
    res_free_022927c0(res29);
    sem_unlock_02311fb8(0x06020300u);
}

/* Entry trampoline at 0x03EB8E00 (called from 0x022D0370 replacing `movw r6, #0x6c50`).
 * Preserves all caller registers except r6 (loaded with #0x6c50 as original instruction did). */
__attribute__((naked, section(".text.crop_postview_tramp")))
void crop_postview_tramp(void) {
    __asm__ volatile(
        "push   {r0, r1, r2, r3, ip, lr}\n"
        "mov    r0, r5\n"
        "mov    r1, sl\n"
        "mov    r2, r4\n"
        "bl     crop_postview_body\n"
        "pop    {r0, r1, r2, r3, ip, lr}\n"
        "movw   r6, #0x6c50\n"
        "bx     lr\n"
    );
}
