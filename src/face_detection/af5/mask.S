/* R15 缩放调用前的指令替换。r9 指向当前请求，r1 至 r3 是原有缩放器参数。 */
.syntax unified
.arm
.global af5_mask
.type af5_mask,%function
/* 只在本次定向探测启用时覆盖姿态位，恢复被替换的 movw。 */
af5_mask:
    ldr r0,=local
    ldr r0,[r0]
    cmp r0,#0
    ldrne r0,=mask
    ldrne r0,[r0]
    strbne r0,[r9,#1]
    movw r0,#0x6408
    bx lr
