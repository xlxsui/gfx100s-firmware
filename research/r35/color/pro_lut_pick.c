/* SPDX-License-Identifier: GPL-2.0-only */
#include "pro_lut_pick.h"
#include "pro_card_load.h"
#include "pro_native_menus.h"
#include "pro_font5x7.h"
#include "pro_ui_style.h"
#include "pro_live_tint.h"
#if !defined(__arm__)
#include "pro_overlay_text.h"
#endif

extern const uint32_t g_pro_card_reader;
extern uint32_t gfx_pro_hwlut_cube_supported(void) __attribute__((weak));
void gfx_pro_lut_enable(void);
void gfx_pro_lut_mark(uint32_t folder, uint32_t slot);

/* Rear-screen sizes follow the stock menu list: y 64..688, rows 78 px, and a header and BACK bar of the same height.
 * The folder list stays one column of six names. The file list uses two columns, twelve names a page.
 * The box ends at x 960, before the stock icon column, and above the information bar. */
enum {
    ROWS = 6, COLS = 2, PAGE = 12, BOX_X = 64, BOX_Y = 64, BOX_W = 896, BOX_H = 624,
    HEAD_H = 78, ROW_H = 65, SLIDE_H = 78, FOOT_H = 78, ARROW_W = 140,
    TRACK_L = 252, TRACK_R = 160
};

static uint8_t s_open, s_folders, s_folder, s_keep, s_slot, s_pick, s_scroll, s_fscroll, s_wait, s_note, s_flush, s_slide;
static uint8_t s_pct = 100;
static uint16_t s_sw = 1024, s_sh = 768;                    /* last drawn size, for the touch map */

static uint32_t cube_ok(void) {
    return g_pro_card_reader && gfx_pro_hwlut_cube_supported && gfx_pro_hwlut_cube_supported();
}

static uint32_t movie_on(void) {
#if defined(__arm__)
    return (*(const volatile uint32_t *)0x01CBF518u & 0x04000000u) != 0u;
#else
    return 0u;
#endif
}

static uint32_t photo_free(void) {
#if defined(__arm__)
    return ((uint32_t (*)(void))0x0210098Cu)() != 0u;
#else
    return 1u;
#endif
}

static void kick(void) {
#if defined(__arm__)
    extern void gfx_pro_assist_refresh(void);
    gfx_pro_assist_refresh();
#endif
}

/* Live View keeps its own copy of the table and loads that copy into the picture hardware.
 * Asking for a new picture stops the shooting view until the next start, which a photo does.
 * Copy the table now in use and load it the way the live look apply already does.
 * 1 when Live View is showing, so a colour film can take the new table and a B&W film needs none. */
static int scale(int v, int now, int was) { return was ? v * now / was : v; }

static void box_of(int w, int h, int *x, int *y, int *bw, int *bh) {
    *bw = scale(BOX_W, w, 1024);
    *bh = scale(BOX_H, h, 768);
    *x = scale(BOX_X, w, 1024);
    *y = scale(BOX_Y, h, 768);
}

static int text_dot(int screen_w) { return screen_w >= 1280 ? 6 : 5; }

static int text_width(const char *s, int dot) {
    int n = 0;
    while (s[n]) n++;
    return n ? (n * 6 - 1) * dot : 0;
}

static void pct_text(char *out, uint32_t pct) {
    if (pct >= 100u) { out[0] = '1'; out[1] = '0'; out[2] = '0'; out[3] = '%'; out[4] = 0; }
    else if (pct >= 10u) { out[0] = (char)('0' + pct / 10u); out[1] = (char)('0' + pct % 10u); out[2] = '%'; out[3] = 0; }
    else { out[0] = (char)('0' + pct); out[1] = '%'; out[2] = 0; }
}

static uint32_t opacity_now(void) {
    extern uint32_t gfx_pro_lut_opacity_pct(void) __attribute__((weak));
    uint32_t pct = gfx_pro_lut_opacity_pct ? gfx_pro_lut_opacity_pct() : 100u;
    return pct > 100u ? 100u : pct;
}

static void slide_box(int bx, int by, int bw, int bh, int head, int row_h, int foot,
                      int *sy, int *tx, int *tw) {
    *sy = by + head + ROWS * row_h;
    *tx = bx + scale(TRACK_L, (int)s_sw, 1024);
    *tw = bw - scale(TRACK_L, (int)s_sw, 1024) - scale(TRACK_R, (int)s_sw, 1024);
    if (*tw < 40) *tw = 40;
    (void)bh; (void)foot;
}

static uint32_t pct_of_x(int x, int tx, int tw) {
    int v;
    if (tw <= 0) return 0u;
    v = (x - tx) * 100 / tw;
    if (v < 0) v = 0;
    if (v > 100) v = 100;
    return (uint32_t)v;
}

static void apply_slide(int x, int tx, int tw, uint32_t save) {
    extern void gfx_pro_lut_opacity_set_pct(uint32_t pct, uint32_t save) __attribute__((weak));
    uint32_t pct = pct_of_x(x, tx, tw);
    s_pct = (uint8_t)pct;
    if (gfx_pro_lut_opacity_set_pct) gfx_pro_lut_opacity_set_pct(pct, save);
    kick();
}

static void fit_name(char *s) {
    if (s[14]) s[14] = 0;                                   /* two columns: keep the name inside one half */
}

static void page_list(uint8_t *scroll, uint32_t count, uint32_t page, int dy) {
    if (dy < 0 && *scroll + page < count) {
        uint32_t next = (uint32_t)*scroll + page;
        *scroll = (uint8_t)next;
    } else if (dy > 0 && *scroll) {
        *scroll = *scroll > page ? (uint8_t)(*scroll - page) : 0u;
    }
}

extern const char brand_names[5][12];
extern unsigned brand_shown(unsigned,char*,unsigned);
/* 文件读完后展示实际应用范围，区分仅监看与照片。 */
static const char *brand_status(void){
    unsigned dial=*(volatile unsigned char*)0x1c97eb8;
    if(dial<33 || dial>36)return "USE P S A M";
    if(!*(volatile unsigned*)0xe847ac)return "STRENGTH 0";
    unsigned mode=*(volatile unsigned*)0xe9805c;
    return mode==2?"STILLS + DISPLAY":mode==1?"DISPLAY ONLY":"OFF";
}
/* 预装目录显示品牌，其余目录沿用 LT 编号。 */
static void folder_name(char *out, uint32_t folder) {
    if(folder<5){for(unsigned i=0;i<12;i++)out[i]=brand_names[folder][i];return;}
    out[0] = 'L'; out[1] = 'T';
    if (folder >= 9u) { out[2] = (char)('0' + (folder + 1u) / 10u); out[3] = (char)('0' + (folder + 1u) % 10u); out[4] = 0; }
    else { out[2] = (char)('1' + folder); out[3] = 0; }
}

static uint32_t marked_slot(void) {
    if (s_pick != 0xFFu && s_folder == s_keep) return s_pick;
    if (s_folder == gfx_pro_native_menus_get_val(PRO_MENU_LUT_FOLDER))
        return gfx_pro_native_menus_get_val(PRO_MENU_LUT_FILE);
    return 0xFFu;
}

static void close_box(void) {
    if (!s_open) return;
    s_open = 0u;
    s_slide = 0u;
    s_flush = 3u;
    if (!s_wait && pro_card_lut_folder() != s_keep) pro_card_lut_set_folder(s_keep);
    kick();
}

static void show_folder(uint32_t folder) {
    if (folder >= PRO_CARD_LUT_FOLDERS) folder = 0u;
    s_folder = (uint8_t)folder;
    s_scroll = 0u;
    s_note = 0u;
    s_pick = 0xFFu;
    pro_card_lut_set_folder(folder);
    if (!pro_card_lut_ready()) pro_card_lut_scan();
    kick();
}

static void choose_file(uint32_t slot) {
    if (!pro_card_lut_ready() || slot >= pro_card_lut_count()) return;
    gfx_pro_lut_enable();
    s_keep = s_folder;
    s_slot = (uint8_t)slot;
    s_pick = (uint8_t)slot;
    s_wait = 1u;
    s_note = 1u;                                            /* LOADING */
    pro_card_lut_tfn(s_folder, slot);
    kick();
}

static void finish_load(void) {

    gfx_pro_lut_mark(s_folder, s_slot);
    s_pick = s_slot;
    s_wait = 0u;
    s_note = 4u;                                            /* ON */


    kick();
}

uint32_t gfx_pro_lut_pick_open_now(void) { return s_open; }

uint32_t gfx_pro_lut_pick_need_frame(void) { return s_open || s_flush; }

uint32_t gfx_pro_lut_pick_swipe(void) {
    extern uint32_t gfx_pro_curve_open_now(void) __attribute__((weak));
    if (!cube_ok() || movie_on()) return 0u;
    if (gfx_pro_curve_open_now && gfx_pro_curve_open_now()) return 0u;
    if (s_open) return 1u;
    s_keep = (uint8_t)gfx_pro_native_menus_get_val(PRO_MENU_LUT_FOLDER);
    s_folders = 0u;
    s_fscroll = 0u;
    s_open = 1u;
    s_wait = 0u;
    s_flush = 0u;
    s_pick = 0xFFu;
    s_slide = 0u;
    s_pct = (uint8_t)opacity_now();
    show_folder(s_keep);
    s_pick = (uint8_t)gfx_pro_native_menus_get_val(PRO_MENU_LUT_FILE);
    return 1u;
}

void gfx_pro_lut_pick_poll(void) {
    uint32_t done;
    uint8_t note = s_note, ready = (uint8_t)pro_card_lut_ready();
#if defined(__arm__)
    if (s_open && *(const volatile uint8_t *)0x01B08A24u) close_box();
#endif
    if (s_open && !pro_card_lut_ready()) pro_card_lut_scan();
    if (s_wait) {
        done = pro_card_lut_tfn_done();
        if (done) {
            if (done != 1u) {
                s_wait = 0u;
                s_note = 3u;                                /* FAILED */
                s_pick = (uint8_t)gfx_pro_native_menus_get_val(PRO_MENU_LUT_FILE);
            } else if (!photo_free()) s_note = 2u;          /* READY, attach when the photo is saved */
            else finish_load();
        }
    }
    if (s_open && (s_note != note || (uint8_t)pro_card_lut_ready() != ready)) kick();
}

void gfx_pro_lut_pick_touch(uint32_t ev, const uint32_t *p) {
    int x, y, bx, by, bw, bh, row, n, top, head, foot, arrow, row_h, sy, tx, tw;
    if (!s_open || !p) return;
    if (s_wait) gfx_pro_lut_pick_poll();                     /* a finger-up can finish a load the press started */
    x = (int)p[1];
    y = (int)p[2];
    if (s_sw && s_sh) { x = x * (int)s_sw / 1024; y = y * (int)s_sh / 768; }
    box_of((int)s_sw, (int)s_sh, &bx, &by, &bw, &bh);
    head = scale(HEAD_H, (int)s_sh, 768);
    foot = scale(FOOT_H, (int)s_sh, 768);
    arrow = scale(ARROW_W, (int)s_sw, 1024);
    row_h = scale(ROW_H, (int)s_sh, 768);
    slide_box(bx, by, bw, bh, head, row_h, foot, &sy, &tx, &tw);
    if (ev == 0xB00Cu) {                                    /* finger up: keep the last slider value */
        if (s_slide) apply_slide(x, tx, tw, 1u);
        s_slide = 0u;
        return;
    }
    if (ev == 0xB00Du || (ev == 0xB011u && s_slide)) {       /* press or drag on the slider */
        if (ev == 0xB00Du) s_slide = (uint8_t)(y >= sy && y < by + bh - foot && x >= bx && x < bx + bw);
        if (s_slide) { apply_slide(x, tx, tw, 0u); return; }
        if (ev == 0xB00Du) return;
    }
    if (ev == 0xB012u || ev == 0xB013u || ev == 0xB011u) {   /* flick or drag */
        int dy = (int)p[2] - (int)p[4];
        if (s_slide) return;
        if (dy > 40 || dy < -40) {
            if (s_folders) {
                if (dy < 0 && (uint32_t)s_fscroll + ROWS < PRO_CARD_LUT_FOLDERS) s_fscroll++;
                else if (dy > 0 && s_fscroll) s_fscroll--;
            } else page_list(&s_scroll, pro_card_lut_count(), PAGE, dy);
            kick();
        }
        return;
    }
    if (ev != 0xB00Fu && ev != 0xB010u) return;              /* tap */
    if (x < bx || y < by || x >= bx + bw || y >= by + bh) { close_box(); return; }
    if (y >= by + bh - foot) { close_box(); return; }
    if (y >= sy) { apply_slide(x, tx, tw, 1u); return; }
    if (y < by + head) {
        if (s_folders) { s_folders = 0u; kick(); return; }
        if (x < bx + arrow) show_folder(s_folder ? s_folder - 1u : PRO_CARD_LUT_FOLDERS - 1u);
        else if (x >= bx + bw - arrow) show_folder(s_folder + 1u < PRO_CARD_LUT_FOLDERS ? s_folder + 1u : 0u);
        else { s_folders = 1u; kick(); }
        return;
    }
    top = by + head;
    row = (y - top) / (row_h ? row_h : 1);
    if (row < 0 || row >= ROWS) return;
    if (s_folders) {
        n = (int)s_fscroll + row;
        if ((uint32_t)n < PRO_CARD_LUT_FOLDERS) { show_folder((uint32_t)n); s_folders = 0u; }
        return;
    }
    n = (int)s_scroll + row * COLS + (x >= bx + bw / 2 ? 1 : 0);
    choose_file((uint32_t)n);
}

#if !defined(__arm__)
static void fill(uint32_t *fb, int stride, int W, int H, int x0, int y0, int w, int h, uint32_t col) {
    if (x0 < 0) { w += x0; x0 = 0; }
    if (y0 < 0) { h += y0; y0 = 0; }
    if (x0 + w > W) w = W - x0;
    if (y0 + h > H) h = H - y0;
    if (w <= 0 || h <= 0) return;
    for (int y = 0; y < h; y++) {
        uint32_t *p = fb + (y0 + y) * stride + x0;
        for (int x = 0; x < w; x++) p[x] = col;
    }
}

static void text(uint32_t *fb, int stride, int W, int H, int x, int y, const char *s, int dot, uint32_t col) {
    const ProOverlay o = { fb, stride, W, H };
    (void)pro_overlay_text(&o, x, y, s, dot, col, 0u);
}
#endif

void gfx_pro_lut_pick_draw(uint32_t *fb, int stride, int w, int h) {
#if !defined(__arm__)
    int x, y, bw, bh, d, i, n, row_h, head, foot, arrow, ty;
    uint32_t bg, ink, quiet, active, count, mark;
    char name[PRO_CARD_LUT_LEAF], line[16];
    if (!fb || stride < w || w < 320 || h < 240) return;
    s_sw = (uint16_t)w;
    s_sh = (uint16_t)h;
    box_of(w, h, &x, &y, &bw, &bh);
    if (!s_open) return;
    d = text_dot(w);
    bg = pro_live_tint(UI_C_BACK | 230u);
    ink = pro_live_tint(UI_C_TEXT | 255u);
    quiet = pro_live_tint(UI_C_QUIET | 255u);
    active = pro_live_tint(UI_C_ACTIVE | 255u);
    head = scale(HEAD_H, h, 768);
    row_h = scale(ROW_H, h, 768);
    foot = scale(FOOT_H, h, 768);
    arrow = scale(ARROW_W, w, 1024);
    fill(fb, stride, w, h, x, y, bw, bh, bg);
    fill(fb, stride, w, h, x, y, bw, 3, ink);
    fill(fb, stride, w, h, x, y + bh - 3, bw, 3, ink);
    fill(fb, stride, w, h, x, y, 3, bh, ink);
    fill(fb, stride, w, h, x + bw - 3, y, 3, bh, ink);
    fill(fb, stride, w, h, x, y + head - 2, bw, 2, quiet);
    fill(fb, stride, w, h, x, y + bh - foot, bw, 2, quiet);
    if (s_folders) {
        text(fb, stride, w, h, x + 28, y + (head - 7 * d) / 2, "LUT BRAND", d, active);
        count = PRO_CARD_LUT_FOLDERS;
        for (i = 0; i < ROWS; i++) {
            n = (int)s_fscroll + i;
            if ((uint32_t)n >= count) break;
            folder_name(line, (uint32_t)n);
            ty = y + head + i * row_h + (row_h - 7 * d) / 2;
            if ((uint32_t)n == s_folder) fill(fb, stride, w, h, x + 6, y + head + i * row_h, bw - 12, row_h, pro_live_tint(UI_C_BACK | 255u));
            text(fb, stride, w, h, x + 28, ty, line, d, (uint32_t)n == s_folder ? active : ink);
        }
    } else {
        folder_name(line, s_folder);
        fill(fb, stride, w, h, x + 8, y + 8, arrow - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        fill(fb, stride, w, h, x + bw - arrow + 8, y + 8, arrow - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        text(fb, stride, w, h, x + arrow / 2 - text_width("<", d + 2) / 2, y + (head - 7 * (d + 2)) / 2, "<", d + 2, active);
        text(fb, stride, w, h, x + bw / 2 - text_width(line, d) / 2, y + (head - 7 * d) / 2, line, d, ink);
        text(fb, stride, w, h, x + bw - arrow / 2 - text_width(">", d + 2) / 2, y + (head - 7 * (d + 2)) / 2, ">", d + 2, active);
        if (!pro_card_lut_ready()) text(fb, stride, w, h, x + 28, y + head + 20, "LOADING", d, quiet);
        else if (!pro_card_lut_count()) text(fb, stride, w, h, x + 28, y + head + 20, "NO FILE", d, quiet);
        else {
            count = pro_card_lut_count();
            mark = marked_slot();
            for (i = 0; i < PAGE; i++) {
                int col = i & 1, col_w = bw / 2, cx, row = i >> 1;
                n = (int)s_scroll + i;
                if ((uint32_t)n >= count) break;
                if (!brand_shown((uint32_t)n, name, sizeof name)) name[0] = 0;
                fit_name(name);
                cx = x + col * col_w;
                ty = y + head + row * row_h + (row_h - 7 * d) / 2;
                if ((uint32_t)n == mark)
                    fill(fb, stride, w, h, cx + 6, y + head + row * row_h, col_w - 12, row_h, pro_live_tint(UI_C_BACK | 255u));
                text(fb, stride, w, h, cx + 20, ty, name, d, (uint32_t)n == mark ? active : ink);
            }
        }
    }
    {
        int sy, tx, tw, slide_h = scale(SLIDE_H, h, 768), knob, fill_w;
        char pct[5];
        if (!s_slide) s_pct = (uint8_t)opacity_now();
        slide_box(x, y, bw, bh, head, row_h, foot, &sy, &tx, &tw);
        pct_text(pct, s_pct);
        fill(fb, stride, w, h, x, sy, bw, 2, quiet);
        text(fb, stride, w, h, x + 20, sy + (slide_h - 7 * d) / 2, "OPACITY", d, s_slide ? active : ink);
        fill(fb, stride, w, h, tx, sy + slide_h / 2 - 4, tw, 8, quiet);
        fill_w = tw * (int)s_pct / 100;
        if (fill_w > 0) fill(fb, stride, w, h, tx, sy + slide_h / 2 - 4, fill_w, 8, active);
        knob = tx + fill_w - 11;
        if (knob < tx - 11) knob = tx - 11;
        fill(fb, stride, w, h, knob, sy + slide_h / 2 - 14, 22, 28, active);
        fill(fb, stride, w, h, knob + 6, sy + slide_h / 2 - 8, 10, 16, ink);
        text(fb, stride, w, h, x + bw - 20 - text_width(pct, d), sy + (slide_h - 7 * d) / 2, pct, d, active);
    }
    {
        const char *foot_s = "BACK";
        if (s_note == 1u) foot_s = "LOADING";
        else if (s_note == 2u) foot_s = "READY";
        else if (s_note == 3u) foot_s = "FAILED";
        else if (s_note == 4u) foot_s = brand_status();
        fill(fb, stride, w, h, x + 8, y + bh - foot + 8, bw - 16, foot - 16, pro_live_tint(UI_C_BACK | 255u));
        text(fb, stride, w, h, x + bw / 2 - text_width(foot_s, d) / 2, y + bh - foot + (foot - 7 * d) / 2, foot_s, d, s_note ? active : ink);
    }
#else
    (void)fb; (void)stride; (void)w; (void)h;
#endif
}

#if defined(__arm__)
#define VG_SETFV ((void (*)(uint32_t, int, const float *))0x0136ab1cu)
#define VG_CLEAR ((void (*)(int, int, int, int))0x0136ba34u)
#define VG_CLEAR_COLOR 0x1121u

static uint32_t s_vg_col;

static uint32_t unit_float(uint32_t v) {
    uint32_t m, e = 126u;
    if (!v) return 0u;
    m = v * 0x10101u;
    while (!(m & 0x800000u)) { m <<= 1; e--; }
    return e << 23 | (m & 0x7fffffu);
}

static void vg_ink(uint32_t px) {
    union { uint32_t u[4]; float f[4]; } c;
    int i;
    if (px == s_vg_col) return;
    s_vg_col = px;
    for (i = 0; i < 4; i++) c.u[i] = unit_float(px >> (24 - 8 * i) & 255u);
    VG_SETFV(VG_CLEAR_COLOR, 4, c.f);
}

static void vg_rect(int H, int x, int y, int w, int h, uint32_t col) {
    if (w <= 0 || h <= 0) return;
    vg_ink(col);
    VG_CLEAR(x, H - y - h, w, h);                           /* OpenVG counts rows upward */
}

static void vg_text(int H, int x, int y, const char *s, int dot, uint32_t col) {
    for (; *s; s++, x += 6 * dot) {
        const uint8_t *rows = pro_glyph5x7(*s);
        int r, c;
        for (r = 0; r < 7; r++) {
            uint32_t bits = rows[r];
            for (c = 0; bits; bits >>= 1, c++) {
                int e;
                if (!(bits & 1u)) continue;
                e = c;
                while ((bits >> 1) & 1u) { bits >>= 1; e++; }
                vg_rect(H, x + c * dot, y + r * dot, (e - c + 1) * dot, dot, col);
                c = e;
            }
        }
    }
}
#endif

void gfx_pro_lut_pick_vg(int w, int h) {
#if defined(__arm__)
    int x, y, bw, bh, d, i, n, row_h, head, foot, arrow, ty;
    uint32_t bg, ink, quiet, active, count, mark;
    char name[PRO_CARD_LUT_LEAF], line[16];
    if (w < 320 || h < 240) return;
    if (!s_open) {
        if (s_flush) s_flush--;
        return;
    }
    s_sw = (uint16_t)w;
    s_sh = (uint16_t)h;
    box_of(w, h, &x, &y, &bw, &bh);
    s_vg_col = 0xffffffffu;
    d = text_dot(w);
    bg = pro_live_tint(UI_C_BACK | 230u);
    ink = pro_live_tint(UI_C_TEXT | 255u);
    quiet = pro_live_tint(UI_C_QUIET | 255u);
    active = pro_live_tint(UI_C_ACTIVE | 255u);
    head = scale(HEAD_H, h, 768);
    row_h = scale(ROW_H, h, 768);
    foot = scale(FOOT_H, h, 768);
    arrow = scale(ARROW_W, w, 1024);
    vg_rect(h, x, y, bw, bh, bg);
    vg_rect(h, x, y, bw, 3, ink);
    vg_rect(h, x, y + bh - 3, bw, 3, ink);
    vg_rect(h, x, y, 3, bh, ink);
    vg_rect(h, x + bw - 3, y, 3, bh, ink);
    vg_rect(h, x, y + head - 2, bw, 2, quiet);
    vg_rect(h, x, y + bh - foot, bw, 2, quiet);
    if (s_folders) {
        vg_text(h, x + 28, y + (head - 7 * d) / 2, "LUT BRAND", d, active);
        count = PRO_CARD_LUT_FOLDERS;
        for (i = 0; i < ROWS; i++) {
            n = (int)s_fscroll + i;
            if ((uint32_t)n >= count) break;
            folder_name(line, (uint32_t)n);
            ty = y + head + i * row_h + (row_h - 7 * d) / 2;
            if ((uint32_t)n == s_folder)
                vg_rect(h, x + 6, y + head + i * row_h, bw - 12, row_h, pro_live_tint(UI_C_BACK | 255u));
            vg_text(h, x + 28, ty, line, d, (uint32_t)n == s_folder ? active : ink);
        }
    } else {
        folder_name(line, s_folder);
        vg_rect(h, x + 8, y + 8, arrow - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        vg_rect(h, x + bw - arrow + 8, y + 8, arrow - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        vg_text(h, x + arrow / 2 - text_width("<", d + 2) / 2, y + (head - 7 * (d + 2)) / 2, "<", d + 2, active);
        vg_text(h, x + bw / 2 - text_width(line, d) / 2, y + (head - 7 * d) / 2, line, d, ink);
        vg_text(h, x + bw - arrow / 2 - text_width(">", d + 2) / 2, y + (head - 7 * (d + 2)) / 2, ">", d + 2, active);
        if (!pro_card_lut_ready()) vg_text(h, x + 28, y + head + 20, "LOADING", d, quiet);
        else if (!pro_card_lut_count()) vg_text(h, x + 28, y + head + 20, "NO FILE", d, quiet);
        else {
            count = pro_card_lut_count();
            mark = marked_slot();
            for (i = 0; i < PAGE; i++) {
                int col = i & 1, col_w = bw / 2, cx, row = i >> 1;
                n = (int)s_scroll + i;
                if ((uint32_t)n >= count) break;
                if (!brand_shown((uint32_t)n, name, sizeof name)) name[0] = 0;
                fit_name(name);
                cx = x + col * col_w;
                ty = y + head + row * row_h + (row_h - 7 * d) / 2;
                if ((uint32_t)n == mark)
                    vg_rect(h, cx + 6, y + head + row * row_h, col_w - 12, row_h, pro_live_tint(UI_C_BACK | 255u));
                vg_text(h, cx + 20, ty, name, d, (uint32_t)n == mark ? active : ink);
            }
        }
    }
    {
        int sy, tx, tw, slide_h = scale(SLIDE_H, h, 768), knob, fill_w;
        char pct[5];
        if (!s_slide) s_pct = (uint8_t)opacity_now();
        slide_box(x, y, bw, bh, head, row_h, foot, &sy, &tx, &tw);
        pct_text(pct, s_pct);
        vg_rect(h, x, sy, bw, 2, quiet);
        vg_text(h, x + 20, sy + (slide_h - 7 * d) / 2, "OPACITY", d, s_slide ? active : ink);
        vg_rect(h, tx, sy + slide_h / 2 - 4, tw, 8, quiet);
        fill_w = tw * (int)s_pct / 100;
        if (fill_w > 0) vg_rect(h, tx, sy + slide_h / 2 - 4, fill_w, 8, active);
        knob = tx + fill_w - 11;
        if (knob < tx - 11) knob = tx - 11;
        vg_rect(h, knob, sy + slide_h / 2 - 14, 22, 28, active);
        vg_rect(h, knob + 6, sy + slide_h / 2 - 8, 10, 16, ink);
        vg_text(h, x + bw - 20 - text_width(pct, d), sy + (slide_h - 7 * d) / 2, pct, d, active);
    }
    {
        const char *foot_s = "BACK";
        if (s_note == 1u) foot_s = "LOADING";
        else if (s_note == 2u) foot_s = "READY";
        else if (s_note == 3u) foot_s = "FAILED";
        else if (s_note == 4u) foot_s = brand_status();
        vg_rect(h, x + 8, y + bh - foot + 8, bw - 16, foot - 16, pro_live_tint(UI_C_BACK | 255u));
        vg_text(h, x + bw / 2 - text_width(foot_s, d) / 2, y + bh - foot + (foot - 7 * d) / 2, foot_s, d, s_note ? active : ink);
    }
    VG_SETFV(VG_CLEAR_COLOR, 4, (const float *)0x018a4680u);
#else
    (void)w; (void)h;
#endif
}
