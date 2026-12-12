"""AVC ME worker after the last group, GFX100S 2.13.

Instruction fragments use ARM-generated A and B packets. Ticket availability,
publication, phase, counter values, hardware status and wakeups are controls.
No YC bus returns, concurrent hardware schedule or times are inferred.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_src_queue import ME, columns, drain_worker, restore_caller
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_src_wait import BUCKET, CLOCK, RECORD, REF
from replay_avc_yc_group import CONTEXT, CORE, ENGINE, SHARED, STACK, arm_packets, read_bytes, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

CURSOR = CORE + 0x7B4
STATE = CORE + 0x1F8
TAIL = SHARED + 0x560
HEAD = SHARED + 0x564
A = SHARED + 0x574
B = A + 0x264
TASK = 0xFF023000
CTRL = 0xFF028004
STATES = ('RUN', 'PJB', 'SWT', 'CJB')


def label(m, reg):
    off = m.regs[reg] - LOAD_BASE
    return m.program[off : m.program.index(0, off)].decode().strip()


def labels(snapshot):
    m = clone(snapshot)
    m.regs.update(r0=LOAD_BASE + 0x39200)
    m.run(0x1C5, 0x1DA)
    for i, name in enumerate(STATES):
        m.put(STATE, 4, i)
        m.regs.update(r12=CORE)
        m.run(0xB830, 0xB845)
        assert label(m, 'r0').startswith('SHARED_RAM.pipe_state ') and label(m, 'r2') == name
        m.put(CORE + 9, 1, i)
        m.put(SHARED + 0x54 + 12 * i, 4, 999 + i)
        m.run(0xBB18, 0xBB3A)
        m.run(0xBB56, 0xBB69)
        assert label(m, 'r0').startswith('live_job->pipe_switch ') and m.regs['r1'] == 999 + i
    reasons = {}
    for r, name in ((5, 'DEQUEUE'), (8, 'JOB'), (9, 'SWITCH'), (20, 'ME_IDLE')):
        m.put(RECORD + 8, 1, r)
        m.regs.update(r12=2, sp=STACK - 0x800)
        m.run(0xB8B1, 0xB67E)
        m.run(0xB67E, 0xB6C7)
        assert label(m, 'r3') == name
        reasons[hex(r)] = name
    return dict(pipe_state=STATES, wait=reasons)


def tail_checks(snapshot):
    # Only the consumer of ticket counts at +11604. Do not claim that its
    # parent routine is running concurrently with this worker on the camera.
    n = snapshot.get(A + 0x240, 2)
    assert snapshot.get(A + 0x242, 2) == snapshot.get(SHARED + 0x10C, 2) == 0
    out = {}
    for ticket in (n - 1, n, n + 1):
        m = clone(snapshot)
        assert m.get(ME + 0x2C, 4) == m.get(TAIL, 4) == 0 and m.get(HEAD, 4) == 1
        m.put(SHARED + 0x7D, 1, 1)
        m.put(LOAD_BASE + 0x461FC + 9, 1, 0)
        m.put(SHARED + 0x10A, 2, ticket)
        m.run(0x11604, 0x11646)
        assert m.decode(0x11646)[1].split() == ['sexth', 'r4']
        v = m.regs['r4'] & 65535
        m.regs['r4'] = v if v < 32768 else v | 0xFFFF0000
        m.run(0x11648, 0x11B21)
        out[ticket] = m.get(TAIL, 4)
        assert out[ticket] == int(ticket >= n)
    return out


def after_idle(m):
    assert m.get(CONTEXT + 0x1AC, 4) == CURSOR and m.get(CURSOR, 4) == 1
    assert m.get(ME + 0x2C, 4) == m.get(STATE, 4) == m.get(CORE + 9, 1) == 0
    stalled = clone(m)
    stalled.run(0x985F, 0x290F0)
    assert stalled.regs['r1'] == 20 and stalled.get(CURSOR, 4) == 1
    m.put(ME + 0x2C, 4, 4)
    m.put(REF, 4, 1)
    m.put(ENGINE + 0xC, 4, 8)
    hits = m.run(0x985F, 0x9807, watch={0x988E})
    assert len(hits) == 1
    for bit in (0, 1):
        x = clone(m)
        x.put(CTRL, 4, 0x810 if not bit else 0x800)
        x.put(SHARED + 0xAE4, 4, bit)
        x.run(0x9807, 0x9829)
        assert x.get(CTRL, 4) == 0x800 + 16 * bit and x.regs['r0'] == CURSOR
    return x


def waiting(m, reason):
    # Stop at wait, then simulate wakeup. Only model ordinary memory effects
    # of the path; control-register writes have no modeled side effects.
    assert m.exit_pc == 0x8A66 and m.regs['r0'] == reason
    m.put(0xFF02B000, 4, 0)
    m.put(CLOCK, 4, 321)
    m.put(BUCKET + 4 * reason, 4, 0)
    for start, stop in ((0x8A66, 0x8A7E), (0x8A81, 0x8AA2)):
        m.run(start, stop)
        assert m.decode(stop)[1].startswith('mtcr')
    m.run(0x8AA5, 0x28D07)
    m.regs['r3'] = 27
    m.run(0x28D0A, 0x28D42)
    assert m.decode(0x28D45)[1] == 'wait'
    assert m.get(RECORD + 8, 1) == reason and m.get(CORE + 0x19AE, 1) == 1
    assert m.get(TASK + 0x48, 4) == 4 and m.get(TASK + 0x60, 4) == 1
    m.run(0x28D47, 0x28D50)
    m.regs['r2'] = 30
    m.run(0x28D53, 0x8AB4)
    assert m.get(CORE + 0x19AE, 1) == m.get(RECORD + 8, 1) == 0
    assert m.decode(0x8AB4)[1].startswith('mtcr')
    m.run(0x8AB7, 0x982C)
    assert m.get(TASK + 0x48, 4) == m.get(TASK + 0x68, 4) == 0
    return STATES[m.get(STATE, 4)]


def switch_test(snapshot):
    # Local predicate only. Force the preceding condition in r3 separately.
    out = []
    for prior, flag, status in [(1, 7, 7), (0, 7, 7)] + [
        triple for mask in (3, 5, 6) for triple in ((1, mask, 7), (1, 7, mask))
    ]:
        m = clone(snapshot)
        for i in (2, 3, 4):
            m.put(CORE + 0x19AC + i, 1, (flag >> (i - 2)) & 1)
            m.put(TASK + 4 * i, 4, ((status >> (i - 2)) & 1) * 4)
        m.regs['r3'] = prior
        m.run(0x7448, 0x7472)
        result = m.regs['r12']
        assert result == int(prior and flag == status == 7)
        out.append([prior, flag, status, result])
    return out


def dequeue(snapshot):
    # The empty check is repeated after registering bit 0. Supply uncontended
    # arbitration on core 0, then vary the head and switch boundary at +8C2A.
    m = clone(snapshot)
    m.put(0xFF02B000, 4, 0)
    m.put(0xFF02B038, 4, 0)
    m.put(SHARED + 0x569, 1, 0)
    m.run(0x982C, 0x11CE1)
    assert m.decode(0x11CE1)[1].split() == ['mfcr', 'r11,0x12']
    m.regs['r11'] = 0
    m.run(0x11CE4, 0x11D1A)
    assert m.decode(0x11D1A)[1].split() == ['clri', 'r3']
    m.regs['r3'] = 0
    m.run(0x11D1C, 0x11D2A)
    assert m.decode(0x11D2A)[1].split() == ['seti', 'r3']
    m.run(0x11D2C, 0x11D49)
    assert m.decode(0x11D49)[1].startswith('mtcr')
    m.run(0x11D4C, 0x8C2A)
    assert m.get(SHARED + 0x569, 1) == 1
    for head, boundary in ((1, 2), (2, 2), (1, 1)):
        x = clone(m)
        x.put(HEAD, 4, head)
        x.put(SHARED + 0x54, 4, boundary)
        x.run(0x8C2A, {0x982C, 0x8A66})
        if head == 1 and boundary == 2:
            assert waiting(x, 5) == 'RUN'
        else:
            assert x.exit_pc == 0x982C and x.get(STATE, 4) == 0


def test_paths(snapshot, packet):
    cases = []

    def branch(m, pc, state, compare=False, ready=False, stop=0x982C):
        old = m.get(STATE, 4)
        if pc == stop:
            m.run(pc, 0x9829)
            pc = 0x9829
        hits = m.run(pc, stop, watch={0x8C7C, 0x8C80, 0x8B30})
        assert [a for a, _, _ in hits] == [0x8C7C, 0x8C80] * compare + [0x8B30] * (153 * ready)
        assert m.get(STATE, 4) == state and m.get(CURSOR + 4, 1) == int(ready)
        cases.append(
            dict(
                start=STATES[old],
                pipe_switch=m.get(SHARED + 0x54, 4),
                head=m.get(HEAD, 4),
                local_1f4_1f6=[m.get(CORE + i, 2) for i in (0x1F4, 0x1F6)],
                compared=compare,
                end=STATES[state],
                copied_B=ready,
            )
        )
        if ready:
            m.run(stop, 0x29210)
            assert m.regs['r0'] == CURSOR and m.regs['r1'] == CORE + 0x2EC
            assert read_bytes(m, m.regs['r1'] + 0x44, 72) == packet

    snapshot.put(CORE + 0x1F4, 2, 1)
    snapshot.put(CORE + 0x1F6, 2, 0)
    assert snapshot.get(CORE + 0x1EC, 4) > snapshot.get(SHARED + 0xAD4, 4)
    for available in (False, True):
        m = clone(snapshot)
        m.put(HEAD, 4, 1 + available)
        m.put(SHARED + 0x54, 4, 2)
        if available:
            branch(m, 0x9829, 0, ready=True)
        else:
            branch(m, 0x9829, 1)
            dequeue(m)
            # Offer B after the PJB transition, leaving +1F4 != +1F6.
            m.put(HEAD, 4, 2)
            branch(m, 0x982C, 0)
            branch(m, 0x982C, 0, ready=True)

    # B published but beyond the switch boundary. The PJB test now matters.
    m = clone(snapshot)
    m.put(HEAD, 4, 2)
    m.put(SHARED + 0x54, 4, 1)
    branch(m, 0x9829, 1)
    for done in (0, 2, 1):
        m.put(CORE + 0x1F6, 2, done)
        branch(m, 0x982C, 2 if done == 1 else 1, compare=True)
    m.run(0x982C, 0x8BA4)
    assert all(m.decode(p)[1].startswith('mtcr') for p in (0x8BA4, 0x8BA7))
    m.run(0x8BAA, 0x8A66)
    assert waiting(m, 9) == 'SWT'

    m = clone(snapshot)
    m.put(STATE, 4, 3)
    m.put(CORE + 0x1F1, 1, 0)
    branch(m, 0x9829, 3, stop=0x8A66)
    assert waiting(m, 8) == 'CJB'
    m.put(CORE + 0x1F1, 1, 1)
    branch(m, 0x982C, 1)
    return cases


def trial(program, decode, startup, host, packets, job):
    m, info = setup(program, decode, startup, packets[0], 0)
    b, other = setup(program, decode, startup, packets[1], 1)
    assert info['plane0_vpu'] != other['plane0_vpu']
    saved = {}
    experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: (a, b)}))
    g = (host.height - 1) // 32
    snapshots = {}
    columns(
        *saved[g],
        g,
        3840 if g == 67 else 3882,
        host.height,
        observe=lambda stage, x: snapshots.update({stage: x}),
    )
    worker = restore_caller(snapshots['tail'])
    assert worker.get(CURSOR, 4) == 0
    drain_worker(worker, g)
    tail = tail_checks(worker)
    x = after_idle(worker)
    # Import only the B mailbox from the second host transfer. Its publication
    # time is a control. Stop at +29210 before assigning B any group.
    for i in range(0, 0x264, 4):
        x.put(B + i, 4, b.get(B + i, 4))
    return dict(
        group=g,
        plane_vpu=[info['plane0_vpu'], other['plane0_vpu']],
        labels=labels(x),
        cursor_before_me_idle=1,
        tail_by_ticket_me_status_0=tail,
        transitions=test_paths(x, packets[1]),
        wait_reasons=[5, 8, 9],
        prior_flags_234_status_234_result=switch_test(x),
        lower_bounds_ms=dict(last_row=None, all_yc=None),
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
    assert startup['fps_q16'] == 1571553 and startup['bitrate_bps'] == 101711872
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            cases[mode] = trial(program, decode, startup, host, packets, job)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
