/* SPDX-License-Identifier: GPL-2.0-only */
/* Public v34 eye search counters and asynchronous trace hook for GFX100S 2.13. */
#ifndef D342_PUBLIC_H
#define D342_PUBLIC_H
typedef u32 af3_u32;
#define GFX_EYE_BEGIN 76609860u
#define GFX_EYE_END 76609864u
#define GFX_AF3_LOG_EMIT 8954256u
#define WORD(at) (*(volatile af3_u32 *)(at))
static void trace(af3_u32 event, af3_u32 a, af3_u32 b, af3_u32 c, af3_u32 d) {
    ((void (*)(af3_u32, af3_u32, af3_u32, af3_u32, af3_u32))GFX_AF3_LOG_EMIT)(event, a, b, c, d);
}
#endif
