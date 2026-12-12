"""从 GFX100S 2.13 原厂 DAT 回放取景主窗口写入和两个按模式更新的裁窗。

单线程运行原始 ARM 指令。锁视为空操作，外设寄存器映射到内存，未建模传感器像素。
"""

import argparse
import csv
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments


PRIMARY = 0x0328ACB0
PENDING = 0x0328AC90
SOURCE = 0x02D92158
MODE = 0x033CF4E8
DIRTY = 0x02DA3E50
SCRATCH = 0x70000000
STOP = SCRATCH + 0xF000
COLUMNS = ('mode', 'descriptor', 'outer_xywh', 'primary_xywh', 'reg_fff6c044', 'reg_fff6c048',
           'CCDIF_fff6c024', 'PREC_fff6e01c', 'x_div', 'y_div', 'window_0328acd0_xywh', 'window_0328acd8_xywh')


def replay(segments):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for address, data in segments.items():
        cpu.mem_map(address, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        cpu.mem_write(address, data)
    # 主窗口提交用到的原厂可写镜像数据页，以及本次回放用到的运行时变量。
    for page in (0x017E0000, 0x01812000):
        cpu.mem_protect(page, 4096, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
    for address, size in ((0x019FA000, 4096), (0x02A5C000, 4096), (0x02DA3000, 4096),
                          (0x033CF000, 4096), (0x02D91000, 0x3000), (0x0328A000, 4096),
                          (0xFFF6C000, 0x3000), (0x0354C000, 4096), (SCRATCH, 0x10000)):
        cpu.mem_map(address, size, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)

    def put(address, fmt, *values):
        cpu.mem_write(address, struct.pack('<' + fmt, *values))

    def rect(address):
        x, width, y, height = struct.unpack('<4H', cpu.mem_read(address, 8))
        return x, y, width, height

    def run(entry, arg=0, end=STOP):
        cpu.reg_write(arm.UC_ARM_REG_R0, arg)
        cpu.reg_write(arm.UC_ARM_REG_SP, SCRATCH + 0xE000)
        cpu.reg_write(arm.UC_ARM_REG_LR, STOP)
        try:
            cpu.emu_start(entry, end, count=20000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'回放停在 {cpu.reg_read(arm.UC_ARM_REG_PC):#x}') from exc
        if cpu.reg_read(arm.UC_ARM_REG_PC) != end:
            raise RuntimeError(f'从 {entry:#x} 开始的回放未到达 {end:#x}')
        return cpu.reg_read(arm.UC_ARM_REG_R0)

    def return_from_lock(machine, pc, size, user):
        machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

    for address in (0x01328EE4, 0x01328F1C, 0x012B8F14, 0x012B8F60):
        cpu.hook_add(unicorn.UC_HOOK_CODE, return_from_lock, begin=address, end=address)

    outer = []
    writes = []

    def record_outer(machine, pc, size, user):
        outer.append(rect(PRIMARY))

    def record_write(machine, access, address, size, value, user):
        writes.append((address, size, value))

    cpu.hook_add(unicorn.UC_HOOK_CODE, record_outer, begin=0x02385700, end=0x02385700)
    cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, record_write, begin=0xFFF6C000, end=0xFFF6EFFF)

    def xywh(rectangle):
        return ','.join(str(field) for field in rectangle)

    # 0x88 与 0x82、0x7E 与 0x84 各自共享驱动预设。最后一行改变主描述符来验证字段顺序。
    for mode, control in ((0x82, False), (0x84, False), (0x88, False), (0x7E, False), (0x84, True)):
        outer.clear()
        writes.clear()
        put(MODE, 'B', mode)
        put(DIRTY, 'B', 8)
        put(PENDING, 'I', 0x400000)
        put(0x017E0DDC, 'II', 0xFFFF, 1)
        run(0x02566124, SOURCE)
        if control:
            put(SOURCE, '4I', 7, 11, 37, 91)  # 描述符的顺序是 x, y, height, width
        run(0x023873E0)
        primary = rect(PRIMARY)
        x, y, width, height = primary
        run(0x0238565C, end=0x0129D568)  # 原厂窗口已提交，此后转入诊断查询
        expected = [(0xFFF6C044, 4, (x << 16) | width), (0xFFF6C048, 4, (y << 16) | height)]
        if len(outer) != 1 or writes != expected:
            raise ValueError(f'{mode:#x} 的主窗口与实际寄存器写入不一致')
        regs_xy = [f'{value:#010x}' for _, _, value in writes]
        # 两个模块的配置例程单独复位请求句柄，各自跟踪实际写入。
        writes.clear()
        put(DIRTY, 'B', 4)
        put(0x0354CB09, 'B', 1)
        for handle in (0x017E0DDC, 0x01812330):
            put(handle, 'II', 0xFFFF, 1)
        run(0x024FBF90, mode)
        run(0x02379FBC)
        format_registers = [(address, value) for address, size, value in writes
                            if address in (0xFFF6C024, 0xFFF6E01C) and size == 4]
        if [address for address, _ in format_registers] != [0xFFF6C024, 0xFFF6E01C]:
            raise ValueError(f'{mode:#x} 没有按预期写入 CCDIF 和 PREC 的配置寄存器')
        # 分别置两个裁窗的更新位，重放原厂的宽高计算。诊断配置使用零初值。
        put(DIRTY, 'B', 0x30)
        run(0x023859FC)
        run(0x02385888)
        x_div, y_div = run(0x02398F98, mode), run(0x02399000, mode)
        yield (hex(mode), 'synthetic_xywh' if control else 'stock', xywh(outer[0]), xywh(primary),
               *regs_xy, *(hex(value) for _, value in format_registers), x_div, y_div,
               xywh(rect(0x0328ACD0)), xywh(rect(0x0328ACD8)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True, help='原厂 GFX100S 2.13 GXUP0004.DAT')
    args = parser.parse_args()
    try:
        rows = list(replay(read_segments(args.dat)))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')
    table = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    table.writerow(COLUMNS)
    table.writerows(rows)


if __name__ == '__main__':
    main()
