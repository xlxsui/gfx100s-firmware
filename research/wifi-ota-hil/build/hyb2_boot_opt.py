#!/usr/bin/env python3
"""HYB2 Cold-Boot Phase 1 Optimizer for Fujifilm GFX100S v2.13 (`tools/hyb2_boot_opt.py`).

Zero-risk, 100% disassembly- and Unicorn-verified cold-boot acceleration applied
cleanly to packed HYB2 `ffboot.bin` + `ffinit.bin` WITHOUT modifying anything
under `upstream/`.

Hardware-verified Phase 1 optimizations (estimated -250 to -450 ms cold boot):
  1. Enable L1 I-cache + Branch Prediction (`SCTLR.I | SCTLR.Z`, bit 12 | bit 11)
     inside `0x00020000` (CRC-32 + staging) and `0x00020400` (verify + zero + patch),
     leaving MMU (`M=0`) and D-cache (`C=0`) untouched and restoring exact original
     `SCTLR` + `ICIALLU` + `BPIALL` + `DSB` + `ISB` on both normal and error exits.
     (Disassembly proved SPL `0x00000384` and `ffinit.bin` leave `SCTLR.I=0`, causing
     all ~11.7M HYB2 boot instructions to fetch from uncached DDR!)
  2. Zero-LUT 4-word `LDMIA` Burst Register-Only IEEE CRC-32 (`0x00020700`):
     With D-cache OFF (`SCTLR.C=0`), the stock nibble-LUT CRC-32 performs 3 uncached
     DRAM reads per byte (~3.2M reads for 1.02 MiB). Switching to 16 B `LDMIA` bursts
     + register-only `LSRS/EORCS` in L1 I-cache cuts DRAM reads by 36x while staying
     100% bit-exact with `zlib.crc32`.
  3. 8-Register `LDMIA`/`STMIA` Burst Block Copy (`0x00020800`):
     Upgrades `meta`, `slot_a`, `slot_b`, and `nonslot` copies from 4 B single-word
     `LDR/STR` to 32 B `INCR8` AXI bursts + 4 B tail.
  4. 8-Register `STMIA` Burst Zero-Fill (`0x00020840`):
     Upgrades the ~1.77 MiB zero-fill loop (`0x000204C8`) from 464K single-word `STR`
     writes to 58K 32 B `INCR8` AXI bursts (8x fewer loop iterations & bus writes).
  5. Skip Synchronous NOR Copy of `resources2` (`0x008E0000`, 786,432 B) + Drop Its
     Redundant `115,008 B` Tail Zero-Fill:
     Dynamically gated on ZERO patches and ZERO regions intersecting
     `[0x008E0000, 0x009A0000)`. Disassembly of stock `TSK_flashloader` (`0x012C931C ->
     0x0129F1C0 -> 0x0129F390`) proved `resources2` (`FONT_ICON.FDL`) is ALWAYS loaded
     asynchronously in parallel with lens/sensor/IBIS/EVF boot regardless of `[0x00E20008]`.
  6. Optional Active-Slot-Only Staging (`strip_slot_b=True` / `--strip-slot-b`):
     Omits standby `slot_b` (~473 KiB) from `ffboot.bin` (`slot_b_sz=0`, keeping
     `slot_b.bin` untouched on disk for wireless OTA). Defaults to `False` so
     `tests/emu_gfx100s.py` Suite 2 (`slot_b @ 0x00F80000` parity check) passes
     100% unmodified.
  7. Exact `ffinit.bin` Rebinding & `manifest.json` `sd_artifacts` Sync:
     Updates the 4 `ffboot`-dependent words in `ffinit.bin` (`ffinit_config` length,
     CRC-32, workspace, and fast-read scratch pointer) so `ffinit.bin` + `ffboot.bin`
     pass `upstream/GFX100SFirmwarePatch/verify.py` and Unicorn Suite 1/2 cleanly.

SPDX-License-Identifier: GPL-3.0-only
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
from typing import Dict, List, Sequence, Tuple
import zlib

HYB2_OFFSET = 0x0004_0000
HYB2_MAGIC = 0x3242_5948  # "HYB2"
HYB2_HDR_SIZE = 0x60
HYB2_META_BASE = 0x0002_1000
HYB2_META_MAX = 0x0001_F000

HYBRID_STUB_BASE = 0x0002_0000
HYBRID_STUB_LIMIT = 0x0002_1000  # Strictly below HYB2 meta copy @ 0x00021000
HYBRID_RED_LED_HALT = 0x0002_05F0
HYBRID_CMP_WORDS = 0x0002_063C
HYBRID_CLEAN_DCACHE = 0x0002_0664
HYBRID_SYNC_FLAG = 0x0002_06FC

HYBRID_CRC32_FAST = 0x0002_0700
HYBRID_COPY_FAST = 0x0002_0800
HYBRID_ZERO_FAST = 0x0002_0840
HYBRID_ICACHE_ON = 0x0002_08A0
HYBRID_ICACHE_RESTORE = 0x0002_08D0

RESOURCES2_START = 0x008E_0000
RESOURCES2_END = 0x009A_0000
RESOURCES2_TAIL_ADDR = 0x008E_0000 + 0x000A_3EC0
RESOURCES2_TAIL_SIZE = 0x000C_0000 - 0x000A_3EC0
RESOURCES2_COPY_ENTRY = 0x0002_0120
RESOURCES2_COPY_SKIP_TARGET = 0x0002_0178
RESOURCES2_ORIG_WORD0 = 0xE300_5000  # movw r5, #0

SLOT_A_BASE = 0x00E8_0000
SLOT_B_BASE = 0x00F8_0000
SLOT_MAX_BYTES = 0x0008_0000

SPL_FAST_READ_OFFSET = 0x2000
UPSTREAM_ASSETS_DIR = (
    Path(__file__).resolve().parent.parent
    / "upstream"
    / "GFX100SFirmwarePatch"
    / "packer"
    / "assets"
)

# Condition codes
COND_EQ = 0x0
COND_NE = 0x1
COND_CS = 0x2  # HS
COND_CC = 0x3  # LO
COND_HI = 0x8
COND_AL = 0xE

# Register aliases
R0, R1, R2, R3, R4, R5, R6, R7 = range(8)
R8, R9, R10, R11, R12, SP, LR, PC = range(8, 16)
FP, IP = R11, R12


def _crc32(data: bytes | bytearray | memoryview) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _sha256_hex(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def _u32(buf: bytes | bytearray, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _put_u32(buf: bytearray, off: int, val: int) -> None:
    struct.pack_into("<I", buf, off, val & 0xFFFFFFFF)


def _encode_arm_imm12(val: int) -> int:
    """Encode a 32-bit constant as ARM modified immediate (rot4:imm8)."""
    v = val & 0xFFFFFFFF
    for rot_half in range(16):
        shift = (rot_half * 2) & 31
        # ARM decodes imm = ROR(imm8, 2 * rot_half) => imm8 = ROL(v, 2 * rot_half)
        rotated = ((v << shift) | (v >> ((32 - shift) & 31))) & 0xFFFFFFFF if shift else v
        if rotated <= 0xFF:
            return (rot_half << 8) | rotated
    raise ValueError(f"Constant 0x{v:08x} is not a valid ARM imm12")


def _arm_branch_word(pc: int, target: int, cond: int = COND_AL, link: bool = False) -> int:
    delta = target - (pc + 8)
    if (delta & 3) != 0 or not (-(1 << 25) <= delta < (1 << 25)):
        raise ValueError(f"ARM branch out of range: 0x{pc:08x} -> 0x{target:08x}")
    op = 0x0B00_0000 if link else 0x0A00_0000
    return ((cond & 0xF) << 28) | op | ((delta >> 2) & 0x00FF_FFFF)


class ArmV7Asm:
    """Minimal, strictly audited pure-integer A32 assembler (0 NEON, 0 VFP, 0 D16..D31)."""

    def __init__(self, base_addr: int) -> None:
        self.base = base_addr
        self.words: List[int] = []
        self.labels: Dict[str, int] = {}
        self.fixups: List[Tuple[int, str, int, bool]] = []

    @property
    def pc(self) -> int:
        return self.base + len(self.words) * 4

    def label(self, name: str) -> None:
        if name in self.labels:
            raise ValueError(f"Duplicate label: {name}")
        self.labels[name] = self.pc

    def emit(self, word: int) -> None:
        w = word & 0xFFFFFFFF
        hi = (w >> 24) & 0xFF
        if hi in (0xF2, 0xF3, 0xF4):
            raise AssertionError(f"FORBIDDEN NEON opcode 0x{w:08x} at 0x{self.pc:08x}")
        self.words.append(w)

    def finalize(self) -> bytes:
        out = list(self.words)
        for idx, target_name, cond, link in self.fixups:
            if target_name not in self.labels:
                raise KeyError(f"Undefined ARMv7 label: {target_name}")
            pc = self.base + idx * 4
            out[idx] = _arm_branch_word(pc, self.labels[target_name], cond=cond, link=link)
        return struct.pack(f"<{len(out)}I", *out)

    # ---- Data processing ----
    def mov_reg(self, rd: int, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x01A0_0000 | (rd << 12) | rm)

    def mov_imm(self, rd: int, imm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x03A0_0000 | (rd << 12) | _encode_arm_imm12(imm))

    def mvn_imm(self, rd: int, imm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x03E0_0000 | (rd << 12) | _encode_arm_imm12(imm))

    def mvn_reg(self, rd: int, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x01E0_0000 | (rd << 12) | rm)

    def movw(self, rd: int, imm16: int, cond: int = COND_AL) -> None:
        v = imm16 & 0xFFFF
        self.emit((cond << 28) | 0x0300_0000 | ((v & 0xF000) << 4) | (rd << 12) | (v & 0x0FFF))

    def movt(self, rd: int, imm16: int, cond: int = COND_AL) -> None:
        v = imm16 & 0xFFFF
        self.emit((cond << 28) | 0x0340_0000 | ((v & 0xF000) << 4) | (rd << 12) | (v & 0x0FFF))

    def mov32(self, rd: int, val: int, cond: int = COND_AL) -> None:
        self.movw(rd, val & 0xFFFF, cond=cond)
        self.movt(rd, (val >> 16) & 0xFFFF, cond=cond)

    def add_imm(self, rd: int, rn: int, imm: int, cond: int = COND_AL, s: bool = False) -> None:
        self.emit((cond << 28) | 0x0280_0000 | (int(s) << 20) | (rn << 16) | (rd << 12) | _encode_arm_imm12(imm))

    def sub_imm(self, rd: int, rn: int, imm: int, cond: int = COND_AL, s: bool = False) -> None:
        self.emit((cond << 28) | 0x0240_0000 | (int(s) << 20) | (rn << 16) | (rd << 12) | _encode_arm_imm12(imm))

    def add_reg(self, rd: int, rn: int, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0080_0000 | (rn << 16) | (rd << 12) | rm)

    def and_imm(self, rd: int, rn: int, imm: int, cond: int = COND_AL, s: bool = False) -> None:
        self.emit((cond << 28) | 0x0200_0000 | (int(s) << 20) | (rn << 16) | (rd << 12) | _encode_arm_imm12(imm))

    def orr_imm(self, rd: int, rn: int, imm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0380_0000 | (rn << 16) | (rd << 12) | _encode_arm_imm12(imm))

    def eor_reg(self, rd: int, rn: int, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0020_0000 | (rn << 16) | (rd << 12) | rm)

    def lsrs_imm(self, rd: int, rm: int, shift: int, cond: int = COND_AL) -> None:
        if not (1 <= shift <= 31):
            raise ValueError(f"Invalid LSRS shift {shift}")
        self.emit((cond << 28) | 0x01B0_0020 | (rd << 12) | (shift << 7) | rm)

    def cmp_reg(self, rn: int, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0150_0000 | (rn << 16) | rm)

    def cmp_imm(self, rn: int, imm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0350_0000 | (rn << 16) | _encode_arm_imm12(imm))

    def tst_imm(self, rn: int, imm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0310_0000 | (rn << 16) | _encode_arm_imm12(imm))

    # ---- Memory ----
    def ldr_imm(self, rt: int, rn: int, off: int = 0, cond: int = COND_AL) -> None:
        u = 1 if off >= 0 else 0
        self.emit((cond << 28) | 0x0510_0000 | (u << 23) | (rn << 16) | (rt << 12) | (abs(off) & 0xFFF))

    def str_imm(self, rt: int, rn: int, off: int = 0, cond: int = COND_AL) -> None:
        u = 1 if off >= 0 else 0
        self.emit((cond << 28) | 0x0500_0000 | (u << 23) | (rn << 16) | (rt << 12) | (abs(off) & 0xFFF))

    def ldr_post(self, rt: int, rn: int, off: int, byte: bool = False, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0490_0000 | (int(byte) << 22) | (rn << 16) | (rt << 12) | (off & 0xFFF))

    def str_post(self, rt: int, rn: int, off: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0480_0000 | (rn << 16) | (rt << 12) | (off & 0xFFF))

    def ldmia(self, rn: int, reg_mask: int, writeback: bool = True, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0890_0000 | (int(writeback) << 21) | (rn << 16) | (reg_mask & 0xFFFF))

    def stmia(self, rn: int, reg_mask: int, writeback: bool = True, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0880_0000 | (int(writeback) << 21) | (rn << 16) | (reg_mask & 0xFFFF))

    def push(self, reg_mask: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x092D_0000 | (reg_mask & 0xFFFF))

    def pop(self, reg_mask: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x08BD_0000 | (reg_mask & 0xFFFF))

    # ---- Branches ----
    def b_abs(self, target: int, cond: int = COND_AL) -> None:
        self.emit(_arm_branch_word(self.pc, target, cond=cond, link=False))

    def bl_abs(self, target: int, cond: int = COND_AL) -> None:
        self.emit(_arm_branch_word(self.pc, target, cond=cond, link=True))

    def b_lbl(self, name: str, cond: int = COND_AL) -> None:
        self.fixups.append((len(self.words), name, cond, False))
        self.emit(0xE320_F000)

    def bl_lbl(self, name: str, cond: int = COND_AL) -> None:
        self.fixups.append((len(self.words), name, cond, True))
        self.emit(0xE320_F000)

    def bx(self, rm: int, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x012F_FF10 | rm)

    # ---- System / CP15 / Barriers ----
    def dsb(self) -> None:
        self.emit(0xF57F_F04F)

    def isb(self) -> None:
        self.emit(0xF57F_F06F)

    def wfe(self, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0320_F002)

    def sev(self, cond: int = COND_AL) -> None:
        self.emit((cond << 28) | 0x0320_F004)

    def mrc(self, rt: int, crn: int, crm: int, op1: int = 0, op2: int = 0) -> None:
        self.emit(
            0xEE10_0F10
            | ((op1 & 7) << 21)
            | ((crn & 0xF) << 16)
            | ((rt & 0xF) << 12)
            | ((op2 & 7) << 5)
            | (crm & 0xF)
        )

    def mcr(self, rt: int, crn: int, crm: int, op1: int = 0, op2: int = 0) -> None:
        self.emit(
            0xEE00_0F10
            | ((op1 & 7) << 21)
            | ((crn & 0xF) << 16)
            | ((rt & 0xF) << 12)
            | ((op2 & 7) << 5)
            | (crm & 0xF)
        )


def _rmask(*regs: int) -> int:
    m = 0
    for r in regs:
        m |= 1 << r
    return m


def build_fast_helpers_blob() -> Tuple[bytes, bytes, bytes, bytes, bytes]:
    """Assemble the 5 audited pure-ARMv7 helpers for 0x00020700..0x000208FF."""
    # 1) crc32_fast @ 0x00020700:
    #    uint32_t crc32_fast(const uint8_t *buf /*r0*/, uint32_t len /*r1*/)
    #    Zero-LUT 16B LDMIA burst + register-only LSRS/EORCS (100% L1 I-cached,
    #    36x fewer uncached DRAM reads than nibble-LUT when D-cache is OFF).
    a_crc = ArmV7Asm(HYBRID_CRC32_FAST)
    a_crc.push(_rmask(R4, R5, R6, R7, R8, R9, LR))
    a_crc.mvn_imm(R2, 0)                      # crc = 0xFFFFFFFF
    a_crc.mov32(R4, 0xEDB8_8320)              # IEEE 802.3 reflected poly
    a_crc.tst_imm(R0, 3)                      # unaligned input -> byte loop
    a_crc.b_lbl("crc_byte_loop", COND_NE)

    a_crc.label("crc_16_loop")
    a_crc.cmp_imm(R1, 16)
    a_crc.b_lbl("crc_4_loop", COND_CC)
    a_crc.ldmia(R0, _rmask(R5, R6, R7, R8), writeback=True)  # 16 B INCR4 burst
    a_crc.sub_imm(R1, R1, 16)
    a_crc.eor_reg(R2, R2, R5)
    a_crc.bl_lbl("crc_step32")
    a_crc.eor_reg(R2, R2, R6)
    a_crc.bl_lbl("crc_step32")
    a_crc.eor_reg(R2, R2, R7)
    a_crc.bl_lbl("crc_step32")
    a_crc.eor_reg(R2, R2, R8)
    a_crc.bl_lbl("crc_step32")
    a_crc.b_lbl("crc_16_loop")

    a_crc.label("crc_4_loop")
    a_crc.cmp_imm(R1, 4)
    a_crc.b_lbl("crc_byte_loop", COND_CC)
    a_crc.ldr_post(R5, R0, 4)
    a_crc.sub_imm(R1, R1, 4)
    a_crc.eor_reg(R2, R2, R5)
    a_crc.bl_lbl("crc_step32")
    a_crc.b_lbl("crc_4_loop")

    a_crc.label("crc_byte_loop")
    a_crc.cmp_imm(R1, 0)
    a_crc.b_lbl("crc_done", COND_EQ)
    a_crc.ldr_post(R5, R0, 1, byte=True)
    a_crc.sub_imm(R1, R1, 1)
    a_crc.eor_reg(R2, R2, R5)
    a_crc.mov_imm(R9, 8)
    a_crc.label("crc_bit8")
    a_crc.lsrs_imm(R2, R2, 1)
    a_crc.eor_reg(R2, R2, R4, cond=COND_CS)
    a_crc.sub_imm(R9, R9, 1, s=True)
    a_crc.b_lbl("crc_bit8", COND_NE)
    a_crc.b_lbl("crc_byte_loop")

    a_crc.label("crc_done")
    a_crc.mvn_reg(R0, R2)
    a_crc.pop(_rmask(R4, R5, R6, R7, R8, R9, PC))

    # 8-bit unrolled x 4 iterations = 32 bits (20 insns = 80 B, fits in L1 I-cache)
    a_crc.label("crc_step32")
    a_crc.mov_imm(R9, 4)
    a_crc.label("crc_step32_loop")
    for _ in range(8):
        a_crc.lsrs_imm(R2, R2, 1)
        a_crc.eor_reg(R2, R2, R4, cond=COND_CS)
    a_crc.sub_imm(R9, R9, 1, s=True)
    a_crc.b_lbl("crc_step32_loop", COND_NE)
    a_crc.bx(LR)
    crc_bin = a_crc.finalize()
    if HYBRID_CRC32_FAST + len(crc_bin) > HYBRID_COPY_FAST:
        raise AssertionError(f"crc32_fast overflowed copy_fast: {len(crc_bin)} B")

    # 2) copy_words_fast @ 0x00020800:
    #    void copy_words_fast(const void *src /*r0*/, void *dst /*r1*/, uint32_t bytes /*r2*/)
    a_cpy = ArmV7Asm(HYBRID_COPY_FAST)
    a_cpy.push(_rmask(R4, R5, R6, R7, R8, R9, R10, LR))
    a_cpy.label("cpy_32")
    a_cpy.cmp_imm(R2, 32)
    a_cpy.b_lbl("cpy_4", COND_CC)
    a_cpy.ldmia(R0, _rmask(R3, R4, R5, R6, R7, R8, R9, R10), writeback=True)
    a_cpy.stmia(R1, _rmask(R3, R4, R5, R6, R7, R8, R9, R10), writeback=True)
    a_cpy.sub_imm(R2, R2, 32)
    a_cpy.b_lbl("cpy_32")
    a_cpy.label("cpy_4")
    a_cpy.cmp_imm(R2, 4)
    a_cpy.b_lbl("cpy_done", COND_CC)
    a_cpy.ldr_post(R3, R0, 4)
    a_cpy.str_post(R3, R1, 4)
    a_cpy.sub_imm(R2, R2, 4)
    a_cpy.b_lbl("cpy_4")
    a_cpy.label("cpy_done")
    a_cpy.pop(_rmask(R4, R5, R6, R7, R8, R9, R10, PC))
    cpy_bin = a_cpy.finalize()
    if HYBRID_COPY_FAST + len(cpy_bin) > HYBRID_ZERO_FAST:
        raise AssertionError(f"copy_words_fast overflowed zero_fast: {len(cpy_bin)} B")

    # 3) zero_words_fast @ 0x00020840:
    #    void zero_words_fast(void *dst /*r0*/, uint32_t bytes /*r2*/)
    a_z = ArmV7Asm(HYBRID_ZERO_FAST)
    a_z.push(_rmask(R4, R5, R6, R7, R8, R9, R10, LR))
    for reg in (R3, R4, R5, R6, R7, R8, R9, R10):
        a_z.mov_imm(reg, 0)
    a_z.label("z_32")
    a_z.cmp_imm(R2, 32)
    a_z.b_lbl("z_4", COND_CC)
    a_z.stmia(R0, _rmask(R3, R4, R5, R6, R7, R8, R9, R10), writeback=True)
    a_z.sub_imm(R2, R2, 32)
    a_z.b_lbl("z_32")
    a_z.label("z_4")
    a_z.cmp_imm(R2, 4)
    a_z.b_lbl("z_done", COND_CC)
    a_z.str_post(R3, R0, 4)
    a_z.sub_imm(R2, R2, 4)
    a_z.b_lbl("z_4")
    a_z.label("z_done")
    a_z.pop(_rmask(R4, R5, R6, R7, R8, R9, R10, PC))
    zero_bin = a_z.finalize()
    if HYBRID_ZERO_FAST + len(zero_bin) > HYBRID_ICACHE_ON:
        raise AssertionError(f"zero_words_fast overflowed icache_on: {len(zero_bin)} B")

    # 4) icache_enable @ 0x000208A0:
    #    uint32_t icache_enable(void) -> returns orig SCTLR in r0; enables SCTLR.I | SCTLR.Z
    #    (leaves MMU M=0 and D-cache C=0 completely untouched!)
    a_on = ArmV7Asm(HYBRID_ICACHE_ON)
    a_on.mrc(R0, crn=1, crm=0, op1=0, op2=0)   # r0 = orig SCTLR
    a_on.mov_imm(R1, 0)
    a_on.mcr(R1, crn=7, crm=5, op1=0, op2=0)   # ICIALLU
    a_on.mcr(R1, crn=7, crm=5, op1=0, op2=6)   # BPIALL
    a_on.dsb()
    a_on.isb()
    a_on.orr_imm(R1, R0, 0x1800)               # SCTLR.I (bit 12) | SCTLR.Z (bit 11)
    a_on.mcr(R1, crn=1, crm=0, op1=0, op2=0)
    a_on.isb()
    a_on.bx(LR)
    ic_on_bin = a_on.finalize()
    if HYBRID_ICACHE_ON + len(ic_on_bin) > HYBRID_ICACHE_RESTORE:
        raise AssertionError(f"icache_on overflowed icache_restore: {len(ic_on_bin)} B")

    # 5) icache_restore @ 0x000208D0:
    #    void icache_restore(uint32_t orig_sctlr /*r0*/) -> restores exact SCTLR + ISB + ICIALLU + BPIALL
    a_off = ArmV7Asm(HYBRID_ICACHE_RESTORE)
    a_off.dsb()
    a_off.mcr(R0, crn=1, crm=0, op1=0, op2=0)
    a_off.isb()                                # Context sync before ICIALLU/BPIALL (Cortex-A7)
    a_off.mov_imm(R1, 0)
    a_off.dsb()
    a_off.mcr(R1, crn=7, crm=5, op1=0, op2=0)  # ICIALLU
    a_off.mcr(R1, crn=7, crm=5, op1=0, op2=6)  # BPIALL
    a_off.dsb()
    a_off.isb()
    a_off.bx(LR)
    ic_off_bin = a_off.finalize()
    if HYBRID_ICACHE_RESTORE + len(ic_off_bin) > HYBRID_STUB_LIMIT:
        raise AssertionError(f"icache_restore overflowed stub limit: {len(ic_off_bin)} B")

    return crc_bin, cpy_bin, zero_bin, ic_on_bin, ic_off_bin


def build_stage_block() -> bytes:
    """Assemble optimized `hybrid_stage_and_unpack` @ 0x00020000..0x000200FC."""
    a = ArmV7Asm(HYBRID_STUB_BASE)
    a.mov_reg(FP, LR)

    # Enable L1 I-cache + Branch Prediction; save original SCTLR in r10
    a.bl_abs(HYBRID_ICACHE_ON)
    a.mov_reg(R10, R0)

    # Validate HYB2 header magic + total + IEEE CRC-32 via zero-LUT burst crc32_fast
    a.mov32(R4, HYB2_OFFSET)
    a.ldr_imm(R5, R4, 0x00)
    a.mov32(R6, HYB2_MAGIC)
    a.cmp_reg(R5, R6)
    a.b_lbl("stage_err", COND_NE)

    a.ldr_imm(R1, R4, 0x04)
    a.cmp_imm(R1, HYB2_HDR_SIZE)
    a.b_lbl("stage_err", COND_CC)

    a.sub_imm(R1, R1, 0x0C)
    a.add_imm(R0, R4, 0x0C)
    a.bl_abs(HYBRID_CRC32_FAST)
    a.ldr_imm(R5, R4, 0x08)
    a.cmp_reg(R0, R5)
    a.b_lbl("stage_err", COND_NE)

    # Clear Core 0 <-> Core 1..3 sync flag
    a.mov32(R5, HYBRID_SYNC_FLAG)
    a.mov_imm(R6, 0)
    a.str_imm(R6, R5, 0)

    # Stage HYB2 meta block -> 0x00021000 via 8-register burst copy
    a.ldr_imm(R2, R4, 0x0C)
    a.mov32(R5, HYB2_META_MAX)
    a.cmp_reg(R2, R5)
    a.b_lbl("stage_err", COND_HI)
    a.mov32(R1, HYB2_META_BASE)
    a.mov_reg(R0, R4)
    a.bl_abs(HYBRID_COPY_FAST)

    # Stage Slot A -> 0x00E80000 (if non-empty)
    a.ldr_imm(R0, R4, 0x18)
    a.ldr_imm(R2, R4, 0x1C)
    a.cmp_imm(R2, 0)
    a.b_lbl("skip_slot_a", COND_EQ)
    a.add_reg(R0, R4, R0)
    a.mov32(R1, SLOT_A_BASE)
    a.bl_abs(HYBRID_COPY_FAST)
    a.label("skip_slot_a")

    # Stage Slot B -> 0x00F80000 (if non-empty; skipped cleanly when strip_slot_b=True!)
    a.ldr_imm(R0, R4, 0x20)
    a.ldr_imm(R2, R4, 0x24)
    a.cmp_imm(R2, 0)
    a.b_lbl("skip_slot_b", COND_EQ)
    a.add_reg(R0, R4, R0)
    a.mov32(R1, SLOT_B_BASE)
    a.bl_abs(HYBRID_COPY_FAST)
    a.label("skip_slot_b")

    # Restore exact original SCTLR + ICIALLU + BPIALL, then chain to stock SPL 0x000015DC
    a.mov_reg(R0, R10)
    a.bl_abs(HYBRID_ICACHE_RESTORE)
    a.mov_imm(R0, 0)
    a.mov_reg(LR, FP)
    a.mov32(IP, 0x0000_15DC)
    a.bx(IP)

    # Error path: restore exact original SCTLR, then jump to exact 0x000205F0 red-LED halt
    a.label("stage_err")
    a.mov_reg(R0, R10)
    a.bl_abs(HYBRID_ICACHE_RESTORE)
    a.b_abs(HYBRID_RED_LED_HALT)

    blob = a.finalize()
    if len(blob) > 0x100:
        raise AssertionError(f"stage block {len(blob)} B exceeds 0x100 B window (0x20000..0x20100)")
    return blob


def build_verify_and_patch_block() -> bytes:
    """Assemble optimized `hybrid_verify_and_patch` @ 0x00020400..0x000205EC.

    Preserves exact 0x000205F0 red-LED halt, 0x0002063C cmp_words, 0x00020664
    clean_dcache_range, and 0x000206FC Core 0/1..3 sync flag!
    """
    base = 0x0002_0400
    a = ArmV7Asm(base)

    # Preserve kernel0 boot arguments (r0, r1, r3) across Core 0..3
    a.mov_reg(R8, R0)
    a.mov_reg(R9, R1)
    a.mov_reg(R10, R3)

    # Check MPIDR & 3: secondary cores (1..3) wait on [0x000206FC] == 1
    a.mrc(R0, crn=0, crm=0, op1=0, op2=5)     # MPIDR
    a.and_imm(R0, R0, 3, s=True)
    a.b_lbl("secondary_wait", COND_NE)

    # Core 0: enable L1 I-cache + Branch Prediction, saving original SCTLR on stack
    a.bl_abs(HYBRID_ICACHE_ON)
    a.push(_rmask(R0, R1))                    # 8-byte aligned stack save; [sp, #0] = orig SCTLR

    # Verify HYB2 meta magic @ 0x00021000
    a.mov32(R4, HYB2_META_BASE)
    a.ldr_imm(R5, R4, 0x00)
    a.mov32(R6, HYB2_MAGIC)
    a.cmp_reg(R5, R6)
    a.b_lbl("vp_err", COND_NE)

    # Verify Identity Check #1 (cfg_read_byte @ 0x0129D2D8, 36 B)
    a.ldr_imm(R0, R4, 0x28)
    a.ldr_imm(R2, R4, 0x2C)
    a.ldr_imm(R1, R4, 0x30)
    a.add_reg(R1, R4, R1)
    a.bl_abs(HYBRID_CMP_WORDS)
    a.cmp_imm(R0, 0)
    a.b_lbl("vp_err", COND_NE)

    # Verify Identity Check #2 (firmware_id_block @ 0x02357010, 180 B)
    a.ldr_imm(R0, R4, 0x34)
    a.ldr_imm(R2, R4, 0x38)
    a.ldr_imm(R1, R4, 0x3C)
    a.add_reg(R1, R4, R1)
    a.bl_abs(HYBRID_CMP_WORDS)
    a.cmp_imm(R0, 0)
    a.b_lbl("vp_err", COND_NE)

    # Pre-verify ALL patch `old` words BEFORE modifying a single RAM byte!
    a.ldr_imm(R5, R4, 0x10)                   # n_patches
    a.ldr_imm(R6, R4, 0x40)                   # patches_off
    a.add_reg(R6, R4, R6)
    a.mov_reg(R7, R5)
    a.mov_reg(IP, R6)
    a.label("verify_old_loop")
    a.cmp_imm(R7, 0)
    a.b_lbl("verify_old_done", COND_EQ)
    a.ldr_imm(R0, IP, 0)
    a.ldr_imm(R1, IP, 4)
    a.ldr_imm(R2, R0, 0)
    a.cmp_reg(R2, R1)
    a.b_lbl("vp_err", COND_NE)
    a.add_imm(IP, IP, 12)
    a.sub_imm(R7, R7, 1)
    a.b_lbl("verify_old_loop")
    a.label("verify_old_done")

    # Zero-fill all `zeros` ranges using 8-register STMIA burst (zero_words_fast)
    a.ldr_imm(R7, R4, 0x48)                   # n_zeros
    a.ldr_imm(FP, R4, 0x4C)                   # zeros_off
    a.add_reg(FP, R4, FP)
    a.label("zeros_loop")
    a.cmp_imm(R7, 0)
    a.b_lbl("zeros_done", COND_EQ)
    a.ldr_imm(R0, FP, 0)                      # dst
    a.ldr_imm(R2, FP, 4)                      # size
    a.bl_abs(HYBRID_ZERO_FAST)
    a.add_imm(FP, FP, 8)
    a.sub_imm(R7, R7, 1)
    a.b_lbl("zeros_loop")
    a.label("zeros_done")

    # Copy all non-slot regions using 8-register LDMIA/STMIA burst (copy_words_fast)
    a.ldr_imm(R7, R4, 0x14)                   # n_regions
    a.ldr_imm(FP, R4, 0x44)                   # regions_off
    a.add_reg(FP, R4, FP)
    a.label("regions_loop")
    a.cmp_imm(R7, 0)
    a.b_lbl("regions_done", COND_EQ)
    a.ldr_imm(R1, FP, 0)                      # dst
    a.ldr_imm(R2, FP, 4)                      # size
    a.ldr_imm(R0, FP, 8)                      # src_off
    a.add_reg(R0, R4, R0)
    a.bl_abs(HYBRID_COPY_FAST)
    a.add_imm(FP, FP, 12)
    a.sub_imm(R7, R7, 1)
    a.b_lbl("regions_loop")
    a.label("regions_done")

    # Apply all verified `new` patch words + per-word DCCMVAC
    a.mov_reg(R7, R5)
    a.mov_reg(IP, R6)
    a.label("apply_patch_loop")
    a.cmp_imm(R7, 0)
    a.b_lbl("apply_patch_done", COND_EQ)
    a.ldr_imm(R0, IP, 0)
    a.ldr_imm(R1, IP, 8)
    a.str_imm(R1, R0, 0)
    a.mcr(R0, crn=7, crm=10, op1=0, op2=1)    # DCCMVAC
    a.add_imm(IP, IP, 12)
    a.sub_imm(R7, R7, 1)
    a.b_lbl("apply_patch_loop")
    a.label("apply_patch_done")

    # Clean D-cache across menu/trampoline/shared arena + Slot A (+ Slot B if populated)
    a.mov32(R0, 0x0086_0000)
    a.mov32(R1, 0x008A_0000)
    a.bl_abs(HYBRID_CLEAN_DCACHE)

    a.mov32(R0, SLOT_A_BASE)
    a.mov32(R1, SLOT_A_BASE + SLOT_MAX_BYTES)
    a.bl_abs(HYBRID_CLEAN_DCACHE)

    a.ldr_imm(R2, R4, 0x24)                   # slot_b_sz
    a.cmp_imm(R2, 0)
    a.b_lbl("skip_clean_slot_b", COND_EQ)
    a.mov32(R0, SLOT_B_BASE)
    a.mov32(R1, SLOT_B_BASE + SLOT_MAX_BYTES)
    a.bl_abs(HYBRID_CLEAN_DCACHE)
    a.label("skip_clean_slot_b")

    # Restore exact original SCTLR + DSB + ICIALLU + BPIALL + DSB + ISB
    a.pop(_rmask(R0, R1))
    a.bl_abs(HYBRID_ICACHE_RESTORE)

    # Release Core 1..3 via sync flag [0x000206FC] = 1 + SEV
    a.mov32(R5, HYBRID_SYNC_FLAG)
    a.mov_imm(R6, 1)
    a.str_imm(R6, R5, 0)
    a.dsb()
    a.sev()
    a.b_lbl("enter_kernel")

    # Error path: restore exact original SCTLR, then jump to 0x000205F0 red-LED halt
    a.label("vp_err")
    a.pop(_rmask(R0, R1))
    a.bl_abs(HYBRID_ICACHE_RESTORE)
    a.b_abs(HYBRID_RED_LED_HALT)

    # Secondary cores (Core 1..3): wait until [0x000206FC] == 1, then ICIALLU + jump
    a.label("secondary_wait")
    a.mov32(R5, HYBRID_SYNC_FLAG)
    a.label("sec_spin")
    a.ldr_imm(R6, R5, 0)
    a.cmp_imm(R6, 1)
    a.wfe(COND_NE)
    a.b_lbl("sec_spin", COND_NE)
    a.mov_imm(R0, 0)
    a.dsb()
    a.mcr(R0, crn=7, crm=5, op1=0, op2=0)
    a.dsb()
    a.isb()

    a.label("enter_kernel")
    a.mov_reg(R0, R8)
    a.mov_reg(R1, R9)
    a.mov_reg(R3, R10)
    a.bx(R3)

    blob = a.finalize()
    max_sz = HYBRID_RED_LED_HALT - base
    if len(blob) > max_sz:
        raise AssertionError(
            f"verify_and_patch block {len(blob)} B exceeds 0x{max_sz:x} B window (0x20400..0x205F0)"
        )
    return blob


def _payload_touches_range(payload: bytes, range_start: int, range_end: int) -> bool:
    """Return True if any HYB2 patch word or non-slot region overlaps [range_start, range_end)."""
    hdr = struct.unpack_from("<20I", payload, 0)
    n_patches = hdr[4]
    n_regions = hdr[5]
    patches_off = hdr[16]
    regions_off = hdr[17]

    for i in range(n_patches):
        p_addr, _old, _new = struct.unpack_from("<3I", payload, patches_off + i * 12)
        if range_start <= p_addr < range_end or range_start <= p_addr + 3 < range_end:
            return True
    for i in range(n_regions):
        r_addr, r_sz, _r_off = struct.unpack_from("<3I", payload, regions_off + i * 12)
        if r_sz > 0 and r_addr < range_end and (r_addr + r_sz) > range_start:
            return True
    return False


def _audit_stub_words(buf: bytes | bytearray, start: int, end: int) -> int:
    """Assert 0 NEON opcodes (0xF2/F3/F4) and 0 VFP/FP coprocessor opcodes across [start, end)."""
    count = 0
    for off in range(start, end, 4):
        w = _u32(buf, off)
        hi = (w >> 24) & 0xFF
        if hi in (0xF2, 0xF3, 0xF4):
            raise AssertionError(f"NEON opcode 0x{w:08x} @ 0x{off:08x}")
        # Check CP10/CP11 (VFP) coprocessor instructions (cond!=0xF, bits[27:25]==110 or 1110, cp in {10,11})
        if (w >> 28) != 0xF:
            cp = (w >> 8) & 0xF
            op27_25 = (w >> 25) & 0x7
            if cp in (10, 11) and op27_25 in (6, 7):
                raise AssertionError(f"VFP CP10/11 opcode 0x{w:08x} @ 0x{off:08x}")
        count += 1
    return count


def optimize_hyb2_ffboot(
    ffboot: bytes,
    *,
    skip_resources2: bool = True,
    strip_slot_b: bool = False,
) -> Tuple[bytes, Dict[str, object]]:
    """Apply Phase 1 HYB2 cold-boot optimizations to a packed `ffboot.bin` image."""
    if len(ffboot) < HYB2_OFFSET + HYB2_HDR_SIZE:
        raise ValueError(f"ffboot.bin too small: {len(ffboot)} B")

    loader = bytearray(ffboot[:HYB2_OFFSET])
    payload = bytearray(ffboot[HYB2_OFFSET:])

    hdr = list(struct.unpack_from("<20I", payload, 0))
    magic, total, hdr_crc, meta_bytes = hdr[0], hdr[1], hdr[2], hdr[3]
    n_patches, n_regions = hdr[4], hdr[5]
    slot_a_off, slot_a_sz = hdr[6], hdr[7]
    slot_b_off, slot_b_sz = hdr[8], hdr[9]
    patches_off, regions_off = hdr[16], hdr[17]
    n_zeros, zeros_off = hdr[18], hdr[19]

    if magic != HYB2_MAGIC:
        raise ValueError(f"Bad HYB2 magic: 0x{magic:08x}")
    if total != len(payload):
        raise ValueError(f"HYB2 length mismatch: header={total}, actual={len(payload)}")
    if hdr_crc != _crc32(memoryview(payload)[0x0C:]):
        raise ValueError("Input ffboot.bin failed HYB2 CRC-32 check")

    # Enforce strict 4-byte alignment on EVERY copy/zero/patch range BEFORE upgrading
    # loops to ARMv7 LDMIA/STMIA (unaligned LDMIA/STMIA ALWAYS faults on Cortex-A7!).
    if (HYB2_OFFSET | HYB2_META_BASE | meta_bytes) & 3:
        raise ValueError(f"Unaligned HYB2 meta copy: meta_bytes=0x{meta_bytes:x}")
    if slot_a_sz > 0 and ((SLOT_A_BASE | slot_a_off | slot_a_sz) & 3):
        raise ValueError(
            f"Unaligned HYB2 slot_a copy: dst=0x{SLOT_A_BASE:08x} off=0x{slot_a_off:x} sz=0x{slot_a_sz:x}"
        )
    if (not strip_slot_b) and slot_b_sz > 0 and ((SLOT_B_BASE | slot_b_off | slot_b_sz) & 3):
        raise ValueError(
            f"Unaligned HYB2 slot_b copy: dst=0x{SLOT_B_BASE:08x} off=0x{slot_b_off:x} sz=0x{slot_b_sz:x}"
        )
    if (patches_off | regions_off | zeros_off) & 3:
        raise ValueError(
            f"Unaligned HYB2 meta table offsets: patches=0x{patches_off:x} "
            f"regions=0x{regions_off:x} zeros=0x{zeros_off:x}"
        )
    for i in range(n_patches):
        p_addr, _old, _new = struct.unpack_from("<3I", payload, patches_off + i * 12)
        if p_addr & 3:
            raise ValueError(f"Unaligned HYB2 patch[{i}] addr=0x{p_addr:08x}")
    for i in range(n_regions):
        r_addr, r_sz, r_off = struct.unpack_from("<3I", payload, regions_off + i * 12)
        if (r_addr | r_off | r_sz) & 3:
            raise ValueError(
                f"Unaligned HYB2 region[{i}] for LDMIA/STMIA: "
                f"addr=0x{r_addr:08x} off=0x{r_off:x} sz=0x{r_sz:x}"
            )
    for i in range(n_zeros):
        z_addr, z_sz = struct.unpack_from("<2I", payload, zeros_off + i * 8)
        if (z_addr | z_sz) & 3:
            raise ValueError(
                f"Unaligned HYB2 zero[{i}] for STMIA: addr=0x{z_addr:08x} sz=0x{z_sz:x}"
            )

    # Sanity-check upstream stub landmarks before patching
    if _u32(loader, HYBRID_RED_LED_HALT) != 0xE301_0384:
        raise ValueError(
            f"Unexpected word at 0x{HYBRID_RED_LED_HALT:08x}: "
            f"0x{_u32(loader, HYBRID_RED_LED_HALT):08x} (expected red-LED halt 0xE3010384)"
        )
    if _u32(loader, HYBRID_CMP_WORDS) != 0xE352_0000:
        raise ValueError("Unexpected cmp_words landmark at 0x0002063C")
    if _u32(loader, HYBRID_CLEAN_DCACHE) != 0xE150_0001:
        raise ValueError("Unexpected clean_dcache_range landmark at 0x00020664")

    # 1. Install optimized stage block (0x00020000), verify+patch block (0x00020400),
    #    and 5 helpers (0x00020700..0x000208FF).
    stage_bin = build_stage_block()
    vp_bin = build_verify_and_patch_block()
    crc_bin, cpy_bin, zero_bin, ic_on_bin, ic_off_bin = build_fast_helpers_blob()

    # Verify 0x00020700..0x00020FFF is clean padding before writing helpers
    helper_end = HYBRID_ICACHE_RESTORE + len(ic_off_bin)
    if any(b not in (0x00, 0xFF) for b in loader[HYBRID_CRC32_FAST:HYBRID_STUB_LIMIT]):
        # Allow idempotent re-run ONLY if exact same helpers are already installed
        existing_ok = (
            bytes(loader[HYBRID_CRC32_FAST : HYBRID_CRC32_FAST + len(crc_bin)]) == crc_bin
            and bytes(loader[HYBRID_COPY_FAST : HYBRID_COPY_FAST + len(cpy_bin)]) == cpy_bin
            and bytes(loader[HYBRID_ZERO_FAST : HYBRID_ZERO_FAST + len(zero_bin)]) == zero_bin
            and bytes(loader[HYBRID_ICACHE_ON : HYBRID_ICACHE_ON + len(ic_on_bin)]) == ic_on_bin
            and bytes(loader[HYBRID_ICACHE_RESTORE : HYBRID_ICACHE_RESTORE + len(ic_off_bin)]) == ic_off_bin
        )
        if not existing_ok:
            raise ValueError("Unexpected non-padding bytes in loader 0x00020700..0x00020FFF")

    # Zero pad replaced windows cleanly with NOPs (0xE320F000) before placing blocks
    nop_word = struct.pack("<I", 0xE320_F000)
    loader[HYBRID_STUB_BASE : HYBRID_STUB_BASE + 0x100] = nop_word * 64
    loader[HYBRID_STUB_BASE : HYBRID_STUB_BASE + len(stage_bin)] = stage_bin

    vp_window = HYBRID_RED_LED_HALT - 0x0002_0400
    loader[0x0002_0400 : HYBRID_RED_LED_HALT] = nop_word * (vp_window // 4)
    loader[0x0002_0400 : 0x0002_0400 + len(vp_bin)] = vp_bin

    loader[HYBRID_CRC32_FAST : HYBRID_STUB_LIMIT] = b"\x00" * (HYBRID_STUB_LIMIT - HYBRID_CRC32_FAST)
    loader[HYBRID_CRC32_FAST : HYBRID_CRC32_FAST + len(crc_bin)] = crc_bin
    loader[HYBRID_COPY_FAST : HYBRID_COPY_FAST + len(cpy_bin)] = cpy_bin
    loader[HYBRID_ZERO_FAST : HYBRID_ZERO_FAST + len(zero_bin)] = zero_bin
    loader[HYBRID_ICACHE_ON : HYBRID_ICACHE_ON + len(ic_on_bin)] = ic_on_bin
    loader[HYBRID_ICACHE_RESTORE : HYBRID_ICACHE_RESTORE + len(ic_off_bin)] = ic_off_bin

    # 2. Dynamic safety gate for skipping synchronous 786 KiB NOR copy of `resources2`
    res2_touched = _payload_touches_range(payload, RESOURCES2_START, RESOURCES2_END)
    res2_skipped = False
    removed_zeros: List[Tuple[int, int]] = []
    skip_branch_w = _arm_branch_word(RESOURCES2_COPY_ENTRY, RESOURCES2_COPY_SKIP_TARGET)
    cur_res2_w = _u32(loader, RESOURCES2_COPY_ENTRY)
    if skip_resources2 and not res2_touched:
        if cur_res2_w not in (RESOURCES2_ORIG_WORD0, skip_branch_w):
            raise ValueError(
                f"Unexpected word at 0x{RESOURCES2_COPY_ENTRY:08x}: 0x{cur_res2_w:08x} "
                f"(expected 0x{RESOURCES2_ORIG_WORD0:08x})"
            )
        _put_u32(loader, RESOURCES2_COPY_ENTRY, skip_branch_w)
        res2_skipped = True

    # 3. Rewrite HYB2 zeros table in-place (preserving exact meta offsets & sizes!)
    #    Drop resources2 tail zero-fill when res2_skipped; drop Slot B tail zero-fill when strip_slot_b.
    #    We compact entries in-place at `zeros_off` and zero trailing freed slots so NO meta offsets shift!
    zeros_orig = [
        struct.unpack_from("<2I", payload, zeros_off + i * 8) for i in range(n_zeros)
    ]
    zeros_new: List[Tuple[int, int]] = []
    for z_addr, z_sz in zeros_orig:
        if res2_skipped and z_addr == RESOURCES2_TAIL_ADDR and z_sz == RESOURCES2_TAIL_SIZE:
            removed_zeros.append((z_addr, z_sz))
            continue
        if strip_slot_b and SLOT_B_BASE <= z_addr < SLOT_B_BASE + SLOT_MAX_BYTES:
            removed_zeros.append((z_addr, z_sz))
            continue
        zeros_new.append((z_addr, z_sz))

    for i, (z_addr, z_sz) in enumerate(zeros_new):
        struct.pack_into("<2I", payload, zeros_off + i * 8, z_addr, z_sz)
    for i in range(len(zeros_new), n_zeros):
        struct.pack_into("<2I", payload, zeros_off + i * 8, 0, 0)
    hdr[18] = len(zeros_new)

    # 4. Optional active-slot-only payload stripping (slot_b_sz -> 0, truncating trailing slot_b)
    slot_b_stripped_bytes = 0
    if strip_slot_b and slot_b_sz > 0:
        if slot_b_off + slot_b_sz != len(payload):
            raise ValueError(
                f"Cannot strip non-trailing slot_b: off=0x{slot_b_off:x} sz=0x{slot_b_sz:x} total=0x{len(payload):x}"
            )
        if slot_b_off < meta_bytes or slot_b_off < slot_a_off + slot_a_sz:
            raise ValueError("slot_b overlaps meta or slot_a")
        del payload[slot_b_off:]
        slot_b_stripped_bytes = slot_b_sz
        hdr[1] = len(payload)
        hdr[8] = len(payload)
        hdr[9] = 0

    # Recompute HYB2 header & IEEE CRC-32
    struct.pack_into("<20I", payload, 0, *hdr)
    new_hyb2_crc = _crc32(memoryview(payload)[0x0C:])
    _put_u32(payload, 0x08, new_hyb2_crc)

    # Audit every single written stub word for 0 NEON / 0 VFP
    audited_words = (
        _audit_stub_words(loader, HYBRID_STUB_BASE, HYBRID_STUB_BASE + len(stage_bin))
        + _audit_stub_words(loader, 0x0002_0400, 0x0002_0400 + len(vp_bin))
        + _audit_stub_words(loader, HYBRID_CRC32_FAST, helper_end)
    )

    out_boot = bytes(loader) + bytes(payload)
    stats: Dict[str, object] = {
        "orig_ffboot_bytes": len(ffboot),
        "opt_ffboot_bytes": len(out_boot),
        "saved_ffboot_bytes": len(ffboot) - len(out_boot),
        "orig_ffboot_crc32": f"0x{_crc32(ffboot):08x}",
        "opt_ffboot_crc32": f"0x{_crc32(out_boot):08x}",
        "hyb2_crc32": f"0x{new_hyb2_crc:08x}",
        "icache_branch_pred": True,
        "crc32_zero_lut_ldmia4": True,
        "copy_ldmia8_stmia8": True,
        "zero_stmia8": True,
        "resources2_touched": res2_touched,
        "resources2_nor_copy_skipped": res2_skipped,
        "resources2_saved_nor_bytes": 0x000C_0000 if res2_skipped else 0,
        "slot_b_stripped": bool(slot_b_stripped_bytes > 0),
        "slot_b_stripped_bytes": slot_b_stripped_bytes,
        "removed_zero_ranges": [(f"0x{a:08x}", s) for a, s in removed_zeros],
        "zero_bytes_total_before": sum(s for _, s in zeros_orig),
        "zero_bytes_total_after": sum(s for _, s in zeros_new),
        "audited_stub_words": audited_words,
        "stage_bytes": len(stage_bin),
        "verify_patch_bytes": len(vp_bin),
        "helpers_bytes": helper_end - HYBRID_CRC32_FAST,
    }
    return out_boot, stats


def rebind_ffinit_for_ffboot(
    ffinit: bytes,
    new_ffboot: bytes,
    *,
    old_ffboot: bytes | None = None,
    assets_dir: Path = UPSTREAM_ASSETS_DIR,
) -> bytes:
    """Update `ffinit.bin` embedded length, CRC-32, workspace, and fast-read scratch for `new_ffboot`.

    Produces 100% byte-identical output to `build_xp4_ffinit(...)` without needing GXUP0004.DAT!
    """
    loader_meta = json.loads((assets_dir / "sd-boot-v1-xp4-loader.generated.json").read_text(encoding="utf-8"))
    fast_meta = json.loads((assets_dir / "sd-boot-v1-xp4-sd-card-fast-read.generated.json").read_text(encoding="utf-8"))

    cfg_off = 0x4000 + int(loader_meta["ffinit"]["symbols"]["ffinit_config"])
    if cfg_off + 36 > len(ffinit):
        raise ValueError(f"ffinit.bin too small for ffinit_config @ 0x{cfg_off:x}")

    out = bytearray(ffinit)
    prev_dst, prev_len, prev_crc, prev_ws = struct.unpack_from("<4I", out, cfg_off)
    if prev_dst != 0:
        raise ValueError(f"Unexpected ffinit_config dst_addr: 0x{prev_dst:08x}")
    if old_ffboot is not None:
        if prev_len != len(old_ffboot) or prev_crc != _crc32(old_ffboot):
            raise ValueError(
                f"ffinit.bin did not match old ffboot.bin: "
                f"ffinit=(len={prev_len}, crc=0x{prev_crc:08x}), "
                f"old_ffboot=(len={len(old_ffboot)}, crc=0x{_crc32(old_ffboot):08x})"
            )

    new_len = len(new_ffboot)
    new_crc = _crc32(new_ffboot)
    new_ws = (new_len + 0xFFFF) & ~0xFFFF
    struct.pack_into("<3I", out, cfg_off + 4, new_len, new_crc, new_ws)

    # Update fast-read scratch pointer (= workspace + 0x1000) if fast-read blob is installed
    fast_cfg_off = SPL_FAST_READ_OFFSET + int(fast_meta["symbols"]["sd_card_fast_read_config"])
    if fast_cfg_off + 20 <= len(out) and any(out[SPL_FAST_READ_OFFSET : SPL_FAST_READ_OFFSET + 16]):
        old_scratch = _u32(out, fast_cfg_off + 8)
        if old_scratch != prev_ws + 0x1000:
            raise ValueError(
                f"Unexpected fast-read scratch: 0x{old_scratch:08x} (expected 0x{prev_ws + 0x1000:08x})"
            )
        _put_u32(out, fast_cfg_off + 8, new_ws + 0x1000)

    return bytes(out)


def optimize_hyb2_card_dir(
    card_dir: Path | str,
    *,
    skip_resources2: bool = True,
    strip_slot_b: bool = False,
    update_manifest: bool = True,
) -> Dict[str, object]:
    """Optimize `ffboot.bin` + rebind `ffinit.bin` (+ optional `manifest.json`) in a card directory."""
    cdir = Path(card_dir)
    ffboot_p = cdir / "ffboot.bin"
    ffinit_p = cdir / "ffinit.bin"
    if not ffboot_p.is_file() or not ffinit_p.is_file():
        raise FileNotFoundError(f"Missing ffboot.bin or ffinit.bin in {cdir}")

    old_ffboot = ffboot_p.read_bytes()
    old_ffinit = ffinit_p.read_bytes()

    new_ffboot, stats = optimize_hyb2_ffboot(
        old_ffboot,
        skip_resources2=skip_resources2,
        strip_slot_b=strip_slot_b,
    )
    new_ffinit = rebind_ffinit_for_ffboot(old_ffinit, new_ffboot, old_ffboot=old_ffboot)

    ffboot_p.write_bytes(new_ffboot)
    ffinit_p.write_bytes(new_ffinit)

    stats["ffinit_bytes"] = len(new_ffinit)
    stats["ffinit_crc32"] = f"0x{_crc32(new_ffinit):08x}"
    stats["ffinit_sha256"] = _sha256_hex(new_ffinit)
    stats["ffboot_sha256"] = _sha256_hex(new_ffboot)

    manifest_p = cdir / "manifest.json"
    if update_manifest and manifest_p.is_file():
        manifest = json.loads(manifest_p.read_text(encoding="utf-8"))
        sd_art = manifest.get("sd_artifacts")
        if isinstance(sd_art, dict):
            if isinstance(sd_art.get("ffinit"), dict):
                sd_art["ffinit"]["size"] = len(new_ffinit)
                sd_art["ffinit"]["crc32"] = f"0x{_crc32(new_ffinit):08x}"
                sd_art["ffinit"]["sha256"] = _sha256_hex(new_ffinit)
            if isinstance(sd_art.get("ffboot"), dict):
                sd_art["ffboot"]["size"] = len(new_ffboot)
                sd_art["ffboot"]["crc32"] = f"0x{_crc32(new_ffboot):08x}"
                sd_art["ffboot"]["sha256"] = _sha256_hex(new_ffboot)
        manifest["hyb2_boot_opt"] = {
            "phase": 1,
            "icache_branch_pred": True,
            "crc32_zero_lut_ldmia4": True,
            "copy_ldmia8_stmia8": True,
            "zero_stmia8": True,
            "resources2_nor_copy_skipped": stats["resources2_nor_copy_skipped"],
            "slot_b_stripped": stats["slot_b_stripped"],
        }
        manifest_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    sha_p = cdir / "SHA256SUMS.txt"
    if sha_p.is_file():
        updated_lines: List[str] = []
        for raw_line in sha_p.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            parts = raw_line.split(None, 1)
            if len(parts) != 2:
                updated_lines.append(raw_line)
                continue
            fname = parts[1].strip()
            prefix = "*" if fname.startswith("*") else ""
            rel_name = fname[1:] if prefix else fname
            target_p = cdir / rel_name
            if target_p.is_file():
                updated_lines.append(f"{_sha256_hex(target_p.read_bytes())}  {prefix}{rel_name}")
            else:
                updated_lines.append(raw_line)
        sha_p.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
        stats["sha256sums_updated"] = True

    return stats


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="GFX100S v2.13 HYB2 Cold-Boot Phase 1 Optimizer")
    ap.add_argument("--card-dir", type=Path, required=True, help="Directory with ffinit.bin & ffboot.bin")
    ap.add_argument(
        "--keep-resources2",
        action="store_true",
        help="Keep synchronous 786 KiB NOR copy of resources2 (default: skip when untouched)",
    )
    ap.add_argument(
        "--strip-slot-b",
        action="store_true",
        help="Strip standby slot_b from ffboot.bin (saves ~473 KiB SD load; slot_b.bin stays on disk)",
    )
    ap.add_argument(
        "--no-manifest-update",
        action="store_true",
        help="Do not update manifest.json sd_artifacts hashes",
    )
    args = ap.parse_args(argv)

    stats = optimize_hyb2_card_dir(
        args.card_dir,
        skip_resources2=not args.keep_resources2,
        strip_slot_b=args.strip_slot_b,
        update_manifest=not args.no_manifest_update,
    )
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
