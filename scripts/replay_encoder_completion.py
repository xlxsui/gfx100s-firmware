"""Replay two encoder jobs through the GFX100S 2.13 host/VPU queues and callbacks.

The modeled VPU produces input/output replies. The original CPU code reads
those packets, matches job identifiers, calls the registered per-frame handler
and sends the recorder messages. No pixels, VPU execution or camera time.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from replay_encoder_packets import (
    PacketRun,
    CTRL as CONTROL,
    SESSION,
    FRAME as DRV,
    RING as INPUT_SEND,
    PAGE_TABLE,
    WRITE_IDX,
)
from replay_encoder_surfaces import exercise as read_surfaces
from replay_movie_events import read_segments_and_profile


JOB = (0x71000000, 0x71010000)
YC = (0x1A0000000, 0x1A16AD000)
VPU = (0x50000000, 0x516AD000)
CALLBACK = {'AVC': 0x0233AC00, 'HEVC': 0x0233AC64}
RING = 0x01B08FD8
STATUS_FIFO, INPUT_FIFO, OUTPUT_FIFO, OUTPUT_SEND, POINTERS, BITSTREAM, STATS = (
    0x74000000 + i * 0x1000 for i in (0, 1, 2, 3, 4, 5, 8)
)
MAIN = 0x71020000


class Completion(PacketRun):
    def __init__(self, segments, frames, codec):
        self.native_clock = False
        super().__init__(segments, 2, codec)
        self.frames = frames
        self.codec = codec
        surface = frames[0]['encoder_surface']
        if (surface['row_bytes'], surface['rows']) == (7764, 2912):
            self.call(0x012D9D60, r0=0x80802, r1=surface['pitch'])
            self.configure(2912, 3882, self.read('r0'))
        assert (self.width, self.height, self.stride_units * 4) in ((3840, 2160, 22016), (3882, 2912, 15872))
        self.cpu.mem_map(STATUS_FIFO, 0x10000)
        for pointer, target in {
            0x01A3A454: DRV + 0x100,
            0x01B08FBC: DRV + 0x200,
            0x01B099A0: STATUS_FIFO,
            0x01C80344: INPUT_FIFO,
            0x01A3A4F0: OUTPUT_FIFO,
            0x01A47250: OUTPUT_SEND,
            0x01C48CB8: POINTERS,
            0x01BF6948: POINTERS + 4,
            0x01A305C8: POINTERS + 8,
            0x01CA8B78: POINTERS + 16,
            0x01B140D8: POINTERS + 20,
        }.items():
            self.put(pointer, 'I', target)
        self.put(0x01878E34, 'I', 4)
        self.put(SESSION + 0x1D0, 'I', 2)
        self.put(SESSION + 0x1E4, '2I', 0x4000, 0x5000)
        self.put(SESSION + 0x1F4, '2I', 0x1000, 0x2000)
        self.put(PAGE_TABLE + 4, '2I', BITSTREAM >> 10, (BITSTREAM + 0x1000) >> 10)
        self.put(0x01B1DADC + 0x416, 'B', 0)
        self.call(0x0232CB30, r0=1)
        assert self.read('r0') == 1
        self.put(MAIN + 0xF49, 'B', self.read('r0'))
        self.now_ms = 0
        self.native_clock = True
        self.submit_index = 0
        self.new_jobs = []
        self.clock_tags = []
        self.free_records = []
        self.free_requests = []
        self.callback_path = []
        self.submit_records = {}
        for callback in CALLBACK.values():
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.observe_callback, begin=callback, end=callback)
        for pc in (0x01208710, 0x012087D4, 0x01208AD0, 0x025B52C8, 0x012E40F4):
            self.simple[pc] = 0
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)
        for pc in (0x012022C8, 0x0120249C):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.observe_nal, begin=pc, end=pc)

    def observe_callback(self, cpu, pc, size, data):
        self.callback_path.append(dict(handler=hex(pc), status=self.read('r0'), job=hex(self.read('r2'))))

    def observe_nal(self, cpu, pc, size, data):
        self.callback_path[-1]['parameter_set_handler'] = hex(pc)

    def hook(self, cpu, pc, size, data):
        if self.native_clock:
            if pc == 0x02337E4C:
                return
            if pc == 0x012B7254:
                self.put(self.read('r0'), 'I', self.now_ms)
            if pc in (0x023120C8, 0x023120D8):
                if self.read('r0') == 0x0602AA00:
                    self.clock_tags.append('0x0602aa00' if pc == 0x023120C8 else '0x1602aa00')
        if pc == 0x02294ED0:
            holder = self.read('r0')
            self.free_requests.append(holder)
            self.free_records.append(
                dict(
                    holder=hex(holder),
                    physical_address=hex(self.get(holder + 0x10, 'Q')[0]),
                    index=self.get(holder, 'H')[0],
                )
            )
            self.put(holder, 'H', 0)
        if pc == 0x02311548 and self.read('r0') == 0x02744734:
            self.timeline.append({'event': 'recmvrCbCompress diagnostic', 'job_status': self.read('r3')})
            cpu.reg_write(self.reg('pc'), self.read('lr'))
            return
        super().hook(cpu, pc, size, data)

    def register(self, index, serial=None):
        ctx = JOB[index]
        frame = self.frames[index]
        if index not in self.new_jobs:
            job, _, _ = self.acquire_job(index, frame['returned'], frame['source']['address'])
            assert job == ctx
            self.new_jobs.append(index)
        self.put(ctx + 0x7670, 'I', STATS)
        self.put(ctx + 0x8E2, 'B', 1)
        descriptor = bytes.fromhex(frame['encoder_descriptor_hex'])
        holder = bytes.fromhex(frame['encoder_pool_holder_hex'])
        self.cpu.mem_write(ctx + 0x128, descriptor)
        self.cpu.mem_write(ctx + 0x7900, holder)
        assert self.get(ctx + 0x128 + 8, 'Q')[0] == self.get(ctx + 0x7910, 'Q')[0] == YC[index]
        assert self.get(ctx + 0x7A04, 'I')[0] == frame['returned']
        if serial is not None:
            self.put(ctx + 0x7A0C, 'I', serial)
            self.put(ctx + 0xC8E8, 'I', serial)
        self.outgoing.clear()
        self.task = 0x20
        self.call(0x02330CFC, r0=ctx)
        (msg,) = self.outgoing
        assert msg[0] == 0x12A4 and self.dispatch(msg) == []
        ep = RING + (self.submit_index % 4) * 0x90
        self.submit_index += 1
        assert self.get(ep + 0x18, 'Q') == (YC[index],)
        assert self.get(ep + 0x20, 'I') == (CALLBACK[self.codec],)
        assert self.get(ep + 0x10, 'I') == (ctx,)

    def start_vpu_jobs(self, *indexes):
        start = self.get(WRITE_IDX + 2, 'H')[0]
        self.call(0x01203754)
        for index in indexes:
            ctx = JOB[index]
            header, *record = [self.get(INPUT_SEND + ((start + k) % 0x3FC) * 4, 'I')[0] for k in range(19)]
            start = (start + 19) % 0x3FC
            assert header == 0x480BB9 and record[0] == record[2] == ctx
            assert record[7] == VPU[index] and record[8] == record[9] == 0
            assert record[5] == (self.width << 16 | self.height) and record[6] & 0xFFFF == 0x121
            assert record[13] == 4 * self.stride_units and self.translate(record[7]) == YC[index]
            self.submit_records[ctx] = record
        assert self.get(WRITE_IDX + 2, 'H') == (start,)

    def feed(self, opcode, index, size=0x640, second_cookie=None, flag=0x1):
        self.outgoing.clear()
        self.fifo(STATUS_FIFO, 0, opcode, ())
        if opcode == 0x7D6:
            a = JOB[index]
            payload = (
                a,
                0,
                a if second_cookie is None else second_cookie,
                0,
                flag,
                0,
                0x10,
                size,
                0x1000 + index * 0x1000,
            )
            self.fifo(OUTPUT_FIFO, 16, 0, payload)
        else:
            assert opcode == 0x7D5
            self.fifo(INPUT_FIFO, 8, 0, self.submit_records[JOB[index]])
        self.call(0x012078AC)
        self.call(0x01203970)
        pending = self.outgoing.copy()
        self.outgoing.clear()
        return pending

    def fifo(self, addr, offsets, code, payload):
        head = self.get(POINTERS + offsets, 'H')[0]
        assert head == self.get(WRITE_IDX if offsets == 8 else POINTERS + offsets + 4, 'H')[0]
        for word in ((len(payload) * 4 << 16) | code, *payload):
            self.put(addr + 4 * head, 'I', word)
            head = (head + 1) % 0x3FC
        self.put(POINTERS + offsets, 'H', head)

    def finish(self, message, ctx, ok):
        assert message[0] == 0x12A5 and message[2] == 0x29
        assert struct.unpack_from('<I', message[3])[0] == ctx
        assert self.get(ctx + 0xC8C8, 'B')[0] == int(ok)
        (message,) = self.dispatch(message)
        assert message[0] == 0x1273 and message[2] == 0x20
        payload_ctx, serial, _, state_status = struct.unpack_from('<4I', message[3])
        assert payload_ctx == ctx and (state_status & 0xFF0000) >> 16 == (0 if ok else 7)
        return dict(
            job=hex(ctx),
            returned_message=hex(message[0]),
            message_field_job_plus_7A0C=serial,
            frame_seq_job_plus_C8E8=self.get(ctx + 0xC8E8, 'I')[0],
            success=ok,
            compressed_bytes=self.get(ctx + 0xC8DC, 'I')[0],
        )


def replay(segments, frames, codec):
    m = Completion(segments, frames, codec)
    for i in range(2):
        m.register(i)
    m.start_vpu_jobs(0, 1)
    for i in range(2):
        assert m.get(RING + 0x90 * i, '2I') == (1, 1)
        assert m.get(RING + 0x90 * i + 0xC, 'I') == (JOB[i],)
    assert m.feed(0x7D5, 0) == [] and m.get(CONTROL + 0x1C, 'I')[0] & 2
    # Supply a returned descriptor identical to A's actual submitted command.
    # The parser copies it but does not use it to mark A's encoder record done.
    assert m.get(0x01C4DC18, '18I') == tuple(m.submit_records[JOB[0]]) and m.get(RING, '2I') == (1, 1)
    # Optional parameter-set packets carry an encoded NAL, not Y/C pixels.
    # Exercise the actual distinct header parsers before the final frame reply.
    nalu = 0x42 if codec == 'HEVC' else 0x67
    for index in (0, 1):
        m.put(BITSTREAM + index * 0x1000 + 0x10 + 4, 'B', nalu)
        assert m.feed(0x7D6, index, size=8, flag=0x80) == []
        assert m.get(RING + index * 0x90 + 0x5C, 'I') == (1,)
    assert m.feed(0x7D6, 1, size=0x720) == []
    assert m.get(RING, '2I') == (1, 1) and m.get(RING + 0x90, '2I') == (1, 2)
    a, b = m.feed(0x7D6, 0)
    jobs = [m.finish(msg, ctx, True) for msg, ctx in zip((a, b), JOB)]
    assert [j['compressed_bytes'] for j in jobs] == [0x640, 0x720]
    assert m.get(0x01878178, 'H')[0] == 2
    tag = m.get(0x01878180, 'B')[0]
    assert tag == (33 if codec == 'HEVC' else 7)
    assert all(m.get(RING + 0x90 * i, '2I') == (0, 0) for i in range(2))
    # Replay the successful 0x1273 consumer's real call sites with its selected
    # job. For A the other consumers' 0x20/0x40 bits are already present.
    # For B the encode-end bit arrives first; add the other two later.
    m.put(0x02FDB768, 'I', 0x60)
    for ctx in JOB:
        m.call(0x023441EC, 0x02344200, r5=ctx)
        (msg,) = m.outgoing[-1:]
        assert msg[0] == 0x12AC
    assert m.free_requests == [JOB[0] + 0x7900]
    m.call(0x02332BEC, r0=JOB[1], r1=0x20)
    assert len(m.free_requests) == 1
    m.call(0x02332BEC, r0=JOB[1], r1=0x40)
    assert m.free_requests == [ctx + 0x7900 for ctx in JOB]
    assert all(x['event'] != 'send' or x['msg'] != '0x158f' for x in m.timeline)
    return dict(
        codec=codec,
        input_reply='0x7d5 sets bit 2 without completing the ring record',
        output_B_first='B reaches state 2, no callback before A completes',
        callbacks=m.callback_path,
        parameter_set_type=tag,
        jobs=jobs,
        submitted=[
            dict(
                job=hex(ctx),
                capture_slot=frames[i]['returned'],
                capture_physical_address=frames[i]['source']['address'],
                submitted_input_handle=hex(m.submit_records[ctx][0]),
                submitted_input_frame_id=hex(m.submit_records[ctx][2]),
                yc_return_holder=hex(ctx + 0x7900),
                described_last_row_pair=[m.height - 2, m.height - 1],
                y0l2_pair_pitch=m.submit_records[ctx][13],
                yc_cpu_address=hex(yc),
                y_vpu_address=hex(m.submit_records[ctx][7]),
                unused_plane1_address=hex(m.submit_records[ctx][8]),
            )
            for i, (ctx, yc) in enumerate(zip(JOB, YC))
        ],
        input_response_bytes_tested=72,
        yc_release_requests=m.free_records,
        capture_158f_observed=False,
    )


def mismatch(segments, frames):
    m = Completion(segments, frames, 'HEVC')
    m.register(0)
    m.start_vpu_jobs(0)
    (result,) = m.feed(0x7D6, 0, second_cookie=0x12345678)
    report = m.finish(result, JOB[0], False)
    assert m.callback_path[0]['status'] == 0xFFFFFFF5
    return dict(job=report, callback=m.callback_path[0])


def cadence(segments, frames, codec, delayed):
    # A frame period equals two ticks in this test clock. Each tick is
    # 1001/48000 s. No real camera or VPU time is consumed or inferred.
    count = 48
    m = Completion(segments, frames, codec)
    replies_after_ticks = 1 + 2 * delayed
    active = {}
    samples = []
    head_visits = [0] * 4
    concurrent_max = 0
    for tick in range(2 * count + replies_after_ticks):
        m.now_ms = tick * 1001 * 1000 // 48000
        if tick % 2 == 0 and tick // 2 < count:
            sequence = tick // 2
            i = sequence % 2
            ctx = JOB[i]
            # Application chooses to reuse these two physical surfaces.
            # The entire native pool contains 22. Only this test alternates two.
            assert i not in active
            if sequence >= 2:
                assert m.get(ctx + 0x7900, 'H') == (0,)
            m.register(i, serial=sequence + 1)
            m.start_vpu_jobs(i)
            ring_slot = sequence % 4
            entry = RING + ring_slot * 0x90
            assert m.get(entry, '2I') == (1, 1)
            assert m.get(entry + 0xC, 'I') == (ctx,)
            assert m.get(entry + 0x18, 'Q') == (YC[i],)
            assert m.get(ctx + 0xC92C, 'I') == (m.now_ms,)
            head_visits[ring_slot] += 1
            active[i] = (sequence, tick)
            concurrent_max = max(concurrent_max, len(active))
            assert m.feed(0x7D5, i) == [] and m.get(entry + 4, 'I') == (1,)
        elif tick >= replies_after_ticks and (tick - replies_after_ticks) % 2 == 0:
            sequence = (tick - replies_after_ticks) // 2
            if sequence >= count:
                continue
            i = sequence % 2
            ctx = JOB[i]
            frame, submitted = active.pop(i)
            assert frame == sequence
            (response,) = m.feed(0x7D6, i)
            summary = m.finish(response, ctx, True)
            assert summary['message_field_job_plus_7A0C'] == sequence + 1
            assert summary['frame_seq_job_plus_C8E8'] == sequence + 1
            start_ms, end_ms = m.get(ctx + 0xC92C, '2I')
            assert start_ms == submitted * 1001 * 1000 // 48000 and end_ms == m.now_ms
            node = 0x02FDB760 + i * 0x68
            m.put(node + 8, 'I', 0x60)  # other two consumers finished
            m.call(0x023441EC, 0x02344200, r5=ctx)
            assert m.outgoing[-1][0] == 0x12AC
            assert m.free_records[-1]['physical_address'] == hex(YC[i])
            assert m.get(ctx + 0x7900, 'H') == (0,)
            assert m.get(RING + sequence % 4 * 0x90, '2I') == (0, 0)
            samples.append(
                dict(
                    frame=sequence + 1,
                    ring_slot=sequence % 4,
                    capture_slot=frames[i]['returned'],
                    vpu=hex(VPU[i]),
                    cookie=hex(ctx),
                    yc_release=hex(ctx + 0x7900),
                    host_submit_ms=start_ms,
                    host_callback_ms=end_ms,
                )
            )
    assert not active and len(samples) == len(m.free_records) == len(m.callback_path) == count
    assert head_visits == [12] * 4 and sorted(set(m.clock_tags)) == ['0x0602aa00', '0x1602aa00']
    assert len(m.clock_tags) == 2 * count
    elapsed = [r['host_callback_ms'] - r['host_submit_ms'] for r in samples]
    maximum, count_over = m.get(STATS + 0xE78, 'I')[0], m.get(STATS + 0xEBC, 'I')[0]
    assert maximum == max(elapsed) and count_over == sum(t >= 41 for t in elapsed)
    return dict(
        codec=codec,
        frames=count,
        host_clock_tick_seconds='1001/48000',
        host_reply_after_ticks=replies_after_ticks,
        host_submit_every_ticks=2,
        host_same_yc_reuse_every_ticks=4,
        peak_jobs_in_flight=concurrent_max,
        four_ring_entry_uses=head_visits,
        native_success_callbacks=len(m.callback_path),
        yc_release_requests=len(m.free_records),
        native_profiler_stage_12_max_injected_ms=maximum,
        native_profiler_stage_12_duration_ge_41ms=count_over,
        native_prefix_postfix_trace_tags_observed=len(m.clock_tags),
        native_start_end_durations_ms=sorted(set(elapsed)),
        selected_samples=samples[:5] + samples[-1:],
        last_row_read_events=0,
        measured_camera_timestamps=0,
    )


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--dat', type=Path, required=True)
    data, profile = read_segments_and_profile(cli.parse_args().dat)
    frames = read_surfaces(data, profile, 'stock_5E', 2)['result']
    compact = read_surfaces(data, profile, 'A1_custom_crop_and_target_3882x2912', 2)['result']
    print(
        json.dumps(
            dict(
                scope='Modeled VPU replies and host-supplied stage clocks, native CPU queue and Y0L2 descriptors. No physical DMA or camera timings.',
                jobs=[replay(data, frames, k) for k in CALLBACK],
                stock_48_frame_schedules=[
                    cadence(data, frames, codec, late) for codec in CALLBACK for late in (0, 1)
                ],
                controlled_A1_3882x2912=dict(
                    overrides='RAW producer gate, full sensor descriptor, full crop and resize target, compact pitch and matched VPU session set in RAM; replies/clocks are modeled',
                    jobs=[replay(data, compact, codec) for codec in CALLBACK],
                    continuous=[cadence(data, compact, codec, late) for codec in CALLBACK for late in (0, 1)],
                ),
                completion_observables=dict(
                    mode='0x5E UHD or controlled compact 0xA1; packed Y0L2 and 22 registered YC surfaces, with the first two chosen',
                    response_packets='synthetic: 0x7d5 input and 0x7d6 output with both cookies set to the submitted job; reply 0x1 tested',
                    match_output='0x01202d30',
                    head_retirement='0x01203970',
                    encode_end='0x12a5 to task 0x29',
                    recorder_return='0x1273 to task 0x20',
                    stream_append='0x12ac to task 0x2b',
                    resource='route 1 selected with runtime setting 0, mask 0x61, 0x02332bec calls 0x02294ed0 on job+0x7900',
                    resource_boundary='holder and its physical address are original upstream outputs; allocator release is acknowledged at its entry',
                    timer='0x02337e4c -> 0x0233763c, stage 0x12, job+0xc92c/+0xc930, stats+0xe78/+0xebc; input clocks are supplied by the test',
                    trace_tags=['0x0602aa00', '0x1602aa00'],
                    time_scope='recorder-worker encode start to receipt of encode completion, includes task waits',
                    reuse_control='host alternates the same two YC handles/jobs, mock co-consumers pre-set 0x60; no raw or YC pixel DMA is executed',
                ),
                mismatched_frame_id=mismatch(data, frames),
            ),
            indent=2,
        )
    )
