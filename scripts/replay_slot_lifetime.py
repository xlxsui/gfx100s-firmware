"""Trace two occupied IMGDC slots with a single recorder context in GFX100S 2.13.

The scheduler chooses downstream message order. EEPROM/profile and executable sections
come from the supplied DAT. Marker pixels live in host device-memory arrays keyed by
the firmware's 64-bit DMA address. The model copies only the reported line span; no
codec or DMA is emulated. The 2-slot scenario restricts the 10-entry table to two
entries to exercise wraparound. A diagnostic control enables the A1 producer gate.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import unicorn
from unicorn import arm_const as arm
from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu


def experiment(segments, profile, mode, count_limit, late, force_gate=False):
    cpu = slot_cpu(segments)
    ram, base, table = 0x70000000, 0x035179B8, 0x02DA5730
    for addr, size in (
        (0x01B1D000, 0x2000),
        (0x0343E000, 0x2000),
        (0x018C3000, 4096),
        (0x04E08000, 0x72000),
        (0x02DA3000, 0x3000),
        (0x0337A000, 4096),
        (0x03361000, 4096),
        (0x033CF000, 4096),
        (0x03505000, 4096),
        (0x0350F000, 0x2000),
        (0x03517000, 0x2000),
        (0x03440000, 0x2000),
        (0x02FEC000, 4096),
        (0x02D78000, 4096),
        (0x034E9000, 4096),
        (0x02D69000, 4096),
        (ram, 0x60000),
    ):
        cpu.mem_map(addr, size)
    cpu.mem_write(0x04E08000, bytes(profile))

    def put(addr, fmt, *vals):
        cpu.mem_write(addr, struct.pack('<' + fmt, *vals))

    def val(addr, fmt='I'):
        return struct.unpack('<' + fmt, cpu.mem_read(addr, struct.calcsize('<' + fmt)))[0]

    def reg(name):
        return getattr(arm, 'UC_ARM_REG_' + name.upper())

    def rd(name):
        return cpu.reg_read(reg(name))

    stop, fp, sp = ram + 0x5F000, ram + 0x40000, ram + 0x4C000

    def run(start, end=None, **regs):
        for name, value in regs.items():
            cpu.reg_write(reg(name), value)
        if end is None:
            end = stop
        cpu.ctl_flush_tb()
        try:
            cpu.emu_start(start, end, count=250000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'Run {start:#x} stopped at {rd("pc"):#x}') from exc
        assert rd('pc') == end, (hex(start), hex(rd('pc')), hex(end))

    def call(start, end=None, **regs):
        run(start, end, sp=sp, lr=stop, **regs)

    current_task = 0x4A
    warnings = []
    assert val(0x02D699C4, 'B') == 0  # diagnostic 02390468 -> 023902CC logs only when this byte is 2

    # Suppress generic diagnostic output (025B52B8). The explicit-slot
    # diagnostic 02390468 runs natively with its logging gate inactive.
    def trap(uc, pc, size, _):
        if pc == 0x02390468:
            warnings.append(hex(rd('r0')))
            return
        if pc == 0x012B6094:
            uc.reg_write(reg('r0'), current_task)
        elif pc == 0x012B5F28:
            uc.reg_write(reg('r0'), 0)
        uc.reg_write(reg('pc'), rd('lr'))

    for pc in (0x01328EE4, 0x01328F1C, 0x012B6094, 0x012B5F28, 0x02390468, 0x025B52B8):
        cpu.hook_add(unicorn.UC_HOOK_CODE, trap, begin=pc, end=pc)
    put(0x018C3CF0, 'I', 0x04E08000)
    put(0x02FECD64, 'B', 3)
    bank = ram + 0x1000
    ctx = ram + 0x10000
    envelope = ram + 0x22000
    put(0x035059C0, 'B', 1)
    put(0x0350FD60, 'B', mode)
    call(0x0232CF20, r0=bank - 16)
    call(0x024D0564, r0=bank, r1=mode)
    # Evaluate both values of the auxiliary setting to make the mode gates explicit.
    gates = []
    for aux in (0, 1):
        put(base + 0x56D, 'B', aux)
        call(0x024D4B10, r0=mode)
        gates.append(list(cpu.mem_read(base + 0x5BC, 2)))
    put(base + 0x56D, 'B', 0)
    call(0x024D4B10, r0=mode)
    if force_gate:
        put(base + 0x5BC, 'B', 1)
    slots = val(table + 4)
    assert val(table) == 10
    if count_limit == 2:
        put(table, 'I', 2)
    call(0x024D3ED4, 0x024D4328, r0=mode)
    expected_gate = 1 if mode == 0x5E else 0
    assert gates == [[expected_gate, 0], [expected_gate, 0]]
    trace = {
        'mode': hex(mode),
        'active_slots': count_limit,
        'late_return': late,
        'forced_gate': force_gate,
        'gate_by_aux_0_1': gates,
        'samples': [],
    }
    timeline = trace['samples']

    def slot_state(i):
        p = slots + 64 * i
        return [val(p + 0x30, 'B'), val(p + 0x34), val(p + 0x38, 'B')]

    put(base + 0x5C8, 'I', count_limit)
    put(0x02D7821C, 'I', 0x0232EB68)
    put(0x034E99F8, 'I', 0x4F)
    for idx in (0, 1):
        put(0x035059BC + 4 * (0x4972 + idx), 'I', ram + 0x4000 + 0x2000 * idx)

    def entry_address(i):
        return val(slots + 64 * i + 0x18, 'Q')

    def record(label, **fields):
        timeline.append(dict(step=label, states=[slot_state(0), slot_state(1)], **fields))

    call(0x024D360C)  # 2 -> 3 (slot 0)
    if not val(base + 0x5BC, 'B'):
        target = val(0x035059BC + 4 * 0x4972)
        put(target, 'I', 0xFAFAFAFA)
        call(0x024D849C)
        call(0x024D8338, r0=7, r1=0, r2=0x02404188)
        assert val(target) == 0xFAFAFAFA and slot_state(0) == [3, 0, 0]
        gate_path = []

        def gate_observer(uc, pc, size, _):
            gate_path.append(hex(pc))

        for pc in (0x024D4954, 0x024D88D0, 0x024D38C0, 0x024D8910, 0x024D8338, 0x024E199C, 0x0232DF88):
            cpu.hook_add(unicorn.UC_HOOK_CODE, gate_observer, begin=pc, end=pc)
        call(0x024C6DE0)
        assert rd('r0') == 2 and gate_path == ['0x24d4954', '0x24d88d0', '0x24e199c']
        assert val(target) == 0xFAFAFAFA and slot_state(0) == [3, 0, 0]
        record(
            'native_producer_gate_returned',
            event_slot='untouched',
            marker_rows_delivered=0,
            second_event_writer_trace=gate_path,
            extra_mode_flag=val(base + 0x5F5, 'B'),
        )
        return trace

    def next_slot():
        call(0x024D441C, 0x0235ED9C)
        a = val(rd('r0') + 0x40, 'Q')
        i = next(i for i in range(count_limit) if entry_address(i) == a)
        return i

    i = next_slot()
    assert i == 1 and slot_state(1)[0] == 1
    # All source frames carry unique 16-bit frame/row IDs across 3882 active samples per line.
    # The model fills only the software event footprint. Normal 5E uses its native geometry;
    # row numbers are test identifiers, not a claim about optical source coordinates.
    device = {}

    def payload(index):
        current_event = ram + 0x4000 + 0x2000 * index
        call(0x024D849C, 0x024D852C)
        assert val(current_event) == index
        call(0x024D85F0, 0x024D85F8, r4=current_event, r6=0x0350F9B8)
        call(0x024D86F8, 0x024D8788, r4=current_event, r5=index, r11=fp)
        put(base + 0x5C4, 'I', index)
        addr = val(current_event + 8, 'Q')
        pitch, span = struct.unpack('<II', cpu.mem_read(current_event + 0x18, 8))
        assert addr == entry_address(index)
        rows = span // pitch if pitch else 0
        assert rows == (2204 if mode == 0x5E else 0)
        frame = index + 1

        def row(j):
            return struct.pack('<H', (frame << 13) | j) * 3882

        source = b''.join(row(y) for y in range(2912))
        assert len(source) == 3882 * 2912 * 2
        if rows:
            assert span <= val(bank + 16 * index + 8) and 3882 * 2 <= pitch
            body = b''.join(source[y * 7764 : (y + 1) * 7764] + bytes(pitch - 7764) for y in range(rows))
        else:
            body = b''
        device[addr] = body
        # Successive IRQ bits and the completed callback supply the real slot reference.
        put(current_event + 0x78, 'I', 0)
        for bit in (1, 2):
            call(0x024D8338, r0=bit, r1=0, r2=0x02404188)
        call(0x024D8338, 0x02404188, r0=4, r1=0, r2=0x02404188)
        assert rd('r1') == index
        run(0x02404188, 0x0239EE5C)
        assert rd('r0') == 0x98 and val(rd('r1')) == index
        call(0x024D8440, 0x024D846C, r4=base, r11=fp)
        call(0x0239FB7C, 0x012B6C9C, r0=0x17, r1=current_event)
        dest, hdr = rd('r0'), rd('r1')
        msg, _, dst, n, p = struct.unpack('<HBBII', cpu.mem_read(hdr, 12))
        assert (msg, dst, n, dest, val(p)) == (0x126E, 0x20, 0x30, 0x20, current_event)
        # Store a private copy of the outgoing payload exactly as a queue would.
        # No duplicate of the recorder context or of a held slot index is created.
        outgoing = struct.pack('<H', msg) + bytes(14) + bytes(cpu.mem_read(p, n))
        record(
            'producer_event',
            frame=frame,
            slot=index,
            address=hex(addr),
            pitch=pitch,
            span=span,
            source_2912_sha256=sha256(source).hexdigest(),
            modeled_written_rows=rows,
        )
        return outgoing

    def accept(message, expected_index):
        cpu.mem_write(envelope, message)
        call(0x0232DF88, 0x0232E048, r0=ctx, r1=envelope, r2=0)
        assert val(ctx + 0x7A04) == expected_index
        f = rd('r11')
        addr = val(f - 0x4C, 'Q')
        pitch = val(f - 0x38)
        assert addr == entry_address(expected_index)
        body = device[addr]
        rows = len(body) // pitch if pitch else 0
        for y in range(rows):
            assert struct.unpack_from('<H', body, pitch * y)[0] == ((expected_index + 1) << 13) | y
            assert struct.unpack_from('<H', body, pitch * y + 7762)[0] == ((expected_index + 1) << 13) | y
        record(
            'recorder_received',
            frame=expected_index + 1,
            context_slot=val(ctx + 0x7A04),
            address=hex(addr),
            pitch=pitch,
            host_verified_rows_at_descriptor=rows,
        )

    def return_from_context():
        nonlocal current_task
        current_task = 0x20
        call(0x023392AC, 0x012B6C9C, r9=ctx)
        msg, _, dst, n, p = struct.unpack('<HBBII', cpu.mem_read(rd('r1'), 12))
        assert (rd('r0'), msg, dst, n) == (0x4F, 0x158F, 0x4F, 4)
        idx = val(p)
        put(0x035059BC, 'I', p - 16)
        run(0x024B8B44, 0x024CD654, sp=ram + 0x30000, lr=stop, r0=0x028DF924, r1=6, r2=msg)
        run(0x024CD654, 0x024D36E8)
        assert rd('r0') == idx
        run(0x024D36E8, stop)
        current_task = 0x4A
        record('recorder_returned', slot=idx)
        return idx

    msgA = payload(0)
    accept(msgA, 0)
    call(0x024D360C)  # 0 -> held/4, 1 -> 2
    call(0x024D360C)  # 1 -> 3
    msgB = payload(1)
    call(0x024D360C)
    assert slot_state(0) == [4, 0x10, 1] and slot_state(1) == [4, 0x10, 1]
    record('two_slots_held', still_current=val(ctx + 0x7A04))
    if count_limit == 2:
        # Independent free-search control. Neither held slot has the bit-2 fallback.
        call(0x024D0C00, r0=0xFF)
        assert rd('r0') == 0xFF and slot_state(0) == slot_state(1) == [4, 0x10, 1]
        record('automatic_search_with_no_free_slot', result=hex(rd('r0')))
    if late:
        accept(msgB, 1)
        assert return_from_context() == 1
        assert slot_state(0) == [4, 0x10, 1]
        dest = next_slot()
        assert dest == (0 if count_limit == 2 else 2)
        record('next_write_requested', slot=dest, warnings=warnings.copy())
        if count_limit == 10:
            # Additional calls to the same stock selector, without fabricating
            # further completions, isolate its behavior at real ten-slot wrap.
            remaining = [next_slot() for _ in range(8)]
            assert remaining == [3, 4, 5, 6, 7, 8, 9, 0] and slot_state(0) == [1, 0x10, 1]
            record('ten_slot_wrap_without_first_return', selected=remaining, warnings=warnings.copy())
    else:
        assert return_from_context() == 0 and slot_state(0) == [0, 0, 0]
        accept(msgB, 1)
        assert return_from_context() == 1 and slot_state(1) == [0, 0, 0]
        dest = next_slot()
        record('next_write_requested', slot=dest, warnings=warnings.copy())
    return trace


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    cases = [
        (0xA1, 10, False, False),
        (0x5E, 10, False, False),
        (0x5E, 10, True, False),
        (0x5E, 2, False, False),
        (0x5E, 2, True, False),
        (0xA1, 2, False, True),
    ]
    print(json.dumps([experiment(segments, profile, *case) for case in cases], indent=2))
