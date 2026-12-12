"""GFX100S 2.13 AVC row worker, TRF pipeline and 32-byte SDMA commands.

Run the scalar loop with controlled queue availability, device words, ring
consumers and order. Workspace addresses are allocator controls. There is no
DMA payload, YC read response, hardware completion guarantee or clock model.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_backend_records import worker
from replay_avc_row_dma import PICTURE, ROW, WORKER
from replay_avc_sdma_sources import queues
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_yc_group import CORE, ENGINE, SHARED, STACK, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

TRF = 0xFF140000
ME = 0xFF0C0000
SDMA = 0xFF021000
RETURN = 0xF000
WAIT = 0x2C2C0


def detached(m):
    """Do not retain instance callbacks bound to the other fork's memory."""
    fork = clone(m)
    for name in ('get', 'put'):
        vars(fork).pop(name, None)
    return fork


def initialize(snapshot, group):
    m = worker(detached(snapshot), group)
    n = m.get(WORKER + 2, 2)
    batch = m.get(WORKER, 2)
    assert m.get(PICTURE + 0x256, 1) == 1
    assert m.get(PICTURE + 0xB0, 4) == 0
    # Recover the two row identifiers and the opposite SDMA command faces.
    m.regs.update(r10=ROW, r11=0)
    m.run(0xA3C6, 0xA3CD)
    m.run(0xA3E4, 0xA3E6)
    assert (m.get(ROW, 4), m.get(ROW + 0x68, 4)) == (0, 1)
    m.run(0xA458, 0xA475)
    assert [m.get(SDMA + off, 4) for off in (0x588, 0x58C, 0x590, 0x594)] == [
        0x1F,
        0xA3000000,
        0x20,
        0xA3000000,
    ]
    m.regs.update(r7=WORKER, r13=PICTURE)
    m.run(0x3039C, 0x30404)
    m.run(0x30406, 0x3040B)
    m.put(TRF + 8, 4, 9)
    m.run(0xB744, 0xB750)
    assert m.regs['r12'] == TRF and m.regs['r1'] == 9
    assert m.program[m.regs['r0'] - LOAD_BASE :].startswith(b'SOC_TRF.STATUS')
    m.put(TRF + 0x6C, 4, 0x1000000)  # one synthetic word per active iteration
    for off in (0xC0, 0xD4, 0xCC):
        m.put(SDMA + off, 4, 0)
    for q in (0x42B50, 0x42B58):
        m.put(q, 4, 0)
        m.put(q + 4, 4, 0)
    m.regs.update(r0=WORKER, r1=2 * group, r2=n * batch, sp=STACK, lr=LOAD_BASE + RETURN)
    return m


def marker(xy):
    return 0x48000000 | xy[1] << 12 | xy[0]


def controls(gates, last, n, address):
    # Isolate each poll including its resumed check. Stop at the common
    # wait routine: no actual interrupt or duration is inferred.
    passing = {}
    for name, entry, mask, end, resume, reason in (
        ('input', 0x2C668, 8, 0x2C673, 0x2CF23, 0x11),
        ('result', 0x2C8CD, 1, 0x2C8D8, 0x2CECF, 0xB),
    ):
        passed = []
        for status in (0, 1, 8, 9):
            m = clone(gates[name])
            m.put(TRF + 8, 4, status)
            m.run(entry, {end, WAIT})
            if status & mask:
                assert m.exit_pc == end
                passed.append(status)
            else:
                assert m.exit_pc == WAIT and m.regs['r0'] == reason and m.get(TRF + 0xC, 4) == mask
                assert m.regs['lr'] == LOAD_BASE + resume
                m.run(resume, WAIT)
                m.put(TRF + 8, 4, mask)
                m.run(resume, end)
                assert m.get(TRF + 0xC, 4) == 0
        passing[name] = passed

    phase = last[1] & 1
    dest = CORE + 0x1020 + 0x80 * phase + 8 * (last[0] & 7)
    # Change the sampled +48 word without changing the 32-byte transfer
    # or its in-memory address. Check +54 separately on the very next round.
    for word in (0, 0xF00D0021):
        m = clone(gates['result'])
        p = m.regs['r6']
        m.put(TRF + 8, 4, 1)
        m.put(TRF + 0x48, 4, word)
        m.put(ME + 0x2C, 4, 0)
        m.put(ENGINE + 0x40, 4, 0x1007)
        m.put(ENGINE + 0x4C, 4, 0x80000000)
        m.put(SDMA + 0xCC, 4, 0x60)
        m.put(dest, 4, 0xDEADBEEF)
        get = m.get

        def read(a, w):
            assert a != ME + 0x2C and not ENGINE <= a < ENGINE + 0x300
            return get(a, w)

        m.get = read
        hits = m.run(0x2C8CD, 0x2CB97, watch={0x2C977, 0x2C9A2, 0x2CC64, 0x2CB95})
        assert [pc for pc, _, _ in hits] == [0x2C977, 0x2C9A2, 0x2CC64, 0x2CB95]
        assert m.get(p + 0x5C, 4) == word and m.get(dest, 4) == 0xDEADBEEF
        assert m.get(SDMA + 0x598, 4) == address and m.get(SDMA + 0x59C, 4) == 0x1000020
        assert m.get(CORE + 0x1942, 2) == n - 1
        m.put(TRF + 0x54, 4, 0x543210FF)
        hits = m.run(0x2CB97, 0x2CC07, watch={0x2C977, 0x2C982, 0x2CC64, 0x2CB0A, 0x2CD84, 0x2CB40, 0x2CB95})
        assert [pc for pc, _, _ in hits] == [
            0x2C977,
            0x2C982,
            0x2CC64,
            0x2CD84 if phase else 0x2CB0A,
            0x2CB40,
        ]
        assert m.get(p + 0x68, 4) == 0x543210FF and m.get(dest, 4) == word
        assert m.get(CORE + 0x1942, 2) == n
        del m.get
    for mode in ('empty', 'other_phase', 'nonzero'):
        m = clone(gates['write'])
        p = m.regs['r6']
        if mode == 'other_phase':
            m.put(p + 0xB, 1, phase ^ 1)
        else:
            m.put(p + 0x60, 4, int(mode == 'nonzero'))
        issued = m.run(0x2CB49, 0x2CBC1, watch={0x2CB95})
        assert len(issued) == int(mode == 'nonzero')
    # Full queue stalls submission. A single outstanding item still
    # holds the final four increments in the exit path.
    m = clone(gates['write'])
    m.put(SDMA + 0xCC, 4, 4 << 5)
    m.run(0x2CB49, 0x2CB7A)
    m.run(0x2CB7A, 0x2CB71)
    m.put(SDMA + 0xCC, 4, 3 << 5)
    m.run(0x2CB71, 0x2CB97)
    assert m.get(SDMA + 0x598, 4) == address
    m = clone(gates['flush'])
    m.put(SDMA + 0xCC, 4, 1 << 5)
    m.run(0x2CC07, 0x2CC0F)
    m.run(0x2CC0F, 0x2CC0C)
    assert m.get(CORE + 0x194A, 2) == n - 4
    m.put(SDMA + 0xCC, 4, 0)
    m.run(0x2CC0C, RETURN)
    assert m.get(CORE + 0x194A, 2) == n
    return dict(
        trf_status_tests=[0, 1, 8, 9],
        accepted=passing,
        trf_48_marker_destination=hex(dest),
        queue_full=4,
        count_before_flush=n - 4,
        count_after_flush=n,
    )


def trial(snapshot, group, *, observe=None, flow=None, written=None, terminal_mbi=None):
    """Replay the row loop, optionally sourcing shared progress and credit from flow(m, start, limit)."""
    m = initialize(snapshot, group)
    n = m.get(WORKER + 2, 2)
    rows = m.get(WORKER, 2)
    last = (n - 1, 2 * group + rows - 1)
    prev = m.get(WORKER + 0x68, 4)
    work = m.get(WORKER + 0x7C, 4)
    assert prev == SHARED + 0x114 + 24 * ((group - 1) & 15)
    assert m.get(WORKER + 0x5C, 4) == 400 and m.get(WORKER + 0x60, 4) == 56
    issued = []
    submitted = []
    retired = []
    before = []
    after = []
    gates = {}
    rounds = 0
    early_fields = []
    watch = {0x2C3E1, 0x2C82C, 0x2CB8D, 0x2CB95, 0x2CA3F, 0x2CC64}
    stops = {
        0x2C34E,
        0x2C395,
        0x2C668,
        0x2C838,
        0x2C8B4,
        0x2C8CD,
        0x2CA41,
        0x2CB49,
        0x2CB97,
        0x2CC07,
        WAIT,
        RETURN,
    }

    def coord(p):
        return m.get(p, 2), m.get(p + 2, 2)

    # Audit the full scalar worker separately from any external flow
    # simulation. A device may still enforce dependencies outside the loop.
    if flow is None:
        get = m.get

        def guarded_read(a, w):
            assert a != ME + 0x2C and not ENGINE <= a < ENGINE + 0x300
            return get(a, w)

        m.get = guarded_read
    pc = 0x2C434
    for _ in range(12 * n * rows):
        hits = m.run(pc, stops - {pc}, watch=watch)
        for site, _, r in hits:
            if site == 0x2C3E1:
                assert r['r7'] == SDMA + 0x580 and r['r6'] == 0x1000020
                before.append(r['r1'])
            elif site == 0x2C82C:
                # The local +9 write precedes even the nonzero TRF command
                # for this coordinate. It cannot mark its completed output.
                xy, _, item = issued[-1]
                assert item == r['r12'] and coord(item) == xy
                assert len(submitted) == len(issued) - 1
                assert r['r3'] == (xy[0] & 31) * 56
                early_fields.append(xy)
            elif site == 0x2CB8D:
                ix = len(after)
                expected = (ix, last[1])
                assert issued[rounds - 3][0] == expected
                assert coord(r['r6']) == expected and m.get(r['r6'] + 0x5C, 4) == marker(expected)
                assert ix < len(before) and r['r1'] == before[ix] == work + (16 + ix) * 400 + 56
                after.append(r['r1'])
            elif site == 0x2CB95:
                assert r['r2'] == SDMA + 0x598 and r['r4'] == 0x1000020
            elif site in (0x2CA3F, 0x2CC64):
                assert r['r1' if site == 0x2CA3F else 'r2'] == TRF
                submitted.append(r['r4'])
        pc = m.exit_pc
        if pc == RETURN:
            break
        if pc == WAIT:
            raise ValueError(f'Unexpected wait {m.regs["r0"]:#x} at {m.regs["lr"] - LOAD_BASE:#x}')
        if pc in (0x2C838, 0x2C8B4):
            # LevelMachine lacks sextb. Preserve all other register state.
            reg = 'r4' if pc == 0x2C838 else 'r3'
            assert m.decode(pc)[1].split() == ['sextb', reg]
            x = m.regs[reg] & 255
            m.regs[reg] = x if x < 128 else x | 0xFFFFFF00
            pc += 2
        elif pc == 0x2C34E:
            # Supply progress in batches up to the last ordinary value.
            assert m.regs['r11'] == prev
            threshold = m.regs['r12'] + m.regs['r3']
            assert threshold == (16 + min(n, len(before) + 4)) * 400
            if flow is None:
                m.put(prev, 4, threshold)
            else:
                flow(m, len(before), threshold)
        elif pc == 0x2C395:
            if flow is None:
                m.put(CORE + 0x193C, 4, m.get(WORKER + 0x28, 4))
        elif pc == 0x2C668:
            p = m.regs['r12']
            xy = coord(p)
            if terminal_mbi and xy[0] == n - 1:
                m.put(TRF + 0x6C, 4, terminal_mbi[xy[1] & 1])
            cmd = m.get(p + 0x60, 4)
            assert rounds == len(issued) and cmd & 0x80000000
            issued.append((xy, cmd, p))
            # Model ongoing consumption of both side queues and the
            # per-slot notifications. These are not observations of DMA.
            for i in (0, 1):
                m.put(CORE + 0x2D4 + 8 * i, 4, m.get(0x42B50 + 8 * i, 4))
            m.put(CORE + 0x194C + m.get(p + 0x78, 4), 1, 0)
            if xy == last:
                gates['input'] = detached(m)
        elif pc == 0x2C8CD:
            r6 = m.regs['r6']
            valid = m.get(r6 + 0x60, 4)
            if valid:
                xy, cmd, p = issued[rounds - 2]
                assert p == r6 and cmd == valid and coord(p) == xy
                m.put(TRF + 0x48, 4, marker(xy))
                if xy == last:
                    gates['result'] = detached(m)
            else:
                m.put(TRF + 0x48, 4, 0)
            m.put(TRF + 0x54, 4, 0x54000000 + rounds)
            m.put(ME + 0x28, 4, 0x3AA)
            rounds += 1
        elif pc == 0x2CA41:
            p = m.regs['r7']
            assert len(submitted) == rounds
            if m.get(p + 0x60, 4):
                xy, cmd, old = issued[rounds - 4]
                assert p == old and coord(p) == xy and m.get(p + 0x60, 4) == cmd
                assert m.get(p + 0x68, 4) == 0x54000000 + rounds - 1
                assert m.get(p + 0x6C, 4) == 0x3AA and m.get(p + 0x5C, 4) == marker(xy)
                retired.append(xy)
        elif pc == 0x2CB49:
            if rounds >= 4:
                x, y = retired[-1]
                dest = CORE + 0x1020 + 0x80 * (y - 2 * group) + 8 * (x & 7)
                assert m.get(dest, 4) == marker((x, y))
                assert m.get(m.regs['r7'] + 0x60, 4) == 0
            p = m.regs['r6']
            if m.get(p + 0x60, 4) and coord(p) == last:
                assert len(after) == n - 1
                gates['write'] = detached(m)
        elif pc == 0x2CB97 and len(after) == n:
            if observe is not None:
                observe('last32', detached(m))
        elif pc == 0x2CC07:
            gates['flush'] = detached(m)
            if observe is not None:
                observe('flush', detached(m))
    if flow is None:
        del m.get
    assert pc == RETURN and len(issued) == len(retired) == n * rows
    assert retired == [e[0] for e in issued]
    assert set(retired) == {(x, y) for x in range(n) for y in range(group * 2, last[1] + 1)}
    assert submitted == [e[1] for e in issued] + [0, 0, 0]
    assert early_fields == retired
    if written is not None:
        written.extend(after)
    assert retired[-1] == last and before == after and len(before) == n
    assert set(gates) == {'input', 'result', 'write', 'flush'}
    assert m.get(CORE + 0x194A, 2) == n
    if observe is not None:
        observe('return', detached(m))
    control = [m.get(TRF + i, 4) for i in (0, 4, 0x5C)]
    assert control == [0x32020038, 0x53100001, 0x4422]
    return dict(
        group=group,
        previous=hex(prev),
        last=last,
        command=hex(issued[-1][1]),
        address=hex(before[-1]),
        prefetch_count=len(before),
        write_count=len(after),
        trf_commands=len(issued),
        local_byte_9_writes_before_command=len(early_fields),
        trf_trailing_zeroes=rounds - len(issued),
        checks=controls(gates, last, n, before[-1]),
        control=[hex(v) for v in control],
    )


def compare(m, info, height, job):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    last = (height - 1) // 32
    results = []
    for group in (last - 1, last):
        q = queues(*saved[group], group)[0]
        n = q.get(CORE + 0x1940, 2)
        counts = {}

        def capture(stage, x):
            counts[stage] = [x.get(CORE + i, 2) for i in (0x1940, 0x1942, 0x194A)]

        buf = trial(q, group, observe=capture)
        assert counts == {
            'last32': [n, n - 1, n - 5],
            'flush': [n, n, n - 4],
            'return': [n, n, n],
        }
        results.append(dict(buf, source_vpu=hex(q.get(ENGINE + 0xDC, 4)), counts_1940_1942_194a=counts))
    assert results[0]['address'] == results[1]['address']
    assert results[0]['source_vpu'] != results[1]['source_vpu']
    return dict(
        groups=results, row_worker_me_status_or_vdma_reads=0, lower_bounds_ms=dict(last_row=None, all_yc=None)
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
            cases[mode] = compare(m, info, host.height, job)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
