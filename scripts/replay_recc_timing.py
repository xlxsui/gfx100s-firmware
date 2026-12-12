"""Replay GFX100S 2.13's native stage profiler using explicitly supplied clocks.

The two stages and the nested RECC trace tags execute separately. This verifies
the firmware's observables and threshold, without timing any image processing.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from unicorn import arm_const as arm
from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu


def replay(segments):
    cpu = slot_cpu(segments)
    ctx, stats, file_info = 0x70000000, 0x70010000, 0x70020000
    trace, stack, stop = 0x70040000, 0x70070000, 0x7007F000
    cpu.mem_map(ctx, 0x80000)
    cpu.mem_map(0x019F8000, 0x1000)
    cpu.mem_map(0x01A3F000, 0x1000)

    def word(address, value):
        cpu.mem_write(address, struct.pack('<I', value))

    def words(address, count=1):
        return struct.unpack(f'<{count}I', cpu.mem_read(address, 4 * count))

    def cstring(address):
        return bytes(cpu.mem_read(address, 120)).split(b'\0')[0].decode('ascii')

    def return_value(value=0):
        cpu.reg_write(arm.UC_ARM_REG_R0, value)
        cpu.reg_write(arm.UC_ARM_REG_PC, cpu.reg_read(arm.UC_ARM_REG_LR))

    def call(pc, *args, until=stop):
        for reg, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2), args):
            cpu.reg_write(reg, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, stack)
        cpu.reg_write(arm.UC_ARM_REG_LR, stop)
        cpu.emu_start(pc, until, count=5000)
        assert cpu.reg_read(arm.UC_ARM_REG_PC) == until, hex(pc)

    now_ms = 0
    lines = []

    def clock(cpu, pc, size, _):
        word(cpu.reg_read(arm.UC_ARM_REG_R0), now_ms)
        return_value()

    def coarse(cpu, pc, size, _):
        word(cpu.reg_read(arm.UC_ARM_REG_R0), now_ms // 10)
        return_value()

    def fine(cpu, pc, size, _):
        assert cpu.reg_read(arm.UC_ARM_REG_R0) == 7
        # An arbitrary countdown value for timer 7. No tick frequency is assumed.
        word(cpu.reg_read(arm.UC_ARM_REG_R1), 10000 - now_ms % 10)
        return_value()

    def debug_setting(cpu, pc, size, _):
        assert cpu.reg_read(arm.UC_ARM_REG_R0) == 0x100005
        return_value(1)

    def collect_line(cpu, pc, size, _):
        fmt = cstring(cpu.reg_read(arm.UC_ARM_REG_R1))
        assert 'Frame=' in fmt and 'start=%10d(ms)' in fmt
        name, elapsed, start, end = words(cpu.reg_read(arm.UC_ARM_REG_SP), 4)
        lines.append(
            dict(
                file=cpu.reg_read(arm.UC_ARM_REG_R2),
                frame_field=cpu.reg_read(arm.UC_ARM_REG_R3),
                name=cstring(name),
                elapsed_ms=elapsed,
                start_ms=start,
                end_ms=end,
            )
        )
        return_value()

    for pc, handler in (
        (0x012B7254, clock),
        (0x012B720C, coarse),
        (0x0005A7BC, fine),
        (0x012E40F4, debug_setting),
        (0x0119E224, collect_line),
    ):
        cpu.hook_add(unicorn.UC_HOOK_CODE, handler, begin=pc, end=pc)

    cpu.mem_write(ctx + 0x8E2, b'\x01')
    word(ctx + 0x7670, stats)
    word(ctx + 0x7674, file_info)
    word(file_info + 0x123A0, 9)
    word(0x019F8170, 1)
    word(0x01A3F2A8, trace)

    cases = [(101, 0x0B, 100, 140), (101, 0x0C, 140, 144), (102, 0x0B, 150, 191), (102, 0x0C, 191, 197)]
    for frame, state, start_ms, end_ms in cases:
        word(ctx + 0xC8E8, frame)
        now_ms = start_ms
        call(0x02337E4C, ctx, state, 0)
        if state == 0x0B:
            # Execute the actual call sites with separately chosen clock values.
            now_ms = start_ms + 2
            call(0x022B7D18, until=0x022B7D24)
            now_ms = end_ms - 2
            call(0x022B7D88, until=0x022B7D94)
        now_ms = end_ms
        call(0x02337E4C, ctx, state, 1)
    assert [line['name'] for line in lines] == ['PROC_RAW', 'PROC_META_PARAM'] * 2
    assert [(x['frame_field'], x['elapsed_ms']) for x in lines] == [(101, 40), (101, 4), (102, 41), (102, 6)]
    expected_tags = [0x0602A600, 0x06023320, 0x16023320, 0x1602A600, 0x0602A700, 0x1602A700] * 2
    count = words(trace + 0x20)[0]
    events = [words(trace + 0x24 + 12 * i, 3) for i in range(count)]
    assert [row[0] for row in events] == expected_tags
    stage_max = words(stats + 0xE8C, 2)
    stage_threshold_count = words(stats + 0xEC4, 2)
    assert stage_max == (41, 6) and stage_threshold_count == (1, 0)

    # The logger reads its Frame field when formatting the end record.
    word(ctx + 0xC8E8, 103)
    now_ms = 201
    call(0x02337E4C, ctx, 0x0B, 0)
    word(ctx + 0xC8E8, 104)
    now_ms = 204
    call(0x02337E4C, ctx, 0x0B, 1)
    assert lines[-1]['frame_field'] == 104

    # The same worker's next message, 0x12A0 / state 0x0D, calls the HDMI RAW
    # metadata writer using its job context. Check its ROM diagnostic identity.
    cpu.reg_write(arm.UC_ARM_REG_R9, ctx)
    word(ctx + 0x1B34, file_info)
    word(ctx + 0xC380, stats)
    call(0x023398C8, until=0x022B4638)
    assert cpu.reg_read(arm.UC_ARM_REG_R0) == ctx
    assert cpu.reg_read(arm.UC_ARM_REG_R1) == file_info and cpu.reg_read(arm.UC_ARM_REG_R2) == stats
    metadata_name = cstring(0x02737740)
    assert metadata_name == 'recfCreateHdmiRawMetadata 07'

    return dict(
        metadata_after_return=dict(worker_call='0x023398DC', entry='0x022B4638', diagnostic=metadata_name),
        scope='Original stage/trace writers, supplied timestamps and context, no DMA or scheduler.',
        stage_lines=lines[:4],
        reassigned_frame_label_control=lines[-1],
        trace_format=['tag', 'timer7_test_value', 'coarse_test_value'],
        trace_records=[[f'0x{tag:08X}', timer, coarse] for tag, timer, coarse in events],
        stage_max_ms=list(stage_max),
        stage_threshold_counts=list(stage_threshold_count),
        clock_threshold_ms=41,
        requested_period_ms='1001/24',
        two_slot_period_ms='1001/12',
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    segments, _ = read_segments_and_profile(parser.parse_args().dat)
    print(json.dumps(replay(segments), indent=2))
