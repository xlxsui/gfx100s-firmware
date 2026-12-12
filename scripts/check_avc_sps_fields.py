"""Independently read a GFX100S SPS with FFmpeg trace_headers in a sample-free MOV scaffold."""

import argparse
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile


def box(tag, data):
    return struct.pack('>I4s', 8 + len(data), tag) + data


def init_segment(tkhd, avc1):
    # Native tkhd/avc1 carry all camera geometry and parameter sets; ancillary boxes
    # only let a demuxer open a zero-sample single-track container.
    matrix = struct.pack('>9I', 65536, 0, 0, 0, 65536, 0, 0, 0, 0x40000000)
    mvhd = (
        bytes(12)
        + struct.pack('>IIIH', 24000, 0, 65536, 256)
        + bytes(10)
        + matrix
        + bytes(24)
        + struct.pack('>I', 2)
    )
    mdhd = bytes(12) + struct.pack('>IIHH', 24000, 0, 0x55C4, 0)
    hdlr = bytes(8) + b'vide' + bytes(12) + b'Video\0'
    dref = box(b'dref', struct.pack('>II', 0, 1) + box(b'url ', struct.pack('>I', 1)))
    stbl = box(b'stsd', struct.pack('>II', 0, 1) + avc1)
    for tag, length in ((b'stts', 8), (b'stsc', 8), (b'stsz', 12), (b'stco', 8)):
        stbl += box(tag, bytes(length))
    minf = box(b'vmhd', struct.pack('>I', 1) + bytes(8)) + box(b'dinf', dref) + box(b'stbl', stbl)
    mdia = box(b'mdhd', mdhd) + box(b'hdlr', hdlr) + box(b'minf', minf)
    return box(b'ftyp', b'isom\0\0\0\0isomavc1') + box(
        b'moov', box(b'mvhd', mvhd) + box(b'trak', tkhd + box(b'mdia', mdia))
    )


FIELDS = (
    'profile_idc',
    'level_idc',
    'chroma_format_idc',
    'pic_width_in_mbs_minus1',
    'pic_height_in_map_units_minus1',
    'frame_mbs_only_flag',
    'frame_cropping_flag',
    'frame_crop_left_offset',
    'frame_crop_right_offset',
    'frame_crop_top_offset',
    'frame_crop_bottom_offset',
    'timing_info_present_flag',
    'num_units_in_tick',
    'time_scale',
    'fixed_frame_rate_flag',
)


def inspect(ffmpeg, tkhd, avc1):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'parameters-only.mov'
        path.write_bytes(init_segment(tkhd, avc1))
        result = subprocess.run(
            [
                ffmpeg,
                '-nostdin',
                '-hide_banner',
                '-i',
                str(path),
                '-map',
                '0:v:0',
                '-c',
                'copy',
                '-bsf:v',
                'trace_headers',
                '-f',
                'null',
                '-',
            ],
            capture_output=True,
            text=True,
        )
    if result.returncode:
        raise ValueError(result.stderr)
    fields = {}
    for key in FIELDS:
        m = re.search(r'\]\s+\d+\s+' + key + r'\s+[01]+\s+=\s+(\d+)', result.stderr)
        if m:
            fields[key] = int(m.group(1))
    assert fields['chroma_format_idc'] == 1 and fields['frame_mbs_only_flag'] == 1
    coded = [
        (fields['pic_width_in_mbs_minus1'] + 1) * 16,
        (fields['pic_height_in_map_units_minus1'] + 1) * 16,
    ]
    if fields['frame_cropping_flag']:
        offsets = [fields['frame_crop_' + k + '_offset'] for k in ('left', 'right', 'top', 'bottom')]
    else:
        offsets = [0] * 4
    return dict(
        fields=fields,
        coded_wh=coded,
        crop_offsets=offsets,
        visible_wh=[coded[0] - 2 * sum(offsets[:2]), coded[1] - 2 * sum(offsets[2:])],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('results', type=Path)
    p.add_argument('--ffmpeg', default='ffmpeg')
    args = p.parse_args()
    report = json.loads(args.results.read_bytes())
    output = {}
    for label, row in report.items():
        if 'tkhd_hex' in row:
            output[label] = inspect(
                args.ffmpeg, bytes.fromhex(row['tkhd_hex']), bytes.fromhex(row['avc1_hex'])
            )
    expected = {
        'stock_5e_p11': (3840, 2160, 51),
        'stock_5e_p0': (3840, 2160, 51),
        'full_a1_p11': (3882, 2912, 60),
        'full_a1_p0': (3882, 2912, 60),
        'full_session_uhd_parameter_sets': (3840, 2160, 51),
        'full_session_full_mov_lookup': (3882, 2912, 60),
        'width_only_3888': (3888, 2912, 60),
        'height_only_2906': (3882, 2906, 60),
    }
    assert set(output) == set(expected)
    for label, (width, height, level) in expected.items():
        assert (
            output[label]['visible_wh'] == [width, height] and output[label]['fields']['level_idc'] == level
        )
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
