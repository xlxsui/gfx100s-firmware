/*
 * GFX100S 2.13 Real-Hardware Boot / Shutdown / Crash Diagnostic Logger
 *
 * SPDX-License-Identifier: GPL-3.0-only
 *
 * Strictly freestanding ARMv7 Cortex-A7 (`-mfpu=vfpv4-d16`, ZERO VFP/NEON,
 * ZERO libc, ZERO heap, ZERO flash/BKUP writes):
 *   1. Hooks fatal unhandled exception panic (`0x00057be8`, replacing `bl 0x00057afc`)
 *      after recoverable stock callbacks (e.g. lazy VFP enable) return normally.
 *      Stock prologue pushes {r0..r12, spsr, r12_dup, fault_pc} on the abort stack.
 *   2. Flips Rear Status LED (0xFFF41380: P14.2 RED ON, P14.3 GREEN OFF) in <1 ms.
 *   3. Atomically claims first fault across Cores 0-3, saves full crash record at
 *      0x0089FA00 ('CRSH', magic written last) incl. MVFR0/MVFR1/FPEXC/CPACR/SCTLR,
 *      and renders a red crash banner directly onto the live Rear LCD ABGR8888 OSD
 *      framebuffer (0xFFFA9044) with DCCMVAC flush.
 *   4. Records lock-free boot & shutdown milestones into a 64-entry SDRAM ring
 *      at 0x0089FB00 ('DLOG', ends 0x0089FF3F) and stamps a shutdown strip on power-off.
 */

#ifndef GFX100S_PRO_HW_DIAG_LOG_H
#define GFX100S_PRO_HW_DIAG_LOG_H

#include <stdint.h>

#define PRO_DIAG_CRASH_ADDR     0x0089FA00u /* 256 B fixed SDRAM crash dump */
#define PRO_DIAG_CRASH_MAGIC    0x48535243u /* 'CRSH' */
#define PRO_DIAG_RING_ADDR      0x0089FB00u /* 1,088 B fixed SDRAM trace ring */
#define PRO_DIAG_RING_MAGIC     0x474F4C44u /* 'DLOG' */
#define PRO_DIAG_RING_CAP       64u

/* Topaz XP4 Port 14 Rear Status LED (verified from 0x015b356c & 0x0000a6d8) */
#define PRO_DIAG_GPIO_P14_BASE  0xFFF41380u
#define PRO_DIAG_LED_RED_BIT    (1u << 2u)  /* P14.2 active-high RED */
#define PRO_DIAG_LED_GRN_BIT    (1u << 3u)  /* P14.3 active-high GREEN */

/* Diagnostic stage / milestone IDs */
#define PRO_DIAG_ST_LCDC1_FIRST   0x01u
#define PRO_DIAG_ST_DOTLCD_FIRST  0x02u
#define PRO_DIAG_ST_MENU_OPEN     0x04u
#define PRO_DIAG_ST_CACHE_ALL     0x05u
#define PRO_DIAG_ST_PWROFF_ENTER  0x10u
#define PRO_DIAG_ST_PWROFF_EXIT   0x11u

typedef struct {
    uint32_t seq;
    uint32_t stage;
    uint32_t arg0;
    uint32_t arg1;
} ProDiagEntry;

typedef struct {
    uint32_t magic;
    uint32_t write_seq;
    uint32_t last_stage;
    uint32_t cache_all_calls;
    uint32_t lcdc1_hits;
    uint32_t dotlcd_hits;
    uint32_t pwroff_enter_cnt;
    uint32_t pwroff_exit_cnt;
    uint32_t fault_count;
    uint32_t reserved[7];
    ProDiagEntry entries[PRO_DIAG_RING_CAP];
} ProDiagRing;

typedef struct {
    uint32_t magic;            /* +0x00: 'CRSH' (written LAST after dmb sy) */
    uint32_t kind;             /* +0x04: 0=UNDEF, 1=SWI, 2=PABT, 3=DABT, 6=FIQ */
    uint32_t core_id;          /* +0x08: MPIDR & 3 */
    uint32_t fault_pc;         /* +0x0C */
    uint32_t spsr;             /* +0x10 */
    uint32_t dfsr;             /* +0x14 */
    uint32_t dfar;             /* +0x18 */
    uint32_t ifsr;             /* +0x1C */
    uint32_t ifar;             /* +0x20 */
    uint32_t last_stage;       /* +0x24 */
    uint32_t lcdc1_hits;       /* +0x28 */
    uint32_t cache_all_calls;  /* +0x2C */
    uint32_t regs[13];         /* +0x30..+0x63: r0..r12 */
    uint32_t mvfr0;            /* +0x64: VFP MVFR0 (0xDEAD0000 if CPACR disabled) */
    uint32_t mvfr1;            /* +0x68: VFP MVFR1 (0xDEAD0000 if CPACR disabled) */
    uint32_t fpexc;            /* +0x6C: FPEXC (0 if CPACR disabled) */
    uint32_t cpacr;            /* +0x70: CPACR */
    uint32_t sctlr;            /* +0x74: SCTLR */
    uint32_t cpsr;             /* +0x78: CPSR at handler entry */
    uint32_t secondary_faults; /* +0x7C: count of peer-core faults after primary claim */
} ProDiagCrash;

_Static_assert(sizeof(ProDiagCrash) == 128u, "ProDiagCrash must be 128 bytes");
_Static_assert(sizeof(ProDiagRing) == 1088u, "ProDiagRing must fit 0x0089FB00..0x0089FF3F");

/* Initialize trace ring once (safe from any context; pure integer). */
void gfx_pro_diag_init(void);

/* Record a lock-free milestone in SDRAM ring + update counters. */
void gfx_pro_diag_mark(uint32_t stage, uint32_t arg0, uint32_t arg1);

/* Increment counter for 0x00059224(0, 0) whole-cache cleans (ultra-fast). */
void gfx_pro_diag_note_cache_all(void);

/* Set rear status LED color: 0=off, 1=green, 2=red, 3=orange (both). */
void gfx_pro_diag_set_led(uint32_t color);

/* Draw compact 1-line shutdown diagnostic strip on active Rear LCD OSD FB. */
void gfx_pro_diag_draw_shutdown_strip(uint32_t stage);

/* ARMv7 fatal unhandled exception catcher hooked at 0x00057be8 (replaces bl 0x00057afc).
 * Stock prologue pushes {r0..r12, spsr, r12_dup, fault_pc} at `regs`. */
void gfx_pro_hw_exception_handler(uint32_t kind, const uint32_t *regs);

#endif /* GFX100S_PRO_HW_DIAG_LOG_H */
