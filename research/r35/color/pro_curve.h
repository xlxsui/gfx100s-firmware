/* SPDX-License-Identifier: GPL-2.0-only
 * User tone curve on the shooting screen. Swipe left opens the editor.
 * Points are joined by a monotone cubic, the same kind of smooth curve as a
 * desktop editor. The curve rewrites the same 31-knot, 14-bit stage that stock
 * builds at 0x0219B05C, after the film, log and recipe have written their own points. */
#ifndef PRO_CURVE_H
#define PRO_CURVE_H
#include <stdint.h>

enum { PRO_CURVE_RGB = 0, PRO_CURVE_R, PRO_CURVE_G, PRO_CURVE_B, PRO_CURVE_CHANS = 4, PRO_CURVE_MAX = 16 };

uint32_t gfx_pro_curve_open_now(void);
uint32_t gfx_pro_curve_need_frame(void);
uint32_t gfx_pro_curve_swipe(void);         /* 1: swipe left opened the editor */
void gfx_pro_curve_poll(void);
void gfx_pro_curve_live_poll(void);
void gfx_pro_curve_close(void);
void gfx_pro_curve_touch(uint32_t ev, const uint32_t *p);
void gfx_pro_curve_draw(uint32_t *fb, int stride, int w, int h);
void gfx_pro_curve_vg(int w, int h);
void gfx_pro_curve_apply(uint8_t *tone);    /* tone: 3 x 31 little-endian 14-bit knots */
uint32_t gfx_pro_curve_on(void);            /* 1 when any channel is not the straight line */
uint8_t gfx_pro_curve_eval(uint32_t chan, uint8_t x);
uint32_t gfx_pro_curve_count(uint32_t chan);
void gfx_pro_curve_point(uint32_t chan, uint32_t i, uint8_t *x, uint8_t *y);
uint32_t gfx_pro_curve_add(uint32_t chan, uint8_t x, uint8_t y);
uint32_t gfx_pro_curve_move(uint32_t chan, uint32_t i, uint8_t x, uint8_t y);
uint32_t gfx_pro_curve_del(uint32_t chan, uint32_t i);
void gfx_pro_curve_reset(uint32_t chan);
void gfx_pro_curve_export(uint8_t n[PRO_CURVE_CHANS], uint8_t pt[PRO_CURVE_CHANS][PRO_CURVE_MAX][2]);
uint32_t gfx_pro_curve_import(const uint8_t n[PRO_CURVE_CHANS],
                             const uint8_t pt[PRO_CURVE_CHANS][PRO_CURVE_MAX][2]);

#endif
