/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef PRO_SD_READY_H
#define PRO_SD_READY_H
#include <stdint.h>

/* Stock 2.13 open can spin on an unmapped drive. Recheck the live mapping
 * immediately before open, in addition to checking firmware mount state. */
static inline uint32_t pro_sd_mapped(uint32_t drive) {
    if (drive != 'A' && drive != 'B') return 0u;
    const volatile uint32_t *slots = (const volatile uint32_t *)(uintptr_t)0x019D6F9Cu;
    const volatile uint32_t *drivers = (const volatile uint32_t *)(uintptr_t)0x019D7270u;
    uint32_t slot = slots[drive - 'A'];
    return slot < 2u && drivers[slot] != 0u;
}

/* Set for good when a file of ours may have to stay open, mostly because a card call got no answer in time: nothing is
 * known that cancels it. One per slot, whichever features are built. Only ever goes from 0 to 1, so it needs no lock. */
__attribute__((weak)) volatile uint32_t g_pro_card_stuck;

/* One file of ours at a time, so a photo always finds the second place. Taken right before an open, given back when
 * stock has closed the file (answer 0) or refused the open (any other answer). An open that returns 0 is answered too:
 * at once when the card is in an error state, later when no handle was free (0x00E2F71C).
 * Kept for good, with g_pro_card_stuck, when the file may still be open: a call without an answer, a close answered
 * with an error (in an error state stock sends no close, 0x00E2FC40), or an open without a handle answered with 0
 * (nobody can close that file, 0x012B3370). Nobody waits for the mark. */
__attribute__((weak)) volatile uint32_t g_pro_card_taken;
static inline uint32_t pro_card_take(void) { return !__atomic_exchange_n(&g_pro_card_taken, 1u, __ATOMIC_ACQUIRE); }
static inline void pro_card_give(void) { __atomic_store_n(&g_pro_card_taken, 0u, __ATOMIC_RELEASE); }

/* Not while photos are taken or saved: stock can hold only two files open per card (0x00E31AC0), and a photo whose
 * open is refused is lost. Both only read. The lamp pattern stock last set: off or one of the greens. At half-press it
 * is green even if a photo is still being saved, so stock's "nothing is taken or saved" (0x0210098C) is asked too.
 * Nor after a call without an answer: a second file of ours would leave the photos no place. */
static inline uint32_t pro_card_free(void) {
#if defined(__arm__)
    if (g_pro_card_stuck) return 0u;
    uint32_t lamp = *(const volatile uint8_t *)(uintptr_t)0x0290CF58u;
    return (lamp == 0u || lamp == 4u || lamp == 5u || lamp == 8u) &&
           ((uint32_t (*)(void))(uintptr_t)0x0210098Cu)() != 0u;
#else
    return 1u;
#endif
}
#endif
