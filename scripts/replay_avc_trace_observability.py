"""Inspect the AVC VDMA fault-address logger, status dump, and event trace directory path.

Read-only analysis of a supplied GFX100S 2.13 DAT. Status values are chosen controls.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import unicorn

from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_yc_group import ENGINE, STACK, arm_packets, setup
from replay_avc_yc_ticket_ranges import ticket_window
from replay_encoder_completion import STATUS_FIFO
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

FAULT_BANK = 0xFF024000


def label(program, va):
    off = va - LOAD_BASE
    return program[off : program.index(0, off)].decode().strip()


def fault_probe(program, decode, master, fault, address):
    m = LevelMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.regs.update(lr=0, sp=STACK)
    for index in range(8):
        m.put(FAULT_BANK + 32 * index + 16, 4, fault if index == master else 0)
        m.put(FAULT_BANK + 32 * index + 20, 4, address if index == master else 0)
    reports = []
    read_addresses = []
    start = 0x1165
    while True:
        marks = m.run(start, {0xAFCC, 0x11A5}, watch={0x118E})
        read_addresses.extend(hex(regs['r13'] + 20) for pc, _, regs in marks)
        if m.exit_pc == 0x11A5:
            break
        fmt = label(program, m.regs['r0'])
        if len(reports) == 0:
            assert 'aborted' in fmt
            reports.append([m.regs['r1'], label(program, m.regs['r2'])])
        else:
            reports.append([fmt, m.regs['r1']])
        start = m.regs['lr'] - LOAD_BASE
    assert m.get(FAULT_BANK + 32 * master + 16, 4) == 0
    if fault:
        assert reports == [
            [master, 'VDMA' if master == 6 else 'REF'],
            ['FAULT: 0x%x', fault],
            ['FADDR: 0x%x', address],
        ]
        assert read_addresses == [hex(FAULT_BANK + 32 * master + 20)]
    else:
        assert not reports and not read_addresses
    return dict(
        master=master,
        fault_control=fault,
        address_control=hex(address),
        faddr_register_reads=read_addresses,
        diagnostic=reports,
    )


def status_dump(program, decode, source_control):
    m = LevelMachine(program, decode)
    m.regs = {f'r{i}': 0 for i in range(14)}
    m.put(ENGINE + 0x40, 4, source_control)
    # Preserve source control from the original submission. The queue/IRQ read
    # values are explicit fixture values, independent of the submitted YC slot.
    for offset, value in [(0xC, 0), (0x48, 1), (0x4C, 2), (0x6C, 3), (0x70, 4)]:
        m.put(ENGINE + offset, 4, value)
    m.regs.update(sp=STACK)
    m.run(0xB801, 0xB80D)
    first = [label(program, m.regs['r0']), m.regs['r1']]
    m.run(0xB811, 0xB827)
    second = [label(program, m.regs['r0']), *[m.regs[f'r{x}'] for x in range(1, 5)], m.get(STACK, 4)]
    assert 'IRQ_STATUS' in first[0] and 'src_ctrl' in second[0]
    return [first, second]


def arm_directory_control(host):
    # Public MVE v2 subtype 5 directory: one RASC with one (address,size) pair.
    # Use a synthetic unused external pointer. The generic log routines are stubbed.
    args = []

    def watch(cpu, pc, size, data):
        args.append(host.read('r0'))

    hook_sites = [0x1207298, 0x12072AC, 0x12072B8]
    hooks = [host.cpu.hook_add(unicorn.UC_HOOK_CODE, watch, begin=pc, end=pc) for pc in hook_sites]
    host.fifo(STATUS_FIFO, 0, 0x7E0, [5, 0x01010000, 0x5ABC0000, 0x1000])
    host.call(0x12078AC)
    for h in hooks:
        host.cpu.hook_del(h)
    assert args == [0x15B3224, 5, 0x1C67020]
    text = bytes(host.cpu.mem_read(args[0], 96)).split(b'\0', 1)[0].decode().strip()
    return dict(
        packet_control='0x7e0/5',
        logger_label=text,
        logged_subtype=args[1],
        passed_payload_pointer=hex(args[2]),
        listed_buffer_control='0x5abc0000',
    )


def event_senders(program, decode):
    # Search every byte alignment for the MOV-to-register encodings, including
    # code behind otherwise undecoded branches. This is a direct-immediate test.
    found = []
    for i in range(len(program) - 6):
        if 0xE0 not in program[i : i + 6]:
            continue
        _, asm = decode(i)
        if asm.split()[:1] == ['mov'] and asm.endswith(',0x7e0'):
            found.append(i)
    assert found == [0x38A1, 0x3C17]
    outputs = []
    source = 0x601000
    for start, count, subtype in [(0x3884, 18, 3), (0x3BFA, 10, 4)]:
        m = LevelMachine(program, decode)
        m.regs = {f'r{i}': 0 for i in range(14)}
        m.regs.update(sp=STACK, lr=0, r0=source)
        message = LOAD_BASE + 0x397AC
        m.put(0xFF000EEC, 1, 0)
        for a in (message + 12, message + 83):
            m.put(a & ~127, 1, 0)
        for i in range(count):
            m.put(source + 4 * i, 4, 0x1200 + i)
        m.run(start, 0xACE8)
        values = [m.get(message + 4 * i, 4) for i in range(3 + count)]
        assert values == [0x7E0, 4 + 4 * count, subtype, *range(0x1200, 0x1200 + count)]
        outputs.append(dict(sender=hex(start), subtype=subtype, payload_bytes=values[1]))
    return outputs


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', required=True, type=Path)
    cli.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = cli.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    out = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        out['direct_event_senders'] = event_senders(program, decode)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            out[mode] = dict(host_trace_directory=arm_directory_control(host), frames=[])
            base = 0
            for seq, packet in enumerate(packets):
                machine, info = setup(program, decode, startup, packet, seq)
                # Capture the native source register at valid dispatch, before
                # the pre-existing probe reseeds its sentinel for a padding job.
                controls = {}
                native_run = machine.run

                def capture(start, stop, *args, **kwargs):
                    marks = native_run(start, stop, *args, **kwargs)
                    if (start, stop) == (0x29A3B, 0x29C49):
                        controls[machine.get(ENGINE + 0xDC, 4)] = machine.get(ENGINE + 0x40, 4)
                    return marks

                machine.run = capture
                base, window = ticket_window(machine, info, seq, base, 0)
                last = [s for s in window['samples'] if s['vpu_group_base']][-1]
                addr = int(last['vpu_group_base'], 16)
                bottom = addr + (last['remaining_rows'] // 2 - 1) * info['input_pair_pitch']
                right = bottom + (host.width // 2 - 1) * 8
                record = dict(
                    sequence=seq,
                    ticket=last['issued_ticket'],
                    group=last['group'],
                    group_plane_vpu=hex(addr),
                    last_block_layout_vpu=hex(right),
                    last_block_layout_physical=hex(host.translate(right)),
                    status_dump=status_dump(program, decode, controls[addr]),
                    normal=fault_probe(program, decode, 6, 0, right),
                    fault_counterfactual=fault_probe(program, decode, 6, 1, right),
                )
                out[mode]['frames'].append(record)
            frames = out[mode]['frames']
            assert frames[0]['group_plane_vpu'] != frames[1]['group_plane_vpu']
            assert all(f['status_dump'] == frames[0]['status_dump'] for f in frames)
        out['reference_master_control'] = fault_probe(program, decode, 7, 1, 0x60000100)
    out['scope'] = (
        'AVC group configuration, synthetic fault/queue/event fixtures; zero captured read transactions.'
    )
    print(json.dumps(out, indent=2))


if __name__ == '__main__':
    main()
