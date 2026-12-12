"""Trace AVC SDMA descriptor addresses, including suppressed last-source commands.
Segmented firmware replay with controlled scheduling and queue levels. No DMA or clock model.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_progress import ME, FLUSH, SDMA, ROW, E4, FC, P, service, finish
from replay_avc_stripe_ready import output_setup
from replay_avc_src_join import read_bytes, ENTRY_SIZE, begin_row
from replay_avc_src_reissue import arm_job, clone, experiment, prepare
from replay_avc_yc_group import CONTEXT as C, CORE, ENGINE, STACK, arm_packets, setup, configure_source
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

END = 0xF000
OFFSETS = (0x5C, 0x6C, 0x9C, 0xCC)


def capture(m, offsets=OFFSETS):
    logs = {off: [] for off in offsets}
    put = m.put

    def write(a, w, v):
        put(a, w, v)
        for off in offsets:
            port = SDMA + 0x400 + 2 * off
            if a == port + 4:
                logs[off].append((m.get(port, 4), v))

    m.put = write
    return logs


def init(before, after, delta, enable):
    # Recover setup fields outside the source address experiment, then retain
    # the live dispatch record and prefetch state for this group.
    x = clone(before)
    pic = x.get(C + 0x1A8, 4)
    work = x.get(pic + 0x1C0, 4) + delta
    x.put(pic + 0x1C0, 4, work)
    x.regs.update(r6=LOAD_BASE + 0x40624)
    x.run(0x9834, 0x8442)
    x.run(0x85E9, 0x85FB)
    x.run(0x8673, 0x8689)
    x.run(0xA458, 0xA475)
    assert [x.get(SDMA + i, 4) for i in (0x4B0, 0x4D0, 0x590)] == [0x14, 0x32, 0x20]
    x.run(0x876B, 0x877C)
    x.regs.update(r11=C, r2=SDMA + 0x890, r4=0xA200000)
    x.run(0x99B0, 0x99BB)
    m = clone(after)
    for off, w in ((0xF0, 4), (0xAC, 4), (0x58, 2), (0x5C, 2), (0x234, 4), (0xC, 1)):
        m.put(C + off, w, x.get(C + off, w))
    assert m.get(C + 0xF0, 4) == work and m.get(C + 0x234, 4) == CORE + 0x164
    assert m.get(pic + 0x1BC, 1) == 0
    for p in (pic, CORE + 0xCAC):
        m.put(p + 0x1C0, 4, work)
        m.put(p + 0x1BC, 1, enable)
    for off in (*OFFSETS, 0x98):
        m.put(SDMA + off, 4, 0)
    m.regs.update(r13=C, sp=STACK)
    m.run(0x2B442, 0x2B5AB)
    return m, work


def call(m, start, idx):
    m.regs.update(r0=C, r1=idx, sp=STACK, lr=END + LOAD_BASE)
    m.run(start, END)


def queues(before, after, g, delta=0, enable=0):
    m, work = init(before, after, delta, enable)
    idx = m.get(C + 9, 1)
    rec = C + 0x1B0 + 44 * idx
    n = m.get(C + 0x4A, 2)
    half = m.get(C + 0x50, 2)
    terminal = m.get(C + 5, 1)
    assert terminal == m.get(rec + 2, 1) == int(g in (67, 90))
    assert m.get(rec + 8, 2) == 2 * half and m.get(C + 0x58, 2) == 32
    assert m.get(rec + 0x22, 2) == (half if enable and not terminal else 0)
    reads = {addr: 0 for addr in (0x5C, 0x6C, 0x9C)}
    get = m.get

    def observe(a, w):
        if a - SDMA in reads:
            reads[a - SDMA] += 1
        return get(a, w)

    m.get = observe
    logs = capture(m, (*OFFSETS, 0x98))
    m.regs.update(r13=C, sp=STACK)
    m.run(0x2BDD3, 0x2B92E)
    initial = m.get(rec + 4, 2)
    assert initial == 4 >> terminal
    steps = 0
    while m.get(rec + 4, 2):
        call(m, 0x2ABC4, idx)
        steps += 1
        assert steps <= half
    assert m.get(rec + 10, 2) == n
    if enable and not terminal:
        # Only the optional queue is being tested. Feed a controlled pair
        # of accumulated statistics at each invocation of the actual publisher.
        for i in range(half):
            m.put(rec + 0x18, 4, i + 1)
            m.put(rec + 0x1C, 2, i + 1)
            call(m, 0x2A830, idx)
        call(m, 0x2ABC4, idx)
    assert len(logs[0x5C]) == len(logs[0x6C]) == (0 if terminal else 2 * half)
    assert len(logs[0x9C]) == (half if enable and not terminal else 0)
    assert not logs[0xCC]
    if not enable:
        assert m.get(ME, 2) == n
    del m.put, m.get
    ring = logs.pop(0x98)
    assert len(ring) == len(logs[0x9C])
    assert all(CORE + 0x164 <= a < CORE + 0x1E4 and cmd == 0x1000008 for a, cmd in ring)
    assert reads[0x5C] == reads[0x6C] == steps
    assert bool(reads[0x9C]) == bool(enable and not terminal)
    return m, work, logs, dict(calls=steps, reads={hex(SDMA + off): count for off, count in reads.items()})


def join(m, g):
    # Keep the last four row commits pending. Exercise the writer with the
    # measured upstream software counts, then release the CC status sample.
    pic = read_bytes(m, CORE + 0xCAC, ENTRY_SIZE)
    x, _ = output_setup(m.program, m.decode, pic, 0x60000000)
    x.regs.update(r11=P, sp=STACK)
    x.run(0x387F3, 0x388E3)
    n = x.get(P + 0x184, 2)
    ptr = x.get(P + 0xE8, 4)
    assert ptr == 0xFF000114 + (g & 15) * 24
    for off in (ME, ROW, FLUSH):
        x.put(off, 2, m.get(off, 2))
    assert [x.get(off, 2) for off in (ME, ROW, FLUSH)] == [n, n, n - 4]
    for addr in (E4, FC):
        x.put(addr, 4, 0)
    for _ in range(n):
        service(x, True)
    service(x, False)
    values = [x.get(ptr, 4)]
    m.put(SDMA + 0xCC, 4, 0)
    m.run(0x2CC0C, 0x2CC27)
    x.put(FLUSH, 2, m.get(FLUSH, 2))
    service(x, False)
    values.append(x.get(ptr, 4))
    finish(x, False)
    values.append(x.get(ptr, 4))
    assert values == [(12 + n) * 400, (16 + n) * 400, 0xFFFFFFFF]
    return values


def row(m, g, connect):
    begin_row(m, g)
    ctx = LOAD_BASE + 0x41E74
    pic = CORE + 0x550
    m.regs.update(r11=pic)
    m.run(0x2D351, 0x30295)
    assert m.regs['r2'] == 2 * g
    m.regs.update(r7=ctx, r13=pic)
    m.run(0x302B0, 0x30302)
    m.regs.update(r13=ctx, r11=pic, r8=LOAD_BASE + 0x41DA0, sp=STACK)
    m.run(0x2D42A, 0x2D37F)
    m.regs.update(r13=ctx, r5=CORE)
    m.run(0x2D512, 0x2CF79)
    scan = m.get(ctx + 0x70, 4)
    phase = m.get(scan + 10, 1)
    n = m.get(ctx + 2, 2)
    assert phase == int(g != 67)
    m.put(0xFF140008, 4, 8)
    m.regs.update(r0=ctx, r2=n * (phase + 1), sp=STACK)
    m.run(0x2C434, 0x2C478)
    assert m.get(ctx + 0x20, 4) == 16 * 400 + 56
    logs = capture(m)
    start = 0x2C516
    for _ in range(2 * n + 5):
        m.run(start, {0x2C598, 0x2C8CD, 0x2CC07})
        if m.exit_pc == 0x2CC07:
            break
        if m.exit_pc == 0x2C598:
            # Only the nonzero bit and phase are consumed by the queue gate.
            m.regs.update(r1=0, r13=0)
            m.run(0x2C659, 0x2C668)
            m.regs.update(r1=scan)
            pc = 0x2C8A3
            while True:
                m.run(pc, {0x2C8B4, 0x2C8CD})
                if m.exit_pc == 0x2C8CD:
                    break
                assert m.decode(0x2C8B4)[1].split() == ['sextb', 'r3']
                v = m.regs['r3'] & 255
                m.regs['r3'] = v if v < 128 else v | 0xFFFFFF00
                pc = 0x2C8B6
        m.run(0x2CA41, {0x2CA48, 0x2CB49})
        m.run(0x2CB2B if m.exit_pc == 0x2CA48 else 0x2CB49, 0x2CBC1)
        start = 0x2CBC1
    assert m.exit_pc == 0x2CC07
    assert len(logs[0xCC]) == n, (len(logs[0xCC]), n)
    assert m.get(FLUSH, 2) == n - 4
    m.put(SDMA + 0xCC, 4, 0x20)
    m.run(0x2CC07, 0x2CC0F)
    m.run(0x2CC0F, 0x2CC0C)
    del m.put
    values = join(m, g) if connect else None
    return logs[0xCC], values


def summary(logs):
    return {
        hex(SDMA + off): dict(
            port=hex(SDMA + 0x400 + 2 * off),
            count=len(v),
            first=hex(v[0][0]) if v else None,
            last=hex(v[-1][0]) if v else None,
            command=hex(v[0][1]) if v else None,
        )
        for off, v in logs.items()
    }


def inputs(m, n):
    # Separate even faces, controlled four-column cursor. Do not attribute
    # these commands to the odd faces observed at +2abc4.
    logs = capture(m, (0x50, 0x60, 0x90))
    m.put(SDMA + 0x90, 4, 0)
    for i in range(0, n + 16, 4):
        m.regs.update(r0=i, r1=C, sp=STACK, lr=END + LOAD_BASE)
        m.run(0x28F40, END)
    del m.put
    return logs


def direct(before, g, info, delta):
    m = clone(before)
    pic = m.get(C + 0x1A8, 4)
    source = m.get(pic + 0x60, 4) + delta
    m.put(pic + 0x60, 4, source)
    configure_source(m, m.decode, dict(info, plane0_vpu=hex(source)))
    prepare(m, g)
    return m


def check(before, after, g, delta=0, enable=0):
    m, w, logs, steps = queues(before, after, g, delta, enable)
    n = m.get(C + 0x4A, 2)
    pair = inputs(m, n)
    logs[0xCC], values = row(m, g, not delta and not enable and g in (67, 90))
    for off, field, size, stride in (
        (0x5C, 232, 32, 400),
        (0x6C, 216, 16, 400),
        (0x9C, 392, 8, 800),
        (0xCC, 56, 32, 400),
    ):
        assert logs[off] == [(w + 6400 + field + i * stride, 0x1000000 + size) for i in range(len(logs[off]))]
        if off != 0xCC:
            assert pair[off - 12] == [
                (w + 6400 + field + i * stride, 0x1000000 + size)
                for i in range(((n + 1) // 2) * (1 if off == 0x9C else 2) if off != 0x9C or enable else 0)
            ]
    assert m.get(ENGINE + 0xDC, 4) == after.get(ENGINE + 0xDC, 4)
    return logs, pair, steps, values


def trial(m, info, height, job, translate):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    last = (height - 1) // 32
    rows = []
    for g in (last, last - 1):
        before, after = saved[g]
        yc = after.get(ENGINE + 0xDC, 4)
        native, pair, steps, values = check(before, after, g)
        forced, opp, _, _ = check(before, after, g, enable=1)
        for flag, original, opposite in ((0, native, pair), (1, forced, opp)):
            if flag and g == last:
                continue
            moved, other, _, _ = check(before, after, g, delta=0x200000, enable=flag)
            for a, b in ((original, moved), (opposite, other)):
                assert {off: [(addr + 0x200000, cmd) for addr, cmd in v] for off, v in a.items()} == b
        shifted = direct(before, g, info, 4096)
        assert shifted.get(ENGINE + 0xDC, 4) == yc + 4096
        changed, other, _, _ = check(before, shifted, g)
        assert changed == native and other == pair
        rows.append(
            dict(
                group=g,
                yc_vpu=hex(yc),
                last_source=g == last,
                me_service=steps,
                cc_gate_progress=values,
                native=summary(native),
                paired_control=summary(pair),
                forced_1bc=summary(forced),
                workspace_shift=0x200000,
                yc_shift=4096,
            )
        )
    a = saved[last][1]
    pitch = info['input_pair_pitch']
    width = a.get(CORE + 0xCAC + 0x14, 2)
    assert width == (3840 if height == 2160 else 3882)
    first = a.get(ENGINE + 0xDC, 4)
    lines = a.get(ENGINE + 0x1C8, 4)
    assert lines == height - last * 32
    lo = first + ((lines - 1) // 2) * pitch
    hi = lo + width // 2 * 8 - 1
    return dict(
        groups=rows,
        last_pair=dict(
            pitch=pitch,
            blocks=width // 2,
            visible_vpu=[hex(lo), hex(hi)],
            visible_physical=[hex(translate(lo)), hex(translate(hi))],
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
