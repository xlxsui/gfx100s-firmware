"""Trace AVC stripe progress from scalar counter producers to the next stripe.
Controlled local schedule, ring state and SDMA status. No YC traffic or timing model.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_live_stripe_tail import PRIVATE as P, ENTRY_SIZE, make_worker
from replay_avc_src_join import drain_credit
from replay_avc_sps_slot import read_bytes
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_stripe_ready import output_setup
from replay_avc_yc_group import CONTEXT, CORE, ENGINE, SHARED, STACK, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

SDMA = 0xFF021000
ME, ROW, FLUSH = (CORE + i for i in (0x1940, 0x1942, 0x194A))
E4, FC = SDMA + 0xE4, SDMA + 0xFC
END = 0xFFFFFFFF


def execute(m, start, stop):
    # Include the nested service call and real return addresses.
    while True:
        m.run(start, {0x37885, stop})
        if m.exit_pc == stop:
            return
        assert m.decode(0x37885)[1].split() == ['sexth', 'r4']
        x = m.regs['r4'] & 65535
        m.regs['r4'] = x if x < 32768 else x | 0xFFFF0000
        start = 0x37887


def service(m, new):
    m.regs.update(r11=P, sp=STACK, r0=P, r1=0, lr=0x389A0 + 0x1000)
    execute(m, 0x38999 if new else 0x377AD, 0x389A0)


def finish(m, blocked):
    # Supply a completed scan, skipping the independent +37b0c worker poll.
    m.regs.update(r11=P, sp=STACK)
    m.put(P, 2, m.get(P + 2, 2))
    execute(m, 0x389A5, 0x379E5 if blocked else 0x389B7)
    if blocked:
        m.run(0x379E5, 0x379DE)


def probe(base, key, ptr, n):
    m = clone(base)
    if key in (ME, ROW, FLUSH):
        m.put(key, 2, n - 1)
    service(m, True)
    if key == ROW:
        assert m.get(P + 0xE1, 1) == 0
    if key in (E4, FC):
        m.put(key, 4, 1 << 5)
    finish(m, True)
    assert m.get(ptr, 4) == (15 + n) * 400 and m.get(P + 0xD8, 2) == n - 1
    state = [m.get(P + i, 2) for i in (0xFE, 0xDC, 0xD8, 0x104)]
    if key in (E4, FC):
        m.put(key, 4, 0)
    else:
        m.put(key, 2, n)
    # ROW first permits an enqueue, then the next zero sample retires it.
    execute(m, 0x379DE, 0x37A1C)
    assert m.get(ptr, 4) == (16 + n) * 400
    m.run(0x37A1C, 0x389B7)
    assert m.get(ptr, 4) == END
    return state


def row_trigger(base, n):
    outcomes = []
    for phase, flag in ((0, 0), (0, 1), (1, 0), (1, 1)):
        m = clone(base)
        a, b = STACK + 0x100, STACK + 0x200
        m.regs.update(r7=a, r9=b)
        m.put(a + 0xB, 1, phase)
        m.put(b + 0x50, 1, flag)
        m.put(ROW, 2, n - 1)
        m.run(0x2CB2B, 0x2CB44)
        assert m.get(ROW, 2) == n - 1 + int(bool(phase or flag))
        outcomes.append(m.get(ROW, 2))
    return outcomes


def producer(m, n, ptr):
    # Run the row publisher's exit with a controlled four-entry remainder.
    ctx = STACK + 0x100
    m.regs.update(r9=ctx, sp=STACK)
    m.put(ctx + 6, 1, 4)
    m.put(FLUSH, 2, n - 4)
    m.put(SDMA + 0xCC, 4, 0x20)
    m.run(0x2CC07, 0x2CC0F)
    m.run(0x2CC0F, 0x2CC0C)
    for _ in range(4):
        service(m, True)
    service(m, False)
    assert m.get(ptr, 4) == (16 + n - 4) * 400
    held = m.get(ptr, 4)
    m.regs.update(r9=ctx, sp=STACK)
    m.put(SDMA + 0xCC, 4, 0)
    m.run(0x2CC07, 0x2CC27)
    assert m.get(FLUSH, 2) == n
    service(m, False)
    assert m.get(ptr, 4) == (16 + n) * 400
    return held


def me_tail(after, base, n, ptr):
    # Alternate ME records have stride 44. Preserve the native current pointer.
    idx = after.get(CONTEXT + 9, 1)
    rec = CONTEXT + 0x1B0 + 44 * idx
    assert after.get(rec + 0x28, 4) == ptr
    half = after.get(CONTEXT + 0x50, 2)
    prev = 2 * (half - 1)
    assert prev in (n - 1, n - 2)
    results = {}
    for pending in (0x5C, 0x6C, 0x9C, None):
        x = clone(after)
        x.regs.update(r0=CONTEXT, r1=idx, sp=STACK)
        x.put(CONTEXT + 0x234, 4, STACK + 0x400)
        x.put(rec + 4, 2, n - prev)
        x.put(rec + 6, 2, 0)
        x.put(rec + 8, 2, n)
        x.put(rec + 10, 2, prev)
        x.put(rec + 12, 2, prev)
        x.put(rec + 0x1E, 2, half - 1)
        x.put(rec + 0x20, 2, 1)
        x.put(ME, 2, prev)
        x.put(ptr + 4, 4, (16 + prev) * 400)
        for off in (0x5C, 0x6C, 0x9C):
            x.put(SDMA + off, 4, 0x20 if off == pending else 0)
        x.run(0x2ABC4, 0x2ACA5)
        count = x.get(ME, 2)
        side = x.get(ptr + 4, 4)
        assert count == {0x5C: n - 1, 0x6C: n - 1, 0x9C: prev, None: n}[pending]
        assert (side == END) == (pending is None)
        # Let the ME word finish while the final paired SDMA operation is held.
        y = clone(base)
        y.put(ME, 2, count)
        y.put(ptr + 4, 4, side)
        for _ in range(4):
            service(y, True)
        y.put(FC, 4, 0x20 if pending is None else 0)
        service(y, False)
        assert y.get(ptr + 4, 4) == side
        assert y.get(ptr, 4) == (16 + min(n - 1, count)) * 400
        results[hex(SDMA + pending) if pending else 'clear_with_FC_held'] = [count, hex(side), y.get(ptr, 4)]
    return results


def stripe(after, g):
    pic = read_bytes(after, CORE + 0xCAC, ENTRY_SIZE)
    m, _ = output_setup(after.program, after.decode, pic, 0x60000000)
    m.regs.update(r11=P, sp=STACK)
    m.run(0x387F3, 0x388E3)
    ptr = m.get(P + 0xE8, 4)
    n = m.get(P + 0x184, 2)
    limit = m.get(P + 0xF8, 4)
    remaining = m.get(P + 0x176, 2)
    assert ptr == SHARED + 0x114 + 24 * (g & 15)
    assert m.get(P + 0xD4, 1) == 0 and m.get(P + 0xB0, 2) == 400
    assert limit == ((16 + n) * 400 if remaining else 0)
    assert m.get(P + 0xCC, 4) == m.get(P + 0xD0, 4) == int.from_bytes(pic[0x1C0:0x1C4], 'little')
    for addr in (E4, FC, ENGINE + 0x1C0):
        m.put(addr, 4, 0)
    m.put(ENGINE + 0x40, 4, 0x1007)
    reads = set()
    writes = {}
    get, put = m.get, m.put

    def read(a, w):
        if SDMA <= a < ENGINE + 0x1000:
            reads.add(a)
        return get(a, w)

    def write(a, w, v):
        if SDMA <= a < ENGINE + 0x1000 or a == ptr:
            writes.setdefault(a, []).append(v)
        put(a, w, v)

    m.get, m.put = read, write
    # Normalized counters. Each service sees the previous queue entries retired.
    for i in range(1, n):
        for a in (ME, ROW, FLUSH):
            m.put(a, 2, i)
        service(m, True)
        if i == n - 4:
            service(m, False)
            four = clone(m)
            del four.get, four.put
    service(m, False)
    assert m.get(ptr, 4) == (15 + n) * 400
    for a in (ME, ROW, FLUSH):
        m.put(a, 2, n)
        four.put(a, 2, n)
    base = clone(m)
    del base.get, base.put
    service(m, True)
    assert m.get(ptr, 4) == (15 + n) * 400
    finish(m, False)
    del m.get, m.put
    assert reads == {E4, FC}
    assert writes[ptr] == [400 * (16 + i) for i in range(1, n + 1)] + [END]
    desc = {}
    for off in (0x5C8, 0x5CC, 0x5F0, 0x5F4, 0x5F8, 0x5FC):
        values = writes.get(SDMA + off, [])
        assert len(values) == (0 if off < 0x5F0 and not limit else n)
        if values:
            desc[hex(SDMA + off)] = [len(values), hex(values[-1])]
    probes = {hex(a): probe(base, a, ptr, n) for a in (ME, ROW, FLUSH, E4, FC) if a != E4 or limit}
    upstream = me_tail(after, four, n, ptr)
    held = producer(four, n, ptr)
    early = clone(base)
    finish(early, False)
    assert early.get(ptr, 4) == END and early.get(P + 0x104, 2) == n - 1
    return dict(
        group=g,
        remaining=remaining,
        word=hex(ptr),
        columns=n,
        limit=limit,
        sdma_writes_count_last=desc,
        device_reads=sorted(map(hex, reads)),
        last=writes[ptr][-3:],
        row_trigger=row_trigger(base, n),
        holds=probes,
        me_tail=upstream,
        forced_scan_end_at=n - 1,
        cc_four_pending_progress=held,
    )


def trial(m, info, height, job):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: b}))
    groups = [66, 67] if height == 2160 else [87, 88, 89, 90]
    rows = [stripe(saved[g], g) for g in groups]
    drain = None
    if height == 2912:
        pic = read_bytes(saved[91], CORE + 0xCAC, ENTRY_SIZE)
        worker = make_worker(m.program, m.decode, pic, mailbox_slot=0)
        drain = drain_credit(worker, rows[-1]['last'][:2])
    return dict(groups=rows, drain=drain, lower_bounds_ms=dict(last_row=None, all_yc=None))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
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
