"""Trace the next three IMGDC writes with stock route-3 slot initialization.

Run in the repository scripts directory with --dat. The free-slot branch and next-write requests are synthetic inputs.
No 0x0235ED9C hardware operation, completion IRQ or next frame is synthesized.
"""

import argparse
from pathlib import Path
import struct
import unicorn
from unicorn import arm_const as arm


from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    print(
        'mode\tnext_request\tselected_slot\tstate\tprimary_next\tsecondary_next\tprimary_h_w\tsecondary_h_w\tprimary_pitch\tsecondary_pitch\tinit_pitch_store_pcs\trefresh_pitch_writes'
    )
    for mode in (0x5E, 0xA1):
        cpu = slot_cpu(segments)
        scratch = 0x70000000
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
            (scratch, 0x30000),
        ):
            cpu.mem_map(addr, size)
        cpu.mem_write(0x04E08000, profile)

        def put(a, fmt, *v):
            cpu.mem_write(a, struct.pack('<' + fmt, *v))

        def get(a, fmt):
            return struct.unpack('<' + fmt, cpu.mem_read(a, struct.calcsize('<' + fmt)))

        def reg(name):
            return getattr(arm, 'UC_ARM_REG_' + name.upper())

        def rd(name):
            return cpu.reg_read(reg(name))

        stop = scratch + 0x2F000

        def run(entry, end=stop, **regs):
            for name, v in dict(sp=scratch + 0x2E000, lr=stop, **regs).items():
                cpu.reg_write(reg(name), v)
            cpu.ctl_flush_tb()
            cpu.emu_start(entry, end, count=200000)
            assert rd('pc') == end

        def mutex(cpu, pc, size, _):
            cpu.reg_write(reg('pc'), rd('lr'))

        for addr in (0x01328EE4, 0x01328F1C):
            cpu.hook_add(unicorn.UC_HOOK_CODE, mutex, begin=addr, end=addr)
        descriptor = 0x02DA39F0
        pitch_writes = []

        def trace(cpu, access, addr, size, value, _):
            for offset in (0x20, 0x58):
                if addr <= descriptor + offset < addr + size:
                    pitch_writes.append((offset, rd('pc')))

        cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, trace, begin=descriptor, end=descriptor + 0x5F)
        chosen = []

        def selected(cpu, addr, size, _):
            chosen.append(rd('r0'))

        cpu.hook_add(unicorn.UC_HOOK_CODE, selected, begin=0x024D3914, end=0x024D3914)
        put(0x018C3CF0, 'I', 0x04E08000)
        put(0x02FECD64, 'B', 3)
        work = scratch + 0x1000
        run(0x0232CF20, r0=work - 0x10)
        run(0x024D0564, r0=work, r1=mode)
        put(0x035059C0, 'B', 1)
        put(0x0350FD60, 'B', mode)
        cpu.mem_write(descriptor, b'\xa5' * 0x60)  # only CPU writes below may supply a stride
        run(0x024D3ED4, 0x024D4328, r0=mode)
        assert {offset for offset, _ in pitch_writes} == {0x20, 0x58}
        init_pcs = ','.join(f'+{off:#x}@{pc:#x}' for off, pc in pitch_writes)
        pitch_writes.clear()
        count, slots = get(0x02DA5730, 'II')
        assert count == 10
        for iteration in range(3):
            chosen.clear()
            run(0x024D441C, 0x0235ED9C)
            assert rd('lr') == 0x024D4574 and rd('r0') == descriptor and rd('r1') == 2 and rd('r2') == 1
            assert len(chosen) == 1
            (index,) = chosen
            assert index == iteration + 1 and index < count
            slot = slots + index * 0x40
            a, b = get(descriptor + 8, 'Q')[0], get(descriptor + 0x40, 'Q')[0]
            assert a == get(slot, 'Q')[0] and b == get(slot + 0x18, 'Q')[0]
            h0, w0, st0 = get(descriptor + 0x18, 'III')
            h1, w1, st1 = get(descriptor + 0x50, 'III')
            assert get(slot + 0x30, 'B')[0] == 1 and not pitch_writes
            expected = (334, 11760, 23552, 2204, 4096, 8192) if mode == 0x5E else (0, 0, 0, 0, 0, 0)
            assert (h0, w0, st0, h1, w1, st1) == expected
            print(
                hex(mode),
                iteration + 1,
                index,
                1,
                hex(a),
                hex(b),
                f'{h0},{w0}',
                f'{h1},{w1}',
                st0,
                st1,
                init_pcs,
                len(pitch_writes),
                sep='\t',
            )


if __name__ == '__main__':
    main()
