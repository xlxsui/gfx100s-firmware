/* SPDX-License-Identifier: GPL-2.0-only
 * Starlight colours for overlays drawn over Live View. Pixels are R G B A from
 * the top byte down. With Starlight off every colour passes through as is. */
#ifndef PRO_LIVE_TINT_H
#define PRO_LIVE_TINT_H
#include <stdint.h>
#include "pro_ui_font_icons.h"

extern uint8_t gfx_pro_ui_get_starlight(void) __attribute__((weak));

static inline int pro_live_red(void) {
    return gfx_pro_ui_get_starlight != (uint8_t (*)(void))0 && gfx_pro_ui_get_starlight() != 0u;
}

/* The red stock gives its white icons: entry 7 of its Starlight palette, bytes
 * R G B A. A fixed red if the entry is not a red. */
static inline uint32_t pro_live_plain(void) {
#if defined(__arm__) && !defined(PRO_HOST_TEST)
    const volatile uint8_t *p = (const volatile uint8_t *)(GFX_STOCK_THEME3_PAL_ADDR + 7u * 4u);
    uint32_t r = p[0], g = p[1], b = p[2];
    if (r >= 128u && g < r * 3u / 4u && b < r * 3u / 4u) return r << 16 | g << 8 | b;
#endif
    return 0xc04030u;
}

/* Meaning survives as brightness: locked is brightest, then warnings, then
 * plain text, then cyan marks. Dark backing turns red-black. */
static __attribute__((noinline, unused)) uint32_t pro_live_tint(uint32_t px) {
    if (!pro_live_red()) return px;
    uint32_t r = px >> 24, g = px >> 16 & 255u, b = px >> 8 & 255u, a = px & 255u;
    uint32_t m = r > g ? r : g;
    if (b > m) m = b;
    if (m < 64u) { r = m; g = b = m >> 2; }
    else if (g >= r + 40u && g >= b + 40u) { r = 255u; g = 118u; b = 92u; }
    else if (b >= r + 60u) { r = 176u; g = 48u; b = 38u; }
    else if (r >= b + 100u) { r = g >= 150u ? 244u : 224u; b = g >= 150u ? 66u : 38u; g = g >= 150u ? 86u : 48u; }
    else {
        uint32_t c = pro_live_plain();
        if (m > 200u) m = 256u;
        r = (c >> 16) * m >> 8; g = (c >> 8 & 255u) * m >> 8; b = (c & 255u) * m >> 8;
    }
    return r << 24 | g << 16 | b << 8 | a;
}
#endif
