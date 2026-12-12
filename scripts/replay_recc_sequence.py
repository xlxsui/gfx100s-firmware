"""Cross-check 48 serialized GFX100S 2.13 worker, submit, completion and slot-return events.

This replays the two source descriptors
and device jobs from the conditional full-height test, then joins the worker and
IRQ/RTOS replays at their documented boundaries. The host provides the order of
events and the device ready bits. The 48 cycles have no timestamps or DMA pixels.
"""

import argparse
import json
from pathlib import Path
import struct

import replay_recorder_row_input as upstream
from replay_movie_events import read_segments_and_profile
from replay_recc_irq import Replay as Interrupts, TASK, CB, VEC_CELL, INPUT

from replay_recc_device import device_case
from replay_worker_returns import Replay as Worker, CTX, SLOTS, ADDRESSES


def collect_templates(segments, profile):
    groups = {label: {} for label in ('fresh_phase7_split', 'no_options_control')}

    def collect(actual_segments, source, geometry, mode_class):
        for label, records in groups.items():
            bridge = {}

            def capture(dev, ptr):
                for base, length in ((0x029549B0, 0x11C), (0x70010000, 0x28000), (0xFFF82000, 0x2000)):
                    bridge[base] = bytes(dev.mem_read(base, length))

            split = label == 'fresh_phase7_split'
            snapshot = device_case(actual_segments, profile, source, geometry, mode_class, split, capture)
            (emitted,) = [s for s in snapshot['lifecycle'] if s['event'] == 'submitted_record']
            (address,) = struct.unpack_from('<Q', source, 8)
            assert int(emitted['source'], 16) == address and bridge
            assert snapshot['recc_input']['rows'] == 2912
            assert snapshot['prepared']['split'] == split
            records[address] = (bytes(source), bytes.fromhex(emitted['record_hex']), snapshot, bridge)
        return snapshot

    result = upstream.replay(segments, profile, 'A1_full_input_custom_geometry', probe=collect)
    assert all(tuple(records) == ADDRESSES for records in groups.values())
    assert [f['slot'] for f in result['frames']] == [0, 1]
    return groups


class JoinedWorker(Worker):
    def __init__(self, segments, records):
        self.device = Interrupts(segments)
        self.device.u.mem_map(0x70010000, 0x30000)
        self.records = records
        self.observed = []
        super().__init__(segments)

    def hook(self, cpu, pc, size, data):
        if pc != 0x0229BE90:
            return super().hook(cpu, pc, size, data)
        context, pointer = self.read('r0'), self.read('r1')
        assert self.task == TASK == 0x24 and self.current_message == 0x129E
        assert context == CTX and pointer == CTX + 0x38
        (address,) = self.get(pointer + 8, 'Q')
        (slot,) = self.get(context + 0x7A04, 'I')
        assert address == ADDRESSES[slot]
        source, record, snapshot, bridge = self.records[address]
        assert bytes(cpu.mem_read(pointer, 48)) == source
        # Restore only previously prepared geometry, optional job storage, and
        # pre-submit register contents. Keep pending IRQ/RTOS state and registration
        # generation continuous. 0x02954b00 counter is outside these copied regions.
        for base, blob in bridge.items():
            self.device.u.mem_write(base, blob)
        split = snapshot['prepared']['split']
        self.device.mmio_writes = []
        submitted = self.device.submit(address, split=split, record=record)
        assert self.device.get(INPUT) == address

        def register_window():
            return {
                'origin_y': (self.device.get(0xFFF8201C) >> 16) & 0x3FFF,
                'height': (self.device.get(0xFFF82024) >> 16) & 0x3FFF,
            }

        windows = [register_window()]
        before = len(self.device.posted)
        self.device.irq()
        if split:
            assert len(self.device.posted) == before
            expected = [(int(w['reg'], 16), w['value']) for w in snapshot['interrupts'][0]['writes']]
            # Compare the writes captured by the separate full geometry replay.
            actual = [(a, v) for a, v in self.device.mmio_writes if 0xFFF82000 <= a <= 0xFFF82094]
            assert actual[-len(expected) :] == expected and expected
            windows.append(register_window())
            self.device.irq()
        assert [(w['origin_y'], w['height']) for w in windows] == [
            (item['xy'][1], item['height']) for item in snapshot['starts']
        ]
        assert self.device.posted[before:] == [(self.task, 0x10)]
        word = self.device.wait()
        assert word == 0x10
        success = self.device.teardown(word)
        assert success == 1
        assert self.device.get(CB) == self.device.get(VEC_CELL) == 0
        self.observed.append(
            dict(
                slot=slot,
                address=hex(address),
                register_windows=windows,
                vector_calls=1 + int(split),
                irq_handle=submitted['irq_handle'],
                task=hex(self.task),
                flag=hex(word),
                processing_result=success,
            )
        )
        cpu.reg_write(self.reg('r0'), success)
        cpu.reg_write(self.reg('pc'), self.read('lr'))


def sequence(segments, records, count):
    run = JoinedWorker(segments, records)
    frames = []
    last_return = [None, None]
    for index in range(count):
        slot = index % 2
        address = ADDRESSES[slot]
        if last_return[slot] is not None:
            assert last_return[slot] == index - 2 and run.states()[slot] == [0, 0, 0]
            # A subsequent producer event has again acquired this same slot. The real
            # allocator and sensor writes are separate from the worker/IRQ test.
            run.put(SLOTS + 64 * slot + 0x30, 'B', 4)
            run.put(SLOTS + 64 * slot + 0x34, 'I', 0x10)
            run.put(SLOTS + 64 * slot + 0x38, 'B', 1)
        assert run.states()[slot] == [4, 0x10, 1]
        run.accept(slot)
        run.cpu.mem_write(CTX + 0x38, records[address][0])
        (submission,) = run.dispatch(run.start(slot))
        assert submission[0:3] == (0x129E, 0x23, 0x24)
        (following,) = run.dispatch(submission)
        assert following[0:3] == (0x129F, 0x24, 0x25)
        returned, continuation = run.dispatch(following)
        assert (returned[0:3], continuation[0]) == ((0x158F, 0x25, 0x4F), 0x12A0)
        (returned_slot,) = struct.unpack('<I', returned[3])
        assert returned_slot == run.observed[-1]['slot'] == slot
        run.release(returned)
        assert run.states()[slot] == [0, 0, 0]
        frames.append(
            dict(
                host_index=index,
                **run.observed[-1],
                returned_slot=returned_slot,
                refcount_after_return=run.states()[slot][2],
                previous_return_index_for_slot=last_return[slot],
            )
        )
        last_return[slot] = index
    assert len(run.observed) == count
    assert len({s['irq_handle'] for s in frames}) == count
    return dict(
        frame_count=count,
        reused_after_observed_return=count - 2,
        completion_task='0x24',
        route=['0x129a', '0x129e', '0x129f', '0x158f'],
        modeled_inputs=[
            'full-height geometry, two enlarged buffers and event gate from source template',
            'single ready context, two initial held refs, later re-acquisitions, scheduling and vector delivery',
            'device status, OS critical sections, common destination, optional configuration captured per case',
            'other worker image operations stubbed; 0x12a0 continuation not dispatched',
        ],
        hardware_pixel_reads_observed=None,
        elapsed_camera_time=None,
        templates={
            hex(a): {'source': src.hex(), 'submit_record': r.hex(), 'prepared': s['prepared']}
            for a, (src, r, s, _) in records.items()
        },
        frames=frames,
    )


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dat', type=Path, required=True)
    p.add_argument('--count', type=int, default=48)
    args = p.parse_args()
    if not 2 <= args.count <= 65535:
        p.error('count must be in the range 2..65535')
    seg, profile = read_segments_and_profile(args.dat)
    groups = collect_templates(seg, profile)
    print(
        json.dumps({label: sequence(seg, records, args.count) for label, records in groups.items()}, indent=2)
    )
