"""Interpret the 2.13 RASC input-buffer validation paths using Arm's instruction decoder.

PC offsets in the output are relative to the codec program. Only the input message,
a private stack and the read-only capabilities word are provided. Unhandled
instructions, uninitialised reads and unsupported accesses stop the replay.
"""

from struct import unpack_from


LOAD_BASE = 0x1000
MESSAGE = LOAD_BASE + 0x3931C
STACK = 0x1000000
CAPABILITIES = 0xFF02B074
MASK32 = (1 << 32) - 1
PATHS = {
    'H.264': (
        0x17F24,
        0x182C4,
        0x0D11,
        {
            0x18051: 'visible_width_limit',
            0x1805F: 'visible_height_limit',
            0x18233: 'plane_stride',
            0x1829C: 'declared_max_width',
            0x182A8: 'declared_max_height',
        },
    ),
    'H.265': (
        0x72F8,
        0x7523,
        0x0E58,
        {
            0x7383: 'visible_width_limit',
            0x738B: 'visible_height_limit',
            0x7EEA: 'plane_stride',
            0x7F36: 'declared_max_width',
            0x7F3C: 'declared_max_height',
        },
    ),
}


def signed(value):
    return value if value < 0x80000000 else value - (1 << 32)


class FrameValidator:
    def __init__(self, packet, program, decode, capability):
        self.program = program
        self.packet = packet
        self.decode = decode
        self.capability = capability
        self.regs = {'sp': STACK}
        self.stack_words = {}
        self.packet_reads = set()

    def value(self, operand):
        if operand in self.regs:
            return self.regs[operand]
        return int(operand, 0)

    def read(self, address, width):
        if address == CAPABILITIES and width == 4:
            return self.capability
        if MESSAGE <= address and address + width <= MESSAGE + len(self.packet):
            offset = address - MESSAGE
            self.packet_reads.add(offset)
            return int.from_bytes(self.packet[offset : offset + width], 'little')
        if address in self.stack_words and width == 4:
            return self.stack_words[address]
        if LOAD_BASE <= address and address + width <= LOAD_BASE + len(self.program):
            offset = address - LOAD_BASE
            return int.from_bytes(self.program[offset : offset + width], 'little')
        raise ValueError(f'Unsupported {width}-byte read at {address:#x}')

    def jump_target(self, arg, next_pc):
        if arg.startswith('<skip '):
            for _ in range(int(arg.split()[1])):
                length, _ = self.decode(next_pc)
                next_pc += length
            return next_pc
        return int(arg, 0)

    def run(self, codec):
        pc, success, error, watch = PATHS[codec]
        checks = []
        for count in range(512):
            if pc in (success, error):
                diagnostic = None
                if pc == error:
                    offset = self.regs['r1'] - LOAD_BASE
                    if not 0 <= offset < len(self.program):
                        raise ValueError(f'Diagnostic outside program at {offset:#x}')
                    end = self.program.index(b'\0', offset)
                    diagnostic = self.program[offset:end].decode('ascii')
                return dict(
                    accepted=pc == success,
                    exit_pc=hex(pc),
                    diagnostic=diagnostic,
                    checks=checks,
                    instructions=count,
                    packet_read_offsets=sorted(self.packet_reads),
                )
            length, asm = self.decode(pc)
            op, operand_text = asm.strip().split(maxsplit=1)
            args = [s.strip() for s in operand_text.replace('[', '').replace(']', '').split(',')]
            next_pc = pc + length
            if op in ('ld', 'ldh', 'st'):
                address = (self.value(args[1]) + self.value(args[2])) & MASK32
                if op == 'st':
                    if not STACK <= address <= STACK + 0x100 or address % 4:
                        raise ValueError(f'Unexpected stack write at {address:#x}')
                    self.stack_words[address] = self.value(args[0])
                else:
                    self.regs[args[0]] = self.read(address, 4 if op == 'ld' else 2)
            elif op in ('mov', 'movh', 'movw', 'movn', 'lpc'):
                value = self.value(args[1])
                if op == 'movn':
                    value = ~value
                elif op == 'lpc':
                    value += LOAD_BASE
                elif op in ('movh', 'movw'):
                    value *= 2 if op == 'movh' else 4
                self.regs[args[0]] = value & MASK32
            elif op in ('add', 'and', 'mul', 'lsr'):
                a, b = self.value(args[0]), self.value(args[1])
                if op == 'add':
                    a += b
                elif op == 'mul':
                    a *= b
                elif op == 'and':
                    a &= b
                else:
                    a >>= b
                self.regs[args[0]] = a & MASK32
            elif op in ('bsr', 'br', 'jmp'):
                if op == 'bsr':
                    self.regs['lr'] = next_pc + LOAD_BASE
                next_pc = self.value(args[0]) - (LOAD_BASE if op == 'jmp' else 0)
            elif op in ('beq', 'bne', 'blo', 'bhs', 'bls', 'ble', 'blt', 'bteq', 'btne'):
                a = self.value(args[0])
                b = self.value(args[1]) if len(args) == 3 else 0
                taken = {
                    'beq': a == b,
                    'bne': a != b,
                    'blo': a < b,
                    'bhs': a >= b,
                    'bls': a <= b,
                    'ble': signed(a) <= signed(b),
                    'blt': signed(a) < signed(b),
                    'bteq': (a & b) == 0,
                    'btne': (a & b) != 0,
                }[op]
                if taken:
                    next_pc = self.jump_target(args[-1], next_pc)
                if pc in watch:
                    checks.append(
                        dict(
                            check=watch[pc],
                            pc=hex(pc),
                            op=op,
                            lhs=a,
                            rhs=b,
                            branch_taken=taken,
                            next_pc=hex(next_pc),
                        )
                    )
            else:
                raise ValueError(f'Unsupported RASC instruction at {pc:#x}: {asm}')
            pc = next_pc
        raise ValueError('Frame validator did not reach a declared endpoint')


def run_validation(codec, packet, program, decode, *, capability=0):
    """Check a Y0L2 message body, from format dispatch to handoff or the firmware diagnostic."""
    if len(packet) != 0x48 or unpack_from('<H', packet, 0x18)[0] != 0x121:
        raise ValueError('Expected a 72-byte GFX100S Y0L2 frame message')
    return FrameValidator(packet, program, decode, capability).run(codec)
