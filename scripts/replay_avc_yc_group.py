"""Trace GFX100S 2.13 Y0L2 addresses from ARM input to AVC source-engine MMIO.

The RASC mailbox reader/writer, group scheduler and source MMIO programming run
on the DAT instructions. The test supplies work-ring credit, arbitration state,
per-core availability and device responses. No pixel bus or physical time is modeled.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from replay_avc_sps_slot import read_bytes, transfer
from replay_encoder_completion import Completion, JOB, YC
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

SHARED = 0xFF000000
CORE = 0xFF010000
ENGINE = 0xFF022000
CONTEXT = LOAD_BASE + 0x4082C
STACK = 0x640000
QUEUE_STATE = 0x630000


def arm_packets(segments, profile, mode):
    surfaces = read_surfaces(segments, profile, mode, 2)['result']
    host = Completion(segments, surfaces, 'AVC')
    packets = []
    for seq, serial in enumerate((42, 149, 76)):
        slot = seq % 2
        handle = JOB[slot]
        host.register(slot, serial=serial)
        host.start_vpu_jobs(slot)
        words = host.submit_records[handle]
        assert host.get(handle + 0x7A0C, 'I') == host.get(handle + 0xC8E8, 'I') == (serial,)
        assert words[0] == words[2] == handle and host.translate(words[7]) == YC[slot]
        packets.append(struct.pack('<18I', *words))
        # Modeled completions and other consumers allow the host to reuse A as A'.
        assert not host.feed(0x7D5, slot)
        (end,) = host.feed(0x7D6, slot, flag=0x10)
        assert host.finish(end, handle, True)['frame_seq_job_plus_C8E8'] == serial
        host.cpu.mem_write(0x02FDB760 + slot * 0x68 + 8, struct.pack('<I', 0x60))
        host.call(0x023441EC, 0x02344200, r5=handle)
        assert host.free_records[-1]['physical_address'] == hex(YC[slot])
    return host, packets


def setup(program, decode, startup, packet, seq):
    m, _ = transfer(program, decode, startup, packet, serial=seq)
    for base, length in (
        (SHARED, 0x3000),
        (CORE, 0x3000),
        (ENGINE, 0x400),
        (QUEUE_STATE, 0x20),
        (CONTEXT, 0x400),
    ):
        for address in range(base, base + length):
            m.memory.setdefault(address, 0)
    m.regs.update(r5=SHARED, sp=STACK, lr=0)
    m.put(SHARED + 0x564, 4, seq)
    m.run(0x1167E, 0x116A4)
    published = m.regs['r7']
    assert published == SHARED + 0x574 + (seq % 2) * 0x264 and m.regs['r10'] == seq % 16
    m.run(0x11A38, 0x11A5C)
    retained = 0x47460 + (seq % 16) * 0x324
    assert read_bytes(m, retained, 72) == read_bytes(m, published + 0x44, 72) == packet

    # The actual worker initializer and 153-word mailbox reader. Treat producer
    # availability and the core-0 read head as explicit schedule inputs.
    m.regs['r11'] = CONTEXT
    m.run(0x9993, 0x99A3)
    local = m.get(CONTEXT + 0x1A8, 4)
    assert local == CORE + 0x2EC
    m.regs.update(r1=local, r0=QUEUE_STATE, lr=0)
    m.put(QUEUE_STATE, 4, seq)
    m.put(SHARED + 0x54, 4, seq + 1)
    m.put(SHARED + 0x564, 4, seq + 1)
    m.put(SHARED + 0x560, 4, seq)
    m.run(0x8AC7, 0x8B4D)
    assert read_bytes(m, local, 0x264) == read_bytes(m, published, 0x264)
    assert m.get(QUEUE_STATE + 4, 1) == 1
    assert read_bytes(m, local + 0x44, 72) == packet
    assert m.get(local + 0x1E0, 4) == 0x121

    base, pitch = struct.unpack_from('<I', packet, 0x1C)[0], struct.unpack_from('<I', packet, 0x34)[0]
    return m, dict(
        rasc_descriptor=hex(retained),
        shared_picture=hex(published),
        core_picture=hex(local),
        worker_input_descriptor_sha256=sha256(read_bytes(m, local + 0x44, 72)).hexdigest(),
        user_tag=hex(m.get(local + 0x4C, 4)),
        plane0_vpu=hex(base),
        picture_first_halfwords=list(struct.unpack('<2H', read_bytes(m, local, 4))),
        picture_field_240=m.get(local + 0x240, 2),
        picture_field_258=m.get(local + 0x258, 1),
        input_pair_pitch=pitch,
    )


def dispatch(m):
    picture = m.get(CONTEXT + 0x1A8, 4)
    ticket = m.get(SHARED + 0x10A, 2)
    # Keep a free entry on the shared work ring and permit arbitration on core 0.
    # The dispatcher checks the producer sequence, work-ring state and lock again.
    m.put(SHARED + 0x110, 1, (ticket + 1) & 15)
    m.regs.update(r13=QUEUE_STATE, r9=picture, r11=CONTEXT, sp=STACK, lr=0, r12=2)
    hooked = {0x11CE1, 0x11D1A, 0x11D2A, 0x29220, 0x2930F, 0x29358}
    branches = {0x9834, 0x9825}
    pc = 0x982C
    writes = 0
    for _ in range(32):
        visits = m.run(pc, (hooked | branches) - {pc}, watch={0x29344}, budget=6000)
        writes += len(visits)
        pc = m.exit_pc
        if pc in branches:
            break
        insn = m.decode(pc)
        if pc == 0x11CE1:
            assert insn[1].split() == ['mfcr', 'r11,0x12']
            m.regs['r11'] = 0
        elif pc == 0x11D1A:
            assert insn[1].split() == ['clri', 'r3']
            m.regs['r3'] = 0
        elif pc == 0x29220:
            assert insn[1].split() == ['sexth', 'r4']
            v = m.regs['r4'] & 0xFFFF
            m.regs['r4'] = (v - (0x10000 if v & 0x8000 else 0)) & 0xFFFFFFFF
        else:
            assert insn[1].startswith(('seti', 'mtcr'))
        pc += insn[0]
    else:
        raise ValueError('Scheduler did not reach a return decision')
    assert (pc == 0x9834) == (m.regs['r12'] == 0)
    return m.regs['r12'], writes, m.get(picture + 2, 2), ticket


def configure_source(m, decode, handoff):
    # Resume the successful dispatch at the original caller. Execute the geometry
    # section of +0x8320; resume after its other setup to replay all of +0x8C90.
    m.regs['r6'] = LOAD_BASE + 0x40624
    # Include the two alternating 44-byte ME records and their distinct
    # initial selectors. +28C7C toggles both for each incoming group.
    m.run(0x9834, 0x843A)
    assert [m.get(CONTEXT + i, 1) for i in (9, 10, 11)] == [0, 1, 0]
    m.regs.update(sp=STACK, r11=CONTEXT, r9=m.get(CONTEXT + 0x1A8, 4))
    m.run(0x9849, 0x8D6E)
    assert decode(0x8D6E)[1].split() == ['sexth', 'r4']
    half = m.regs['r4'] & 0xFFFF
    m.regs['r4'] = (half - (0x10000 if half & 0x8000 else 0)) & 0xFFFFFFFF
    m.run(0x8D70, 0x9850)
    pitch = m.get(ENGINE + 0x108, 4)
    advance = m.get(CONTEXT + 0xB0, 4)
    assert pitch == handoff['input_pair_pitch'] and advance == pitch * 16
    assert m.get(CONTEXT + 0xB4, 4) == int(handoff['plane0_vpu'], 16)
    handoff.update(pair_pitch_register=pitch, group_advance=advance)


def program_group(m, ordinal, expect_valid, *, progress_match=True, delta=0):
    # The current picture halfword must still equal the dispatcher's own write.
    # Address-only control: set requested/booted cores to 0/0 to target the
    # current group through the lookahead helper. JOB rejects zero cores.
    # See replay_avc_src_reissue.py for the four-core command sequence.
    picture = m.get(CONTEXT + 0x1A8, 4)
    assert m.get(picture + 2, 2) == ordinal
    m.regs.update(r0=CONTEXT, sp=STACK, lr=0)
    m.run(0x2B2A0, 0x2B2D3)
    index = m.get(CONTEXT + 0x74, 4)
    assert index == m.get(picture + 0x240, 2) - m.get(picture + 2, 2) - 1
    m.put(SHARED + 0x4D, 1, delta)
    m.put(SHARED + 0x4E, 1, delta if progress_match else delta + 1)
    old = 0xA55AA55A
    for offset in (0xDC, 0x1C8, 0x40):
        m.put(ENGINE + offset, 4, old)
    m.regs.update(r0=CONTEXT, sp=STACK, lr=0)
    m.run(0x29BD9, {0x29A3B, 0x29C20})
    if not expect_valid:
        assert m.exit_pc == 0x29C20 and all(m.get(ENGINE + off, 4) == old for off in (0xDC, 0x1C8, 0x40))
        return None
    assert m.exit_pc == 0x29A3B
    addr = m.get(ENGINE + 0xDC, 4)
    remaining = m.get(ENGINE + 0x1C8, 4)
    m.run(0x29A3B, 0x29C49)
    assert m.get(ENGINE + 0x40, 4) != old
    return addr, remaining


def replay(program, decode, startup, packet, seq, translate):
    m, handoff = setup(program, decode, startup, packet, seq)
    visible_h, width = struct.unpack_from('<HH', packet, 0x14)
    base = int(handoff['plane0_vpu'], 16)
    pitch = handoff['input_pair_pitch']
    groups = (visible_h + 31) // 32
    records = []
    cap = handoff['picture_field_240']
    raw_ordinal = handoff['picture_first_halfwords'][1]
    picture = m.get(CONTEXT + 0x1A8, 4)
    assert m.get(picture + 0x1DC, 4) == seq
    m.put(CORE + 0x1EC, 4, 1)
    m.put(SHARED + 0xAD4, 4, 0)
    m.put(SHARED + 0x10C, 2, 0)
    first_ticket = m.get(picture + 0x242, 2)
    m.put(SHARED + 0x10A, 2, first_ticket)
    # A pending picture without an available work-queue entry yields without
    # programming any group or consuming its first ticket.
    m.put(SHARED + 0x54, 4, seq)
    assert dispatch(m)[:2] == (2, 0) and m.get(SHARED + 0x10A, 2) == first_ticket
    m.put(SHARED + 0x54, 4, seq + 1)
    skipped = []
    for idx in range(cap):
        status, writes, ordinal, ticket = dispatch(m)
        assert (status, writes, ordinal, ticket) == (0, 1, cap - idx - 1, first_ticket + idx)
        assert m.get(SHARED + 0x10A, 2) == ticket + 1
        configure_source(m, decode, handoff)
        if idx >= groups:
            assert program_group(m, ordinal, False) is None
            skipped.append(dict(group=idx, native_picture_plus_2=ordinal, scheduler_ticket=ticket))
            continue
        addr, left = program_group(m, ordinal, True)
        assert addr == base + idx * 16 * pitch and left == visible_h - 32 * idx
        if idx in (0, groups - 2, groups - 1):
            records.append(
                dict(
                    group=idx,
                    native_picture_plus_2=ordinal,
                    scheduler_ticket=ticket,
                    first_pixel_row=32 * idx,
                    programmed_plane0_vpu=hex(addr),
                    programmed_plane0_physical=hex(translate(addr)),
                    remaining_height=left,
                )
            )
        if idx == groups - 1:
            assert program_group(m, ordinal, False, progress_match=False) is None
            # Restore the artificial address-only controls for the next invocation.
            m.put(SHARED + 0x4E, 1, 0)
            assert program_group(m, ordinal, False, delta=1) is None
            m.put(SHARED + 0x4E, 1, 0)
            m.put(SHARED + 0x4D, 1, 0)
    status, writes, ordinal, ticket = dispatch(m)
    assert (status, writes, ordinal) == (2, 0, 0)
    assert m.get(QUEUE_STATE, 4) == seq + 1 and m.get(SHARED + 0x10A, 2) == ticket
    # The engine registers give a group start, remaining height, and pair stride.
    # The lower-right 2x2 address is a layout computation, not a bus observation.
    line = addr + (left - 1) // 2 * pitch
    tail = line + ((width - 1) // 2) * 8
    assert tail == base + ((visible_h - 1) // 2) * pitch + ((width - 1) // 2) * 8
    return dict(
        native_handoff=handoff,
        native_groups_tested=groups,
        selected_groups=records,
        last_programmed_macrorows=[(groups - 1) * 2, (visible_h - 1) // 16],
        computed_last_pair_vpu=hex(line),
        computed_last_pair_physical=hex(translate(line)),
        computed_last_block_vpu=[hex(tail), hex(tail + 7)],
        computed_last_block_physical=[hex(translate(tail)), hex(translate(tail + 7))],
        pre_dispatch_picture_plus_2=raw_ordinal,
        unavailable_queue_return=2,
        scheduler_writes_tested=cap,
        frame_ticket_start=first_ticket,
        configured_without_direct_ordinal_overrides=True,
        native_out_of_image_groups=skipped,
        next_ticket_dispatch_status=status,
        next_ticket_advances_job_to=m.get(QUEUE_STATE, 4),
        rejected_group=groups,
        mismatched_progress_issues_source_configuration=False,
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
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553 and startup['bitrate_bps'] == 101711872
    results = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            frames = {}
            for seq, (label, marker, packet) in enumerate(zip(('A', 'B', 'A_prime'), (42, 149, 76), packets)):
                frame = replay(program, decode, startup, packet, seq, host.translate)
                frames[label] = dict(model_recorder_serial=marker, controlled_rasc_sequence=seq, **frame)
            assert packets[0] == packets[2]
            controls = {}
            if mode.startswith('A1_'):
                # Perturb one 0xBB9 field at a time after stock host submission.
                for label, off, delta in [('plane_plus_4096', 0x1C, 4096), ('pair_pitch_plus_16', 0x34, 16)]:
                    packet = bytearray(packets[1])
                    struct.pack_into('<I', packet, off, struct.unpack_from('<I', packet, off)[0] + delta)
                    changed = replay(program, decode, startup, bytes(packet), 1, host.translate)
                    original = frames['B']
                    tail_shift = int(changed['computed_last_block_vpu'][0], 16) - int(
                        original['computed_last_block_vpu'][0], 16
                    )
                    group_shift = int(changed['selected_groups'][-1]['programmed_plane0_vpu'], 16) - int(
                        original['selected_groups'][-1]['programmed_plane0_vpu'], 16
                    )
                    expected_group_shift = delta if off == 0x1C else delta * 16 * 90
                    expected_tail_shift = delta if off == 0x1C else delta * 1455
                    assert (group_shift, tail_shift) == (expected_group_shift, expected_tail_shift)
                    controls[label] = dict(
                        mutated_input_offset=hex(off),
                        delta_bytes=delta,
                        final_group_shift=group_shift,
                        computed_last_block_shift=tail_shift,
                    )
            results[mode] = dict(
                frames=frames, host_input_bytes_A_equal_A_prime=True, one_field_controls=controls
            )
    print(
        json.dumps(
            dict(
                scope='Native source group address programming. Recorder serial and RASC schedule inputs are controlled independently. No physical DMA, timestamps or sensor.',
                remaining_height_register='0xff0221c8',
                plane0_group_register='0xff0220dc',
                row_pair_pitch_register='0xff022108',
                cases=results,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
