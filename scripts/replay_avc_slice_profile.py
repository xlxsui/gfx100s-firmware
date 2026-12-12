"""Trace the 2.13 AVC PROCESSED event from the RASC picture record to its ARM log.

Completion records, counter values and queue interleavings are controlled inputs.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import unicorn
from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_encoder_completion import Completion, JOB, STATUS_FIFO
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options


def processed_event(program, decode, slot, tick, enable):
    m = LevelMachine(program, decode)
    global_state = LOAD_BASE + 0x461FC
    message = LOAD_BASE + 0x397AC
    record = 0x47418 + 0x324 * slot
    for addr, size in [(message, 96), (record, 72), (0xFF000EEC, 1)]:
        m.memory.update(dict.fromkeys(range(addr, addr + size), 0))
    # The prefetch in the sender touches the aligned cache line just before message.
    m.put((message + 12) & ~127, 1, 0)
    m.put((message + 12 + 71) & ~127, 1, 0)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(sp=0x640000, lr=0, r13=0x610000, r12=0xFF000000)
    m.put(0x610008, 4, 5)
    m.put(0x61000C, 4, enable)
    m.run(0x6538, 0x684C)
    assert m.get(global_state + 0x3504, 1) == enable

    # The original path accepts this completion class. The second record word is
    # supplied explicitly. Its physical clock source and time unit are unmeasured.
    m.regs.update(r13=0x620000, r7=0x630000, r2=slot)
    m.put(m.regs['r13'], 4, 0)
    m.put(m.regs['r7'] + 4, 4, tick)
    m.run(0x177C9, 0x177F1)
    assert m.get(record + 60, 4) == tick
    m.regs.update(r5=global_state, r11=slot)
    m.run(0x72CB, {0xACE8, 0x72ED})
    if not enable:
        assert m.exit_pc == 0x72ED and m.get(message, 4) == 0
        return None
    assert m.exit_pc == 0xACE8 and m.regs['r0'] == message
    code, size = (m.get(message + k, 4) for k in (0, 4))
    words = [m.get(message + 8 + j, 4) for j in range(0, size, 4)]
    assert code == 0x7E0 and size == 76 and words[0] == 3 and words[16] == tick
    return code, words


def exercise(segments, frames, program, decode, enable):
    host = Completion(segments, frames, 'AVC')
    host.register(0)
    host.register(1)
    host.start_vpu_jobs(0, 1)
    log = []

    def callsite(cpu, pc, insn_bytes, unused):
        log.append(host.read('r0'))

    for pc in (0x01207190, 0x012071A4, 0x012071C8):
        host.cpu.hook_add(unicorn.UC_HOOK_CODE, callsite, begin=pc, end=pc)
    label = bytes(host.cpu.mem_read(0x015B2CA4, 36)).split(b'\0')[0].decode('ascii')
    assert 'slice0_end_time' in label
    assert host.feed(0x7D5, 1) == []
    assert host.feed(0x7D6, 1) == []  # B output arrives while A blocks ring retirement.
    records = []
    tick = 0xA0000000 + 38 * 1234
    packet = processed_event(program, decode, 0, tick, enable)
    for current in (1, 0):
        if current == 0:
            host.feed(0x7D6, 0)
        assert host.get(0x01A45F30, 'I') == (JOB[current],)
        code, words = packet
        host.fifo(STATUS_FIFO, 0, code, words)
        log.clear()
        host.call(0x012078AC)
        assert log == [0x015B2CA4, JOB[current], 1234]
        records.append(
            dict(
                rasc_profile_slot=0,
                supplied_counter=hex(tick),
                last_output_job=hex(JOB[current]),
                reported_fid=hex(log[1]),
                native_counter_conversion=log[2],
            )
        )
    assert processed_event(program, decode, 0, tick, 0) is None
    return dict(
        host_log_label=label,
        event='0x7e0/3',
        payload_bytes=4 * len(words),
        rasc_per_picture_word='0x47454 + 0x324 * slot',
        traces_reusing_same_event=records,
        profile_off_emits_event=False,
        captured_hardware_times=0,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    options = [x['data'] for x in startup['command_ring'] if x['code'] == '0x3f2' and x['data'][0] == 5]
    assert options == [[5, 1]]
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        output = {}
        for case in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            frames = read_surfaces(segments, profile, case, 2)['result']
            output[case] = exercise(segments, frames, program, decode, options[0][1])
    print(json.dumps(output, indent=2))


if __name__ == '__main__':
    main()
