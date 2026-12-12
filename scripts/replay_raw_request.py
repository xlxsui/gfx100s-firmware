"""从 GFX100S 2.13 原厂 DAT 回放原始帧采集请求及其完成回调登记。

运行请求生成器，并将其消息体交给原厂 IMGDC 分派和 DMA 描述符生成代码。
显式提供异步任务的运行状态，跳过外设等待，对照组仅在模拟配置中更改选择器。
"""

import argparse
import csv
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments_and_profile


CONFIG = 0x04E08000
RAM = 0x70000000
COLUMNS = ('config', 'key_ac', 'operation', 'message', 'request_bytes', 'mode', 'capture_address',
           'width_words', 'outer_rows', 'pitch_bytes', 'span_bytes', 'work_width', 'work_height',
           'request_flag', 'dma_submission', 'dma_callback', 'request_callback', 'caller_callback')


def replay(segments, profile):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for address, data in segments.items():
        cpu.mem_map(address, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        cpu.mem_write(address, data)
    for address, size in ((0x018C3000, 4096), (0x019F9000, 8192), (CONFIG, len(profile)),
                          (CONFIG + 0x720000, 0x3000), (0x02C46000, 4096), (0x02DA1000, 4096), (0x033CF000, 4096),
                          (0x0343E000, 8192), (0x03444000, 4096), (0x0337A000, 4096),
                          (0x034E9000, 4096), (RAM, 0x20000)):
        cpu.mem_map(address, size)
    cpu.mem_write(CONFIG, bytes(profile))
    cpu.mem_write(0x018C3CF0, struct.pack('<I', CONFIG))

    def get(address, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(address, struct.calcsize('<' + fmt)))

    def run(entry, end):
        try:
            cpu.emu_start(entry, end, count=10000000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'回放停在 {cpu.reg_read(arm.UC_ARM_REG_PC):#x}') from exc
        if cpu.reg_read(arm.UC_ARM_REG_PC) != end:
            raise RuntimeError(f'{entry:#x} 开始的回放未到 {end:#x}')

    for label, key in (('packaged', profile[0xAC]), ('selector_2', 2), ('selector_10', 10)):
        cpu.mem_write(CONFIG + 0xAC, bytes([key]))
        for operation in (0x83, 0x8A, 0x8B):
            cpu.reg_write(arm.UC_ARM_REG_R0, operation)
            cpu.reg_write(arm.UC_ARM_REG_SP, RAM + 0x18000)
            cpu.reg_write(arm.UC_ARM_REG_LR, RAM + 0x1F000)
            run(0x0220823C, 0x024B8BF0)
            message = cpu.reg_read(arm.UC_ARM_REG_R0)
            packet = cpu.reg_read(arm.UC_ARM_REG_R1)
            size = cpu.reg_read(arm.UC_ARM_REG_R2)
            flag, _, mode = get(packet, '3B')
            address, = get(packet + 0x10, 'I')
            upper, lower, left, right, pitch, span = get(packet + 0x14, '4H2I')
            callback, = get(packet + 0x34, 'I')
            caller, = get(0x02DA16B0, 'I')
            if (message, size, callback, caller) != (0x15C8, 0x38, 0x023A2814, 0x02206A08):
                raise ValueError(f'{mode:#x} 的采集请求或回调登记不匹配')
            if address != 0x80000000 or span != pitch * (upper + lower):
                raise ValueError(f'{mode:#x} 的采集地址、跨度或行距不匹配')
            geometry_row, = get(0x028DE98D + mode * 12, 'B')
            work_w, work_h = get(0x0275B60C + geometry_row * 58 + 0x20, '2H')
            # 转交真实的 56 字节消息体，假设 IMGDC 主状态 4、子状态 0。
            mailbox = 0x034E9A00
            cpu.mem_write(mailbox, struct.pack('<H', message))
            cpu.mem_write(mailbox + 0x10, bytes(cpu.mem_read(packet, size)))
            cpu.reg_write(arm.UC_ARM_REG_R0, 0x028DF7FC)
            cpu.reg_write(arm.UC_ARM_REG_R1, 4)
            cpu.reg_write(arm.UC_ARM_REG_R2, message)
            cpu.reg_write(arm.UC_ARM_REG_SP, RAM + 0x18000)
            run(0x024B8B44, 0x024DB7B8)
            if get(0x0337A1EE, 'B')[0] != mode or get(0x0337A1FC, 'I')[0] != address:
                raise ValueError('IMGDC 收到的模式或地址与原请求不一致')
            # 在驱动设置和异步等待之后单独回放分支。采用随包 DC/C6 均为零的配置。
            dc, c6 = get(0x0337A220, '2B')
            if dc or c6:
                raise ValueError('该对照需要 2.13 随包的窗口配置')
            end = 0x0235EAD4 if flag == 1 else 0x024DC27C
            cpu.reg_write(arm.UC_ARM_REG_R11, RAM + 0x17000)
            cpu.reg_write(arm.UC_ARM_REG_SP, RAM + 0x16000)
            run(0x024DBC30, end)
            dma_callback = None
            if end == 0x0235EAD4:
                desc = cpu.reg_read(arm.UC_ARM_REG_R2)
                base1, base2, x, y, height, width, stride = get(desc, '2Q5I')
                dma_callback = hex(cpu.reg_read(arm.UC_ARM_REG_R3))
                if (base1, base2, x, y, height, width, stride) != (
                        address, address, 0, 0, upper + lower, left + right, pitch):
                    raise ValueError('DMA 提交描述符与原始请求不匹配')
            yield (label, hex(key), hex(operation), hex(message), size, hex(mode), hex(address),
                   left + right, upper + lower, pitch, span, work_w, work_h, flag, int(dma_callback is not None),
                   dma_callback, hex(callback), hex(caller))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    args = parser.parse_args()
    try:
        segments, profile = read_segments_and_profile(args.dat)
        rows = list(replay(segments, profile))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')
    table = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    table.writerow(COLUMNS)
    table.writerows(rows)


if __name__ == '__main__':
    main()
