#!/usr/bin/env python3
"""Pure-Python standalone HYB2 Hybrid Internal-NOR SD card packer for GFX100S 2.13.

SPDX-License-Identifier: GPL-3.0-only

Strictly Python 3.10+ stdlib (zero Rust/Cargo dependency, zero hardcoded paths,
zero Fujifilm proprietary firmware bytes). Produces ``ffinit.bin`` (with CMD18+SDMA
fast read + ROM fallback + instant early rear green LED) and ``ffboot.bin``
(compact ``HYB2`` Hybrid Internal-NOR fast-boot overlay with 3-tier identity and
patch-word safety gate + solid red LED halt on mismatch).

The XP4 SD-card fast-read binary asset under ``packer/assets/`` follows the
MIT-licensed fast-loader plan of ``xt3-cfw`` and the GPL-3.0 ``fujimod-recovery``
XP4 loader layout.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import struct
import zlib

from .dat_unpack import (
    ID_CHECK_1_ADDR,
    ID_CHECK_1_SHA256,
    ID_CHECK_1_SIZE,
    ID_CHECK_2_ADDR,
    ID_CHECK_2_SHA256,
    ID_CHECK_2_SIZE,
    OFFICIAL_DAT_OFFSET,
    OFFICIAL_DAT_SHA256,
    sha256_hex,
)

ASSETS_DIR = Path(__file__).resolve().parent / "assets"

# GFX100S 2.13 XP4 Setup & Boot ROM File API
SETUP_DAT_OFFSET = OFFICIAL_DAT_OFFSET  # 0x274
SETUP_ACTIVE_SIZE = 0x7400
SETUP_CODE_OFFSET = 0x800
SETUP_CODE_SIZE = 0x1AA0
SETUP_SLOT_SIZE = 0x20000
SETUP_FLASH_APERTURE = 0xF000_0000
SETUP_CONT_OFFSET = 0x7360
SETUP_CONT_ADDRESS = 0xF000_7360
SETUP_LINKED_SRAM_BASE = 0xFFF1_0000
FLASH_APERTURE_BYTES = 0x0800_0000

ROM_API_MOUNT = 0xFFF0_23D0
ROM_API_OPEN = 0xFFF0_2480
ROM_API_READ = 0xFFF0_25E4
ROM_API_CLOSE = 0xFFF0_27D8
ROM_API_LOAD_ADDR = 0xFFF1_0000
ROM_API_WORKSPACE = 0xFFF2_D800

TOPAZ_SD_HOST = 0xFFFC_4000
FAST_READ_OFFSET = 0x2000
FAST_READ_TEMPLATE = 0x4000
FAST_READ_SCRATCH_OFFSET = 0x1000
FAST_READ_SCRATCH_BYTES = 0x4000
FAST_READ_DDR_STACK = 0x400
FAST_READ_CONFIG_WORDS = 9

GFX100S_LED_DESC_ADDR = 0x015B_356C
GFX100S_GPIO_PORT14_ADDR = 0x0000_A6D8
GFX100S_GPIO_PORT14_DATA_ADDR = GFX100S_GPIO_PORT14_ADDR + 20
GFX100S_GPIO_BASE = 0xFFF4_1000

HYBRID_STUB_BASE = 0x0002_0000
HYBRID_META_MAX_BYTES = 0x0001_F000  # 0x00021000..0x0003FFFF (124 KiB)
HYBRID_MAGIC_HYB2 = 0x3242_5948      # "HYB2"
HYBRID_HDR_SIZE = 0x60

SLOT_A_BASE = 0x00E8_0000
SLOT_B_BASE = 0x00F8_0000
SLOT_MAX_BYTES = 0x0008_0000  # 512 KiB

# Audited ARMv7-A (Cortex-A7, soft-float, 0 NEON, 0 VFP, 0 UND) Hybrid Internal-NOR
# Fast Boot stub linked at 0x00020000 (1,792 bytes).
HYBRID_STUB_WORDS: tuple[int, ...] = (
    0xE1A0B00E, 0xE3004000, 0xE3404004, 0xE5945000, 0xE3056948, 0xE3436242, 0xE1550006, 0x1A000173,
    0xE5941004, 0xE3510060, 0x3A000170, 0xE241100C, 0xE284000C, 0xEB00018F, 0xE5945008, 0xE1500005,
    0x1A00016A, 0xE30056FC, 0xE3405002, 0xE3A06000, 0xE5856000, 0xE594200C, 0xE30F5000, 0xE3405001,
    0xE1520005, 0x8A000161, 0xE3011000, 0xE3401002, 0xE1A00004, 0xEB00016A, 0xE5940018, 0xE594201C,
    0xE3520000, 0x0A000003, 0xE0840000, 0xE3001000, 0xE34010E8, 0xEB000162, 0xE5940020, 0xE5942024,
    0xE3520000, 0x0A000003, 0xE0840000, 0xE3001000, 0xE34010F8, 0xEB00015A, 0xF57FF04F, 0xE3A00000,
    0xE1A0E00B, 0xE301C5DC, 0xE340C000, 0xE12FFF1C, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE92D4FF0, 0xEBFF8426, 0xE28F0F4A, 0xEB000020, 0xE28F0F4D, 0xEB00001E, 0xE28F0D05, 0xEB00001C,
    0xE3005000, 0xE340508E, 0xE3007000, 0xE34071DC, 0xE3004000, 0xE340400C, 0xE3540000, 0x0A00000D,
    0xE3A06802, 0xE1540006, 0x31A06004, 0xE1A00007, 0xEBFFA191, 0xE1A01000, 0xE1A00005, 0xE1A02006,
    0xE3A03000, 0xEBFF9CBB, 0xE0855006, 0xE0877006, 0xE0444006, 0xEAFFFFEF, 0xE3003008, 0xE34030E2,
    0xE3A02001, 0xE5832000, 0xF57FF04F, 0xE3A00000, 0xE8BD8FF0, 0xE92D47F0, 0xE1A09000, 0xE3A08001,
    0xE5991008, 0xE3510000, 0x0A000003, 0xE5990004, 0xE3A02000, 0xEBFF89B3, 0xE1A08000, 0xE30B33DC,
    0xE3403000, 0xE5935000, 0xE599700C, 0xE5994010, 0xE5990000, 0xE1A01005, 0xEBFF89BF, 0xE3A06802,
    0xE1540006, 0x3A00000C, 0xE1A00007, 0xEBFFA16A, 0xE1A01000, 0xE1A00005, 0xE3A02802, 0xE3A03000,
    0xEBFF9C94, 0xE2855802, 0xE2877802, 0xE1A00006, 0xEBFF89EB, 0xE2866802, 0xEAFFFFF0, 0xEBFF89F0,
    0xE3580000, 0x1A000002, 0xEBFF899E, 0xE3500000, 0x0AFFFFFC, 0xE8BD87F0, 0x01F28000, 0x028EE000,
    0x01305000, 0x00620000, 0x00540000, 0x03BF3000, 0x00000000, 0x00000000, 0x00B60000, 0x004C0000,
    0x001E0000, 0x00000000, 0x00000000, 0x01900000, 0x00360000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE92D4030, 0xE3A04004, 0xE30C523C, 0xE3405000, 0xEBFF89C8, 0xF57FF04F, 0xE2544001, 0x0A000003,
    0xE5950000, 0xE3500002, 0x0AFFFFFC, 0xEAFFFFF7, 0xE8BD8030, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000, 0xE320F000,
    0xE1A08000, 0xE1A09001, 0xE1A0A003, 0xEE100FB0, 0xE2100003, 0x1A000066, 0xE3014000, 0xE3404002,
    0xE5945000, 0xE3056948, 0xE3436242, 0xE1550006, 0x1A00006E, 0xE5940028, 0xE594202C, 0xE5941030,
    0xE0841001, 0xEB00007C, 0xE3500000, 0x1A000067, 0xE5940034, 0xE5942038, 0xE594103C, 0xE0841001,
    0xEB000075, 0xE3500000, 0x1A000060, 0xE5945010, 0xE5946040, 0xE0846006, 0xE1A07005, 0xE1A0C006,
    0xE3570000, 0x0A000007, 0xE59C0000, 0xE59C1004, 0xE5902000, 0xE1520001, 0x1A000054, 0xE28CC00C,
    0xE2477001, 0xEAFFFFF5, 0xE5947048, 0xE594B04C, 0xE084B00B, 0xE3A01000, 0xE3570000, 0x0A000009,
    0xE59B0000, 0xE59B2004, 0xE3520000, 0x0A000002, 0xE4801004, 0xE2422004, 0xEAFFFFFA, 0xE28BB008,
    0xE2477001, 0xEAFFFFF3, 0xE5947014, 0xE594B044, 0xE084B00B, 0xE3570000, 0x0A000007, 0xE59B1000,
    0xE59B2004, 0xE59B0008, 0xE0840000, 0xEB000044, 0xE28BB00C, 0xE2477001, 0xEAFFFFF5, 0xE1A07005,
    0xE1A0C006, 0xE3570000, 0x0A000006, 0xE59C0000, 0xE59C1008, 0xE5801000, 0xEE070F3A, 0xE28CC00C,
    0xE2477001, 0xEAFFFFF6, 0xE3000000, 0xE3400086, 0xE3001000, 0xE340108A, 0xEB000041, 0xE3000000,
    0xE34000E8, 0xE3001000, 0xE34010F0, 0xEB00003C, 0xE3000000, 0xE34000F8, 0xE3001000, 0xE3401100,
    0xEB000037, 0xE3A00000, 0xF57FF04F, 0xEE070F15, 0xF57FF04F, 0xF57FF06F, 0xE30056FC, 0xE3405002,
    0xE3A06001, 0xE5856000, 0xF57FF04F, 0xE320F004, 0xEA00000A, 0xE30056FC, 0xE3405002, 0xE5956000,
    0xE3560001, 0x1320F002, 0x1AFFFFFB, 0xE3A00000, 0xF57FF04F, 0xEE070F15, 0xF57FF04F, 0xF57FF06F,
    0xE1A00008, 0xE1A01009, 0xE1A0300A, 0xE12FFF13, 0xE3010384, 0xE34F0FF4, 0xE300100C, 0xE340100C,
    0xE5801000, 0xE3010380, 0xE34F0FF4, 0xE3001004, 0xE340100C, 0xE5801000, 0xF57FF04F, 0xE320F002,
    0xEAFFFFFD, 0xE3520000, 0x012FFF1E, 0xE4903004, 0xE4813004, 0xE2422004, 0xEAFFFFF9, 0xE3520000,
    0x03A00000, 0x012FFF1E, 0xE4903004, 0xE491C004, 0xE153000C, 0x13A00001, 0x112FFF1E, 0xE2422004,
    0xEAFFFFF5, 0xE1500001, 0x012FFF1E, 0xEE070F3A, 0xE2800020, 0xEAFFFFFA, 0xE92D4030, 0xE3E02000,
    0xE28F4034, 0xE3510000, 0x0A000009, 0xE4D03001, 0xE0222003, 0xE202500F, 0xE7945105, 0xE0252222,
    0xE202500F, 0xE7945105, 0xE0252222, 0xE2511001, 0xEAFFFFF3, 0xE1E00002, 0xE8BD8030, 0x00000000,
    0x1DB71064, 0x3B6E20C8, 0x26D930AC, 0x76DC4190, 0x6B6B51F4, 0x4DB26158, 0x5005713C, 0xEDB88320,
    0xF00F9344, 0xD6D6A3E8, 0xCB61B38C, 0x9B64C2B0, 0x86D3D2D4, 0xA00AE278, 0xBDBDF21C, 0x00000000,
)


@dataclass(frozen=True)
class OverlayRegion:
    name: str
    address: int
    data: bytes


@dataclass(frozen=True)
class PatchWord:
    name: str
    address: int
    old: int
    new: int


@dataclass(frozen=True)
class ModOverlay:
    regions: list[OverlayRegion]
    edits: list[PatchWord]


def xp4_crc32(data: bytes | bytearray | memoryview) -> int:
    return zlib.crc32(data) & 0xFFFFFFFF


def _u32(buf: bytes | bytearray, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _put_u32(buf: bytearray, off: int, val: int) -> None:
    struct.pack_into("<I", buf, off, val & 0xFFFFFFFF)


def _align4(data: bytes) -> bytes:
    rem = len(data) & 3
    return data if rem == 0 else data + b"\x00" * (4 - rem)


def _arm_branch_cond(pc: int, target: int, cond: int, link: bool) -> int:
    delta = target - (pc + 8)
    if (delta & 3) != 0 or not (-(1 << 25) <= delta < (1 << 25)):
        raise ValueError(f"ARM branch out of range: {pc:#x} -> {target:#x}")
    op = 0x0B00_0000 if link else 0x0A00_0000
    return ((cond & 0xF) << 28) | op | ((delta >> 2) & 0x00FF_FFFF)


def _arm_branch(pc: int, target: int, link: bool) -> int:
    return _arm_branch_cond(pc, target, 0xE, link)


def _decode_branch(code: bytes | bytearray, at: int, opcode_hi: int) -> int:
    w = _u32(code, at)
    if (w >> 24) != opcode_hi:
        raise ValueError(f"Unexpected A32 branch opcode at {at:#x}: {w:#010x}")
    raw = w & 0x00FF_FFFF
    if raw & 0x0080_0000:
        raw -= 0x0100_0000
    target = at + 8 + (raw << 2)
    if not (0 <= target < len(code)):
        raise ValueError(f"A32 branch outside image at {at:#x} -> {target:#x}")
    return target


def _mov_half(word: int, reg: int, top: bool) -> int | None:
    expect = (0xE340_0000 if top else 0xE300_0000) | (reg << 12)
    if (word & 0xFFF0_F000) != expect:
        return None
    return ((word >> 4) & 0xF000) | (word & 0x0FFF)


def _replace_mov_imm16(word: int, value16: int) -> int:
    v = value16 & 0xFFFF
    return (word & ~0x000F_0FFF) | ((v & 0xF000) << 4) | (v & 0x0FFF)


def _parse_hex_int(val: str) -> int:
    s = val.strip()
    return int(s, 16) if s.lower().startswith("0x") else int(s, 0)


def load_mod_overlay(manifest_path: Path | str) -> ModOverlay:
    """Load and SHA-256 verify a mod bundle ``manifest.json``."""
    mpath = Path(manifest_path)
    raw = json.loads(mpath.read_text(encoding="utf-8"))
    if raw.get("firmware_sha256") != OFFICIAL_DAT_SHA256:
        raise ValueError("Mod manifest firmware_sha256 does not match GFX100S 2.13.")
    base_dir = mpath.parent
    regions: list[OverlayRegion] = []
    for reg in raw.get("regions", []):
        data = (base_dir / reg["file"]).read_bytes()
        expected_size = int(reg["size"])
        expected_sha = str(reg["sha256"])
        if len(data) != expected_size or sha256_hex(data) != expected_sha:
            raise ValueError(f"Mod payload {reg['file']} failed size/SHA-256 verification")
        regions.append(
            OverlayRegion(
                name=str(reg["file"]),
                address=_parse_hex_int(str(reg["address"])),
                data=data,
            )
        )
    edits: list[PatchWord] = []
    for w in raw.get("words", []):
        edits.append(
            PatchWord(
                name=str(w["name"]),
                address=_parse_hex_int(str(w["address"])),
                old=_parse_hex_int(str(w["old"])),
                new=_parse_hex_int(str(w["new"])),
            )
        )
    return ModOverlay(regions=regions, edits=edits)


def _load_asset_pair(stem: str) -> tuple[bytes, dict]:
    bin_bytes = (ASSETS_DIR / f"{stem}.generated.bin").read_bytes()
    meta = json.loads((ASSETS_DIR / f"{stem}.generated.json").read_text(encoding="utf-8"))
    return bin_bytes, meta


def verified_green_led_writes(stock_ram: bytes | bytearray) -> list[tuple[int, int, int]]:
    """Verify GFX100S 2.13 LED descriptors and return the 10 Topaz GPIO writes."""
    pads: list[tuple[int, int, int]] = []
    for idx in range(2):
        off = GFX100S_LED_DESC_ADDR + idx * 20
        kind, pad_id, pol, z0, z1 = struct.unpack_from("<5I", stock_ram, off)
        if kind != 0 or z0 != 0 or z1 != 0 or pol > 1:
            raise ValueError(f"Unexpected GFX100S LED descriptor #{idx} at {off:#x}")
        pads.append((pad_id >> 16, pad_id & 0xFFFF, pol))
    if pads != [(14, 3, 1), (14, 2, 1)]:
        raise ValueError(f"Unexpected GFX100S LED pins: {pads}")

    ext = _u32(stock_ram, GFX100S_GPIO_PORT14_ADDR)
    mux0 = _u32(stock_ram, GFX100S_GPIO_PORT14_ADDR + 4)
    ctrl = _u32(stock_ram, GFX100S_GPIO_PORT14_ADDR + 12)
    direction = _u32(stock_ram, GFX100S_GPIO_PORT14_ADDR + 16)
    data = _u32(stock_ram, GFX100S_GPIO_PORT14_ADDR + 20)
    if (
        (ext & 0x0000_00F0) != 0
        or ((mux0 >> 16) & 0x00F0) != 0x00F0
        or (mux0 & 0x00F0) != 0
        or ((ctrl >> 16) & 0x000C) != 0x000C
        or ((direction >> 16) & 0x000C) != 0x000C
        or (direction & 0x000C) != 0x000C
        or ((data >> 16) & 0x000C) != 0x000C
    ):
        raise ValueError("GFX100S Port 14 loader GPIO record failed LED verification")

    writes: list[tuple[int, int, int]] = []
    for index in (1, 0):
        port, pin, pol = pads[index]
        bit = 1 << pin
        mux_mask = 3 << (2 * (pin % 8))
        gpio = GFX100S_GPIO_BASE + port * 64
        high = pol if index == 0 else (1 - pol)
        writes.extend(
            [
                (gpio + 24, 3 << (2 * pin), 0),
                (gpio + 12 + 4 * (pin // 8), 0, mux_mask << 16),
                (gpio + 8, 0, (bit << 16) | (ctrl & bit)),
                (gpio, 0, (bit << 16) | (high << pin)),
                (gpio + 4, 0, (bit << 16) | bit),
            ]
        )
    return writes


def build_hybrid_nor_boot_image(
    inverted_dat: bytes,
    stock_ram: bytes | bytearray,
    overlay: ModOverlay,
) -> bytes:
    """Build compact HYB2 Hybrid Internal-NOR fast-boot ``ffboot.bin``."""
    loader = bytearray(inverted_dat[0x0002_0274:0x0006_0274])
    if _u32(loader, 0xB3D8) != 1:
        raise ValueError("Hybrid NOR loader expects unmodified stock mode_flag (0xB3D8) == 1")

    hooks = (
        (GFX100S_GPIO_PORT14_DATA_ADDR, 0xFFFF_0000, 0xFFFF_0008, "preserve green LED latch P14.3"),
        (0x0000_0154, 0x0B00_0520, _arm_branch_cond(0x0000_0154, HYBRID_STUB_BASE, 0x0, True), "hook 0x154 -> hybrid_stage_and_unpack"),
        (0x0000_0678, 0xEB00_02C9, _arm_branch_cond(0x0000_0678, HYBRID_STUB_BASE + 0x100, 0xE, True), "hook 0x678 -> hybrid_unpack_all_nor"),
        (0x0000_10F0, 0xEB00_0650, _arm_branch_cond(0x0000_10F0, HYBRID_STUB_BASE + 0x300, 0xE, True), "hook 0x10F0 -> hybrid_core3_lz_loop"),
        (0x0000_0180, 0xE1A0_F003, _arm_branch_cond(0x0000_0180, HYBRID_STUB_BASE + 0x400, 0xE, False), "hook 0x180 -> hybrid_verify_and_patch"),
    )
    for addr, old_w, new_w, what in hooks:
        actual = _u32(loader, addr)
        if actual != old_w:
            raise ValueError(
                f"Hybrid loader hook '{what}' at {addr:#x}: got {actual:#010x}, expected {old_w:#010x}"
            )
        _put_u32(loader, addr, new_w)

    stub_bytes = struct.pack(f"<{len(HYBRID_STUB_WORDS)}I", *HYBRID_STUB_WORDS)
    if any(b not in (0x00, 0xFF) for b in loader[HYBRID_STUB_BASE:0x0004_0000]):
        raise ValueError("Unexpected non-padding bytes in loader 0x00020000..0x0003FFFF")
    loader[HYBRID_STUB_BASE : HYBRID_STUB_BASE + len(stub_bytes)] = stub_bytes

    for edit in overlay.edits:
        actual = _u32(stock_ram, edit.address)
        if actual != edit.old:
            raise ValueError(
                f"Hybrid patch '{edit.name}' at {edit.address:#010x}: "
                f"stock RAM has {actual:#010x}, manifest old is {edit.old:#010x}"
            )

    slot_a = b""
    slot_b = b""
    nonslot: list[tuple[int, bytes]] = []
    for reg in overlay.regions:
        aligned = _align4(reg.data)
        if reg.address == SLOT_A_BASE:
            slot_a = aligned
        elif reg.address == SLOT_B_BASE:
            slot_b = aligned
        else:
            nonslot.append((reg.address, aligned))
    if len(slot_a) > SLOT_MAX_BYTES or len(slot_b) > SLOT_MAX_BYTES:
        raise ValueError("Slot A or Slot B exceeds 512 KiB arena")

    zeros: list[tuple[int, int]] = [(0x0086_0000, 0x0004_0000)]
    if len(slot_a) < SLOT_MAX_BYTES:
        zeros.append((SLOT_A_BASE + len(slot_a), SLOT_MAX_BYTES - len(slot_a)))
    if len(slot_b) < SLOT_MAX_BYTES:
        zeros.append((SLOT_B_BASE + len(slot_b), SLOT_MAX_BYTES - len(slot_b)))
    zeros.append((0x0008_5520, 0x001E_0000 - 0x0008_5520))
    zeros.append((0x008E_0000 + 0x000A_3EC0, 0x000C_0000 - 0x000A_3EC0))

    id1 = bytes(stock_ram[ID_CHECK_1_ADDR : ID_CHECK_1_ADDR + ID_CHECK_1_SIZE])
    id2 = bytes(stock_ram[ID_CHECK_2_ADDR : ID_CHECK_2_ADDR + ID_CHECK_2_SIZE])
    if sha256_hex(id1) != ID_CHECK_1_SHA256 or sha256_hex(id2) != ID_CHECK_2_SHA256:
        raise ValueError("Stock RAM identity checks failed before packing HYB2")

    meta = bytearray(HYBRID_HDR_SIZE)
    id1_off = len(meta)
    meta += id1
    id2_off = len(meta)
    meta += id2
    patches_off = len(meta)
    for edit in overlay.edits:
        meta += struct.pack("<3I", edit.address, edit.old, edit.new)
    zeros_off = len(meta)
    for z_addr, z_sz in zeros:
        meta += struct.pack("<2I", z_addr, z_sz)
    regions_off = len(meta)
    meta += b"\x00" * (len(nonslot) * 12)
    reg_entries: list[tuple[int, int, int]] = []
    for r_addr, r_data in nonslot:
        data_off = len(meta)
        meta += r_data
        reg_entries.append((r_addr, len(r_data), data_off))
    for idx, (r_addr, r_sz, r_off) in enumerate(reg_entries):
        struct.pack_into("<3I", meta, regions_off + idx * 12, r_addr, r_sz, r_off)

    meta_copy_bytes = len(meta)
    if meta_copy_bytes > HYBRID_META_MAX_BYTES:
        raise ValueError(
            f"HYB2 meta block {meta_copy_bytes} B exceeds "
            f"0x00021000..0x0003FFFF ({HYBRID_META_MAX_BYTES} B)"
        )

    payload = meta
    slot_a_off = len(payload)
    payload += slot_a
    slot_b_off = len(payload)
    payload += slot_b
    payload_total = len(payload)

    hdr_words = (
        HYBRID_MAGIC_HYB2,
        payload_total,
        0,
        meta_copy_bytes,
        len(overlay.edits),
        len(nonslot),
        slot_a_off,
        len(slot_a),
        slot_b_off,
        len(slot_b),
        ID_CHECK_1_ADDR,
        ID_CHECK_1_SIZE,
        id1_off,
        ID_CHECK_2_ADDR,
        ID_CHECK_2_SIZE,
        id2_off,
        patches_off,
        regions_off,
        len(zeros),
        zeros_off,
    )
    struct.pack_into("<20I", payload, 0, *hdr_words)
    _put_u32(payload, 0x08, xp4_crc32(memoryview(payload)[0x0C:]))

    loader += payload
    boot = bytes(loader)
    verify_hybrid_ffboot(boot)
    return boot


def verify_hybrid_ffboot(boot: bytes) -> None:
    """Independently verify HYB2 magic, length, IEEE CRC-32, and identity checks."""
    if len(boot) < 0x0004_0000 + HYBRID_HDR_SIZE:
        raise ValueError("Hybrid ffboot.bin too small")
    payload = boot[0x0004_0000:]
    magic = _u32(payload, 0x00)
    if magic != HYBRID_MAGIC_HYB2:
        raise ValueError(f"Hybrid ffboot.bin bad magic: {magic:#010x}")
    total = _u32(payload, 0x04)
    if total != len(payload):
        raise ValueError(f"Hybrid ffboot.bin length mismatch: hdr={total}, actual={len(payload)}")
    expected_crc = _u32(payload, 0x08)
    actual_crc = xp4_crc32(memoryview(payload)[0x0C:])
    if expected_crc != actual_crc:
        raise ValueError(
            f"Hybrid ffboot.bin CRC-32 mismatch: hdr={expected_crc:#010x}, actual={actual_crc:#010x}"
        )
    id1_off = _u32(payload, 0x30)
    id2_off = _u32(payload, 0x3C)
    s1 = sha256_hex(payload[id1_off : id1_off + ID_CHECK_1_SIZE])
    s2 = sha256_hex(payload[id2_off : id2_off + ID_CHECK_2_SIZE])
    if s1 != ID_CHECK_1_SHA256 or s2 != ID_CHECK_2_SHA256:
        raise ValueError("Hybrid ffboot.bin embedded identity_checks SHA-256 mismatch")


def _find_branch_site(
    image: bytearray, base: int, fn_start: int, fn_end: int, target: int, link: bool
) -> int:
    op = 0x0B00_0000 if link else 0x0A00_0000
    sites: list[int] = []
    addr = fn_start
    while addr < fn_end:
        at = addr - base
        if at < FAST_READ_TEMPLATE or at + 4 > len(image):
            raise ValueError("FFINIT function outside template bounds")
        w = _u32(image, at)
        if (w & 0xFF00_0000) == (0xE000_0000 | op):
            raw = w & 0x00FF_FFFF
            if raw & 0x0080_0000:
                raw -= 0x0100_0000
            dest = (addr + 8 + (raw << 2)) & 0xFFFFFFFF
            if dest == target:
                sites.append(at)
        addr += 4
    if len(sites) != 1:
        raise ValueError(f"Expected unique branch to {target:#x} in {fn_start:#x}..{fn_end:#x}, got {len(sites)}")
    return sites[0]


def _install_fast_read(
    output: bytearray,
    base: int,
    code_size: int,
    *,
    rom_read: int,
    workspace: int,
    crc_table: int,
    expected_crc32: int,
    template_crc32: int,
    ffinit_load: tuple[int, int],
    ffinit_dram_ready: tuple[int, int],
    ffinit_enter_ram: int,
) -> dict[str, int]:
    prog_bytes, meta = _load_asset_pair("sd-boot-v1-xp4-sd-card-fast-read")
    if meta["schema"] != 1 or meta["size"] != len(prog_bytes):
        raise ValueError("Invalid SD card fast read layout")
    syms: dict[str, int] = meta["symbols"]
    placed = {k: base + FAST_READ_OFFSET + v for k, v in syms.items()}

    if code_size + FAST_READ_DDR_STACK > FAST_READ_OFFSET or FAST_READ_OFFSET + len(prog_bytes) > FAST_READ_TEMPLATE:
        raise ValueError("SD card fast read does not fit FFINIT zero gap")
    if len(output) <= FAST_READ_TEMPLATE or any(output[FAST_READ_OFFSET : FAST_READ_OFFSET + len(prog_bytes)]):
        raise ValueError("FFINIT zero gap is occupied")

    scratch = workspace + FAST_READ_SCRATCH_OFFSET
    if (scratch & 511) != 0 or scratch + FAST_READ_SCRATCH_BYTES > (1 << 32):
        raise ValueError("Invalid SD card fast read scratch")

    program = bytearray(prog_bytes)
    cfg_off = syms["sd_card_fast_read_config"]
    if any(program[cfg_off : cfg_off + FAST_READ_CONFIG_WORDS * 4]):
        raise ValueError("SD card fast read configuration is occupied")
    load_word = syms["sd_card_fast_read_ffinit_load"]
    enter_word = syms["sd_card_fast_read_ffinit_enter_ram"]
    if any(program[load_word : load_word + 4]) or any(program[enter_word : enter_word + 4]):
        raise ValueError("SD card fast read continuation words are occupied")

    for at in meta["fixups"]:
        val = _u32(program, at)
        if val >= len(program):
            raise ValueError("SD card fast read fixup outside program")
        _put_u32(program, at, val + base + FAST_READ_OFFSET)

    for idx, val in enumerate((TOPAZ_SD_HOST, rom_read, scratch, crc_table, expected_crc32)):
        _put_u32(program, cfg_off + idx * 4, val)
    _put_u32(program, load_word, ffinit_load[0])
    _put_u32(program, enter_word, ffinit_enter_ram)

    load_branch = _find_branch_site(
        output, base, ffinit_dram_ready[0], ffinit_dram_ready[1], ffinit_load[0], False
    )
    enter_call = _find_branch_site(
        output, base, ffinit_load[0], ffinit_load[1], ffinit_enter_ram, True
    )
    output[FAST_READ_OFFSET : FAST_READ_OFFSET + len(program)] = program
    _put_u32(output, load_branch, _arm_branch(base + load_branch, placed["sd_card_fast_read_entry"], False))
    _put_u32(output, enter_call, _arm_branch(base + enter_call, placed["sd_card_fast_read_enter_ram"], True))

    crc_site = template_crc32 - base
    if crc_site < FAST_READ_TEMPLATE or crc_site + 4 > len(output) or (crc_site & 3) != 0:
        raise ValueError("FFINIT CRC32 routine outside template")
    _put_u32(output, crc_site, _arm_branch(template_crc32, placed["sd_card_fast_read_crc32"], False))
    return placed


def _attach_early_green_led(
    ffinit_buf: bytearray,
    led_writes: list[tuple[int, int, int]],
    loader_syms: dict[str, int],
    loader_text: bytes,
) -> None:
    # Find unique primary FFINIT prepare branch (indicator_entry)
    calls: list[int] = []
    for site in range(loader_syms["ffinit_entry"], loader_syms["ffinit_dram_ready"], 4):
        if (_u32(loader_text, site) >> 24) == 0xEA:
            if _decode_branch(loader_text, site, 0xEA) == loader_syms["ffinit_prepare"]:
                calls.append(site)
    if len(calls) != 1:
        raise ValueError("No unique primary FFINIT prepare branch")
    entry = 0x4000 + calls[0]
    limit = ((ROM_API_WORKSPACE - SETUP_LINKED_SRAM_BASE) & ~0xFFF) - 0x1000

    prog_bytes, layout = _load_asset_pair("early-led-arm")
    cfg = int(layout["config"])
    resume = int(layout["resume"])
    if (
        layout["schema"] != 1
        or layout["size"] != len(prog_bytes)
        or layout["capacity"] != 24
        or resume + 16 > cfg
        or cfg + 292 > len(prog_bytes)
        or not (1 <= len(led_writes) <= 24)
    ):
        raise ValueError("Invalid early LED layout")
    if any(prog_bytes[cfg : cfg + 292]):
        raise ValueError("Early LED configuration is occupied")

    at = (len(ffinit_buf) + 3) & ~3
    if at + len(prog_bytes) > limit:
        raise ValueError("Early LED exceeds first-stage reservation")
    first = _u32(ffinit_buf, entry)
    if (first >> 24) != 0xEA:
        raise ValueError(f"Unexpected first-stage entry instruction at {entry:#x}: {first:#010x}")
    raw = first & 0x00FF_FFFF
    if raw & 0x0080_0000:
        raw -= 0x0100_0000
    offset = entry + 8 + (raw << 2)
    if not (0 <= offset < len(ffinit_buf)):
        raise ValueError("First-stage branch escapes image")
    target = (ROM_API_LOAD_ADDR + offset) & 0xFFFFFFFF

    led_prog = bytearray(prog_bytes)
    _put_u32(led_prog, cfg, len(led_writes))
    for i, (addr, clear, value) in enumerate(led_writes):
        if not (0xF000_0000 <= addr < 0xFFFF_F000 and (addr & 3) == 0):
            raise ValueError(f"Invalid early LED register {addr:#x}")
        struct.pack_into("<3I", led_prog, cfg + 4 + i * 12, addr, clear, value)
    _put_u32(led_prog, resume, 0xE1A0_0000)
    _put_u32(led_prog, resume + 8, target)
    _put_u32(led_prog, resume + 12, 0)

    if len(ffinit_buf) < at:
        ffinit_buf += b"\x00" * (at - len(ffinit_buf))
    ffinit_buf += led_prog
    _put_u32(ffinit_buf, entry, _arm_branch(entry, at, False))


def build_xp4_ffinit(
    inverted_dat: bytes,
    payload: bytes,
    led_writes: list[tuple[int, int, int]] | None = None,
    *,
    fast_read: bool = True,
) -> bytes:
    """Build ``ffinit.bin`` bound to the exact length and CRC-32 of ``payload``."""
    loader_blob, loader_meta = _load_asset_pair("sd-boot-v1-xp4-loader")
    ff = loader_meta["ffinit"]
    syms: dict[str, int] = ff["symbols"]
    text = loader_blob[ff["text"]["offset"] : ff["text"]["offset"] + ff["text"]["size"]]
    suffix_bytes = loader_blob[ff["suffix"]["offset"] : ff["suffix"]["offset"] + ff["suffix"]["size"]]

    prefix = inverted_dat[SETUP_DAT_OFFSET : SETUP_DAT_OFFSET + SETUP_ACTIVE_SIZE]
    header_count = _u32(prefix, 0x14)
    if header_count > 0xFD:
        raise ValueError("Invalid XP4 header operation count")
    update_end = SETUP_FLASH_APERTURE + min(len(inverted_dat) - SETUP_DAT_OFFSET, FLASH_APERTURE_BYTES)

    def is_update_storage(val: int) -> bool:
        return SETUP_FLASH_APERTURE <= val < update_end

    for idx in range(header_count):
        encoded = _u32(prefix, 0x18 + idx * 8)
        if (encoded & 3) != 3 and is_update_storage(encoded & ~3):
            raise ValueError("XP4 header operation accesses internal storage")

    code = prefix[SETUP_CODE_OFFSET : SETUP_CODE_OFFSET + SETUP_CODE_SIZE]
    data_start = SETUP_CODE_OFFSET + SETUP_CODE_SIZE
    original_data = prefix[data_start:SETUP_CONT_OFFSET]

    base = ROM_API_LOAD_ADDR
    stack = (base + (ROM_API_WORKSPACE - SETUP_LINKED_SRAM_BASE)) & ~0xFFF
    region = base + 0x4000
    data_address = region + syms["ffinit_setup_data"]
    source_data = SETUP_FLASH_APERTURE + data_start
    data_end = SETUP_FLASH_APERTURE + SETUP_CONT_OFFSET

    def relocate(val: int) -> int:
        if not (source_data <= val < data_end):
            raise ValueError(f"DDR flash reference outside extracted data: {val:#x}")
        return data_address + (val - source_data)

    data = bytearray(original_data)
    for at in range(0, len(data), 4):
        val = _u32(data, at)
        if not is_update_storage(val):
            continue
        relocated = relocate(val)
        if at < 4:
            raise ValueError("Unbounded DDR table pointer")
        count = _u32(data, at - 4)
        off = val - source_data
        if not (0 < count <= 0x400 and off + count * 8 <= len(data)):
            raise ValueError("DDR pointer is not a bounded register table")
        for row in range(count):
            reg_addr = _u32(original_data, off + row * 8)
            if not (0xF000_0000 <= reg_addr < 0xFFFF_F000):
                raise ValueError(f"Invalid DDR register address: {reg_addr:#x}")
        _put_u32(data, at, relocated)

    total_raw = 0x4000 + syms["ffinit_setup_data"] + len(data) + len(suffix_bytes)
    final_size = ((total_raw + 3) & ~3) + 16
    output = bytearray(final_size)
    if base + len(output) > stack - 0x1000:
        raise ValueError("FFINIT overlaps ROM workspace or stack")

    output[: len(code)] = code
    output[0x4000 : 0x4000 + len(text)] = text

    target = memoryview(output)[0x4000:]
    crc_tbl_off = syms["ffinit_crc_table"]
    for idx in range(256):
        val = idx
        for _ in range(8):
            val = (val >> 1) ^ (0xEDB8_8320 if (val & 1) else 0)
        struct.pack_into("<I", target, crc_tbl_off + idx * 4, val)

    workspace = (len(payload) + 0xFFFF) & ~0xFFFF
    if fast_read:
        _, fast_meta = _load_asset_pair("sd-boot-v1-xp4-sd-card-fast-read")
        fast_read_addr = base + FAST_READ_OFFSET + int(fast_meta["symbols"]["sd_card_fast_read"])
    else:
        fast_read_addr = ROM_API_READ

    cfg_vals = (
        0,
        len(payload),
        xp4_crc32(payload),
        workspace,
        ROM_API_MOUNT,
        ROM_API_OPEN,
        fast_read_addr,
        ROM_API_CLOSE,
        data_address,
    )
    cfg_off = syms["ffinit_config"]
    struct.pack_into(f"<{len(cfg_vals)}I", target, cfg_off, *cfg_vals)

    bh_off = syms["ffinit_boot_header"]
    target[bh_off : bh_off + 0x800] = prefix[:0x800]
    sd_off = syms["ffinit_setup_data"]
    target[sd_off : sd_off + len(data)] = data
    suf_off = sd_off + len(data)
    target[suf_off : suf_off + len(suffix_bytes)] = suffix_bytes
    del target

    for at, kind, val in ff["fixups"]:
        if val == -1:
            addr = stack
        elif val == -2:
            addr = base + 4
        else:
            shifted = val + len(data) - 4 if val >= sd_off + 4 else val
            addr = region + shifted
        old_w = _u32(output, 0x4000 + at)
        if kind == 2:
            new_w = addr
        elif kind == 43:
            new_w = _replace_mov_imm16(old_w, addr & 0xFFFF)
        elif kind == 44:
            new_w = _replace_mov_imm16(old_w, (addr >> 16) & 0xFFFF)
        else:
            raise ValueError(f"Unknown fixup kind {kind}")
        _put_u32(output, 0x4000 + at, new_w)

    refs = 0
    literals: list[tuple[int, int]] = []
    for at in range(0, len(code), 4):
        low = _u32(code, at)
        if SETUP_FLASH_APERTURE <= low < SETUP_FLASH_APERTURE + SETUP_SLOT_SIZE:
            literals.append((at, low))
        if (low >> 28) != 0xF and (low & 0x0F7F_0000) == 0x051F_0000:
            disp = low & 0xFFF
            lit = at + 8 + (disp if (low & 0x0080_0000) else -disp)
            if lit < 0 or lit + 4 > len(code) or (lit & 3) != 0:
                raise ValueError("DDR literal load outside extracted code")
            val = _u32(code, lit)
            if is_update_storage(val) and not (lit == 0xA0 and val == SETUP_CONT_ADDRESS):
                raise ValueError("DDR literal load refers to internal storage")
        if at + 8 <= len(code):
            high = _u32(code, at + 4)
            if (low >> 28) == (high >> 28):
                reg = (low >> 12) & 0xF
                lo_h = _mov_half((low & 0x0FFF_FFFF) | 0xE000_0000, reg, False)
                hi_h = _mov_half((high & 0x0FFF_FFFF) | 0xE000_0000, reg, True)
                if lo_h is not None and hi_h is not None:
                    val = lo_h | (hi_h << 16)
                    if is_update_storage(val):
                        new_val = relocate(val)
                        _put_u32(output, at, _replace_mov_imm16(low, new_val & 0xFFFF))
                        _put_u32(output, at + 4, _replace_mov_imm16(high, (new_val >> 16) & 0xFFFF))
                        refs += 1

    if refs == 0 or literals != [(0xA0, SETUP_CONT_ADDRESS)]:
        raise ValueError("DDR setup has unexpected flash literals or no data references")
    if _u32(output, 0) != 0xF101_0000:
        raise ValueError("DDR entry differs")

    dest = 0x4000 + syms["ffinit_entry"]
    _put_u32(output, 0, _arm_branch(0, dest, False))
    _put_u32(output, 0xA0, region + syms["ffinit_dram_ready"])

    if fast_read:
        def fn_range(name: str) -> tuple[int, int]:
            start = syms[name]
            end = min(v for v in syms.values() if v > start)
            return (region + start, region + end)

        fast_placed = _install_fast_read(
            output,
            base,
            len(code),
            rom_read=ROM_API_READ,
            workspace=workspace,
            crc_table=region + syms["ffinit_crc_table"],
            expected_crc32=region + syms["ffinit_config"] + 8,
            template_crc32=region + syms["ffinit_crc32"],
            ffinit_load=fn_range("ffinit_load"),
            ffinit_dram_ready=fn_range("ffinit_dram_ready"),
            ffinit_enter_ram=region + syms["ffinit_enter_ram"],
        )
        _ = fast_placed

    if led_writes is not None:
        _attach_early_green_led(output, led_writes, syms, text)

    return bytes(output)


def pack_hybrid_nor_sd_card(
    inverted_dat: bytes,
    stock_ram: bytes | bytearray,
    overlay: ModOverlay,
    out_dir: Path | str,
    *,
    fast_read: bool = True,
) -> dict[str, object]:
    """Pack and verify a complete Hybrid Internal-NOR SD card folder (``ffinit.bin`` + ``ffboot.bin``)."""
    ffboot = build_hybrid_nor_boot_image(inverted_dat, stock_ram, overlay)
    led_writes = verified_green_led_writes(stock_ram)
    ffinit = build_xp4_ffinit(inverted_dat, ffboot, led_writes, fast_read=fast_read)

    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "ffinit.bin").write_bytes(ffinit)
    (dest / "ffboot.bin").write_bytes(ffboot)

    return {
        "out_dir": str(dest),
        "read_mode": "hybrid_nor_fast" if fast_read else "hybrid_nor_rom",
        "hooks": len(overlay.edits),
        "ffinit": {
            "size": len(ffinit),
            "crc32": f"0x{xp4_crc32(ffinit):08x}",
            "sha256": sha256_hex(ffinit),
        },
        "ffboot": {
            "size": len(ffboot),
            "crc32": f"0x{xp4_crc32(ffboot):08x}",
            "sha256": sha256_hex(ffboot),
        },
        "flash_writes": 0,
        "identity_checks_preserved": True,
    }
