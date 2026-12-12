"""Test AVC DUMP observation order and the secondary-core response to a dump notification.

The core mask, delivery of an interrupt, diagnostic return and scheduling of a
tail update are controlled. Only the native branch outcomes are under test.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_yc_group import SHARED
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

SYS = 0xFF02B000
TAIL = SHARED + 0x110


def machine(program, decode):
    m = LevelMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0)
    return m


def secondary(program, decode, mask, role_flag, dump):
    m = machine(program, decode)
    m.put(SHARED + 0xEEC, 1, 0)
    m.put(SHARED + 0xAE1, 1, 0)
    m.put(SHARED + 12, 1, mask)
    m.put(SYS, 4, 0)
    m.put(0xFF1F8024, 4, 0x10)
    for core in range(8):
        m.put(SYS + 0x40 + 4 * core, 4, 0)
    if dump:
        m.run(0x45B8, 0x05F4)
        assert m.regs['r13'] == SHARED
        # After the master diagnostics and queue prints. Model completion of
        # the control-register write without changing the shared memory.
        m.run(0x463F, 0x464E)
        assert decode(0x464E)[1].startswith('mtcr')
        m.run(0x4651, 0x466F)
    targets = [i for i in range(8) if m.get(SYS + 0x40 + 4 * i, 4)]
    assert targets == ([i for i in range(1, 8) if mask & (1 << i)] if dump else [])
    flag = m.get(SHARED + 0xAE1, 1)
    assert flag == int(dump)
    # Inject the interrupt separately. The peripheral delivering bit 23 is
    # outside the replay. Enter the original handler on core 1.
    m.put(SYS, 4, 1)
    m.put(0xFF026000, 4, 0x800000)
    m.put(LOAD_BASE + 0x3D2A6, 1, role_flag)
    m.run(0x1147D, {0x05F4, 0x0414, 0x114F7})
    handler = m.exit_pc
    assert handler == ((0x05F4 if role_flag else 0x0414) if dump else 0x114F7)
    if dump:
        assert m.get(SYS + 0x44, 4) == 0
        # Let the selected diagnostic return through its actual link register.
        m.run(m.regs['lr'] - LOAD_BASE, 0x114F5)
        assert decode(0x114F5)[1].split() == ['br', '0x114f5']
    return dict(
        dump=dump,
        mask=hex(mask),
        notified_cores=targets,
        shared_flag=flag,
        injected_irq_core=1,
        role_control=role_flag,
        handler_branch=hex(handler),
        self_branch_after_diagnostic=hex(m.exit_pc) if dump else None,
    )


def tail_snapshot(program, decode, before, after):
    m = machine(program, decode)
    m.regs.update(r11=SYS, r12=SHARED)
    m.put(SYS, 4, 0)
    m.put(SYS + 4, 4, 123)
    m.put(TAIL, 4, before)
    m.run(0xB93D, 0xAFCC)
    assert m.regs['r2'] == 123
    # Advance only between the index printf and the separate picid load.
    # Other printf calls and the intervening diagnostic fields are omitted.
    observed = []
    for pc in (0xBA18, 0xBA25, 0xBA32):
        if pc == 0xBA25:
            m.put(TAIL, 4, after)
        m.run(pc, 0xAFCC)
        observed.append(m.regs['r1'])
    return observed


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = cli.parse_args()
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        trials = [
            secondary(program, decode, *case)
            for case in [(3, 0, False), (3, 0, True), (3, 1, True), (1, 0, True)]
        ]
        g90, g91 = 182 << 16 | 10, 184 << 16 | 11
        views = [tail_snapshot(program, decode, a, b) for a, b in [(g90, g90), (g91, g91), (g90, g91)]]
        assert views == [[10, 0, 182], [11, 0, 184], [10, 0, 184]]
    print(
        json.dumps(
            dict(
                scope='Controlled interleavings and interrupts. No peripheral delivery or elapsed time measured.',
                core_controls=trials,
                tail_diagnostic=dict(stable_90=views[0], stable_91=views[1], interleaved=views[2]),
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
