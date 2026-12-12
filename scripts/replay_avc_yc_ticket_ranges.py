"""Relate successive native picture-ticket ranges to A/B/A' jobs and YC addresses.

The shared ticket state is carried between three picture replays. Initial counter state
and core availability are controls, not observed capture times.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_sps_slot import GLOBAL
from replay_avc_yc_group import (
    CORE,
    SHARED,
    STACK,
    QUEUE_STATE,
    arm_packets,
    configure_source,
    dispatch,
    program_group,
    setup,
)
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def ticket_window(m, info, seq, base, issued_origin):
    picture = int(info['shared_picture'], 16)
    local = int(info['core_picture'], 16)
    assert local == CORE + 0x2EC
    # Caller returns from picture preparation with r2=0 and the current shared
    # ticket base. Preserve exactly the 16-bit counter published by the last job.
    m.put(GLOBAL + 0x42, 2, base)
    m.regs.update(r7=picture, r5=SHARED, r2=0, r10=seq % 16, sp=STACK)
    m.put(STACK + 0x10, 4, seq)
    m.run(0x11AA4, 0x11AEA)
    assert m.decode(0x11AEA)[1].split() == ['mtcr', 'r4,0xe'] and m.regs['r4'] == 0
    m.run(0x11AED, 0x11B17)
    end = m.get(GLOBAL + 0x42, 2)
    capacity = m.get(picture + 0x240, 2)
    assert m.get(picture + 0x242, 2) == base and end == (base + capacity) & 0xFFFF
    m.regs.update(r0=seq, r1=local, r12=QUEUE_STATE)
    m.run(0x8B14, 0x8B3A)
    assert m.get(local + 0x242, 2) == base and m.get(local + 0x240, 2) == capacity
    height = m.get(local + 0x44 + 0x14, 2)
    last = (height - 1) // 32
    m.put(CORE + 0x1EC, 4, 1)
    m.put(SHARED + 0xAD4, 4, 0)
    m.put(SHARED + 0x10C, 2, issued_origin)
    m.put(SHARED + 0x10A, 2, (issued_origin + base) & 0xFFFF)
    m.put(SHARED + 0x54, 4, seq + 1)
    observed = []
    for group in range(capacity):
        status, writes, ordinal, issued = dispatch(m)
        assert (status, writes, ordinal) == (0, 1, capacity - group - 1)
        assert issued == (issued_origin + base + group) & 0xFFFF
        if group in (0, last, last + 1):
            configure_source(m, m.decode, info)
            command = program_group(m, ordinal, group <= last)
            if command:
                addr, remaining = command
                assert addr == int(info['plane0_vpu'], 16) + group * 16 * info['input_pair_pitch']
                assert remaining == height - 32 * group
            observed.append(
                dict(
                    group=group,
                    issued_ticket=issued,
                    picture_ordinal=ordinal,
                    vpu_group_base=hex(command[0]) if command else None,
                    remaining_rows=command[1] if command else None,
                )
            )
    status, writes, ordinal, next_ticket = dispatch(m)
    assert (status, writes, next_ticket) == (2, 0, (issued_origin + end) & 0xFFFF)
    return end, dict(
        frame_base=base,
        next_frame_base=end,
        group_capacity=capacity,
        issued_origin_control=issued_origin,
        samples=observed,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        cases = {}
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            assert packets[0] == packets[2]
            runs = {}
            for name, base, origin in [('initial_zero', 0, 0), ('wrap_control', 0xFFD8, 0x119)]:
                results = []
                for seq, (serial, packet) in enumerate(zip((42, 149, 76), packets)):
                    m, info = setup(program, decode, startup, packet, seq)
                    base, window = ticket_window(m, info, seq, base, origin)
                    yc = host.translate(int(info['plane0_vpu'], 16))
                    results.append(
                        dict(
                            recorder_serial_control=serial,
                            rasc_sequence_control=seq,
                            user_tag=info['user_tag'],
                            physical_yc=hex(yc),
                            **window,
                        )
                    )
                assert results[0]['physical_yc'] == results[2]['physical_yc']
                assert len({r['frame_base'] for r in results}) == 3
                runs[name] = results
            cases[mode] = runs
    print(json.dumps(cases, indent=2))


if __name__ == '__main__':
    main()
