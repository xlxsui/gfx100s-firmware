"""GFX100S 2.13 AVC ME command coordinates versus TRF input order.

Run the first-picture scalar loops separately. The row loop receives supplied
TRF readiness and one synthetic word per MB, even with final ME issue held.
Credits, status, side data and execution order are controls. These probes
cannot establish actual FIFO provenance, YC returns or a timing bound.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_backend_records import worker
from replay_avc_row_dma import ROW, WORKER, PICTURE
from replay_avc_src_queue import start, step, enc, ME, C
from replay_avc_trf_32 import detached
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_trf_status import prepare, transform, TRF
from replay_avc_yc_group import CORE, ENGINE, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

SIDE = CORE + 0x89C
OFFSETS = (0x1C, 0x38, 0x3C, 8, 4, 0)


def command(m):
    return [m.get(ME + i, 4) for i in OFFSETS]


def me(before, after, g):
    m = start(before, after)
    n = m.get(C + 0xFE, 2) + 1
    width = m.get(C + 0x54, 2)
    rows = min(2, m.get(C + 0x56, 2) - 2 * g)
    assert n == (width + 1) // 2 and m.get(C + 0x41, 1) == 0
    reads = []
    writes = []
    coords = []
    get, put = m.get, m.put

    def read(a, w):
        assert not (TRF <= a < TRF + 256 or SIDE <= a < SIDE + 16)
        if ME <= a < ME + 256:
            reads.append(a - ME)
        return get(a, w)

    def write(a, w, v):
        assert not (TRF <= a < TRF + 256 or SIDE <= a < SIDE + 16)
        if ME <= a < ME + 256:
            writes.append(a - ME)
        put(a, w, v)

    m.get, m.put = read, write
    for _ in range(3):
        assert step(m) == 0
        m.run(0x2BC32, 0x2B8F0)
    for i in range(n):
        assert step(m) == 1
        m.put(ENGINE + 0x48, 4, enc(i + 1))
        m.put(ENGINE + 0x4C, 4, 0)
        if i == n - 1:
            held = detached(m)
            old = command(held)
            held.put(ME + 0x2C, 4, 0)
            held.run(0x2BC32, 0x290F0)
            assert held.regs['r1'] == 0x1F408 and command(held) == old
            # Tag the four 6-bit fields independently. These include padded
            # positions, so the encoded words alone cannot count real MBs.
            tagged = detached(m)
            assert tagged.get(C + 0x18, 4) == 0
            tagged.put(C + 0x18, 4, 0x241E1812)
            tagged.run(0x2BC32, 0x2BAF2)
        hits = m.run(0x2BC32, 0x2BAF2, watch=(0x2A020, 0x2A48D, 0x29E27, 0x29E32))
        block = [(r['r2'], r['r0']) for pc, _, r in hits if pc == 0x2A020]
        assert block == [
            (x, y) for y in range(2 * g, 2 * g + rows) for x in range(2 * i, min(width, 2 * i + 2))
        ]
        assert [pc for pc, _, _ in hits if pc != 0x2A020] == [0x2A48D, 0x29E27, 0x29E32]
        coords.extend(block)
        if i + 1 < n:
            m.run(0x2BAF2, 0x2B8F0)
    del m.get, m.put
    assert writes == [0x20, 0x50, 0x24] + list(OFFSETS) * n and reads == [0x2C] * (n + 3)
    cmd = command(m)
    assert command(tagged) == cmd[:4] + [cmd[4] | (36 << 25) | (30 << 9), cmd[5] | (24 << 25) | (18 << 9)]
    info = dict(
        submits=n,
        last_block=block,
        last_by_offset={hex(k): hex(v) for k, v in zip(OFFSETS, cmd)},
        tagged_04_00=list(map(hex, command(tagged)[-2:])),
        held_reason=hex(held.regs['r1']),
    )
    return m, held, tagged, coords, info


def row(source, g, last_word=0x01190000, last_me=0x2AB):
    m, _ = prepare(worker(source, g))
    n = m.get(WORKER, 2) * m.get(WORKER + 2, 2)
    assert m.get(PICTURE + 0xB0, 4) == 0
    inputs = []
    results = []
    commands = []
    samples = []
    get, put = m.get, m.put

    def coord(reg):
        p = m.regs[reg]
        return get(p, 2), get(p + 2, 2)

    def read(a, w):
        assert not (ENGINE <= a < ENGINE + 0x400 or SIDE <= a < SIDE + 16)
        if a == TRF + 8:
            return 9
        if a in (TRF + 0x84, TRF + 0x8C):
            return 2
        if a == TRF + 0x6C:
            assert len(inputs) == len(commands)
            inputs.append(coord('r12'))
            return last_word if len(inputs) == n else 0x01190000
        if ME <= a < ME + 0x100:
            assert a == ME + 0x28 and len(commands) == len(samples) + 3
            p = m.regs['r7']
            assert coord('r7') == inputs[len(samples)] and get(p + 0x60, 4) == commands[len(samples)]
            v = last_me if len(samples) == n - 1 else 0x2AB
            samples.append((p, v))
            return v
        return get(a, w)

    def write(a, w, v):
        assert a != TRF + 0x6C and not SIDE <= a < SIDE + 16
        if a == TRF + 0x10:
            if v:
                assert coord('r12') == inputs[len(commands)]
                assert get(TRF + 0x18, 4) == get(
                    0x2D1C8 + 4 * ((last_word >> 16) & 63 if len(commands) == n - 1 else 25), 4
                )
            commands.append(v)
        if ME <= a < ME + 0x100:
            assert a == ME + 0x28 and v == 1
            p, value = samples[len(results)]
            assert get(p + 0x6C, 4) == value & 0x3FF
            results.append((coord('r7'), len(commands), value & 0x3FF))
        put(a, w, v)

    m.get, m.put = read, write
    transform(m, get)
    del m.get, m.put
    assert len(inputs) == len(results) == n and len(commands) == n + 3
    assert all(commands[:n]) and commands[n:] == [0, 0, 0]
    assert results[-1] == (inputs[-1], n + 2, last_me & 0x3FF)
    assert m.get(CORE + 0x1942, 2) == m.get(WORKER + 2, 2)
    dev = [(a, v) for a, w, v in m.all_writes if TRF <= a < TRF + 0x100]
    return inputs, commands, results, dev, m.all_writes


def side(after, g):
    # Isolate the four-byte side ring with synthetic post-selection bytes.
    q = SIDE
    p = after.get(C + 0x1A8, 4)
    assert after.get(p + 0xB0, 4) == 0
    results = []
    for enable in (0, 1):
        m = clone(after)
        m.regs.update(r13=C, r0=p, r12=31, r11=29)
        m.run(0x2B8D0, 0x2B8D5)
        assert m.regs['r9'] == q
        m.put(p + 0xB0, 4, enable)
        m.put(p + 0xCF, 1, 29)
        m.put(C + 2, 1, 1)
        m.put(C + 3, 1, 0)
        m.run(0x2B997, 0x2BA54)
        assert [m.get(q + i, 4) for i in (0, 4, 8, 12)] == [enable, 0, enable * 0x21F1F, 0]
        # Copy the two counters and payloads only. Test the first column
        # of the even row, where the optional consumer is eligible.
        t = worker(after, g)
        for a in range(q, q + 16, 4):
            t.put(a, 4, m.get(a, 4))
        t.put(PICTURE + 0xB0, 4, enable)
        rec = 0x42BB0
        t.put(rec, 2, 0)
        t.put(rec + 2, 2, 2 * g)
        t.regs.update(r9=WORKER, r12=rec, r13=0, r8=ROW)
        t.put(TRF + 0x6C, 4, 0x01190000)
        t.run(0x2C673, 0x2C72E)
        assert t.get(q + 4, 4) == enable and t.get(ROW + 5, 1) == t.get(rec + 0xD, 1) == 31 * enable
        t.run(0x2C72E, 0x2C76F)
        assert t.get(rec + 0xD, 1) == 25
        results.append(
            dict(B0=enable, side=hex(m.get(q + 8, 4)), consumed=t.get(q + 4, 4), byte_D=[31 * enable, 25])
        )
    return results


def trial(saved, g):
    before, after = saved[g]
    m, held, tagged, coords, info = me(before, after, g)
    ref = row(m, g)
    sequence, commands, results, dev, writes = ref
    assert len(coords) == len(sequence) == len(set(coords)) and set(coords) == set(sequence)
    # 2x2 traversal and the staggered row scan differ at adjacent pairs.
    expected = coords[:]
    if g == 90:
        for i in range(3, len(expected) - 1, 4):
            expected[i], expected[i + 1] = expected[i + 1], expected[i]
    assert expected == sequence
    mismatches = sum(a != b for a, b in zip(coords, sequence))
    assert mismatches == (242 if g == 90 else 0)

    # ME.0 has not received the last command in the first fork. Keep
    # readiness and device data independent of ME issue in both forks.
    for control in (held, tagged):
        assert row(control, g)[:4] == ref[:4]
    alt = row(m, g, last_me=0x7CD)
    assert alt[0:2] == ref[0:2] and alt[3] == dev
    assert len(alt[-1]) == len(writes)
    changed = [(a, b) for a, b in zip(writes, alt[-1]) if a != b]
    assert len(changed) == 1
    a, b = changed[0]
    assert a[:2] == b[:2] and a[0] in (0x42BB0 + 124 * i + 0x6C for i in range(4))
    assert a[2] == 0x2AB and b[2] == 0x3CD

    alt = row(m, g, last_word=0x012C0000)
    assert alt[:3] == ref[:3] and len(alt[3]) == len(dev)
    assert [(a, b) for a, b in zip(dev, alt[3]) if a != b] == [
        ((TRF + 0x18, 0x414141), (TRF + 0x18, 0x726161))
    ]
    return dict(
        group=g,
        me=info,
        macroblocks=len(coords),
        different_positions=mismatches,
        me_tail=coords[-6:],
        trf_tail=sequence[-6:],
        last_trf_command=hex(commands[-4]),
        held_or_tagged_me_same_trf_writes=True,
        me_28_sample_count=len(results),
        me_28_tail_xy_prior_command_count_low10=results[-3:],
        last_me_28_changed_only=hex(a[0]),
        last_mbi_only_changed_trf_18=['0x414141', '0x726161'],
        side_controls=side(after, g),
        lower_bounds_ms=dict(last_row=None, all_yc=None),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run without -O so replay assertions are active.')
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553 and startup['bitrate_bps'] == 101711872
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            saved = {}
            experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
            cases[mode] = trial(saved, (host.height - 1) // 32)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
