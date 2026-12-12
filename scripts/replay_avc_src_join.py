"""Compare ME polling bits and trace the AVC output join across the last four source lanes.

Status, admission, counters, task scheduling and auxiliary returns are controls.
The replay neither transfers YC pixels nor models the ordering of bus responses.
"""

import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_live_stripe_tail import PRIVATE, WORKER, ENTRY_SIZE, make_worker, run_worker
from replay_avc_row_dma import row_case
from replay_avc_read_receipt import dispatch_receipt
from replay_avc_sps_slot import read_bytes
from replay_avc_src_reissue import arm_job, clone, experiment, prepare, run, signed_byte
from replay_avc_yc_group import CONTEXT, CORE, ENGINE, SHARED, STACK, arm_packets, configure_source, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

RAW = SHARED + 0xA4C
TAIL = SHARED + 0x110
CREDIT = CORE + 0x2C0
DONE = CORE + 0x1F6
READY = SHARED + 0xA40


def direct(snapshot, info, group, ref, aux):
    m = clone(snapshot)
    pic = m.get(CONTEXT + 0x1A8, 4)
    assert m.get(pic + 0x258, 1) == 0
    m.put(pic + 0x258, 1, ref)
    saved = m.regs.copy()
    m.put(0x4BB78, 4, 0x68000000)
    m.put(0x4BB7C, 4, aux)
    m.put(STACK + 12, 4, 0)
    m.regs.update(sp=STACK, r13=0)
    m.run(0x119B8, 0x119E6)
    assert m.get(SHARED + 0x298, 4) == aux
    m.regs = saved
    configure_source(m, m.decode, info)
    m.put(ENGINE + 0x74, 4, 0xDEADBEEF)
    cmd = prepare(m, group)
    addr, lines, ctrl = cmd['source']
    extra = m.get(ENGINE + 0x74, 4)
    assert ctrl == ('0x1007' if ref == 0 else '0x1003')
    expected = aux + group * ((m.get(CONTEXT + 0x50, 2) + 3) & ~3) * 32
    assert extra == (expected if ref == 0 else 0xDEADBEEF)
    return m, dict(
        ref=ref,
        aux_base=hex(aux),
        reg_74=hex(extra) if ref == 0 else None,
        source=addr,
        rows=lines,
        control=ctrl,
    )


def gates(base, ref):
    rows = []
    for status in range(0x1000, 0x1008):
        m = clone(base)
        m.regs.update(r13=CONTEXT, r0=m.get(CONTEXT + 0x1A8, 4), sp=STACK)
        m.put(CONTEXT + 0x100, 2, 1)
        m.put(ENGINE + 0x40, 4, status)
        # Independently force an exit without an earlier prefetch attempt.
        exit_only = clone(m)
        exit_path = run(exit_only, 0x2BC51, {0x290F0, 0x2BCC7})
        assert ('0x2bc67' in exit_path) == (ref == 0)
        assert (exit_only.exit_pc == 0x290F0) == (ref == 0 and bool(status & 4))
        path = run(m, 0x2BB74, 0x2B8F0)
        candidate = '0x2bb9a' in path
        assert candidate == (not status & (4 if ref == 0 else 1))
        assert ('0x2bb91' if ref == 0 else '0x2bdbc') in path
        path += run(m, 0x2BC51, {0x290F0, 0x2BCC7})
        waited = m.exit_pc == 0x290F0
        assert waited == (ref == 0 and bool(status & 4))
        assert '0x29c46' not in path
        rows.append(
            dict(
                read=hex(status),
                in_loop_attempt=candidate,
                exit_wait=waited,
                direct_exit_poll='0x2bc67' in exit_path,
            )
        )
    return rows


def matrix(snapshot, info, group):
    cases = []
    for ref in (0, 255):
        for aux in (0x60000000, 0x61000000):
            m, record = direct(snapshot, info, group, ref, aux)
            cases.append(record)
        cases[-1]['polls'] = gates(m, ref)
    assert len({(c['source'], c['rows']) for c in cases}) == 1
    assert int(cases[1]['reg_74'], 16) - int(cases[0]['reg_74'], 16) == 0x1000000
    return cases


def progress(m):
    # Start with a zero local counter origin. Advance to the last two columns
    # through the original shared progress writer, then finish the stripe.
    m.regs.update(r11=PRIVATE, sp=STACK)
    m.run(0x387F3, 0x388AA)
    ptr = m.get(PRIVATE + 0xE8, 4)
    cols = m.get(PRIVATE + 0x184, 2)
    step = m.get(PRIVATE + 0xB0, 2)
    assert cols == 243 and step == 400 and ptr == SHARED + 0x114 + 24 * 10
    samples = []
    for n in (cols - 1, cols):
        m.put(STACK, 4, n)
        m.put(PRIVATE + 0xDC, 2, n)
        m.regs.update(r12=PRIVATE, sp=STACK)
        m.run(0x37920, 0x3795C)
        samples.append(m.get(ptr, 4))
        assert samples[-1] == (16 + n) * step
    m.put(PRIVATE + 0x104, 2, cols)
    m.regs.update(r0=PRIVATE, sp=STACK)
    m.run(0x379D2, 0x37A1E)
    assert m.get(ptr, 4) == 0xFFFFFFFF
    return samples


def begin_row(m, g):
    ctx = LOAD_BASE + 0x41E74
    for i in range(ctx - 0x400, ctx + 0x200):
        m.put(i, 1, 0)
    m.put(ctx + 0x74, 4, CORE + 0x550)
    m.put(ctx + 0x70, 4, ctx + 0x100)
    m.regs.update(r0=0, r11=CORE + 0x550, r13=ctx, sp=STACK)
    m.run(0x2D2E6, 0x2D30A)
    m.run(0x2D32A, 0x2D351)
    assert m.get(ctx + 0x78, 4) == g
    m.regs.update(r5=CORE, r13=ctx, sp=STACK)


def drain_credit(m, samples):
    # Use the real group 91 mailbox in the row worker. Leave +0x2CF79 out
    # of this path: the coordinates take +0x3023A, the no-source branch.
    begin_row(m, 91)
    m.run(0x2D512, 0x301BD)
    ptr = m.regs['r9']
    assert ptr == SHARED + 0x114 + 24 * 10 and m.regs['r13'] == 6800
    m.put(ptr, 4, samples[0])
    for i in range(242):
        m.run(0x301BD, 0x301EC)
        assert m.regs['r2'] == 0 and m.decode(0x301EC)[1].startswith('mtcr')
        m.put(CORE + 0x194C + 2 * (i % 8), 1, 0)
        m.run(0x301EF, 0x301BD)
    for value, expected in ((103599, 0x2C2C0), (0xFFFFFFFF, 0x301EC)):
        check = clone(m)
        check.put(ptr, 4, value)
        check.run(0x301BD, {0x2C2C0, 0x301EC})
        assert check.exit_pc == expected
    m.run(0x301BD, 0x2C2C0)
    threshold = m.regs['r13']
    assert threshold == samples[1] and m.regs['r0'] == 0xFA0D
    assert m.get(CREDIT, 1) == m.get(DONE, 2)
    m.put(ptr, 4, samples[1])
    m.run(0x301BD, 0x301EC)
    m.put(CORE + 0x194C + 2 * (242 % 8), 1, 0)
    m.run(0x301EF, 0x2D626)
    assert m.get(CREDIT, 1) == m.get(DONE, 2) + 1
    return dict(
        previous_word=hex(ptr),
        blocked_at=[samples[0], 103599],
        sentinel_passes=True,
        passed_at=threshold,
        credit=m.get(CREDIT, 1),
    )


def source_credit(m, g):
    # Use mailbox bytes from the corresponding ME group, re-create the row
    # context and take the source branch. Only the last source group uses
    # the final intermediate row publisher. Earlier returns are controls.
    begin_row(m, g)
    m.run(0x2D512, 0x2CF79)
    assert m.regs['r1'] == 2 * g
    fail = clone(m)
    fail.regs['r0'] = 4
    fail.run(0x2D642, 0x2C2C0)
    assert fail.get(CREDIT, 1) == fail.get(DONE, 2)
    pic = CORE + 0x550
    table = m.get(pic + 0x1C8, 4)
    height = m.get(pic + 0x12, 2)
    record = None
    if g == (height - 1) // 2:
        record = row_case(
            m.program, m.decode, table, height, height - 1, (height - 1) % 2, 'ready', finish=True
        )
        assert record['return_code'] == 0
    m.regs['r0'] = record['return_code'] if record else 0
    m.run(0x2D642, 0x2D626)
    assert m.get(CREDIT, 1) == m.get(DONE, 2) + 1
    return record


def stall(base, reason):
    m = clone(base)
    if reason == 'credit':
        m.put(CREDIT, 1, m.get(DONE, 2))
    else:
        m.put(TAIL, 1, (m.get(TAIL, 1) - 1) & 15)
    m.put(ENGINE + 0x1C0, 4, 1)
    m.regs.update(r0=WORKER, sp=STACK)
    m.run(0x37B0C, 0x37B34)
    signed_byte(m, 0x37B34)
    m.run(0x37B36, 0x37A24)
    assert m.get(READY, 1) == 0
    code = m.regs['r0']
    assert code == (0x3E815 if reason == 'credit' else 0x6406)
    return hex(code)


def join(program, decode, saved, words):
    last = max(saved)
    prior = None
    counts = [0] * 4
    rows = []
    drain = samples = final_record = None
    for g, (_, after) in saved.items():
        lane = g % 4
        pic = read_bytes(after, CORE + 0xCAC, ENTRY_SIZE)
        m = make_worker(program, decode, pic, mailbox_slot=0)
        assert m.get(WORKER + 0x5C, 2) == g and pic[1] == (g & 15)
        m.put(0xFF02B000, 4, lane)
        m.put(CREDIT, 1, counts[lane])
        m.put(DONE, 2, counts[lane])
        m.put(CORE + 0x1F4, 2, counts[lane] + 1)
        if prior is None:
            # Prefix already complete. Normalize local counts and clear the
            # participation mask so the contribution of each lane is visible.
            m.put(TAIL, 4, (g - 1) & 15)
            m.put(STACK, 4, 0)
            m.regs.update(sp=STACK, r6=WORKER)
            m.run(0x37D53, 0x37D7D)
        else:
            for address in range(SHARED, SHARED + 0x1000):
                m.memory[address] = prior.memory[address]
        assert m.get(TAIL, 1) == (g - 1) & 15
        if g == 91:
            assert samples is not None
            drain = drain_credit(m, samples)
        else:
            record = source_credit(m, g)
            if record:
                final_record = record
        if g == 90:
            samples = progress(m)
        stalls = {reason: stall(m, reason) for reason in ('credit', 'tail')}
        blocked = clone(m)
        assert not run_worker(blocked, g, 0, 0, retain_state=True)['tail_written']
        assert blocked.get(READY, 1) == 0 and blocked.get(DONE, 2) == counts[lane]
        terminal = g == last
        m.put(ENGINE + 0x40, 4, 0x1007)
        if terminal:
            # With the same predecessor but the low mask cleared, is there
            # a separate comparison against all four core bits?
            single = clone(m)
            single.put(RAW + 8, 4, 0)
            run_worker(single, g, 1, 0, retain_state=True)
            assert single.get(RAW + 8, 4) & 15 == 1 << lane and single.get(READY, 1) == 2
            if words:
                assert dispatch_receipt(program, decode, words, single)
            # Compare an exit carrying only the previous low nibble. This is
            # an identity test, not a claim that the scheduler permits stale data.
            alias = clone(m)
            alias.put(TAIL, 4, 0x1234FE00 | ((g - 1) & 15))
            run_worker(alias, g, 1, 0, retain_state=True)
            assert alias.get(READY, 1) == 2
        polls = []
        get = m.get

        def watch(addr, width):
            if ENGINE <= addr < ENGINE + 0x400:
                polls.append(hex(addr))
            return get(addr, width)

        m.get = watch
        result = run_worker(m, g, 1, 0, retain_state=True, pause_before_tail=terminal)
        del m.get
        assert polls == ['0xff0221c0', '0xff0221a8']
        assert result['completion_published'] == terminal
        assert m.get(READY, 1) == (2 if terminal else 0)
        if terminal:
            assert m.get(TAIL, 1) == (g - 1) & 15 and m.get(DONE, 2) == counts[lane]
            assert m.get(RAW + 8, 4) & 15 == 15
            if words:
                assert dispatch_receipt(program, decode, words, m)
            if g == 91:
                # The ME drain waits for local counts, which still differ
                # even after the master can consume the report.
                wait = clone(m)
                wait.regs.update(r11=CORE, r13=CONTEXT, sp=STACK)
                wait.put(CONTEXT + 0x1AC, 4, 0)
                wait.run(0x2B26D, 0x290F0)
                assert wait.regs['r1'] == 0x6418
            m.run(0x37D1A, 0x37D22)
            if g == 91:
                wait.put(DONE, 2, m.get(DONE, 2))
                wait.run(0x2B28A, 0x2B295)
                drain['local_wait_at_report'] = '0x6418'
        counts[lane] += 1
        assert m.get(DONE, 2) == counts[lane] and m.get(TAIL, 1) == g & 15
        rows.append(
            dict(
                group=g,
                lane=lane,
                wait_codes=stalls,
                core_mask=hex(m.get(RAW + 8, 4) & 15),
                output_reads=polls,
                tail=hex(m.get(TAIL, 4)),
                local_done=counts[lane],
                report=terminal,
            )
        )
        prior = m
    assert final_record is not None
    return dict(
        groups=rows,
        final_record=final_record,
        drain=drain,
        report_with_mask_reset=hex(single.get(RAW + 8, 4) & 15),
        receipt_checked=bool(words),
        changed_prior_picid_refy_accepted=alias.get(READY, 1) == 2,
    )


def trial(m, info, height, job, words=None):
    saved = {}
    experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    last = (height - 1) // 32
    bits = matrix(saved[last][0], info, last)
    return dict(
        group=last,
        controls=bits,
        output=join(m.program, m.decode, saved, words),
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
            words = [list(struct.unpack('<18I', packet)) for packet in packets[:2]]
            cases[mode] = trial(m, info, host.height, job, words)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
