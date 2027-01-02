/* SPDX-License-Identifier: GPL-2.0-only
 * The one text routine of everything drawn over Live View and Playback.
 * Sizes are given in dots of the 5x7 letters, so that a box and its text grow together.
 * Include it only from sources that are linked into the slot, like pro_font5x7.h. */
#ifndef PRO_OVERLAY_TEXT_H
#define PRO_OVERLAY_TEXT_H
#include "pro_font5x7.h"

typedef struct { uint32_t *fb; int stride, w, h; } ProOverlay;

/* Pixels per dot: letters of 14 px on the rear screen, 21 px in the 1280 wide viewfinder.
 * Whole numbers only, because letters of 2.5 px per dot have uneven strokes. */
static inline int pro_text_dot(int screen_w) { return screen_w >= 1280 ? 3 : 2; }

static inline int pro_text_width(const char *s, int dot) {
    int n = 0;
    while (s[n]) n++;
    return n ? (n * 6 - 1) * dot : 0;
}

/* x, y is the top left. edge is the colour of a shadow one pixel down and right, 0 for none.
 * ^ ~ * are degree, delta and lightning. Returns the pixels written. */
__attribute__((weak, noinline))
uint32_t pro_overlay_text(const ProOverlay *o, int x, int y, const char *s, int dot, uint32_t col, uint32_t edge) {
    uint32_t n = 0;
    for (; *s; s++, x += 6 * dot) {
        const uint8_t *rows = *s == '^' ? g_pro_font5x7[PRO_GLYPH_DEGREE] : *s == '~' ? g_pro_font5x7[PRO_GLYPH_DELTA] :
                              *s == '*' ? g_pro_font5x7[PRO_GLYPH_BOLT] : pro_glyph5x7(*s);
        for (int e = edge ? 1 : 0; e >= 0; e--)
            for (int r = 0; r < 7 * dot; r++) {
                int py = y + r + e;
                if (py < 0 || py >= o->h) continue;
                uint32_t *p = o->fb + py * o->stride, bits = rows[r / dot];
                for (int px = x + e; bits; bits >>= 1, px += dot)
                    for (int i = px; (bits & 1u) && i < px + dot; i++)
                        if (i >= 0 && i < o->w) { p[i] = e ? edge : col; n++; }
            }
    }
    return n;
}
#endif
