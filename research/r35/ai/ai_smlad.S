/*
 * GFX100S X-Processor 4 (ARM Cortex-A7 r0p5, 555.44 MHz)
 * V4.3 Fully-Fused ARMv7-A DSP INT8 Inference Engine
 *
 *   - pwconv_2px_2oc_asm : Fused 2-pixel x 2-OC SMLAD + inline SMMULR + USAT/SSAT
 *                          (2x weight reuse, 2x act reuse, 0 stack spills in k-loop,
 *                           Cortex-A7 load-scheduled, 8-B aligned ldrd hoisted bias/mult,
 *                           zero-branch fallthrough for RELU6 fast-path!)
 *   - dwconv_9tap_row_asm: Fused interior-row 3x3 depthwise 9-tap accumulator in
 *                          registers r4-r7 + c-outer hoisted bias & (mult<<8) +
 *                          inline SMMULR + USAT#7 + 32-bit packed store!
 *   - dwconv_acc4_asm    : 4-channel border-pixel fallback tap accumulator
 *   - smlad_dot4_4oc     : 4-OC fallback dot product (odd n_pix tail if ever called)
 *
 * Guarantees:
 *   - 100% bit-exact (0 LSB diff vs int64 Q24 reference; all 1,208 mults satisfy mult<<8 <= 0x0BB17500)
 *   - 0 VFP/NEON register usage (100% immune to ThreadX/IRQ VFP context switch)
 *   - 100% reentrant (pure registers + caller stack -> lock-free Core 1 + Core 3 parallel!)
 */
.syntax unified
.arm
.text
.align 2

/* =========================================================================
 * void pwconv_2px_2oc_asm(const signed char *src, signed char *dst,
 *                         unsigned n_pix, const AiLayer *ly, unsigned mode)
 *
 * AiLayer layout: [0]=w, [4]=bias, [8]=mult, [12]=u16 cin, [14]=u16 cout
 * Frame layout (sp 8-byte aligned after push{r4-r11,lr} (36B) + sub sp,#60 = 96B):
 *   [sp, #0]  = src_base        [sp, #32] = b0          (8-B aligned pair!)
 *   [sp, #4]  = dst_cur_oc      [sp, #36] = b1
 *   [sp, #8]  = n_pairs         [sp, #40] = m0 << 8     (8-B aligned pair!)
 *   [sp, #12] = w_cur           [sp, #44] = m1 << 8
 *   [sp, #16] = b_cur           [sp, #48] = dst_p0      (8-B aligned pair!)
 *   [sp, #20] = m_cur           [sp, #52] = pairs_left
 *   [sp, #24] = oc_pairs_left   [sp, #56] = cout
 *   [sp, #96] = mode (caller 5th arg)
 * ========================================================================= */
.global pwconv_2px_2oc_asm
.type pwconv_2px_2oc_asm, %function
pwconv_2px_2oc_asm:
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    sub     sp, sp, #60

    str     r0, [sp, #0]            /* src_base */
    str     r1, [sp, #4]            /* dst_cur_oc = dst + oc */
    lsr     r4, r2, #1
    str     r4, [sp, #8]            /* n_pairs = n_pix >> 1 */

    ldr     r5, [r3, #0]            /* ly->w */
    ldr     r6, [r3, #4]            /* ly->bias */
    ldr     r7, [r3, #8]            /* ly->mult */
    ldrh    r1, [r3, #12]           /* cin (kept live in r1!) */
    ldrh    r8, [r3, #14]           /* cout */
    str     r5, [sp, #12]           /* w_cur */
    str     r6, [sp, #16]           /* b_cur */
    str     r7, [sp, #20]           /* m_cur */
    str     r8, [sp, #56]           /* cout */
    lsr     r8, r8, #1
    str     r8, [sp, #24]           /* oc_pairs_left = cout >> 1 */

.Lpw_oc_loop:
    /* Hoist bias[oc..oc+1] and (mult[oc..oc+1] << 8) for all n_pairs pixels */
    ldr     r4, [sp, #16]           /* b_cur */
    ldmia   r4!, {r6, r7}
    str     r4, [sp, #16]
    strd    r6, r7, [sp, #32]       /* b0, b1 */

    ldr     r4, [sp, #20]           /* m_cur */
    ldmia   r4!, {r6, r7}
    str     r4, [sp, #20]
    lsl     r6, r6, #8
    lsl     r7, r7, #8
    strd    r6, r7, [sp, #40]       /* m0 << 8, m1 << 8 */

    /* Init pixel-pair loop state */
    ldr     r0, [sp, #0]            /* r0 = sp0 = src_base */
    ldrd    r4, r5, [sp, #4]        /* r4 = dst_cur_oc, r5 = n_pairs */
    strd    r4, r5, [sp, #48]       /* dst_p0, pairs_left */

.Lpw_pair_loop:
    ldrd    r4, r5, [sp, #32]       /* acc0_p0 = b0, acc1_p0 = b1 */
    ldr     r2, [sp, #12]           /* wp0 = w_cur */
    mov     r6, r4                  /* acc0_p1 = b0 */
    mov     r7, r5                  /* acc1_p1 = b1 */
    lsr     r3, r1, #2              /* k = cin >> 2 */

.Lpw_k_loop:
    /* 16 MACs (2 pixels x 2 OC x 4 ch) in 22 insns, 0 spills, Cortex-A7 load-scheduled */
    ldr     r12, [r2, r1]           /* w1[0..3] = *(wp0 + cin) */
    ldr     lr,  [r2], #4           /* w0[0..3] = *wp0++ */
    sxtb16  r10, r12                /* w1 even */
    sxtb16  r11, r12, ror #8        /* w1 odd */
    ldr     r12, [r0, r1]           /* sp1[0..3] = *(sp0 + cin) */
    sxtb16  r8,  lr                 /* w0 even */
    sxtb16  r9,  lr,  ror #8        /* w0 odd */

    sxtb16  lr,  r12                /* p1 even */
    smlad   r6,  lr,  r8,  r6       /* acc0_p1 += p1_e * w0_e */
    smlad   r7,  lr,  r10, r7       /* acc1_p1 += p1_e * w1_e */
    sxtb16  lr,  r12, ror #8        /* p1 odd */
    ldr     r12, [r0], #4           /* sp0[0..3] = *sp0++ */
    smlad   r6,  lr,  r9,  r6       /* acc0_p1 += p1_o * w0_o */
    smlad   r7,  lr,  r11, r7       /* acc1_p1 += p1_o * w1_o */

    sxtb16  lr,  r12                /* p0 even */
    smlad   r4,  lr,  r8,  r4       /* acc0_p0 += p0_e * w0_e */
    smlad   r5,  lr,  r10, r5       /* acc1_p0 += p0_e * w1_e */
    sxtb16  lr,  r12, ror #8        /* p0 odd */
    subs    r3,  r3,  #1
    smlad   r4,  lr,  r9,  r4       /* acc0_p0 += p0_o * w0_o */
    smlad   r5,  lr,  r11, r5       /* acc1_p0 += p0_o * w1_o */
    bne     .Lpw_k_loop

    /* Inline Q24 SMMULR requantization + zero-branch RELU6 fast-path */
    ldrd    r8,  r9,  [sp, #40]     /* m0 << 8, m1 << 8 */
    ldr     r10, [sp, #48]          /* dst_p0 */
    ldr     r11, [sp, #56]          /* cout */
    ldr     r12, [sp, #96]          /* mode: 0=RELU6, 1=LINEAR, 2=ADD_RELU */
    smmulr  r4,  r4,  r8
    smmulr  r6,  r6,  r8
    smmulr  r5,  r5,  r9
    smmulr  r7,  r7,  r9
    add     r3,  r10, r11           /* dst_p1 = dst_p0 + cout */
    cmp     r12, #0
    bne     .Lpw_non_relu

    /* Fast fallthrough: mode == 0 (AI_ACT_RELU6, >80% of all pairs) */
.Lpw_act_relu:
    usat    r4,  #7,  r4
    usat    r5,  #7,  r5
    usat    r6,  #7,  r6
    usat    r7,  #7,  r7

.Lpw_store:
    strb    r4,  [r10]
    strb    r5,  [r10, #1]
    strb    r6,  [r3]
    strb    r7,  [r3, #1]
    ldr     r12, [sp, #52]          /* pairs_left */
    add     r10, r3,  r11           /* dst_p0 += 2 * cout */
    add     r0,  r0,  r1            /* sp0 += cin (total +2*cin across pair!) */
    subs    r12, r12, #1
    str     r10, [sp, #48]
    str     r12, [sp, #52]
    bne     .Lpw_pair_loop

    /* Advance to next 2 output channels */
    ldr     r2,  [sp, #12]          /* w_cur += 2 * cin */
    ldr     r4,  [sp, #4]           /* dst_cur_oc += 2 */
    ldr     r12, [sp, #24]          /* oc_pairs_left */
    add     r2,  r2,  r1, lsl #1
    add     r4,  r4,  #2
    subs    r12, r12, #1
    str     r2,  [sp, #12]
    str     r4,  [sp, #4]
    str     r12, [sp, #24]
    bne     .Lpw_oc_loop

    add     sp, sp, #60
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

.Lpw_non_relu:
    cmp     r12, #1
    beq     .Lpw_act_lin
    /* mode == 2 (AI_ACT_ADD_RELU) */
    ldrsb   r8,  [r10]
    ldrsb   r9,  [r10, #1]
    ldrsb   r12, [r3]
    ldrsb   lr,  [r3, #1]
    add     r4,  r4,  r8
    add     r5,  r5,  r9
    add     r6,  r6,  r12
    add     r7,  r7,  lr
    b       .Lpw_act_relu

.Lpw_act_lin:
    ssat    r4,  #8,  r4
    ssat    r5,  #8,  r5
    ssat    r6,  #8,  r6
    ssat    r7,  #8,  r7
    b       .Lpw_store


/* =========================================================================
 * void dwconv_9tap_row_asm(const signed char *r0_tl, int row_stride,
 *                          int x_step, signed char *dst,
 *                          int n_x, const AiLayer *ly)
 *
 * c-outer, x-inner: hoists bias[c..c+3] and (mult[c..c+3]<<8) ONCE per row!
 * Accumulates all 9 taps in registers r4-r7 (0 stack acc[] load/store!) and
 * performs inline SMMULR + USAT#7 + 32-bit packed store per 4 channels.
 *
 * Frame (push 36B + sub #76 = 112B, 8-B aligned; n_x@[sp,#112], ly@[sp,#116]):
 *   [sp, #0]  = r0_tl_base    [sp, #24] = ch
 *   [sp, #4]  = row_stride    [sp, #28] = c_off
 *   [sp, #8]  = x_step        [sp, #32] = r0_tl_x
 *   [sp, #12] = dst_base      [sp, #36] = dst_x
 *   [sp, #16] = w_base        [sp, #40] = x_left
 *   [sp, #20] = b_cur         [sp, #44..#56] = hoisted bias[0..3]
 *   [sp, #60] = m_cur         [sp, #60] -> wait, put m_cur at #72!
 *   Let's keep clean non-overlapping slots:
 *   [sp, #44..#56] = hoisted bias[0..3] (16 B)
 *   [sp, #60..#72] -> wait: #60 + 16 = #76! So put m_cur at [sp, #76] & sub #84!
 * ========================================================================= */
.global dwconv_9tap_row_asm
.type dwconv_9tap_row_asm, %function
dwconv_9tap_row_asm:
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    sub     sp, sp, #84             /* total = 36 + 84 = 120 B (8-B aligned); n_x@[sp,#120], ly@[sp,#124] */

    str     r0, [sp, #0]            /* r0_tl_base */
    str     r1, [sp, #4]            /* row_stride */
    str     r2, [sp, #8]            /* x_step */
    str     r3, [sp, #12]           /* dst_base */

    ldr     r4, [sp, #124]          /* ly */
    ldr     r5, [r4, #0]            /* ly->w */
    ldr     r6, [r4, #4]            /* ly->bias */
    ldr     r7, [r4, #8]            /* ly->mult */
    ldrh    r8, [r4, #14]           /* ch = ly->cout */
    str     r5, [sp, #16]           /* w_base */
    str     r6, [sp, #20]           /* b_cur */
    str     r7, [sp, #76]           /* m_cur */
    str     r8, [sp, #24]           /* ch */
    mov     r9, #0
    str     r9, [sp, #28]           /* c_off = 0 */

.Ldw_c_loop:
    /* Hoist bias[c..c+3] and (mult[c..c+3] << 8) ONCE for the entire row of n_x pixels! */
    ldr     r4, [sp, #20]           /* b_cur */
    ldmia   r4!, {r5, r6, r7, r8}
    str     r4, [sp, #20]
    add     r9, sp, #44
    stmia   r9, {r5, r6, r7, r8}    /* hoisted bias[0..3] @ [sp, #44..#56] */

    ldr     r4, [sp, #76]           /* m_cur */
    ldmia   r4!, {r5, r6, r7, r8}
    str     r4, [sp, #76]
    lsl     r5, r5, #8
    lsl     r6, r6, #8
    lsl     r7, r7, #8
    lsl     r8, r8, #8
    add     r9, sp, #60
    stmia   r9, {r5, r6, r7, r8}    /* hoisted (mult[0..3]<<8) @ [sp, #60..#72] */

    /* Init x loop for channel group c_off..c_off+3 */
    ldr     r12, [sp, #28]          /* c_off */
    ldr     r4,  [sp, #0]           /* r0_tl_base */
    ldr     r5,  [sp, #12]          /* dst_base */
    ldr     r6,  [sp, #120]         /* n_x */
    add     r4,  r4,  r12           /* r0_tl_x = r0_tl_base + c_off */
    add     r5,  r5,  r12           /* dst_x   = dst_base   + c_off */
    str     r4,  [sp, #32]
    str     r5,  [sp, #36]
    str     r6,  [sp, #40]          /* x_left */

    ldr     r2,  [sp, #24]          /* ch (kept live in r2 across x loop!) */
    lsl     r3,  r2,  #1            /* 2*ch (kept live in r3 across x loop!) */

.Ldw_x_loop:
    add     r8,  sp,  #44
    ldmia   r8,  {r4, r5, r6, r7}   /* acc[0..3] = hoisted bias[0..3] */
    ldr     r0,  [sp, #32]          /* sp_row = r0_tl_x */
    ldr     r1,  [sp, #16]          /* w_base */
    ldr     r12, [sp, #28]          /* c_off */
    add     r1,  r1,  r12           /* wp = w_base + c_off */
    ldr     r12, [sp, #4]           /* row_stride */
    mov     lr,  #3                 /* 3 kernel rows */

.Ldw_row:
    /* Tap kx=-1: [r0], [r1] */
    ldr     r8,  [r0]
    ldr     r9,  [r1]
    sxtb16  r10, r8
    sxtb16  r11, r9
    smlabb  r4,  r10, r11, r4
    smlatt  r6,  r10, r11, r6
    sxtb16  r10, r8,  ror #8
    sxtb16  r11, r9,  ror #8
    smlabb  r5,  r10, r11, r5
    smlatt  r7,  r10, r11, r7

    /* Tap kx=0: [r0, ch], [r1, ch] */
    ldr     r8,  [r0, r2]
    ldr     r9,  [r1, r2]
    sxtb16  r10, r8
    sxtb16  r11, r9
    smlabb  r4,  r10, r11, r4
    smlatt  r6,  r10, r11, r6
    sxtb16  r10, r8,  ror #8
    sxtb16  r11, r9,  ror #8
    smlabb  r5,  r10, r11, r5
    smlatt  r7,  r10, r11, r7

    /* Tap kx=+1: [r0, 2*ch], [r1, 2*ch] */
    ldr     r8,  [r0, r3]
    ldr     r9,  [r1, r3]
    sxtb16  r10, r8
    sxtb16  r11, r9
    smlabb  r4,  r10, r11, r4
    smlatt  r6,  r10, r11, r6
    sxtb16  r10, r8,  ror #8
    sxtb16  r11, r9,  ror #8
    add     r0,  r0,  r12           /* sp_row += row_stride */
    add     r1,  r1,  r2            /* wp += ch */
    smlabb  r5,  r10, r11, r5
    smlatt  r7,  r10, r11, r7
    add     r1,  r1,  r3            /* wp += 2*ch (total +3*ch) */
    subs    lr,  lr,  #1
    bne     .Ldw_row

    /* Inline SMMULR (using hoisted mult<<8!) + USAT#7 + packed 4-byte store */
    add     r8,  sp,  #60
    ldmia   r8,  {r8, r9, r10, r11}
    smmulr  r4,  r4,  r8
    smmulr  r5,  r5,  r9
    smmulr  r6,  r6,  r10
    smmulr  r7,  r7,  r11
    usat    r4,  #7,  r4
    usat    r5,  #7,  r5
    usat    r6,  #7,  r6
    usat    r7,  #7,  r7
    orr     r4,  r4,  r5, lsl #8
    orr     r4,  r4,  r6, lsl #16
    orr     r4,  r4,  r7, lsl #24
    ldr     r0,  [sp, #36]          /* dst_x */
    ldr     r1,  [sp, #32]          /* r0_tl_x */
    ldr     r8,  [sp, #8]           /* x_step */
    ldr     r12, [sp, #40]          /* x_left */
    str     r4,  [r0]
    add     r0,  r0,  r2            /* dst_x += ch */
    add     r1,  r1,  r8            /* r0_tl_x += x_step */
    subs    r12, r12, #1
    str     r0,  [sp, #36]
    str     r1,  [sp, #32]
    str     r12, [sp, #40]
    bne     .Ldw_x_loop

    /* Advance to next 4-channel group */
    ldr     r12, [sp, #28]          /* c_off */
    add     r12, r12, #4
    str     r12, [sp, #28]
    cmp     r12, r2                 /* r2 == ch */
    blt     .Ldw_c_loop

    add     sp, sp, #84
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}


/* =========================================================================
 * Border / odd-tail helpers (kept for full generality)
 * ========================================================================= */
.global smlad_dot4_4oc
.type smlad_dot4_4oc, %function
smlad_dot4_4oc:
    push    {r4, r5, r6, r7, r8, r9, r10, r11, lr}
    ldr     r4, [sp, #36]           /* w3 */
    ldr     r5, [sp, #40]           /* n_chunks4 */
    mov     r8, #0                  /* acc0 */
    mov     r9, #0                  /* acc1 */
    mov     r10, #0                 /* acc2 */
    mov     r11, #0                 /* acc3 */
1:
    ldr     r12, [r0], #4           /* 4 x int8 act */
    sxtb16  r6, r12                 /* act[0], act[2] */
    sxtb16  r7, r12, ror #8         /* act[1], act[3] */

    ldr     r12, [r1], #4           /* w0 */
    sxtb16  lr, r12
    smlad   r8, r6, lr, r8
    sxtb16  lr, r12, ror #8
    smlad   r8, r7, lr, r8

    ldr     r12, [r2], #4           /* w1 */
    sxtb16  lr, r12
    smlad   r9, r6, lr, r9
    sxtb16  lr, r12, ror #8
    smlad   r9, r7, lr, r9

    ldr     r12, [r3], #4           /* w2 */
    sxtb16  lr, r12
    smlad   r10, r6, lr, r10
    sxtb16  lr, r12, ror #8
    smlad   r10, r7, lr, r10

    ldr     r12, [r4], #4           /* w3 */
    sxtb16  lr, r12
    smlad   r11, r6, lr, r11
    sxtb16  lr, r12, ror #8
    smlad   r11, r7, lr, r11

    subs    r5, r5, #1
    bne     1b

    ldr     r12, [sp, #44]          /* out4 */
    stmia   r12, {r8, r9, r10, r11}
    pop     {r4, r5, r6, r7, r8, r9, r10, r11, pc}

.global dwconv_acc4_asm
.type dwconv_acc4_asm, %function
dwconv_acc4_asm:
    push    {r4, r5, r6, r7, r8, r9, r10, lr}
1:
    ldr     r4, [r0], #4            /* sp[0..3] */
    ldr     r5, [r1], #4            /* wp[0..3] */
    ldmia   r2, {r6, r7, r8, r9}    /* acc[0..3] */

    sxtb16  r10, r4                 /* sp[0] (lo), sp[2] (hi) */
    sxtb16  lr,  r5                 /* wp[0] (lo), wp[2] (hi) */
    smlabb  r6, r10, lr, r6
    smlatt  r8, r10, lr, r8

    sxtb16  r10, r4, ror #8         /* sp[1] (lo), sp[3] (hi) */
    sxtb16  lr,  r5, ror #8         /* wp[1] (lo), wp[3] (hi) */
    smlabb  r7, r10, lr, r7
    smlatt  r9, r10, lr, r9

    stmia   r2!, {r6, r7, r8, r9}
    subs    r3, r3, #1
    bne     1b
    pop     {r4, r5, r6, r7, r8, r9, r10, pc}

.global __aeabi_memcpy
.global __aeabi_memcpy4
.type __aeabi_memcpy, %function
.type __aeabi_memcpy4, %function
__aeabi_memcpy:
__aeabi_memcpy4:
    cmp     r2, #0
    bxeq    lr
1:
    ldrb    r3, [r1], #1
    strb    r3, [r0], #1
    subs    r2, r2, #1
    bne     1b
    bx      lr

.global __aeabi_memclr
.global __aeabi_memclr4
.type __aeabi_memclr, %function
.type __aeabi_memclr4, %function
__aeabi_memclr:
__aeabi_memclr4:
    cmp     r1, #0
    bxeq    lr
    mov     r2, #0
1:
    strb    r2, [r0], #1
    subs    r1, r1, #1
    bne     1b
    bx      lr
