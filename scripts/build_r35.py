"""GFX100S R35 本地构建。用原厂 2.13 的装载器和应用字恢复 HYB2 差分。"""
import argparse
from hashlib import sha256
import json
import lzma
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from gfx_sd.image import FirmwareImage
from gfx_sd.loader import SdLoader

HEADER = 0x40000
ASSETS = ROOT / 'assets/r35'
DAT_START = 0x20274


def transform(payload, firmware):
    """对称变换。启动区取 DAT 原文，每个改写记录用原厂同址指令还原旧值与新值。"""
    boot = bytearray(payload)
    original = firmware.data[DAT_START:DAT_START + HEADER]
    boot[:HEADER] = (int.from_bytes(boot[:HEADER], 'little') ^
                     int.from_bytes(original, 'little')).to_bytes(HEADER, 'little')
    ram = firmware.ram()
    magic, size, _, start, count = struct.unpack_from('<5I', boot, HEADER)
    if magic != 0x32425948 or size != len(boot) - HEADER or start + 12 * count > size:
        raise ValueError('HYB2 记录范围异常')
    for offset in range(HEADER + start, HEADER + start + count * 12, 12):
        address, old, new = struct.unpack_from('<3I', boot, offset)
        word, = struct.unpack_from('<I', ram, address)
        struct.pack_into('<2I', boot, offset + 4, old ^ word, new ^ word)
    return boot


def build(dat, output):
    """还原相机端加载记录，重新生成 DDR 初始化、快读入口与 HYB2 跳转。"""
    config = json.loads((ROOT / 'configs/gfx100s-2.13.json').read_text('utf8'))
    firmware = FirmwareImage(dat, config)
    boot = transform(lzma.decompress((ASSETS / 'hyb2.xz').read_bytes()), firmware)
    loader = SdLoader(ROOT, config)
    init = loader.fast(loader.build(firmware.data, boot))
    stub = (ASSETS / 'stage.datx').read_bytes()
    struct.pack_into('<I', init, 0x4318, loader.branch(0x4318, len(init)))
    init.extend(stub)
    files = {'FFINIT.BIN': init, 'FFBOOT.BIN': boot}
    expected = json.loads((ASSETS / 'release.json').read_text('utf8'))
    for name, buf in files.items():
        if sha256(buf).hexdigest() != expected[name]:
            raise ValueError(f'{name} 与 R35 测试版本不一致')
    output.mkdir(parents=True, exist_ok=True)
    for name, buf in files.items():
        (output / name).write_bytes(buf)
        print(f'{name}  {len(buf):,} bytes')
    print(f'GFX100S R35  {output.resolve()}')


def main():
    """默认从 inputs 读取原厂文件，构建到单独的 sd/r35 目录。"""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, default=ROOT / 'inputs/GXUP0004.DAT')
    cli.add_argument('--output', type=Path, default=ROOT / 'sd/r35')
    args = cli.parse_args()
    try:
        build(args.dat, args.output)
    except (OSError, ValueError, lzma.LZMAError, struct.error) as error:
        cli.error(str(error))


if __name__ == '__main__':
    main()
