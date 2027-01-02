/* 1-Click 5-Step Adapter Digital Crop Cycler bound to "景深预览" (DOF Preview, Fn id=5):
 *   OFF (102MP) -> 80MP 去黑角 (CUSTOM, id=2) -> 60MP (GRID 9, id=0)
 *               -> 40MP (GRID 24, id=3) -> 24MP (HD FRAMING, id=1) -> OFF (102MP)
 *
 * Part 1 (.text.crop_fn_main) linked at 0x020DF2BC..0x020DF320 (100 B budget, exact 100 B).
 * Part 2 (.text.crop_fn_tail) linked at 0x020B7194..0x020B71C0 (44 B budget, 36 B used).
 * Part 3 (.text.crop_fn_allow) linked at 0x020E2E60..0x020E2E68 (8 B, always allow Fn id=5).
 */
    .syntax unified
    .arm

    .section .text.crop_fn_main, "ax"
    .global crop_fn_cycle
crop_fn_cycle:
    /* 1. Guard: if 35mm Format Mode is active ([0x01C98445] != 0), do nothing */
    movw    r3, #0x8445
    movt    r3, #0x01c9
    ldrb    r3, [r3]
    cmp     r3, #0
    bne     fn_noop_020df328

    /* 2. Check bLcdCustomGuide (0x5A1): 0 = ON, 1 = OFF */
    mov     r1, #0
    movw    r0, #0x5a1
    bl      backup_get_01021470
    cmp     r0, #0
    bne     crop_fn_on_80m          /* OFF -> ON + 80MP (CUSTOM, id=2) */

    /* 3. Currently ON -> read bOsdFrame (0x294): 2=80M, 0=60M, 3=40M, 1=24M */
    mov     r1, #0
    mov     r0, #0x294
    bl      backup_get_01021470
    cmp     r0, #1
    beq     .Lturn_off              /* 24M (1) -> OFF */
    /* Packed 2-bit transition table 0x43:
     *   r0=2 (80M) -> (0x43 >> 4) & 3 = 0 (60M)
     *   r0=0 (60M) -> (0x43 >> 0) & 3 = 3 (40M)
     *   r0=3 (40M) -> (0x43 >> 6) & 3 = 1 (24M) */
    lsl     r0, r0, #1
    mov     r1, #0x43
    lsr     r1, r1, r0
    and     r1, r1, #3
    b       crop_fn_set_frame

.Lturn_off:
    /* 4. Currently 24M -> turn OFF (bLcdCustomGuide = 1) */
    mov     r2, #0
    mov     r1, #1
    movw    r0, #0x5a1
    bl      backup_set_01021450
    b       fn_redraw_020df320

    .section .text.crop_fn_tail, "ax"
    .global crop_fn_on_80m
    .global crop_fn_set_frame
crop_fn_on_80m:
    mov     r2, #0
    mov     r1, #0                  /* bLcdCustomGuide = 0 (ON) */
    movw    r0, #0x5a1
    bl      backup_set_01021450
    mov     r1, #2                  /* bOsdFrame = 2 (80M / CUSTOM) */
crop_fn_set_frame:
    mov     r2, #0
    mov     r0, #0x294
    bl      backup_set_01021450
    b       fn_redraw_020df320

    .section .text.crop_fn_allow, "ax"
    .global crop_fn_allow
crop_fn_allow:
    mov     r4, #1
    b       can_exec_ret_020e2718
