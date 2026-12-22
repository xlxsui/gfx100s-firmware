/* Shared OSD Digital Crop Framing Box painter for GFX100S EVF & LCD.
 * Replaces the 4 Group-A Framing Guideline painters:
 *   0x03EB8970 (widget_base = 0x04207DA4, LCD)
 *   0x03EB92D4 (widget_base = 0x0420823C, EVF)
 *   0x03EB9C38 (widget_base = 0x042086D4, LCD normal)
 *   0x03EBA59C (widget_base = 0x04208B6C, EVF normal, 2px lines)
 *
 * Draws a clean centered 4-line rectangle matching the exact still JPEG crop:
 *   GRID 9     (bOsdFrame==0) -> 60MP (8960/11648 -> 788/1024 = 0.76953)
 *   GRID 24    (bOsdFrame==3) -> 40MP (7296/11648 -> 641/1024 = 0.62598)
 *   HD FRAMING (bOsdFrame==1) -> 24MP (5664/11648 -> 498/1024 = 0.48633)
 * Hidden automatically when Framing Guideline is OFF, OSD is hidden, or 35mm Format Mode is ON.
 */
typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;

extern u32 osd_is_hidden(void);                                     /* 0x03C4FF8C */
extern u32 osd_disp_custom_on(u32 idx);                             /* 0x03C50B9C */
extern u64 osd_get_param(u32 pid);                                  /* 0x03C2C734 */
extern u32 osd_rect_x(u32 id);                                      /* 0x03C3D194 */
extern u32 osd_rect_y(u32 id);                                      /* 0x03C3D2B4 */
extern u32 osd_rect_w(u32 id);                                      /* 0x03C3D474 */
extern u32 osd_rect_h(u32 id);                                      /* 0x03C3D594 */
extern int osd_scale_x(u32 v);                                      /* 0x03C478B8 */
extern int osd_scale_y(u32 v);                                      /* 0x03C47914 */
extern u16 *osd_prep_line(u32 obj, u32 a, u32 b, u32 c, u32 d, u32 e, u32 f); /* 0x03C31A80 */
extern void osd_commit(void *obj);                                  /* 0x03BF6160 */

__attribute__((section(".text.draw_crop_box")))
void draw_crop_box(u32 p0, u32 p1, u32 wbase) {
    if (osd_is_hidden() != 0) return;
    if (osd_disp_custom_on(0) != 1) return;
    /* Live 35mm Format Mode flag at [0x01C97EB8 + 0x58D] (0x01C98445):
     * Verified from 0x0216F8F0 + 0x014E1E14: 0 = Full Frame (102MP), 1 = 35mm Crop ON. */
    if (*(volatile u8 *)0x01C98445 != 0) return;

    u64 fval = osd_get_param(0x294);
    if ((u32)(fval >> 32) != 0) return;
    u32 mode = (u32)fval;
    int scale_q10;
    if (mode == 0)      scale_q10 = 788; /* GRID 9     -> 60MP (1.300x) */
    else if (mode == 3) scale_q10 = 641; /* GRID 24    -> 40MP (1.596x) */
    else if (mode == 1) scale_q10 = 498; /* HD FRAMING -> 24MP (2.057x) */
    else return;

    int x0 = osd_scale_x((u16)osd_rect_x(8));
    int y0 = osd_scale_y((u16)osd_rect_y(8));
    int lw = osd_scale_x((u16)osd_rect_w(8));
    int lh = osd_scale_y((u16)osd_rect_h(8));
    if (lw < 16 || lh < 16) return;

    int cw = (lw * scale_q10 + 512) >> 10;
    int ch = (lh * scale_q10 + 512) >> 10;
    int bx = x0 + ((lw - cw) >> 1);
    int by = y0 + ((lh - ch) >> 1);

    /* Line 0: Left vertical (wbase + 0x00) */
    u16 *obj = osd_prep_line(wbase + 0x00, 0x26, 0x26, 0x4f, 0x4f, 0x4f, 0x4f);
    int vt = (int)obj[0x18 / 2];
    if (vt < 1 || vt > 8) vt = 1;
    obj[0x10 / 2] = (u16)bx;
    obj[0x12 / 2] = (u16)by;
    obj[0x14 / 2] = (u16)p0;
    obj[0x16 / 2] = (u16)p1;
    obj[0x1a / 2] = (u16)ch;
    osd_commit(obj);

    /* Line 1: Right vertical (wbase + 0x54) */
    obj = osd_prep_line(wbase + 0x54, 0x26, 0x26, 0x4f, 0x4f, 0x4f, 0x4f);
    obj[0x10 / 2] = (u16)(bx + cw - vt);
    obj[0x12 / 2] = (u16)by;
    obj[0x14 / 2] = (u16)p0;
    obj[0x16 / 2] = (u16)p1;
    obj[0x1a / 2] = (u16)ch;
    osd_commit(obj);

    /* Line 2: Top horizontal (wbase + 0xA8) */
    obj = osd_prep_line(wbase + 0xa8, 0x26, 0x26, 0x4f, 0x4f, 0x4f, 0x4f);
    int ht = (int)obj[0x1a / 2];
    if (ht < 1 || ht > 8) ht = 1;
    obj[0x10 / 2] = (u16)bx;
    obj[0x12 / 2] = (u16)by;
    obj[0x14 / 2] = (u16)p0;
    obj[0x16 / 2] = (u16)p1;
    obj[0x18 / 2] = (u16)cw;
    osd_commit(obj);

    /* Line 3: Bottom horizontal (wbase + 0xFC) */
    obj = osd_prep_line(wbase + 0xfc, 0x26, 0x26, 0x4f, 0x4f, 0x4f, 0x4f);
    obj[0x10 / 2] = (u16)bx;
    obj[0x12 / 2] = (u16)(by + ch - ht);
    obj[0x14 / 2] = (u16)p0;
    obj[0x16 / 2] = (u16)p1;
    obj[0x18 / 2] = (u16)cw;
    osd_commit(obj);
}
