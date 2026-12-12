"""Check GFX100S 2.13 AVC/HEVC input dimensions with the firmware's RASC instructions.

Requires the pinned Arm RASC binutils sources, a C compiler, and the user's
original 2.13 DAT. Run with --dat ... [--rasc-src path/to/rasc-devkit].
"""

import argparse
import ctypes
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory

from rasc_frame_validation import run_validation
from replay_encoder_packets import exercise as make_frame_packets
from replay_encoder_session import PROGRAM_BASE, PROGRAM_FILE_OFFSET, SESSION
from replay_movie_events import read_segments_and_profile
from replay_worker_returns import Replay

DEVKIT = '7358ff715b454158b78c033eceb95054136e1c29'
SOURCE_HASHES = {
    'opcodes/rasc-dis.c': '84557bf4e241a58d7c74101261051873712ef02ef8727527edd0a12f36a5fcb6',
    'opcodes/rasc-dis.h': 'cf4880435057955d21a91241e9678361b504e865d51fa873cdce9e013e028024',
    'opcodes/rasc-opc.c': 'e4ea1444b599aa84f8c9012ffee80c47be43c520114f7e64ec404171b9175939',
    'opcodes/rasc-opc.h': 'adb70758e1de7006b74d468fa38be5cb6cfe14474ab37235084a0c10a36ce299',
    'include/ansidecl.h': '4f539099647a8038ff51323390b05d61b1c350679631364907196cbb1ea510bd',
}
CODECS = {'H.264': ('AVC', 0x68000), 'H.265': ('HEVC', 0)}


def read_program_region(dat):
    with dat.open('rb') as source:
        source.seek(PROGRAM_FILE_OFFSET)
        region = bytes(v ^ 0xFF for v in source.read(0x100000))
    assert sha256(region).hexdigest() == 'c23923a1e43dc775b2a976297601969dcdf9053d0bace541c92232e7646493ed'
    return region


def read_avc_program(dat):
    region = read_program_region(dat)
    _, offset = CODECS['H.264']
    length = struct.unpack_from('<I', region, offset + 0x60)[0]
    return region[offset : offset + length]


def build_decoder(source, tmp):
    root = source / 'binutils'
    for name, digest in SOURCE_HASHES.items():
        if sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'{name}: expected the Arm RASC devkit at {DEVKIT}')
    library = Path(tmp) / 'rasc_decoder.so'
    subprocess.run(
        [
            'cc',
            '-dynamiclib' if sys.platform == 'darwin' else '-shared',
            '-fPIC',
            '-O2',
            '-DRASC_STANDALONE',
            '-I',
            str(root / 'include'),
            str(root / 'opcodes/rasc-dis.c'),
            str(root / 'opcodes/rasc-opc.c'),
            '-o',
            str(library),
        ],
        check=True,
    )
    disasm = ctypes.CDLL(str(library)).rasc_disasm
    disasm.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p)
    disasm.restype = ctypes.c_int
    return disasm


def program_decoder(disasm, program):
    buf = ctypes.create_string_buffer(program)

    @lru_cache(maxsize=None)
    def decode(pc):
        if not 0 <= pc < len(program):
            raise ValueError(f'RASC PC outside program: {pc:#x}')
        out = ctypes.create_string_buffer(512)
        size = disasm(pc, ctypes.byref(buf, pc), min(16, len(program) - pc), out)
        if size < 1:
            raise ValueError(f'Unknown RASC instruction at {pc:#x}')
        return size, out.value.decode('ascii').strip()

    return decode


def check_program_mapping(segments, program, physical):
    """Run the camera's page mapper. The first mapped text page determines the VPU load bias."""
    cpu = Replay(segments)
    table = 0x71000000
    cpu.cpu.mem_map(table, 0x4000)
    cpu.cpu.mem_map(physical, (len(program) + 0xFFF) & ~0xFFF)
    cpu.cpu.mem_write(physical, program)
    cpu.put(0x01878E40, 'I', table)
    cpu.put(0x01A3D20C, 'I', SESSION)
    cpu.put(SESSION + 0x10, 'I', physical)
    cpu.call(0x01206D44, 0x01206DBC)
    pages = (len(program) + 0xFFF) >> 12
    for group in range(4):
        records = cpu.get(table + group * 4096, f'{pages + 1}I')
        assert records[0] == 0
        for index, entry in enumerate(records[1:]):
            assert (entry & 0xC0000003) == 0xC0000002
            assert (entry & 0x3FFFFFFC) << 10 == physical + index * 4096
    return dict(
        text_bytes=len(program), text_pages=pages, source_physical=hex(physical), first_vpu_va='0x1000'
    )


def resized(packet, *, visible_h=None, max_h=None, visible_w=None):
    copy = bytearray(packet)
    for offset, value in ((0x14, visible_h), (0x42, max_h), (0x16, visible_w)):
        if value is not None:
            struct.pack_into('<H', copy, offset, value)
    return bytes(copy)


def with_stride(packet, row_pair_bytes):
    copy = bytearray(packet)
    struct.pack_into('<I', copy, 0x34, row_pair_bytes)
    return bytes(copy)


def geometry(packet):
    h, w = struct.unpack_from('<HH', packet, 0x14)
    mw, mh = struct.unpack_from('<HH', packet, 0x40)
    return dict(
        visible_wh=[w, h], declared_max_wh=[mw, mh], row_pair_stride=struct.unpack_from('<I', packet, 0x34)[0]
    )


def frame_cases(packets, key):
    stock = packets[f'stock_5E_UHD_{key}']
    downstream = packets[f'A1_full_input_custom_geometry_UHD_{key}']
    compact = packets['controlled_scaler_and_session']['observed'][key]
    for tag, frames in [('stock_5E', stock), ('A1_UHD_downstream', downstream), ('A1_compact', compact)]:
        for i, frame in enumerate(frames):
            yield f'{tag}_{i}', bytes.fromhex(frame['payload_hex']), True
    full = bytes.fromhex(compact[0]['payload_hex'])
    baseline = bytes.fromhex(stock[0]['payload_hex'])
    yield '2912_visible_2160_max_only', resized(full, max_h=2160), False
    yield '2912_visible_larger_max', resized(full, max_h=3000), True
    yield 'change_both_visible_fields_on_stock', resized(baseline, visible_h=2912, visible_w=3882), False
    yield 'minimum_compact_stride', with_stride(full, 15528), True
    yield 'short_compact_stride', with_stride(full, 15527), False
    for h in (0, 1, 8191, 8192, 8193):
        yield f'boundary_height_{h}', resized(baseline, visible_h=h, max_h=max(h, 1)), 1 <= h <= 8192


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    packets = make_frame_packets(segments, profile)
    region = read_program_region(args.dat)
    results = {}
    with TemporaryDirectory() as tmp:
        disasm = build_decoder(args.rasc_src, tmp)
        for codec, (key, offset) in CODECS.items():
            text_length = struct.unpack_from('<I', region, offset + 0x60)[0]
            program = region[offset : offset + text_length]
            assert codec.encode() in program[8:64]
            mapping = check_program_mapping(segments, program, PROGRAM_BASE + offset)
            decode = program_decoder(disasm, program)
            cases = []
            for name, packet, expected in frame_cases(packets, key):
                result = run_validation(codec, packet, program, decode)
                assert result['accepted'] is expected, (codec, name, result)
                cases.append(
                    dict(case=name, geometry=geometry(packet), payload_hex=packet.hex(), result=result)
                )
                alternate = run_validation(codec, packet, program, decode, capability=(1 << 24))
                assert (alternate['accepted'], alternate['diagnostic']) == (
                    result['accepted'],
                    result['diagnostic'],
                )
            results[codec] = dict(mapping=mapping, capability_values_compared=[0, 1 << 24], cases=cases)
    print(json.dumps(results, indent=2))


if __name__ == '__main__':
    main()
