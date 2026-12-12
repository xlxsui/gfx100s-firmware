"""Trace stock GFX100S 2.13 movie lookup and slot-return protocol, offline.

Usage: python scripts/replay_recorder_slots.py --dat inputs/GXUP0004.DAT
Route 3 initializes its own descriptors from ROM. Startup flags, IRQ bits, and
an already-ready slot are synthetic. Original callbacks create their outgoing
envelopes. The RTOS is not run. The receive-side spans take the captured payload
and selected return-handler slot directly; no external image is injected into
the recorder or into any queue. No image data is mapped.
"""

import argparse
from pathlib import Path
import struct

import unicorn
from unicorn import arm_const as arm


from replay_movie_events import read_segments_and_profile


def slot_cpu(segments):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for address, data in segments.items():
        cpu.mem_map(address, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        cpu.mem_write(address, data)
    return cpu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    cpu = slot_cpu(segments)
    scratch = 0x70000000
    for addr, size in (
        (0x01B1D000, 0x2000),
        (0x0343E000, 0x2000),
        (0x018C3000, 4096),
        (0x04E08000, 0x72000),
        (0x02DA3000, 0x3000),
        (0x0337A000, 4096),
        (0x033CF000, 4096),
        (0x03505000, 4096),
        (0x0350F000, 0x2000),
        (0x03517000, 0x2000),
        (0x03440000, 0x2000),
        (0x02FEC000, 4096),
        (0x02D78000, 4096),
        (0x034E9000, 4096),
        (scratch, 0x50000),
    ):
        cpu.mem_map(addr, size)
    cpu.mem_write(0x04E08000, bytes(profile))

    def put(addr, fmt, *vals):
        cpu.mem_write(addr, struct.pack('<' + fmt, *vals))

    def get(addr, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(addr, struct.calcsize('<' + fmt)))

    put(0x018C3CF0, 'I', 0x04E08000)

    def reg(name):
        return getattr(arm, 'UC_ARM_REG_' + name.upper())

    def rd(name):
        return cpu.reg_read(reg(name))

    def run(start, end, **regs):
        for key, value in regs.items():
            cpu.reg_write(reg(key), value)
        cpu.ctl_flush_tb()
        try:
            cpu.emu_start(start, end, count=200000)
        except unicorn.UcError as e:
            raise RuntimeError(f'Execution stopped at {rd("pc"):#010x}') from e
        assert rd('pc') == end

    stack, fp, stop = scratch + 0x42000, scratch + 0x40000, scratch + 0x4F000

    def call(start, end=stop, **regs):
        run(start, end, sp=stack, lr=stop, **regs)

    def mutex(cpu, addr, size, _):
        cpu.reg_write(reg('pc'), rd('lr'))

    for addr in (0x01328EE4, 0x01328F1C):
        cpu.hook_add(unicorn.UC_HOOK_CODE, mutex, begin=addr, end=addr)
    # Set only the task ID normally reported by the OS at the send boundary.
    current_task = 0x4A

    def task_id(cpu, addr, size, _):
        cpu.reg_write(reg('r0'), current_task)
        cpu.reg_write(reg('pc'), rd('lr'))

    cpu.hook_add(unicorn.UC_HOOK_CODE, task_id, begin=0x012B6094, end=0x012B6094)
    print('test\tinput\tresult')
    for route in range(9):
        put(0x02FECD64, 'B', route)
        for address in (0x80000000, 0x80000000 + 23458816 - 1, 0xBB020080, 0x101084080, 0x3046A000):
            call(0x022950B8, r0=address & 0xFFFFFFFF, r1=address >> 32, r2=0x19)
            record = rd('r0')
            if record:
                base, span = get(record + 16, 'QI')
                assert base <= address < base + span
            assert bool(record) == (route >= 3 and address in (0xBB020080, 0x101084080))
            print('address_lookup', f'{route}/{address:#x}', hex(record), sep='\t')
    work, event, ctx = scratch + 0x1000, scratch + 0x4000, scratch + 0x9000
    put(0x02FECD64, 'B', 3)
    call(0x0232CF20, r0=work - 0x10)
    call(0x024D0564, r0=work, r1=0x5E)
    put(0x035059C0, 'B', 1)
    put(0x0350FD60, 'B', 0x5E)
    call(0x024D3ED4, 0x024D4328, r0=0x5E)
    count, slots = get(0x02DA5730, 'II')
    assert count == 10
    # Use slot 1 to distinguish a real slot ID from an incidental zero.
    index = 1
    slot = slots + index * 64
    put(slot + 0x30, 'B', 3)
    put(slot + 0x34, 'I', 0)
    put(slot + 0x38, 'B', 0)
    global_base = 0x035179B8
    put(global_base + 0x5BC, 'B', 1)
    put(global_base + 0x5C8, 'I', count)
    put(0x035059BC + 4 * (0x4972 + index), 'I', event)
    call(0x024D849C, 0x024D852C)
    assert get(event, 'I') == (index,) and get(slot + 0x34, 'I') == (0x10,)
    call(0x024D86F8, 0x024D8788, r4=event, r5=index, r11=fp)
    (address,) = get(event + 8, 'Q')
    assert address == get(slot + 0x18, 'Q')[0] or address == get(slot, 'Q')[0]
    print('producer_event', index, hex(address), sep='\t')
    put(global_base + 0x5C4, 'I', index)
    # A zero auxiliary metadata pointer avoids the optional metadata copy.
    put(event + 0x78, 'I', 0)
    put(global_base + 0x5F4, 'B', 0)
    for irqbit in (1, 2):
        call(0x024D8338, r0=irqbit, r1=0, r2=0x02404188)
        assert get(slot + 0x38, 'B') == (0,)
    call(0x024D8338, 0x02404188, r0=4, r1=0, r2=0x02404188)
    assert rd('r1') == index and rd('lr') == 0x024D8440
    # The real callback submits its local completion message, with this index.
    run(0x02404188, 0x0239EE5C)
    assert rd('r0') == 0x98 and get(rd('r1'), 'I') == (index,)
    # Resume the parent's original post-callback span with its original frame.
    call(0x024D8440, 0x024D846C, r4=global_base, r11=fp)
    assert get(slot + 0x38, 'B') == (1,)
    print('completion_hold', index, 'pending=0x10/refcount=1', sep='\t')
    put(0x02D7821C, 'I', 0x0232EB68)
    call(0x0239FB7C, 0x012B6C9C, r0=0x17, r1=event)
    target, hdr = rd('r0'), rd('r1')
    msg, _, dst, size, data = get(hdr, 'HBBII')
    (actual_event,) = get(data, 'I')
    assert (target, msg, dst, size, actual_event) == (0x20, 0x126E, 0x20, 0x30, event)
    # The original receiver has already fetched the event pointer at 0x0232DFEC.
    # Supply only the same pointer captured above, without manufacturing a message.
    call(0x0232DFF0, 0x0232E018, r5=actual_event, r4=ctx, r11=fp)
    assert get(ctx + 0x7A04, 'I') == (index,) and rd('r0') != 0
    print('notification_to_recorder', hex(msg), f'slot={index}/record={rd("r0"):#x}', sep='\t')
    current_task = 0x20
    put(0x034E99F8, 'I', 0x4F)
    call(0x023392AC, 0x012B6C9C, r9=ctx)  # observed recorder release branch
    target, hdr = rd('r0'), rd('r1')
    msg, _, dst, size, data = get(hdr, 'HBBII')
    (slot_returned,) = get(data, 'I')
    assert (target, msg, dst, size, slot_returned) == (0x4F, 0x158F, 0x4F, 4, index)
    print('return_to_imgdc', hex(msg), f'slot={slot_returned}/bytes={size}', sep='\t')
    # Select the consumer task's state 6. Expose the original four sent bytes
    # at its usual receive-buffer +0x10 without creating a message header.
    # A different task stack keeps those original sender bytes intact.
    put(0x035059BC, 'I', data - 0x10)
    receiver_sp = scratch + 0x30000
    run(0x024D360C, stop, sp=receiver_sp, lr=stop)
    assert get(slot + 0x30, 'B') == (4,)
    for refs, flags, expected in ((1, 0x10, (0, 0, 0)), (2, 0x10, (4, 0, 1)), (1, 0x14, (4, 4, 0))):
        put(slot + 0x30, 'B', 4)
        put(slot + 0x34, 'I', flags)
        put(slot + 0x38, 'B', refs)
        run(0x024B8B44, 0x024CD654, sp=receiver_sp, lr=stop, r0=0x028DF924, r1=6, r2=msg)
        run(0x024CD654, 0x024D36E8)
        assert rd('r0') == slot_returned
        run(0x024D36E8, stop)
        result = (get(slot + 0x30, 'B')[0], get(slot + 0x34, 'I')[0], get(slot + 0x38, 'B')[0])
        assert result == expected
        print(
            'return_state',
            f'refcount={refs}/pending={flags:#x}',
            f'state={result[0]}/pending={result[1]:#x}/refcount={result[2]}',
            sep='\t',
        )


if __name__ == '__main__':
    main()
