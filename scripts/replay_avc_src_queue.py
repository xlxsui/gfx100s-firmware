"""AVC last-source columns from SOC_VDMA to SOC_ME on GFX100S 2.13.

Segmented instruction replay. EQ, DQ, other status, initial phase, wakeups and
execution order are controls. No pixel reads, bus returns or clocks are modeled.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_sdma_sources import init, SDMA
from replay_avc_src_reissue import arm_job, clone, experiment, prepare
from replay_avc_src_wait import BUCKET, CLOCK, REF, RECORD, reason_name, sample_wait
from replay_avc_yc_group import CONTEXT as C, CORE, ENGINE, STACK, arm_packets, setup, configure_source
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

ME = 0xFF0C0000
CUR = C + 0x98


def enc(i):
    return (i & 7) | ((i & 8) << 27)


def descriptor(before, after, info, g, width, height):
    offsets = (0x84, 0x88, 0xA0, 0xDC, 0xE0, 0xE4, 0x108, 0x10C, 0x110, 0x114, 0x1C4, 0x1C8, 0x1D0)

    def snapshot(m):
        return {i: m.get(ENGINE + i, 4) for i in offsets}

    baseline = snapshot(after)
    pitch = info['input_pair_pitch']

    def direct(off, size, delta, changes):
        x = clone(before)
        pic = x.get(C + 0x1A8, 4)
        if delta:
            x.put(pic + off, size, x.get(pic + off, size) + delta)
        strides = [x.get(pic + i, 4) for i in (0x78, 0x7C, 0x80)]
        bases = [x.get(pic + i, 4) for i in (0x60, 0x64, 0x68)]
        configure_source(x, x.decode, dict(info, plane0_vpu=hex(bases[0]), input_pair_pitch=strides[0]))
        cmd = prepare(x, g)
        assert '0x2b955' in cmd['path']
        got = snapshot(x)
        assert got == {i: v + changes.get(i, 0) for i, v in baseline.items()}
        assert got[0x1C4] == x.get(pic + 0x14, 2) - x.get(pic + 0x18, 2)
        assert got[0x1C8] == x.get(pic + 0x16, 2) - x.get(pic + 0x1A, 2) - 32 * g
        for k in range(3):
            assert got[0x108 + 4 * k] == strides[k]
            assert got[0xDC + 4 * k] == bases[k] + 16 * g * strides[k]
        assert got[0x114] == (512 - 16 * strides[0]) & 0xFFFFFFFF

    direct(0, 0, 0, {})
    for k in range(3):
        delta = (4096, 512, 2048)[k]
        direct(0x60 + k * 4, 4, delta, {0xDC + 4 * k: delta})
        delta = (16, 64, 128)[k]
        changes = {0x108 + 4 * k: delta, 0xDC + 4 * k: 16 * g * delta}
        if not k:
            changes[0x114] = -16 * delta
        direct(0x78 + k * 4, 4, delta, changes)
    direct(0x18, 2, 2, {0x1C4: -2})
    direct(0x1A, 2, 2, {0x1C8: -2})
    assert baseline[0x84] == 13 and baseline[0x88] == 0
    assert baseline[0xA0] == ((g + 1) << 16) | ((width + 31) // 32)
    assert baseline[0x1C4] == width and baseline[0x1C8] == height - g * 32
    assert baseline[0x1D0] == (width + 127) & ~127
    assert baseline[0x108] == pitch and all(baseline[i] == 0 for i in (0xE0, 0xE4, 0x10C, 0x110))
    return {hex(i): hex(v) for i, v in baseline.items()}


def start(before, after):
    m, _ = init(before, after, 0, 0)
    old = m.regs.copy()
    # Retain dispatch diagnostics. Reconstruct reference pointer and the
    # predecessor thresholds, with the preceding group's progress complete.
    m.regs.update(r0=0, r1=0, r11=C, r12=CORE, r13=0)
    m.run(0x99D0, 0x9A06)
    m.regs.update(r13=C)
    m.run(0x83F2, 0x841A)
    assert m.get(C + 0xA4, 4) == m.get(C + 0xAC, 4) * 400
    assert m.get(C + 0xA8, 4) == 1600
    m.put(m.get(C + 0xF4, 4) + 4, 4, 0xFFFFFFFF)
    # Run the queue setup fragments for a normalized boot cursor.
    m.regs.update(r0=0, r13=0)
    m.run(0x994A, 0x9965)
    assert [m.get(ENGINE + i, 4) for i in range(0x50, 0x60, 4)] == [7, 0, 0x2000, 0x3000]
    m.run(0x9A39, 0x9A3F)
    assert m.get(CUR, 4) == m.get(CUR + 4, 4) == 0
    m.put(ME + 0x2C, 4, 1)
    m.run(0xB7F1, 0xB7FD)
    assert m.program[m.regs['r0'] - LOAD_BASE :].startswith(b'SOC_ME.STATUS')
    m.regs = old
    for off in (0x40, 0x50, 0x60, 0x90):
        m.put(SDMA + off, 4, 0)
    m.put(ENGINE + 0x6C, 4, 0)
    m.put(ENGINE + 0x70, 4, 0x80000000)
    # prepare() already cleared this flag at +2B95E. Restore the carried
    # prefetch to replay the full column loop including its first iteration.
    m.put(C + 6, 1, 1)
    m.run(0x2B5AB, 0x2B8F0)
    assert m.get(C + 0x41, 1) == 0 and m.get(C + 0xFC, 2) == 0xFFFC
    return m


def step(m):
    assert m.regs['sp'] == STACK and m.regs['r13'] == C
    m.run(0x2B8F0, 0x2B8F6)
    # Two sign-extension instructions beyond LevelMachine's subset.
    while m.exit_pc != 0x2BC32:
        pc = m.exit_pc
        r, bits, op = {0x2B8F6: ('r2', 16, 'sexth'), 0x2BC14: ('r3', 8, 'sextb')}[pc]
        assert m.decode(pc)[1].split() == [op, r]
        v = m.regs[r]
        m.regs[r] = (v - (1 << bits) if v & (1 << (bits - 1)) else v) & 0xFFFFFFFF
        m.run(pc + 2, {0x2BC14, 0x2BC32})
    return m.get(C + 0x10C, 4)


def ring(snapshot):
    # Exercise both branches, including channel 1 which the two pictures skip.
    cases = 0
    for ch in (0, 1):
        cur = CUR + 4 * ch
        eq = ENGINE + (0x6C if ch else 0x48)
        for i in range(16):
            now, nxt = enc(i), enc(i + 1)
            for value, dq, block in (
                (now, 0, True),
                (now | 0x80000000, 0, True),
                (nxt, 0x80000000, True),
                (nxt | 0x80000000, 0x7FFFFFFF, False),
                (now ^ 0x40000000, 0, False),
                (enc(i + 2), 0, False),
            ):
                x = clone(snapshot)
                x.put(C + 0x106, 1, ch)
                x.put(C + 0x10C, 4, 1)
                x.put(cur, 4, now)
                x.put(eq, 4, value)
                x.put(eq + 4, 4, dq)
                x.regs.update(r0=C, r1=0, sp=STACK)
                x.run(0x29D6D, {0x290F0, 0x29EEB})
                assert x.get(ENGINE + 0xC, 4) == (0x80 if ch else 1)
                assert x.get(cur, 4) == (now if block else nxt)
                if block:
                    assert x.exit_pc == 0x290F0 and x.regs['r1'] == 0x10
                    assert x.get(ENGINE + 0x28, 4) == (0x80 if ch else 1)
                else:
                    assert x.exit_pc == 0x29EEB and x.get(x.regs['sp'] + 0x68, 4) == (8 * ch + (i & 7))
                cases += 1
    return cases


def diagnostic(m, reason, resume):
    # Let the original caller reach the diagnostic writer with its real
    # coordinates. Force the direct path and substitute both clock samples.
    assert m.get(C + 0x124, 4) == RECORD and m.get(C + 0x1AC, 4) == CORE + 0x7B4
    m.put(REF, 4, 0)
    m.put(CLOCK, 4, 0x654321)
    m.put(BUCKET + 4 * reason, 4, 0)
    m.run(0x290F0, 0x28D07)
    xy = sample_wait(m, reason, m.get, resume)
    assert m.get(RECORD + 9, 1) == 0
    return xy


def stall(snapshot, i):
    # On the final odd column, block first at VDMA and then at ME.
    m = clone(snapshot)
    old = m.get(ME + 0x1C, 4)
    assert old == (i - 1) & 7
    m.put(ENGINE + 0x48, 4, enc(i))
    m.put(ME + 0x2C, 4, 0)
    m.run(0x2BC32, 0x290F0)
    assert m.regs['r1'] == 0x10 and m.get(ENGINE + 0x28, 4) == 1
    assert m.get(CUR, 4) == enc(i) and m.get(ME + 0x1C, 4) == old
    xy = diagnostic(m, 0x10, 0x2A820)
    m.put(ENGINE + 0x48, 4, enc(i + 1))
    m.put(ENGINE + 0x4C, 4, 0x80000000)
    m.run(0x2A820, 0x290F0)
    assert m.regs['r1'] == 0x10 and m.get(CUR, 4) == enc(i)
    retry_xy = diagnostic(m, 0x10, 0x2A820)
    assert retry_xy == xy
    m.put(ENGINE + 0x4C, 4, 0)
    m.run(0x2A820, 0x290F0)
    assert m.regs['r1'] == 0x1F408 and m.get(ENGINE + 0x28, 4) == 0
    assert m.get(CUR, 4) == enc(i + 1) and m.get(ME + 0x1C, 4) == old
    job_xy = diagnostic(m, 8, 0x29DB2)
    assert job_xy == xy
    m.put(ME + 0x2C, 4, 1)
    m.run(0x29DB2, 0x2BAF2)
    assert m.get(ME + 0x1C, 4) == i & 7
    return [hex(m.get(ME + off, 4)) for off in (0x1C, 8, 0)], xy


WATCH = {0x29E91, 0x29DEA, 0x29E32, 0x2A629, 0x2A020, 0x2A7FF, 0x29EAC, 0x2B955, 0x29A3B, 0x29DB7, 0x29DFC}


def restore_caller(snapshot):
    m = clone(snapshot)
    # Restore the outer function's original return address/register frame
    # at a separate stack offset. Keep the actual last column's data intact.
    pic = m.get(C + 0x1A8, 4)
    m.regs.update(r0=C, sp=STACK + 0x80)
    m.run(0x97E6, 0x9807)
    m.run(0x9850, 0x2B2C4)
    assert m.regs['r8'] == pic
    return m


def drain_worker(m, g):
    """No more work assigned to this core. Stop immediately before ME_IDLE."""
    pic = m.get(C + 0x1A8, 4)
    ptr = m.get(C + 0xF8, 4) + 4
    assert ptr == 0xFF000118 + 24 * (g & 15)
    rec = C + 0x1B0 + 44 * m.get(C + 9, 1)
    assert m.get(rec + 0x28, 4) + 4 == ptr
    total = m.get(C + 0x4A, 2)

    def progress():
        return [m.get(CORE + 0x1940, 2), m.get(ptr, 4)]

    samples = [progress()]
    final = g in (67, 90)
    assert m.get(rec + 6, 2) == (4 if final else 0)
    # Controlled end of scheduling on this lane. In particular, let another
    # core have already claimed group 91. No group is dispatched here.
    m.put(0xFF00010A, 2, m.get(pic + 0x240, 2))
    path = m.run(0x2BCC7, 0x9856, watch={0x293D1, 0x2B2C4})
    assert [pc for pc, _, _ in path] == [0x293D1]
    assert m.regs['r10'] == ME and m.regs['r5'] == ENGINE and m.regs['r8'] == REF
    assert m.get(ME + 0x2C, 4) == 0
    pc = 0x9856
    stores = []
    flush_xy = []
    previous = m.get(ptr - 4, 4)
    put = m.put

    def record(a, w, v):
        if a == ptr:
            stores.append(v)
        put(a, w, v)

    m.put = record
    for _ in range(2 if final else 0):
        m.run(pc, 0x290F0)
        assert m.regs['r1'] == 0x1F417 and m.regs['lr'] == LOAD_BASE + 0x2AD5F
        flush_xy.append(diagnostic(m, 0x17, 0x2AD5F))
        samples.append(progress())
        pc = 0x2AD5F
    hits = m.run(pc, 0x985F, watch={0x2AE70, 0x2AEB7, 0x2AD19})
    del m.put
    samples.append(progress())
    assert m.get(ptr - 4, 4) == previous and m.get(ME + 0x2C, 4) == 0
    assert samples[-1] == [total, 0xFFFFFFFF]
    if final:
        remaining = 6 if g == 67 else 5
        first = total - remaining
        assert samples[:-1] == [[k, (16 + k) * 400] for k in (first, first + 2, first + 4)]
        assert stores == [(16 + k) * 400 for k in range(first + 1, total + 1)] + [0xFFFFFFFF]
        assert [pc for pc, _, _ in hits] == [0x2AE70] * (remaining - 4) + [0x2AEB7]
    else:
        assert samples[0] == samples[-1] and not stores
    return dict(progress_address=hex(ptr), count_and_plus4=samples, writes=stores, rbuf_flush_xy=flush_xy)


def finish_worker(snapshot, g):
    m = restore_caller(snapshot)
    result = drain_worker(m, g)
    # Prove which bits the caller tests. No hardware relationship among
    # ME, VDMA, and REF samples is implied by these counterfactual controls.
    for status in range(8):
        x = clone(m)
        x.put(ME + 0x2C, 4, status)
        x.run(0x985F, {0x290F0, 0x9886})
        assert x.exit_pc == (0x9886 if status & 4 else 0x290F0)
    for ref, irq, error in ((1, 0, 0), (1, 0x100, 1), (4, 0, 2)):
        x = clone(m)
        x.put(ME + 0x2C, 4, 4)
        x.put(REF, 4, ref)
        x.put(ENGINE + 0x0C, 4, irq)
        hits = x.run(0x985F, {0x9807, 0xB4F0}, watch={0x988E})
        assert bool(hits) == (error != 2)
        assert x.exit_pc == (0xB4F0 if error else 0x9807)
        if error:
            assert x.regs['r0'] == error
    m.put(ME + 0x2C, 4, 1)
    m.put(ENGINE + 0x4C, 4, 0x80000000)
    m.put(ENGINE + 0x48, 4, m.get(CUR, 4))
    m.put(ENGINE + 0x40, 4, 0x1007)
    m.put(ENGINE + 0x0C, 4, 8)
    get = m.get
    reads = []

    def mmio(a, w):
        if ENGINE <= a < ENGINE + 0x300 or a == ME + 0x2C:
            reads.append(a)
        return get(a, w)

    m.get = mmio
    m.run(0x985F, 0x290F0)
    for status in (3, 4):
        assert m.regs['r1'] == 0x14 and get(ME + 0x30, 4) == 4 and get(REF + 0x40, 4) == 8
        xy = diagnostic(m, 0x14, 0x9879)
        m.put(ME + 0x2C, 4, status)
        m.run(0x9879, {0x290F0, 0x9886})
        assert m.exit_pc == (0x290F0 if status == 3 else 0x9886)
    assert get(ME + 0x30, 4) == get(REF + 0x40, 4) == 0
    m.put(REF, 4, 1)
    m.run(0x9886, 0x9807)
    assert reads == [ME + 0x2C] * 3 + [ENGINE + 0x0C]
    del m.get
    return dict(
        **result,
        me_idle_xy=xy,
        me_idle_pass_low3=[4, 5, 6, 7],
        recheck_reads=[hex(a) for a in reads],
    )


def columns(before, after, g, width, height, early=False, seed=0, *, observe=None):
    m = start(before, after)
    n = m.get(C + 0xFE, 2) + 1
    assert n == (width + 31) // 32 and m.get(C + 0x107, 1) == 1
    m.put(CUR, 4, enc(seed))
    for _ in range(3):
        state = step(m)
        assert state == 0
        warmup = m.run(0x2BC32, 0x2B8F0, watch={0x29E91, 0x29DEA, 0x29E32})
        assert not warmup
    wraps = 0
    blocks = []
    for i in range(n):
        state = step(m)
        assert state == 1
        assert [m.get(C + x, w) for x, w in [(0x100, 2), (0x102, 2), (0x106, 1), (0x108, 1)]] == [
            i,
            g,
            0,
            1 - i % 2,
        ]
        m.put(ENGINE + 0x48, 4, enc(seed + i + 1))
        m.put(ENGINE + 0x4C, 4, 0)
        assert m.get(CUR, 4) == enc(seed + i)
        if i == n - 1:
            assert m.get(ENGINE + 0x40, 4) == (0x1003 if early else 0x1007)
            if observe is not None:
                observe('last', m)
            expected, xy = stall(m, seed + i)
        hits = m.run(0x2BC32, 0x2BAF2, watch=WATCH)
        coords = [(r['r2'], r['r0']) for pc, _, r in hits if pc == 0x2A020]
        assert coords == [
            (x, y)
            for y in range(g * 2, min(g * 2 + 2, height // 16))
            for x in range(i * 2, min(i * 2 + 2, (width + 15) // 16))
        ]
        blocks.extend(coords)
        sequence = [pc for pc, _, _ in hits if pc != 0x2A020]
        rolled = (seed + i) % 8 == 7
        assert sequence == [0x29E91, 0x2A7FF] + [0x2A629] * rolled + [0x29DB7, 0x29DEA, 0x29DFC, 0x29E32]
        wraps += rolled
        assert m.get(CUR, 4) == enc(seed + i + 1) and m.get(CUR + 4, 4) == 0
        assert m.get(ME + 0x1C, 4) == (seed + i) & 7
        assert m.get(C + 0x6C, 2) == i and m.get(C + 0x6E, 2) == g
        if i == 1 and early:
            m.put(ENGINE + 0x40, 4, 0x1003)
        if i == n - 1:
            break
        m.run(0x2BAF2, 0x2B8F0)
        assert m.get(C + 7, 1) == int(early and i >= 1)
    assert expected == [hex(m.get(ME + off, 4)) for off in (0x1C, 8, 0)]
    assert m.get(C + 6, 1) == m.get(C + 4, 1) == 0
    # Remove ME ready after the final submit. Track the actual downstream reads.
    m.put(ME + 0x2C, 4, 0)
    reads = []
    get = m.get

    def read(a, w):
        if ME <= a < ME + 0x100 or ENGINE <= a < ENGINE + 0x300:
            reads.append(a)
        return get(a, w)

    m.get = read
    m.run(0x2BAF2, 0x2B8F0)
    state = step(m)
    assert state == 2
    m.run(0x2BC32, {0x290F0, 0x2BCC7})
    stripe = None
    if not early:
        assert m.exit_pc == 0x290F0 and m.regs['r1'] == 0x15 and get(ENGINE + 0x28, 4) == 8
        stripe = diagnostic(m, 0x15, 0x2BC80)
        m.put(ENGINE + 0x40, 4, 0x1003)
        m.run(0x2BC80, 0x2BCC7)
    del m.get
    assert m.exit_pc == 0x2BCC7 and reads == ([] if early else [ENGINE + 0x40] * 3), reads
    if observe is not None:
        observe('tail', m)
    return dict(
        group=g,
        worker=finish_worker(m, g),
        columns=n,
        macroblocks=len(blocks),
        wraps=wraps,
        last_mb_xy=coords,
        initial_cursor=hex(enc(seed)),
        end_cursor=hex(m.get(CUR, 4)),
        me_1c_08_00=expected,
        vdmasrc_and_job_xy=xy,
        stripe_xy=stripe,
        tail_reads=[hex(x) for x in reads],
    )


def trial(m, info, height, job, translate):
    saved = {}
    trace = experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    last = (height - 1) // 32
    width = 3840 if height == 2160 else 3882
    before, after = saved[last]
    fields = descriptor(before, after, info, last, width, height)
    assert [s['carried'] for s in trace['selected'] if s['group'] == last] == [1]
    groups = [columns(*saved[g], g, width, height) for g in sorted(trace['last_source_per_lane'])]
    early = columns(before, after, last, width, height, early=True)
    assert dict(early, tail_reads=groups[-1]['tail_reads'], stripe_xy=groups[-1]['stripe_xy']) == groups[-1]
    assert (groups[-1]['vdmasrc_and_job_xy'], groups[-1]['stripe_xy']) == (
        ([123, 134], [124, 134]) if height == 2160 else ([63, 180], [62, 181])
    )
    assert early['stripe_xy'] is None
    # Alternative phase if the core handled every fourth source group
    # without resetting the cursor. This is not an observed scheduling history.
    n = groups[-1]['columns']
    count = (last // 4) * n
    alt = columns(before, after, last, width, height, seed=count)
    assert alt['last_mb_xy'] == groups[-1]['last_mb_xy']
    assert alt['me_1c_08_00'][1:] == groups[-1]['me_1c_08_00'][1:]
    assert alt['vdmasrc_and_job_xy'] == groups[-1]['vdmasrc_and_job_xy']
    assert alt['stripe_xy'] == groups[-1]['stripe_xy']
    pitch = info['input_pair_pitch']
    lo = after.get(ENGINE + 0xDC, 4) + ((height - last * 32 - 1) // 2) * pitch
    end = lo + width // 2 * 8
    right = lo + (groups[-1]['columns'] - 1) * 16 * 8
    return dict(
        descriptor=fields,
        ring_controls=ring(after),
        wait_labels={hex(r): reason_name(after, r) for r in (0x10, 8, 0x15, 0x17, 0x14)},
        last_groups=groups,
        early_clear_after_column_1=early,
        uninterrupted_round_robin_control=dict(prior_columns=count, last=alt),
        source_pair=[height - 2, height - 1],
        visible_blocks=width // 2,
        last_column_blocks=(end - right) // 8,
        visible_physical=[hex(translate(lo)), hex(translate(end - 1))],
        last_column_physical=[hex(translate(right)), hex(translate(end - 1))],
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
        parser.error("Run without -O so replay assertions are active.")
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
            cases[mode] = trial(m, info, host.height, job, host.translate)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
