/* GFX100S 2.13, LiveCrop T7.1. Both callers have run the stock JPEG
 * initializer (0x042f4a70) and hold the signed encoder quality in r4.
 * Match only main images (kind 1) and the three exact T7 width/height
 * pairs. Leave r0..r2 intact for the stock lookup on every other key.
 * Result: EQ and r3=0..2 on a hit, NE otherwise.
 */
.type crop_profile_key,%function
crop_profile_key:
    cmp     r2, #1
    bxne    lr
    cmp     r4, #2
    bxhi    lr
    movw ip,#10368
    cmp r0,ip
    movweq ip,#7776
    cmpeq r1,ip
    moveq r3,#3
    bxeq lr
    movw    ip, #8960
    cmp     r0, ip
    movweq  ip, #6720
    cmpeq   r1, ip
    moveq   r3, #0
    bxeq    lr
    movw    ip, #7296
    cmp     r0, ip
    movweq  ip, #5472
    cmpeq   r1, ip
    moveq   r3, #1
    bxeq    lr
    movw    ip, #5824
    cmp     r0, ip
    movweq  ip, #4368
    cmpeq   r1, ip
    moveq   r3, #2
    bx      lr
.size crop_profile_key, .-crop_profile_key

/* 0x042f5080: metadata reads just the EEPROM ratio pair. Use the L 4:3
 * profile (index 2) at the original quality, keeping both guards intact. */
.global jpeg_ratio_hook
.type jpeg_ratio_hook,%function
jpeg_ratio_hook:
    push    {r4, lr}
    bl      crop_profile_key
    pop     {r4, lr}
    moveq   r0, #2
    bxeq    lr
.Lstock_profile:
    ldr     pc, =0x042f49f4
.size jpeg_ratio_hook, .-jpeg_ratio_hook

/* 0x042f4e1c, inside 0x042f4de8. r7/r6=actual width/height, r9=bank
 * selector, r8/r5=output pointers. The enclosing function saves r4..r10
 * and the original return address. Rejoin its target calculation or exit.
 *
 * The initializer clears 42 rows of 4 entries per bank. It fills qualities
 * 0..2 only. Both stock readers reject quality 3 before indexing. Use the
 * fourth cells of rows 2..10 as nine independent records in writable JPEG
 * RAM, never passing quality 3 to the encoder. Stock L +0x10 is mutable
 * and cached, so sharing it with a crop would depend on shot order.
 */
.global jpeg_profile_hook
.type jpeg_profile_hook,%function
jpeg_profile_hook:
    push    {r4, lr}
    bl      crop_profile_key
    pop     {r4, lr}
    bne     .Lstock_profile

    add     r3, r3, r3, lsl #1
    add     r3, r3, r4
    lsl     r3, r3, #2
    add     r3, r3, #11         /* 4 * (2 + 3 * crop + quality) + 3 */
    add     r4, r4, #8          /* stock L ratio index: 4 * 2 + quality */

    ldr     ip, =0x03adf22c     /* secondary records, shared by both banks */
    mov     r0, #12
    mla     ip, r3, r0, ip
    str     ip, [r5]
    ldr     r0, [ip, #4]
    cmp     r0, #0
    moveq   r0, #0xa00          /* same initial value as 0x042f4c34 */
    streq   r0, [ip, #4]

    sub     r0, r9, #2
    cmp     r0, #1
    ldrls   ip, =0x03ae09f0     /* selectors 2 and 3 */
    ldrhi   ip, =0x03adfcac
    mov     r0, #20
    mla     r5, r3, r0, ip
    str     r5, [r8]
    ldr     r1, [r5, #16]
    cmp     r1, #0
    ldrne   pc, =0x042f4f8c     /* already initialized, use stock epilogue */

    mla     ip, r4, r0, ip
    ldr     r1, [ip]            /* same bank and quality, L calibration */
    str     r1, [r5]
    mov     r1, #0xa00          /* as initialized by 0x042f4ce4 / 0x042f4be0 */
    str     r1, [r5, #8]
    ldr     pc, =0x042f4eac     /* stock 64-bit ratio * actual W * H / 80 */
.size jpeg_profile_hook, .-jpeg_profile_hook
.ltorg
