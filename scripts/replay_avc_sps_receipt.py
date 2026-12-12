"""Trace an AVC parameter-set reply from the 2.13 RASC output queue into the ARM NAL cache.

The recorder and encoder firmware choose the geometry, level and syntax. Private memory,
bit packing ports, DMA completion and a frame-end output notification are modeled.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_encoder_completion import (
    BITSTREAM,
    CONTROL,
    JOB,
    MAIN,
    OUTPUT_FIFO,
    RING,
    STATUS_FIFO,
    Completion,
)
from replay_encoder_packets import PAGE_TABLE
from replay_encoder_session import PROGRAM_FILE_OFFSET
from replay_stock_encoder_options import session_options
from replay_avc_sps_slot import transfer
from rasc_avc_job_transport import transport_job
from rasc_avc_sps import emit_avc_parameter_sets, crop_controls
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_avc_movie_dimensions import serialize_received_atoms
from replay_rasc_encoder_height import build_decoder, program_decoder
from replay_worker_returns import STACK

CACHE = 0x01878178
FILE_CTX = 0x76000000
MOV = FILE_CTX + 0x18000
OUTPUT_Q = 0x1007E000
NOTICE_Q = 0x1007A000


def ring_packet(program, decode, words):
    """Send a supplied 40-byte output descriptor and the native 0x7D6 notice on empty rings."""
    cpu = LevelMachine(program, decode)
    info = 0x600000
    cpu.regs = {f'r{i}': 0 for i in range(14)}
    cpu.regs.update(sp=0x640000, lr=0, r13=info)
    for i, w in enumerate(words):
        cpu.put(info + i * 4, 4, w)
    cpu.put(LOAD_BASE + 0x46148, 4, 1)
    # One idle core and an available queue lock; notifications are memory writes in this model.
    for addr, width, value in [
        (0xFF000EEC, 1, 0),
        (0xFF02B000, 4, 0),
        (0xFF02B038, 4, 16),
        (0xFF000024, 4, 0),
    ]:
        cpu.put(addr, width, value)
    for addr in (OUTPUT_Q, NOTICE_Q):
        cpu.put(addr, 2, 0)
        cpu.put(addr - 0x1000, 2, 0)
    start = 0x11BE2
    for _ in (OUTPUT_Q, NOTICE_Q):
        cpu.run(start, 0xAC0F)
        # The physical core-id register and interrupt mask are explicit controls.
        assert decode(0xAC0F)[1].split() == ['mfcr', 'r3,0x12']
        cpu.regs['r3'] = 0
        cpu.run(0xAC12, 0xACA6)
        assert decode(0xACA6)[1].split() == ['mtcr', 'r4,0xe'] and cpu.regs['r4'] == 0
        start = 0xACA9
    cpu.run(start, 0x11BF5)
    packets = []
    for addr in (OUTPUT_Q, NOTICE_Q):
        packets.append([cpu.get(addr + 0x10 + 4 * i, 4) for i in range(cpu.get(addr, 2))])
    assert packets == [[(40 << 16) | 0xBBA, *words], [0x7D6]]
    return packets


def receive_case(segments, profile, frames, program, decode, make_sets, full_mov=False):
    host = Completion(segments, frames, 'AVC')
    host.cpu.mem_map(0x04E08000, len(profile))
    host.cpu.mem_write(0x04E08000, bytes(profile))
    host.put(0x018C3CF0, 'I', 0x04E08000)
    host.register(0)
    host.start_vpu_jobs(0)
    packet = struct.pack('<18I', *host.submit_records[JOB[0]])
    output_sets, evidence = make_sets(packet)
    param_sets = [output_sets[k] for k in ('sps', 'pps')]
    assert host.feed(0x7D5, 0) == []
    host.cpu.mem_map(FILE_CTX, 0x30000)
    host.put(MAIN + 0x7674, 'I', FILE_CTX)
    host.put(FILE_CTX + 0x125B8, 'I', MOV)
    # MOV menu and per-session geometry are separate. Retain the UHD mode index.
    movie_session = FILE_CTX + 0x20000
    host.put(MAIN + 0x7670, 'I', movie_session)
    host.put(movie_session + 0xA94, 'HH', host.width, host.height)
    host.put(MAIN + 0x8D9, 'BB', 8, 2)
    host.put(MAIN + 0x8E2, 'BB', 1, 1)
    host.put(MAIN + 0xCDC, 'B', 1)
    host.put(0x01B1DADC + 0x432, 'B', 0)
    host.call(0x02331684, 0x023316A4, r4=MAIN)
    if full_mov:
        # Isolate the two MOV lookups, after frame submission. No firmware file is modified.
        host.put(0x0175A638, 'I', host.width)
        host.put(0x0175A938, 'I', host.height)
    host.call(0x0233E6B0, 0x0233E770, r4=MOV, r5=MAIN)
    host.call(0x0233E890, 0x0233EAC0, r4=MOV, r5=MAIN, r6=0, r8=MAIN + 0xC000, r9=1, r11=STACK + 0x300)
    records = []
    host.put(CONTROL + 0x18, 'I', 16)  # NALU_FORMAT captured at startup, length prefix of four bytes.

    def reply(address, offset, length, flag, tag):
        words = [JOB[0], 0, tag, 0, flag, 0x1000, offset, length, address, 0]
        packet, notice = ring_packet(program, decode, words)
        host.fifo(OUTPUT_FIFO, 16, packet[0] & 0xFFFF, packet[1:])
        host.fifo(STATUS_FIFO, 0, notice[0], ())
        host.outgoing.clear()
        host.call(0x012078AC)
        host.call(0x01203970)
        return packet[0], notice[0]

    for index, nal in enumerate(param_sets):
        name = ('sps', 'pps')[index]
        native = output_sets[name + '_output']
        address = native['buffer_address']
        offset = native['byte_offset']
        flag = native['software_flags']
        length = native['filled_bytes']
        physical = BITSTREAM + 0x1000 * index
        host.put(PAGE_TABLE + (address >> 12) * 4, 'I', physical >> 10)
        # Output buffers and page translation are controls. Keep the writer's original
        # VA, produced NAL bytes, offset, size and flags across the modeled DMA boundary.
        assert native['length_value'] == len(nal) and length == len(nal) + 4
        host.cpu.mem_write(physical + offset, bytes(4) + nal)
        tag = native['user_tag']
        assert tag == JOB[0]
        output_header, notice = reply(address, offset, length, flag, tag)
        assert bytes(host.cpu.mem_read(physical + offset, 4)) == len(nal).to_bytes(4, 'big')
        assert host.get(RING + 0x5C, 'I') == (index + 1,) and host.get(CACHE, 'H') == (0,)
        records.append(
            dict(
                flags=hex(flag),
                notice=hex(notice),
                output_header=hex(output_header),
                job=hex(JOB[0]),
                rasc_output=native,
                host_mapped_address=hex(physical + offset),
                bytes_with_prefix=length,
            )
        )
    # The native code retains the config fragments until this job's normal end-of-frame reply.
    # No coded slice is asserted here; the last reply is explicit test input.
    reply(0x1000, 0x500, 8, 0x10, JOB[0])
    callback = host.callback_path[-1]
    assert callback['parameter_set_handler'] == '0x120249c' and callback['job'] == hex(JOB[0])
    assert host.get(CACHE, 'H') == (len(param_sets),)
    for index, nal in enumerate(param_sets):
        base = CACHE + 0x108 * index
        n = host.get(base + 0x10C, 'I')[0]
        cached = bytes(host.cpu.mem_read(base + 9, n))
        assert cached == nal and host.get(base + 8, 'B') == (nal[0] & 31,)
        records[index].update(nal_type=nal[0] & 31, cache_address=hex(base + 9), cache_nal_hex=cached.hex())
    host.call(0x023403C4, 0x023404F8, r5=MAIN, r11=STACK + 0x300)
    for nal, offset in zip(param_sets, (0x2A0, 0x2E4)):
        assert host.get(MOV + offset - 2, 'H') == (len(nal),)
        assert bytes(host.cpu.mem_read(MOV + offset, len(nal))) == nal
    avcc = bytes(host.cpu.mem_read(MOV + 0x298, 4))
    assert avcc == b'\x01' + param_sets[0][1:4]
    tkhd, avc1 = serialize_received_atoms(host, MOV, FILE_CTX)
    # VisualSampleEntry is followed by child boxes at offset 86.
    child = 86
    while avc1[child + 4 : child + 8] != b'avcC':
        length = int.from_bytes(avc1[child : child + 4], 'big')
        if length < 8 or child + length >= len(avc1):
            raise ValueError('Missing avcC child box')
        child += length
    avcc_bytes = avc1[child + 8 : child + int.from_bytes(avc1[child : child + 4], 'big')]
    assert avcc_bytes[:4] == avcc and avcc_bytes[5] & 31 == 1
    sps_len = int.from_bytes(avcc_bytes[6:8], 'big')
    assert avcc_bytes[8 : 8 + sps_len] == param_sets[0]
    i = 8 + sps_len
    assert avcc_bytes[i] == 1 and int.from_bytes(avcc_bytes[i + 1 : i + 3], 'big') == len(param_sets[1])
    assert avcc_bytes[i + 3 : i + 3 + len(param_sets[1])] == param_sets[1]
    return dict(
        producer=evidence,
        tkhd_hex=tkhd.hex(),
        avc1_hex=avc1.hex(),
        track_wh=[n >> 16 for n in struct.unpack_from('>II', tkhd, 84)],
        avc1_wh=struct.unpack_from('>HH', avc1, 32),
        avcc_payload_hex=avcc_bytes.hex(),
        input_wh=[host.width, host.height],
        records=records,
        callback=callback,
        avcc_version_profile_compat_level=avcc.hex(),
        avcc_sps_length=host.get(MOV + 0x29E, 'H')[0],
        avcc_pps_length=host.get(MOV + 0x2E2, 'H')[0],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    with args.dat.open('rb') as f:
        f.seek(PROGRAM_FILE_OFFSET)
        region = bytes(x ^ 255 for x in f.read(0x100000))
    assert sha256(region).hexdigest() == 'c23923a1e43dc775b2a976297601969dcdf9053d0bace541c92232e7646493ed'
    start = 0x68000
    program = region[start : start + struct.unpack_from('<I', region, start + 0x60)[0]]
    uhd = read_surfaces(segments, profile, 'stock_5E', 2)['result']
    full = read_surfaces(segments, profile, 'A1_custom_crop_and_target_3882x2912', 2)['result']
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        cases = {}
        generated = {}
        controls = {}
        for gop in (1, 0):
            startup = session_options(segments, profile, 'H.264', 1, gop)
            assert (startup['fps_q16'], startup['bitrate_bps']) == (0x17FAE1, 101711872)
            for key, frames in [('stock_5e', uhd), ('full_a1', full)]:

                def make(packet):
                    _, selection = transfer(program, decode, startup, packet)
                    payload = bytes.fromhex(selection['job_payload_hex'])
                    descriptor = bytes.fromhex(selection['desc_hex'])
                    writer, transport = transport_job(program, decode, payload)
                    accepted = writer[0x2C:]
                    nal = emit_avc_parameter_sets(program, decode, accepted, descriptor, trace=True)
                    if key == 'full_a1' and gop == 1:
                        controls.update(crop_controls(program, decode, accepted, descriptor))
                        _, denied = transfer(program, decode, startup, packet, picture_workspace=0)
                        assert denied['return_code'] == 8 and '0x607b' not in denied['executed_pc_offsets']
                        cases['full_workspace_unavailable'] = denied
                    generated[key, gop] = nal
                    return nal, dict(
                        packet_hex=packet.hex(),
                        slot=selection,
                        transport=transport,
                        gop_p_count=11 if gop else 0,
                        fps_q16=startup['fps_q16'],
                        bitrate_bps=startup['bitrate_bps'],
                        sps_port_writes=nal['sps_writes'],
                        pps_port_writes=nal['pps_writes'],
                    )

                name = f'{key}_p{11 if gop else 0}'
                cases[name] = receive_case(segments, profile, frames, program, decode, make)

        # Reverse controls change one field or one source and exercise the entire output path.
        def replay_supplied(name, sets, description, full_mov=False):
            def supply(packet):
                return sets, dict(control=description, input_packet_hex=packet.hex())

            cases[name] = receive_case(segments, profile, full, program, decode, supply, full_mov)

        replay_supplied(
            'full_session_uhd_parameter_sets',
            generated['stock_5e', 1],
            'Pass the UHD parameter sets to the full session',
        )
        replay_supplied(
            'full_session_full_mov_lookup',
            generated['full_a1', 1],
            'Override the two MOV table entries after frame submission',
            True,
        )
        for name, nal in controls.items():
            replay_supplied(name, nal, name)

    print(json.dumps(cases, indent=2))


if __name__ == '__main__':
    main()
