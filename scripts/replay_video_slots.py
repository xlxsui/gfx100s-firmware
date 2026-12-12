"""用原始 ARM 指令核验 GFX100S 2.13 的帧槽分配和事件行距（Unicorn 2.1.4）。

假设单线程、一个有效帧槽和给定的缓冲池状态。将两个 RTOS 互斥操作视为空操作。
固件负责计算并写入几何字段。回放终点位于硬件提交之前，未生成像素。
"""
import argparse
from pathlib import Path
import struct

import unicorn
from unicorn import arm_const as arm

from inspect_video_readout import STREAM_BASE, read_tables


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path, help='原厂 GFX100S 2.13 GXUP0004.DAT')
    data, _ = read_tables(parser.parse_args().dat)
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    ram = 0x70000000
    cpu.mem_map(STREAM_BASE, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
    cpu.mem_write(STREAM_BASE, bytes(data))
    for page, size in ((0x01328000, 0x1000), (0x02D7D000, 0x1000), (0x02DA3000, 0x1000),
                       (0x02DA5000, 0x1000), (0x0337A000, 0x1000), (0x03440000, 0x2000),
                       (0x03505000, 0x1000), (0x0350F000, 0x2000), (0x03517000, 0x2000),
                       (ram, 0x10000)):
        cpu.mem_map(page, size)

    def put(addr, fmt, *values):
        cpu.mem_write(addr, struct.pack('<' + fmt, *values))

    def get(addr, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(addr, struct.calcsize('<' + fmt)))

    def unlock_or_lock(machine, pc, size, user):
        machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

    for addr in (0x01328EE4, 0x01328F1C):
        cpu.hook_add(unicorn.UC_HOOK_CODE, unlock_or_lock, begin=addr, end=addr)

    def run(start, end):
        try:
            cpu.emu_start(start, end, count=20000)
        except unicorn.UcError as error:
            raise RuntimeError(f'Stopped at {cpu.reg_read(arm.UC_ARM_REG_PC):#x}') from error
        if cpu.reg_read(arm.UC_ARM_REG_PC) != end:
            raise RuntimeError(f'Instruction limit while waiting for {end:#x}')

    print('mode\tstate_byte\tsecondary_address_present\tgeometry_h_field\tgeometry_w_field\tallocated_h\trow_slots\tevent_stride_bytes\tevent_span_bytes')
    for mode in (0x5B, 0x5C, 0x5D, 0x5E, 0xA1):
        for flag, alternate, header, slot, expected_rows in (
            (0, False, 0x02D7DAAC, 0x0337A0E8, 986),
            (1, False, 0x02DA5730, 0x03440E90, 334),
            (1, True, 0x02DA5730, 0x03440E90, 2204),
        ):
            cpu.mem_write(ram, bytes(0x10000))
            cpu.mem_write(slot, bytes(64))
            put(0x035059C0, 'B', flag)
            put(header, 'II', 1, slot)  # 每次只初始化一个帧槽
            put(slot, 'Q', 0x1200000010)
            put(slot + 0x18, 'Q', 0x2300000020 if alternate else 0)
            put(0x0350F9B8 + 0x3A8, 'B', mode)
            cpu.reg_write(arm.UC_ARM_REG_R0, mode)
            cpu.reg_write(arm.UC_ARM_REG_SP, ram + 0xF000)
            cpu.reg_write(arm.UC_ARM_REG_LR, ram)
            # Stop after the broadcast returns, before hardware submission.
            run(0x024D3ED4, 0x024D4328)
            offset = 0x18 if alternate else 0
            active_h, active_w, height, row_slots = get(slot + offset + 8, '4I')
            if mode == 0xA1:
                # Only the allocation experiment is meaningful for this input.
                expected = (0, 0) if flag else (986, 11776)
                if (height, row_slots) != expected:
                    raise ValueError('Unexpected EXZM geometry')
                print(hex(mode), flag, int(alternate), active_h, active_w, height, row_slots, '', '', sep='\t')
                continue
            fp = ram + 0x9000
            cpu.reg_write(arm.UC_ARM_REG_R5, 0)  # event writer reads slot zero
            cpu.reg_write(arm.UC_ARM_REG_R11, fp)
            cpu.reg_write(arm.UC_ARM_REG_R4, ram)
            cpu.reg_write(arm.UC_ARM_REG_SP, fp - 0x200)
            run(0x024D86F8, 0x024D8788)
            stride, span = get(ram + 0x18, 'II')
            expected_address = 0x2300000020 if alternate else 0x1200000010
            if get(ram + 8, 'Q')[0] != expected_address or (height, row_slots) != (expected_rows, 4096):
                raise ValueError('Unexpected stock slot result')
            if (stride, span) != (2 * row_slots, 2 * row_slots * height):
                raise ValueError('Slot and event geometry differ')
            print(hex(mode), flag, int(alternate), active_h, active_w, height, row_slots, stride, span, sep='\t')


if __name__ == '__main__':
    main()
