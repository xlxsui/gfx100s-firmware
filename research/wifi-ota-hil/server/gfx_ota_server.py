#!/usr/bin/env python3
"""GFX100S Direct-to-VM Hardened Wireless OTA & Log Recovery Hub (GXO1 v3 + HTTPS).

Pure Python 3.10+ standard library. Zero external dependencies.
Security properties:
  1. TCP :18765 (GXO1 v3):
     - Stealth Knock: server stays 100% SILENT until client sends valid 32-byte HMAC knock.
     - Mutual Challenge: server replies with 16-byte os.urandom() server_nonce + HMAC.
     - Ephemeral E2E Encryption: independent (k_enc, k_mac) per session via HMAC-SHA256;
       HELLO, SDLOG, DECISION, and firmware DATA_CHUNK are encrypted with SHA-256-CTR
       and authenticated with Encrypt-then-MAC + SHA-256 (0 plaintext leak on the wire).
     - Anti-Replay: bounded seen_knocks cache + fresh server_nonce every connection.
  2. HTTPS :18766 (Mobile Web Console):
     - TLSv1.2+ handshake in worker thread (immune to accept-loop stalls).
     - Zero Server banner leakage, CSP, Referrer-Policy: no-referrer, X-Frame-Options: DENY,
       strict HTML escaping, HttpOnly; Secure; SameSite=Lax cookie, token auth.
  3. VM Anti-Attack Controls:
     - Bounded concurrency semaphores (8 GXO1 / 16 HTTPS) to prevent thread exhaustion.
     - Per-IP auth-failure rate limiter + `[SECURITY] AUTH_FAIL ip=<ip>` journald alerts
       consumed by Fail2Ban for automatic UFW/kernel firewall bans.
     - Strict memory & disk quotas (256 KiB SDLOG cap, 8 KiB POST cap, 500 log file rotation).
"""

from __future__ import annotations

import argparse
import re
from collections import OrderedDict, deque
from datetime import datetime, timezone
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import ssl
import struct
import threading
import time
import urllib.parse
import zlib

DEFAULT_CFG_PATH = Path("./config.json")
DEFAULT_CERT_PATH = Path("./ota_config/cert.pem")
DEFAULT_KEY_PATH = Path("./ota_config/key.pem")
DEFAULT_RELEASES_DIR = Path("./releases")
DEFAULT_LOGS_DIR = Path("./logs")
DEFAULT_AI_LOGS_DIR = Path("./ota_data/ai_logs")

GXO1_MAGIC = 0x314F5847  # 'GXO1'
GXO1_PROTO_VER = 3
GXO1_HDR_FMT = "<IHHIIII"
GXO1_HDR_SIZE = 24
GXO1_MAX_CHUNK = 4096
GXO1_NONCE_LEN = 16
GXO1_MAC_LEN = 16
GXO1_KNOCK_LEN = 32
GXO1_HELLO_SIZE = 1640
GXO1_BIS_SNAP_SIZE = 1040
GXO1_BIS_SNAP_MAGIC = 0x53534942  # 'BISS'
GXO1_DIAG_EXT_SIZE = 256
GXO1_DIAG_EXT_V47_SIZE = 320
GXO1_DIAG_EXT_V423_SIZE = 352
GXO1_DIAG_EXT_STILLS_SIZE = 648
GXO1_DIAG_EXT_MAGIC = 0x31545844  # 'DXT1'

# Gate 5 On-Camera Read-Only Self-Check Anomaly Bits (pro_ai_vision.h)
SELF_CHECK_BIT_NAMES: dict[int, str] = {
    0x01: "ZOOM_DOF_DESYNC",
    0x02: "BOOST_PROMISE_MISS",
    0x04: "DGO_CLAMP_MISMATCH",
    0x08: "BURST_FIRE_NO_SHOT",
    0x10: "HUD_STALL_IN_LV",
    0x20: "AI_SILENT_DROP",
    0x40: "AI_STALE_APPLY",
    0x80: "STACK_OR_GUARD",
}


def format_dotlcd_ss(ss_raw: int | None) -> str:
    """Decode disassembly-proven GFX100S 0x01C74114 (wDotlcd_ShutterSpeed_Output, S10 x100 scale)."""
    if ss_raw is None:
        return ""
    ss_i = int(ss_raw)
    if ss_i > 0:
        if ss_i % 100 == 0:
            return f"1/{ss_i // 100}s"
        return f"1/{ss_i / 100.0:.1f}s"
    if ss_i == -1:
        return "BULB"
    if ss_i < -1:
        return f"{(-ss_i) / 100.0:.1f}s"
    return "Auto"


def decode_self_check_mask(mask: int) -> list[str]:
    return [name for bit, name in SELF_CHECK_BIT_NAMES.items() if (mask & bit) != 0]
GXO1_HW_PROBE_LEGACY_SIZE = 2064  # v0.4.10..v0.4.18: 2048 B body + 16 B EtM MAC
GXO1_HW_PROBE_F13_SIZE = 2224     # v0.4.19..v0.4.20 (F13): 2208 B body (incl. 160 B Block H) + 16 B EtM MAC
GXO1_HW_PROBE_SIZE = 2224         # Back-compat alias for F13 HWP1 size
GXO1_HW_PROBE_V2_SIZE = 4096      # v0.4.21 (Master HWP2): 4080 B body (Blocks A..H + I1..I12) + 16 B EtM MAC
GXO1_HW_PROBE_MAGIC = 0x31505748     # 'HWP1'
GXO1_HW_PROBE_V2_MAGIC = 0x32505748  # 'HWP2'

# Exact stock v2.13 UI_ERR_* catalog (ERROR_CATALOG.md §2 & §4)
UI_ERR_NAMES: dict[int, str] = {
    0x00: "NONE",
    0x11: "NO_CARD",
    0x12: "CARD_NOT_INITIALIZED",
    0x13: "CARD_ERROR",
    0x14: "CARD_FULL",
    0x15: "FRAME_NO_FULL",
    0x16: "FOCAL_PLANE_SHUTTER_ERROR (0x0296)",
    0x17: "ZOOMING_ERROR (0x0296)",
    0x18: "FOCUS_ERROR (0x0296)",
    0x19: "IRIS_ERROR (0x0296)",
    0x1A: "LENS_COMMUNICATION_ERROR (0x028A)",
    0x1B: "MIZ_EMERGENCY / LENS_OIS (0x0297)",
    0x1C: "BIS_COMMUNICATION_ERROR (0x0297)",
    0x1D: "BIS_CONTROL_ERROR (0x0297)",
    0x1F: "CARD_PROTECTED",
    0x20: "WRITE_ERROR",
    0x21: "CWB_OVER",
    0x22: "CWB_UNDER",
    0x24: "RAW_NG",
    0x25: "WRITE_MOVIE_ERROR",
    0x29: "READ_ERROR",
    0x2A: "FILE_NO_FULL_ALT",
    0x2B: "WRITE_ERROR_ALT",
    0x37: "WRITE_ERROR_SLOT2",
    0x75: "UI_SYSTEM_HALT (0x0A04)",
    0x76: "SYSTEM_HALT (0x0A03)",
}


def decode_ui_err_bitmask_63(w0: int, w1: int) -> list[dict]:
    """Decode stock v2.13 63-bit-stride u64[2] error bitmask (0x01158468).
    word_idx = ui_err_id // 63, bit_pos = (ui_err_id + word_idx) & 63!
    (Bit 63 of word 0 is unused; ui_err_id=0x3F maps to word 1 bit 0;
     0x75=117 -> word 1 bit 54; 0x76=118 -> word 1 bit 55.)"""
    words = (w0, w1)
    active: list[dict] = []
    for err_id in range(0x00, 0x78):
        word_idx = err_id // 63
        if word_idx >= 2:
            break
        bit_pos = (err_id + word_idx) & 63
        if (words[word_idx] >> bit_pos) & 1:
            active.append({
                "id": f"0x{err_id:02x}",
                "name": UI_ERR_NAMES.get(err_id, f"UI_ERR_0x{err_id:02x}"),
            })
    return active

GXO1_STREAM_HELLO = 1
GXO1_STREAM_SDLOG = 2
GXO1_STREAM_DECISION = 3
GXO1_STREAM_DATA_PRIMARY = 4
GXO1_STREAM_DATA_FFINIT = 5
GXO1_STREAM_BIS_SNAP = 6
GXO1_STREAM_DIAG_EXT = 7
GXO1_STREAM_AI_FRAME = 8
GXO1_STREAM_HUD_OVERLAY = 9
GXO1_STREAM_HW_PROBE = 10
GXO1_STREAM_HIL_RES = 11

GXO1_CMD_HELLO = 1
GXO1_CMD_PUSH_SDLOG = 2
GXO1_CMD_SDLOG_END = 3
GXO1_CMD_DECISION = 4
GXO1_CMD_DATA_CHUNK = 5
GXO1_CMD_ACK = 6
GXO1_CMD_ERR = 7
GXO1_CMD_PUSH_BIS = 8
GXO1_CMD_PUSH_DIAG_EXT = 9
GXO1_CMD_AI_FRAME = 10
GXO1_CMD_AI_END = 11
GXO1_CMD_PUSH_HW_PROBE = 12
GXO1_CMD_PUSH_HIL_RES = 13

GXO1_ACT_IDLE = 0
GXO1_ACT_HOTSWAP = 1
GXO1_ACT_SD_OTA = 2
GXO1_ACT_CLEAR_SDLOG = 3
GXO1_ACT_HUD_OVERLAY = 4
GXO1_ACT_HIL_TEST = 5

MAX_AI_FRAME_BYTES = 64 * 1024

GXO1_ERR_NAMES = {
    0: "OK", 1: "BAD_MAGIC", 2: "BAD_CRC", 3: "BAD_LEN", 4: "BAD_SLOT",
    5: "SD_OPEN", 6: "SD_IO", 7: "VERIFY_FAIL", 8: "HYB2_MAGIC",
    9: "CARD_BUSY", 10: "IO_TIMEOUT", 11: "AUTH_FAIL",
}

MAX_CONCURRENT_GXO1 = 8
MAX_CONCURRENT_WEB = 16
MAX_SDLOG_BYTES = 256 * 1024
MAX_POST_BODY = 8192
MAX_LOG_FILES = 500
MAX_SEEN_KNOCKS = 4096


def crc32_u32(data: bytes) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def sha256_bytes(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def hmac_sha256(key: bytes, *parts: bytes) -> bytes:
    m = hmac.new(key, b"", hashlib.sha256)
    for part in parts:
        if part:
            m.update(part)
    return m.digest()


def hmac_tag16(key: bytes, *parts: bytes) -> bytes:
    return hmac_sha256(key, *parts)[:GXO1_MAC_LEN]


def ctr_xor(key: bytes, stream_id: int, byte_offset: int, data: bytes) -> bytes:
    """Fast SHA-256-CTR matching gfx_pro_ota_ctr_xor() byte-for-byte (P4-2 int XOR)."""
    if not data:
        return b""
    n = len(data)
    prefix = key + struct.pack("<I", stream_id)
    start_blk = byte_offset >> 5
    end_blk = (byte_offset + n - 1) >> 5
    start_off = byte_offset & 31
    ks_full = b"".join(
        hashlib.sha256(prefix + struct.pack("<I", blk_idx)).digest()
        for blk_idx in range(start_blk, end_blk + 1)
    )
    ks = ks_full if (start_off == 0 and len(ks_full) == n) else ks_full[start_off : start_off + n]
    return (int.from_bytes(data, "little") ^ int.from_bytes(ks, "little")).to_bytes(n, "little")


def recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("peer closed connection")
        buf.extend(chunk)
    return bytes(buf)


def send_frame(conn: socket.socket, cmd: int, flags: int = 0, seq: int = 0,
               total_len: int = 0, payload: bytes = b"") -> None:
    crc = crc32_u32(payload) if payload else 0
    hdr = struct.pack(GXO1_HDR_FMT, GXO1_MAGIC, cmd, flags, seq, total_len, len(payload), crc)
    # P4-1: Coalesce header + payload into single TCP write (eliminates split-packet delayed ACK!)
    conn.sendall(hdr + payload if payload else hdr)


HIL_FIELDS = ("test_id", "op", "arg0", "arg1", "arg2", "arm_magic", "max_temp_c")


def encode_hil_request(req: dict) -> bytes:
    words = [req.get(field, 0) for field in HIL_FIELDS]
    if (any(type(v) is not int or not 0 <= v <= 0xffffffff for v in words)
            or not words[0] or not 1 <= words[1] <= 6):
        raise ValueError("invalid HIL request")
    return struct.pack("<8I", *words, 0)


def verify_decrypt_decode_hil_result(payload: bytes, k_enc: bytes, k_mac: bytes) -> dict:
    if len(payload) != 80:
        raise ValueError("HIL result length")
    ct = payload[:64]
    if not hmac.compare_digest(hmac_tag16(k_mac, b"HILR", ct), payload[64:]):
        raise PermissionError("HIL result MAC")
    w = struct.unpack("<10Ii5I", ctr_xor(k_enc, GXO1_STREAM_HIL_RES, 0, ct))
    if w[0] != 0x314c4948 or not w[1] or not 1 <= w[2] <= 6 or w[3] > 9:
        raise ValueError("HIL result header")
    keys = ("magic", "test_id", "op", "status", "done_steps", "elapsed_ms",
            "min_us", "p50_us", "p95_us", "max_us", "die_c_x10")
    return dict(zip(keys, w), aux=list(w[11:]))


def send_encrypted_decision(conn: socket.socket, k_enc: bytes, k_mac: bytes,
                            action_flags: int, body_plain: bytes = b"") -> None:
    body_ct = ctr_xor(k_enc, GXO1_STREAM_DECISION, 0, body_plain) if body_plain else b""
    prefix = b"DECN" + struct.pack("<HH", GXO1_CMD_DECISION, action_flags)
    mac = hmac_tag16(k_mac, prefix, body_ct)
    payload = mac + body_ct
    send_frame(conn, GXO1_CMD_DECISION, action_flags, 0, len(payload), payload)


def recv_frame(conn: socket.socket) -> tuple[int, int, int, int, bytes]:
    raw_hdr = recv_exact(conn, GXO1_HDR_SIZE)
    magic, cmd, flags, seq, total_len, chunk_len, expected_crc = struct.unpack(GXO1_HDR_FMT, raw_hdr)
    if magic != GXO1_MAGIC:
        raise ValueError(f"bad GXO1 magic: 0x{magic:08x}")
    if chunk_len > GXO1_MAX_CHUNK:
        raise ValueError(f"chunk_len too large: {chunk_len}")
    payload = recv_exact(conn, chunk_len) if chunk_len > 0 else b""
    if chunk_len > 0 and crc32_u32(payload) != expected_crc:
        raise ValueError("CRC mismatch")
    return cmd, flags, seq, total_len, payload


BG_STATES = "IDLE CONNECTING CONNECTED BACKOFF YIELDED PAUSED_SLEEP PAUSED_BATT PAUSED_USB DISABLED NO_CRED".split()
BG_BLOCKERS = ("OK FREEZE UNLOADED STOP FIXED WIRELESS PCSS UI7 NEXT7 OWNER MOBILE UI8 NEXT8 "
               "YIELD MENU_OFF SLEEP USB_MTP BATTERY PIXEL_SHIFT DMEX INTERVAL HANDLE TIMEOUT "
               "CLOSING QUIET GRACE BACKOFF MEDIA CAPTURE RECMVR BURST POST_CREDENTIAL NO_CREDENTIALS").split()
OTA_REASONS = ("OK UNLOADED CLOSING STOP HW TIMEOUT OWNER ASLEEP CAPTURE MEDIA FIXED STOCK MODE "
               "ASSOC HANDLE YIELD LATCH CHANGED UNSTABLE NO_IP SETTLE NOT_UP BACKOFF DRAIN").split()
OTA_PATHS = "denied BG discovery established".split()
OTA_PHASES = "poll probe publish session socket install".split()
LOG_RESULTS = "OK BUSY SLOT OPEN SEEK WRITE CLOSE MOUNT NO_RING".split()
WIFI_OPS = ("unknown credentials open close refusal replay drain_timeout L2 DHCP SD backup "
            "AP_table prezero init").split()


def _label(names, n):
    return names[n] if 0 <= n < len(names) else "unknown"


def _bits(names, value):
    return [s for i, s in enumerate(names.split()) if value & (1 << i)]


def wifi_w1_stage(stage, a, b):
    """Only interpret the assigned diagnostic stages. No network address formatting."""
    signed = b - (1 << 32) if b >> 31 else b
    tag, index = a >> 16, a & 65535
    octets = struct.pack("<I", b)
    if stage == 0x76:
        worker = {0xCA: "OTA", 0xCB: "BG"}.get(b & 255)
        out = dict(worker=worker, tick=a, exit=bool(b & 256), frozen=bool(b & 512))
        if out["exit"]:
            if worker == "OTA":
                out.update(flush=_label(LOG_RESULTS, octets[2]), drive=octets[3])
            elif worker == "BG":
                out.update(state=_label(BG_STATES, octets[2]))
        return out
    if stage == 0x77:
        return dict(tag=tag, state=_label(BG_STATES, a & 255),
                    reason=_label(BG_BLOCKERS, (a >> 8) & 255), mask=b,
                    blockers=[BG_BLOCKERS[i + 1] for i in range(32) if b & (1 << i)])
    if 0x78 <= stage <= 0x7B:
        out = dict(tag=tag, index=index)
        fields = {(0x78, 0): "ready tether pcss mobile", (0x78, 1): "ui next_ui drive dmex",
                  (0x79, 0): "interval netdrv usb_mode usb_link", (0x7A, 1): "menu sleep mtp battery",
                  (0x7A, 2): "vbus charging gauge_valid burst"}.get((stage, index))
        if fields:
            out.update(zip(fields.split(), octets))
            if stage == 0x7A and index == 2:
                out["vbus_raw"] = out["vbus"]
                out["vbus"] = bool(out["vbus"] & 0x10)
        elif stage == 0x79 and index == 1:
            out.update(owner_word=b)
        elif stage == 0x7A and index == 0:
            out.update(media=b & 511, slots=(b >> 9) & 3, screen=b >> 16,
                       busy=_bits("SD0 SD1 write compressed movie UHS0 UHS1 FileX0 FileX1", b))
        elif stage == 0x7B and index == 0:
            out.update(control=_bits("freeze stop yield timeout owned closing hw retry stock valid socket", b))
        elif stage == 0x7B and index in (1, 2, 3):
            out[("control", "handle", "recmvr", "deadline")[index]] = b
        return out
    if stage == 0x7C:
        op = a & 255
        out = dict(op=_label(WIFI_OPS, op), post=bool(a & 256))
        if op == 4:
            names = "unknown init DHD prezero wl_preinit open wl_open ap_stop wlan_down wlan_down_apsta"
            out.update(hook=_label(names.split(), tag & 255), tid=tag >> 8, rc=signed)
        elif op in (5, 6):
            out.update(down=_label("BG ap_stop wlan_down wlan_down_apsta".split(), tag & 255))
            if op == 5:
                out.update(depth=tag >> 8, rc=signed, skipped=b == 0xFFFFFFFF)
            else:
                out.update(timeouts=b)
        else:
            out.update(tag=tag)
            if op == 3 and not out["post"]:
                out.update(close=_label("unknown fail sleep battery USB OFF poweroff yield drop".split(), b))
            elif out["post"] and op == 1:
                out.update(count=b)
            elif out["post"] and op in (9, 10):
                out.update(success=bool(b))
            elif out["post"] and op in (2, 3, 7, 8, 11):
                out.update(rc=signed)
        return out
    if stage == 0x7D:
        return dict(generation=a, reason=_label(OTA_REASONS, b & 255),
                    path=_label(OTA_PATHS, (b >> 8) & 15),
                    bound=_label("unbound BG legacy PCSS".split(), (b >> 12) & 15),
                    phase=_label(OTA_PHASES, (b >> 16) & 15), up=bool(b & (1 << 20)),
                    mode=_label("none AP STA".split(), (b >> 21) & 3),
                    status=_bits("active linked L2 handle validated dispatcher", b >> 24))
    if stage == 0x7E:
        return dict(head=a, cursor=b)
    if stage == 0x7F:
        version = b & 15
        out = dict(boot="BT1", version=version)
        if version == 1:
            out.update(fast=bool(b & 16), failed=_bits("preload NOR magic status", b >> 5),
                       initial_ready=(b >> 9) & 255, observed_ready=(b >> 17) & 255)
            if b >> 31:
                if out["fast"]:
                    out["publish_r0"] = a
            else:
                out["tick"] = a
        return out
    return None


def _wifi_events(records):
    # A gap can hide a new sample. Do not splice partial groups across loss.
    events, group, previous = [], None, None
    for seq, stage, a, b in records:
        if previous is None or seq != (previous + 1) & 0xFFFFFFFF:
            group = None
        previous = seq
        data = wifi_w1_stage(stage, a, b)
        if data is None:
            continue
        if stage == 0x77:
            group = (data["tag"], seq)
        if 0x77 <= stage <= 0x7B:
            data["sample"] = group[1] if group and group[0] == data["tag"] else None
        events.append(dict(seq=seq, stage=f"0x{stage:02x}", **data))
    return events


def wifi_w1_records(plain, hdr):
    if len(hdr) < 16 or len(plain) < 0x658 or hdr[0] != 0x474F4C44:
        return [], None
    v1 = hdr[11] == 0x31544D43
    head = hdr[1]
    rows, records = [], []
    for age in range(64 if v1 else min(head, 64), 0, -1):
        seq = (head - age) & 0xffffffff
        ticket, stage, a, b = struct.unpack_from("<4I", plain, 0x258 + 16 * (seq & 63))
        if ticket != seq or stage == 0:
            continue
        records.append((seq, stage, a, b))
        rows.append(dict(seq=seq, stage=f"0x{stage:02x}",
                         arg0=f"0x{a:08x}", arg1=f"0x{b:08x}"))
    if not v1:
        return rows, None
    q = hdr[15]
    return rows, dict(head=head, cursor=hdr[12], pending=hdr[13],
                      log_failures=hdr[14], log_rc=q & 255, drive=(q >> 8) & 255,
                      retries_low8=(q >> 16) & 255, overwritten_low8=q >> 24,
                      producer_drops=hdr[10], events=_wifi_events(records))


def _merge_wifi_sdlog(log, sdlog):
    """Merge this authenticated transfer only. Never reuse tickets across boots."""
    if not log or not sdlog:
        return
    head = log["head"]
    recent = {row["seq"]: row for row in log["events"]}
    records = {}
    # One contiguous file created by this boot. Drop an earlier prefix at a reset.
    last = None
    for line in sdlog.split(b"\n")[:-1]:
        if not re.fullmatch(rb"D(?:,[a-fA-F0-9]{8}){4}", line):
            continue
        seq, stage, a, b = (int(v, 16) for v in line[2:].split(b","))
        if last is not None and (seq - last) & 0xFFFFFFFF >= 0x80000000:
            records.clear()
        last = seq
        if 0 < (head - seq) & 0xFFFFFFFF < 0x80000000:
            records[seq] = (seq, stage, a, b)
    merged = {row["seq"]: row for row in _wifi_events(records.values())}
    merged.update(recent)
    log["events"] = sorted(merged.values(), key=lambda r: (r["seq"] - head) & 0xFFFFFFFF)[-128:]



def verify_decrypt_decode_hello(payload: bytes, k_enc: bytes, k_mac: bytes,
                                expected_client_nonce: bytes) -> dict:
    if len(payload) != GXO1_HELLO_SIZE:
        raise ValueError(f"unexpected HELLO size: {len(payload)}")
    body_ct = payload[:-GXO1_MAC_LEN]
    got_mac = payload[-GXO1_MAC_LEN:]
    exp_mac = hmac_tag16(k_mac, b"HLLO", body_ct)
    if not hmac.compare_digest(got_mac, exp_mac):
        raise PermissionError("HELLO Encrypt-then-MAC verification failed")

    plain = ctr_xor(k_enc, GXO1_STREAM_HELLO, 0, body_ct)
    hdr = struct.unpack_from("<9Ii8I", plain, 0)
    (
        proto_ver, build_tag, active_slot, generation,
        slot_a_base, slot_b_base, slot_cap, wifi_mode,
        batt_soc_pct, batt_temp_c, usbc_pd, ui_sys_mode,
        ota_sessions, ota_hotswaps, ota_sd_writes, ota_last_err,
        sdlog_bytes, tick_10ms,
    ) = hdr
    if proto_ver != GXO1_PROTO_VER:
        raise PermissionError(f"unexpected proto_ver {proto_ver}")
    hello_nonce = plain[0x48:0x58]
    if not hmac.compare_digest(hello_nonce, expected_client_nonce):
        raise PermissionError("HELLO client_nonce mismatch")

    abm1 = struct.unpack_from("<16I", plain, 0x58)
    crsh = struct.unpack_from("<32I", plain, 0x98)
    prot = struct.unpack_from("<16I", plain, 0x118)
    dlog_hdr = struct.unpack_from("<16I", plain, 0x218)

    dlog_entries, wifi_log = wifi_w1_records(plain, dlog_hdr)

    crash_info = None
    if crsh[0] == 0x48535243:  # 'CRSH'
        kinds = {0: "UNDEF", 1: "SWI", 2: "PABT", 3: "DABT", 6: "FIQ"}
        crash_info = {
            "kind": kinds.get(crsh[1], f"EXC_{crsh[1]}"),
            "core_id": crsh[2],
            "fault_pc": f"0x{crsh[3]:08x}",
            "spsr": f"0x{crsh[4]:08x}",
            "dfsr": f"0x{crsh[5]:08x}",
            "dfar": f"0x{crsh[6]:08x}",
            "ifsr": f"0x{crsh[7]:08x}",
            "ifar": f"0x{crsh[8]:08x}",
            "regs": [f"0x{r:08x}" for r in crsh[12:25]],
            "mvfr0": f"0x{crsh[25]:08x}",
            "mvfr1": f"0x{crsh[26]:08x}",
            "secondary_faults": crsh[31],
        }

    return {
        "proto_ver": proto_ver,
        "build_tag": f"v{(build_tag >> 16) & 0xFF}.{(build_tag >> 8) & 0xFF}.{build_tag & 0xFF}",
        "active_slot": "B" if active_slot == 1 else "A",
        "active_slot_idx": active_slot,
        "generation": generation,
        "wifi_mode": {0: "NONE", 1: "AP", 2: "STA"}.get(wifi_mode, str(wifi_mode)),
        "batt_soc_pct": batt_soc_pct,
        "batt_temp_c": batt_temp_c,
        "usbc_pd": bool(usbc_pd),
        "ui_mode": (ui_sys_mode >> 8) & 0xFF,
        "sys_mode": ui_sys_mode & 0xFF,
        "ota_sessions": ota_sessions,
        "ota_hotswaps": ota_hotswaps,
        "ota_sd_writes": ota_sd_writes,
        "ota_last_err": GXO1_ERR_NAMES.get(ota_last_err, f"ERR_{ota_last_err}"),
        "sdlog_bytes": sdlog_bytes,
        "uptime_sec": round(tick_10ms / 100.0, 2),
        "abm1_valid": abm1[0] == 0x314D4241,
        "abm1_commits": abm1[12] if abm1[0] == 0x314D4241 else 0,
        "lcdc1_hits": prot[1] if prot[0] == 0x544F5250 else 0,
        "dlog_write_seq": dlog_hdr[1] if dlog_hdr[0] == 0x474F4C44 else 0,
        "dlog_fault_count": dlog_hdr[8] if dlog_hdr[0] == 0x474F4C44 else 0,
        "wifi_log": wifi_log,
        "dlog_recent": dlog_entries[-24:],
        "crash": crash_info,
    }


def _diff_bytes(prev: bytes | None, cur: bytes, base_addr: int, limit: int = 24) -> list[str]:
    if not prev or len(prev) != len(cur):
        return []
    out = []
    for i, (a, b) in enumerate(zip(prev, cur)):
        if a != b:
            out.append(f"+0x{i:03x}(0x{base_addr + i:08x}):{a:02x}->{b:02x}")
            if len(out) >= limit:
                break
    return out


def _norm_level_deg(raw_ddeg: int) -> float | None:
    """Normalize GFX100S LEVELSENS 0.1 deg reading (0..3599, <0 invalid) into signed [-179.9..+180.0]."""
    if raw_ddeg < 0 or raw_ddeg >= 3600:
        return None
    signed = raw_ddeg - 3600 if raw_ddeg > 1800 else raw_ddeg
    return round(signed / 10.0, 1)


def verify_decrypt_decode_bis_snap(payload: bytes, k_enc: bytes, k_mac: bytes,
                                   prev_raw: dict[str, bytes] | None = None) -> tuple[dict, dict[str, bytes]]:
    if len(payload) != GXO1_BIS_SNAP_SIZE:
        raise ValueError(f"unexpected BIS_SNAP size: {len(payload)}")
    body_ct = payload[:-GXO1_MAC_LEN]
    got_mac = payload[-GXO1_MAC_LEN:]
    exp_mac = hmac_tag16(k_mac, b"BISS", body_ct)
    if not hmac.compare_digest(got_mac, exp_mac):
        raise PermissionError("BIS_SNAP Encrypt-then-MAC verification failed")

    plain = ctr_xor(k_enc, GXO1_STREAM_BIS_SNAP, 0, body_ct)
    magic, tick_10ms, tmr7, flags = struct.unpack_from("<4I", plain, 0)
    if magic != GXO1_BIS_SNAP_MAGIC:
        raise ValueError(f"bad BIS_SNAP magic: 0x{magic:08x}")

    bis_ctrl = plain[0x010:0x050]
    bis_flags = plain[0x050:0x0D0]
    levelsens = plain[0x0D0:0x200]
    bis_live = plain[0x200:0x400]

    roll_cdeg = struct.unpack_from("<i", levelsens, 0x18)[0]
    pitch_cdeg = struct.unpack_from("<i", levelsens, 0x4C)[0]
    ax, ay, az = struct.unpack_from("<3h", levelsens, 0x8E)
    orient = levelsens[0x120]

    bis_enabled = bis_ctrl[0]
    bis_state = struct.unpack_from("<H", bis_ctrl, 0x0A)[0]
    bis_ready = struct.unpack_from("<I", bis_ctrl, 0x14)[0]
    ibis_live_mode = struct.unpack_from("<I", bis_live, 0x1D0)[0]
    ibis_x, ibis_y, ibis_roll = struct.unpack_from("<3h", bis_live, 0x1D4)
    ibis_ntc_adc = struct.unpack_from("<H", bis_live, 0x1BE)[0]

    m1_telem = None
    if flags > 0x0F:
        m1_telem = {
            "mode_dial": (flags >> 4) & 0x0F,
            "ibis_grade": (flags >> 8) & 0x03,
            "hud_mode": (flags >> 10) & 0x03,
            "ibis_margin_pct": (flags >> 12) & 0x7F,
            "tilt_warn": bool((flags >> 19) & 0x01),
            "zero_shake_waits": (flags >> 20) & 0x3F,
            "light_sleep_triggers": (flags >> 26) & 0x3F,
        }

    prev = prev_raw or {}
    diffs = {
        "bis_ctrl": _diff_bytes(prev.get("bis_ctrl"), bis_ctrl, 0x01BE6480),
        "bis_flags": _diff_bytes(prev.get("bis_flags"), bis_flags, 0x01879CB0),
        "bis_live": _diff_bytes(prev.get("bis_live"), bis_live, 0x01C66974),
    }

    decoded = {
        "tick_10ms": tick_10ms,
        "tmr7_54mhz": tmr7,
        "flags": f"0x{flags:08x}",
        "bis_enabled": bis_enabled,
        "ibis_live_mode": ibis_live_mode,
        "ibis_xyz": [ibis_x, ibis_y, ibis_roll],
        "ibis_ntc_adc": ibis_ntc_adc,
        "m1_telem": m1_telem,
        "bis_state_u16": bis_state,
        "bis_ready_u32": f"0x{bis_ready:08x}",
        "level_roll_deg": _norm_level_deg(roll_cdeg),
        "level_pitch_deg": _norm_level_deg(pitch_cdeg),
        "accel_xyz": [ax, ay, az],
        "orientation": orient,
        "diffs": diffs,
        "raw_hex": {
            "bis_ctrl_0x01be6480": bis_ctrl.hex(),
            "bis_flags_0x01879cb0": bis_flags.hex(),
            "levelsens_0x018798d0": levelsens.hex(),
            "bis_live_0x01c66974": bis_live.hex(),
        },
    }
    raw_map = {
        "bis_ctrl": bis_ctrl,
        "bis_flags": bis_flags,
        "levelsens": levelsens,
        "bis_live": bis_live,
    }
    return decoded, raw_map


def _decode_stills(diag: dict, plain: bytes) -> None:
    """Decode the authenticated 74-word STP1 suffix after the v423 body."""
    w = struct.unpack_from("<74I", plain, 336)
    if w[0] != 0x31505453:
        raise ValueError("unexpected stills DIAG_EXT magic")

    def signed(value):
        return value - (1 << 32) if value >> 31 else value

    for i, task in enumerate(("reccont", "face")):
        free = w[1+i]
        diag["self_check"][task] = dict(min_free_bytes=None if free == 0xffffffff else free,
                                         warnings=w[3+i])
    diag["playback"] = dict(receive=w[5], last_sender_lr=w[6], last_screen=w[7] & 65535,
                            pending_screen=w[7] >> 16, reject_phase=w[8], pyramid_lr=w[9],
                            dwell_us=w[10], attempted=w[11], submitted=w[12],
                            completed=w[13], hit=w[14], cancel=w[15])
    reasons = ("NONE", "IBIS_RAIL", "IBIS_VEL", "IBIS_ROLL", "SAD_BLUR",
               "MAP_FAILED", "NO_ESTIMATE")
    frames = []
    for i in (25, 35, 45):
        r = w[i+9]
        frames.append(dict(sad0=w[i], sad_after=w[i+1], ref_contrast=w[i+2],
                           dx=signed(w[i+3]), dy=signed(w[i+4]), edge=w[i+5],
                           ibis_grade=w[i+6], velocity=w[i+7], droll=signed(w[i+8]),
                           reject_reason=None if not w[16] or r == 0xffffffff else
                           reasons[r] if r < len(reasons) else str(r)))
    mfis = diag["v48_mfis"]
    mfis.update(generation=w[16], depth=w[17], is_16b=w[17] == 16, align_us=w[18],
                accum_us=w[19], write_us=w[20], last_dx=signed(w[21]), last_dy=signed(w[22]),
                sad_before=w[23], sad_after=w[24], frames=frames)
    if mfis["last_reject_reason"] in ("5", "6"):
        mfis["last_reject_reason"] = reasons[int(mfis["last_reject_reason"])]
    diag["dgo"].update(generation=w[55], depth=w[56], elapsed_us=w[57],
                       f0_gain_q8=w[58], f1_gain_q8=w[59], clamp_delta=w[60], hl_recov=w[61],
                       last_dx=signed(w[62]), last_dy=signed(w[63]), sad_before=w[64], sad_after=w[65])
    af = diag["af_c"] = dict(generation=w[66], valid=w[73])
    for i, stage in enumerate(("s1", "fdet", "eye", "lens_cmd", "focus_lock")):
        af[stage] = (dict(us=w[67+i], core=(w[72] >> (2*i)) & 3) if w[73] & (1 << i) else None)


def verify_decrypt_decode_diag_ext(payload: bytes, k_enc: bytes, k_mac: bytes) -> dict:
    """Verify EtM + decrypt 256-byte (v0.4.2..v0.4.6), 320-byte (v0.4.7..v0.4.22), 352-byte (v0.4.23+), or 648-byte (stills_pro) Gxo1DiagExtPayload."""
    if len(payload) not in (GXO1_DIAG_EXT_SIZE, GXO1_DIAG_EXT_V47_SIZE, GXO1_DIAG_EXT_V423_SIZE, GXO1_DIAG_EXT_STILLS_SIZE):
        raise ValueError(f"unexpected DIAG_EXT size: {len(payload)}")
    body_ct = payload[:-GXO1_MAC_LEN]
    got_mac = payload[-GXO1_MAC_LEN:]
    exp_mac = hmac_tag16(k_mac, b"DXT1", body_ct)
    if not hmac.compare_digest(got_mac, exp_mac):
        raise PermissionError("DIAG_EXT Encrypt-then-MAC verification failed")

    plain = ctr_xor(k_enc, GXO1_STREAM_DIAG_EXT, 0, body_ct)
    (
        magic, tick_10ms, layer_en, vid_hi, vid_lo, vid_pitch,
        vid_w, vid_h, osd_w, osd_h,
        ui_mode, sys_mode, stock_menu, mode_dial, af_status, mf_mode, hud_mode, ibis_grade,
        ibis_x, ibis_y, ibis_roll, ibis_margin_pct, tilt_warn,
        lvl_roll_ddeg, lvl_pitch_ddeg,
        light_sleep_triggers, light_bl_toggles, zero_shake_waits, zero_shake_improved, last_s2_wait_ms,
        sharpness, luma_mean, shadow_clip_pct, hl_clip_pct, contrast_span,
        shots_checked, blur_alerts_total, blur_alert_active, last_blur_reason, s2_ibis_peak,
        pre_shot_sharp, last_post_sharp,
        ai_req_pending, ai_fast_reqs, ai_deep_live_reqs, ai_deep_play_reqs,
        ai_ok_cnt, ai_err_cnt, ai_last_err, ai_last_rtt_ms, ai_last_jpeg_bytes, ai_last_overlay_seq,
        ai_last_scene_id, ai_auto_fast_en, s2_ibis_vel,
        fn3_short_live_cnt, fn3_short_play_cnt, fn3_long_hud_cnt, eye_trigger_cnt,
        dgo_armed, dgo_frames_fused, dgo_dx, dgo_dy,
        dgo_sad_before, dgo_sad_after, dgo_hl_recov, dhash_lo, dhash_hi,
    ) = struct.unpack_from(
        "<6I4H8B3h2B2h5II4B2I2BH2I10I2BH4I2I2h5I", plain, 0
    )
    if magic != GXO1_DIAG_EXT_MAGIC:
        raise ValueError(f"bad DIAG_EXT magic: 0x{magic:08x}")

    # v0.4.2 Pro Telemetry block (+0xC0..+0xEF, 48 bytes; zero on v0.4.0/v0.4.1)
    hist16 = list(plain[0xC0:0xD0])
    (
        luma_p98, ettr_state, pb_af_valid, pb_focus_mode,
        pb_af_mode, pb_focus_x, pb_focus_y, pb_img_w, pb_img_h,
        pb_face_cnt, pb_eye_cnt,
        rail_fast_skips, rail_us_saved,
        lcd60_mode, pro_flags, _reserved_end, pb_meta_gen,
    ) = struct.unpack_from("<4B5H2B2I2BHI", plain, 0xD0)

    blur_names = {0: "NONE", 1: "IBIS_RAIL", 2: "IBIS_JERK", 3: "SOFT_FRAME"}
    ai_errs = {0: "OK", 1: "NO_VIDEO", 2: "UPPER_PA", 3: "BAD_SPAN", 4: "JPEG_OVF", 5: "HUD_HDR", 6: "HUD_RLE"}
    scene_names = {0: "未知", 1: "风光", 2: "建筑", 3: "人文", 4: "人像", 5: "夜景", 6: "回放精审"}
    ettr_names = {0: "OK", 1: "CLIP!", 2: "+EV"}
    af_mode_names = {0: "NONE", 1: "SINGLE", 256: "ZONE", 512: "WIDE"}
    lcd_names = {0: "50Hz", 1: "60.00Hz", 2: "59.94Hz"}
    # v0.4.15 Verified GFX100S 2.13 eFocusMode (0x01C97F22 @ 0x0102DC28): 0=MF, 1..4=AF-S, 5..9=AF-C
    focus_mode_names = {
        0: "MF",
        1: "AF-S(广域)", 2: "AF-S(单点)", 3: "AF-S(区)", 4: "AF-S(中心)",
        5: "AF-C(广域)", 6: "AF-C(单点)", 7: "AF-C(区)", 8: "AF-C(中心)", 9: "AF-C(追焦)",
    }
    # v0.4.24 KB-Aud-4 P1-5 & P2-3: Decode packed self_check_reserved (+0x14C) for ettr_ev_thirds,
    # pb_cull leaderboard telemetry, and 2-bit auto_fast_mode (0=OFF, 1=EYE+STEADY, 2=EYE_ONLY).
    auto_fast_mode_names = {0: "OFF", 1: "EYE+STEADY", 2: "EYE_ONLY"}
    pb_sharp_score = (ai_auto_fast_en >> 1) & 0x7F
    sc_tail = struct.unpack_from("<I8H3I", plain, 0x130) if len(plain) >= 336 else None
    v424_reserved = sc_tail[11] if sc_tail is not None else 0
    ettr_raw = v424_reserved & 0xFF
    ettr_ev_thirds = ettr_raw - 256 if ettr_raw >= 128 else ettr_raw
    pb_best = (v424_reserved >> 8) & 0x7F
    pb_valid = (v424_reserved >> 15) & 1
    pb_rank = (v424_reserved >> 16) & 0x1F
    pb_count = (v424_reserved >> 21) & 0x1F
    pb_blur_delta = ((v424_reserved >> 26) & 0x0F) * 4
    auto_fast_mode = (v424_reserved >> 30) & 0x03
    auto_fast_en_eff = bool((ai_auto_fast_en & 1) or auto_fast_mode != 0)
    auto_fast_mode_name = auto_fast_mode_names.get(auto_fast_mode, str(auto_fast_mode))

    diag_ext = {
        "tick_10ms": tick_10ms,
        "video": {
            "layer_en": f"0x{layer_en:08x}",
            "vid_active": bool(layer_en & 0x10),
            "vid_hi": vid_hi,
            "vid_lo": f"0x{vid_lo:08x}",
            "vid_pitch_bytes": vid_pitch,
            "vid_w": vid_w,
            "vid_h": vid_h,
            "osd_w": osd_w,
            "osd_h": osd_h,
        },
        "ui_mode": ui_mode,
        "sys_mode": sys_mode,
        "stock_menu": bool(stock_menu),
        "mode_dial": mode_dial,
        "af_status": af_status,
        "mf_mode": (mf_mode == 0),
        "focus_mode_raw": mf_mode,
        "focus_mode": focus_mode_names.get(mf_mode, f"CODE({mf_mode})"),
        "hud_mode": hud_mode,
        "ibis_grade": ibis_grade,
        "ibis_xyz": [ibis_x, ibis_y, ibis_roll],
        "ibis_margin_pct": ibis_margin_pct,
        "tilt_warn": bool(tilt_warn),
        "level_roll_deg": None if lvl_roll_ddeg == -32768 else round(lvl_roll_ddeg / 10.0, 1),
        "level_pitch_deg": None if lvl_pitch_ddeg == -32768 else round(lvl_pitch_ddeg / 10.0, 1),
        "light_sleep_triggers": light_sleep_triggers,
        "light_bl_toggles": light_bl_toggles,
        "zero_shake_waits": zero_shake_waits,
        "zero_shake_improved": zero_shake_improved,
        "last_s2_wait_ms": last_s2_wait_ms,
        "sharpness": sharpness,
        "luma_mean": luma_mean,
        "luma_p98": luma_p98,
        "ettr_state": ettr_names.get(ettr_state, str(ettr_state)),
        "hist16": hist16,
        "shadow_clip_pct": shadow_clip_pct,
        "hl_clip_pct": hl_clip_pct,
        "contrast_span": contrast_span,
        "dhash64": f"0x{(dhash_hi << 32) | dhash_lo:016x}",
        "pb_af": {
            "valid": bool(pb_af_valid),
            "focus_mode": "MF" if pb_focus_mode else "AF",
            "af_mode": af_mode_names.get(pb_af_mode, str(pb_af_mode)),
            "focus_xy": [pb_focus_x, pb_focus_y],
            "img_wh": [pb_img_w, pb_img_h],
            "faces": (pb_face_cnt - pb_eye_cnt) if pb_face_cnt >= pb_eye_cnt else pb_face_cnt,
            "eyes": pb_eye_cnt,
            "boxes_total": pb_face_cnt,
            "gen": pb_meta_gen,
        },
        "pro_perf": {
            "rail_fast_skips": rail_fast_skips,
            "rail_us_saved": rail_us_saved,
            "lcd60_mode": lcd_names.get(lcd60_mode, str(lcd60_mode)),
            "pro_flags": f"0x{pro_flags:02x}",
        },
        "blur_fuse": {
            "shots_checked": shots_checked,
            "alerts_total": blur_alerts_total,
            "alert_active": bool(blur_alert_active),
            "last_reason": blur_names.get(last_blur_reason, str(last_blur_reason)),
            "s2_ibis_peak": s2_ibis_peak,
            "s2_ibis_vel": s2_ibis_vel,
            "pre_shot_sharp": pre_shot_sharp,
            "post_shot_sharp": last_post_sharp,
        },
        "ai": {
            "req_pending": ai_req_pending,
            "fast_reqs": ai_fast_reqs,
            "deep_live_reqs": ai_deep_live_reqs,
            "deep_play_reqs": ai_deep_play_reqs,
            "ok_cnt": ai_ok_cnt,
            "err_cnt": ai_err_cnt,
            "last_err": ai_errs.get(ai_last_err, f"ERR_{ai_last_err}"),
            "last_rtt_ms": ai_last_rtt_ms,
            "last_jpeg_bytes": ai_last_jpeg_bytes,
            "last_overlay_seq": ai_last_overlay_seq,
            "last_scene": scene_names.get(ai_last_scene_id, str(ai_last_scene_id)),
            "auto_fast_en": auto_fast_en_eff,
            "auto_fast_mode": auto_fast_mode,
            "auto_fast_mode_name": auto_fast_mode_name,
            "pb_sharp_score": pb_sharp_score,
            "fn3_short_live": fn3_short_live_cnt,
            "fn3_short_play": fn3_short_play_cnt,
            "fn3_long_hud": fn3_long_hud_cnt,
            "eye_triggers": eye_trigger_cnt,
        },
        "dgo": {
            "armed": bool(dgo_armed),
            "frames_fused": dgo_frames_fused,
            "last_dx": dgo_dx,
            "last_dy": dgo_dy,
            "sad_before": dgo_sad_before,
            "sad_after": dgo_sad_after,
            "hl_recov": dgo_hl_recov,
        },
        **(
            {}
            if len(plain) < 304
            else (lambda v: {
                "v47_dof": {
                    "valid": bool(v[23] & 1),
                    "dist_valid": bool(v[23] & 2),
                    "is_hyperfocal": bool(v[23] & 4),
                    "dist_is_scale": bool(v[23] & 8),
                    "focal_mm": round(v[0] / 10.0, 1),
                    "fnum": round(v[1] / 10.0, 1),
                    "focus_dist_mm": v[2],
                    "dof_near_mm": v[3],
                    "dof_far_mm": v[4],
                    "hyperfocal_mm": v[5],
                    "raw": {
                        "fl_info": v[6],
                        "fl_x10": v[7],
                        "fnum_dotlcd": v[8],
                        "fnum_bkup": v[9],
                        "dist_target": v[10],
                        "dist_near": v[11],
                        "dist_far": v[12],
                    },
                },
                "v47_eye_retry": {
                    "attempts": v[13],
                    "hits": v[14],
                },
                "v47_ibis_boost": {
                    "enabled": bool(v[15]),
                    "active": bool(v[16]),
                    "faulted": bool(v[17]),
                    "hw_profile": v[18],
                    "engages": v[19],
                    "restores": v[20],
                    "err_bits": f"0x{v[21]:04x}",
                },
                "v47_dgo_16b": bool(v[22]),
                "v48_mfis": {
                    "active": bool(v[23] & 128),
                    "last_kept": _reserved_end & 0xFF,
                    "last_rejected": (_reserved_end >> 8) & 0xFF,
                    "last_reject_reason": {
                        0: "NONE", 1: "IBIS_RAIL", 2: "IBIS_VEL", 3: "IBIS_ROLL", 4: "SAD_BLUR",
                    }.get((v[23] >> 4) & 7, str((v[23] >> 4) & 7)),
                    "last_dx": dgo_dx,
                    "last_dy": dgo_dy,
                    "is_16b": bool(v[22]),
                },
            })(struct.unpack_from("<2H4I4H3I2I4B2IHBB", plain, 0xF0))
        ),
        **(
            {}
            if sc_tail is None
            else {
                "self_check": {
                    "anomalies_mask": f"0x{sc_tail[0]:08x}",
                    "anomalies_u32": sc_tail[0],
                    "active": decode_self_check_mask(sc_tail[0]),
                    "counts": {
                        SELF_CHECK_BIT_NAMES[1 << i]: sc_tail[1 + i]
                        for i in range(8)
                    },
                    "hud_heartbeat": sc_tail[10],
                },
                "ai_ux": {
                    "active_req_id": sc_tail[9] & 0x0FFF,
                    "ux_phase": (sc_tail[9] >> 12) & 0x0F,
                    "toast_code": (sc_tail[9] >> 16) & 0xFF,
                    "disp_kind": (sc_tail[9] >> 24) & 0xFF,
                },
                "ettr_ev_thirds": ettr_ev_thirds,
                "auto_fast_mode": auto_fast_mode,
                "auto_fast_mode_name": auto_fast_mode_name,
                "auto_fast_en": auto_fast_en_eff,
            }
        ),
    }
    if sc_tail is not None and pb_valid:
        diag_ext["pb_cull"] = {
            "score": pb_sharp_score,
            "best": pb_best,
            "rank": pb_rank,
            "count": pb_count,
            "blur_delta": pb_blur_delta,
        }
    if len(payload) == GXO1_DIAG_EXT_STILLS_SIZE:
        _decode_stills(diag_ext, plain)
    return diag_ext


def _bitmap_to_ranges(bitmap: bytes, want_bit: int = 1) -> list[str]:
    """Convert 512-byte (4096-bit, 1 MiB/bit) MMU bitmap into readable VA ranges."""
    ranges: list[str] = []
    start: int | None = None
    for mib in range(4096):
        bit = (bitmap[mib >> 3] >> (mib & 7)) & 1
        if bit == want_bit and start is None:
            start = mib
        elif bit != want_bit and start is not None:
            cnt = mib - start
            ranges.append(f"0x{start << 20:08x}..0x{(mib << 20) - 1:08x} ({cnt} MiB)")
            start = None
    if start is not None:
        cnt = 4096 - start
        ranges.append(f"0x{start << 20:08x}..0xffffffff ({cnt} MiB)")
    return ranges


def _bitmap_range_all_zero(bitmap: bytes, va_start: int, size_mib: int) -> bool:
    s_mib = va_start >> 20
    for mib in range(s_mib, s_mib + size_mib):
        if (bitmap[mib >> 3] >> (mib & 7)) & 1:
            return False
    return True


_HWP_STACK_TASK_NAMES: dict[int, str] = {
    0x0001: "ui", 0x000E: "reccont", 0x000F: "recbkfrm1", 0x0030: "playcont",
    0x0042: "lcdevf", 0x004A: "saclac", 0x004B: "calc", 0x004F: "imgdc",
    0x0058: "face", 0x005B: "touchPanel", 0x0064: "paf", 0x0086: "lenscom",
    0x0089: "biscom", 0x0090: "eye", 0x0091: "ccdtg", 0x009E: "dotlcd",
    0x00CA: "gfx-ota", 0x00CB: "gfx-wifi",
}


def _safe_f64_from_u64(bits: int) -> float | None:
    if bits == 0:
        return 0.0
    val = struct.unpack("<d", struct.pack("<Q", bits))[0]
    if val != val or val in (float("inf"), float("-inf")):
        return None
    return round(val, 4)


def _decode_gap2_heatmap(bmp12: bytes) -> dict:
    occ_chunks = [k for k in range(88) if (bmp12[k >> 3] >> (k & 7)) & 1]
    zones = {
        "ui_strings_008a_008e": sum(1 for k in occ_chunks if 0 <= k <= 3),
        "font_icon_008e_0098":  sum(1 for k in occ_chunks if 4 <= k <= 14),
        "align_gap_0099":       sum(1 for k in occ_chunks if k == 15),
        "fdl_font_009a_00b0":   sum(1 for k in occ_chunks if 16 <= k <= 37),
        "eye_af_00b0_00ca":     sum(1 for k in occ_chunks if 38 <= k <= 63),
        "mali_v61_00ca_00da":   sum(1 for k in occ_chunks if 64 <= k <= 79),
        "a2_filex_00da_00e2":   sum(1 for k in occ_chunks if 80 <= k <= 87),
    }
    ranges: list[str] = []
    start: int | None = None
    for k in range(88):
        bit = (bmp12[k >> 3] >> (k & 7)) & 1
        if bit and start is None:
            start = k
        elif not bit and start is not None:
            lo = 0x008A0000 + (start << 16)
            hi = 0x008A0000 + (k << 16) - 1
            ranges.append(f"0x{lo:08x}..0x{hi:08x} ({(k - start) * 64} KiB)")
            start = None
    if start is not None:
        lo = 0x008A0000 + (start << 16)
        hi = 0x008A0000 + (88 << 16) - 1
        ranges.append(f"0x{lo:08x}..0x{hi:08x} ({(88 - start) * 64} KiB)")
    return {
        "bitmap_hex": bmp12.hex(),
        "occupied_chunks": len(occ_chunks),
        "free_chunks": 88 - len(occ_chunks),
        "occupied_ranges": ranges,
        "zones_64k_counts": zones,
    }


def _decode_hw_probe_block_i(plain: bytes, base: int, flags: int) -> dict:
    """Decode v0.4.21 Master Spec Block I1..I12 (1,872 B at offset +0x8A0..+0xFEF)."""
    # ---- I1: +0x000..+0x16F (368 B) ----
    (
        l2ctlr, l2ectlr, cal_n, cal_div_b, cal_div_a, cal_ticks,
        cal_pk_div, cal_pk_ticks, cru_2a, cru_2b, cru_29, cru_33,
    ) = struct.unpack_from("<12I", plain, base + 0x000)
    pll_flat = struct.unpack_from("<26I", plain, base + 0x030)
    pll_pairs = [[f"0x{pll_flat[2 * i]:08x}", f"0x{pll_flat[2 * i + 1]:08x}"] for i in range(13)]
    dvfs_votes_2a = list(struct.unpack_from("<35H", plain, base + 0x098))
    dvfs_fab_2b_min = struct.unpack_from("<H", plain, base + 0x0DE)[0]
    dvfs_fab_lo, dvfs_fab_hi = struct.unpack_from("<2I", plain, base + 0x0E0)
    clk_gate_a = [f"0x{x:08x}" for x in struct.unpack_from("<16I", plain, base + 0x0E8)]
    clk_gate_b = [f"0x{x:08x}" for x in struct.unpack_from("<14I", plain, base + 0x128)]
    clk_mux_8600 = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x160)]

    n_cycles = float(cal_n if cal_n > 0 else 65536) * 10.0 * 54.0
    cpu_idle_mhz = round(n_cycles / cal_ticks, 2) if cal_ticks > 0 else None
    cpu_peak_mhz = round(n_cycles / cal_pk_ticks, 2) if cal_pk_ticks > 0 else None
    peak_to_idle_ratio = (
        round(cal_ticks / cal_pk_ticks, 3) if (cal_ticks > 0 and cal_pk_ticks > 0) else None
    )

    # ---- I2: +0x170..+0x1EF (128 B) ----
    exte_raw_bits, exte_cal_bits, skin_dose_bits = struct.unpack_from("<3Q", plain, base + 0x170)
    (
        pmu_dom, pmu_c0, pmu_c1, pmu_c2, pmu_magic, dram_rank,
    ) = struct.unpack_from("<6I", plain, base + 0x188)
    dram_req = list(struct.unpack_from("<6I", plain, base + 0x1A0))
    tsens_s12 = struct.unpack_from("<i", plain, base + 0x1B8)[0]
    tsens_cmp = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x1BC)]
    sar_adc = list(struct.unpack_from("<12H", plain, base + 0x1CC))
    (
        tsens_st, dram_mode, therm_hi, bkup_powoff_t,
        tz0, tz1, tz2, tz3, bkup_aps, bkup_perf, bkup_perf_m, in_perf_m,
    ) = struct.unpack_from("<12B", plain, base + 0x1E4)
    tsens_ok = bool(flags & (1 << 13))
    tsens_die_c = round(tsens_s12 * 0.125, 3) if tsens_ok else None

    # ---- I3: +0x1F0..+0x29F (176 B) ----
    gap2_bmp = plain[base + 0x1F0:base + 0x1FC]
    gap2_scan_us = struct.unpack_from("<I", plain, base + 0x1FC)[0]
    mali_magics = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x200)]
    stack_hwm = []
    for i in range(18):
        tid, ssz, mfree, txhi = struct.unpack_from("<4H", plain, base + 0x210 + i * 8)
        used = (ssz - mfree) if (ssz >= mfree and ssz > 0) else 0
        stack_hwm.append({
            "tid": f"0x{tid:04x}",
            "name": _HWP_STACK_TASK_NAMES.get(tid, f"tid_{tid:04x}"),
            "stack_size": ssz,
            "min_free_bytes": mfree,
            "used_bytes": used,
            "tx_hi_free": None if txhi == 0xFFFF else txhi,
        })

    # ---- I4: +0x2A0..+0x3B7 (280 B) ----
    (
        dmex_cnt, dmex_us,
        da0, da1, da2, da3, da4,
        dmex_lpae_in, dmex_lpae_out, dmex_ret, dmex_fa0,
    ) = struct.unpack_from("<11I", plain, base + 0x2A0)
    dmex_desc40 = [f"0x{x:08x}" for x in struct.unpack_from("<10I", plain, base + 0x2CC)]
    dmex_cfg_raw = plain[base + 0x2F4:base + 0x314]
    dmex_sram = [f"0x{x:08x}" for x in struct.unpack_from("<32I", plain, base + 0x314)]
    dmex_inA = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x394)]
    dmex_out = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x3A4)]
    dmex_drv_st, dmex_valid, dmex_sram_ok, _ = struct.unpack_from("<4B", plain, base + 0x3B4)

    # ---- I5: +0x3B8..+0x407 (80 B) ----
    (
        imx_req, imx_slot, imx_ob_v, imx_pdaf_v,
        imx_shr, imx_svr, imx_vmax,
        imx_002d, imx_0595,
        pgc0, pgc1, pgc2, pgc3,
        imx_hcg_ratio,
        ob0, ob1, ob2, ob3,
    ) = struct.unpack_from("<4B3H2B4HI4H", plain, base + 0x3B8)
    efcs_curve = list(plain[base + 0x3D8:base + 0x3F0])
    efcs_temp, efcs_tx, efcs_ty = struct.unpack_from("<3i", plain, base + 0x3F0)
    sh_dwell, sh_cal, slvs_st, slvs_or, slvs_e0, slvs_e1 = struct.unpack_from("<4B2I", plain, base + 0x3FC)

    # ---- I6: +0x408..+0x497 (144 B) ----
    rec_dist_mm, cfg_zm_steps, cfg_zm_zones, bis_zm_idx = struct.unpack_from("<HBBI", plain, base + 0x408)
    zm_001mm = list(struct.unpack_from("<16I", plain, base + 0x410))
    dof_16pt = list(struct.unpack_from("<16H", plain, base + 0x450))
    lens_st18 = list(plain[base + 0x470:base + 0x482])
    lens_tzone = plain[base + 0x482]
    lens_model = plain[base + 0x484:base + 0x48C].split(b"\x00", 1)[0].decode("ascii", errors="replace")
    tc_num, tc_den = struct.unpack_from("<2H", plain, base + 0x48C)
    lens_opt_cal = plain[base + 0x490:base + 0x498].hex()

    # ---- I7: +0x498..+0x4FF (104 B) ----
    ps_x = list(struct.unpack_from("<16h", plain, base + 0x498))
    ps_y = list(struct.unpack_from("<16h", plain, base + 0x4B8))
    (
        ps_scale, ps_sign, ps_settle,
        h_gnx, h_gny, h_gdx, h_gdy, h_ox, h_oy,
        h_sa, h_sb, ois_hall,
        ibx, iby, ibr, ib_ntc,
        lvl_r, lvl_p, bis_stf, bis_m,
    ) = struct.unpack_from("<H2B6h2BH3hH2iHB", plain, base + 0x4D8)

    # ---- I8: +0x500..+0x55F (96 B) ----
    awb_raw = [f"0x{x:08x}" for x in struct.unpack_from("<8I", plain, base + 0x500)]
    ae_hdr = [f"0x{x:08x}" for x in struct.unpack_from("<6I", plain, base + 0x520)]
    ae_apex = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x538)]
    (
        lut3d_cnt, lut3d_ptr, play_slot, smdec_st,
        rec_crop, in_perf_b, in_wb_m, bkup_fs, flicker_u32,
    ) = struct.unpack_from("<4I4BI", plain, base + 0x548)

    # ---- I9: +0x560..+0x5FF (160 B) ----
    sd_sec_lo = struct.unpack_from("<2I", plain, base + 0x560)
    sd_sec_hi = struct.unpack_from("<2I", plain, base + 0x568)
    sd_hflags = struct.unpack_from("<2I", plain, base + 0x570)
    sd_b = struct.unpack_from("<8B", plain, base + 0x578)
    fx_psz = struct.unpack_from("<2I", plain, base + 0x580)
    fx_db = struct.unpack_from("<2I", plain, base + 0x588)
    fx_ds = struct.unpack_from("<2I", plain, base + 0x590)
    fx_mp = struct.unpack_from("<2I", plain, base + 0x598)
    (
        fxc0, fxc1, fxc2, fxc3,
        usb_bo, usb_bi, hdmi_hpd, disp_phy,
        dp0, dp1, dp2, eye_ic, eye_st, eye_vb,
        eye_pilt, eye_piht,
        tp_fsm, tp_init, ble16d, ble16e, ble_init, ble_stk,
        ble_3f5, ble_3f6, ble_sgrip, ble_mng,
        scpu_err, scpu_aux, scpu_vlo, scpu_vhi,
    ) = struct.unpack_from("<14B2H6BH2BI4I", plain, base + 0x5A0)
    scpu_regs = [f"0x{x:04x}" for x in struct.unpack_from("<12H", plain, base + 0x5D0)]
    dw_err_ctl = [f"0x{x:08x}" for x in struct.unpack_from("<4I", plain, base + 0x5E8)]
    recr_pa_lo, recr_pa_hi = struct.unpack_from("<2I", plain, base + 0x5F8)

    # ---- I10: +0x600..+0x65F (96 B) ----
    i10 = struct.unpack_from("<6Ii17I", plain, base + 0x600)

    # ---- I11: +0x660..+0x6EF (144 B, Wi-Fi/SDIOH/DHD/KASAGO/BGW/OTA, 0 PII!) ----
    wb = base + 0x660
    (
        dhd_if, dhd_wst, sd_div, sd_f1, sd_f2, sd_hblk, dhd_wd_ms,
        sd_mcfg, sd_hiok_b, last_cmd53, sdioh_fl, dhd_up_b, w_pmask,
        sdioh_f1, sdioh_f2,
        k_rx_a, k_rx_af, k_rx_e, k_rx_ed, k_tx_c, k_tx_d, k_tx_ok, k_tx_er,
        sdioh_rx, sdioh_tx,
        dhd_txe, dhd_rxbe, dhd_ctle, dhd_txra, dhd_tick, dhd_rxto,
        wa_zc, wa_bnc, wa_txrd,
        bgw_st, bgw_fl, bgw_cc, bgw_lcr,
        bgw_att, bgw_ok, bgw_ojf, bgw_dlf, bgw_yp, bgw_ofs,
        bgw_lrc, bgw_apd,
        ota_att, ota_ok, ota_hsd, ota_wmf, ota_lerr, ota_lstg, bgw_cbp,
    ) = struct.unpack_from("<2I5H6B2H19I4B6HiI3H2B2I", plain, wb)

    wifi_w1 = None
    if flags & (1 << 28):
        wifi_w1 = dict(bg_state=bgw_st, bg_reason=(ota_lstg >> 8) & 63,
                       ota_reason=(ota_lstg >> 14) & 31, media=(ota_lstg >> 19) & 511,
                       phase=(ota_lstg >> 28) & 7, log_error=bool(ota_lstg & (1 << 31)),
                       path=ota_wmf >> 6)
        ota_lstg &= 255
        ota_wmf &= 63

    stage_v427 = None
    if (flags & 0x20100000) == 0x20100000 and len(plain) >= base + 0x750:
        d = plain[base + 0x3B7]
        v = plain[base + 0x483] | plain[base + 0x4FF] << 8
        stage_v427 = dict(
            direction=-1 if d & 64 else 1,
            queue_depth=None if (d & 63) == 63 else d & 63,
            l0_direct_hit=bool(d & 128),
            pyramid_skipped=bool(i10[2] & 32),
            coalesced_steps=v >> 12,
            cancel_ms=(v & 4095) / 10.0,
            cancel_saturated=(v & 4095) == 4095,
            completion="playcont_dispatch_return",
        )

    # ---- I12: +0x6F0..+0x74F (96 B, 11 Active ai_pro Modules) ----
    mb = base + 0x6F0
    (
        pdaf_rej, pdaf_r1, pdaf_r2,
        gd_bkup, gd_fbs, gd_eye, gd_menu, gd_stkw, gd_ds,
        tp_hits, tp_cmds, tp_gate, l60_bits, disp_cp,
        pb_hits, pb_gen,
        rail_sk, rail_us, rail_pc, rail_sb,
        ss_ent, ss_wk, ss_wks1, ss_dc, ss_st, ss_lb, ss_pe, ss_lw,
        mtp_cc, mtp_kb, mtp_ate, mtp_pb,
        fmt_lc, fmt_la, fmt_ls, fmt_ir,
        eye_h, eye_lk, fn_dc, menu_cc, menu_ir, menu_dm,
    ) = struct.unpack_from("<3I6H2IH2B2I2I2H4H4BIH2B4HI3H2B", plain, mb)

    return {
        "clocks_dvfs": {
            "l2ctlr": f"0x{l2ctlr:08x}",
            "l2ectlr": f"0x{l2ectlr:08x}",
            "cpu_cal_n_iters": cal_n,
            "cpu_cal_div_before": f"0x{cal_div_b:08x}",
            "cpu_cal_div_after": f"0x{cal_div_a:08x}",
            "cpu_cal_tmr7_ticks": cal_ticks,
            "cpu_idle_mhz": cpu_idle_mhz,
            "cpu_cal_peak_div": f"0x{cal_pk_div:08x}",
            "cpu_cal_peak_tmr7_ticks": cal_pk_ticks,
            "cpu_peak_mhz": cpu_peak_mhz,
            "peak_to_idle_ratio": peak_to_idle_ratio,
            "cru_div_cpu_2a": f"0x{cru_2a:08x}",
            "cru_div_fab_2b": f"0x{cru_2b:08x}",
            "cru_div_bus_29": f"0x{cru_29:08x}",
            "cru_div_disp_33": f"0x{cru_33:08x}",
            "pll12_disp_ok": bool(flags & (1 << 14)),
            "pll_cfg_pairs": pll_pairs,
            "dvfs_votes_cpu_2a": dvfs_votes_2a,
            "dvfs_fab_2b_min_div": dvfs_fab_2b_min,
            "dvfs_fab_2b_mask": [f"0x{dvfs_fab_lo:08x}", f"0x{dvfs_fab_hi:08x}"],
            "clk_gate_a": clk_gate_a,
            "clk_gate_b": clk_gate_b,
            "clk_mux_8600": clk_mux_8600,
        },
        "power_thermal_v2": {
            "exte_raw_c": _safe_f64_from_u64(exte_raw_bits),
            "exte_cal_c": _safe_f64_from_u64(exte_cal_bits),
            "skin_burn_dose": _safe_f64_from_u64(skin_dose_bits),
            "pmu_domain_mask": f"0x{pmu_dom:08x}",
            "pmu_domains_on": [d for d in range(18) if (pmu_dom >> d) & 1],
            "pmu_domain4_disp_on": bool(pmu_dom & (1 << 4)),
            "pmu_client_masks": [f"0x{pmu_c0:08x}", f"0x{pmu_c1:08x}", f"0x{pmu_c2:08x}"],
            "pmu_init_magic": f"0x{pmu_magic:08x}",
            "dram_cur_mode": dram_mode,
            "dram_active_rank_mask": f"0x{dram_rank:08x}",
            "dram_domain_req": dram_req,
            "tsens_drv_state": tsens_st,
            "tsens_raw_s12": tsens_s12,
            "tsens_die_c": tsens_die_c,
            "tsens_cmp": tsens_cmp,
            "sar_adc_ch": sar_adc,
            "therm_std_high_flag": therm_hi,
            "bkup_powoff_temp": bkup_powoff_t,
            "therm_zone_states": [tz0, tz1, tz2, tz3],
            "bkup_auto_pwr_save": bkup_aps,
            "bkup_perf": bkup_perf,
            "bkup_perf_mode": bkup_perf_m,
            "in_perf_mode": in_perf_m,
        },
        "memory_stacks": {
            "gap2_scan_us": gap2_scan_us,
            "gap2": _decode_gap2_heatmap(gap2_bmp),
            "mali_v61_slot_magic": mali_magics,
            "stack_hwm": stack_hwm,
        },
        "dmex_dsp": {
            "capture_cnt": dmex_cnt,
            "valid": bool(dmex_valid),
            "sram_captured": bool(dmex_sram_ok),
            "drv_state_ram": dmex_drv_st,
            "last_elapsed_us": dmex_us,
            "args": [f"0x{x:08x}" for x in (da0, da1, da2, da3, da4)],
            "lpae_in_hi": f"0x{dmex_lpae_in:08x}",
            "lpae_out_hi": f"0x{dmex_lpae_out:08x}",
            "ret_val": f"0x{dmex_ret:08x}",
            "status_fa000000": f"0x{dmex_fa0:08x}",
            "desc40": dmex_desc40,
            "cfg_raw_hex": dmex_cfg_raw.hex(),
            "sram_40_bf": dmex_sram,
            "inA_meta": dmex_inA,
            "out_meta": dmex_out,
        },
        "imx461_efcs": {
            "active_req_id": imx_req,
            "active_slot": imx_slot,
            "ob_v_lines": imx_ob_v,
            "pdaf_v_lines": imx_pdaf_v,
            "shr_u16": imx_shr,
            "svr_u16": imx_svr,
            "vmax_ext_u16": imx_vmax,
            "hcg_boost_002d": f"0x{imx_002d:02x}",
            "slvs_pack_0595": f"0x{imx_0595:02x}",
            "pgc_quad": [pgc0, pgc1, pgc2, pgc3],
            "hcg_lcg_ratio": imx_hcg_ratio,
            "ob_rob_quad": [ob0, ob1, ob2, ob3],
            "efcs_curve_24pt": efcs_curve,
            "efcs_sensor_temp": efcs_temp,
            "efcs_tilt_xy": [efcs_tx, efcs_ty],
            "cfg_shutter_dwell_18565": sh_dwell,
            "cfg_shutter_cal_18562": sh_cal,
            "slvsec_state": slvs_st,
            "slvsec_err_or_mask": f"0x{slvs_or:02x}",
            "slvsec_err_flags": [f"0x{slvs_e0:08x}", f"0x{slvs_e1:08x}"],
        },
        "lens_zoom_dof": {
            "rec_dist_mm": rec_dist_mm,
            "cfg_zoom_steps": cfg_zm_steps,
            "cfg_iris_steps": cfg_zm_zones,        # $CFG+0x00720212: 22-step iris/aperture count
            "cfg_zoom_zones": cfg_zm_zones,        # legacy ABI alias for cfg_iris_steps
            "bis_zoom_idx": bis_zm_idx,
            "cfg_zoom_focal_mm": [round(v / 100.0, 2) for v in zm_001mm],
            "dof_spline_16pt_mm": dof_16pt,
            "lens_status_3f_ef": lens_st18,
            "lens_temp_zone": lens_tzone,
            "lens_model": lens_model,
            "cfg_coc_01um": tc_den,                # $CFG+0x5800: Circle of Confusion in 0.1 um (413 = 41.3 um)
            "cfg_tc_raw_5804": tc_num,             # $CFG+0x5804: dead 0x0132EEE4 raw u16 (1330)
            "cfg_tc_ratio": [tc_num, tc_den],      # legacy ABI alias [5804, 5800(CoC)]
            "cfg_lens_opt_cal_hex": lens_opt_cal,
        },
        "ibis_pixelshift": {
            "ps_shift_x": ps_x,
            "ps_shift_y": ps_y,
            "ps_scale_u16": ps_scale,
            "ps_sign_u8": ps_sign,
            "ps_settle_10ms": ps_settle,
            "hall_dac": {
                "gain_num_xy": [h_gnx, h_gny],
                "gain_den_xy": [h_gdx, h_gdy],
                "off_xy": [h_ox, h_oy],
                "scale_ab": [h_sa, h_sb],
            },
            "ois_hall_raw_u16": ois_hall,
            "ibis_live_xyz": [ibx, iby, ibr],
            "ibis_ntc_adc": ib_ntc,
            "level_roll_ddeg": lvl_r,
            "level_pitch_ddeg": lvl_p,
            "bis_still_flags_u16": f"0x{bis_stf:04x}",
            "bis_mode_u8": bis_m,
        },
        "isp_3a_smdec": {
            "ae_awb_ok": bool(flags & (1 << 17)),
            "awb_solved_raw": awb_raw,
            "ae_meter_hdr": ae_hdr,
            "ae_apex_out": ae_apex,
            "hw_3dlut_count": lut3d_cnt,
            "hw_3dlut_active_ptr": f"0x{lut3d_ptr:08x}",
            "play_active_slot": play_slot,
            "play_smdec_jdec_state": f"0x{smdec_st:08x}",
            "in_rec_crop_mode": rec_crop,
            "in_perf": in_perf_b,
            "in_wb_mode": in_wb_m,
            "bkup_film_sim": bkup_fs,
            "flicker_state_u32": f"0x{flicker_u32:08x}",
        },
        "storage_io_subcpu": {
            "sd_slots": [
                {
                    "sectors": (sd_sec_hi[s] << 32) | sd_sec_lo[s],
                    "host_flags": f"0x{sd_hflags[s]:08x}",
                    "is_uhs2": bool(sd_b[s]),
                    "retry": sd_b[2 + s],
                    "active": bool(sd_b[4 + s]),
                    "clk_mode": sd_b[6 + s],
                }
                for s in range(2)
            ],
            "filex_slots": [
                {
                    "pool_size": fx_psz[s],
                    "dyn_base": f"0x{fx_db[s]:08x}",
                    "dyn_size": fx_ds[s],
                    "media_ptr": f"0x{fx_mp[s]:08x}",
                    "fat_lru_cap": [fxc0, fxc2][s],
                    "dir_lru_cap": [fxc1, fxc3][s],
                }
                for s in range(2)
            ],
            "usb3_dwc3_cfg_fifo": {"out_14780": usb_bo, "in_14781": usb_bi},
            "hdmi_hpd": bool(hdmi_hpd),
            "disp_phy_mode": disp_phy,
            "disp_pll12_state": [dp0, dp1, dp2],
            "eye_sensor": {
                "ic_variant": eye_ic, "state": eye_st, "var_b_state": eye_vb,
                "pilt": eye_pilt, "piht": eye_piht,
            },
            "touch": {"fsm_state": tp_fsm, "init_flag": tp_init},
            "interval_timer": {
                "gate_16d": ble16d, "gate_16e": ble16e,
                "bkup_3f5": f"0x{ble_3f5:04x}", "bkup_3f6": ble_3f6,
            },
            "ble": {
                "init_flag": ble_init, "stack_flag": ble_stk,
                "sgrip_state": ble_sgrip, "mng_state": f"0x{ble_mng:08x}",
            },
            "subcpu": {
                "err_cnt": scpu_err, "err_aux": scpu_aux,
                "cache_valid_mask": [f"0x{scpu_vlo:08x}", f"0x{scpu_vhi:08x}"],
                "key_regs": scpu_regs,
            },
            "dw_err_ctl_status": dw_err_ctl,
            "recr_mem_chk_pa": f"0x{(recr_pa_hi << 32) | recr_pa_lo:010x}",
        },
        "perf_v420_v421": {
            "ddr_hyst": (
                None
                if (flags & (1 << 20))
                else {
                    "active_calls": i10[0], "deferred_cnt": i10[1],
                    "released_cnt": i10[2], "pass_off_cnt": i10[3],
                }
            ),
            "dvfs": {"peak_calls": i10[4], "rel_calls": i10[5], "last_rc": i10[6]},
            "lnd_mmu": {
                "passthrough_hits": i10[7], "remap_hits": i10[8],
                "unmap_hits": i10[9], "reject_hits": i10[10],
            },
            "mfis_timings": {
                "last_src_pa": f"0x{(i10[12] << 32) | i10[11]:010x}",
                "last_src_pa_hi": i10[12],
                "align_us": i10[13],
                "accum_us": i10[14],
                "write_us": i10[15],
            },
            "p1_hdr_cache": {
                "hits": i10[16], "misses": i10[17],
                "evicts": i10[18], "bytes_saved": i10[19],
            },
            "v420_counters": {
                "s2_dram_flush_saved": i10[20],
                "s4_sdio_dedup_hits": i10[21],
                "a4_dma_mva_hits": i10[22],
                "a7_uhs2_polls": None if (flags & (1 << 20)) else i10[23],
            },
            "pb_a7r6_profiler": (
                {
                    "stage_v427": stage_v427,
                    "trace_count_mod256": (i10[2] >> 24) & 0xFF,
                    "last_total_ms": round((i10[0] & 0xFFFF) / 10.0, 1),
                    "last_io_ms": round(((i10[0] >> 16) & 0xFFFF) / 10.0, 1),
                    "last_jdec_ms": round((i10[1] & 0xFFFF) / 10.0, 1),
                    "last_resz_axi_ms": round(((i10[1] >> 16) & 0xFFFF) / 10.0, 1),
                    "last_ui_to_pc_ms": (i10[2] >> 16) & 0xFF,
                    "last_jdec_div": (i10[2] >> 8) & 3,
                    "last_file_type": {0: "UNK", 1: "JPG", 2: "RAF", 3: "GRID"}.get((i10[2] >> 10) & 3, "UNK"),
                    "last_sdhci_nukes": (i10[2] >> 12) & 0xF,
                    "last_cache_flags": f"0x{i10[2] & 0xFF:02x}",
                    "flags_decoded": {
                        "a1_hit": bool(i10[2] & (1 << 0)),
                        "a2_hit": bool(i10[2] & (1 << 1)),
                        "b_hit": bool(i10[2] & (1 << 2)),
                        "prefetch_hit": bool(i10[2] & (1 << 3)),
                        "div_used": bool(i10[2] & (1 << 4)),
                        "pyramid_deferred": bool(i10[2] & (1 << 5)),
                        "bank1_armed": bool(i10[2] & (1 << 6)),
                        "dvfs_held": bool(i10[2] & (1 << 7)),
                    },
                    "arena_a2_hits": i10[3] & 0x3FF,
                    "arena_b_hits": (i10[3] >> 10) & 0x3FF,
                    "prefetch_hits": (i10[3] >> 20) & 0x3F,
                    "div_frames": (i10[3] >> 26) & 0x3F,
                    "sdhci_nc_skips": i10[23] & 0xFFF,
                    "dvfs_defer_hits": (i10[23] >> 12) & 0xFF,
                    "pyramid_deferred": (i10[23] >> 20) & 0x3F,
                    "prefetch_cancels": (i10[23] >> 26) & 0x3F,
                }
                if (flags & (1 << 20))
                else None
            ),
        },
        "wifi_diag": {
            "w1": wifi_w1,
            "dhd_net_if_id": dhd_if,
            "dhd_wlan_state": dhd_wst,
            "sd_divisor": sd_div,
            "sd_f1_blksize": sd_f1,
            "sd_f2_blksize": sd_f2,
            "sdio_host_blksize": sd_hblk,
            "dhd_watchdog_ms": dhd_wd_ms,
            "sd_mode_cfg": sd_mcfg,
            "sd_hiok_dma_bits": f"0x{sd_hiok_b:02x}",
            "sdioh_ok": bool(sd_hiok_b & (1 << 6)),
            "dhd_ok": bool(sd_hiok_b & (1 << 7)),
            "sdio_slot_idx": (sd_hiok_b >> 4) & 3,
            "last_cmd53_rc": last_cmd53,
            "sdioh_flags": f"0x{sdioh_fl:02x}",
            "dhd_up_busstate": f"0x{dhd_up_b:02x}",
            "wifi_patch_mask": f"0x{w_pmask:02x}",
            "sdioh_f1_blk_live": sdioh_f1,
            "sdioh_f2_blk_live": sdioh_f2,
            "kasago": {
                "rx_alloc": k_rx_a, "rx_alloc_fails": k_rx_af,
                "rx_enq": k_rx_e, "rx_enq_drops": k_rx_ed,
                "tx_calls": k_tx_c, "tx_drops": k_tx_d,
                "tx_cb_ok": k_tx_ok, "tx_cb_err": k_tx_er,
            },
            "sdioh_reqs": {"rx": sdioh_rx, "tx": sdioh_tx},
            "dhd_stats": {
                "tx_errors": dhd_txe, "rx_bus_errs": dhd_rxbe,
                "tx_ctl_errs": dhd_ctle & 0xFFFF, "rx_ctl_errs": (dhd_ctle >> 16) & 0xFFFF,
                "tx_realloc": dhd_txra, "tickcnt": dhd_tick, "rxcnt_timeout": dhd_rxto,
            },
            "wifi_accel": {
                "zc_hits": wa_zc, "bounce": wa_bnc,
                "tx_recovered": wa_txrd & 0xFFFF, "tx_dropped": (wa_txrd >> 16) & 0xFFFF,
            },
            "bg_wifi": {
                "state": bgw_st, "flags": f"0x{bgw_fl:02x}",
                "cred_count": bgw_cc, "last_close_reason": bgw_lcr,
                "attempts": bgw_att, "connects_ok": bgw_ok,
                "open_fails": bgw_ojf & 0xFF, "join_fails": (bgw_ojf >> 8) & 0xFF,
                "dhcp_fails": bgw_dlf & 0xFF, "link_drops": (bgw_dlf >> 8) & 0xFF,
                "yields_to_stock": bgw_yp & 0xFF, "sleep_pauses": (bgw_yp >> 8) & 0xFF,
                "ota_fail_streak": bgw_ofs, "last_rc": bgw_lrc,
                "last_ap_diag": f"0x{bgw_apd:08x}",
                "active_cand": bgw_cbp & 0xFF, "backoff_step": (bgw_cbp >> 8) & 0xFF,
                "last_menu_val": (bgw_cbp >> 16) & 0xFF,
            },
            "ota": {
                "connect_attempts": ota_att, "sessions_ok": ota_ok,
                "hotswaps_ok": ota_hsd & 0xFF, "sd_otas_ok": (ota_hsd >> 8) & 0xFF,
                "wifi_mode_flags": f"0x{ota_wmf:02x}", "last_err": ota_lerr,
                "last_stage": f"0x{ota_lstg:08x}",
            },
        },
        "mod_proofs": {
            "pdaf_safety": {"rejects": pdaf_rej, "last_r1": f"0x{pdaf_r1:08x}", "last_r2": f"0x{pdaf_r2:08x}"},
            "mem_guard": {
                "bkup_blocked": gd_bkup, "bad_fb": gd_fbs & 0xFF, "bad_span": (gd_fbs >> 8) & 0xFF,
                "eye_hits": gd_eye, "menu_clamped": gd_menu, "stack_warn": gd_stkw,
                "active_depth": gd_ds & 0xFF, "bad_sync": (gd_ds >> 8) & 0xFF,
            },
            "display_touch_60hz": {
                "touch_hits": tp_hits, "cmds_dispatched": tp_cmds, "tp_gate_forced": tp_gate,
                "lcd60_bits": f"0x{l60_bits:02x}", "color_profile": disp_cp,
            },
            "playback_exif": {"hook_hits": pb_hits, "meta_gen": pb_gen},
            "shutter_rail": {
                "fast_skips": rail_sk, "total_us_saved": rail_us,
                "partial_sleeps": rail_pc & 0xFF, "cold_sleeps": (rail_pc >> 8) & 0xFF,
                "state_bits": f"0x{rail_sb:04x}",
            },
            "soft_sleep": {
                "enter_cnt": ss_ent, "wake_cnt": ss_wk, "wake_s1_cnt": ss_wks1,
                "deferred_busy": ss_dc & 0xFF, "cold_passthrough": (ss_dc >> 8) & 0xFF,
                "state": ss_st, "last_bypass": ss_lb,
                "panel_eco_bits": f"0x{ss_pe:02x}", "last_wake_ev": ss_lw,
            },
            "usb_mtp_fast": {
                "chunk_calls": mtp_cc, "last_chunk_kb": mtp_kb,
                "arena_armed": bool(mtp_ate & 1), "p4_dwc3_tune_cnt": (mtp_ate >> 1) & 7,
                "tx_done_err": (mtp_ate >> 4) & 0xF, "dwc3_patch_bits": f"0x{mtp_pb:02x}",
            },
            "format_hooks": {
                "lsraw_calls": fmt_lc,
                "lsraw_compact": fmt_la & 0xFF, "lsraw_12b": (fmt_la >> 8) & 0xFF,
                "lsraw_14b_fb": fmt_ls & 0xFF, "lsraw_guard_skips": (fmt_ls >> 8) & 0xFF,
                "imx_slot_remaps": fmt_ir,
            },
            "eye_fast": {"hits": eye_h, "locked": eye_lk},
            "fn_shortcuts": {"dispatch_cnt": fn_dc},
            "native_menus": {
                "commit_cnt": menu_cc, "installed": bool(menu_ir & 1),
                "pro_raw_rec_mode": (menu_ir >> 1) & 7, "pro_subject_af": (menu_ir >> 4) & 0xF,
                "pro_drive_mode": menu_dm,
            },
        },
    }


def verify_decrypt_decode_hw_probe(payload: bytes, k_enc: bytes, k_mac: bytes) -> dict:
    """[TEMP-HW-PROBE] Verify EtM + decrypt 2064 B (HWP1), 2224 B (HWP1 F13), or 4096 B (HWP2 Master)."""
    if len(payload) not in (GXO1_HW_PROBE_LEGACY_SIZE, GXO1_HW_PROBE_F13_SIZE, GXO1_HW_PROBE_V2_SIZE):
        raise ValueError(f"unexpected HW_PROBE size: {len(payload)}")
    is_v2 = (len(payload) == GXO1_HW_PROBE_V2_SIZE)
    body_ct = payload[:-GXO1_MAC_LEN]
    got_mac = payload[-GXO1_MAC_LEN:]
    mac_prefix = b"HWP2" if is_v2 else b"HWP1"
    exp_mac = hmac_tag16(k_mac, mac_prefix, body_ct)
    if not hmac.compare_digest(got_mac, exp_mac):
        raise PermissionError(f"HW_PROBE ({mac_prefix.decode()}) Encrypt-then-MAC verification failed")

    plain = ctr_xor(k_enc, GXO1_STREAM_HW_PROBE, 0, body_ct)
    magic, tick_10ms, probe_seq, flags = struct.unpack_from("<4I", plain, 0x000)
    exp_magic = GXO1_HW_PROBE_V2_MAGIC if is_v2 else GXO1_HW_PROBE_MAGIC
    if magic != exp_magic:
        raise ValueError(f"bad HW_PROBE magic: 0x{magic:08x} (expected 0x{exp_magic:08x})")

    # Block A (+0x010..+0x06F): 24 x u32
    blk_a = struct.unpack_from("<24I", plain, 0x010)
    (
        midr, mpidr, ctr, clidr, id_pfr0, id_pfr1, id_dfr0, id_mmfr0, id_isar0,
        sctlr, actlr, cpacr, ttbr0, ttbr1, ttbcr, dacr,
        mvfr0, mvfr1, fpexc, tmr7_reload,
        ttbr0_mapped_mib, ttbr0_supersec_mib, sta_ip_be, sta_gw_be,
    ) = blk_a

    # Block B (+0x070..+0x0EF): 16 x u32/i32 + 6 x u16 + 52 x u8/i8
    b_u32 = struct.unpack_from("<i5Ii9I", plain, 0x070)
    b_u16 = struct.unpack_from("<6H", plain, 0x0B0)
    b_u8  = struct.unpack_from("<b35Bbb14B", plain, 0x0BC)

    # Block C (+0x0F0..+0x18F): 64B lens_sub + 64B bis_app + 32B power/thermal/io
    lens_sub_raw = plain[0x0F0:0x130]
    bis_app_raw  = plain[0x130:0x170]
    (
        batt_soc_pct, batt_temp_dk, batt_vbat_adc, batt_temp_c,
        batt_gauge_valid, batt_present, usbc_pd, usbc_chg, usbc_packed,
        batt_slot, batt_sts, batt_therm_sts,
    ) = struct.unpack_from("<IHHh8B", plain, 0x170)
    temp_warn_raw = list(plain[0x182:0x188])
    (
        recinfo_shake_warn, recinfo_af_warn,
        usb_mode, usb_link, usb_cfg, card_storing_bits, panel_eco_bits, sta_conn_flag,
    ) = struct.unpack_from("<8B", plain, 0x188)

    # Block D (+0x190..+0x25F): 52 x u32
    d_u32 = struct.unpack_from("<52I", plain, 0x190)

    # Block E (+0x260..+0x35F): 24 x u32 IMX461 + 64B drv + 8 x u32 cfg/hcg + 12 x u32 ttbr0 + 4 x u32 lcdc1
    imx_regs_raw = struct.unpack_from("<24I", plain, 0x260)
    imx_drv_raw  = plain[0x2C0:0x300]
    cfgdata_ptr  = struct.unpack_from("<I", plain, 0x300)[0]
    cfg_lcd_be   = list(struct.unpack_from("<5I", plain, 0x304))
    cfg_hcg_u32, hcg_flags_u32 = struct.unpack_from("<2I", plain, 0x318)
    ttbr0_samp   = struct.unpack_from("<12I", plain, 0x320)
    lcdc1_layer_en, lcdc1_osd_lo, lcdc1_vid_hi, lcdc1_vid_lo = struct.unpack_from("<4I", plain, 0x350)

    # Block F (+0x360..+0x55F): 512B TTBR0 4 GiB L1 MMU Bitmap
    ttbr0_bitmap = plain[0x360:0x560]

    # Block G (+0x560..+0x7FF): 672B raw subsystem discovery windows
    batt_ctrl_raw  = plain[0x560:0x660]
    lens_head_raw  = plain[0x660:0x6E0]
    input_exp_raw  = plain[0x6E0:0x760]
    dotlcd_out_raw = plain[0x760:0x800]

    # HWP2 v426 reuses padding and the binary suffix of the old halt tag.
    forensic_flags = {}
    soc_samples = {}
    if is_v2 and flags & (1 << 22):
        forensic_flags = {
            name: bool(flags & (1 << bit))
            for bit, name in enumerate((
                "forensics_v426", "dc_coupler", "batt_high", "trace_ok", "trace_halt", "stm_ok",
            ), start=22)
        }
        soc_samples = {
            "batt_soc_latch_pct": struct.unpack_from("<I", plain, 0x5B4)[0],
            "batt_soc_live_pct": struct.unpack_from("<H", plain, 0x640)[0],
        }

    # Block H (+0x800..+0x89F, 160 B, v0.4.19 F13): Read-Only Stock Fault Latches & ERR_SYSTEM_HALT
    fault_latches: dict | None = None
    if len(plain) >= 0x8A0:
        (
            cur_err_disp, shutter_err, shutter_err_retry, miz_err_status, miz_err_disp,
            rec_err_flag, still_write_err, halt_tid,
        ) = struct.unpack_from("<8B", plain, 0x800)
        lens_err_raw = list(plain[0x808:0x813])
        halt_subcode, _pad_h1, last_api_err, err_disp_cmd_id = struct.unpack_from("<HHiI", plain, 0x814)
        dw_err_st_0, dw_err_st_1, dw_err_dp_0, dw_err_dp_1 = struct.unpack_from("<4Q", plain, 0x820)
        halt_ms, halt_lr = struct.unpack_from("<2I", plain, 0x840)
        halt_end = 0x867 if forensic_flags else 0x898
        halt_tag_raw = plain[0x848:halt_end].split(b"\x00", 1)[0]
        halt_tag = halt_tag_raw.decode("ascii", errors="replace")
        recr_mem_handle, recr_pool_tag, bis_err_m, bis_comm_err_m = struct.unpack_from("<IhBB", plain, 0x898)
        fault_latches = {
            "cur_err_disp": f"0x{cur_err_disp:02x}",
            "cur_err_disp_name": UI_ERR_NAMES.get(cur_err_disp, f"UI_ERR_0x{cur_err_disp:02x}"),
            "err_disp_cmd_id": f"0x{err_disp_cmd_id:08x}",
            "shutter_err": shutter_err,
            "shutter_err_retry": shutter_err_retry,
            "miz_err_status": miz_err_status,
            "miz_err_disp": miz_err_disp,
            "bis_err": bis_err_m,
            "bis_comm_err": bis_comm_err_m,
            "rec_err_flag": rec_err_flag,
            "still_write_err": still_write_err,
            "lens_err": {
                "terminal": lens_err_raw[0],
                "comm": lens_err_raw[1],
                "iris": lens_err_raw[2],
                "focus": lens_err_raw[3],
                "zoom": lens_err_raw[4],
                "ois": lens_err_raw[5],
                "fw_compat_raw": lens_err_raw[6:10],
                "comm_retry_cnt": lens_err_raw[10],
            },
            "dw_err_status_hex": [f"0x{dw_err_st_0:016x}", f"0x{dw_err_st_1:016x}"],
            "dw_err_status_decoded": decode_ui_err_bitmask_63(dw_err_st_0, dw_err_st_1),
            "dw_err_disp_status_hex": [f"0x{dw_err_dp_0:016x}", f"0x{dw_err_dp_1:016x}"],
            "dw_err_disp_decoded": decode_ui_err_bitmask_63(dw_err_dp_0, dw_err_dp_1),
            "halt_record": {
                "tag": halt_tag,
                "ms": halt_ms,
                "tid": halt_tid,
                "lr": f"0x{halt_lr:08x}",
                "msgq_5c_last_msg_id": f"0x{halt_subcode:04x}",  # 0x01CC6438 TSK_INITCONT mbx 0x5C last_msg_id (normal 0x1706)
                "subcode": f"0x{halt_subcode:04x}",              # legacy alias (0x01CC6438 mbx 0x5C last_msg_id)
                "last_api_err": last_api_err,
            },
            "recr_mem_chk": {
                "job_mem_handle": f"0x{recr_mem_handle:08x}",
                "pool_slot_tag": recr_pool_tag,
            },
        }

        if forensic_flags:
            fault_latches.update(
                hlog_reentry=plain[0x813],
                trace_cursor=_pad_h1 if forensic_flags["trace_ok"] else None,
                stm_nonempty=plain[0x867] if forensic_flags["stm_ok"] else None,
            )
            fault_latches["halt_record"].update(
                halt_text=halt_tag,
                halt_args=list(struct.unpack_from("<12I", plain, 0x868)),
            )

    reason_names = {1: "BOOT", 2: "CHANGE", 3: "PERIODIC"}
    samp_vas = (
        "0x00000000", "0x00800000", "0x04000000", "0x10000000",
        "0x20000000", "0x40000000", "0x60000000", "0x80000000",
        "0x82000000", "0x86000000", "0xdc000000", "0xfff00000",
    )
    mvfr_ok = bool(flags & (1 << 1))
    ttbr0_ok = bool(flags & (1 << 2))
    cfg_ok = bool(flags & (1 << 8))
    hcg_u8 = list(struct.unpack("<3B", struct.pack("<I", cfg_hcg_u32)[:3]))
    hcg_s8 = [b - 256 if b >= 128 else b for b in hcg_u8]

    return {
        "tick_10ms": tick_10ms,
        "probe_seq": probe_seq,
        "reason": reason_names.get(b_u8[51], str(b_u8[51])),
        "flags": f"0x{flags:08x}",
        "flags_decoded": {
            "cp15_ok": bool(flags & (1 << 0)),
            "mvfr_ok": mvfr_ok,
            "ttbr0_ok": ttbr0_ok,
            "recinfo_ok": bool(flags & (1 << 3)),
            "vid_active": bool(flags & (1 << 4)),
            "imx_shadow_ok": bool(flags & (1 << 5)),
            "guard_ok": bool(flags & (1 << 6)),
            "lnd_ok": bool(flags & (1 << 7)),
            "cfgdata_ok": cfg_ok,
            "v34_ok": bool(flags & (1 << 9)),
            "wifi_ip_ok": bool(flags & (1 << 10)),
            "fault_latch_ok": bool(flags & (1 << 11)),
            "block_i_ok": bool(flags & (1 << 12)),
            "tsens_ok": bool(flags & (1 << 13)),
            "pll12_ok": bool(flags & (1 << 14)),
            "dmex_ok": bool(flags & (1 << 15)),
            "cpu_peak_cal": bool(flags & (1 << 16)),
            "ae_awb_ok": bool(flags & (1 << 17)),
            "wifi_w1": is_v2 and bool(flags & (1 << 28)),
            "pb_stage_v427": is_v2 and (flags & 0x20100000) == 0x20100000,
            "wifi_diag_ok": bool(flags & (1 << 18)),
            "mod_proofs_ok": bool(flags & (1 << 19)),
            "pb_a7r6_ok": bool(flags & (1 << 20)),
            "smp_mfis_ok": bool(flags & (1 << 21)),
            **forensic_flags,
        },
        "probe_format": "HWP2" if is_v2 else ("HWP1_F13" if len(plain) >= 0x8A0 else "HWP1"),
        "cpu": {
            "midr": f"0x{midr:08x}",
            "part_hex": f"0x{(midr >> 4) & 0xFFF:03x}",
            "rev": f"r{(midr >> 20) & 0xF}p{midr & 0xF}",
            "mpidr": f"0x{mpidr:08x}",
            "core_id": mpidr & 3,
            "ctr": f"0x{ctr:08x}",
            "dcache_line_bytes": 4 << ((ctr >> 16) & 0xF),
            "icache_line_bytes": 4 << (ctr & 0xF),
            "clidr": f"0x{clidr:08x}",
            "id_pfr0": f"0x{id_pfr0:08x}",
            "id_pfr1": f"0x{id_pfr1:08x}",
            "id_dfr0": f"0x{id_dfr0:08x}",
            "id_mmfr0": f"0x{id_mmfr0:08x}",
            "id_isar0": f"0x{id_isar0:08x}",
            "sctlr": f"0x{sctlr:08x}",
            "sctlr_bits": {
                "mmu_M": bool(sctlr & 1),
                "align_A": bool(sctlr & 2),
                "dcache_C": bool(sctlr & 4),
                "icache_I": bool(sctlr & (1 << 12)),
            },
            "actlr": f"0x{actlr:08x}",
            "smp_enabled": bool(actlr & (1 << 6)),
            "cpacr": f"0x{cpacr:08x}",
            "ttbr0": f"0x{ttbr0:08x}",
            "ttbr1": f"0x{ttbr1:08x}",
            "ttbcr": f"0x{ttbcr:08x}",
            "lpae_eae": bool(ttbcr & 0x80000000),
            "dacr": f"0x{dacr:08x}",
            "mvfr0": f"0x{mvfr0:08x}",
            "mvfr1": f"0x{mvfr1:08x}",
            "fpexc": f"0x{fpexc:08x}",
            "vfp_d32": mvfr_ok and ((mvfr0 & 0xF) == 2),
            "neon_simd": mvfr_ok and (((mvfr1 >> 8) & 0xF) != 0),
            "tmr7_reload": tmr7_reload,
            "sta_ip": None,
            "sta_gw": None,
        },
        "mmu": {
            "ttbr0_ok": ttbr0_ok,
            "mapped_mib": ttbr0_mapped_mib,
            "supersec_mib": ttbr0_supersec_mib,
            "va_80000000_96m_free": ttbr0_ok and _bitmap_range_all_zero(ttbr0_bitmap, 0x80000000, 96),
            "va_dc000000_32m_free": ttbr0_ok and _bitmap_range_all_zero(ttbr0_bitmap, 0xDC000000, 32),
            "va_db000000_160m_free": ttbr0_ok and _bitmap_range_all_zero(ttbr0_bitmap, 0xDB000000, 160),
            "mapped_ranges": _bitmap_to_ranges(ttbr0_bitmap, 1) if ttbr0_ok else [],
            "free_ranges": _bitmap_to_ranges(ttbr0_bitmap, 0) if ttbr0_ok else [],
            "samples": {va: f"0x{desc:08x}" for va, desc in zip(samp_vas, ttbr0_samp)},
        },
        "exposure": {
            "dotlcd_ss_out": b_u32[0],
            "dotlcd_ss_str": format_dotlcd_ss(b_u32[0]),
            "dotlcd_iso_out": b_u32[1],
            "dotlcd_drange_out": b_u32[2],
            "dotlcd_exp_sts_out": b_u32[3],
            "dotlcd_ccdraw_mode": b_u32[4],
            "dotlcd_remain_cnt": b_u32[5],
            "in_shutter_speed": b_u32[6],
            "reccont_04": f"0x{b_u32[7]:08x}",
            "dotlcd_fnum_out": b_u16[0],
            "bkup_fnum": b_u16[1],
            "in_sens_gain_hi": b_u16[2],
            "last_scr_no": f"0x{b_u16[3]:04x}",
            "in_exposure": b_u8[0],
            "bkup_exposure": b_u8[1],
            "dotlcd_exp_meter": b_u8[2],
            "info_cur_exp_ind": b_u8[3],
            "in_iso": b_u8[4],
            "in_iso_limit": b_u8[5],
            "bkup_iso_auto_no": b_u8[6],
            "in_photometry": b_u8[7],
            "in_shutter_type": b_u8[8],
            "in_shutter_ctrl": b_u8[9],
            "bkup_shutter_type": b_u8[10],
            "bkup_shutter_m": b_u8[11],
            "in_aperture_ring": b_u8[12],
            "in_focus_mode": b_u8[13],
            "focus_mode_name": {
                0: "MF",
                1: "AF-S(广域)", 2: "AF-S(单点)", 3: "AF-S(区)", 4: "AF-S(中心)",
                5: "AF-C(广域)", 6: "AF-C(单点)", 7: "AF-C(区)", 8: "AF-C(中心)", 9: "AF-C(追焦)",
            }.get(b_u8[13], f"CODE({b_u8[13]})"),
            "in_drange": b_u8[14],
            "bkup_drange": b_u8[15],
            "bkup_quality": b_u8[16],
            "quality_name": {
                0: "FINE(仅JPEG)", 1: "NORMAL(仅JPEG)", 2: "FINE+RAW",
                3: "NORMAL+RAW", 4: "纯RAW", 5: "SUPERFINE(仅JPEG)", 6: "SUPERFINE+RAW",
            }.get(b_u8[16], f"CODE({b_u8[16]})"),
            "raw_enabled": b_u8[16] in (2, 3, 4, 6),
            "bkup_ccdraw": b_u8[17],
            "in_ccdraw": b_u8[18],
            "info_raf_quality": b_u8[19],
            "bkup_filmsim": b_u8[20],
            "bkup_drive_still": b_u8[21],
            "bkup_powoff_drive": b_u8[22],
            "bkup_powoff_qual": b_u8[23],
            "info_drive_dial": b_u8[24],
            "info_sp_mode_dial": b_u8[25],
            "info_ae_lock": b_u8[26],
            "af_area": [b_u8[36], b_u8[37], b_u8[38], b_u8[39]],
            "sw_still_movie_bit": b_u8[40],
            "ui_mode": b_u8[41],
            "sys_mode": b_u8[42],
            "mode_dial": b_u8[43],
            "af_status": b_u8[44],
            "sw_row31_movie": b_u8[48],
            "sw_row32_still": b_u8[49],
            "dotlcd_bg_flag": b_u8[50],
            "menu_tbl": f"0x{b_u32[10]:08x}",
            "menu_cur_idx": b_u32[11],
        },
        "lens_ibis": {
            "info_focal_u16": b_u16[4],
            "in_focal_u32": b_u32[8],
            "recinfo_ptr": f"0x{b_u32[9]:08x}",
            "rec_target_pos": b_u32[12],
            "rec_near_pos": b_u32[13],
            "rec_far_pos": b_u32[14],
            "rec_focal_x10": b_u32[15],
            "mf_dist_flag": b_u8[35],
            "bkup_blur_mode": b_u8[27],
            "dotlcd_blur": b_u8[28],
            "in_blur_mode": b_u8[29],
            "in_lens_blur_kind": b_u8[30],
            "in_lens_ois_mode": b_u8[31],
            "in_lens_kind": b_u8[32],
            "info_lens_power": b_u8[33],
            "info_lens_ois_err": b_u8[34],
            "bis_active_prof": b_u8[45],
            "bis_err": b_u8[46],
            "bis_comm_err": b_u8[47],
            "bis_app_mode_u32": struct.unpack_from("<I", bis_app_raw, 0x10)[0],
            "bis_app_pan_flag": bis_app_raw[0x19],
            "bis_app_lens_flag": bis_app_raw[0x1A],
            "lens_sub_s16_9c": struct.unpack_from("<h", lens_sub_raw, 0x1C)[0],
            "lens_sub_u32_a4": struct.unpack_from("<I", lens_sub_raw, 0x24)[0],
        },
        "power_thermal_io": {
            **soc_samples,
            "batt_soc_pct": batt_soc_pct,
            "batt_temp_c": batt_temp_c,
            "batt_temp_dk": batt_temp_dk,
            "batt_vbat_adc": batt_vbat_adc,
            "batt_gauge_valid": bool(batt_gauge_valid),
            "batt_present": bool(batt_present),
            "usbc_pd": bool(usbc_pd),
            "usbc_chg": bool(usbc_chg),
            "usbc_packed": f"0x{usbc_packed:02x}",
            "batt_slot": batt_slot,
            "batt_sts": batt_sts,
            "batt_therm_sts": batt_therm_sts,
            "temp_warn_raw_01cc5da6": temp_warn_raw,
            "recinfo_shake_warn": recinfo_shake_warn,
            "recinfo_af_warn": recinfo_af_warn,
            "usb_mode": usb_mode,
            "usb_link": usb_link,
            "usb_cfg": usb_cfg,
            "card_storing_bits": card_storing_bits,
            "lcd_on": bool(panel_eco_bits & 1),
            "evf_on": bool(panel_eco_bits & 2),
            "studio_eco": bool(panel_eco_bits & 4),
            "sta_conn_flag": sta_conn_flag,
            "wlan_hdl": f"0x{d_u32[48]:08x}",
            "dhcp_abort": d_u32[49],
        },
        "mods_health": {
            "guard": {
                "reject_total": d_u32[0],
                "last_err": d_u32[1],
                "last_lr": f"0x{d_u32[2]:08x}",
                "last_bad": f"0x{d_u32[3]:08x}",
                "min_sp": [f"0x{x:08x}" for x in d_u32[4:8]],
                "max_sp": [f"0x{x:08x}" for x in d_u32[8:12]],
                "hook_cnt": list(d_u32[12:16]),
            },
            "v34_fdet": {
                "enabled": bool(d_u32[16]),
                "init": d_u32[17], "accept": d_u32[18], "prepare": d_u32[19],
                "complete": d_u32[20], "fourth_injects": d_u32[21],
                "scene_cuts": d_u32[22], "lane_switches": d_u32[23],
                "req_id": d_u32[24], "eye_begin": d_u32[25], "eye_end": d_u32[26],
            },
            "lnd_dgo": {
                "armed": d_u32[27], "mode": d_u32[28], "target": d_u32[29], "done": d_u32[30],
                "last_samples": d_u32[31], "map_fail": d_u32[32], "bypass": d_u32[33],
                "swallow": d_u32[34], "resolve": d_u32[35],
                "hcg_lcg": d_u32[36], "hcg_hcg": d_u32[37], "hcg_clamped": d_u32[38],
            },
            "mfis": {"stacks": d_u32[39], "kept": d_u32[40], "rejected": d_u32[41]},
            "burst": {"completed": d_u32[42], "fires": d_u32[43], "aborts": d_u32[44]},
            "ai_director": {
                "apply_cnt": d_u32[45],
                "last_act": d_u32[46] & 0xFF,
                "boost": bool((d_u32[46] >> 8) & 1),
                "armed": bool((d_u32[46] >> 16) & 1),
            },
            "key_queue_ptr": f"0x{d_u32[47]:08x}",
            "v47_eye_fast_skips": d_u32[50],
            "smp_mfis_v425": (
                {
                    "cores_used": d_u32[51] & 0xF,
                    "ghost_bail_pct": (d_u32[51] >> 4) & 0xFF,
                    "wait_ms": round(((d_u32[51] >> 12) & 0xFFF) / 10.0, 1),
                    "jobs_total_mod256": (d_u32[51] >> 24) & 0xFF,
                }
                if (flags & (1 << 21))
                else None
            ),
        },
        "imx461_cfgdata": {
            "shadow_regs": [
                {"reg": f"0x{(w >> 16) & 0xFFFF:04x}", "val": f"0x{w & 0xFFFF:04x}"}
                for w in imx_regs_raw
            ],
            "hcg_active": hcg_flags_u32 & 0xFF,
            "hcg_prev": (hcg_flags_u32 >> 8) & 0xFF,
            "flag_11f": (hcg_flags_u32 >> 16) & 0xFF,
            "flag_156": (hcg_flags_u32 >> 24) & 0xFF,
            "cfgdata_ptr": f"0x{cfgdata_ptr:08x}",
            "cfg_lcd_slots_be": [f"0x{x:08x}" for x in cfg_lcd_be],
            "lcd60_active": cfg_ok and cfg_lcd_be[0] == 0x000DBBA0 and cfg_lcd_be[2] == 0x000DBBA0,
            "cfg_hcg_eeprom_u8": hcg_u8 if cfg_ok else None,
            "cfg_hcg_eeprom_s8": hcg_s8 if cfg_ok else None,  # legacy alias (prefer cfg_hcg_eeprom_u8)
            "cfg_ac_thresh_u16": b_u16[5],
            "lcdc1_safe": {
                "layer_en": f"0x{lcdc1_layer_en:08x}",
                "osd_lo": f"0x{lcdc1_osd_lo:08x}",
                "vid_hi": f"0x{lcdc1_vid_hi:08x}",
                "vid_lo": f"0x{lcdc1_vid_lo:08x}",
            },
        },
        "fault_latches": fault_latches,
        "block_i": _decode_hw_probe_block_i(plain, 0x8A0, flags) if len(plain) >= 0xFF0 else None,
        "raw_hex": {
            "lens_head_0x01a3c1b0": lens_head_raw.hex(),
            "lens_sub_0x01a3c230": lens_sub_raw.hex(),
            "bis_app_0x0338039c": bis_app_raw.hex(),
            "imx_drv_0x0337a5e0": imx_drv_raw.hex(),
            "batt_ctrl_0x01c5f0e0": batt_ctrl_raw.hex(),
            "input_exp_0x01c97ee0": input_exp_raw.hex(),
            "dotlcd_out_0x01c74110": dotlcd_out_raw.hex(),
            "ttbr0_l1_bitmap": ttbr0_bitmap.hex(),
        },
    }


class IpRateLimiter:
    """In-process per-IP auth failure guard + Fail2Ban journald alert emitter."""

    def __init__(self, max_failures: int = 8, window_sec: float = 300.0,
                 ban_sec: float = 600.0, max_tracked_ips: int = 2048) -> None:
        self._max_failures = max_failures
        self._window_sec = window_sec
        self._ban_sec = ban_sec
        self._max_tracked = max_tracked_ips
        self._lock = threading.Lock()
        self._fails: OrderedDict[str, deque[float]] = OrderedDict()
        self._banned_until: dict[str, float] = {}

    def is_banned(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._banned_until.get(ip)
            if until is None:
                return False
            if now < until:
                return True
            self._banned_until.pop(ip, None)
            return False

    def record_failure(self, ip: str, proto: str, reason: str) -> bool:
        now = time.monotonic()
        newly_banned = False
        with self._lock:
            dq = self._fails.get(ip)
            if dq is None:
                if len(self._fails) >= self._max_tracked:
                    old_ip, _ = self._fails.popitem(last=False)
                    self._banned_until.pop(old_ip, None)
                dq = deque()
                self._fails[ip] = dq
            else:
                self._fails.move_to_end(ip)
            while dq and (now - dq[0]) > self._window_sec:
                dq.popleft()
            dq.append(now)
            if len(dq) >= self._max_failures:
                self._banned_until[ip] = now + self._ban_sec
                dq.clear()
                newly_banned = True
        print(f"[SECURITY] AUTH_FAIL ip={ip} proto={proto} reason={reason}", flush=True)
        if newly_banned:
            print(f"[SECURITY] TEMP_BAN ip={ip} proto={proto} sec={int(self._ban_sec)}", flush=True)
        return newly_banned


class HubState:
    def __init__(self, releases_dir: Path, logs_dir: Path, device_secret: bytes,
                 web_token: str, max_failures: int = 8, ai_brain=None) -> None:
        self.releases_dir = releases_dir
        self.logs_dir = logs_dir
        self.device_secret = device_secret
        self.web_token = web_token
        self.ai_brain = ai_brain
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._log_write_lock = threading.Lock()
        self.limiter = IpRateLimiter(max_failures=max_failures)
        self._seen_knocks: OrderedDict[bytes, float] = OrderedDict()
        self.last_camera: dict | None = None
        self.last_bis_snap: dict | None = None
        self.last_hil_result = self.last_hil_ack = None
        self._hil_counter = logs_dir / "hil" / "last_id"
        self._hil_id = int(self._hil_counter.read_text()) if self._hil_counter.exists() else 0
        self.last_diag_ext: dict | None = None
        self.last_hw_probe: dict | None = None
        self.last_hw_probe_mono: float = 0.0
        self.last_self_check: dict | None = None
        self._last_bis_raw: dict[str, bytes] | None = None
        self.last_seen_utc: str | None = None
        self.last_peer: str | None = None
        self.pending: dict | None = None
        self.last_saved_dlog_seq: int = -1
        self.rejected_auth_count: int = 0
        self.history: list[dict] = []

    def check_and_mark_knock(self, client_nonce: bytes) -> bool:
        with self.lock:
            if client_nonce in self._seen_knocks:
                return False
            self._seen_knocks[client_nonce] = time.monotonic()
            while len(self._seen_knocks) > MAX_SEEN_KNOCKS:
                self._seen_knocks.popitem(last=False)
            return True

    def record_auth_failure(self, ip: str, proto: str, reason: str) -> None:
        with self.lock:
            self.rejected_auth_count += 1
        self.limiter.record_failure(ip, proto, reason)

    def list_releases(self) -> list[dict]:
        out = []
        if not self.releases_dir.is_dir():
            return out
        def _ver_key(p: Path):
            clean = p.name.lstrip("vV").split("_", 1)[0].split("-", 1)[0]
            nums = tuple(int(x) for x in clean.split(".") if x.isdigit())
            return (nums, p.name)
        for d in sorted(self.releases_dir.iterdir(), key=_ver_key, reverse=True):
            if not d.is_dir():
                continue
            bp = d / "ota_bundle.json"
            if bp.is_file():
                try:
                    meta = json.loads(bp.read_text(encoding="utf-8"))
                    if meta.get("protocol_version") != GXO1_PROTO_VER:
                        continue
                    meta["id"] = d.name
                    out.append(meta)
                except Exception:
                    pass
        return out

    def record_event(self, kind: str, detail: str) -> None:
        with self.lock:
            self.history.insert(0, {
                "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "kind": kind,
                "detail": detail,
            })
            self.history = self.history[:50]

    def _prune_old_logs(self) -> None:
        try:
            files = sorted(
                [p for p in self.logs_dir.iterdir() if p.is_file()],
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in files[MAX_LOG_FILES:]:
                old.unlink(missing_ok=True)
        except OSError:
            pass

    def save_camera_log(self, peer: str, hello: dict, sdlog_bytes: bytes,
                        bis_snap: dict | None = None, diag_ext: dict | None = None,
                        hw_probe: dict | None = None, hil_result: dict | None = None) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")[:21]
        stem = f"gfx100s_{ts}"
        json_p = self.logs_dir / f"{stem}.json"
        rec = {
            "received_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "peer": peer,
            "hello": hello,
            "bis_snap": bis_snap,
            "diag_ext": diag_ext,
            "hw_probe": hw_probe,
            "hil_result": hil_result,
            "sdlog_size": len(sdlog_bytes),
            "sdlog_text": sdlog_bytes.decode("utf-8", errors="replace"),
        }
        json_text = json.dumps(rec, indent=2, ensure_ascii=False) + "\n"
        latest_text = (
            json.dumps({"received_utc": rec["received_utc"], "peer": peer, "hw_probe": hw_probe},
                       indent=2, ensure_ascii=False) + "\n"
            if hw_probe is not None else None
        )
        with self._log_write_lock:
            json_p.write_text(json_text, encoding="utf-8")
            if latest_text is not None:
                latest_p = self.logs_dir / "hw_probe_latest.json"
                tmp_p = self.logs_dir / f"hw_probe_latest.json.tmp.{threading.get_ident()}"
                tmp_p.write_text(latest_text, encoding="utf-8")
                os.replace(tmp_p, latest_p)
            if sdlog_bytes:
                (self.logs_dir / f"{stem}.log").write_bytes(sdlog_bytes)
            self._prune_old_logs()
        return json_p.name

    def queue_hil(self, req: dict) -> dict:
        with self.lock:
            job = {key: req.get(key, 0) for key in HIL_FIELDS}
            # 32-bit serial arithmetic shared with the camera. Zero is reserved.
            next_id = (self._hil_id + 1) & 0xffffffff or 1
            job.update(action="hil_test", test_id=req.get("test_id", next_id))
            encode_hil_request(job)
            delta = (job["test_id"] - self._hil_id) & 0xffffffff
            if self._hil_id and not 0 < delta < 0x80000000:
                raise ValueError("stale HIL id")
            self._hil_counter.parent.mkdir(exist_ok=True)
            tmp = self._hil_counter.with_suffix(".tmp")
            tmp.write_text(str(job["test_id"]))
            os.replace(tmp, self._hil_counter)
            self._hil_id = job["test_id"]
            self.pending = job
            return dict(job)

    def pop_pending(self) -> dict | None:
        with self.lock:
            return dict(self.pending) if self.pending else None

    def clear_pending(self) -> None:
        with self.lock:
            self.pending = None


def handle_gxo1_client(conn: socket.socket, addr: tuple[str, int], hub: HubState) -> None:
    ip = addr[0]
    peer = f"{ip}:{addr[1]}"
    if hub.limiter.is_banned(ip):
        conn.close()
        return

    authed = False
    try:
        # P4-1: Eliminate Nagle/delayed-ACK stalls on small GXO1 ACK/DECISION frames!
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    conn.settimeout(4.0)  # Strict pre-auth timeout; server stays 100% SILENT!
    try:
        # 0A. Stealth Knock (32 bytes = client_nonce[16] || knock_mac[16])
        try:
            knock = recv_exact(conn, GXO1_KNOCK_LEN)
        except (EOFError, OSError):
            hub.record_auth_failure(ip, "gxo1", "knock_incomplete")
            return
        client_nonce = knock[:GXO1_NONCE_LEN]
        knock_mac = knock[GXO1_NONCE_LEN:]
        exp_knock = hmac_tag16(hub.device_secret, b"GXO1v3-KNK", client_nonce)
        if not hmac.compare_digest(knock_mac, exp_knock):
            hub.record_auth_failure(ip, "gxo1", "knock_bad_mac")
            return
        if not hub.check_and_mark_knock(client_nonce):
            hub.record_auth_failure(ip, "gxo1", "knock_replay")
            return

        # 0B. Send signed Server Challenge (32 bytes) & derive independent ephemeral session keys
        server_nonce = os.urandom(GXO1_NONCE_LEN)
        chal_mac = hmac_tag16(hub.device_secret, b"GXO1v3-CHL", client_nonce, server_nonce)
        conn.sendall(server_nonce + chal_mac)

        k_enc = hmac_sha256(hub.device_secret, b"GXO1v3-ENC", server_nonce, client_nonce)
        k_mac = hmac_sha256(hub.device_secret, b"GXO1v3-MAC", server_nonce, client_nonce)

        # 1. Receive & verify encrypted HELLO (bound to fresh server_nonce!)
        conn.settimeout(8.0)
        try:
            cmd, flags, seq, total_len, payload = recv_frame(conn)
            if cmd != GXO1_CMD_HELLO:
                raise PermissionError("expected HELLO")
            hello = verify_decrypt_decode_hello(payload, k_enc, k_mac, client_nonce)
        except (PermissionError, ValueError) as exc:
            hub.record_auth_failure(ip, "gxo1", f"hello_fail:{type(exc).__name__}")
            return
        except (EOFError, OSError) as exc:
            # Stealth knock HMAC already authenticated the camera; transient Wi-Fi/VPN drops
            # must NOT trigger [SECURITY] AUTH_FAIL / fail2ban on our own camera IP!
            print(f"[NET] hello_io_fail ip={ip} reason={type(exc).__name__}", flush=True)
            return

        authed = True
        conn.settimeout(25.0)

        # 2. Receive optional BIS_SNAP + DIAG_EXT + encrypted SDLOG + optional encrypted AI_FRAME
        sdlog = bytearray()
        sdlog_sha = hashlib.sha256()
        bis_snap: dict | None = None
        diag_ext: dict | None = None
        hw_probe: dict | None = None
        hil_result = hil_ack = None
        bis_changed = False
        while True:
            cmd, flags, seq, total_len, chunk = recv_frame(conn)
            if cmd == GXO1_CMD_PUSH_BIS:
                with hub.lock:
                    prev_raw = hub._last_bis_raw
                bis_snap, new_raw = verify_decrypt_decode_bis_snap(chunk, k_enc, k_mac, prev_raw)
                if prev_raw is None or any(bis_snap["diffs"].values()):
                    bis_changed = True
                with hub.lock:
                    hub._last_bis_raw = new_raw
                    hub.last_bis_snap = {k: v for k, v in bis_snap.items() if k != "raw_hex"}
            elif cmd == GXO1_CMD_PUSH_DIAG_EXT:
                diag_ext = verify_decrypt_decode_diag_ext(chunk, k_enc, k_mac)
                sc_info = diag_ext.get("self_check")
                with hub.lock:
                    hub.last_diag_ext = diag_ext
                    if sc_info is not None:
                        hub.last_self_check = sc_info
                if sc_info and sc_info.get("anomalies_u32", 0) != 0:
                    active_names = ",".join(sc_info.get("active") or [])
                    msg = f"peer={peer} mask={sc_info['anomalies_mask']} active=[{active_names}] counts={sc_info['counts']}"
                    print(f"[SELF-CHECK ANOMALY] {msg}", flush=True)
                    hub.record_event("SELF_CHECK_ANOMALY", msg)
            elif cmd == GXO1_CMD_PUSH_HW_PROBE:
                hw_probe = verify_decrypt_decode_hw_probe(chunk, k_enc, k_mac)
                with hub.lock:
                    hub.last_hw_probe = {k: v for k, v in hw_probe.items() if k != "raw_hex"}
                    hub.last_hw_probe_mono = time.monotonic()
            elif cmd == GXO1_CMD_PUSH_HIL_RES:
                if hil_result is not None or total_len != 80:
                    raise ValueError("unexpected HIL result")
                hil_result = verify_decrypt_decode_hil_result(chunk, k_enc, k_mac)
                hil_ack = hmac_tag16(k_mac, b"HACK", chunk[64:])
            elif cmd == GXO1_CMD_PUSH_SDLOG:
                if seq != len(sdlog) or (len(sdlog) + len(chunk)) > MAX_SDLOG_BYTES:
                    raise ValueError("sdlog offset or size limit exceeded")
                plain_chunk = ctr_xor(k_enc, GXO1_STREAM_SDLOG, seq, chunk)
                sdlog.extend(plain_chunk)
                sdlog_sha.update(plain_chunk)
            elif cmd == GXO1_CMD_SDLOG_END:
                if len(chunk) != GXO1_MAC_LEN:
                    raise PermissionError("missing SDLOG_END MAC")
                exp_sd_mac = hmac_tag16(
                    k_mac, b"SDLG", struct.pack("<I", len(sdlog)), sdlog_sha.digest()
                )
                if not hmac.compare_digest(chunk, exp_sd_mac):
                    raise PermissionError("SDLOG_END MAC mismatch")
                break
            else:
                raise ValueError(f"unexpected cmd {cmd}")

        _merge_wifi_sdlog(hello.get("wifi_log"), sdlog)

        # 2B. Check if camera immediately follows SDLOG_END with an encrypted AI_FRAME stream!
        #     Camera signals this cleanly in diag_ext.ai.req_pending != 0 (or non-blocking peek!).
        #     Block 4: wire flags = (req_kind & 0x0F) | ((req_id & 0x0FFF) << 4); keep raw wire flags in AIFR MAC!
        ai_wire_flags = 0
        ai_req_kind = 0
        ai_req_id = 0
        ai_jpeg = bytearray()
        if diag_ext and diag_ext.get("ai", {}).get("req_pending", 0) != 0:
            if hil_result:
                raise ValueError("mixed AI and HIL streams")
            # Read AI_FRAME chunks until AI_END (or short timeout if camera grab failed)
            ai_sha = hashlib.sha256()
            conn.settimeout(4.0)
            try:
                while True:
                    cmd, flags, seq, total_len, chunk = recv_frame(conn)
                    if cmd == GXO1_CMD_AI_FRAME:
                        if seq != len(ai_jpeg) or (len(ai_jpeg) + len(chunk)) > MAX_AI_FRAME_BYTES:
                            raise ValueError("ai_frame offset or size limit exceeded")
                        plain_j = ctr_xor(k_enc, GXO1_STREAM_AI_FRAME, seq, chunk)
                        ai_jpeg.extend(plain_j)
                        ai_sha.update(plain_j)
                        ai_wire_flags = flags
                    elif cmd == GXO1_CMD_AI_END:
                        if len(chunk) != GXO1_MAC_LEN:
                            raise PermissionError("missing AI_END MAC")
                        ai_wire_flags = flags
                        exp_ai_mac = hmac_tag16(
                            k_mac, b"AIFR", struct.pack("<II", ai_wire_flags, len(ai_jpeg)), ai_sha.digest()
                        )
                        if not hmac.compare_digest(chunk, exp_ai_mac):
                            raise PermissionError("AI_END MAC mismatch")
                        ai_req_kind = ai_wire_flags & 0x0F
                        ai_req_id = (ai_wire_flags >> 4) & 0x0FFF
                        break
                    else:
                        raise ValueError(f"unexpected cmd during AI_FRAME: {cmd}")
            except socket.timeout:
                # Camera armed req_pending before grab failed (e.g. NO_VIDEO); continue gracefully to DECISION!
                ai_wire_flags = 0
                ai_req_kind = 0
                ai_req_id = 0
                ai_jpeg.clear()
            finally:
                conn.settimeout(25.0)

        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        cur_dlog_seq = hello.get("dlog_write_seq", 0)
        with hub.lock:
            hub.last_camera = hello
            hub.last_seen_utc = now_utc
            hub.last_peer = peer
            dlog_changed = (cur_dlog_seq != hub.last_saved_dlog_seq)

        need_save_log = bool(
            sdlog or bis_changed or hello.get("crash")
            or dlog_changed or ai_req_kind or hw_probe or hil_result
        )

        def _flush_camera_log() -> None:
            if not need_save_log:
                return
            with hub.lock:
                hub.last_saved_dlog_seq = cur_dlog_seq
            log_file = hub.save_camera_log(
                peer, hello, bytes(sdlog), bis_snap=bis_snap, diag_ext=diag_ext, hw_probe=hw_probe, hil_result=hil_result
            )
            extra = ""
            if bis_snap:
                dcnt = sum(len(v) for v in bis_snap["diffs"].values())
                extra = f" [BIS en={bis_snap['bis_enabled']} st={bis_snap['bis_state_u16']} Δ={dcnt}]"
            if diag_ext:
                v = diag_ext["video"]
                extra += f" [VID {v['vid_w']}x{v['vid_h']}@{v['vid_lo']} hi={v['vid_hi']}]"
            if hw_probe:
                extra += (
                    f" [PROBE#{hw_probe['probe_seq']}:{hw_probe['reason']} "
                    f"MMU={hw_probe['mmu']['mapped_mib']}MiB LCD60={hw_probe['imx461_cfgdata']['lcd60_active']}]"
                )
                bi = hw_probe.get("block_i") or {}
                pbp = (bi.get("perf_v420_v421") or {}).get("pb_a7r6_profiler")
                if pbp and pbp.get("trace_count_mod256", 0) > 0:
                    extra += (
                        f" [PB#{pbp['trace_count_mod256']} {pbp['last_file_type']} "
                        f"tot={pbp['last_total_ms']}ms io={pbp['last_io_ms']}ms "
                        f"jdec={pbp['last_jdec_ms']}ms/d{pbp['last_jdec_div']} "
                        f"A2={pbp['arena_a2_hits']} B={pbp['arena_b_hits']} "
                        f"PF={pbp['prefetch_hits']} NC={pbp['sdhci_nc_skips']}]"
                    )
                smp = (hw_probe.get("mods_health") or {}).get("smp_mfis_v425")
                if smp and smp.get("cores_used", 0) > 0:
                    extra += (
                        f" [SMP {smp['cores_used']}c wait={smp['wait_ms']}ms "
                        f"ghost={smp['ghost_bail_pct']}% jobs={smp['jobs_total_mod256']}]"
                    )
            hub.record_event(
                "LOG",
                f"{peer} {hello['build_tag']} Slot {hello['active_slot']} Gen {hello['generation']}{extra} -> {log_file}",
            )

        # Block 4 + P4-2: NEVER silently drop an AI frame behind a pending OTA, AND move
        # hub.save_camera_log() off the urgent ai_req_kind != 0 critical path (runs after HUD_OVERLAY ACK)!
        if ai_req_kind != 0 and len(ai_jpeg) > 0 and hub.ai_brain is not None:
            try:
                if hw_probe is not None:
                    live_probe = hw_probe
                else:
                    with hub.lock:
                        probe_age = time.monotonic() - getattr(hub, "last_hw_probe_mono", 0.0)
                        live_probe = hub.last_hw_probe if (hub.last_hw_probe is not None and probe_age <= 15.0) else None
                ai_res = hub.ai_brain.analyze_and_render(
                    ai_req_kind, bytes(ai_jpeg), diag_ext, hw_probe=live_probe
                )
                wire_ovl = ai_res["wire_bytes"]
                scene_id = ai_res["scene_id"]
                rec = ai_res["record"]
                # Echo wire req_id + req_kind in Gxo1HudOtaMeta.reserved (0 wire size growth!)
                meta_reserved = (ai_req_id & 0x0FFF) | ((ai_req_kind & 0x0F) << 16)
                meta_body = (
                    struct.pack("<II", len(wire_ovl), crc32_u32(wire_ovl))
                    + sha256_bytes(wire_ovl)
                    + struct.pack("<II", scene_id, meta_reserved)
                )
                send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_HUD_OVERLAY, meta_body)
                rcmd, rflags, _, _, _ = recv_frame(conn)
                if rcmd != GXO1_CMD_ACK:
                    hub.record_event("AI_HUD_ERR", f"rejected meta: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
                    return
                for off in range(0, len(wire_ovl), GXO1_MAX_CHUNK):
                    ct = ctr_xor(k_enc, GXO1_STREAM_HUD_OVERLAY, off, wire_ovl[off:off + GXO1_MAX_CHUNK])
                    send_frame(conn, GXO1_CMD_DATA_CHUNK, 0, off, len(wire_ovl), ct)
                rcmd, rflags, _, _, _ = recv_frame(conn)
                if rcmd == GXO1_CMD_ACK:
                    guide_cnt = int(rec.get("guide_count", 0) or 0)
                    hub.record_event(
                        "AI_HUD_OK",
                        f"{rec['req_name']}#r{ai_req_id} [{rec['badge']}] {rec['line1']} "
                        f"({rec['latency_ms']}ms, {len(wire_ovl)}B, guides={guide_cnt})",
                    )
                else:
                    hub.record_event("AI_HUD_ERR", f"decode failed: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
            finally:
                _flush_camera_log()
            return

        _flush_camera_log()

        if hil_result:
            with hub.lock:
                hub.last_hil_result = hil_result
            hub.record_event("HIL_RES", f"id={hil_result['test_id']} status={hil_result['status']}")
            # Only acknowledge after the signed upload and SDLOG sequence have been saved.
            send_frame(conn, GXO1_CMD_ACK, GXO1_CMD_PUSH_HIL_RES,
                       hil_result["test_id"], len(hil_ack), hil_ack)

        pending = hub.pop_pending()
        if not pending:
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_IDLE)
            return

        action = pending["action"]
        if action == "hil_test":
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_HIL_TEST, encode_hil_request(pending))
            cmd, flags, seq, status, body = recv_frame(conn)
            if ((cmd, flags, seq) != (GXO1_CMD_ACK, GXO1_ACT_HIL_TEST, pending["test_id"])
                    or body or status > 9):
                raise ValueError("invalid HIL ACK")
            with hub.lock:
                hub.last_hil_ack = dict(test_id=seq, status=status)
                if hub.pending == pending:
                    hub.pending = None
            hub.record_event("HIL_ACK", f"id={seq} status={status}")
            return
        if action == "clear_sdlog":
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_CLEAR_SDLOG)
            rcmd, _, _, _, _ = recv_frame(conn)
            if rcmd == GXO1_CMD_ACK:
                hub.clear_pending()
                hub.record_event("CLEAR_SDLOG", f"Cleared SD log on {peer}")
            return

        rel_dir = (hub.releases_dir / pending["release"]).resolve()
        if rel_dir.parent != hub.releases_dir.resolve():
            hub.clear_pending()
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_IDLE)
            return
        bundle = json.loads((rel_dir / "ota_bundle.json").read_text(encoding="utf-8"))

        if action == "hotswap":
            target_idx = 1 if hello["active_slot_idx"] == 0 else 0
            slot_key = "slot_b" if target_idx == 1 else "slot_a"
            slot_bytes = (rel_dir / bundle[slot_key]["file"]).read_bytes()
            disp_bytes = (rel_dir / bundle[slot_key]["dispatch_file"]).read_bytes()
            body = (
                struct.pack("<4I", target_idx, len(slot_bytes), crc32_u32(slot_bytes), crc32_u32(disp_bytes))
                + sha256_bytes(slot_bytes)
                + struct.pack("<4I", 0, 0, 0, 0)
                + disp_bytes
            )
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_HOTSWAP, body)
            rcmd, rflags, _, _, _ = recv_frame(conn)
            if rcmd != GXO1_CMD_ACK:
                hub.record_event("HOTSWAP_ERR", f"rejected meta: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
                return
            for off in range(0, len(slot_bytes), GXO1_MAX_CHUNK):
                ct = ctr_xor(k_enc, GXO1_STREAM_DATA_PRIMARY, off, slot_bytes[off:off + GXO1_MAX_CHUNK])
                send_frame(conn, GXO1_CMD_DATA_CHUNK, 0, off, len(slot_bytes), ct)
            rcmd, rflags, _, _, _ = recv_frame(conn)
            if rcmd == GXO1_CMD_ACK:
                hub.clear_pending()
                hub.record_event("HOTSWAP_OK", f"{pending['release']} -> Slot {'B' if target_idx == 1 else 'A'} ({len(slot_bytes):,} B)")
            else:
                hub.record_event("HOTSWAP_ERR", f"commit failed: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
            return

        if action == "sd_ota":
            ffboot = (rel_dir / bundle["ffboot"]["file"]).read_bytes()
            ffinit = (rel_dir / bundle["ffinit"]["file"]).read_bytes()
            body = (
                struct.pack("<4I", len(ffboot), crc32_u32(ffboot), len(ffinit), crc32_u32(ffinit))
                + sha256_bytes(ffboot)
                + sha256_bytes(ffinit)
            )
            send_encrypted_decision(conn, k_enc, k_mac, GXO1_ACT_SD_OTA, body)
            rcmd, rflags, _, _, _ = recv_frame(conn)
            if rcmd != GXO1_CMD_ACK:
                hub.record_event("SD_OTA_ERR", f"rejected meta: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
                return
            for off in range(0, len(ffboot), GXO1_MAX_CHUNK):
                ct = ctr_xor(k_enc, GXO1_STREAM_DATA_PRIMARY, off, ffboot[off:off + GXO1_MAX_CHUNK])
                send_frame(conn, GXO1_CMD_DATA_CHUNK, 0, off, len(ffboot), ct)
            rcmd, rflags, _, _, _ = recv_frame(conn)
            if rcmd != GXO1_CMD_ACK:
                hub.record_event("SD_OTA_ERR", f"ffboot verify failed: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
                return
            for off in range(0, len(ffinit), GXO1_MAX_CHUNK):
                ct = ctr_xor(k_enc, GXO1_STREAM_DATA_FFINIT, off, ffinit[off:off + GXO1_MAX_CHUNK])
                send_frame(conn, GXO1_CMD_DATA_CHUNK, 1, off, len(ffinit), ct)
            rcmd, rflags, _, _, _ = recv_frame(conn)
            if rcmd == GXO1_CMD_ACK:
                hub.clear_pending()
                hub.record_event("SD_OTA_OK", f"{pending['release']} committed ffboot ({len(ffboot):,} B) + ffinit ({len(ffinit):,} B)")
            else:
                hub.record_event("SD_OTA_ERR", f"ffinit/commit failed: err={GXO1_ERR_NAMES.get(rflags, rflags)}")
            return

    except Exception as exc:
        if authed:
            hub.record_event("SESSION_ERR", f"{peer}: {type(exc).__name__}")
    finally:
        try:
            conn.close()
        except OSError:
            pass


class Gxo1TcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], hub: HubState) -> None:
        self.hub = hub
        self._sem = threading.BoundedSemaphore(MAX_CONCURRENT_GXO1)
        super().__init__(server_address, _Gxo1RequestHandler)

    def process_request(self, request, client_address) -> None:
        if self.hub.limiter.is_banned(client_address[0]) or not self._sem.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()


class _Gxo1RequestHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        handle_gxo1_client(self.request, self.client_address, self.server.hub)


def make_http_handler(hub: HubState, use_tls: bool = True):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = ""
        sys_version = ""

        def version_string(self) -> str:
            return ""

        def log_message(self, fmt: str, *args) -> None:
            return

        def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
            self._send_json({"error": "bad_request"}, code if 400 <= code < 600 else 400)

        def _send_sec_headers(self) -> None:
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            )

        def _send_json(self, obj: dict, code: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")
            self.send_response(code)
            self._send_sec_headers()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _is_authed(self, parsed: urllib.parse.ParseResult) -> bool:
            if not hub.web_token:
                return True
            hdr_tok = self.headers.get("X-OTA-Token", "")
            if hdr_tok and hmac.compare_digest(hdr_tok, hub.web_token):
                return True
            cookie_raw = self.headers.get("Cookie", "")
            if cookie_raw:
                c = http.cookies.SimpleCookie()
                try:
                    c.load(cookie_raw)
                except http.cookies.CookieError:
                    return False
                if "gfx_ota_tok" in c and hmac.compare_digest(c["gfx_ota_tok"].value, hub.web_token):
                    return True
            qs = urllib.parse.parse_qs(parsed.query)
            qtok = qs.get("token", [""])[0]
            if qtok and hmac.compare_digest(qtok, hub.web_token):
                return True
            return False

        def do_GET(self) -> None:
            ip = self.client_address[0]
            if hub.limiter.is_banned(ip):
                self._send_json({"error": "too_many_requests"}, 429)
                return
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            qtok = qs.get("token", [""])[0]
            if hub.web_token and qtok and hmac.compare_digest(qtok, hub.web_token):
                self.send_response(302)
                self._send_sec_headers()
                sec_attr = "; Secure" if use_tls else ""
                self.send_header(
                    "Set-Cookie",
                    f"gfx_ota_tok={hub.web_token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax{sec_attr}",
                )
                self.send_header("Location", parsed.path or "/")
                self.end_headers()
                return
            if not self._is_authed(parsed):
                hub.record_auth_failure(ip, "https", f"unauth_get:{parsed.path[:32]}")
                self._send_json({"error": "unauthorized"}, 401)
                return

            path = parsed.path
            if path == "/api/status":
                with hub.lock:
                    snap = {
                        "last_camera": hub.last_camera,
                        "last_bis_snap": hub.last_bis_snap,
                        "last_diag_ext": hub.last_diag_ext,
                        "last_hil_result": hub.last_hil_result,
                        "last_hil_ack": hub.last_hil_ack,
                        "last_hw_probe": hub.last_hw_probe,
                        "self_check": hub.last_self_check,
                        "ai_recent": list(hub.ai_brain.recent[:10]) if hub.ai_brain else [],
                        "last_seen_utc": hub.last_seen_utc,
                        "last_peer": hub.last_peer,
                        "pending": hub.pending,
                        "rejected_auth_count": hub.rejected_auth_count,
                        "history": list(hub.history),
                        "releases": hub.list_releases(),
                    }
                self._send_json(snap)
                return
            if path == "/api/ai_logs":
                files = []
                if hub.ai_brain and hub.ai_brain.ai_logs_dir.is_dir():
                    files = sorted([p.name for p in hub.ai_brain.ai_logs_dir.iterdir() if p.is_file()], reverse=True)
                self._send_json({"files": files[:60]})
                return
            if path.startswith("/api/ai_logs/") and hub.ai_brain:
                name = urllib.parse.unquote(path[len("/api/ai_logs/"):])
                if name and ".." not in name and "/" not in name and "\\" not in name:
                    target = (hub.ai_brain.ai_logs_dir / name).resolve()
                    if target.is_file() and target.parent == hub.ai_brain.ai_logs_dir.resolve():
                        data = target.read_bytes()
                        ctype = "application/json; charset=utf-8" if name.endswith(".json") else (
                            "image/png" if name.endswith(".png") else (
                                "image/jpeg" if name.endswith(".jpg") else "application/octet-stream"
                            )
                        )
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", ctype)
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self._send_json({"error": "not_found"}, 404)
                return
            if path == "/api/logs":
                files = sorted([p.name for p in hub.logs_dir.iterdir() if p.is_file()], reverse=True)
                self._send_json({"files": files})
                return
            if path.startswith("/api/logs/"):
                name = urllib.parse.unquote(path[len("/api/logs/"):])
                if name and ".." not in name and "/" not in name and "\\" not in name:
                    target = (hub.logs_dir / name).resolve()
                    if target.is_file() and target.parent == hub.logs_dir.resolve():
                        data = target.read_bytes()
                        self.send_response(200)
                        self._send_sec_headers()
                        self.send_header("Content-Type", "text/plain; charset=utf-8")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                self._send_json({"error": "not_found"}, 404)
                return
            self._send_json({"error": "not_found"}, 404)

        def do_POST(self) -> None:
            ip = self.client_address[0]
            if hub.limiter.is_banned(ip):
                self._send_json({"error": "too_many_requests"}, 429)
                return
            parsed = urllib.parse.urlparse(self.path)
            if not self._is_authed(parsed):
                hub.record_auth_failure(ip, "https", f"unauth_post:{parsed.path[:32]}")
                self._send_json({"error": "unauthorized"}, 401)
                return
            try:
                clen = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json({"error": "invalid_length"}, 400)
                return
            if clen < 0 or clen > MAX_POST_BODY:
                self._send_json({"error": "payload_too_large"}, 413)
                return
            body = self.rfile.read(clen) if clen > 0 else b"{}"
            if parsed.path == "/api/queue":
                try:
                    req = json.loads(body.decode("utf-8"))
                except Exception:
                    self._send_json({"error": "invalid_json"}, 400)
                    return
                if not isinstance(req, dict):
                    self._send_json({"error": "invalid_request"}, 400)
                    return
                action = req.get("action", "")
                if action == "hil_test":
                    try:
                        job = hub.queue_hil(req)
                    except ValueError:
                        self._send_json({"error": "invalid_hil_request"}, 400)
                        return
                    hub.record_event("QUEUE", f"HIL id={job['test_id']} op={job['op']}")
                    self._send_json({"ok": True, "pending": job})
                    return
                release = req.get("release", "")
                if action == "cancel":
                    hub.clear_pending()
                    self._send_json({"ok": True, "pending": None})
                    return
                if action in ("hotswap", "sd_ota"):
                    if not isinstance(release, str) or "/" in release or ".." in release or not release:
                        self._send_json({"error": "invalid_release"}, 400)
                        return
                    rel_dir = (hub.releases_dir / release).resolve()
                    bp = rel_dir / "ota_bundle.json"
                    if rel_dir.parent != hub.releases_dir.resolve() or not bp.is_file():
                        self._send_json({"error": "release_not_found"}, 404)
                        return
                    meta = json.loads(bp.read_text(encoding="utf-8"))
                    if meta.get("protocol_version") != GXO1_PROTO_VER:
                        self._send_json({"error": "incompatible_bundle_version"}, 400)
                        return
                    with hub.lock:
                        hub.pending = {"action": action, "release": release}
                    hub.record_event("QUEUE", f"Queued {action} -> {release}")
                    self._send_json({"ok": True, "pending": hub.pending})
                    return
                if action == "clear_sdlog":
                    with hub.lock:
                        hub.pending = {"action": "clear_sdlog", "release": ""}
                    self._send_json({"ok": True, "pending": hub.pending})
                    return
                self._send_json({"error": "invalid_action"}, 400)
                return
            self._send_json({"error": "not_found"}, 404)

    return Handler


class TLSThreadingHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler_cls,
                 ssl_ctx: ssl.SSLContext | None, hub: HubState) -> None:
        self._ssl_ctx = ssl_ctx
        self._hub = hub
        self._sem = threading.BoundedSemaphore(MAX_CONCURRENT_WEB)
        super().__init__(server_address, handler_cls)

    def process_request(self, request, client_address) -> None:
        if self._hub.limiter.is_banned(client_address[0]) or not self._sem.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._sem.release()

    def finish_request(self, request, client_address) -> None:
        request.settimeout(12.0)
        tls_req = request
        if self._ssl_ctx is not None:
            try:
                tls_req = self._ssl_ctx.wrap_socket(request, server_side=True)
            except (ssl.SSLError, OSError):
                return
        try:
            self.RequestHandlerClass(tls_req, client_address, self)
        except (ssl.SSLError, OSError):
            return
        finally:
            if tls_req is not request:
                try:
                    tls_req.close()
                except OSError:
                    pass


def main() -> int:
    parser = argparse.ArgumentParser(description="GFX100S Hardened OTA & Log Recovery Hub (GXO1 v3)")
    parser.add_argument("--config", type=Path, default=DEFAULT_CFG_PATH)
    parser.add_argument("--cert", type=Path, default=DEFAULT_CERT_PATH)
    parser.add_argument("--key", type=Path, default=DEFAULT_KEY_PATH)
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--no-tls", action="store_true", help="Disable TLS on web port (for local testing)")
    parser.add_argument("--releases", type=Path, default=DEFAULT_RELEASES_DIR)
    parser.add_argument("--logs", type=Path, default=DEFAULT_LOGS_DIR)
    parser.add_argument("--ai-logs", type=Path, default=DEFAULT_AI_LOGS_DIR)
    parser.add_argument("--mock-ai", action="store_true", help="Use offline mock AI replies (for CI/unit tests)")
    parser.add_argument("--max-failures", type=int, default=8, help="Per-IP auth failures before temp ban")
    args = parser.parse_args()

    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    gxo_port = int(cfg["gxo_port"])
    web_port = int(cfg["web_port"])
    device_secret = bytes.fromhex(cfg["device_secret_hex"])
    web_token = cfg["web_token"]

    ai_brain = None
    try:
        from gfx_ai_brain import GfxAiBrain  # noqa: E402
        ai_brain = GfxAiBrain(
            api_key=cfg.get("gemini_api_key", ""),
            fast_model=cfg.get("ai_fast_model", "gemini-3.5-flash-lite"),
            coach_model=cfg.get("ai_coach_model", "gemini-4-helium"),
            media_resolution=cfg.get("ai_media_resolution", "MEDIA_RESOLUTION_LOW"),
            ai_logs_dir=args.ai_logs,
            mock_mode=args.mock_ai,
        )
    except Exception as exc:
        print(f"[WARN] AI Brain disabled ({type(exc).__name__}: {exc})", flush=True)

    hub = HubState(
        args.releases, args.logs, device_secret, web_token,
        max_failures=args.max_failures, ai_brain=ai_brain,
    )
    tcp_srv = Gxo1TcpServer((args.bind, gxo_port), hub)
    ssl_ctx = None
    if not args.no_tls:
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(certfile=str(args.cert), keyfile=str(args.key))
    web_srv = TLSThreadingHTTPServer(
        (args.bind, web_port), make_http_handler(hub, use_tls=not args.no_tls), ssl_ctx, hub
    )

    threading.Thread(target=tcp_srv.serve_forever, daemon=True).start()
    scheme = "http" if args.no_tls else "https"
    print(
        f"GFX100S OTA Hub v3 active: GXO1 TCP={args.bind}:{gxo_port} (Stealth Knock + E2E SHA256-CTR + EtM), "
        f"Web={scheme}://{args.bind}:{web_port}",
        flush=True,
    )
    try:
        web_srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        tcp_srv.shutdown()
        web_srv.server_close()
        if ai_brain is not None:
            ai_brain.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
