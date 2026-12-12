"""Compare an early and a terminal CCDIF completion using a GFX100S 2.13 RAW request.

The caller, mailbox decode, descriptor construction, CCDIF address stores, interrupt
handler, and driver state transitions execute original ARM instructions. The scheduler,
clock, interrupt ordering, valid device handle, reset acknowledgement and channel-stop
I/O are modeled. The probe does not map the sensor image or emulate DMA pixel writes.
"""

import argparse
import json
from pathlib import Path
import struct

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments_and_profile


def replay(segments, profile, early_completion, change_next):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    cfg, ram = 0x04E08000, 0x70000000
    sp, stop = ram + 0x15000, ram + 0x1F000
    for base, size in (
        (0x40000, 0x20000),
        (0x01000000, 0x02800000),
        (cfg, len(profile)),
        (cfg + 0x720000, 0x3000),
        (ram, 0x20000),
        (0xFF000000, 0x1000000),
    ):
        cpu.mem_map(base, size)
    for base, data in segments.items():
        cpu.mem_write(base, data)
    cpu.mem_write(cfg, bytes(profile))
    cpu.mem_write(cfg + 0xAC, b'\x02')

    def write(address, fmt, value):
        cpu.mem_write(address, struct.pack('<' + fmt, value))

    def read(address, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(address, struct.calcsize('<' + fmt)))[0]

    def register(name):
        return getattr(arm, 'UC_ARM_REG_' + name.upper())

    def get(name):
        return cpu.reg_read(register(name))

    def run(entry, end, **inputs):
        for name, value in inputs.items():
            cpu.reg_write(register(name), value)
        try:
            cpu.emu_start(entry, end, count=300000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'{entry:#x} stopped at {get("pc"):#x}') from exc
        if get('pc') != end:
            raise RuntimeError(f'{entry:#x} did not return: PC={get("pc"):#x}')

    writes, callback_events, phases = [], [], []
    phase = 'initial_submission'
    control_reads = 0

    def readiness(uc, access, address, size, value, _):
        nonlocal control_reads
        control_reads += 1
        if control_reads > 1:
            write(address, 'I', 1)

    def boundary(uc, pc, size, _):
        if pc == 0x012B65AC:
            assert (get('r0'), get('r1')) == (0x4F, 8)
            callback_events.append([phase, hex(read(0x0337A250, 'Q'))])
        uc.reg_write(arm.UC_ARM_REG_R0, 0)
        uc.reg_write(arm.UC_ARM_REG_PC, get('lr'))

    def register_write(uc, _, address, size, value, user):
        assert size == 4
        writes.append([phase, hex(get('pc')), hex(address), hex(value)])

    # Model OS events and mutexes, logging and the device I/O to stop channel 0x100.
    for address in (0x012B65AC, 0x01328EE4, 0x01328F1C, 0x023221C0, 0x0237AEFC):
        cpu.hook_add(unicorn.UC_HOOK_CODE, boundary, begin=address, end=address)
    cpu.hook_add(unicorn.UC_HOOK_MEM_READ, readiness, begin=0xFFF6C000, end=0xFFF6C003)
    cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, register_write, begin=0xFFF6C04C, end=0xFFF6C05B)

    write(0x018C3CF0, 'I', cfg)
    run(0x0220823C, 0x024B8BF0, sp=sp, lr=stop, r0=0x8B)
    msg, packet, length = get('r0'), get('r1'), get('r2')
    assert (msg, length) == (0x15C8, 56)
    write(0x034E9A00, 'H', msg)
    cpu.mem_write(0x034E9A10, bytes(cpu.mem_read(packet, length)))
    run(0x024B8B44, 0x024DB7B8, r0=0x028DF7FC, r1=4, r2=msg, sp=sp, lr=stop)
    assert read(0x0337A1EE, 'B') == 0xA1
    fp = sp - 0x80
    run(0x024DBC30, 0x0235EAD4, r11=fp, sp=sp - 0x500)
    desc = get('r2')
    assert get('r0') == 0 and get('r3') == 0x024DB438
    assert struct.unpack('<2Q5I', cpu.mem_read(desc, 36)) == (0x80000000, 0x80000000, 0, 0, 2956, 3968, 7936)

    # The request starts with a ready engine, idle capture channel and valid handle.
    write(0x033CF4E8, 'B', 0xA1)
    write(0x02D91F80, 'B', 3)
    write(0x0354CB08, 'B', 1)
    handle = 0x00020001
    write(0x02954C80, 'I', handle)
    write(0x01A41004, 'I', handle)
    run(0x0235EAD4, 0x0235EBC0)
    run(0x0235EC88, 0x0237AEB8)
    saved_r4, saved_r8, context = get('r4'), get('r8'), get('r2')
    assert context == 0x02D91FB0
    run(0x021F25C8, 0x021F2614, r6=0, r5=context, sp=sp - 0x500, r11=fp)
    run(0x0235ED48, 0x0235ED6C, r4=saved_r4, r8=saved_r8, sp=sp - 0x400)
    assert read(0x02D91F90, 'Q') == read(0x02D91FF0, 'Q') == 0x80000000
    irq = read(0x02D91FD8, 'I')
    assert irq == 0x0235D498

    def record(expected):
        values = (read(0x02D91F80, 'B'), read(0x02D91F88, 'B'), read(0x02D91F8C, 'I'))
        assert values == expected, (phase, values)
        phases.append([phase, values[0], values[1], hex(values[2])])

    record((3, 1, 0x024DB438))
    # The stock 0x15C8 worker does not make this call. Compare its native update
    # API using a synthetic token address outside the RAW and accumulator spans.
    pending = 0x80000000
    if change_next:
        phase = 'conditional_next_address_update'
        pending = 0x60000000
        descriptor_copy = ram + 0x7000
        cpu.mem_write(descriptor_copy, bytes(cpu.mem_read(0x02D92148, 0x60)))
        write(descriptor_copy + 8, 'Q', pending)
        run(0x0235ED9C, stop, r0=descriptor_copy, r1=0, r2=0, sp=sp, lr=stop)
        assert get('r0') == 0 and read(0x02D91FF0, 'Q') == pending
        assert read(0x02D91F90, 'Q') == 0x80000000
        record((3, 1, 0x024DB438))
    if early_completion:
        phase = 'active_irq'
        run(irq, stop, sp=sp, lr=stop)
        record((3, 1, 0x024DB438))
        assert read(0x02D91F90, 'Q') == pending
    phase = 'stop_request'
    run(0x0235F080, stop, sp=sp, lr=stop)
    record((3, 3, 0x024DB438))
    phase = 'terminal_irq'
    run(irq, stop, sp=sp, lr=stop)
    record((3, 0, 0))
    phase = 'close'
    run(0x0235E1C4, stop, sp=sp, lr=stop)
    assert get('r0') == 0
    record((2, 0, 0))
    phase = 'post_close_controls'
    run(0x0235EAD4, stop, r0=0, r1=0, r2=desc, r3=0x024DB438, sp=sp, lr=stop)
    submit_result = get('r0')
    run(0x0235ED9C, stop, r0=desc, r1=0, r2=0, sp=sp, lr=stop)
    update_result = get('r0')
    assert (submit_result, update_result) == (0x81, 0x81)
    expected_events = [['terminal_irq', '0x80000000']]
    if early_completion:
        expected_events = [['active_irq', '0x80000000'], ['terminal_irq', hex(pending)]]
    assert callback_events == expected_events
    expected_writes = {'initial_submission': 0x80000000}
    if early_completion:
        expected_writes['active_irq'] = pending
    for label, expected_address in expected_writes.items():
        last_values = {addr: value for stage, pc, addr, value in writes if stage == label}
        assert [last_values[hex(a)] for a in (0xFFF6C04C, 0xFFF6C050, 0xFFF6C054, 0xFFF6C058)] == [
            '0x0',
            hex(expected_address),
            '0x0',
            '0x1f00',
        ]
    assert all(stage in expected_writes for stage, pc, addr, value in writes)
    return dict(
        early_completion=early_completion,
        synthetic_address_update=change_next,
        pending_address=hex(pending),
        phases=phases,
        callback_events=callback_events,
        register_writes=writes,
        post_close_submit=hex(submit_result),
        post_close_update=hex(update_result),
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    cases = [replay(segments, profile, early, change) for change in (False, True) for early in (False, True)]
    print(json.dumps(cases, indent=2))
