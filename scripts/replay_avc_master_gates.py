"""Separate AVC output delivery, worker input replies and picture retirement.

The ARM jobs, picture setup, terminal mailbox and writer tail are replayed.
Backend success, writer counters, scheduler order, locks and ready inputs are controls.
No encoded bytes, source transfers or physical timing are modeled.
"""

import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from avc_writer_close import close_output, SLOT
from rasc_frame_validation import LOAD_BASE
from replay_avc_input_release import packets_from, run_receiver
from replay_avc_live_stripe_tail import capture_tickets, make_worker, run_worker
from replay_avc_read_receipt import receiver_for_worker
from replay_avc_sps_slot import GLOBAL, transfer
from replay_avc_src_reissue import clone
from replay_avc_yc_group import SHARED
from replay_avc_yc_reuse_start import Consumer, setup as reuse_setup, next_generation
from replay_encoder_completion import Completion, JOB, OUTPUT_FIFO, STATUS_FIFO, RING, YC
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

FLAGS = SHARED + 0x84
OUT = 0x1007E000
CURSOR = SHARED + 0xAD4
WATCH = {
    0x6EBA,
    0x11B62,
    0x11BD0,
    0x11BF1,
    0x17836,
    0x1786F,
    0x260B,
    0x6F60,
    0x6F90,
    0x7086,
    0x7107,
    0x7112,
    0x7313,
    0x7327,
}


def replay_master(m, start, stop):
    # Match the receiver's core 0 and uncontended-lock controls for additional
    # helpers reached while posting the second queue and freeing local records.
    inputs = {0x11CB5: 'r2', 0x11CC7: 'r3'}
    ack = {0x11CD2, 0xB52C, 0xB539, 0x333E, 0x3441, 0x7331, 0x2633}
    original = m.run

    def run(pc, stops, **kw):
        marks = []
        for _ in range(128):
            marks.extend(original(pc, stops | inputs.keys() | ack, **kw))
            pc = m.exit_pc
            if pc in stops:
                return marks
            n, asm = m.decode(pc)
            if pc in inputs:
                assert asm.startswith(('mfcr', 'clri'))
                m.regs[inputs[pc]] = 0
            else:
                assert asm.startswith(('mtcr', 'seti')), (hex(pc), asm)
            pc += n
        raise RuntimeError('Master register-control budget exceeded')

    m.run = run
    try:
        return [pc for pc, _, _ in run_receiver(m, start, stop, WATCH)]
    finally:
        del m.run


def deliver(host, output):
    # Deliver only the posted output. No input return or payload is supplied.
    assert output[0] == 0x280BBA
    host.outgoing.clear()
    host.fifo(OUTPUT_FIFO, 16, output[0] & 65535, output[1:])
    host.fifo(STATUS_FIFO, 0, 0x7D6, ())
    host.call(0x12078AC)
    host.call(0x1203970)
    result = None
    if host.outgoing:
        (message,) = host.outgoing
        result = host.finish(message, JOB[0], True)
        assert result['compressed_bytes'] == output[8] and result['frame_seq_job_plus_C8E8'] == 42
        assert host.get(RING, '2I') == (0, 0)
        host.call(0x23441EC, 0x2344200, r5=JOB[0])
    else:
        assert host.get(RING, '2I') == (1, 1) and not host.callback_path
    assert not host.free_requests
    host.call(0x2332BEC, r0=JOB[0], r1=0x20)
    assert not host.free_requests
    host.call(0x2332BEC, r0=JOB[0], r1=0x40)
    assert host.free_requests == ([JOB[0] + 0x7900] if result else [])
    if result:
        assert host.free_records[-1]['physical_address'] == hex(YC[0])
    return dict(
        input_notice_delivered=False,
        other_consumers=['0x20', '0x40'],
        completion=result,
        release_request=host.free_records[-1] if result else None,
    )


def case(
    base,
    words,
    *,
    ready=True,
    input_report=True,
    stats=True,
    count=1,
    current=1,
    capacity=None,
    flag=None,
    extra=0,
    window=1,
):
    m = clone(base)
    # Change exactly the requested fields *after* closing the writer.
    # A capacity probe here tests packet splitting, not writer allocation.
    if capacity is None:
        capacity = m.get(SLOT + 0x14, 4)
    else:
        m.put(SLOT + 0x14, 4, capacity)
    if flag is not None:
        m.put(SLOT + 0x10, 4, flag)
    if not ready:
        m.put(SLOT + 0x30, 1, 0)
    flag = m.get(SLOT + 0x10, 4)
    assert m.get(SLOT + 0x30, 1) == int(ready)
    assert m.get(SHARED + 0x570, 1) == 1
    if not input_report:
        m.put(SHARED + 0x570, 1, 0)  # Hold the notification while preserving its ready record.
    m.put(SHARED + 0x56E, 1, int(stats))
    m.put(GLOBAL + 0x13C, 1, count)
    m.put(GLOBAL + 2, 1, count)
    m.put(GLOBAL + 0x44, 4, current)
    m.put(FLAGS, 1, m.get(FLAGS, 1) | extra)
    m.put(SHARED + 0x108, 1, window)
    # Record any direct status reads on the master. Do not infer worker state.
    observed = []
    get = m.get

    def read(a, n):
        if 0xFF022000 <= a < 0xFF022400 or a == 0xFF0C002C:
            observed.append(hex(a))
        return get(a, n)

    m.get = read
    marks = replay_master(m, 0x6E9E, 0x7107)
    before = m.get(FLAGS, 1)
    stats_done = stats and count == 1 and current != 0
    assert (0x17836 in marks) == stats and (0x260B in marks) == stats_done
    assert before == 7 | extra | (8 if stats_done else 0) | (16 if input_report else 0)
    data, notices = packets_from(m, [0, 0])
    assert data == ([0x480BB9, *words[0]] if input_report else [])
    assert notices == ([0x7D6] if ready else []) + ([0x7D5] if input_report else [])
    output = [m.get(OUT + 16 + 4 * i, 4) for i in range(m.get(OUT, 2))]
    split = ready and capacity < 0x640
    assert (0x11BD0 in marks) == split
    assert output == (
        [
            0x280BBA,
            JOB[0],
            0,
            JOB[0],
            0,
            flag & ~0x411 if split else flag,
            capacity,
            0,
            min(0x640, capacity & ~3),
            0x1000,
            0,
        ]
        if ready
        else []
    )
    assert m.get(SHARED + 0xAEE, 1) == int(ready and not split)
    if split:
        assert m.get(SLOT + 0x1C, 4) == 0x640 - output[8]
        assert m.get(SLOT + 0x10, 4) == flag
    marks += replay_master(m, 0x7107, 0x734F)
    advanced = bool(window and before & 0x38 == 0x18)
    assert (0x7313 in marks) == (0x7327 in marks) == advanced
    assert m.get(CURSOR, 4) == m.get(SHARED + 0x104, 4) == int(advanced)
    assert m.get(FLAGS, 1) == (0 if advanced else before)
    assert not observed
    return output, dict(
        notices=[hex(n) for n in notices],
        capacity=capacity,
        output_flag=hex(output[5]) if output else None,
        output_length=output[8] if output else None,
        output_head=m.get(SHARED + 0xAEE, 1),
        flags_before_retire=hex(before),
        picture_head=m.get(SHARED + 0x104, 4),
        cursor_0xff000ad4=m.get(CURSOR, 4),
        master_me_vdma_reads=observed,
        path=[hex(x) for x in marks],
    )


def trial(segments, profile, program, decode, session, mode, *, writer_close=close_output):
    frames = read_surfaces(segments, profile, mode, 2)['result']
    host = Completion(segments, frames, 'AVC')
    for idx, serial in enumerate((42, 149)):
        host.register(idx, serial=serial)
    host.start_vpu_jobs(0, 1)
    words = [host.submit_records[j] for j in JOB]
    packet = struct.pack('<18I', *words[0])
    initial, record = transfer(program, decode, session, packet)
    slot, writer = writer_close(program, decode, record)
    assert len(slot) == 52 and record['visible_wh'] == (host.width, host.height)
    assert int.from_bytes(packet[16:20], 'little') == 4
    alt = bytearray(packet)
    alt[18] |= 1
    _, variant = transfer(program, decode, session, bytes(alt))
    changed = bytes.fromhex(variant['job_payload_hex'])
    assert int.from_bytes(changed[0x48:0x4C], 'little') == 0x431
    writer['input_bit16_control_flag'] = '0x431'
    assert initial.get(FLAGS, 1) == 7 and initial.get(FLAGS + 2, 1) == 2
    _, samples = capture_tickets(program, decode, session, packet, 0, 0)
    sample, picture = samples[-1]
    worker = make_worker(program, decode, picture, mailbox_slot=0)
    result = run_worker(worker, sample['issued_ticket'], 1, 0, pause_before_tail=True)
    assert result['completion_published'] and worker.exit_pc == 0x37D1A
    m = receiver_for_worker(program, decode, words, worker)
    for base, size in ((FLAGS, 8), (SHARED + 0x104, 5), (GLOBAL + 0x130, 0xA0)):
        for a in range(base, base + size):
            m.put(a, 1, initial.get(a, 1))
    for addr in (OUT - 0x1000, OUT):
        m.put(addr, 4, 0)
    for a in range(0x3A380, 0x3A500):
        m.put(a, 1, 0)
    # One 52-byte entry allocated, no further host output buffers.
    m.put(SHARED + 0xAEC, 1, 1)
    m.put(SHARED + 0xAED, 1, 1)
    m.put(LOAD_BASE + 0x46148, 4, 1)
    for i, v in enumerate(slot):
        m.put(SLOT + i, 1, v)
    # Provide free-list space for +0x3343. The contents are synthetic.
    m.put(SHARED + 0x514, 4, 0x720000)
    m.put(SHARED + 0x538, 1, 6)
    m.memory.update(dict.fromkeys(range(0x690000, 0x691000), 0))
    # One controlled 24-byte accounting entry at +0x434, sequence zero.
    m.put(SHARED + 0x428, 1, 2)
    m.put(SHARED + 0x430, 1, 1)
    m.put(SHARED + 0x432, 1, 1)
    m.put(GLOBAL + 0xB4, 4, 0x690000)
    tests = {
        'all_ready': {},
        'output_not_ready': dict(ready=False),
        'worker_notice_held': dict(input_report=False),
        'stats_notice_held': dict(stats=False),
        'stats_count_2': dict(count=2),
        'current_equals_sequence': dict(current=0),
        'bit_5_set': dict(extra=0x20),
        'outside_active_window': dict(window=0),
        'capacity_exact': dict(capacity=0x640),
        'capacity_short_one_byte': dict(capacity=0x63F),
        'output_only': dict(input_report=False, stats=False),
        'output_only_exact': dict(input_report=False, stats=False, capacity=1600),
        'output_only_short': dict(input_report=False, stats=False, capacity=1599),
        'output_only_bit4': dict(input_report=False, stats=False, capacity=1600, flag=0x10),
        'output_only_zero': dict(input_report=False, stats=False, capacity=1600, flag=0),
        'output_only_bit0': dict(input_report=False, stats=False, capacity=1600, flag=1),
        'output_only_bit10': dict(input_report=False, stats=False, capacity=1600, flag=0x400),
        'neither_notice': dict(input_report=False, stats=False, ready=False),
    }
    rows = {}
    for name, params in tests.items():
        output, rows[name] = case(m, words, **params)
        if name == 'output_only':
            prod, pool, sources = reuse_setup(segments, profile, mode.startswith('A1_'))
            waiting = Consumer(segments, pool, 'AVC')
            for i, serial in enumerate((42, 149)):
                waiting.register(i, serial=serial)
            waiting.start_vpu_jobs(0, 1)
            assert waiting.submit_records[JOB[0]] == words[0]

            def complete(consumer):
                rows[name]['arm'] = deliver(consumer, output)

            rows[name]['reuse'] = next_generation(prod, waiting, pool, sources, 0, 42, complete=complete)
            assert rows[name]['reuse']['new_generation']['target'] == hex(YC[0])
        elif name.startswith('output_only_'):
            assert rows[name]['notices'] == ['0x7d6']
            arm = Completion(segments, frames, 'AVC')
            for i, serial in enumerate((42, 149)):
                arm.register(i, serial=serial)
            arm.start_vpu_jobs(0, 1)
            assert arm.submit_records[JOB[0]] == words[0]
            result = deliver(arm, output)
            assert bool(result['completion']) == (
                name in ('output_only_exact', 'output_only_bit0', 'output_only_bit4')
            )
            rows[name]['arm'] = result
    return dict(
        writer=writer,
        terminal_group=sample['group'],
        arm_submit_job=hex(JOB[0]),
        width=host.width,
        height=host.height,
        worker_stop=hex(worker.exit_pc),
        initial_flags=hex(initial.get(FLAGS, 1)),
        cases=rows,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    if not __debug__:
        p.error('Run without -O so replay assertions are active.')
    segments, profile = read_segments_and_profile(args.dat)
    session = session_options(segments, profile, 'H.264', 1, 1)
    assert session['fps_q16'] == 0x17FAE1 and session['bitrate_bps'] == 101711872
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
                scope='Controlled timing of three pending reports. Native output descriptor with controlled backend, counters and pool. No slice data or physical time.',
                modes=cases,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
