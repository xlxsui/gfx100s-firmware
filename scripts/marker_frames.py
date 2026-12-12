"""Independent synthetic row oracle for the 3882 x 2912 reference experiment."""

from hashlib import sha256
import struct

from unicorn import arm_const as arm

WIDTH = 3882
HEIGHT = 2912
ACTIVE_BYTES = WIDTH * 2
PITCH = 7936
GUARD = b'after-image'


def pattern(frame, y):
    tag = (frame << 12) | y
    return (
        struct.pack('<IHH', 0x524F574C, frame, y)
        + struct.pack('<H', tag) * (WIDTH - 8)
        + struct.pack('<HHI', y, frame, 0x524F5752)
    )


def write_tagged_frame(cpu, address, pitch, frame_number):
    """Model a device write to a test-owned, preallocated source image."""
    assert pitch >= ACTIVE_BYTES and frame_number in (1, 2)
    padding = b'\xa9' * (pitch - ACTIVE_BYTES)
    cpu.mem_write(address, b''.join(pattern(frame_number, y) + padding for y in range(HEIGHT)))


def read_tagged_frame(cpu, slot, descriptor, frame_number):
    """Run a harness-initiated native row copy and compare every active byte."""
    address = descriptor['address']
    if isinstance(address, str):
        address = int(address, 0)
    pitch, row_bytes, rows = (descriptor[field] for field in ('pitch', 'row_bytes', 'rows'))
    assert (pitch, row_bytes, rows) == (PITCH, ACTIVE_BYTES, HEIGHT)
    assert frame_number in (1, 2) and descriptor['span'] == pitch * rows
    dest = 0x50000000 + frame_number * 0x02000000
    stored = rows * row_bytes
    end = (stored + 4095) & ~4095
    cpu.mem_map(dest, end + 0x3000)
    cpu.mem_write(dest + stored, GUARD)
    stop = dest + end + 0x1000
    saved = cpu.context_save()
    try:
        for y in range(rows):
            for register, value in (
                (arm.UC_ARM_REG_R0, dest + y * row_bytes),
                (arm.UC_ARM_REG_R1, address + y * pitch),
                (arm.UC_ARM_REG_R2, row_bytes),
                (arm.UC_ARM_REG_SP, stop + 0x1000),
                (arm.UC_ARM_REG_LR, stop),
            ):
                cpu.reg_write(register, value)
            cpu.emu_start(0x012B9FBC, stop, count=150000)
            assert cpu.reg_read(arm.UC_ARM_REG_PC) == stop
        contents = bytes(cpu.mem_read(dest, stored))
        mismatches = [
            y for y in range(rows) if contents[y * row_bytes : (y + 1) * row_bytes] != pattern(frame_number, y)
        ]
        assert not mismatches and bytes(cpu.mem_read(dest + stored, len(GUARD))) == GUARD
        return dict(
            slot=slot,
            frame=frame_number,
            matched_rows=rows,
            checked_bytes=stored,
            saved_copy_address=hex(dest),
            sha256=sha256(contents).hexdigest(),
            reader='test loop calling firmware 0x012B9FBC',
        )
    finally:
        cpu.context_restore(saved)
