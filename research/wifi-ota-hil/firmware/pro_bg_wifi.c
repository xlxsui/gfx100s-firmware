/*
 * GFX100S v2.13 Boot-Time Silent Background Wi-Fi STA Auto-Connect (`pro_bg_wifi.c`)
 *
 * Strictly freestanding ARMv7-A VFPv4-D16 pure-integer C:
 *   - ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP math
 *   - ZERO libc / *UND*, ZERO 64-bit EABI division, ZERO heap / malloc
 *   - ZERO internal NOR writes, ZERO stock BKUP NVRAM writes
 */

#define PRO_WIFI_DEFINE_SHARED
#include "pro_bg_wifi.h"
#include "pro_media_busy.h"
#include "pro_ota_client.h"
#include "pro_hw_diag_log.h"

#if defined(__arm__) && defined(__clang__) && !defined(PRO_BG_WIFI_HOST_TEST)
#  define BGW_NO_NEON  __attribute__((target("no-neon,no-d32")))
#  define BGW_NOINLINE __attribute__((noinline, target("no-neon,no-d32")))
#else
#  define BGW_NO_NEON
#  define BGW_NOINLINE __attribute__((noinline))
#endif

/* Optional weak hooks into M1 Soft-Sleep, capture busy state, and native menu state */
extern uint32_t gfx_pro_m1_is_sleeping(void) __attribute__((weak));
extern uint32_t gfx_pro_m1_is_burst_or_stack_busy(void) __attribute__((weak));
extern uint32_t gfx_pro_native_menus_get_val(uint32_t menu_id) __attribute__((weak));

/* Native menu ID for repurposed PRO_MENU_WIFI_3X_TURBO -> AUTO BG WIFI (0x805) */
#define PRO_BG_WIFI_MENU_ID 48u
/* Private HAL result. No stock open was attempted, so close would tear down
 * someone else's interface. Stock wifi_mgr_start returns 0 or a negative error. */
#define BGW_OPEN_SKIPPED 1

/* ============================================================================
 * 1. Pure-Integer Helpers (0 libc, 0 NEON)
 * ============================================================================ */

BGW_NOINLINE static void bgw_memclr(volatile void *dst, uint32_t len) {
    volatile uint8_t *p = (volatile uint8_t *)dst;
    for (uint32_t i = 0u; i < len; ++i) p[i] = 0u;
    __asm__ volatile("" ::: "memory");
}

BGW_NOINLINE static void bgw_memcpy(void *dst, const void *src, uint32_t len) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    for (uint32_t i = 0u; i < len; ++i) {
        d[i] = s[i];
        __asm__ volatile("" ::: "memory");
    }
}

BGW_NO_NEON static uint32_t bgw_strnlen_clean(const char *s, uint32_t max_len) {
    uint32_t n = 0u;
    while (n < max_len && s[n] != '\0') {
        uint8_t c = (uint8_t)s[n];
        /* Reject uninitialized 0xFF EEPROM/NVRAM fill or control chars (<0x20) */
        if (c == 0xFFu || c < 0x20u) return 0u;
        ++n;
    }
    return n;
}

BGW_NO_NEON static uint32_t bgw_ssid_eq(const ProBgWifiCred *a, const ProBgWifiCred *b) {
    if (a->ssid_len != b->ssid_len) return 0u;
    for (uint32_t i = 0u; i < (uint32_t)a->ssid_len; ++i) {
        if (a->ssid[i] != b->ssid[i]) return 0u;
    }
    return 1u;
}

BGW_NO_NEON static uint32_t bgw_backoff_ticks(uint32_t step, uint8_t power) {
    if (step == 0u) return PRO_BG_WIFI_BACKOFF_0_TICKS;
    if (step == 1u) return PRO_BG_WIFI_BACKOFF_1_TICKS;
    return power ? PRO_BG_WIFI_BACKOFF_PD_TICKS : PRO_BG_WIFI_BACKOFF_2_TICKS;
}

/* ============================================================================
 * 2. State Init & 3-Tier Zero-Config Saved Credential Collector (100% Read-Only)
 * ============================================================================ */

BGW_NO_NEON void gfx_pro_bg_wifi_init_state(ProBgWifiSharedState *st) {
    if (!st) return;
    bgw_memclr(st, (uint32_t)sizeof(*st));
    __atomic_store_n(&st->state, PRO_BG_WIFI_ST_IDLE, __ATOMIC_RELEASE);
    __atomic_store_n(&st->magic, PRO_BG_WIFI_STATE_MAGIC, __ATOMIC_RELEASE);
}

/* Parse optional A:\GFX_WIFI.TXT:
 *   Line 1: SSID (1..32 bytes; UTF-8 BOM & leading blank/# comment lines skipped)
 *   Line 2: Passphrase (0..64 bytes; empty -> OPEN)
 *   Line 3 (optional): security 0..3 or OPEN/WEP/WPA/WPA2 (default 3 if pass else 0) */
BGW_NO_NEON uint32_t gfx_pro_bg_wifi_parse_txt(const char *text, uint32_t len, ProBgWifiCred *out) {
    if (!text || len == 0u || !out) return 0u;
    bgw_memclr(out, (uint32_t)sizeof(*out));

    uint32_t pos = 0u;
    /* Strip optional UTF-8 BOM (EF BB BF) from Windows/macOS editors */
    if (len >= 3u && (uint8_t)text[0] == 0xEFu && (uint8_t)text[1] == 0xBBu && (uint8_t)text[2] == 0xBFu) {
        pos = 3u;
    }

    /* Skip leading blank lines or '#' comment lines before SSID */
    while (pos < len) {
        if (text[pos] == '\r' || text[pos] == '\n') { ++pos; continue; }
        if (text[pos] == '#') {
            while (pos < len && text[pos] != '\n') ++pos;
            continue;
        }
        break;
    }
    if (pos >= len) return 0u;

    /* Line 1: SSID */
    uint32_t s0 = pos;
    while (pos < len && text[pos] != '\r' && text[pos] != '\n') ++pos;
    uint32_t slen = pos - s0;
    if (slen == 0u || slen > 32u) return 0u;
    for (uint32_t i = 0u; i < slen; ++i) {
        if ((uint8_t)text[s0 + i] < 0x20u) {
            bgw_memclr(out, (uint32_t)sizeof(*out));
            return 0u;
        }
        out->ssid[i] = text[s0 + i];
    }
    out->ssid[slen] = '\0';
    out->ssid_len = (uint8_t)slen;

    /* Advance past single line ending (CRLF or LF or CR) */
    if (pos < len && text[pos] == '\r') ++pos;
    if (pos < len && text[pos] == '\n') ++pos;

    /* Line 2: Passphrase (may be empty for OPEN hotspot) */
    uint32_t plen = 0u;
    if (pos < len) {
        uint32_t p0 = pos;
        while (pos < len && text[pos] != '\r' && text[pos] != '\n') ++pos;
        plen = pos - p0;
        if (plen > 64u) {
            bgw_memclr(out, (uint32_t)sizeof(*out));
            return 0u;
        }
        for (uint32_t i = 0u; i < plen; ++i) {
            if ((uint8_t)text[p0 + i] < 0x20u) {
                bgw_memclr(out, (uint32_t)sizeof(*out));
                return 0u;
            }
            out->pass[i] = text[p0 + i];
        }
        out->pass[plen] = '\0';
        out->pass_len = (uint8_t)plen;
        if (pos < len && text[pos] == '\r') ++pos;
        if (pos < len && text[pos] == '\n') ++pos;
    }

    /* Default security mode: WPA2-PSK (3) when passphrase present, else OPEN (0) */
    uint8_t sec = (plen > 0u) ? 3u : 0u;

    /* Optional Line 3: explicit security mode */
    while (pos < len && (text[pos] == ' ' || text[pos] == '\t')) ++pos;
    if (pos < len && text[pos] != '\r' && text[pos] != '\n' && text[pos] != '#') {
        char c0 = text[pos];
        if (c0 >= '0' && c0 <= '3') {
            sec = (uint8_t)(c0 - '0');
        } else if (c0 == 'O' || c0 == 'o') {
            sec = 0u;
        } else if (c0 == 'W' || c0 == 'w') {
            if (pos + 1u < len && (text[pos + 1u] == 'E' || text[pos + 1u] == 'e')) {
                sec = 1u; /* WEP */
            } else if (pos + 3u < len && text[pos + 3u] == '2') {
                sec = 3u; /* WPA2 */
            } else {
                sec = 2u; /* WPA */
            }
        }
    }

    out->sec_mode = sec;
    out->src      = PRO_BG_WIFI_CRED_SD_TXT;
    return 1u;
}

BGW_NO_NEON static void bgw_push_unique_cred(ProBgWifiCred *list, uint32_t *cnt,
                                             uint32_t max_creds, const ProBgWifiCred *cand) {
    if (!cand || cand->ssid_len == 0u || *cnt >= max_creds) return;
    for (uint32_t i = 0u; i < *cnt; ++i) {
        if (bgw_ssid_eq(&list[i], cand) != 0u) return;
    }
    bgw_memcpy(&list[*cnt], cand, sizeof(*cand));
    *cnt += 1u;
}

/* Worker snapshots are independent of the SD path. A preempting reader
 * never spins on a preempted writer. Hold the first blocker until ack. */
static ProBgWifiDiag bg_live, bg_first;
static uint32_t bg_seq, bg_pending, bg_heartbeat, bg_entered, bg_tick;
static ProWifiBudget bg_events, bg_calls;

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_get_diag_snapshot(ProBgWifiDiag *out) {
    uint32_t seq = __atomic_load_n(&bg_seq, __ATOMIC_ACQUIRE);
    if (!out || (seq & 1u)) return 0u;
    pro_wifi_copy_snapshot(out, &bg_live, sizeof(*out), 0u);
    __atomic_thread_fence(__ATOMIC_ACQUIRE);
    if (seq != __atomic_load_n(&bg_seq, __ATOMIC_RELAXED)) return 0u;
    /* A call may be blocked since the last completed sample. */
    out->tick = __atomic_load_n(&bg_tick, __ATOMIC_RELAXED);
    return out->version == 1u;
}

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_get_first_block(ProBgWifiDiag *out, uint32_t acknowledge) {
    uint32_t ready = 1u;
    if (!out || !__atomic_compare_exchange_n(&bg_pending, &ready, 2u, 0,
                                              __ATOMIC_ACQUIRE, __ATOMIC_RELAXED)) return 0u;
    bgw_memcpy(out, &bg_first, sizeof(*out));
    __atomic_store_n(&bg_pending, acknowledge ? 0u : 1u, __ATOMIC_RELEASE);
    return 1u;
}

BGW_NOINLINE static void bgw_call(const ProBgWifiOps *ops, uint32_t op, uint32_t result) {
    if (!ops->diag_mark) return;
    uint32_t now = ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : 0u;
    if (pro_wifi_budget(&bg_calls, now, 32u))
        ops->diag_mark(WIFI_CALL, (now << 16) | op, result, ops->ctx);
}

#define CALL_END 0x100u

BGW_NOINLINE uint32_t gfx_pro_bg_wifi_collect_creds(const ProBgWifiOps *ops,
                                                    uint8_t *scratch_4k,
                                                    ProBgWifiCred *out_list,
                                                    uint32_t max_creds) {
    if (!ops || !scratch_4k || !out_list || max_creds == 0u) return 0u;
    uint32_t count = 0u;
    ProBgWifiCred tmp;
    bgw_memclr(&tmp, (uint32_t)sizeof(tmp));

    /* Priority 1: Optional SD card override A:\GFX_WIFI.TXT (only when SD idle) */
    if (ops->read_sd_wifi_txt && (!ops->is_card_busy || ops->is_card_busy(ops->ctx) == 0u)) {
        bgw_memclr(scratch_4k, 256u);
        bgw_call(ops, WIFI_SD, 0u);
        int32_t rd = ops->read_sd_wifi_txt((char *)scratch_4k, 255u, ops->ctx);
        bgw_call(ops, WIFI_SD | CALL_END, rd > 0);
        if (rd > 0) {
            if (gfx_pro_bg_wifi_parse_txt((const char *)scratch_4k, (uint32_t)rd, &tmp) != 0u) {
                bgw_push_unique_cred(out_list, &count, max_creds, &tmp);
            }
        }
        bgw_memclr(scratch_4k, 256u);
        bgw_memclr(&tmp, (uint32_t)sizeof(tmp));
    }

    /* Priority 2: $BACKUP active Wi-Fi profile @ 0x01C66BB5 (+0x20 sec, +0x21 pass) */
    if (ops->read_bkup_wifi) {
        char b_ssid[32];
        char b_pass[64];
        uint8_t b_sec = 3u;
        bgw_memclr(b_ssid, 32u);
        bgw_memclr(b_pass, 64u);
        bgw_call(ops, WIFI_BACKUP, 0u);
        uint32_t ok = ops->read_bkup_wifi(b_ssid, &b_sec, b_pass, ops->ctx);
        bgw_call(ops, WIFI_BACKUP | CALL_END, ok != 0u);
        if (ok != 0u) {
            uint32_t slen = bgw_strnlen_clean(b_ssid, 32u);
            uint32_t plen = bgw_strnlen_clean(b_pass, 64u);
            if (slen > 0u) {
                bgw_memclr(&tmp, (uint32_t)sizeof(tmp));
                bgw_memcpy(tmp.ssid, b_ssid, slen);
                bgw_memcpy(tmp.pass, b_pass, plen);
                tmp.ssid_len = (uint8_t)slen;
                tmp.pass_len = (uint8_t)plen;
                tmp.sec_mode = (b_sec <= 3u) ? b_sec : ((plen > 0u) ? 3u : 0u);
                if (plen == 0u && tmp.sec_mode != 0u) tmp.sec_mode = 0u;
                tmp.src = PRO_BG_WIFI_CRED_BKUP;
                bgw_push_unique_cred(out_list, &count, max_creds, &tmp);
            }
        }
        /* ReAud-2 P2-2: Scrub stack passphrase & SSID buffers immediately after use */
        bgw_memclr(b_pass, (uint32_t)sizeof(b_pass));
        bgw_memclr(b_ssid, (uint32_t)sizeof(b_ssid));
        bgw_memclr(&tmp, (uint32_t)sizeof(tmp));
    }

    /* Priority 3: Stock saved AP history table via 0x0119EE58 (0x540 B, 10 x 0x6C) */
    if (ops->read_saved_ap_table) {
        bgw_memclr(scratch_4k, PRO_BG_WIFI_AP_TBL_BYTES);
        bgw_call(ops, WIFI_AP_TABLE, 0u);
        int32_t rc = ops->read_saved_ap_table(scratch_4k, ops->ctx);
        bgw_call(ops, WIFI_AP_TABLE | CALL_END, (uint32_t)rc);
        if (rc == 0) {
            for (uint32_t i = 0u; i < PRO_BG_WIFI_AP_ENTRY_COUNT && count < max_creds; ++i) {
                const uint8_t *ent = scratch_4k + i * PRO_BG_WIFI_AP_ENTRY_STRIDE;
                uint32_t slen = bgw_strnlen_clean((const char *)ent, 32u);
                if (slen == 0u) continue;
                uint32_t plen = bgw_strnlen_clean((const char *)(ent + PRO_BG_WIFI_AP_PASS_OFF), 64u);
                bgw_memclr(&tmp, (uint32_t)sizeof(tmp));
                bgw_memcpy(tmp.ssid, ent, slen);
                bgw_memcpy(tmp.pass, ent + PRO_BG_WIFI_AP_PASS_OFF, plen);
                tmp.ssid_len = (uint8_t)slen;
                tmp.pass_len = (uint8_t)plen;
                if (plen == 0u) {
                    tmp.sec_mode = 0u;
                } else {
                    uint8_t saved_sec = ent[PRO_BG_WIFI_AP_SEC_OFF];
                    tmp.sec_mode = (saved_sec >= 1u && saved_sec <= 3u) ? saved_sec : 3u;
                }
                tmp.src      = PRO_BG_WIFI_CRED_AP_TBL;
                bgw_push_unique_cred(out_list, &count, max_creds, &tmp);
            }
        }
    }

    /* ReAud-2 P2-2: Always scrub temp cred struct & full 4 KiB scratch before returning */
    bgw_memclr(&tmp, (uint32_t)sizeof(tmp));
    bgw_memclr(scratch_4k, PRO_BG_WIFI_SCRATCH_SIZE);
    return count;
}

/* ============================================================================
 * 3. Pure State Machine Step (Host-Testable & Bare-Metal Identical!)
 * ============================================================================ */

/* ReAud-2 P1-1: Wraparound-safe 15.0 s stock-active cooldown check (0 = disarmed).
 * Clears expired deadline via CAS so a concurrent stock re-arm is never clobbered. */
BGW_NO_NEON static uint32_t bgw_check_stock_busy(ProBgWifiSharedState *st, uint32_t now) {
    uint32_t until = __atomic_load_n(&st->stock_busy_until_tick, __ATOMIC_SEQ_CST);
    if (until == 0u) return 0u;
    if ((int32_t)(pro_bg_wifi_deadline(st, until) - now) > 0) return 1u;
    return !__atomic_compare_exchange_n(&st->stock_busy_until_tick, &until, 0u,
                                        0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
}

/* Only stock ownership latches a yield. Capture and overlay pauses still
 * defer a hardware call, but must not tear down a working link. */
BGW_NO_NEON static uint32_t bgw_apply_radio_gate(ProBgWifiSharedState *st, uint32_t gate) {
    if (gate == PRO_BG_WIFI_RADIO_STOCK) {
        __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
    }
    return __atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) ? PRO_BG_WIFI_RADIO_STOCK : gate;
}

BGW_NO_NEON static uint32_t bgw_recheck_radio(ProBgWifiSharedState *st, const ProBgWifiOps *ops) {
    return bgw_apply_radio_gate(st, ops->radio_gate ? ops->radio_gate(st, ops->ctx) : PRO_BG_WIFI_RADIO_READY);
}

/* An aborted close retains ownership. Never discard its retry request.
 * Re-sample after acknowledging to preserve a pending transition to PCSH. */
BGW_NO_NEON static void bgw_ack_yield(ProBgWifiSharedState *st, const ProBgWifiOps *ops) {
    if (__atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST)) return;
    __atomic_store_n(&st->yield_req, 0u, __ATOMIC_SEQ_CST);
    if (ops && ops->radio_gate) (void)ops->radio_gate(st, ops->ctx);
}

/* Keep the Dekker ordering and a real count even in nested Step 9. */
BGW_NOINLINE static void bgw_enter(ProBgWifiSharedState *st) {
    __atomic_fetch_add(&st->in_hw_op, 1u, __ATOMIC_SEQ_CST);
}
BGW_NOINLINE static void bgw_leave(ProBgWifiSharedState *st) {
    __atomic_fetch_sub(&st->in_hw_op, 1u, __ATOMIC_SEQ_CST);
}

BGW_NOINLINE static void bgw_arm_stock_busy(ProBgWifiSharedState *st, uint32_t now) {
    uint32_t until = now + PRO_BG_WIFI_STOCK_BUSY_TICKS;
    __atomic_store_n(&st->stock_zero, until == 0u, __ATOMIC_SEQ_CST);
    __atomic_store_n(&st->stock_busy_until_tick, until ? until : 1u, __ATOMIC_SEQ_CST);
}

BGW_NOINLINE void pro_bg_wifi_mark_closed(ProBgWifiSharedState *st, uint32_t now) {
    __atomic_store_n(&st->stock_seen, 0u, __ATOMIC_SEQ_CST);
    bgw_arm_stock_busy(st, now);
}

BGW_NOINLINE static int32_t bgw_close(ProBgWifiSharedState *st, const ProBgWifiOps *ops,
                                      uint32_t why) {
    bgw_call(ops, WIFI_CLOSE, why);
    int32_t rc = ops->wifi_close ? ops->wifi_close(ops->ctx) : -1;
    bgw_call(ops, WIFI_CLOSE | CALL_END, (uint32_t)rc);
    if (rc == 0 && why == PRO_BG_WIFI_CLOSE_YIELD && ops->get_tick_10ms)
        pro_bg_wifi_mark_closed(st, ops->get_tick_10ms(ops->ctx));
    return rc;
}

BGW_NOINLINE static void bgw_teardown_owned(ProBgWifiSharedState *st,
                                            const ProBgWifiOps *ops,
                                            uint32_t reason) {
    st->last_close_reason = reason;
    /* An idle yield can be acknowledged after stock AP/STA is already up. */
    if (ops->on_disconnected && __atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST))
        ops->on_disconnected(reason, ops->ctx);
    /* ReAud-2 P1-2 + ReAud3-2 P2-1: Hold refcounted in_hw_op (SEQ_CST) BEFORE atomically claiming
     * wifi_close() ownership via bg_owned exchange 1 -> 0 so:
     *   1) At most ONE thread (gfx-wifi or yield_sync_tid) can ever invoke wifi_close();
     *   2) If gfx-wifi wins 1->0, stock yield_sync_tid sees in_hw_op > 0 and waits;
     *   3) If yield_sync_tid already won 1->0, our fetch_sub NEVER clobbers its active in_hw_op! */
    if (__atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST) != 0u) {
        bgw_enter(st);
        if (__atomic_exchange_n(&st->bg_owned, 0u, __ATOMIC_SEQ_CST) != 0u) {
            (void)bgw_close(st, ops, reason);
            if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_CLOSE, reason, st->yields_to_stock, ops->ctx);
        }
        bgw_leave(st);
    }
    st->sta_ip = 0u;
    st->sta_gw = 0u;
}

#define BG_LOAD(x) __atomic_load_n(&(x), __ATOMIC_ACQUIRE)

/* All fields in this sample come from resident RAM. Do not query KASAGO,
 * the overlay or storage to diagnose a veto. */
BGW_NOINLINE static uint32_t bgw_sample(ProBgWifiSharedState *st, const ProBgWifiOps *ops,
                                         ProBgWifiDiag *d) {
    void *ctx = ops->ctx;
    const ProBgWifiRadioStatus *r = &d->radio;
    uint32_t gate;
    if (ops->sample) {
        ops->sample(d, ctx);
        gate = pro_bg_wifi_radio_gate(st, r);
    } else {
        d->radio.ovl51_loaded = 1u;
        d->batt = 100u;
        gate = ops->radio_gate ? ops->radio_gate(st, ctx) : PRO_BG_WIFI_RADIO_READY;
        if (ops->read_battery) ops->read_battery(&d->batt, &d->power, ctx);
        d->usb_mtp = ops->is_usb_mtp_active && ops->is_usb_mtp_active(ctx);
        d->burst = ops->is_capture_busy && ops->is_capture_busy(ctx);
        d->media = ops->is_card_busy ? (uint16_t)ops->is_card_busy(ctx) : 0u;
    }
    d->menu = ops->get_menu_val ? (uint8_t)ops->get_menu_val(ctx) : 0u;
    d->sleep = ops->is_sleeping && ops->is_sleeping(ctx);
    d->wlan_hdl = ops->get_wlan_hdl ? ops->get_wlan_hdl(ctx) : 0u;
    uint32_t owned = BG_LOAD(st->bg_owned), hw = BG_LOAD(st->in_hw_op);
    uint32_t closing = ops->is_wlan_closing && ops->is_wlan_closing(ctx);
    uint32_t pending = BG_LOAD(st->yield_req), timeout = BG_LOAD(st->yield_timed_out);
    uint32_t freeze = BG_LOAD(st->ab_freeze), stop = BG_LOAD(st->stop_req);
    uint32_t active = !owned && d->wlan_hdl;
    uint32_t busy = bgw_check_stock_busy(st, d->tick);
    /* A lingering tether menu after wlan_down is not another interface.
     * Only a real handle or a BG handoff creates a new release edge. */
    if (active || (gate == PRO_BG_WIFI_RADIO_STOCK && owned))
        __atomic_store_n(&st->stock_seen, 1u, __ATOMIC_SEQ_CST);
    if (!active && !owned && !closing && gate != PRO_BG_WIFI_RADIO_STOCK &&
        gate != PRO_BG_WIFI_RADIO_UNLOADED &&
        __atomic_exchange_n(&st->stock_seen, 0u, __ATOMIC_SEQ_CST)) {
        bgw_arm_stock_busy(st, d->tick);
        busy = 1u;
    }
    d->state = BG_LOAD(st->state);
    /* A task that slept through the entire quiet interval may still
     * have the idle initializer's request. Do not add a second poll. */
    if (pending && d->state == PRO_BG_WIFI_ST_YIELDED && gate == PRO_BG_WIFI_RADIO_READY &&
        !owned && !closing && !active && !busy && !timeout && !freeze && !stop) {
        bgw_ack_yield(st, ops);
        pending = BG_LOAD(st->yield_req);
    }
    uint32_t phase = d->state == PRO_BG_WIFI_ST_YIELDED ? st->resume_state : d->state;
    uint32_t retry = BG_LOAD(st->retry_now_req);
    uint32_t grace = phase == PRO_BG_WIFI_ST_IDLE && !retry &&
                     (uint32_t)(d->tick - st->boot_tick) < PRO_BG_WIFI_BOOT_GRACE_TICKS;
    uint32_t wait = (phase == PRO_BG_WIFI_ST_BACKOFF || phase == PRO_BG_WIFI_ST_NO_CRED) &&
                    !retry && (int32_t)(d->tick - st->next_try_tick) < 0;
    d->deadline = busy ? pro_bg_wifi_deadline(st, BG_LOAD(st->stock_busy_until_tick)) :
                  grace ? st->boot_tick + PRO_BG_WIFI_BOOT_GRACE_TICKS : wait ? st->next_try_tick : 0u;
    d->flags |= !!freeze | (!!stop << 1) | (!!pending << 2) | (!!timeout << 3) |
               (!!owned << 4) | (closing << 5) | (!!hw << 6) |
               (!!retry << 7) | (busy << 8) | (!!ops->sample << 9);
    uint32_t mask = 0u;
#define BLOCK(code, test) do { if (test) mask |= BG_BIT(code); } while (0)
    BLOCK(BG_FREEZE, freeze);
    BLOCK(BG_UNLOADED, gate == PRO_BG_WIFI_RADIO_UNLOADED);
    BLOCK(BG_STOP, stop);
    BLOCK(BG_FIXED, r->tether == 3u);
    BLOCK(BG_WIRELESS, r->tether == 4u);
    BLOCK(BG_PCSS, r->pcss);
    BLOCK(BG_UI7, r->ui == 7u);
    BLOCK(BG_NEXT7, r->next_ui == 7u);
    BLOCK(BG_OWNER, r->netdrv_inited && r->ptpip_owner != UINT32_MAX);
    BLOCK(BG_MOBILE, pro_bg_wifi_mobile_active(r->mobile_wlan));
    BLOCK(BG_UI8, r->ui == 8u);
    BLOCK(BG_NEXT8, r->next_ui == 8u);
    BLOCK(BG_YIELD, pending || (!ops->sample && gate == PRO_BG_WIFI_RADIO_STOCK));
    BLOCK(BG_MENU, d->menu == PRO_BG_WIFI_MENU_OFF);
    BLOCK(BG_SLEEP, d->sleep);
    BLOCK(BG_USB, d->usb_mtp);
    BLOCK(BG_BATTERY, !d->power && d->batt && (d->batt <= PRO_BG_WIFI_MIN_BATT_PCT ||
          (d->state == PRO_BG_WIFI_ST_PAUSED_BATT && d->batt < PRO_BG_WIFI_RESUME_BATT_PCT)));
    BLOCK(BG_PIXEL, r->drive == 12u);
    BLOCK(BG_DMEX, r->dmex_state);
    BLOCK(BG_INTERVAL, (r->interval & 32u) || (!ops->sample && gate == PRO_BG_WIFI_RADIO_CAPTURE));
    BLOCK(BG_HANDLE, active);
    BLOCK(BG_TIMEOUT, timeout);
    BLOCK(BG_CLOSING, closing || hw);
    BLOCK(BG_LATCH, busy && !owned);
    BLOCK(BG_GRACE, grace);
    BLOCK(BG_BACKOFF, wait);
    BLOCK(BG_MEDIA, d->media && !owned);
    BLOCK(BG_SCREEN, pro_bg_wifi_capture_screen(d->screen) && !owned);
    BLOCK(BG_RECMVR, pro_bg_wifi_recording(d->recmvr) && !owned);
    BLOCK(BG_BURST, d->burst && !owned);
#undef BLOCK
    d->blockers = mask;
    d->reason = mask ? 1u + (uint32_t)__builtin_ctz(mask) : BG_OK;
    return gate;
}

BGW_NOINLINE static void bgw_backoff(ProBgWifiSharedState *st, uint32_t now, uint8_t power) {
    st->next_try_tick = now + bgw_backoff_ticks(st->backoff_step, power);
    if (st->backoff_step < 2u) st->backoff_step += 1u;
}

BGW_NOINLINE static uint32_t bgw_run(ProBgWifiSharedState *st, const ProBgWifiOps *ops,
                                      uint8_t *scratch_4k, ProBgWifiDiag *d, uint32_t gate) {
    uint32_t now = d->tick;
    uint32_t mask = d->blockers;
    uint32_t cur_st = d->state;
    if (mask & BG_BIT(BG_FREEZE)) return cur_st;
    if (cur_st != PRO_BG_WIFI_ST_YIELDED)
        st->resume_state = cur_st == PRO_BG_WIFI_ST_BACKOFF || cur_st == PRO_BG_WIFI_ST_NO_CRED ?
                           cur_st : PRO_BG_WIFI_ST_IDLE;
    if (gate != PRO_BG_WIFI_RADIO_READY)
        __atomic_store_n(&st->retry_now_req, 0u, __ATOMIC_RELEASE);
    if (mask & BG_BIT(BG_UNLOADED)) return cur_st;

    /* Consume the sampled reasons once. The live barriers below still
     * recheck the radio at each operation boundary. */
    if (mask & BG_BIT(BG_STOP)) goto poweroff;
    if (gate == PRO_BG_WIFI_RADIO_STOCK) {
        if (BG_LOAD(st->bg_owned)) bgw_teardown_owned(st, ops, PRO_BG_WIFI_CLOSE_YIELD);
        goto yielded;
    }
    if (mask & BG_BIT(BG_YIELD)) goto acknowledge_yield;
    if (d->menu == PRO_BG_WIFI_MENU_RETRY_NOW && st->last_menu_val != d->menu &&
        gate == PRO_BG_WIFI_RADIO_READY && !(d->flags & (1u << 8)))
        __atomic_store_n(&st->retry_now_req, 1u, __ATOMIC_RELEASE);
    st->last_menu_val = d->menu;
    if (mask & (BG_BIT(BG_MENU) | BG_BIT(BG_SLEEP) | BG_BIT(BG_USB) | BG_BIT(BG_BATTERY))) {
        static const uint8_t reasons[] = {PRO_BG_WIFI_CLOSE_MENU_OFF, PRO_BG_WIFI_CLOSE_SLEEP,
                                         PRO_BG_WIFI_CLOSE_USB, PRO_BG_WIFI_CLOSE_BATT};
        static const uint8_t states[] = {PRO_BG_WIFI_ST_DISABLED, PRO_BG_WIFI_ST_PAUSED_SLEEP,
                                        PRO_BG_WIFI_ST_PAUSED_USB, PRO_BG_WIFI_ST_PAUSED_BATT};
        unsigned i = __builtin_ctz(mask >> (BG_MENU - 1u));
        if (i == 1u && cur_st != PRO_BG_WIFI_ST_PAUSED_SLEEP) ++st->sleep_pauses;
        bgw_teardown_owned(st, ops, reasons[i]);
        cur_st = states[i];
        goto publish_state;
    }
    if (gate == PRO_BG_WIFI_RADIO_CAPTURE) return cur_st;
    if (mask & BG_BIT(BG_HANDLE)) goto yielded;
    uint32_t retry_now = __atomic_exchange_n(&st->retry_now_req, 0u, __ATOMIC_SEQ_CST);
    if (!(d->flags & (1u << 4)) &&
        (mask & (BG_BIT(BG_TIMEOUT) | BG_BIT(BG_CLOSING) | BG_BIT(BG_LATCH)))) goto yielded;
    if (retry_now != 0u) {
        if (__atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST) != 0u) {
            bgw_teardown_owned(st, ops, PRO_BG_WIFI_CLOSE_LINK_DROP);
        }
        st->backoff_step  = 0u;
        st->next_cand_idx = 0u; /* Always restart from Priority 1 on explicit RETRY NOW */
        st->next_try_tick = now;
        cur_st = PRO_BG_WIFI_ST_BACKOFF;
        __atomic_store_n(&st->state, cur_st, __ATOMIC_RELEASE);
    } else if (cur_st == PRO_BG_WIFI_ST_YIELDED) {
        /* Already paid any hardware quiet time. A gate-only pause also
         * preserves the original boot grace or failed-attempt deadline. */
        cur_st = st->resume_state;
        __atomic_store_n(&st->state, cur_st, __ATOMIC_RELEASE);
    } else if (cur_st == PRO_BG_WIFI_ST_PAUSED_SLEEP ||
               cur_st == PRO_BG_WIFI_ST_PAUSED_BATT ||
               cur_st == PRO_BG_WIFI_ST_PAUSED_USB ||
               cur_st == PRO_BG_WIFI_ST_DISABLED) {
        /* Woke from sleep / battery recovered / USB unplugged / menu re-enabled -> fast reconnect! */
        st->backoff_step  = 0u;
        st->next_try_tick = now + 50u; /* 0.5 s settle after wake */
        __atomic_store_n(&st->state, PRO_BG_WIFI_ST_BACKOFF, __ATOMIC_RELEASE);
        return PRO_BG_WIFI_ST_BACKOFF;
    }

    /* 9. CONNECTED: Monitor live link health
     * ReAud-2 P1-2: Bracket get_ip_cfg() (tfGetIpConfig + cfg[3]/cfg[5]) with in_hw_op = 1 (SEQ_CST)
     * + SEQ_CST re-check of yield_req/stop_req/wlan_closing/bg_owned BEFORE touching wlan_hdl/KASAGO! */
    if (cur_st == PRO_BG_WIFI_ST_CONNECTED) {
        uint32_t linked = ops->is_l2_linked ? ops->is_l2_linked(ops->ctx) : 1u;
        uint32_t ip = 0u, gw = 0u;
        bgw_enter(st);
        gate = bgw_recheck_radio(st, ops);
        uint32_t stop = __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST);
        uint32_t yield = gate == PRO_BG_WIFI_RADIO_STOCK ||
                         !__atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST);
        uint32_t ok = 0u;
        uint32_t paused = gate != PRO_BG_WIFI_RADIO_READY ||
                          (ops->is_wlan_closing && ops->is_wlan_closing(ops->ctx));
        if (!stop && !yield && !paused && linked && ops->get_wlan_hdl && ops->get_wlan_hdl(ops->ctx) && ops->get_ip_cfg)
            ok = ops->get_ip_cfg(&ip, &gw, ops->ctx) && ip;
        bgw_leave(st);
        if (stop || BG_LOAD(st->stop_req)) goto poweroff;
        gate = bgw_recheck_radio(st, ops);
        if (yield || gate == PRO_BG_WIFI_RADIO_STOCK ||
            !BG_LOAD(st->bg_owned)) goto acknowledge_yield;
        if (ok) {
            st->sta_ip = ip;
            st->sta_gw = gw;
            return cur_st;
        }
        if (paused || gate != PRO_BG_WIFI_RADIO_READY ||
            (ops->is_wlan_closing && ops->is_wlan_closing(ops->ctx))) return cur_st;
        ++st->link_drops;
        bgw_teardown_owned(st, ops, PRO_BG_WIFI_CLOSE_LINK_DROP);
        bgw_backoff(st, now, d->power);
        cur_st = PRO_BG_WIFI_ST_BACKOFF;
        goto publish_state;
    }

    if (!retry_now && (mask & (BG_BIT(BG_GRACE) | BG_BIT(BG_BACKOFF)))) return cur_st;

    /* 10B. P1-3: Pause/defer new BCM43438 SDIO hardware bring-up during active 4K Movie REC
     * (LAST_SCR_NO == 0x0208 / RECMVR active) or active S2 / RAW burst / SD card store! */
    if (d->blockers & (BG_BIT(BG_MEDIA) | BG_BIT(BG_SCREEN) |
                       BG_BIT(BG_RECMVR) | BG_BIT(BG_BURST))) return cur_st;

    /* 11. Collect saved hotspot credentials (3-tier read-only) */
    ProBgWifiCred creds[PRO_BG_WIFI_MAX_CREDS];
    bgw_memclr(creds, (uint32_t)sizeof(creds));
    uint32_t ret_st = cur_st;
    bgw_call(ops, WIFI_CREDENTIALS, 0u);
    uint32_t ncreds = gfx_pro_bg_wifi_collect_creds(ops, scratch_4k, creds, PRO_BG_WIFI_MAX_CREDS);
    bgw_call(ops, WIFI_CREDENTIALS | CALL_END, ncreds);
    st->cred_count = ncreds;
    if (ncreds == 0u) {
        if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_NO_CRED, st->attempts_total, st->last_ap_diag, ops->ctx);
        st->next_try_tick = now + PRO_BG_WIFI_NOCRED_RETRY_TICKS;
        __atomic_store_n(&st->state, PRO_BG_WIFI_ST_NO_CRED, __ATOMIC_RELEASE);
        d->blockers |= BG_BIT(BG_NO_CRED);
        d->reason = BG_NO_CRED;
        ret_st = PRO_BG_WIFI_ST_NO_CRED;
        goto scrub_and_return;
    }

    /* 12. ReAud-2 P1-1 + ReAud3-2 P2-1: Strict refcounted Dekker barrier BEFORE calling wifi_open()!
     * Increment in_hw_op (SEQ_CST) FIRST, then re-check yield_req, stop_req, wlan_closing,
     * stock_busy_until_tick (15s stock-active latch), and wlan_hdl != 0 (all SEQ_CST)!
     * If ANY is set, decrement in_hw_op and abort cleanly BEFORE PREZERO/WIFI_INIT/DHD! */
    bgw_enter(st);
    {
        uint32_t now_chk   = ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : now;
        uint32_t stop_now  = __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST);
        gate = bgw_recheck_radio(st, ops);
        uint32_t yield_now = gate == PRO_BG_WIFI_RADIO_STOCK;
        uint32_t closing   = (ops->is_wlan_closing && ops->is_wlan_closing(ops->ctx) != 0u) ? 1u : 0u;
        uint32_t stk_busy  = bgw_check_stock_busy(st, now_chk) || BG_LOAD(st->yield_timed_out);
        uint32_t hdl_now   = ops->get_wlan_hdl ? ops->get_wlan_hdl(ops->ctx) : 0u;
        if (stop_now != 0u || yield_now != 0u || closing != 0u || stk_busy != 0u || hdl_now != 0u) {
            d->reason = BG_ABORT;
            d->blockers |= BG_BIT(BG_ABORT);
            if (stop_now) d->blockers |= BG_BIT(BG_STOP);
            if (yield_now) d->blockers |= BG_BIT(BG_YIELD);
            if (closing) d->blockers |= BG_BIT(BG_CLOSING);
            if (stk_busy) d->blockers |= BG_BIT(BG_LOAD(st->yield_timed_out) ? BG_TIMEOUT : BG_LATCH);
            if (hdl_now) d->blockers |= BG_BIT(BG_HANDLE);
            d->wlan_hdl = hdl_now;
            uint32_t abort_st = (stop_now != 0u) ? PRO_BG_WIFI_ST_DISABLED : PRO_BG_WIFI_ST_YIELDED;
            __atomic_store_n(&st->state, abort_st, __ATOMIC_RELEASE);
            if (abort_st == PRO_BG_WIFI_ST_YIELDED && yield_now != 0u) {
                bgw_ack_yield(st, ops);
            }
            bgw_leave(st);
            ret_st = abort_st;
            goto scrub_and_return;
        }
        uint32_t media = ops->is_card_busy && ops->is_card_busy(ops->ctx);
        uint32_t capture = ops->is_capture_busy && ops->is_capture_busy(ops->ctx);
        if (gate != PRO_BG_WIFI_RADIO_READY || media || capture) {
            if (gate == PRO_BG_WIFI_RADIO_UNLOADED) d->blockers |= BG_BIT(BG_UNLOADED);
            if (media) d->blockers |= BG_BIT(BG_MEDIA);
            if (capture || gate == PRO_BG_WIFI_RADIO_CAPTURE) d->blockers |= BG_BIT(BG_BURST);
            d->reason = BG_ABORT;
            d->blockers |= BG_BIT(BG_ABORT);
            bgw_leave(st);
            goto scrub_and_return;
        }
    }

    /* Power ON BCM43438 + Probe SDIO/DHD + Init KASAGO DHCP Pool */
    st->attempts_total += 1u;
    __atomic_store_n(&st->state, PRO_BG_WIFI_ST_CONNECTING, __ATOMIC_RELEASE);

    bgw_call(ops, WIFI_OPEN, 0u);
    int32_t rc_open = ops->wifi_open ? ops->wifi_open(ops->ctx) : -1;
    bgw_call(ops, WIFI_OPEN | CALL_END, (uint32_t)rc_open);
    st->last_rc = rc_open;
    if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_OPEN, (uint32_t)rc_open, st->attempts_total, ops->ctx);
    if (rc_open != 0) {
        st->open_fails += 1u;
        if (rc_open != BGW_OPEN_SKIPPED) (void)bgw_close(st, ops, PRO_BG_WIFI_CLOSE_FAIL);
        uint32_t fail_st = PRO_BG_WIFI_ST_BACKOFF;
        if (__atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) != 0u) {
            fail_st = PRO_BG_WIFI_ST_DISABLED;
        } else if (__atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) != 0u) {
            fail_st = PRO_BG_WIFI_ST_YIELDED;
            bgw_ack_yield(st, ops);
        } else {
            uint32_t t_end = ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : now;
            bgw_backoff(st, t_end, d->power);
        }
        __atomic_store_n(&st->state, fail_st, __ATOMIC_RELEASE);
        bgw_leave(st);
        ret_st = fail_st;
        goto scrub_and_return;
    }

    __atomic_store_n(&st->bg_owned, 1u, __ATOMIC_SEQ_CST);

    /* 13. Try up to 2 saved hotspot candidates per wake cycle before powering radio OFF.
     * Explicit SD override A:\GFX_WIFI.TXT (Priority 1) always goes first! */
    uint32_t max_tries = (ncreds > 1u) ? 2u : 1u;
    uint32_t start_idx = (creds[0].src == PRO_BG_WIFI_CRED_SD_TXT) ? 0u : (st->next_cand_idx % ncreds);
    uint32_t connected = 0u;
    uint32_t got_ip = 0u, got_gw = 0u;

    for (uint32_t t = 0u; t < max_tries; ++t) {
        if (bgw_recheck_radio(st, ops) != PRO_BG_WIFI_RADIO_READY ||
            __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) != 0u ||
            (ops->is_sleeping && ops->is_sleeping(ops->ctx) != 0u)) {
            break;
        }
        uint32_t idx = (start_idx + t) % ncreds;
        const ProBgWifiCred *c = &creds[idx];
        st->cred_src        = c->src;
        st->active_sec_mode = c->sec_mode;
        st->active_ssid_len = c->ssid_len;
        bgw_memclr(st->active_ssid_tag, sizeof(st->active_ssid_tag));
        if (ops->diag_mark) {
            uint32_t meta = ((uint32_t)c->src << 16u) | ((ncreds & 0xFFu) << 8u) | (uint32_t)c->sec_mode;
            ops->diag_mark(PRO_BG_WIFI_DLOG_CRED_OK, meta, (uint32_t)c->ssid_len, ops->ctx);
        }

        ProBgWifiJoinCfg jcfg;
        bgw_memclr(&jcfg, (uint32_t)sizeof(jcfg));
        jcfg.ssid_len = (uint32_t)c->ssid_len;
        bgw_memcpy(jcfg.ssid, c->ssid, (uint32_t)c->ssid_len);
        jcfg.sec_mode = c->sec_mode;
        jcfg.pass_len = (uint32_t)c->pass_len;
        bgw_memcpy(jcfg.pass, c->pass, (uint32_t)c->pass_len);
        jcfg.join_cb  = 0u;

        bgw_call(ops, WIFI_L2, 0u);
        int32_t rc_join = ops->wifi_join_l2 ? ops->wifi_join_l2(&jcfg, ops->ctx) : -1;
        /* ReAud-2 P2-2: Scrub plaintext passphrase in jcfg immediately after wifi_join_l2()! */
        bgw_memclr(&jcfg, (uint32_t)sizeof(jcfg));
        bgw_call(ops, WIFI_L2 | CALL_END, (uint32_t)rc_join);
        st->last_rc = rc_join;
        if (rc_join != 0) {
            st->join_fails += 1u;
            if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_JOIN, (uint32_t)rc_join, 0x00010000u | idx, ops->ctx);
            st->next_cand_idx = (idx + 1u) % ncreds;
            continue;
        }

        /* L2 associated -> run bounded DHCP with instant abort on yield/stop */
        if (bgw_recheck_radio(st, ops) != PRO_BG_WIFI_RADIO_READY ||
            __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST)) break;
        bgw_call(ops, WIFI_DHCP, 0u);
        int32_t rc_dhcp = ops->wifi_dhcp_wait
                              ? ops->wifi_dhcp_wait(&st->yield_req, &st->stop_req, &got_ip, &got_gw, ops->ctx)
                              : -1;
        bgw_call(ops, WIFI_DHCP | CALL_END, (uint32_t)rc_dhcp);
        st->last_rc = rc_dhcp;
        if (rc_dhcp == 0 && got_ip != 0u) {
            connected = 1u;
            st->active_cand_idx = idx;
            st->next_cand_idx   = idx; /* Sticky: try this working hotspot first next boot/wake */
            break;
        }
        st->dhcp_fails += 1u;
        if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_JOIN, (uint32_t)rc_dhcp, 0x00020000u | idx, ops->ctx);
        st->next_cand_idx = (idx + 1u) % ncreds;
    }

    /* ReAud-2 P2-2: Scrub stack credentials immediately after candidate loop (before callbacks/close!) */
    bgw_memclr(creds, (uint32_t)sizeof(creds));

    if (connected != 0u && bgw_recheck_radio(st, ops) != PRO_BG_WIFI_RADIO_STOCK &&
        __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) == 0u) {
        st->sta_ip       = got_ip;
        st->sta_gw       = got_gw;
        st->backoff_step = 0u;
        st->connects_ok += 1u;
        /* KB-Aud-2 P1-2: Keep in_hw_op == 1 across state = CONNECTED and ops->on_connected()
         * so concurrent gfx_pro_bg_wifi_yield_sync() cannot close Wi-Fi underneath on_connected()! */
        __atomic_store_n(&st->state, PRO_BG_WIFI_ST_CONNECTED, __ATOMIC_RELEASE);
        if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_JOIN, 0u, 0u, ops->ctx);
        if (ops->on_connected) ops->on_connected(got_ip, got_gw, ops->ctx);
        /* Re-check yield_req & stop_req with SEQ_CST BEFORE releasing in_hw_op refcount! */
        if (bgw_recheck_radio(st, ops) != PRO_BG_WIFI_RADIO_STOCK &&
            __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) == 0u) {
            bgw_leave(st);
            ret_st = PRO_BG_WIFI_ST_CONNECTED;
            goto scrub_and_return;
        }
        /* Yield/stop arrived during on_connected() -> cleanly undo & tear down while in_hw_op==1! */
        if (ops->on_disconnected) {
            uint32_t late_why = (__atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) != 0u)
                                    ? PRO_BG_WIFI_CLOSE_POWEROFF
                                    : PRO_BG_WIFI_CLOSE_YIELD;
            ops->on_disconnected(late_why, ops->ctx);
        }
        st->sta_ip = 0u;
        st->sta_gw = 0u;
    }

    /* Failed or aborted -> ALWAYS power OFF BCM43438 immediately (0 battery drain!) */
    uint32_t close_why = PRO_BG_WIFI_CLOSE_FAIL;
    uint32_t next_st   = PRO_BG_WIFI_ST_BACKOFF;
    if (__atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) != 0u) {
        close_why = PRO_BG_WIFI_CLOSE_POWEROFF;
        next_st   = PRO_BG_WIFI_ST_DISABLED;
    } else if (__atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) != 0u) {
        close_why = PRO_BG_WIFI_CLOSE_YIELD;
        next_st   = PRO_BG_WIFI_ST_YIELDED;
    } else if (ops->is_sleeping && ops->is_sleeping(ops->ctx) != 0u) {
        close_why = PRO_BG_WIFI_CLOSE_SLEEP;
        next_st   = PRO_BG_WIFI_ST_PAUSED_SLEEP;
    }

    /* ReAud-2 P1-2: Serialize wifi_close() via atomic bg_owned exchange 1 -> 0 while in_hw_op==1 */
    if (__atomic_exchange_n(&st->bg_owned, 0u, __ATOMIC_SEQ_CST) != 0u) {
        (void)bgw_close(st, ops, close_why);
    }
    st->last_close_reason = close_why;
    if (ops->diag_mark) ops->diag_mark(PRO_BG_WIFI_DLOG_CLOSE, close_why, st->attempts_total, ops->ctx);

    if (next_st == PRO_BG_WIFI_ST_BACKOFF) {
        uint32_t t_end = ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : now;
        bgw_backoff(st, t_end, d->power);
    }
    __atomic_store_n(&st->state, next_st, __ATOMIC_RELEASE);
    if (next_st == PRO_BG_WIFI_ST_YIELDED) {
        bgw_ack_yield(st, ops);
    }
    bgw_leave(st);
    ret_st = next_st;

scrub_and_return:
    bgw_memclr(creds, (uint32_t)sizeof(creds));
    bgw_memclr(scratch_4k, PRO_BG_WIFI_SCRATCH_SIZE);
    return ret_st;

poweroff:
    bgw_teardown_owned(st, ops, PRO_BG_WIFI_CLOSE_POWEROFF);
    cur_st = PRO_BG_WIFI_ST_DISABLED;
    goto publish_state;
acknowledge_yield:
    bgw_teardown_owned(st, ops, PRO_BG_WIFI_CLOSE_YIELD);
    __atomic_store_n(&st->retry_now_req, 0u, __ATOMIC_RELEASE);
    bgw_ack_yield(st, ops);
yielded:
    cur_st = PRO_BG_WIFI_ST_YIELDED;
publish_state:
    __atomic_store_n(&st->state, cur_st, __ATOMIC_RELEASE);
    return cur_st;
}

/* The tag is the low 16 bits of the poll tick. Repeated stages carry a
 * field index, so unrelated ring writers may interleave safely. */
BGW_NOINLINE static void bgw_publish(const ProBgWifiOps *ops, ProBgWifiDiag *d, uint32_t periodic) {
    uint32_t now = d->tick;
    uint32_t changed = d->reason != bg_live.reason || d->state != bg_live.state ||
                       d->blockers != bg_live.blockers || !bg_live.version;
    if (ops->diag_mark && (changed || periodic) && pro_wifi_budget(&bg_events, now, 3u)) {
        uint32_t tag = now << 16;
        const ProBgWifiRadioStatus *r = &d->radio;
#define BYTES(a,b,c,e) ((uint32_t)(a) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(e) << 24))
        static const uint16_t keys[] = {
            WIFI_GATE, WIFI_RADIO, WIFI_RADIO | 0x100, WIFI_NET, WIFI_NET | 0x100,
            WIFI_MEDIA, WIFI_MEDIA | 0x100, WIFI_MEDIA | 0x200, WIFI_CONTROL,
            WIFI_CONTROL | 0x100, WIFI_CONTROL | 0x200, WIFI_CONTROL | 0x300
        };
        const uint32_t words[] = {
            d->blockers,
            BYTES(r->ovl51_loaded, r->tether, r->pcss, r->mobile_wlan),
            BYTES(r->ui, r->next_ui, r->drive, r->dmex_state),
            BYTES(r->interval, r->netdrv_inited, d->usb_mode, d->usb_link), r->ptpip_owner,
            ((uint32_t)d->screen << 16) | (d->slots << 9) | d->media,
            BYTES(d->menu, d->sleep, d->usb_mtp, d->batt),
            BYTES(d->vbus, d->charging, d->gauge_valid, d->burst),
            d->flags, d->wlan_hdl, d->recmvr, d->deadline
        };
        _Static_assert(sizeof(words) == 2u * sizeof(keys), "complete trace group");
        for (unsigned i = 0; i < sizeof(words)/sizeof(words[0]); ++i) {
            uint32_t field = i ? (keys[i] >> 8) : (d->reason << 8) | d->state;
            ops->diag_mark(keys[i] & 255u, tag | field, words[i], ops->ctx);
        }
#undef BYTES
    }
    d->version = 1u;
    d->dropped = bg_events.dropped + BG_LOAD(bg_calls.dropped);
    if (d->reason && !__atomic_load_n(&bg_pending, __ATOMIC_ACQUIRE)) {
        bgw_memcpy(&bg_first, d, sizeof(*d));
        __atomic_store_n(&bg_pending, 1u, __ATOMIC_RELEASE);
    }
    __atomic_fetch_add(&bg_seq, 1u, __ATOMIC_ACQ_REL);
    pro_wifi_copy_snapshot(&bg_live, d, sizeof(*d), 1u);
    __atomic_fetch_add(&bg_seq, 1u, __ATOMIC_RELEASE);
}

BGW_NOINLINE uint32_t gfx_pro_bg_wifi_step(ProBgWifiSharedState *st,
                                           const ProBgWifiOps *ops, uint8_t *scratch_4k) {
    if (!st || !ops || !scratch_4k) return 0u;
    if (st->magic != PRO_BG_WIFI_STATE_MAGIC) gfx_pro_bg_wifi_init_state(st);
    ProBgWifiDiag d;
    bgw_memclr(&d, sizeof(d));
    d.tick = ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : 0u;
    __atomic_store_n(&bg_tick, d.tick, __ATOMIC_RELAXED);
    if (!st->boot_seen) {
        if (!st->boot_tick) st->boot_tick = d.tick;
        st->boot_seen = 1u;
    }
    uint32_t entry = !bg_entered || d.tick - bg_heartbeat >= 1000u;
    if (entry && ops->diag_mark) {
        bg_entered = 1u;
        bg_heartbeat = d.tick;
        ops->diag_mark(WIFI_TICK, d.tick, 0xcbu | (BG_LOAD(st->ab_freeze) << 9), ops->ctx);
    }
    if (BG_LOAD(st->ab_freeze)) {
        d.state = BG_LOAD(st->state);
        d.flags = 1u;
        d.reason = BG_FREEZE;
        d.blockers = BG_BIT(BG_FREEZE);
        bgw_publish(ops, &d, entry);
        if (entry && ops->diag_mark)
            ops->diag_mark(WIFI_TICK, d.tick, 0x3cbu | (d.state << 16), ops->ctx);
        return d.state;
    }
    uint32_t gate = bgw_sample(st, ops, &d);
    uint32_t state = bgw_run(st, ops, scratch_4k, &d, gate);
    d.state = state;
    bgw_publish(ops, &d, entry);
    if (entry && ops->diag_mark)
        ops->diag_mark(WIFI_TICK, d.tick, 0x1cbu | (state << 16), ops->ctx);
    return state;
}

/* v0.4.20 QA P3: Current RTOS Task ID helper (1u fallback for single-thread host tests). */
BGW_NO_NEON static inline uint32_t bgw_current_tid(void) {
#if defined(__arm__) && !defined(PRO_BG_WIFI_HOST_TEST)
    return ((uint32_t (*)(void))PRO_BG_WIFI_FW_GET_TID)();
#else
    return 1u;
#endif
}

enum {
    BGW_HOOK_INIT = 1, BGW_HOOK_DHD, BGW_HOOK_PREZERO,
    BGW_HOOK_WL_PREINIT, BGW_HOOK_OPEN, BGW_HOOK_WL_OPEN
};

/* F7 FIX + v0.4.20 QA P3 + ReAud-2 P1-1/P1-2/P2-1: Pure host-testable synchronous stock-Wi-Fi yield
 * with 13.0 s timeout (650 * 20 ms), 15.0 s stock-busy latch (even when idle!), Dekker SEQ_CST barrier,
 * atomic single-owner wifi_close(), fail-closed busy (-1), and exact caller-TID verification! */
BGW_NOINLINE int32_t gfx_pro_bg_wifi_yield_sync_tid(ProBgWifiSharedState *st,
                                                    const ProBgWifiOps *ops,
                                                    void (*begin_close_barrier)(void *ctx),
                                                    void (*end_close_barrier)(void *ctx),
                                                    uint32_t hook_id,
                                                    uint32_t caller_tid) {
    if (!st || __atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) != PRO_BG_WIFI_STATE_MAGIC) return 0;
    /* Z21 get_tid returns zero outside task context. Never wait there or in TSK_TIMER. */
    if (pro_bg_wifi_hook_context(caller_tid) != 0) {
        __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
        __atomic_store_n(&st->yield_timed_out, 1u, __ATOMIC_SEQ_CST);
        return -1;
    }
    if (__atomic_load_n(&st->internal_call, __ATOMIC_SEQ_CST) == caller_tid) return 0;

    uint32_t now = (ops && ops->get_tick_10ms) ? ops->get_tick_10ms(ops->ctx) : 0u;
    /* Never clear a skipped void initializer just because join finally returned.
     * Only a fresh initialization after a quiet interval may start a new chain. */
    if (__atomic_load_n(&st->yield_timed_out, __ATOMIC_SEQ_CST)) {
        if ((hook_id != BGW_HOOK_PREZERO && hook_id != BGW_HOOK_DHD &&
             hook_id != BGW_HOOK_WL_PREINIT) || bgw_check_stock_busy(st, now) ||
            __atomic_load_n(&st->in_hw_op, __ATOMIC_SEQ_CST)) return -1;
        __atomic_store_n(&st->yield_timed_out, 0u, __ATOMIC_SEQ_CST);
    }

    /* Publish the cooldown and yield before inspecting either worker. */
    bgw_arm_stock_busy(st, now);
    __atomic_store_n(&st->retry_now_req, 0u, __ATOMIC_SEQ_CST);
    __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);

    uint32_t owned = __atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST);
    uint32_t in_op = __atomic_load_n(&st->in_hw_op, __ATOMIC_SEQ_CST);
    uint32_t cur_s = __atomic_load_n(&st->state, __ATOMIC_SEQ_CST);
    if (owned == 0u && in_op == 0u &&
        !(ops && ops->is_ota_busy && ops->is_ota_busy(ops->ctx)) &&
        cur_s != PRO_BG_WIFI_ST_CONNECTING && cur_s != PRO_BG_WIFI_ST_CONNECTED) {
        if (__atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) == 0u) {
            __atomic_store_n(&st->state, PRO_BG_WIFI_ST_YIELDED, __ATOMIC_RELEASE);
        }
        return 0;
    }

    st->yields_to_stock += 1u;

    /* Hold the outer close reference until the yield state is published. */
    if (begin_close_barrier) {
        begin_close_barrier(ops ? ops->ctx : (void *)0);
    }

    /* Claim the operation BEFORE clearing bg_owned. Otherwise a concurrent
     * stock hook can observe two zeros and replay during the close. */
    for (uint32_t w = 0u; ; ++w) {
        uint32_t idle = 0u;
        if (!(ops && ops->is_ota_busy && ops->is_ota_busy(ops->ctx)) &&
            __atomic_compare_exchange_n(&st->in_hw_op, &idle, 1u, 0,
                                        __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) break;
        if (w == PRO_BG_WIFI_YIELD_WAIT_STEPS) goto timeout;
        if (ops && ops->delay_10ms) ops->delay_10ms(2u, ops->ctx);
    }
    /* NULL ops models a logical yield in host tests. Hardware always passes
     * k_yield_ops, so a missing or failed close there remains a refusal. */
    uint32_t close_failed = __atomic_exchange_n(&st->bg_owned, 0u, __ATOMIC_SEQ_CST) != 0u &&
                            ops && bgw_close(st, ops, PRO_BG_WIFI_CLOSE_YIELD) != 0;
    bgw_leave(st);
    if (close_failed || __atomic_load_n(&st->yield_timed_out, __ATOMIC_SEQ_CST)) goto timeout;

    /* Refresh 15.0 s stock-busy latch & clear stale retry_now_req from yield completion */
    uint32_t now_end = (ops && ops->get_tick_10ms) ? ops->get_tick_10ms(ops->ctx) : now;
    bgw_arm_stock_busy(st, now_end);
    __atomic_store_n(&st->retry_now_req, 0u, __ATOMIC_SEQ_CST);

    /* Only clear yield_req AFTER both in_hw_op == 0 AND bg_owned == 0! */
    bgw_ack_yield(st, ops);
    __atomic_store_n(&st->state, PRO_BG_WIFI_ST_YIELDED, __ATOMIC_RELEASE);
    st->last_close_reason = PRO_BG_WIFI_CLOSE_YIELD;
    if (end_close_barrier) end_close_barrier(ops ? ops->ctx : (void *)0);
    if (ops && ops->diag_mark) {
        ops->diag_mark(PRO_BG_WIFI_DLOG_CLOSE, PRO_BG_WIFI_CLOSE_YIELD,
                       (hook_id << 16u) | (st->yields_to_stock & 0xFFFFu), ops->ctx);
    }
    return 0;

timeout:
    /* Start the quiet interval at failure, even if the wait itself exceeded 15s. */
    bgw_arm_stock_busy(st, ops && ops->get_tick_10ms ? ops->get_tick_10ms(ops->ctx) : now);
    __atomic_store_n(&st->yield_timed_out, 1u, __ATOMIC_SEQ_CST);
    __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
    if (end_close_barrier) end_close_barrier(ops ? ops->ctx : (void *)0);
    if (ops && ops->diag_mark) {
        ops->diag_mark(PRO_BG_WIFI_DLOG_CLOSE, PRO_BG_WIFI_CLOSE_YIELD,
                       0x80000000u | (hook_id << 16u) | (st->yields_to_stock & 0xffffu), ops->ctx);
    }
    return -1;
}

BGW_NOINLINE int32_t gfx_pro_bg_wifi_yield_sync(ProBgWifiSharedState *st,
                                                const ProBgWifiOps *ops,
                                                void (*begin_close_barrier)(void *ctx),
                                                void (*end_close_barrier)(void *ctx),
                                                uint32_t hook_id) {
    return gfx_pro_bg_wifi_yield_sync_tid(st, ops, begin_close_barrier, end_close_barrier,
                                          hook_id, bgw_current_tid());
}

/* v0.4.25 DHD Cold-Boot 100% tx_realloc Fix:
 * Stock osl_attach (0x043C32BC) sets tx_pool->headroom_reserve = 0x10 (16 B) while dlmalloc
 * (0x0140AE00) allocates the 224 x 2048 B TX pktpool 8-byte aligned (75% chance non-32B-aligned).
 * After 4 B BDC + 12 B SDPCM headers, headroom = 0 B -> dhdsdio_txpkt (0x043CB24C) hits
 * 0x043CAE60 (dhd->tx_realloc++ + PKTGET + memcpy + PKTFREE) on 100% of TX packets!
 * Raising headroom_reserve 0x10 -> 0x30 (48 B) provides 32 B in-place DMA alignment slack
 * (leaving 2000 B >> 1514 B Ethernet MTU tailroom) and drives tx_realloc to 0% on all boots. */
#define PRO_BG_WIFI_FW_DHD_PKTPOOL_MGR_ADDR  0x03B76710u
#define PRO_BG_WIFI_DHD_TX_HDR_STOCK         0x10u
#define PRO_BG_WIFI_DHD_TX_HDR_ALIGNED       0x30u

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_fix_dhd_tx_headroom_slot(uint32_t *headroom_slot) {
    if (headroom_slot == (uint32_t *)0) return 0u;
    uint32_t cur = __atomic_load_n(headroom_slot, __ATOMIC_ACQUIRE);
    if (cur == PRO_BG_WIFI_DHD_TX_HDR_STOCK) {
        __atomic_store_n(headroom_slot, PRO_BG_WIFI_DHD_TX_HDR_ALIGNED, __ATOMIC_RELEASE);
        return 1u;
    }
    return 0u;
}

/* ============================================================================
 * 4. Bare-Metal ARMv7 Hardware HAL & Stock Wi-Fi Coexistence Yield Hooks
 * ============================================================================ */

#if defined(__arm__) && !defined(PRO_BG_WIFI_HOST_TEST)

BGW_NO_NEON ProBgWifiSharedState *gfx_pro_bg_wifi_get_state(void) {
    ProBgWifiSharedState *st = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
    if (st->magic != PRO_BG_WIFI_STATE_MAGIC) {
        gfx_pro_bg_wifi_init_state(st);
    }
    return st;
}

BGW_NO_NEON void gfx_pro_bg_wifi_request_stop(uint32_t reason) {
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    st->last_close_reason = reason;
    __atomic_store_n(&st->stop_req, 1u, __ATOMIC_RELEASE);
    ProOtaSharedState *ota = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (ota->magic == PRO_OTA_STATE_MAGIC) {
        __atomic_store_n(&ota->wifi_up, 0u, __ATOMIC_RELEASE);
    }
}

BGW_NO_NEON void gfx_pro_bg_wifi_request_retry_now(void) {
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    if (pro_bg_wifi_hw_radio_gate(st) != PRO_BG_WIFI_RADIO_READY ||
        __atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) ||
        __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST)) return;
    __atomic_store_n(&st->retry_now_req, 1u, __ATOMIC_RELEASE);
}

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_get_hud_state(void) {
    const ProBgWifiSharedState *st = (const ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
    if (st->magic != PRO_BG_WIFI_STATE_MAGIC) return 0u;
    uint32_t s = __atomic_load_n(&st->state, __ATOMIC_ACQUIRE);
    if (s == PRO_BG_WIFI_ST_CONNECTED) return 2u;
    if (s == PRO_BG_WIFI_ST_CONNECTING) return 1u;
    return 0u;
}

BGW_NO_NEON static uint32_t bgw_hw_tick_10ms(void *ctx) {
    (void)ctx;
    uint32_t t = 0u;
    ((void (*)(uint32_t *, uint32_t *))PRO_OTA_FW_TICK_GET)(&t, (uint32_t *)0);
    return t;
}

BGW_NO_NEON static void bgw_hw_delay_10ms(uint32_t ticks, void *ctx) {
    (void)ctx;
    ((void (*)(uint32_t))PRO_OTA_FW_DLY_TSK)(ticks);
}

BGW_NO_NEON static uint32_t bgw_hw_get_menu_val(void *ctx) {
    (void)ctx;
    if (gfx_pro_native_menus_get_val != (uint32_t (*)(uint32_t))0) {
        return gfx_pro_native_menus_get_val(PRO_BG_WIFI_MENU_ID);
    }
    return PRO_BG_WIFI_MENU_AUTO_ON;
}

BGW_NO_NEON static uint32_t bgw_hw_is_sleeping(void *ctx) {
    (void)ctx;
    if (gfx_pro_m1_is_sleeping != (uint32_t (*)(void))0) {
#ifdef PRO_STILLS
        extern uint32_t gfx_pro_stills_hil_desk_standby_poll_ok(void);
        if (gfx_pro_stills_hil_desk_standby_poll_ok()) return 0;
#endif
        return gfx_pro_m1_is_sleeping();
    }
    return 0u;
}

BGW_NOINLINE uint32_t pro_wifi_media_bits(void) {
    return gfx_pro_media_activity_bits();
}

BGW_NOINLINE uint32_t pro_wifi_mount_id(uint32_t slot) {
    return gfx_pro_sd_slot_live(slot) ? (uint32_t)(uintptr_t)gfx_pro_sd_mount_ptr(slot) : 0u;
}

BGW_NO_NEON static uint32_t bgw_hw_is_card_busy(void *ctx) {
    (void)ctx;
    return pro_wifi_media_bits() != 0u;
}

BGW_NO_NEON static uint32_t bgw_hw_radio_gate(ProBgWifiSharedState *st, void *ctx) {
    (void)ctx;
    return pro_bg_wifi_hw_radio_gate(st);
}

BGW_NO_NEON static uint32_t bgw_hw_abort_radio(void) {
    ProBgWifiSharedState *st = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
    return bgw_apply_radio_gate(st, pro_bg_wifi_hw_radio_gate(st)) != PRO_BG_WIFI_RADIO_READY ||
           __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST);
}

BGW_NO_NEON static uint32_t bgw_hw_is_capture_busy(void *ctx) {
    (void)ctx;
    return pro_bg_wifi_capture_screen(*(const volatile uint16_t *)0x01CC6424u) ||
           pro_bg_wifi_recording(*(const volatile uint32_t *)0x02F3BDECu) ||
           (gfx_pro_m1_is_burst_or_stack_busy && gfx_pro_m1_is_burst_or_stack_busy());
}

BGW_NOINLINE static void bgw_hw_sample(ProBgWifiDiag *d, void *ctx) {
    (void)ctx;
    const ProOtaSharedState *ota = (const ProOtaSharedState *)PRO_OTA_SHARED_ADDR;
    if (BG_LOAD(ota->magic) == PRO_OTA_STATE_MAGIC)
        d->flags = !!BG_LOAD(ota->in_sock_io) << 10;
    d->radio = pro_bg_wifi_hw_radio_status();
    d->usb_mode = pro_bg_wifi_read8(PRO_BG_WIFI_FW_USB_MODE_ADDR);
    d->usb_link = pro_bg_wifi_read8(PRO_BG_WIFI_FW_USB_LINK_ADDR);
    d->usb_mtp = d->usb_mode >= 2u && d->usb_mode <= 4u && d->usb_link >= 8u && d->usb_link <= 11u;
    d->media = (uint16_t)pro_wifi_media_bits();
    d->slots = !!pro_wifi_mount_id(0u) | (!!pro_wifi_mount_id(1u) << 1);
    d->screen = *(const volatile uint16_t *)0x01CC6424u;
    d->recmvr = *(const volatile uint32_t *)0x02F3BDECu;
    d->burst = gfx_pro_m1_is_burst_or_stack_busy && gfx_pro_m1_is_burst_or_stack_busy();
    d->vbus = pro_bg_wifi_read8(PRO_BG_WIFI_FW_VBUS_ADDR);
    d->charging = pro_bg_wifi_read8(PRO_BG_WIFI_FW_CHARGING_ADDR);
    d->power = pro_bg_wifi_usb_power(d->vbus, d->charging);
    uint32_t soc = *(const volatile uint32_t *)PRO_BG_WIFI_FW_BATT_SOC_ADDR;
    d->gauge_valid = pro_bg_wifi_read8(0x01878F68u) && pro_bg_wifi_read8(0x01878F6Cu) && soc <= 100u;
    d->batt = d->gauge_valid ? soc : 100u;
}

BGW_NOINLINE static int32_t bgw_hw_read_sd_wifi_txt(char *dst, uint32_t cap, void *ctx) {
    (void)ctx;
    uint32_t drv = ((uint32_t (*)(uint32_t))PRO_OTA_FW_FS_DRIVE_LETTER)(0u);
    char path[20];
    path[0] = (char)((drv >= 'A' && drv <= 'Z') ? drv : 'A');
    path[1] = ':'; path[2] = '\\';
    const char *fn = "GFX_WIFI.TXT";
    uint32_t i = 0u;
    while (fn[i] != '\0') { path[3u + i] = fn[i]; ++i; }
    path[3u + i] = '\0';

    uint32_t h = ((uint32_t (*)(const char *, uint32_t))PRO_OTA_FW_FS_OPEN)(path, 0u);
    if (h == 0u) return -1;
    int32_t rd = ((int32_t (*)(uint32_t, uint32_t, void *))PRO_OTA_FW_FS_READ)(h, cap, dst);
    (void)((int32_t (*)(uint32_t, uint32_t, uint32_t))PRO_OTA_FW_FS_CLOSE)(h, 0u, 0u);
    return rd;
}

BGW_NOINLINE static uint32_t bgw_hw_read_bkup_wifi(char out_ssid[32], uint8_t *out_sec,
                                                   char out_pass[64], void *ctx) {
    (void)ctx;
    const volatile uint8_t *base = (const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_BKUP_SSID_ADDR;
    for (uint32_t i = 0u; i < 32u; ++i) out_ssid[i] = (char)base[i];
    *out_sec = base[0x20u];
    for (uint32_t i = 0u; i < 64u; ++i) out_pass[i] = (char)base[0x21u + i];
    return 1u;
}

BGW_NOINLINE static int32_t bgw_hw_read_ap_table(uint8_t *dst_0x540, void *ctx) {
    (void)ctx;
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    uint8_t nor_ready  = *(const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_NOR_READY_ADDR;
    volatile uint8_t *loaded = (volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_AP_LOADED_ADDR;
    int32_t rc = -2;
    /* Z28: the lockless cold path clears the manager and publishes its
     * initialized byte even on read failure. Keep stock startup out of it. */
    bgw_enter(st);
    uint8_t was_loaded = __atomic_load_n(loaded, __ATOMIC_ACQUIRE);
    if (was_loaded == 1u) {
        const volatile uint8_t *cache = (const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_AP_CACHE_ADDR;
        for (uint32_t i = 0; i < PRO_BG_WIFI_AP_TBL_BYTES; ++i) dst_0x540[i] = cache[i];
        if (__atomic_load_n(loaded, __ATOMIC_ACQUIRE) == 1u) rc = 0;
    } else if (was_loaded == 0u && nor_ready == 1u && !bgw_hw_abort_radio() &&
               !bgw_check_stock_busy(st, bgw_hw_tick_10ms(ctx)) &&
               pro_bg_wifi_cold_ap_allowed(pro_bg_wifi_read8(PRO_BG_WIFI_FW_UI_MODE),
                                           pro_bg_wifi_read8(PRO_BG_WIFI_FW_NEXT_UI_MODE)) &&
               __atomic_load_n(loaded, __ATOMIC_ACQUIRE) == 0u) {
        rc = ((int32_t (*)(void *))PRO_BG_WIFI_FW_AP_TBL_READ)(dst_0x540);
        if (rc != 0 && pro_bg_wifi_cold_ap_allowed(pro_bg_wifi_read8(PRO_BG_WIFI_FW_UI_MODE),
                                                    pro_bg_wifi_read8(PRO_BG_WIFI_FW_NEXT_UI_MODE))) {
            /* Undo only the cold reader's failed publication at 0x0119EE88. */
            uint8_t expected = 1u;
            (void)__atomic_compare_exchange_n(loaded, &expected, 0u, 0, __ATOMIC_SEQ_CST, __ATOMIC_RELAXED);
        }
    }
    uint8_t now_loaded = *loaded;
    bgw_leave(st);
    st->last_ap_rc   = rc;
    st->last_ap_diag = (((uint32_t)rc & 0xFFFFu) << 16u) | ((uint32_t)nor_ready << 8u) | (uint32_t)now_loaded;
    return rc;
}

BGW_NO_NEON static uint32_t bgw_hw_get_wlan_hdl(void *ctx) {
    (void)ctx;
    return *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR;
}

BGW_NO_NEON static uint32_t bgw_hw_is_l2_linked(void *ctx) {
    (void)ctx;
    return (*(const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR != 0u) ? 1u : 0u;
}

BGW_NO_NEON static uint32_t bgw_hw_is_wlan_closing(void *ctx) {
    (void)ctx;
    const ProOtaSharedState *ota = (const ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (ota->magic != PRO_OTA_STATE_MAGIC) return 0u;
    return (__atomic_load_n(&ota->wlan_closing, __ATOMIC_SEQ_CST) != 0u) ? 1u : 0u;
}

BGW_NO_NEON static uint32_t bgw_hw_get_ip_cfg(uint32_t *out_ip, uint32_t *out_gw, void *ctx) {
    (void)ctx;
    /* ReAud-2 P1-2 + ReAud3-2 P2-1: Bracket tfGetIpConfig + cfg[3]/cfg[5] with refcounted in_hw_op
     * (SEQ_CST) + SEQ_CST re-check of yield_req/stop_req/bg_owned/wlan_closing before & after hdl! */
    ProBgWifiSharedState *st = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
    uint32_t have_st = (__atomic_load_n(&st->magic, __ATOMIC_ACQUIRE) == PRO_BG_WIFI_STATE_MAGIC) ? 1u : 0u;
    if (have_st != 0u) {
        bgw_enter(st);
        if (__atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) != 0u ||
            __atomic_load_n(&st->stop_req, __ATOMIC_SEQ_CST) != 0u ||
            __atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST) == 0u ||
            bgw_hw_is_wlan_closing((void *)0) != 0u) {
            bgw_leave(st);
            return 0u;
        }
    } else if (bgw_hw_is_wlan_closing((void *)0) != 0u) {
        return 0u;
    }
    uint32_t hdl = *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR;
    uint32_t ip = 0u, gw = 0u, ok = 0u;
    if (hdl != 0u && bgw_hw_is_wlan_closing((void *)0) == 0u && !bgw_hw_abort_radio()) {
        const uint32_t *cfg = ((const uint32_t *(*)(uint32_t, uint32_t))PRO_BG_WIFI_FW_GET_IP_CFG)(hdl, 0u);
        if (cfg != (const uint32_t *)0 && cfg[3] != 0u) {
            ip = cfg[3];
            gw = cfg[5];
            ok = 1u;
        }
    }
    if (have_st != 0u) {
        bgw_leave(st);
    }
    if (ok != 0u) {
        if (out_ip) *out_ip = ip;
        if (out_gw) *out_gw = gw;
    }
    return ok;
}

BGW_NOINLINE static int32_t bgw_hw_wifi_open(void *ctx) {
    (void)ctx;
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    uint32_t tid = bgw_current_tid();
    if (!tid || tid == PRO_BG_WIFI_TIMER_TID || bgw_hw_abort_radio()) return BGW_OPEN_SKIPPED;
    __atomic_store_n(&st->internal_call, tid, __ATOMIC_RELEASE);

    uint32_t now = bgw_hw_tick_10ms(ctx);
    uint32_t trace = pro_wifi_budget(&bg_calls, now, 32u);
    if (trace) gfx_pro_diag_mark(WIFI_CALL, (now << 16) | WIFI_PREZERO, 0u);
    ((void (*)(void))PRO_BG_WIFI_FW_PREZERO)();
    if (trace) gfx_pro_diag_mark(WIFI_CALL, (now << 16) | WIFI_PREZERO | CALL_END, 0u);
    if (trace) gfx_pro_diag_mark(WIFI_CALL, (now << 16) | WIFI_INIT, 0u);
    ((void (*)(void *))PRO_BG_WIFI_FW_WIFI_INIT)((void *)0);
    if (trace) gfx_pro_diag_mark(WIFI_CALL, (now << 16) | WIFI_INIT | CALL_END, 0u);

    ProBgWifiOpenCfg ocfg;
    bgw_memclr(&ocfg, (uint32_t)sizeof(ocfg));
    ocfg.mode      = 1u; /* STA mode */
    ocfg.static_ip = 0u; /* DHCP */
    ocfg.open_cb   = 0u;
    ocfg.link_drop_cb = 0u;

    int32_t rc = bgw_hw_abort_radio() ? BGW_OPEN_SKIPPED :
        ((int32_t (*)(const void *))PRO_BG_WIFI_FW_WIFI_OPEN)(&ocfg);
    if (rc == 0) {
        uint32_t mgr = *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_DHD_PKTPOOL_MGR_ADDR;
        if (mgr >= 0x01000000u && mgr <= 0x20000000u && (mgr & 3u) == 0u) {
            (void)gfx_pro_bg_wifi_fix_dhd_tx_headroom_slot((uint32_t *)(uintptr_t)(mgr + 0x10u));
        }
    }
    __atomic_store_n(&st->internal_call, 0u, __ATOMIC_RELEASE);
    return rc;
}

BGW_NOINLINE static int32_t bgw_hw_wifi_join_l2(const ProBgWifiJoinCfg *cfg, void *ctx) {
    (void)ctx;
    /* F7 FIX: Early abort before entering blocking 0x02576690 if stock yield/stop requested! */
    if (bgw_hw_abort_radio()) return -252;
    uint8_t bssid[8];
    bgw_memclr(bssid, 8u);
    *(volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_DONE_ADDR = 0u;
    *(volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR   = 0u;

    /* v0.4.17: Match stock 0x02574FB8 by passing 0x025763A4() as 5th argument */
    uint32_t join_arg4 = ((uint32_t (*)(void))PRO_BG_WIFI_FW_JOIN_ARG4_FN)();
    int32_t rc = ((int32_t (*)(uint32_t, const void *, uint8_t *, uint32_t, uint32_t))
                  PRO_BG_WIFI_FW_WIFI_JOIN_L2)(1u, cfg, bssid, 6u, join_arg4);
    if (rc != 0) return rc;
    if (bgw_hw_abort_radio()) return -252;

    /* 0x025763D0 sets 0x034EDC4B = 1 on L2 link-up and 0 on auth/not-found failure */
    if (*(const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR == 0u) {
        return -254;
    }

    /* Mirror stock 0x02574FDC: save join_cfg to 0x032A0450 & mark STA ctx linked */
    bgw_memcpy((void *)(uintptr_t)(PRO_BG_WIFI_FW_STA_CTX_ADDR + 0x14u), cfg, (uint32_t)sizeof(*cfg));
    *(volatile uint8_t *)(uintptr_t)(PRO_BG_WIFI_FW_STA_CTX_ADDR + 0x10u) = 1u;
    return 0;
}

/* Bounded KASAGO DHCP bring-up matching stock 0x025762D0..0x0257636C without infinite hang */
BGW_NOINLINE static int32_t bgw_hw_wifi_dhcp_wait(const volatile uint32_t *abort_a,
                                                  const volatile uint32_t *abort_b,
                                                  uint32_t *out_ip, uint32_t *out_gw,
                                                  void *ctx) {
    (void)ctx;
    uint32_t hdl = *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR;
    if (hdl == 0u || bgw_hw_abort_radio()) return -253;

    uint8_t opt_one = 1u;
    uint32_t opt_neg1 = 0xFFFFFFFFu;
    (void)((int32_t (*)(uint32_t, uint32_t, const void *, uint32_t))PRO_BG_WIFI_FW_SET_IF_OPT)(
        hdl, 0x1406u, &opt_one, 1u);
    (void)((int32_t (*)(uint32_t, uint32_t, const void *, uint32_t))PRO_BG_WIFI_FW_SET_IF_OPT)(
        hdl, 0x2008u, &opt_neg1, 4u);

    /* Bounded tfStartIp (max 25 * 100 ms = 2.5 s) */
    int32_t start_rc = -1;
    for (uint32_t step = 0u; step < 25u; ++step) {
        if (bgw_hw_abort_radio() || (abort_a && __atomic_load_n(abort_a, __ATOMIC_ACQUIRE) != 0u) ||
            (abort_b && __atomic_load_n(abort_b, __ATOMIC_ACQUIRE) != 0u) ||
            *(const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR == 0u) {
            return -252;
        }
        hdl = *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR;
        if (hdl == 0u) return -253;
        start_rc = ((int32_t (*)(uint32_t, uint32_t, uint32_t, uint32_t, uint32_t))
                    PRO_BG_WIFI_FW_START_DHCP)(hdl, 0u, 0u, 0x280u, 1u);
        if (start_rc == 0) break;
        bgw_hw_delay_10ms(10u, (void *)0);
    }
    if (start_rc != 0) return -251;

    /* Bounded DHCP lease poll (max 80 * 100 ms = 8.0 s) */
    for (uint32_t step = 0u; step < PRO_BG_WIFI_DHCP_MAX_STEPS; ++step) {
        if (bgw_hw_abort_radio() || (abort_a && __atomic_load_n(abort_a, __ATOMIC_ACQUIRE) != 0u) ||
            (abort_b && __atomic_load_n(abort_b, __ATOMIC_ACQUIRE) != 0u) ||
            *(const volatile uint8_t *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR == 0u) {
            return -252;
        }
        hdl = *(const volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR;
        if (hdl == 0u) return -253;
        const uint32_t *cfg = ((const uint32_t *(*)(uint32_t, uint32_t))PRO_BG_WIFI_FW_GET_IP_CFG)(hdl, 0u);
        if (cfg != (const uint32_t *)0 && cfg[3] != 0u) {
            if (out_ip) *out_ip = cfg[3];
            if (out_gw) *out_gw = cfg[5];
            return 0;
        }
        bgw_hw_delay_10ms(10u, (void *)0);
    }
    return -250;
}

/* F4 FIX: Hold a close reference and drain any live gfx-ota TCP/tfGetIpConfig
 * BEFORE tearing down KASAGO via wifi_close — closes prio-13/prio-14 UAF & re-arm race! */
BGW_NOINLINE static void bgw_begin_ota_close_barrier(void *ctx) {
    (void)ctx;
    ProOtaSharedState *ota = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (ota->magic != PRO_OTA_STATE_MAGIC) return;
    pro_ota_wlan_close_begin(ota);
    if (gfx_pro_ota_drain(ota, bgw_hw_delay_10ms, ctx) == UINT32_MAX &&
        pro_wifi_budget(&bg_calls, bgw_hw_tick_10ms(ctx), 32u))
        gfx_pro_diag_mark(WIFI_CALL, WIFI_DRAIN, BG_LOAD(ota->drain_timeouts));
}

BGW_NOINLINE static void bgw_end_ota_close_barrier(void *ctx) {
    (void)ctx;
    ProOtaSharedState *ota = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (ota->magic != PRO_OTA_STATE_MAGIC) return;
    pro_ota_wlan_close_end(ota);
}

BGW_NO_NEON static uint32_t bgw_hw_is_ota_busy(void *ctx) {
    (void)ctx;
    const ProOtaSharedState *ota = (const ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    /* A published link also needs the barrier, even between socket calls.
     * It withdraws wifi_up after the cooldown is armed, so only a fresh
     * stock AP/STA publication can enable passive OTA during that cooldown. */
    return ota->magic == PRO_OTA_STATE_MAGIC &&
           (__atomic_load_n(&ota->wifi_up, __ATOMIC_SEQ_CST) ||
            __atomic_load_n(&ota->in_sock_io, __ATOMIC_SEQ_CST));
}

BGW_NOINLINE static int32_t bgw_hw_wifi_close(void *ctx) {
    bgw_begin_ota_close_barrier(ctx);
    if (!pro_bg_wifi_ovl51_ready() || bgw_hw_is_ota_busy(ctx)) {
        /* Retain ownership so a subsequent worker tick can finish teardown. */
        ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
        __atomic_store_n(&st->bg_owned, 1u, __ATOMIC_SEQ_CST);
        __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
        bgw_end_ota_close_barrier(ctx);
        return -1;
    }
    uint32_t close_cfg = 0u; /* callback = NULL */
    int32_t rc = ((int32_t (*)(const uint32_t *))PRO_BG_WIFI_FW_WIFI_CLOSE)(&close_cfg);
    /* v0.4.18: Stock 0x044A7020 never clears 0x03BC52D8 (wlan_hdl); zero it cleanly BEFORE
     * releasing wlan_closing so gfx-ota NEVER reads a freed KASAGO handle! */
    *(volatile uint32_t *)(uintptr_t)PRO_BG_WIFI_FW_WLAN_HDL_ADDR = 0u;
    *(volatile uint8_t  *)(uintptr_t)PRO_BG_WIFI_FW_L2_OK_ADDR    = 0u;
    bgw_end_ota_close_barrier((void *)0);
    return rc;
}

BGW_NO_NEON static void bgw_hw_on_connected(uint32_t ip, uint32_t gw, void *ctx) {
    (void)ip; (void)gw; (void)ctx;
    ProBgWifiSharedState *st = (ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR;
    ProOtaSharedState *ota   = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    uint32_t generation = BG_LOAD(ota->generation);
    /* KB-Aud-2 P1-2: Re-check wlan_closing == 0 && yield_req == 0 && bg_owned != 0 with SEQ_CST
     * before publishing ota->wifi_up = 1 so stock Wi-Fi yield cannot race with OTA arming! */
    if (ota->magic == PRO_OTA_STATE_MAGIC && st->magic == PRO_BG_WIFI_STATE_MAGIC &&
        __atomic_load_n(&ota->wlan_closing, __ATOMIC_SEQ_CST) == 0u &&
        __atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) == 0u &&
        __atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST) != 0u) {
        ota->wifi_mode      = 2u; /* STA mode -> dial baked-in VM! */
        ota->cfg_loaded     = 0u;
        ota->cooldown_ticks = 2u; /* 100 ms fast first heartbeat! */
        if (__atomic_load_n(&ota->wlan_closing, __ATOMIC_SEQ_CST) == 0u &&
            __atomic_load_n(&st->yield_req, __ATOMIC_SEQ_CST) == 0u &&
            __atomic_load_n(&st->bg_owned, __ATOMIC_SEQ_CST) != 0u) {
            __atomic_store_n(&ota->wifi_up, 1u, __ATOMIC_SEQ_CST);
            if (generation != BG_LOAD(ota->generation) || BG_LOAD(ota->wlan_closing))
                __atomic_store_n(&ota->wifi_up, 0u, __ATOMIC_SEQ_CST);
        }
    }
}

BGW_NO_NEON static void bgw_hw_on_disconnected(uint32_t reason, void *ctx) {
    (void)reason; (void)ctx;
    ProOtaSharedState *ota = (ProOtaSharedState *)(uintptr_t)PRO_OTA_SHARED_ADDR;
    if (ota->magic == PRO_OTA_STATE_MAGIC) {
        __atomic_store_n(&ota->wifi_up, 0u, __ATOMIC_RELEASE);
    }
}

BGW_NO_NEON static void bgw_hw_diag_mark(uint32_t stage, uint32_t arg0, uint32_t arg1, void *ctx) {
    (void)ctx;
    gfx_pro_diag_mark(stage, arg0, arg1);
}

BGW_NOINLINE void gfx_pro_bg_wifi_worker_tick(void) {
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    __atomic_store_n(&st->worker_in_tick, 1u, __ATOMIC_SEQ_CST);

    static const ProBgWifiOps k_hw_ops = {
        bgw_hw_tick_10ms,
        bgw_hw_delay_10ms,
        bgw_hw_get_menu_val,
        bgw_hw_is_sleeping,
        0,
        bgw_hw_is_card_busy,
        bgw_hw_is_capture_busy,
        0,
        bgw_hw_read_sd_wifi_txt,
        bgw_hw_read_bkup_wifi,
        bgw_hw_read_ap_table,
        bgw_hw_get_wlan_hdl,
        bgw_hw_is_l2_linked,
        bgw_hw_get_ip_cfg,
        bgw_hw_wifi_open,
        bgw_hw_wifi_join_l2,
        bgw_hw_wifi_dhcp_wait,
        bgw_hw_wifi_close,
        bgw_hw_on_connected,
        bgw_hw_on_disconnected,
        bgw_hw_diag_mark,
        (void *)0,
        bgw_hw_is_wlan_closing, bgw_hw_radio_gate, bgw_hw_is_ota_busy, bgw_hw_sample
    };

    uint8_t *scratch = (uint8_t *)(uintptr_t)PRO_BG_WIFI_SCRATCH_ADDR;
    (void)gfx_pro_bg_wifi_step(st, &k_hw_ops, scratch);

    __atomic_store_n(&st->worker_in_tick, 0u, __ATOMIC_RELEASE);
}

BGW_NO_NEON void gfx_pro_bg_wifi_ensure_task_started(void) {
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    uint32_t expected = 0u;
    if (!__atomic_compare_exchange_n(&st->task_started, &expected, 1u,
                                     0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return;
    }
    uint32_t desc[6];
    desc[0] = 2u;
    desc[1] = 0u;
    desc[2] = (uint32_t)(uintptr_t)&gfx_pro_bg_wifi_task_entry;
    desc[3] = PRO_BG_WIFI_RTOS_TASK_PRIO;
    desc[4] = PRO_BG_WIFI_STACK_SIZE;
    desc[5] = PRO_BG_WIFI_STACK_ADDR;

    /* NOR DMA and SDIO wait on the per-task event flag (0x012B64BC). */
    int32_t flg_rc;
    uint32_t tid;
    int32_t rc = pro_bg_wifi_create_worker(st, desc, (ProBgWifiCreateFn)PRO_OTA_FW_FLG_CREATE,
                                            (ProBgWifiCreateFn)PRO_OTA_FW_TASK_CREATE, &tid, &flg_rc);
    if (rc == 0) {
        (void)((int (*)(uint32_t, const char *))PRO_OTA_FW_TASK_NAME)(tid, "gfx-wifi");
        __atomic_store_n(&st->task_started, 2u, __ATOMIC_RELEASE);
        gfx_pro_diag_mark(PRO_BG_WIFI_DLOG_TASK_START, tid, ((uint32_t)(flg_rc & 0xFFFF) << 16u));
    } else {
        __atomic_store_n(&st->task_started, 0u, __ATOMIC_RELEASE);
        gfx_pro_diag_mark(PRO_BG_WIFI_DLOG_TASK_START, tid,
                          ((uint32_t)(flg_rc & 0xFFFF) << 16u) | ((uint32_t)rc & 0xFFFFu));
    }
}

/* A BG-initiated close already owns its own failure/pause policy. */
BGW_NO_NEON void gfx_pro_bg_wifi_stock_closed(uint32_t now) {
    ProBgWifiSharedState *st = (ProBgWifiSharedState *)PRO_BG_WIFI_SHARED_ADDR;
    if (BG_LOAD(st->magic) != PRO_BG_WIFI_STATE_MAGIC || BG_LOAD(st->in_hw_op)) return;
    pro_bg_wifi_mark_closed(st, now);
}

/* Only the initiating task may bypass its own hooks. A zero TID is
 * non-task context, never an alias for the background worker. */
BGW_NOINLINE static int32_t bgw_yield_for_stock_sync(uint32_t hook_id, ProOtaSharedState **token) {
    static const ProBgWifiOps k_yield_ops = {
        .get_tick_10ms = bgw_hw_tick_10ms, .delay_10ms = bgw_hw_delay_10ms,
        .wifi_close = bgw_hw_wifi_close, .diag_mark = bgw_hw_diag_mark,
        .radio_gate = bgw_hw_radio_gate, .is_ota_busy = bgw_hw_is_ota_busy
    };
    uint32_t tid = bgw_current_tid();
    ProBgWifiSharedState *st = gfx_pro_bg_wifi_get_state();
    int32_t rc = pro_bg_wifi_hook_context(tid);
    uint32_t external = rc || BG_LOAD(st->internal_call) != tid;
    *token = external ? gfx_pro_ota_transition_begin() : 0;
    if (rc || !pro_bg_wifi_ovl51_ready()) {
        __atomic_store_n(&st->yield_req, 1u, __ATOMIC_SEQ_CST);
        __atomic_store_n(&st->yield_timed_out, 1u, __ATOMIC_SEQ_CST);
        if (!rc) rc = PRO_BG_WIFI_HOOK_REFUSED;
    } else {
        rc = gfx_pro_bg_wifi_yield_sync_tid(st, &k_yield_ops, bgw_begin_ota_close_barrier,
                                             bgw_end_ota_close_barrier, hook_id, tid);
    }
    if (rc && pro_wifi_budget(&bg_calls, BG_LOAD(bg_tick), 32u))
        gfx_pro_diag_mark(WIFI_CALL, WIFI_REFUSED | (hook_id << 16) | (tid << 24), (uint32_t)rc);
    return rc;
}

BGW_NOINLINE static void bgw_finish_stock(ProOtaSharedState *token, int32_t gate) {
    if (!token) return;
    if (!gate) bgw_arm_stock_busy(gfx_pro_bg_wifi_get_state(), bgw_hw_tick_10ms(0));
    pro_ota_wlan_close_end(token);
}

/* KB S08: resident one-word branches. S10: two-word absolute jumps.
 * Replay only the displaced instructions, preserving the caller's LR. */
__attribute__((naked)) static uint32_t replay_pcsh_sem_wait(void) {
    __asm__ volatile("push {r11, lr}\n\tldr pc, [pc, #-4]\n\t.word 0x02572B00\n\t");
}

__attribute__((naked)) static void replay_pcss_prezero(void) {
    __asm__ volatile("push {r11, lr}\n\tldr pc, [pc, #-4]\n\t.word 0x02575594\n\t");
}

__attribute__((naked)) static void replay_wifi_init(uint32_t cb __attribute__((unused))) {
    __asm__ volatile("push {r4, r5, r11, lr}\n\tldr pc, [pc, #-4]\n\t.word 0x025750AC\n\t");
}

__attribute__((naked)) static void replay_dhd_pool_clr(void) {
    __asm__ volatile("movw r2, #0x7680\n\tmovt r2, #0x03ba\n\t"
                     "ldr pc, [pc, #-4]\n\t.word 0x0438E5DC\n\t");
}

__attribute__((naked)) static void replay_wl_preinit(uint32_t arg0 __attribute__((unused))) {
    __asm__ volatile("push {r11, lr}\n\tadd r11, sp, #4\n\tldr pc, [pc, #-4]\n\t.word 0x043BBA24\n\t");
}

__attribute__((naked)) static int32_t replay_wifi_open(const ProBgWifiOpenCfg *cfg __attribute__((unused))) {
    __asm__ volatile("push {r4, r5, r11, lr}\n\tldr pc, [pc, #-4]\n\t.word 0x025750E8\n\t");
}

__attribute__((naked)) static int32_t replay_wl_open(uint32_t arg0 __attribute__((unused))) {
    __asm__ volatile("push {r11, lr}\n\tadd r11, sp, #4\n\tldr pc, [pc, #-4]\n\t.word 0x043BBA34\n\t");
}

/* Z28: PCSH calls this at 0x02572BD0. Publish before the existing wait
 * at 0x02572B0C, even if both workers are between polls. No custom wait. */
BGW_NO_NEON uint32_t gfx_pro_bg_wifi_hook_pcsh_sem_wait(void) {
    pro_bg_wifi_signal_pcsh((ProBgWifiSharedState *)(uintptr_t)PRO_BG_WIFI_SHARED_ADDR,
                            pro_bg_wifi_read8(PRO_BG_WIFI_FW_NEXT_UI_MODE));
    return replay_pcsh_sem_wait();
}

BGW_NO_NEON void gfx_pro_bg_wifi_hook_pcss_prezero(void) {
    ProOtaSharedState *token;
    int32_t gate = bgw_yield_for_stock_sync(BGW_HOOK_PREZERO, &token);
    if (!gate) replay_pcss_prezero();
    bgw_finish_stock(token, gate);
}

BGW_NO_NEON void gfx_pro_bg_wifi_hook_wl_preinit(uint32_t arg0) {
    ProOtaSharedState *token;
    int32_t gate = bgw_yield_for_stock_sync(BGW_HOOK_WL_PREINIT, &token);
    if (!gate) replay_wl_preinit(arg0);
    bgw_finish_stock(token, gate);
}

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_hook_wifi_init(uint32_t r0, uint32_t r1,
                                                    uint32_t r2, uint32_t r3) {
    (void)r1; (void)r2; (void)r3;
    ProOtaSharedState *token;
    int32_t rc = bgw_yield_for_stock_sync(BGW_HOOK_INIT, &token);
    if (rc == 0) {
        replay_wifi_init(r0);
    } else if (pro_bg_wifi_notify_refusal(rc) && r0 != 0u) {
        /* 0x025731B4 posts 0x821. Without the completion PCSS never reaches open. */
        ((void (*)(int32_t))(uintptr_t)r0)(-255);
    }
    bgw_finish_stock(token, rc);
    return 0u; /* Legacy adapter only. The stock caller ignores r0. */
}

BGW_NO_NEON uint32_t gfx_pro_bg_wifi_hook_dhd_pool_clr(uint32_t r0, uint32_t r1,
                                                       uint32_t r2, uint32_t r3) {
    (void)r0; (void)r1; (void)r2; (void)r3;
    ProOtaSharedState *token;
    int32_t gate = bgw_yield_for_stock_sync(BGW_HOOK_DHD, &token);
    if (!gate) replay_dhd_pool_clr();
    bgw_finish_stock(token, gate);
    return 0u;
}

BGW_NO_NEON int32_t gfx_pro_bg_wifi_hook_wifi_open(const ProBgWifiOpenCfg *cfg) {
    ProOtaSharedState *token;
    int32_t rc = bgw_yield_for_stock_sync(BGW_HOOK_OPEN, &token);
    int32_t result = rc ? -255 : replay_wifi_open(cfg);
    /* 0x02573C18 overwrites r0. Match the error callback at 0x0257513C..50.
     * PCSS 0x02573634 posts 0x823 on error without dereferencing r1. */
    if (pro_bg_wifi_notify_refusal(rc) && cfg && cfg->mode == 1u && cfg->open_cb) {
        ((void (*)(int32_t, const void *))(uintptr_t)cfg->open_cb)(-255, (const void *)0);
    }
    bgw_finish_stock(token, rc);
    return result;
}

BGW_NO_NEON int32_t gfx_pro_bg_wifi_hook_wl_open(uint32_t arg0) {
    ProOtaSharedState *token;
    int32_t rc = bgw_yield_for_stock_sync(BGW_HOOK_WL_OPEN, &token);
    int32_t result = rc ? -255 : replay_wl_open(arg0);
    bgw_finish_stock(token, rc);
    return result;
}

#endif /* defined(__arm__) && !defined(PRO_BG_WIFI_HOST_TEST) */
