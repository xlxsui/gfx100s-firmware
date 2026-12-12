"""Extract UHD 23.98 encoder startup control and frame-parameter messages from GFX100S 2.13 ARM code.

The harness supplies allocated driver RAM, selects the recorder's settings fields,
acknowledges ancillary RTOS notifications and records the original software ring writes.
No codec or physical device executes here.
"""

import argparse
import json
from pathlib import Path

import unicorn
from replay_encoder_session import CONFIG, SESSION, SessionRun
from replay_worker_returns import CTX, STACK
from replay_movie_events import read_segments_and_profile

DRIVER = 0x71000000
PARAM_CONFIG = 0x02A44824


def read_messages(run, address, writer):
    end = run.get(writer + 2, 'H')[0]
    position = 0
    packets = []
    while position < end:
        code, size = run.get(address + 4 * position, '2H')
        words = (size + 3) // 4
        assert position + 1 + words <= end
        packets.append(dict(code=hex(code), data=list(run.get(address + 4 * (position + 1), f'{words}I'))))
        position += 1 + words
    return packets


def session_options(segments, profile, codec, quality, gop_setting):
    run = SessionRun(segments, profile)
    run.cpu.mem_map(DRIVER, 0x10000)
    # Session/control, firmware MMIO sink, scratch buffer, ring memories and producer/consumer indices.
    for pointer, offset in (
        (0x01A3D20C, 0),
        (0x01C7C008, 0x1000),
        (0x01B08FD0, 0x2000),
        (0x01CF73E8, 0x3000),
        (0x01BFFF48, 0x4000),
        (0x01D07F3C, 0x5000),
        (0x01BF6948, 0x6000),
        (0x01C48CB8, 0x7000),
        (0x01C5EF8C, 0x8000),
        (0x01A305C8, 0x9000),
    ):
        run.put(pointer, 'I', DRIVER + offset)
    for debug in (0x01208710, 0x012087D4):
        run.simple[debug] = 0
        run.cpu.hook_add(unicorn.UC_HOOK_CODE, run.hook, begin=debug, end=debug)

    run.put(CTX + 0x8D9, 'BB', 8, 2)  # UHD
    run.put(CTX + 0x8E2, 'BB', 1, 1)  # normal-speed capture and playback
    run.put(CTX + 0xCDC, 'BB', quality, gop_setting)
    run.put(0x01B1DADC + 0x432, 'B', int(codec == 'H.265'))
    run.call(0x02331684, 0x023316A4, r4=CTX)
    run.call(0x0233D554, 0x0233D640, r0=CTX)
    row = run.read('r5')
    run.call(0x0233D554, r0=CTX)
    assert run.get(SESSION + 0xA94, 'HH') == (3840, 2160)
    run.put(SESSION + 0xAF0, 'B', 0x1C)
    run.put(STACK, 'I', 3)
    run.call(0x02336DB8, r0=0, r1=SESSION, r2=0, r3=0)
    run.call(0x0233B110, 0x0233B298, r4=CTX, r6=CTX + 0x7000)
    run.call(0x01201E6C, r0=0, r1=CONFIG, r2=0x0233A3A4)
    assert run.read('r0') == 0
    run.call(0x01203148, 0x01203494)
    run.call(0x0233B764, 0x0233B4F8, r4=CTX)
    run.call(0x01202138, r0=PARAM_CONFIG, r1=0x0233A37C)
    assert run.read('r0') == 0
    run.call(0x012035FC, 0x01203660)
    run.call(0x01206440)
    run.call(0x012062E8)
    run.call(0x01205C98)
    options = read_messages(run, DRIVER + 0x4000, DRIVER + 0x6000)
    parameters = read_messages(run, DRIVER + 0x5000, DRIVER + 0x8000)
    indices = [m['data'][0] for m in options if m['code'] == '0x3f2']
    assert indices == ([1, 16, 38, 5] if codec == 'H.264' else [1, 16, 5])
    assert options[-1] == dict(code='0x3e9', data=[])
    assert [m['data'][0] for m in parameters] == [9, 10, 15]
    q16 = parameters[0]['data'][1]
    mode, bps = parameters[1]['data'][1:]
    expected_mode = 3 if quality == 3 and (codec == 'H.264' or not gop_setting) else 1
    assert q16 == 0x17FAE1 and mode == expected_mode
    assert bps == [101711872, 203423744, 406847488][quality - 1]
    assert options[1]['data'] == [16, 11 if gop_setting else 0]
    return dict(
        codec=codec,
        quality_field=quality,
        gop_field=gop_setting,
        format_record=hex(row),
        fps_q16=q16,
        rc_mode=mode,
        bitrate_bps=bps,
        command_ring=options,
        parameter_ring=parameters,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(cli.parse_args().dat)
    print(
        json.dumps(
            [
                session_options(segments, profile, codec, quality, gop)
                for codec in ('H.264', 'H.265')
                for quality in (1, 2, 3)
                for gop in (0, 1)
            ],
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
