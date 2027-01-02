#!/usr/bin/env python3
"""
Minimal, self-contained GXO1 v3 Encrypted OTA & Remote HIL Hub Reference.

Zero external dependencies (Python 3.10+ standard library only).
All real IPs, ports, tokens, and 32-byte device secrets MUST live in a local,
gitignored config.json (see config.example.json). NEVER commit secrets!

Protocol summary (matches firmware/pro_ota_client.{h,c}):
  1. Stealth Knock (Camera -> Hub, 32 B):
       client_nonce[16] || HMAC-SHA256(secret, b"GXO1-KNOCK-v3" + client_nonce)[:16]
     Hub stays 100% silent and closes immediately if MAC verification fails.
  2. Challenge (Hub -> Camera, 32 B):
       server_nonce[16] || HMAC-SHA256(secret, b"GXO1-CHAL-v3" + client_nonce + server_nonce)[:16]
  3. Ephemeral Key Derivation:
       k_enc = HMAC-SHA256(secret, b"GXO1-ENC-v3" + client_nonce + server_nonce)
       k_mac = HMAC-SHA256(secret, b"GXO1-MAC-v3" + client_nonce + server_nonce)
  4. Encrypted Frames (SHA-256-CTR + Encrypt-then-MAC):
       Each framed message uses a unique per-session stream_id and monotonic
       offset so (k_enc, stream_id, counter) is never reused.

This minimal reference demonstrates the exact handshake, key derivation, frame
cipher, and a clean local-only (127.0.0.1) control API skeleton for community
reimplementation or AI-assisted adaptation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import socket
import struct
import threading
import time
from pathlib import Path
from typing import Any

GXO1_MAGIC = 0x314F5847  # 'GXO1'
GXO1_PROTO_VER = 3
GXO1_KNOCK_LEN = 32
GXO1_CHAL_LEN = 32

# Frame command IDs (mirror pro_ota_client.h)
CMD_HELLO = 1
CMD_PUSH_SDLOG = 2
CMD_SDLOG_END = 3
CMD_DECISION = 4
CMD_DATA_CHUNK = 5
CMD_ACK = 6
CMD_ERR = 7
CMD_PUSH_HIL_RES = 13

# Decision action codes
ACT_NONE = 0
ACT_HOTSWAP = 1
ACT_SD_OTA = 2
ACT_HIL_TEST = 4


def _hmac_sha256(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()


def derive_session_keys(secret: bytes, cnonce: bytes, snonce: bytes) -> tuple[bytes, bytes]:
    """Derive independent ephemeral (k_enc, k_mac) keys per TCP session."""
    k_enc = _hmac_sha256(secret, b"GXO1-ENC-v3" + cnonce + snonce)
    k_mac = _hmac_sha256(secret, b"GXO1-MAC-v3" + cnonce + snonce)
    return k_enc, k_mac


def sha256_ctr_xor(k_enc: bytes, stream_id: int, byte_offset: int, data: bytes) -> bytes:
    """Deterministic SHA-256-CTR stream cipher matching pro_ota_client.c."""
    out = bytearray(len(data))
    pos = 0
    while pos < len(data):
        cur_off = byte_offset + pos
        blk_idx = cur_off // 32
        in_blk = cur_off % 32
        ks = hashlib.sha256(k_enc + struct.pack("<II", stream_id, blk_idx)).digest()
        take = min(32 - in_blk, len(data) - pos)
        for i in range(take):
            out[pos + i] = data[pos + i] ^ ks[in_blk + i]
        pos += take
    return bytes(out)


def verify_knock(secret: bytes, knock: bytes) -> bytes | None:
    """Return client_nonce[16] if stealth knock is valid, else None."""
    if len(knock) != GXO1_KNOCK_LEN:
        return None
    cnonce, tag = knock[:16], knock[16:]
    expected = _hmac_sha256(secret, b"GXO1-KNOCK-v3" + cnonce)[:16]
    if not hmac.compare_digest(tag, expected):
        return None
    return cnonce


def build_challenge(secret: bytes, cnonce: bytes) -> tuple[bytes, bytes]:
    """Build 32-byte authenticated server challenge."""
    snonce = os.urandom(16)
    tag = _hmac_sha256(secret, b"GXO1-CHAL-v3" + cnonce + snonce)[:16]
    return snonce, snonce + tag


def pack_hil_request(
    test_id: int,
    op: int,
    arg0: int = 0,
    arg1: int = 0,
    arg2: int = 0,
    max_temp_c: int = 68,
    arm_capture: bool = False,
) -> bytes:
    """Pack a Gxo1HilTestReq payload (matches pro_stills_hil.h / pro_ota_client.h)."""
    magic = 0x53485554 if arm_capture else 0  # 'SHUT' required only for CAPTURE
    return struct.pack(
        "<IIHHHHHHI",
        0x314C4948,  # 'HIL1'
        test_id,
        op,
        0,  # reserved
        arg0,
        arg1,
        arg2,
        max_temp_c,
        magic,
    )


class MinimalGxo1Hub:
    """Minimal reference listener showing stealth-knock acceptance."""

    def __init__(self, bind_host: str, port: int, secret: bytes) -> None:
        self.bind_host = bind_host
        self.port = port
        self.secret = secret
        self.pending_job: dict[str, Any] | None = None
        self._lock = threading.Lock()

    def _recv_exact(self, conn: socket.socket, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        conn.settimeout(8.0)
        try:
            knock = self._recv_exact(conn, GXO1_KNOCK_LEN)
            if knock is None:
                return
            cnonce = verify_knock(self.secret, knock)
            if cnonce is None:
                # Stealth requirement: send ZERO bytes on invalid knock!
                return
            snonce, chal = build_challenge(self.secret, cnonce)
            conn.sendall(chal)
            _k_enc, _k_mac = derive_session_keys(self.secret, cnonce, snonce)
            print(f"[GXO1] Authenticated camera session from {addr[0]}:{addr[1]}", flush=True)
            # Full frame loop (HELLO -> optional SDLOG/HILR -> DECISION -> DATA_CHUNK)
            # mirrors firmware/pro_ota_client.c::ota_run_session().
        except OSError:
            return
        finally:
            conn.close()

    def serve_forever(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.bind_host, self.port))
            srv.listen(8)
            print(f"[GXO1] Stealth Hub listening on {self.bind_host}:{self.port}", flush=True)
            while True:
                conn, addr = srv.accept()
                threading.Thread(target=self.handle_client, args=(conn, addr), daemon=True).start()


def load_config(path: Path) -> tuple[str, int, bytes]:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    secret_hex = cfg.get("device_secret_hex", "")
    secret = bytes.fromhex(secret_hex)
    if len(secret) != 32 or secret == b"\x00" * 32:
        raise ValueError("Configure a non-zero 32-byte random device_secret_hex before running!")
    return cfg.get("bind_host", "127.0.0.1"), int(cfg.get("gxo_port", 18765)), secret


if __name__ == "__main__":
    cfg_path = Path(os.environ.get("GXO1_CONFIG", "config.json"))
    if not cfg_path.is_file():
        raise SystemExit(
            f"Config file {cfg_path} not found. Copy config.example.json to config.json "
            "and populate a random 32-byte device_secret_hex."
        )
    host, port, secret = load_config(cfg_path)
    MinimalGxo1Hub(host, port, secret).serve_forever()
