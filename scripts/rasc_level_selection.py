"""Run scalar instructions between verified GFX100S encoder level-selection boundaries."""

from rasc_frame_validation import LOAD_BASE, MASK32, signed


class LevelMachine:
    """ROM and explicitly initialized work memory. Register PC values are program-relative."""

    def __init__(self, program, decode):
        self.program = program
        self.decode = decode
        self.regs = {}
        self.memory = {}
        self.instructions = 0
        self.carry = 0

    def put(self, address, width, value):
        if LOAD_BASE <= address < LOAD_BASE + len(self.program):
            raise ValueError(f'Unexpected write to firmware at {address:#x}')
        for i in range(width):
            self.memory[address + i] = (value >> (8 * i)) & 0xFF

    def get(self, address, width):
        off = address - LOAD_BASE
        if 0 <= off <= len(self.program) - width:
            return int.from_bytes(self.program[off : off + width], 'little')
        return int.from_bytes(bytes(self.memory[address + i] for i in range(width)), 'little')

    def value(self, arg):
        if arg in self.regs:
            return self.regs[arg]
        return int(arg, 0)

    def jump(self, dest, next_pc):
        if not dest.startswith('<skip '):
            return int(dest, 0)
        for _ in range(int(dest.split()[1])):
            n, _ = self.decode(next_pc)
            next_pc += n
        return next_pc

    def run(self, start, stop, watch=(), budget=4096):
        stops = {stop} if isinstance(stop, int) else set(stop)
        pc = start
        records = []
        for _ in range(budget):
            if pc in stops:
                self.exit_pc = pc
                return records
            n, asm = self.decode(pc)
            op, text = asm.strip().split(maxsplit=1)
            args = [s.strip() for s in text.replace('[', '').replace(']', '').split(',')]
            reg = args[0]
            if pc in watch:
                records.append((pc, asm, self.regs.copy()))
            self.instructions += 1
            nxt = pc + n
            if op in ('ld', 'ldh', 'ldb', 'st', 'sth', 'stb'):
                width = {'ld': 4, 'ldh': 2, 'ldb': 1, 'st': 4, 'sth': 2, 'stb': 1}[op]
                addr = (self.value(args[1]) + self.value(args[2])) & MASK32
                if op.startswith('ld'):
                    self.regs[reg] = self.get(addr, width)
                else:
                    self.put(addr, width, self.value(reg))
            elif op in ('mov', 'movw', 'movh', 'movn', 'lpc'):
                v = self.value(args[1])
                if op == 'lpc':
                    v += LOAD_BASE
                elif op == 'movn':
                    v = ~v
                elif op == 'movh':
                    v *= 2
                elif op == 'movw':
                    v *= 4
                self.regs[reg] = v & MASK32
            elif op in ('add', 'adc', 'sub', 'rsb', 'and', 'andn', 'xor', 'or', 'mul', 'lsl', 'lsr', 'asr'):
                a, b = self.value(reg), self.value(args[1])
                if op in ('add', 'adc'):
                    a += b + (self.carry if op == 'adc' else 0)
                    self.carry = int(a > MASK32)
                elif op == 'sub':
                    a -= b
                elif op == 'rsb':
                    a = b - a
                elif op == 'and':
                    a &= b
                elif op == 'andn':
                    a &= ~b
                elif op == 'xor':
                    a ^= b
                elif op == 'or':
                    a |= b
                elif op == 'mul':
                    a *= b
                elif op == 'lsl':
                    a <<= b & 31
                elif op == 'lsr':
                    a >>= b & 31
                else:
                    a = signed(a) >> (b & 31)
                self.regs[reg] = a & MASK32
            elif op in ('zexth', 'zextb', 'not'):
                a = self.value(reg)
                self.regs[reg] = (~a if op == 'not' else a & (0xFFFF if op == 'zexth' else 255)) & MASK32
            elif op in ('beq', 'bne', 'bhs', 'blo', 'bls', 'blt', 'ble', 'bge', 'bteq', 'btne'):
                a = self.value(reg)
                b = self.value(args[1]) if len(args) == 3 else 0
                take = {
                    'beq': a == b,
                    'bne': a != b,
                    'bhs': a >= b,
                    'blo': a < b,
                    'bls': a <= b,
                    'blt': signed(a) < signed(b),
                    'ble': signed(a) <= signed(b),
                    'bge': signed(a) >= signed(b),
                    'bteq': (a & b) == 0,
                    'btne': (a & b) != 0,
                }[op]
                if take:
                    nxt = self.jump(args[-1], nxt)
            elif op == 'dbne':
                self.regs[reg] = (self.value(reg) - 1) & MASK32
                if self.regs[reg]:
                    nxt = self.jump(args[1], nxt)
            elif op in ('br', 'bsr', 'jmp'):
                if op == 'bsr':
                    self.regs['lr'] = nxt + LOAD_BASE
                nxt = self.value(reg) - (LOAD_BASE if op == 'jmp' else 0)
            elif op in ('push', 'pop', 'popr') and reg.endswith('-r14'):
                first = reg.split('-')[0]
                names = [f'r{i}' for i in range(14 if first == 'lr' else int(first[1:]), 14)] + ['lr']
                if op == 'push':
                    self.regs['sp'] -= 4 * len(names)
                    for idx, name in enumerate(names):
                        self.put(self.regs['sp'] + 4 * idx, 4, self.value(name))
                else:
                    for idx, name in enumerate(names):
                        self.regs[name] = self.get(self.regs['sp'] + 4 * idx, 4)
                    self.regs['sp'] += 4 * len(names)
                    if op == 'popr':
                        nxt = self.regs['lr'] - LOAD_BASE
            else:
                raise ValueError(f'Unsupported instruction {pc:#x} {asm}')
            pc = nxt
        raise ValueError(f'Instruction budget exceeded at {pc:#x}')
