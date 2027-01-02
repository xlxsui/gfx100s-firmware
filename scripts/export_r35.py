"""维护者从经实测的 HYB2 参考对提取公开差分，使用原厂文件重建一次进行比对。"""
import argparse
from build_r35 import (ROOT, ASSETS, FirmwareImage, SdLoader, transform, build)
from pathlib import Path
from hashlib import sha256
import json
import lzma


def export(dat, reference):
    """移除原厂引导区，提取独立附加段，生成输出对照摘要。"""
    config = json.loads((ROOT / 'configs/gfx100s-2.13.json').read_text('utf8'))
    firmware = FirmwareImage(dat, config)
    pair = {name: (reference / name).read_bytes() for name in ('FFINIT.BIN', 'FFBOOT.BIN')}
    payload = pair['FFBOOT.BIN']
    loader = SdLoader(ROOT, config)
    length = len(loader.build(firmware.data, payload))
    delta = transform(payload, firmware)
    (ASSETS / 'hyb2.xz').write_bytes(lzma.compress(delta))
    (ASSETS / 'stage.datx').write_bytes(pair['FFINIT.BIN'][length:])
    hashes = {name: sha256(data).hexdigest() for name, data in pair.items()}
    (ASSETS / 'release.json').write_text(json.dumps(hashes, indent=2) + '\n', encoding='utf8')
    build(dat, ROOT / '.build/r35-check')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dat', type=Path)
    parser.add_argument('reference', type=Path)
    args = parser.parse_args()
    export(args.dat, args.reference)
