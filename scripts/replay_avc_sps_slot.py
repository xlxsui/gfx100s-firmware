"""Carry a real GFX100S AVC frame message through level selection and slot copying."""

import struct

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_level_selection import PACKET, RETURN, run_selector

STATE = LOAD_BASE + 0x4AC08
FRAME = 0x4A720
GLOBAL = LOAD_BASE + 0x461FC
SLOT_DESC = 0x47588


def read_bytes(m, address, length):
    return bytes(m.get(address + offset, 1) for offset in range(length))


def transfer(program, decode, host, frame, serial=0, picture_workspace=0x690000):
    """Return the machine and the original producer payload, or retry status 8 for a denied workspace.

    serial and the picture-workspace allocator return are independent controls.
    0xBB9 and the two option rings come from the native ARM recorder back end.
    """
    m = LevelMachine(program, decode)
    # Empty private RAM, worker records and documented hardware inputs for this simulation.
    for addr, size in ((0x40000, 0xC200), (PACKET, 0x110)):
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    for addr, size in ((0xFF000000, 0x1020), (0xFF010000, 0x20), (0xFF02B000, 0x100), (0xFF1F8000, 0x40)):
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0)
    m.run(0x0F45, 0x1007)
    assert m.get(STATE + 8, 2) == 0xB4 and m.get(GLOBAL + 0x4C, 4) == STATE + 8
    h, w = struct.unpack_from('<HH', frame, 0x14)
    result = run_selector(
        program,
        decode,
        w,
        h,
        host['fps_q16'],
        host['rc_mode'],
        host['bitrate_bps'],
        host['command_ring'],
        host['parameter_ring'],
        packet=frame,
        machine=m,
        state=STATE,
    )
    # The packet is queue-item +12; the original parsing range uses that same layout.
    for i, byte in enumerate(frame):
        m.put(FRAME + 12 + i, 1, byte)
    # For the first ring item the native address calculation uses entry zero.
    m.put(0x640000 + 0x34, 4, 0)
    m.regs.update(sp=0x640000, r12=GLOBAL)
    m.run(0x1848E, 0x184B3)
    assert m.get(GLOBAL + 0x3518, 4) == FRAME
    # Apply input flags/format and non-rotated geometry fresh, including 0x11d type.
    m.regs.update(r13=STATE, r0=FRAME)
    m.run(0x184BB, 0x1852F)
    m.run(0x18584, 0x1891F)
    # Finish sequence setup using the original selected level.
    m.regs.update(r13=STATE, r7=m.get(LOAD_BASE + 0x461CC + 2, 1), lr=LOAD_BASE + RETURN)
    m.run(0x6C41, {0x6D89, 0x6DA3, 0x6D9E})
    m.regs.update(r13=STATE)
    m.run(0x185BA, 0x18928)
    assert m.get(STATE + 4, 4) == LOAD_BASE + 0x17D23
    # The serial comes from the recorder frame counter. Free slot queue and completion ack are controls.
    m.put(GLOBAL + 0x44, 4, serial)
    m.put(0xFF000104, 4, serial)
    m.regs.update(r0=STATE, lr=LOAD_BASE + RETURN)
    pc = 0x17D23
    hooks = {0x28F2: 'heap_reservation', 0x271C: 'resize_reservation', 0x297D: 'picture_workspace'}
    # Controlled core ID zero, interrupts masked and control writes acknowledged.
    core_reads = {0xB220: 'r3', 0x11CE1: 'r11', 0x11D1A: 'r3', 0x719: 'r12'}
    ctrl_writes = {0xB1FB, 0xB248, 0x11D2A, 0x758, 0x3550, 0x60BB}
    special = core_reads.keys() | ctrl_writes
    seen = []
    reservations = {}
    stops = {
        0x4BEC,
        0x4CC9,
        0x4D55,
        0x4E32,
        0x4FC9,
        0x503D,
        0x5041,
        0x5135,
        0x5326,
        0x537D,
        0x5EDC,
        0x5EE1,
        0x607B,
        0x61EC,
        0x17D36,
        0x17D58,
    }
    slot = serial & 15
    dest = SLOT_DESC + 0x324 * slot
    boundaries = stops | hooks.keys() | special
    slot_at_copy = None
    while pc != 0x17D58:
        m.run(pc, boundaries - {pc}, budget=20000)
        pc = m.exit_pc
        if pc == 0x5041:
            slot_at_copy = read_bytes(m, dest, 64)
            assert slot_at_copy == read_bytes(m, STATE + 0x120, 64)
        if pc in special:
            if pc in core_reads:
                m.regs[core_reads[pc]] = 0
            pc += m.decode(pc)[0]
        elif pc in hooks:
            if pc == 0x271C:
                m.regs['r0'] = 0x680000
            if pc == 0x297D:
                m.regs['r0'] = picture_workspace
            reservations[hooks[pc]] = reservations.get(hooks[pc], 0) + 1
            pc = m.regs['lr'] - LOAD_BASE
        else:
            seen.append(hex(pc))
    assert slot_at_copy is not None
    fields = dict(
        slot=slot,
        slot_address=hex(dest),
        frame_flags=hex(struct.unpack_from('<I', frame, 0x10)[0]),
        mb_wh=struct.unpack_from('<HH', slot_at_copy, 0x0C),
        visible_wh=struct.unpack_from('<HH', slot_at_copy, 0x10),
        aligned_wh=struct.unpack_from('<HH', slot_at_copy, 0x2C),
        level_idc=slot_at_copy[0x38],
        profile_idc=m.get(0x47631 + slot * 0x324, 1),
        return_code=m.regs['r0'],
        executed_pc_offsets=seen,
        allocator_calls=reservations,
    )
    assert fields['visible_wh'] == (w, h) and fields['level_idc'] == result['level_idc']
    if not picture_workspace:
        assert m.regs['r0'] == 8 and '0x607b' not in seen and m.get(STATE + 4, 4) == LOAD_BASE + 0x17D23
        return m, fields
    assert m.regs['r0'] == 0
    assert m.get(STATE + 4, 4) == LOAD_BASE + 0x17673
    m.regs['r0'] = STATE
    m.run(0x17673, 0x176AB)
    assert m.get(STATE + 4, 4) == LOAD_BASE + 0x17BF0
    m.regs['r0'] = STATE
    m.run(0x17BF0, 0x17D21)
    addr = m.get(STATE + 0x34, 4)
    assert addr == picture_workspace and read_bytes(m, addr, 64) == slot_at_copy
    job_len = m.get(STATE + 8, 2)
    assert job_len == 0xB4
    transport = read_bytes(m, STATE + 8, job_len)
    fields.update(
        callback=hex(m.get(STATE + 4, 4) - LOAD_BASE),
        job_payload_hex=transport.hex(),
        job_address=hex(STATE),
        job_len=job_len,
        scratch_address=hex(addr),
        desc_hex=slot_at_copy.hex(),
    )
    return m, fields
