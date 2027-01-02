#ifndef GFX_AI_MODELS_V4_H
#define GFX_AI_MODELS_V4_H
#include "ai_nn.h"

#define AI_MAX_DETS 8

typedef struct {
    i16 cx, cy, h;       /* 640x480 LiveView coords */
    u16 face_q8;         /* Face confidence [0..255] */
    u16 head_q8;         /* Head / back-of-head confidence [0..255] */
    i16 e0x, e0y;        /* img-right eye (subject LEFT -> output[0..1]) */
    i16 e1x, e1y;        /* img-left eye  (subject RIGHT -> output[2..3]) */
    u16 vis0_q8, vis1_q8;
} AiDetV4;

typedef struct {
    u16 face_q8;         /* Frontal/profile face confidence [0..255] */
    u16 head_q8;         /* Full-360 head / back-of-head confidence [0..255] */
    i16 cx, cy, h;       /* Refined 640x480 box */
    i16 e0x, e0y;        /* img-right eye (subject LEFT) */
    i16 e1x, e1y;        /* img-left eye  (subject RIGHT) */
    u16 vis0_q8;         /* e0 visibility [0..255] */
    u16 vis1_q8;         /* e1 visibility [0..255] */
} AiEyeHeadRes;

/* Reentrant EyeHead-V4 workspace (55.3 KB) — one instance per core! */
typedef struct {
    i8 buf_in[12288]  __attribute__((aligned(16))); /* 64x64x3 */
    i8 buf_a[16384]   __attribute__((aligned(16))); /* 32x32x16 */
    i8 buf_b[8192]    __attribute__((aligned(16))); /* 16x16x32 (F16) */
    i8 buf_c[8192]    __attribute__((aligned(16))); /* 16x16x32 (tmp) */
    i8 buf_d[3072]    __attribute__((aligned(16))); /* 8x8x48 (F8) */
    i8 buf_e[3072]    __attribute__((aligned(16))); /* 8x8x48 (tmp) */
    i8 buf_f[1024]    __attribute__((aligned(16))); /* 4x4x64 (F4) */
    i8 buf_head[3072] __attribute__((aligned(16))); /* 16x16x12 */
} AiEyeWs;

/* Core 1 workspace (118.6 KB) — holds FaceHeadDet-V4 OR fallback EyeHead-V4 */
typedef union {
    struct {
        i8 buf_in[57600]  __attribute__((aligned(16))); /* 160x120x3 */
        i8 buf_a[24000]   __attribute__((aligned(16))); /* 40x30x20 */
        i8 buf_b[12000]   __attribute__((aligned(16))); /* strip L0 (10560) OR P3 (10800) */
        i8 buf_c[10800]   __attribute__((aligned(16))); /* strip DW (2400) OR P3 tmp (10800) */
        i8 buf_d[4480]    __attribute__((aligned(16))); /* P4 (10x8x56) */
        i8 buf_e[4480]    __attribute__((aligned(16))); /* P4 tmp */
        i8 buf_head[3600] __attribute__((aligned(16))); /* 20x15x12 */
        AiDetV4 raw[24]   __attribute__((aligned(4)));  /* V4.6.3: off-stack (saves 480 B on TSK_FACE!) */
        AiDetV4 dets[AI_MAX_DETS] __attribute__((aligned(4))); /* V4.6.3: off-stack (saves 160 B!) */
    } fd;
    AiEyeWs eye;
} AiCore1Ws;

/* Lock-free Core 1 -> Core 3 handoff (single writer: Core 1; reader: Core 3) */
typedef struct {
    volatile u32 seq;        /* monotonic frame sequence written LAST after dmb */
    u32 tick;
    i16 face_cx, face_cy, face_h;
    u16 face_q8, head_q8;
    u16 out_eye[4];          /* fallback eyes if Core 1 ran EyeHead */
    u16 vis0, vis1;
    u8  valid;               /* 1 = active target */
    u8  eye_mode;            /* B(0x01C982B9): 1=Auto, 2=Right, 3=Left */
    u8  mode_flags;          /* bit0=locked, bit1=scanned, bit2=eye0, bit3=eye1, bit4=head_only, bit5=c3_active */
    u8  c1_ran_eye;          /* 1 = Core 1 already ran EyeHead this frame (Core 3 can just copy) */
    u32 last_cyc_c1;
    u32 mpidr_c1;
} Core1ToCore3;

/* Lock-free Core 3 -> Core 1 feedback (single writer: Core 3; reader: Core 1) */
typedef struct {
    volatile u32 seq;        /* equals c1.seq processed by Core 3, written LAST after dmb */
    u32 tick;
    i16 cx, cy, h;
    i16 e0x, e0y, e1x, e1y;
    u16 face_q8, head_q8;
    u16 vis0, vis1;
    u16 out_eye[4];
    u8  status;              /* 0=rejected, 1=eye_lock, 2=head_only_lock */
    u8  chosen_eye;
    u16 pad;
    u32 last_cyc_c3;
    u32 mpidr_c3;
} Core3ToCore1;

extern AiCore1Ws g_ws_c1;
extern AiEyeWs   g_ws_c3;
extern Core1ToCore3 g_c1_to_c3;
extern Core3ToCore1 g_c3_to_c1;

int  ai_run_faceheaddet_v4(const u8 *yyuv640, AiDetV4 *out_dets, int max_dets);
void ai_run_eyehead_v4(const u8 *yyuv640, int cx, int cy, int h, AiEyeHeadRes *res, AiEyeWs *ws);

void ai_tracker_v4_reset(int ax, int ay);
void ai_tracker_v4_c1_step(const u8 *yyuv640, int ax, int ay, u32 now_tick, u8 eye_mode);
int  ai_tracker_v4_c3_step(const u8 *yyuv640, const u8 *descriptor, u16 *output, u32 now_tick);

#endif
