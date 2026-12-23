#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Standalone Unicorn ARM32 verification suite for GFX100S 2.13 V1.9.4 Digital Crop:
  1) Still JPEG Hardware RSZ hook (0x0229F6A8 -> 0x0229F8E8) across 8 shooting modes
  2) Real XP4 RSZ hardware scale calculator (0x01290894) across 3 crop levels x 4 output sizes
  3) All 4 patched EVF/LCD OSD framing box painters (0x03EB8970..0x03EBA59C)
  4) 1-Click DOF Preview Fn Cycler (0x020DF2BC) + canExecuteFn(5) (0x020E2E60)
  5) Hardware Display RSZ #2 0.5s Postview Crop (0x022D0370 -> 0x03EB8E00 -> 0x022A0B1C -> 0x0229E3C8)

Requires: unicorn (tested with unicorn 2.x) and a patched GFX100S 2.13 RAM image (--patched-bin).
"""
from __future__ import annotations

import argparse
import struct
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_CODE
from unicorn.arm_const import (
    UC_ARM_REG_FP, UC_ARM_REG_LR, UC_ARM_REG_PC,
    UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3,
    UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7,
    UC_ARM_REG_R8, UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11,
    UC_ARM_REG_SP,
)

if __package__:
    from .patch_v194 import OSD_STUBS
else:
    from patch_v194 import OSD_STUBS

BX_LR = struct.pack('<I', 0xE12FFF1E)


def run_rsz_case(trial: bytes, cmos_mode: int, guide_off: int, osd_frame: int, r8_mode: int = 0, d8_flag: int = 0):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    for base, sz in (
        (0x00860000, 0x20000), (0x012B0000, 0x10000), (0x01C70000, 0x40000),
        (0x02290000, 0x20000), (0x02730000, 0x10000), (0x02A10000, 0x10000),
        (0x033C0000, 0x10000), (0x05000000, 0x40000),
    ):
        mu.mem_map(base, sz)

    mu.mem_write(0x00860000, bytes(trial[0x00860000:0x00880000]))
    mu.mem_write(0x02290000, bytes(trial[0x02290000:0x022B0000]))
    mu.mem_write(0x02730000, bytes(trial[0x02730000:0x02740000]))
    # R15 的视频尺寸分派读取当前录像配置。零初值表示普通视频规格。
    mu.mem_map(0x01A20000, 0x30000)
    mu.mem_map(0x025B0000, 0x10000)
    mu.mem_write(0x025B0000, trial[0x025B0000:0x025C0000])
    mu.mem_map(0x00880000, 0x10000)
    mu.mem_write(0x00880000, trial[0x00880000:0x00890000])
    for stub in (0x012BA1B4, 0x0229D374, 0x0229E3C8):
        mu.mem_write(stub, BX_LR)

    mu.mem_write(0x01C73747, bytes([guide_off]))
    mu.mem_write(0x01C7373A, bytes([osd_frame]))

    r5_recf, in_buf, out_buf, sp_base, STOP = 0x05000000, 0x05010000, 0x05011000, 0x05038000, 0x0503FFF0
    mu.mem_write(r5_recf + 0xe8c, struct.pack('<I', cmos_mode))
    mu.mem_write(r5_recf + 0x8d8, bytes([d8_flag]))
    mu.mem_write(in_buf + 0x30, struct.pack('<4I', 99, 88, 4000, 3000))
    mu.mem_write(sp_base, struct.pack('<4I', 0, r8_mode, 0, 0))

    captured = {}

    def hook_code(uc, addr, size, _):
        if addr == 0x012BA1B4:
            dst, val, n = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1) & 0xFF, uc.reg_read(UC_ARM_REG_R2)
            uc.mem_write(dst, bytes([val]) * n)
        elif addr == 0x0229D374:
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif addr == 0x0229E3C8:
            in_ptr = uc.reg_read(UC_ARM_REG_R2)
            captured['rect'] = struct.unpack('<4I', bytes(uc.mem_read(in_ptr + 0x30, 16)))
            uc.emu_stop()

    mu.hook_add(UC_HOOK_CODE, hook_code)
    mu.reg_write(UC_ARM_REG_R0, r5_recf)
    mu.reg_write(UC_ARM_REG_R1, in_buf)
    mu.reg_write(UC_ARM_REG_R2, out_buf)
    mu.reg_write(UC_ARM_REG_R3, 0)
    mu.reg_write(UC_ARM_REG_SP, sp_base)
    mu.reg_write(UC_ARM_REG_LR, STOP)
    mu.emu_start(0x0229F6A8, STOP, count=5000)
    assert 'rect' in captured, 'Failed to reach RSZ_0229E3C8'
    return captured['rect']


def run_rsz_scale_hw(trial: bytes, crop_w: int, crop_h: int, out_w: int, out_h: int):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x01290000, 0x10000)
    mu.mem_map(0x05000000, 0x10000)
    mu.mem_write(0x01290000, bytes(trial[0x01290000:0x012A0000]))

    in_st, out_st, sp_base, STOP = 0x05001000, 0x05002000, 0x05008000, 0x0500FFF0
    mu.mem_write(in_st + 0x10, struct.pack('<4I', crop_w, crop_h, out_w, out_h))
    mu.reg_write(UC_ARM_REG_R0, in_st)
    mu.reg_write(UC_ARM_REG_R1, 0)
    mu.reg_write(UC_ARM_REG_R2, out_st)
    mu.reg_write(UC_ARM_REG_SP, sp_base)
    mu.reg_write(UC_ARM_REG_LR, STOP)
    mu.emu_start(0x01290894, STOP, count=2000)
    ret = mu.reg_read(UC_ARM_REG_R0)
    sh_x, sh_y, pitch_x, pitch_y = struct.unpack('<4I', bytes(mu.mem_read(out_st, 16)))
    return ret, sh_x, sh_y, pitch_x, pitch_y


def run_osd_case(trial: bytes, entry_va: int, wbase: int, hidden: int = 0, disp_on: int = 1,
                 crop35: int = 0, osd_frame: int = 0, lv=(0, 0, 960, 720)):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    for base, sz in ((0x03EB0000, 0x10000), (0x04200000, 0x20000), (0x05000000, 0x20000),
                     (0x01C90000, 0x10000), (0x03BF0000, 0x70000)):
        mu.mem_map(base, sz)
    mu.mem_write(0x03EB0000, bytes(trial[0x03EB0000:0x03EC0000]))
    mu.mem_write(0x04200000, bytes(trial[0x04200000:0x04220000]))
    mu.mem_write(0x01C98445, bytes([crop35]))
    for stub in (0x03C4FF8C, 0x03C50B9C, 0x03C2C734, 0x03C3D194, 0x03C3D2B4,
                 0x03C3D474, 0x03C3D594, 0x03C478B8, 0x03C47914, 0x03C31A80, 0x03BF6160):
        mu.mem_write(stub, BX_LR)

    lines = []
    STOP = 0x0501FFF0

    def hook_code(uc, addr, size, _):
        if addr == 0x03C4FF8C:
            uc.reg_write(UC_ARM_REG_R0, hidden)
        elif addr == 0x03C50B9C:
            assert uc.reg_read(UC_ARM_REG_R0) == 0
            uc.reg_write(UC_ARM_REG_R0, disp_on)
        elif addr == 0x03C2C734:
            assert uc.reg_read(UC_ARM_REG_R0) == 0x294
            uc.reg_write(UC_ARM_REG_R0, osd_frame)
            uc.reg_write(UC_ARM_REG_R1, 0)
        elif addr == 0x03C3D194: uc.reg_write(UC_ARM_REG_R0, lv[0])
        elif addr == 0x03C3D2B4: uc.reg_write(UC_ARM_REG_R0, lv[1])
        elif addr == 0x03C3D474: uc.reg_write(UC_ARM_REG_R0, lv[2])
        elif addr == 0x03C3D594: uc.reg_write(UC_ARM_REG_R0, lv[3])
        elif addr == 0x03C31A80:
            assert uc.reg_read(UC_ARM_REG_R1) == 0x26 and uc.reg_read(UC_ARM_REG_R2) == 0x26 and uc.reg_read(UC_ARM_REG_R3) == 0x4f
        elif addr == 0x03BF6160:
            obj = uc.reg_read(UC_ARM_REG_R0)
            x, y, p0, p1, w, h = struct.unpack('<6H', bytes(uc.mem_read(obj + 0x10, 12)))
            lines.append((obj - wbase, x, y, w, h, p0, p1))

    mu.hook_add(UC_HOOK_CODE, hook_code)
    mu.reg_write(UC_ARM_REG_R0, 100)
    mu.reg_write(UC_ARM_REG_R1, 200)
    mu.reg_write(UC_ARM_REG_R2, 0)
    mu.reg_write(UC_ARM_REG_SP, 0x05018000)
    mu.reg_write(UC_ARM_REG_LR, STOP)
    mu.emu_start(entry_va, STOP, count=3000)
    return lines


def run_fn_cycle(trial: bytes, guide_off: int, osd_frame: int, crop35: int = 0):
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    for base, sz in ((0x01020000, 0x10000), (0x01C90000, 0x10000), (0x020B0000, 0x40000),
                     (0x02120000, 0x10000), (0x05000000, 0x10000)):
        mu.mem_map(base, sz)
    mu.mem_write(0x020B0000, bytes(trial[0x020B0000:0x020F0000]))
    mu.mem_write(0x01C98445, bytes([crop35]))
    for stub in (0x01021470, 0x01021450, 0x02123E70):
        mu.mem_write(stub, BX_LR)

    state = {0x5A1: guide_off, 0x294: osd_frame}
    events = []
    STOP, sp_frame = 0x0500FFF0, 0x05008000
    mu.mem_write(sp_frame, struct.pack('<4I', 0x1111, 0x2222, 0x3333, STOP))
    mu.reg_write(UC_ARM_REG_SP, sp_frame)
    mu.reg_write(UC_ARM_REG_FP, sp_frame + 0xc)

    def hook(uc, addr, size, _):
        if addr == 0x01021470:
            pid = uc.reg_read(UC_ARM_REG_R0)
            assert uc.reg_read(UC_ARM_REG_R1) == 0
            uc.reg_write(UC_ARM_REG_R0, state[pid])
        elif addr == 0x01021450:
            pid, val, bank = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R1), uc.reg_read(UC_ARM_REG_R2)
            assert bank == 0
            state[pid] = val
        elif addr == 0x02123E70:
            events.append(uc.reg_read(UC_ARM_REG_R0))

    mu.hook_add(UC_HOOK_CODE, hook)
    mu.emu_start(0x020DF2BC, STOP, count=2000)
    return mu.reg_read(UC_ARM_REG_R0), state[0x5A1], state[0x294], events


def run_postview_case(trial: bytes, guide_off: int = 0, osd_frame: int = 0, w: int = 1024, h: int = 768,
                      stride: int | None = None, d8_flag: int = 0, crop35: int = 0, sl_null: bool = False,
                      already_sent: int = 0, alloc29_fail: bool = False, rsz_p1_fail: bool = False,
                      frame_idx: int = 3):
    if stride is None:
        stride = w * 2
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    for base, sz in (
        (0x01288000, 0x60000), (0x02290000, 0x50000),
        (0x02730000, 0x20000), (0x03EB0000, 0x10000),
    ):
        mu.mem_map(base, sz)
        mu.mem_write(base, bytes(trial[base:base + sz]))

    for base, sz in (
        (0x01C70000, 0x30000), (0x02310000, 0x10000), (0x02A1C000, 0x4000),
        (0x0354C000, 0x4000),  (0x038E6000, 0x20000), (0x08000000, 0x20000),
    ):
        mu.mem_map(base, sz)

    for stub in (0x02311FA8, 0x02311FB8, 0x02311428, 0x022937A0, 0x022927C0, 0x022B81A0, 0x0229DD98):
        mu.mem_write(stub, BX_LR)

    mu.mem_write(0x01C73747, bytes([guide_off]))
    mu.mem_write(0x01C7373A, bytes([osd_frame]))
    mu.mem_write(0x01C98445, bytes([crop35]))
    mu.mem_write(0x038E6C50 + frame_idx * 0x1478 + 0xbb38, struct.pack('<I', already_sent))

    recf, desc_va, res29_desc_va = 0x08000000, 0x08000638, 0x08002000
    mu.mem_write(recf + 0x8d8, bytes([d8_flag]))
    orig_desc = struct.pack('<12I', 0, 0x40000000, 0x40000000, 0, 0x40000000, 0, stride * h, stride, w * 2, h, 2, 0)
    mu.mem_write(desc_va, orig_desc)
    res29_desc = struct.pack('<12I', 0, 0x41000000, 0x41000000, 0, 0x41000000, 0, 0x3A9800, 3200, 3200, 1200, 2, 0)
    mu.mem_write(res29_desc_va, res29_desc)

    events, scales, logs = [], [], []

    def hook_code(uc, addr, size, _):
        if addr == 0x02311FA8:
            events.append(f'lock:{uc.reg_read(UC_ARM_REG_R0):08x}')
        elif addr == 0x02311FB8:
            events.append(f'unlock:{uc.reg_read(UC_ARM_REG_R0):08x}')
        elif addr == 0x022937A0:
            rid, hptr = uc.reg_read(UC_ARM_REG_R0), uc.reg_read(UC_ARM_REG_R3)
            events.append(f'alloc:{rid:x}')
            if rid == 0x29:
                uc.mem_write(hptr, struct.pack('<2I', 0, 0) if alloc29_fail else struct.pack('<2I', 0xCAFE0029, res29_desc_va))
            elif rid == 0x18:
                uc.mem_write(hptr, struct.pack('<2I', 0xCAFE0018, 0x08003000))
            else:
                raise AssertionError(f'Unexpected res_alloc({rid:#x})')
        elif addr == 0x022927C0:
            hptr = uc.reg_read(UC_ARM_REG_R0)
            tok = struct.unpack('<I', bytes(uc.mem_read(hptr, 4)))[0]
            if tok != 0:
                events.append(f'free:{tok & 0xFF:x}')
                uc.mem_write(hptr, struct.pack('<2I', 0, 0))
        elif addr == 0x022B81A0:
            sp = uc.reg_read(UC_ARM_REG_SP)
            hw_va = struct.unpack('<I', bytes(uc.mem_read(sp, 4)))[0]
            hw = struct.unpack('<16I', bytes(uc.mem_read(hw_va, 64)))
            sub = struct.unpack('<8I', bytes(uc.mem_read(hw[15], 32)))
            events.append(f'rsz_p{len(scales) + 1}')
            scales.append((sub[2], sub[3]))
            uc.reg_write(UC_ARM_REG_R0, 0 if (rsz_p1_fail and len(scales) == 1) else 1)
        elif addr in (0x02311428, 0x0229DD98):
            logs.append(uc.reg_read(UC_ARM_REG_R0))
            uc.reg_write(UC_ARM_REG_R0, 0)

    mu.hook_add(UC_HOOK_CODE, hook_code)
    sentinels = (
        (UC_ARM_REG_R0, 0x10101010), (UC_ARM_REG_R1, 0x20202020),
        (UC_ARM_REG_R2, 0x30303030), (UC_ARM_REG_R3, 0x40404040),
        (UC_ARM_REG_R4, frame_idx),  (UC_ARM_REG_R5, recf),
        (UC_ARM_REG_R7, 0x77777777), (UC_ARM_REG_R8, 0x88888888),
        (UC_ARM_REG_R9, 0x99999999), (UC_ARM_REG_R10, 0 if sl_null else desc_va),
        (UC_ARM_REG_R11, 0xBBBBBBBB), (UC_ARM_REG_SP, 0x08018000),
    )
    for reg, val in sentinels:
        mu.reg_write(reg, val)
    mu.reg_write(UC_ARM_REG_R6, 0xDEADBEEF)

    mu.emu_start(0x022D0370, 0x022D0374, count=300000)
    assert mu.reg_read(UC_ARM_REG_PC) == 0x022D0374
    assert mu.reg_read(UC_ARM_REG_R6) == 0x6C50
    for reg, exp_v in sentinels:
        assert mu.reg_read(reg) == exp_v
    return dict(events=events, scales=scales, logs=logs, desc_unchanged=(bytes(mu.mem_read(desc_va, 48)) == orig_desc))


def verify_all(trial: bytes) -> None:
    rsz_tests = [
        ("OFF (guide=1)",        1, 1, 0, 0, (16, 12, 11648, 8736)),
        ("60MP (GRID 9, osd=0)", 1, 0, 0, 0, (2704, 2028, 8960, 6720)),
        ("40MP (GRID 24, osd=3)",1, 0, 3, 0, (4368, 3276, 7296, 5472)),
        ("24MP (HD, osd=1)",     1, 0, 1, 0, (6000, 4500, 5664, 4248)),
        ("CUSTOM (osd=2)",       1, 0, 2, 0, (16, 12, 11648, 8736)),
        ("35mm Mode (cmos=3)",   3, 0, 0, 0, (128, 14, 9552, 6368)),
        ("4K Movie (cmos=4)",    4, 0, 0, 0, (20, 32, 3868, 2176)),
        ("Postview pass (r8=2)", 1, 0, 0, 2, (99, 88, 4000, 3000)),
    ]
    for name, cmos, goff, ofrm, r8, expected in rsz_tests:
        assert run_rsz_case(trial, cmos, goff, ofrm, r8) == expected, name

    for cw, ch in ((8960, 6720), (7296, 5472), (5664, 4248)):
        for sz, ow, oh in (("L-4:3", 11648, 8736), ("M-4:3", 8256, 6192), ("S-4:3", 4000, 3000), ("L-1:1", 8736, 8736)):
            ret, _, _, px, py = run_rsz_scale_hw(trial, ch if sz == "L-1:1" else cw, ch, ow, oh)
            assert ret == 0 and 0 < px < 0x4000 and 0 < py < 0x4000

    assert run_osd_case(trial, 0x03EB9C38, 0x042086D4, disp_on=0, osd_frame=0) == []
    assert run_osd_case(trial, 0x03EB9C38, 0x042086D4, hidden=1,  osd_frame=0) == []
    assert run_osd_case(trial, 0x03EB9C38, 0x042086D4, crop35=1,  osd_frame=0) == []
    for entry_va, wbase in OSD_STUBS:
        thick = 2 if wbase == 0x04208B6C else 1
        lv = (0, 0, 1280, 960) if wbase in (0x0420823C, 0x04208B6C) else (0, 0, 960, 720)
        for ofrm, sq10 in ((0, 788), (3, 641), (1, 498)):
            cw, ch = (lv[2] * sq10 + 512) >> 10, (lv[3] * sq10 + 512) >> 10
            bx, by = lv[0] + ((lv[2] - cw) >> 1), lv[1] + ((lv[3] - ch) >> 1)
            exp = [
                (0x00, bx,          by,          thick, ch,    100, 200),
                (0x54, bx+cw-thick, by,          thick, ch,    100, 200),
                (0xa8, bx,          by,          cw,    thick, 100, 200),
                (0xfc, bx,          by+ch-thick, cw,    thick, 100, 200),
            ]
            assert run_osd_case(trial, entry_va, wbase, osd_frame=ofrm, lv=lv) == exp

    for args, exp in (
        ((1, 1, 0), (0, 0, 0, [0x50A])),
        ((0, 0, 0), (0, 0, 3, [0x50A])),
        ((0, 3, 0), (0, 0, 1, [0x50A])),
        ((0, 1, 0), (0, 1, 1, [0x50A])),
        ((0, 2, 0), (0, 1, 2, [0x50A])),
        ((1, 0, 1), (0, 1, 0, [])),
    ):
        assert run_fn_cycle(trial, *args) == exp

    mu2 = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu2.mem_map(0x020E0000, 0x10000)
    mu2.mem_map(0x05000000, 0x10000)
    mu2.mem_write(0x020E0000, bytes(trial[0x020E0000:0x020F0000]))
    mu2.mem_write(0x05008000, struct.pack('<6I', 0, 0, 0, 0, 0, 0x0500FFF0))
    mu2.reg_write(UC_ARM_REG_SP, 0x05008000)
    mu2.emu_start(0x020E2E60, 0x0500FFF0, count=50)
    assert mu2.reg_read(UC_ARM_REG_R0) == 1

    LOCK_SEQ = ['lock:06020300', 'alloc:29', 'alloc:18', 'rsz_p1', 'rsz_p2', 'free:18', 'free:29', 'unlock:06020300']
    pv_cases = (
        (dict(guide_off=1, osd_frame=0),                             [],                []),
        (dict(guide_off=0, osd_frame=0, w=1024, h=768),              LOCK_SEQ,          [(0x0C3F, 0x0C3E), (0x1000, 0x1000)]),
        (dict(guide_off=0, osd_frame=3, w=1280, h=960),              LOCK_SEQ,          [(0x09FE, 0x09FE), (0x1000, 0x1000)]),
        (dict(guide_off=0, osd_frame=1, w=1024, h=768, stride=2560), LOCK_SEQ,          [(0x07BD, 0x07BD), (0x1000, 0x1000)]),
        (dict(guide_off=0, osd_frame=0, d8_flag=4),                  [],                []),
        (dict(guide_off=0, osd_frame=0, crop35=1),                   [],                []),
        (dict(guide_off=0, osd_frame=0, sl_null=True),               [],                []),
        (dict(guide_off=0, osd_frame=0, already_sent=1),             [],                []),
        (dict(guide_off=0, osd_frame=0, alloc29_fail=True),          ['lock:06020300', 'alloc:29', 'unlock:06020300'], []),
        (dict(guide_off=0, osd_frame=0, rsz_p1_fail=True),           ['lock:06020300', 'alloc:29', 'alloc:18', 'rsz_p1', 'free:18', 'free:29', 'unlock:06020300'], [(0x0C3F, 0x0C3E)]),
    )
    for kw, exp_ev, exp_sc in pv_cases:
        res = run_postview_case(trial, **kw)
        assert res['events'] == exp_ev and res['scales'] == exp_sc and res['logs'] == [] and res['desc_unchanged']

    print('ALL V1.9.4 UNICORN ARM32 VERIFICATIONS PASSED!')


def main() -> None:
    ap = argparse.ArgumentParser(description='Run Unicorn ARM32 verification on a patched GFX100S 2.13 V1.9.4 RAM image.')
    ap.add_argument('--patched-bin', required=True, type=Path, help='Patched GFX100S 2.13 RAM image')
    args = ap.parse_args()
    verify_all(args.patched_bin.read_bytes())


if __name__ == '__main__':
    main()
