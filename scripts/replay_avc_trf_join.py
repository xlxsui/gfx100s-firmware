"""Follow adjacent H.264 groups on GFX100S 2.13 through the TRF/OUTPUT handoff.

Run one controlled schedule. SDMA occupancy, ring servicing, scan steps, device
results and the first predecessor are inputs. No bus data or time is inferred.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_progress import ME, FLUSH, SDMA, ROW, E4, FC, P, service, finish, END, execute
from replay_avc_row_dma import WORKER
from replay_avc_sdma_sources import queues
from replay_avc_stripe_ready import output_setup
from replay_avc_src_join import read_bytes, ENTRY_SIZE, drain_credit, CREDIT, DONE
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_trf_32 import trial as trf32, WAIT, RETURN, marker, detached
from replay_avc_trf_56 import output as emit_phase
from replay_avc_yc_group import CORE, ENGINE, STACK, SHARED, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

RING = CORE + 0x193C
ISSUED = CORE + 0x1944
READY = CORE + 0x1946
CC = SDMA + 0xCC
D8 = SDMA + 0xD8


def counts(m):
    return [m.get(a, 2) for a in (ME, ROW, FLUSH)]


def output(snapshot, g):
    pic = read_bytes(snapshot, CORE + 0xCAC, ENTRY_SIZE)
    x, _ = output_setup(snapshot.program, snapshot.decode, pic, 0x60000000)
    x.regs.update(r11=P, sp=STACK)
    x.run(0x387F3, 0x388E3)
    ptr = x.get(P + 0xE8, 4)
    assert ptr == SHARED + 0x114 + 24 * (g & 15)
    assert x.get(P + 0xD4, 1) == int(g == 91)
    for a in (E4, FC, D8):
        x.put(a, 4, 0)
    log = {p: [] for p in (0x5B0, 0x5C8, 0x5F0, 0x5F8)}
    progress = []
    put = x.put

    def capture(a, w, v):
        assert not ENGINE <= a < ENGINE + 0x300
        if a == ptr:
            progress.append(v)
        off = a - SDMA - 4
        if off in log:
            log[off].append((x.get(a - 4, 4), v))
        put(a, w, v)

    x.put = capture
    return x, ptr, log, progress


def sync(x, m):
    for off in (ME, ROW, FLUSH, ISSUED, READY):
        x.put(off, 2, m.get(off, 2))


def check_batch(m, ptr, value, ring, reason):
    # Unblock the adjacent word and the current ticket independently.
    t = clone(m)
    t.put(ptr + 4, 4, END)
    t.put(t.get(WORKER + 0x68, 4) + 24, 4, END)
    t.put(ptr, 4, value)
    t.put(RING, 4, ring)
    t.run(0x2C34E, {WAIT, 0x2C3BA})
    assert t.exit_pc == WAIT and t.regs['r0'] == reason
    return t.get(ISSUED, 2)


def check_ready(x, n):
    # Last batch not credited yet. OUTPUT checks column n-1 against +1946.
    x.regs.update(r0=P, r1=n - 1, lr=LOAD_BASE + RETURN, sp=STACK)
    x.run(0x37E9B, {0x37E7F, RETURN})
    if x.get(READY, 2) < n:
        assert x.exit_pc == 0x37E7F and x.regs['r0'] == 0x16
    else:
        assert x.exit_pc == RETURN


def verify_reads(m, prev, start, end, n):
    # Branch from the actual +2C34E call to inspect both descriptor faces.
    # The main replay executes the same batch with the same inputs.
    t = clone(m)
    hits = t.run(0x2C34E, 0x2C41D, watch={0x2C3E1, 0x2C3E7, 0x2C3FA})
    assert len(hits) == 3 * (end - start)
    for i in range(start, end):
        begin = 3 * (i - start)
        read32, read56, dest = hits[begin : begin + 3]
        assert read32[2]['r1'] == prev['out32'][i]
        assert read56[2]['r11'] == prev['out56'][i][0]
        assert dest[2]['r4'] == CORE + 0x1198 + (i & 31) * 56
    if end != n:
        return
    assert t.get(ISSUED, 2) == n + 16 and t.get(READY, 2) == start
    assert t.get(WORKER + 0x2C, 4) == n - start
    # Sample the final prefetch wait sequence separately from TRF bit 0.
    t.regs['r9'] = WORKER
    for off, value, poll, back in (
        (0xC0, 0x20, 0x2C906, 0x2C8FD),
        (0xD4, 0x20, 0x2C924, 0x2C920),
        (0xD4, 0x08, 0x2C935, 0x2C930),
    ):
        v = clone(t)
        v.put(SDMA + off, 4, value)
        v.run(0x2C8EA, poll)
        v.run(poll, back)
        assert v.get(READY, 2) == start
        v.put(SDMA + off, 4, 0)
        v.run(back, 0x2C96A)
        assert v.get(READY, 2) == n


def no_mbi(x, lane, produced):
    # Fork just before scanning this column. Leave the per-slot ready byte
    # set but withhold one MBI word, independently of the OUTPUT poll.
    v = detached(x)
    credit = CORE + 0x2D0 + 8 * lane
    v.put(credit, 4, produced - 1)
    v.put(ENGINE + 0x1C0, 4, 0)
    v.put(SDMA + 0xC20, 4, 0)
    v.regs.update(sp=STACK, r0=P)
    v.put(P + 4, 2, v.get(P + 0x184, 2) - 1)
    v.put(P + 8, 1, lane)
    pc = 0x37F1C
    for _ in range(12):
        v.run(pc, {0x376FD, 0x38387, 0x38482, 0x38078})
        if v.exit_pc != 0x376FD:
            break
        z = v.regs['r3'] & 0xFFFF
        v.regs['r3'] = z if z < 32768 else z | 0xFFFF0000
        pc = 0x376FF
    assert v.exit_pc == 0x38387 and v.get(credit + 4, 4) == produced - 1
    v.run(0x38387, 0x37E7F)
    assert v.regs['r0'] == 9
    execute(v, 0x37E7F, 0x37D2D)
    assert v.regs['r3'] == ENGINE
    v.run(0x37D2D, 0x37A7D)
    # Skip wait accounting and supply a wakeup. A zero +1C0 does not
    # shortcut the ring test, nor must it turn nonzero before a retry.
    v.run(0x37AD7, 0x38064)
    v.run(0x38064, 0x38387)
    v.put(credit, 4, produced)
    v.run(0x38064, 0x38078)
    assert v.get(ENGINE + 0x1C0, 4) == 0


def join_last(x, m, g, n, mbi):
    # Feed the two terminal banks from the *same* row replay to the
    # final OUTPUT column. Cursors and the earlier OUTPUT scan are controls.
    for a in (SDMA + 0xE8, SDMA + 0xF0):
        x.put(a, 4, 0)
    slot = CORE + 0x1198 + 56 * ((n - 1) & 31)
    valid = m.get(WORKER, 2)
    assert valid == 1 + (g != 67)
    x.put(WORKER, 2, valid)
    heads = []
    links = []
    for start, length in ((slot, 56), (CORE + 0x1020, 0x100), (CORE + 0x194C, 16)):
        for i in range(length):
            x.put(start + i, 1, m.get(start + i, 1))
    for lane in (0, 1):
        if lane < valid:
            word = marker((n - 1, 2 * g + lane))
            bank = CORE + 0x1020 + lane * 0x80 + 8 * ((n - 1) & 7)
            assert x.get(bank, 4) == word
            # Preserve the row's MBI words. The preceding OUTPUT fetch has
            # one word pending in this schedule. Reconstruct both cursors.
            credit = CORE + 0x2D0 + 8 * lane
            produced = m.get(credit, 4)
            pos = m.get(0x42B54 + 8 * lane, 4)
            assert produced == m.get(0x42B50 + 8 * lane, 4) == n + 44
            assert pos == produced % 64 and pos >= 2
            base = CORE + 0x8AC + lane * 0x100
            address = base + 4 * (pos - 1)
            assert m.get(address, 4) == mbi[lane]
            x.put(address, 4, m.get(address, 4))
            x.put(credit, 4, produced)
            x.put(0x441B8 + 8 * lane, 4, produced - 2)
            x.put(0x441BC + 8 * lane, 4, pos - 2)
            x.put(P + 0x3FC + lane, 1, 1)
            no_mbi(x, lane, produced)
            links.append(
                dict(
                    phase=lane,
                    mbi=hex(mbi[lane]),
                    address=hex(address),
                    bank=hex(bank),
                    hold=produced - 1,
                    pass_at=produced,
                )
            )
        emit_phase(x, lane, side_index=pos - 1 if lane < valid else 0)
        if lane < valid:
            assert x.get(credit + 4, 4) == produced - 1
            assert x.get(slot + 5, 1) == ((mbi[lane] >> 16) & 63)
            assert x.get(slot + 7, 1) == (word & 0xCC00) >> 10
        heads.append(read_bytes(x, slot, 10).hex())
    if valid == 1:
        assert heads[0] == heads[1]
    return dict(heads=heads, mbi=links, wait_reason=9, vdma_1c0_on_retry=0)


def group_run(pair, g, previous=None):
    y, work, _, _ = queues(*pair, g)
    x, ptr, log, progress = output(y, g)
    n = x.get(P + 0x184, 2)
    assert x.get(P + 0xD0, 4) == work
    tail = {}
    batches = []
    written32 = []
    mbi = [0x01190000, 0x012C0000]

    def flow(m, start, limit):
        pos = m.get(WORKER + 0x68, 4)
        end = min(start + 4, n)
        assert m.get(ISSUED, 2) == 16 + start and m.get(READY, 2) == start
        assert m.get(WORKER + 0x28, 4) == start % 32
        if previous is None:
            m.put(pos, 4, limit)
        else:
            assert pos == previous['ptr']
            published = previous['progress'][end - 1]
            assert limit == published
            m.put(pos, 4, published)
        sync(x, m)
        if end == n:
            check_ready(x, n)
        # Give the processing loop a controlled amount of work. Keep
        # enough entries outstanding to exercise the strict ring test.
        target = max(0, end - 30)
        while x.get(P + 0x104, 2) < target:
            assert x.get(P + 0x104, 2) < m.get(ROW, 2)
            service(x, True)
        if end == n:
            assert x.get(RING, 4) == (n - 31) & 31
            if previous:
                before = previous['holds']
                for value in before:
                    assert check_batch(m, pos, value, x.get(RING, 4), 0x1F40D) == 16 + start
                assert check_batch(m, pos, published, x.get(RING, 4), 0x1F410) == 16 + n
            tail['batch'] = [start, end - 1]
            tail['ring_hold'] = x.get(RING, 4)
            tail['ready_before'] = m.get(READY, 2)
        if target:
            service(x, False)
        ring = x.get(RING, 4)
        m.put(RING, 4, ring)
        assert ring == target % 32 and ((ring - start - 1) & 31) > end - start
        if previous:
            verify_reads(m, previous, start, end, n)
        batches.append((start, ring))
        if end == n:
            tail['ring_pass'] = ring

    def observe(stage, m):
        sync(x, m)
        if stage == 'last32':
            assert counts(m) == [n, n - 1, n - 5]
            check_ready(x, n)
            assert m.get(READY, 2) == n
            while x.get(P + 0x104, 2) < n - 1:
                service(x, True)
            service(x, False)
            assert len(log[0x5F8]) == n - 1
            # Ask for one extra column in isolation while ROW still lags.
            # A clear FC alone must not start another 56-byte transfer.
            t = detached(x)
            service(t, True)
            assert t.get(P + 0x104, 2) == n and t.get(P + 0xDC, 2) == n - 1
            assert t.get(P + 0xE1, 1) == 0 and t.get(SDMA + 0x5F8, 4) == log[0x5F8][-1][0]
            tail['last32_counts'] = counts(m)
        if stage == 'flush':
            assert counts(m) == [n, n, n - 4]
            tail['last_scan'] = join_last(x, m, g, n, mbi)
            assert len(log[0x5F8]) == n
            x.put(FC, 4, 0x20)
            service(x, False)
            assert x.get(ptr, 4) == (12 + n) * 400
            tail['both_held'] = x.get(ptr, 4)
            # Test both release orders in independent states.
            t = detached(x)
            t.put(FC, 4, 0)
            service(t, False)
            assert t.get(P + 0xDC, 2) == n and t.get(ptr, 4) == (12 + n) * 400
            tail['cc_only'] = t.get(ptr, 4)
            m.put(CC, 4, 0x20)
            m.run(0x2CC07, 0x2CC0F)
            m.run(0x2CC0F, 0x2CC0C)
            assert counts(m) == [n, n, n - 4]
        if stage == 'return':
            assert counts(m) == [n, n, n]
            service(x, False)
            assert x.get(P + 0xDC, 2) == n - 1 and x.get(ptr, 4) == (15 + n) * 400
            tail['fc_only'] = x.get(ptr, 4)
            x.put(FC, 4, 0)
            service(x, False)
            assert x.get(ptr, 4) == (16 + n) * 400
            tail['pass_at'] = x.get(ptr, 4)
            finish(x, False)

    detail = trf32(y, g, flow=flow, observe=observe, written=written32, terminal_mbi=mbi)
    assert progress == [(17 + i) * 400 for i in range(n)] + [END]
    assert log[0x5F0] == [(CORE + 0x1198 + (i & 31) * 56, 0x01000038) for i in range(n)]
    assert log[0x5F8] == [(work + (16 + i) * 400, 0x41000038) for i in range(n)]
    a = log[0x5F8][-1][0]
    assert a + 56 == int(detail['address'], 16)
    if previous:
        assert a == previous['last_56']
    assert len(written32) == n and written32 == [v + 56 for v, _ in log[0x5F8]]
    assert log[0x5C8] == ([] if g == 67 else [(v + 88, 0x01000080) for v, _ in log[0x5F8]])
    result = dict(group=g, word=hex(ptr), batches=len(batches), last_56=hex(a), last_32=hex(a + 56), **tail)
    return result, dict(
        ptr=ptr,
        progress=progress,
        holds=[tail['cc_only'], tail['fc_only']],
        last_56=a,
        side=log[0x5C8],
        out56=log[0x5F8],
        out32=written32,
    )


def drain(snapshot, producer):
    # Pass the actual regular publications from group 90, reserving 0xffffffff
    # for a separate control inside drain_credit. Normalize private counters.
    y = clone(snapshot)
    y.put(CREDIT, 1, 0)
    y.put(DONE, 2, 0)
    samples = producer['progress'][-3:-1]
    assert samples == [103200, 103600]
    out = drain_credit(y, samples)
    assert out['previous_word'] == hex(producer['ptr'])
    assert counts(y) == [243] * 3
    assert [y.get(k, 2) for k in (ISSUED, READY)] == [259, 243]
    x, ptr, log, progress = output(y, 91)
    sync(x, y)

    def step(pc, stop):
        while True:
            x.run(pc, {stop, 0x376FD, 0x37885, 0x379BC})
            if x.exit_pc == stop:
                break
            at = x.exit_pc
            size, op = x.decode(at)
            if at == 0x379BC:
                assert op.split() == ['mtcr', 'r4,0xe'] and x.regs['r4'] == 0
            else:
                reg = 'r3' if at == 0x376FD else 'r4'
                assert op.split() == ['sexth', reg]
                v = x.regs[reg] & 65535
                x.regs[reg] = v if v < 32768 else v | 0xFFFF0000
            pc = at + size

    # Exercise the prefetch service and the publisher separately. No new
    # transform command or macroblock processing is assumed in this probe.
    for _ in range(61):
        x.regs.update(r0=P, sp=STACK, lr=LOAD_BASE + RETURN)
        step(0x376EA, RETURN)
    for i in range(243):
        x.regs.update(r11=P, sp=STACK)
        step(0x38999, 0x389A0)
        assert x.get(RING, 4) == (i + 1) % 32
    x.regs.update(r0=P, r1=0, sp=STACK, lr=LOAD_BASE + RETURN)
    step(0x377AD, RETURN)
    finish(x, False)
    assert progress == [(17 + i) * 400 for i in range(243)] + [END]
    assert not any(log[k] for k in (0x5C8, 0x5F0, 0x5F8))
    assert log[0x5B0] == producer['side']
    assert len(log[0x5B0]) == 243
    return dict(
        row=out,
        word=hex(ptr),
        preloads_128=len(log[0x5B0]),
        last_128=hex(log[0x5B0][-1][0]),
        issued_56=len(log[0x5F8]),
        published=progress[-2],
        sentinel=hex(progress[-1]),
    )


def trial(m, info, height, job, translate):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    last = (height - 1) // 32
    a, first = group_run(saved[last - 1], last - 1)
    b, second = group_run(saved[last], last, first)
    drain_case = drain(saved[91][1], second) if last == 90 else None
    src = saved[last][1]
    width = src.get(CORE + 0xCAC + 0x14, 2)
    pitch = info['input_pair_pitch']
    lines = src.get(ENGINE + 0x1C8, 4)
    assert (width, lines) == ((3840, 16) if last == 67 else (3882, 32))
    lo = src.get(ENGINE + 0xDC, 4) + (lines // 2 - 1) * pitch
    hi = lo + width // 2 * 8 - 1
    start = lo + ((width - 1) // 16) * 64
    return dict(
        previous=a,
        current=b,
        drain=drain_case,
        visible_pair=dict(
            lines=[height - 2, height - 1],
            blocks=width // 2,
            physical=[hex(translate(lo)), hex(translate(hi))],
            last_column_first=hex(translate(start)),
            last_column_blocks=(hi + 1 - start) // 8,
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
            cases[mode] = trial(m, info, host.height, job, host.translate)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
