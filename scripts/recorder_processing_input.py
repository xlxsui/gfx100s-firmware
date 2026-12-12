"""Recompute the phase-0x0B input in GFX100S 2.13 from an actual emitted recorder descriptor.

The caller supplies the complete 48-byte input and geometry used by the front
end. Non-overlapping output storage and a ready call context are model inputs.
Stops before 0x021D3E90. No image memory is mapped or read on these CPU paths.
"""

import struct

import unicorn
from unicorn import arm_const as arm


def processing_input(segments, source, geometry_bytes, mode_class):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for base, size in ((0x00040000, 0x20000), (0x01000000, 0x02A00000), (0x70000000, 0x40000)):
        cpu.mem_map(base, size)
    for base, data in segments.items():
        cpu.mem_write(base, data)
    origin = 0x70000000
    desc_in, desc_out, geom, context, stack = (origin + i for i in (0x1000, 0x1100, 0x2000, 0x7000, 0x38000))

    def put(addr, fmt, *values):
        cpu.mem_write(addr, struct.pack('<' + fmt, *values))

    def descriptor(addr):
        (address,) = struct.unpack('<Q', cpu.mem_read(addr + 8, 8))
        span, pitch, row_bytes, rows = struct.unpack('<4I', cpu.mem_read(addr + 0x18, 16))
        return dict(address=hex(address), span=span, pitch=pitch, row_bytes=row_bytes, rows=rows)

    cpu.mem_write(desc_in, source)
    cpu.mem_write(desc_out, source)
    put(desc_out + 8, 'Q', 0x74000000)
    put(context + 0xE8C, 'I', mode_class)
    put(stack, '3I', origin + 0x25000, 0, 1)
    for reg, value in (
        (arm.UC_ARM_REG_R0, context),
        (arm.UC_ARM_REG_R1, desc_in),
        (arm.UC_ARM_REG_R2, desc_out),
        (arm.UC_ARM_REG_R3, 0),
        (arm.UC_ARM_REG_LR, origin + 0x3F000),
        (arm.UC_ARM_REG_SP, stack),
    ):
        cpu.reg_write(reg, value)
    if mode_class == 0:
        cpu.mem_write(geom, geometry_bytes)

        def private_record(machine, pc, size, user):
            assert machine.reg_read(arm.UC_ARM_REG_R0) == 0
            machine.reg_write(arm.UC_ARM_REG_R0, geom)
            machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

        cpu.hook_add(unicorn.UC_HOOK_CODE, private_record, begin=0x02295D1C, end=0x02295D1C)
    else:
        assert mode_class == 4 and bytes(cpu.mem_read(0x02736AA8, 0x120)) == geometry_bytes

    def skip_trace(machine, pc, size, user):
        machine.reg_write(arm.UC_ARM_REG_PC, machine.reg_read(arm.UC_ARM_REG_LR))

    cpu.hook_add(unicorn.UC_HOOK_CODE, skip_trace, begin=0x023221C8, end=0x023221C8)
    try:
        cpu.emu_start(0x0229BE90, 0x021D3E90, count=80000)
    except unicorn.UcError as e:
        raise RuntimeError(f"processing input: pc={cpu.reg_read(arm.UC_ARM_REG_PC):#x}") from e
    assert cpu.reg_read(arm.UC_ARM_REG_PC) == 0x021D3E90, hex(cpu.reg_read(arm.UC_ARM_REG_PC))
    before, after = descriptor(desc_in), descriptor(0x02A1D248)
    assert before['address'] == after['address']
    assert after['span'] == after['pitch'] * after['rows']
    return dict(source_from_recorder=before, recc_input=after, stopped_before='0x021d3e90')
