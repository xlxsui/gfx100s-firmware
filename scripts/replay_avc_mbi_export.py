"""Separate AVC frame input, internal TRF traffic and optional MBIFH264 output on GFX100S 2.13.

Only the option-on control exports metadata. Earlier row descriptors, DMA
contents, allocator and status readbacks are simulated. This neither reads a
camera nor models YC responses or execution time.
"""

import argparse
import json
import struct
from pathlib import Path
from tempfile import TemporaryDirectory

from avc_writer_close import SLOT, STATUS, COMMAND
from rasc_avc_job_transport import WRITER, transport_job, JobTransport
from rasc_frame_validation import LOAD_BASE, MESSAGE, run_validation
from replay_avc_backend_records import worker
from replay_avc_level_selection import RUNTIME
from replay_avc_row_backend import run, special_ops
from replay_avc_slice_writer import QUEUE
from replay_avc_sps_slot import transfer, read_bytes, GLOBAL, STATE
from replay_avc_src_reissue import arm_job, experiment
from replay_avc_trf_status import trial as trf
from replay_avc_yc_group import setup, CORE, STACK, arm_packets
from replay_encoder_completion import JOB
from replay_movie_events import read_segments_and_profile
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program
from replay_stock_encoder_options import session_options

OUT = 0x77000000
RET = 0xF000


def check_input(program, decode, packet):
    assert len(packet) == 72
    validated = run_validation('H.264', packet, program, decode)
    assert validated['accepted'] and validated['exit_pc'] == '0x182c4'
    m = JobTransport(program, decode)
    for off, value in enumerate(packet):
        m.put(MESSAGE + off, 1, value)
    fmt = m.get(MESSAGE + 0x18, 2)
    assert fmt == 0x121
    # Only compare dispatch. Do not offer the YC planes as an MBinfo buffer.
    for f, decision in ((fmt, 0x17FB0), (1, 0x475B)):
        m.put(MESSAGE + 0x18, 2, f)
        m.put(STACK + 4, 2, 0xBB9)
        m.put(STACK + 6, 2, 72)
        m.regs.update(sp=STACK, r10=GLOBAL)
        m.put(GLOBAL + 0x40E8, 4, 0)
        m.run(0x17F0F, {0x17FB0, 0x475B})
        assert m.exit_pc == decision
    p = m.decode(0x47B7)[1]
    assert p.split() == ['lpc', 'r1,0xd9cb'] and program[0xD9CB:].startswith(b'Bad MBinfo input buffer')
    # The out-of-range option branch identifies the firmware's option string.
    m.regs.update(r0=2, lr=LOAD_BASE + RET)
    m.run(0xA25, RET)
    assert program[m.regs['r0'] - LOAD_BASE :].startswith(b'set-opt mbinfo output')
    return dict(format=hex(fmt), real_dispatch=hex(0x17FB0), format_1_control=hex(0x475B))


def dispatch(program, decode, cfg, frame, enabled):
    m, a = transfer(program, decode, cfg, frame)
    assert m.get(RUNTIME + 1, 1) == enabled
    assert m.get(GLOBAL + 0x158, 2) == m.get(GLOBAL + 0xA, 2) == enabled << 4
    # Retain the native slot number. Skip allocation and reuse the local
    # auxiliary data pointer, then run the previously omitted flag copy.
    m.run(0x1787C, 0x17899)
    data = m.regs['r9']
    assert m.regs['r10'] == 0 and data == STATE + 8
    assert m.get(data, 2) == 180
    m.run(0x17AF9, 0x17B3F)
    payload = read_bytes(m, data, 180)
    diff = [i for i, (a0, b) in enumerate(zip(bytes.fromhex(a['job_payload_hex']), payload)) if a0 != b]
    assert diff == ([0x58] if enabled else [])
    output, log = transport_job(program, decode, payload)
    assert output[0x2C:] == payload and log['queue_states'] == [1, 2, 1, 0]
    w = JobTransport(program, decode)
    for i, b in enumerate(output):
        w.put(WRITER + i, 1, b)
    desc = w.get(WRITER + 0x58, 4)
    for i, b in enumerate(bytes.fromhex(a['desc_hex'])):
        w.put(desc + i, 1, b)
    cols, rows = a['mb_wh']
    w.put(QUEUE + 0x10, 4, WRITER + 0x2C)
    w.run(0x14031, 0x14065)
    w.regs.update(r11=WRITER, sp=STACK)
    w.run(0x13EEF, 0x13F22)
    assert w.get(WRITER, 4) == LOAD_BASE + 0x13D44
    w.regs.update(r0=WRITER, sp=STACK, lr=RET + LOAD_BASE)
    w.run(0x13D44, RET)
    callback = w.get(WRITER, 4) - LOAD_BASE
    assert w.get(WRITER + 0x84, 2) == enabled << 4
    assert callback == (0x2F16 if enabled else 0x2AA0)
    y, info = setup(program, decode, cfg, frame, 0)
    pic = read_bytes(y, CORE + 0x2EC, 0x264)
    assert pic[0x44:0x8C] == frame and pic[0x256] == 1
    return (
        m,
        w,
        y,
        info,
        pic,
        dict(
            writer_84=hex(enabled << 4),
            callback=hex(callback),
            mb_wh=[cols, rows],
            payload=payload.hex(),
            aux_bytes=m.get(w.get(WRITER + 0x68, 4), 4),
        ),
    )


def terminal_replay(y, info, height, job):
    saved = {}
    experiment(y, info, height, job, observe=lambda g, a, b: saved.update({g: b}))
    last = (height - 1) // 32
    return trf(worker(saved[last], last), last, False)


def trial(program, decode, startup, frame, job):
    result = check_input(program, decode, frame)
    height = struct.unpack_from('<H', frame, 0x14)[0]
    ring = startup['command_ring']
    native_ids = [msg['data'][0] for msg in ring[:-1]]
    assert 0x23 not in native_ids
    result['native_options'] = list(map(hex, native_ids))
    cases = []
    for flag in (None, 0, 1):
        opts = ring.copy()
        if flag is not None:
            opts.insert(-1, dict(code='0x3f2', data=(0x23, flag)))
        cfg = dict(startup, command_ring=opts)
        m, w, y, info, pic, case = dispatch(program, decode, cfg, frame, int(bool(flag)))
        cases.append(case)
        if flag is None:
            baseline = pic
            native_trf = terminal_replay(y, info, height, job)
        else:
            assert pic == baseline
    native, off, on = cases
    assert native == off
    diff = [
        i
        for i, (a, b) in enumerate(zip(bytes.fromhex(native['payload']), bytes.fromhex(on['payload'])))
        if a != b
    ]
    assert diff == [0x56, 0x58]
    changes = {hex(i): [bytes.fromhex(item['payload'])[i] for item in (native, on)] for i in diff}
    assert changes == {'0x56': [2, 0], '0x58': [0, 16]}
    for item in cases:
        del item['payload']
    result.update(
        native=native,
        explicit_off_same=True,
        forced_on=on,
        job_byte_changes=changes,
        unchanged_picture_bytes=len(pic),
    )
    cols, rows = on['mb_wh']
    forced_trf = terminal_replay(y, info, height, job)
    assert native_trf == forced_trf
    result['same_terminal_row_replay'] = True
    result['diagnostic'] = export(w, m, cols, rows, forced_trf['records'])
    result['lower_bounds_ms'] = dict(last_row=None, all_yc=None)
    return result


def export(w, m, cols, rows, records):
    table = w.get(WRITER + 0x5C, 4)
    # The option-on writer gets one free output allocation. Run the stock
    # allocator with SDMA idle, then account for remaining space below.
    assert w.get(QUEUE + 4, 2) == 0 and w.get(QUEUE + 12, 2) == rows
    assert w.get(WRITER + 0x40, 4) == 0 and w.get(WRITER + 0x54, 2) == cols
    w.sites = special_ops(w)
    for a in range(SLOT - 8, SLOT + 52):
        w.put(a, 1, 0)
    w.put(SLOT, 4, JOB[0])
    w.put(SLOT - 4, 1, 1)
    w.put(SLOT + 0x14, 4, 0x40000)
    w.put(SLOT + 0x20, 4, OUT)
    w.put(QUEUE + 0x24, 4, 0)
    w.put(STATUS, 4, 0)
    w.put(STATUS + 4, 4, 0)
    w.put(0xFF02B004, 4, 700)
    w.put(QUEUE + 0x1C, 4, 0)
    w.put(0xFF021004, 4, 0)
    w.put(LOAD_BASE + 0x3D100, 4, 0)
    aux = w.get(WRITER + 0x68, 4)
    for i in range(m.get(aux, 4)):
        w.put(aux + i, 1, m.get(aux + i, 1))
    assert m.get(aux, 4) == 76
    get = w.get

    def checked(a, width):
        assert not (0xFF140000 <= a < 0xFF140100 or 0xFF022000 <= a < 0xFF022300)
        return get(a, width)

    w.get = checked
    fields = []
    for i in range(rows):
        # Earlier rows use one short descriptor each. Only terminal row
        # pointer(s) and segment sizes are taken from the TRANS replay.
        addr = 0x710000 + i * 0x100
        words = [cols << 16, 0, addr + 0x40, 4, addr + 0x44, 4, addr + 0x48, 4, addr + 0x4C, 4]
        if i >= rows - len(records):
            rec = records[i - rows]
            addr = int(rec['pointer'], 16)
            assert rec['row'] == i
            words = [int(v, 16) for v in rec['words']]
        assert words[:2] == [cols << 16, 0]
        fields.append(words)
        # Tag all four data spans independently. No entropy-coded data
        # or camera samples are being substituted for these sentinels.
        for k in (2, 4, 6, 8):
            for j in range(0, words[k + 1], 4):
                w.put(words[k] + j, 4, (i << 16) | (k << 12) | j)
        if i == rows - 1:
            # Probe a missing final row, leave the published cursor intact.
            w.put(table + 4 * i, 4, 0)
            w.regs.update(r0=WRITER, sp=STACK, lr=LOAD_BASE + RET)
            w.run(0x2F16, RET)
            assert w.regs['r0'] == 13 and w.get(QUEUE + 4, 2) == i and not w.dma
        w.put(table + 4 * i, 4, addr)
        for k, value in enumerate(words):
            w.put(addr + 4 * k, 4, value)
        w.regs.update(r0=WRITER, sp=STACK, lr=LOAD_BASE + RET)
        if not i:
            run(w, 0x2F16, 0x2F30)
            assert w.regs['r0'] == 0 and w.get(WRITER + 12, 4) == OUT and w.get(WRITER + 24, 4) == 0x40000
            assert w.get(COMMAND + 4, 4) == 0x3040000
        w.run(0x2F30 if not i else 0x2F16, RET if i != rows - 1 else 0x141DF, budget=20000)
        assert w.get(addr + 4, 4) == aux
    assert w.regs['lr'] == LOAD_BASE + 0x2FEA and not w.dma
    requested = w.regs['r1']
    # One output request with all bytes still available. CR48 ready. Each
    # metadata transfer uses the synchronous channel-0 SDMA model.
    w.put(STATUS, 4, 32)
    w.put(STATUS + 4, 4, 32)
    run(w, 0x141DF, 0x2FF4)
    assert w.get(WRITER + 24, 4) == 0
    w.put(STATUS, 4, 0)
    w.put(STATUS + 4, 4, 0)
    for entry, end in ((0x2FF4, 0x3137), (0x3137, 0x31C0), (0x31C0, 0x3189), (0x3189, 0x3204), (0x3204, RET)):
        if entry in (0x3189, 0x3204):
            w.run(entry, end, budget=100000)
        else:
            w.bounded_run(entry, end)
    assert w.get(QUEUE + 4, 2) == rows and w.get(SLOT + 0x30, 1) == 0
    assert len(w.dma) == 5 + 5 * rows
    w.regs.update(r0=WRITER, sp=STACK, lr=LOAD_BASE + RET)
    w.run(0x2F16, 0x13CD1)
    w.sites[0x13CE3] = ('mfcr', ['r12', '0x48'], 0x13CE6)
    w.sites[0x13CF1] = ('mtcr', ['r11', '0x4a'], 0x13CF4)
    run(w, 0x13CD1, 0x13D37)
    assert w.get(SLOT + 0x30, 1) == 0
    w.run(0x13D37, RET)
    assert w.get(SLOT + 0x30, 1) == 1 and w.regs['r0'] == 3
    del w.get
    # Decode this one-record-per-row control. Check every header, transfer
    # origin, marker and byte count against the producer records.
    prefix = w.read_bytes(OUT, 12)
    assert prefix == b'MBIFH264\x01\x00\x01\x00'
    first, second = struct.unpack('<II', w.read_bytes(OUT + 28, 8))
    size = 36 + first + second
    assert requested == size + 64 and w.get(SLOT + 0x1C, 4) == w.get(WRITER + 24, 4) == size
    assert w.read_bytes(OUT + 36, 64) == read_bytes(m, w.get(WRITER + 0x58, 4), 64)
    assert w.dma[3 + rows]['source'] == hex(aux) and w.dma[3 + rows]['bytes'] == 76
    a, b = 64 + rows * 28 + 76, 0
    start = rows + 5
    tail = []
    for row, data in enumerate(fields):
        entry = struct.unpack('<7I', w.read_bytes(OUT + 100 + row * 28, 28))
        assert entry == (0, cols << 16, 64 + 28 * rows, data[3] + data[5], a, data[7] + data[9], b)
        for j, index in enumerate((2, 4, 6, 8)):
            d = w.dma[start + row * 2 + (j & 1) + 2 * rows * (j // 2)]
            dst = OUT + 36 + (a if j < 2 else first + b)
            ptr, count = data[index : index + 2]
            assert (d['source'], d['destination'], d['bytes']) == (hex(ptr), hex(dst), count)
            for k in range(0, count, 4):
                assert w.get(dst + k, 4) == (row << 16) | (index << 12) | k
            if j < 2:
                a += count
            else:
                b += count
        if row >= rows - len(records):
            tail.append(
                dict(
                    row=row,
                    tagged_bytes=[entry[3], entry[5]],
                    addresses=[hex(data[j]) for j in (2, 4, 6, 8)],
                    last_marker=hex(w.get(OUT + 36 + first + b - 4, 4)),
                )
            )
    assert (a, b) == (first, second)
    return dict(
        signature=prefix.hex(),
        modeled_prefix_rows=rows - len(tail),
        missing_final_row_code=13,
        output_size_control=size,
        section_lengths=[first, second],
        simulated_transfers=len(w.dma),
        terminal_records=tail,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    parser.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = parser.parse_args()
    if not __debug__:
        parser.error('Run without -O so replay assertions are active.')
    segments, profile = read_segments_and_profile(args.dat)
    program = read_avc_program(args.dat)
    startup = session_options(segments, profile, 'H.264', 1, 1)
    assert startup['fps_q16'] == 1571553 and startup['bitrate_bps'] == 101711872
    job = arm_job(segments, profile)
    cases = {}
    with TemporaryDirectory() as tmp:
        decode = program_decoder(build_decoder(args.rasc_src, tmp), program)
        for mode in ('stock_5E', 'A1_custom_crop_and_target_3882x2912'):
            host, packets = arm_packets(segments, profile, mode)
            cases[mode] = trial(program, decode, startup, packets[0], job)
    print(json.dumps(dict(scope=__doc__, cases=cases), indent=2))


if __name__ == '__main__':
    main()
