"""Replay the GFX100S 2.13 AVC automatic-level selector from native RASC bytes."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_encoder_session import PROGRAM_FILE_OFFSET
from replay_rasc_encoder_height import build_decoder, program_decoder

OPTS = LOAD_BASE + 0x4ADB4
RC = LOAD_BASE + 0x4ADC4
RUNTIME = LOAD_BASE + 0x461CC
CACHE = LOAD_BASE + 0x4625C
STATE, PROC, PARAM, PACKET, RETURN = 0x600000, 0x610000, 0x620000, 0x630000, 0x730000
FPS_Q16 = 0x17FAE1
RATE_SETTINGS = [(1, 101711872), (1, 203423744), (3, 406847488)]


def run_selector(
    program,
    decode,
    width,
    height,
    fps_q16,
    rc_mode,
    target_bps,
    command_ring=None,
    parameter_ring=None,
    packet=None,
    machine=None,
    state=STATE,
):
    m = LevelMachine(program, decode) if machine is None else machine
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0)

    # Native reset ranges for default RC/current and requested options. 0x7bb7
    # aligns an unrelated pointer and 0x7c87-90 writes an MMIO byte.
    m.run(0x7B87, 0x7BB7)
    m.run(0x7BBA, 0x7BD2)
    m.regs.update(r3=RC)
    m.run(0x7C90, 0x7CDA)
    m.run(0x805E, 0x80A5)
    assert (m.get(RUNTIME + 2, 1), m.get(RUNTIME + 0x10, 4), m.get(OPTS + 4, 4)) == (1, 70, 1)
    # Default fixture mirrors the native host's UHD case with GOP field zero.
    # Supplying both rings replays the individual host capture, including GOP/VUI.
    if command_ring is None:
        command_ring = [dict(code='0x3f2', data=x) for x in ((1, 16), (16, 0), (38, 0x80008), (5, 1))]
        command_ring += [dict(code='0x3e9', data=[])]
    assert command_ring[-1] == dict(code='0x3e9', data=[])
    for msg in command_ring[:-1]:
        assert msg['code'] == '0x3f2'
        for i, v in enumerate(msg['data']):
            m.put(PARAM + 8 + 4 * i, 4, v)
        m.regs.update(r13=PARAM, r12=0xFF000000)
        m.run(0x6538, {0x684C, 0x687B})
        assert m.exit_pc == 0x684C
    assert m.get(OPTS + 4, 4) == 1 and m.get(RC + 0x38, 2) == 0

    # Native reset of the VUI payload store before the last frame parameter.
    m.regs['r2'] = 0
    m.run(0x7D0D, 0x7D30)
    if parameter_ring is None:
        parameter_ring = [
            dict(code='0xbbb', data=x)
            for x in ((9, fps_q16), (10, rc_mode, target_bps), (15, 0xFFFFFFFC, 0x06060102, *([0] * 8)))
        ]
    m.put(PROC + 0xF8, 4, 0)
    for msg in parameter_ring:
        assert msg['code'] == '0xbbb'
        words = msg['data']
        for i, v in enumerate(words):
            m.put(PARAM + 4 * i, 4, v)
        m.regs.update(r0=PARAM, r1=len(words) * 4, r2=PROC, lr=LOAD_BASE + RETURN)
        m.run(0x6416, RETURN)
    m.regs['r0'] = PROC
    m.run(0x17DA, 0x1828)
    assert (m.get(RC + 0x40, 4), m.get(RC + 0x3C, 4)) == (fps_q16, target_bps)

    # Project only dimensions from a non-rotated frame packet to a new context.
    if packet is None:
        m.put(PACKET + 0x14, 2, height)
        m.put(PACKET + 0x16, 2, width)
    else:
        assert struct.unpack_from('<HH', packet, 0x14) == (height, width)
        for i, byte in enumerate(packet):
            m.put(PACKET + i, 1, byte)
    m.put(state + 0xF8, 4, 0)
    m.regs.update(r0=PACKET - 0xC, lr=0, r13=state, r1=0, r2=0)
    m.run(0x1851C, 0x18584)
    assert (m.get(state + 0xF8, 2), m.get(state + 0xFA, 2)) == (width, height)

    # Native geometry cache comparison/copy needs explicitly initialized bytes.
    for i in range(0x48):
        m.put(CACHE + i, 1, 0)
        if state + 0xD8 + i not in m.memory:
            m.put(state + 0xD8 + i, 1, 0)
    m.regs.update(r0=state)
    checks = m.run(0x69DB, 0x6C41, watch={0x6B39, 0x6B53, 0x6B6B})
    m.run(0x6C72, 0x6C82)
    matched = [r for pc, _, r in checks if pc == 0x6B53]
    if len(matched) != 1:
        raise ValueError('No automatic-level table row matched')
    row = matched[0]
    offset = row['r3'] - LOAD_BASE
    caps = struct.unpack_from('<4IHH', program, offset)
    enum = next(r['r4'] for pc, _, r in checks if pc == 0x6B6B)
    assert caps[-1] == enum
    idc = m.get(state + 0x73, 1)
    assert m.get(state + 0x158, 1) == idc
    return dict(
        visible=[width, height],
        coded=[m.get(state + 0xEC, 2), m.get(state + 0xEE, 2)],
        fps_q16=fps_q16,
        parameter_mode=rc_mode,
        applied_rc_mode=m.get(RC + 0x24, 4),
        applied_bitrate=m.get(RC + 0x3C, 4),
        ref_state=m.get(RC + 0x38, 2),
        compared_kbps=row['r0'],
        macroblocks_per_frame=row['r12'],
        macroblocks_per_second=row['r11'],
        buffered_macroblocks=row['r8'],
        other_limit_input=row['r9'],
        row_caps=list(caps[:5]),
        rows_examined=sum(pc == 0x6B39 for pc, _, _ in checks),
        selected_row_offset=hex(offset),
        level_enum=enum,
        level_idc=idc,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--host-json', type=Path, help='original ARM ring captures from replay_stock_encoder_options.py'
    )
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    with args.dat.open('rb') as f:
        f.seek(PROGRAM_FILE_OFFSET)
        region = bytes(x ^ 255 for x in f.read(0x100000))
    assert sha256(region).hexdigest() == 'c23923a1e43dc775b2a976297601969dcdf9053d0bace541c92232e7646493ed'
    start = 0x68000
    program = region[start : start + struct.unpack_from('<I', region, start + 0x60)[0]]
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        results = [
            run_selector(program, decode, w, h, FPS_Q16, mode, rate)
            for w, h in ((3840, 2160), (3882, 2912))
            for mode, rate in RATE_SETTINGS
        ]
        assert [r['level_idc'] for r in results] == [51, 51, 61, 60, 60, 61]
        edge = [
            run_selector(program, decode, 3882, 2912, FPS_Q16, 1, rate) for rate in (240000999, 240001000)
        ]
        assert [r['level_idc'] for r in edge] == [60, 61]
        summary = dict(menu_parameter_cases=results, bitrate_boundary=edge)
        if args.host_json:
            captured = []
            host_cases = [c for c in json.loads(args.host_json.read_bytes()) if c['codec'] == 'H.264']
            for w, h in ((3840, 2160), (3882, 2912)):
                for c in host_cases:
                    item = run_selector(
                        program,
                        decode,
                        w,
                        h,
                        c['fps_q16'],
                        c['rc_mode'],
                        c['bitrate_bps'],
                        c['command_ring'],
                        c['parameter_ring'],
                    )
                    item.update(quality_field=c['quality_field'], gop_field=c['gop_field'])
                    captured.append(item)
            assert [r['level_idc'] for r in captured] == [51, 51, 51, 51, 61, 61, 60, 60, 60, 60, 61, 61]
            summary['host_ring_cases'] = captured
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
