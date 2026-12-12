"""Replay GFX100S 2.13 AVC TRANS variable-length MBI reads and ring publication.

Use the final columns from the DAT's row loop. Earlier columns receive the
single word 0x01000000. All FIFO samples, prior progress, consumer credits,
wait wakeups and test cursor positions are controls. This is not a capture
of hardware packets, validated encoder syntax, YC returns or elapsed time.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_row_dma import WORKER, PICTURE
from replay_avc_sdma_sources import queues
from replay_avc_src_reissue import arm_job, experiment
from replay_avc_trf_32 import initialize, detached, TRF, WAIT, RETURN, ME
from replay_avc_yc_group import CORE, ENGINE, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def sign_byte(m, pc):
    reg = 'r4' if pc == 0x2C838 else 'r3'
    assert m.decode(pc)[1].split() == ['sextb', reg]
    v = m.regs[reg] & 255
    m.regs[reg] = v if v < 128 else v | 0xFFFFFF00
    return pc + 2


def terminals(snapshot, group):
    m = initialize(snapshot, group)
    n = m.get(WORKER + 2, 2)
    rows = m.get(WORKER, 2)
    m.put(m.get(WORKER + 0x68, 4), 4, 0xFFFFFFFF)
    m.put(TRF + 0x48, 4, 0)
    m.put(TRF + 0x54, 4, 0)
    m.put(ME + 0x28, 4, 0)
    pc = 0x2C434
    stops = {0x2C668, 0x2C395, 0x2C838, 0x2C8B4, WAIT, RETURN, 0x2CE9F}
    saved = {}
    for _ in range(8 * n * rows):
        m.run(pc, stops - {pc})
        pc = m.exit_pc
        if pc == 0x2C668:
            p = m.regs['r12']
            m.put(CORE + 0x194C + m.get(p + 0x78, 4), 1, 0)
            for i in (0, 1):
                m.put(CORE + 0x2D4 + 8 * i, 4, m.get(0x42B50 + 8 * i, 4))
            if m.get(p, 2) == n - 1:
                row = m.get(p + 2, 2)
                saved[row & 1] = detached(m)
                if len(saved) == rows:
                    return saved
        elif pc == 0x2C395:
            m.put(CORE + 0x193C, 4, m.get(WORKER + 0x28, 4))
        elif pc in (0x2C838, 0x2C8B4):
            pc = sign_byte(m, pc)
        else:
            raise ValueError(hex(pc))
    raise ValueError('Loop exhausted')


def packet(snapshot, words, *, position=None, pending=0, ring=True):
    """From +2C668 through +2C832. Return a detached +2C838 state and numeric ring details."""
    m = detached(snapshot)
    words = list(words)
    h = words[0]
    n = (h >> 24) & 63
    assert m.exit_pc == 0x2C668 and len(words) == max(1, n)
    assert m.get(PICTURE + 0x256, 1) == 1 and m.get(PICTURE + 0xB0, 4) == 0
    p = m.regs['r12']
    phase = m.get(m.regs['r8'], 4)
    assert phase == m.get(p + 0xB, 1) == (m.get(p + 2, 2) & 1)
    descriptor = m.get(0x2D180 + 4 * phase, 4)
    credit, cursor, size, limit, signal = [m.get(descriptor + i, 4) for i in range(0, 20, 4)]
    assert (credit, cursor, size, limit, signal) == (CORE + 0x2D0 + 8 * phase, 0x42B50 + 8 * phase, 64, 52, 4)
    base = CORE + 0x8AC + 0x100 * phase
    start = m.get(cursor, 4)
    assert start == m.get(credit, 4) and start % size == m.get(cursor + 4, 4)
    if position is None:
        position = start % size
    assert 0 <= position <= limit and position + len(words) <= size
    start = start - start % size + position
    assert 0 <= pending <= size and start >= pending
    m.put(cursor, 4, start)
    m.put(cursor + 4, 4, position)
    m.put(credit, 4, start)
    m.put(credit + 4, 4, start - pending)
    m.put(PICTURE + 0x256, 1, int(ring))
    m.put(TRF + 8, 4, 8)
    m.put(0xFF02304C, 4, 0)
    get, put = m.get, m.put
    reads = []
    writes = []
    data = []

    def read(a, w):
        assert a != ME + 0x2C and not ENGINE <= a < ENGINE + 0x300
        if a == TRF + 8:
            reads.append(get(a, w))
        if a == TRF + 0x6C:
            assert w == 4
            data.append(words[len(data)])
            put(TRF + 8, 4, 1)  # drop bit 3 immediately after the first word
            return data[-1]
        return get(a, w)

    def write(a, w, v):
        if base <= a < base + 256 or a in (credit, 0xFF023070):
            assert w == 4
            writes.append((a, v))
        put(a, w, v)

    m.get, m.put = read, write
    tail = (0x2CCD7, 0x2CDE9, 0x2CDFD) if ring else (0x2C751, 0x2CD33, 0x2CD43)
    watch = {0x2C678, 0x2CCA0, *tail}
    hits = m.run(0x2C668, {0x2C838, 0x2CE9F, WAIT}, watch=watch)
    if ring and pending > limit:
        # Only the header has been read. This wait is downstream of MBIREAD.
        assert m.exit_pc == 0x2CE9F and reads == [8] and data == [h] and not writes
        assert m.decode(0x2CEA2)[1] == 'wait'
        assert get(0xFF02304C, 4) & 8
        m.run(0x2CEA4, 0x2CE9F)
        assert data == [h] and not writes
        m.put(credit + 4, 4, start - limit)
        hits += m.run(0x2CEA4, {0x2C838, 0x2CE9F, WAIT}, watch=watch)
    assert m.exit_pc == 0x2C838 and reads == [8] and data == words
    del m.get, m.put
    sites = [pc for pc, _, _ in hits]
    assert sites == [0x2C678] + [0x2CCA0] * int(ring) + list(tail[: len(words) - 1]) + [tail[2]] * max(
        0, n - 4
    )
    used = position + n
    advance = (size - position if used > limit else n) if ring else 0
    end = start + advance
    expected = [(base + 4 * (position + i), v) for i, v in enumerate(words)]
    assert writes == (expected + [(credit, end), (0xFF023070, 1)] if ring else [])
    assert m.get(cursor, 4) == m.get(credit, 4) == end and m.get(cursor + 4, 4) == end % size
    return m, dict(
        base=base,
        credit=credit,
        start=start,
        end=end,
        position=position,
        next=end % size,
        words=n,
        reads=len(data),
        status_reads=len(reads),
        reader_pcs=[hex(pc) for pc in sites if pc != 0x2CCA0],
    )


def submit(state):
    """Follow the decoded record into the terminal TRF configuration and command."""
    m = detached(state)
    p = m.regs['r12']
    assert m.exit_pc == 0x2C838
    pc = sign_byte(m, 0x2C838)
    for _ in range(8):
        m.run(pc, {0x2C8B4, 0x2C8CD, WAIT})
        if m.exit_pc == 0x2C8CD:
            break
        assert m.exit_pc == 0x2C8B4
        pc = sign_byte(m, 0x2C8B4)
    assert m.exit_pc == 0x2C8CD
    # The words were already published at this point. The later test
    # consumes bit 0, independent of the leading word's bit-3 test.
    stalled = detached(m)
    stalled.put(TRF + 8, 4, 8)
    stalled.run(0x2C8CD, WAIT)
    assert stalled.regs['r0'] == 11
    assert m.get(TRF + 8, 4) == 1
    m.run(0x2C8CD, 0x2CA41)
    fields = (
        (0x1C, 0x3C),
        (0x20, 0x40),
        (0x3C, 0x18),
        (0x40, 0x1C),
        (0x38, 0x38),
        (0x34, 0x14),
        (0x64, 0x44),
        (0x60, 0x10),
    )
    for off, dest in fields:
        assert m.get(p + off, 4) == m.get(TRF + dest, 4)
    return [hex(m.get(TRF + dest, 4)) for _, dest in fields]


def fields(snapshot, words):
    m = detached(snapshot)
    p = m.regs['r12']
    unchanged = (0xBAD1, 0xBAD2)
    for off, v in zip((0x1C, 0x20), unchanged):
        m.put(p + off, 4, v)
    m, _ = packet(m, words)
    head = words[0]
    kind = (head >> 8) & 7
    idx = (head >> 16) & 63
    assert m.get(p + 4, 4) == head
    assert [m.get(p + i, 1) for i in (0xC, 0xD, 0x10)] == [kind, idx, kind >> 2]
    row = m.get(0x2D188 + 4 * kind, 4)
    if head & (1 << 23):
        row |= 1 << 29
    if kind == 4 and head & 64:
        row |= 1 << 22
    assert m.get(p + 0x34, 4) == row
    # Bits 24..28 here reflect neighboring history in these controlled runs.
    mode = m.get(0x2D1A8 + 4 * kind, 4)
    if kind < 4:
        mode |= ((head >> 4) & 3) << 22
    assert m.get(p + 0x38, 4) & ~0x1F000000 == mode
    assert m.get(p + 0x3C, 4) == m.get(0x2D1C8 + 4 * idx, 4)
    second, third = (words[1:] + [0, 0])[:2]
    expected = {0: ((head >> 2) & 3, unchanged[1]), 2: (second, unchanged[1]), 3: (second, third)}
    assert (m.get(p + 0x1C, 4), m.get(p + 0x20, 4)) == expected.get(kind, unchanged)
    return submit(m)


def verify(snapshot):
    p = snapshot.regs['r12']
    xy = [snapshot.get(p + i, 2) for i in (0, 2)]
    blocked = detached(snapshot)
    blocked.put(TRF + 8, 4, 1)
    assert not blocked.run(0x2C668, WAIT, watch={0x2C678})
    assert blocked.regs['r0'] == 17 and blocked.get(TRF + 12, 4) == 8

    words = [0xC5850336, 0xA031, 0xB012, 0xC213, 0xD147]
    m, tracked = packet(snapshot, words)
    assert tracked['start'] == snapshot.get(WORKER + 2, 2) - 1 + 44
    assert tracked['end'] == tracked['start'] + 5
    assert fields(snapshot, words) == submit(m)
    _, resumed = packet(snapshot, words, pending=53)
    assert resumed == tracked
    _, disabled = packet(snapshot, words, ring=False, pending=53)
    assert disabled['start'] == disabled['end']
    # Include the zero field and a high-bit probe in isolated ring space.
    # Neither is a claim about packets that hardware actually emits.
    lengths = []
    for count in (0, 1, 2, 3, 4, 5, 12, 33):
        seq = [0xC0850336 | (count << 24)] + [0xABC00000 + i for i in range(1, count)]
        _, stats = packet(snapshot, seq, position=0)
        assert stats['words'] == count and stats['end'] - stats['start'] == count
        lengths.append([count, stats['reads']])
        if count <= 3:
            fields(snapshot, seq)
    for kind in range(8):
        for template in (0x05850036, 0x0521004C):
            fields(snapshot, [template | (kind << 8)] + words[1:])

    edges = []
    for pos, pending in ((47, 47), (48, 48), (52, 52), (52, 64)):
        _, r = packet(snapshot, words, position=pos, pending=pending)
        edges.append([pos, pending, r['next'], r['end'] - r['start']])
    assert edges == [[47, 47, 52, 5], [48, 48, 0, 16], [52, 52, 0, 12], [52, 64, 0, 12]]
    return dict(
        xy=xy,
        record=hex(p),
        sample=list(map(hex, words)),
        sample_trace=tracked,
        bypass_reader_pcs=disabled['reader_pcs'],
        declared_and_actual=lengths,
        position_pending_next_advance=edges,
        record_04_0c_0d_10_1c_20_34_38_3c=[
            hex(m.get(p + i, 1 if i in (0xC, 0xD, 0x10) else 4))
            for i in (4, 0xC, 0xD, 0x10, 0x1C, 0x20, 0x34, 0x38, 0x3C)
        ],
        trf_3c_40_18_1c_38_14_44_10=submit(m),
    )


def compare(m, info, height, job):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    group = (height - 1) // 32
    snapshots = terminals(queues(*saved[group], group)[0], group)
    assert set(snapshots) == ({0} if group == 67 else {0, 1})
    checks = [verify(s) for s in snapshots.values()]
    return dict(group=group, checks=checks, lower_bounds_ms=dict(last_row=None, all_yc=None))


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
            cases[mode] = compare(m, info, host.height, job)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
