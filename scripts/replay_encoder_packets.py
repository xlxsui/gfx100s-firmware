"""Replay V61 frame submission and its input queue for GFX100S 2.13.

Use the upstream recorder/resizer replay to supply each RAW and encoded-surface
pair. Sessions are configured for the requested recording output. RAM objects,
encoder readiness, the RTOS event wake and dispatch timing are supplied. The
firmware writes its own surface page table and 72-byte frame message. No device
executes that message. Y0L2 row pairs follow the Arm MVE v2 format definition.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn

from replay_encoder_surfaces import exercise as read_surfaces
from replay_job_contexts import Jobs, JOBS
from replay_movie_events import read_segments_and_profile
from replay_worker_returns import CTX, EVENTS, STACK

SESSION, FRAME, CTRL, MMIO = (0x72000000 + n for n in (0, 0x1000, 0x2000, 0x4000))
RING, WRITE_IDX, READ_IDX = (0x72000000 + n for n in (0x5000, 0x6000, 0x7000))
PAGE_TABLE = 0x73000000
JOB_QUEUE = 0x01B08FD8
MSG_FRAME = 0x0BB9


class PacketRun(Jobs):
    def __init__(self, segments, aspect, codec):
        super().__init__(segments, 1)
        self.cpu.mem_map(SESSION, 0x10000)
        self.cpu.mem_map(PAGE_TABLE, 0x280000)
        self.put(0x01A3D20C, 'I', SESSION)
        self.put(0x01C5EF68, 'I', FRAME)
        self.put(0x01C7C008, 'I', CTRL)
        self.put(0x01B08FD0, 'I', MMIO)
        self.put(0x01D07F3C, 'I', RING)
        self.put(0x01C5EF8C, 'I', WRITE_IDX)
        self.put(0x01A305C8, 'I', READ_IDX)
        self.put(0x01878E40, 'I', PAGE_TABLE)
        self.put(0x01878E34, 'I', 1)  # Driver accepts a new frame.
        self.put(0x02FECD64, 'B', 3)  # Same route as the upstream recorder.
        self.put(CTX + 0xCDA, 'B', 1)
        self.put(CTX + 0xC8C2, 'B', 1 if codec == 'HEVC' else 0)
        self.expected_cb = 0x0233AC64 if codec == 'HEVC' else 0x0233AC00
        self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=0x01209474, end=0x01209474)

        # Copy the registered physical ranges from the ROM descriptors of the selected pool.
        count, records = self.get(0x02734DA0 + 8 * (3 * 0x21 + 0x1C), 'II')
        self.regions = []
        for i in range(count):
            base, span, pitch = self.get(records + 48 * i + 0x10, 'QII')
            self.regions.append((base, span))
            self.put(SESSION + 0x80 + i * 8, 'Q', base)
            self.put(0x01B08EA0 + i * 8, 'Q', base)
        assert count == 22 and all(s == span for _, s in self.regions)
        self.put(SESSION + 0x180, 'I', span)
        self.put(SESSION + 0x20C, 'I', count)
        self.put(0x01B08FA0, 'I', span)
        self.put(SESSION + 0x1D0, 'I', 1)  # Scratch bitstream slot for post-submit bookkeeping.
        self.cpu.emu_start(0x01206BF8, 0x01206CB4, count=2_000_000)
        assert self.read('pc') == 0x01206CB4

        self.call(0x012DAED4, r0=8, r1=aspect)
        self.width = self.read('r0')
        self.call(0x012DB044, r0=8, r1=aspect)
        self.height = self.read('r0')
        self.call(0x012D9D60, r0=0x80802, r1=pitch)
        self.stride_units = self.read('r0')
        self.configure(self.height, self.width, self.stride_units)

    def configure(self, height, width, stride_units):
        self.height, self.width, self.stride_units = height, width, stride_units
        self.put(SESSION, '4I', height, width, stride_units, 1)
        self.call(0x01205840)

    def hook(self, cpu, pc, size, data):
        if pc == 0x0232DFFC:
            job, event = self.read('r4'), self.read('r5')
            assert self.get(job + 0x7A04, 'I') == self.get(event, 'I')
            # The independently replayed upstream workers supply the exact final surface.
            cpu.reg_write(self.reg('pc'), 0x0232E284)
            return
        if pc == 0x022918AC:
            return  # Validate the format with the original helper and the modeled pool state.
        if pc == 0x01209474:
            cpu.reg_write(self.reg('r0'), 0)
            cpu.reg_write(self.reg('pc'), self.read('lr'))
            return
        super().hook(cpu, pc, size, data)

    def translate(self, vpu):
        (entry,) = self.get(PAGE_TABLE + (vpu >> 12) * 4, 'I')
        assert entry & 3 == 3
        # ARM page table descriptor packs the physical frame number into bits 2..29.
        return ((entry & 0x3FFFFFFC) << 10) | (vpu & 0xFFF)

    def acquire_job(self, index, slot, source):
        self.outgoing = []
        self.task = 0x20
        event = EVENTS + 0x1000 + index * 0x1000
        self.put(event, 'I', slot)
        self.put(event + 8, 'Q', int(source, 16))
        self.put(STACK, 'I', event)
        self.call(0x02343380, 0x02343388, r0=0x126E, r1=0, r2=0, r3=0)
        (msg,) = self.outgoing
        (job,) = struct.unpack_from('<I', msg[3])
        assert msg[0] == 0x1298 and job == JOBS[index]
        (previous,) = self.get(job + 0xC954, 'I')
        (sequence,) = self.get(job + 0xC8E8, 'I')
        assert previous == (JOBS[0] if index else 0) and sequence == index + 1
        return job, previous, sequence

    def submit(self, source, descriptor, index, slot):
        (image_address,) = struct.unpack_from('<Q', descriptor, 8)
        in_desc_pitch, in_desc_width, in_desc_rows, flags = struct.unpack_from('<4I', descriptor, 0x1C)
        assert flags & 0xFFFFFF == 0x80802
        job, previous, sequence = self.acquire_job(index, slot, source)
        self.cpu.mem_write(job + 0x128, bytes(descriptor))
        self.put(STACK - 0xFC, 'I', 0x80802)
        self.call(0x02339CD8, 0x02339D64, r9=job, r11=STACK, r6=0)
        assert self.read('r0') == 0
        eptr = JOB_QUEUE + index * 0x90
        assert self.get(eptr + 0x10, 'I')[0] == job
        assert self.get(eptr + 0x18, 'Q')[0] == image_address
        assert self.get(eptr + 0x20, 'I')[0] == self.expected_cb
        (start,) = self.get(WRITE_IDX + 2, 'H')
        self.call(0x01203754, 0x01205E48)
        (finish,) = self.get(WRITE_IDX + 2, 'H')
        assert finish == start + 19  # one header and eighteen payload words
        (header,) = self.get(RING + start * 4, 'I')
        assert header == (0x48 << 16) | MSG_FRAME
        packet = bytes(self.cpu.mem_read(RING + (start + 1) * 4, 0x48))
        assert struct.unpack_from('<I', packet)[0] == job
        h, w, fmt = struct.unpack_from('<HHH', packet, 0x14)
        top, top1, top2 = struct.unpack_from('<III', packet, 0x1C)
        pitch, pitch1, pitch2 = struct.unpack_from('<III', packet, 0x34)
        max_w, max_h = struct.unpack_from('<HH', packet, 0x40)
        assert (top1, top2, pitch1, pitch2) == (0, 0, 0, 0)
        assert (max_w, max_h, w, h, fmt, pitch) == (
            self.width,
            self.height,
            self.width,
            self.height,
            0x121,
            4 * self.stride_units,
        )
        assert self.translate(top) == image_address
        # Each aligned 8-byte Y0L2 block stores two adjacent columns in two display rows.
        block_start = top + ((h - 1) // 2) * pitch
        last_block = block_start + ((w - 1) // 2) * 8
        end = self.translate(last_block + 7)
        physical_base, capacity = next((a, s) for a, s in self.regions if a <= image_address < a + s)
        assert end < physical_base + capacity
        return dict(
            source_raw=source,
            queue_slot=index,
            source_slot=slot,
            previous_handle=hex(previous),
            receive_sequence=sequence,
            recorder_surface=hex(image_address),
            recorder_descriptor=dict(row_bytes=in_desc_width, pitch=in_desc_pitch, rows=in_desc_rows),
            job_handle=hex(job),
            callback=hex(self.expected_cb),
            cmd=hex(MSG_FRAME),
            payload_bytes=72,
            input_format=hex(fmt),
            width=w,
            height=h,
            max_width=max_w,
            max_height=max_h,
            vpu_address=hex(top),
            registered_physical_address=hex(physical_base),
            row_pair_stride_bytes=pitch,
            final_row_pair=[h - 2, h - 1],
            final_row_pair_vpu_start=hex(block_start),
            final_row_pair_physical_start=hex(self.translate(block_start)),
            final_2x2_block_physical_start=hex(self.translate(last_block)),
            final_2x2_block_last_byte=hex(end),
            target_row_2911_in_message=h > 2911,
            payload_hex=packet.hex(),
        )


def exercise(segments, profile):
    output = {}
    for case in ('stock_5E', 'A1_full_input_custom_geometry'):
        for aspect, name in ((2, 'UHD'), (7, 'DCI')):
            frames = read_surfaces(segments, profile, case, aspect)['result']
            for codec in ('AVC', 'HEVC'):
                run = PacketRun(segments, aspect, codec)
                results = []
                for i, frame in enumerate(frames):
                    b = bytes.fromhex(frame['encoder_descriptor_hex'])
                    results.append(run.submit(frame['source']['address'], b, i, frame['returned']))
                output[f'{case}_{name}_{codec}'] = results
                if case == 'A1_full_input_custom_geometry' and name == 'UHD' and codec == 'HEVC':
                    descriptor = bytearray.fromhex(frames[0]['encoder_descriptor_hex'])
                    (unchanged_pitch,) = struct.unpack_from('<I', descriptor, 0x1C)
                    struct.pack_into(
                        '<4I', descriptor, 0x18, unchanged_pitch * 2912, unchanged_pitch, 3882 * 2, 2912
                    )
                    control = PacketRun(segments, aspect, codec)
                    observed = control.submit(
                        frames[0]['source']['address'], descriptor, 0, frames[0]['returned']
                    )
                    assert observed['payload_hex'] == results[0]['payload_hex']
                    row_pair_stride = observed['row_pair_stride_bytes']
                    _, capacity = control.regions[0]
                    output['descriptor_only_control'] = {
                        'model_inputs': 'Set only recorder span, active row bytes and row count at the worker input; retain the open UHD session and its surface.',
                        'observed': observed,
                        'same_vpu_command_as_baseline': True,
                    }
                    budgets = {}
                    for label, stride in [('original_pitch', row_pair_stride), ('candidate_pitch', 15872)]:
                        full_pitched = (2912 // 2) * stride
                        budgets[label] = dict(
                            row_pair_stride_bytes=stride,
                            allocation_bytes=capacity,
                            full_pitched_bytes=full_pitched,
                            free_after_full_pitched_bytes=capacity - full_pitched,
                            last_block_end_exclusive_offset=(2911 // 2) * stride + (3882 // 2) * 8,
                        )
                    output['hypothetical_3882x2912_region_budget'] = budgets

    compact_case = 'A1_custom_crop_and_target_3882x2912'
    frames = read_surfaces(segments, profile, compact_case, 2)['result']
    assert all(
        (f['encoder_surface']['pitch'], f['encoder_surface']['row_bytes'], f['encoder_surface']['rows'])
        == (7936, 7764, 2912)
        for f in frames
    )
    codecs = {}
    for codec in ('AVC', 'HEVC'):
        # Session geometry and scaler targets must agree independently. Each
        # submitted descriptor below comes verbatim from the native resize worker.
        manual = PacketRun(segments, 2, codec)
        manual.call(0x012D9D60, r0=0x80802, r1=frames[0]['encoder_surface']['pitch'])
        stride_units = manual.read('r0')
        assert stride_units == 3968
        manual.configure(2912, 3882, stride_units)
        predicted = []
        for j, frame in enumerate(frames):
            desc = bytes.fromhex(frame['encoder_descriptor_hex'])
            result = manual.submit(frame['source']['address'], desc, j, frame['returned'])
            assert result['final_row_pair'] == [2910, 2911] and result['row_pair_stride_bytes'] == 15872
            assert result['registered_physical_address'] == frame['encoder_surface']['address']
            predicted.append(result)
        codecs[codec] = predicted
    output['controlled_scaler_and_session'] = dict(
        upstream_case=compact_case,
        model_inputs='In RAM, the upstream case supplies a full source, crop, output size and compact YC pitch. Set session height and width to 2912 and 3882. Both native workers submit actual descriptors. Device success, scheduling and backing RAM are supplied. Pixel content and physical DMA are unmeasured.',
        observed=codecs,
    )
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    print(json.dumps(exercise(segments, profile), indent=2))
