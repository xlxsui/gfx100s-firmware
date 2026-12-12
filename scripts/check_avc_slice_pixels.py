"""Reference-only Y0L2 and H.264 slice pixel experiment. Requires cc, FFmpeg with libx264.

The test alternates two synthetic slots. The reuse case deliberately interleaves reads
and writes to the same packed bytearray. The camera encoder, DMA and clock are unmodeled.
"""

import argparse
import binascii
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

FRAME_IDS = (0x2A, 0x95, 0x4C)
CELL = 32
WORD_CELLS = 32
LOW, HIGH = 36, 212
MID = (LOW + HIGH) // 2
PARAM_FPS = '1571553/65536'
TARGET_BPS = 101711872


def chip_starts(width):
    band_size = CELL * WORD_CELLS
    return (0, ((width - band_size) // 2) & ~1, width - band_size)


def row_marker(frame_id, y):
    check = binascii.crc_hqx(bytes((frame_id, y >> 8, y & 255)), 0xFFFF) & 255
    return (0xA << 28) | (frame_id << 20) | (y << 8) | check


def make_row(width, frame_id, y):
    code = row_marker(frame_id, y)
    bits = [bytes((LOW,)) * CELL, bytes((HIGH,)) * CELL]
    band = b''.join(bits[(code >> i) & 1] for i in reversed(range(WORD_CELLS)))
    row = bytearray([MID]) * width
    for start in chip_starts(width):
        row[start : start + len(band)] = band
    return row


def frame(width, height, frame_id, bottom):
    n = width * height
    plane = bytearray(n + n // 2)
    for y in range(height):
        source_id, source_y = bottom if y == height - 1 else (frame_id, y)
        plane[y * width : (y + 1) * width] = make_row(width, source_id, source_y)
    plane[n : n + n // 4] = bytes([96 + frame_id % 40]) * (n // 4)
    plane[n + n // 4 :] = bytes([144 - frame_id % 24]) * (n // 4)
    return plane


class Converter:
    def __init__(self, tmp):
        so = tmp / 'y0l2-reference.so'
        compile_flag = '-dynamiclib' if sys.platform == 'darwin' else '-shared'
        subprocess.run(
            [
                'cc',
                '-O2',
                '-std=c99',
                '-Wall',
                '-Wextra',
                '-Werror',
                '-fPIC',
                compile_flag,
                str(Path(__file__).with_name('y0l2_reference.c')),
                '-o',
                str(so),
            ],
            check=True,
        )
        self.library = ctypes.CDLL(str(so))
        for fn in (self.library.pack_y0l2, self.library.unpack_y0l2):
            fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_size_t] * 3
            fn.restype = None
        # Distinct component values disambiguate the two Y rows and the U/V lanes.
        planar = bytearray([16, 64, 128, 235, 100, 156])
        pair = bytearray(16)
        self.convert('pack', planar, pair, 2, 2, 16)
        expected = [
            0xC0000000 | 16 * 4 | (100 * 4 << 10) | (64 * 4 << 20),
            0xC0000000 | 128 * 4 | (156 * 4 << 10) | (235 * 4 << 20),
        ]
        assert pair == b''.join(w.to_bytes(4, 'little') for w in expected) + b'\xa5' * 8
        new = bytearray(6)
        self.convert('unpack', pair, new, 2, 2, 16)
        assert new == planar

    def convert(self, direction, src, dst, w, h, pitch):
        if w < 2 or h < 2 or w % 2 or h % 2 or pitch < w * 4:
            raise ValueError('Expected an even 4:2:0 image and a complete row-pair pitch')
        sizes = (w * h * 3 // 2, pitch * (h // 2))
        if direction == 'unpack':
            sizes = sizes[::-1]
        elif direction != 'pack':
            raise ValueError(direction)
        if (len(src), len(dst)) != sizes:
            raise ValueError('Unexpected source or destination buffer length')
        csrc = (ctypes.c_uint8 * len(src)).from_buffer(src)
        cdst = (ctypes.c_uint8 * len(dst)).from_buffer(dst)
        fn = self.library.unpack_y0l2 if direction == 'unpack' else self.library.pack_y0l2
        fn(csrc, cdst, w, h, pitch)


def read_marker(row, width):
    candidates = []
    least_margin = 255
    for start in chip_starts(width):
        code = 0
        for chip in range(WORD_CELLS):
            # Read the centre of each luma cell on this exact decoded scanline.
            x = start + chip * CELL + CELL // 2 - 4
            mean = sum(row[x : x + 8]) // 8
            least_margin = min(least_margin, abs(mean - MID))
            code = (code << 1) | int(mean >= MID)
        frame_id, line = (code >> 20) & 255, (code >> 8) & 0xFFF
        if row_marker(frame_id, line) != code:
            raise ValueError(f'Marker checksum or sync failed for {code:08x}')
        candidates.append((frame_id, line))
    if len(set(candidates)) != 1 or least_margin < 18:
        raise ValueError(f'Uncertain scanline {candidates}, min margin {least_margin}')
    return candidates[0], least_margin


def expected_overrides(name, height):
    last = height - 1
    if name == 'full_a1_faults':
        return [{}, {last: (FRAME_IDS[0], last)}, {last: (FRAME_IDS[2], last - 1)}]
    if name == 'full_a1_reuse':
        return [{y: (FRAME_IDS[2], y) for y in (last - 1, last)}, {}, {}]
    return [{}, {}, {}]


def read_decoded(raw, width, height, index, overrides):
    frame_id = FRAME_IDS[index]
    if len(raw) != width * height * 3 // 2:
        raise ValueError('Incorrect decoded frame length')
    rows = {}
    min_margin = 255
    false_origins = 0
    for y in range(height):
        start = y * width
        decoded, margin = read_marker(raw[start : start + width], width)
        if decoded != (frame_id, y):
            false_origins += 1
        expected = overrides.get(y, (frame_id, y))
        if decoded != expected:
            raise ValueError(f'Decoded {decoded} at frame={frame_id}, row={y}; expected {expected}')
        min_margin = min(min_margin, margin)
        if y in (0, height // 2 - 1, height // 2, height - 3, height - 2, height - 1):
            rows[y] = list(decoded)
    return dict(
        frame_id=frame_id,
        slot=index % 2,
        all_rows_checked=height,
        rows_from_other_frame_or_position=false_origins,
        selected_rows=rows,
        least_luma_cell_margin=min_margin,
    )


def vcl_units(path):
    nals = [s for s in re.split(b'\x00\x00(?:\x00)?\x01', path.read_bytes()) if s]
    vcl = [n for n in nals if n[0] & 31 in (1, 5)]
    if [n[0] & 31 for n in vcl] != [5, 1, 1]:
        raise ValueError('Expected one IDR and two P picture slices for the software reference')
    return [dict(nal_type=n[0] & 31, bytes=len(n), sha256=sha256(n).hexdigest()) for n in vcl]


def interleaved_reads(converter, slots, width, height, pitch):
    """Read A's prefix, overwrite the same slot with A-prime, then read A's suffix."""
    a, b, next_a = [frame(width, height, n, (n, height - 1)) for n in FRAME_IDS]
    converter.convert('pack', a, slots[0], width, height, pitch)
    a_hash = sha256(slots[0]).hexdigest()
    remaining = len(slots[0]) - pitch
    view = memoryview(slots[0])
    observed = bytearray(len(view))
    observed[:remaining] = view[:remaining]
    converter.convert('pack', b, slots[1], width, height, pitch)
    b_hash = sha256(slots[1]).hexdigest()
    converter.convert('pack', next_a, slots[0], width, height, pitch)
    assert view.obj is slots[0]
    observed[remaining:] = view[remaining:]
    next_hash = sha256(slots[0]).hexdigest()
    trace = [
        dict(operation='write', slot=0, generation=FRAME_IDS[0], offset=0, length=len(view)),
        dict(operation='read_as_A', slot=0, generation=FRAME_IDS[0], offset=0, length=remaining),
        dict(operation='write', slot=1, generation=FRAME_IDS[1], offset=0, length=len(view)),
        dict(operation='overwrite', slot=0, generation=FRAME_IDS[2], offset=0, length=len(view)),
        dict(operation='read_as_A', slot=0, generation=FRAME_IDS[2], offset=remaining, length=pitch),
        dict(operation='read_as_B', slot=1, generation=FRAME_IDS[1], offset=0, length=len(view)),
        dict(operation='read_as_A_prime', slot=0, generation=FRAME_IDS[2], offset=0, length=len(view)),
    ]
    inputs = []
    n = width * height
    # Independently derive the expected mixed planar image for both luma and chroma.
    mixed = bytearray(a)
    for end, length in [(n, width * 2), (n + n // 4, width // 2), (n + n // 2, width // 2)]:
        mixed[end - length : end] = next_a[end - length : end]
    for packed, wanted in [(observed, mixed), (slots[1], b), (slots[0], next_a)]:
        raw = bytearray(len(wanted))
        converter.convert('unpack', packed, raw, width, height, pitch)
        assert raw == wanted
        inputs.append(raw)
    return inputs, [a_hash, b_hash, next_hash], trace


def run_case(ffmpeg, root, converter, name, width, height, pitch):
    n = width * height
    raw_path = root / (name + '.yuv')
    slots = [bytearray(pitch * (height // 2)) for _ in range(2)]
    overrides = expected_overrides(name, height)
    packed_hashes = []
    trace = []
    with raw_path.open('wb') as raw:
        if name == 'full_a1_reuse':
            inputs, packed_hashes, trace = interleaved_reads(converter, slots, width, height, pitch)
            for item in inputs:
                raw.write(item)
        else:
            for index, frame_id in enumerate(FRAME_IDS):
                last = height - 1
                original = frame(width, height, frame_id, overrides[index].get(last, (frame_id, last)))
                slot = slots[index % 2]
                converter.convert('pack', original, slot, width, height, pitch)
                unpacked = bytearray(len(original))
                converter.convert('unpack', slot, unpacked, width, height, pitch)
                assert unpacked == original
                packed_hashes.append(sha256(slot).hexdigest())
                raw.write(unpacked)
    path = root / (name + '.h264')
    prefix = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-nostdin', '-y']
    subprocess.run(
        [
            *prefix,
            '-f',
            'rawvideo',
            '-pixel_format',
            'yuv420p',
            '-video_size',
            f'{width}x{height}',
            '-framerate',
            PARAM_FPS,
            '-i',
            str(raw_path),
            '-c:v',
            'libx264',
            '-preset',
            'veryfast',
            '-profile:v',
            'high',
            '-level:v',
            '5.1' if height == 2160 else '6.0',
            '-b:v',
            str(TARGET_BPS),
            '-threads',
            '1',
            '-x264-params',
            'keyint=12:min-keyint=12:bframes=0:scenecut=0:aud=1:slices=1:force-cfr=1',
            '-f',
            'h264',
            str(path),
        ],
        check=True,
    )
    raw_path.unlink()
    decoded = root / (name + '.decoded')
    subprocess.run(
        [
            *prefix,
            '-threads',
            '1',
            '-c:v',
            'h264',
            '-f',
            'h264',
            '-i',
            str(path),
            '-pix_fmt',
            'yuv420p',
            '-fps_mode',
            'passthrough',
            '-f',
            'rawvideo',
            str(decoded),
        ],
        check=True,
    )
    decoded_frames = []
    with decoded.open('rb') as f:
        for i in range(len(FRAME_IDS)):
            item = read_decoded(f.read(n + n // 2), width, height, i, overrides[i])
            assert item['rows_from_other_frame_or_position'] == len(overrides[i])
            decoded_frames.append(item)
        assert f.read(1) == b''
    decoded.unlink()
    return dict(
        visible_wh=[width, height],
        y0l2_pair_pitch=pitch,
        slots=[0, 1, 0],
        packed_y0l2_sha256=packed_hashes,
        injected_memory_order=trace,
        vcl=vcl_units(path),
        decoded=decoded_frames,
    )


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--ffmpeg', default='ffmpeg')
    cli.add_argument('--output-dir', type=Path, help='Keep the Annex B software reference streams')
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        converter = Converter(root)
        report = {}
        for case, w, h, pitch in [
            ('stock_5e', 3840, 2160, 22016),
            ('full_a1', 3882, 2912, 15872),
            ('full_a1_faults', 3882, 2912, 15872),
            ('full_a1_reuse', 3882, 2912, 15872),
        ]:
            report[case] = run_case(args.ffmpeg, root, converter, case, w, h, pitch)
            if args.output_dir:
                args.output_dir.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(root / (case + '.h264'), args.output_dir / (case + '.h264'))
    print(
        json.dumps(
            dict(
                source='Software libx264 reference; CPU libavcodec H.264 decoder',
                fps=PARAM_FPS,
                target_bps=TARGET_BPS,
                gop=12,
                cases=report,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
