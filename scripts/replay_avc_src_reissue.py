"""Replay the stock ARM JOB, AVC core counts and both ME source issue paths.

Core admission, timing of status changes and task availability are controls.
No hardware DMA, source responses or elapsed times are modeled.
"""

import argparse
from copy import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_yc_group import (
    CONTEXT,
    CORE,
    ENGINE,
    SHARED,
    STACK,
    QUEUE_STATE,
    arm_packets,
    configure_source,
    dispatch,
    setup,
)
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import DRIVER, SessionRun, session_options
import unicorn


def arm_job(segments, profile):
    run = SessionRun(segments, profile)
    run.cpu.mem_map(DRIVER, 0x10000)
    for pointer, offset in ((0x01BFFF48, 0x4000), (0x01BF6948, 0x6000), (0x01C48CB8, 0x7000)):
        run.put(pointer, 'I', DRIVER + offset)
    for debug in (0x01208710, 0x012087D4):
        run.simple[debug] = 0
        run.cpu.hook_add(unicorn.UC_HOOK_CODE, run.hook, begin=debug, end=debug)
    run.call(0x01207620, 0x012062A4)
    words = run.get(DRIVER + 0x4000, '3I')
    assert words == (0x803F1, 4, 0) and run.get(DRIVER + 0x6002, 'H') == (3,)
    return words


def signed_byte(m, pc):
    assert m.decode(pc)[1].split() == ['sextb', 'r4']
    v = m.regs['r4'] & 255
    m.regs['r4'] = v if v < 128 else v | 0xFFFFFF00


def admit(program, decode, words):
    m = LevelMachine(program, decode)
    for base, size in ((SHARED, 0x1100), (CORE, 0x300), (STACK, 32)):
        m.memory.update(dict.fromkeys(range(base, base + size), 0))
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=STACK, lr=0, r13=STACK)
    # Payload is at +8 in the decoded request. Reject the former zero-distance control.
    for off, value in ((8, 0), (12, words[2])):
        m.put(STACK + off, 4, value)
    m.run(0x39BE, 0xD11)
    assert m.program[m.regs['r1'] - LOAD_BASE :].startswith(b'Job message: Number of cores can not be zero.')
    m.put(STACK + 8, 4, words[1])
    m.run(0x39BE, 0x39F9)
    m.run(0x39FD, 0x3A4A)
    assert m.get(SHARED + 0x2C, 4) == 4 and m.get(SHARED + 0x2B, 1) == 0x84
    m.put(SHARED, 4, 0x80)  # unassigned session core count
    slots = []
    for n in range(1, 5):
        m.put(CORE + 8, 1, n - 1)
        m.regs.update(sp=STACK, lr=0)
        m.run(0x4811, 0x483C)
        signed_byte(m, 0x483C)
        m.run(0x483E, 0x48CD)
        signed_byte(m, 0x48CD)
        m.run(0x48CF, 0x4965)
        m.run(0x4969, 0x49AF)
        m.run(0xBB18, 0xBB3A)
        m.run(0xBB3E, 0xBB47)
        requested = m.regs['r1']
        assert m.program[m.regs['r0'] - LOAD_BASE :].startswith(b'live_job->requested_number_of_cores')
        m.run(0xBB4B, 0xBB52)
        assert m.program[m.regs['r0'] - LOAD_BASE :].startswith(b'live_job->cores_booted')
        assert (requested, m.regs['r1']) == (4, n)
        slots.append((requested, n))
    return slots


def clone(m):
    fork = copy(m)
    fork.memory = m.memory.copy()
    fork.regs = m.regs.copy()
    return fork


def run(m, start, stop):
    watch = {
        0x2BDBC,
        0x2B40E,
        0x2BCC2,
        0x2B1F1,
        0x2B955,
        0x2BB91,
        0x2BB9A,
        0x2BC67,
        0x2BC78,
        0x2BC87,
        0x2BC89,
        0x2BC96,
        0x29C0B,
        0x29C19,
        0x29C22,
        0x29A3B,
        0x29B7B,
        0x29C46,
        0x29C49,
    }
    accesses = []
    get, put = m.get, m.put

    def read(addr, width):
        value = get(addr, width)
        if addr == ENGINE + 0x40:
            accesses.append(('r', value))
        return value

    def write(addr, width, value):
        if addr == ENGINE + 0x40:
            accesses.append(('w', value))
        put(addr, width, value)

    m.get, m.put = read, write
    try:
        hits = m.run(start, stop, watch=watch, budget=24000)
    finally:
        del m.get, m.put
    # Account for every scalar SRC_CTRL access, including the drain branch.
    assert [op for op, _ in accesses] == [
        'r' if pc in (0x2BDBC, 0x2BB91, 0x2BC67, 0x2BC89) else 'w'
        for pc, _, _ in hits
        if pc in (0x2BDBC, 0x2BB91, 0x2BC67, 0x2BC89, 0x29C46, 0x2B955)
    ]
    for pc, _, regs in hits:
        if pc == 0x29C0B:
            assert regs['r1'] == get(CONTEXT + 0x74, 4) + get(SHARED + 0x4D, 1)
        if pc == 0x29C19:
            assert regs['r2'] == regs['r1'] * 2
    return [hex(pc) for pc, _, _ in hits]


def prepare(m, group):
    # Mailbox credit and first column/channel are controlled. Retain the
    # previous prefetch flag, five-word record and device command for this lane.
    m.put(CONTEXT + 0x100, 2, 0)
    m.put(CONTEXT + 0x106, 1, 0)
    m.regs.update(r0=CONTEXT, sp=STACK, lr=0)
    path = run(m, 0x2B2A0, {0x2BCC2, 0x2B448})
    assert m.get(CONTEXT + 0x74, 4) == group
    if m.exit_pc == 0x2BCC2:
        # This isolated issue replay assumes the preceding ME record has
        # drained. replay_avc_me_idle.py tests the actual producer and wait.
        m.put(m.get(CONTEXT + 0xF4, 4) + 4, 4, 0xFFFFFFFF)
        m.put(CORE + 0x1F6, 2, m.get(CORE + 0x1F4, 2))
        path += run(m, 0x2BCC2, 0x2B297)
        path += run(m, 0x2B29A, 0x2BCC7)
        return dict(path=path, source=None)
    assert m.get(CONTEXT + 7, 1) == 0
    m.regs.update(r13=CONTEXT)
    path += run(m, 0x2B8D5, 0x2B8DA)
    path += run(m, 0x2B933, 0x2B961)
    return dict(path=path, source=command(m))


def command(m):
    return [hex(m.get(ENGINE + 0xDC, 4)), m.get(ENGINE + 0x1C8, 4), hex(m.get(ENGINE + 0x40, 4))]


def follow(m, early=False):
    path = []
    ctrl = m.get(ENGINE + 0x40, 4)
    assert ctrl == 0x1007
    m.regs.update(r13=CONTEXT, r0=m.get(CONTEXT + 0x1A8, 4), sp=STACK)
    m.put(CONTEXT + 0x100, 2, 1)
    if early:
        m.put(ENGINE + 0x40, 4, ctrl & ~4)
    path += run(m, 0x2BB74, 0x2B8F0)
    assert m.get(CONTEXT + 7, 1) == early
    path += run(m, 0x2BC51, {0x290F0, 0x2BCC7})
    if not early:
        assert m.exit_pc == 0x290F0 and m.get(ENGINE + 0x28, 4) == 8
        path += run(m, 0x2BC80, 0x290F0)
        assert m.get(ENGINE + 0x40, 4) == ctrl
        m.put(ENGINE + 0x40, 4, ctrl & ~4)
        path += run(m, 0x2BC80, 0x2BCC7)
        assert m.get(ENGINE + 0x28, 4) == 0
    assert m.exit_pc == 0x2BCC7
    assert path.count('0x2bc89') == (0 if early else 2)
    assert path.count('0x2bc67') == int(not early)
    assert path.count('0x29c46') == path.count('0x29a3b') == m.get(CONTEXT + 6, 1)
    return dict(path=path, registers_after=command(m), prefetch=m.get(CONTEXT + 6, 1))


def no_reference(m):
    # The caller changed only the reference index before source initialization.
    # Hold bit 2 low. Check which other bit now controls the in-loop decision.
    controls = []
    for value in (0x1003, 0x1002):
        x = clone(m)
        x.regs.update(r13=CONTEXT, r0=x.get(CONTEXT + 0x1A8, 4), sp=STACK)
        x.put(CONTEXT + 0x100, 2, 1)
        x.put(ENGINE + 0x40, 4, value)
        path = run(x, 0x2BB74, 0x2B8F0)
        assert '0x2bdbc' in path and ('0x2bb9a' in path) == (value == 0x1002)
        path += run(x, 0x2BC51, 0x2BCC7)
        assert '0x2bc67' not in path and '0x29c46' not in path
        controls.append(dict(status=hex(value), path=path))
    return controls


def experiment(m, info, height, words, *, observe=None):
    slots = admit(m.program, m.decode, words)
    pic = m.get(CONTEXT + 0x1A8, 4)
    m.put(CORE + 0x1EC, 4, 1)
    m.put(SHARED + 0xAD4, 4, 0)
    m.put(SHARED + 0x10C, 2, 0)
    m.put(SHARED + 0x10A, 2, m.get(pic + 0x242, 2))
    m.put(SHARED + 0x54, 4, 1)
    m.put(SHARED + 0x4D, 1, slots[-1][0])
    m.put(SHARED + 0x4E, 1, slots[-1][1])
    last = (height - 1) // 32
    cap = m.get(pic + 0x240, 2)
    assert cap == (68 if height == 2160 else 92)
    # Rotate four controlled queue histories. Keep shared dispatch state,
    # original ordinal and ticket. Execution order does not represent elapsed time.
    queues = [[0, 4, 0] for _ in range(4)]
    lanes = [None] * 4
    issued = []
    per_lane = [[] for _ in range(4)]
    details = []
    checks = {}
    for group in range(cap):
        lane = group % 4
        fields = ((6, 2), (8, 1), (10, 1))
        for (off, size), value in zip(fields, queues[lane]):
            m.put(QUEUE_STATE + off, size, value)
        status, writes, ordinal, ticket = dispatch(m)
        assert (status, writes, ticket, ordinal) == (0, 1, group, cap - group - 1)
        queues[lane] = [m.get(QUEUE_STATE + off, size) for off, size in fields]
        x = clone(m)
        if group == last:
            direct = clone(m)
            configure_source(direct, direct.decode, info)
            checks['no_prior_prefetch'] = prepare(direct, group)
            assert '0x2b955' in checks['no_prior_prefetch']['path']
            alt = clone(m)
            alt.put(pic + 0x258, 1, 255)
            configure_source(alt, alt.decode, info)
            checks['forced_no_ref'] = prepare(alt, group)
            assert checks['forced_no_ref']['source'][2] == '0x1003'
            checks['alternate_poll'] = no_reference(alt)
        configure_source(x, x.decode, info)
        assert x.get(pic + 0x258, 1) == 0 and x.get(CONTEXT + 0xDC, 4) == 0x1007
        if lanes[lane]:
            prev = lanes[lane]
            for base, size in ((CONTEXT + 6, 1), (CONTEXT + 0x21C, 20), (ENGINE, 0x300)):
                for i in range(size):
                    x.put(base + i, 1, prev.get(base + i, 1))
        carried = x.get(CONTEXT + 6, 1)
        cmd = prepare(x, group)
        cmd.update(group=group, ticket=ticket, carried=carried)
        if observe is not None and group >= last - 3:
            observe(group, clone(m), clone(x))
        if group in (last - 4, last - 3, last, last + 1):
            details.append(cmd)
        if group > last:
            busy = clone(m)
            configure_source(busy, busy.decode, info)
            busy.put(ENGINE + 0x40, 4, 0x1007)
            checks['drain_with_bit2_set'] = prepare(busy, group)
            assert checks['drain_with_bit2_set'] == dict(path=cmd['path'], source=None)
            assert busy.get(ENGINE + 0x40, 4) == 0x1007
            assert '0x2b1f1' in cmd['path'] and cmd['source'] is None and not carried
            continue
        assert carried == int(group >= 4)
        assert cmd['source'] == [
            hex(int(info['plane0_vpu'], 16) + group * info['group_advance']),
            height - 32 * group,
            '0x1007',
        ]
        assert cmd['path'].count('0x2b955') == cmd['path'].count('0x29a3b') == 1 - carried
        if not carried:
            issued.append(group)
            per_lane[lane].append(group)
        if group == last - 4:
            few = clone(x)
            few.put(SHARED + 0x4E, 1, slots[-2][1])
            checks['only_three_booted'] = follow(few)
            assert not checks['only_three_booted']['prefetch']
        if group == last:
            assert checks['no_prior_prefetch']['source'] == cmd['source']
            invalid = clone(x)
            invalid.put(SHARED + 0x4D, 2, 0)
            checks['rejected_zero_core_counterfactual'] = follow(invalid)
            assert checks['rejected_zero_core_counterfactual']['prefetch'] == 1
            assert command(invalid) == cmd['source']
        cmd.update(early=follow(clone(x), True), late=follow(x))
        assert cmd['early']['registers_after'] == cmd['late']['registers_after']
        for choice in ('early', 'late'):
            outcome = cmd[choice]
            assert outcome['prefetch'] == int(group + 4 <= last)
            if group + 4 > last:
                assert outcome['registers_after'][2] == '0x1003'
            else:
                assert outcome['registers_after'][0] == hex(
                    int(info['plane0_vpu'], 16) + (group + 4) * info['group_advance']
                )
        if cmd['late']['prefetch']:
            issued.append(group + 4)
            per_lane[lane].append(group + 4)
        lanes[lane] = x
    assert sorted(issued) == list(range(last + 1))
    assert [lane[-1] for lane in per_lane] == [max(range(i, last + 1, 4)) for i in range(4)]
    return dict(
        last_source_per_lane=[lane[-1] for lane in per_lane],
        cores=slots,
        capacity=cap,
        issue_count=len(issued),
        source_groups_in_replay_order=issued,
        selected=details,
        controls=checks,
        lower_bound_ms=dict(last_visible_row=None, all_yc=None),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553 and startup['bitrate_bps'] == 101711872
    words = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            cases[mode] = experiment(m, info, host.height, words)
    print(json.dumps(dict(scope=__doc__, job_ring=[hex(w) for w in words], cases=cases), indent=2))


if __name__ == '__main__':
    main()
