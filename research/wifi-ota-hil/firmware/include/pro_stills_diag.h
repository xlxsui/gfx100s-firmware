#pragma once
#include <stdint.h>

/* Little-endian DIAG_EXT suffix. All fields are words, no packed loads. */
typedef struct {
    uint32_t sad0, sad, contrast;
    int32_t dx, dy;
    uint32_t edge, grade, velocity;
    int32_t droll;
    uint32_t reason;
} StillsCandidate;
typedef struct {
    uint32_t magic, stack[2], warnings[2];
    uint32_t received, sender, screens, reject, pyramid, dwell;
    uint32_t attempted, submitted, completed, hit, cancel;
    uint32_t generation, depth, align_us, accum_us, write_us;
    int32_t dx, dy;
    uint32_t sad0, sad;
    StillsCandidate frame[3];
    uint32_t dgo_generation, dgo_depth, dgo_us, gain0, gain1, clamp_delta, highlights;
    int32_t dgo_dx, dgo_dy;
    uint32_t dgo_sad0, dgo_sad;
    uint32_t af_generation, af_us[5], cores, valid;
} StillsDiag;
_Static_assert(sizeof(StillsDiag) == 74*4, "DIAG_EXT wire drift");
extern StillsDiag stills;
/* Slot-local observations since last HIL post. Keep the wire struct unchanged. */
extern uint32_t stills_ui_dir, stills_step_lr;
void stills_stack_sample(void);
uint32_t stills_eye_free(void);
extern uint32_t stills_u32_alloc;
void stills_af(unsigned stage);
extern uint32_t stills_epoch;
void stills_low(unsigned i, uint32_t bytes);
void stills_sample_ibis(uint32_t tick);
int stills_snapshot(void *dst);

static inline void stills_black_wave(volatile uint32_t *w) {
    *w++=0xc0810000; *w++=0; *w++=0xc0060000; *w++=0x4014e;
    for (unsigned col=304; col; --col) {
        *w++=0xd8c18000 | (__builtin_bitreverse32(col)>>23);
        for (unsigned i=0;i<15;i++) *w++=0xd8c10000;
    }
}
