"""Replay AVC input-completion notices and ARM output gating on GFX100S 2.13.

Simulated worker reports and physical core/lock inputs are controls. No execution
of sensor, VDMA or encoded pixels. Uses the existing firmware project's scripts.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_sps_slot import GLOBAL
from replay_encoder_completion import Completion, JOB, RING, INPUT_FIFO, STATUS_FIFO
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

INPUT_REPLY = 0x1007C000
NOTICE = 0x1007A000
SHARED = 0xFF000000
QUEUE = SHARED + 0xA3C
FRAME = 0x4A720
STEP = 0x178
SEQUENCES = (7, 8)


def shared_receiver(program, decode, host_packets):
    m = LevelMachine(program, decode)
    for addr, size in [(0x40000, 0xC200), (SHARED, 0x1020), (0xFF02B000, 0x100)]:
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    for i, (sequence, words) in enumerate(zip(SEQUENCES, host_packets)):
        item = FRAME + i * STEP
        m.put(item, 4, 2)
        m.put(item + 8, 4, sequence)
        for j, w in enumerate(words):
            m.put(item + 12 + j * 4, 4, w)
    m.put(GLOBAL + 0x3520, 1, 2)
    m.put(QUEUE + 0xE, 1, 2)
    for addr in (INPUT_REPLY, NOTICE):
        m.put(addr - 0x1000, 2, 0)
        m.put(addr, 2, 0)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0, r8=SHARED, r5=GLOBAL)
    return m


def run_receiver(m, start, stop, watch):
    # Reproduce uncontented lock and interrupt/control-register behavior on core 0.
    # Keep shared-memory copies, software matching and both packet writers native.
    core_reads = {0x11CE1: 'r11', 0xB220: 'r3', 0xAC0F: 'r3'}
    irq_saves = {0x11D1A: 'r3'}
    ignored_irq_writes = {0x11D2A, 0x11D8E, 0xB1FB, 0xB248, 0x6CE, 0xACA6}
    hooks = core_reads.keys() | irq_saves.keys() | ignored_irq_writes
    stops = hooks | {stop}
    trace = []
    for _ in range(150):
        trace.extend(m.run(start, stops - {start}, watch=watch, budget=20000))
        start = m.exit_pc
        if start == stop:
            return trace
        size, asm = m.decode(start)
        if start in core_reads:
            assert asm.startswith('mfcr')
            m.regs[core_reads[start]] = 0
        elif start in irq_saves:
            assert asm.startswith('clri')
            m.regs[irq_saves[start]] = 0
        else:
            assert asm.startswith(('mtcr', 'seti'))
        start += size
    raise RuntimeError("Input completion loop did not finish")


def consume(m):
    trace = run_receiver(m, 0x6F60, 0x7107, {0x7086})
    return [(regs['r12'] - FRAME) // STEP for _, _, regs in trace]


def packets_from(m, starts):
    return [
        [m.get(addr + 0x10 + j * 4, 4) for j in range(start, m.get(addr, 2))]
        for addr, start in zip((INPUT_REPLY, NOTICE), starts)
    ]


def worker_report(m, shared_slot, sequence):
    # Replay worker state machine against two explicit MMIO responses. The model
    # supplies the ready inputs and frame/queue state, never a pixel read event.
    ctx = 0x600000
    save = m.regs.copy()
    saved_carry = m.carry
    for base, size in ((ctx, 0x100), (0xFF010000, 0x1A00), (0xFF022000, 0x200)):
        m.memory.update(dict.fromkeys(range(base, base + size), 0))
    m.put(QUEUE + 0xC, 1, shared_slot + 1)
    m.put(QUEUE + 0xD, 1, shared_slot + 1)
    m.put(SHARED + 0x558, 4, 1)
    m.put(SHARED + 0x109, 1, 0xFF)
    m.put(SHARED + 0x110, 1, shared_slot)
    m.put(ctx + 0x50, 4, sequence)
    m.put(ctx + 0x5E, 1, 1)
    m.put(ctx + 0x61, 1, 1)
    m.put(ctx + 0x62, 1, 0xFF)
    m.put(ctx + 0x63, 1, shared_slot + 1)
    m.put(0xFF0102C0, 1, 1)
    end = 0xF000

    def run(status):
        m.regs.update(r0=ctx, sp=0x650000, lr=end + LOAD_BASE)
        m.put(0xFF0221C0, 4, status)
        start = 0x37B0C
        controls = {0x11CE1, 0x11D1A, 0x11D2A, 0x11DDB, 0xA5D7, 0x37B34}
        marks = []
        for _ in range(30):
            for pc, _, _ in m.run(start, controls | {end}, watch={0x37D2D, 0x37D76, 0x37DC3, 0xA5C1, 0xA5CE}):
                marks.append(hex(pc))
            pc = m.exit_pc
            if pc == end:
                return marks
            size, asm = m.decode(pc)
            if pc == 0x37B34:  # signed byte difference of the private queue counters
                assert asm.split() == ['sextb', 'r4']
                n = m.regs['r4'] & 255
                m.regs['r4'] = n if n < 128 else n | 0xFFFFFF00
            elif pc in (0x11CE1, 0x11D1A):
                assert asm.startswith(('mfcr', 'clri'))
                m.regs['r11' if pc == 0x11CE1 else 'r3'] = 0
            else:
                assert asm.startswith(('mtcr', 'seti')), (hex(pc), asm)
            start = pc + size
        raise RuntimeError('Worker did not return')

    blocked = run(0)
    assert blocked == ['0x37d2d'] and m.get(SHARED + 0x570, 1) == 0
    ready = run(1)
    assert ready == ['0x37d2d', '0x37d76', '0x37dc3', '0xa5c1', '0xa5ce']
    assert m.get(QUEUE + 4 + shared_slot, 1) == 2 and m.get(SHARED + 0x570, 1) == 1
    assert m.get(QUEUE + 0x10 + 68 * shared_slot, 4) == sequence
    m.regs = save
    m.carry = saved_carry
    return dict(
        worker_context_flags={'0x5e': 1, '0x61': 1, '0x66': 0},
        controlled_mmio='0xff0221c0',
        blocked_worker_pcs=blocked,
        ready_worker_pcs=ready,
    )


def run_case(segments, profile, program, decode, name):
    frames = read_surfaces(segments, profile, name, 2)['result']
    host = Completion(segments, frames, 'AVC')
    for i in range(2):
        host.register(i)
    host.start_vpu_jobs(0, 1)
    words = [host.submit_records[job] for job in JOB]
    m = shared_receiver(program, decode, words)
    assert consume(m) == [] and packets_from(m, [0, 0]) == [[], []]
    entries = []
    # B first to ensure the firmware searches by sequence. Arrival position does
    # not select the corresponding original ARM descriptor.
    for ordinal, index in enumerate((1, 0)):
        starts = [m.get(addr, 2) for addr in (INPUT_REPLY, NOTICE)]
        worker = worker_report(m, ordinal, SEQUENCES[index])
        assert consume(m) == [index]
        data, notice = packets_from(m, starts)
        assert data == [0x480BB9, *words[index]] and notice == [0x7D5]
        assert m.get(FRAME + index * STEP, 4) == 3
        host.fifo(INPUT_FIFO, 8, data[0] & 0xFFFF, data[1:])
        host.fifo(STATUS_FIFO, 0, notice[0], ())
        host.outgoing.clear()
        host.call(0x012078AC)
        host.call(0x01203970)
        assert not host.outgoing and not host.free_requests
        assert host.get(RING + index * 0x90, '2I') == (1, 1)
        assert host.get(0x01C4DC18, '18I') == tuple(words[index])
        last_pair = data[8] + (host.height - 1) // 2 * data[14]
        last_block = last_pair + (host.width - 1) // 2 * 8
        entries.append(
            dict(
                index=index,
                vpu_sequence=SEQUENCES[index],
                job=hex(data[1]),
                yc_vpu=hex(data[8]),
                pair_stride=data[14],
                final_row_pair=[host.height - 2, host.height - 1],
                final_2x2_physical=[hex(host.translate(last_block)), hex(host.translate(last_block + 7))],
                input_header=hex(data[0]),
                notice=hex(notice[0]),
                native_ring_head=m.get(GLOBAL + 0x3521, 1),
                worker=worker,
            )
        )
    # Independent experiment: arm both jobs afresh and withhold both input replies.
    timing = Completion(segments, frames, 'AVC')
    for i in range(2):
        timing.register(i)
    timing.start_vpu_jobs(0, 1)
    assert timing.feed(0x7D6, 1, flag=0x10) == []
    assert timing.get(RING + 0x90, '2I') == (1, 2) and not timing.free_requests
    callbacks = timing.feed(0x7D6, 0, flag=0x10)
    assert len(callbacks) == 2
    for index, msg in enumerate(callbacks):
        timing.finish(msg, JOB[index], True)
    for index, job in enumerate(JOB):
        timing.call(0x023441EC, 0x02344200, r5=job)
        timing.call(0x02332BEC, r0=job, r1=0x20)
        assert timing.free_requests == [x + 0x7900 for x in JOB[:index]]
        timing.call(0x02332BEC, r0=job, r1=0x40)
        assert timing.free_requests == [x + 0x7900 for x in JOB[: index + 1]]
    return dict(
        mode=name,
        wh=[host.width, host.height],
        input_returns=entries,
        with_only_input_returns=dict(host_yc_release_requests=0, host_frame_callbacks=0),
        output_end_order=[1, 0],
        without_input_returns=dict(
            end_flag="0x10",
            other_consumers=["0x20", "0x40"],
            release_requests=timing.free_records,
            physically_measured_input_reads=0,
            physically_measured_reuses=0,
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        print(
            json.dumps(
                [
                    run_case(segments, profile, program, decode, name)
                    for name in ('stock_5E', 'A1_custom_crop_and_target_3882x2912')
                ],
                indent=2,
            )
        )


if __name__ == '__main__':
    main()
