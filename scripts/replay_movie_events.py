"""用 GFX100S 2.13 原厂 DAT 回放普通 4K 录像事件中的像素地址、行距和跨度。

使用 Unicorn 2.1.4，设置池状态为 1，显式传入路由和逻辑模式。原指令生成各槽地址并构造
录像事件。回放模拟单线程及队列信封，不执行外设或读取像素。
"""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm_const as arm

from inspect_video_readout import PROFILE_OFFSET, PROFILE_SIZE, ROOT, STREAM_BASE, STREAM_HASH
from gfx_sd.image import FirmwareImage


SEGMENT_HASHES = {
    0x00040000: '584d41523762a1565f49b8852543dc81ec49dbbedc9078f3d3ce1e447fe36219',
    0x01021000: 'eb5372dfda41009b969ccf148f031b3976230a6a9d249d0ea3d0588e6feab157',
    STREAM_BASE: STREAM_HASH,
}
COLUMNS = ('mode', 'slot', 'original_A_before_adjust', 'input_A', 'input_B',
           'slot_primary', 'slot_secondary', 'payload_addr', 'pitch', 'span', 'rows', 'wrapper_event')


def read_segments_and_profile(path):
    config = json.loads((ROOT / 'configs/gfx100s-2.13.json').read_text(encoding='utf-8'))
    firmware = FirmwareImage(path, config)
    regions = {region['address']: region for region in config['regions']}
    segments = {}
    for address, expected in SEGMENT_HASHES.items():
        _, data = firmware.extract(regions[address])
        if sha256(data).hexdigest() != expected:
            raise ValueError(f'地址 {address:#x} 的解码段与 2.13 不符')
        segments[address] = bytes(data)
    return segments, firmware.data[PROFILE_OFFSET:PROFILE_OFFSET + PROFILE_SIZE]


def read_segments(path):
    return read_segments_and_profile(path)[0]


def replay(segments, mode, route, profile=None):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for address, data in segments.items():
        cpu.mem_map(address, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        cpu.mem_write(address, data)

    ram = 0x70000000
    for address, size in ((0x01B1D000, 0x2000), (0x02D78000, 0x1000), (0x02D7D000, 0x1000),
                          (0x02DA3000, 0x3000), (0x02FEC000, 0x1000), (0x033CF000, 0x1000),
                          (0x0343E000, 0x2000), (0x03440000, 0x2000),
                          (0x03505000, 0x1000), (0x0350F000, 0x2000), (0x03517000, 0x2000),
                          (ram, 0x50000)):
        cpu.mem_map(address, size, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)

    def put(address, fmt, value):
        cpu.mem_write(address, struct.pack('<' + fmt, value))

    if mode == 0xA1:
        if not profile:
            raise ValueError('EXZM 模式的坐标函数需要随包配置')
        cpu.mem_map(0x018C3000, 4096)
        cpu.mem_map(0x04E08000, len(profile))
        cpu.mem_write(0x04E08000, bytes(profile))
        put(0x018C3CF0, 'I', 0x04E08000)

    def get(address, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(address, struct.calcsize('<' + fmt)))

    def return_from_lock(machine, pc, size, user):
        machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

    # 单线程回放只将两个 RTOS 互斥操作视为空操作。
    for address in (0x01328EE4, 0x01328F1C):
        cpu.hook_add(unicorn.UC_HOOK_CODE, return_from_lock, begin=address, end=address)

    def run(entry, end, *args):
        for reg, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2), args):
            cpu.reg_write(reg, value)
        cpu.reg_write(arm.UC_ARM_REG_SP, ram + 0x4F000)
        cpu.reg_write(arm.UC_ARM_REG_LR, ram)
        try:
            cpu.emu_start(entry, end, count=200000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'回放停在 {cpu.reg_read(arm.UC_ARM_REG_PC):#x}') from exc
        if cpu.reg_read(arm.UC_ARM_REG_PC) != end:
            raise RuntimeError(f'从 {entry:#x} 开始的回放未到达 {end:#x}')

    # 将 P+0x19 经固件写入池选择字节，再生成原厂两组地址和每个槽的分配几何。
    put(ram + 0x9014, 'I', ram + 0xA000)
    put(ram + 0xA019, 'B', 1)
    cpu.reg_write(arm.UC_ARM_REG_R12, ram + 0x9000)
    cpu.reg_write(arm.UC_ARM_REG_R5, 0x035059B8)
    run(0x024D6358, 0x024D6364)
    put(0x02FECD64, 'B', route)
    run(0x0232C92C, ram, route)
    if get(0x035059C0, 'B') != (1,) or cpu.reg_read(arm.UC_ARM_REG_R0) != 1:
        raise ValueError('当前配置未选择待核验的 4K 路由及缓冲池')
    put(0x0350F9B8 + 0x3A8, 'B', mode)
    bank = ram + 0x1000
    run(0x0232CF20, ram, bank - 0x10)
    run(0x024D0564, ram, bank, mode)
    count, base = get(0x02DA5730, 'II')
    if (count, base) != (10, 0x03440E90):
        raise ValueError('4K 帧槽表的地址或数量不匹配')
    run(0x024D3ED4, 0x024D4328, mode)

    # 模拟 0x0B 登记消息已完成。回调单元取自接收任务的原厂消息表。
    callback_cell, = get(0x0275C1F0 + 11 * 4, 'I')
    if callback_cell != 0x02D7821C:
        raise ValueError('录像回调单元不匹配')
    put(callback_cell, 'I', 0x0232EB68)
    event, message, context = ram + 0x4000, ram + 0x10000, ram + 0x12000
    for index in range(count):
        entry = bank + 16 * index
        slot = base + 64 * index
        raw_a, = get(0x027445B8 + 8 * index, 'Q')
        addr_a, size_a = get(entry, 'QI')
        addr_b, size_b = get(entry + 0x200, 'QI')
        primary, = get(slot, 'Q')
        secondary, = get(slot + 0x18, 'Q')
        if (addr_a, primary, secondary) != (raw_a + 540800, addr_b, addr_a):
            raise ValueError(f'第 {index} 槽的地址来源不匹配')
        if (size_a, size_b) != (19242880, 10551296):
            raise ValueError(f'第 {index} 槽的容量不匹配')

        cpu.reg_write(arm.UC_ARM_REG_R11, ram + 0x30000)
        cpu.reg_write(arm.UC_ARM_REG_R5, index)
        cpu.reg_write(arm.UC_ARM_REG_R4, event)
        run(0x024D86F8, 0x024D8788)
        payload_address, = get(event + 8, 'Q')
        pitch, span = get(event + 0x18, 'II')
        expected_layout = (0, 0) if mode == 0xA1 else (8192, 18055168)
        if payload_address != addr_a or (pitch, span) != expected_layout:
            raise ValueError(f'第 {index} 槽的事件地址、行距或跨度不匹配')

        run(0x0239FB7C, 0x0232E370, 0x17, event)
        event_id = cpu.reg_read(arm.UC_ARM_REG_R0)
        pointer, = get(cpu.reg_read(arm.UC_ARM_REG_R1), 'I')
        if (event_id, pointer) != (0x126E, event):
            raise ValueError(f'第 {index} 槽转入录像消息时事件不匹配')
        # 在两个任务之间模拟 RTOS 信封，只转交回调实际给出的指针。
        put(message, 'H', event_id)
        put(message + 0x10, 'I', pointer)
        run(0x0232DF88, 0x022950B8, context, message, 0)
        address = cpu.reg_read(arm.UC_ARM_REG_R0) | (cpu.reg_read(arm.UC_ARM_REG_R1) << 32)
        if address != payload_address:
            raise ValueError(f'录像接收端读出的第 {index} 槽地址不匹配')
        addresses = (raw_a, addr_a, addr_b, primary, secondary, address)
        rows = span // pitch if pitch else None
        yield (hex(mode), index, *(f'{a:#011x}' for a in addresses), pitch, span, rows, hex(event_id))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True, help='原厂 GFX100S 2.13 GXUP0004.DAT')
    parser.add_argument('--mode', type=lambda s: int(s, 0), choices=(0x5B, 0x5C, 0x5D, 0x5E, 0xA1), default=0x5E,
                        help='普通 4K 采集模式（默认 0x5E），或 0xA1 作为同池对照')
    parser.add_argument('--route', type=int, choices=range(3, 9), default=3, help='录像器路由（默认 3）')
    args = parser.parse_args()
    try:
        segments, profile = read_segments_and_profile(args.dat)
        rows = list(replay(segments, args.mode, args.route, profile))
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')
    table = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    table.writerow(COLUMNS)
    table.writerows(rows)


if __name__ == '__main__':
    main()
