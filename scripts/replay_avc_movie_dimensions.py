"""Replay the original GFX100S 2.13 AVC tkhd and avc1 geometry queries and atom writers.

The default controls supply stock UHD menu values. Table overrides affect only a
private emulator, either before or after the encoder session's dimension lookup.
The two serialized atoms test dimensions; the harness does not generate pictures.
"""

import argparse
import json
from pathlib import Path
import struct

import unicorn
from replay_encoder_session import SESSION, SessionRun
from replay_movie_events import read_segments_and_profile
from replay_movie_config_level import FILE_CONTEXT, MOV
from replay_worker_returns import CTX, STACK

WIDTH_TABLE, HEIGHT_TABLE = 0x0175A530, 0x0175A830
UHD, FULL = (3840, 2160), (3882, 2912)


def serialize_atom(run, entry, template, writer, output):
    # The native wrapper chooses the original field table and computes the atom size.
    run.cpu.mem_write(writer, bytes(64))
    run.put(writer, 'III', 1, 0x2000, 0)
    run.call(entry, r0=writer, r1=template, r2=output)
    count = run.get(writer + 8, 'I')[0]
    data = bytes(run.cpu.mem_read(output, count))
    assert int.from_bytes(data[:4], 'big') == len(data) and len(data) >= 36
    return data


def serialize_received_atoms(run, mov, file_context, scratch=None):
    """Write complete tkhd and avc1 atoms after the native movie template and NAL update.

    scratch is 0x2100 bytes of caller-provided free emulator memory; the default fits
    the file contexts in this harness and replay_avc_sps_receipt. Returns (tkhd, avc1).
    """
    writer = file_context + 0x1000 if scratch is None else scratch
    output = writer + 0x100
    run.put(0x018701D8, 'I', file_context)
    run.put(file_context + 8, 'I', mov)
    run.put(0x018701F4, 'I', 0)
    tkhd = serialize_atom(run, 0x011ACE2C, mov + 0x98, writer, output)
    avc1 = serialize_atom(run, 0x011ACC1C, mov + 0x238, writer, output)
    return tkhd, avc1


def exercise(segments, profile, label, aspect=2, session_override=None, early=None, late=None):
    run = SessionRun(segments, profile)
    run.cpu.mem_map(MOV, 0x30000)
    run.put(CTX + 0x7674, 'I', FILE_CONTEXT)
    run.put(FILE_CONTEXT + 0x125B8, 'I', MOV)
    run.put(0x018701D8, 'I', FILE_CONTEXT)
    run.put(FILE_CONTEXT + 8, 'I', MOV)
    run.put(CTX + 0x8D9, 'BB', 8, aspect)
    run.put(CTX + 0x8E2, 'BB', 1, 1)
    run.put(CTX + 0xCDC, 'B', 1)  # original nominal 100 Mb/s profile
    run.put(0x01B1DADC + 0x432, 'B', 0)  # AVC

    index = 8 * 8 + aspect
    selected = [base + 4 * index for base in (WIDTH_TABLE, HEIGHT_TABLE)]
    calls = []
    stage = 'session'

    def watch_read(cpu, access, address, size, value, user_data):
        # Called after the ARM LDR computes the effective address. The original BL
        # of the caller can be recovered from LR while both leaf getters execute.
        calls.append(
            dict(
                stage=stage,
                caller=hex(run.read('lr') - 4),
                pc=hex(run.read('pc')),
                address=hex(address),
                value=run.get(address, 'I')[0],
            )
        )

    for address in selected:
        run.cpu.hook_add(unicorn.UC_HOOK_MEM_READ, watch_read, begin=address, end=address + 3)
    native_selected_wh = [run.get(address, 'I')[0] for address in selected]
    if early:
        for address, value in zip(selected, early):
            run.put(address, 'I', value)
    run.call(0x02331684, 0x023316A4, r4=CTX)
    assert run.get(CTX + 0xC8C0, '3B') == (8, aspect, 0)
    run.call(0x0233D554, 0x0233D640, r0=CTX)
    row = run.read('r5')
    session_initial = run.get(SESSION + 0xA94, 'HH')
    assert session_initial == tuple(early or native_selected_wh)
    if session_override:
        run.put(SESSION + 0xA94, 'HH', *session_override)
    if late:
        for address, value in zip(selected, late):
            run.put(address, 'I', value)

    stage = 'tkhd'
    run.call(0x0233E6B0, 0x0233E770, r4=MOV, r5=CTX)
    stage = 'avc1'
    run.call(0x0233E890, 0x0233EAC0, r4=MOV, r5=CTX, r6=0, r8=CTX + 0xC000, r9=1, r11=STACK + 0x300)
    # The wrapper reads a pointer to the same MOV context to find SPS/PPS lengths.
    # This geometry experiment uses the pre-parameter-set avcC initialization.
    tkhd, avc1 = serialize_received_atoms(run, MOV, FILE_CONTEXT)
    assert tkhd[4:9] == b'tkhd\0' and len(tkhd) == 92 and avc1[4:8] == b'avc1'
    assert [c['caller'] for c in calls] == [
        hex(x) for x in (0x0233D614, 0x0233D630, 0x0233E750, 0x0233E760, 0x0233F538, 0x0233F548)
    ]
    serialized = [struct.unpack_from('>II', tkhd, 84), struct.unpack_from('>HH', avc1, 32)]
    selected_wh = tuple(late or early or native_selected_wh)
    assert serialized == [tuple(v << 16 for v in selected_wh), selected_wh]
    assert run.get(SESSION + 0xA94, 'HH') == tuple(session_override or session_initial)
    return dict(
        case=label,
        mode_row=hex(row),
        size_id=8,
        aspect_id=aspect,
        index=index,
        original_table_wh=native_selected_wh,
        early_table_override=early,
        late_table_override=late,
        session_initial_wh=session_initial,
        session_override=session_override,
        session_final_wh=run.get(SESSION + 0xA94, 'HH'),
        lookup_reads=calls,
        tkhd_wh_be_16_16=tkhd[84:92].hex(),
        avc1_wh_be_16=avc1[32:36].hex(),
        tkhd_bytes=len(tkhd),
        avc1_bytes=len(avc1),
        mov_wh=serialized[1],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    controls = [
        dict(label='stock_uhd'),
        dict(label='full_session_only', session_override=FULL),
        dict(label='width_lookup_only_after_session', late=(FULL[0], UHD[1])),
        dict(label='height_lookup_only_after_session', late=(UHD[0], FULL[1])),
        dict(label='full_lookup_after_session', late=FULL),
        dict(label='full_session_and_full_lookup', session_override=FULL, late=FULL),
        dict(label='full_lookup_before_both', early=FULL),
        dict(label='stock_dci', aspect=7),
    ]
    print(json.dumps([exercise(segments, profile, **case) for case in controls], indent=2))


if __name__ == '__main__':
    main()
