"""Probe AVC source-engine queue progress and final-worker polling from original 2.13 instructions.

This reuses the ARM packet and RASC source setup. Row scheduling, peripheral
status/counters and timing are controls. No source read transaction is modeled.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from replay_avc_yc_group import (
    CONTEXT,
    CORE,
    ENGINE,
    SHARED,
    STACK,
    arm_packets,
    configure_source,
    dispatch,
    program_group,
    setup,
)
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def queue_probe(m, channel, eq, dq, count=41):
    m.regs.update(r0=CONTEXT, sp=STACK)
    m.put(CONTEXT + 0x106, 1, channel)
    m.put(CONTEXT + 0x98 + 4 * channel, 4, count)
    m.put(STACK + 0x6C, 4, CONTEXT)
    m.put(STACK + 0x70, 4, 0)
    offset = (0x48, 0x6C)[channel]
    m.put(ENGINE + offset, 4, eq)
    m.put(ENGINE + offset + 4, 4, dq)
    m.run(0x29E91, {0x29EC0, 0x290F0})
    advance = m.exit_pc == 0x29EC0
    if advance:
        m.run(0x29EC0, 0x29EDE)
    observed = m.get(CONTEXT + 0x98 + channel * 4, 4)
    assert observed == count + int(advance)
    assert advance == ((dq & 0x80000000) == 0 and (eq & 0x7FFFFFFF) != count)
    return dict(
        channel=channel,
        eq=hex(eq),
        dq=hex(dq),
        before=count,
        after=observed,
        outcome='advance' if advance else 'wait',
    )


def finish_probe(m, idx, jobflag, busy, cleared, already_polled):
    job = m.get(CONTEXT + 0x1A8, 4)
    m.put(job + 0x258, 1, jobflag)
    m.put(CONTEXT + 7, 1, already_polled)
    m.put(ENGINE + 0x40, 4, busy)
    m.regs.update(r13=CONTEXT, sp=STACK)
    m.run(0x2BC51, {0x290F0, 0x2BC8F})
    waited = m.exit_pc == 0x290F0
    assert waited == (jobflag != 255 and not already_polled and bool(busy & 4))
    if waited:
        assert m.regs['r1'] == 0x15 and m.get(ENGINE + 0x28, 4) == 8
        # Device is made to clear/retain the bit as the wait helper returns.
        m.put(ENGINE + 0x40, 4, cleared)
        m.run(0x2BC80, {0x2BC6D, 0x2BC8F})
        stuck = m.exit_pc == 0x2BC6D
        assert stuck == bool(cleared & 4)
    else:
        stuck = False
    return dict(
        group=idx,
        job_byte_258=hex(jobflag),
        ctx_byte_7=already_polled,
        first_src_ctrl=hex(busy),
        controlled_status_after_wait=hex(cleared) if waited else None,
        entered_wait_0x15=waited,
        repeated_wait=stuck,
    )


def final_source_group(program, decode, startup, packet, height):
    # Expose the original shared work ring with free entries on core zero.
    seq = 0
    m, handoff = setup(program, decode, startup, packet, seq)
    picture = m.get(CONTEXT + 0x1A8, 4)
    first_ticket = m.get(picture + 0x242, 2)
    cap = m.get(picture + 0x240, 2)
    m.put(CORE + 0x1EC, 4, 1)
    m.put(SHARED + 0xAD4, 4, 0)
    m.put(SHARED + 0x10C, 2, 0)
    m.put(SHARED + 0x10A, 2, first_ticket)
    m.put(SHARED + 0x54, 4, seq + 1)
    final_group = (height - 1) // 32
    for idx in range(final_group + 1):
        status, writes, ordinal, ticket = dispatch(m)
        assert (status, writes, ordinal, ticket) == (0, 1, cap - idx - 1, first_ticket + idx)
        configure_source(m, decode, handoff)
        addr, remaining = program_group(m, ordinal, True)
        assert m.get(CONTEXT + 0x74, 4) == idx
        assert addr == int(handoff['plane0_vpu'], 16) + idx * handoff['group_advance']
        assert remaining == height - 32 * idx
    return m, dict(
        group_index=final_group,
        ticket=ticket,
        firmware_ordinal=ordinal,
        configured_source=hex(addr),
        remaining_lines=remaining,
    )


def controls(m, native_group, width, height):
    group = native_group['group_index']
    job = m.get(CONTEXT + 0x1A8, 4)
    assert m.get(job + 0x14, 2) == width and m.get(job + 0x16, 2) == height
    jobflag = m.get(job + 0x258, 1)
    assert jobflag != 255
    groups = (height + 31) // 32
    assert group == groups - 1
    # Probe the last scheduled group. The width-like final counter comes from
    # the original initialization; the completed software index is supplied.
    assert m.get(CONTEXT + 0x74, 4) == group
    m.regs.update(r13=CONTEXT, r10=m.get(CONTEXT + 0x74, 4))
    m.run(0x2B415, 0x2B41C)
    assert m.get(CONTEXT + 0x4E, 2) == group
    m.regs.update(r12=job, r13=CONTEXT, r0=0, r4=0)
    m.run(0x2B554, 0x2B5A3)
    terminal = m.get(CONTEXT + 0xFE, 2)
    assert terminal == ((width + 31) // 32) - 1
    assert m.get(CONTEXT + 0xFC, 2) == 0xFFFC
    m.put(CONTEXT + 0xFC, 2, terminal)
    m.regs['r13'] = CONTEXT
    m.run(0x2B8F0, 0x2B8F6)
    # Signed halfword, known nonnegative for these two final-column counters.
    assert m.decode(0x2B8F6)[1].split() == ['sexth', 'r2'] and 0 <= m.regs['r2'] < 0x8000
    m.run(0x2B8F8, 0x2BC32)
    assert m.get(CONTEXT + 0x10C, 4) == 2
    m.run(0x2BC32, 0x2BC3A)
    # The intervening calls finish other units. The busy gate is probed at its
    # separate entry without inventing completion behavior for those calls.
    cases = [
        finish_probe(m, group, jobflag, b0, b1, prior)
        for b0, b1, prior in ((4, 4, 0), (4, 0, 0), (0, 0, 0), (4, 4, 1))
    ]
    cases.append(finish_probe(m, group, 255, 4, 4, 0))
    m.put(job + 0x258, 1, jobflag)
    followup = []
    for delta in (0, 1):
        next_group = group + delta
        # Synthetic requested/booted core counts. Zero is rejected by JOB.
        # See replay_avc_src_reissue.py for the actual four-core lookahead.
        m.put(CONTEXT + 6, 1, 0)
        assert m.get(CONTEXT + 0x74, 4) == group
        assert m.get(job + 2, 2) == native_group['firmware_ordinal']
        m.put(SHARED + 0x4D, 1, delta)
        m.put(SHARED + 0x4E, 1, delta)
        m.regs.update(r13=CONTEXT, sp=STACK)
        m.run(0x2BC8F, {0x29A3B, 0x2BCC7})
        started = m.exit_pc == 0x29A3B
        if started:
            m.run(0x29A3B, 0x2BCC7)
        assert started == (next_group == group)
        followup.append(dict(delta_control=delta, checked_group=next_group, branch_issued_src_ctrl=started))
    return dict(
        group_index=group,
        native_dispatch=native_group,
        job_258=jobflag,
        native_end_counter=terminal,
        final_state=2,
        worker_end_controls=cases,
        after_poll_controls=followup,
        queue_controls=[
            queue_probe(m, ch, eq, dq) for ch in (0, 1) for eq, dq in ((41, 0), (42, 0x80000000), (42, 0))
        ],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', required=True, type=Path)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    results = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, native_group = final_source_group(program, decode, startup, packets[0], host.height)
            results[mode] = controls(m, native_group, host.width, host.height)
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
