"""GFX100S 2.13 AVC TRANS worker: +2CF79 through +2D626.

The ARM-generated picture, mailbox, column scan and row return use the DAT.
Allocator inventory, previous progress, simulated queue consumers, TRF FIFO
samples, ring positions, IRQ wakeups and clocks are controls. No hardware data
plane, YC responses or physical time is modeled.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_backend_records import BLOCKS, worker
from replay_avc_row_dma import FREE, PICTURE, PORT, ROW, STACK, WORKER, RingRun, allocate
from replay_avc_src_reissue import arm_job, experiment
from replay_avc_yc_group import CORE, ENGINE, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

TRF = 0xFF140000
SDMA = 0xFF021000
CLOCK = 0xFF02B004
RECORD = CORE + 0x1994
CURSOR = CORE + 0x193C
REASONS = {11: 'TRFIRQ', 14: 'DBL_SLOT', 16: 'CIRBUF', 17: 'MBIREAD'}


def diagnostics(program, decode):
    m = RingRun(program, decode)

    def text(reg):
        i = m.regs[reg] - LOAD_BASE
        return program[i : program.index(0, i)].decode().strip()

    for offset, start, end, name in ((8, 0xB744, 0xB750, 'STATUS'), (0x64, 0xB754, 0xB75C, 'DBGSTATUS')):
        m.put(TRF + offset, 4, 321 + offset)
        m.run(start, end)
        assert m.regs['r1'] == 321 + offset and text('r0').startswith('SOC_TRF.' + name + ' ')
    m.regs['r0'] = LOAD_BASE + 0x39200
    m.run(0x1C5, 0x1DA)
    for reason, name in REASONS.items():
        m.put(RECORD, 8, 0)
        m.put(RECORD + 8, 4, reason)
        m.regs.update(r12=0, sp=STACK)
        m.run(0xB8B6, 0xB67E)
        assert m.regs['r2'] == RECORD
        m.run(0xB67E, 0xB6C7)
        assert text('r2') == 'TRANS' and text('r3') == name
    return {hex(k): v for k, v in REASONS.items()}


def spans(m, final):
    # Two faces for each of the paired channels. Move both simulated producers
    # across a block boundary while the worker is processing the batch.
    for slot in range(m.get(WORKER, 2)):
        for i, off in enumerate((0x38, 0x0C)):
            bank = ROW + slot * 0x68 + off
            shift = m.get(PICTURE + 0x24C + i, 1)
            if not final:
                idx = 2 * slot + i
                blocks = [b + slot * 0x100000 for b in BLOCKS[2 * i : 2 * i + 2]]
                allocate(m, bank, 0x650000 + 64 * idx, 0x660000 + 64 * idx, blocks, shift)
                m.put(bank + 0xC, 4, m.get(PICTURE + 0x1F0 + 4 * i, 4))
            channel, port = m.get(bank, 1), m.get(bank + 1, 1)
            assert (channel, port) == ((0x14, 0x16)[i] + slot, (0x2C, 0xA)[i] + slot)
            remain = (1 << shift) + ((-128, -32) if final else (64, 128))[i]
            for face in (2 * channel, 2 * channel + 1):
                m.put(SDMA + 4 * face, 4, 0x20)
                m.put(SDMA + 0x404 + 8 * face, 4, remain)
            m.put(SDMA + 0xA00 + 4 * port, 4, 0)


def configure(m, slot):
    # Reconstruct the configuration after both bank allocations. Use each
    # descriptor control in isolation, then retain the unmodified case.
    a = m.get(PICTURE + 0x1C4, 4)
    assert slot == [0, 1, 1]
    results = []
    for fields, word0, word5c in (
        ([1, 1, 1], 0x30020038, 0x4432),
        ([0, 0, 1], 0x32020038, 0x4462),
        ([0, 1, 0], 0x22020048, 0x4422),
        (slot, 0x32020038, 0x4422),
    ):
        for off, value in zip((8, 11, 59), fields):
            m.put(a + off, 1, value)
        m.regs.update(r7=WORKER, r13=PICTURE)
        m.run(0x3039C, 0x3040B)
        config = [m.get(TRF + off, 4) for off in (0, 4, 0x5C)]
        assert config == [word0, 0x53100001, word5c]
        results.append(dict(descriptor_08_0b_3b=fields, trf_00_04_5c=list(map(hex, config))))
    assert not any(a in (TRF + 8, TRF + 0x64) for a, _, _ in m.all_writes)
    return results


def prepare(source):
    m = RingRun(source.program, source.decode)
    m.memory.update(source.memory)
    # Restore the row-bank boot descriptors missing from the segmented worker
    # snapshot, retaining the actual batch length and caller's stack.
    m.regs.update(r10=ROW, r11=0)
    m.execute(0xA3C6, 0xA424)
    m.put(LOAD_BASE + 0x41E70, 1, m.get(WORKER, 2))
    m.put(0xFF000514, 4, FREE)
    m.put(0xFF000538, 1, 3)
    spans(m, False)
    descriptor = m.get(PICTURE + 0x1C4, 4)
    configs = configure(m, [m.get(descriptor + off, 1) for off in (8, 11, 59)])
    m.regs = source.regs.copy()
    assert m.regs['r0'] == WORKER and m.regs['lr'] == LOAD_BASE + 0x2D642
    assert m.get(m.get(WORKER + 0x70, 4) + 0x14, 4) == RECORD
    for slot in range(m.get(WORKER, 2)):
        m.put(m.get(PICTURE + 0x1C8, 4) + 4 * (m.regs['r1'] + slot), 4, 0)
    m.put(TRF + 0x6C, 4, 1 << 24)  # one synthetic word per MB
    for offset in (0x48, 0x54):
        m.put(TRF + offset, 4, 0)
    m.put(0xFF0C0028, 4, 0)
    m.put(m.get(WORKER + 0x68, 4), 4, 0xFFFFFFFF)
    for offset in (0xC0, 0xD4, 0xCC):
        m.put(SDMA + offset, 4, 0)
    m.put(CURSOR, 4, 0)
    m.put(CLOCK, 4, 4567)
    m.hardware_stubs.add(0x2D236)
    m.all_writes.clear()
    return m, configs


def resume(m, credits, peek):
    code = m.regs['r0']
    reason = code & 255
    pc = m.regs['lr'] - LOAD_BASE
    if reason in (11, 17):
        assert pc in ((0x2CECF,) if reason == 11 else (0x2CF51, 0x2CF23))
        assert peek(TRF + 12, 4) == (1 if reason == 11 else 8)
    elif reason == 14:
        assert pc == 0x2CBDD
        m.put(CORE + 0x194C + m.get(m.regs['r12'] + 0x78, 4), 1, 0)
    else:
        assert pc == 0x2C3AE and code == 0x1F410
        old, head = m.get(CURSOR, 4), m.get(WORKER + 0x28, 4)
        row, needed = m.get(CORE + 0x1942, 2), m.regs['r9']
        assert ((old - head - 1) & 31) <= needed < ((row - head - 1) & 31)
        credits.append([old, head, row, needed])
        # Consumer assumed caught up to the row count only at a stall.
        m.put(CURSOR, 4, row & 31)
    m.run(0x2C2C0, 0x2C2D8)
    m.regs['r2'] = 10  # synthetic CR 10
    m.run(0x2C2DB, {0x2C306, 0x2C31F})
    assert m.get(RECORD, 4) == 4567 and m.get(RECORD + 8, 1) == reason
    if code >> 8:
        assert m.exit_pc == 0x2C31F
        m.run(0x2C31F, 0x2C314)
    else:
        assert m.exit_pc == 0x2C306 and m.decode(0x2C309)[1] == 'wait'
        m.run(0x2C30B, 0x2C314)
    assert m.get(RECORD + 8, 1) == 0
    m.regs['r2'] = 13
    m.run(0x2C317, pc)
    return pc


def transform(m, peek):
    m.execute(0x2CF79, 0x2C434)
    n = m.get(WORKER, 2) * m.get(WORKER + 2, 2)
    assert m.regs['r2'] == n
    pc = 0x2C434
    waits = Counter()
    credits = []
    for _ in range(6 * n + 100):
        m.run(pc, {0x2C838, 0x2C8B4, 0x2C2C0, 0x2D102, 0x2CE9F}, budget=10000)
        pc = m.exit_pc
        if pc == 0x2D102:
            return dict(waits=waits, cursor_head_row_needed=credits)
        if pc == 0x2C2C0:
            waits[REASONS[m.regs['r0'] & 255]] += 1
            pc = resume(m, credits, peek)
        elif pc == 0x2CE9F:
            # Assume a separate consumer takes the posted MB information.
            assert m.decode(0x2CEA2)[1] == 'wait'
            a = m.regs['r11']
            m.put(m.get(a, 4) + 4, 4, m.get(m.get(a + 4, 4), 4))
            pc = 0x2CEA4
        else:
            reg = 'r4' if pc == 0x2C838 else 'r3'
            assert m.decode(pc)[1].split() == ['sextb', reg]
            v = m.regs[reg] & 255
            m.regs[reg] = v if v < 128 else v | 0xFFFFFF00
            pc += 2
    raise RuntimeError('TRANS column loop budget exceeded')


def trial(snapshot, group, stalled):
    m, configs = prepare(snapshot)
    width, rows = m.get(WORKER + 2, 2), m.get(WORKER, 2)
    n = width * rows
    table = m.get(PICTURE + 0x1C8, 4) + 8 * group
    masks = [8] + [8, 1] * n + [1] * 3
    # Two failed polls at entry, at the last MB's two tests, and at each
    # of the three trailing iterations. Supply all unrelated bits as ones.
    delays = {0, 2 * n - 1, 2 * n, 2 * n + 1, 2 * n + 2, 2 * n + 3} if stalled else set()
    samples = [
        v for i, mask in enumerate(masks) for v in ((0xFFFFFFFF ^ mask, 0, mask) if i in delays else (mask,))
    ]
    reads = Counter()
    port_checks = []
    get = m.get

    def read(a, size):
        assert not ENGINE <= a < ENGINE + 0x300
        if TRF <= a < TRF + 0x100:
            reads[a] += 1
            if a == TRF + 8:
                return samples[reads[a] - 1]
            if a in (PORT + 4, PORT + 12):
                slot = (a - PORT - 4) // 8
                assert slot < rows and not get(table + 4 * slot, 4)
                if stalled and reads[a] % 2:
                    caller = get(m.regs['sp'] + 4, 4) - LOAD_BASE
                    assert caller == (0x2D039, 0x2D169, 0x2C010)[reads[a] // 2]
                    sent = sum(dest == a - 4 for dest, _, _ in m.all_writes)
                    assert sent == (10 if caller == 0x2C010 else 0)
                    port_checks.append([slot, hex(caller), sent])
                    return 1
                return 2  # bit 1 alone does not hold the poll
        return get(a, size)

    m.get = read
    result = transform(m, get)
    assert not get(table + 4 * (rows - 1), 4)
    spans(m, True)
    m.execute(0x2D102, 0x2D642)
    assert m.regs['r0'] == 0
    m.execute(0x2D642, 0x2D626)
    del m.get
    writes = m.all_writes

    def values(a):
        return [v for addr, _, v in writes if addr == a]

    assert not values(TRF + 8) and not values(TRF + 0x64) and not reads[TRF + 0x64]
    assert reads[TRF + 8] == len(samples)
    assert reads[TRF + 0x6C] == reads[TRF + 0x54] == n and reads[TRF + 0x48] == n + 3
    control = values(TRF + 12)
    assert control == ([8, 0] * 4 + [1, 0] * 8 if stalled else [])
    cmds = values(TRF + 0x10)
    assert len(cmds) == n + 3 and all(cmds[:n]) and cmds[n:] == [0, 0, 0]
    workspace = m.get(WORKER + 0x7C, 4)
    addresses = [workspace + (16 + i) * 400 for i in range(width)]
    assert values(SDMA + 0x5A0) == addresses
    assert values(SDMA + 0x580) == values(SDMA + 0x598) == [a + 56 for a in addresses]
    assert values(SDMA + 0x584) == values(SDMA + 0x59C) == [0x1000020] * width
    assert values(SDMA + 0x5A4) == values(SDMA + 0x5AC) == [0x1000038] * width
    records = []
    for slot in range(rows):
        data = PORT + 8 * slot
        assert not values(data + 4) and reads[data + 4] == (6 if stalled else 3)
        words = values(data)
        assert len(words) == 10 and words[:2] == [width << 16, 0]
        assert [words[i] for i in (3, 5, 7, 9)] == [64, 128, 128, 32]
        cell = table + 4 * slot
        assert values(cell) == [words[4] + words[5]]
        records.append(
            dict(
                row=2 * group + slot, port=hex(data), pointer=hex(m.get(cell, 4)), words=list(map(hex, words))
            )
        )
    assert result['waits']['MBIREAD'] == (4 if stalled else 0)
    assert result['waits']['TRFIRQ'] == (8 if stalled else 0)
    assert m.get(CORE + 0x1942, 2) == m.get(CORE + 0x194A, 2) == width
    assert m.get(CORE + 0x2C0, 1) == snapshot.get(CORE + 0x2C0, 1) + 1
    return dict(
        **result,
        group=group,
        configs=configs,
        reads={hex(a): count for a, count in sorted(reads.items())},
        controls_0c=control,
        blocked_slot_return_pc_words_sent=port_checks,
        commands=n,
        trailing_zeroes=3,
        columns=width,
        last_32=hex(addresses[-1] + 56),
        last_56=hex(addresses[-1]),
        records=records,
        return_code=0,
        row_groups_added=1,
    )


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
        labels = diagnostics(program, decode)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            saved = {}
            experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: b}))
            group = (host.height - 1) // 32
            snapshot = worker(saved[group], group)
            ready, stalled = [trial(snapshot, group, flag) for flag in (False, True)]
            assert ready['records'] == stalled['records']
            cases[mode] = dict(ready=ready, stalled=stalled, lower_bounds_ms=dict(last_row=None, all_yc=None))
    print(json.dumps(dict(scope=__doc__, transform_reasons=labels, cases=cases), indent=2))


if __name__ == '__main__':
    main()
