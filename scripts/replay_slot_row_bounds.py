"""Check stock GFX100S 2.13 slot ranges and two row-tagged reference copies.

The address-bank builder, lookup, and byte copy run original firmware instructions.
The per-row copy loop is an explicit test reader. This control does not execute
the recorder, reserve a production slot, or model physical DMA.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

from unicorn import arm_const as arm

from marker_frames import pattern, write_tagged_frame
from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu


def replay(segments):
    cpu = slot_cpu(segments)
    scratch = 0x70000000
    test_a, test_b, read_a, read_b = (0x48000000, 0x4A000000, 0x4C000000, 0x4E000000)
    for base, size in (
        (scratch, 0x10000),
        (0x02FEC000, 0x1000),
        (0x0350F000, 0x2000),
        (0x033CF000, 0x1000),
        (0x01B1D000, 0x2000),
    ):
        cpu.mem_map(base, size)

    def get(address, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(address, struct.calcsize('<' + fmt)))

    def call(entry, *args):
        for register, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2), args):
            cpu.reg_write(register, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, scratch + 0xF000)
        cpu.reg_write(arm.UC_ARM_REG_LR, scratch)
        cpu.emu_start(entry, scratch, count=150000)
        if cpu.reg_read(arm.UC_ARM_REG_PC) != scratch:
            raise RuntimeError(f'Unfinished ARM call {entry:#x}')
        return cpu.reg_read(arm.UC_ARM_REG_R0)

    bank = scratch + 0x1000
    cpu.mem_write(0x02FECD64, bytes([3]))
    call(0x0232CF20, bank - 0x10)
    # Read extents from the firmware's geometry record. The control creates
    # cropped slot images starting at synthetic row 0, with padding at right.
    (mode_row,) = get(0x028DE98D + 12 * 0xA1, 'B')
    row = 0x0275B60C + 58 * mode_row
    width, height = get(row + 0x20, '2H')
    pitch = (width + 127) // 128 * 128 * 2
    row_bytes = width * 2
    assert (width, height, pitch) == (3882, 2912, 7936)

    def lookup(address):
        return call(0x022950B8, address & 0xFFFFFFFF, address >> 32, 0x19)

    regions = []
    for slot in range(10):
        address, length = get(bank + 16 * slot, 'QI')
        record = lookup(address)
        allocation, allocation_length = get(record + 0x10, 'QI')
        end = allocation + allocation_length
        assert end == address + length
        first_full_rows, tail = divmod(length, pitch)
        assert (first_full_rows, tail) == (2424, 6016)
        assert lookup(address + first_full_rows * pitch - 1) == record
        assert lookup(end - 1) == record and lookup(end) != record
        assert lookup(address + first_full_rows * pitch + row_bytes - 1) != record
        last_byte = address + (height - 1) * pitch + row_bytes - 1
        assert lookup(last_byte) != record
        regions.append(
            dict(
                slot=slot,
                pixel_base=hex(address),
                owner=hex(record),
                record_bytes=allocation_length,
                available_from_pixel_base=length,
                whole_rows=first_full_rows,
                bytes_left_in_next_row=tail,
                first_outside=hex(end),
                owner_at_first_outside=hex(lookup(end)),
                shortfall_for_padded_frame=height * pitch - length,
            )
        )
    classes = []
    for category in (1, 3, 4, 5, 6, 7):
        record = call(0x02295D1C, category)
        assert get(record, 'I') == (category,)
        stage_width, stage_height = get(record + 0x28, 'II')
        denominator, numerator = get(record + 8, 'II')
        class_pitch = 2 * get(record + 0x88, 'I')[0]
        classes.append(
            dict(
                category=category,
                record=hex(record),
                stage_1_samples=stage_width,
                stage_1_rows=stage_height,
                stage_1_row_bytes=stage_width * numerator // denominator,
                stage_1_pitch=class_pitch,
            )
        )
    assert [c['stage_1_rows'] for c in classes] == [8749, 6384, 2208, 2208, 2208, 2208]
    span = height * pitch
    stored = height * row_bytes
    for buf, size in ((test_a, span), (test_b, span), (read_a, stored), (read_b, stored)):
        cpu.mem_map(buf, (size + 4096 + 4095) & ~4095)
        cpu.mem_write(buf + size, b'after-image')

    # Each 16-bit word is a unique frame/row tag within these two frames.
    # Distinct eight-byte edge tags detect pixel or byte shifts within each row.
    def copy_rows(src, dst):
        for y in range(height):
            call(0x012B9FBC, dst + y * row_bytes, src + y * pitch, row_bytes)

    def verify(dst, frame):
        contents = bytes(cpu.mem_read(dst, stored))
        wrong = [y for y in range(height) if contents[y * row_bytes : (y + 1) * row_bytes] != pattern(frame, y)]
        return wrong, sha256(contents).hexdigest()

    write_tagged_frame(cpu, test_a, pitch, 1)
    write_tagged_frame(cpu, test_b, pitch, 2)
    copy_rows(test_a, read_a)
    copy_rows(test_b, read_b)
    a_errors, a_hash = verify(read_a, 1)
    b_errors, b_hash = verify(read_b, 2)
    assert not a_errors and not b_errors
    # Reuse A only after its first reader has completed. Then deliberately
    # request frame A again to measure whether the checker detects a stale read.
    write_tagged_frame(cpu, test_a, pitch, 2)
    assert verify(read_a, 1) == ([], a_hash)
    copy_rows(test_a, read_a)
    stale_rows, _ = verify(read_a, 1)
    assert stale_rows == list(range(height))
    # Swap two input rows; matching only frame identity or first/last row would miss it.
    cpu.mem_write(test_b + 37 * pitch, pattern(2, 38))
    cpu.mem_write(test_b + 38 * pitch, pattern(2, 37))
    copy_rows(test_b, read_b)
    swapped_rows, _ = verify(read_b, 2)
    assert swapped_rows == [37, 38]
    for buf, size in ((test_a, span), (test_b, span), (read_a, stored), (read_b, stored)):
        assert bytes(cpu.mem_read(buf + size, 11)) == b'after-image'
    return dict(
        route=3,
        active=[width, height],
        pitch=pitch,
        useful_row_bytes=row_bytes,
        slots=regions,
        recorder_geometry_classes=classes,
        synthetic_reference=dict(
            reader='test row loop calling stock 0x012B9FBC',
            independently_addressed_frames=2,
            matched_rows=[height, height],
            copied_bytes_per_frame=stored,
            before_reuse_hashes=[a_hash, b_hash],
            stale_rows_after_reuse=len(stale_rows),
            deliberately_swapped_rows_detected=swapped_rows,
        ),
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, _ = read_segments_and_profile(parser.parse_args().dat)
    print(json.dumps(replay(segments), indent=2))
