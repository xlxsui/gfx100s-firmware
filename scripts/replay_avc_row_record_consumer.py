"""Follow an AVC row's 40-byte intermediate record from TRF output to the H.264 backend SDMA commands.

The firmware formats both ring spans and programs the SDMA command registers.
Ring cursors and addresses are controls. The model delivers ten FIFO words to RAM.
"""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rasc_avc_sps import WRITER
from rasc_frame_validation import LOAD_BASE
from rasc_level_selection import LevelMachine
from replay_avc_row_dma import case as produce_row
from replay_avc_slice_writer import producer_records
from replay_rasc_encoder_height import build_decoder, program_decoder, read_avc_program

STACK = 0x640000
SDMA = 0xFF021400


class RecordMachine(LevelMachine):
    def __init__(self, program, decode):
        super().__init__(program, decode)
        self.regs = {f'r{i}': 0 for i in range(14)}
        self.regs.update(sp=STACK, lr=0)
        self.commands = []
        self.diagnostics = {}
        self.put(LOAD_BASE + 0x394D4, 4, 0)
        self.run(0x193E, 0x197F)
        self.regs['sp'] = STACK
        assert [self.get(WRITER + off, 2) for off in (0xE0, 0xE4)] == [0x2301, 0x1E02]
        # Each subsystem name comes from the diagnostic that loads its own base and label.
        for start, stop, label, address, reg in [
            (0xB744, 0xB750, 'SOC_TRF.STATUS', 0xFF140000, 'r12'),
            (0xB801, 0xB80D, 'SOC_VDMA.IRQ_STATUS', 0xFF022000, 'r12'),
            (0xB86F, 0xB87D, 'SDMA.FAULT', 0xFF021000, 'r4'),
        ]:
            status_offset = {'SOC_TRF.STATUS': 8, 'SOC_VDMA.IRQ_STATUS': 12, 'SDMA.FAULT': 0xE00}[label]
            self.put(address + status_offset, 4, 0)
            self.run(start, stop)
            assert self.regs[reg] == address
            text_at = self.regs['r0']
            msg = bytes(self.get(text_at + i, 1) for i in range(len(label))).decode('ascii')
            assert msg == label
            self.diagnostics[label] = hex(address)

    def put(self, address, width, value):
        super().put(address, width, value)
        if SDMA <= address < SDMA + 0x30 and address & 15 == 12:
            command = address - 12
            words = [self.get(command + i * 4, 4) for i in range(4)]
            assert words[3] & 0xFF000000 == 0x3000000 and words[1] & 0xFF000000 == 0x1000000
            assert words[1] & 0xFFFFFF == words[3] & 0xFFFFFF
            self.commands.append(
                dict(
                    channel=(command - SDMA) // 16,
                    port=hex(words[2]),
                    address=hex(words[0]),
                    length=words[1] & 0xFFFFFF,
                )
            )


def consume_case(program, decode, producer, width_mb, p_picture, skip):
    m = RecordMachine(program, decode)
    words = [int(w, 16) for w in producer['record_words']]
    pointer = int(producer['published_pointer'], 16)
    table_word = int(producer['table_word'], 16)
    row = producer['row_index']
    for i, w in enumerate(words):
        m.put(pointer + 4 * i, 4, w)
    m.put(table_word, 4, pointer)
    m.put(WRITER + 0x5C, 4, table_word - 4 * row)
    m.put(WRITER + 0x7D, 1, int(p_picture))
    m.put(WRITER + 0x54, 2, width_mb)
    m.regs.update(r13=WRITER, r7=row, r3=0, sp=STACK)
    backend = 0x15E00 if p_picture else 0x11E00
    m.run(0x144D0, backend)
    assert m.regs['r1'] == pointer and m.regs['r3'] == row
    m.run(backend, backend + 0x1B)
    # Resume after a successful compressed-output capacity check, then let the
    # original caller calculate both record offsets and load both channel structs.
    m.regs['r0'] = 0
    m.run(backend + 0x1F, 0x14225)
    assert decode(0x14225)[1].split() == ['mfcr', 'r4,0xa0']
    m.regs['r4'] = skip << 20
    m.run(0x14228, backend + 0x44)
    assert decode(backend + 0x44)[1].split() == ['mtcr', 'r4,0xb6'] and m.regs['r4'] == 0
    m.run(backend + 0x47, backend + 0x5A)
    expected = []
    for offset, channel, port, trim in [(6, 2, 0x1E, skip), (2, 1, 0x23, 0)]:
        for address, length in (words[offset : offset + 2], words[offset + 2 : offset + 4]):
            n = min(length, trim)
            trim -= n
            if length > n:
                expected.append(
                    dict(channel=channel, port=hex(port), address=hex(address + n), length=length - n)
                )
    assert expected == m.commands
    return dict(
        row=row,
        port_1e_cursor_skip=skip,
        record_address=hex(pointer),
        producer_trf_port=producer['trf_port'],
        record_words=producer['record_words'],
        sdma_commands=m.commands,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', required=True, type=Path)
    p.add_argument(
        '--rasc-src', type=Path, default=Path(__file__).resolve().parents[1] / 'third_party/rasc-devkit'
    )
    args = p.parse_args()
    program = read_avc_program(args.dat)
    with TemporaryDirectory() as temp:
        decode = program_decoder(build_decoder(args.rasc_src, temp), program)
        cases = {}
        for name, record in producer_records(args.dat, program, decode):
            row = record['mb_wh'][1] - 1
            cases[name] = {}
            for control, position in [('ready', 0), ('ready', 1), ('relocated', 0)]:
                producer = produce_row(program, decode, record, row, position, control)
                branch = {
                    key: [
                        consume_case(program, decode, producer, record['mb_wh'][0], p_picture, skip)
                        for skip in (0, 12)
                    ]
                    for key, p_picture in [('I', False), ('P_control', True)]
                }
                assert branch['I'] == branch['P_control']
                cases[name][f'{control}_batch_{position}'] = branch
        print(
            json.dumps(
                dict(
                    scope='Native row publication and backend SDMA commands. FIFO delivery, output space, bit cursor, and intermediate ring state are controlled.',
                    block_bases=RecordMachine(program, decode).diagnostics,
                    cases=cases,
                ),
                indent=2,
            )
        )


if __name__ == '__main__':
    main()
