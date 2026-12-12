"""AVC writer CR B8 tests for GFX100S 2.13.

The caller, termination commands and wait loops are native. Row records, backend
return values, register samples and resumption after WAIT are controls. We stop
at entry to the output close routine. No entropy engine, DMA or time is simulated.
"""

import argparse
from collections import deque
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from avc_writer_close import SLOT, allocate
from rasc_frame_validation import LOAD_BASE
from replay_avc_slice_writer import (
    QUEUE,
    WRITER,
    header,
    initialize_rows,
    machine,
    producer_records,
    producer_table_context,
    publish_row,
)
from replay_avc_src_reissue import clone
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

B8 = 0xB8
READY = 0x4000
CLOSE = 0x13CD1
RETURN = 0xF000
HANDLERS = (0x11E00, 0x15E00, 0x19E00)


def direct_accesses(program, decode):
    """Check every byte start for direct B8 operands, including possible data."""
    found = {'mfcr': [], 'mtcr': []}
    for pc in range(len(program)):
        try:
            _, asm = decode(pc)
        except ValueError:
            continue
        op, *args = asm.split(maxsplit=1)
        if op in found and args[0].endswith(',0xb8'):
            found[op].append(pc)
    assert found['mfcr'] == [0x7777, 0x7785, 0x14596, 0x16FF8, 0x1B184]
    assert found['mtcr'] == [0x7782, 0x7F62, 0x13DA8, 0x1445B]
    return {k: list(map(hex, v)) for k, v in found.items()}


def ports(m, start, stop, samples):
    """Run the selected fragments. Writes never synthesize status for later reads."""
    get, put = m.get, m.put

    def check(addr):
        if 0xFF022000 <= addr < 0xFF022400 or addr == 0xFF0C002C or 0x50000000 <= addr < 0x516AD000:
            raise ValueError(f'Unexpected source-side scalar access at {addr:#x}')

    def read(addr, n):
        check(addr)
        return get(addr, n)

    def write(addr, n, v):
        check(addr)
        put(addr, n, v)

    m.get, m.put = read, write
    try:
        return run_ports(m, start, stop, samples)
    finally:
        del m.get, m.put


def run_ports(m, start, stop, samples):
    controls = {}
    for lo, hi in (
        (0x7751, 0x77D6),
        (0x7F2A, 0x7F80),
        (0x13D9D, 0x13DAB),
        (0x1444D, 0x14465),
        (0x14516, 0x145B5),
        (0x16FE4, 0x17024),
        (0x1B172, 0x1B1B0),
    ):
        pc = lo
        while pc < hi:
            n, asm = m.decode(pc)
            op, *args = asm.split(maxsplit=1)
            if op in ('mtcr', 'mfcr', 'wait'):
                controls[pc] = (op, args, pc + n)
            pc += n
        assert pc == hi
    pending = {c: deque(v) for c, v in samples.items()}
    trace = []
    pc = start
    for _ in range(100):
        if pc == stop:
            assert not any(pending.values())
            return trace
        if pc not in controls:
            m.run(pc, set(controls) | {stop})
            pc = m.exit_pc
            continue
        op, args, nxt = controls[pc]
        if op == 'wait':
            trace.append((pc, op, None, None))
        else:
            reg, imm = args[0].split(',')
            cr = int(imm, 0)
            if op == 'mfcr':
                assert pending.get(cr), (hex(pc), hex(cr))
                m.regs[reg] = pending[cr].popleft()
            trace.append((pc, op, cr, m.regs[reg]))
        pc = nxt
    raise RuntimeError('Unexpected control-register loop')


def writes(trace, cr):
    return [v for _, op, c, v in trace if op == 'mtcr' and c == cr]


def row(m, index, expected):
    x = clone(m)
    x.put(QUEUE + 4, 2, index)
    x.put(QUEUE + 0x1C, 4, 1)
    x.regs.update(r0=WRITER, sp=0x640000, lr=LOAD_BASE + RETURN)
    x.run(0x142B7, {*HANDLERS, RETURN, 0x14593})
    assert x.exit_pc == expected
    if expected in HANDLERS:
        table = x.get(WRITER + 0x5C, 4)
        assert x.regs['r1'] == x.get(table + 4 * index, 4) != 0
        assert x.regs['r7'] == index
    return x


def after_backend(m, result):
    # Use the return address left by BSR. No backend execution is implied.
    x = clone(m)
    x.regs['r0'] = result
    x.run(x.regs['lr'] - LOAD_BASE, 0x14516)
    return x


def terminal(m, index, result, offset, retry):
    x = after_backend(m, result)
    cr48 = [1, (offset << 4) | 1]
    b8 = [READY]
    if retry:
        cr48[:0] = [0, 2]
        b8[:0] = [0, 0xFFFFBFFF]
    trace = ports(x, 0x14516, CLOSE, {0x48: cr48, B8: b8})
    pad = (-offset) & 7
    assert writes(trace, 0xBC) == [0x3FD] + [0x3FA] * pad
    assert writes(trace, 0x22) == ([0x240, 0, 0x240, 0, 0x40, 0, 0x40, 0] if retry else [])
    assert writes(trace, 0xE) == ([0] * 4 if retry else [])
    assert [pc for pc, op, _, _ in trace if op == 'wait'] == ([0x14541] * 2 + [0x1458C] * 2 if retry else [])
    assert x.get(QUEUE + 4, 2) == index + 1
    assert x.regs['r0'] == WRITER + 4 and x.regs['r1'] == 1 and x.regs['lr'] == LOAD_BASE + 0x145A7
    assert x.get(SLOT + 0x30, 1) == 0
    return trace


def context_and_inner_gates(base):
    # Independent context fragments. Do not infer they are reached on a normal frame.
    x = clone(base)
    saved = LOAD_BASE + 0x394D8
    bank = 0xFF068000
    for i in range(0, 512, 4):
        x.put(bank + i, 4, 0xABC00000 + i)
    for i in range(saved & ~127, saved + 0x20C, 128):
        x.put(i, 1, 0)
    assert x.get(WRITER + 0x99, 1) != 0
    records = {0xBB: 0x1234, 0xBE: 0x5678, 0xBA: 0x9ABC}
    save = ports(x, 0x7751, 0x77D6, {B8: [0, READY, 0x20, READY], **{k: [v] for k, v in records.items()}})
    assert [pc for pc, _, c, _ in save if c == B8] == [0x7777, 0x7777, 0x7782, 0x7785, 0x7785]
    assert writes(save, B8) == [0x20]
    for i in range(0, 512, 4):
        assert x.get(saved + i, 4) == 0xABC00000 + i
        x.put(bank + i, 4, 0)
    restore = ports(x, 0x7F2A, 0x7F80, {})
    assert writes(restore, B8) == [4]
    assert all(writes(restore, k) == [v] for k, v in records.items())
    assert all(x.get(bank + i, 4) == 0xABC00000 + i for i in range(0, 512, 4))
    x.regs['r0'] = WRITER
    init = ports(x, 0x13D9D, 0x13DAB, {})
    setup = ports(x, 0x1444D, 0x14465, {})
    assert writes(init, B8) == writes(setup, B8) == [4]

    # In two other code fragments B8 permits further BC writes.
    x.regs.update(r7=0x730000)
    x.put(0x730000, 1, 0)
    x.put(LOAD_BASE + 0x3D150 + 0x44, 1, 0)
    inner = []
    for start, stop, read, submit in (
        (0x16FF5, 0x17024, 0x16FF8, 0x17021),
        (0x1B181, 0x1B1B0, 0x1B184, 0x1B1AD),
    ):
        trace = ports(x, start, stop, {B8: [0, READY]})
        assert [pc for pc, _, c, _ in trace if c == B8] == [read, read]
        assert writes(trace, 0x22) == [0x40, 0]
        assert trace[-1][:3] == (submit, 'mtcr', 0xBC)
        inner.append(
            dict(status_pc=hex(read), further_BC_write=hex(submit), controlled_word=hex(trace[-1][3]))
        )
    return dict(
        save_B8='0x20',
        restored_control_registers=list(map(hex, records)),
        restore_B8=4,
        context_bytes=512,
        inner_fragments=inner,
    )


def trial(program, decode, record):
    m = machine(program, decode, record)
    allocate(m)
    header(m)
    _, stop = initialize_rows(m, *record['mb_wh'])
    worker = producer_table_context(m, record['slot'])
    for index in (stop - 2, stop - 1):
        publish_row(m, worker, index, stop, index % 2)
    before = row(m, stop - 2, 0x11E00)
    last = row(m, stop - 1, 0x11E00)
    normal = after_backend(before, 0)
    trace = ports(normal, 0x14516, RETURN, {})
    assert trace == [(0x14532, 'mtcr', 0xBC, 0x3FC)] and normal.regs['r0'] == 0
    assert normal.get(QUEUE + 4, 2) == stop - 1

    for result in range(4, 8):
        x = after_backend(last, result)
        assert ports(x, 0x14516, RETURN, {}) == []
        assert x.regs['r0'] == result and x.get(QUEUE + 4, 2) == stop - 1
    padding = []
    for i in range(32):
        commands = writes(terminal(last, stop - 1, 0, i, False), 0xBC)
        padding.append(commands.count(0x3FA))
    for result in (1, 2, 3):
        terminal(last, stop - 1, result, 0, False)
    retry = terminal(last, stop - 1, 0, 3, True)
    # Re-enter with two modified selector bytes. These are call-site checks
    # only. No new encoder session or backend work is synthesized.
    for selector in (1, 2):
        x = clone(m)
        x.put(WRITER + 0x7D, 1, selector)
        x.put(WRITER + 0xEC, 4, 0)
        entered = row(x, stop - 1, HANDLERS[selector])
        terminal(entered, stop - 1, 0, 0, False)
    x.put(WRITER + 0xEC, 4, 0x720000)
    x.put(0x720000 + 4 * (stop - 1), 4, 0)
    assert row(x, stop - 1, RETURN).regs['r0'] == 7
    # Check exactly when the queue index advances relative to the two waits.
    x = after_backend(last, 0)
    ports(x, 0x14516, 0x14539, {0x48: [0]})
    assert x.get(QUEUE + 4, 2) == stop - 1
    ports(x, 0x14539, 0x14584, {0x48: [1, 1], B8: [0]})
    assert x.get(QUEUE + 4, 2) == stop and x.get(SLOT + 0x30, 1) == 0
    ports(x, 0x14584, CLOSE, {B8: [READY]})
    assert x.get(QUEUE + 4, 2) == stop and x.get(SLOT + 0x30, 1) == 0
    missing = row(m, stop - 3, RETURN)
    assert missing.regs['r0'] == 13 and missing.get(QUEUE + 4, 2) == stop - 3
    # If the cursor is already at the limit, +1388B returns 3. This path
    # reaches B8 without issuing the termination command again.
    exhausted = row(m, stop, 0x14593)
    assert exhausted.regs['r8'] == 3
    exhausted_trace = ports(exhausted, 0x14593, CLOSE, {B8: [0, READY]})
    assert writes(exhausted_trace, 0xBC) == [] and writes(exhausted_trace, 0x22) == [0x40, 0]
    assert exhausted.get(QUEUE + 4, 2) == stop
    assert exhausted.get(SLOT + 0x30, 1) == 0
    return dict(
        mb_wh=record['mb_wh'],
        last_row=stop - 1,
        ordinary_BC='0x3fc',
        terminal_BC='0x3fd',
        controlled_backend_results=dict(command=[0, 1, 2, 3], return_without_command=[4, 5, 6, 7]),
        missing_record_return=13,
        exhausted_row_gate_return=3,
        exhausted_reaches_close_without_new_BC=True,
        padding_3fa_counts_per_CR48_bits_8_to_4=padding,
        at_wait_after_termination=dict(cr48_row=stop - 1, b8_row=stop, slot_ready_at_close_entry=0),
        controlled_alternate_call_sites=list(map(hex, HANDLERS[1:])),
        selector_two_empty_aux_entry_return=7,
        direct_YC_slot_A_VDMA_or_ME_status_access_in_port_fragments=False,
        retry_trace=[
            [hex(pc), op, hex(cr), hex(value)] if cr is not None else [hex(pc), op]
            for pc, op, cr, value in retry
        ],
        independent_fragments=context_and_inner_gates(m),
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    if not __debug__:
        p.error('Run without -O so replay assertions are active.')
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        accesses = direct_accesses(program, decode)
        cases = {
            name: trial(program, decode, record)
            for name, record in producer_records(args.dat, program, decode)
        }
    print(json.dumps(dict(scope=__doc__, direct_B8=accesses, cases=cases), indent=2))


if __name__ == '__main__':
    main()
