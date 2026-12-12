"""GFX100S 2.13 AVC I-row backend, terminal command and host reuse.

Execute the last row's scalar control path. Geometry and job words come from
the original code. Prior rows, ring contents, workspace addresses, device and
port readbacks, wakeups, output residuals and the thread order are controls.
There is no source traffic, entropy hardware, encoded payload or measured time.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from avc_writer_close import allocate, close_tail, SLOT, STATUS, COMMAND, COUNT
from rasc_frame_validation import LOAD_BASE
from replay_avc_backend_records import last_record
from replay_avc_cabac_status import ports, writes, CLOSE, READY, row
from replay_avc_master_gates import trial as master
from replay_avc_slice_writer import WRITER, QUEUE, machine, header, initialize_rows
from replay_avc_src_reissue import clone
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

HMV = 0xFF040420
SDMA = 0xFF021000
WORK = 0x8A0000
CAP = 0x40000
WAIT_RECORD = 0xFF011970
ENTRY = 0x11E00
RETURN = 0x14516


def special_ops(m):
    special = {}
    for start, end in (
        (ENTRY, 0x132C5),
        (0x13815, 0x13961),
        (0x1399F, 0x13BCA),
        (0x141DF, 0x142B7),
        (0x1430C, 0x143E0),
    ):
        pc = start
        while pc < end:
            n, asm = m.decode(pc)
            op, *arg = asm.split()
            if op in ('mtcr', 'mfcr', 'sexth', 'sextb', 'wait'):
                special[pc] = (op, arg[0].split(',') if arg else [], pc + n)
            pc += n
        assert pc == end
    return special


def detached(m):
    x = clone(m)
    # Cloned probes must not keep the parent's bound MMIO observers.
    for attr in ('get', 'put'):
        x.__dict__.pop(attr, None)
    return x


def run(m, pc, stop, *, probes=None):
    edges = set(m.sites) | {stop}
    if probes is not None:
        edges.update((0x12B12, 0x1382F))
    events = []
    for _ in range(16000):
        if pc == stop:
            return events
        if probes is not None:
            if pc == 0x120F9 and m.regs['r9'] == m.get(WRITER + 0x54, 2) - 1:
                probes['b7'] = detached(m)
            if pc == 0x1308E:
                probes['row_port'] = detached(m)
            if pc in (0x12B12, 0x1382F):
                if pc == 0x1382F:
                    probes[m.regs['r0']] = detached(m)
                elif m.get(m.regs['sp'], 4) == m.get(WRITER + 0x54, 2) - 1:
                    probes['last_issue'] = detached(m)
                m.run(pc, pc + m.decode(pc)[0])
                pc = m.exit_pc
                continue
        if pc not in m.sites:
            m.run(pc, edges)
            pc = m.exit_pc
            continue
        op, args, nxt = m.sites[pc]
        if op == 'wait':
            raise RuntimeError(f'Unhandled WAIT at {pc:#x}')
        reg = args[0]
        if op in ('sexth', 'sextb'):
            sign = 0x8000 if op == 'sexth' else 0x80
            v = m.regs[reg]
            m.regs[reg] = ((v & (sign - 1)) - (v & sign)) & 0xFFFFFFFF
        else:
            cr = int(args[1], 0)
            if op == 'mfcr':
                m.regs[reg] = {0x48: 1, 0xA0: 0, 0xB7: 0, 0xBA: 0}[cr]
            events.append((pc, op, cr, m.regs[reg]))
        pc = nxt
    raise RuntimeError(f'Unexpected loop at {pc:#x}')


def prepare(program, decode, record):
    width, height = record['mb_wh']
    m = machine(program, decode, record)
    m.sites = special_ops(m)
    m.put(LOAD_BASE + 0x394D4, 4, 0)
    m.run(0x193E, 0x197F)
    assert [m.get(WRITER + off, 2) for off in (0xE4, 0xE0, 0xE8)] == [0x1E02, 0x2301, 0x0105]
    # Allocate the 48-byte-per-column ping-pong buffers and the context scratch.
    m.regs.update(sp=0x640000, r11=WRITER)
    m.put(0x3A980, 4, 0)
    m.run(0x13E4B, 0x0EE7)
    assert m.regs['r0'] == 96 * width
    m.regs['r0'] = WORK
    m.run(0x13E6B, 0x13ECA)
    assert m.get(WRITER + 0xF4, 1) == 1
    assert [m.get(0x3A980 + 4 * i, 4) for i in range(3)] == [WORK, WORK + 48 * width, 48 * width]
    m.put(0x3E104, 4, 0x8B0000)
    cmd = allocate(m, CAP)
    header(m)
    initialize_rows(m, width, height)
    m.put(SDMA + 0x3C, 4, 0)
    m.regs.update(r13=WRITER)
    run(m, 0x1430C, 0x143E0)
    m.run(0x144BE, 0x144D0)
    assert m.get(WRITER + 0x60, 4) == 0
    # Model delivery of the published record, preserving the real batch position.
    p = last_record(program, decode, record, native_layout=True)
    ptr = int(p['published_pointer'], 16)
    word = int(p['table_word'], 16)
    assert word == m.get(WRITER + 0x5C, 4) + 4 * (height - 1)
    for i, v in enumerate(p['record_words']):
        m.put(ptr + i * 4, 4, int(v, 16))
    m.put(word, 4, ptr)
    m = row(m, height - 1, ENTRY)
    assert [m.regs['r' + str(i)] for i in range(4)] == [WRITER, ptr, 1, height - 1]
    assert m.get(ptr + 2, 2) == width
    for addr in (STATUS, STATUS + 4):
        m.put(addr, 4, 32)
    m.put(COMMAND + 4, 4, CAP - 4)
    m.put(COUNT, 4, 0)
    # Control the prior neighboring context and per-column data stream.
    for off in (0, 4, 8, 0x10, 0x18, 0x20, 0x24, 0x28, 0x38, 0x3C):
        m.put(SDMA + off, 4, 0)
    m.put(HMV, 4, 3)
    m.put(0xFF04006C, 4, 0)
    for addr, size in [(0xFF061800, 2048), (0x3E150, 0x45)]:
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    return m, cmd


def capacity(m, width):
    # +141DF takes the fast path only for strictly more room than requested.
    need = width << 9
    for diff in (-1, 0, 1):
        x = clone(m)
        x.put(COMMAND + 4, 4, need + diff)
        run(x, ENTRY, 0x141E8)
        assert x.regs['r0'] == need + diff and x.regs['r12'] == need
        x.run(0x141E8, {0x141EE, 0x11E1F})
        assert x.exit_pc == (0x141EE if diff <= 0 else 0x11E1F)
        if diff == 0:
            x.put(COMMAND + 12, 4, need)
            run(x, 0x141EE, 0x11E1F)
            assert x.regs['r0'] == 0
    # One byte short. Continue both residual samples to page allocation.
    x = clone(m)
    x.put(COMMAND + 4, 4, need - 1)
    x.put(COMMAND + 12, 4, need - 1)
    run(x, ENTRY, 0x2A30)
    # Simulate a failed allocation between the uncontended lock/unlock calls.
    x.run(0x2A30, 0xB21C)
    x.run(0x2A39, 0x297D)
    x.regs['r0'] = 0
    x.run(0x2A42, 0xB1F9)
    x.run(0x2A4D, 0x1420E)
    assert x.regs['r0'] == 0x15
    x.run(0x1420E, RETURN)
    assert x.regs['r0'] == 4
    x.run(RETURN, 0x145B1)
    assert x.get(QUEUE + 4, 2) == m.get(QUEUE + 4, 2)
    return dict(request=need, equal_rechecked=True, first_fast_pass=need + 1, allocation_denied=[0x15, 4])


def label(m, reason):
    x = detached(m)
    x.run(0xB7AB, 0xB7B0)
    assert x.regs['r12'] + 0x420 == HMV
    x.run(0xB7CA, 0xB7D3)
    name = x.regs['r0'] - LOAD_BASE
    assert x.program[name:].startswith(b'SOC_BITSTREAM.HMVPRED.STATUS ')
    x.regs.update(r0=LOAD_BASE + 0x39200)
    x.run(0x1C5, 0x1DA)
    x.regs.update(r12=2, sp=0x650000)
    x.run(0xB8A5, 0xB67E)
    assert x.regs['r2'] == WAIT_RECORD and x.get(WAIT_RECORD + 8, 1) == reason
    x.run(0xB67E, 0xB6C7)
    offset = x.regs['r3'] - LOAD_BASE
    return x.program[offset : x.program.index(0, offset)].decode().strip()


def hmvp_wait(m, pc, mask, wait):
    # Vary only one status word, at both column issue and end-of-row.
    for value in range(4):
        x = detached(m)
        x.put(HMV, 4, value)
        x.run(pc, {wait, pc + 7})
        if value & mask:
            assert x.exit_pc == pc + 7
            continue
        assert x.exit_pc == wait
        x.put(QUEUE, 2, 0)
        x.put(QUEUE + 6, 2, 0)
        x.put(QUEUE + 8, 1, 0)
        x.put(0xFF02B004, 4, 123)
        ev = run(x, wait, 0x138ED)
        assert writes(ev, 0x22) == [0x400000 // mask]
        assert x.get(WAIT_RECORD, 4) == 123 and label(x, 15) == 'HMVPRED'
        assert x.get(WAIT_RECORD + 6, 2) == m.get(QUEUE + 4, 2)
        x.put(HMV, 4, mask)
        assert writes(run(x, 0x138EF, pc), 0x22) == [0]
        assert x.get(WAIT_RECORD + 8, 1) == 0
    return hex(pc)


def b7_wait(m):
    # End of row. First read stalls with bit 31 high. Waking repeats only
    # that test. The second read provides independent syntax bits.
    x = detached(m)
    x.regs['r4'] = 0x80000000
    assert writes(run(x, 0x120FC, 0x120EE), 0x22) == [0x8000]
    assert writes(run(x, 0x120F0, 0x120F9), 0x22) == [0]
    x.regs['r4'] = 0
    x.run(0x120FC, 0x120FF)
    out = {}
    for sample in [0, 0x80000000, 0x80000002, 0xFFFFFFFF] + [1 << i for i in range(32)]:
        t = clone(x)
        t.regs['r1'] = sample
        t.run(0x12102, 0x1218C)
        v = t.get(0x3E194, 1)
        expected = sum(1 << i for i in range(4) if (sample >> (1 + 4 * i)) & 15)
        expected |= 32 if sample & 0x7F80000 else 16 if sample & 0x60000 else 0
        assert v == expected
        if sample in (0, 0x80000000, 0x80000002, 0xFFFFFFFF):
            out[hex(sample)] = v
    # Check that the final column's inputs affect the executed syntax path.
    # These independent port values do not represent encoded pixel data.
    variations = []
    for sample, data, expected_bc, expected_b9 in (
        (0, 0, 22, 0),
        (0x80000002, 0, 23, 1),
        (0, 0x40000000, 10, 0x80),
        (0x80000002, 0x40140000, 18, 0x81),
    ):
        t = clone(x)
        t.regs['r1'] = sample
        t.put(0xFF04006C, 4, data)
        observe(t)
        events = run(t, 0x12102, RETURN)
        del t.get, t.put
        assert t.regs['r0'] == 0
        assert len(writes(events, 0xBC)) == expected_bc
        assert writes(events, 0xB9) == [expected_b9]
        variations.append(dict(b7=hex(sample), port_6c=hex(data), writes_bc=expected_bc, b9=hex(expected_b9)))
    return dict(second_read_to_first_mask=out, last_column_controls=variations)


def pair_probe(m):
    # Stop at the real compare, independently perturb the two SDMA residuals.
    assert m.exit_pc == 0x13203
    for other in (31, 32, 33):
        x = detached(m)
        x.put(SDMA + 0x20, 4, 0x20)
        x.put(SDMA + 0x24, 4, 0x20)
        x.put(SDMA + 0x444, 4, 0x300001C)
        x.put(SDMA + 0xA5C, 4, 4)
        x.put(SDMA + 0x44C, 4, 0x1000000 | other)
        x.run(0x13203, 0x1324E)
        assert x.regs['r4'] == 32 and x.regs['r2'] == other
        x.run(0x1324E, {0x13203, 0x13251})
        if other == 32:
            assert x.exit_pc == 0x13251
            run(x, 0x13251, RETURN)
            assert x.regs['r0'] == 0
        else:
            assert x.exit_pc == 0x13203
    for off, load, branch in [(0x24, 0x13245, 0x13247), (0x18, 0x13266, 0x13268)]:
        x = detached(m)
        x.put(SDMA + off, 4, 8)
        x.run(0x13203, load)
        x.run(load, branch)
        x.run(branch, load)
    return dict(retry_pairs=[[32, 31], [32, 33]], success_pair=[32, 32], busy_mask=8)


def row_port(m):
    # A final CR48 wait separates the two input channel resets from
    # saving the last column's CR BA low half. No CR B8 access here.
    assert m.exit_pc == 0x1308E
    m.regs['r4'] = 0
    assert writes(run(m, 0x13091, 0x13089), 0x22) == [0x240]
    assert writes(run(m, 0x1308B, 0x1308E), 0x22) == [0]
    m.regs['r4'] = 1
    m.run(0x13091, 0x13094)
    m.regs['r4'] = 0xABCD5678
    m.run(0x13097, 0x1309E)
    assert m.get(m.regs['r7'] + 2, 2) == 0x5678
    return hex(m.regs['r7'] + 2)


def observe(m):
    get, put = m.get, m.put
    reads = Counter()
    jobs = []
    commands = []

    def check(a):
        if 0x50000000 <= a < 0x516AD000 or 0xFF022000 <= a < 0xFF022400 or 0xFF0C0000 <= a < 0xFF0C0100:
            raise AssertionError(f'Unexpected source access at {a:#x}')

    def read(a, w):
        check(a)
        if SDMA <= a < 0xFF060000:
            reads[a] += 1
        return get(a, w)

    def write(a, w, v):
        check(a)
        put(a, w, v)
        if a == HMV + 4:
            jobs.append(v & 0xFFFFFFFF)
        if SDMA + 0x400 <= a < SDMA + 0x480 and a % 16 == 12:
            commands.append([(a - SDMA - 0x400) // 16] + [get(a - i, 4) for i in (12, 8, 4, 0)])

    m.get = read
    m.put = write
    return reads, jobs, commands


def backend(m, width, index):
    probes = {}
    reads, jobs, cmd = observe(m)
    try:
        events = run(m, ENTRY, 0x11F07)
        first = hmvp_wait(m, 0x11F07, 1, 0x11EF8)
        events += run(m, 0x11F07, 0x13068, probes=probes)
        assert m.get(m.regs['sp'] + 4, 4) == width
        last = hmvp_wait(probes['last_issue'], 0x12B12, 1, 0x12AF7)
        final = hmvp_wait(m, 0x13068, 2, 0x1304D)
        b7 = b7_wait(probes['b7'])
        events += run(m, 0x13068, 0x13203, probes=probes)
        ba_store = row_port(probes['row_port'])
        for off in (0x10, 8, 0x28):
            x = probes[off]
            x.put(SDMA + off, 4, 8)
            x.run(0x1382F, 0x13835)
            x.run(0x13835, 0x1382F)
            x.put(SDMA + off, 4, 0x20)
            x.run(0x1382F, 0x13838)
        pair = pair_probe(m)
        events += run(m, 0x13203, RETURN)
    finally:
        del m.get, m.put

    assert m.regs['r0'] == 0
    assert [v for pc, op, c, v in events if pc == 0x12B66] == [0x3FC] * (width - 1)
    assert len(jobs) == width and reads[HMV] == width + 1
    assert writes(events, 0xB6) == [i % 4 for i in range(width)]
    assert len(writes(events, 0xB9)) == width
    assert sum(c == 0xB7 for pc, op, c, v in events) == 2 * width
    assert not any(c == 0xB8 for pc, op, c, v in events)
    assert m.get(QUEUE + 4, 2) == index and m.get(SLOT + 0x30, 1) == 0
    assert jobs == [0x1C22] + [0xFC000F22] * (width - 2) + [0xFC002722]
    assert reads[0xFF04006C] == 4 * width
    assert Counter(c[0] for c in cmd) == {0: 6, 1: 2, 2: 2, 3: 1, 4: 1, 7: 6}
    size = 48 * width
    assert cmd[4] == [3, WORK + size * (index % 2), 0x1000000 | size, 0x16, 0x3000000 | size]
    assert cmd[5] == [4, 0x17, 0x3000000 | size, WORK + size * (1 - index % 2), 0x1000000 | size]
    assert [w[3] for w in cmd[:4]] == [0x1E] * 2 + [0x23] * 2
    assert [w[1] for w in cmd[:4]] == [0x7FFF80, 0x800000, 0x78FFC0, 0x790000]
    assert [w[2] & 0xFFFFFF for w in cmd[:4]] == [128, 32, 64, 128]
    assert all(not 0x50000000 <= value < 0x516AD000 for w in cmd for value in (w[1], w[3]))
    assert [w[2] & 0xFFFFFF for w in cmd if w[0] == 7] == [528] * 5 + [(width + 2 - 210) * 12]
    return dict(
        gate_pcs=[first, last, final],
        diagnostic='HMVPRED',
        issue_mask=1,
        after_loop_mask=2,
        commands=len(jobs),
        first_middle_last=list(map(hex, [jobs[0], jobs[1], jobs[-1]])),
        b7=b7,
        last_BA_low_half_address=ba_store,
        cr_b6_writes=len(writes(events, 0xB6)),
        cr_b9_writes=len(writes(events, 0xB9)),
        inter_column_3fc=width - 1,
        cr_b8_accesses=0,
        device_reads={hex(a): n for a, n in reads.items()},
        source_scalar_accesses=0,
        sdma_channel_and_words=[[i, *map(hex, words)] for i, *words in cmd],
        sdma4=pair,
        return_value=m.regs['r0'],
    )


def close_row(program, decode, record):
    m, cmd = prepare(program, decode, record)
    width, height = record['mb_wh']
    cap = capacity(m, width)
    result = backend(m, width, height - 1)
    trace = ports(m, RETURN, CLOSE, {0x48: [1, 1], 0xB8: [0, READY]})
    assert writes(trace, 0xBC) == [0x3FD] and writes(trace, 0x22) == [0x40, 0]
    assert m.get(QUEUE + 4, 2) == height and m.get(SLOT + 0x30, 1) == 0
    slot, summary = close_tail(m, cmd, dict(last_row=height - 1, capacity=cap, backend=result))
    summary.update(terminal_command='0x3fd', cr_b8_samples=[0, READY], line_at_close=height)
    return slot, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run without -O so replay assertions are active.')
    segments, profile = read_segments_and_profile(args.dat)
    session = session_options(segments, profile, 'H.264', 1, 1)
    assert session['fps_q16'] == 0x17FAE1 and session['bitrate_bps'] == 101711872
    program = read_avc_program(args.dat)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            result = master(segments, profile, program, decode, session, mode, writer_close=close_row)
            out = result['cases']['output_only']
            assert out['capacity'] == CAP and out['output_flag'] == '0x430'
            assert out['reuse']['new_generation']['start_write'] == ['0xfff7e004', '0x1']
            assert result['cases']['output_only_short']['arm']['release_request'] is None
            w, h = result['width'], result['height']
            cases[mode] = dict(
                geometry=[w, h],
                last_source_group=(h - 1) // 32,
                terminal_group=result['terminal_group'],
                writer=result['writer'],
                controlled_ARM=out,
                last_line_blocks=w // 2,
                observed_source_responses=0,
                measured_clock_samples=0,
                lower_bounds_ms=dict(last_row=None, all_yc=None),
            )
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
