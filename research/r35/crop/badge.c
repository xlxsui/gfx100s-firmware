/* V4.6 Unified Crop + Pet AI OSD Badge Wrapper (Pure ARM @ 0x03EBAD40..0x03EBAF00, 448 B).
 * Runs BEFORE LiveCrop L1's box_gate (0x03EB8980), so badges render cleanly on BOTH EVF & LCD!
 *
 * Displays top-left crisp 3-char badge using ONLY the caller's own 14 pre-allocated line widgets:
 *   - Human AI + Crop OFF : clean screen (0 strokes)
 *   - Human AI + Crop ON  : "80M" / "60M" / "40M" / "24M"  (11..13 strokes, slots 0..12)
 *   - Pet AI   + Crop OFF : "PET"                          (10 strokes, slots 4..13)
 *   - Pet AI   + Crop ON  : "P80" / "P60" / "P40" / "P24"  (11..13 strokes, slots 0..12)
 *
 * Live RAM flags (verified from Fujifilm $BACKUP / crop_postview.c / crop_rsz.S):
 *   0x0491FF00 : g_pet_mode       (0 = Human AI, 1 = Cat & Dog AI)
 *   0x01C73747 : bLcdCustomGuide  (0 = 4-Step Digital Crop ON, 1 = OFF)
 *   0x01C98445 : 35mm Format Mode (0 = Medium Format, 1 = 35mm Crop)
 *   0x01C7373A : bOsdFrame        (2 = 80M, 0 = 60M, 3 = 40M, 1 = 24M)
 */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

extern u32 osd_is_hidden(void);                                     /* 0x03C4FF8C */
extern u32 osd_rect_x(u32 id);                                      /* 0x03C3D194 */
extern u32 osd_rect_y(u32 id);                                      /* 0x03C3D2B4 */
extern int osd_scale_x(u32 v);                                      /* 0x03C478B8 */
extern int osd_scale_y(u32 v);                                      /* 0x03C47914 */
extern u16 *osd_prep_line(u32 obj, u32 a, u32 b, u32 c, u32 d, u32 e, u32 f); /* 0x03C31A80 */
extern void osd_commit(void *obj);                                  /* 0x03BF6160 */
extern void draw_crop_box_entry(u32 p0, u32 p1, u32 wbase);         /* 0x03EB8980 */

__attribute__((section(".text.pet_osd_wrap")))
void pet_osd_wrap(u32 p0, u32 p1, u32 wbase) {
    u32 dial=*(volatile u8*)0x01c97eb8;
    u32 eligible=dial-33u<=3u && !*(volatile u8*)0x01c97f28 && !*(volatile u8*)0x01c98445;
    u32 neural=eligible && *(volatile u32*)0x49141dc;
    u32 pet=neural && *(volatile u32*)0x49141e0;
    u32 crop=eligible && !*(volatile u8*)0x01c73747;
    if ((neural || crop) && !osd_is_hidden()) {
        /* 13 primitive bar rectangles {dx, dy, w, h} for 7-segment digits + M/P/E/T */
        static const u8 bars[13][4] = {
            { 0,  0, 10,  3}, /* 0: top */
            { 0,  6, 10,  3}, /* 1: mid */
            { 0, 13, 10,  3}, /* 2: bot */
            { 0,  0,  3, 16}, /* 3: full-left */
            { 7,  0,  3, 16}, /* 4: full-right */
            { 0,  0,  3,  9}, /* 5: top-left */
            { 7,  0,  3,  9}, /* 6: top-right */
            { 0,  6,  3, 10}, /* 7: bot-left */
            { 7,  6,  3, 10}, /* 8: bot-right */
            { 0,  0, 12,  3}, /* 9: wide-top (T, M) */
            { 4,  0,  3, 16}, /* 10: center-stem (T) */
            { 9,  0,  3, 16}, /* 11: wide-right (M) */
            { 5,  0,  2,  9}, /* 12: mid-drop (M) */
        };
        /* Glyph bitmasks: 0:'0', 1:'2', 2:'4', 3:'6', 4:'8', 5:'M', 6:'P', 7:'E', 8:'T' */
        static const u16 glyphs[13] = {
            0x001Du, /* '0' (4) */
            0x00C7u, /* '2' (5) */
            0x0032u, /* '4' (3) */
            0x010Fu, /* '6' (5) */
            0x001Fu, /* '8' (5) */
            0x1A08u, /* 'M' (4) */
            0x004Bu, /* 'P' (4) */
            0x000Fu, /* 'E' (4) */
            0x0600u, 0x127u, 0x1bu, 0x400u, 0u, /* 'T' (2) */
        };
        /* Frame index (bOsdFrame & 3): 0=60, 1=24, 2=80, 3=40 */
        static const u8 fdig[4][2] = {
            {3u, 0u}, /* 0 -> 60 */
            {1u, 9u}, /* 1 -> 24 */
            {4u, 0u}, /* 2 -> 80 */
            {2u, 0u}, /* 3 -> 40 */
        };

        u8 ch[3];
        u32 slot;
        if (crop != 0u) {
            u32 f = *(volatile u8 *)0x01C7373Au & 3u;
            if (neural) {
                ch[0] = pet ? 6u : 10u; ch[1] = fdig[f][0]; ch[2] = fdig[f][1]; /* P80/P60/P40/P24 */
            } else {
                ch[0] = fdig[f][0]; ch[1] = fdig[f][1]; ch[2] = 5u; /* 80M/60M/40M/24M */
            }
            slot = 0u; /* LiveCrop active -> box_gate skips slots 0..3 -> all 14 slots 0..13 free */
        } else {
            ch[0]=pet?6u:10u; ch[1]=pet?7u:11u; ch[2]=pet?8u:12u; /* PET */
            slot = 4u; /* Disjoint from crop box slots 0..3 */
        }

        int px = osd_scale_x((u16)osd_rect_x(8)) + 24;
        int py = osd_scale_y((u16)osd_rect_y(8)) + 24;
        for (u32 ci = 0u; ci < 3u; ++ci) {
            u32 mask = glyphs[ch[ci]];
            int cx = px + (int)(ci * 14u);
            for (u32 b = 0u; b < 13u && slot < 14u; ++b) {
                if ((mask & (1u << b)) != 0u) {
                    u16 *o = osd_prep_line(wbase + slot * 0x54u, 0x26, 0x26, 0x4f, 0x4f, 0x4f, 0x4f);
                    o[0x10 / 2] = (u16)(cx + bars[b][0]);
                    o[0x12 / 2] = (u16)(py + bars[b][1]);
                    o[0x14 / 2] = (u16)p0;
                    o[0x16 / 2] = (u16)p1;
                    o[0x18 / 2] = (u16)bars[b][2];
                    o[0x1a / 2] = (u16)bars[b][3];
                    osd_commit(o);
                    ++slot;
                }
            }
        }
    }
    draw_crop_box_entry(p0, p1, wbase);
}
