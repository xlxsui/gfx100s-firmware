"""Two concurrent jobs from the native state-2 0x126E receive and allocation path.

The kernel buffer allocator supplies two distinct RAM blocks and the worker
dispatcher uses the ROM job list, copy, predecessor pointer and message wrappers.
The fixture supplies two full-height descriptors at the 0x126E metadata boundary.
Context template +0xCDA=5 and runtime settings for the native route selector are diagnostic choices.
Image processing functions, device work, and OS scheduling are modeled.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from replay_worker_returns import Replay, CTX, EVENTS, STACK, ADDRESSES
from replay_movie_events import read_segments_and_profile

JOBS = (0x71000000, 0x71010000)
CONTROL, OWNER = 0x71020000, 0x71030000


class Jobs(Replay):
    def __init__(self, segments, processing_result):
        super().__init__(segments, processing_result)
        self.cpu.mem_map(JOBS[0], 0x50000)
        self.contexts = set(JOBS)
        self.put(0x02F3BDEC, 'I', CONTROL)
        self.put(0x02F8CC8C, 'I', OWNER)
        self.put(OWNER + 0x16430, 'I', CTX)
        # The template field and global setting are supplied separately. Their
        # common live-camera source has not been identified.
        self.put(0x02D6A7B5, 'B', 3)
        self.put(CONTROL + 0xF48, 'B', 3)
        self.put(0x01B1DADC + 0x416, 'B', 5)
        self.call(0x0232CB30, r0=1)
        route = self.read('r0')
        assert route == 4
        self.put(CONTROL + 0xF49, 'B', route)
        self.timeline.append(
            dict(event='native_route_selector', runtime_setting=5, mode_group=3, route=route)
        )
        self.put(0x02FDB750, 'II', 0xFFFFFFFF, 0xFFFFFFFF)
        stubs = {0x023120D8: 0, 0x023120C8: 0, 0x012B7254: 0, 0x022A9490: 0, 0x022AB2C4: 0}
        self.simple.update(stubs)
        for pc in (*stubs, 0x0232DFFC):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)

    def hook(self, cpu, pc, size, data):
        if pc == 0x02294CDC and self.read('r0') == 0:
            p = self.read('r3')
            index = (p - 0x02FDB778) // 0x68
            assert index in (0, 1)
            self.put(p, 'H', 1)
            self.put(p + 0x10, 'Q', JOBS[index])
            self.timeline.append(dict(event='job_allocator_supplies_ram', job=index, ctx=hex(JOBS[index])))
            cpu.reg_write(self.reg('r0'), 1)
            cpu.reg_write(self.reg('pc'), self.read('lr'))
        elif pc == 0x0232DFFC:
            ctx, event = self.read('r4'), self.read('r5')
            (slot,) = self.get(event, 'I')
            (addr,) = self.get(event + 8, 'Q')
            assert ctx == JOBS[slot] and self.get(ctx + 0x7A04, 'I') == (slot,)
            d = bytearray(48)
            struct.pack_into('<Q', d, 8, addr)
            struct.pack_into('<4I', d, 0x18, 7936 * 2912, 7936, 7764, 2912)
            self.cpu.mem_write(ctx + 0x38, bytes(d))
            self.timeline.append(
                dict(
                    event='native_receive_slot_store_then_fixture_descriptor',
                    ctx=hex(ctx),
                    slot=slot,
                    address=hex(addr),
                    inherited_cda=self.get(ctx + 0xCDA, 'B')[0],
                )
            )
            cpu.reg_write(self.reg('pc'), 0x0232E284)  # 126E receive epilogue
        else:
            super().hook(cpu, pc, size, data)

    def accept_and_enqueue(self, slot):
        self.task = 0x20
        self.outgoing = []
        event = EVENTS + 0x1000 + slot * 0x1000
        self.put(event, 'I', slot)
        self.put(event + 8, 'Q', ADDRESSES[slot])
        self.put(STACK, 'I', event)
        # Adjacent call sites of the state-2 branch, originally entered with
        # the 126E 64-byte receive envelope staged in r0-r3 and on stack.
        self.call(0x02343380, 0x02343388, r0=0x126E, r1=0, r2=0, r3=0)
        (msg,) = self.outgoing
        self.outgoing = []
        (ctx,) = struct.unpack_from('<I', msg[3])
        assert msg[0] == 0x1298 and ctx == JOBS[slot]
        previous = self.get(ctx + 0xC954, 'I')[0]
        assert previous == (0 if slot == 0 else JOBS[0])
        self.timeline.append(
            dict(
                event='native_job_state',
                slot=slot,
                ctx=hex(ctx),
                previous=hex(previous),
                job_id=self.get(0x02FDB764 + slot * 0x68, 'I')[0],
                native_sequence=self.get(ctx + 0xC8E8, 'I')[0],
                mode_class=self.get(ctx + 0xCDA, 'B')[0],
            )
        )
        for mid in (0x1299, 0x129A, 0x129E):
            (msg,) = self.dispatch(msg)
            assert msg[0] == mid and struct.unpack_from('<I', msg[3])[0] == ctx
        return msg


def test(segments, processing_result):
    run = Jobs(segments, processing_result)
    a = run.accept_and_enqueue(0)
    (ra,) = run.dispatch(a)
    assert ra[0] == 0x129F
    b = run.accept_and_enqueue(1)
    (rb,) = run.dispatch(b)
    assert rb[0] == 0x129F
    states = []
    for expected, msg in ((0, ra), (1, rb)):
        ret, meta = run.dispatch(msg)
        assert ret[0] == 0x158F and struct.unpack('<I', ret[3]) == (expected,) and meta[0] == 0x12A0
        run.release(ret)
        states.append(run.states())
    assert states == [[[0, 0, 0], [4, 16, 1]], [[0, 0, 0], [0, 0, 0]]]
    assert run.next_free() == 0
    return dict(processing_result=processing_result, trace=run.timeline)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', required=True, type=Path)
    segments, _ = read_segments_and_profile(p.parse_args().dat)
    print(json.dumps([test(segments, 1), test(segments, 0)], indent=2))
