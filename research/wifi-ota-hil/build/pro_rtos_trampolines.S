/*
 * GFX100S 2.13 Live RTOS Integration & Zero-Human A/B Live-Swap Trampolines
 * (`pro_rtos_trampolines.S`, v9.1 — Real-Silicon Locked A/B ABI)
 *
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * MEMORY SECTIONS (100% real-silicon verified native FULL_RW, XN=0, WBWA, S=1):
 *   1. `.pro_trampolines`  @ 0x00898000..0x00898FFF (4096 B, immutable after boot):
 *      - 0x00898000..0x008987FF: 256 AAPCS 2-insn indirect trampolines (8 B each; Slot 0 = HIL exec)
 *      - 0x00898800..0x008988FF:  64 zero-clobber 1-insn indirect trampolines (4 B each)
 *      - 0x00898900..0x00898FF7: Fallback/passthrough stubs (ret0, ret1, nop + reserved pool)
 *      - 0x00898FF8:             g_pro_ab_active_tbl_ptr (SINGLE 32-bit atomic generation flip word!)
 *      - 0x00898FFC:             g_pro_ab_tramp_magic ('ATR1')
 *   2. `.pro_dispatch_ab`  @ 0x00899000..0x00899BFF (3072 B):
 *      - 0x00899000..0x008993FF: dispatch_A[256] (1024 B)
 *      - 0x00899400..0x008997FF: dispatch_B[256] (1024 B)
 *      - 0x00899800..0x008998FF: dispatch_zclob[64] (256 B)
 *      - 0x00899900..0x0089993F: ProAbHeader ('ABM1', 64 B)
 *   3. `.pro_icon_descs`   @ 0x00899C00..0x00899DFF (512 B):
 *      - Fixed-VA ProAbIconDesc[64] permanently targeted by ui_icon_tbl_*_desc (0x001F2E74+)
 *   4. `.pro_immutable`    @ 0x0089F000..0x0089F6FF (<= 1792 B, NEVER overwritten by host!):
 *      - Legacy unhooked tx_*_d32 stubs (symbol compat only; NEVER hook on VFPv4-D16 silicon!)
 *      - gfx_pro_cfg_f7_debug_gate (identity-preserving RAM-only 0xF7=1 USB debug gate)
 *      - gfx_pro_sync_icache_cb (self-contained 4-core DCCMVAC + ICIALLUIS + BPIALLIS)
 *      - gfx_pro_ab_commit_cb (validates staged A/B dispatch, cleans D-cache, ICIALLUIS+BPIALLIS,
 *        optionally updates icon_descs/menu_arena/zclob, atomically flips 1-word g_active_tbl_ptr)
 *      - gfx_pro_imm_patch_ro_word_cb (DACR=0xFFFFFFFF-guarded single 32-bit atomic STR for live
 *        ALL_RO hook installation, strictly blocking flash/BKUP/identity_checks/immutable spans!)
 *   5. `.text.trampolines` (in active Slot A 0x00E80000 or Slot B 0x00F80000 / legacy 0x00860000):
 *      - gfx_pro_lcdc1_commit_trampoline (2-insn LCDC1 commit wrapper)
 *
 * Strictly pure ARMv7 integer + CP15 (excluding the 4 legacy unhooked tx_*_d32 stubs):
 * ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO *UND*, ZERO div64.
 */

.syntax unified
.arm

/* Legacy cache-sync & guard telemetry constants */
.equ BORROW_OUTPUT_ADDR,      0x0354cab0
.equ PRO_SYNC_LIST_ADDR,      0x0089f900
.equ PRO_SYNC_MAGIC,          0x53594e43 /* 'SYNC' */
.equ PRO_SYNC_MAX_HOOKS,      32
.equ PRO_SYNC_HOOK_MIN,       0x00040000
.equ PRO_SYNC_HOOK_MAX,       0x0466c000 /* Full unpacked GFX100S 2.13 RAM end */
.equ PRO_GUARD_TELEM_ADDR,    0x0089f980
.equ PRO_GUARD_TELEM_MAG,     0x31444750 /* 'PGD1' */

/* Locked Real-Silicon A/B ABI constants (must match pro_ab_slots.h verbatim!) */
.equ PRO_AB_ABI_VER,          1
.equ PRO_AB_MENU_ARENA_BASE,  0x00860000
.equ PRO_AB_MENU_ARENA_SIZE,  0x00020000 /* 128 KiB: 0x00860000..0x0087FFFF (0x00880000 = 64 KiB .pro_fsim_lut_buf) */
.equ PRO_AB_MENU_ARENA_END,   0x00880000
.equ PRO_AB_COMMIT_REQ_VA,    0x00890000
.equ PRO_AB_STAGED_MENU_BASE, 0x00891000
.equ PRO_AB_STAGED_MENU_END,  0x00898000
.equ PRO_AB_STAGED_MENU_MAX,  0x00007000

.equ PRO_AB_TRAMP_BASE,       0x00898000
.equ PRO_AB_FALLBACK_RET0_VA, 0x00898900
.equ PRO_AB_ZCLOB_AB_BASE_VA, 0x00898920
.equ PRO_AB_FALLBACK_END,     0x00898ff8
.equ PRO_AB_ACTIVE_TBL_VA,    0x00898ff8
.equ PRO_AB_TRAMP_MAGIC,      0x31525441 /* 'ATR1' */

.equ PRO_AB_DISPATCH_A_VA,    0x00899000
.equ PRO_AB_DISPATCH_B_VA,    0x00899400
.equ PRO_AB_DISPATCH_ZCLOB_VA,0x00899800
.equ PRO_AB_HEADER_VA,        0x00899900
.equ PRO_AB_ICON_DESCS_VA,    0x00899c00

.equ PRO_AB_IMMUTABLE_BASE,   0x0089f000
.equ PRO_AB_IMMUTABLE_END,    0x0089f700
.equ PRO_AB_TELEM_END,        0x008a0000

.equ PRO_AB_SLOT_A_BASE,      0x00e80000
.equ PRO_AB_SLOT_B_BASE,      0x00f80000
.equ PRO_AB_SLOT_CAP_BYTES,   0x00080000 /* 512 KiB symmetric cap */

.equ PRO_AB_HEADER_MAGIC,     0x314d4241 /* 'ABM1' */
.equ PRO_AB_COMMIT_MAGIC,     0x4142434d /* 'ABCM' (byte-exact w/ live_loop.rs!) */
.equ PRO_AB_MENU_EXT_MAGIC,   0x4d454e55 /* 'MENU' (optional +0x10 menu_arena copy trailer) */
.equ PRO_RO_PATCH_MAGIC,      0x50524f57 /* 'PROW' (byte-exact w/ live_loop.rs!) */
.equ PRO_RO_OLD_GUARD_MAGIC,  0x4f4c4431 /* 'OLD1' (optional +0x0C old_word guard) */

/* Flags */
.equ PRO_AB_FLAG_FORCE_MENU,  1

/* Error codes (match pro_ab_slots.h enum verbatim) */
.equ PRO_AB_OK,               0
.equ PRO_AB_ERR_BAD_MAGIC,    1
.equ PRO_AB_ERR_BAD_SLOT,     2
.equ PRO_AB_ERR_BAD_PAYLOAD,  3
.equ PRO_AB_ERR_BAD_TARGET,   4
.equ PRO_AB_ERR_BAD_MENU_SPAN,5
.equ PRO_AB_ERR_MENU_OPEN,    6
.equ PRO_AB_ERR_BAD_RO_ADDR,  7
.equ PRO_AB_ERR_OLD_MISMATCH, 8

/* Stock addresses for safety checks */
.equ GFX_STOCK_MENU_ADDR,     0x01b08a24 /* REAL menu-open u8 boolean (NOT 0x01B07E7C MenuCtx.tbl!) */
.equ BKUP_PRI_SHAD_START,     0x01c7339c
.equ BKUP_PRI_SHAD_END,       0x01c7bfec /* Primary (0x4628) + Shadow (0x4628) */
.equ BKUP_UNDO_START,         0x0186a0a0
.equ BKUP_UNDO_END,           0x0186e6c8
.equ ID_CHK_0_START,          0x0129d2d8
.equ ID_CHK_0_END,            0x0129d2fc
.equ ID_CHK_1_START,          0x02357010
.equ ID_CHK_1_END,            0x023570c4

/* ============================================================================
 * 1. IMMUTABLE RESIDENT STUB PAGE @ 0x0089F000..0x0089F6FF (<= 1792 B!)
 *    Self-contained: ZERO cross-section symbol relocations, ZERO D16..D31!
 *    Note: gfx_pro_sync_icache_cb is pinned at EXACT 0x0089F090 (codecs.py ABI).
 * ============================================================================ */
.section .pro_immutable, "ax", %progbits

/* 1a. LEGACY UNHOOKED THREADX VFP-D32 SYMBOL PLACEHOLDERS (0x0089F000..0x0089F00F)
 *     Real Topaz XP4 Cortex-A7 silicon is VFPv4-D16 ONLY (no D16..D31). Kept as
 *     safe 1-insn `bx lr` placeholders for legacy manifest/symbol compatibility. */
.global tx_pre_save_d32
.type tx_pre_save_d32, %function
tx_pre_save_d32:
    bx    lr

.global tx_pre_rest_d32
.type tx_pre_rest_d32, %function
tx_pre_rest_d32:
    bx    lr

.global tx_irq_save_d32
.type tx_irq_save_d32, %function
tx_irq_save_d32:
    bx    lr

.global tx_irq_rest_d32
.type tx_irq_rest_d32, %function
tx_irq_rest_d32:
    bx    lr

/* 1b. IDENTITY-PRESERVING RAM-ONLY USB FF80 DEBUG GATE (hooks map_key @ 0x0129d25c) */
.global gfx_pro_cfg_f7_debug_gate
.type gfx_pro_cfg_f7_debug_gate, %function
gfx_pro_cfg_f7_debug_gate:
    cmp   r0, #0xf7
    bne   1f
    ldr   r3, =0x0129d2f0
    cmp   lr, r3
    bne   1f
    adr   r0, 2f
    sub   r0, r0, r4
    bx    lr
1:
    push  {r4, r5, r11, lr}
    ldr   pc, =0x0129d260
.align 2
2:
    .byte 1, 0, 0, 0

/* Pack hot tiny helpers into 0x0089F03C..0x0089F08F (84 B) so gfx_pro_sync_icache_cb stays at 0x0089F090! */
/* Broadcast 4-core I-cache & branch predictor invalidation (clobbers r0) */
.Limm_inv_icache_all:
    dsb   sy
    mov   r0, #0
    mcr   p15, 0, r0, c7, c1, 0      /* ICIALLUIS: invalidate I-cache on all 4 cores */
    mcr   p15, 0, r0, c7, c1, 6      /* BPIALLIS: invalidate branch predictors on all 4 cores */
    dsb   sy
    isb
    bx    lr

/* Check if r0 falls in any [lo, hi) pair in zero-terminated table r12.
 * Preserves r0; returns r1=1 if matched, 0 otherwise; clobbers r2, r12. */
.Limm_in_ranges:
1:  ldmia r12!, {r1, r2}
    cmp   r1, #0
    bxeq  lr
    cmp   r0, r1
    blo   1b
    cmp   r0, r2
    bhs   1b
    mov   r1, #1
    bx    lr

/* Copy r2 bytes (multiple of 4) from r0 -> r1 and clean dst D-cache (preserves r3-r11) */
.Limm_copy_and_clean:
    push  {r1, r2, lr}
    bl    .Limm_copy_words_raw
    pop   {r0, r1, lr}
    b     .Limm_dccmvac_range

/* Pin gfx_pro_sync_icache_cb at EXACT +0x90 = 0x0089F090 (matches hw_mcp/codecs.py fallback!) */
.org 0x90

/* 1c. 4-CORE CACHE-SYNC CALLBACK (DCCMVAC + ICIALLUIS + BPIALLIS + DSB + ISB) */
.global gfx_pro_sync_icache_cb
.type gfx_pro_sync_icache_cb, %function
gfx_pro_sync_icache_cb:
    push  {r4, r5, r6, lr}
    mov   r0, #0x00860000
    mov   r1, #0x0003f000
    bl    .Limm_dccmvac_range
    /* Also clean active A/B execution slot (0x00E80000 or 0x00F80000, 512 KiB). */
    ldr   r0, =PRO_AB_ACTIVE_TBL_VA
    ldr   r0, [r0]
    ldr   r1, =PRO_AB_DISPATCH_B_VA
    cmp   r0, r1
    movne r0, #PRO_AB_SLOT_A_BASE
    moveq r0, #PRO_AB_SLOT_B_BASE
    mov   r1, #PRO_AB_SLOT_CAP_BYTES
    bl    .Limm_dccmvac_range

    ldr   r5, =BORROW_OUTPUT_ADDR
    ldmia r5, {r0, r6}
    ldr   r1, =PRO_SYNC_MAGIC
    cmp   r0, r1
    bne   .Llegacy_hooks
    cmp   r6, #0
    beq   .Llegacy_hooks
    cmp   r6, #PRO_SYNC_MAX_HOOKS
    movhi r6, #PRO_SYNC_MAX_HOOKS
    ldr   r5, =PRO_SYNC_LIST_ADDR
.Ldyn_hook_loop:
    ldr   r0, [r5], #4
    tst   r0, #3
    bne   .Lbad_sync_addr
    sub   r1, r0, #PRO_SYNC_HOOK_MIN
    ldr   r2, =(PRO_SYNC_HOOK_MAX - PRO_SYNC_HOOK_MIN)
    cmp   r1, r2
    bhs   .Lbad_sync_addr
    bic   r0, r0, #63
    mcr   p15, 0, r0, c7, c10, 1
    b     .Ldyn_hook_next
.Lbad_sync_addr:
    bl    .Limm_log_guard_bad_sync
.Ldyn_hook_next:
    subs  r6, r6, #1
    bne   .Ldyn_hook_loop
    b     .Lflush_icache

.Llegacy_hooks:
    adr   r5, .Llegacy_hook_tbl
    mov   r6, #3
1:  ldr   r0, [r5], #4
    mcr   p15, 0, r0, c7, c10, 1
    subs  r6, r6, #1
    bne   1b

.Lflush_icache:
    bl    .Limm_inv_icache_all
    mov   r0, #0
    pop   {r4, r5, r6, pc}

.align 2
.Llegacy_hook_tbl:
    .word 0x01269440, 0x011a00c0, 0x025a7840

/* ============================================================================
 * 1e. ATOMIC A/B SLOT COMMIT CALLBACK (`gfx_pro_ab_commit_cb`)
 *     Reads ProAbCommitReq @ 0x00890000:
 *       +0x00: 'ABCM' (0x4142434D)  [+0x00..+0x0F byte-exact w/ live_loop.rs!]
 *       +0x04: target_disp_addr     (0x00899000 -> Slot A or 0x00899400 -> Slot B)
 *       +0x08: target_slot_addr     (0x00E80000 -> Slot A or 0x00F80000 -> Slot B)
 *       +0x0C: target_slot_len      (0..0x00080000; 0 allowed for fast rollback)
 *       +0x10: optional 'MENU' (0x4D454E55) + flags/src/dst/len for atomic menu_arena copy
 *              (checks *(u8*)0x01B08A24 == 0 unless PRO_AB_FLAG_FORCE_MENU set)
 *     Validates all 256 words of target_disp (sanitizing 0 -> PRO_AB_FALLBACK_RET0_VA),
 *     cleans D-cache (payload + 0x00899000..0x00899E00), broadcasts 4-core ICIALLUIS+BPIALLIS
 *     BEFORE flipping, then executes SINGLE 32-bit atomic store to 0x00898FF8.
 *     Always clears magic/menu_magic and returns r0=0 (status/aux in req+0x34 & ProAbHeader+0x38).
 * ============================================================================ */
.global gfx_pro_ab_commit_cb
.type gfx_pro_ab_commit_cb, %function
gfx_pro_ab_commit_cb:
    push  {r4-r10, lr}
    mov   r4, #PRO_AB_COMMIT_REQ_VA  /* r4 = 0x00890000 */
    ldr   r5, =PRO_AB_HEADER_VA      /* r5 = 0x00899900 (ProAbHeader*) */

    /* 1. Validate magic ('ABCM' = 0x4142434D) */
    ldr   r0, [r4, #0x00]
    ldr   r1, =PRO_AB_COMMIT_MAGIC
    cmp   r0, r1
    movne r0, #PRO_AB_ERR_BAD_MAGIC
    movne r1, #0
    bne   .Lab_fail

    /* 2. Load & validate (target_disp_addr, target_slot_addr, target_slot_len) */
    ldr   r8,  [r4, #0x04]           /* r8  = target_disp_addr */
    ldr   r7,  [r4, #0x08]           /* r7  = target_slot_addr */
    ldr   r10, [r4, #0x0c]           /* r10 = target_slot_len */

    sub   r0, r5, #0x900             /* 0x00899000 (dispatch_A) */
    cmp   r8, r0
    bne   1f
    mov   r6, #0
    mov   r2, #PRO_AB_SLOT_A_BASE
    b     2f
1:  add   r0, r0, #0x400             /* 0x00899400 (dispatch_B) */
    cmp   r8, r0
    movne r1, r8
    movne r0, #PRO_AB_ERR_BAD_SLOT
    bne   .Lab_fail
    mov   r6, #1
    mov   r2, #PRO_AB_SLOT_B_BASE
2:  cmp   r7, r2
    movne r1, r7
    movne r0, #PRO_AB_ERR_BAD_PAYLOAD
    bne   .Lab_fail
    cmp   r10, #PRO_AB_SLOT_CAP_BYTES
    movhi r1, r10
    movhi r0, #PRO_AB_ERR_BAD_PAYLOAD
    bhi   .Lab_fail

    /* 3. Optional 'MENU' trailer pre-flight (closed-menu check + span bounds) */
    mov   r9, #0                     /* r9 = 1 if menu copy active */
    ldr   r0, [r4, #0x10]
    ldr   r1, =PRO_AB_MENU_EXT_MAGIC
    cmp   r0, r1
    bne   .Lab_validate_disp
    mov   r9, #1
    ldr   r0, [r4, #0x14]            /* menu_flags */
    tst   r0, #PRO_AB_FLAG_FORCE_MENU
    bne   .Lab_check_menu_spans      /* FORCE_MENU skips open-menu check */
    ldr   r1, =GFX_STOCK_MENU_ADDR
    ldrb  r1, [r1]                   /* REAL menu-open u8 @ 0x01B08A24 */
    cmp   r1, #0
    movne r0, #PRO_AB_ERR_MENU_OPEN
    bne   .Lab_fail

.Lab_check_menu_spans:
    ldr   r0, [r4, #0x18]            /* menu_copy_src */
    ldr   r1, [r4, #0x20]            /* menu_copy_len */
    add   r2, r4, #0x1000            /* 0x00891000 */
    mov   r3, #PRO_AB_STAGED_MENU_MAX
    bl    .Limm_span_ok
    cmp   r0, #0
    beq   .Lab_bad_menu_span
    ldr   r0, [r4, #0x1c]            /* menu_copy_dst */
    ldr   r1, [r4, #0x20]            /* menu_copy_len */
    sub   r2, r4, #0x30000           /* 0x00860000 */
    mov   r3, #PRO_AB_MENU_ARENA_SIZE /* 0x20000 -> stops strictly below 0x00880000 64 KiB .pro_fsim_lut_buf! */
    bl    .Limm_span_ok
    cmp   r0, #0
    bne   .Lab_validate_disp
.Lab_bad_menu_span:
    ldr   r1, [r4, #0x18]
    mov   r0, #PRO_AB_ERR_BAD_MENU_SPAN
    b     .Lab_fail

.Lab_validate_disp:
    /* 4. Pre-flight validate all 256 words in inactive dispatch table r8 */
    mov   r0, r8
    mov   r1, #256
    mov   r2, r7
    bl    .Limm_validate_list
    cmp   r0, #0
    movne r1, r0
    movne r0, #PRO_AB_ERR_BAD_TARGET
    bne   .Lab_fail

    /* 5. Sanitize any 0 word in target dispatch[0..255] & zclob[0..63] -> 0x00898900 */
    mov   r0, r8
    mov   r1, #256
    bl    .Limm_sanitize_zero
    sub   r0, r5, #0x100             /* 0x00899800 = dispatch_zclob */
    mov   r1, #64
    bl    .Limm_sanitize_zero

    /* 6. Optional atomic menu_arena copy + D-cache clean */
    cmp   r9, #0
    addne r3, r4, #0x18
    ldmiane r3, {r0, r1, r2}
    blne  .Limm_copy_and_clean

    /* 7. Clean D-cache: payload (r7, r10) + entire 0x00899000..0x00899E00 (dispatch/zclob/hdr/icons) */
    mov   r0, r7
    mov   r1, r10
    bl    .Limm_dccmvac_range
    sub   r0, r5, #0x900             /* 0x00899000 */
    mov   r1, #0x0e00                /* 3584 B -> 0x00899E00 */
    bl    .Limm_dccmvac_range

    /* 8. Broadcast 4-core ICIALLUIS + BPIALLIS BEFORE flipping g_active_tbl_ptr! */
    bl    .Limm_inv_icache_all

    /* 9. SINGLE-CYCLE ATOMIC 32-BIT GENERATION FLIP ACROSS ALL 4 CORES! */
    dmb   sy
    sub   r0, r5, #0x900
    sub   r0, r0, #8                 /* 0x00898FF8 = PRO_AB_ACTIVE_TBL_VA */
    str   r8, [r0]
    dsb   sy
    bic   r0, r0, #63
    mcr   p15, 0, r0, c7, c10, 1
    dsb   sy
    isb

    /* 10. Update ProAbHeader @ 0x00899900 */
    str   r6, [r5, #0x08]
    ldr   r0, [r5, #0x0c]
    add   r0, r0, #1
    str   r0, [r5, #0x0c]
    str   r0, [r4, #0x3c]
    str   r8, [r5, #0x10]
    cmp   r10, #0
    beq   3f
    cmp   r6, #0
    streq r10, [r5, #0x20]
    strne r10, [r5, #0x24]
3:  ldr   r0, [r5, #0x30]
    add   r0, r0, #1
    str   r0, [r5, #0x30]
    mov   r0, #0
    mov   r1, #0

.Lab_fail:
    /* Always clear magic & optional menu_magic so stale requests cannot re-fire */
    mov   r2, #0
    str   r2, [r4, #0x00]
    str   r2, [r4, #0x10]
    add   r2, r4, #0x34
    mov   r3, #64
    bl    .Limm_finish_req
    pop   {r4-r10, pc}

/* ============================================================================
 * 1f. DACR-GUARDED ATOMIC 32-BIT RO WORD PATCHER (`gfx_pro_imm_patch_ro_word_cb`)
 *     Reads ProRoPatchReq @ 0x00890000:
 *       +0x00: 'PROW' (0x50524F57)  [+0x00..+0x0B byte-exact w/ live_loop.rs!]
 *       +0x04: addr                 (4 B aligned in 0x00040000..0x0466BFFC)
 *       +0x08: new_word             (replacement 32-bit word)
 *       +0x0C: optional 'OLD1' (0x4F4C4431) + expected_old @ +0x10
 *     Strictly rejects flash/MMIO, null, BKUP (primary/shadow/undo),
 *     identity_checks[0..1], trampoline+dispatch+header+icon_descs (0x00898000..0x00899E00),
 *     and immutable/telemetry page (0x0089F000..0x008A0000).
 *     Always clears magic/old_magic and returns r0=0 (status/err_addr/applied in req+0x14).
 * ============================================================================ */
.global gfx_pro_imm_patch_ro_word_cb
.type gfx_pro_imm_patch_ro_word_cb, %function
gfx_pro_imm_patch_ro_word_cb:
    push  {r4-r9, lr}
    mov   r4, #PRO_AB_COMMIT_REQ_VA  /* r4 = 0x00890000 */
    ldr   r5, =PRO_AB_HEADER_VA      /* r5 = 0x00899900 */

    mov   r0, #0
    str   r0, [r4, #0x1c]            /* applied = 0 */

    /* 1. Validate magic ('PROW' = 0x50524F57) */
    ldr   r0, [r4, #0x00]
    ldr   r1, =PRO_RO_PATCH_MAGIC
    cmp   r0, r1
    movne r0, #PRO_AB_ERR_BAD_MAGIC
    movne r1, #0
    bne   .Lro_fail

    /* 2. Validate target VA (4 B aligned, RAM bounds, 6-range hard deny-list) */
    ldr   r6, [r4, #0x04]            /* r6 = addr */
    ldr   r8, [r4, #0x08]            /* r8 = new_word */
    mov   r0, r6
    tst   r0, #3
    bne   .Lro_bad_addr
    sub   r1, r0, #PRO_SYNC_HOOK_MIN
    ldr   r2, =(PRO_SYNC_HOOK_MAX - PRO_SYNC_HOOK_MIN)
    cmp   r1, r2
    bhs   .Lro_bad_addr

    adr   r12, .Lro_deny_table
    bl    .Limm_in_ranges
    cmp   r1, #0
    bne   .Lro_bad_addr

    /* 3. Optional expected_old check ('OLD1' @ +0x0C) */
    ldr   r0, [r4, #0x0c]
    ldr   r1, =PRO_RO_OLD_GUARD_MAGIC
    cmp   r0, r1
    bne   1f
    ldr   r2, [r6]
    ldr   r3, [r4, #0x10]
    cmp   r2, r3
    movne r1, r6
    movne r0, #PRO_AB_ERR_OLD_MISMATCH
    bne   .Lro_fail

1:  /* 4. Execute DACR-guarded single 32-bit atomic STR (~20 ns IRQ+FIQ masked) */
    bic   r2, r6, #63
    mvn   r9, #0                     /* 0xFFFFFFFF = Manager DACR */
    mrs   r3, cpsr
    cpsid if
    mrc   p15, 0, r7, c3, c0, 0      /* Save DACR (0x55555555) */
    mcr   p15, 0, r9, c3, c0, 0      /* DACR = 0xFFFFFFFF */
    isb
    str   r8, [r6]                   /* SINGLE 32-BIT ATOMIC STORE */
    mcr   p15, 0, r2, c7, c10, 1     /* DCCMVAC: clean 64-byte line */
    dsb   sy
    mcr   p15, 0, r7, c3, c0, 0      /* Restore DACR */
    isb
    msr   cpsr_c, r3                 /* Restore IRQ+FIQ */

    /* 5. Broadcast 4-core I-cache & branch predictor invalidation */
    bl    .Limm_inv_icache_all

    /* 6. Record success in req & ProAbHeader */
    mov   r0, #1
    str   r0, [r4, #0x1c]            /* applied = 1 */
    ldr   r1, [r5, #0x34]
    add   r1, r1, #1
    str   r1, [r5, #0x34]
    mov   r0, #0
    mov   r1, #0
    b     .Lro_fail

.Lro_bad_addr:
    mov   r1, r6
    mov   r0, #PRO_AB_ERR_BAD_RO_ADDR

.Lro_fail:
    /* Always clear magic & optional old_magic so stale requests cannot re-fire */
    mov   r2, #0
    str   r2, [r4, #0x00]
    str   r2, [r4, #0x0c]
    add   r2, r4, #0x14
    mov   r3, #64
    bl    .Limm_finish_req
    pop   {r4-r9, pc}

.align 2
.Lro_deny_table:
    .word BKUP_PRI_SHAD_START, BKUP_PRI_SHAD_END
    .word BKUP_UNDO_START,     BKUP_UNDO_END
    .word ID_CHK_0_START,      ID_CHK_0_END
    .word ID_CHK_1_START,      ID_CHK_1_END
    .word PRO_AB_TRAMP_BASE,   0x00899e00            /* trampolines + dispatch_ab + header + icon_descs */
    .word PRO_AB_IMMUTABLE_BASE, PRO_AB_TELEM_END
    .word 0

/* ============================================================================
 * 1g. INTERNAL SELF-CONTAINED `.pro_immutable` HELPERS
 * ============================================================================ */

/* Self-contained `.pro_immutable` DCCMVAC loop: r0 = start, r1 = len (unsigned) */
.Limm_dccmvac_range:
    cmp   r1, #0
    bxeq  lr
    adds  r1, r0, r1
    movcs r1, #0xffffffff
    bic   r0, r0, #63
1:  cmp   r0, r1
    bhs   2f
    mcr   p15, 0, r0, c7, c10, 1
    adds  r0, r0, #64
    bcc   1b
2:  dsb   sy
    bx    lr

/* Replace any 0 word in r0[0..r1-1] with PRO_AB_FALLBACK_RET0_VA (r5 - 0x1000) */
.Limm_sanitize_zero:
    sub   r12, r5, #0x1000
1:  ldr   r2, [r0]
    cmp   r2, #0
    streq r12, [r0]
    add   r0, r0, #4
    subs  r1, r1, #1
    bne   1b
    bx    lr

/* Check [r0, r0+r1) is 4-byte aligned, non-empty, and inside [r2, r2+r3]. Returns r0=1 OK, 0 bad. */
.Limm_span_ok:
    orr   r12, r0, r1
    tst   r12, #3
    bne   1f
    cmp   r1, #0
    beq   1f
    subs  r12, r0, r2
    blo   1f                         /* reject r0 < r2 (underflow wrap!) */
    adds  r12, r12, r1
    bcs   1f                         /* reject 32-bit overflow */
    cmp   r12, r3
    movls r0, #1
    bxls  lr
1:  mov   r0, #0
    bx    lr

/* Store (status=r0, aux=r1) to [r2] & ProAbHeader+0x38, log guard fault if r0!=0,
 * clean r4 (r3 B) & r5 (64 B), return r0=0. */
.Limm_finish_req:
    push  {r3, lr}
    stmia r2, {r0, r1}
    add   r2, r5, #0x38
    stmia r2, {r0, r1}
    cmp   r0, #0
    movne r0, r1
    blne  .Limm_log_guard_bad_sync
    mov   r0, r5
    mov   r1, #64
    bl    .Limm_dccmvac_range
    mov   r0, r4
    ldr   r1, [sp]                   /* reload preserved r3 (clobbered by .Limm_log_guard_bad_sync!) */
    bl    .Limm_dccmvac_range
    mov   r0, #0
    pop   {r3, pc}

/* Raw word-copy: r0 = src, r1 = dst, r2 = byte_len (multiple of 4); advances r0, r1 */
.Limm_copy_words_raw:
    cmp   r2, #0
    bxeq  lr
1:  ldr   r12, [r0], #4
    str   r12, [r1], #4
    subs  r2, r2, #4
    bne   1b
    bx    lr

/* Validate array of r1 target VAs at r0 against target slot r2 (0 allowed -> sanitized to fallback).
 * Returns r0 = 0 on all-valid, or first offending VA on failure. */
.Limm_validate_list:
    push  {r4, r5, r6, lr}
    mov   r4, r0
    mov   r5, r1
    mov   r6, r2
1:  cmp   r5, #0
    beq   .Lvlist_ok
    ldr   r0, [r4], #4
    cmp   r0, #0
    beq   2f
    tst   r0, #3
    bne   .Lvlist_bad
    sub   r1, r0, r6
    cmp   r1, #PRO_AB_SLOT_CAP_BYTES
    blo   2f
    adr   r12, .Lab_allow_table
    bl    .Limm_in_ranges
    cmp   r1, #0
    beq   .Lvlist_bad
2:  sub   r5, r5, #1
    b     1b
.Lvlist_ok:
    mov   r0, #0
.Lvlist_bad:
    pop   {r4, r5, r6, pc}

.align 2
.Lab_allow_table:
    .word PRO_AB_FALLBACK_RET0_VA, PRO_AB_FALLBACK_END
    .word PRO_AB_IMMUTABLE_BASE,   PRO_AB_IMMUTABLE_END
    .word 0x00040000, 0x0005c000
    .word 0x01021000, 0x01800000
    .word 0x01f28000, 0x02800000
    .word 0x03bf3000, 0x0466c000
    .word 0

/* Log rejected address r0 into ProGuardTelem ('PGD1' @ 0x0089F980) via bounded SMP LDREX/STREX */
.Limm_log_guard_bad_sync:
    ldr   r2, =PRO_GUARD_TELEM_ADDR
    ldr   r3, [r2, #0]
    ldr   r1, =PRO_GUARD_TELEM_MAG
    cmp   r3, r1
    bxne  lr
    mov   r3, #4                     /* PRO_GUARD_ERR_BAD_SYNC_ADDR */
    str   r3, [r2, #0x30]
    str   r0, [r2, #0x38]
    add   r1, r2, #0x10              /* reject_total (+0x10), then bad_sync_addr (+0x20) */
1:  mov   r0, #16                    /* bounded retry: never spin forever if monitor unavailable */
2:  ldrex r3, [r1]
    add   r3, r3, #1
    strex r12, r3, [r1]
    cmp   r12, #0
    beq   3f
    subs  r0, r0, #1
    bne   2b
    ldr   r3, [r1]
    add   r3, r3, #1
    str   r3, [r1]
3:  add   r3, r2, #0x20
    cmp   r1, r3
    movne r1, r3
    bne   1b
    bx    lr

.ltorg

/* ============================================================================
 * 2. IMMUTABLE FIXED-SLOT TRAMPOLINES @ 0x00898000..0x00898FFF (EXACT 4096 B!)
 * ============================================================================ */
.section .pro_trampolines, "ax", %progbits

.global gfx_pro_tramp_aapcs_table
.global gfx_pro_tramp_hil_exec
.type gfx_pro_tramp_aapcs_table, %function
.type gfx_pro_tramp_hil_exec, %function
gfx_pro_tramp_aapcs_table:
gfx_pro_tramp_hil_exec:              /* Slot 0 = 0x00898000: permanent fixed VA for HIL exec! */
.set _aapcs_idx, 0
.rept 256
    /* PC-relative load of g_pro_ab_active_tbl_ptr @ +0xFF8 (offset 0xFF0..0x7F8 <= 4095!) */
    ldr   r12, g_pro_ab_active_tbl_ptr
    ldr   pc, [r12, #(_aapcs_idx * 4)]
    .set _aapcs_idx, _aapcs_idx + 1
.endr

/* Offset +0x800 (0x00898800..0x008988FF): 64 zero-clobber 1-insn trampolines (4 B each!)
 * Each executes `ldr pc, [pc, #0xFF8]` -> loads from (0x00898800 + j*4 + 8 + 0xFF8)
 * = 0x00899800 + j*4 = g_pro_ab_dispatch_zclob[j]! Clobbers ZERO regs & ZERO flags! */
.global gfx_pro_tramp_zclob_table
.type gfx_pro_tramp_zclob_table, %function
gfx_pro_tramp_zclob_table:
.rept 64
    ldr   pc, [pc, #0xff8]
.endr

/* Offset +0x900 (0x00898900..0x00898FF7): Safe fallback & passthrough stub pool */
.global gfx_pro_ab_fallback_ret0
.type gfx_pro_ab_fallback_ret0, %function
gfx_pro_ab_fallback_ret0:            /* +0x900 = 0x00898900 */
    mov   r0, #0
    bx    lr

.global gfx_pro_ab_fallback_ret1
.type gfx_pro_ab_fallback_ret1, %function
gfx_pro_ab_fallback_ret1:            /* +0x908 = 0x00898908 */
    mov   r0, #1
    bx    lr

.global gfx_pro_ab_fallback_nop
.type gfx_pro_ab_fallback_nop, %function
gfx_pro_ab_fallback_nop:             /* +0x910 = 0x00898910 */
    bx    lr
    nop

/* +0x918..+0x91F (8 B pad -> aligns gfx_pro_tramp_zclob_ab_table to 0x00898920) */
    bx    lr
    bx    lr

/* Offset +0x920..+0xB1F (0x00898920..0x00898B1F): 16 ATOMIC A/B ZERO-CLOBBER TRAMPOLINES (32 B each)!
 * Preserves ALL registers (r0-r12, lr, sp) AND CPSR flags (NZCV) while flipping 100% atomically
 * with g_pro_ab_active_tbl_ptr @ 0x00898FF8 via dispatch_{a,b}[240 + j] (j = 0..15)! */
.global gfx_pro_tramp_zclob_ab_table
.type gfx_pro_tramp_zclob_ab_table, %function
gfx_pro_tramp_zclob_ab_table:
.set _zclob_ab_idx, 0
.rept 16
    sub   sp, sp, #4                 /* reserve PC slot (0 flags clobbered!) */
    push  {r12}                      /* save r12 (0 flags clobbered!) */
    ldr   r12, g_pro_ab_active_tbl_ptr /* r12 = *(0x00898FF8) (0x00899000 or 0x00899400) */
    ldr   r12, [r12, #((240 + _zclob_ab_idx) * 4)] /* active Slot A or Slot B target! */
    str   r12, [sp, #4]              /* write target PC into reserved slot */
    pop   {r12, pc}                  /* restore r12 & jump (0 regs, 0 flags, 0 SP clobbered!) */
    bx    lr
    bx    lr
    .set _zclob_ab_idx, _zclob_ab_idx + 1
.endr

/* Reserve +0xB20..+0xFF7 (1240 B = 310 words, filled with bx lr) for future stubs */
.rept 310
    bx    lr
.endr

/* Offset +0xFF8 (0x00898FF8): SINGLE-CYCLE ATOMIC GENERATION FLIP POINTER! */
.global g_pro_ab_active_tbl_ptr
.type g_pro_ab_active_tbl_ptr, %object
g_pro_ab_active_tbl_ptr:
    .word PRO_AB_DISPATCH_A_VA       /* Boot default: Slot A dispatch table (0x00899000) */

/* Offset +0xFFC (0x00898FFC): Immutable trampoline sentinel ('ATR1') */
.global g_pro_ab_tramp_magic
.type g_pro_ab_tramp_magic, %object
g_pro_ab_tramp_magic:
    .word PRO_AB_TRAMP_MAGIC

/* ============================================================================
 * 3. DOUBLE-BUFFERED DISPATCH TABLES + HEADER @ 0x00899000..0x00899BFF (3072 B)
 * ============================================================================ */
.section .pro_dispatch_ab, "aw", %progbits

/* +0x000 (0x00899000..0x008993FF): Slot A dispatch table (256 x u32) */
.global g_pro_ab_dispatch_a
.type g_pro_ab_dispatch_a, %object
g_pro_ab_dispatch_a:
.rept 256
    .word PRO_AB_FALLBACK_RET0_VA
.endr

/* +0x400 (0x00899400..0x008997FF): Slot B dispatch table (256 x u32) */
.global g_pro_ab_dispatch_b
.type g_pro_ab_dispatch_b, %object
g_pro_ab_dispatch_b:
.rept 256
    .word PRO_AB_FALLBACK_RET0_VA
.endr

/* +0x800 (0x00899800..0x008998FF): Zero-clobber direct dispatch slots (64 x u32).
 * Slots 0..15 default to immutable atomic A/B zero-clobber stubs (0x00898920 + j*32),
 * which read g_pro_ab_active_tbl_ptr @ 0x00898FF8 -> dispatch_{a,b}[240 + j]! */
.global g_pro_ab_dispatch_zclob
.type g_pro_ab_dispatch_zclob, %object
g_pro_ab_dispatch_zclob:
.set _zclob_init_idx, 0
.rept 16
    .word PRO_AB_ZCLOB_AB_BASE_VA + (_zclob_init_idx * 32)
    .set _zclob_init_idx, _zclob_init_idx + 1
.endr
.rept 48
    .word PRO_AB_FALLBACK_RET0_VA
.endr

/* +0x900 (0x00899900..0x0089993F): 64-byte ProAbHeader ('ABM1') */
.global g_pro_ab_header
.type g_pro_ab_header, %object
g_pro_ab_header:
    .word PRO_AB_HEADER_MAGIC        /* +0x00: 'ABM1' */
    .word PRO_AB_ABI_VER             /* +0x04: 1 */
    .word 0                          /* +0x08: active_slot = 0 (Slot A) */
    .word 1                          /* +0x0C: generation = 1 */
    .word PRO_AB_DISPATCH_A_VA       /* +0x10: active_tbl_ptr = 0x00899000 */
    .word PRO_AB_SLOT_A_BASE         /* +0x14: 0x00E80000 */
    .word PRO_AB_SLOT_B_BASE         /* +0x18: 0x00F80000 */
    .word PRO_AB_SLOT_CAP_BYTES      /* +0x1C: 0x00080000 (512 KiB) */
    .word 0                          /* +0x20: slot_a_size */
    .word 0                          /* +0x24: slot_b_size */
    .word 0                          /* +0x28: slot_a_sha_lo */
    .word 0                          /* +0x2C: slot_b_sha_lo */
    .word 0                          /* +0x30: commit_count */
    .word 0                          /* +0x34: ro_patch_count */
    .word 0                          /* +0x38: last_err */
    .word 0                          /* +0x3C: last_err_aux */
    .space 704, 0                    /* +0x940..+0xBFF: zero-padded to 3072 B */

/* ============================================================================
 * 4. FIXED-VA ICON DESCRIPTORS @ 0x00899C00..0x00899DFF (512 B = 64 x 8 B)
 * ============================================================================ */
.section .pro_icon_descs, "aw", %progbits

.global g_pro_ab_icon_descs
.type g_pro_ab_icon_descs, %object
g_pro_ab_icon_descs:
    .space 512, 0

/* ============================================================================
 * 5. HOT-RELOADABLE APPLICATION TRAMPOLINES (Slot A / Slot B / Legacy .app)
 * ============================================================================ */
.section .text.trampolines, "ax", %progbits

/* 2-instruction trampoline: inlines 0x0005af90 (`str r1, [r0]; bx lr`) + direct tail-call! */
.global gfx_pro_lcdc1_commit_trampoline
.type gfx_pro_lcdc1_commit_trampoline, %function
gfx_pro_lcdc1_commit_trampoline:
    str   r1, [r0]
    b     gfx_pro_osd_hook_from_lcdc1
