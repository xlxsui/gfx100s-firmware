"""从 P10 拍摄版 RAM 输入重做 S6C4 录像对焦改动，逐字节核对开发参考。"""
import argparse
from pathlib import Path
import struct
import build_gxo as b
import movie_focus
import movie_sweep


def apply(ram):
    """复用 S6C3 选窗，在其入口接入 C4 小偏差漂移抑制。"""
    movie_focus.apply(ram)
    movie_sweep.apply_s6c3(ram)
    addr, site = 0xedfa00, 0xedd800
    (b.OUT / 'drift.ld').write_text(
        'ENTRY(select_action) SECTIONS { . = 0xedfa00; .text : { *(.entry) *(.text*) '
        '*(.rodata*) *(.data*) } /DISCARD/ : { *(.ARM.exidx*) *(.comment*) } }')
    b.tool(*b.FLAGS, Path(__file__).with_name('afc_drift.c'), '-Wl,-T,drift.ld', '-o', 'drift.elf')
    b.tool('llvm-objcopy', '-O', 'binary', 'drift.elf', 'drift.bin')
    code = (b.OUT / 'drift.bin').read_bytes()
    if len(code) > 0xedff80 - addr or any(ram[addr:0xedff84]):
        raise ValueError('C4 区域不足或已占用')
    if ram[site:site+8] != struct.pack('<II', 0xe92d4ff8, 0xe28db020):
        raise ValueError('S6C3 入口不匹配')
    ram[addr:addr+len(code)] = code
    ram[site:site+4] = movie_sweep.programs()[0](site, 'b #0xedfa00')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('p10', type=Path)
    parser.add_argument('reference', type=Path)
    args = parser.parse_args()
    image = bytearray(args.p10.read_bytes())
    apply(image)
    if image != args.reference.read_bytes():
        raise SystemExit('S6C4 mismatch')
    print('S6C4 OK', len(image))
