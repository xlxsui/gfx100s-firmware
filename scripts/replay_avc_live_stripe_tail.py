"""Replay a dispatched AVC stripe across the worker mailbox and into live_stripe_tail.

Run with the gfx100s-firmware scripts directory on PYTHONPATH. Work availability,
worker queue credit and MMIO values are controls. No YC bus or elapsed time is modeled.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_sps_slot import read_bytes
from replay_avc_yc_group import CORE, ENGINE, SHARED, STACK, arm_packets, setup
from replay_avc_yc_ticket_ranges import ticket_window
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

PRIVATE = LOAD_BASE + 0x43238
WORKER = PRIVATE + 0x10C
MAILBOX = CORE + 0xCAC
ENTRY_SIZE = 0x264
END = 0xF000


def capture_tickets(program, decode, startup, packet, seq, base):
    machine, info = setup(program, decode, startup, packet, seq)
    run = machine.run
    local = int(info['core_picture'], 16)
    captured = {}

    def observe(start, stop, *args, **options):
        result = run(start, stop, *args, **options)
        if start == 0x2B2A0 and stop == 0x2B2D3:
            group = machine.get(local + 0x240, 2) - machine.get(local + 2, 2) - 1
            captured[group] = read_bytes(machine, local, ENTRY_SIZE)
        return result

    machine.run = observe
    end, window = ticket_window(machine, info, seq, base, 0)
    return end, [(sample, captured[sample['group']]) for sample in window['samples'] if sample['group']]


def receive_worker(program, decode, picture, *, mailbox_slot):
    m = LevelMachine(program, decode)
    for addr, count in (
        (CORE, 0x3000),
        (SHARED, 0x3000),
        (PRIVATE, 0x600),
        (STACK, 0x80),
        (ENGINE, 0x300),
        (0xFF02B000, 0x100),
    ):
        m.memory.update(dict.fromkeys(range(addr, addr + count), 0))
    local = CORE + 0x2EC
    for offset, byte in enumerate(picture):
        m.put(local + offset, 1, byte)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(r2=mailbox_slot, r8=local, sp=STACK, lr=0)
    m.run(0x2B3B9, 0x2B3E0)
    assert read_bytes(m, MAILBOX + ENTRY_SIZE * mailbox_slot, ENTRY_SIZE) == picture
    m.put(STACK, 4, PRIVATE + 0x174)
    m.put(STACK + 8, 4, PRIVATE + 0x1B8)
    m.regs.update(r2=mailbox_slot, r11=PRIVATE, r10=WORKER)
    m.run(0x3859D, 0x385C3)
    assert read_bytes(m, PRIVATE + 0x174, ENTRY_SIZE) == picture
    m.run(0x385E8, 0x38616)
    return m


def make_worker(program, decode, picture, *, mailbox_slot):
    m = receive_worker(program, decode, picture, mailbox_slot=mailbox_slot)
    # Default refy correction follows the zero initialized in the setup routine.
    m.regs['r13'] = PRIVATE
    m.run(0xA69D, 0xA6AC)
    m.run(0x389CD, 0x38A44)
    return m


def run_worker(m, ticket, status, statistics, *, pause_before_tail=False, retain_state=False):
    if not retain_state:
        m.put(SHARED + 0x109, 1, 0)  # existing picture statistics entry
        m.put(CORE + 0x2C0, 1, 1)  # private completion queue credit
        m.put(SHARED + 0x110, 4, (ticket - 1) & 15)
    m.put(ENGINE + 0x1C0, 4, status)
    m.put(ENGINE + 0x1A8, 4, statistics)
    before = m.get(WORKER + 0x58, 4)
    m.regs.update(r0=WORKER, sp=STACK, lr=END + LOAD_BASE)
    start = 0x37B0C
    controls = {0x37B34, 0x11CE1, 0x11D1A, 0x11D2A, 0x11DDB, 0xA5D7}
    watched = {0x37D2D, 0x37D35, 0x37B5E, 0x37DC3, 0x37D1A}
    if pause_before_tail:
        controls.add(0x37D1A)
    visited = []
    for _ in range(60):
        marks = m.run(start, controls | {END}, watch=watched, budget=12000)
        visited.extend(hex(pc) for pc, _, _ in marks)
        pc = m.exit_pc
        if pc == END or (pause_before_tail and pc == 0x37D1A):
            break
        size, asm = m.decode(pc)
        if pc == 0x37B34:
            assert asm.split() == ['sextb', 'r4']
            val = m.regs['r4'] & 255
            m.regs['r4'] = val if val < 128 else val | 0xFFFFFF00
        elif pc in (0x11CE1, 0x11D1A):
            assert asm.startswith(('mfcr', 'clri'))
            m.regs['r11' if pc == 0x11CE1 else 'r3'] = 0
        else:
            assert asm.startswith(('mtcr', 'seti'))
        start = pc + size
    else:
        raise RuntimeError('completion worker failed to return')
    return dict(
        status_control=status,
        stats_control=statistics,
        visited=visited,
        status_polled='0x37d2d' in visited,
        tail_written='0x37d1a' in visited,
        completion_published='0x37dc3' in visited,
        statistics_delta=(m.get(WORKER + 0x58, 4) - before) & 0xFFFFFFFF,
        tail=dict(
            index=m.get(SHARED + 0x110, 1), picid=m.get(SHARED + 0x111, 1), refy=m.get(SHARED + 0x112, 2)
        ),
    )


def replay(program, decode, sample, picture, sequence, *, override=None, status=0):
    ticket = sample['issued_ticket']
    m = make_worker(program, decode, picture, mailbox_slot=sequence % 2)
    if override is not None:
        m.put(WORKER + 0x66, 1, override)
    data = dict(
        dispatched=sample,
        sequence=m.get(WORKER + 0x50, 4),
        terminal=m.get(WORKER + 0x5E, 1),
        group=m.get(WORKER + 0x5C, 2),
        picid=m.get(WORKER + 0x62, 1),
        index=m.get(WORKER + 0x63, 1),
        picture_flag_256=picture[0x256],
        skip_mmio=m.get(WORKER + 0x66, 1),
        refy_correction=m.get(WORKER + 0x65, 1),
    )
    result = run_worker(m, ticket, status, 17)
    assert data['group'] == sample['group'] and data['index'] == ticket % 16
    assert data['sequence'] == sequence
    assert bool(data['terminal']) == (sample['picture_ordinal'] == 0)
    assert result['status_polled'] == (data['skip_mmio'] == 0)
    assert result['tail_written'] == bool(status or data['skip_mmio'])
    if result['tail_written']:
        assert result['completion_published'] == bool(data['terminal'])
        assert result['tail'] == dict(
            index=data['index'], picid=data['picid'], refy=2 * (data['group'] + 1) - data['refy_correction']
        )
    assert result['statistics_delta'] == (17 if result['status_polled'] and status else 0)
    return data, result


def diagnostic_wait(program, decode):
    """Populate firmware's wait record, run its diagnostic, and resolve its labels."""
    m = LevelMachine(program, decode)
    for addr, size in (
        (CORE, 0x3000),
        (PRIVATE, 0x500),
        (ENGINE, 0x300),
        (0xFF02B000, 0x100),
        (LOAD_BASE + 0x39000, 0x200),
    ):
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=STACK, lr=0)
    m.run(0x1B0, 0x1DA)  # boot copies the 512-byte writable pointer table
    m.regs['r11'] = PRIVATE
    m.run(0x38646, 0x38653)
    wait_record = m.get(PRIVATE + 0x14, 4)
    assert wait_record == CORE + 0x19A0
    m.run(0x37E16, 0x37E2F)
    m.run(0x37E31, 0x37E34)
    assert decode(0x37E34)[1].split() == ['mfcr', 'r2,0x10']
    m.regs['r2'] = 0  # controlled value of the profiling counter
    m.run(0x37E37, 0x37E5D)
    code = m.get(wait_record + 8, 1)
    assert m.get(ENGINE + 0x30, 4) == 0x10 and code == 12
    m.run(0xB8C9, 0xB67E)
    assert m.regs['r1'] == 5 and m.regs['r2'] == wait_record
    m.run(0xB67E, 0xB6C7)

    def label(address):
        start = address - LOAD_BASE
        return program[start : program.index(0, start)].decode('ascii')

    task, reason = (label(m.regs[r]) for r in ('r2', 'r3'))
    assert (task, reason) == ('OUTPUT', 'VDMASTRIPE')
    return dict(
        task=task,
        task_number=5,
        reason=reason,
        code=code,
        wait_record=hex(wait_record),
        mask_register='0xff022030',
        mask='0x10',
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = cli.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    program = read_avc_program(args.dat)
    result = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            _, packets = arm_packets(segments, profile, mode)
            base, entries = 0, []
            for seq, (serial, packet) in enumerate(zip((42, 149, 76), packets)):
                base, captures = capture_tickets(program, decode, startup, packet, seq, base)
                for sample, picture in captures:
                    fields, zero = replay(program, decode, sample, picture, seq)
                    _, ready = replay(program, decode, sample, picture, seq, status=1)
                    _, alternate = replay(
                        program, decode, sample, picture, seq, override=1 - fields['skip_mmio']
                    )
                    entries.append(
                        dict(
                            serial_control=serial,
                            fields=fields,
                            native_zero=zero,
                            native_ready=ready,
                            inverted_skip_at_zero=alternate,
                        )
                    )
            result[mode] = entries
        result['worker_wait'] = diagnostic_wait(program, decode)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
