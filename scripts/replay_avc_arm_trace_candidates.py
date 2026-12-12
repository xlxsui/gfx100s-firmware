"""Resolve two ARM trace candidates to their actual peripheral and address space.

Runs the original camera ARM code on controlled selectors and peripheral values.
The DMAIN labels and the embedded AXI diagnostics do not observe YC bus traffic.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from unicorn import arm_const as arm

from inspect_video_readout import ROOT, FirmwareImage
from replay_recorder_slots import slot_cpu

STREAM2 = 0x03BF3000
SHARED = 0x70000000
STOP = SHARED + 0x1000
SELECTED = 0x04667CB8


def u32(cpu, address):
    return struct.unpack('<I', cpu.mem_read(address, 4))[0]


def put(cpu, address, value):
    cpu.mem_write(address, struct.pack('<I', value))


def cstring(cpu, address):
    return bytes(cpu.mem_read(address, 320)).split(b'\x00', 1)[0].decode('ascii')


def invoke(cpu, start, stop=STOP):
    cpu.reg_write(arm.UC_ARM_REG_SP, SHARED + 0xF00)
    cpu.reg_write(arm.UC_ARM_REG_LR, STOP)
    cpu.emu_start(start, stop, count=10000)
    assert cpu.reg_read(arm.UC_ARM_REG_PC) == stop


def finish(cpu):
    cpu.reg_write(arm.UC_ARM_REG_PC, cpu.reg_read(arm.UC_ARM_REG_LR))


def selected_wireless_images(cpu):
    choice = 0
    logs = []

    def emulate(cpu, pc, size, user):
        if pc == 0x043C6A58:
            cpu.reg_write(arm.UC_ARM_REG_R0, choice)
        else:
            logs.append(cstring(cpu, cpu.reg_read(arm.UC_ARM_REG_R0)))
        finish(cpu)

    cpu.mem_protect(SELECTED & ~4095, 4096, unicorn.UC_PROT_ALL)
    for routine in [0x043C6A58, 0x044E4E98]:
        cpu.hook_add(unicorn.UC_HOOK_CODE, emulate, begin=routine, end=routine)
    cases = []
    for arg, choice, expected in [(1, 0, 0x04523CAC), (0, 1, 0x0457EA7C), (0, 2, 0x045E2510)]:
        logs.clear()
        cpu.reg_write(arm.UC_ARM_REG_R0, arg)
        invoke(cpu, 0x043CE938)
        base, size = struct.unpack('<II', cpu.mem_read(SELECTED, 8))
        assert base == expected
        data = bytes(cpu.mem_read(base, size))
        relative = []
        for msg in (b'AXI slave error\0', b'AXI timeout\0', b'AXI decode error\0'):
            offset = data.index(msg)
            relative.append(data.index(struct.pack('<I', offset)))
        assert relative == [relative[0], relative[0] + 4, relative[0] + 8]
        debug_reg = data.index(struct.pack('<I', 0xE000EDFC))
        fw_id = data.index(b'43430a1-roml/sdio-')
        cases.append(
            dict(
                loader=hex(0x043CE938),
                selected_image=hex(base),
                image_size=hex(size),
                selector_logs=list(logs),
                chip_interface=data[fw_id : fw_id + 17].decode(),
                local_error_label_pointer_table=hex(relative[0]),
                e000edfc_inside_selected_image=hex(debug_reg),
            )
        )
    return cases


def dma_main(cpu):
    state = 0x01874000
    io = 0xFFF79000
    desc = SHARED + 0x100
    cpu.mem_map(state, 4096)
    cpu.mem_map(io, 4096)
    events = []
    labels = []

    def record(cpu, access, address, size, value, user):
        if access == unicorn.UC_MEM_READ:
            events.append(('read', hex(address), hex(u32(cpu, address))))
        else:
            events.append(('write', hex(address), hex(value)))

    def named(cpu, pc, size, user):
        labels.append(cstring(cpu, cpu.reg_read(arm.UC_ARM_REG_R0)))
        finish(cpu)

    # Use real MMIO wrappers but stub the unrelated RTOS primitives.
    def primitive(cpu, pc, size, user):
        cpu.reg_write(arm.UC_ARM_REG_R0, 0)
        finish(cpu)

    for routine in (0x012B8F14, 0x012B8F60, 0x012B6834, 0x012B6884, 0x011E95C4, 0x011E8CA8, 0x011F7820):
        cpu.hook_add(unicorn.UC_HOOK_CODE, primitive, begin=routine, end=routine)
    cpu.hook_add(unicorn.UC_HOOK_CODE, named, begin=0x57618, end=0x57618)
    cpu.hook_add(unicorn.UC_HOOK_MEM_READ | unicorn.UC_HOOK_MEM_WRITE, record, begin=io, end=io + 0x40)
    put(cpu, state + 0x28C, desc)
    put(cpu, state + 0x2B4, 0x2B69C000)
    put(cpu, desc, 0)
    put(cpu, desc + 4, 0x100)
    put(cpu, desc + 8, 2)
    put(cpu, desc + 12, 0x80)
    put(cpu, state + 0x278, 1)  # second chunk of this independent transfer
    invoke(cpu, 0x011E8F00)
    assert events == [
        ('write', hex(io + 8), '0x2b69c080'),
        ('write', hex(io + 12), '0x80'),
        ('write', hex(io + 4), '0x1'),
    ]
    put(cpu, io + 0x28, 1)
    invoke(cpu, 0x011E9008)
    assert events[-2:] == [('read', hex(io + 0x28), '0x1'), ('write', hex(io + 0x28), '0x1')]
    assert u32(cpu, state + 0x278) == 2
    invoke(cpu, 0x0129E2EC, 0x0129E308)
    assert labels == ['DMAIN_S', 'DMAIN_E']
    return dict(
        named_labels=labels,
        clock_logger=hex(0x57618),
        wait_entry=hex(0x011E93EC),
        irq_routine=hex(0x011E9008),
        observed_mmio=events,
        completed_chunks=u32(cpu, state + 0x278),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    args = parser.parse_args()
    cfg = json.loads((ROOT / 'configs/gfx100s-2.13.json').read_text())
    image = FirmwareImage(args.dat, cfg)
    bases = {0x00040000, 0x01021000, STREAM2}
    segments = dict(image.extract(region) for region in cfg['regions'] if region['address'] in bases)
    assert segments.keys() == bases
    cpu = slot_cpu({address: bytes(data) for address, data in segments.items()})
    cpu.mem_map(SHARED, 0x2000)
    output = dict(
        scope='Native ARM code; RTOS and device state are controlled, no bus capture.',
        encoder_bus_transactions_observed=0,
        secondary_images=selected_wireless_images(cpu),
        other_dma=dma_main(cpu),
    )
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
