"""Replay GFX100S 2.13 MOV sample-entry initialization, cached parameter-set copy and box prefix.

The cache contains labelled synthetic fragments. No camera encoder, picture or MOV file is simulated.
"""

import argparse
import json
from pathlib import Path

from replay_encoder_session import SESSION, SessionRun
from replay_movie_events import read_segments_and_profile
from replay_worker_returns import CTX, STACK

CACHE = 0x01878178
MOV = 0x71000000
FILE_CONTEXT = MOV + 0x10000
WRITER = MOV + 0x24000
OUTPUT = MOV + 0x25000


def encoded_prefix(run, hevc):
    table, rows = (0x01593740, 7) if hevc else (0x015925C0, 6)
    run.put(WRITER, 'III', 1, 128, 0)
    written = 0
    # Follow the original field rows through the level byte. Skip the box size;
    # this replay writes only a prefix and does not know the final box length.
    for index in range(1, rows):
        _, _, _, _, callback, kind, count, offset = run.get(table + index * 32, '8I')
        run.put(STACK, 'I', count)
        run.call(callback or 0x011AB778, r0=WRITER, r1=MOV + 0x290 + offset, r2=OUTPUT + written, r3=kind)
        written += run.read('r0')
    assert written == run.get(WRITER + 8, 'I')[0] == (17 if hevc else 8)
    data = bytes(run.cpu.mem_read(OUTPUT, written))
    assert data[:4] == (b'hvcC' if hevc else b'avcC')
    return data[4:]


def copy_cached_params(run, hevc, marker):
    if hevc:
        # VPS/SPS fragments end immediately after general_level_idc. The PTL prefix
        # includes emulation-prevention bytes. No slice data or complete sets are supplied.
        ptl = bytes.fromhex('22 60 00 00 03 00 90 00 00 03 00 00 03 00') + bytes([marker])
        fragments = [
            (32, bytes.fromhex('40 01 0c 01 ff ff') + ptl),
            (33, bytes.fromhex('42 01 01') + ptl),
            (34, b'\x44\x01P'),
        ]
        offsets = [0x2C0, 0x2C0 + 0x40C, 0x2C0 + 2 * 0x40C]
    else:
        fragments = [(7, bytes((0x67, 100, 0, marker))), (8, b'\x68P')]
        offsets = [0x2A0, 0x2E4]
    # Feed one synthetic output fragment at a time to the native completion-side NAL cache.
    # Stack arguments model one length-prefixed, contiguous output range.
    nal = MOV + 0x26000
    run.put(CACHE, '4H', 0, 0, 0, 0)
    for index, (kind, fragment) in enumerate(fragments):
        run.cpu.mem_write(nal, len(fragment).to_bytes(4, 'big') + fragment)
        run.put(STACK, '14I', nal, 0, 1, 0, nal, 0, 0, 0, 0, 0, len(fragment) + 4, 0, 0, 1)
        run.call(0x012022C8 if hevc else 0x0120249C, r0=0, r1=0, r2=0, r3=0)
        assert run.read('r0') == 0 and run.get(CACHE, 'H') == (index + 1,)
        assert run.get(CACHE + 0x108 * index + 8, 'B') == (kind,)
    run.call(0x023403C4, 0x023404F8, r5=CTX, r11=STACK + 0x300)
    for offset, (_, fragment) in zip(offsets, fragments):
        assert run.get(MOV + offset - 2, 'H')[0] == len(fragment)
        assert bytes(run.cpu.mem_read(MOV + offset, len(fragment))) == fragment
    return [k for k, _ in fragments]


def exercise(segments, profile, hevc, quality, session_wh, marker):
    run = SessionRun(segments, profile)
    run.cpu.mem_map(MOV, 0x30000)
    run.put(CTX + 0x7674, 'I', FILE_CONTEXT)
    run.put(FILE_CONTEXT + 0x125B8, 'I', MOV)
    run.put(CTX + 0x8D9, 'BB', 8, 2)
    run.put(CTX + 0x8E2, 'BB', 1, 1)
    run.put(CTX + 0xCDC, 'B', quality)
    run.put(0x01B1DADC + 0x432, 'B', int(hevc))
    run.call(0x02331684, 0x023316A4, r4=CTX)
    run.call(0x0233D6F0, r0=CTX)
    row = run.read('r0')
    assert row == 0x028DCE1C + 64 * (quality - 1)
    run.put(SESSION + 0xA94, 'HH', *session_wh)
    run.call(0x0233E6B4, 0x0233E6BC, r8=CTX + 0xC000)
    run.call(0x0233E748, 0x0233E770, r4=MOV, r6=0)
    track_fields = run.get(MOV + 0xEC, '4H')
    assert track_fields == (3840, 0, 2160, 0)
    run.call(
        0x0233E890,
        0x0233EAB4 if hevc else 0x0233F5D8,
        r4=MOV,
        r5=CTX,
        r6=0,
        r8=CTX + 0xC000,
        r9=1,
        r11=STACK + 0x300,
    )
    sample_wh = run.get(MOV + 0x258, 'HH')
    assert sample_wh == (3840, 2160)
    before = encoded_prefix(run, hevc)
    types = copy_cached_params(run, hevc, marker)
    after = encoded_prefix(run, hevc)
    table_idc = run.get(row + 0x3C, 'B')[0]
    assert (before[-1], after[-1]) == ((table_idc, table_idc) if hevc else (0, marker))
    return dict(
        codec='HEVC' if hevc else 'AVC',
        quality=quality,
        mode_row=hex(row),
        session_wh=session_wh,
        mov_sample_entry_wh=sample_wh,
        track_header_wh=track_fields[::2],
        mode_table_hevc_idc=table_idc,
        synthetic_marker=marker,
        copied_nal_types=types,
        box_prefix_before_hex=before.hex(),
        box_prefix_after_hex=after.hex(),
        box_level_idc_before=before[-1],
        box_level_idc_after=after[-1],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    # The markers deliberately mirror the separately measured selector results.
    results = []
    for hevc, stock, full in ((False, (51, 51, 61), (60, 60, 61)), (True, (153, 156, 183), (180, 180, 183))):
        for quality in (1, 2, 3):
            for wh, markers in (((3840, 2160), stock), ((3882, 2912), full)):
                results.append(exercise(segments, profile, hevc, quality, wh, markers[quality - 1]))
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
