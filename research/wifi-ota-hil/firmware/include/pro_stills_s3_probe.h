#pragma once
#include <stdint.h>

typedef struct { uint32_t seed, current, a, b, limit; } Q99Profile;
typedef struct { uint16_t w, h; uint8_t cls, key; } Q99Row;
_Static_assert(sizeof(Q99Profile)==20 && sizeof(Q99Row)==6, "v2.13 JPEG ABI");

enum { S3_Q99_OFF=0xaf1b, S3_Q99_ON, S3_Q99_STATS };
static inline int s3_q99_selector(unsigned n) { return n-S3_Q99_OFF<=S3_Q99_STATS-S3_Q99_OFF; }
void gfx_v076_q99_desk(unsigned selector, uint32_t x[5]);
enum { S3_V071 = 0xaf10, S3_V071_COUNT = 11 };
enum { S3_SITES = 29, S3_CAP = 64, S3_EXTRA = 0x8000, S3_SUMMARY = 0xffff, S3_AF_BASE = 0xaf00 };

/* DESK 2, arg1 = age from newest. IDs are zero-based in S3_SITES order
 * (tools/stills_profile.py). Match seq_id on both pages across concurrent hits.
 *   age         seq<<8 | id, ts_us, w0, w1, w2
 *   age|0x8000  seq<<8 | id, w3, hits[id], id_flags, original target
 *   0xaf00..03  set slot-local AF mask and echo it in aux[0]. Bit 0 enables
 *               direct lock, bit 1 dim EV bias. Default 3, 0 for passive S3.
 *   0xaf10..17  telemetry, ES off/on, MON auto/+1.5/+2, LSRAW stock/fast
 *   0xaf18      slot 73 stock-zero reason-4 vetoes, fast locks, 0, 0, 0
 *               (read only, per-slot uint32 counts, independent of DESK 3)
 *   0xaf19/1a   A1 playback merge off/on, aux[2] bit 25, default off
 *   0xaf1b..1d  Q99 OFF / ON / read only. Cold default OFF. Independent
 *               slot-local samples: enabled, candidate calls, applied,
 *               last key | q<<8 | part<<16, last original seed.
 *   0xffff      head, exposure, recbf, darkaf, drops<<8 | 64
 * Each group packs a seen mask above a saturating 16-bit hit sum. Drops
 * count failed reservations, not normal wrap. Mask bits in ascending order
 * are IDs 0..7 for exposure, 8..13 then 27..28 for RECBF, 14..26 for AF.
 * DESK 3 requires arg1 == 0 and clears only the slot-local history.
 *
 * Payloads (packed fields listed low to high)
 *  0..3   P.H00:H46, P.H4C:B64, key bitmap, UI:dial:AF:search
 *  4..5   O.H0C:H0E before bypass, O.B21, key bitmap, UI:dial:AF:search
 *  6..7   Tv r3, SP+8, SP+0, UI:dial:AF:search
 *  8..10  job, J.WD48, J.WD4C, A.H0C:H1A (pre-write)
 * 11..13  job, ctx, descriptor PA lo, size (+18 hex). Descriptor = job+38.
 *         IDs 8..13 flags[15:8] cancel, 11..13 [23:16] kind, [31:24] PA hi.
 * 14..22  getter/owner handle or route a0, preview (route only), AF:search:SM46,
 *         key bitmap. Route flags[23:16] mode r2, [31:24] a1.
 * 23      phase exclusion BV, iris, zoom, mode (original SP+0)
 * 24      CDAF getter handle, zero, AF:search:SM46, key bitmap
 * 25      query 10F, SM20:SM17, AF:search:SM46, key bitmap. Flags[31:16]
 *         hybrid state before query. This event does not imply success.
 * 26      count:previous H0E, zoom:iris, AF:search:SM46, key bitmap.
 *         Flags[31:16] SM20 before history review. IDs 14..26 [15:8] dial.
 * 27      frames_target, frames_issued, pending:INPUT drive:RECCF drive:
 *         AE bracket count (bytes), frames_seq
 * 28      script:destination:pending:INPUT drive (bytes), RECBF context,
 *         target:issued (low halfwords), packet word 3. Null or unaligned
 *         packets give zero packet fields. Null descriptors give destination 0.
 */
/* DESK 7 has independent sequence numbers, hits and reset. Only IDs 8..13
 * and 27..28 advance it. Read 1000+age and 9000+age as for DESK 2. */
enum { S3_STICKY_CAP=16, S3_STICKY_PAGE=0x1000, S3_STICKY_CLEAR=0x1fff };
static inline int stills_s3_sticky_selector(unsigned s) {
#ifdef PRO_STILLS
    if (s-0xaf18u <= 2u) return 1; /* passive, replay, read only */
#endif
    return s==S3_STICKY_CLEAR || (s&~S3_EXTRA)-S3_STICKY_PAGE<S3_STICKY_CAP;
}
uint32_t stills_s3_sticky(unsigned selector, uint32_t aux[5]);
uint32_t stills_s3_desk(unsigned action, unsigned selector, uint32_t aux[5]);
