"""Replay HEVC short-tail control flow in GFX100S 2.13, with injected MMIO samples.

The geometry, CTU size, active-source index, slot and format are controls. These are
separate CPU fragments. No scheduler, bus traffic, interrupt delivery or elapsed
time is simulated. In particular, register writes do not predict status reads.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_rasc_encoder_height import build_decoder, program_decoder, read_program_region


CTX, PIC, STACK = 0x610000, 0x620000, 0x630000
BASE, YC = 0xFF022000, 0x50000000
EQ0, DQ0, EQ1, DQ1, SRC = (BASE + x for x in (0x48, 0x4C, 0x6C, 0x70, 0x40))


class TracedMachine(LevelMachine):
    """Trace every source-engine access made by a fragment under test."""

    def __init__(self, program, decode):
        super().__init__(program, decode)
        self.accesses = []

    def get(self, address, width):
        v = super().get(address, width)
        if BASE <= address < BASE + 0x1000:
            self.accesses.append(('read', address, v))
        return v

    def put(self, address, width, value):
        if BASE <= address < BASE + 0x1000:
            self.accesses.append(('write', address, value))
        super().put(address, width, value)

    def sample(self, address, value):
        # Inject a read result independently of any preceding write command.
        super().put(address, 4, value)


def setup(program, decode, width, height, pitch, earlier):
    m = TracedMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=STACK, lr=0)
    for addr in (CTX, PIC):
        m.memory.update(dict.fromkeys(range(addr, addr + 0x400), 0))
    count = (height + 63) // 64
    m.put(CTX + 0x1D0, 4, PIC)
    m.put(CTX + 0xB, 1, 1)
    for off, value in (
        (2, earlier),
        (0x10, (width + 63) // 64),
        (0x12, count),
        (0x14, width),
        (0x16, height),
        (0x282, count),
        (0x78, 0x121),
    ):
        m.put(PIC + off, 2, value)
    m.put(PIC + 0x35, 1, 6)
    for off, value in ((0x1FC, 0x121), (0x70, 4), (0x7C, YC), (0x94, pitch)):
        m.put(PIC + off, 4, value)
    m.put(0xFF000298, 4, 0x60000000)
    m.regs.update(r0=CTX, r1=PIC)
    m.run(0xA210, 0xA29B)
    m.regs.update(r0=CTX, r1=PIC, sp=STACK, lr=0xF000 + LOAD_BASE)
    m.run(0xACAD, 0xF000)
    assert m.get(CTX + 0x6E, 2) == count
    assert m.get(CTX + 0xD4, 4) == pitch * 32
    assert m.get(CTX + 0x104, 4) == 0x107
    m.regs.update(r0=CTX, sp=STACK)
    # Both queue indices and the two hardware-side read samples start at zero.
    # This lets +2AD76 copy the 170 picture words without emulating a wakeup.
    for address in (LOAD_BASE + 0x4017C, LOAD_BASE + 0x40180, 0xFF010294, 0xFF010298):
        m.put(address, 4, 0)
    m.run(0x2AC3C, 0x2ADA0)
    assert m.get(0xFF010290, 4) == 1
    assert m.get(LOAD_BASE + 0x2AC38, 4) == 170
    assert all(m.get(0xFF0110B8 + i, 4) == m.get(PIC + i, 4) for i in range(0, 680, 4))
    g = m.regs['r11']
    assert g == count - earlier - 1
    m.run(0x2ADA0, 0x293DA)
    index = m.get(CTX + 0xA, 1)
    flag = m.get(CTX + 0x1DB + 44 * index, 1)
    remain = m.get(BASE + 0x1C8, 4)
    assert remain == height - g * 64
    assert flag == int(earlier == 0 and remain <= 32)
    step = m.get(CTX + 0xD4, 4)
    ctl = m.get(CTX + 0x104, 4)
    assert step == pitch * (16 if flag else 32)
    assert ctl == (7 if flag else 0x107)
    start = m.get(BASE + 0xDC, 4)
    assert start == YC + g * 32 * pitch
    return m, dict(
        width=width,
        height=height,
        pair_bytes=pitch,
        group=g,
        remaining=remain,
        index=index,
        flag=flag,
        step=step,
        control_template=hex(ctl),
        source=hex(start),
    )


def labels(program, decode):
    m = TracedMachine(program, decode)
    m.regs.update(sp=STACK)
    values = {BASE + 0xC: 0x100, EQ0: 11, DQ0: 22, EQ1: 33, DQ1: 44, SRC: 55}
    for a, v in values.items():
        m.sample(a, v)
    m.run(0xD131, 0xD13D)
    irq = program[m.regs['r0'] - LOAD_BASE :].split(b'\0', 1)[0].decode().strip()
    assert 'SOC_VDMA.IRQ_STATUS' in irq and m.regs['r1'] == 0x100
    # Skip the print helper and retain its callee-saved base register.
    m.run(0xD141, 0xD157)
    fields = program[m.regs['r0'] - LOAD_BASE :].split(b'\0', 1)[0].decode().strip()
    assert fields == 'SOC_VDMA eq_0=%x dq_0=%x eq_1=%x dq_1=%x src_ctrl=%x'
    assert [m.regs[f'r{k}'] for k in range(1, 5)] + [m.get(STACK, 4)] == [11, 22, 33, 44, 55]
    assert m.accesses == [('read', a, v) for a, v in values.items()]
    return dict(irq=irq, fields=fields, addresses=[hex(a) for a in values])


def check_src_edges(m, flag):
    # Direct-start branch, independently entered with CTX+128/+12E/+7 zero.
    m.regs.update(r13=CTX, sp=STACK)
    m.run(0x2B33B, 0x2B340)
    m.accesses.clear()
    m.run(0x2B3F4, 0x2B41B)
    ctl = m.get(CTX + 0x104, 4)
    assert m.accesses == [('write', SRC, ctl)]

    # Now exercise the nonzero-progress path at +2B5E6. A set bit may reach
    # the EQ test directly, while clearing it selects the +2957F call site.
    m.put(CTX + 0x128, 2, 1)
    assert m.get(CTX + 8, 1) == 0
    for ref, mask in ((0, 4), (0xFF, 1)):
        m.put(PIC + 0x29A, 1, ref)
        for status in (ctl, ctl & ~4, ctl & ~1):
            m.sample(SRC, status)
            m.sample(EQ0, 5)
            m.sample(EQ1, 0x80000005)
            m.accesses.clear()
            m.regs.update(r0=PIC, r13=CTX)
            m.run(0x2B5E6, {0x2B60A, 0x2B3AD})
            assert m.exit_pc == (0x2B3AD if status & mask else 0x2B60A)
            expected = [('read', SRC, status)]
            if status & mask and flag:
                expected += [('read', EQ0, 5), ('read', EQ1, 0x80000005)]
            assert m.accesses == expected
    m.put(PIC + 0x29A, 1, 0)
    m.put(CTX + 0x128, 2, 0)


def check_eq(m, flag):
    m.regs.update(r13=CTX, sp=STACK)
    # Keep DQ high bits set and bit 2 of SRC_CTRL asserted throughout.
    for addr, value in ((DQ0, 0x80000002), (DQ1, 0x80000003), (SRC, 0x107), (EQ0, 5), (EQ1, 0x80000005)):
        m.sample(addr, value)
    m.accesses.clear()
    m.run(0x2B358, {0x2B3AD, 0x2B393})
    assert m.exit_pc == 0x2B3AD
    eq = [('read', EQ0, 5), ('read', EQ1, 0x80000005)]
    assert m.accesses == (eq if flag else [])
    m.sample(EQ1, 4)
    m.accesses.clear()
    m.run(0x2B358, {0x2B3AD, 0x2B393})
    if not flag:
        assert m.exit_pc == 0x2B3AD and m.accesses == []
        return 'skipped'
    diff = [('read', EQ0, 5), ('read', EQ1, 4), ('write', EQ1, 1)]
    assert m.exit_pc == 0x2B393 and m.accesses == diff
    m.sample(EQ1, 4)
    m.run(0x2B393, {0x2B389, 0x2B3AD})
    assert m.exit_pc == 0x2B389
    m.run(0x2B389, 0x2B393)
    m.sample(EQ1, 0x80000005)
    m.run(0x2B393, {0x2B389, 0x2B3AD})
    assert m.exit_pc == 0x2B3AD and m.accesses == diff * 2 + eq
    return 'low31_equal_after_two_EQ1_writes'


def check_wait(m):
    # Independent fragment with PIC+29A != FF, CTX+8 == 0.
    assert m.get(PIC + 0x29A, 1) == m.get(CTX + 8, 1) == 0
    m.regs.update(r13=CTX, sp=STACK)
    m.sample(SRC, 0x107)
    m.accesses.clear()
    stops = {0x28A71, 0x2B6F9}
    for pc in (0x2B6BB, 0x2B6EA):
        m.run(pc, stops)
        assert m.exit_pc == 0x28A71 and m.regs['r1'] == 0x15
    m.sample(SRC, 0x103)
    m.run(0x2B6EA, stops)
    assert m.exit_pc == 0x2B6F9
    cycle = [('read', SRC, 0x107), ('write', BASE + 0x28, 8), ('write', BASE + 0x28, 0)]
    assert m.accesses == cycle * 2 + [('read', SRC, 0x103)]
    return 'bit2_set_wait_0x15_twice_then_exit_on_clear'


def lane_entries(m, flag):
    outcomes = []
    for lane in (0, 1):
        m.regs.update(r12=CTX, r9=lane, sp=STACK)
        m.run(0x29BA2, {0x29BC9, 0x2A126, 0x2A150})
        outcomes.append(m.exit_pc)
    assert outcomes == [0x29BC9, 0x2A150 if flag else 0x2A126]
    return [hex(pc) for pc in outcomes]


def outer_me_idle(program, decode):
    """Inject independent ME, REF and VDMA status words after the group helper.

    Stop on the next dispatch, a wait call, or the error handler. These inputs
    test branch order. They do not model engine states, wakeups or source reads.
    """
    reason = int.from_bytes(program[0x37F50:0x37F54], 'little') - LOAD_BASE
    assert program[reason:].split(b'\0', 1)[0] == b'ME_IDLE'
    results = []
    for me, ref, irq, expected, outcome in (
        (4, 1, 0, 0xB1A4, 'next_dispatch'),
        (4, 1, 0x100, 0xCE20, 'error_1'),
        (4, 4, 0, 0xCE20, 'error_2'),
        (0, 1, 0, 0x28A71, 'wait_ME_IDLE'),
    ):
        m = TracedMachine(program, decode)
        m.regs = {f'r{i}': 0 for i in range(14)}
        m.regs.update(r11=CTX, sp=STACK, lr=0)
        m.put(CTX + 0x1D4, 4, PIC)
        for address, value in ((0xFF0C002C, me), (0xFF080000, ref), (BASE + 0xC, irq)):
            m.sample(address, value)
        m.run(0xB195, 0xB1A4)
        watch = (0xB1FC, 0xB223, 0x28B68, 0x28B82, 0xB22B)
        records = m.run(0xB1FC, {0xB1A4, 0xCE20, 0x28A71}, watch=watch)
        path = [pc for pc, _, _ in records]
        expected_path = list(watch) if me and ref == 1 else list(watch[:3] if me else watch[:1])
        assert path == expected_path and m.exit_pc == expected
        assert m.accesses == ([('read', BASE + 0xC, irq)] if 0xB22B in expected_path else [])
        if expected == 0xCE20:
            assert m.regs['r0'] == (1 if irq else 2)
        elif expected == 0x28A71:
            assert m.regs['r1'] == 0x14
            assert m.get(0xFF080040, 4) == 8 and m.get(0xFF0C0030, 4) == 4
        results.append(
            dict(
                me_status=me,
                ref_status=ref,
                vdma_irq=irq,
                checkpoints=[hex(pc) for pc in path],
                stop=hex(m.exit_pc),
                outcome=outcome,
            )
        )
    return results


def trial(program, decode):
    """Program is the HEVC image. Decode is bound to that same image."""
    assert sha256(program).hexdigest() == 'cdecb08cf7a8023d36d6efc9a764de80ae5bffbdaa7d02270817ee655a577969'
    cases = []
    for params in (
        (3840, 2160, 22016, 0),
        (3882, 2912, 15872, 0),
        (3882, 2913, 15872, 0),
        (3882, 2910, 15872, 0),
        (3882, 2912, 15872, 1),
    ):
        m, case = setup(program, decode, *params)
        case['lane_entries'] = lane_entries(m, case['flag'])
        check_src_edges(m, case['flag'])
        case['eq'] = check_eq(m, case['flag'])
        case['wait'] = check_wait(m)
        cases.append(case)
    return dict(
        scope='Separate HEVC CPU fragments, synthetic CTU64 inputs and MMIO. No active session, source-read completion or timing.',
        diagnostic=labels(program, decode),
        outer_me_idle=outer_me_idle(program, decode),
        cases=cases,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    program = read_program_region(args.dat)[:0x38080]
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        print(json.dumps(trial(program, decode), indent=2))


if __name__ == '__main__':
    main()
