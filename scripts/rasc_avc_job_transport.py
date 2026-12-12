"""GFX100S 2.13 AVC producer/consumer job copy with native queues and a synchronous DMA model."""

from hashlib import sha256

from rasc_frame_validation import LOAD_BASE, MASK32
from rasc_level_selection import LevelMachine

PRODUCER = LOAD_BASE + 0x4AC08
WRITER = LOAD_BASE + 0x3D1AC
ENCODER = LOAD_BASE + 0x461FC
STATE = LOAD_BASE + 0x3D2A8
QUEUE = 0xFF0003D4
DMA_REG = 0xFF021400
CORE = 0xFF02B000
POOL = 0x90000000


class JobTransport(LevelMachine):
    def __init__(self, program, decode):
        super().__init__(program, decode)
        self.regs = {f'r{i}': 0 for i in range(14)}
        self.regs.update(sp=0x640000, lr=0)
        self.dma = []
        self.queue_states = []

    def put(self, address, width, value):
        super().put(address, width, value)
        if QUEUE + 4 <= address < QUEUE + 12 and width == 1:
            self.queue_states.append((address - QUEUE - 4, value))
        if address == DMA_REG + 12:
            src = self.get(DMA_REG, 4)
            dst = self.get(DMA_REG + 8, 4)
            descriptor = self.get(DMA_REG + 4, 4)
            assert width == 4 and descriptor == value and value >> 24 == 1
            size = value & 0xFFFFFF
            # The hardware copies the requested number of bytes on descriptor commit.
            data = self.read_bytes(src, size)
            for i, x in enumerate(data):
                super().put(dst + i, 1, x)
            self.dma.append(
                dict(source=hex(src), destination=hex(dst), bytes=size, sha256=sha256(data).hexdigest())
            )

    def read_bytes(self, addr, n):
        return bytes(self.get(addr + i, 1) for i in range(n))

    def bounded_run(self, start, stop):
        # Spin-lock/interrupt controls use one idle core. The remaining special
        # instructions below are scalar scratch-buffer selection and word alignment.
        special = {0x11CE1, 0x11D1A, 0x11D2A, 0x11D8E, 0x11DDB, 0x11411, 0x11429, 0x11433}
        pc = start
        while pc != stop:
            super().run(pc, special | {stop})
            pc = self.exit_pc
            if pc == stop:
                return
            length, asm = self.decode(pc)
            op, args = asm.split(maxsplit=1)
            reg, _, operand = args.partition(',')
            if op == 'mfcr' and operand == '0x12':
                self.regs[reg] = 0
            elif op == 'clri':
                self.regs[reg] = 0
            elif op == 'seti' or (op == 'mtcr' and operand == '0xe'):
                pass
            elif op == 'xor':
                self.regs[reg] ^= int(operand, 0)
            elif op == 'andn':
                self.regs[reg] &= ~int(operand, 0) & MASK32
            else:
                raise ValueError(f'Unexpected control at {pc:#x}: {asm}')
            pc += length


def transport_job(program, decode, source_bytes):
    """Return writer context prefix through copied payload, and the original MMIO/queue trace.

    source_bytes starts at the producer's +8 and must include its native uint16 length.
    """
    source_bytes = bytes(source_bytes)
    n = len(source_bytes)
    assert n == 0xB4 and int.from_bytes(source_bytes[:2], 'little') == n
    m = JobTransport(program, decode)
    # Initial allocator output, an idle DMA engine, a single core and one empty 8-entry ring.
    for addr, size, value in [
        (CORE, 4, 0),
        (CORE + 0x38, 4, 0),
        (0xFF021004, 4, 0),
        (LOAD_BASE + 0x3D100, 4, 0),
        (ENCODER + 0x44, 4, 0),
        (ENCODER + 0x496C, 4, 0),
    ]:
        m.put(addr, size, value)
    for i in range(16):
        m.put(QUEUE + i, 1, 8 if i == 14 else 0)
    m.queue_states.clear()
    m.regs['r0'] = POOL
    m.run(0x8048, 0x805E)
    m.run(0x0FE8, 0x1007)
    assert m.get(ENCODER + 0x4C, 4) == PRODUCER + 8
    for i, x in enumerate(source_bytes):
        m.put(PRODUCER + 8 + i, 1, x)
    # Native writer initialization sets task entry and returns destination prefix+0x2c.
    for i in range(0x2C + n):
        m.put(WRITER + i, 1, 0)
    m.regs['r13'] = WRITER
    m.run(0x19A2, 0x19B6)
    m.regs['r12'] = STATE
    m.run(0x7FF4, 0x7FF6)
    assert m.get(STATE + 0x10, 4) == WRITER + 0x2C and m.get(WRITER, 4) == LOAD_BASE + 0x13E44
    m.run(0x1787C, 0x17887)
    m.regs.update(r0=QUEUE, r13=ENCODER)
    m.bounded_run(0x17B3F, 0x17B72)
    slot = m.regs['r11']
    assert slot < 8 and m.get(QUEUE + 4 + slot, 1) == 2
    ring_address = m.get(QUEUE + 0x14 + slot * 8, 4)
    assert m.get(QUEUE + 0x10 + slot * 8, 4) == n
    assert m.read_bytes(ring_address, n) == source_bytes
    # The native receiver touches aligned cache lines before the copy. Unused RAM is initialized.
    for ptr in range(LOAD_BASE + 0x3CCF4, 0x3E300, 128):
        for i in range(4):
            m.memory.setdefault(ptr + i, 0)
    m.regs.update(r13=STATE, r7=m.get(STATE + 0x10, 4))
    m.bounded_run(0x13F79, 0x1401F)
    assert m.regs['r9'] == slot and m.get(QUEUE + 4 + slot, 1) == 0
    assert m.queue_states == [(slot, 1), (slot, 2), (slot, 1), (slot, 0)]
    result = m.read_bytes(WRITER, 0x2C + n)
    assert result[0x2C:] == source_bytes
    assert [d['bytes'] for d in m.dma] == [64, 64, 52, 64, 64, 52]
    return result, dict(
        queue_slot=slot,
        queue_states=[s for _, s in m.queue_states],
        producer_payload=hex(PRODUCER + 8),
        shared_payload=hex(ring_address),
        writer_payload=hex(WRITER + 0x2C),
        payload_bytes=n,
        sha256=sha256(source_bytes).hexdigest(),
        dma_transfers=m.dma,
        writer_callback=hex(m.get(WRITER, 4) - LOAD_BASE),
    )
