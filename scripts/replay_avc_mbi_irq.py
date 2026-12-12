"""GFX100S 2.13 AVC: task startup, mailbox publication and TRANS wait labels.

Replay DAT instructions with a controlled empty mailbox, simulated processor
registers, wakeups, FIFO words, credits and allocator success. The boot segments
are serialized for observation. No IRQ wiring, bus responses, elapsed time or
ordering between physical processors is inferred.
"""

import argparse
import json
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_row_dma import WORKER, RingRun
from replay_avc_src_reissue import arm_job, command, experiment
from replay_avc_trf_status import (
    CLOCK,
    REASONS,
    RECORD,
    TRF,
    diagnostics,
    prepare,
    transform,
)
from replay_avc_yc_group import (
    CONTEXT,
    CORE,
    ENGINE,
    SHARED,
    STACK,
    arm_packets,
    configure_source,
    setup,
)
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

TASK = 0xFF023000
MASTER = 0xFF026000
ME_CPU = 0xFF028000
TRANS = 0xFF029000
ME = 0xFF0C0000
COUNTER = CORE + 0x2E0
SCAN = CORE + 0x189C
MAIL = CORE + 0xCAC


class Machine(RingRun):
    """Keep ordinary MMIO backing words separate from the simulated CPU state."""

    def __init__(self, snapshot):
        super().__init__(snapshot.program, snapshot.decode)
        self.memory.update(snapshot.memory)
        for start, length in [(LOAD_BASE + 0x40500, 0x2A00), (MASTER, 0x5000), (TRF, 0x100), (TASK, 128)]:
            for a in range(start, start + length):
                self.memory.setdefault(a, 0)
        self.put(SHARED + 0xAE4, 4, 0)
        self.cr = {1: 0, 2: 0, 0x12: 3, 0x10: 0x123}
        self.ints = 1
        self.put(CLOCK, 4, 0x654321)
        self.sites = set(self.hardware_stubs)
        for a, b in (
            (0x21B, 0x26B),
            (0x7A49, 0x7AED),
            (0x98B6, 0x9A56),
            (0xA303, 0xA518),
            (0x2C2C0, 0x2C329),
            (0x2D455, 0x2D4DB),
            (0x11C26, 0x11C3B),
        ):
            while a < b:
                n, s = snapshot.decode(a)
                if s.split()[0] in ('clri', 'seti', 'mtcr', 'mfcr', 'wait', 'mfsr'):
                    self.sites.add(a)
                a += n

    def reach(self, start, stop):
        pc = start
        for _ in range(400):
            self.run(pc, self.sites | {stop}, budget=30000)
            pc = self.exit_pc
            if pc == stop:
                return
            n, asm = self.decode(pc)
            op, rest = asm.split()
            reg, *args = rest.split(',')
            if op == 'mtcr':
                self.cr[int(args[0], 0)] = self.regs[reg]
            elif op == 'mfcr':
                self.regs[reg] = self.cr[int(args[0], 0)]
            elif op == 'mfsr':
                self.regs[reg] = 0x12
            elif op == 'clri':
                self.regs[reg], self.ints = self.ints, 0
            elif op == 'seti':
                self.ints = self.regs[reg]
            else:
                raise ValueError(hex(pc))
            pc += n
        raise RuntimeError(hex(pc))

    def values(self, address):
        return [v for a, _, v in self.all_writes if a == address]


def vectors(m, address, expected):
    assert m.cr[0] == address and [m.get(address + 4 * i, 4) for i in range(4)] == expected
    return {'cr0': hex(address), 'targets': list(map(hex, expected))}


def boot(snapshot):
    m = Machine(snapshot)
    m.reach(0x7A49, 0x7AED)
    master = vectors(m, 0xF998, [0x12C26] + [0x91AB] * 3)
    assert all(m.get(a + off, 4) & 2 for a in range(MASTER, MASTER + 0x5000, 0x1000) for off in (4, 8))
    m.reach(0x21B, 0x97E6)
    me = vectors(m, 0x110A8, [0xAA44] * 4)
    assert [m.get(TRF + i, 4) for i in (0, 4, 0x5C)] == [8, 0x3000000, 0x4022]
    assert [m.get(TASK + i, 4) for i in (0x2C, 0x30)] == [0x1244, 0x126D]
    assert m.values(TASK + 0xC) == m.values(TASK + 0x10) == [1, 0]
    m.reach(m.get(TASK + 0x2C, 4) - LOAD_BASE, 0x2D4EB)
    trans = vectors(m, 0x11210, [0xB502] * 4)
    assert m.values(TRANS + 8) == [2, 0, 0x6000, 0x6002]
    assert m.values(TRANS + 4) == [2, 0x6002, 0x6002] and m.values(TRF + 12) == [0]
    assert m.get(WORKER + 0x70, 4) == SCAN and m.get(SCAN + 0x14, 4) == RECORD
    return m, {
        'master': master,
        'me': me,
        'trans': trans,
        'trans_04': m.values(TRANS + 4),
        'trans_08': m.values(TRANS + 8),
    }


def exceptions(snapshot):
    # Follow the four identical entries of each worker to the diagnostics.
    # Treat each formatting call as an immediate return.
    for core, entry, end in ((2, 0x9A44, 0x97E4), (3, 0xA502, 0x9B20)):
        m = Machine(snapshot)
        m.reach(entry, 0xAFCC)
        for i in range(19):
            label = (b'**** RASC%d ABORT', b'  PC', b'  SR', b'  FAR')[i] if i < 4 else b'  R['
            assert m.program.startswith(label, m.regs['r0'] - LOAD_BASE)
            if i == 0 or i >= 4:
                assert m.regs['r1'] == (core if i == 0 else i - 4)
            m.run(m.regs['lr'] - LOAD_BASE, {0xAFCC, end})
            assert m.exit_pc == (end if i == 18 else 0xAFCC)
        assert m.decode(end)[1].split() == ['br', hex(end)]
    cases = {}
    for status in (0x6000, 0x800000, 0x10):
        m = Machine(snapshot)
        for off in (0xAE1, 0x569, 0x1D, 0x7C, 0x7D, 0x56F):
            m.put(SHARED + off, 1, 0)
        m.put(LOAD_BASE + 0x3D2A6, 1, 0)
        m.put(LOAD_BASE + 0x3D0F8, 4, 0)
        m.put(MASTER, 4, status)
        m.put(COUNTER, 4, 0)
        m.all_writes.clear()
        m.reach(0x11C26, 0x11E0 if status == 0x10 else 0x11C3A)
        if status == 0x10:
            m.reach(0x1158D, 0xD11)
            assert m.program.startswith(b'Watchdog\0', m.regs['r1'] - LOAD_BASE)
        else:
            assert m.decode(m.exit_pc)[1] == 'rte'
        assert m.values(TASK + 0x6C) == ([1] if status == 0x800000 else [])
        assert not m.get(COUNTER, 4)
        cases[hex(status)] = {
            'writes_ff02306c': m.values(TASK + 0x6C),
            'stop': 'Watchdog' if status == 0x10 else 'rte',
        }
    m, _ = boot(snapshot)
    m.put(0xFF025010, 4, 101)
    for delta in (1000, 0):
        m.regs.update(r0=delta)
        m.reach(0x912, 0x949)
        assert m.get(SHARED + 0xAE4, 4) == delta and m.get(0xFF025000, 4) == 1101
        m.regs.update(r0=WORKER, r7=ME_CPU)
        m.reach(0x9807, 0x981B)
        m.reach(0x2D4EB, 0x2D50D)
        assert all(bool(m.get(a + 4, 4) & 16) == bool(delta) for a in (MASTER, ME_CPU, TRANS))
    return {'abort_loops': ['0x97e4', '0x9b20'], 'master_ff026000': cases, 'watchdog_bit': 4}


def dequeue(x, prior, info, group):
    m, config = boot(x)
    m.reach(0x2D4EB, 0x2C309)
    assert m.get(RECORD + 8, 1) == 5 and m.get(CORE + 0x19AF, 1) == 1
    # Decode the captured reason using the TRANS dump routine on a separate stack.
    d = RingRun(m.program, m.decode)
    d.memory.update(m.memory)
    d.regs.update(r0=LOAD_BASE + 0x39200)
    d.run(0x1C5, 0x1DA)
    d.regs.update(r12=0, sp=STACK)
    d.run(0xB8B6, 0xB67E)
    assert d.regs['r2'] == RECORD
    d.run(0xB67E, 0xB6C7)
    assert d.program.startswith(b'DEQUEUE', d.regs['r3'] - LOAD_BASE)
    # Control without earlier prefetch. Stop immediately before the counter store.
    configure_source(x, x.decode, info)
    x.put(CONTEXT + 0x100, 2, 0)
    x.put(CONTEXT + 0x106, 1, 0)
    x.regs.update(r0=CONTEXT, sp=STACK, lr=0)
    x.run(0x2B2A0, 0x2B3FC, budget=24000)
    assert x.get(COUNTER, 4) == 0 and x.get(CONTEXT + 0x74, 4) == group
    for a in range(MAIL, MAIL + 0x264, 4):
        assert x.get(a, 4) == prior.get(a, 4)
        m.put(a, 4, x.get(a, 4))
    # Copy alone plus a simulated wake leaves the task waiting for production.
    m.reach(0x2C30B, 0x2C309)
    assert m.get(RECORD + 8, 1) == 5 and m.get(TASK + 0x4C, 4) == 8 and m.get(COUNTER + 8, 4) == 0
    x.run(0x2B3FC, 0x2B3FE)
    assert x.get(COUNTER, 4) == 1
    m.put(COUNTER, 4, 1)
    m.reach(0x2C30B, 0x30302)
    assert m.get(CORE + 0x19AF, 1) == m.get(TASK + 0x4C, 4) == m.get(TASK + 0x6C, 4) == 0
    assert m.get(COUNTER + 8, 4) == m.get(TASK + 0x68, 4) == 1 and not m.values(TRF + 0x10)
    # Continue ME separately. Publication already happened before these writes.
    x.run(0x2B3FE, 0x2B40E)
    assert x.get(TASK + 0x6C, 4) == x.get(TASK + 0x70, 4) == 1 and not x.get(ENGINE + 0x40, 4)
    x.run(0x2B40E, 0x2B448)
    x.regs.update(r13=CONTEXT)
    x.run(0x2B8D5, 0x2B8DA)
    direct_issue = x.run(0x2B933, 0x2B961, watch={0x2B955})
    assert len(direct_issue) == 1
    assert command(x) == command(prior)
    # Assume the allocation succeeds, then retain the boot stack and SCAN.
    m.reach(0x3039C, 0x2CF79)
    assert m.regs['r1'] == group * 2 and m.get(WORKER + 0x70, 4) == SCAN
    return m, {'boot': config, 'matching_mailbox_bytes': 0x264, 'source': command(x), 'ack_before_trf': True}


def observe(worker):
    m, _ = prepare(worker)
    width, rows = m.get(WORKER + 2, 2), m.get(WORKER, 2)
    n = width * rows
    masks = [8] + [8, 1] * n + [1] * 3
    # For the last two MBs and three zeroes, inject an unrelated bit on
    # the first wake, the requested bit on the second. All wakes are assumed.
    samples = [x for i, v in enumerate(masks) for x in ((0, v ^ 9, v) if i >= 2 * n - 3 else (v,))]
    get, put = m.get, m.put
    reads = Counter()
    commands = []
    records = []
    tail_io = []
    decoded = m.decode
    current = None
    x, y = width - 1, worker.regs['r1'] + rows - 1

    def decode(pc):
        # The interpreter decodes a load/store immediately before calling
        # get/put. Count only actual MMIO accesses, never skipped code.
        nonlocal current
        current = pc
        return decoded(pc)

    def track(a, reg=None):
        if reg:
            slot = m.regs[reg]
            if (get(slot, 2), get(slot + 2, 2)) != (x, y):
                return
        tail_io.append([len(commands), hex(current), hex(a)])

    sources = {TRF + 0x6C: 'r12', TRF + 0x48: 'r6', TRF + 0x54: 'r7', ME + 0x28: 'r7'}
    reasons = {8: 17, 1: 11}
    for reason in reasons.values():
        put(SCAN + 8 + 4 * reason, 4, 0)

    def read(a, size):
        if a >= ENGINE:
            reads[a] += 1
        if a in sources:
            track(a, sources[a])
        if a == TRF + 8:
            assert get(TRF + 12, 4) == 0 and get(RECORD, 4) == get(RECORD + 8, 1) == 0
            return samples[reads[a] - 1]
        return get(a, size)

    def write(a, size, v):
        if a == TRF + 0x10:
            if len(commands) >= n - 1:
                track(a)
            commands.append(v)
        if a == RECORD and v == 4567 and get(RECORD + 8, 1) in (11, 17):
            reason = get(RECORD + 8, 1)
            assert reasons[get(TRF + 12, 4)] == reason and m.regs['r13'] == SCAN + 8 + 4 * reason
            assert get(RECORD + 9, 1) == get(SCAN + 0x12, 1) == 0
            assert get(RECORD + 4, 2) == get(SCAN + 4, 2)
            assert get(RECORD + 6, 2) == get(SCAN + 6, 2) + get(SCAN + 8, 1)
            records.append(
                [len(commands), REASONS[reason], get(RECORD + 4, 2), get(RECORD + 6, 2), get(SCAN + 9, 1)]
            )
        put(a, size, v)

    m.decode, m.get, m.put = decode, read, write
    result = transform(m, get)
    m.decode, m.get, m.put = decoded, get, put
    assert result['waits']['TRFIRQ'] == 10 and result['waits']['MBIREAD'] == 4
    assert get(SCAN + 8 + 4 * 11, 4) == 30 and get(SCAN + 8 + 4 * 17, 4) == 12  # synthetic CR10 differences
    assert [v for a, _, v in m.all_writes if a == TRF + 12] == ([8, 0] * 2 + [1, 0] * 2) * 2 + [1, 0] * 6
    assert not any(a in (TRF + 8, TRF + 0x64) for a, _, _ in m.all_writes)
    assert reads[TRF + 8] == len(samples) and not reads[TRF + 0x64]
    assert {
        a
        for a in reads
        if ENGINE <= a < ENGINE + 0x400 or ME <= a < ME + 0x100 or MASTER <= a < MASTER + 0x5000
    } == {ME + 0x28}
    assert reads[ME + 0x28] == n
    assert len(commands) == n + 3 and all(commands[:n]) and commands[n:] == [0, 0, 0]
    assert records[::2] == records[1::2]
    assert tail_io == [
        [n - 1, '0x2c678', '0xff14006c'],
        [n - 1, '0x2ca3f', '0xff140010'],
        [n, '0x2cc64', '0xff140010'],
        [n + 1, '0x2c9a2', '0xff140048'],
        [n + 1, '0x2cc64', '0xff140010'],
        [n + 2, '0x2c977', '0xff140054'],
        [n + 2, '0x2c982', '0xff0c0028'],
        [n + 2, '0x2cc64', '0xff140010'],
    ], tail_io
    assert records[::2] == [
        [n - 2, 'MBIREAD', x - 1, y, 1],
        [n - 2, 'TRFIRQ', x, y, 1],
        [n - 1, 'MBIREAD', x, y, 1],
        *[[i, 'TRFIRQ', x, y, 0] for i in range(n - 1, n + 3)],
    ]
    return {
        'nonzero_commands': n,
        'me_28_reads': reads[ME + 0x28],
        'vdma_reads': 0,
        'injected_wakes_per_site': 2,
        'prior_commands_reason_x_y_scan09': records[::2],
        'last_mb_prior_commands_pc_mmio': tail_io,
    }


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
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        labels = {'0x5': 'DEQUEUE', **diagnostics(program, decode)}
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            group = (host.height - 1) // 32
            saved = {}
            experiment(
                m, info, host.height, job, observe=lambda g, a, b, saved=saved: saved.update({g: (a, b)})
            )
            vector_paths = exceptions(saved[group][0])
            worker, delivery = dequeue(*saved[group], info, group)
            cases[mode] = {
                'group': group,
                'paths': vector_paths,
                'delivery': delivery,
                'tail': observe(worker),
                'lower_bounds_ms': {'last_row': None, 'all_yc': None},
            }
    print(json.dumps({'scope': __doc__, 'transform_reasons': labels, 'cases': cases}, indent=2))


if __name__ == '__main__':
    main()
