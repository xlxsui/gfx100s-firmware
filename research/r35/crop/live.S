/* GFX100S 2.13, v34 + v1.9.4 + LiveCrop T7.1. A32. JPEG caches reside in stock session RAM.
 * New in T7 (Native 1:1 Cropped JPEG Output Dimensions — 60.2MP / 39.9MP / 25.4MP):
 *   - Problem solved: v1.9.4 and T1..T6 only shrank the RSZ input crop window in 0x0229F8E8,
 *     leaving output size_id=0 (L 4:3 = 11648x8736), so XP4 RSZ upscaled cropped shots back
 *     to 102MP with full 102MP file sizes.
 *   - T7 populates unused 0x0175A530 (W) & 0x0175A830 (H) rows 14/15/16 (aspect 0 = 4:3):
 *       size_id 14 -> 8960 x 6720 (60.21 MP, 1.30x, 1:1 identity RSZ)
 *       size_id 15 -> 7296 x 5472 (39.92 MP, 1.60x, 1:1 identity RSZ)
 *       size_id 16 -> 5824 x 4368 (25.44 MP, 2.00x, 1:1 identity RSZ)
 *     (Avoids size_id 13, which is the sentinel terminator in 0x012DC9DC / 0x01759C20.)
 *   - T7 hooks cover direct recf +0xd46 uses. T7.1 also handles downstream JPEG profiles:
 *       1. still_size_hook @ 0x022E9228 (replaces bl 0x012E13A0 before strb r0, [r4, #0xd46]):
 *          When stock size_id==0 (L), recf aspect==0 (4:3), recf 35mm!=4, still P/S/A/M 4:3,
 *          stock digital/forced zoom OFF, and LiveCrop Fn ON -> returns 14 / 15 / 16.
 *          M/S sizes, 35mm, non-4:3, movie, RAW-only, and Fn OFF pass through untouched.
 *       2. jpeg_buf_size_hook @ 0x022EFC50 & 0x02301064 (bl 0x012DCA44) and
 *          jpeg_buf_size_raw_hook @ 0x022F2A38 (bl 0x012DC9DC):
 *          Maps size_id 14..16 -> 0 (L) for max JPEG bitstream buffer allocation (80/64/32 MiB)
 *          so 0x01759C20 lookup never returns 0 and bitstream buffer never overflows.
 *       3. multi_buf_size_hook @ 0x022CE6D8 (replaces ldrb r3, [r4, #0xd46]):
 *          Maps size_id 14..16 -> 0 so multi-frame buffer setup never falls into 4000x3000
 *          before 0x0229DB00 sets exact WxH via get_w/get_h.
 *       4. In-place crop_rsz_t7.S @ 0x0229F8E8..0x0229F9A0 (184 B <= 192 B):
 *          Checks per-shot [r5, #0xd46] == 14/15/16 first so queued background encodes stay
 *          atomically 1:1 locked even if the user immediately presses Fn after shutter release.
 *   - 102 MP RAF (embedded preview hardcoded size_id=22) and 0.5s postview (crop_postview.c)
 *     remain 100% untouched.
 *
 * Preserves all verified T6 fixes (real-camera AF 64-bit UMULL mapping, S1 half-press lock,
 * flip_gate anti-tear, row_remap anti-garble).
 *
 * Placement: 0x03eb92e0..0x03eb9c38 (2,392 B dead original OSD painter #2 body, 0 ext refs).
 *
 * Register contracts:
 *   live_view:              AAPCS callee replacing bl 0x02377af4 at 0x023796a8 (r0=desc, r1=apply_now).
 *   box_gate:               preserves r0-r2, r4-r11, sp, lr (clobbers r3, ip, flags only).
 *   flip_gate:              AAPCS callee replacing bl 0x02518cf8 at 0x0252a32c.
 *   row_remap:              AAPCS callee replacing bl 0x0129d568 at 10 sites.
 *   zoom_rect_hook:         AAPCS callee replacing bl 0x0239a4d8 at 13 sites (r0=desc32, r1=out32).
 *   fov_ratio_hook:         AAPCS callee replacing bl 0x02386dac at 2 sites (r0=mode, r1=zoom20, r2=out8).
 *   still_size_hook:        AAPCS callee replacing bl 0x012e13a0 at 0x022e9228 (r4=recf preserved).
 *   jpeg_buf_size_hook:     AAPCS tail-call replacing bl 0x012dca44 at 0x022efc50, 0x02301064.
 *   jpeg_buf_size_raw_hook: AAPCS tail-call replacing bl 0x012dc9dc at 0x022f2a38.
 *   multi_buf_size_hook:    replaces ldrb r3, [r4, #0xd46] at 0x022ce6d8 (clobbers r3, ip, flags).
 */
.syntax unified
.arm
.section .text.live,"ax"
.global live_view, box_gate, flip_gate, row_remap, zoom_rect_hook, fov_ratio_hook
.global still_size_hook, jpeg_buf_size_hook, jpeg_buf_size_raw_hook, multi_buf_size_hook

.type live_view,%function
live_view:
    push    {r4, lr}            /* keep 8-byte SP alignment across bl stock_apply_zoom */
    bl      check_lv_eligible   /* Z=1 & ip=pos (84/136/182) iff still+Fn ON+full-FOV/AF/S1 CMOS */
    bne     .Lpass
    ldr     r3, [r0]            /* desc[0]: primary stock zoom position */
    cmp     r3, #0
    ldrbeq  r3, [r0, #0x29]     /* desc[0x29]: ext */
    cmpeq   r3, #0
    bne     .Lpass
    ldrb    r3, [r0, #0x28]     /* desc[0x28]: split flag (0 -> apply_zoom_hw ignores desc[0x14..0x27]) */
    cmp     r3, #0
    ldrne   r3, [r0, #0x14]     /* split mode: also require desc[0x14] == 0 */
    cmpne   r3, #0
    bne     .Lpass
    ldrb    r3, [r0, #0x2a]     /* desc[0x2a]: stock forced zoom has priority */
    sub     r3, r3, #0x35
    cmp     r3, #3
    bls     .Lpass
    ldrb    r3, [r0, #0xac]     /* desc[0xac]: dual-display mode */
    cmp     r3, #3
    bhs     .Lpass
    /* Copy desc[0..0x2b] (44 B; apply_zoom_hw reads only 0..0x28) to aligned stack buffer. */
    sub     sp, sp, #48
    mov     r2, #40
.Lcopy:
    ldr     r3, [r0, r2]
    str     r3, [sp, r2]
    subs    r2, r2, #4
    bpl     .Lcopy
    mov     r0, sp
    /* Two native zoom descriptors: 32 * position = width removed from 11648. */
    str     ip, [r0]
    str     ip, [r0, #0x14]
    mov     r3, #32
    str     r3, [r0, #8]
    str     r3, [r0, #0x1c]
    bl      stock_apply_zoom    /* r0=sp, r1=apply_now, SP 8B-aligned */
    add     sp, sp, #48
    pop     {r4, pc}
.Lpass:
    pop     {r4, lr}
    b       stock_apply_zoom    /* tail-call 0x02377af4 with original r0, r1 */
.size live_view, .-live_view

.type box_gate,%function
box_gate:
    push    {lr}
    bl      check_disp_active
    pop     {lr}
    bxeq    lr                  /* LiveCrop active: suppress fallback guide box */
    push    {r4-r11,lr}         /* replaced first instruction of 0x03eb8980 */
    b       stock_box_resume
.size box_gate, .-box_gate

.type flip_gate,%function
flip_gate:
    push    {lr}
    bl      check_disp_active
    pop     {lr}
    moveq   r0, #0              /* LiveCrop active: flip completed state==3 buffer */
    bxeq    lr
    b       stock_sync_mode     /* LiveCrop inactive: stock 0x02518cf8 */
.size flip_gate, .-flip_gate

.type row_remap,%function
row_remap:
    push    {r4, lr}            /* keep 8-byte SP alignment across blx 0x0129d568 */
    ldr     ip, =0x0129d568
    blx     ip                  /* r0 = EEPROM selector row for 0x027687ac */
    bl      check_cam_still
    bne     .Lrow_done
    cmp     r0, #200
    bhs     .Lrow_done
    ldr     ip, =0x027687ac
    ldrb    r3, [ip, r0, lsl #1]
    cmp     r3, #0x7e
    cmpne   r3, #0x82
    moveq   r0, #147            /* row 147 = (0x84, 0x85): 3864x966 */
    cmp     r3, #0x80
    moveq   r0, #188            /* row 188 = (0x86, 0x86): 3864x966 */
.Lrow_done:
    pop     {r4, pc}
.size row_remap, .-row_remap

.type zoom_rect_hook,%function
zoom_rect_hook:
    push    {r4, lr}            /* keep 8-byte SP alignment across bl stock_calc_zoom_rect */
    bl      check_disp_active   /* Z=1 & ip=pos (84/136/182) iff LiveCrop active; preserves r0-r2 */
    bne     .Lzr_pass
    ldr     r3, [r0, #0xc]      /* caller desc[0xc]: zoom_step (8 live; 0 in deliberate-zero refs) */
    cmp     r3, #0
    beq     .Lzr_pass           /* preserve unzoomed ref rects (0x0254edd0, 0x02490ee8) */
    ldr     r4, [r0, #4]        /* caller desc[4]: 0 or (elec_crop + distort_crop, e.g. 7) */
    umull   r3, r4, r4, r3      /* (r4:r3) = 64-bit unsigned orig_pixels = orig_pos * orig_step */
    cmp     r4, #0              /* hi32 != 0 -> C=1, Z=0 -> skip cmpeq -> bhs taken */
    cmpeq   r3, #0x500          /* lo32 >= 2048 (below 35mm 262*8=2096 & 1.30x 84*32=2688) */
    bhs     .Lzr_pass
    add     r4, r3, ip, lsl #5  /* exact 102MP pixels removed: orig_pos*orig_step + pos*32 */
    sub     sp, sp, #32         /* 8B-aligned stack copy of desc[0..0x1f] */
    mov     r2, #28
.Lzr_copy:
    ldr     r3, [r0, r2]
    str     r3, [sp, r2]
    subs    r2, r2, #4
    bpl     .Lzr_copy
    mov     r0, sp
    str     r4, [r0, #4]        /* zoom_pos = orig_pos*orig_step + pos*32 */
    mov     r3, #1
    str     r3, [r0, #0xc]      /* zoom_step = 1 (exact product, unit-independent!) */
    mov     r3, #0
    str     r3, [r0, #0x10]     /* pan_x = 0 (always centered LiveCrop) */
    str     r3, [r0, #0x14]     /* pan_y = 0 */
    bl      stock_calc_zoom_rect /* r0=sp, r1=out32, SP 8B-aligned */
    add     sp, sp, #32
    pop     {r4, pc}
.Lzr_pass:
    pop     {r4, lr}
    b       stock_calc_zoom_rect /* tail-call 0x0239a4d8 with original r0, r1 */
.size zoom_rect_hook, .-zoom_rect_hook

.type fov_ratio_hook,%function
fov_ratio_hook:
    push    {r4, lr}            /* keep 8-byte SP alignment across bl stock_calc_fov_ratio */
    bl      check_disp_active   /* Z=1 & ip=pos (84/136/182) iff LiveCrop active; preserves r0-r2 */
    bne     .Lfov_pass
    ldr     r3, [r1, #8]        /* caller zoom20[8]: zoom_step (8 live; 0 ok -> orig_pixels=0) */
    ldr     r4, [r1]            /* caller zoom20[0]: 0 or (elec_crop + distort_crop, e.g. 7) */
    umull   r3, r4, r4, r3      /* (r4:r3) = 64-bit unsigned orig_pixels = orig_pos * orig_step */
    cmp     r4, #0              /* hi32 != 0 -> C=1, Z=0 -> skip cmpeq -> bhs taken */
    cmpeq   r3, #0x500          /* lo32 >= 2048 -> never double-zoom */
    bhs     .Lfov_pass
    add     r4, r3, ip, lsl #5  /* exact 102MP pixels removed: orig_pos*orig_step + pos*32 */
    sub     sp, sp, #24         /* 8B-aligned stack copy of zoom20[0..0x13] */
    str     r4, [sp, #0]        /* zoom_pos = orig_pos*orig_step + pos*32 */
    ldr     r3, [r1, #4]        /* preserve caller zoom_sub */
    str     r3, [sp, #4]
    mov     r3, #1
    str     r3, [sp, #8]        /* zoom_step = 1 (exact product, unit-independent!) */
    mov     r3, #0
    str     r3, [sp, #12]       /* pan_x = 0 */
    str     r3, [sp, #16]       /* pan_y = 0 */
    mov     r1, sp
    bl      stock_calc_fov_ratio /* r0=cmos_mode, r1=sp, r2=out8, SP 8B-aligned */
    add     sp, sp, #24
    pop     {r4, pc}
.Lfov_pass:
    pop     {r4, lr}
    b       stock_calc_fov_ratio /* tail-call 0x02386dac with original r0, r1, r2 */
.size fov_ratio_hook, .-fov_ratio_hook

.type still_size_hook,%function
still_size_hook:
    push    {r4, lr}            /* keep 8-byte SP alignment; r4 holds recf pointer from caller */
    ldr     ip, =0x012e13a0
    blx     ip                  /* r0 = stock size_id (0=L, 1=M, 2=S, 4=35mm L, ...) */
    cmp     r0, #0              /* only override L (0); M/S/35mm/video pass through untouched */
    bne     .Lss_done
    ldrb    r3, [r4, #0x8da]    /* recf aspect must be 4:3 (0) */
    cmp     r3, #0
    bne     .Lss_done
    ldrb    r3, [r4, #0x8d8]    /* recf 35mm format must be OFF (!= 4) */
    cmp     r3, #4
    beq     .Lss_done
    bl      check_cam_still     /* still P/S/A/M + 4:3 + 35mm off (clobbers only r3, ip, flags) */
    bne     .Lss_done
    ldr     ip, =0x032bd1b8     /* display zoom state: stock digital/forced zoom has priority */
    ldr     r3, [ip, #0xc4]
    cmp     r3, #0
    ldrbeq  r3, [ip, #0x155]
    cmpeq   r3, #0
    bne     .Lss_done
    ldrb    r3, [ip, #0x154]
    sub     r3, r3, #0x35
    cmp     r3, #3
    bls     .Lss_done
    ldr     ip, =0x01c7373a     /* LiveCrop Fn switch */
    ldrb    r3, [ip, #13]       /* 0x01c73747: 0 = ON */
    cmp     r3, #0
    bne     .Lss_done
    ldrb    r3, [ip]            /* 0x01c7373a: 0=1.30x, 3=1.60x, 1=2.00x */
    cmp     r3, #0
    moveq   r0, #14             /* 8960 x 6720 (60.21 MP) */
    beq     .Lss_done
    cmp     r3, #3
    moveq   r0, #15             /* 7296 x 5472 (39.92 MP) */
    beq     .Lss_done
    cmp     r3, #1
    moveq   r0, #16             /* 5824 x 4368 (25.44 MP) */
    cmp r3,#2
    moveq r0,#17
.Lss_done:
    pop     {r4, pc}
.size still_size_hook, .-still_size_hook

.type jpeg_buf_size_hook,%function
jpeg_buf_size_hook:
    sub     r3, r0, #14
    cmp     r3, #3
    movls   r0, #0              /* size_id 14/15/16 -> L (0) max bitstream buffer cap */
    ldr     ip, =0x012dca44
    bx      ip
.size jpeg_buf_size_hook, .-jpeg_buf_size_hook

.type jpeg_buf_size_raw_hook,%function
jpeg_buf_size_raw_hook:
    sub     r3, r0, #14
    cmp     r3, #3
    movls   r0, #0              /* size_id 14/15/16 -> L (0) max bitstream buffer cap */
    ldr     ip, =0x012dc9dc
    bx      ip
.size jpeg_buf_size_raw_hook, .-jpeg_buf_size_raw_hook

.type multi_buf_size_hook,%function
multi_buf_size_hook:
    ldrb    r3, [r4, #0xd46]
    sub     ip, r3, #14
    cmp     ip, #3
    movls   r3, #0              /* treat 14/15/16 as L before 0x229db00 sets exact WxH */
    bx      lr
.size multi_buf_size_hook, .-multi_buf_size_hook

/* Internal leaf helper: Z=1 (EQ) iff still P/S/A/M + 4:3 + 35mm off.
 * Clobbers ONLY r3, ip, flags.
 */
check_cam_still:
    ldr     ip, =0x01c97eb8
    ldrb    r3, [ip]
    sub     r3, r3, #33
    cmp     r3, #3              /* P, S, A, M only */
    bxhi    lr                  /* HI guarantees Z=0 (NE) */
    ldrb    r3, [ip, #0x70]     /* 4:3 */
    cmp     r3, #0
    ldrbeq  r3, [ip, #0x58d]    /* 35mm format off */
    cmpeq   r3, #0
    bx      lr

/* Internal helper: Z=1 (EQ) and ip=pos (84/136/182) iff check_cam_still + Fn ON + CMOS mode eligible.
 * Allowed CMOS modes: 0x7a..0x8b (excl 0x81, 0x87), 0xa3..0xac (S1-lock), 0xc8..0xd0 (AF readout).
 * Preserves r0-r2, r4-r11, sp. Clobbers ONLY r3, ip, flags.
 */
check_lv_eligible:
    push    {lr}
    bl      check_cam_still
    pop     {lr}
    bxne    lr                  /* Z=0 (NE) */
    ldr     ip, =0x01c7373a
    ldrb    r3, [ip, #13]       /* same Fn switch used by JPEG (0 = ON) */
    cmp     r3, #0
    bxne    lr                  /* Z=0 (NE) */
    ldrb    r3, [ip]
    cmp r3,#2
    moveq ip,#40
    beq .Lchk_mode
    cmp     r3, #0
    moveq   ip, #84
    beq     .Lchk_mode
    cmp     r3, #3
    moveq   ip, #136
    beq     .Lchk_mode
    cmp     r3, #1
    moveq   ip, #182
    bxne    lr                  /* Z=0 (NE) */
.Lchk_mode:
    ldr     r3, =0x033cf428     /* true current hardware CMOS mode M (preserves ip=pos) */
    ldrb    r3, [r3]
    sub     r3, r3, #0x7a
    cmp     r3, #0x11           /* 0x7a..0x8b */
    bhi     .Lmode_s1
    cmp     r3, #7              /* 0x81 */
    cmpne   r3, #13             /* 0x87 */
    beq     .Lmode_no
.Lmode_yes:
    movs    r3, #0              /* Z=1 (EQ) */
    bx      lr
.Lmode_s1:
    sub     r3, r3, #0x29       /* 0xa3..0xac */
    cmp     r3, #9
    bls     .Lmode_yes
    sub     r3, r3, #0x25       /* 0xc8..0xd0 */
    cmp     r3, #8
    bls     .Lmode_yes
.Lmode_no:
    movs    r3, #1              /* Z=0 (NE) */
    bx      lr

/* Internal helper: Z=1 (EQ) and ip=pos (84/136/182) iff LiveCrop is currently active in display state.
 * Preserves r0-r2, r4-r11, sp. Clobbers ONLY r3, ip, flags.
 */
check_disp_active:
    push    {r4, lr}
    bl      check_lv_eligible   /* Z=1 & ip=pos (84/136/182) */
    bne     .Ldisp_no
    ldr     r4, =0x032bd1b8     /* use r4 (saved/restored) so ip=pos survives! */
    ldr     r3, [r4, #0xc4]
    cmp     r3, #0
    ldrbeq  r3, [r4, #0x155]
    cmpeq   r3, #0
    bne     .Ldisp_no
    ldrb    r3, [r4, #0x154]
    sub     r3, r3, #0x35       /* stock forced zoom has priority */
    cmp     r3, #3
    bls     .Ldisp_no
    ldrb    r3, [r4, #0x15f]
    cmp     r3, #3
    blo     .Ldisp_yes
.Ldisp_no:
    movs    r3, #1              /* Z=0 (NE) */
    pop     {r4, pc}
.Ldisp_yes:
    movs    r3, #0              /* Z=1 (EQ), ip=pos preserved */
    pop     {r4, pc}

.ltorg

/* Append after T7 literal pool so the original payload stays byte-identical. */
.include "jpeg_profiles.S"

.text
.section .text.live,"ax"
pv80:
    cmp r0,#2
    movweq r0,#911
    beq pv_resume
    b pv_skip
guide80:
    cmp r0,#2
    movweq r9,#911
    beq guide_resume
    b guide_skip
