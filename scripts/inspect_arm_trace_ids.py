"""Look for a firmware-visible CoreSight enumeration path in the 2.13 ARM images.

Byte and instruction signatures are a bounded static survey, not a hardware probe.
Component fields and register offsets follow Arm CSAL coresight-tools/csscan.py.
"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
import struct

from inspect_video_readout import ROOT, FirmwareImage

SIGNATURES = {
    'LAR_unlock': 0xC5ACCE55,
    'CIDR_class_9': 0xB105900D,
    'CIDR_class_1': 0xB105100D,
    'DEVARCH_ELA_rev0': 0x47700A75,
    'DEVARCH_STM_rev0': 0x47700A63,
    'DEVARCH_ETM4_rev0': 0x47704A13,
    'DEVARCH_CTI_rev0': 0x47701A14,
}
ID_FIELDS = ({0xFE0, 0xFE4, 0xFE8, 0xFEC}, {0xFF0, 0xFF4, 0xFF8, 0xFFC})
WORDS = re.compile(
    rb'(?i)\b(?:coresight|etm|ela-500|ela-600|trace memory controller|trace port interface|trace funnel|system trace macrocell|embedded logic analy[sz]er|AXI[ _.-]?(?:trace|monitor)|RVALID|RLAST|ARVALID|AWVALID|BVALID|RREADY)\b'
)


def imm16(word):
    return (word >> 4 & 0xF000) | (word & 0xFFF)


def scan(data, base):
    values = set(SIGNATURES.values())
    raw_hits = {name: data.count(struct.pack('<I', value)) for name, value in SIGNATURES.items()}
    mov_hits = []
    loads = defaultdict(list)
    previous = 0
    offsets = set.union(*ID_FIELDS)
    for i, (word,) in enumerate(struct.iter_unpack('<I', data[: len(data) & ~3])):
        # Consecutive unconditional A32 MOVW/MOVT to the same register.
        if (
            (previous & 0xFFF00000) == 0xE3000000
            and (word & 0xFFF00000) == 0xE3400000
            and (word ^ previous) & 0xF000 == 0
        ):
            value = imm16(previous) | (imm16(word) << 16)
            if value in values:
                mov_hits.append([hex(base + 4 * i - 4), hex(value)])
        previous = word
        rn = (word >> 16) & 15
        offset = word & 0xFFF
        if word & 0xFFB00000 == 0xE5900000 and rn != 15 and offset in offsets:
            loads[rn].append((i, offset))
    clusters = []
    for rn, accesses in loads.items():
        for start, (index, offset) in enumerate(accesses):
            pcs = []
            fields = set()
            for at, field in accesses[start:]:
                if at >= index + 40:
                    break
                pcs.append(hex(base + 4 * at))
                fields.add(field)
                if any(group <= fields for group in ID_FIELDS):
                    clusters.append(dict(base_register=rn, pcs=pcs))
                    break
    return dict(
        size_bytes=len(data),
        raw_counts=raw_hits,
        adjacent_mov_pairs=mov_hits,
        terminology=[hex(base + m.start()) for m in WORDS.finditer(data)],
        candidate_same_base_id_reads=clusters,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads((ROOT / 'configs/gfx100s-2.13.json').read_text())
    image = FirmwareImage(args.dat, cfg)
    results = {}
    cluster_check = {}
    for region in cfg['regions']:
        base, data = image.extract(region)
        results[hex(base)] = scan(data, base)
        if base == 0x01F28000:
            op = struct.unpack_from('<2I', data, 0x02512884 - base)
            assert op[0] & 0xFFF0F000 == 0xE3003000 and op[1] & 0xFFF0F000 == 0xE3403000
            r3 = imm16(op[0]) | (imm16(op[1]) << 16)
            assert r3 == 0x032BD278
            cluster_check = dict(
                pc='0x02512884',
                r3=hex(r3),
                page_offset=hex(r3 & 4095),
                candidate_id_fields=[hex(r3 + i) for i in sorted(ID_FIELDS[0])],
            )
    setup = cfg['setup']
    start = setup['dat_offset']
    results[hex(setup['flash_aperture'])] = scan(
        image.data[start : start + setup['active_size']], setup['flash_aperture']
    )
    print(
        json.dumps(
            dict(
                scope='Full unpacked configured regions plus setup. Static signatures only; no physical identification registers were queried.',
                regions=results,
                stream1_candidate=cluster_check,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
