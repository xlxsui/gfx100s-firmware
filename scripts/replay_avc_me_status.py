"""GFX100S 2.13 AVC SOC_ME status tests on the last source column.

Segmented instruction replay with injected status, result words, wakeups and
schedule. Nonzero pending requests are synthetic branch controls.
No cross-core timing, DMA, pixels or source read returns are modeled.
"""

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_src_queue import ME, CUR, columns, diagnostic, drain_worker, restore_caller, step
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_src_wait import REF, reason_name
from replay_avc_yc_group import CONTEXT as C, ENGINE, SHARED, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

STATUS = ME + 0x2C
WAIT = 0x290F0


@contextmanager
def registers(m):
    """Observe direct accesses to the worker's shared window and the three devices."""
    get, put = m.get, m.put
    reads, writes = [], []

    def watched(a):
        return (
            SHARED <= a < SHARED + 0x3000
            or ME <= a < ME + 0x100
            or REF <= a < REF + 0x100
            or ENGINE <= a < ENGINE + 0x300
        )

    def observe(a, w):
        if watched(a):
            reads.append(a)
        return get(a, w)

    def capture(a, w, v):
        if watched(a):
            writes.append((a, v))
        put(a, w, v)

    m.get, m.put = observe, capture
    try:
        yield reads, writes
    finally:
        del m.get, m.put


def gate(snapshot, bit, reason, retry, reread, passed):
    """Start at a real initial load. Test both that path and the post-wakeup load."""
    first = snapshot.exit_pc
    mask = 1 << bit
    pc = first
    outcomes = []
    for expected_load in (first, reread):
        accepted = []
        for value in range(8):
            m = clone(snapshot)
            m.put(STATUS, 4, value)
            if pc == first:
                m.put(ME + 0x30, 4, 0)
                m.put(REF + 0x40, 4, 0)
            with registers(m) as (reads, writes):
                hits = m.run(pc, {WAIT, passed}, watch={expected_load})
            assert len(hits) == 1 and reads == [STATUS]
            expected = []
            if bit and pc == retry:
                expected += [(ME + 0x30, 0), (REF + 0x40, 0)]
            if bit and m.exit_pc == WAIT:
                expected += [(REF + 0x40, 8), (ME + 0x30, mask)]
            assert writes == expected
            assert m.exit_pc == (passed if value & mask else WAIT)
            if m.exit_pc == passed:
                accepted.append(value)
            else:
                assert m.regs['r1'] == (0x1F408 if bit == 0 else reason)
                assert m.regs['lr'] == LOAD_BASE + retry
                blocked = m
        outcomes.append(accepted)
        if pc == first:
            snapshot = blocked
            xy = diagnostic(snapshot, reason, retry)
            pc = retry
    assert outcomes[0] == outcomes[1]
    return dict(
        loads=[hex(first), hex(reread)],
        accept_low3=accepted,
        wait=reason_name(snapshot, reason),
        wait_xy=xy,
        wait_writes_ref40_me30=[8, mask] if bit else [],
    )


def pending(snapshot, value):
    # Exercise the picture-byte copy, then resume after ME+0. All other
    # fields remain from picture A. This does not simulate an inter picture.
    m = clone(snapshot)
    m.put(STATUS, 4, 1)
    m.run(0x2BC32, 0x29E34)
    old = m.regs.copy()
    pic = m.get(C + 0x1A8, 4)
    assert m.get(pic + 0xC, 1) == m.get(C + 0x41, 1) == 0
    m.put(pic + 0xC, 1, value)
    m.regs.update(r0=C, r1=pic)
    m.run(0x8329, 0x8331)
    assert m.get(C + 0x41, 1) == value
    m.regs = old
    m.run(0x29E34, 0x2BAF2)
    assert m.get(C + 4, 1) == int(bool(value))
    m.run(0x2BAF2, 0x2B8F0)
    state = step(m)
    assert state == 2
    m.put(STATUS, 4, 0)
    m.run(0x2BC32, {0x29122, 0x2BC44})
    assert m.exit_pc == (0x29122 if value else 0x2BC44)
    return m


def transfer(snapshot, resume, valid):
    """After AREQ, check both ME words and both possible REF writes."""
    m = clone(snapshot)
    previous = [m.get(C + i, 2) for i in (0x6C, 0x6E)]
    # Supply distinct test words and slot selectors. Bit 26 chooses the
    # branch that copies a word and emits the stored coordinates to REF.
    words = [0x123 + i + ((valid >> i & 1) << 26) for i in range(2)]
    for i, word in enumerate(words):
        m.put(ME + 0x14 + 4 * i, 4, word)
        m.put(C + 0x48 + i, 1, 0xA3 + i)
    m.put(STATUS, 4, 2)
    m.put(REF, 4, 2)
    with registers(m) as (reads, writes):
        m.run(0x29122, resume)
    assert reads == [STATUS, ME + 0x14, REF, ME + 0x18, REF]
    expected = []
    for i, word in enumerate(words):
        if valid >> i & 1:
            expected += [(REF + 0x38, previous[0] * 2), (REF + 0x3C, previous[1] * 2)]
            expected += [(REF + 0x28, ((3 + i) << 16) | 0x20 | i), (REF + 0x2C, word)]
        else:
            expected += [(REF + 0x28, 0x220), (REF + 0x2C, 0)]
    assert writes == expected + [(ME + 0x14, 1)] and m.get(C + 4, 1) == 0
    if resume == 0x2A31E:
        with registers(m) as (reads, writes):
            m.run(resume, 0x2BAF2)
        assert not reads and len(writes) == 1 and writes[0][0] == ME
    return previous


def pipe_wait(snapshot):
    # Bit 1 in REF.STATUS gates each word separately after ME.STATUS.bit1.
    m = clone(snapshot)
    m.put(STATUS, 4, 2)
    m.put(REF, 4, 0)
    for i in (0, 1):
        m.put(ME + 0x14 + 4 * i, 4, 0)
    with registers(m) as (reads, writes):
        m.run(0x29122, WAIT)
    assert reads == [STATUS, ME + 0x14, REF] and writes == [(REF + 0x40, 10)]
    for i in (0, 1):
        assert m.regs['r1'] == 0xB and m.regs['r10'] == i
        assert m.get(REF + 0x40, 4) == 10 and m.get(C + 4, 1) == 1
        xy = diagnostic(m, 0xB, 0x291C6)
        m.put(STATUS, 4, 0)
        m.put(REF, 4, 2)
        with registers(m) as (reads, writes):
            m.run(0x291C6, 0x29185)
        assert reads == [REF] and writes == [(REF + 0x40, 8), (REF + 0x28, 0x220), (REF + 0x2C, 0)]
        m.put(REF, 4, 0)
        with registers(m) as (reads, writes):
            m.run(0x29185, {WAIT, 0x2BC44})
        assert reads == ([] if i else [ME + 0x18, REF])
        assert writes == ([(ME + 0x14, 1)] if i else [(REF + 0x40, 10)])
    assert m.exit_pc == 0x2BC44 and m.get(C + 4, 1) == 0
    return dict(wait=reason_name(m, 0xB), wait_xy=xy, count=2)


def trial(m, info, height, job):
    last = (height - 1) // 32
    width = 3840 if height == 2160 else 3882
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    snapshots = {}
    result = columns(
        *saved[last], last, width, height, observe=lambda stage, x: snapshots.update({stage: clone(x)})
    )
    source = snapshots['last']
    idle = restore_caller(snapshots['tail'])
    drain_worker(idle, last)
    assert idle.exit_pc == 0x985F
    submit = clone(source)
    submit.run(0x2BC32, 0x29D9C)
    assert submit.get(CUR, 4) == int(result['end_cursor'], 16)
    assert submit.get(C + 4, 1) == 0
    regular = clone(submit)
    regular.put(STATUS, 4, 1)
    hits = regular.run(0x29D9C, 0x2BAF2, watch={0x2911B, 0x29E32, 0x2A323})
    assert [pc for pc, _, _ in hits] == [0x29E32]
    # With an injected prior request, the new +1C and +8 writes precede
    # AREQ. The new +0 submit must still wait for the REF handoff.
    prior = clone(submit)
    prior.put(C + 4, 1, 1)
    prior.put(STATUS, 4, 1)
    hits = prior.run(0x29D9C, 0x29122, watch={0x29DEA, 0x29DFC, 0x2A31B, 0x29E32, 0x2A323})
    assert [pc for pc, _, _ in hits] == [0x29DEA, 0x29DFC, 0x2A31B]
    tail = [pending(source, value) for value in (0, 1, 2)]
    old_xy, new_xy = [], []
    for mask in range(4):
        old_xy = transfer(prior, 0x2A31E, mask)
        new_xy = transfer(tail[1], 0x2BC44, mask)
    i = result['columns'] - 1
    assert old_xy == [i - 1, last] and new_xy == [i, last]
    return dict(
        group=last,
        native_picture_0c=0,
        native_areq_bypassed=True,
        bit0=gate(submit, 0, 8, 0x29DB2, 0x29DB2, 0x29DB7),
        forced_prior_bit1=gate(prior, 1, 0x13, 0x29143, 0x2914B, 0x29150),
        forced_tail_bit1=gate(tail[1], 1, 0x13, 0x29143, 0x2914B, 0x29150),
        bit2=gate(idle, 2, 0x14, 0x9879, 0x9881, 0x9886),
        forced_tail_picture_0c=[1, 2],
        forced_ref_handoff=dict(
            prior_column_group=old_xy,
            tail_column_group=new_xy,
            word_bit26_masks=list(range(4)),
            pipe=pipe_wait(tail[1]),
        ),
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
            cases[mode] = trial(m, info, host.height, job)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
