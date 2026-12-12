"""Check the AVC OUTPUT stripe condition against reference setup and source-side polls.

Only firmware instructions execute. Allocation, scheduling, wait returns, MMIO
values and counters are controls. No device transactions or clocks are simulated.
"""

import argparse
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_live_stripe_tail import PRIVATE, WORKER, capture_tickets, receive_worker, run_worker
from replay_avc_pipe_end_event import probe
from replay_avc_source_status import final_source_group, finish_probe, queue_probe
from replay_avc_yc_group import CONTEXT, ENGINE, SHARED, STACK, arm_packets, program_group
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def reference(m, ref_id, base):
    # Follow the firmware's private refbank dump and entry-zero pointer column.
    m.run(0x5A4, 0x5A9)
    bank = m.regs['r12']
    assert bank == 0x4BB74
    m.put(bank, 1, 1)
    m.put(bank + 4, 4, base)
    m.put(bank + 8, 4, 0)
    m.run(0x5C5, 0x5CA)
    assert m.program[m.regs['r0'] - LOAD_BASE :].startswith(b'   idx sta ref_addr')
    m.run(0x5CE, 0x5DD)
    assert m.regs['r3'] == base
    # Control successful allocation of private entry zero.
    m.put(STACK + 12, 4, ref_id)
    m.regs.update(sp=STACK, r13=0)
    m.run(0x119B8, 0x119E6)
    assert m.get(SHARED + 0x2A0 + 20 * ref_id, 4) == base


def output_setup(program, decode, picture, base):
    m = receive_worker(program, decode, picture, mailbox_slot=0)
    skip = m.get(PRIVATE + 0x3FE, 1)
    assert skip == int(not picture[0x256])
    reference(m, picture[0x258], base)
    writes = {}
    put = m.put

    def record(addr, width, value):
        if ENGINE <= addr < ENGINE + 0x400:
            writes[hex(addr - ENGINE)] = hex(value & 0xFFFFFFFF)
        put(addr, width, value)

    m.put = record
    m.regs.update(r11=PRIVATE, r10=WORKER, r13=picture[0] & 1, sp=STACK)
    m.run(0x38616, 0x38ADA)
    # Prior worker drained. Skip the wait call, then follow the actual setup choice.
    m.run(0x38ADD, {0x38B8F, 0x38AF2})
    if not skip:
        assert m.exit_pc == 0x38B8F
        saved = m.regs.copy()
        m.run(0xA5FF, 0xA857)
        m.regs = saved
        assert m.get(ENGINE + 0xE8, 4) == base
    else:
        assert m.exit_pc == 0x38AF2
    # Omit cache touches, auxiliary unit setup and the pixel processing loop.
    m.run(0x38B05, 0x387F3)
    m.run(0x389CD, 0x38A44)
    m.put = put
    assert m.get(WORKER + 0x66, 1) == skip
    assert ('0x1d4' in writes) == ('0x19c' in writes) == ('0xe8' in writes) == (not skip)
    if not skip:
        group = m.get(WORKER + 0x5C, 2)
        cols = m.get(ENGINE + 4, 4)
        rows = m.get(PRIVATE + 0x43C, 2)
        pad = picture[0x253]
        assert pad == 4 and rows == (int.from_bytes(picture[0x32:0x34], 'little') + pad + 15) // 16
        assert m.get(ENGINE + 8, 4) == min(2, rows - 2 * group)
        assert m.get(ENGINE + 0x1AC, 4) == group * 2 * cols * 16
        assert m.get(ENGINE + 0x19C, 4) == ((rows * cols * 16 + 127) & ~127) + group * cols * 768
    return m, writes


def poll(m, sample, status):
    reads = []
    get = m.get

    def observe(addr, width):
        if ENGINE <= addr < ENGINE + 0x400:
            reads.append(hex(addr))
        return get(addr, width)

    m.get = observe
    result = run_worker(m, sample['issued_ticket'], status, 17)
    m.get = get
    expected = ['0xff0221c0'] if result['status_polled'] else []
    if expected and status:
        expected.append('0xff0221a8')
    assert reads == expected, reads
    passed = bool(status or not result['status_polled'])
    assert result['tail_written'] == passed
    assert result['completion_published'] == (passed and sample['picture_ordinal'] == 0)
    return dict(
        status=hex(status),
        reads=reads,
        tail=result['tail'] if passed else None,
        report=result['completion_published'],
    )


def matrix(me, last, worker, sample):
    rows = []
    job = me.get(CONTEXT + 0x1A8, 4)
    flag = me.get(job + 0x258, 1)
    assert flag != 255
    # Compare the same controlled register values at three separate code entries.
    # For the drain ticket the source-side probes still belong to group 90.
    memory, regs, carry = worker.memory.copy(), worker.regs.copy(), worker.carry
    for busy, (eq, dq), ready in product((0, 4), ((41, 0), (42, 1 << 31), (42, 0)), (0, 1)):
        queues = [queue_probe(me, ch, eq, dq) for ch in (0, 1)]
        gate = finish_probe(me, last, flag, busy, busy, 0)
        for off in (0x40, 0x48, 0x4C, 0x6C, 0x70):
            worker.put(ENGINE + off, 4, me.get(ENGINE + off, 4))
        result = poll(worker, sample, ready)
        assert result['reads'] and bool(result['tail']) == bool(ready)
        rows.append(
            dict(
                src_ctrl=busy,
                me_wait=gate['repeated_wait'],
                eq=eq,
                dq=hex(dq),
                queues=[q['outcome'] for q in queues],
                output=result,
            )
        )
        # Re-arm the original entry state for the next independent trial.
        worker.memory, worker.regs, worker.carry = memory.copy(), regs.copy(), carry
    return rows


def stats(program, decode, captures, values):
    previous = None
    records = []
    for (sample, picture), value in zip(captures, values):
        previous, result = probe(
            program, decode, picture, sample, 0, 1000, (640, 32), previous, statistics=value
        )
        records.append(previous.get(SHARED + 0xA4C + 0x28, 4))
    packet = result['wire_fields']
    afbc = previous.get(LOAD_BASE + 0x397AC + 12 + 56, 4)
    assert afbc == records[-1] == sum(values), (afbc, records, values)
    return dict(stat_controls=values, ring_28=records, wire_afbc_bytes=afbc, **packet)


def reference_event(m, picture, host):
    # Probe the optional reference export path on the retained A record.
    # Enter after its enable checks. Do not force an event in the normal run.
    slot = 0x471FC
    ref_id = m.get(slot + 0x137, 1)
    assert ref_id == picture[0x258]
    reference(m, ref_id, 0x60000000)
    m.regs.update(r9=LOAD_BASE + 0x394AC, r11=0, sp=STACK)
    m.run(0x71D1, 0xACE8)
    msg = LOAD_BASE + 0x397AC
    assert [m.get(msg + i, 4) for i in (0, 4, 8)] == [0x7E0, 44, 4]
    fields = [m.get(msg + 12 + i * 4, 4) for i in range(8)]
    addr, w, h, cols, rows, left, top, size = fields
    assert (addr, w, h, top) == (0x60000000, host.width, host.height, picture[0x253]), fields
    assert rows == (h + top + 15) // 16 and cols == (w + 15) // 16
    return dict(
        ref_addr=hex(addr),
        visible=[w, h],
        mb=[cols, rows],
        crop=[left, top],
        size=size,
        last_visible_ref_y=h - 1 + top,
        last_visible_ref_group=(h - 1 + top) // 32,
    )


def trial(program, decode, startup, packet, host):
    _, captures = capture_tickets(program, decode, startup, packet, 0, 0)
    me, source = final_source_group(program, decode, startup, packet, host.height)
    last = source['group_index']
    assert source['configured_source'] == captures[0][0]['vpu_group_base']
    job = me.get(CONTEXT + 0x1A8, 4)
    assert me.get(job + 0x256, 1) == 1
    inputs = []
    for enabled in (1, 0):
        me.put(job + 0x256, 1, enabled)
        addr, lines = program_group(me, source['firmware_ordinal'], True)
        inputs.append([hex(addr), lines, hex(me.get(ENGINE + 0x40, 4))])
    assert inputs[0] == inputs[1] and inputs[0][0] == source['configured_source']
    me.put(job + 0x256, 1, 1)
    groups = []
    for sample, picture in captures:
        assert picture[0x256] == 1
        m, writes = output_setup(program, decode, picture, 0x60000000)
        _, changed = output_setup(program, decode, picture, 0x64000000)
        assert writes.keys() == changed.keys() and [k for k in writes if writes[k] != changed[k]] == ['0xe8']
        nonzero = []
        for value in (2, 1 << 31):
            test, _ = output_setup(program, decode, picture, 0x60000000)
            nonzero.append(poll(test, sample, value))
        modified = bytearray(picture)
        modified[0x256] = 0
        skip, disabled = output_setup(program, decode, bytes(modified), 0x60000000)
        bypass = poll(skip, sample, 0)
        assert not bypass['reads']
        groups.append(
            dict(
                sample=sample,
                ref_id=picture[0x258],
                pad=picture[0x253],
                rows=m.get(PRIVATE + 0x43C, 2),
                vdma=writes,
                changed_ref_e8=changed['0xe8'],
                disabled_writes=disabled,
                bypass=bypass,
                other_nonzero=nonzero,
                matrix=matrix(me, last, m, sample),
            )
        )
    counters = [
        stats(program, decode, captures, values)
        for values in ([[0], [1024]] if len(captures) == 1 else [[0, 0], [1024, 0], [0, 256], [1024, 256]])
    ]
    event = reference_event(me, captures[0][1], host)
    cols, rows = event['mb']
    assert event['last_visible_ref_group'] == groups[-1]['sample']['group']
    for index, group in enumerate(groups):
        regs = group['vdma']
        assert group['rows'] == rows and int(regs['0x4'], 16) == cols
        end = int(regs['0x19c'], 16) + int(regs['0x8'], 16) * cols * 384
        after = groups[index + 1 :]
        assert end == (int(after[0]['vdma']['0x19c'], 16) if after else event['size'])
        group['reference_body_end_exclusive'] = end
    return dict(
        source=source,
        optional_ref_event=event,
        source_program_256_on_off=inputs,
        groups=groups,
        counters=counters,
        lower_bound_ms=dict(last_visible_row=None, all_yc=None),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    program = read_avc_program(args.dat)
    segments, profile = read_segments_and_profile(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            cases[mode] = trial(program, decode, startup, packets[0], host)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
