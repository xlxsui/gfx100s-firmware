/*
 * GFX100S v2.13 Permanent A/B-Safe Background Task Loop in `.pro_immutable` (`pro_ota_imm.S`)
 *
 * Lives permanently inside `.pro_immutable` (0x0089F67C..0x0089F6FF, ~52 bytes).
 * ZERO cross-section Slot A/B pointers: calls `gfx_pro_ota_tick` via fixed AAPCS
 * trampoline #94 (`0x008982F0`), and when it returns `'ABCM'` (`0x4142434D`),
 * invokes `gfx_pro_ab_commit_cb` directly while ZERO stack frames reside in Slot A/B!
 *
 * Strictly ARMv7 pure integer (0 NEON, 0 VFP, 0 D16..D31, 0 *UND*).
 */

.syntax unified
.arm

.equ PRO_OTA_TRAMP_TICK_VA,  0x008982F0  /* AAPCS trampoline index 94: 0x00898000 + 94*8 */
.equ PRO_BGW_TRAMP_TICK_VA,  0x00898590  /* AAPCS trampoline index 178: 0x00898000 + 178*8 */
.equ PRO_OTA_AB_COMMIT_MAG,  0x4142434D  /* 'ABCM' */
.equ PRO_OTA_FW_DLY_TSK_VA,  0x012B7B58  /* rtos_dly_tsk(ticks_10ms) */

.section .pro_immutable, "ax", %progbits
.align 2
.global gfx_pro_ota_task_entry
.type gfx_pro_ota_task_entry, %function
gfx_pro_ota_task_entry:
    push  {r4, r5, r6, lr}
    ldr   r4, =PRO_OTA_TRAMP_TICK_VA
    ldr   r5, =PRO_OTA_AB_COMMIT_MAG
1:
    blx   r4                         /* Execute gfx_pro_ota_tick() in active Slot A or B */
    cmp   r0, r5                     /* Did tick stage an A/B hot-swap ('ABCM')? */
    bne   3f
    bl    gfx_pro_ab_commit_cb       /* Safe! Zero active stack frames in Slot A or B! */
    mov   r0, #5                     /* Standard 50 ms cadence after hot-swap commit */
    b     4f
3:
    cmp   r0, #1                     /* P3-W5: 1 = active v49 auto-burst -> 1-tick (10..20ms) poll! */
    moveq r0, #1
    movne r0, #5                     /* Default 50 ms background cadence (5 * 10 ms) */
4:
    ldr   r12, =PRO_OTA_FW_DLY_TSK_VA
    blx   r12
    b     1b

.align 2
.global gfx_pro_bg_wifi_task_entry
.type gfx_pro_bg_wifi_task_entry, %function
gfx_pro_bg_wifi_task_entry:
    push  {r4, lr}
    ldr   r4, =PRO_BGW_TRAMP_TICK_VA
2:
    blx   r4                         /* Execute gfx_pro_bg_wifi_worker_tick() in active Slot A/B */
    mov   r0, #25                    /* 250 ms cadence (25 * 10 ms); zero Slot A/B frames while sleeping */
    ldr   r12, =PRO_OTA_FW_DLY_TSK_VA
    blx   r12
    b     2b
.ltorg
