"""GFX100S 2.13 AVC final-row record header, ring selection and publication.

The producer job and row geometry come from the modeled recording setup.
Intermediate ring addresses, cursors, queue state and delivery are controls.
There is no model of transform output data, YC responses or physical time.
"""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_row_dma import ROW, WORKER, PICTURE, PORT, FREE, STACK, RingRun, row_case
from replay_avc_sdma_sources import direct
from replay_avc_src_join import begin_row
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_yc_group import CORE, ENGINE, SHARED, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_stock_encoder_options import session_options
from replay_avc_slice_writer import producer_records
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program


def batch(m, mb_h, group):
    # Resume after the worker's intermediate block setup. Preserve the
    # native quotient, batch size, odd final-row flag and both tag bytes.
    m.put(WORKER + 4, 2, mb_h)
    m.put(WORKER + 0x78, 4, group)
    m.regs.update(r13=WORKER, r11=PICTURE, r8=ROW)
    m.run(0x2D42A, 0x2D3BE)
    count = m.get(WORKER, 2)
    assert count == min(2, mb_h - 2 * group)
    assert m.get(WORKER + 0x50, 1) == int(count == 1)
    tag = m.get(ROW + 0xB, 1)
    assert tag == m.get(ROW + 0x73, 1) == (2 * group // m.get(PICTURE + 0x248, 2)) & 255
    return count, tag


BLOCKS = (0x780000, 0x790000, 0x7C0000, 0x800000)


def last_record(program, decode, record, *, native_layout=False):
    """Build the final row for either producer_records() job, retaining its table and geometry."""
    payload = bytes.fromhex(record['job_payload_hex'])
    width, height = struct.unpack_from('<HH', payload, 0x28)
    assert (width, height) == tuple(record['mb_wh'])
    table = struct.unpack_from('<I', payload, 0x30)[0]
    # These job fields match the dispatched worker's +23C and +248
    # for both tested sessions. The independent mailbox replay checks that mapping.
    m = RingRun(program, decode)
    m.put(PICTURE + 0x248, 2, struct.unpack_from('<H', payload, 0x4C)[0])
    m.put(PICTURE + 0x25F, 1, 0)
    count, tag = batch(m, height, (height - 1) // 2)
    shifts = struct.unpack_from('<BB', payload, 0x1A)
    assert shifts == (16, 18)
    layout = (shifts, BLOCKS) if native_layout else None
    row = row_case(
        program, decode, table, height, height - 1, count - 1, 'ready', header=(tag, width), layout=layout
    )
    row['block_shifts'] = list(shifts) if native_layout else [12, 12]
    assert [int(w, 16) for w in row['record_words'][:2]] == [width << 16 | tag, 0]
    return row


def worker(snapshot, group):
    """Retain the dispatched 153-word record for the final group, including both row tags."""
    m = clone(snapshot)
    begin_row(m, group)
    m.run(0x2D351, 0x30295)
    assert m.regs['r2'] == group * 2
    m.regs.update(r7=WORKER, r13=PICTURE)
    m.run(0x302B0, 0x30302)
    m.regs.update(r5=CORE, r13=WORKER, r11=PICTURE, r8=ROW, sp=STACK)
    m.run(0x2D42A, 0x2D3DD)
    m.run(0x2D512, 0x2CF79)
    assert m.regs['r1'] == 2 * group
    assert m.get(LOAD_BASE + 0x41E70, 1) == m.get(WORKER, 2)
    return m


def prefetch(snapshot, group, delta=0):
    """Step +2C329 in four-column batches. Supply the caller's cursor and local ring credit."""
    m = clone(snapshot)
    width = m.get(WORKER + 2, 2)
    stride = m.get(WORKER + 0x5C, 4)
    ptr = m.get(WORKER + 0x68, 4)
    base = m.get(WORKER + 0x7C, 4) + delta
    assert stride == 400 and ptr == SHARED + 0x114 + 24 * ((group - 1) & 15)
    m.put(WORKER + 0x7C, 4, base)
    m.put(0xFF140008, 4, 8)
    m.regs.update(r0=WORKER, r2=width * m.get(WORKER, 2), sp=STACK)
    m.run(0x2C434, 0x2C478)
    assert m.get(WORKER + 0x1C, 4) == 16 * stride + 56
    commands = []
    put, get = m.put, m.get

    def checked_read(a, w):
        assert not (ENGINE <= a < ENGINE + 0x300 or 0xFF0C0000 <= a < 0xFF0C0100)
        return get(a, w)

    def capture(a, w, v):
        if 0xFF021580 <= a <= 0xFF0215AC:
            commands.append((a, v))
        put(a, w, v)

    m.put, m.get = capture, checked_read
    limit = (16 + width) * stride
    for i in range(0, width, 4):
        m.regs.update(r0=WORKER, r1=i, sp=STACK, lr=LOAD_BASE + 0xF000)
        m.put(CORE + 0x193C, 4, m.get(WORKER + 0x28, 4))
        if i + 4 >= width:
            m.put(ptr, 4, limit - 1)
            m.run(0x2C329, 0x2C2C0)
            assert m.regs['r12'] == limit and m.regs['r0'] == 0x1F40D
            assert m.regs['r11'] == ptr and len(commands) == 6 * i
            m.put(ptr, 4, limit)
            m.run(0x2C35D, 0xF000)
        else:
            m.put(ptr, 4, (16 + i + 4) * stride)
            m.run(0x2C329, 0xF000)
    del m.put, m.get
    assert len(commands) == 6 * width
    for i in range(width):
        address = base + (16 + i) * stride
        assert commands[i * 6 : i * 6 + 6] == [
            (0xFF021580, address + 56),
            (0xFF021584, 0x1000020),
            (0xFF0215A0, address),
            (0xFF0215A4, 0x1000038),
            (0xFF0215A8, CORE + 0x1198 + (i & 31) * 56),
            (0xFF0215AC, 0x1000038),
        ]
    return dict(
        previous_group_word=hex(ptr),
        wait_at=limit - 1,
        pass_at=limit,
        workspace=hex(base),
        columns=width,
        last_56B=hex(commands[-4][1]),
        last_32B=hex(commands[-6][1]),
    )


def bank_arguments(m, slot):
    # Inspect both +A284 calls with a successful first allocation assumed.
    x = clone(m)
    base = ROW + 0x68 * slot
    x.regs.update(r13=PICTURE, r10=slot, r9=base + 0x18, r8=0, r6=0, r5=0, sp=STACK)
    x.run(0x3033A, 0xA284)
    assert x.regs['r0'] == base + 0x38 and x.regs['lr'] == LOAD_BASE + 0x3036E
    first = x.regs['r2']
    x.regs['r0'] = 1
    x.run(0x3036E, 0xA284)
    assert x.regs['r0'] == base + 0xC and x.regs['lr'] == LOAD_BASE + 0x3038C
    return [first, x.regs['r2']], (x.get(base + 0x44, 4), x.get(base + 0x18, 4))


def refill(program, decode, row, thresholds, target, state, delta):
    """Isolate both refill paths with no free blocks and differing job counters."""
    m = RingRun(program, decode)
    m.regs.update(r10=ROW, r11=0)
    m.execute(0xA3C6, 0xA424)
    slot = row['batch_position']
    s = ROW + 0x68 * slot
    banks = [s + 0x38, s + 0xC]
    cell = int(row['table_word'], 16)
    table = cell - 4 * row['row_index']
    m.put(PORT + 4 + 8 * slot, 4, 0)
    m.put(CORE + 9, 1, 0)
    m.put(SHARED + 0x50, 1, state)
    m.put(SHARED + 0x104, 4, 1)
    m.put(SHARED + 0x514, 4, FREE)
    m.put(SHARED + 0x538, 1, 3)
    m.put(PICTURE + 0x1DC, 4, 0)
    m.put(PICTURE + 0x1D4, 4, 0x750000)
    m.put(PICTURE + 0x1C8, 4, table)
    m.put(cell, 4, 0)
    m.put(s + 0x64, 1, 0xFF)
    for i, bank in enumerate(banks):
        ch = m.get(bank, 1)
        port = m.get(bank + 1, 1)
        shift = row['block_shifts'][i]
        m.put(bank + 0x10, 1, shift)
        m.put(bank + 0x14, 4, (1 << shift) - 1)
        m.put(bank + 0xC, 4, thresholds[i])
        m.put(bank + 8, 4, 1 << shift)
        m.put(bank + 0x28, 4, 1 << shift)
        m.put(0xFF021000 + 8 * ch, 4, 0x20)
        m.put(0xFF021404 + 16 * ch, 4, thresholds[i] + (delta if i == target else 0))
        m.put(0xFF021A00 + 4 * port, 4, 0)
    m.regs.update(r12=s, r13=banks[1], r11=banks[0], r8=PICTURE, r7=CORE, r10=0xFF023000)
    m.observed.update({0x2D02A, 0x2D083, 0x2D095, 0x9AFA, 0xA280})
    m.steps.clear()
    m.execute(0x2D028, 0x2D098, 0x2C2C0)
    pcs = [pc for pc, _, _ in m.steps]
    assert pcs[0] == 0x2D02A and (0xA280 in pcs) == (delta < 0)
    if delta < 0 and state != 2:
        assert m.exit_pc == 0x2C2C0 and m.regs['r0'] == 7 + target
        return dict(wait=7 + target)
    suppress = int(delta < 0)
    assert m.exit_pc == 0x2D098 and m.get(s + 0x64, 1) == suppress
    if suppress:
        assert pcs[-2:] == [0x9AFA, (0x2D083, 0x2D095)[target]]
        assert m.get(banks[target] + 0x1C, 4) == 0x750000
    # Resume at the publication branch with the same row flag. Use the
    # completed pointer from the separate successful row, including on failure.
    pointer = int(row['published_pointer'], 16)
    m.regs.update(r13=s, r8=PICTURE, r5=row['row_index'], r10=0xFFFF, r11=0x80, r12=pointer - 0x80)
    m.execute(0x2D221, 0x2D236, 0x2D252)
    assert m.get(cell, 4) == (0 if suppress else pointer)
    return dict(row_64=suppress, published=not suppress)


def trial(program, decode, record, snapshot, previous, info):
    row = last_record(program, decode, record, native_layout=True)
    group = row['row_index'] // 2
    m = worker(snapshot, group)
    payload = bytes.fromhex(record['job_payload_hex'])
    # Compare the producer slot before +12FC, copied worker picture, and
    # independent writer payload. No claim of aliasing between these buffers.
    for slot, pic, offset, w in (
        (0x24, 0x23C, 0x28, 2),
        (0x2F4, 0x248, 0x4C, 2),
        (0x54, 0x24C, 0x1A, 2),
        (0x30C, 0x1F0, 8, 4),
        (0x310, 0x1F4, 12, 4),
        (0x48, 0x1C8, 0x30, 4),
    ):
        assert (
            m.get(0x4732C + slot, w)
            == m.get(PICTURE + pic, w)
            == int.from_bytes(payload[offset : offset + w], 'little')
        )
    assert m.get(PICTURE + 0x25F, 1) == 0
    thresholds = struct.unpack_from('<II', payload, 8)
    slot = row['batch_position']
    assert bank_arguments(m, slot) == (row['block_shifts'], thresholds)
    assert m.get(WORKER, 2) == slot + 1 and row['row_b'] == m.get(ROW + slot * 0x68 + 0xB, 1)
    width, height = record['mb_wh']
    alt = clone(m)
    alt.put(PICTURE + 0x248, 2, 2 * group)
    count, tag = batch(alt, height, group)
    assert tag == 1
    # Row+B can change with the divisor while the width and spans stay fixed.
    altered = row_case(
        program,
        decode,
        m.get(PICTURE + 0x1C8, 4),
        height,
        height - 1,
        count - 1,
        'ready',
        header=(tag, width),
        layout=(row['block_shifts'], BLOCKS),
    )
    assert altered['record_words'][1:] == row['record_words'][1:]
    assert int(altered['record_words'][0], 16) == width << 16 | 1
    normal = prefetch(m, group)
    shifted = direct(previous, group, info, 4096)
    assert shifted.get(ENGINE + 0xDC, 4) == snapshot.get(ENGINE + 0xDC, 4) + 4096
    assert prefetch(worker(shifted, group), group) == normal
    relocated = prefetch(m, group, 0x200000)
    for key in ('last_56B', 'last_32B'):
        assert int(relocated[key], 16) == int(normal[key], 16) + 0x200000
    checks = []
    for i, threshold in enumerate(thresholds):
        checks.append(
            dict(
                min_remaining=threshold,
                equal=refill(program, decode, row, thresholds, i, 2, 0),
                short_by_one_state_0=refill(program, decode, row, thresholds, i, 0, -1),
                short_by_one_state_2=refill(program, decode, row, thresholds, i, 2, -1),
            )
        )
    return dict(
        record=row,
        group=group,
        picture_248=height,
        alternate_tag=tag,
        source_vpu=hex(snapshot.get(ENGINE + 0xDC, 4)),
        prefetch=normal,
        yc_shift_with_identical_prefetch=4096,
        workspace_shift=0x200000,
        ring_checks=checks,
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
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for name, record in producer_records(args.dat, program, decode):
            mode = 'stock_5E' if name == 'stock_5e_p11' else 'A1_custom_crop_and_target_3882x2912'
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            saved = {}
            experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
            before, after = saved[(host.height - 1) // 32]
            cases[name] = trial(program, decode, record, after, before, info)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
