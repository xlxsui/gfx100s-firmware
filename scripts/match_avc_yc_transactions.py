"""Measure two AVC reuse margins in one decoded, lossless transaction capture.

Input is JSON Lines. AR and R are accepted transfers at the encoder's source
read interface; MMIO is a committed, byte-enabled write at the resizer. See
docs/AVC读返回与启动写入追踪.md for capture and attribution requirements.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

DEST_HI, DEST_LO, START = 0xFFF7E0D4, 0xFFF7E0D8, 0xFFF7E004


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass
class Request:
    frame: str | None
    addr: int
    beat: int
    left: int
    tick: int
    ticket: int | None


def match(records):
    records = iter(records)
    h = next(records, {})
    require(
        h.get('kind') == 'capture' and h.get('origin') in ('device', 'synthetic_control'),
        'missing capture origin',
    )
    require(
        isinstance(h.get('clock'), str) and h['clock'] and type(h.get('hz')) is int and h['hz'] > 0,
        'capture clock and positive integer frequency required',
    )
    require(
        h.get('complete_source_port') is True and h.get('attributed_generations') is True,
        'requires complete source-port coverage and independently identified generations',
    )
    width, height, pitch = (h[key] for key in ('width', 'height', 'pair_pitch'))
    require((width, height, pitch) in ((3840, 2160, 22016), (3882, 2912, 15872)), 'unknown input geometry')
    source, reuse, yc = (h[key] for key in ('source_frame', 'next_frame', 'physical_yc'))
    require(
        isinstance(source, str) and isinstance(reuse, str) and source and reuse and source != reuse,
        'two distinct generation identifiers required',
    )
    frames = h.get('known_frames')
    require(
        isinstance(frames, list)
        and all(isinstance(f, str) and f for f in frames)
        and source in frames
        and reuse in frames,
        'missing observed generation identifiers',
    )
    pairs = width // 2
    row = yc + (height // 2 - 1) * pitch
    limit = yc + h['allocation_bytes']
    require(yc % 8 == 0 and limit >= row + pairs * 8, 'slot does not cover the visible row')
    covered = bytearray(pairs)
    covered_count = requests = returns = 0
    row_tick = final_tick = start_tick = None
    last_beat = row_beat = None
    pending = defaultdict(deque)
    registers = {}
    last_tick = -1
    sealed = False
    source_started = False
    for e in records:
        require(not sealed, 'extra event after capture end')
        t = e['tick']
        require(
            type(t) is int and t >= last_tick and e['clock'] == h['clock'], 'unordered or different clock'
        )
        last_tick = t
        kind = e['kind']
        if kind == 'ar':
            addr, beat, count = e['addr'], e['beat_bytes'], e['beats']
            require(
                e.get('burst') == 'INCR'
                and beat in (8, 16, 32, 64, 128)
                and type(addr) is int
                and addr >= 0
                and addr % beat == 0,
                'requires aligned complete Y0L2 tiles in an INCR burst',
            )
            require(
                type(count) is int and 0 < count <= 256 and (addr >> 12) == ((addr + beat * count - 1) >> 12),
                'invalid burst length or 4 KiB crossing',
            )
            key = (e['port'], e['id'])
            frame = e['input_frame']  # null explicitly denotes unrelated traffic
            require(frame is None or frame in frames, 'unidentified read generation')
            if frame == source:
                require(source_started, 'source read precedes observed source-frame start')
                require(yc <= addr and addr + beat * count <= limit, 'source request outside its YC slot')
                requests += 1
            pending[key].append(Request(frame, addr, beat, count, t, e.get('ticket')))
        elif kind == 'r':
            key = (e['port'], e['id'])
            require(pending.get(key), 'read response without matching accepted address')
            q = pending[key][0]
            require(type(e['last']) is bool and e['last'] == (q.left == 1), 'RLAST/length mismatch')
            if q.frame == source:
                require(e['resp'] in ('OKAY', 'EXOKAY'), 'failed source read')
                returns += 1
                final_tick = t
                last_beat = dict(
                    port=key[0],
                    id=key[1],
                    ticket=q.ticket,
                    addr=hex(q.addr),
                    byte_count=q.beat,
                    ar_tick=q.tick,
                    r_tick=t,
                )
                first = max(q.addr, row)
                end = min(q.addr + q.beat, row + pairs * 8)
                if row_tick is None and first < end:
                    a, b = (first - row) // 8, (end - row) // 8
                    covered_count += b - a - sum(covered[a:b])
                    covered[a:b] = bytes([1]) * (b - a)
                    if covered_count == pairs:
                        row_tick = t
                        row_beat = last_beat
            q.left -= 1
            q.addr += q.beat
            if not q.left:
                pending[key].popleft()
                if not pending[key]:
                    del pending[key]
        elif kind == 'mmio':
            addr, data, strobe = e['addr'], e['data'], e['strobe']
            if addr in (DEST_HI, DEST_LO):
                require(strobe == 15, 'destination is not a full-width write')
                registers[addr] = data
            elif addr == START and strobe & 1 and data & 1:
                require(DEST_HI in registers and DEST_LO in registers, 'missing destination register writes')
                target = registers[DEST_HI] << 32 | registers[DEST_LO]
                gen = e['job_frame']
                require(gen in frames, 'unidentified producer generation')
                if gen in (source, reuse):
                    require(target == yc, 'generation started on a different surface')
                if target == yc and start_tick is None:
                    if not source_started:
                        require(gen == source, 'capture must start with the source generation on this slot')
                        source_started = True
                    else:
                        require(gen == reuse, 'unexpected intervening generation on the same slot')
                        start_tick = t
        elif kind == 'end':
            require(
                e.get('lost') == 0 and e.get('source_generation_closed') is True,
                'trace loss or unclosed source read lifetime',
            )
            sealed = True
        else:
            raise ValueError(f'unknown event {kind}')
    require(
        sealed and not any(q.frame == source for queue in pending.values() for q in queue),
        'truncated capture or outstanding source reads',
    )
    require(
        row_tick is not None and final_tick is not None and start_tick is not None,
        'missing full final-row coverage or same-slot restart',
    )

    def margin(t):
        delta = start_tick - t
        return dict(ticks=delta, ms=delta * 1000 / h['hz'])

    return dict(
        origin=h['origin'],
        clock=h['clock'],
        received_row=height - 1,
        row_tiles=pairs,
        source_bursts=requests,
        source_return_beats=returns,
        row_complete_tick=row_tick,
        last_source_read_tick=final_tick,
        restart_tick=start_tick,
        row_completing_beat=row_beat,
        last_source_beat=last_beat,
        row_margin=margin(row_tick),
        frame_margin=margin(final_tick),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    path = parser.parse_args().capture
    try:
        with path.open() as stream:
            result = match(json.loads(line) for line in stream if line.strip())
    except (KeyError, ValueError, TypeError, OSError) as exc:
        parser.exit(2, f'Cannot match capture: {exc}\n')
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
