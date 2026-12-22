/* SPDX-License-Identifier: GPL-2.0-only
 * D34.2-R request-level diagnostic trace helpers for native_eye_window36_r2.c.
 */
#ifndef D342_RETRY_H
#define D342_RETRY_H
#ifndef D342_TEST
#include "d342_public.h"
#endif
#define D342_RETRY 0x44340210u
#define D342_SCHEMA 0x34200000u
static inline u32 d342_slots(const u16 *out) {
    return ((out[0] || out[1]) ? 1u : 0u) | ((out[2] || out[3]) ? 2u : 0u);
}
static inline void d342_report(u32 entry, u32 valid, u32 before, u32 after) {
    u32 ended = WORD(GFX_EYE_END);
    u32 current = WORD(GFX_EYE_BEGIN);
    trace(D342_RETRY, entry, current, ended,
          D342_SCHEMA | (valid ? 16u : 0u) | before | (after << 2));
}
#endif
