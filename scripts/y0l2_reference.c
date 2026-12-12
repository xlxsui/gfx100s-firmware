/* Reference converter for opaque 2x2 Y0L2, restricted to 8-bit test samples stored
 * in the top eight of each 10-bit channel. Explicit little-endian words.
 * Layout: Linux v6.16 include/uapi/drm/drm_fourcc.h (DRM_FORMAT_Y0L2).
 * Python validates the dimensions and buffer lengths before passing the pointers. */
#include <stdint.h>
#include <stddef.h>
#include <string.h>

static void store_le32(uint8_t *p, uint32_t v) {
    for (unsigned i = 0; i < 4; ++i)
        p[i] = (uint8_t)(v >> (i * 8));
}
static uint32_t load_le32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static uint32_t word(uint8_t left, uint8_t chroma, uint8_t right) {
    return ((uint32_t)left << 2) | ((uint32_t)chroma << 12) |
           ((uint32_t)right << 22) | UINT32_C(0xc0000000);
}

void pack_y0l2(const uint8_t *plane, uint8_t *packed, size_t w, size_t h, size_t pitch) {
    size_t n = w * h;
    for (size_t y = 0; y < h; y += 2) {
        uint8_t *row = packed + y/2 * pitch;
        const uint8_t *top = plane + y*w;
        size_t chroma = y/2 * (w/2);
        for (size_t x = 0; x < w; x += 2) {
            store_le32(row + 4*x, word(top[x], plane[n + chroma + x/2], top[x+1]));
            store_le32(row + 4*x+4, word(top[w+x], plane[n+n/4 + chroma + x/2], top[w+x+1]));
        }
        memset(row + 4*w, 0xa5, pitch-4*w);
    }
}

void unpack_y0l2(const uint8_t *packed, uint8_t *plane, size_t w, size_t h, size_t pitch) {
    size_t n = w * h;
    for (size_t y = 0; y < h; y += 2) {
        const uint8_t *row = packed + y/2 * pitch;
        size_t chroma = y/2 * (w/2);
        uint8_t *top = plane + y*w;
        for (size_t x = 0; x < w; x += 2) {
            uint32_t a = load_le32(row + 4*x);
            uint32_t b = load_le32(row + 4*x+4);
            top[x] = (uint8_t)(a >> 2);
            top[x+1] = (uint8_t)(a >> 22);
            top[w+x] = (uint8_t)(b >> 2);
            top[w+x+1] = (uint8_t)(b >> 22);
            plane[n + chroma + x/2] = (uint8_t)(a >> 12);
            plane[n + n/4 + chroma + x/2] = (uint8_t)(b >> 12);
        }
    }
}
