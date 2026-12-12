"""Replay independent AVC ME and OUTPUT threads across the last four source groups.

The work assignment, mailbox availability, response samples, queue timing, row
records and thread order are controls. No hardware concurrency or elapsed time.
"""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_src_queue import columns, restore_caller, drain_worker, ME, diagnostic, REF
from replay_avc_src_join import (
    CORE,
    SHARED,
    STACK,
    CONTEXT as C,
    TAIL,
    DONE,
    CREDIT,
    READY,
    RAW,
    WORKER,
    ENTRY_SIZE,
    read_bytes,
    make_worker,
    run_worker,
    drain_credit,
    source_credit,
)
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_yc_group import ENGINE, QUEUE_STATE, setup, arm_packets
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options
from replay_avc_src_wait import RECORD, BUCKET, CLOCK, reason_name
from replay_avc_input_release import consume, packets_from
from replay_avc_read_receipt import receiver_for_worker
from replay_avc_receipt_gates import arm_pair
from replay_avc_progress import ME as COUNT, ROW, FLUSH, E4, FC, SDMA, P, service, finish
from replay_avc_sdma_sources import row
from replay_avc_stripe_ready import output_setup

MAILBOX = CORE + 0xCAC
DISPATCH = CORE + 0x1F4
QUEUE = CORE + 0x7B4


def take_drain(m, saved):
    # Restore lane 3's dispatcher history after 87. The other lanes have
    # since taken 88..90. Both local mailbox consumers have accepted 87.
    assert m.get(C + 9, 1) == 1 and m.get(C + 10, 1) == 0
    for off, w in ((6, 2), (8, 1), (10, 1)):
        m.put(QUEUE + off, w, m.get(QUEUE_STATE + off, w))
    assert m.get(QUEUE + 6, 2) == 87 and m.get(QUEUE + 8, 1) == 4
    m.put(SHARED + 0x10A, 2, saved[90][0].get(SHARED + 0x10A, 2))
    assert m.get(SHARED + 0x10A, 2) == 91
    m.put(TAIL, 4, 6)
    m.put(DISPATCH, 2, 1)
    m.put(DONE, 2, 0)
    m.put(0xFF02B000, 4, 3)
    for off in (0x2E4, 0x2E8):
        m.put(CORE + off, 4, m.get(CORE + 0x2E0, 4))
    pc = 0x2BCC7
    marked = []
    controls = {0x11CE1, 0x11D1A, 0x11D2A, 0x29220, 0x2930F, 0x29358}
    for _ in range(16):
        h = m.run(
            pc,
            controls | {0x290F0, 0x2BCC2, 0x9856},
            watch={0x29344, 0x2B2C4, 0x2B40E, 0x29A3B, 0x2B955, 0x985F},
        )
        marked.extend(a for a, _, _ in h)
        pc = m.exit_pc
        if pc not in controls:
            break
        length, asm = m.decode(pc)
        if pc == 0x11CE1:
            assert asm.startswith('mfcr')
            m.regs['r11'] = 0
        elif pc == 0x11D1A:
            assert asm.startswith('clri')
            m.regs['r3'] = 0
        elif pc == 0x29220:
            assert asm.split() == ['sexth', 'r4']
            v = m.regs['r4'] & 65535
            m.regs['r4'] = v if v < 32768 else v | 0xFFFF0000
        else:
            assert asm.startswith(('mtcr', 'seti'))
        pc += length
    assert pc == 0x2BCC2 and marked == [0x29344, 0x2B2C4, 0x2B40E]
    assert m.get(C + 9, 1) == 0 and m.get(C + 10, 1) == 1 and m.get(C + 0x74, 4) == 91
    assert m.get(DISPATCH, 2) == 2 and m.get(SHARED + 0x10A, 2) == 92
    assert m.get(QUEUE + 6, 2) == 91 and m.get(QUEUE, 4) == 0
    pic = read_bytes(m, MAILBOX, ENTRY_SIZE)
    ref = read_bytes(saved[91][1], MAILBOX, ENTRY_SIZE)
    # The continuation flag and the controlled timestamp are allowed to differ.
    assert pic[0] == 5 and ref[0] == 4
    assert pic[1:0x1EC] == ref[1:0x1EC] and pic[0x1F0:] == ref[0x1F0:]
    return pic


def at_end(m, values):
    ptr = m.get(C + 0xF4, 4)
    assert ptr == 0xFF000204 and values[-2:] == [103600, 0xFFFFFFFF]
    assert m.get(COUNT, 2) == 243
    # Keep OUTPUT's adjacent progress complete while only the ME side is low.
    m.put(ptr, 4, 0xFFFFFFFF)
    m.put(ptr + 4, 4, values[-2])
    m.run(0x2BCC2, 0x290F0, budget=36000)
    assert m.regs['r1'] == 0x1F40C and m.regs['r9'] == ptr
    target = m.get(C + 0xA0, 4)
    partial = m.get(COUNT, 2) - 243
    assert (target, partial) == (104000, 48)
    diagnostic(m, 0xC, 0x2AFAA)
    for val in (target - 1, target):
        x = clone(m)
        x.put(ptr + 4, 4, val)
        x.run(0x2AFAA, 0x290F0, budget=36000)
        assert x.regs['r1'] == (0x1F40C if val < target else 0x6418)
    m.put(ptr, 4, 0)
    m.put(ptr + 4, 4, values[-1])
    m.run(0x2AFAA, 0x290F0, budget=36000)
    assert m.regs['r1'] == 0x6418 and m.get(COUNT, 2) == 486
    diagnostic(m, 0x18, 0x2B28A)
    return dict(
        me_previous=hex(ptr + 4),
        blocked=values[-2],
        completed_at_block=partial,
        threshold=target,
        observed_pass=hex(values[-1]),
        local_counts=[m.get(DONE, 2), m.get(DISPATCH, 2)],
    )


def publish(base, g, pic):
    # Carry this core's computed ME count to the row and OUTPUT fragments.
    m = clone(base)
    n = m.get(C + 0x4A, 2)
    row(m, g, False)
    m.put(SDMA + 0xCC, 4, 0)
    m.run(0x2CC0C, 0x2CC27)
    assert [m.get(a, 2) for a in (COUNT, ROW, FLUSH)] == [n] * 3
    x, _ = output_setup(m.program, m.decode, pic, 0x60000000)
    x.regs.update(r11=P, sp=STACK)
    x.run(0x387F3, 0x388E3)
    ptr = x.get(P + 0xE8, 4)
    assert ptr == 0xFF000114 + 24 * (g & 15)
    for a in (COUNT, ROW, FLUSH):
        x.put(a, 2, m.get(a, 2))
    for a in (E4, FC, ME + 0x2C):
        x.put(a, 4, 0)
    writes = []
    put = x.put

    def write(a, w, v):
        put(a, w, v)
        if a == ptr:
            writes.append(v)

    x.put = write
    for _ in range(n):
        service(x, True)
    service(x, False)
    finish(x, False)
    del x.put
    assert writes[-3:] == [(15 + n) * 400, (16 + n) * 400, 0xFFFFFFFF]
    return writes[-3:]


def pause_idle(m):
    assert m.exit_pc == 0x985F and m.get(ME + 0x2C, 4) == 0
    m.put(REF, 4, 0)
    m.put(CLOCK, 4, 0x654321)
    m.put(BUCKET + 4 * 0x14, 4, 0)
    m.run(0x985F, 0x28D07)
    assert m.regs['r1'] == 0x14
    m.regs['r3'] = 123
    m.run(0x28D0A, 0x28D42)
    assert m.get(RECORD + 8, 1) == 0x14 and m.get(ME + 0x30, 4) == 4
    assert m.decode(0x28D45)[1] == 'wait'


def resume(m):
    # Model a wakeup and a device which now reports idle.
    m.put(ME + 0x2C, 4, 4)
    m.put(REF, 4, 1)
    m.put(ENGINE + 0xC, 4, 0)
    assert m.exit_pc == 0x28D42
    m.run(0x28D47, 0x28D50)
    m.regs['r2'] = 176
    h = m.run(0x28D53, 0x9807, watch={0x9881, 0x988E})
    assert [pc for pc, _, _ in h] == [0x9881, 0x988E]
    assert m.get(RECORD + 8, 1) == m.get(ME + 0x30, 4) == 0


def checks(m, held, words):
    # Only the terminal OUTPUT task, then the worker receipt on the master.
    data = None
    seen = []
    for mask in range(1 << len(held)):
        threads = [clone(x) for x in held]
        w = clone(m)
        # Same shared RAM at this scheduling boundary, separate stacks,
        # device registers and per-core RAM. Pin every nonselected thread.
        for i, x in enumerate(threads):
            if not mask & (1 << i):
                continue
            for a in range(SHARED, SHARED + 0x1000):
                x.memory[a] = w.memory[a]
            writes = []
            put = x.put

            def store(a, size, v):
                if SHARED <= a < SHARED + 0x3000:
                    writes.append(a)
                put(a, size, v)

            x.put = store
            resume(x)
            del x.put
            assert not writes
        # For 91, the terminal worker's local ME has yet to reach ME_IDLE.
        lane = threads[-1] if len(held) == 4 else None
        if lane:
            w.put(ME + 0x2C, 4, lane.get(ME + 0x2C, 4))
            w.put(RECORD + 8, 1, lane.get(RECORD + 8, 1))
        reads = []

        def observe(x):
            get = x.get

            def read(a, size):
                if ME <= a < ME + 0x100 or RECORD <= a < RECORD + 12:
                    reads.append(hex(a))
                return get(a, size)

            x.get = read

        observe(w)
        info = run_worker(w, w.get(WORKER + 0x5C, 2), 1, 0, retain_state=True, pause_before_tail=True)
        del w.get
        assert w.exit_pc == 0x37D1A and info['completion_published']
        assert w.get(READY, 1) == 2 and w.get(RAW + 8, 4) & 15 == 15
        host = receiver_for_worker(w.program, w.decode, words, w)
        # Transfer only the report, as in receiver_for_worker. Check that
        # the resumed ME worker has not published separate shared state.
        host.put(ME + 0x2C, 4, threads[0].get(ME + 0x2C, 4))
        host.put(RECORD + 8, 1, threads[0].get(RECORD + 8, 1))
        observe(host)
        matched = consume(host)
        returned, notice = packets_from(host, [0, 0])
        assert matched == [0] and returned == [0x480BB9, *words[0]] and notice == [0x7D5]
        assert not reads
        if not mask:
            data = returned
            first = w
        assert returned == data
        seen.append(hex(mask))
    return first, data, seen


def trial(m, info, height, job, words):
    last = (height - 1) // 32
    saved = {}
    trace = experiment(m, info, height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    lanes = {}
    pics = {}
    end = max(saved)
    for g in sorted(trace['last_source_per_lane']):
        stages = {}
        columns(
            *saved[g],
            g,
            3840 if height == 2160 else 3882,
            height,
            observe=lambda stage, cur: stages.update({stage: clone(cur)}),
        )
        x = restore_caller(stages['tail'])
        lanes[g % 4] = x
        pics[g] = read_bytes(x, MAILBOX, ENTRY_SIZE)
        if g == 87:
            pics[91] = take_drain(x, saved)
            continue
        x.put(DISPATCH, 2, 1)
        x.put(DONE, 2, 0)
        rec = drain_worker(x, g)
        assert x.exit_pc == 0x985F
        if g == last:
            progress = publish(x, g, pics[g])
            actual = rec['writes']
        pause_idle(x)
    held = [lanes[i] for i in range(4 if last == 67 else 3)]
    prior = None
    records = []
    drain = None
    for g in sorted(pics):
        lane = g % 4
        me = lanes[lane]
        w = make_worker(m.program, m.decode, pics[g], mailbox_slot=0)
        w.put(0xFF02B000, 4, lane)
        w.put(CREDIT, 1, me.get(DONE, 2))
        w.put(DONE, 2, me.get(DONE, 2))
        w.put(DISPATCH, 2, me.get(DISPATCH, 2))
        w.put(ME + 0x2C, 4, me.get(ME + 0x2C, 4))
        if prior is None:
            w.put(TAIL, 4, (g - 1) & 15)
            w.put(STACK, 4, 0)
            w.regs.update(sp=STACK, r6=WORKER)
            w.run(0x37D53, 0x37D7D)
        else:
            for a in range(SHARED, SHARED + 0x1000):
                w.memory[a] = prior.memory[a]
        assert w.get(TAIL, 1) == (g - 1) & 15 and w.get(READY, 1) == 0
        if g == 91:
            drain = at_end(me, actual)
            drain['row'] = drain_credit(w, progress[:2])
            assert me.get(DISPATCH, 2) == 2 and me.get(DONE, 2) == 1
        else:
            source_credit(w, g)
        held_output = clone(w)
        blocked = run_worker(held_output, g, 0, 0, retain_state=True)
        assert not blocked['tail_written'] and not held_output.get(READY, 1)
        if g == end:
            w, data, masks = checks(w, held, words)
            assert me.get(DISPATCH, 2) == me.get(DONE, 2) + 1
            pending = [x.get(RECORD + 8, 1) for x in held]
            assert pending == [0x14] * len(held)
            assert w.get(TAIL, 1) == (g - 1) & 15
            if g == 91:
                # Recheck the very same suspended thread before final local credit.
                me.run(0x2B28A, 0x290F0)
                assert me.regs['r1'] == 0x6418
                diagnostic(me, 0x18, 0x2B28A)
            w.run(0x37D1A, 0x37D22)
        else:
            state = run_worker(w, g, 1, 0, retain_state=True)
            assert not state['completion_published'] and state['tail_written']
        assert w.get(DONE, 2) == me.get(DONE, 2) + 1
        me.put(DONE, 2, w.get(DONE, 2))
        records.append(dict(group=g, lane=lane, mask=hex(w.get(RAW + 8, 4) & 15), done=w.get(DONE, 2)))
        prior = w
    if end == 91:
        me = lanes[3]
        me.run(0x2B28A, 0x2B297)
        assert me.regs['r4'] == 0 and me.decode(0x2B297)[1].startswith('mtcr')
        h = me.run(0x2B29A, 0x985F, watch={0x2BCC7, 0x293D1, 0x985B})
        assert [pc for pc, _, _ in h] == [0x2BCC7, 0x293D1, 0x985B]
        pause_idle(me)
        resume(me)
    for x in held:
        resume(x)
    return data, dict(
        source_tail=last,
        terminal=end,
        groups=records,
        me_writes=actual,
        output_tail=progress,
        drain=drain,
        wait_names=[reason_name(m, r) for r in (0xC, 0x14, 0x18)],
        idle_pass_masks_returning_A=masks,
        blocked_at_report=len(held),
        local_end_frame_wait_at_report=end == 91,
        input_header=hex(data[0]),
        notice='0x7d5',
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
            words = [list(struct.unpack('<18I', packet)) for packet in packets[:2]]
            data, cases[mode] = trial(m, info, host.height, job, words)
            cases[mode]['separate_ARM_control'] = arm_pair(segments, profile, mode.startswith('A1_'), data)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
