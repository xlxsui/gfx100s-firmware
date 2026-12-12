"""Exercise request/response pairing with firmware-derived geometry and synthetic bus handshakes."""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from match_avc_yc_transactions import DEST_HI, DEST_LO, START, match
from replay_avc_yc_group import arm_packets, replay
from replay_avc_yc_reuse_start import exercise as reuse_experiment
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def native_geometry(program, decode, segments, profile, session, full):
    mode = 'A1_custom_crop_and_target_3882x2912' if full else 'stock_5E'
    host, packets = arm_packets(segments, profile, mode)
    run = replay(program, decode, session, packets[0], 0, host.translate)
    start = reuse_experiment(segments, profile, full)['reuses'][0]
    height, width = struct.unpack_from('<HH', packets[0], 0x14)
    first, last = run['selected_groups'][0], run['selected_groups'][-1]
    src = int(first['programmed_plane0_physical'], 16)
    other = host.translate(struct.unpack_from('<I', packets[1], 0x1C)[0])
    span = host.frames[0]['encoder_surface']['span']
    assert span == (height // 2) * run['native_handoff']['input_pair_pitch'] and src + span <= other
    assert src == int(start['new_generation']['target'], 16) == int(start['yc'], 16)
    assert start['new_generation']['start_write'] == [hex(START), '0x1']
    assert packets[0] == packets[2]
    assert (
        int(run['computed_last_pair_physical'], 16)
        == int(last['programmed_plane0_physical'], 16)
        + (last['remaining_height'] // 2 - 1) * run['native_handoff']['input_pair_pitch']
    )
    return dict(
        width=width,
        height=height,
        pair_pitch=run['native_handoff']['input_pair_pitch'],
        physical_yc=src,
        allocation_bytes=span,
        group=last['group'],
        ticket=last['scheduler_ticket'],
        group_base=int(last['programmed_plane0_physical'], 16),
        rows=last['remaining_height'],
        final_pair=int(run['computed_last_pair_physical'], 16),
        source_frame=str(start['old_serial_control']),
        next_frame=str(start['new_serial_control']),
    )


def control(g, placement):
    events = [
        dict(
            kind='capture',
            origin='synthetic_control',
            clock='fixture',
            hz=1_000_000,
            complete_source_port=True,
            attributed_generations=True,
            known_frames=[g['source_frame'], g['next_frame']],
            **{
                k: g[k]
                for k in (
                    'width',
                    'height',
                    'pair_pitch',
                    'physical_yc',
                    'allocation_bytes',
                    'source_frame',
                    'next_frame',
                )
            },
        )
    ]

    def emit(kind, **fields):
        events.append(dict(kind=kind, clock='fixture', tick=len(events), **fields))

    def start(job):
        for reg, val in (
            (DEST_HI, g['physical_yc'] >> 32),
            (DEST_LO, g['physical_yc'] & 0xFFFFFFFF),
            (START, 1),
        ):
            emit('mmio', addr=reg, data=val, strobe=15, job_frame=job)

    def issue(bus_id, address, length, group_ticket, frame):
        emit(
            'ar',
            port='encoder',
            id=bus_id,
            input_frame=frame,
            ticket=group_ticket,
            addr=address,
            beat_bytes=8,
            beats=length,
            burst='INCR',
        )

    def retire(bus_id, length):
        for i in range(length):
            emit('r', port='encoder', id=bus_id, resp='OKAY', last=i + 1 == length)

    a = g['source_frame']
    start(a)
    # An older YC read and the leftmost block of the final pair remain in flight.
    issue(8, g['physical_yc'], 1, 0, a)
    issue(9, g['final_pair'], 1, g['ticket'], a)
    # Fill the entire native final group. Under one reused ID successively
    # queue two requests before either response. Return the bottom right early.
    requests = []
    for pair in reversed(range(g['rows'] // 2)):
        base = g['group_base'] + pair * g['pair_pitch']
        cursor = base + 8 if base == g['final_pair'] else base
        end = base + 4 * g['width']
        while cursor < end:
            beats = min(16, (end - cursor) // 8, (4096 - cursor % 4096) // 8)
            requests.append((cursor, beats))
            cursor += beats * 8
    for first in range(0, len(requests), 2):
        batch = requests[first : first + 2]
        for address, length in batch:
            issue(1, address, length, g['ticket'], a)
        for _, length in batch:
            retire(1, length)
    if placement == 'before_row':
        start(g['next_frame'])
        # Same address and same numeric ID on another port: retire A' first.
        emit(
            'ar',
            port='encoder_1',
            id=9,
            input_frame=g['next_frame'],
            ticket=None,
            addr=g['final_pair'],
            beat_bytes=8,
            beats=1,
            burst='INCR',
        )
        emit('r', port='encoder_1', id=9, resp='OKAY', last=True)
        # An A' request on A's port, with the same ID, must queue behind A.
        issue(9, g['final_pair'], 1, None, g['next_frame'])
    retire(9, 1)
    if placement == 'before_row':
        retire(9, 1)
    if placement == 'between':
        start(g['next_frame'])
    retire(8, 1)
    if placement == 'after_frame':
        start(g['next_frame'])
    emit('end', lost=0, source_generation_closed=True)
    return events


def rejected(events):
    try:
        match(events)
    except ValueError as error:
        return str(error)
    raise AssertionError('incomplete control unexpectedly yielded a measurement')


def checks(g, export, mode):
    out = {}
    for placement in ('after_frame', 'between', 'before_row'):
        events = control(g, placement)
        result = match(events)
        assert result['row_completing_beat']['addr'] == hex(g['final_pair'])
        assert result['last_source_beat']['addr'] == hex(g['physical_yc'])
        observed = (result['row_margin']['ticks'] > 0, result['frame_margin']['ticks'] > 0)
        assert (
            observed
            == {'after_frame': (True, True), 'between': (True, False), 'before_row': (False, False)}[
                placement
            ]
        )
        out[placement] = result
        if export:
            with (export / f'{mode}_{placement}.jsonl').open('w') as file:
                for event in events:
                    print(json.dumps(event, separators=(',', ':')), file=file)
    # Alter one independent observable in each control. Shallow list copies
    # share unchanged events; replace the altered dictionary.
    ar = next(i for i, e in enumerate(events) if e['kind'] == 'ar' and e['id'] == 9)
    r = next(i for i, e in enumerate(events) if e['kind'] == 'r' and e['port'] == 'encoder' and e['id'] == 9)
    negatives = {}
    for label, i, change in (
        ('same_address_other_generation', ar, dict(input_frame=g['next_frame'])),
        ('unknown_read_owner', ar, dict(input_frame='undecoded')),
        ('unmatched_response', r, dict(id=7)),
        ('missing_final_beat_marker', r, dict(last=False)),
        ('read_error', r, dict(resp='SLVERR')),
        ('different_clock', r, dict(clock='unsynchronized')),
        ('dropped_event', -1, dict(lost=1)),
        ('open_generation', -1, dict(source_generation_closed=False)),
    ):
        changed = events.copy()
        changed[i] = {**events[i], **change}
        negatives[label] = rejected(changed)
    return dict(native_geometry=g, synthetic_orderings=out, rejected_controls=negatives)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    cli.add_argument(
        '--write-controls', type=Path, help='also export synthetic JSONL captures into this directory'
    )
    args = cli.parse_args()
    if args.write_controls:
        args.write_controls.mkdir(parents=True, exist_ok=True)
    segments, profile = read_segments_and_profile(args.dat)
    session = session_options(segments, profile, 'H.264', 1, 1)
    assert session['fps_q16'] == 1571553 and session['bitrate_bps'] == 101711872
    program = read_avc_program(args.dat)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for full in (False, True):
            mode = 'controlled_0xA1' if full else 'stock_0x5E'
            g = native_geometry(program, decode, segments, profile, session, full)
            cases[mode] = checks(g, args.write_controls, mode)
    print(
        json.dumps(
            dict(
                device_read_response_pairs=0,
                device_row_margin_ms=None,
                device_frame_margin_ms=None,
                cases=cases,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
