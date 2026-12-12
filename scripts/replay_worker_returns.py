"""GFX100S 2.13 recorder worker dispatch with copied RTOS messages at task boundaries.

Run with --dat GXUP0004.DAT.
The CPU runs the original dispatcher, message producers, slot loads, release and
selector. Image helpers and hardware work are stubbed; no timing or pixels measured.
Held references, two descriptors and the inter-task receive order are controls.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from unicorn import arm_const as arm
from replay_movie_events import read_segments_and_profile

ORIGIN = 0x70000000
CTX, EVENTS, SLOTS, DATA = (ORIGIN + n for n in (0x4000, 0x14000, 0x18000, 0x1A000))
STACK, STOP = ORIGIN + 0x45000, ORIGIN + 0x4F000
ADDRESSES = (0x60000000, 0x62000000)
DESC_BYTES = 48
RECV, SEND = 0x012B6EE8, 0x012B6C9C
CALLBACK_A, CALLBACK_B, CALLBACK_SIDE = (ORIGIN + n for n in (0x30000, 0x30004, 0x30008))


class Replay:
    def __init__(self, segments, processing_result=1):
        self.processing_result = processing_result
        self.contexts = {CTX}
        self.cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        self.cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
        for start, size in [(0x40000, 0x20000), (0x1000000, 0x2A00000), (ORIGIN, 0x50000)]:
            self.cpu.mem_map(start, size)
        for start, data in segments.items():
            self.cpu.mem_write(start, data)
        self.inbox = None
        self.task = 0x20
        self.outgoing = []
        self.timeline = []
        self.current_message = None
        self.put(0x034E99F8, 'I', 0x4F)
        self.put(0x035059C0, 'B', 1)
        self.put(0x02DA5730, 'II', 2, SLOTS)
        self.put(CTX + 0xCDA, 'B', 5)
        for i in (0, 1):
            self.put(SLOTS + 64 * i + 0x18, 'Q', ADDRESSES[i])
            self.put(SLOTS + 64 * i + 0x30, 'B', 4)
            self.put(SLOTS + 64 * i + 0x34, 'I', 0x10)
            self.put(SLOTS + 64 * i + 0x38, 'B', 1)
        for offs in (0x7880, 0x78C0, 0x7900, 0x7940, 0x7980, 0x79C0):
            self.put(CTX + offs, 'H', 1)
        self.put(CTX + 0x79C0 + 8 + 8, 'Q', DATA)
        self.put(CTX + 0xC380, 'I', DATA)
        # These helpers perform processing, tracing, synchronization and allocation.
        # Only worker control flow, queue packing, slot bookkeeping, and selector run natively.
        self.simple = {
            0x02338310: 0,
            0x02337E4C: 0,
            0x02338138: 0,
            0x02337138: 0,
            0x022918AC: 1,
            0x02293C0C: 0,
            0x02312A94: 0,
            0x0229BDD4: 0,
            0x02294ED0: 1,
            0x023367D0: 0,
            0x0229C424: 0,
            0x0229F468: 0,
            0x0229F78C: 0,
            0x022B4638: 0,
            0x022B290C: 0,
            0x02312128: 0,
            0x025B52B8: 0,
            0x01328EE4: 0,
            0x01328F1C: 0,
            CALLBACK_A: 0,
            CALLBACK_B: 0,
            CALLBACK_SIDE: 0,
        }
        for pc in (*self.simple, 0x02311548, 0x02294CDC, 0x0229BE90, 0x012B6094, RECV, SEND):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)

    def put(self, p, fmt, *values):
        self.cpu.mem_write(p, struct.pack('<' + fmt, *values))

    def get(self, p, fmt):
        return struct.unpack('<' + fmt, self.cpu.mem_read(p, struct.calcsize('<' + fmt)))

    def reg(self, name):
        return getattr(arm, 'UC_ARM_REG_' + name.upper())

    def read(self, name):
        return self.cpu.reg_read(self.reg(name))

    def call(self, addr, end=STOP, **regs):
        for key, value in dict(sp=STACK, lr=STOP, **regs).items():
            self.cpu.reg_write(self.reg(key), value)
        try:
            self.cpu.emu_start(addr, end, count=50000)
        except unicorn.UcError as e:
            raise RuntimeError(f'PC={self.read("pc"):#x} starting {addr:#x}') from e
        assert self.read('pc') == end or self.read('pc') == RECV, (hex(addr), hex(self.read('pc')))

    def hook(self, cpu, pc, size, data):
        ret = 0
        if pc == RECV:
            if self.inbox is None:
                cpu.emu_stop()
                return
            msg, src, dst, payload = self.inbox
            assert self.read('r0') == self.task == dst
            self.inbox = None
            p = self.read('r1')
            (ptr,) = self.get(p + 8, 'I')
            self.put(p, 'HBBI', msg, src, dst, len(payload))
            self.cpu.mem_write(ptr, payload)
            self.current_message = msg
        elif pc == SEND:
            msg, src, dst, length, ptr = self.get(self.read('r1'), 'HBBII')
            assert src == self.task and dst == self.read('r0')
            payload = bytes(cpu.mem_read(ptr, length))
            self.outgoing.append((msg, src, dst, payload))
            item = dict(
                event='send', pc=hex(self.read('lr') - 4), from_task=hex(src), to_task=hex(dst), msg=hex(msg)
            )
            if msg == 0x158F:
                item.update(slot=struct.unpack('<I', payload)[0])
            else:
                ctx, _, callback, flags = struct.unpack_from('<4I', payload)
                item.update(ctx=hex(ctx), callback=hex(callback), flags=hex(flags & 0xFFFF))
            self.timeline.append(item)
        elif pc == 0x012B6094:
            ret = self.task
        elif pc == 0x02294CDC:
            self.put(self.read('r3'), 'H', 1)
            ret = 1
        elif pc == 0x0229BE90:
            ctx, p = self.read('r0'), self.read('r1')
            assert ctx in self.contexts and p == ctx + 0x38
            ret = self.processing_result
            (addr,) = self.get(p + 8, 'Q')
            pitch, row_bytes, rows = self.get(p + 0x1C, '3I')
            self.timeline.append(
                dict(
                    event='enter_processing_stub',
                    msg=hex(self.current_message),
                    ctx=hex(ctx),
                    address=hex(addr),
                    slot_at_call=self.get(ctx + 0x7A04, 'I')[0],
                    processing_result=ret,
                    pitch=pitch,
                    row_bytes=row_bytes,
                    rows=rows,
                )
            )
        elif pc == 0x02311548:
            ptr = self.read('r0')
            msg = bytes(cpu.mem_read(ptr, 64)).split(b'\x00')[0].decode('ascii', 'replace')
            raise RuntimeError(f'unexpected diagnostic at {self.read("lr") - 4:#x}: {msg}')
        else:
            ret = self.simple[pc]
        cpu.reg_write(self.reg('r0'), ret)
        cpu.reg_write(self.reg('pc'), self.read('lr'))

    def accept(self, slot):
        # Replay the receiver's 126E slot-field assignment, then supply the
        # synthetic 48-byte full-height descriptor directly at the worker input.
        env, event = EVENTS, EVENTS + 0x200 + slot * 0x100
        self.put(env, 'H', 0x126E)
        self.put(env + 0x10, 'I', event)
        self.put(event, 'I', slot)
        self.put(event + 8, 'Q', ADDRESSES[slot])
        self.call(0x0232DF88, 0x0232DFFC, r0=CTX, r1=env, r2=0)
        assert self.get(CTX + 0x7A04, 'I') == (slot,)
        descriptor = bytearray(DESC_BYTES)
        struct.pack_into('<Q', descriptor, 8, ADDRESSES[slot])
        struct.pack_into('<4I', descriptor, 0x18, 7936 * 2912, 7936, 7764, 2912)
        self.cpu.mem_write(CTX + 0x38, bytes(descriptor))
        self.timeline.append(
            dict(event='126e_slot_store_then_supplied_descriptor', slot=slot, address=hex(ADDRESSES[slot]))
        )

    def start(self, slot, with_side_branch=False):
        self.task = 0x22
        callback = (CALLBACK_A, CALLBACK_B)[slot]
        self.put(STACK, 'I', callback)
        self.call(0x02336170, r0=CTX, r1=0, r2=callback, r3=CALLBACK_SIDE if with_side_branch else 0)
        assert self.outgoing[-1][0] == 0x129A
        return self.outgoing.pop()

    def dispatch(self, msg):
        self.outgoing.clear()
        self.inbox = msg
        self.task = msg[2]
        self.call(0x02338674, r0=self.task)
        assert self.inbox is None
        return self.outgoing.copy()

    def release(self, msg):
        ident, _, dest, payload = msg
        assert (ident, dest) == (0x158F, 0x4F) and len(payload) == 4
        self.put(0x035059BC, 'I', EVENTS + 0x400)
        self.cpu.mem_write(EVENTS + 0x410, payload)
        self.call(0x024CD654)
        idx = struct.unpack('<I', payload)[0]
        self.timeline.append(dict(event='158f_received', slot=idx, states=self.states()))

    def states(self):
        return [
            [self.get(SLOTS + 64 * i + v, t)[0] for v, t in [(0x30, 'B'), (0x34, 'I'), (0x38, 'B')]]
            for i in (0, 1)
        ]

    def next_free(self):
        self.call(0x024D0C00, r0=0xFF)
        selected = self.read('r0')
        self.timeline.append(dict(event='native_free_search', selected=selected, states=self.states()))
        return selected


def exercise(segments, late=False, side=False, processing_result=1):
    run = Replay(segments, processing_result)
    run.accept(0)
    main = run.dispatch(run.start(0, side))
    assert [m[0] for m in main] == ([0x129E, 0x129B] if side else [0x129E])
    (raw,) = run.dispatch(main[0])
    assert raw[0] == 0x129F
    if late:
        run.accept(1)
    result = run.dispatch(raw)
    assert [m[0] for m in result] == ([0x12A0] if side else [0x158F, 0x12A0])
    if side:
        (msg,) = run.dispatch(main[1])
        assert msg[0] == 0x129C
        (msg,) = run.dispatch(msg)
        assert msg[0] == 0x129D
        result = run.dispatch(msg)
        assert [m[0] for m in result] == [0x158F]
    run.release(result[0])
    returned = struct.unpack('<I', result[0][3])[0]
    assert returned == int(late)
    if not late and not side:
        run.accept(1)
        (msg,) = run.dispatch(run.start(1))
        (msg,) = run.dispatch(msg)
        ret, _ = run.dispatch(msg)
        run.release(ret)
        assert run.states() == [[0, 0, 0], [0, 0, 0]]
    assert run.next_free() == int(late)
    return dict(
        conditional_interleaving=late,
        side_branch=side,
        processing_result=processing_result,
        trace=run.timeline,
    )


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, _ = read_segments_and_profile(parser.parse_args().dat)
    print(
        json.dumps(
            [
                exercise(segments),
                exercise(segments, late=True),
                exercise(segments, side=True),
                exercise(segments, processing_result=0),
            ],
            indent=2,
        )
    )
