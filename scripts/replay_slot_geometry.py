"""Trace GFX100S 2.13 route-3 slot geometry from the selected ROM row to all ten slots.

Use --dat as in replay_recorder_next_slot.py. The control cases replace only the
32-byte selected rectangle row in emulated memory after generating the address
bank. The run stops before CCDIF submission and does not provide pixel data.
"""

import argparse
import json
from pathlib import Path
import struct

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu


DESCRIPTOR = 0x02DA39F0
SCRATCH = 0x70000000
GEOMETRY = 0x0275B1EC
MODE_ROWS = 0x028DE98C
SLOT_FIELDS = (8, 12, 16, 20, 32, 36, 40, 44)
DESC_FIELDS = (0x18, 0x1C, 0x20, 0x50, 0x54, 0x58)
ACTIVE = (0, 0, 2912, 3882)
EMPTY = (0, 0, 0, 0)


def replay(segments, profile, label, mode, replace):
    cpu = slot_cpu(segments)
    for addr, size in (
        (0x018C3000, 4096),
        (0x04E08000, 0x72000),
        (0x02DA3000, 0x3000),
        (0x033CF000, 4096),
        (0x03505000, 4096),
        (0x0350F000, 0x2000),
        (0x03517000, 0x2000),
        (0x03440000, 0x2000),
        (0x02FEC000, 4096),
        (0x01B1D000, 0x2000),
        (0x0343E000, 0x2000),
        (SCRATCH, 0x30000),
    ):
        cpu.mem_map(addr, size)
    cpu.mem_write(0x04E08000, bytes(profile))

    def get(addr, fmt='I'):
        return struct.unpack('<' + fmt, cpu.mem_read(addr, struct.calcsize('<' + fmt)))

    def put(addr, fmt, *values):
        cpu.mem_write(addr, struct.pack('<' + fmt, *values))

    def reg(name):
        return cpu.reg_read(getattr(arm, 'UC_ARM_REG_' + name))

    def mutex(machine, addr, size, user):
        machine.reg_write(arm.UC_ARM_REG_PC, reg('LR'))

    for addr in (0x01328EE4, 0x01328F1C):
        cpu.hook_add(unicorn.UC_HOOK_CODE, mutex, begin=addr, end=addr)

    stop = SCRATCH + 0x2F000

    def run(entry, end, *values):
        for register, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1), values):
            cpu.reg_write(register, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, SCRATCH + 0x2E000)
        cpu.reg_write(arm.UC_ARM_REG_LR, stop)
        cpu.emu_start(entry, end, count=200000)
        if reg('PC') != end:
            raise RuntimeError(f'{entry:#x} stopped at {reg("PC"):#x}')

    put(0x018C3CF0, 'I', 0x04E08000)
    put(0x02FECD64, 'B', 3)
    bank = SCRATCH + 0x1000
    run(0x0232CF20, stop, bank - 0x10)
    run(0x024D0564, stop, bank, mode)
    put(0x035059C0, 'B', 1)
    put(0x0350FD60, 'B', mode)
    count, slots = get(0x02DA5730, '2I')
    assert count == 10
    row, kind, _, flags = get(MODE_ROWS + mode * 12 + 1, '3BH')
    address = GEOMETRY + 32 * row
    original = get(address, '8I')
    if replace is not None:
        put(address, '8I', *replace)
    expected = get(address, '8I')
    cpu.mem_write(DESCRIPTOR, b'\xa5' * 0x60)
    writes, slots_written, divisions, calls = {}, {}, [], {}

    def field_write(machine, access, addr, size, value, user):
        if addr - DESCRIPTOR in DESC_FIELDS:
            writes[addr - DESCRIPTOR] = hex(reg('PC'))
        if slots <= addr < slots + 64 * count:
            slot, offset = divmod(addr - slots, 64)
            if offset in SLOT_FIELDS:
                slots_written.setdefault(slot, {})[offset] = hex(reg('PC'))

    for start, end in ((DESCRIPTOR, DESCRIPTOR + 0x5F), (slots, slots + 64 * count - 1)):
        cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, field_write, begin=start, end=end)

    def record(machine, pc, size, user):
        bp = reg('R11')
        if pc == 0x024D3F60:
            calls['initial_rect'] = get(bp - 0x24, '4I')
        elif pc == 0x024D3F68:
            calls['special_rows_26_to_28'] = reg('R0')
        elif pc == 0x024D416C:
            calls['selected_second_pool'] = True
        elif pc == 0x0239AC38:
            calls['row_address_read'] = hex(reg('R12'))
        elif pc == 0x024D3FAC:
            calls['local_rectangles'] = get(bp - 0x24, '4I') + get(bp - 0x8C, '4I')
        elif pc == 0x024D3FB4:
            calls['class3_low_nibble6'] = reg('R0')
        elif pc == 0x024D4200:
            calls['secondary_literal_stride_path'] = True
        elif pc in (0x024D41FC, 0x024D4238, 0x024D426C):
            denom = reg('R12' if pc == 0x024D426C else 'R7')
            divisions.append([hex(pc), reg('R0'), denom])

    for addr in (
        0x024D3F60,
        0x024D3F68,
        0x024D416C,
        0x0239AC38,
        0x024D3FAC,
        0x024D3FB4,
        0x024D41FC,
        0x024D4200,
        0x024D4238,
        0x024D426C,
    ):
        cpu.hook_add(unicorn.UC_HOOK_CODE, record, begin=addr, end=addr)
    run(0x024D3ED4, 0x024D4328, mode)

    assert calls['row_address_read'] == hex(address) and tuple(calls['local_rectangles']) == expected
    assert calls['selected_second_pool'] and not calls['special_rows_26_to_28']
    assert bool(calls.get('secondary_literal_stride_path')) == (mode == 0x5E)
    assert writes == {
        0x18: '0x24d4018',
        0x1C: '0x24d4018',
        0x20: '0x24d401c',
        0x50: '0x24d4058',
        0x54: '0x24d4058',
        0x58: '0x24d405c',
    }
    slot_values = [get(slots + field)[0] for field in SLOT_FIELDS]
    assert len(slots_written) == count
    for i in range(count):
        assert sorted(slots_written[i]) == list(SLOT_FIELDS)
        assert slot_values == [get(slots + 64 * i + off)[0] for off in SLOT_FIELDS]
    dims = [get(DESCRIPTOR + off)[0] for off in DESC_FIELDS]
    h0, w0, h1, w1 = expected[2], expected[3], expected[6], expected[7]
    assert dims == [
        h0,
        w0,
        ((w0 + 127) // 128) * 256 if h0 else 0,
        h1,
        w1,
        8192 if mode == 0x5E else (((w1 + 127) // 128) * 256 if h1 else 0),
    ]
    return dict(
        case=label,
        mode=hex(mode),
        mode_type=kind,
        mode_flags=hex(flags),
        row=row,
        stock_rom=original,
        input_rectangles=expected,
        trace=calls,
        stride_divisions=divisions,
        desc_height_width_pitch=dims,
        descriptor_stores=writes,
        slots_written=count,
        slot_height_width_aligned=slot_values,
        per_slot_stores=slots_written[0],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    cases = [
        ('stock_4k', 0x5E, None),
        ('stock_a1', 0xA1, None),
        ('control_a1_secondary_only', 0xA1, EMPTY + ACTIVE),
        ('control_a1_primary_only', 0xA1, ACTIVE + EMPTY),
        ('control_5e_zero_both_rectangles', 0x5E, EMPTY + EMPTY),
    ]
    print(json.dumps([replay(segments, profile, *case) for case in cases], indent=2))


if __name__ == '__main__':
    main()
