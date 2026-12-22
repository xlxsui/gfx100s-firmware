/* 1-Click 4-Step Digital Crop Cycler bound to "景深预览" (DOF Preview, Fn id=5):
 *   OFF (102MP) -> 60MP (GRID 9) -> 40MP (GRID 24) -> 24MP (HD FRAMING) -> OFF (102MP)
 *
 * Part 1 (.text.crop_fn_main) linked at 0x020DF2BC..0x020DF320 (100 B budget, case 5 of 0x020DEBC8).
 * Part 2 (.text.crop_fn_tail) linked at 0x020B7194..0x020B71C0 (44 B budget, dead DOF helper).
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
    bne     crop_fn_on_60m          /* OFF -> ON + 60MP (GRID 9) */

    /* 3. Currently ON -> read bOsdFrame (0x294): 0=60M, 3=40M, 1=24M */
    mov     r1, #0
    mov     r0, #0x294
    bl      backup_get_01021470
    cmp     r0, #0
    moveq   r1, #3                  /* 60M -> 40M (GRID 24) */
    beq     crop_fn_set_frame
    cmp     r0, #3
    moveq   r1, #1                  /* 40M -> 24M (HD FRAMING) */
    beq     crop_fn_set_frame

    /* 4. Currently 24M (or other) -> turn OFF (bLcdCustomGuide = 1) */
    mov     r2, #0
    mov     r1, #1
    movw    r0, #0x5a1
    bl      backup_set_01021450
    b       fn_redraw_020df320

    .section .text.crop_fn_tail, "ax"
    .global crop_fn_on_60m
    .global crop_fn_set_frame
crop_fn_on_60m:
    mov     r2, #0
    mov     r1, #0                  /* bLcdCustomGuide = 0 (ON) */
    movw    r0, #0x5a1
    bl      backup_set_01021450
    mov     r1, #0                  /* bOsdFrame = 0 (60M / GRID 9) */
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
