"""GFX100S 2.13 AVC parameter-set writer, including the scalar hardware-bit-port model.

Records the native writes to the fixed-length and Exp-Golomb bit ports. Only
the bit packing, status/ready, and emulation prevention are modelled. The
original RASC instructions decide every H.264 syntax value.
"""

from rasc_frame_validation import LOAD_BASE, MASK32, signed
from rasc_level_selection import LevelMachine

WRITER = LOAD_BASE + 0x3D1AC


class BitPort:
    def __init__(self):
        self.bits = []
        self.calls = []
        self.control = 0

    def write(self, pc, cr, value):
        self.calls.append([pc, cr, value])
        if cr == 0x48:
            self.control = value & 2
            return
        if cr == 0x40:
            nbits = ((value >> 16) & 15) + 1
            code = (value & 0xFFFF) >> (16 - nbits)
        elif cr == 0xBC:
            if value not in (0x3FA, 0x3FB):
                raise ValueError(f'Unknown one-bit command {value:#x}')
            nbits, code = 1, value & 1
        elif cr in (0x41, 0x42):
            number = value
            if cr == 0x42:
                sval = signed(value)
                number = 2 * abs(sval) - (sval > 0)
            code = number + 1
            nbits = code.bit_length() * 2 - 1
        else:
            raise ValueError(f'Unknown bit port {cr:#x} at {pc:#x}')
        self.bits.extend((code >> i) & 1 for i in reversed(range(nbits)))

    def finish(self):
        if len(self.bits) % 8:
            raise ValueError('Native trailing bit writer did not finish on a byte boundary')
        raw = bytes(sum(self.bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(self.bits), 8))
        if raw[0] & 31 not in (7, 8):
            raise ValueError('Expected one length-delimited SPS or PPS without a start code')
        out = bytearray(raw[:1])
        zeros = 0
        for value in raw[1:]:
            if self.control and zeros == 2 and value < 4:
                out.append(3)
                zeros = 0
            out.append(value)
            zeros = zeros + 1 if value == 0 else 0
        return bytes(out)


class WriterMachine(LevelMachine):
    def __init__(self, program, decode):
        super().__init__(program, decode)
        self.port = BitPort()
        self.regs = {f'r{i}': 0 for i in range(14)}
        self.regs.update(sp=0x640000, lr=0)
        self.special = {}
        # These are the original NAL header, fixed-bit writers, SPS/PPS body,
        # byte-alignment callbacks, and callback initialization in 2.13.
        for start, end in (
            (0x1BEB, 0x1C4F),
            (0x1F18, 0x1F49),
            (0x2AA0, 0x2DBF),
            (0x2EAD, 0x2F16),
            (0x13BCA, 0x13CCC),
            (0x13CD1, 0x13D74),
            (0x13907, 0x13961),
            (0x141DF, 0x14219),
            (0x4B02, 0x4B7C),
            (0x13EEF, 0x13F22),
        ):
            pc = start
            while pc < end:
                size, asm = decode(pc)
                op, args = asm.split(maxsplit=1) if ' ' in asm else (asm, '')
                if op in ('mtcr', 'mfcr', 'andn', 'jsr'):
                    self.special[pc] = (op, args.split(','), pc + size)
                pc += size
            assert pc == end

    def execute(self, pc, stop):
        edges = set(self.special) | {stop}
        for _ in range(4096):
            if pc == stop:
                return
            if pc not in self.special:
                super().run(pc, edges)
                pc = self.exit_pc
                continue
            op, args, following = self.special[pc]
            reg = args[0]
            if op == 'jsr':
                self.regs['lr'] = following + LOAD_BASE
                following = self.value(reg) - LOAD_BASE
            elif op == 'andn':
                self.regs[reg] &= ~self.value(args[1]) & MASK32
            elif op == 'mfcr':
                assert self.value(args[1]) == 0x48
                self.regs[reg] = 1 | self.port.control | ((len(self.port.bits) % 8) << 4)
            else:
                self.port.write(pc, self.value(args[1]), self.value(reg))
            pc = following
        raise RuntimeError('SPS/PPS replay exceeded the instruction-boundary budget')


def emit_avc_parameter_sets(program, decode, job_payload, descriptor, *, trace=False):
    """Consume the original 0xB4 queue payload and the pointed 64-byte source descriptor.

    A callback at +0x13EEF installs the native bit writer. Two free 4K output
    buffers, ready devices and empty output queues are explicit controls. Each result is an EBSP NAL
    including 0x67/0x68, without an Annex B start code or transport length.
    """
    m = WriterMachine(program, decode)
    assert len(job_payload) == 0xB4 and len(descriptor) == 64
    for off, b in enumerate(job_payload):
        m.put(WRITER + 0x2C + off, 1, b)
    geometry = m.get(WRITER + 0x58, 4)
    for off, b in enumerate(descriptor):
        m.put(geometry + off, 1, b)
    assert m.get(WRITER + 0x8C, 1) & 3 == 3 and m.get(WRITER + 0x48, 1) == 16
    m.regs['r11'] = WRITER
    # Native initial callback selection, then its choice of the SPS/PPS worker.
    m.execute(0x13EEF, 0x13F22)
    m.regs['r0'] = WRITER
    assert m.get(WRITER, 4) == LOAD_BASE + 0x13D44
    m.execute(0x13D44, 0x13D74)
    assert m.get(WRITER, 4) == LOAD_BASE + 0x2AA0

    # Two fresh output entries and an awake output DMA engine. Only the MMIO
    # transfer and resulting bit count are supplied by this model.
    for off in range(4, 0x2C):
        m.put(WRITER + off, 1, 0)
    m.put(0xFF000AEC, 1, 2)
    m.put(0xFF000AED, 1, 0)
    m.put(0xFF000AEB, 1, 0)
    m.put(LOAD_BASE + 0x3D2A8 + 0x28, 2, 0)
    m.put(LOAD_BASE + 0x3D2A8 + 0x24, 4, 0)
    result = {}
    for index, (name, stop) in enumerate((('sps', 0x2D15), ('pps', 0x2DB7))):
        m.port = BitPort()
        output = 0xFF000AF0 + 52 * index
        for off in range(52):
            m.put(output + off, 1, 0)
        m.put(output + 0x14, 4, 4096)
        m.put(output + 0x20, 4, 0x710000 + index * 4096)
        m.regs.update(r0=WRITER, lr=LOAD_BASE + 0x730000, sp=0x640000)
        m.execute(0x2AA0, 0x1399F)
        # +0x1399F starts the actual DMA engine. A ready engine reports
        # 4096 bytes for the subsequent native +0x141DF space predicate.
        m.put(0xFF021030, 4, 32)
        m.put(0xFF021464, 4, 4096)
        m.put(0xFF021A24, 4, 0)
        assert m.get(WRITER + 0x18, 4) == 4
        m.execute(m.regs['lr'] - LOAD_BASE, stop)
        nal = m.port.finish()
        result[name] = nal
        if trace:
            result[name + '_writes'] = list(m.port.calls)

        # Execute the original buffer flag store. Replace bit-DMA counter
        # reads with the number of bytes the register-port model just emitted.
        m.execute(stop, 0x1A8A)
        assert m.get(WRITER + 0x28, 4) == output
        m.regs['r0'] = 8 * (4 + len(nal))
        m.execute(m.regs['lr'] - LOAD_BASE, 0x13CE3)
        # Flush supplies a 32-bit-word-rounded cursor. The native adjustment
        # just after +0x13CF9 removes the unused bytes in the final word.
        byte_count = len(nal) + 4
        m.put(WRITER + 0x18, 4, (byte_count + 3) & ~3)
        m.regs.update(r12=(byte_count % 4) * 8, r11=0)
        m.execute(0x13CF9, 0x1A48)
        prefix = m.get(m.regs['r1'], 4)
        assert (m.regs['r2'], m.regs['r3']) == (4, 0)
        tag = m.get(output + 8, 8)
        byte_offset = m.get(output + 0x18, 4)
        assert tag == int.from_bytes(job_payload[0x40:0x48], 'little') and byte_offset == 0
        flags = m.get(output + 0x10, 4)
        returned = m.get(output + 0x1C, 4)
        assert (prefix, returned, flags) == (len(nal), byte_count, 0x480)
        # The external output-memory copy and final DMA wait are assumed complete.
        m.execute(0x13D28, 0x2EE7)
        if trace:
            result[name + '_output'] = dict(
                slot=index,
                buffer_address=m.get(output + 0x20, 4),
                user_tag=tag,
                byte_offset=byte_offset,
                software_flags=flags,
                filled_bytes=returned,
                length_value=prefix,
            )
    return result


def crop_controls(program, decode, full_job, full_descriptor):
    """Keep the selected full-height job and change exactly one width/height input per control."""
    import struct

    height_offset = 0xA8 - 0x2C
    assert struct.unpack_from('<H', full_job, height_offset) == (2912,)
    assert struct.unpack_from('<H', full_descriptor, 0x10) == (3882,)
    wider = bytearray(full_descriptor)
    struct.pack_into('<H', wider, 0x10, 3888)
    shorter = bytearray(full_job)
    struct.pack_into('<H', shorter, height_offset, 2906)
    cases = {}
    for key, job, desc in (
        ('width_only_3888', full_job, wider),
        ('height_only_2906', shorter, full_descriptor),
    ):
        cases[key] = emit_avc_parameter_sets(program, decode, job, desc, trace=True)
    return cases
