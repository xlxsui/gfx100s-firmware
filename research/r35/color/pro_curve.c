/* SPDX-License-Identifier: GPL-2.0-only */
#include "pro_curve.h"
#include "pro_font5x7.h"
#include "pro_ui_style.h"
#include "pro_live_tint.h"
#if !defined(__arm__)
#include "pro_overlay_text.h"
#endif

/* Same shooting box as the LUT list: y 64..688, header and BACK of 78 px.
 * The graph is a square a finger can hit. Tabs choose RGB or one colour. */
enum {
    BOX_X = 64, BOX_Y = 64, BOX_W = 896, BOX_H = 624,
    HEAD_H = 78, FOOT_H = 78, TAB_W = 160, HIT = 48, GAP = 4,
    KNOB = 14, KNOB_SEL = 18, GRAPH_PAD = 44
};

typedef struct { uint8_t x, y; } Pt;

static Pt s_pt[PRO_CURVE_CHANS][PRO_CURVE_MAX];
static uint8_t s_n[PRO_CURVE_CHANS];
static uint8_t s_ready, s_open, s_flush, s_chan, s_sel, s_drag, s_need_live;
static uint16_t s_sw = 1024, s_sh = 768;

static void kick(void) {
#if defined(__arm__)
    extern void gfx_pro_assist_refresh(void);
    gfx_pro_assist_refresh();
#endif
}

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

static void graph_of(int w, int h, int *gx, int *gy, int *gs) {
    int x, y, bw, bh, head, foot, side;
    box_of(w, h, &x, &y, &bw, &bh);
    head = scale(HEAD_H, h, 768);
    foot = scale(FOOT_H, h, 768);
    side = bh - head - foot - scale(GRAPH_PAD, h, 768);
    if (side > bw - scale(220, w, 1024)) side = bw - scale(220, w, 1024);
    *gs = side;
    *gx = x + scale(36, w, 1024);
    *gy = y + head + (bh - head - foot - side) / 2;
}

static void identity(uint32_t chan) {
    s_n[chan] = 2u;
    s_pt[chan][0].x = 0u; s_pt[chan][0].y = 0u;
    s_pt[chan][1].x = 255u; s_pt[chan][1].y = 255u;
}

static void ensure(void) {
    uint32_t c;
    if (s_ready) return;
    for (c = 0; c < PRO_CURVE_CHANS; ++c) identity(c);
    s_ready = 1u;
    s_sel = 0u;
}

static uint32_t straight(uint32_t chan) {
    return s_n[chan] == 2u && !s_pt[chan][0].x && !s_pt[chan][0].y
        && s_pt[chan][1].x == 255u && s_pt[chan][1].y == 255u;
}

uint32_t gfx_pro_curve_on(void) {
    uint32_t c;
    ensure();
    for (c = 0; c < PRO_CURVE_CHANS; ++c) if (!straight(c)) return 1u;
    return 0u;
}

uint32_t gfx_pro_curve_count(uint32_t chan) {
    ensure();
    return chan < PRO_CURVE_CHANS ? s_n[chan] : 0u;
}

void gfx_pro_curve_point(uint32_t chan, uint32_t i, uint8_t *x, uint8_t *y) {
    ensure();
    if (chan >= PRO_CURVE_CHANS || i >= s_n[chan] || !x || !y) return;
    *x = s_pt[chan][i].x;
    *y = s_pt[chan][i].y;
}

/* Q8 slope of one span. dx is at least GAP, so the product fits in 32 bits. */
static int slope_q8(int dy, int dx) {
    return dx ? (dy << 8) / dx : 0;
}

static int clamp_m(int m, int d) {
    int lim;
    if (!d) return 0;
    lim = 3 * d;
    if (d > 0) {
        if (m < 0) return 0;
        if (m > lim) return lim;
    } else {
        if (m > 0) return 0;
        if (m < lim) return lim;
    }
    return m;
}

/* Fritsch-Carlson tangents: the curve stays monotone and does not overshoot. */
static void tangents(uint32_t chan, int *m) {
    uint32_t n = s_n[chan], i;
    int d[PRO_CURVE_MAX];
    for (i = 0; i + 1u < n; ++i) {
        int dx = (int)s_pt[chan][i + 1u].x - (int)s_pt[chan][i].x;
        int dy = (int)s_pt[chan][i + 1u].y - (int)s_pt[chan][i].y;
        d[i] = slope_q8(dy, dx);
    }
    m[0] = d[0];
    m[n - 1u] = d[n - 2u];
    for (i = 1; i + 1u < n; ++i) {
        if (!d[i - 1u] || !d[i] || (d[i - 1u] < 0) != (d[i] < 0)) m[i] = 0;
        else m[i] = (d[i - 1u] + d[i]) / 2;
        m[i] = clamp_m(m[i], d[i - 1u]);
        m[i] = clamp_m(m[i], d[i]);
    }
    m[0] = clamp_m(m[0], d[0]);
    m[n - 1u] = clamp_m(m[n - 1u], d[n - 2u]);
}

/* Smooth spans through the points. Ends hold the first and last values.
 * All products stay inside 32 bits: Q8 t, Q8 slope, and dx at most 255. */
uint8_t gfx_pro_curve_eval(uint32_t chan, uint8_t x) {
    uint32_t i, n;
    int x0, x1, y0, y1, y, dx, t, t2, t3, h00, h10, h01, h11, m[PRO_CURVE_MAX], yq;
    ensure();
    if (chan >= PRO_CURVE_CHANS) return x;
    if (straight(chan)) return x;
    n = s_n[chan];
    if (x <= s_pt[chan][0].x) return s_pt[chan][0].y;
    if (x >= s_pt[chan][n - 1u].x) return s_pt[chan][n - 1u].y;
    for (i = 0; i + 1u < n && s_pt[chan][i + 1u].x < x; ++i) {}
    if (s_pt[chan][i].x == x) return s_pt[chan][i].y;
    x0 = s_pt[chan][i].x; y0 = s_pt[chan][i].y;
    x1 = s_pt[chan][i + 1u].x; y1 = s_pt[chan][i + 1u].y;
    dx = x1 - x0;
    if (dx <= 0) return (uint8_t)y1;
    tangents(chan, m);
    t = ((int)(x - x0) << 8) / dx;
    t2 = (t * t) >> 8;
    t3 = (t2 * t) >> 8;
    h00 = 2 * t3 - 3 * t2 + 256;
    h10 = t3 - 2 * t2 + t;
    h01 = -2 * t3 + 3 * t2;
    h11 = t3 - t2;
    yq = y0 * h00 + y1 * h01 + ((m[i] * dx) / 256) * h10 + ((m[i + 1u] * dx) / 256) * h11;
    y = (yq + (yq >= 0 ? 128 : -128)) / 256;
    if (y < 0) y = 0;
    if (y > 255) y = 255;
    return (uint8_t)y;
}

static uint8_t map_y(uint32_t chan, uint8_t y) {
    return gfx_pro_curve_eval(chan, gfx_pro_curve_eval(PRO_CURVE_RGB, y));
}

void gfx_pro_curve_apply(uint8_t *tone) {
    uint32_t c, i;
    if (!tone || !gfx_pro_curve_on()) return;
    for (c = 0; c < 3u; ++c) {
        uint8_t *k = tone + 62u * c;
        if (straight(PRO_CURVE_RGB) && straight(c + 1u)) continue;
        for (i = 0; i < 31u; ++i) {
            uint32_t y = (uint32_t)k[i * 2u] | (uint32_t)k[i * 2u + 1u] << 8;
            uint8_t y8;
            if (y > 16383u) y = 16383u;
            y8 = (uint8_t)((y * 255u + 8191u) / 16383u);
            y = (uint32_t)map_y(c + 1u, y8) * 16383u / 255u;
            k[i * 2u] = (uint8_t)y;
            k[i * 2u + 1u] = (uint8_t)(y >> 8);
        }
    }
}

static int find_x(uint32_t chan, uint8_t x) {
    uint32_t i;
    for (i = 0; i < s_n[chan]; ++i) if (s_pt[chan][i].x == x) return (int)i;
    return -1;
}

uint32_t gfx_pro_curve_add(uint32_t chan, uint8_t x, uint8_t y) {
    uint32_t i, n;
    ensure();
    if (chan >= PRO_CURVE_CHANS) return 0u;
    n = s_n[chan];
    if (n >= PRO_CURVE_MAX) return 0u;
    if (find_x(chan, x) >= 0) return 0u;
    for (i = 0; i < n && s_pt[chan][i].x < x; ++i) {}
    if (i && x < s_pt[chan][i - 1u].x + GAP) return 0u;
    if (i < n && s_pt[chan][i].x < x + GAP) return 0u;
    for (n = s_n[chan]; n > i; --n) s_pt[chan][n] = s_pt[chan][n - 1u];
    s_pt[chan][i].x = x;
    s_pt[chan][i].y = y;
    s_n[chan]++;
    s_sel = (uint8_t)i;
    return 1u;
}

uint32_t gfx_pro_curve_move(uint32_t chan, uint32_t i, uint8_t x, uint8_t y) {
    ensure();
    if (chan >= PRO_CURVE_CHANS || i >= s_n[chan]) return 0u;
    if (!i) x = s_pt[chan][0].x;
    else if (i + 1u == s_n[chan]) x = s_pt[chan][i].x;
    else {
        if (x < s_pt[chan][i - 1u].x + GAP) x = (uint8_t)(s_pt[chan][i - 1u].x + GAP);
        if (x + GAP > s_pt[chan][i + 1u].x) x = (uint8_t)(s_pt[chan][i + 1u].x - GAP);
    }
    s_pt[chan][i].x = x;
    s_pt[chan][i].y = y;
    s_sel = (uint8_t)i;
    return 1u;
}

uint32_t gfx_pro_curve_del(uint32_t chan, uint32_t i) {
    uint32_t n;
    ensure();
    if (chan >= PRO_CURVE_CHANS || i == 0u || i + 1u >= s_n[chan]) return 0u;
    for (n = i; n + 1u < s_n[chan]; ++n) s_pt[chan][n] = s_pt[chan][n + 1u];
    s_n[chan]--;
    if (s_sel >= s_n[chan]) s_sel = (uint8_t)(s_n[chan] - 1u);
    return 1u;
}

void gfx_pro_curve_reset(uint32_t chan) {
    ensure();
    if (chan < PRO_CURVE_CHANS) identity(chan);
    s_sel = 0u;
}

void gfx_pro_curve_export(uint8_t n[PRO_CURVE_CHANS], uint8_t pt[PRO_CURVE_CHANS][PRO_CURVE_MAX][2]) {
    uint32_t c, i;
    ensure();
    if (!n || !pt) return;
    for (c = 0; c < PRO_CURVE_CHANS; ++c) {
        n[c] = s_n[c];
        for (i = 0; i < s_n[c]; ++i) {
            pt[c][i][0] = s_pt[c][i].x;
            pt[c][i][1] = s_pt[c][i].y;
        }
    }
}

uint32_t gfx_pro_curve_import(const uint8_t n[PRO_CURVE_CHANS],
                             const uint8_t pt[PRO_CURVE_CHANS][PRO_CURVE_MAX][2]) {
    uint32_t c, i;
    if (!n || !pt) return 0u;
    for (c = 0; c < PRO_CURVE_CHANS; ++c) {
        if (n[c] < 2u || n[c] > PRO_CURVE_MAX) return 0u;
        if (pt[c][0][0] != 0u || pt[c][n[c] - 1u][0] != 255u) return 0u;
        for (i = 1; i < n[c]; ++i) if (pt[c][i][0] < pt[c][i - 1u][0] + GAP) return 0u;
    }
    for (c = 0; c < PRO_CURVE_CHANS; ++c) {
        s_n[c] = n[c];
        for (i = 0; i < n[c]; ++i) {
            s_pt[c][i].x = pt[c][i][0];
            s_pt[c][i].y = pt[c][i][1];
        }
    }
    s_ready = 1u;
    s_sel = 0u;
    s_need_live = 1u;
    return 1u;
}

static void save_look(void) {
    extern void pro_card_look_dirty(void) __attribute__((weak));
    if (pro_card_look_dirty) pro_card_look_dirty();
}

static void close_box(void) {
    if (!s_open) return;
    s_open = 0u;
    s_drag = 0u;
    s_flush = 3u;
    save_look();
    kick();
}

void gfx_pro_curve_close(void) { close_box(); }

static void mark_live(void) {
    s_need_live = 1u;
    kick();
}

/* Live View rebuilds its stage block at 0x0218D9A8, then writes the picture
 * with the mask at cfg+0x74. The tone hook runs inside that rebuild. */
uint32_t gfx_pro_curve_open_now(void) { return s_open; }

uint32_t gfx_pro_curve_need_frame(void) { return s_open || s_flush; }

uint32_t gfx_pro_curve_swipe(void) {
    extern uint32_t gfx_pro_lut_pick_open_now(void) __attribute__((weak));
    if (gfx_pro_lut_pick_open_now && gfx_pro_lut_pick_open_now()) return 0u;
    ensure();
    if (s_open) return 1u;
    s_open = 1u;
    s_flush = 0u;
    s_drag = 0u;
    s_chan = PRO_CURVE_RGB;
    s_sel = 0u;
    kick();
    return 1u;
}

void gfx_pro_curve_poll(void) {
#if defined(__arm__)
    if (s_open && *(const volatile uint8_t *)0x01B08A24u) close_box();
#endif
}

static int hit_rad(int w) {
    int r = scale(HIT, w, 1024);
    return r < 32 ? 32 : r;
}

static int knob_r(int w, int sel) {
    int r = scale(sel ? KNOB_SEL : KNOB, w, 1024);
    return r < 8 ? 8 : r;
}

static int hit_point(int x, int y, int gx, int gy, int gs) {
    uint32_t i;
    int hit = hit_rad((int)s_sw);
    int best = -1, best_d = hit * hit + 1;
    for (i = 0; i < s_n[s_chan]; ++i) {
        int px = gx + s_pt[s_chan][i].x * gs / 255;
        int py = gy + gs - s_pt[s_chan][i].y * gs / 255;
        int dx = x - px, dy = y - py, d = dx * dx + dy * dy;
        if (d < best_d) { best_d = d; best = (int)i; }
    }
    return best_d <= hit * hit ? best : -1;
}

static void xy_of(int x, int y, int gx, int gy, int gs, uint8_t *ox, uint8_t *oy) {
    int vx = (x - gx) * 255 / (gs ? gs : 1);
    int vy = (gy + gs - y) * 255 / (gs ? gs : 1);
    if (vx < 0) vx = 0;
    if (vx > 255) vx = 255;
    if (vy < 0) vy = 0;
    if (vy > 255) vy = 255;
    *ox = (uint8_t)vx;
    *oy = (uint8_t)vy;
}

void gfx_pro_curve_touch(uint32_t ev, const uint32_t *p) {
    int x, y, bx, by, bw, bh, head, foot, tab, gx, gy, gs, hit;
    uint8_t cx, cy;
    if (!s_open || !p) return;
    ensure();
    x = (int)p[1];
    y = (int)p[2];
    if (s_sw && s_sh) { x = x * (int)s_sw / 1024; y = y * (int)s_sh / 768; }
    box_of((int)s_sw, (int)s_sh, &bx, &by, &bw, &bh);
    head = scale(HEAD_H, (int)s_sh, 768);
    foot = scale(FOOT_H, (int)s_sh, 768);
    tab = scale(TAB_W, (int)s_sw, 1024);
    graph_of((int)s_sw, (int)s_sh, &gx, &gy, &gs);
    if (ev == 0xB00Du || ev == 0xB011u) {                    /* press or drag */
        hit = hit_point(x, y, gx, gy, gs);
        if (ev == 0xB00Du) s_drag = hit >= 0;
        if (s_drag && (hit >= 0 || ev == 0xB011u)) {
            if (hit >= 0) s_sel = (uint8_t)hit;
            xy_of(x, y, gx, gy, gs, &cx, &cy);
            gfx_pro_curve_move(s_chan, s_sel, cx, cy);
            mark_live();
        }
        return;
    }
    if (ev == 0xB00Cu || ev == 0xB015u) { if (s_drag) save_look(); s_drag = 0u; return; }
    if (ev == 0xB00Eu) {                                    /* long press deletes */
        hit = hit_point(x, y, gx, gy, gs);
        if (hit > 0) { gfx_pro_curve_del(s_chan, (uint32_t)hit); mark_live(); save_look(); }
        return;
    }
    if (ev != 0xB00Fu && ev != 0xB010u) return;
    s_drag = 0u;
    if (x < bx || y < by || x >= bx + bw || y >= by + bh) { close_box(); return; }
    if (y >= by + bh - foot) {
        int col = (x - bx) * 3 / bw;
        if (col <= 0) gfx_pro_curve_reset(s_chan);
        else if (col == 1) gfx_pro_curve_del(s_chan, s_sel);
        else close_box();
        mark_live();
        if (col < 2) save_look();
        return;
    }
    if (y < by + head) {
        int t = (x - bx) / (tab ? tab : 1);
        if (t >= 0 && t < 4) { s_chan = (uint8_t)t; s_sel = 0u; kick(); }
        return;
    }
    hit = hit_point(x, y, gx, gy, gs);
    if (hit >= 0) { s_sel = (uint8_t)hit; kick(); return; }
    if (x >= gx && y >= gy && x < gx + gs && y < gy + gs) {
        xy_of(x, y, gx, gy, gs, &cx, &cy);
        gfx_pro_curve_add(s_chan, cx, cy);
        mark_live();
        save_look();
    }
}

static uint32_t chan_col(uint32_t chan) {
    if (chan == PRO_CURVE_R) return pro_live_tint(UI_C_ALERT | 255u);
    if (chan == PRO_CURVE_G) return pro_live_tint(UI_C_LOCKED | 255u);
    if (chan == PRO_CURVE_B) return pro_live_tint(UI_C_ACTIVE | 255u);
    return pro_live_tint(UI_C_TEXT | 255u);
}

static void put_num(char *s, uint8_t v) {
    s[0] = (char)('0' + v / 100u);
    s[1] = (char)('0' + (v / 10u) % 10u);
    s[2] = (char)('0' + v % 10u);
    s[3] = 0;
    if (s[0] == '0') { s[0] = s[1]; s[1] = s[2]; s[2] = 0; }
    if (s[0] == '0' && s[1]) { s[0] = s[1]; s[1] = 0; }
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

static void plot(uint32_t *fb, int stride, int W, int H, int x, int y, uint32_t col) {
    fill(fb, stride, W, H, x, y, 2, 2, col);
}
#endif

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
    VG_CLEAR(x, H - y - h, w, h);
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

static const char *tab_name(uint32_t chan) {
    return chan == PRO_CURVE_R ? "R" : chan == PRO_CURVE_G ? "G" : chan == PRO_CURVE_B ? "B" : "RGB";
}

void gfx_pro_curve_draw(uint32_t *fb, int stride, int w, int h) {
#if !defined(__arm__)
    int x, y, bw, bh, d, i, head, foot, tab, gx, gy, gs, px, py;
    uint32_t bg, ink, quiet, active, col;
    char num[4];
    if (!fb || stride < w || w < 320 || h < 240) return;
    s_sw = (uint16_t)w;
    s_sh = (uint16_t)h;
    if (!s_open) return;
    ensure();
    box_of(w, h, &x, &y, &bw, &bh);
    d = text_dot(w);
    bg = pro_live_tint(UI_C_BACK | 230u);
    ink = pro_live_tint(UI_C_TEXT | 255u);
    quiet = pro_live_tint(UI_C_QUIET | 255u);
    active = pro_live_tint(UI_C_ACTIVE | 255u);
    head = scale(HEAD_H, h, 768);
    foot = scale(FOOT_H, h, 768);
    tab = scale(TAB_W, w, 1024);
    graph_of(w, h, &gx, &gy, &gs);
    col = chan_col(s_chan);
    fill(fb, stride, w, h, x, y, bw, bh, bg);
    fill(fb, stride, w, h, x, y, bw, 3, ink);
    fill(fb, stride, w, h, x, y + bh - 3, bw, 3, ink);
    fill(fb, stride, w, h, x, y, 3, bh, ink);
    fill(fb, stride, w, h, x + bw - 3, y, 3, bh, ink);
    fill(fb, stride, w, h, x, y + head - 2, bw, 2, quiet);
    fill(fb, stride, w, h, x, y + bh - foot, bw, 2, quiet);
    for (i = 0; i < 4; i++) {
        int tx = x + i * tab;
        if ((uint32_t)i == s_chan) fill(fb, stride, w, h, tx + 8, y + 8, tab - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        text(fb, stride, w, h, tx + tab / 2 - text_width(tab_name((uint32_t)i), d) / 2,
             y + (head - 7 * d) / 2, tab_name((uint32_t)i), d, (uint32_t)i == s_chan ? chan_col((uint32_t)i) : quiet);
    }
    fill(fb, stride, w, h, gx, gy, gs, gs, pro_live_tint(UI_C_BACK | 255u));
    fill(fb, stride, w, h, gx, gy, gs, 2, quiet);
    fill(fb, stride, w, h, gx, gy + gs - 2, gs, 2, quiet);
    fill(fb, stride, w, h, gx, gy, 2, gs, quiet);
    fill(fb, stride, w, h, gx + gs - 2, gy, 2, gs, quiet);
    for (i = 1; i < 4; i++) {
        fill(fb, stride, w, h, gx + i * gs / 4, gy, 1, gs, quiet);
        fill(fb, stride, w, h, gx, gy + i * gs / 4, gs, 1, quiet);
    }
    for (i = 0; i < gs; i++) {
        uint8_t v = gfx_pro_curve_eval(s_chan, (uint8_t)(i * 255 / (gs > 1 ? gs - 1 : 1)));
        plot(fb, stride, w, h, gx + i, gy + gs - 1 - v * (gs - 1) / 255, col);
        plot(fb, stride, w, h, gx + i, gy + gs - 1 - i * (gs - 1) / (gs > 1 ? gs - 1 : 1), quiet);
    }
    for (i = 0; i < s_n[s_chan]; i++) {
        int r = knob_r(w, (uint32_t)i == s_sel);
        px = gx + s_pt[s_chan][i].x * gs / 255;
        py = gy + gs - s_pt[s_chan][i].y * gs / 255;
        fill(fb, stride, w, h, px - r, py - r, r * 2 + 1, r * 2 + 1, (uint32_t)i == s_sel ? active : col);
        fill(fb, stride, w, h, px - r + 4, py - r + 4, r * 2 - 7, r * 2 - 7, bg);
    }
    text(fb, stride, w, h, gx + gs + 24, gy + 8, "IN", d, quiet);
    put_num(num, s_pt[s_chan][s_sel].x);
    text(fb, stride, w, h, gx + gs + 24, gy + 8 + 10 * d, num, d, ink);
    text(fb, stride, w, h, gx + gs + 24, gy + 8 + 24 * d, "OUT", d, quiet);
    put_num(num, s_pt[s_chan][s_sel].y);
    text(fb, stride, w, h, gx + gs + 24, gy + 8 + 34 * d, num, d, ink);
    text(fb, stride, w, h, gx + gs + 24, gy + gs - 20 * d, "TAP ADD", d, quiet);
    text(fb, stride, w, h, gx + gs + 24, gy + gs - 10 * d, "DRAG MOVE", d, quiet);
    {
        const char *lab[3] = { "RESET", "DEL", "BACK" };
        int fw = bw / 3;
        for (i = 0; i < 3; i++) {
            fill(fb, stride, w, h, x + i * fw + 8, y + bh - foot + 8, fw - 16, foot - 16, pro_live_tint(UI_C_BACK | 255u));
            text(fb, stride, w, h, x + i * fw + fw / 2 - text_width(lab[i], d) / 2,
                 y + bh - foot + (foot - 7 * d) / 2, lab[i], d, i == 2 ? ink : active);
        }
    }
#else
    (void)fb; (void)stride; (void)w; (void)h;
#endif
}

void gfx_pro_curve_vg(int w, int h) {
#if defined(__arm__)
    int x, y, bw, bh, d, i, head, foot, tab, gx, gy, gs, px, py;
    uint32_t bg, ink, quiet, active, col;
    char num[4];
    if (w < 320 || h < 240) return;
    if (!s_open) {
        if (s_flush) s_flush--;
        return;
    }
    ensure();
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
    foot = scale(FOOT_H, h, 768);
    tab = scale(TAB_W, w, 1024);
    graph_of(w, h, &gx, &gy, &gs);
    col = chan_col(s_chan);
    vg_rect(h, x, y, bw, bh, bg);
    vg_rect(h, x, y, bw, 3, ink);
    vg_rect(h, x, y + bh - 3, bw, 3, ink);
    vg_rect(h, x, y, 3, bh, ink);
    vg_rect(h, x + bw - 3, y, 3, bh, ink);
    vg_rect(h, x, y + head - 2, bw, 2, quiet);
    vg_rect(h, x, y + bh - foot, bw, 2, quiet);
    for (i = 0; i < 4; i++) {
        int tx = x + i * tab;
        if ((uint32_t)i == s_chan) vg_rect(h, tx + 8, y + 8, tab - 16, head - 16, pro_live_tint(UI_C_BACK | 255u));
        vg_text(h, tx + tab / 2 - text_width(tab_name((uint32_t)i), d) / 2,
                y + (head - 7 * d) / 2, tab_name((uint32_t)i), d, (uint32_t)i == s_chan ? chan_col((uint32_t)i) : quiet);
    }
    vg_rect(h, gx, gy, gs, gs, pro_live_tint(UI_C_BACK | 255u));
    vg_rect(h, gx, gy, gs, 2, quiet);
    vg_rect(h, gx, gy + gs - 2, gs, 2, quiet);
    vg_rect(h, gx, gy, 2, gs, quiet);
    vg_rect(h, gx + gs - 2, gy, 2, gs, quiet);
    for (i = 1; i < 4; i++) {
        vg_rect(h, gx + i * gs / 4, gy, 1, gs, quiet);
        vg_rect(h, gx, gy + i * gs / 4, gs, 1, quiet);
    }
    for (i = 0; i < gs; i += 2) {
        uint8_t v = gfx_pro_curve_eval(s_chan, (uint8_t)(i * 255 / (gs > 1 ? gs - 1 : 1)));
        vg_rect(h, gx + i, gy + gs - 1 - v * (gs - 1) / 255, 2, 2, col);
        vg_rect(h, gx + i, gy + gs - 1 - i * (gs - 1) / (gs > 1 ? gs - 1 : 1), 2, 2, quiet);
    }
    for (i = 0; i < s_n[s_chan]; i++) {
        int r = knob_r(w, (uint32_t)i == s_sel);
        px = gx + s_pt[s_chan][i].x * gs / 255;
        py = gy + gs - s_pt[s_chan][i].y * gs / 255;
        vg_rect(h, px - r, py - r, r * 2 + 1, r * 2 + 1, (uint32_t)i == s_sel ? active : col);
        vg_rect(h, px - r + 4, py - r + 4, r * 2 - 7, r * 2 - 7, bg);
    }
    vg_text(h, gx + gs + 24, gy + 8, "IN", d, quiet);
    put_num(num, s_pt[s_chan][s_sel].x);
    vg_text(h, gx + gs + 24, gy + 8 + 10 * d, num, d, ink);
    vg_text(h, gx + gs + 24, gy + 8 + 24 * d, "OUT", d, quiet);
    put_num(num, s_pt[s_chan][s_sel].y);
    vg_text(h, gx + gs + 24, gy + 8 + 34 * d, num, d, ink);
    vg_text(h, gx + gs + 24, gy + gs - 20 * d, "TAP ADD", d, quiet);
    vg_text(h, gx + gs + 24, gy + gs - 10 * d, "DRAG MOVE", d, quiet);
    {
        const char *lab[3] = { "RESET", "DEL", "BACK" };
        int fw = bw / 3;
        for (i = 0; i < 3; i++) {
            vg_rect(h, x + i * fw + 8, y + bh - foot + 8, fw - 16, foot - 16, pro_live_tint(UI_C_BACK | 255u));
            vg_text(h, x + i * fw + fw / 2 - text_width(lab[i], d) / 2,
                    y + bh - foot + (foot - 7 * d) / 2, lab[i], d, i == 2 ? ink : active);
        }
    }
    VG_SETFV(VG_CLEAR_COLOR, 4, (const float *)0x018a4680u);
#else
    (void)w; (void)h;
#endif
}
