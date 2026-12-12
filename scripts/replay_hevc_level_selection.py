"""HEVC RASC level selection, using 2.13 native fps and rate-control parameter layouts."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_rasc_encoder_height import build_decoder, program_decoder
from replay_encoder_session import PROGRAM_FILE_OFFSET

OPTIONS = LOAD_BASE + 0x4A1CC
RC = LOAD_BASE + 0x4A1E8
RUNTIME = LOAD_BASE + 0x455FC
VUI = LOAD_BASE + 0x398C4
FLAGS = LOAD_BASE + 0x455CC
STATE = 0x600000
PROC = 0x610000
PARAM = 0x620000
PACKET = 0x630000
RETURN = 0x730000

# In 2.13 the native 23.98p menu row sends these integer parameter values.
# The function accepts the native words separately to permit use from host replay.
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
    frame_capabilities=0,
):
    m = LevelMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=LOAD_BASE + RETURN)
    # Native resets for level, RC defaults, supported formats, feature flags and VUI.
    m.regs['r11'] = RUNTIME
    m.run(0x962A, 0x967E)
    m.run(0x974F, 0x9796)
    m.run(0x9861, 0x98BA)
    m.run(0x98EF, 0x990D)
    assert (m.get(OPTIONS + 4, 4), m.get(RUNTIME + 0x52, 1), m.get(FLAGS + 8, 4)) == (0, 0x13, 0x4EC8)

    if command_ring is None:
        command_ring = [dict(code='0x3f2', data=x) for x in ((1, 16), (16, 0), (5, 1))]
        command_ring += [dict(code='0x3e9', data=[])]
    assert command_ring[-1] == dict(code='0x3e9', data=[])
    for msg in command_ring[:-1]:
        assert msg['code'] == '0x3f2'
        for i, v in enumerate(msg['data']):
            m.put(PARAM + 8 + 4 * i, 4, v)
        # SET_OPTION payload dispatch through setter, stopping at success/failure responses.
        m.regs.update(r11=PARAM, r13=0xFF000000)
        m.run(0x5D39, {0x5DBB, 0x5E70})
        assert m.exit_pc == 0x5DBB
    assert (m.get(OPTIONS + 4, 4), m.get(RUNTIME + 0x50, 1), m.get(RUNTIME + 0x36C8, 1)) == (0, 16, 1)

    # Native 0x0BBB parameter payloads. The RTOS queues carrying these messages
    # and the hardware work between the replayed CPU ranges are outside this test.
    m.put(PROC + 0xF8, 4, 0)
    if parameter_ring is None:
        parameter_ring = [
            dict(code='0xbbb', data=x)
            for x in ((9, fps_q16), (10, rc_mode, target_bps), (15, 0xFFFFFFFC, 0x06060102, *([0] * 8)))
        ]
    for msg in parameter_ring:
        assert msg['code'] == '0xbbb'
        values = msg['data']
        for i, v in enumerate(values):
            m.put(PARAM + 4 * i, 4, v)
        m.regs.update(r0=PARAM, r1=4 * len(values), r2=PROC, lr=LOAD_BASE + RETURN)
        m.run(0x1C02, RETURN)

    m.regs['r0'] = PROC
    m.run(0x1CD1, 0x1D25)
    assert (m.get(RC + 0x40, 4), m.get(RC + 0x3C, 4)) == (fps_q16, target_bps)
    # Project the stock BB9 packet's flags, format and geometry into a fresh
    # picture state. The hardware capability word is controlled independently.
    m.put(PACKET + 0x10, 4, 4)
    m.put(PACKET + 0x14, 2, height)
    m.put(PACKET + 0x16, 2, width)
    m.put(PACKET + 0x18, 2, 0x121)
    m.put(STATE + 0x1A0, 4, 0)
    m.put(RUNTIME + 0x4B30, 4, 0)
    m.put(0xFF02B074, 4, frame_capabilities)
    m.regs.update(r13=STATE, r10=m.get(PACKET + 0x10, 4), r7=RUNTIME, r11=PACKET - 0xC)
    alignment = m.run(0x77C0, 0x78E3, watch={0x78AB})
    assert [r['r3'] for _, _, r in alignment] == [3]
    assert (m.get(STATE + 0x1A0, 2), m.get(STATE + 0x1A2, 2)) == (width, height)
    m.run(0x7956, 0x795D)
    m.run(0x7962, 0x798A)
    m.regs['r10'] = RC
    m.run(0x7A88, 0x7A8B)
    m.run(0x7A8F, 0x7A93)
    m.regs['r3'] = 0
    m.run(0x7437, 0x743A)
    checks = m.run(0x7AE0, 0x7449, watch={0x7BA3, 0x7BA5, 0x7BAA, 0x7BAF, 0x7BB4, 0x81D1, 0x81EE})
    row_match = [r for pc, _, r in checks if pc == 0x81D1]
    if len(row_match) != 1:
        raise ValueError('Selector did not choose an actual table row')
    selected_row = row_match[0]['lr']
    matching = 0x10410 + selected_row * 20
    enum = m.get(OPTIONS + 4, 4)
    idc = m.get(STATE + 0x118, 1)
    tier = m.get(STATE + 0x119, 1)
    assert (tier, idc, enum) == struct.unpack_from('<BBxH', program, matching + 13)
    return dict(
        visible=[width, height],
        coded=[m.get(STATE + 0x194, 2), m.get(STATE + 0x196, 2)],
        fps_q16=fps_q16,
        parameter_mode=rc_mode,
        applied_rc_mode=m.get(RC + 0x24, 4),
        applied_bitrate=m.get(RC + 0x3C, 4),
        gop_p_count=m.get(RC + 0x36, 2),
        nalu_format=m.get(RUNTIME + 0x50, 1),
        profiling=m.get(RUNTIME + 0x36C8, 1),
        frame_format=m.get(PACKET + 0x18, 2),
        precision_offsets=[m.get(STATE + 0x1C6, 1), m.get(STATE + 0x1C7, 1)],
        vui_copied=all(m.get(STATE + 0x138 + i, 4) == m.get(VUI + 0x10 + i, 4) for i in range(0, 40, 4)),
        alignment_samples=1 << alignment[0][2]['r3'],
        selector_fps_whole=(m.get(STATE + 0x11C, 4) + 65535) >> 16,
        selector_partition_value=m.get(STATE + 0x21F, 1),
        rows_examined=sum(pc == 0x7BA3 for pc, _, _ in checks),
        selected_row_offset=hex(matching),
        level_idc=idc,
        tier=tier,
        level_enum=enum,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--host-json', type=Path, help='Replay ARM session options from replay_stock_encoder_options.py'
    )
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    with args.dat.open('rb') as f:
        f.seek(PROGRAM_FILE_OFFSET)
        region = bytes(x ^ 255 for x in f.read(0x100000))
    assert sha256(region).hexdigest() == 'c23923a1e43dc775b2a976297601969dcdf9053d0bace541c92232e7646493ed'
    program = region[: struct.unpack_from('<I', region, 0x60)[0]]
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        results = [
            run_selector(program, decode, w, h, FPS_Q16, mode, rate)
            for w, h in [(3840, 2160), (3882, 2912)]
            for mode, rate in RATE_SETTINGS
        ]
        assert [[r['level_idc'], r['tier']] for r in results] == [
            [153, 1],
            [156, 1],
            [183, 1],
            [180, 1],
            [180, 1],
            [183, 1],
        ]
        assert [r['coded'] for r in results] == [[3840, 2160]] * 3 + [[3888, 2912]] * 3
        ten_bit_path = run_selector(
            program, decode, 3882, 2912, FPS_Q16, 1, 101711872, frame_capabilities=1 << 24
        )
        assert results[3]['precision_offsets'] == [0, 0] and ten_bit_path['precision_offsets'] == [2, 2]
        assert all(
            ten_bit_path[key] == results[3][key]
            for key in ('alignment_samples', 'coded', 'level_idc', 'tier')
        )
        # The 400 Mb/s long-GOP host row sends mode 1; the all-I row sends mode 3.
        long_gop_400 = [
            run_selector(
                program,
                decode,
                w,
                h,
                FPS_Q16,
                1,
                406847488,
                command_ring=[
                    dict(code='0x3f2', data=[1, 16]),
                    dict(code='0x3f2', data=[16, 11]),
                    dict(code='0x3f2', data=[5, 1]),
                    dict(code='0x3e9', data=[]),
                ],
            )
            for w, h in [(3840, 2160), (3882, 2912)]
        ]
        assert [[r['applied_rc_mode'], r['level_idc'], r['tier']] for r in long_gop_400] == [[2, 183, 1]] * 2
        # Threshold check: only change exact target bps by one across a table limit.
        edge = [
            run_selector(program, decode, 3840, 2160, FPS_Q16, 1, rate) for rate in (100000000, 100000001)
        ]
        assert [r['level_idc'] for r in edge] == [150, 153]
        summary = dict(
            menu_parameter_cases=results,
            long_gop_400=long_gop_400,
            bitrate_boundary=edge,
            frame_capability_bit24=ten_bit_path,
        )
        if args.host_json:
            captured = []
            host_cases = [c for c in json.loads(args.host_json.read_bytes()) if c['codec'] == 'H.265']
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
                    assert item['gop_p_count'] == 11 * c['gop_field'] and item['vui_copied']
                    captured.append(item)
            assert [r['level_idc'] for r in captured] == [
                153,
                153,
                156,
                156,
                183,
                183,
                180,
                180,
                180,
                180,
                183,
                183,
            ]
            summary['host_ring_cases'] = captured
    print(json.dumps(summary, indent=2))


if __name__ == '__main__':
    main()
