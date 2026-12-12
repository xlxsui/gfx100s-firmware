"""Replay the GFX100S 2.13 AVC worker's two intermediate rings and four drain/recycle calls.

Allocator inventory, prior cursors, channel progress and batch placement are
controlled inputs. Scalar firmware instructions perform the allocations, assemble
the row record, poll the channels, recycle blocks and publish the row pointer.
"""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_slice_writer import producer_records
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

ROW = LOAD_BASE + 0x41DA0
WORKER = LOAD_BASE + 0x41E74
PICTURE = 0xFF010550
FREE = 0x620000
STACK = 0x640000
RETURN = 0x730000
BLOCKS = (0x780000, 0x790000, 0x7A0000, 0x7B0000)
PORT = 0xFF140080


class RingRun(LevelMachine):
    """Use the original scalar interpreter; model only core 0 / uncontented locking."""

    def __init__(self, program, decode):
        super().__init__(program, decode)
        self.regs = {f'r{i}': 0 for i in range(14)}
        self.regs.update(sp=STACK, lr=0)
        for base, length in ((ROW, 0x200), (0xFF000000, 0x700), (0xFF02B000, 0x40)):
            self.memory.update(dict.fromkeys(range(base, base + length), 0))
        self.all_writes = []
        self.hardware_stubs = {0x9AF5, 0xA172, 0x11CE1, 0x11D1A, 0x11D2A, 0xB1FB, 0xB220, 0xB248, 0x2C0C4}
        self.observed = {
            0x9B4F,
            0xA26C,
            0x2D20B,
            0x2D211,
            0x2D217,
            0x2D21D,
            0x2BF96,
            0x2C053,
            0x2C046,
            0x2C067,
            0x2C094,
            0x2D232,
        }
        self.steps = []

    def put(self, address, width, value):
        super().put(address, width, value)
        self.all_writes.append((address, width, value))

    def execute(self, start, *ends):
        pc = start
        for _ in range(200):
            self.steps += self.run(pc, self.hardware_stubs | set(ends), watch=self.observed, budget=5000)
            pc = self.exit_pc
            if pc in ends:
                return pc
            n, asm = self.decode(pc)
            op, args = asm.split(maxsplit=1)
            if op == 'mfcr' and args.endswith(',0x12'):
                self.regs[args.split(',')[0]] = 0
            elif op == 'clri':
                self.regs[args] = 0
            elif op == 'mtcr':
                assert args.endswith(',0xe') and self.regs[args.split(',')[0]] == 0
            else:
                assert op == 'seti' and self.regs[args] == 0
            pc += n
        raise ValueError('Native ring replay exceeded its control-instruction budget')


def allocate(m, bank, address_table, head, blocks, shift=12):
    m.put(bank + 0x10, 1, shift)
    m.put(bank + 0x11, 1, 0xFF)
    m.put(bank + 0x14, 4, (1 << shift) - 1)
    m.put(bank + 0x20, 4, address_table)
    m.put(bank + 0x24, 4, head)
    m.put(head, 1, 0)
    free_count = 0xFF000500 + 2 * shift
    m.put(free_count, 2, 2)
    free_list = FREE + 4 * ((shift - 12) << m.get(0xFF000538, 1))
    for i, address in enumerate(blocks):
        m.put(free_list + 4 * (1 - i), 4, address)
    channel = m.get(bank, 1)
    for i in range(2):
        m.regs.update(r0=bank, r1=0, r2=0, lr=LOAD_BASE + RETURN)
        m.execute(0xA21E, RETURN)
        assert m.regs['r0'] == 1 and m.get(bank + 0x18 + i * 4, 4) == blocks[i]
        assert m.get(0xFF021408 + 16 * channel, 4) == blocks[i]
    assert m.get(bank + 8, 4) == 2 << shift and m.get(free_count, 2) == 0


def case(program, decode, record, index, batch_slot, mode):
    table = struct.unpack_from('<I', bytes.fromhex(record['job_payload_hex']), 0x30)[0]
    return row_case(program, decode, table, record['mb_wh'][1], index, batch_slot, mode)


def row_case(program, decode, table, mb_h, index, batch_slot, mode, *, finish=False, header=None, layout=None):
    m = RingRun(program, decode)
    # Run the actual reset for both sets of channels. Original loop counter is
    # zero after +0xA3C4. The stored state and startup MMIO writes are native.
    m.regs.update(r10=ROW, r11=0)
    m.execute(0xA3C6, 0xA424)
    assert m.get(LOAD_BASE + 0x41E70, 1) == 2
    s = ROW + 0x68 * batch_slot
    halves = (s + 0x38, s + 0x0C)
    m.put(0xFF000514, 4, FREE)
    m.put(0xFF000538, 1, 3)
    shifts, bases = layout or ((12, 12), BLOCKS)
    sizes = [1 << shift for shift in shifts]
    blocks = tuple(b + (0x100000 if mode == 'relocated' else 0) for b in bases)
    for i, bank in enumerate(halves):
        allocate(m, bank, 0x650000 + 64 * i, 0x660000 + 64 * i, blocks[2 * i : 2 * i + 2], shifts[i])
    channels = [m.get(b, 1) for b in halves]
    tags = [m.get(b + 1, 1) for b in halves]
    assert channels == [0x14 + batch_slot, 0x16 + batch_slot]
    assert tags == [0x2C + batch_slot, 0xA + batch_slot]
    starts = [sizes[0] - 0x40, sizes[1] - 0x80]
    ends = [sizes[0] + 0x80, sizes[1] + 0x20]
    for bank, chan, port, previous, end in zip(halves, channels, tags, starts, ends):
        m.put(bank + 4, 4, previous)
        # Each of the two channel faces reports a single current buffer, and a
        # remainder that places the producer at 'end' in its byte-addressed ring.
        remain = m.get(bank + 8, 4) - end
        for face in (2 * chan, 2 * chan + 1):
            m.put(0xFF021000 + 4 * face, 4, 0x20)
            m.put(0xFF021404 + 8 * face, 4, remain)
        m.put(0xFF021A00 + 4 * port, 4, 0)
    m.put(PORT + 4 + batch_slot * 8, 4, 0)  # the 0x2c/0x2d record-port busy bit is clear
    m.put(PICTURE + 0x1C8, 4, table)
    # Preserve the distinctive width control for the original ring probes.
    if header is None:
        m.put(PICTURE + 0x23C, 2, 0x5A)
        header_info = dict(record_header_tag_control='0x5a')
    else:
        row_b, picture_23c = header
        header_info = dict(row_b=row_b, picture_23c=picture_23c)
        m.put(s + 0xB, 1, row_b)
        m.put(PICTURE + 0x23C, 2, picture_23c)
    m.put(table + 4 * index, 4, 0)
    m.put(0xFF010134, 4, 0)
    m.put(0xFF010138, 4, 0)
    m.put(WORKER + 0x74, 4, PICTURE)
    m.put(WORKER + 4, 2, mb_h)
    m.regs.update(r0=WORKER, r1=index - batch_slot, sp=STACK, lr=0)
    if finish:
        m.regs['lr'] = LOAD_BASE + 0x2D642
    m.execute(0x2CF79, 0x2CF8D)
    m.execute(0x2D102, 0x2D137)
    if batch_slot:
        # Place this row second in a two-row batch. The increment is the native
        # +0x2D262 loop back to the row-state address calculation at +0x2D137.
        m.put(m.regs['sp'] + 0x2C, 4, 1)
        m.execute(0x2D262, 0x2D137)
    assert m.regs['r5'] == index
    m.all_writes.clear()
    m.execute(0x2D137, 0x2D20B)
    assert (m.regs['r13'], m.regs['r6'], m.regs['r7'], m.regs['r8']) == (s, *halves, PICTURE)
    # Data-port writes are recorded, not transmitted on a physical bus.
    transactions = [v for a, _, v in m.all_writes if a == PORT + 8 * batch_slot]
    assert len(transactions) == 10
    assert transactions[2:] == [
        blocks[0] + starts[0],
        0x40,
        blocks[1],
        0x80,
        blocks[2] + starts[1],
        0x80,
        blocks[3],
        0x20,
    ]

    if mode == 'busy':
        # Keep bit 3 set, preserving progress counters, on the second ring only.
        m.put(0xFF021000 + 4 * (2 * channels[1] + 1), 4, 0x28)
    if mode == 'count_mismatch':
        # One different remaining-byte count on the peer face triggers delay/retry.
        m.put(0xFF021404 + 8 * (2 * channels[0] + 1), 4, sizes[0] - 0x80 + 1)
    if mode == 'inactive':
        for b in halves:
            m.put(b + 0x12, 1, 1)
    m.steps.clear()
    if mode == 'busy':
        m.execute(0x2D20B, 0x2D217)
        m.execute(0x2D217, 0x2C046)
        for _ in range(2):
            m.execute(0x2C046, 0x2C04C)
            m.execute(0x2C04C, 0x2C046)
        assert m.get(table + index * 4, 4) == 0
        return dict(held_at='0x2c046', busy_iterations=2, table_published=False)
    if mode == 'count_mismatch':
        m.execute(0x2D20B, 0x2C001)
        assert m.get(table + index * 4, 4) == 0
        return dict(retry_at='0x2c001', table_published=False)
    m.execute(0x2D20B, 0x2D236)
    calls = [
        (hex(pc), hex(regs['r0'])) for pc, _, regs in m.steps if pc in (0x2D20B, 0x2D211, 0x2D217, 0x2D21D)
    ]
    assert [a for _, a in calls] == [hex(b) for b in [halves[0], halves[0], halves[1], halves[1]]]
    published = m.get(table + index * 4, 4)
    assert published == blocks[1] + 0x80
    if finish:
        assert index == mb_h - 1 and m.decode(0x2D236)[1].split() == ['mtcr', 'r3,0xe']
        assert m.regs['r3'] == 0
        m.put(PICTURE + 0x1DC, 4, 0)  # picture A, no pending wake request
        m.put(WORKER + 0x88, 1, 0)
        m.execute(0x2D239, 0x2D642)
        return dict(row=index, table_word=hex(table + index * 4), pointer=hex(published),
                    return_code=m.regs['r0'])
    retired = []
    for i, b in enumerate(halves):
        head = m.get(0x660000 + 64 * i, 1)
        words = [m.get(0x650000 + 64 * i + 4 * j, 4) for j in range(head)]
        # +0x2BF76 advances the retirement cursor one bank behind each request.
        assert head == 2 and words == list(blocks[2 * i : 2 * i + 2])
        retired.append(list(map(hex, words)))
    return dict(
        row_index=index,
        batch_position=batch_slot,
        ring_channels=channels,
        ring_ports=tags,
        intermediate_blocks=list(map(hex, blocks)),
        **header_info,
        trf_port=hex(PORT + batch_slot * 8),
        record_words=[hex(x) for x in transactions],
        final_call_sites=calls,
        published_pointer=hex(published),
        table_word=hex(table + 4 * index),
        block_return_lists=retired,
        consistency_checks=sum(pc == 0x2C053 for pc, _, _ in m.steps),
        hardware_status_samples_at_2c046=sum(pc == 0x2C046 for pc, _, _ in m.steps),
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', required=True, type=Path)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = cli.parse_args()
    program = read_avc_program(args.dat)
    out = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for name, record in producer_records(args.dat, program, decode):
            index = record['mb_wh'][1] - 1
            out[name] = dict(
                visible_wh=record['visible_wh'],
                last_mb_row=index,
                sampled_hardware_times=0,
                one_row_batch=case(program, decode, record, index, 0, 'ready'),
                relocated_intermediate_pool=case(program, decode, record, index, 0, 'relocated'),
                second_in_batch=case(program, decode, record, index, 1, 'ready'),
                peer_busy=case(program, decode, record, index, 0, 'busy'),
                unequal_counts=case(program, decode, record, index, 0, 'count_mismatch'),
                inactive=case(program, decode, record, index, 0, 'inactive'),
            )
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    main()
