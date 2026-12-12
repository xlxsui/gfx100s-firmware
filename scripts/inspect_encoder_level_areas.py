"""Read the AVC and HEVC level-table picture-size conditions in GFX100S 2.13.

The results are lower bounds from picture size. The level-selection code also
uses rate and buffering conditions. This calculation does not run either VPU.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

CODECS_OFFSET = 0x02C60274
CODECS_SIZE = 0x100000
CODECS_HASH = 'c23923a1e43dc775b2a976297601969dcdf9053d0bace541c92232e7646493ed'
AVC_BASE = 0x68000


def inspect(dat):
    with dat.open('rb') as f:
        f.seek(CODECS_OFFSET)
        image = bytes(b ^ 0xFF for b in f.read(CODECS_SIZE))
    if sha256(image).hexdigest() != CODECS_HASH:
        raise ValueError('Expected the GFX100S 2.13 encoder region')
    avc = image[AVC_BASE:]
    assert avc[0x6B3E:0x6B43] == bytes.fromhex('11 34 ca 4c 1f')  # ld r4,[r3,4]; blo r4,r12,0x6b61
    assert image[0x7BA3:0x7BA8] == bytes.fromhex('01 34 ca 42 11')  # ld r4,[r3,0]; blo r4,r2,0x7bb8
    avc_rows = []
    for i in range(20):
        offset = 0xE9D4 + 20 * i
        _, max_mbs, _, _, _, level_enum = struct.unpack_from('<4IHH', avc, offset)
        avc_rows.append((level_enum, max_mbs, offset))
    hevc_rows = []
    for i in range(21):
        offset = 0x10410 + 20 * i
        size_units, _, _, _, tier, level_idc, _ = struct.unpack_from('<3IBBHI', image, offset)
        hevc_rows.append((level_idc, size_units, tier, offset))

    pictures = []
    for width, height in ((3840, 2160), (3882, 2912)):
        mb_count = ((width + 15) // 16) * ((height + 15) // 16)
        min_samples = width * height
        avc_level, avc_limit, avc_row = next(row for row in avc_rows if row[1] >= mb_count)
        # For both pictures the matched AVC enum maps to a one-immediate RASC mov r4, level_idc.
        mov_pc = {16: 0x6C29, 18: 0x6C33}[avc_level]
        assert avc[mov_pc : mov_pc + 2] == b'\x27\x4c'
        hevc_level, hevc_limit, _, hevc_row = next(row for row in hevc_rows if 256 * row[1] >= min_samples)
        pictures.append(
            dict(
                width=width,
                height=height,
                avc_picture_macroblocks=mb_count,
                avc_area_only_min_level_idc=avc[mov_pc + 2],
                avc_matching_table_offset=hex(avc_row),
                avc_max_macroblocks_at_that_level=avc_limit,
                hevc_visible_samples_minimum=min_samples,
                hevc_area_only_min_level_idc=hevc_level,
                hevc_matching_table_offset=hex(hevc_row),
                hevc_max_samples_at_that_level=256 * hevc_limit,
            )
        )
    return dict(
        area_only_lower_bounds=pictures,
        scope='Does not determine the selected level or a VPU result. HEVC may align the coded dimensions. Other level-selection inputs include rate and buffer requirements.',
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    print(json.dumps(inspect(parser.parse_args().dat), indent=2))
