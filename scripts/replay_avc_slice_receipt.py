"""Pass software-generated AVC slices through GFX100S 2.13 native RASC and ARM output handlers.

The input streams contain known frame/line markers. Bitstream payloads and completed
output descriptors are injected. Time and the hardware slice encoder are unmodeled.
"""

import argparse
from hashlib import sha256
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from check_avc_slice_pixels import FRAME_IDS, read_decoded, expected_overrides
from replay_avc_sps_receipt import ring_packet
from replay_encoder_completion import CONTROL, JOB, OUTPUT_FIFO, RING, STATUS_FIFO, YC, Completion
from replay_encoder_packets import PAGE_TABLE, SESSION
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

OUT_VA = (0x100000, 0x200000)
OUT_PHYS = (0x78000000, 0x78100000)
CAPACITY = 0x100000
ANNEX_B = re.compile(b'(\x00\x00(?:\x00)?\x01)')


def sink(host):
    host.cpu.mem_map(OUT_PHYS[0], 2 * CAPACITY)
    for index, (va, pa) in enumerate(zip(OUT_VA, OUT_PHYS)):
        host.put(SESSION + 0x1D4 + 4 * index, 'I', va)  # start
        host.put(SESSION + 0x1E4 + 4 * index, 'I', va + CAPACITY)  # end
        host.put(SESSION + 0x1F4 + 4 * index, 'I', va)  # write cursor
        for page in range(0, CAPACITY, 0x1000):
            host.put(PAGE_TABLE + ((va + page) >> 12) * 4, 'I', ((pa + page) >> 10) | 3)
    host.put(CONTROL + 0x18, 'I', 16)


def receive(host, program, decode, seq, nal):
    idx = seq % 2
    ctx, ep = JOB[idx], RING + seq % 4 * 0x90
    cursor_address = SESSION + 0x1F4 + 4 * idx
    (va,) = host.get(cursor_address, 'I')
    pa = host.translate(va)
    # Exercise the offset sum in the callback as well as a non-page-aligned third cursor.
    offset = (32, 48, 64)[seq]
    filled = len(nal) + 4
    assert va + offset + filled <= OUT_VA[idx] + CAPACITY
    host.register(idx, serial=FRAME_IDS[seq])
    host.start_vpu_jobs(idx)
    assert host.get(ep + 0x28, 'Q') == (pa,) and host.get(ep + 0x18, 'Q') == (YC[idx],)
    assert host.feed(0x7D5, idx) == [] and host.get(ep + 4, 'I') == (1,)
    host.cpu.mem_write(pa + offset, bytes(4) + nal)
    assert host.get(pa + offset, 'I') == (0,)
    # A completed VCL descriptor and the DMA payload are experimental inputs.
    words = [ctx, 0, ctx, 0, 0x10, OUT_VA[idx] + CAPACITY - va, offset, filled, va, 0]
    packet, notice = ring_packet(program, decode, words)
    host.fifo(OUTPUT_FIFO, 16, packet[0] & 0xFFFF, packet[1:])
    host.fifo(STATUS_FIFO, 0, notice[0], ())
    host.outgoing.clear()
    host.call(0x012078AC)
    assert host.get(cursor_address, 'I') == (va + offset + filled,)
    assert host.get(ep + 0x30, '2I') == (filled, offset)
    host.call(0x01203970)
    (response,) = host.outgoing
    summary = host.finish(response, ctx, True)
    assert summary['message_field_job_plus_7A0C'] == FRAME_IDS[seq]
    addr, length = host.get(ctx + 0xC8D8, '2I')
    assert addr == pa + offset and length == filled
    result = bytes(host.cpu.mem_read(addr, length))
    assert result[:4] == len(nal).to_bytes(4, 'big') and result[4:] == nal
    assert host.get(ep, '2I') == (0, 0)
    host.put(0x02FDB760 + idx * 0x68 + 8, 'I', 0x60)  # modeled completion of the other consumers
    host.call(0x023441EC, 0x02344200, r5=ctx)
    assert host.outgoing[-1][0] == 0x12AC and host.get(ctx + 0x7900, 'H') == (0,)
    assert host.free_records[-1]['physical_address'] == hex(YC[idx])
    return result[4:], dict(
        serial=FRAME_IDS[seq],
        ring_slot=seq % 4,
        job=hex(ctx),
        input_yc_physical=hex(YC[idx]),
        input_vpu=hex(host.submit_records[ctx][7]),
        input_pair_pitch=host.submit_records[ctx][13],
        source_vcl_type=nal[0] & 31,
        output_descriptor_flags=hex(words[4]),
        output_fifo_header=hex(packet[0]),
        status=hex(notice[0]),
        output_vpu_cursor=hex(va),
        output_base_registered_by_arm=hex(pa),
        offset=offset,
        job_C8D8=hex(addr),
        job_C8DC=length,
        arm_written_prefix_hex=result[:4].hex(),
        vcl_payload_bytes=len(nal),
        source_sha256=sha256(nal).hexdigest(),
        returned_sha256=sha256(result[4:]).hexdigest(),
        callback=host.callback_path[-1],
        recorder_messages=[hex(response[0]), summary['returned_message']],
        yc_release=hex(YC[idx]),
    )


def check_stream(segments, frames, program, decode, path, ffmpeg, tmp):
    src = path.read_bytes()
    parts = ANNEX_B.split(src)
    assert parts[0] == b''
    host = Completion(segments, frames, 'AVC')
    sink(host)
    records = []
    for i in range(2, len(parts), 2):
        if parts[i][0] & 31 in (1, 5):
            parts[i], row = receive(host, program, decode, len(records), parts[i])
            records.append(row)
    assert [row['source_vcl_type'] for row in records] == [5, 1, 1]
    rebuilt = b''.join(parts)
    assert src == rebuilt
    stream = tmp / path.name
    stream.write_bytes(rebuilt)
    raw = tmp / 'decoded.yuv'
    subprocess.run(
        [
            ffmpeg,
            '-hide_banner',
            '-loglevel',
            'error',
            '-nostdin',
            '-y',
            '-threads',
            '1',
            '-c:v',
            'h264',
            '-i',
            str(stream),
            '-pix_fmt',
            'yuv420p',
            '-fps_mode',
            'passthrough',
            '-f',
            'rawvideo',
            str(raw),
        ],
        check=True,
    )
    h, w = host.height, host.width
    overrides = expected_overrides(path.stem, h)
    with raw.open('rb') as decoded:
        for i, entry in enumerate(records):
            rows = read_decoded(decoded.read(w * h * 3 // 2), w, h, i, overrides[i])
            entry['decoded_bottom_origin'] = rows['selected_rows'][h - 1]
            entry['decoded_last_three_origins'] = [rows['selected_rows'][y] for y in range(h - 3, h)]
            entry['all_rows_checked'] = rows['all_rows_checked']
            entry['rows_with_wrong_origin'] = rows['rows_from_other_frame_or_position']
        assert decoded.read(1) == b''
    raw.unlink()
    return dict(
        width=w,
        height=h,
        source_annex_b_sha256=sha256(src).hexdigest(),
        reconstructed_annex_b_sha256=sha256(rebuilt).hexdigest(),
        frames=records,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    p.add_argument('--streams', type=Path, required=True)
    p.add_argument('--ffmpeg', default='ffmpeg')
    args = p.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    stock = read_surfaces(segments, profile, 'stock_5E', 2)['result']
    full = read_surfaces(segments, profile, 'A1_custom_crop_and_target_3882x2912', 2)['result']
    with TemporaryDirectory() as directory:
        decode = program_decoder(build_decoder(args.rasc_src, directory), program)
        out = {}
        for name, frames in [
            ('stock_5e', stock),
            ('full_a1', full),
            ('full_a1_faults', full),
            ('full_a1_reuse', full),
        ]:
            out[name] = check_stream(
                segments, frames, program, decode, args.streams / f'{name}.h264', args.ffmpeg, Path(directory)
            )
    print(
        json.dumps(
            dict(
                scope='Native RASC descriptor emission and ARM receipt of externally encoded VCL; '
                'software decoder checks every row. Hardware DMA, slice production and time are unmodeled.',
                cases=out,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
