"""Replay a blocked GFX100S YC producer up to its next same-surface resizer start.

The original ARM pool, consumer bookkeeping and device submission run with two
connected ARM instances. The full 64-byte holder crosses between them. Output
completion, co-consumer signals, scheduler, IRQ setup and MMIO are controlled.
No source-pixel transaction or camera timestamp is synthesized.
"""

import argparse
import json
from pathlib import Path
import struct

import unicorn
from replay_encoder_completion import Completion, JOB, RING, YC
from replay_encoder_pool import PoolRun, HOLDERS, RELEASE, TYPE, WAIT
from replay_movie_events import read_segments_and_profile
from replay_recorder_row_input import replay as recorder_input
from replay_worker_returns import CTX, STACK, STOP


class WaitingForSurface(Exception):
    pass


class Producer(PoolRun):
    def start_pool_check(self):
        super().start_pool_check()
        self.block_new = False
        self.track_device = False
        self.launch_trace = []
        self.cpu.mem_map(0xFFF7E000, 4096)
        self.resize_args = None
        for pc in (0x0005AFD8, 0x011E8DE4, 0x011E8BA8, 0x012B92F0, 0x022B7FFC, 0x022B80C8):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)

    def hook(self, cpu, pc, size, data):
        if getattr(self, 'block_new', False) and pc == WAIT:
            assert self.get(0x02FECD65, 'BB') == (TYPE, self.task)
            assert self.read('r0') == 0x10 and self.read('r2') == 0xFFFFFFFF
            self.block_new = False
            raise WaitingForSurface
        if getattr(self, 'track_device', False):
            if pc == 0x022B7FD8:
                self.resize_args = (self.desc(self.read('r2')), self.desc(self.read('r3')))
                return  # Execute the native wrapper prologue with the actual producer's arguments.
            if pc == 0x022B7FFC:
                # Successful reservation/configuration of the current resizer is a control.
                self.put(0x018BE8CC, 'B', 4)
                cpu.reg_write(self.reg('pc'), 0x022B8080)
                return
            if pc == 0x022B80C8:
                assert self.read('r0') == 0 and self.launch_trace[-1] == (0xFFF7E004, 1)
                # After the captured start request, stand in for device completion.
                cpu.reg_write(self.reg('r4'), 1)
                cpu.reg_write(self.reg('pc'), 0x022B81A4)
                return
            if pc == 0x0005AF90 and self.resize_args is not None:
                self.launch_trace.append((self.read('r0'), self.read('r1')))
                if self.read('r0') == 0xFFF7E004:
                    return  # Execute the native STR at 0x0005AF98 into a mapped register sink.
                return self.ret(0)
            if pc == 0x0005AFD8:
                assert self.read('r0') == 0xFFF7E004
                return self.ret(0)
            if pc in (0x011E8DE4, 0x011E8BA8, 0x012B92F0):
                return self.ret(0)
        return super().hook(cpu, pc, size, data)

    def resizer_start(self, expected):
        source, target = self.resize_args
        assert target['address'] == hex(expected)
        regs = dict(self.launch_trace)
        assert regs[0xFFF7E0D4] << 32 | regs[0xFFF7E0D8] == expected
        assert self.launch_trace[-1] == (0xFFF7E004, 1)
        return dict(
            source=source['address'],
            target=hex(expected),
            destination_hi_lo=[hex(regs[x]) for x in (0xFFF7E0D4, 0xFFF7E0D8)],
            start_write=[hex(x) for x in self.launch_trace[-1]],
        )


class Consumer(Completion):
    def hook(self, cpu, pc, size, data):
        if pc == RELEASE and getattr(self, 'native_clock', False):
            self.released_image = bytes(cpu.mem_read(self.read('r0'), 64))
        return super().hook(cpu, pc, size, data)


def setup(segments, profile, compact):
    prod = None
    frames, source_images = [], []

    def probe(segs, source, geometry, mode_class):
        nonlocal prod
        if prod is None:
            geometry = bytearray(geometry)
            if compact:
                for offset, value in ((0x100, 3882), (0x104, 2912), (0x108, 0), (0x110, 0)):
                    struct.pack_into('<I', geometry, offset, value)
            prod = Producer(segs, profile, 2, bytes(geometry), mode_class)
            if compact:
                for addr, value in ((0x0175A530, 3882), (0x0175A830, 2912)):
                    prod.put(addr + 4 * 66, 'I', value)
                for i in (0, 1):
                    prod.put(0x02725500 + i * 48 + 0x1C, 'I', 7936)
        source_images.append(bytes(source))
        i = len(frames)
        frames.append(prod.frame(source, i if compact else (0, 4)[i]))
        return dict(
            recc_input={k: frames[-1]['source'][k] for k in ('address', 'span', 'pitch', 'row_bytes', 'rows')}
        )

    recorder_input(segments, profile, 'A1_full_input_custom_geometry' if compact else 'stock_5E', probe=probe)
    prod.start_pool_check()
    assert prod.state()['occupied'] == [1, 2]
    for i in range(2, 22):
        assert prod.request(HOLDERS + i * 64) == 1
    assert prod.state()['held'] == 22
    return prod, frames, source_images


def next_generation(prod, host, frames, source_images, idx, serial, *, complete=None):
    address = YC[idx]
    prod.block_new = True
    prod.track_device = True
    prod.launch_trace.clear()
    new_serial = (76, 201)[idx]
    prod.put(CTX + 0x7A0C, 'I', new_serial)
    prod.resize_args = None
    prod.wake_ready = False
    try:
        prod.frame(source_images[idx], frames[idx]['returned'])
    except WaitingForSurface:
        pass
    else:
        raise AssertionError('Expected the native producer to suspend before reusing the surface')
    assert (
        prod.read('pc') == WAIT
        and prod.resize_args is None
        and prod.state()['held'] == 22
        and not prod.launch_trace
    )
    saved = prod.cpu.context_save()
    waiting_task = prod.task
    assert host.get(RING + 0x90 * idx + 0x18, 'Q') == (address,)
    assert host.get(JOB[idx] + 0xC8E8, 'I') == (serial,)
    if complete is None:
        (reply,) = host.feed(0x7D6, idx, flag=0x10)
        host.finish(reply, JOB[idx], True)
        host.call(0x023441EC, 0x02344200, r5=JOB[idx])
        host.call(0x02332BEC, r0=JOB[idx], r1=0x20)
        assert len(host.free_requests) == idx
        host.call(0x02332BEC, r0=JOB[idx], r1=0x40)
    else:
        # Deliver an independently generated output packet to the suspended job.
        complete(host)
    assert host.free_requests[-1] == JOB[idx] + 0x7900
    assert host.released_image == bytes.fromhex(frames[idx]['encoder_pool_holder_hex'])

    # Run the real release on this live producer state, using the exact holder
    # seen at the consumer release call. Preserve the suspended task's stack.
    original = HOLDERS + 64 * idx
    prod.cpu.mem_write(original, host.released_image)
    prod.task = 0x20
    for reg, value in dict(sp=STACK - 0x5000, lr=STOP, r0=original).items():
        prod.cpu.reg_write(prod.reg(reg), value)
    prod.cpu.emu_start(RELEASE, STOP, count=50000)
    assert prod.read('pc') == STOP and prod.read('r0') == 1
    assert prod.state()['held'] == 21 and (idx + 1) not in prod.state()['occupied']
    assert prod.notifications[-1] == [waiting_task, 0x10]
    prod.task = waiting_task
    prod.cpu.context_restore(saved)
    prod.wake_ready = True
    prod.cpu.emu_start(WAIT, STOP, count=50000)
    assert len(prod.outgoing) == 1
    msg = prod.outgoing[0]
    stages = [msg[0]]
    while msg[0] != 0x158F:
        (msg,) = prod.dispatch(msg)
        stages.append(msg[0])
    assert prod.state()['held'] == 22 and prod.resize_args
    start = prod.resizer_start(address)
    assert prod.get(CTX + 0x7A0C, 'I')[0] == new_serial
    return dict(
        old_serial_control=serial,
        new_serial_control=prod.get(CTX + 0x7A0C, 'I')[0],
        user_tag=hex(JOB[idx]),
        yc=hex(address),
        resource=idx + 1,
        native_wait_mask='0x10',
        native_consumer_release=hex(host.free_requests[-1]),
        resumed_worker_messages=[hex(x) for x in stages],
        new_generation=start,
    )


def exercise(segments, profile, compact):
    prod, frames, sources = setup(segments, profile, compact)
    host = Consumer(segments, frames, 'AVC')
    for idx, serial in enumerate((42, 149)):
        host.register(idx, serial=serial)
    host.start_vpu_jobs(0, 1)
    return dict(
        case='controlled_0xA1' if compact else 'stock_0x5E',
        width=host.width,
        height=host.height,
        registered_surfaces=22,
        held_as_controls=20,
        withheld_input_replies=True,
        reuses=[next_generation(prod, host, frames, sources, i, s) for i, s in enumerate((42, 149))],
        measured_dma_reads=0,
        measured_dma_writes=0,
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', required=True, type=Path)
    segments, profile = read_segments_and_profile(p.parse_args().dat)
    print(json.dumps([exercise(segments, profile, compact) for compact in (False, True)], indent=2))


if __name__ == '__main__':
    main()
