"""Replay the encoder host register dump and the RASC master-clock diagnostic round trip.

Controlled shared queues carry original code's bytes. No clock rate, clock
alias, live bus activity or per-frame hardware timing is assumed.
"""

import argparse
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory

import unicorn
from unicorn import arm_const as arm
from rasc_frame_validation import LOAD_BASE, signed
from rasc_level_selection import LevelMachine
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_recorder_slots import slot_cpu

RASC_SYS = 0xFF02B000
RPC = 0x1007F000
JOB_REGS = 0xFFE00000
SCRATCH = 0x70000000
TEXT = SCRATCH + 0x10000
STOP = SCRATCH + 0x30000


def rasc_clock_rpc(program, decode, tick):
    m = LevelMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0)
    m.memory.update(dict.fromkeys(range(RPC, RPC + 4096), 0))
    m.put(RASC_SYS, 4, 0)
    m.put(RASC_SYS + 4, 4, tick)
    m.put(0xFF1F8024, 4, 0x10)
    # Nonprotected diagnostic calls the master state reporter before queue dumps.
    m.run(0x45CE, 0x05F4)
    m.run(0x05FF, 0xB90F)
    m.run(0xB93D, 0xAFE8)
    assert m.regs['r11'] == LOAD_BASE + 0x10885
    # Resume after the RPC writer lock is available. Core number and RASC
    # number are controlled; format string, argument list and formatting are native.
    m.run(0xB015, 0xB02E)
    assert decode(0xB02E)[1].split() == ['mfcr', 'r4,0x12']
    m.regs['r4'] = 0
    m.run(0xB031, 0xAF0B, budget=25000)
    assert decode(0xAF0B)[1].split() == ['mtcr', 'r12,0xe']
    m.run(0xAF0E, 0xAF18)
    length = m.get(RPC + 8, 4)
    wire = bytes(m.get(RPC + i, 1) for i in range(12 + length))
    assert m.get(RPC, 4) == m.get(RPC + 4, 4) == 1
    assert (
        wire[12:].rstrip(b'\0') == f'0 0 Firmware status of master (core 0): clk={signed(tick)} \n'.encode()
    )
    # Separate path after the diagnostic and core notifications. The original
    # delay precedes an empty response packet and is not a duration estimate.
    m.run(0x466F, 0x4675)
    count = m.regs['r4']
    assert count == 25_000_001 and 'dbne' in decode(0x4675)[1]
    m.run(0x468F, 0x46A0)
    assert [m.get(LOAD_BASE + 0x397AC + k, 4) for k in (0, 4)] == [0x7DC, 0]
    return wire


def host_probe(segments, wire):
    cpu = slot_cpu(segments)
    globals_used = [
        0x01C7C008,
        0x01B08FD0,
        0x01C5EF68,
        0x01A3A454,
        0x01CF73E8,
        0x01A3D20C,
        0x01C6701C,
        0x01878EF4,
        0x01BE58A8,
        0x01BFFF48,
        0x01BF6948,
        0x01C48CB8,
        0x01A3894C,
    ]
    for addr in sorted({a & ~4095 for a in globals_used} | {JOB_REGS}):
        cpu.mem_map(addr, 4096)
    cpu.mem_map(SCRATCH, 0x40000)

    def put(addr, i):
        cpu.mem_write(addr, struct.pack('<I', i))

    def word(addr):
        return struct.unpack('<I', cpu.mem_read(addr, 4))[0]

    def call(pc, r0=0, end=STOP):
        for reg, val in [
            (arm.UC_ARM_REG_SP, STOP - 0x2000),
            (arm.UC_ARM_REG_LR, STOP),
            (arm.UC_ARM_REG_R0, r0),
        ]:
            cpu.reg_write(reg, val)
        cpu.emu_start(pc, end, count=100000)
        assert cpu.reg_read(arm.UC_ARM_REG_PC) == end

    def log():
        return bytes(cpu.mem_read(TEXT, word(0x01878EF4) - TEXT))

    call(0x012071D0)
    assert word(0x01B08FD0) == JOB_REGS
    for addr, value in [
        (0x01BE58A8, TEXT),
        (0x01878EF4, TEXT),
        (0x01878EF0, TEXT + 0x10000),
        (0x01BF6948, SCRATCH + 0x3000),
        (0x01C48CB8, SCRATCH + 0x4000),
        (0x01BFFF48, SCRATCH + 0x5000),
        (0x01B08FBC, SCRATCH + 0x6000),
    ]:
        put(addr, value)
    mmio = []

    def read_mmio(machine, access, addr, size, value, data):
        mmio.append((machine.reg_read(arm.UC_ARM_REG_PC), addr))

    cpu.hook_add(unicorn.UC_HOOK_MEM_READ, read_mmio, begin=JOB_REGS, end=JOB_REGS + 0xFFF)
    for off in range(0, 0x48, 4):
        put(JOB_REGS + off, 0x1000 + off)
    call(0x01208CF4)
    dump = log()
    assert b'TIMER:%08X' in dump and b'COREDBG:%08X' in dump
    assert [a for _, a in mmio] == list(range(JOB_REGS, JOB_REGS + 0x48, 4))
    assert (0x01208DEC, JOB_REGS + 0x28) in mmio
    assert b'[00001028]' in dump
    # Pack a real empty request, notify the device, then deliver the master's
    # exact RASC-produced RPC into the mapped ARM view of the same shared page.
    put(0x01878EF4, TEXT)
    # Timestamp before publishing the ring index. The doorbell is later.
    stores = []

    def track(machine, access, addr, size, value, data):
        stores.append((machine.reg_read(arm.UC_ARM_REG_PC), addr, value))

    for address in (SCRATCH + 0x5000, SCRATCH + 0x3002, JOB_REGS + 0x220, SCRATCH + 0x6000):
        cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, track, begin=address, end=address)
    call(0x012065D0)
    assert stores == [
        (0x1205280, SCRATCH + 0x5000, 0x3F0),
        (0x120531C, SCRATCH + 0x3002, 1),
        (0x120661C, JOB_REGS + 0x220, 1),
    ]
    assert word(SCRATCH + 0x5000) == 0x3F0 and word(JOB_REGS + 0x220) == 1
    assert b'REQ_CODE_DUMP Send' in log()
    cpu.mem_write(SCRATCH + 0x6000, wire)
    call(0x012078AC, end=0x01208604)
    text = log()
    assert stores[3:] == [(0x12079A8, SCRATCH + 0x6000, 2), (0x12079D0, JOB_REGS + 0x220, 1)]
    raw_counter = int(wire[12:].rstrip(b'\0').split(b'clk=')[1]) & 0xFFFFFFFF
    assert wire[12:].rstrip(b'\0') in text and word(SCRATCH + 0x6000) == 2
    # A second, public protocol path (TRACE_BUFFERS) points at an array of
    # descriptors, not bus transactions. In 2.13 the host treats it as text.
    put(0x01878EF4, TEXT)
    cpu.mem_write(0x01C6701C, struct.pack('<I HBB II', 5, 0, 1, 1, 0x515CC000, 4096))
    call(0x0120725C)
    assert b'unknown:' in log() and b'[00000005]' in log()
    return dict(
        arm_dump_entry='0x01208cf4',
        arm_timer_load='0x01208dec',
        timer_address=hex(JOB_REGS + 0x28),
        coredbg_address=hex(JOB_REGS + 0x2C),
        host_registers_read_by_main_dump=len(mmio),
        request_code='0x3f0',
        request_header_store=hex(stores[0][0]),
        request_publish_store=hex(stores[1][0]),
        rpc_ack_store=hex(stores[3][0]),
        rpc_ack_doorbell=hex(stores[4][0]),
        recovered_unsigned_tick=raw_counter,
        request_doorbell='0x0120661c',
        rasc_timer_load='+0xb93f',
        rasc_counter=hex(RASC_SYS + 4),
        host_rpc_handler='0x012078ac',
        wire_text=wire[12:].rstrip(b'\0').decode().strip(),
        host_rpc_state_after_acknowledgement=word(SCRATCH + 0x6000),
        final_response_code='0x7dc',
        final_response_bytes=0,
        iterations_before_final_response=25_000_001,
        submitted_trace_buffer_event_5=log().decode().strip(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, _ = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        inputs = [170001, 170777, 0x7FFFFFFF, 0x80000000, 0xFFFFFFF0, 0x10]
        trials = [host_probe(segments, rasc_clock_rpc(program, decode, tick)) for tick in inputs]
        ticks = [t['recovered_unsigned_tick'] for t in trials]
        assert ticks == inputs
        # Counter arithmetic only. The fixtures are independent DUMP runs.
        differences = [(ticks[i + 1] - ticks[i]) & 0xFFFFFFFF for i in (2, 4)]
        assert differences == [1, 32]
    print(
        json.dumps(
            dict(
                scope='Independent controlled timer samples, no hardware capture or alias calibration.',
                trials=trials,
                modular_deltas_for_sign_and_wrap_controls=differences,
                physical_read_responses=0,
                synchronized_camera_samples=0,
            ),
            indent=2,
        )
    )


if __name__ == '__main__':
    main()
