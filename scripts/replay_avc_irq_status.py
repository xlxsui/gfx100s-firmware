"""Trace the AVC SOC_VDMA IRQ_STATUS branch and its neighboring wait paths.

Values returned by peripheral registers are explicit controls. Writes to
IRQ_STATUS are recorded without assuming a write-one-to-clear device model.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

VDMA = 0xFF022000
IRQ = VDMA + 0x0C
SHARED = 0xFF000000
CONTEXT = 0x620000
STACK = 0x640000


class PeripheralProbe(LevelMachine):
    def __init__(self, program, decode, irq):
        super().__init__(program, decode)
        self.regs.update({f'r{i}': 0 for i in range(14)})
        self.regs.update(sp=STACK, lr=0)
        self.irq = irq
        self.events = []

    def get(self, address, width):
        value = self.irq if address == IRQ else super().get(address, width)
        if VDMA <= address < VDMA + 0x100:
            self.events.append(('read', hex(address - VDMA), hex(value)))
        return value

    def put(self, address, width, value):
        if VDMA <= address < VDMA + 0x100:
            self.events.append(('write', hex(address - VDMA), hex(value)))
        if address != IRQ:
            super().put(address, width, value)

    def device_value(self, offset, value):
        super().put(VDMA + offset, 4, value)


def worker_check(program, decode, status):
    m = PeripheralProbe(program, decode, status)
    core = 2
    m.put(SHARED + 0x1C, 1, core)
    m.run(0x9802, 0x9807)
    m.run(0x988E, {0x9807, 0xB4F0})
    assert m.events == [('read', '0xc', hex(status))]
    stopped = m.exit_pc == 0xB4F0
    assert stopped == bool(status & 0x100)
    outcome_pc = m.exit_pc
    fatal_name = None
    if stopped:
        m.run(0xB4F0, 0xB503)
        assert decode(0xB503)[1].split() == ['mtcr', 'r4,0xe']
        assert m.regs['r4'] == 0
        # The write to the core's control register does not change the scalar registers.
        m.run(0xB506, 0xB510)
        outcome_pc = m.exit_pc
        assert decode(0xB510)[1].split() == ['br', '0xb510']
        assert m.get(SHARED + 0x15, 1) == m.get(SHARED + 0x572, 1) == 1
        assert m.get(0xFF02B040 + 4 * core, 4) == 1
        # Execute the receiving core's routine with the same shared memory.
        m.run(0x0DC3, 0x0D11)
        assert m.regs['r0'] == 1 and m.get(SHARED + 0x572, 1) == 0
        label = m.regs['r1'] - LOAD_BASE
        fatal_name = program[label : program.index(0, label)].decode()
        assert fatal_name == 'FATAL_ERROR_AFBC_INPUT_CORRUPT'
    return dict(irq=hex(status), worker_exit=hex(outcome_pc), fatal_name=fatal_name)


def queue_check(program, decode, channel, irq, counter):
    m = PeripheralProbe(program, decode, irq)
    m.regs['r0'] = CONTEXT
    m.put(CONTEXT + 0x106, 1, channel)
    m.put(CONTEXT + 0x1AC, 4, 0x610000)
    m.put(CONTEXT + 0x98 + 4 * channel, 4, 41)
    m.put(STACK + 0x6C, 4, CONTEXT)
    m.put(STACK + 0x70, 4, 0)
    eq, dq, mask = (0x48, 0x4C, 1) if channel == 0 else (0x6C, 0x70, 0x80)
    m.device_value(eq, counter)
    m.device_value(dq, 0)
    m.run(0x29E91, {0x290F0, 0x29EDE})
    waited = m.exit_pc == 0x290F0
    assert waited == (counter == 41)
    expected = [('write', '0xc', hex(mask)), ('read', hex(eq), hex(counter)), ('read', hex(dq), '0x0')]
    if waited:
        expected.append(('write', '0x28', hex(mask)))
        assert m.regs['r1'] == 0x10
        # Explicit device advance between wait entry and its return.
        m.device_value(eq, 42)
        m.run(0x2A820 if channel == 0 else 0x2A312, 0x29EDE)
        expected += [
            ('write', '0x28', '0x0'),
            ('write', '0xc', hex(mask)),
            ('read', hex(eq), '0x2a'),
            ('read', hex(dq), '0x0'),
        ]
    assert m.events == expected
    assert m.get(CONTEXT + 0x98 + 4 * channel, 4) == 42
    return dict(channel=channel, irq=hex(irq), initial_eq=counter, waited=waited, accesses=m.events)


def gate_check(program, decode, gate, irq, busy):
    if gate == 'reg_8c':
        offset, bit, mask, entry, ready, helper, resume = 0x8C, 1, 0x20, 0x2B176, 0x2B186, 0x28CF7, 0x2B1DE
    else:
        offset, bit, mask, entry, ready, helper, resume = 0x40, 4, 8, 0x2BC62, 0x2BC8F, 0x290F0, 0x2BC80
    m = PeripheralProbe(program, decode, irq)
    m.regs['r13'] = CONTEXT
    m.put(CONTEXT + 0x1AC, 4, 0x610000)
    m.device_value(offset, bit if busy else 0)
    m.run(entry, {helper, ready})
    waited = m.exit_pc == helper
    assert waited == busy
    first = [('write', '0xc', hex(mask))] if gate == 'reg_8c' else []
    expected = first + [('read', hex(offset), hex(bit if busy else 0))]
    if waited:
        assert (m.regs['r0'] if gate == 'reg_8c' else m.regs['r1']) == (0xF if gate == 'reg_8c' else 0x15)
        m.device_value(offset, 0)
        m.run(resume, ready)
        expected.extend([('write', '0x28', hex(mask)), ('write', '0x28', '0x0')])
        expected.extend(first + [('read', hex(offset), '0x0')])
    assert m.events == expected
    return dict(gate=gate, irq=hex(irq), initial_busy=busy, waited=waited, accesses=m.events)


def diagnosis(program, decode):
    m = PeripheralProbe(program, decode, 0x1A9)
    m.run(0xB801, 0xB80D)
    assert m.regs['r1'] == m.irq
    off = m.regs['r0'] - LOAD_BASE
    label = program[off : program.index(0, off)].decode().strip()
    assert label.split() == ['SOC_VDMA.IRQ_STATUS', '0x%x']
    return dict(pc='0xb806', address=hex(IRQ), format=label)


def wait_record(program, decode, reason):
    """Execute the wait record producer, diagnostic formatter, and wake-side clearing."""
    m = PeripheralProbe(program, decode, 0)
    ctx = LOAD_BASE + 0x4082C
    # Cold start relocates the diagnostic pointer tables to writable memory.
    m.regs['r0'] = LOAD_BASE + 0x39200
    m.run(0x1C5, 0x1DA)
    m.regs['r11'] = ctx
    m.run(0x9A16, 0x9A1F)
    record = m.get(ctx + 0x124, 4)
    assert record == 0xFF011988
    # Chosen clock, pic and coordinates are only marker values.
    clock = 0x654321
    m.put(0xFF02B004, 4, clock)
    m.put(ctx + 0x122, 2, 0x1A7)
    m.put(ctx + 0x114, 2, 17)
    m.put(ctx + 0x116, 2, 80)
    m.put(ctx + 0x118, 1, 5)
    m.put(0x41944 + 4 * reason, 4, 0)
    m.regs['r0'] = reason
    m.run(0x28CF7, 0x28D07)
    assert decode(0x28D07)[1].split() == ['mfcr', 'r3,0x10']
    m.regs['r3'] = 0x1234  # separate cycle counter for bucketed idle time
    m.run(0x28D0A, 0x28D42)
    assert m.get(record, 4) == clock and m.get(record + 8, 1) == reason
    assert decode(0x28D42)[1].split() == ['mtcr', 'r4,0xe']
    assert decode(0x28D45)[1] == 'wait'
    saved = m.regs.copy()
    # Execute the native caller and print argument builder for stage 3.
    m.regs.update(r12=2, sp=STACK - 0x800)
    m.run(0xB8B1, 0xB67E)
    assert m.regs['r2'] == record and m.regs['r1'] == 3
    m.run(0xB67E, 0xB6C7)

    def label(reg):
        offset = m.regs[reg] - LOAD_BASE
        return program[offset : program.index(0, offset)].decode().strip()

    assert label('r2') == 'ME' and label('r0').endswith('clk=%d')
    name = label('r3')
    assert name == {0xF: 'RRF', 0x10: 'VDMASRC', 0x15: 'VDMA_STRIPE'}[reason]
    assert m.regs['r4'] == reason
    pic, x, y, timestamp = [m.get(m.regs['sp'] + off, 4) for off in (0, 4, 8, 12)]
    assert (pic, x, y, timestamp) == (0xA7, 17, 85, clock)
    # Resume after the wait. No clock read intervenes before the zero stores.
    m.regs = saved
    m.run(0x28D47, 0x28D50)
    assert m.get(record, 4) == m.get(record + 8, 1) == 0
    return dict(
        reason=hex(reason),
        stage='ME',
        name=name,
        address=hex(record),
        example_pic=pic,
        example_pu=[x, y],
        example_wait_entry_clk=timestamp,
        after_wake_clk=0,
        after_wake_reason=0,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        output = dict(
            diagnostic=diagnosis(program, decode),
            worker_bit_test=[
                worker_check(program, decode, value) for value in (0, 1, 8, 0x20, 0x80, 0x100, 0x1A9)
            ],
            wait_records=[wait_record(program, decode, reason) for reason in (0xF, 0x10, 0x15)],
            queue_wake=[
                queue_check(program, decode, ch, irq, eq)
                for ch, mask in ((0, 1), (1, 0x80))
                for irq in (0, mask)
                for eq in (41, 42)
            ],
            status_gates=[
                gate_check(program, decode, gate, irq, busy)
                for gate, mask in (('reg_8c', 0x20), ('src_ctrl', 8))
                for irq in (0, mask)
                for busy in (False, True)
            ],
        )
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
