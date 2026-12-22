#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Complete portable builder & patcher for GFX100S 2.13 (v34 baseline):
  1) R2 Lite V1.5 quantized INT8 eye-rescue CNN (0x008A0000..0x008A4000 & 0x0089FC00..0x008A0000):
     - Compiles upstream native_eye_flow.c (ARM) + native_eye_window36_r2.c (ARM -Oz)
       + compacted single_v15.c + advisory.c (Thumb-2 -Oz, .shift_table placed in retry slot)
     - Preserves original gfx_eye_resample / gfx_eye_rank_model bytes & addresses 100% identically
     - Links work BSS (2,548 B) into aligned zero-page tail [0x008A3000..0x008A4000]
  2) V1.8-SidePose Face Detection & HDR LUT patches (0x008908B8..0x00894BF0):
     - 4-quadrant all-weather Face HDR gamma LUTs (tone=3/4) + real-world tone priority order
     - sample_face unblocking + 4-instruction Side-Face Pose Unlock
  3) V1.9.4 In-Camera 3-Step Digital Crop (60MP / 40MP / 24MP) for Still Photography:
     - Still JPEG hardware RSZ crop hook at 0x0229F8E8 (preserves 102MP .RAF, 35mm mode, Movie mode)
     - EVF & LCD centered crop framing box across all 4 Group-A OSD painters (0x03EB8980)
     - 1-click Fn cycler repurposed on DOF Preview (景深预览, id=5): OFF -> 60MP -> 40MP -> 24MP -> OFF
     - Hardware Display RSZ #2 (0x022A0B1C) 0.5s / 1.5s Postview crop (0x022D0370 -> 0x03EB8E00)

Acknowledgements:
  Built on top of @xlxsui (https://github.com/xlxsui/gfx100s-firmware) v34 SD-boot/native-eye
  framework and @YutingXu (https://github.com/YutingXu/GFX100SFirmwarePatch) GFX100S patch research.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CROP_SRC = ROOT / 'src' / 'digital_crop'
EYE_SRC = ROOT / 'src' / 'eye_search'
R2_SRC = EYE_SRC / 'r2lite_v18'

# --- R2 Lite V1.5 native eye module memory map (GFX100S 2.13 v25/v34, matches scripts/eye_v25.py) ---
R2_RETRY_ADDR = 0x00898000
R2_RETRY_END  = 0x00898400  # 1,024 B (native_eye_window36_r2 + .shift_table)
R2_FLOW_ADDR  = 0x00899000
R2_FLOW_CODE  = 0x0089C000  # 12,288 B (4 KiB stock native_eye_flow + 8 KiB Thumb-2 R2 Lite)
R2_FLOW_END   = 0x0089D000  # 4,096 B aligned zero-page tail for Work BSS (2,548 B)

# --- V1.8-SidePose Face Detection & HDR LUT patch addresses (GFX100S 2.13) ---
TONES13_ADDR = 0x008946C8
TONES6_ADDR  = 0x00894BD8
GAMMA_ADDR   = 0x00894708
LUT2_ADDR    = GAMMA_ADDR + 512  # tone=3 (gfx_170_gamma[2])
LUT3_ADDR    = GAMMA_ADDR + 768  # tone=4 (gfx_170_gamma[3])

OLD_TONES13 = (1, 5, 8, 2, 6, 9, 3, 7, 10, 4, 0, 11, 12)
NEW_TONES13 = (3, 1, 6, 4, 8, 9, 2, 5, 7, 11, 12, 10, 0)
OLD_TONES6  = (0, 2, 6, 10, 5, 1)
NEW_TONES6  = (0, 3, 1, 6, 4, 8)

SAMPLE_FACE_INSNS = (
    (0x00893FDC, 0xE35100D4, 0xE35100DC),
    (0x00894008, 0xE3530042, 0xE353008C),
    (0x00894020, 0xE2883004, 0xE2883040),
    (0x00894034, 0xE358007B, 0xE3580050),
)

SIDE_POSE_INSNS = (
    (0x008908B8, 0xE203310E, 0xE2033106),
    (0x00892E14, 0x13A01001, 0x13A01007),
    (0x00892E54, 0x03A00001, 0x03A00007),
    (0x00893258, 0x15C90001, 0xE1A00000),
)

# --- V1.9.4 Digital Crop patch addresses (GFX100S 2.13) ---
RSZ_HOOK_ADDR     = 0x0229F8E8
RSZ_HOOK_LIMIT    = 0x0229F9A8  # 192 B dead Digital Teleconverter block
RSZ_BRANCH_ADDR   = 0x0229F9C8
RSZ_BRANCH_OLD    = 0x1AFFFF8F  # bne #0x229f80c
RSZ_BRANCH_NEW    = 0x1AFFFFC6  # bne #0x229f8e8

OSD_STUBS = (
    (0x03EB8970, 0x04207DA4),
    (0x03EB92D4, 0x0420823C),
    (0x03EB9C38, 0x042086D4),
    (0x03EBA59C, 0x04208B6C),
)
OSD_BODY_ADDR     = 0x03EB8980  # Shared EVF/LCD crop framing box painter
OSD_BODY_LIMIT    = 0x03EB8E00  # 1152 B budget inside dead 0x03EB8970

FN_MAIN_ADDR      = 0x020DF2BC
FN_MAIN_LIMIT     = 0x020DF320  # 100 B budget before fn_redraw (0x020DF320)
FN_TAIL_ADDR      = 0x020B7194
FN_TAIL_LIMIT     = 0x020B71C0  # 44 B dead DOF helper
FN_ALLOW_ADDR     = 0x020E2E60
FN_ALLOW_LIMIT    = 0x020E2E68  # 8 B always-allow Fn id=5

POSTVIEW_BODY_ADDR  = 0x03EB8E00
POSTVIEW_BODY_LIMIT = 0x03EB92D0  # 1232 B free inside dead 0x03EB8970..0x03EB92D4
POSTVIEW_HOOK_ADDR  = 0x022D0370
POSTVIEW_HOOK_OLD   = 0xE3066C50  # movw r6, #0x6c50

CROP_MODES = {
    'GRID_9_60MP':     dict(osd_frame=0, width=8960, height=6720, x2=2704, y2=2028, mp=60.21, zoom=1.3000, scale_q10=788),
    'GRID_24_40MP':    dict(osd_frame=3, width=7296, height=5472, x2=4368, y2=3276, mp=39.92, zoom=1.5965, scale_q10=641),
    'HD_FRAMING_24MP': dict(osd_frame=1, width=5664, height=4248, x2=6000, y2=4500, mp=24.06, zoom=2.0565, scale_q10=498),
}

ALLOWED_R2_RANGES = (
    (R2_RETRY_ADDR, R2_RETRY_END),
    (R2_FLOW_ADDR + 4096, R2_FLOW_CODE),
)

ALLOWED_FACE_RANGES = (
    (TONES13_ADDR, TONES13_ADDR + 52),
    (TONES6_ADDR,  TONES6_ADDR  + 24),
    (LUT2_ADDR,    LUT3_ADDR    + 256),
    *((a, a + 4) for a, _, _ in SAMPLE_FACE_INSNS),
    *((a, a + 4) for a, _, _ in SIDE_POSE_INSNS),
)

ALLOWED_CROP_RANGES = (
    (RSZ_HOOK_ADDR,       RSZ_HOOK_LIMIT),
    (RSZ_BRANCH_ADDR,     RSZ_BRANCH_ADDR + 4),
    (OSD_BODY_ADDR,       OSD_BODY_LIMIT),
    *((a, a + 12) for a, _ in OSD_STUBS),
    (FN_MAIN_ADDR,        FN_MAIN_LIMIT),
    (FN_TAIL_ADDR,        FN_TAIL_LIMIT),
    (FN_ALLOW_ADDR,       FN_ALLOW_LIMIT),
    (POSTVIEW_BODY_ADDR,  POSTVIEW_BODY_LIMIT),
    (POSTVIEW_HOOK_ADDR,  POSTVIEW_HOOK_ADDR + 4),
)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_lut_strong_hi() -> bytes:
    out = bytes(int(round(210.0 * ((x / 255.0) ** 1.56))) for x in range(256))
    assert len(out) == 256 and out[0] == 0 and out[255] == 210
    assert all(a <= b for a, b in zip(out, out[1:]))
    return out


def make_lut_highkey_dehaze() -> bytes:
    knots = [(0, 0), (80, 10), (130, 22), (160, 52), (185, 92), (205, 134), (225, 180), (242, 222), (255, 248)]
    out = bytearray(256)
    for x in range(256):
        for (x0, y0), (x1, y1) in zip(knots, knots[1:]):
            if x0 <= x <= x1:
                out[x] = int(round(y0 + (x - x0) * (y1 - y0) / (x1 - x0)))
                break
    assert len(out) == 256 and out[0] == 0 and out[255] == 248
    assert all(a <= b for a, b in zip(out, out[1:]))
    return bytes(out)


LUT_TONE3 = make_lut_strong_hi()
LUT_TONE4 = make_lut_highkey_dehaze()


def encode_movw(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 15 and 0 <= imm16 <= 0xFFFF
    return 0xE3000000 | (((imm16 >> 12) & 0xF) << 16) | (rd << 12) | (imm16 & 0xFFF)


def encode_movt(rd: int, imm16: int) -> int:
    assert 0 <= rd <= 15 and 0 <= imm16 <= 0xFFFF
    return 0xE3400000 | (((imm16 >> 12) & 0xF) << 16) | (rd << 12) | (imm16 & 0xFFF)


def encode_b(src: int, dst: int) -> int:
    diff = dst - (src + 8)
    assert diff % 4 == 0 and -(1 << 25) <= diff < (1 << 25)
    return 0xEA000000 | ((diff >> 2) & 0x00FFFFFF)


def encode_bl(src: int, dst: int) -> int:
    diff = dst - (src + 8)
    assert diff % 4 == 0 and -(1 << 25) <= diff < (1 << 25)
    return 0xEB000000 | ((diff >> 2) & 0x00FFFFFF)


def find_clang(explicit: str | None = None) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise FileNotFoundError(f'Specified clang not found: {p}')
        return p
    env = os.environ.get('CLANG')
    if env and Path(env).is_file():
        return Path(env)
    found = shutil.which('clang')
    if found:
        return Path(found)
    raise FileNotFoundError('ARMv7 clang not found; pass --clang or set CLANG env var.')


def _cc(clang: Path, cwd: Path, *args, extra_includes: tuple[Path, ...] = ()) -> None:
    inc_flags: list[str] = []
    for inc in (EYE_SRC, R2_SRC, CROP_SRC, *extra_includes):
        inc_flags.extend(('-I', str(inc)))
    subprocess.run(
        [str(clang), '--target=armv7-none-eabi', '-mcpu=cortex-a7', '-mfloat-abi=soft',
         '-ffreestanding', '-fno-builtin', '-DGFX100S_V25', *inc_flags, *map(str, args)],
        cwd=cwd, check=True,
    )


def _compact_r2lite_source(t: Path) -> Path:
    """Fold 32-bit bias[] into 16-bit .shift_table + exact 65536-multiple delta fixups,
    joining single_v15.c + tiny.inc + weights_v14.h + advisory.c into a single translation unit."""
    w = (R2_SRC / 'weights_v14.h').read_text(encoding='ascii')
    bias = next(l for l in w.splitlines() if ' bias[' in l)
    orig = [int(q) for q in re.findall(r'-?\d+', bias.partition('{')[2])]
    values = [((v + 32768) % 65536) - 32768 for v in orig]
    deltas = [(i, orig[i] - values[i]) for i in range(len(orig)) if orig[i] != values[i]]
    assert len(values) == 134 and all(d % 65536 == 0 for _, d in deltas)

    layers = next(l for l in w.splitlines() if ' layers[' in l)
    fields = list(map(int, re.findall(r'\d+', layers.partition('{')[2])))
    assert len(fields) == 66 and all(v <= (65535 if j % 6 == 0 else 255) for j, v in enumerate(fields))

    w = w.replace(
        bias,
        '__attribute__((section(".shift_table"))) static const short bias[] = {'
        + ','.join(map(str, values)) + '};',
    )
    w = w.replace(
        'static const Layer layers[]',
        '__attribute__((section(".shift_table"))) static const Layer layers[]',
    )
    fixes = ''.join(f'if(i=={i}u)v+={d};' for i, d in deltas)
    w += f'\nstatic inline int bias_at(unsigned i){{int v=bias[i];{fixes}return v;}}\n'

    tiny = (R2_SRC / 'tiny.inc').read_text(encoding='utf-8')
    assert tiny.count('bias[offset+o]') == 3
    tiny = tiny.replace('u32 start,offset;u8 co', 'u16 start;u8 offset,co')
    tiny = tiny.replace('bias[offset+o]', 'bias_at(offset+o)')
    tiny = tiny.replace('#include "weights.h"', w)

    model = (R2_SRC / 'single_v15.c').read_text(encoding='utf-8').replace('#include "tiny.inc"', tiny)
    joined = t / 'r2_joined.c'
    joined.write_text(model + '\n#include "advisory.c"\n', encoding='utf-8')
    return joined


def _link_r2_module(clang: Path, t: Path, name: str, files: list[str], addr: int, end: int,
                    entry: str, layout: str, extra: str = ''):
    from elftools.elf.elffile import ELFFile

    (t / f'{name}.ld').write_text(f'''
PHDRS {{ code PT_LOAD FLAGS(5); data PT_LOAD FLAGS(6); }}
SECTIONS {{
 {extra}
 .text {addr:#x} : {{ {layout} }} :code
 .bss (NOLOAD) : ALIGN({4096 if extra else 16}) {{ *(.bss*) *(COMMON) }} :data
 /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) *(.note*) }}
 ASSERT(ADDR(.bss)+SIZEOF(.bss)<={end:#x},"r2 module over budget")
}}''', encoding='utf-8')
    _cc(clang, t, '-nostdlib', '-fuse-ld=lld', f'-Wl,-T,{name}.ld', '-Wl,-e,' + entry, *files, '-o', name + '.elf')
    with (t / f'{name}.elf').open('rb') as f:
        e = ELFFile(f)
        symtab = list(e.get_section_by_name('.symtab').iter_symbols())
        undefs = [s.name for s in symtab if s.name and s['st_shndx'] == 'SHN_UNDEF']
        assert not undefs, f'Undefined symbols in {name}: {undefs}'
        symbols = {s.name: int(s['st_value']) for s in symtab if s.name}
        assert all(not a['sh_size'] or not (a['sh_flags'] & 2) or a.name in ('.text', '.bss', '.retry')
                   for a in e.iter_sections())
        assert symbols[entry] == addr
        data = bytearray(e.get_section_by_name('.text').data())
        bss = e.get_section_by_name('.bss')
        bss_sz = int(bss['sh_size']) if bss else 0
        assert addr + len(data) <= end and (not bss or bss['sh_addr'] + bss_sz <= end)
        if extra:
            return data, symbols, bss_sz, e.get_section_by_name('.retry').data()
        return data, symbols, bss_sz


def patch_r2lite_v15(clang: Path, t: Path, variant: bytearray, app: bytes, upstream_root: Path) -> dict:
    """Compile, jointly link, and inject R2 Lite V1.5 + native_eye_flow + native_eye_window36_r2."""
    flow_src = upstream_root / 'src' / 'eye_search' / 'native_eye_flow.c'
    ranker_json = upstream_root / 'configs' / 'eye-ranker.json'
    if not flow_src.is_file() or not ranker_json.is_file():
        raise FileNotFoundError(
            f'Missing upstream native_eye_flow.c or configs/eye-ranker.json under {upstream_root}. '
            'Run inside xlxsui/gfx100s-firmware or pass --upstream-root.'
        )

    cancel_m = re.search(r'#define EYE_CANCEL (0x[0-9a-fA-F]+)', flow_src.read_text(encoding='utf-8'))
    assert cancel_m, 'EYE_CANCEL macro not found in native_eye_flow.c'
    cancel = cancel_m.group(1)

    joined = _compact_r2lite_source(t)
    _cc(clang, t, '-O2', '-marm', '-fstack-usage', '-c', flow_src, '-o', 'flow.o')
    _cc(clang, t, '-Oz', '-marm', '-fstack-usage', '-c', R2_SRC / 'native_eye_window36_r2.c', '-o', 'trial.o')
    _cc(clang, t, '-Oz', '-mthumb', '-fno-vectorize', '-fno-slp-vectorize',
        '-DEYE_CANCEL=' + cancel, '-fno-stack-protector', '-fstack-usage', '-c', joined, '-o', 'net.o')

    flow_layout = 'flow.o(.text*) flow.o(.rodata*) flow.o(.data*) flow.o(.bss*)'
    native, fn, _ = _link_r2_module(clang, t, 'flow', ['flow.o'], R2_FLOW_ADDR, R2_FLOW_END,
                                    'gfx_eye_resample', flow_layout)
    rank_weight = bytes.fromhex(json.loads(ranker_json.read_text(encoding='utf-8'))['binary_hex'])
    offset = fn['gfx_eye_rank_model'] - R2_FLOW_ADDR
    assert offset + len(rank_weight) <= len(native)
    native[offset:offset + len(rank_weight)] = rank_weight
    assert bytes(native) == bytes(app[R2_FLOW_ADDR:R2_FLOW_ADDR + len(native)]), \
        'Baseline native_eye_flow bytes differ from expected v25/v34 image'
    assert not any(app[R2_FLOW_ADDR + len(native):R2_FLOW_END]), 'Expected zero-filled spare region in native_eye_flow'

    flow, sy, bss, after = _link_r2_module(
        clang, t, 'combined', ['trial.o', 'flow.o', 'net.o'],
        R2_FLOW_ADDR, R2_FLOW_END, 'gfx_eye_resample',
        flow_layout + ' FILL(0x00000000); . = ALIGN(4096); *(.text*) *(.rodata*) *(.data*)',
        f'.retry {R2_RETRY_ADDR:#x} : {{ trial.o(.text*) trial.o(.rodata*) trial.o(.data*) net.o(.shift_table) }} :code',
    )
    assert len(flow) <= R2_FLOW_CODE - R2_FLOW_ADDR and bss <= R2_FLOW_END - R2_FLOW_CODE
    assert all(sy[k] == v for k, v in fn.items() if k.startswith('gfx_'))
    flow[offset:offset + len(rank_weight)] = rank_weight
    assert flow[:len(native)] == native
    assert flow[len(native):4096] == bytes(4096 - len(native))
    assert sy['work'] == R2_FLOW_CODE and sy['work'] + bss <= R2_FLOW_END
    assert (sy['r2_note'] & 1) and (sy['single'] & 1)
    assert sy['gfx_native_eye_missing_retry'] == R2_RETRY_ADDR and len(after) <= R2_RETRY_END - R2_RETRY_ADDR

    variant[R2_RETRY_ADDR:R2_RETRY_END] = after.ljust(R2_RETRY_END - R2_RETRY_ADDR, b'\0')
    variant[R2_FLOW_ADDR:R2_FLOW_ADDR + len(flow)] = flow
    assert bytes(variant[R2_FLOW_ADDR:R2_FLOW_ADDR + 4096]) == bytes(app[R2_FLOW_ADDR:R2_FLOW_ADDR + 4096])

    stacks = {}
    for s in sorted(t.glob('*.su')):
        for line in s.read_text(encoding='utf-8').splitlines():
            name, n, kind = line.split('\t')
            stacks[s.stem + '.' + name.split(':')[-1]] = [int(n), kind]

    return dict(
        retry_addr=hex(R2_RETRY_ADDR),
        retry_size=len(after),
        retry_capacity=R2_RETRY_END - R2_RETRY_ADDR,
        flow_addr=hex(R2_FLOW_ADDR),
        flow_size=len(flow),
        flow_code_capacity=R2_FLOW_CODE - R2_FLOW_ADDR,
        work_addr=hex(sy['work']),
        work_bss_bytes=bss,
        r2_note=hex(sy['r2_note']),
        single=hex(sy['single']),
        original_flow_identical=True,
        stacks=stacks,
    )


def patch_v18_face(variant: bytearray, app: bytes) -> dict:
    old13 = struct.pack('<13I', *OLD_TONES13)
    new13 = struct.pack('<13I', *NEW_TONES13)
    assert sorted(NEW_TONES13) == list(range(13))
    assert bytes(app[TONES13_ADDR:TONES13_ADDR + 52]) == old13
    variant[TONES13_ADDR:TONES13_ADDR + 52] = new13

    old6 = struct.pack('<6I', *OLD_TONES6)
    new6 = struct.pack('<6I', *NEW_TONES6)
    assert bytes(app[TONES6_ADDR:TONES6_ADDR + 24]) == old6
    variant[TONES6_ADDR:TONES6_ADDR + 24] = new6

    assert list(app[LUT2_ADDR:LUT2_ADDR + 8]) == [0, 0, 0, 1, 1, 1, 1, 2] and app[LUT2_ADDR + 128] == 97 and app[LUT2_ADDR + 255] == 255
    assert list(app[LUT3_ADDR:LUT3_ADDR + 8]) == [0, 2, 4, 6, 7, 9, 11, 12] and app[LUT3_ADDR + 128] == 142 and app[LUT3_ADDR + 255] == 255
    variant[LUT2_ADDR:LUT2_ADDR + 256] = LUT_TONE3
    variant[LUT3_ADDR:LUT3_ADDR + 256] = LUT_TONE4

    assert struct.unpack_from('<I', app, 0x00893FD8)[0] == 0xE2411024
    for addr, old_w, new_w in (*SAMPLE_FACE_INSNS, *SIDE_POSE_INSNS):
        cur = struct.unpack_from('<I', app, addr)[0]
        assert cur == old_w, f'Mismatch at {addr:#x}: {cur:#x} != {old_w:#x}'
        struct.pack_into('<I', variant, addr, new_w)

    return dict(
        tones13=dict(addr=hex(TONES13_ADDR), old=list(OLD_TONES13), new=list(NEW_TONES13)),
        tones6=dict(addr=hex(TONES6_ADDR), old=list(OLD_TONES6), new=list(NEW_TONES6)),
        lut2_tone3=dict(addr=hex(LUT2_ADDR), sha256=sha256_hex(LUT_TONE3)),
        lut3_tone4=dict(addr=hex(LUT3_ADDR), sha256=sha256_hex(LUT_TONE4)),
        sample_face=[dict(addr=hex(a), old=f'0x{o:08X}', new=f'0x{n:08X}') for a, o, n in SAMPLE_FACE_INSNS],
        side_pose=[dict(addr=hex(a), old=f'0x{o:08X}', new=f'0x{n:08X}') for a, o, n in SIDE_POSE_INSNS],
    )


def patch_v194_crop(clang: Path, t: Path, variant: bytearray, app: bytes) -> dict:
    from elftools.elf.elffile import ELFFile

    # 1. Still JPEG RSZ hook (0x0229F8E8)
    _cc(clang, t, '-marm', '-c', CROP_SRC / 'crop_rsz.S', '-o', 'crop_rsz.o')
    (t / 'crop_rsz.ld').write_text(f'''
rsz_resume_0229f80c = 0x0229F80C;
SECTIONS {{
 .text {RSZ_HOOK_ADDR:#x} : {{ *(.text*) }}
 /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) *(.note*) }}
 ASSERT(. <= {RSZ_HOOK_LIMIT:#x}, "crop_rsz over budget")
}}''', encoding='utf-8')
    _cc(clang, t, '-nostdlib', '-fuse-ld=lld', '-Wl,-T,crop_rsz.ld', '-Wl,-e,crop_rsz_hook', 'crop_rsz.o', '-o', 'crop_rsz.elf')
    with (t / 'crop_rsz.elf').open('rb') as f:
        rsz_code = ELFFile(f).get_section_by_name('.text').data()
    assert len(rsz_code) <= RSZ_HOOK_LIMIT - RSZ_HOOK_ADDR
    assert struct.unpack_from('<I', app, RSZ_BRANCH_ADDR)[0] == RSZ_BRANCH_OLD
    assert struct.unpack_from('<I', app, RSZ_HOOK_ADDR)[0] == 0xE3530001
    variant[RSZ_HOOK_ADDR:RSZ_HOOK_ADDR + len(rsz_code)] = rsz_code
    struct.pack_into('<I', variant, RSZ_BRANCH_ADDR, RSZ_BRANCH_NEW)

    # 2. EVF & LCD crop framing box painter (0x03EB8980) + 4 entry stubs
    _cc(clang, t, '-O2', '-marm', '-fno-stack-protector', '-fstack-usage', '-c', CROP_SRC / 'crop_osd.c', '-o', 'crop_osd.o')
    (t / 'crop_osd.ld').write_text(f'''
osd_is_hidden      = 0x03C4FF8C;
osd_disp_custom_on = 0x03C50B9C;
osd_get_param      = 0x03C2C734;
osd_get_raw_param  = 0x01F395E8;
osd_rect_x         = 0x03C3D194;
osd_rect_y         = 0x03C3D2B4;
osd_rect_w         = 0x03C3D474;
osd_rect_h         = 0x03C3D594;
osd_scale_x        = 0x03C478B8;
osd_scale_y        = 0x03C47914;
osd_prep_line      = 0x03C31A80;
osd_commit         = 0x03BF6160;
SECTIONS {{
 .text {OSD_BODY_ADDR:#x} : {{ *(.text.draw_crop_box) *(.text*) *(.rodata*) }}
 /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) *(.note*) }}
 ASSERT(. <= {OSD_BODY_LIMIT:#x}, "crop_osd over budget")
}}''', encoding='utf-8')
    _cc(clang, t, '-nostdlib', '-fuse-ld=lld', '-Wl,-T,crop_osd.ld', '-Wl,-e,draw_crop_box', 'crop_osd.o', '-o', 'crop_osd.elf')
    with (t / 'crop_osd.elf').open('rb') as f:
        e = ELFFile(f)
        syms = {s.name: int(s['st_value']) for s in e.get_section_by_name('.symtab').iter_symbols() if s.name}
        assert syms['draw_crop_box'] == OSD_BODY_ADDR
        osd_code = e.get_section_by_name('.text').data()
    assert len(osd_code) <= OSD_BODY_LIMIT - OSD_BODY_ADDR
    variant[OSD_BODY_ADDR:OSD_BODY_ADDR + len(osd_code)] = osd_code

    for entry_va, wbase in OSD_STUBS:
        assert struct.unpack_from('<I', app, entry_va)[0] == 0xE92D4FF0
        struct.pack_into(
            '<3I', variant, entry_va,
            encode_movw(2, wbase & 0xFFFF),
            encode_movt(2, (wbase >> 16) & 0xFFFF),
            encode_b(entry_va + 8, OSD_BODY_ADDR),
        )

    # 3. 1-Click DOF Preview Fn Cycler (id=5)
    _cc(clang, t, '-marm', '-c', CROP_SRC / 'crop_fn.S', '-o', 'crop_fn.o')
    (t / 'crop_fn.ld').write_text(f'''
backup_get_01021470   = 0x01021470;
backup_set_01021450   = 0x01021450;
fn_redraw_020df320    = 0x020DF320;
fn_noop_020df328      = 0x020DF328;
can_exec_ret_020e2718 = 0x020E2718;
SECTIONS {{
 .fn_tail  {FN_TAIL_ADDR:#x}  : {{ *(.text.crop_fn_tail) }}
 .fn_main  {FN_MAIN_ADDR:#x}  : {{ *(.text.crop_fn_main) }}
 .fn_allow {FN_ALLOW_ADDR:#x} : {{ *(.text.crop_fn_allow) }}
 /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) *(.note*) }}
 ASSERT(ADDR(.fn_tail)  + SIZEOF(.fn_tail)  <= {FN_TAIL_LIMIT:#x},  "crop_fn_tail over budget")
 ASSERT(ADDR(.fn_main)  + SIZEOF(.fn_main)  <= {FN_MAIN_LIMIT:#x},  "crop_fn_main over budget")
 ASSERT(ADDR(.fn_allow) + SIZEOF(.fn_allow) <= {FN_ALLOW_LIMIT:#x}, "crop_fn_allow over budget")
}}''', encoding='utf-8')
    _cc(clang, t, '-nostdlib', '-fuse-ld=lld', '-Wl,-T,crop_fn.ld', '-Wl,-e,crop_fn_cycle', 'crop_fn.o', '-o', 'crop_fn.elf')
    with (t / 'crop_fn.elf').open('rb') as f:
        e = ELFFile(f)
        fn_tail  = e.get_section_by_name('.fn_tail').data()
        fn_main  = e.get_section_by_name('.fn_main').data()
        fn_allow = e.get_section_by_name('.fn_allow').data()
    assert struct.unpack_from('<I', app, FN_TAIL_ADDR)[0] == 0xE92D4800
    assert struct.unpack_from('<I', app, FN_MAIN_ADDR)[0] == 0xEBFF4DE4
    assert struct.unpack_from('<I', app, FN_ALLOW_ADDR)[0] == 0xE3073EB8
    variant[FN_TAIL_ADDR:FN_TAIL_ADDR + len(fn_tail)] = fn_tail
    variant[FN_MAIN_ADDR:FN_MAIN_ADDR + len(fn_main)] = fn_main
    variant[FN_ALLOW_ADDR:FN_ALLOW_ADDR + len(fn_allow)] = fn_allow

    # 4. Hardware Display RSZ #2 0.5s Postview Crop (0x022D0370 -> 0x03EB8E00)
    _cc(clang, t, '-O2', '-marm', '-fno-stack-protector', '-fstack-usage', '-c', CROP_SRC / 'crop_postview.c', '-o', 'crop_postview.o')
    (t / 'crop_postview.ld').write_text(f'''
sem_lock_02311fa8   = 0x02311FA8;
sem_unlock_02311fb8 = 0x02311FB8;
res_alloc_022937a0  = 0x022937A0;
res_free_022927c0   = 0x022927C0;
rsz_disp_022a0b1c   = 0x022A0B1C;
SECTIONS {{
 .text {POSTVIEW_BODY_ADDR:#x} : {{ *(.text.crop_postview_tramp) *(.text.crop_postview_body) *(.text*) *(.rodata*) }}
 /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) *(.note*) }}
 ASSERT(. <= {POSTVIEW_BODY_LIMIT:#x}, "crop_postview over budget")
}}''', encoding='utf-8')
    _cc(clang, t, '-nostdlib', '-fuse-ld=lld', '-Wl,-T,crop_postview.ld', '-Wl,-e,crop_postview_tramp', 'crop_postview.o', '-o', 'crop_postview.elf')
    with (t / 'crop_postview.elf').open('rb') as f:
        e = ELFFile(f)
        pv_symtab = list(e.get_section_by_name('.symtab').iter_symbols())
        undefs = [s.name for s in pv_symtab if s.name and s['st_shndx'] == 'SHN_UNDEF']
        assert not undefs, f'Unexpected undefined symbols in crop_postview: {undefs}'
        pv_syms = {s.name: int(s['st_value']) for s in pv_symtab if s.name}
        assert pv_syms['crop_postview_tramp'] == POSTVIEW_BODY_ADDR
        pv_code = e.get_section_by_name('.text').data()
    assert len(pv_code) <= POSTVIEW_BODY_LIMIT - POSTVIEW_BODY_ADDR
    assert struct.unpack_from('<I', app, POSTVIEW_HOOK_ADDR)[0] == POSTVIEW_HOOK_OLD
    variant[POSTVIEW_BODY_ADDR:POSTVIEW_BODY_ADDR + len(pv_code)] = pv_code
    struct.pack_into('<I', variant, POSTVIEW_HOOK_ADDR, encode_bl(POSTVIEW_HOOK_ADDR, POSTVIEW_BODY_ADDR))

    osd_su = (t / 'crop_osd.su').read_text(encoding='utf-8').strip()
    pv_su  = (t / 'crop_postview.su').read_text(encoding='utf-8').strip().replace('\n', '; ')
    return dict(
        rsz_hook=dict(addr=hex(RSZ_HOOK_ADDR), size=len(rsz_code), budget=RSZ_HOOK_LIMIT - RSZ_HOOK_ADDR,
                      branch=hex(RSZ_BRANCH_ADDR), sha256=sha256_hex(rsz_code)),
        osd_box=dict(addr=hex(OSD_BODY_ADDR), size=len(osd_code), budget=OSD_BODY_LIMIT - OSD_BODY_ADDR,
                     stubs=[dict(entry=hex(a), widget_base=hex(w)) for a, w in OSD_STUBS],
                     sha256=sha256_hex(osd_code), stack=osd_su),
        fn_cycler=dict(fn_item='UI_FUNC_SET_DOF (id=5)',
                       main=dict(addr=hex(FN_MAIN_ADDR), size=len(fn_main)),
                       tail=dict(addr=hex(FN_TAIL_ADDR), size=len(fn_tail)),
                       allow=dict(addr=hex(FN_ALLOW_ADDR), size=len(fn_allow))),
        postview_crop=dict(addr=hex(POSTVIEW_BODY_ADDR), size=len(pv_code), budget=POSTVIEW_BODY_LIMIT - POSTVIEW_BODY_ADDR,
                           hook=hex(POSTVIEW_HOOK_ADDR), sha256=sha256_hex(pv_code), stack=pv_su),
        modes=CROP_MODES,
    )


def in_allowed_patch_ranges(offset: int) -> bool:
    return any(lo <= offset < hi for lo, hi in (*ALLOWED_R2_RANGES, *ALLOWED_FACE_RANGES, *ALLOWED_CROP_RANGES))


def main() -> None:
    ap = argparse.ArgumentParser(description='Compile and apply R2 Lite V1.5 + V1.8-SidePose + V1.9.4 Digital Crop to a decoded GFX100S 2.13 v34 RAM image.')
    ap.add_argument('--input-bin', required=True, type=Path, help='Decoded GFX100S 2.13 v34 application RAM image')
    ap.add_argument('--output-bin', required=True, type=Path, help='Output patched application RAM image')
    ap.add_argument('--clang', default=None, help='Path to ARMv7 clang (or set CLANG env var)')
    ap.add_argument('--upstream-root', type=Path, default=ROOT, help='Path to xlxsui/gfx100s-firmware root containing native_eye_flow.c and configs/eye-ranker.json')
    ap.add_argument('--skip-r2lite', action='store_true', help='Skip compiling & injecting R2 Lite V1.5')
    ap.add_argument('--skip-face', action='store_true', help='Skip V1.8-SidePose / Face HDR LUT patches')
    ap.add_argument('--skip-crop', action='store_true', help='Skip V1.9.4 Digital Crop patches')
    ap.add_argument('--report', type=Path, default=None, help='Optional JSON summary output path')
    args = ap.parse_args()

    clang = find_clang(args.clang)
    app = args.input_bin.read_bytes()
    variant = bytearray(app)
    report: dict = dict(input_sha256=sha256_hex(app))

    with tempfile.TemporaryDirectory(prefix='gfx100s-v194-') as td:
        t = Path(td)
        if not args.skip_r2lite:
            report['r2lite_v15'] = patch_r2lite_v15(clang, t, variant, app, args.upstream_root)
        if not args.skip_face:
            report['face_patches'] = patch_v18_face(variant, app)
        if not args.skip_crop:
            report['crop_patches'] = patch_v194_crop(clang, t, variant, app)

    outside = [i for i, (a, b) in enumerate(zip(app, variant)) if a != b and not in_allowed_patch_ranges(i)]
    assert not outside, f'Modified bytes outside allowed ranges: {[hex(x) for x in outside[:16]]}'

    args.output_bin.write_bytes(variant)
    report['output_sha256'] = sha256_hex(variant)
    report['outside_allowed_regions'] = 0
    if args.report:
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
