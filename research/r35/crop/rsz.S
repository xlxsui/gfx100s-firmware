/* LiveCrop T7 in-place Still-Photo Digital Crop hook at 0x0229F8E8..0x0229F9A8
 * inside recf still RSZ wrapper 0x0229F6A8 (budget: 192 B; actual: 184 B).
 *
 * Normal still entry from 0x0229F9C8 (when is_telecon==0 && r8==0 && [r5+0x8d8]!=4).
 * Preserves r4..r11, sp; scratches only r0, r1, r2, r3, ip, lr (all dead at 0x0229F80C).
 * Always returns to 0x0229F80C (RSZ config + execution).
 *
 * T7 upgrade over T6:
 *   - First checks per-shot [r5 + 0xd46] (recf->size_id == 14 / 15 / 16) set atomically
 *     at capture start by still_size_hook (0x022E9228). This guarantees 1:1 crop_w==out_w,
 *     crop_h==out_h even if the user presses Fn while the shot is queued in background!
 *   - Falls back to live Fn state (bLcdCustomGuide/bOsdFrame) for M/S (size_id != 14..16)
 *     and for standalone verify_v194.run_rsz_case unit tests where [r5 + 0xd46] == 0.
 */
    .syntax unified
    .arm
    .section .text.crop_rsz, "ax"
    .global crop_rsz_hook
crop_rsz_hook:
    /* 1. Guard: only crop full 102MP 4:3 active frame (11648 x 8736) */
    ldr     ip, [fp, #-0x2c]        /* full_w */
    ldr     r1, [fp, #-0x28]        /* full_h */
    movw    r2, #0x2d80             /* 11648 */
    cmp     ip, r2
    bne     .Ldone
    movw    r3, #0x2220             /* 8736 */
    cmp     r1, r3
    bne     .Ldone

    /* 2. T7 per-shot atomic size_id lock (L 4:3 + LiveCrop ON -> 14/15/16) */
    ldrb    r2, [r5, #0xd46]
    sub r2,r2,#14
    cmp r2,#3
    bls .Lwidth
    movw r0,#0x339c
    movt r0,#0x01c7
    ldrb r2,[r0,#0x3ab]
    cmp r2,#0
    bne .Ldone
    ldrb r2,[r0,#0x39e]
    cmp r2,#3
    bhi .Ldone
    adr r0,.Lslots
    ldrb r2,[r0,r2]
.Lwidth:
    adr r0,.Lwidths
    ldr lr,[r0,r2,lsl #2]
    sub r0,lr,lr,lsr #2
.Lapply:
    /* Exact Fujifilm Q14 centering (src_x/y are in 2x pixel units) */
    str     lr, [fp, #-0x2c]        /* crop_w */
    str     r0, [fp, #-0x28]        /* crop_h */
    ldr     r2, [fp, #-0x34]        /* src_x_2x */
    add     r2, ip, r2
    sub     r2, r2, lr              /* src_x_2x += full_w - crop_w */
    str     r2, [fp, #-0x34]
    ldr     r3, [fp, #-0x30]        /* src_y_2x */
    add     r3, r1, r3
    sub     r3, r3, r0              /* src_y_2x += full_h - crop_h */
    str     r3, [fp, #-0x30]

.Ldone:
    b       rsz_resume_0229f80c

.Lslots: .byte 0,2,3,1
.Lwidths: .word 8960,7296,5824,10368
