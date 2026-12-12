"""Check the two GFX100S 2.13 timing domains using the stock ARM and RASC instructions.

Only native instruction spans and chosen register values are exercised. The three
resizer spans run separately; this is not a camera trace or a time measurement.
"""

import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import unicorn
from unicorn import arm_const as arm

from rasc_level_selection import LevelMachine
from replay_encoder_completion import Completion, JOB
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_recorder_slots import slot_cpu


ARM_TIMER = 0xFFF3C348
ARM_RELOAD = 0xFFF3C34C
ARM_TICKS = 0x0005C104
START = 0xFFF7E004
TRACE_GATE = 0x019F8170
TRACE_PTR = 0x01A3F2A8
TRACE_BUF = 0x70000000
SP = TRACE_BUF + 0x4000
STOP = TRACE_BUF + 0x5000
RASC_TIMER = 0xFF02B004


def native_arm(segments):
    cpu = slot_cpu(segments)
    for page, length in (
        (0x5C000, 4096),
        (TRACE_GATE & ~4095, 4096),
        (TRACE_PTR & ~4095, 4096),
        (ARM_TIMER & ~4095, 4096),
        (START & ~4095, 4096),
        (TRACE_BUF, 0x6000),
    ):
        cpu.mem_map(page, length)

    def put(addr, value):
        cpu.mem_write(addr, struct.pack('<I', value))

    def words(addr, count=1):
        return list(struct.unpack('<' + 'I' * count, cpu.mem_read(addr, 4 * count)))

    def run(entry, end=STOP, *registers):
        cpu.reg_write(arm.UC_ARM_REG_SP, SP)
        cpu.reg_write(arm.UC_ARM_REG_LR, STOP)
        for register, value in zip((arm.UC_ARM_REG_R0, arm.UC_ARM_REG_R1, arm.UC_ARM_REG_R2), registers):
            cpu.reg_write(register, value)
        cpu.emu_start(entry, end, count=10000)
        assert cpu.reg_read(arm.UC_ARM_REG_PC) == end

    def before(addr, addr_end, *values):
        run(addr, addr_end, *values)
        return words(TRACE_BUF + 0x20)[0]

    # Execute the actual initialization call site's arguments, stopping ahead
    # of the next channel enable. This executes the firmware clock conversion,
    # the timer reload, and the real store instruction against mapped memory.
    init_writes = []

    def timer_write(machine, access, addr, size, value, user):
        init_writes.append((addr, value))

    handle = cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, timer_write, begin=ARM_TIMER, end=ARM_RELOAD + 3)
    run(0x58EA0, 0x58EB0)
    cpu.hook_del(handle)
    assert init_writes == [(ARM_TIMER, 540000)] * 3 + [(ARM_RELOAD, 539999)] * 3

    put(TRACE_PTR, TRACE_BUF)
    # Run both gates before using valid trace storage.
    put(TRACE_GATE, 0)
    assert before(0x22B8068, 0x22B8074) == 0
    put(TRACE_GATE, 1)
    put(TRACE_BUF + 0x20, 10880)
    assert before(0x22B8068, 0x22B8074) == 10880
    put(TRACE_BUF + 0x20, 0)

    # These values were chosen arbitrarily. Neither register advances on its own in Unicorn.
    put(ARM_TICKS, 70)
    put(ARM_TIMER, 9000)
    assert before(0x22B8068, 0x22B8074) == 1
    begin = words(TRACE_BUF + 0x24, 3)
    assert begin == [0x06023330, 9000, 70]

    # Both textual trace call sites have a native wrapper pointing to RTOS 0x57618.
    # Stop just after the RTOS samples its coarse word and shortened fine timer,
    # before any optional RTOS log insertion. Read the sampled stack values.
    named = []
    for pc, ptr, expected in ((0x22B8074, 0x025F2200, 'RESZ_S'), (0x22B8100, 0x025F2208, 'RESZ_E')):
        assert bytes(cpu.mem_read(ptr, 7)).split(b'\0')[0].decode() == expected
        run(pc, 0x5769C)
        fp = cpu.reg_read(arm.UC_ARM_REG_R11)
        coarse = words(fp - 40)[0]
        shortened = struct.unpack('<H', cpu.mem_read(fp - 42, 2))[0]
        assert (coarse, shortened) == (70, 9000 >> 4)
        named.append(expected)

    start_writes = []

    def see_start(machine, access, address, size, value, user):
        start_writes.append((machine.reg_read(arm.UC_ARM_REG_PC), address, value))

    cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, see_start, begin=START, end=START + 3)
    put(START, 0)
    run(0x11FCD00)
    assert start_writes == [(0x5AF98, START, 1)]

    put(ARM_TICKS, 71)
    put(ARM_TIMER, 538000)
    assert before(0x22B810C, 0x22B8118) == 2
    end = words(TRACE_BUF + 0x24 + 12, 3)
    assert end == [0x16023330, 538000, 71]
    # Verify the IRQ-side tick increment and the interleaving hazard at reload.
    run(0x40530, 0x40540)
    assert words(ARM_TICKS) == [72]
    put(ARM_TIMER, 1)

    def rollover_at_fine_read(machine, pc, size, user):
        # Emulate a period boundary after the RTOS loaded its coarse count.
        put(ARM_TICKS, 73)
        put(ARM_TIMER, 539999)

    handle = cpu.hook_add(unicorn.UC_HOOK_CODE, rollover_at_fine_read, begin=0x5767C, end=0x5767C)
    run(0x22B8074, 0x5769C)
    cpu.hook_del(handle)
    fp = cpu.reg_read(arm.UC_ARM_REG_R11)
    assert words(fp - 40) == [72] and words(ARM_TICKS) == [73]
    shortened = struct.unpack('<H', cpu.mem_read(fp - 42, 2))[0]
    assert shortened == 539999 >> 4
    return dict(
        init_entry='0x00058ea0',
        timer_hz_in_conversion=54000000,
        timer_initial_count=540000,
        period_reload=539999,
        configured_period_ms=10,
        coarse_tick_increment='0x00040538',
        controlled_wrap=dict(recorded_coarse=72, current_coarse=73, recorded_fine_shifted=shortened),
        trace_data_order=['tag', 'timer 7 at 0xfff3c348 (down)', 'RTOS tick at 0x0005c104'],
        resizer_begin=dict(call='0x022b8070', sample=begin),
        resizer_end=dict(call='0x022b8114', sample=end),
        native_start=dict(caller='0x011fcd20', store=hex(start_writes[0][0]), target=hex(START), value=1),
        rtos_marker_labels=named,
        rtos_marker_fine_counter_bits='[19:4]',
        ring_capacity=10880,
        samples_are_fixture_inputs=True,
    )


class ClockedCompletion(Completion):
    def hook(self, cpu, pc, size, data):
        if pc == 0x025B52B8 and getattr(self, 'observe_named_clock', False):
            return  # Enter the stock RTOS named trace helper instead of the base replay's stub.
        return super().hook(cpu, pc, size, data)


def output_callback_clocks(segments, profile, case):
    frames = read_surfaces(segments, profile, case, 2)['result']
    host = ClockedCompletion(segments, frames, 'AVC')
    for i, serial in enumerate((42, 149)):
        host.register(i, serial=serial)
    host.start_vpu_jobs(0, 1)
    host.cpu.mem_map(ARM_TIMER & ~4095, 4096)
    host.cpu.mem_map(0x80000, 4096)
    # The unenabled RTOS trace ring still samples its timer before testing its capture gate.
    host.observe_named_clock = True
    host.put(ARM_TICKS, 'I', 17)
    host.put(ARM_TIMER, 'I', 2000)
    markers = []

    def callback_marker(cpu, pc, size, data):
        tag = bytes(cpu.mem_read(host.read('r0'), 8)).split(b'\0')[0].decode()
        job = host.get(host.read('r11') + 4, 'I')[0]
        markers.append(
            dict(
                native_label=tag,
                job=hex(job),
                scheduling_serial_control=host.get(job + 0xC8E8, 'I')[0],
                yc=hex(host.get(job + 0x7910, 'Q')[0]),
            )
        )

    def sampled(cpu, pc, size, data):
        frame = host.read('r11')
        coarse = host.get(frame - 40, 'I')[0]
        fine = host.get(frame - 42, 'H')[0]
        assert (coarse, fine) == (17, 125)
        markers[-1]['rtos_clock_sample_fixture'] = [coarse, fine]

    for pc in (0x0233AAE4, 0x0233AB94, 0x0233ABA4):
        host.cpu.hook_add(unicorn.UC_HOOK_CODE, callback_marker, begin=pc, end=pc)
    host.cpu.hook_add(unicorn.UC_HOOK_CODE, sampled, begin=0x5769C, end=0x5769C)
    assert host.feed(0x7D6, 1, flag=0x10) == [] and not markers
    replies = host.feed(0x7D6, 0, flag=0x10)
    assert len(replies) == 2
    assert [m['job'] for m in markers] == [hex(j) for j in JOB]
    assert [m['native_label'] for m in markers] == ['ENC0_E', 'ENC1_E']
    assert all('rtos_clock_sample_fixture' in m for m in markers)
    return dict(
        case=case,
        supplied_output_reply_order=['B', 'A'],
        input_replies_supplied=0,
        callback_order=markers,
        verified_source_read_fence=False,
    )


def native_rasc(dat, rasc_src):
    program = read_avc_program(dat)
    tests = []
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(rasc_src, tmp), program)
        for tick in (0x12345678, 0x22345678):
            m = LevelMachine(program, decode)
            m.regs.update(r0=0x42, r5=0x610000, r7=0x620000)
            m.put(RASC_TIMER, 4, tick)
            m.run(0x11AAC, 0x11ABB)
            copied = m.get(0x610EE0, 4)
            assert copied == tick
            tests.append(dict(supplied=hex(tick), copied=hex(copied)))
    return dict(local_counter_read='0x11ab1', address=hex(RASC_TIMER), local_store='0x11ab7', trials=tests)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    print(
        json.dumps(
            dict(
                arm=native_arm(segments),
                rasc=native_rasc(args.dat, args.rasc_src),
                same_clock_callback=[
                    output_callback_clocks(segments, profile, case)
                    for case in ('stock_5E', 'A1_custom_crop_and_target_3882x2912')
                ],
                hardware_clock_pairs=0,
                hardware_last_read_times=0,
                reuse_margin_ms=None,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
