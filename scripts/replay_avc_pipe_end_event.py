"""Join the AVC worker's terminal group to its pipeline-end profiling packet.

Both core counters and the RASC clock are controls. No DMA timing is simulated.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_live_stripe_tail import WORKER, capture_tickets, make_worker, run_worker
from replay_avc_yc_group import CORE, SHARED, STACK, arm_packets
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def collect_processed(m, ring_slot):
    """Run the master collector after its ring lock helper, then send PROCESSED."""
    raw = SHARED + 0xA4C + 68 * ring_slot
    slot = m.get(raw, 4) & 15
    record = 0x47418 + 0x324 * slot
    m.regs.update(r12=68 * ring_slot, r13=raw)
    copy_base = 0x473D4 + 0x324 * slot
    for address in (copy_base, copy_base + 67):
        m.put(address & ~127, 1, 0)  # materialize the master's prefetched cache lines
    for j in range(72):
        m.put(record + j, 1, 0)
    m.run(0x6F93, 0x7043)
    global_state, message = LOAD_BASE + 0x461FC, LOAD_BASE + 0x397AC
    m.put(global_state + 0x3504, 1, 1)  # session profiling enabled
    m.put(0xFF000EEC, 1, 0)
    for address in (message + 12, message + 83):
        m.put(address & ~127, 1, 0)
    m.regs.update(r5=global_state, r11=slot, sp=STACK)
    m.run(0x72CB, 0xACE8)
    assert [m.get(message + off, 4) for off in (0, 4, 8)] == [0x7E0, 76, 3]
    fields = {'pipe_start_time': 16, 'pipe_end_time': 20, 'bus_read_bytes': 48, 'bus_write_bytes': 52}
    return {key: m.get(message + 12 + off, 4) for key, off in fields.items()}


def probe(program, decode, picture, sample, seq, tick, traffic, previous, *, statistics=17):
    m = make_worker(program, decode, picture, mailbox_slot=seq % 2)
    # Use a ring slot made available to this worker as in run_worker; populate
    # its frame key and start time from the actual mailbox-copied worker.
    ring_slot = 0
    raw = SHARED + 0xA4C + 68 * ring_slot
    # Same-core control. Preserve the accounting record and both hardware
    # counter baselines between the final source group and the terminal group.
    if previous is None:
        m.put(STACK, 4, ring_slot)
        m.regs.update(sp=STACK, r6=WORKER)
        m.run(0x37D53, 0x37D7D)
    else:
        for address in (*range(raw, raw + 68, 4), CORE + 0x128, CORE + 0x130):
            m.put(address, 4, previous.get(address, 4))
        assert previous.get(SHARED + 0x110, 1) == (sample['issued_ticket'] - 1) & 15
    assert m.get(raw, 4) == seq
    start_tick = m.get(raw + 28, 4)
    # +0xB2B5 converts the two device counter deltas to bytes (x8).
    for off, amount in zip((0x20, 0x24), traffic):
        assert amount % 8 == 0
        m.put(0xFF02B000 + off, 4, amount // 8)
    m.put(0xFF02B004, 4, tick)
    result = run_worker(m, sample['issued_ticket'], status=1, statistics=statistics)
    ended = result['completion_published']
    assert ended == (sample['picture_ordinal'] == 0)
    assert [m.get(raw + off, 4) for off in (12, 20)] == list(traffic)
    assert m.get(raw + 32, 4) == (tick if ended else 0)
    assert m.get(SHARED + 0xA40 + ring_slot, 1) == (2 if ended else 0)
    packet = collect_processed(m, ring_slot) if ended else None
    if packet:
        assert list(packet.values()) == [start_tick, tick, *traffic]
    return m, dict(
        sequence=seq,
        group=sample['group'],
        ticket=sample['issued_ticket'],
        programmed_source=sample['vpu_group_base'],
        tail=result['tail'],
        sampled_timer='0xff02b004' if ended else None,
        wire_event='0x7e0/3' if ended else None,
        wire_fields=packet,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    program = read_avc_program(args.dat)
    segments, profile = read_segments_and_profile(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553
    cases = {}
    controls = []
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            cases[mode] = []
            base = 0
            for seq, packet in enumerate(packets):
                base, captures = capture_tickets(program, decode, startup, packet, seq, base)
                previous = None
                for sample, picture in captures:
                    tick = 1000 + seq * 100
                    current, record = probe(program, decode, picture, sample, seq, tick, (640, 32), previous)
                    if sample['vpu_group_base']:
                        record['physical_source'] = hex(host.translate(int(sample['vpu_group_base'], 16)))
                    cases[mode].append(record)
                    if mode.startswith('A1_') and seq == 0 and sample['picture_ordinal'] == 0:
                        for t, traffic in [(tick, (1536, 64)), (tick + 10, (640, 32))]:
                            _, changed = probe(program, decode, picture, sample, seq, t, traffic, previous)
                            controls.append(changed)
                    previous = current
    print(
        json.dumps(
            dict(
                scope='Native code with controlled device-ready status, clocks and traffic counters. No physical DMA or ARM timestamp pairs.',
                cases=cases,
                independent_controls=controls,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
