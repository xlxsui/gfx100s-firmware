"""Follow the AVC last-source wait through SOC_REF and back to SRC_CTRL.
All register values, counter samples, wakeups and reference changes are controls.
No bus data, IRQ delivery or physical duration is inferred.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_yc_group import CONTEXT, CORE, ENGINE, SHARED, STACK, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

REF = 0xFF080000
RECORD = CORE + 0x1988
CLOCK = 0xFF02B004
BUCKET = 0x41944


def initialized(snapshot, with_ref):
    m = clone(snapshot)
    pic = m.get(CONTEXT + 0x1A8, 4)
    assert m.get(pic + 0x1E4, 4) == 0 and m.get(pic + 0x1FC, 1) == 0
    assert m.get(pic + 0x258, 1) == 0 and m.get(CONTEXT + 7, 1) == 0
    # Recover boot pointers without zeroing the dispatched group's coordinates.
    m.regs.update(r11=CONTEXT, r0=0, r1=0, r12=CORE, sp=STACK)
    m.run(0x99D0, 0x9A06)
    m.run(0x9A16, 0x9A1F)
    rr = m.get(CONTEXT + 0x1AC, 4)
    assert rr == CORE + 0x7B4 and m.get(CONTEXT + 0x124, 4) == RECORD
    if with_ref:
        # Exercise a single reference entry, which expands to two slots.
        m.put(pic + 0x1E4, 4, 1)
        m.put(SHARED + 0x294, 4, 0)
    m.put(REF, 4, 1)
    m.regs.update(r13=CONTEXT, sp=STACK)
    m.run(0x87D0, 0x88B9)
    assert m.get(rr + 0xB, 1) == (2 if with_ref else 0)
    if with_ref:
        assert m.get(rr + 0x58, 2) == 0xFF00
        assert m.get(rr + 0xC, 4) == 0xFFFFFFFF
    for reason in (6, 0x15):
        m.put(BUCKET + 4 * reason, 4, 0)
    m.put(CLOCK, 4, 0x654321)
    return m


def sample_wait(m, reason, peek, resume=None):
    # The instruction on each side of the sleep or spin reads a separate
    # control register. Its samples are artificial and not RASC timestamps.
    assert m.exit_pc == 0x28D07 and m.decode(m.exit_pc)[1].split() == ['mfcr', 'r3,0x10']
    bucket = BUCKET + 4 * reason
    assert m.regs['r13'] == bucket
    old = peek(bucket, 4)
    m.regs['r3'] = 123
    m.run(0x28D0A, {0x28D42, 0x28D61})
    assert peek(RECORD + 8, 1) == reason and peek(RECORD, 4) == 0x654321
    coords = [peek(RECORD + off, 2) for off in (4, 6)]
    if reason in (0xB, 0x10, 0x13, 0x14, 0x15):
        assert m.exit_pc == 0x28D42 and m.regs['r4'] == 0
        assert m.decode(0x28D42)[1].split() == ['mtcr', 'r4,0xe']
        assert m.decode(0x28D45)[1] == 'wait'
        # Resume as if woken. No assertion about which interrupt did so.
        m.run(0x28D47, 0x28D50)
    else:
        assert (
            m.exit_pc == 0x28D61 and m.regs['r4'] == {6: 2501, 8: 126, 0xC: 126, 0x17: 126, 0x18: 26}[reason]
        )
        m.run(0x28D61, 0x28D50)
    assert peek(RECORD, 4) == peek(RECORD + 8, 1) == 0
    assert m.decode(0x28D50)[1].split() == ['mfcr', 'r2,0x10']
    m.regs['r2'] = 176
    if resume is None:
        resume = {6: 0x2910C, 0x15: 0x2BC80}[reason]
    m.run(0x28D53, resume)
    assert peek(bucket, 4) == old + 53
    return coords


def probe(initial, branch, irq, reread):
    m = clone(initial)
    peek, inject = m.get, m.put
    inject(ENGINE + 0xC, 4, irq)
    inject(ENGINE + 0x40, 4, 0x1007)
    inject(REF, 4, 0 if branch == 'stripe' else 8)
    if branch == 'ref_changed':
        inject(SHARED + 0x294, 4, 1 << 18)
    reads, writes = [], []

    def read(addr, width):
        if addr in (REF, ENGINE + 0xC, ENGINE + 0x40):
            reads.append(addr)
        return peek(addr, width)

    def write(addr, width, value):
        if addr in (REF + 0x44, REF + 0x48, ENGINE + 0x28, ENGINE + 0xC):
            writes.append((addr, value))
        inject(addr, width, value)

    m.get, m.put = read, write
    m.regs.update(r13=CONTEXT, sp=STACK)
    m.run(0x2BC51, {0x28D07, 0x2BC80})
    assert reads == [ENGINE + 0x40, REF]
    if branch == 'stripe':
        sample_wait(m, 0x15, peek)
    elif branch in ('ref_stable', 'ref_delayed'):
        sample_wait(m, 6, peek)
        # Neither the VDMA status change nor a change to REF.STATUS forces
        # a return. The inner loop rechecks the reference state directly.
        inject(ENGINE + 0x40, 4, reread)
        inject(REF, 4, 0)
        m.run(0x2910C, 0x28D07)
        sample_wait(m, 6, peek)
        assert reads == [ENGINE + 0x40, REF] and writes == [(ENGINE + 0x28, 8)]
        if branch == 'ref_stable':
            m.run(0x2910C, 0x28D07)
            assert m.regs['r1'] == 6
            return 'still_in_ref_loop'
        inject(SHARED + 0x294, 4, 1 << 18)
        m.run(0x2910C, 0x2BC80)
    assert m.exit_pc == 0x2BC80
    if branch != 'stripe':
        assert writes[1:] == [(REF + 0x44, 0xFFFFFFFE), (REF + 0x48, 0)]
    inject(ENGINE + 0x40, 4, reread)
    m.run(0x2BC80, {0x2BC6D, 0x2BC8F})
    assert reads == [ENGINE + 0x40, REF, ENGINE + 0x40]
    assert writes[0] == (ENGINE + 0x28, 8) and writes[-1] == (ENGINE + 0x28, 0)
    assert len(writes) == (2 if branch == 'stripe' else 4)
    assert m.exit_pc == (0x2BC6D if reread & 4 else 0x2BC8F)
    return hex(m.exit_pc)


def reason_name(snapshot, reason):
    m = clone(snapshot)
    m.regs.update(r0=LOAD_BASE + 0x39200)
    m.run(0x1C5, 0x1DA)
    m.put(RECORD + 8, 1, reason)
    m.regs.update(r12=2, sp=STACK - 0x800)
    m.run(0xB8B1, 0xB67E)
    m.run(0xB67E, 0xB6C7)
    off = m.regs['r3'] - LOAD_BASE
    label = m.program[off : m.program.index(0, off)].decode().strip()
    assert (
        label
        == {
            6: 'REFFRAME',
            8: 'JOB',
            0xB: 'PIPEDRAIN',
            0xC: 'ROWBUF',
            0x10: 'VDMASRC',
            0x13: 'AREQ',
            0x14: 'ME_IDLE',
            0x15: 'VDMA_STRIPE',
            0x17: 'RBUF_FLUSH',
            0x18: 'END_FRAME',
        }[reason]
    )
    return label


def trial(snapshot):
    native = initialized(snapshot, False)
    altered = initialized(snapshot, True)
    results = {}
    for branch in ('stripe', 'ref_stable', 'ref_changed', 'ref_delayed'):
        initial = altered if branch in ('ref_changed', 'ref_delayed') else native
        checks = {}
        for reread in (0x1007, 0x1003):
            choices = [probe(initial, branch, irq, reread) for irq in (0, 8, 0x100, 0x1A9)]
            assert len(set(choices)) == 1
            checks[hex(reread)] = choices[0]
        results[branch] = checks
    return dict(
        source=hex(snapshot.get(ENGINE + 0xDC, 4)),
        irq_inputs=['0', '0x8', '0x100', '0x1a9'],
        forced_picture_1e4_one=['ref_changed', 'ref_delayed'],
        labels={hex(r): reason_name(native, r) for r in (6, 0x15)},
        exits=results,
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
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            m, info = setup(program, decode, startup, packets[0], 0)
            last = (host.height - 1) // 32
            saved = {}
            experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: b}))
            cases[mode] = dict(group=last, **trial(saved[last]))
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
