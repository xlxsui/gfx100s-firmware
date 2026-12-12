"""Connect an actual dispatched terminal group to its ARM input-return observation point.

Queue credit, worker status, clocks and transfer across shared-memory views
are controls. The source DMA and any physical read fence are outside the model.
"""

import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import unicorn
from replay_avc_input_release import FRAME, QUEUE, SHARED, consume, packets_from, shared_receiver
from replay_avc_live_stripe_tail import capture_tickets
from replay_avc_pipe_end_event import probe
from replay_encoder_completion import Completion, INPUT_FIFO, JOB, RING, STATUS_FIFO
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def receiver_for_worker(program, decode, words, worker):
    # This master-side replay has one occupied worker entry, slot zero.
    m = shared_receiver(program, decode, words)
    m.put(FRAME + 8, 4, 0)  # controlled A picture sequence, also used for dispatch
    m.put(QUEUE + 0xC, 1, 1)
    m.put(QUEUE + 0xD, 1, 1)
    m.put(SHARED + 0x558, 4, 1)
    # Copy the actual worker notification, ready byte and 68-byte report.
    for address, size in [(SHARED + 0x570, 1), (SHARED + 0xA40, 1), (SHARED + 0xA4C, 68)]:
        for i in range(size):
            m.put(address + i, 1, worker.get(address + i, 1))
    return m


def dispatch_receipt(program, decode, words, worker):
    m = receiver_for_worker(program, decode, words, worker)
    matched = consume(m)
    data, notice = packets_from(m, [0, 0])
    if not matched:
        assert not data and not notice
        return None
    assert matched == [0] and data == [0x480BB9, *words[0]] and notice == [0x7D5]
    return data, notice


def arm_receipt(host, receipt):
    data, notice = receipt
    events = []

    def copied(cpu, access, addr, size, value, unused):
        assert host.read('pc') == 0x012056F8 and size == 4
        events.append(addr)

    def returned(cpu, pc, size, unused):
        assert events == list(range(0x01C4DC18, 0x01C4DC60, 4))
        assert host.get(0x01C4DC18, '18I') == tuple(data[1:])
        assert host.get(data[1] + 0x7A0C, 'I') == (42,)
        events.append(pc)

    host.cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, copied, begin=0x01C4DC18, end=0x01C4DC5F)
    host.cpu.hook_add(unicorn.UC_HOOK_CODE, returned, begin=0x012083C0, end=0x012083C0)
    before = host.get(RING, '2I')
    host.fifo(INPUT_FIFO, 8, data[0] & 65535, data[1:])
    host.fifo(STATUS_FIFO, 0, notice[0], ())
    host.call(0x012078AC)
    host.call(0x01203970)
    assert len(events) == 19 and events[-1] == 0x012083C0
    assert before == host.get(RING, '2I') == (1, 1) and not host.free_requests
    return dict(
        arm_after_copy_pc=hex(events[-1]),
        input_words=len(events) - 1,
        returned_job=hex(data[1]),
        returned_yc=hex(host.translate(data[8])),
        pair_stride=data[14],
        notice=hex(notice[0]),
        released_yc=False,
    )


def trial(segments, profile, program, decode, session, case):
    frames = read_surfaces(segments, profile, case, 2)['result']
    host = Completion(segments, frames, 'AVC')
    for i, serial in enumerate((42, 149)):
        host.register(i, serial=serial)
    host.start_vpu_jobs(0, 1)
    words = [host.submit_records[j] for j in JOB]
    _, samples = capture_tickets(program, decode, session, struct.pack('<18I', *words[0]), 0, 0)
    previous = None
    rows = []
    for sample, picture in samples:
        worker, info = probe(program, decode, picture, sample, 0, 1234, (640, 32), previous)
        previous = worker
        receipt = dispatch_receipt(program, decode, words, worker)
        assert bool(receipt) == (sample['picture_ordinal'] == 0)
        rows.append(
            dict(
                group=sample['group'],
                ticket=sample['issued_ticket'],
                source=sample['vpu_group_base'],
                tail=info['tail'],
                input_return=arm_receipt(host, receipt) if receipt else None,
            )
        )
    assert [r['group'] for r in rows] == ([67] if case == 'stock_5E' else [90, 91])
    return rows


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
                scope='Controlled worker readiness, queue credit, job identity and clocks. No YC bus samples.',
                cases=cases,
                hardware_read_fence_verified=False,
                physical_row_lower_bound_ms=None,
                physical_frame_lower_bound_ms=None,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
