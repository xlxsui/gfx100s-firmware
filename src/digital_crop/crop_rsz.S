/* In-place Still-Photo Digital Crop hook placed in dead Digital Teleconverter
 * block 0x0229F8E8..0x0229F9A8 inside recf still RSZ wrapper 0x0229F6A8.
 *
 * Entered ONLY from 0x0229F9C8 (when is_telecon==0 && r8==0 && [r5+0x8d8]!=4).
 * Preserves r4..r11, sp; scratches only r0, r1, r2, r3, ip, lr (all dead at 0x0229F80C).
 * Always returns to 0x0229F80C (RSZ config + execution).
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

    /* 2. Guard: Framing Guideline ON (bLcdCustomGuide at 0x01C7339C+0x3AB == 0) */
    movw    r0, #0x339c
    movt    r0, #0x01c7
    ldrb    r2, [r0, #0x3ab]
    cmp     r2, #0
    bne     .Ldone

    /* 3. Mode: bOsdFrame at 0x01C7339C+0x39E (0=GRID9/60M, 3=GRID24/40M, 1=HD/24M) */
    ldrb    r2, [r0, #0x39e]
    cmp     r2, #0
    beq     .Lcrop60
    cmp     r2, #3
    beq     .Lcrop40
    cmp     r2, #1
    bne     .Ldone

.Lcrop24:                           /* 24.06MP (2.0565x): 5664 x 4248 */
    movw    lr, #0x1620
    movw    r0, #0x1098
    b       .Lapply

.Lcrop60:                           /* 60.21MP (1.3000x): 8960 x 6720 */
    movw    lr, #0x2300
    movw    r0, #0x1a40
    b       .Lapply

.Lcrop40:                           /* 39.92MP (1.5965x): 7296 x 5472 */
    movw    lr, #0x1c80
    movw    r0, #0x1560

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
