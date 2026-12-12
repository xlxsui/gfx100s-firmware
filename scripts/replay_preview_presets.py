"""回放 GFX100S 2.13 取景及 EXZM 的驱动预设，比较提交前的 255 条配置命令。"""

import argparse
import csv
from hashlib import sha256
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm_const as arm

from inspect_video_readout import STREAM_BASE, read_tables


STOP = 0x71000000
QUEUE = 0x034EF378
STAGED = 0x02FEDED0
CONTROLS = (0x8C, 0x8E, 0x90, 0x92, 0x94, 0x96, 0x98)
COLUMNS = ('mode', 'tg', 'diagnostic_name', 'preset_va', 'middle_wh', 'work_wh',
           'rewrite_gate', 'selected_height', 'preset_height', 'queue_count', 'key_08_frame',
           'key_09_frame', 'key_08_09_le', 'queue_sha256', 'raw_differences_vs_82', 'queued_differences_vs_82')


def replay(image, mode):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    cpu.mem_map(STREAM_BASE, (len(image) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
    cpu.mem_write(STREAM_BASE, bytes(image))
    for address, size in ((0x0129D000, 4096), (0x02AB1000, 4096), (0x02FED000, 8192),
                          (0x0337A000, 4096), (0x034EF000, 8192), (0x70000000, 65536), (STOP, 4096)):
        cpu.mem_map(address, size)

    config_keys = {0x0129D5C4: 0x793B, 0x0129D5E8: 0x15DAE}

    def return_zero(machine, pc, size, user):
        if pc in config_keys and machine.reg_read(arm.UC_ARM_REG_R0) != config_keys[pc]:
            raise ValueError(f'{pc:#x} 查询了预期以外的配置键')
        machine.reg_write(arm.UC_ARM_REG_R0, 0)
        machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

    # 零初始化的 RAM，两项配置取零；略过外设单次操作及等待。
    for address in (*config_keys, 0x023936B0, 0x02393B14):
        cpu.hook_add(unicorn.UC_HOOK_CODE, return_zero, begin=address, end=address)

    def call(entry, end=STOP, args=None):
        for reg, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2),
                              (mode,) if args is None else args):
            cpu.reg_write(reg, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, 0x7000FFF0)
        cpu.reg_write(arm.UC_ARM_REG_LR, STOP)
        try:
            cpu.emu_start(entry, end, count=100000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'回放停在 {cpu.reg_read(arm.UC_ARM_REG_PC):#x}') from exc
        if cpu.reg_read(arm.UC_ARM_REG_PC) != end:
            raise RuntimeError(f'从 {entry:#x} 开始的回放未到达 {end:#x}')
        return cpu.reg_read(arm.UC_ARM_REG_R0)

    tg = call(0x025097A0)
    word_offset = call(0x025097C0)
    gate = call(0x02509FEC)
    preset = 0x028DFC4C + 4 * word_offset
    raw = list(struct.iter_unpack('<II', cpu.mem_read(preset, 255 * 8)))
    label, = struct.unpack('<I', cpu.mem_read(0x0283FD18 + 4 * (word_offset // 510), 4))
    name = bytes(cpu.mem_read(label, 64)).split(b'\0', 1)[0].decode('ascii').strip()
    # 原厂在 0x024FCD98 写回所选预设的 +0x14；每个模式使用独立的镜像副本。
    cpu.mem_protect((preset + 0x14) & ~4095, 4096, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
    selected_height = None
    if mode in CONTROLS:
        # 重放 EXZM 配置中的高度传递。窗口纵向起点选 0。
        call(0x0239B6A0, args=(mode, 0, 0x70000000))
        selected_height, = struct.unpack('<I', cpu.mem_read(0x70000000, 4))
        cpu.mem_write(0x70000010, struct.pack('<II', 0, selected_height))
        call(0x02508EF0, args=(0x70000010,))
    call(0x024FCCD8)
    staged = list(struct.iter_unpack('<II', cpu.mem_read(STAGED, 255 * 8)))
    call(0x024FED4C, 0x024FC10C)  # 停在批量提交入口，读取真正要发出的命令
    count, = struct.unpack('<H', cpu.mem_read(QUEUE, 2))
    if count != len(staged):
        raise ValueError(f'{mode:#x} 命令数为 {count}')
    frames = [bytes(cpu.mem_read(QUEUE + 2 + i * 8, 4)) for i in range(count)]
    if frames != [struct.pack('>BHB', 0x81, key, value) for key, value in staged]:
        raise ValueError(f'{mode:#x} 驱动预设与队列编码不匹配')
    keys = [key for key, _ in staged]
    if len(set(keys)) != count or keys != [key for key, _ in raw]:
        raise ValueError(f'{mode:#x} 预设与队列的键不一致')
    geometry_id = cpu.mem_read(0x028DE98D + 12 * mode, 1)[0]
    geometry = 0x0275B60C + 58 * geometry_id

    def dimensions(offset):
        w, h = struct.unpack('<HH', cpu.mem_read(geometry + offset, 4))
        return f'{w}x{h}'

    lo, hi = frames[keys.index(8)], frames[keys.index(9)]
    queued_height = lo[-1] | (hi[-1] << 8)
    raw_values = dict(raw)
    preset_height = raw_values[8] | (raw_values[9] << 8)
    if selected_height is not None and (gate != 1 or queued_height != selected_height or not selected_height):
        raise ValueError(f'{mode:#x} 选定的窗口高度与排队的配置不符')
    fields = (hex(mode), tg, name, hex(preset), dimensions(24), dimensions(32), gate,
              selected_height, preset_height, count, lo.hex(' '), hi.hex(' '), queued_height, sha256(b''.join(frames)).hexdigest())
    return fields, raw, frames


def compare(image):
    baseline_fields, raw82, frames82 = replay(image, 0x82)
    yield (*baseline_fields, 0, 0)
    for mode in (0x84, 0x88, 0x7E, 0xA1, *CONTROLS):
        fields, raw, frames = replay(image, mode)
        if [key for key, _ in raw] != [key for key, _ in raw82]:
            raise ValueError(f'{mode:#x} 与 0x82 的预设使用了不同的键或顺序')
        yield (*fields, sum(a != b for a, b in zip(raw82, raw)), sum(a != b for a, b in zip(frames82, frames)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True, help='原厂 GFX100S 2.13 GXUP0004.DAT')
    args = parser.parse_args()
    try:
        image, _ = read_tables(args.dat)
        rows = list(compare(image))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')
    table = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    table.writerow(COLUMNS)
    table.writerows(rows)


if __name__ == '__main__':
    main()
