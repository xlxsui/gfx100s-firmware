#pragma once
#include <stdint.h>
#include "pro_live_nd_dgo_hook.h"

enum { OPTD_OFF, OPTD_AUTO_1S_IS, OPTD_AUTO_HDR16,
       OPTD_TEST_EXP_ONLY, OPTD_TEST_DEFER_ONLY };
enum { OPTD_IDLE, OPTD_ARMED_PAIR, OPTD_HELD, OPTD_F1_WON, OPTD_F0_WON, OPTD_ABORTED,
       OPTD_REPLAY_ERROR };
enum { OPTD_DISARM, OPTD_TIMEOUT, OPTD_MODE_CHANGE, OPTD_F1_ERROR, OPTD_FUSION_ERROR };

/* DESK 7, selector 0 disarms, 1/2 arm two stock single shots, 0xffff queries.
 * 3 shifts only F0 and hands it straight to stock. 4 holds unmodified F0
 * for 1.5 s and replays it. Neither isolation mode requests another shot.
 * aux[0] = state | mode<<8, [1] = generation, [2] = F0 deferrals,
 * [3] = F1 wins | F0 wins<<16, [4] = timeouts | exposure splits<<16.
 * Packed counts are modulo 65536. Terminal states report mode OFF.
 * Generation is the upper 22 bits of the slot-local control word.
 * REPLAY_ERROR means a stale anchor or rejected queue send, never a win.
 * The owner must disarm and drain before replacing a slot. */
uint32_t optd_desk(uint32_t selector, uint32_t aux[5]);
void optd_tick(void);
/* Pin the live F0 job for the matching F1 compressor until all views are
 * retired. The owner must finish with F1 success or OPTD_FUSION_ERROR. */
uint32_t optd_begin_fusion(uint32_t job, uint32_t *f1_id);
/* RECMR high live table. The ownership pool ID is at +2.
 * The embedded 48-byte stock descriptor starts at +8. */
typedef struct {
    int16_t owner;
    uint8_t pool, sub;
    int16_t idx;
    uint16_t reserved;
    uint32_t meta[2];
    uint64_t active, alloc;
    uint32_t size, pitch, width, height, tail[2];
} LndLiveEntry;
_Static_assert(sizeof(LndLiveEntry) == 0x38, "RECMR stride");

uint64_t optd_resolve_anchor(const ProLndDgoOps *ops, uintptr_t anchor, uintptr_t job,
                             const ProRawBufDesc *b, const volatile LndLiveEntry *table,
                             unsigned count);
/* Return positive hundredths of EV and Q8 gain, or zero to veto fusion. */
unsigned optd_hdr_gain(uint16_t *gain);
int optd_fusion_valid(void);
uint32_t optd_release_f0_on_abort(uint32_t reason);
/* Only the fusion owner may call this after committing fused F1 data and
 * metadata. An F1 enqueue, a stock compression or a timer is insufficient. */
uint32_t optd_try_claim_f1_win(uint32_t f1_job_id);

/* Slot-local preferences never arm the one-shot control word on their own. */
unsigned optd_session_mode(void);
void optd_set_session_mode(unsigned mode);
int optd_session_should_trigger_es_gate(void);
extern uint32_t stills_still_streak;
extern uint32_t optd_control;
enum { OPTD_MODE_SHIFT=3 };
static inline unsigned optd_word_mode(uint32_t word) {
    return (word>>OPTD_MODE_SHIFT)&7;
}
static inline unsigned optd_mode(void) {
    return optd_word_mode(__atomic_load_n(&optd_control,__ATOMIC_ACQUIRE));
}
/* saved[0..5] is the S3 shim's private {r0-r3, ip, lr} frame. */
uint32_t optd_probe(unsigned site, uint32_t target, uint32_t *saved);
