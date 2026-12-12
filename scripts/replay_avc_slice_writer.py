"""Replay the GFX100S AVC slice-header instructions and the intermediate descriptor gate.

The firmware supplies job geometry, first-picture parameters, row counts, slice syntax,
and dispatch decisions. The P-header probe changes three fields. Intermediate record rings,
hardware ready bits, the successful output allocation, and the output cursor are controls.
Macroblock encoding and source DMA are outside this scalar replay.
"""

import argparse
import ctypes
import json
import re
import struct
import subprocess
import tempfile
from pathlib import Path

from rasc_avc_sps import BitPort, WriterMachine, WRITER, emit_avc_parameter_sets
from rasc_frame_validation import LOAD_BASE
from rasc_avc_job_transport import transport_job
from replay_avc_sps_slot import transfer
from replay_encoder_completion import Completion, JOB
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


QUEUE = LOAD_BASE + 0x3D2A8


def machine(program, decode, record, *, p_control=False):
    m = WriterMachine(program, decode)
    for start, end in ((0x1C4F, 0x1EF3), (0x14474, 0x144BE), (0x14539, 0x1456E)):
        pc = start
        while pc < end:
            size, asm = decode(pc)
            op, *args = asm.split(maxsplit=1)
            if op in ('jsr', 'mfcr', 'mtcr'):
                m.special[pc] = op, args[0].split(','), pc + size
            pc += size
        assert pc == end
    for i, b in enumerate(bytes.fromhex(record['job_payload_hex'])):
        m.put(WRITER + 0x2C + i, 1, b)
    desc = m.get(WRITER + 0x58, 4)
    for i, b in enumerate(bytes.fromhex(record['desc_hex'])):
        m.put(desc + i, 1, b)
    if p_control:
        m.put(WRITER + 0x7D, 1, 1)  # P dispatch
        m.put(WRITER + 0xA6, 1, 1)  # header frame_num
        m.put(desc + 0x1C, 4, 1)  # no IDR picture reset
    m.regs['r11'] = WRITER
    m.execute(0x13EEF, 0x13F22)
    assert m.get(WRITER, 4) == LOAD_BASE + 0x13D44
    m.regs['r13'] = WRITER
    # Resumed after free-output allocation, with SPS/PPS already dispatched.
    m.execute(0x13D85, 0x13D9B)
    assert m.get(WRITER, 4) == LOAD_BASE + 0x142B7
    m.put(QUEUE + 0x28, 2, 0)
    return m


def header(m):
    m.regs.update(r13=WRITER, r7=0)
    m.port = BitPort()
    # This entry is the successful branch of the worker's 512-byte space check.
    m.execute(0x14474, 0x1EE7)
    header_bits = len(m.port.bits)
    m.regs['r0'] = header_bits  # hardware bit cursor, used only for byte accounting
    m.execute(0x1EEA, 0x144BE)  # includes native CABAC one-bit alignment loop
    bits = m.port.bits
    assert not len(bits) % 8
    prefix = bytes(sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8))
    writes = {pc: val for pc, _, val in m.port.calls}
    assert writes[0x1D0E] == 0
    assert writes[0x1DB6] in (5, 7) and writes[0x1DBC] == 1
    return dict(
        prefix_hex=prefix.hex(),
        rbsp_header_bits_including_nal_byte=header_bits,
        alignment_bits=len(bits) - header_bits,
        nal_type=prefix[0] & 31,
        first_mb_in_slice=writes[0x1D0E],
        slice_type=writes[0x1DB6],
        pic_parameter_set_id=writes[0x1DBC],
        frame_num=m.get(WRITER + 0xA6, 1),
        slice_qp_delta=ctypes.c_int32(writes[0x1EC1]).value,
        port_writes=[[hex(pc), hex(cr), val] for pc, cr, val in m.port.calls],
    )


def initialize_rows(m, expected_width, expected_height):
    desc = m.get(WRITER + 0x58, 4)
    table = m.get(WRITER + 0x5C, 4)
    # Poison the entire table. +0x608F clears each word, bounded by descriptor
    # +0x0E. The guard is outside the allocated table in this synthetic RAM.
    for index in range(expected_height + 1):
        m.put(table + 4 * index, 4, 0xA55AA55A)
    m.regs.update(r10=desc, r4=m.get(desc, 4), r8=desc)
    m.execute(0x6085, 0x609B)
    assert m.regs['r10'] == table
    assert all(m.get(table + 4 * i, 4) == 0 for i in range(expected_height))
    assert m.get(table + 4 * expected_height, 4) == 0xA55AA55A

    m.put(QUEUE + 0x10, 4, WRITER + 0x2C)
    m.execute(0x14031, 0x14065)
    first, stop = m.get(QUEUE + 4, 2), m.get(QUEUE + 0x0C, 2)
    assert (first, stop) == (0, expected_height)
    assert m.get(WRITER + 0x54, 2) == expected_width
    return first, stop


def producer_table_context(m, slot):
    """Propagate the producer's original row table through the picture-job copy."""
    slot_base = 0x471FC + 0x324 * slot
    table = m.get(WRITER + 0x5C, 4)
    # r10 still holds the row table from the native clear loop (+0x6087).
    m.regs.update(r10=table, r12=slot_base)
    m.execute(0x60B5, 0x60B9)
    m.regs['r10'] = slot
    m.execute(0x11A38, 0x11A58)
    assert m.regs['r1'] + 0x48 == slot_base + 0x178

    # The producer's job and the worker's local view are joined explicitly.
    # Only the table word is transported here. No data from a ring is inferred.
    packing_source = m.regs['r1']
    producer_job = 0x770000
    for off in (0x24, 0x26, 0x30):
        m.put(packing_source + off, 4, 0)
    m.regs.update(r12=packing_source, r13=producer_job)
    m.execute(0x138F, 0x13A9)
    copied = m.get(producer_job + 0x1C8, 4)
    assert copied == table

    worker = LOAD_BASE + 0x41E74
    m.regs.update(r13=worker, r3=0xFF010000, lr=0)
    m.execute(0xA4EB, 0xA4FC)
    picture = m.get(worker + 0x74, 4)
    assert picture == 0xFF010550
    m.put(picture + 0x1C8, 4, copied)
    return worker


def publish_row(m, worker, index, height, ring_number):
    """Native row-index calculation and final publication with controlled ring state."""
    # Select a one-row batch beginning at index; the real scheduler's row argument,
    # positive producer count, and ring data for that row are explicit controls.
    m.regs.update(r0=worker, r1=index, sp=0x640000)
    m.put(worker + 4, 2, height)
    m.put(LOAD_BASE + 0x41E70, 1, 1)
    m.execute(0x2CF79, 0x2CF8D)
    m.execute(0x2D102, 0x2D149)
    row_state = m.regs['r13']
    assert m.regs['r5'] == index and m.regs['r8'] == 0xFF010550
    table = m.get(WRITER + 0x5C, 4)
    cell = table + 4 * index
    assert m.get(cell, 4) == 0

    # +0x2D1F9 chooses a bank via (cursor >> shift) & 1, then +0x2D232
    # publishes that bank's base plus (mask & cursor). Cursor and ring mask
    # ordinarily come from the intermediate-record path preceding this block.
    bases = [0x780000, 0x790000]
    shift, mask = 12, 0xFFF
    cursor = (ring_number << shift) | (0x80 + 0x20 * ring_number)
    m.put(row_state + 0x48, 1, shift)
    for bank, base in enumerate(bases):
        m.put(row_state + 0x50 + 4 * bank, 4, base)
    m.regs.update(r10=mask, r11=cursor, r6=row_state + 0x38)
    m.execute(0x2D1F9, 0x2D20B)
    base = m.regs['r12']
    assert base == bases[ring_number]
    # The four hardware/DMA helpers between +0x2D20B and +0x2D221 are outside
    # this probe. This skip is a readiness control, not a DMA observation.
    m.put(row_state + 0x64, 1, 1)
    m.execute(0x2D221, 0x2D252)
    assert m.get(cell, 4) == 0
    m.put(row_state + 0x64, 1, 0)
    m.execute(0x2D221, 0x2D236)
    pointer = m.get(cell, 4)
    assert m.regs['r4'] == cell and pointer == base + (mask & cursor)
    return dict(
        row_index_control=index,
        table_word=hex(cell),
        producer_store_offset='0x2d232',
        ring_bases_control=[hex(b) for b in bases],
        shift_control=shift,
        mask_control=hex(mask),
        cursor_control=hex(cursor),
        selected_base=hex(base),
        published_record=hex(pointer),
        suppressed_when_row_state_plus_64_nonzero=True,
    )


def row_gate(m, index, pointer, p_control):
    table = m.get(WRITER + 0x5C, 4)
    m.put(QUEUE + 4, 2, index)
    m.put(QUEUE + 0x1C, 4, 1)  # queue's first timestamp is already initialized
    word = table + 4 * index
    assert m.get(word, 4) == pointer
    m.regs.update(r0=WRITER, lr=0, sp=0x640000)
    m.execute(0x142B7, 0x142BE)
    code = m.regs['r0']
    assert code == (0 if pointer else 13)
    out = dict(index=index, table_word_address=hex(word), native_gate_result=code)
    if pointer:
        backend = 0x15E00 if p_control else 0x11E00
        m.regs.update(r13=WRITER, r7=index, r3=0)
        m.execute(0x144D0, backend)
        assert m.regs['r1'] == pointer and m.regs['r3'] == index
        out.update(backend_offset=hex(backend), input_record_control=hex(m.regs['r1']))
    return out


def finish_gate(m, index, stop):
    """Probe the native handoff with a hypothetical successful row backend."""
    m.regs.update(r0=0, r7=index)
    m.put(QUEUE + 4, 2, index)
    m.execute(0x14516, 0x14532)
    command = m.regs['r4']
    last = index == stop - 1
    assert command == 0x3FC + int(last)
    # 0x14532 issues the CABAC termination command. For the buffer-publication
    # branch only, treat it as accepted and retain the already byte-aligned cursor.
    m.execute(0x14535, 0x14593 if last else 0x145B3)
    assert m.get(QUEUE + 4, 2) == index + 1
    output = dict(index=index, cabac_termination_command=hex(command), next_index=index + 1)
    if last:
        assert m.decode(0x14596)[1].split() == ['mfcr', 'r4,0xb8']
        branches = {}
        for status, destination in ((0, 0x14584), (0x4000, 0x13CD1)):
            m.regs.update(r4=status, r13=WRITER)
            m.execute(0x14599, destination)
            branches[hex(status)] = hex(destination)
        output['controlled_cr_b8_destinations'] = branches
    return output


def examine(program, decode, record, p_control):
    m = machine(program, decode, record, p_control=p_control)
    hdr = header(m)
    width, height = record['mb_wh']
    first, stop = initialize_rows(m, width, height)
    indexes = (first, stop - 1)
    worker = producer_table_context(m, record['slot'])
    gates = []
    publications = []
    for ring_number, index in enumerate(indexes):
        gates.append(row_gate(m, index, 0, p_control))
        published = publish_row(m, worker, index, stop, ring_number)
        publications.append(published)
        gates.append(row_gate(m, index, int(published['published_record'], 16), p_control))
    return dict(
        visible_wh=record['visible_wh'],
        mb_wh=record['mb_wh'],
        row_range_exclusive=[first, stop],
        table_base=hex(m.get(WRITER + 0x5C, 4)),
        header=hdr,
        row_gates=gates,
        controlled_row_publications=publications,
        controls_after_backend_success=[finish_gate(m, index, stop) for index in indexes],
    )


def producer_records(dat, program, decode):
    segments, profile = read_segments_and_profile(dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert (startup['fps_q16'], startup['bitrate_bps']) == (0x17FAE1, 101711872)
    for key, name in (('stock_5e_p11', 'stock_5E'), ('full_a1_p11', 'A1_custom_crop_and_target_3882x2912')):
        frames = read_surfaces(segments, profile, name, 2)['result']
        host = Completion(segments, frames, 'AVC')
        host.cpu.mem_map(0x04E08000, len(profile))
        host.cpu.mem_write(0x04E08000, bytes(profile))
        host.put(0x018C3CF0, 'I', 0x04E08000)
        host.register(0)
        host.start_vpu_jobs(0)
        packet = struct.pack('<18I', *host.submit_records[JOB[0]])
        _, slot = transfer(program, decode, startup, packet)
        yield key, slot


def verify_headers(ffmpeg, sets, cases):
    # Deliberately truncate at CABAC alignment. trace_headers parses both
    # headers before the decoder detects missing macroblocks at MB (0,0).
    start_code = bytes.fromhex('00000001')
    parts = [sets['sps'], sets['pps']]
    parts += [bytes.fromhex(case['header']['prefix_hex']) for case in cases.values()]
    command = [
        ffmpeg,
        '-nostdin',
        '-hide_banner',
        '-loglevel',
        'info',
        '-f',
        'h264',
        '-i',
        'pipe:0',
        '-map',
        '0:v:0',
        '-c',
        'copy',
        '-bsf:v',
        'trace_headers',
        '-f',
        'null',
        '-',
    ]
    run = subprocess.run(command, input=b''.join(start_code + part for part in parts), capture_output=True)
    log = run.stderr.decode(errors='replace')
    out = {}
    for field, expected in (('first_mb_in_slice', [0, 0]), ('slice_type', [7, 5]), ('frame_num', [0, 1])):
        values = re.findall(r'\]\s+\d+\s+' + field + r'\s+[01]+\s+=\s+(\d+)', log)
        out[field] = list(map(int, values))
        if out[field] != expected:
            raise ValueError('FFmpeg did not parse the expected ' + field + ': ' + log[-2400:])
    out['missing_macroblocks_at_0_0'] = 'error while decoding MB 0 0' in log
    if not out['missing_macroblocks_at_0_0']:
        raise ValueError('FFmpeg did not detect missing slice data')
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party' / 'rasc-devkit'
    )
    parser.add_argument('--receipt', type=Path, help='Use saved replay_avc_sps_receipt.py producer records')
    parser.add_argument('--ffmpeg', help='Executable with trace_headers for independent parsing')
    args = parser.parse_args()
    program = read_avc_program(args.dat)
    with tempfile.TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        if args.receipt:
            saved = json.loads(args.receipt.read_text())
            records = [(k, saved[k]['producer']['slot']) for k in ('stock_5e_p11', 'full_a1_p11')]
        else:
            records = producer_records(args.dat, program, decode)
        result = {}
        for key, slot in records:
            job = bytes.fromhex(slot['job_payload_hex'])
            accepted, transport = transport_job(program, decode, job)
            assert accepted[0x2C:] == job
            cases = {
                name: examine(program, decode, slot, control)
                for name, control in (('first_job', False), ('forced_p_fields', True))
            }
            result[key] = dict(job_sha256=transport['sha256'], cases=cases)
            if args.ffmpeg:
                sets = emit_avc_parameter_sets(program, decode, job, bytes.fromhex(slot['desc_hex']))
                result[key]['ffmpeg_header_parse'] = verify_headers(args.ffmpeg, sets, cases)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
