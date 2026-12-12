"""GFX100S 2.13 AVC 56-byte workspace writes at the last two groups.

Join isolated row and OUTPUT fragments at normalized local cursors. Supply the
last-column positions, one-word TRF payloads, queue status, credits, ME and
flush counts. Earlier columns use scalar service calls only. Mark the record
with 0xA5 instead of modeling DMA delivery. This checks register programming
and scalar edits, without modeling YC transactions, physical order or time.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from replay_avc_backend_records import prefetch, worker
from replay_avc_progress import SDMA, ME, ROW, FLUSH, E4, FC, P, service
from replay_avc_live_stripe_tail import ENTRY_SIZE
from replay_avc_sps_slot import read_bytes
from replay_avc_src_reissue import arm_job, clone, experiment
from replay_avc_stripe_ready import output_setup
from replay_avc_yc_group import CORE, ENGINE, SHARED, STACK, arm_packets, setup
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options
from replay_avc_row_dma import WORKER, PICTURE, ROW as LANES

RING = CORE + 0x1198
TRF = 0xFF140000


def init(after, g):
    pic = read_bytes(after, CORE + 0xCAC, ENTRY_SIZE)
    m, _ = output_setup(after.program, after.decode, pic, 0x60000000)
    del m.put  # Remove the instance-bound wrapper before cloning.
    m.regs.update(r11=P, sp=STACK)
    m.run(0x387F3, 0x388E3)
    x = worker(after, g)
    assert x.get(PICTURE + 0xB0, 4) == 0 and x.get(PICTURE + 0x256, 1) == 1
    assert m.get(P + 0x3FE, 1) == m.get(P + 0xDE, 2) == x.get(WORKER + 0x18, 4) == 0
    assert m.get(P + 0x3E8, 4) == x.get(WORKER + 0xC, 4) == 0
    assert x.get(WORKER + 2, 2) == m.get(P + 0x184, 2)
    # Transfer only the row worker's private scratch and picture. The local
    # 56-byte ring and two banks are shared explicitly for this test.
    m.memory.update(
        (k, v) for k, v in x.memory.items() if (0x42B50 <= k < 0x43000 or PICTURE <= k < PICTURE + ENTRY_SIZE)
    )
    for cursor in range(0x441B8, 0x441C8, 4):
        m.put(cursor, 4, 0)
    m.regs.update(r10=LANES, r11=0)
    m.run(0xA3C6, 0xA3CD)
    m.run(0xA3E4, 0xA3E6)
    for a in (FC, E4, SDMA + 0xE8, SDMA + 0xF0):
        m.put(a, 4, 0)
    n = m.get(P + 0x184, 2)
    for i in range(1, n):
        for a in (ME, FLUSH, ROW):
            m.put(a, 2, i)
        service(m, True)
    service(m, False)
    for a in (ME, FLUSH):
        m.put(a, 2, n)
    assert m.get(P + 0xD4, 1) == 0 and m.get(P + 0xB0, 2) == 400
    assert m.get(P + 0xDC, 2) == m.get(P + 0x104, 2) == n - 1
    assert m.get(P + 0x106, 2) == 88 and m.get(P + 0x108, 2) == 128
    assert m.get(P + 0xD0, 4) == x.get(WORKER + 0x7C, 4)
    slot = RING + ((n - 1) & 31) * 56
    for a in range(slot, slot + 56):
        m.put(a, 1, 0xA5)
    m.put(CORE + 0x1946, 2, n)
    m.put(CORE + 0x1944, 2, n + 16)
    m.put(SDMA + 0xD8, 4, 0)
    return m


def stats_control(m, col, lane, slot):
    # Toggle this branch only at +2CA41. Supply independent, known history
    # and accumulators. The dispatched picture actually has +B0 clear.
    t = clone(m)
    t.put(PICTURE + 0xB0, 4, 1)
    t.run(0x2C530, 0x2C539)
    for i in range(4):
        t.put(0x42B68 + 16 * (col & 3) + 4 * i, 4, 10 * (i + 1))
        t.put(WORKER + 0x30 + 16 * lane + 4 * i, 4, 100 * (i + 1))
    t.run(0x2CA41, 0x2CAEE)
    mixed = [t.get(slot + i, 4) for i in (40, 44, 48, 52)]
    assert mixed == [110 + 0x1234, 220 + 0x3CD, 330 + col + 2, 440 + t.get(WORKER + 9, 1)]
    return mixed


def row(m, lane, trf6c, trf48):
    n = m.get(P + 0x184, 2)
    col = n - 1
    slot = RING + (col & 31) * 56
    scan = m.get(WORKER + 0x70, 4)
    m.put(scan + 4, 2, col)
    m.put(scan + 8, 1, lane)
    m.put(TRF + 8, 4, 9)
    m.put(TRF + 0x6C, 4, trf6c)
    m.put(TRF + 0x48, 4, trf48)
    m.put(TRF + 0x54, 4, 0x1234)
    m.put(0xFF0C0028, 4, 0xBCD)
    # Select a controlled scan iteration. The same 124-byte entry is r12
    # now, r6 two iterations later and r7 three iterations later. Omit
    # unrelated entries, prefetch and the intervening TRF commands.
    i = m.get(WORKER, 2) * col + lane - 3

    def step(j, stop):
        m.regs.update(r3=j, r9=WORKER, sp=STACK)
        m.run(0x2C539, stop)

    # In separate probes clear the status bit and stop at each wait path.
    for at, mask, hold in ((0x2C668, 8, 0x2CF14), (0x2C8CD, 1, 0x2CEC1)):
        t = clone(m)
        t.put(TRF + 8, 4, 9 ^ mask)
        t.run(at, hold)
    step(i, 0x2C832)
    rec = m.regs['r12']
    assert m.get(rec, 2) == col and m.get(rec + 0xB, 1) == lane
    assert m.get(rec + 4, 4) == trf6c
    assert m.get(rec + 0xD, 1) == (trf6c >> 16) & 63
    assert m.get(CORE + 0x8AC + 256 * lane, 4) == trf6c
    assert m.get(slot + 9, 1) == (1 if not (trf6c & 0x400) else m.get(WORKER + 8, 1) ^ 1)
    step(i + 2, 0x2C57B)
    assert m.regs['r6'] == rec
    assert m.get(WORKER + 0x58, 4) == 0
    m.run(0x2C8CD, 0x2CA0B)
    assert m.get(rec + 0x5C, 4) == trf48
    step(i + 3, 0x2C57B)
    assert m.regs['r7'] == rec
    m.run(0x2C8CD, 0x2C99D)
    assert [m.get(rec + i, 4) for i in (0x68, 0x6C)] == [0x1234, 0x3CD]

    mixed = stats_control(m, col, lane, slot) if lane == m.get(WORKER, 2) - 1 else None
    pcs = m.run(0x2CA41, 0x2CB49, watch=(0x2CA52, 0x2CAEE, 0x2CB0A, 0x2CD84))
    assert [pc for pc, _, _ in pcs] == [0x2CAEE, (0x2CB0A, 0x2CD84)[lane]]
    assert m.get(ROW, 2) == col + int(bool(lane or m.get(WORKER + 0x50, 1)))
    bank = CORE + 0x1020 + 0x80 * lane + 8 * (col & 7)
    assert m.get(bank, 4) == trf48 and m.get(bank + 4, 2) == (trf6c >> 16) & 63
    ready = CORE + 0x194C + 2 * (col & 7) + lane
    assert m.get(ready, 1) == 1

    return dict(
        trf_6c=hex(trf6c), trf_48=hex(trf48), bank=hex(bank), ready=hex(ready), forced_B0_words_40_to_55=mixed
    )


def output(m, lane, *, side_index=0):
    # Execute +37F1C through the real +3846C service call, stopping just
    # before the output device poll. Both scan positions are supplied.

    n = m.get(P + 0x184, 2)
    col = n - 1
    m.regs.update(r0=P, sp=STACK)
    m.put(P + 4, 2, col)
    m.put(P + 8, 1, lane)
    live = lane < m.get(WORKER, 2)
    if live:
        t = clone(m)
        # A caller can attach a descriptor logger bound to the parent.
        if "put" in vars(t):
            del t.put
        t.put(CORE + 0x194C + 2 * (col & 7) + lane, 1, 0)
        t.regs.update(r8=P - 0x30, r11=P)
        t.put(P - 0x30 + 0x1E, 2, col)
        t.put(P - 0x30 + 0x23, 1, lane)
        t.run(0x37FC7, 0x38482)
    get = m.get

    def checked_read(a, width):
        assert not (ENGINE <= a < ENGINE + 0x400 or TRF <= a < TRF + 0x100)
        return get(a, width)

    m.get = checked_read
    pc = 0x37F1C
    seen = []
    while True:
        pcs = m.run(
            pc,
            {0x376FD, 0x37797, 0x377A6, 0x37885, 0x381EB},
            watch=(0x3808F, 0x3831B, 0x381A3, 0x381AE, 0x381B1, 0x381BB, 0x38420, 0x3846C, 0x378F9),
        )
        seen.extend(k for k, _, _ in pcs)
        pc = m.exit_pc
        if pc == 0x381EB:
            break
        op, reg = m.decode(pc)[1].split()
        assert op == 'sexth'
        v = m.regs[reg] & 0xFFFF
        m.regs[reg] = v if v < 0x8000 else v | 0xFFFF0000
        pc += 2
    del m.get
    expected = [(0x3808F, 0x3831B)[lane], 0x381A3, 0x381AE, 0x381B1, 0x381BB] if live else [0x38420]
    if lane:
        expected.extend([0x3846C, 0x378F9])
    assert seen == expected
    assert m.get(P + 0x104, 2) == col + lane
    if live:
        addr = SDMA + 0x5D0 + 16 * lane
        assert [m.get(addr + i, 4) for i in (0, 4)] == [
            CORE + 0x8AC + 0x100 * lane + 4 * side_index,
            0x1000004,
        ]
    return list(map(hex, seen))


INPUTS = ((0x01190000, 0x4C00), (0x012C0400, 0x8000))


def phase(m, lane, slot, words):
    live = lane < m.get(WORKER, 2)
    previous = read_bytes(m, slot, 56)
    fields = row(m, lane, *words) if live else {}
    pcs = output(m, lane)
    result = read_bytes(m, slot, 56)
    expected = bytearray(previous)
    if live:
        h, s = words
        expected[:2] = b'\xff\xff'
        expected[4] = 0
        expected[5] = (h >> 16) & 63
        expected[7] = (s & 0xCC00) >> 10
        expected[9] = 1
    assert result == expected
    return dict(
        lane=lane, valid_row=live, row_counter=m.get(ROW, 2), pcs=pcs, first_ten=result[:10].hex(), **fields
    )


def stripe(after, g):
    m = init(after, g)
    n = m.get(WORKER + 2, 2)
    ptr = m.get(P + 0xE8, 4)
    assert ptr == SHARED + 0x114 + 24 * (g & 15)
    slot = RING + ((n - 1) & 31) * 56
    dst = m.get(P + 0xD0, 4) + (15 + n) * 400
    phases = []
    changes = {}
    for lane in (0, 1):
        original = clone(m)
        phases.append(phase(m, lane, slot, INPUTS[lane]))
        # Perturb each supplied TRF word separately for the last active row.
        if lane == m.get(WORKER, 2) - 1:
            for index, offset in enumerate((5, 7)):
                v = clone(original)
                pair = list(INPUTS[lane])
                pair[index] = INPUTS[1 - lane][index]
                phase(v, lane, slot, pair)
                changed = [i for i in range(56) if m.get(slot + i, 1) != v.get(slot + i, 1)]
                assert changed == [offset]
                changes[('trf_6c', 'trf_48')[index]] = changed
    cmd = [m.get(SDMA + i, 4) for i in (0x5F0, 0x5F4, 0x5F8, 0x5FC)]
    assert cmd == [slot, 0x01000038, dst, 0x41000038]
    d8 = [m.get(SDMA + i, 4) for i in (0x5B0, 0x5B4)]
    assert d8 == [dst + 88, 0x1000080]
    e4 = None
    if m.get(P + 0xF8, 4):
        e4 = [m.get(SDMA + i, 4) for i in (0x5C8, 0x5CC)]
        assert e4 == d8
    else:
        assert g == 67 and SDMA + 0x5C8 not in m.memory
    assert m.get(P + 0xDC, 2) == n - 1 and m.get(P + 0xE1, 1) == 1
    # Keep FC outstanding with E4 clear, then supply an empty queue.
    progress = []
    for flags in (0x20, 0):
        m.put(FC, 4, flags)
        service(m, False)
        progress.append(m.get(ptr, 4))
    assert progress == [(n + 15) * 400, (n + 16) * 400]
    return dict(
        group=g,
        word=hex(ptr),
        column=n - 1,
        phases=phases,
        changed_offsets=changes,
        FC=list(map(hex, cmd)),
        D8=list(map(hex, d8)),
        E4=list(map(hex, e4)) if e4 else None,
        progress_FC_20_then_00=progress,
    )


def trial(saved, last):
    groups = [stripe(saved[g], g) for g in (last - 1, last)]
    inputs = prefetch(worker(saved[last], last), last)
    assert inputs['last_56B'] == groups[0]['FC'][2]
    assert inputs['previous_group_word'] == groups[0]['word']
    assert inputs['pass_at'] == groups[0]['progress_FC_20_then_00'][-1]
    return dict(groups=groups, prefetch=inputs, lower_bounds_ms=dict(last_row=None, all_yc=None))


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
            m, info = setup(program, decode, startup, packets[0], 0)
            saved = {}
            experiment(m, info, host.height, job, observe=lambda g, a, b: saved.update({g: b}))
            cases[mode] = trial(saved, (host.height - 1) // 32)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
