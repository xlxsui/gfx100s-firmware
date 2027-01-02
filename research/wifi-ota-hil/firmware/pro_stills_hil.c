#include "pro_stills_hil.h"
#include "pro_stills_s3_probe.h"
#include "pro_stills_optd.h"
#include "pro_stills_diag.h"
#include "pro_dgo_align.h"
#include "pro_soft_sleep.h"
#include "pro_native_menus.h"
#include "pro_ai_vision.h"
#include "pro_live_nd_dgo_hook.h"

uint32_t hil_enter_sleep_req;
extern void stills_hil_snapshot(GfxProSoftSleepHwSnapshot *);
extern uint32_t stills_hil_trace(uint32_t *);
extern int stills_hil_step(int);
extern uint32_t stills_hil_route(unsigned error);
extern void gfx_pro_pb_hil_diag(uint32_t *);
extern void gfx_pro_pb_hil_resz(uint32_t *);
extern uint32_t gfx_pro_m1_is_burst_or_stack_busy(void);

enum { PLAY=1, AFC, CAPTURE, SLEEP, MENU, DESK };
enum { START, WAIT_UI, STEP, HOLD, GAP, SETTLE, SHOT, DWELL, WAKE, RETURN_REC };

/* Single writer (gfx-ota), no slot-local pointers. UI publishes the time
 * at panel restore. The Wi-Fi worker only reads desk_standby. */
typedef struct {
    Gxo1HilTestReq q;
    Gxo1HilTestRes r;
    uint32_t start, since, phase, samples[32], n, base, epoch, wake_us;
    uint8_t desk_standby, unsent, cleanup, seen;
} Hil;
_Static_assert(sizeof(Hil)==272, "shared HIL ABI");
__attribute__((section(".pro_shared_state"))) Hil g_stills_hil;
#define h g_stills_hil

#ifndef PRO_SOFT_SLEEP_HOST_TEST
#define BYTE_AT(a) (*(volatile uint8_t *)(a))
#define WORD_AT(a) (*(const volatile uint32_t *)(a))
#define bkup_param_get ((uint32_t (*)(uint32_t,uint32_t))0x01021470)
#define bkup_param_set ((void (*)(uint32_t,uint32_t,uint32_t))0x01021450)
#define INPUT_SET(addr,v) ((void (*)(uint8_t))(addr))(v)
#define input_resync ((void (*)(uint32_t))0x01195ba0)
#define sctrl_input_sync ((int (*)(void))0x020bd550)
static int post(unsigned id, unsigned sub) {
    return ((int (*)(unsigned,unsigned))0x0115a664)(id,sub);
}
static int socket_busy(void) {
    const ProOtaSharedState *st=(const void *)PRO_OTA_SHARED_ADDR;
    return __atomic_load_n(&st->in_sock_io,__ATOMIC_ACQUIRE);
}
static int die(void) {
    if (BYTE_AT(0x01878108)!=2) return 10000; /* fail closed before TSENS init */
    uint32_t raw=*(volatile uint32_t *)0xfff47834;
    return ((int32_t)(raw<<20)>>20)*5/4;
}
#endif

/* Slot-local undo only. $BACKUP resolves the active custom bank and its
 * shutter enum can differ from the live $INPUT value (e.g. 3 -> 4). */
typedef struct {
    uint8_t level[4]; /* operation, focus, timer, shutter */
    uint8_t in_sht, sht, manner, evol, afled, saved;
} EsSettings;
static EsSettings s_es_save;
static const uint16_t level_id[]={0x107,0x108,0x109,0x10c};

static uint32_t pack_bytes(uint8_t a,uint8_t b,uint8_t c,uint8_t d) {
    return a | (b<<8) | (c<<16) | ((uint32_t)d<<24);
}

/* Four one-byte settings in HIL wire order (little endian). */
static void es_levels(uint8_t *out) {
    for (unsigned i=0; i<4; ++i) out[i]=bkup_param_get(level_id[i],0);
}

static __attribute__((noinline)) void es_apply(const EsSettings *v) {
    bkup_param_set(0x5e1,v->sht,0);
    INPUT_SET(0x0115d9c8,v->in_sht);
    for (unsigned i=0; i<4; ++i)
        bkup_param_set(level_id[i],v->level[i],0);
    bkup_param_set(0x67c,v->manner,0);
    INPUT_SET(0x0115b330,v->manner);
    INPUT_SET(0x0115ef1c,v->evol);
    INPUT_SET(0x0115f04c,v->afled);
    input_resync(0);
    sctrl_input_sync();
}

static __attribute__((noinline)) unsigned desk_es(unsigned enter,uint32_t *x) {
    if (!s_es_save.saved) {
        if (!enter) return HIL_ST_ERR_MODE;
        s_es_save.sht=bkup_param_get(0x5e1,0);
        s_es_save.in_sht=BYTE_AT(0x01c97f42);
        s_es_save.manner=bkup_param_get(0x67c,0);
        es_levels(s_es_save.level);
        s_es_save.evol=BYTE_AT(0x01c97f70);
        s_es_save.afled=BYTE_AT(0x01c97f72);
        s_es_save.saved=1;
    }

    /* OFF is 2 in all four backup enums, 0 for live shutter volume. */
    static const EsSettings silent={.level={2,2,2,2},.in_sht=1,.sht=1,.manner=1};
    es_apply(enter ? &silent : &s_es_save);

    x[0]=pack_bytes(BYTE_AT(0x01c97f42),bkup_param_get(0x5e1,0),
                    BYTE_AT(0x01c983fb),BYTE_AT(0x01c97f70));
    es_levels((uint8_t *)&x[1]);
    if (enter) {
        x[2]=pack_bytes(s_es_save.in_sht,s_es_save.sht,s_es_save.manner,s_es_save.evol);
        __builtin_memcpy(x+3,s_es_save.level,4);
        x[4]=pack_bytes(BYTE_AT(0x01c98458),bkup_param_get(0x5e6,0),s_es_save.afled,1);
    } else s_es_save.saved=0;
    return HIL_ST_OK;
}

static unsigned desk_cfg(uint32_t offset,uint32_t *x) {
    uint32_t base=WORD_AT(0x018c3cf0u);
    if (base<0x01000000u || base>=0x80000000u || (base&3u)) return HIL_ST_ERR_MODE;
    for (unsigned i=0; i<4; ++i) x[i]=WORD_AT(base+offset+4*i);
    x[4]=base;
    return HIL_ST_OK;
}

/* HWP2 usbc_pd is VBUS. 01878F72 is the DC coupler, including boot debounce. */
static int powered(void) {
    return BYTE_AT(0x01878f68) && (BYTE_AT(0x01878f84)&16);
}
uint32_t gfx_pro_stills_hil_desk_standby_poll_ok(void) {
    return __atomic_load_n(&h.desk_standby,__ATOMIC_ACQUIRE) && powered();
}
uint32_t gfx_pro_stills_hil_usbc_pd(void) {
    return powered() ? 1u : 0u;
}
void stills_hil_woke(void) {
    __atomic_store_n(&h.wake_us,stills_now_us(),__ATOMIC_RELEASE);
}
uint32_t gfx_pro_stills_hil_running(void) {
    return h.r.status==HIL_ST_RUNNING || h.cleanup;
}
const Gxo1HilTestRes *gfx_pro_stills_hil_has_unsent_result(void) {
    return h.unsent ? &h.r : 0;
}
void gfx_pro_stills_hil_mark_sent(void) { h.unsent=0; }

static unsigned clamp(unsigned v,unsigned def,unsigned lo,unsigned hi) {
    return !v ? def : v<lo ? lo : v>hi ? hi : v;
}
static unsigned guard(GfxProSoftSleepHwSnapshot *s) {
    stills_hil_snapshot(s);
    int t=die();
    h.r.die_c_x10=t;
    if (t>=(int)h.q.max_temp_c*10 || s->pwb_therm_warn || s->batt_therm_sts>=2 ||
        s->batt_temp_c>=50) return HIL_ST_ERR_THERMAL;
    unsigned op=h.q.op;
    if (((op==CAPTURE && (!s->batt_gauge_valid || s->batt_soc_pct<15)) ||
         (op==DESK && h.q.arg0==1)) && !powered()) return HIL_ST_ERR_BATT;
    if (s->key_power_off_latched || s->movie_rec_active || BYTE_AT(0x01b08a24) ||
        (s->ui_mode!=3 && s->ui_mode!=4) ||
        ((op==CAPTURE || op==AFC) && s->ui_mode!=3) ||
        (gfx_pro_soft_sleep_is_sleeping() && op!=DESK && op!=SLEEP)) return HIL_ST_ERR_MODE;
    if (h.phase!=SHOT) {
        if (s->ui_mode_busy && !(op==PLAY && h.phase!=START)) return HIL_ST_ERR_BUSY;
        unsigned full_io = op==CAPTURE || ((op==SLEEP || (op==DESK && h.q.arg0)) && h.phase==START);
        if ((full_io ? s->sd_write_active : gfx_pro_media_recording_bits()) ||
            gfx_pro_m1_is_burst_or_stack_busy()) return HIL_ST_ERR_BUSY;
    }
    return 0;
}

uint32_t gfx_pro_stills_hil_submit(const Gxo1HilTestReq *q) {
    unsigned op=q->op;
    if (!q->test_id || q->reserved || op-1>=DESK) return HIL_ST_ERR_ARG;
    if (h.q.test_id && (int32_t)(q->test_id-h.q.test_id)<=0) return HIL_ST_ERR_DUP;
    if (gfx_pro_stills_hil_running() || h.unsent) return HIL_ST_ERR_BUSY;
    if (op==CAPTURE && q->arm_magic!=0x53485554) return HIL_ST_ERR_MAGIC;
    static const uint8_t count[]={7,3,2,2};
    unsigned group=q->arg0-0x7d5;
    if (op==MENU && (group>=4 || q->arg1>=count[group])) return HIL_ST_ERR_ARG;

    /* Positive minima use defaults and clamping. Zero minima are strict
     * selectors (never clamp an invalid mode into a shutter request). */
    static const struct { uint16_t def,lo,hi; } limits[DESK][3]={
        [PLAY-1]    = {{10,1,32}, {250,80,1000}, {0,0,9}},
        [AFC-1]     = {{3,1,10}, {1500,300,5000}, {500,200,2000}},
        [CAPTURE-1] = {{0,0,5}, {300,100,2000}, {12000,2000,20000}},
        [SLEEP-1]   = {{2000,500,10000}, {0,0,1}},
        [DESK-1]    = {{0,0,7}},
    };
    /* DESK selectors and the 16-byte $CFG window use full-width arg1. */
    if (op==DESK && q->arg0==2 && q->arg1!=S3_SUMMARY &&
        q->arg1-S3_AF_BASE>=4 && q->arg1-S3_V071>=S3_V071_COUNT &&
        (q->arg1 & ~S3_EXTRA)>=S3_CAP) return HIL_ST_ERR_ARG;
    if (op==DESK && q->arg0==3 && q->arg1) return HIL_ST_ERR_ARG;
    if (op==DESK && q->arg0==7 && q->arg1>OPTD_TEST_DEFER_ONLY && q->arg1!=0xffff &&
        !stills_s3_sticky_selector(q->arg1)) return HIL_ST_ERR_ARG;
    if (op==DESK && q->arg0==6 &&
        ((q->arg1&3u) || q->arg1>0x1fff0u)) return HIL_ST_ERR_ARG;
    /* Only selectors 8/9 opt in. Preserve 0..3 and reject 4..7. */
    if (op==PLAY && q->arg2>=4 && q->arg2<8) return HIL_ST_ERR_ARG;
    Gxo1HilTestReq req=*q;
    for (unsigned i=0; i<3; ++i) {
        const unsigned lo=limits[op-1][i].lo, hi=limits[op-1][i].hi;
        unsigned v=req.args[i];
        if (lo) req.args[i]=clamp(v,limits[op-1][i].def,lo,hi);
        else if (hi && v>hi) return HIL_ST_ERR_ARG;
    }
    h.q=req;
    h.q.max_temp_c=clamp(q->max_temp_c,70,40,75);
    __builtin_memset(&h.r,0,sizeof(h.r));
    /* Complete telemetry and Option D control synchronously. Bypass guard, tick, standby and
     * the wake/cleanup path entirely, even with a sleeping display. */
    if (op==DESK && (q->arg0==2 || q->arg0==3 || q->arg0==7)) {
        unsigned rc;
        if (q->arg0!=7) rc=stills_s3_desk(q->arg0,q->arg1,h.r.aux);
        else if (stills_s3_sticky_selector(q->arg1)) rc=stills_s3_sticky(q->arg1,h.r.aux);
        else rc=optd_desk(q->arg1,h.r.aux);
        if (rc) return rc;
        h.r.magic=0x314c4948;
        h.r.test_id=q->test_id;
        h.r.op=DESK;
        h.r.done_steps=h.unsent=1;
        return HIL_ST_OK;
    }
    h.phase=START;
    h.seen=h.n=0;
    GfxProSoftSleepHwSnapshot s;
    unsigned rc=guard(&s);
    if (rc) return rc;
    h.r.magic=0x314c4948;
    h.r.test_id=q->test_id;
    h.r.op=op;
    h.r.status=HIL_ST_RUNNING;
    h.start=h.since=stills_now_us();
    return 0;
}

static void sample(uint32_t us) {
    unsigned i=h.n++;
    while (i && us<h.samples[i-1]) {
        h.samples[i]=h.samples[i-1];
        --i;
    }
    h.samples[i]=us;
}

static uint32_t menu(unsigned group,unsigned val) {
    uint32_t readback=~0u;
    gfx_pro_hook_menu_commit(group,val);
    gfx_pro_hook_menu_get(group,&readback);
    return readback;
}

static void disarm(void) {
    if (h.q.arg0==5) {
        /* Only SHOT owns an arm. Never commit the user's menu, even on abort. */
        if (h.phase==SHOT) {
            unsigned owned=g_pro_lnd_dgo_state.mode==PRO_LND_DGO_MODE_LIVE_ND &&
                           g_pro_lnd_dgo_state.target_frames==2;
            gfx_pro_v49_hw_autoburst_cancel_ex(owned,1);
            h.cleanup=owned && (g_pro_lnd_dgo_state.busy || g_pro_lnd_dgo_state.armed);
        }
        return;
    }
    gfx_pro_v49_hw_autoburst_cancel_ex(1,1);
    h.cleanup=g_pro_lnd_dgo_state.busy || menu(0x7d5,0)!=0;
}

static uint32_t wakes(void) {
    GfxProSoftSleepStats stats;
    gfx_pro_soft_sleep_get_stats(&stats);
    return stats.wake_count;
}

static void advance(unsigned phase,uint32_t now) {
    h.phase=phase;
    h.since=now;
}

void gfx_pro_stills_hil_tick(void) {
    uint32_t sleep=gfx_pro_soft_sleep_is_sleeping();
    if (h.desk_standby && (!powered() || !sleep))
        __atomic_store_n(&h.desk_standby,0,__ATOMIC_RELEASE);
    /* Socket waits pump bg_tick, including during the acceptance ACK. */
    if (socket_busy()) return;
    if (h.cleanup) disarm();
    Gxo1HilTestRes *r=&h.r;
    if (r->status!=HIL_ST_RUNNING) return;
    GfxProSoftSleepHwSnapshot s;
    uint32_t rc=guard(&s), now=stills_now_us(), ms=(now-h.since)/1000;
    uint32_t a=h.q.arg0,b=h.q.arg1,c=h.q.arg2,*x=r->aux;
    uint32_t us=0, traces=0;
    if (rc) goto finish;
    switch (r->op) {
    case PLAY:
        traces=stills_hil_trace(&us);
        if (h.phase==START) {
            x[1]=stills.hit;
            x[2]=stills.received;
            x[3]=traces;
            advance(WAIT_UI,now);
            if (s.ui_mode!=4) {
                h.seen=1; /* This request initiated REC -> PLAY. */
                post(0x000a,0); post(0x080a,0);
                return;
            }
        }
        if (h.phase==RETURN_REC) {
            if (s.ui_mode==3) break;
            goto wait_ui;
        }
        if (s.ui_mode!=4) goto wait_ui;
        /* The initial 0x103 RAW decode can outlive the mode change. */
        if (h.phase==WAIT_UI && h.seen) { advance(SETTLE,now); return; }
        if (h.phase==SETTLE && ms<700) return;
        if (h.phase==STEP) {
            if (traces==h.base) goto wait_ui;
            sample(us);
            ++r->done_steps;
            h.phase=GAP;
        }
        if (r->done_steps<a) {
            if (h.phase==GAP && ms<b) return;
            h.base=traces;
            int err=stills_hil_step(c&1 ? -1 : 1);
            /* Negative means neither edge was posted. Recheck on the
             * next pump, never retransmit an accepted or ambiguous key. */
            if (err<0) {
                x[4] |= 1u << (3-err);
                goto wait_ui;
            }
            if (err) { rc=HIL_ST_ERR_MODE; break; }
            if (r->done_steps && ms>(x[4]>>16))
                x[4]=(x[4]&65535u) | ((ms>65535u ? 65535u : ms)<<16);
            advance(STEP,now);
            return;
        }
        /* Give Machine 27 a chance to run after the last display.
         * No delay between steps, no additional key, no RTOS wait. */
        if ((c&8) && ms<500) return;
        if (c&2) {
            post(7,0); post(0x807,0);
            advance(RETURN_REC,now);
            return;
        }
        break;
    case AFC: {
        StillsDiag af;
        if ((h.phase==GAP && ms<c) || (h.phase==HOLD && ms<b)) return;
        if (!stills_snapshot(&af)) { rc=HIL_ST_ERR_BUSY; break; }
        if (h.phase!=HOLD) {
            h.base=af.af_generation;
            if (post(7,0)) { rc=HIL_ST_ERR_BUSY; break; }
            advance(HOLD,now);
            return;
        }
        if (af.af_generation!=h.base) {
            unsigned v=af.valid;
            x[0]+=(v>>4)&1;
            x[1]+=(v>>1)&1;
            x[2]+=(v>>2)&1;
            if ((v&1) && (v&18)) sample(af.af_us[v&16 ? 4 : 1]-af.af_us[0]);
        }
        if (++r->done_steps<a) {
            post(0x807,0);
            advance(GAP,now);
            return;
        }
        break;
    }
    case CAPTURE:
        if (h.phase==START) {
            if (a!=5 && menu(0x7d5,a)!=a) { rc=HIL_ST_ERR_BUSY; break; }
            advance(SETTLE,now);
            return;
        }
        if (h.phase==SETTLE) {
            if (ms<b) return;
            unsigned val;
            gfx_pro_hook_menu_get(0x7d5,&val);
            /* Ironclad silent-mode interlock: refuse to fire shutter unless BOTH
             * UI $INPUT[0x8A] and SCTRL shadow 0x02A1BF34[0x8A] confirm Pure ES (1). */
            if (s_es_save.saved && (BYTE_AT(0x01c97f42)!=1 || BYTE_AT(0x02a1bfbe)!=1)) {
                x[4]=pack_bytes(BYTE_AT(0x01c97f42),BYTE_AT(0x02a1bfbe),0xee,0x53);
                rc=HIL_ST_ERR_MODE;
                break;
            }
            if (a==5) {
                if (val || g_pro_lnd_dgo_state.armed ||
                    gfx_pro_lnd_dgo_arm_live_nd(2u)!=2u) { rc=HIL_ST_ERR_BUSY; break; }
                gfx_pro_mfis_set_water_mode(0);
                h.base=g_pro_lnd_dgo_state.last_resolve_cnt;
            } else if (val!=a) { rc=HIL_ST_ERR_MODE; break; }
            h.epoch=stills_epoch;
            advance(SHOT,now); /* exactly one post, never retry */
            if (post(0xa049,0)) { rc=HIL_ST_ERR_BUSY; break; }
            return;
        }
        if (ms>=c) { rc=HIL_ST_ERR_TIMEOUT; break; }
        if (s.sd_write_active || gfx_pro_m1_is_burst_or_stack_busy()) { h.seen=1; return; }
        if (!h.seen && h.epoch==stills_epoch) return; /* asynchronous shutter */
        if (a && g_pro_lnd_dgo_state.armed) return;
        if (a==5 && (stills.depth!=16 || h.base==g_pro_lnd_dgo_state.last_resolve_cnt)) {
            rc=HIL_ST_ERR_MODE;
            break;
        }
        sample(now-h.since);
        r->done_steps=1;
        break;
    case MENU:
        x[0]=menu(a,b);
        if (x[0]!=b) rc=HIL_ST_ERR_BUSY;
        else r->done_steps=1;
        break;
    case DESK:
        if (a>=4) {
            rc=a==6 ? desk_cfg(b,x) : desk_es(a==4,x);
            if (!rc) r->done_steps=1;
            break;
        }
        /* fall through */
    case SLEEP:
        if (h.phase==START) {
            h.base=wakes();
            if (r->op==DESK && !a) {
                __atomic_store_n(&h.desk_standby,0,__ATOMIC_RELEASE);
                if (!sleep) { r->done_steps=1; break; }
            } else {
                if (!gfx_pro_soft_sleep_is_enabled()) { rc=HIL_ST_ERR_MODE; break; }
                advance(WAIT_UI,now);
                int err;
                if (r->op==SLEEP && b) err=post(0xa002,0);
                else {
                    __atomic_store_n(&hil_enter_sleep_req,r->test_id,__ATOMIC_RELEASE);
                    err=post(HIL_EVT_SLEEP,r->test_id);
                }
                if (err) { rc=HIL_ST_ERR_BUSY; break; }
                return;
            }
        }
        if (h.phase==WAIT_UI) {
            if (!sleep) goto wait_ui;
            if (r->op==DESK) {
                __atomic_store_n(&h.desk_standby,1,__ATOMIC_RELEASE);
                x[0]=r->done_steps=1;
                break;
            }
            advance(DWELL,now);
            return;
        }
        if (h.phase!=WAKE) {
            if (!sleep) { rc=HIL_ST_ERR_MODE; break; }
            if (ms<a) return;
            if (r->op==SLEEP) x[0]=!BYTE_AT(0x01cc5dc0);
            advance(WAKE,now);
            post(7,0); post(0x807,0);
            return;
        }
        if (sleep || wakes()==h.base) goto wait_ui;
        sample(__atomic_load_n(&h.wake_us,__ATOMIC_ACQUIRE)-h.since);
        r->done_steps=1;
        break;
    }
    goto finish;
wait_ui:
    if (ms<2000) return;
    rc=HIL_ST_ERR_TIMEOUT;
finish:
    __atomic_store_n(&hil_enter_sleep_req,0,__ATOMIC_RELEASE);
    if (h.phase==HOLD) post(0x807,0);
    if (r->op==PLAY && h.phase!=START) {
        x[0]=stills.screens&65535;
        x[1]=stills.hit-x[1];
        x[2]=stills.received-x[2];
        x[3]=stills_hil_trace(&us)-x[3];
        if ((c&8) && !rc && r->done_steps) gfx_pro_pb_hil_diag(x);
        else if (rc && (h.phase==STEP || h.phase==GAP || (x[4]&0xf0u)))
            x[4]=stills_hil_route(1);
        else if (!rc) {
            x[4]|=stills_hil_route(0);
            /* PLAY_RET_REC on an LR miss: exact LR, dst, four flags,
             * traces, gap + blocked mask. Normal PLAY keeps its counters. */
            if (c&2) gfx_pro_pb_hil_resz(x);
        }
    }
    if (r->op==SLEEP) {
        x[1]=wakes()-h.base;
        x[2]=gfx_pro_soft_sleep_is_sleeping();
    }
    if (r->op==CAPTURE) {
        ProAiSharedState *ai=gfx_pro_ai_get_state();
        if (a==5) {
            if (!rc) {
                x[0]=ai->mfis.last_kept;
                x[1]=(stills.align_us+stills.accum_us+stills.write_us)/1000;
                x[3]=g_pro_lnd_dgo_state.last_samples;
            }
            if (h.phase==SHOT) x[2]=stills_u32_alloc;
#if defined(__arm__)
            stills_stack_sample();
#endif
            x[4]=stills_eye_free();
        } else if (a==2) x[2]=(ai->dgo_frames_fused&255) | (ai->dgo_last_hl_recov<<8);
        else if (a) {
            x[0]=ai->mfis.last_kept | (ai->mfis.last_rejected<<8);
            x[1]=(stills.align_us+stills.accum_us+stills.write_us)/1000;
        }
        if (a!=5) {
            x[3]=(stills.stack[0]&65535) | (stills.stack[1]<<16);
            if (!rc) x[4]=pack_bytes(BYTE_AT(0x01c97f42),BYTE_AT(0x02a1bfbe),s_es_save.saved,0);
        }
        disarm();
    }
    unsigned n=h.n;
    if (n) {
        r->min_us=h.samples[0];
        r->p50_us=h.samples[(n-1)/2];
        r->p95_us=h.samples[(n*95-1)/100];
        r->max_us=h.samples[n-1];
    }
    r->elapsed_ms=(now-h.start)/1000;
    r->status=rc;
    h.unsent=1;
}
#undef h
