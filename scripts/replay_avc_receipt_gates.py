"""Test AVC input-return gates, queue pressure, stopped flush and ARM receipt identity.

All peripheral inputs and queue schedules are controlled. The native scalar
path does not model outstanding source transactions or MTCR hardware effects.
"""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

import unicorn
from rasc_frame_validation import LOAD_BASE
from replay_avc_input_release import (
    FRAME,
    GLOBAL,
    INPUT_REPLY,
    NOTICE,
    packets_from,
    run_receiver,
    shared_receiver,
)
from replay_avc_live_stripe_tail import WORKER, capture_tickets, make_worker, run_worker
from replay_avc_pipe_end_event import probe
from replay_avc_read_receipt import dispatch_receipt, receiver_for_worker
from replay_avc_yc_group import CORE, ENGINE, SHARED, STACK
from replay_avc_yc_reuse_start import Consumer, next_generation, setup as prepare_reuse
from replay_encoder_completion import Completion, INPUT_FIFO, JOB, STATUS_FIFO
from replay_encoder_packets import WRITE_IDX
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

TRACE = {0x7086, 0x709F, 0x4086, 0x4034, 0xAC5E, 0xAC95, 0xACB2, 0x70A8, 0x441C, 0x4474, 0x437F}


def master_controls(program, decode, words, worker):
    inactive = receiver_for_worker(program, decode, words, worker)
    inactive.put(FRAME, 4, 0)
    assert not run_receiver(inactive, 0x6F60, 0x7107, {0x7086})
    assert packets_from(inactive, [0, 0]) == [[], []]
    locked = receiver_for_worker(program, decode, words, worker)
    locked.put(SHARED + 0x24, 4, 1)
    run_receiver(locked, 0x6F60, 0x7086, TRACE)
    run_receiver(locked, 0x7086, 0xB236, TRACE)
    assert locked.regs['r12'] == SHARED + 0x24
    locked.run(0xB236, 0xB234)
    assert packets_from(locked, [0, 0]) == [[], []]
    locked.put(SHARED + 0x24, 4, 0)
    run_receiver(locked, 0xB234, 0x7107, TRACE)
    assert packets_from(locked, [0, 0]) == [[0x480BB9, *words[0]], [0x7D5]]
    return dict(frame_flag_clear='skipped', shared_lock_held='wait', after_unlock='sent')


def normal_sender(program, decode, words, worker, sidecar=False):
    m = receiver_for_worker(program, decode, words, worker)
    vdma_reads = []
    get = m.get

    def observe(address, width):
        if ENGINE <= address < ENGINE + 0x400:
            vdma_reads.append(hex(address))
        return get(address, width)

    m.get = observe
    m.put(FRAME + 0x174, 1, int(sidecar))
    if sidecar:
        for i in range(8):
            m.put(FRAME + 0x154 + 4 * i, 4, 0x1100 + i)
    # Start with 18 free words. The 72-byte payload also needs its header.
    m.put(INPUT_REPLY - 0x1000, 2, 18)
    trace = run_receiver(m, 0x6F60, 0xAC5E, TRACE)
    assert [pc for pc, _, _ in trace] == [0x7086, 0x4086, 0x4034]
    assert (m.regs['r3'], m.regs['r0']) == (18, 19)
    m.run(0xAC5E, 0xAC4C)
    assert packets_from(m, [0, 0]) == [[], []]
    m.put(INPUT_REPLY - 0x1000, 2, 19)
    trace += run_receiver(m, 0xAC4C, 0xACB2, TRACE)
    data, notice = packets_from(m, [0, 0])
    assert data == [0x480BB9, *words[0]] and not notice
    if sidecar:
        m.put(INPUT_REPLY - 0x1000, 2, 28)
    trace += run_receiver(m, 0xACB2, 0x7107, TRACE)
    full, notice = packets_from(m, [0, 0])
    assert full == data + ([0x200BBC, *range(0x1100, 0x1108)] if sidecar else [])
    assert notice == [0x7D5] * (1 + int(sidecar))
    pubs = [(hex(r['r13']), r['r2']) for pc, _, r in trace if pc == 0xAC95]
    assert pubs == [(hex(INPUT_REPLY), 19), (hex(NOTICE), 1)] + (
        [(hex(INPUT_REPLY), 28), (hex(NOTICE), 2)] if sidecar else []
    )
    assert [pc for pc, _, r in trace].count(0xACB2) == len(pubs)
    assert trace[-1][0] == 0x70A8 and m.get(FRAME, 4) == 3
    assert not vdma_reads
    return full, dict(
        master_vdma_reads=vdma_reads,
        waited_at_18_words=True,
        publications=pubs,
        notice_count=len(notice),
        path=[hex(pc) for pc, _, _ in trace],
    )


def flush_pending(program, decode, words):
    # Empty local picture tables. A is still in the host-to-MVE input ring.
    m = shared_receiver(program, decode, [])
    m.put(GLOBAL + 0x3520, 1, 0)
    m.put(SHARED + 0x7C, 1, 1)
    m.run(0x43C4, 0xD11)
    text = m.regs['r1'] - LOAD_BASE
    assert program[text : program.index(0, text)].startswith(b'INPUT_FLUSH only allowed when in STOPPED')
    m.regs.update(sp=0x640000, lr=0)
    m.put(SHARED + 0x7C, 1, 0)
    m.put(INPUT_REPLY - 0x1000 + 2, 2, 19)
    m.put(INPUT_REPLY + 2, 2, 0)
    for i, word in enumerate([0x480BB9, *words[0]]):
        m.put(INPUT_REPLY - 0x1000 + 16 + 4 * i, 4, word)
    for off in (0x3920C, 0x396E4):
        for addr in range(LOAD_BASE + off, LOAD_BASE + off + 328):
            m.put(addr, 1, 0)
        m.put((LOAD_BASE + off) & ~127, 1, 0)
    trace = run_receiver(m, 0x43C4, 0x43AB, TRACE)
    data, notice = packets_from(m, [0, 0])
    assert data == [0x480BB9, *words[0]] and notice == [0x7D5, 0x7D7]
    assert m.get(INPUT_REPLY + 2, 2) == 19
    assert trace[0][0] == 0x4474 and 0x7086 not in [pc for pc, _, _ in trace]
    return data, dict(
        queued_frame_without_worker=True,
        notices=[hex(x) for x in notice],
        path=[hex(pc) for pc, _, _ in trace],
    )


def arm_controls(host, frame, sidecar):
    # Preserve the receive scratch area across a valid frame, a stray notice
    # and a shorter general-buffer return. A stray notice is a negative control.
    seen = []

    def executed(cpu, pc, size, data):
        seen.append(pc)

    for pc in (0x12056F8, 0x1205738, 0x12083C0):
        host.cpu.hook_add(unicorn.UC_HOOK_CODE, executed, begin=pc, end=pc)
    samples = []
    for label, payload in [('frame', frame), ('empty_control', []), ('general_control', sidecar)]:
        if payload:
            host.fifo(INPUT_FIFO, 8, payload[0] & 65535, payload[1:])
        host.fifo(STATUS_FIFO, 0, 0x7D5, ())
        head = host.get(WRITE_IDX, 'H')[0]
        seen.clear()
        host.call(0x12078AC)
        assert seen == [0x12056F8] * len(payload[1:]) + ([0x1205738] if payload else []) + [0x12083C0]
        moved = (host.get(WRITE_IDX, 'H')[0] - head) % 1020
        assert moved == len(payload)
        scratch = list(host.get(0x01C4DC18, '18I'))
        assert scratch == payload[1:] + frame[1 + len(payload[1:]) :]
        samples.append(
            dict(
                case=label,
                ring_words_consumed=moved,
                words_copied=seen.count(0x12056F8),
                reached_0x12083c0=True,
                scratch_equals_original_frame=scratch == frame[1:],
            )
        )
    return samples


def before_tail(program, decode, words, sample, picture):
    # Stop exactly before the final live_stripe_tail store. The host-facing
    # consumer is allowed to run on the posted report at this boundary.
    m = make_worker(program, decode, picture, mailbox_slot=0)
    m.put(ENGINE + 0x40, 4, 4)
    ticket = sample['issued_ticket']
    state = run_worker(m, ticket, 1, 17, pause_before_tail=True)
    assert m.exit_pc == 0x37D1A and not state['tail_written']
    assert state['completion_published'] and m.get(SHARED + 0x570, 1) == 1
    assert m.get(SHARED + 0x110, 1) == (ticket - 1) & 15
    assert m.get(ENGINE + 0x40, 4) == 4
    data, notice = dispatch_receipt(program, decode, words, m)
    assert data[1:] == words[0] and notice == [0x7D5]
    return dict(
        paused_before_store=hex(m.exit_pc),
        prior_index=m.get(SHARED + 0x110, 1),
        injected_src_ctrl=4,
        matched_at_master=True,
    )


def predecessor(program, decode, picture, worker90):
    # The preceding tail is deliberately one group behind. Supply group 90's
    # actual published word only at the recheck after the wait helper.
    m = make_worker(program, decode, picture, mailbox_slot=0)
    m.put(CORE + 0x2C0, 1, 1)
    m.put(SHARED + 0x110, 4, 9)
    m.put(ENGINE + 0x1C0, 4, 1)
    m.regs.update(r0=WORKER, sp=STACK)
    m.run(0x37B0C, 0x37B34)
    assert m.regs['r4'] == 1 and m.decode(0x37B34)[1].startswith('sextb')
    m.run(0x37B36, 0x37A24)
    assert m.regs['r12'] == 10 and m.regs['r13'] == SHARED
    m.run(0x37E0C, 0x37E03)
    assert m.get(SHARED + 0x570, 1) == 0
    m.put(SHARED + 0x110, 4, worker90.get(SHARED + 0x110, 4))
    m.run(0x37E0C, 0x37B69)
    return dict(ready_but_previous_index_9='wait', after_group_90_index_10='advance')


def arm_pair(segments, profile, full, frame):
    # A deliberately ordered control. No timing is inferred from running the
    # two ARM emulators sequentially or from the injected output completion.
    prod, frames, sources = prepare_reuse(segments, profile, full)
    host = Consumer(segments, frames, 'AVC')
    for i, serial in enumerate((42, 149)):
        host.register(i, serial=serial)
    host.start_vpu_jobs(0, 1)
    assert frame[1:] == host.submit_records[JOB[0]]
    events = []

    def copied(cpu, pc, size, unused):
        assert host.get(0x01C4DC18, '18I') == tuple(frame[1:])
        events.append(hex(pc))

    def start(cpu, access, addr, size, value, unused):
        assert prod.read('pc') == 0x5AF98 and prod.read('lr') == 0x11FCD24
        assert (addr, size, value) == (0xFFF7E004, 4, 1)
        events.append(hex(prod.read('pc')))

    host.cpu.hook_add(unicorn.UC_HOOK_CODE, copied, begin=0x12083C0, end=0x12083C0)
    prod.cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, start, begin=0xFFF7E004, end=0xFFF7E007)
    host.fifo(INPUT_FIFO, 8, frame[0] & 65535, frame[1:])
    host.fifo(STATUS_FIFO, 0, 0x7D5, ())
    host.call(0x12078AC)
    host.call(0x1203970)
    assert not host.free_requests
    use = next_generation(prod, host, frames, sources, 0, 42)
    assert events == ['0x12083c0', '0x5af98']
    assert use['yc'] == hex(host.translate(frame[8])) == use['new_generation']['target']
    return dict(
        controlled_pc_order=events,
        slot=use['yc'],
        source_serial=42,
        reuse_serial=use['new_serial_control'],
        measured_clock_samples=0,
    )


def trial(segments, profile, program, decode, session, case):
    frames = read_surfaces(segments, profile, case, 2)['result']
    host = Completion(segments, frames, 'AVC')
    for i, serial in enumerate((42, 149)):
        host.register(i, serial=serial)
    host.start_vpu_jobs(0, 1)
    words = [host.submit_records[job] for job in JOB]
    _, samples = capture_tickets(program, decode, session, struct.pack('<18I', *words[0]), 0, 0)
    previous = None
    rows = []
    for sample, picture in samples:
        m = make_worker(program, decode, picture, mailbox_slot=0)
        blocked = run_worker(m, sample['issued_ticket'], 0, 17)
        assert (
            blocked['status_polled'] and not blocked['tail_written'] and not blocked['completion_published']
        )
        current, info = probe(program, decode, picture, sample, 0, 1234, (640, 32), previous)
        result = dict(group=sample['group'], status_zero='blocked', ready_tail=info['tail'])
        if previous:
            result.update(predecessor(program, decode, picture, previous))
        if current.get(SHARED + 0x570, 1):
            result['master_controls'] = master_controls(program, decode, words, current)
            result['pre_tail_control'] = before_tail(program, decode, words, sample, picture)
            frame, result['sender'] = normal_sender(program, decode, words, current)
            both, result['with_general_control'] = normal_sender(program, decode, words, current, True)
            assert frame == both[:19]
        else:
            assert sample['group'] == 90
            idle = receiver_for_worker(program, decode, words, current)
            assert not run_receiver(idle, 0x6F60, 0x7107, TRACE)
            assert packets_from(idle, [0, 0]) == [[], []]
            result['sender'] = None
        rows.append(result)
        previous = current
    flushed, flush = flush_pending(program, decode, words)
    assert frame == flushed
    return dict(
        groups=rows,
        stopped_flush=flush,
        flush_frame_equal_normal=True,
        arm_receipts=arm_controls(host, frame, both[19:]),
        arm_pair=arm_pair(segments, profile, case.startswith('A1_'), frame),
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = cli.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    session = session_options(segments, profile, 'H.264', 1, 1)
    assert session['fps_q16'] == 1571553 and session['bitrate_bps'] == 101711872
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        cases = {
            mode: trial(segments, profile, program, decode, session, mode)
            for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912')
        }
    print(
        json.dumps(
            dict(
                scope='Controlled register, ring and queue conditions. No physical DMA or camera time.',
                cases=cases,
                physical_row_lower_bound_ms=None,
                physical_frame_lower_bound_ms=None,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
