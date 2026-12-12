"""Replay the 2.13 movie format lookup, surface registration and VPU session handoff.

Both original encoder-program headers are checked in the user's input file.
The optional 2912-line cases change session geometry in emulator RAM only.
The RTOS wake is acknowledged without executing either video processor program.
"""

import argparse
import json
from pathlib import Path

import unicorn

from replay_movie_events import read_segments_and_profile
from replay_worker_returns import CTX, ORIGIN, STACK, Replay

SESSION = ORIGIN + 0x21000
CONFIG = 0x02A44860
REGISTERED = 0x01B08E28
PROGRAM_BASE = 0x00CA0000
PROGRAM_FILE_OFFSET = 0x02C60274


class SessionRun(Replay):
    def __init__(self, segments, profile):
        super().__init__(segments)
        self.cpu.mem_map(0x78B06000, 0x2000)
        self.cpu.mem_map(0x04E08000, len(profile))
        self.cpu.mem_write(0x04E08000, bytes(profile))
        self.put(0x018C3CF0, "I", 0x04E08000)
        for pc in (0x012B6834, 0x012B6884, 0x01209474):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)
        self.put(0x02FECD64, 'B', 3)
        self.put(CTX + 0x7670, 'I', SESSION)
        self.call(0x02293FDC)

    def hook(self, cpu, pc, size, data):
        if pc == 0x02294CDC:
            return  # Run the actual camera pool allocator.
        if pc in (0x012B6834, 0x012B6884, 0x01209474):
            cpu.reg_write(self.reg('r0'), 0)
            cpu.reg_write(self.reg('pc'), self.read('lr'))
            return
        super().hook(cpu, pc, size, data)


def exercise(segments, profile, programs, aspect, codec_flag, geometry_control=None):
    run = SessionRun(segments, profile)
    run.put(CTX + 0x8D9, 'BB', 8, aspect)
    run.put(CTX + 0x8E2, 'B', 1)
    run.put(CTX + 0xCDC, 'B', 1)
    run.put(0x01B1DADC + 0x432, 'B', codec_flag)
    run.call(0x02331684, 0x023316A4, r4=CTX)
    assert run.get(CTX + 0xC8C0, '3B') == (8, aspect, codec_flag)
    run.call(0x0233D554, 0x0233D640, r0=CTX)
    row = run.read('r5')
    stock = run.get(SESSION + 0xA94, 'HH')
    assert stock == (3840 if aspect == 2 else 4096, 2160)
    run.put(SESSION + 0xAF0, 'B', 0x1C)
    run.put(STACK, 'I', 3)  # Allocation phase for recorder session resources.
    run.call(0x02336DB8, r0=0, r1=SESSION, r2=0, r3=0)
    (pool_pitch,) = run.get(SESSION + 0x264, 'I')
    assert pool_pitch == 11008
    if geometry_control:
        width, height, supplied_pitch = geometry_control
        run.put(SESSION + 0xA94, 'HH', width, height)
        run.put(SESSION + 0x264, 'I', supplied_pitch)
    run.call(0x0233B110, 0x0233B298, r4=CTX, r6=CTX + 0x7000)
    run.call(0x01201E6C, r0=0, r1=CONFIG, r2=0x0233A3A4)
    assert run.read('r0') == 0
    assert run.cpu.mem_read(CONFIG, 400) == run.cpu.mem_read(REGISTERED, 400)
    height, width, pitch_samples, layout = run.get(REGISTERED, '4I')
    (program,) = run.get(REGISTERED + 0x10, 'Q')
    (size,) = run.get(REGISTERED + 0x178, 'I')
    regions = [a for a in run.get(REGISTERED + 0x78, '32Q') if a]
    assert len(regions) == 22 and all(a == regions[0] + i * size for i, a in enumerate(regions))
    offset = program - PROGRAM_BASE + 8
    assert 8 <= offset < len(programs)
    name = programs[offset : offset + 48].split(b'\0', 1)[0].decode('ascii').rstrip()
    expected_width, expected_height, expected_pitch = geometry_control or (*stock, pool_pitch)
    assert (width, height, pitch_samples, layout) == (expected_width, expected_height, expected_pitch // 2, 1)
    assert run.get(REGISTERED + 0x188, 'I') == (1 - codec_flag,)
    codec = 'H.265' if codec_flag else 'H.264'
    assert codec in name
    program_start = program - PROGRAM_BASE
    program_body = programs[program_start : program_start + 0x11000]
    height_message = program_body.index(b'visible_frame_height too large\0')
    return dict(
        codec=codec,
        visible_height_diagnostic_offset_in_program=hex(height_message),
        stock_format_table_row=hex(row),
        stock_selected_wh=stock,
        emulator_geometry_override=geometry_control,
        registered_wh=[width, height],
        registered_pitch_samples=pitch_samples,
        layout_mode=layout,
        firmware_address=hex(program),
        firmware_header=name,
        codec_key=run.get(REGISTERED + 0x188, 'I')[0],
        registered_surface_count=len(regions),
        first_two_physical_addresses=[hex(a) for a in regions[:2]],
        surface_capacity_bytes=size,
        host_registration_return_code=0,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    dat = parser.parse_args().dat
    segments, profile = read_segments_and_profile(dat)
    with dat.open('rb') as f:
        f.seek(PROGRAM_FILE_OFFSET)
        programs = bytes(v ^ 0xFF for v in f.read(0x68000 + 0x11000))
    cases = [exercise(segments, profile, programs, aspect, flag) for aspect in (2, 7) for flag in (0, 1)]
    for flag in (0, 1):
        cases.extend(
            exercise(segments, profile, programs, 2, flag, (3882, 2912, pitch)) for pitch in (11008, 7936)
        )
    print(json.dumps(cases, indent=2))


if __name__ == '__main__':
    main()
