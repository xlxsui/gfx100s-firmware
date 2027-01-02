/* SPDX-License-Identifier: GPL-2.0-only
 * Swipe down on the shooting screen opens a box of LT folders and .CUB files.
 * The box lists and loads. After the file is in memory the new table is attached
 * on the shooting screen and loaded into the picture that is already showing,
 * unless a photo is still being saved. */
#ifndef PRO_LUT_PICK_H
#define PRO_LUT_PICK_H
#include <stdint.h>

uint32_t gfx_pro_lut_pick_open_now(void);   /* 1 while the box is on the shooting screen */
uint32_t gfx_pro_lut_pick_need_frame(void); /* 1 while the box, or its close, still needs a vglib frame */
uint32_t gfx_pro_lut_pick_swipe(void);      /* 1: swipe down opened the box. 0: leave the stock T-Fn */
void gfx_pro_lut_pick_poll(void);           /* UI task: listing, load, and attach */
void gfx_pro_lut_pick_touch(uint32_t ev, const uint32_t *p);
void gfx_pro_lut_pick_draw(uint32_t *fb, int stride, int w, int h); /* host test: pixel box */
void gfx_pro_lut_pick_vg(int w, int h);     /* vglib task, after the back buffer is cleared */
void gfx_pro_lut_apply_live(void);         /* load the look now chosen into the picture now showing */
void gfx_pro_lut_need_live(void);          /* a look changed: attach it once Live View is showing */
void gfx_pro_lut_live_poll(void);          /* UI task: finish that attach */

#endif
