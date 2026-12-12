"""Replay GFX100S 2.13 encoder surface allocation, exhaustion and release.

The native first two frame workers hold two type-0x1C surfaces on the same ARM
instance used for the later pool operations. A deterministic host interleaving
models mutex/RTOS wait, notify, and wake. This experiment has no clock or DMA.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from replay_encoder_surfaces import SurfaceRun
from replay_movie_events import read_segments_and_profile
from replay_recorder_row_input import replay as recorder_input
from replay_worker_returns import ORIGIN, STACK, STOP

ALLOC = 0x02294CDC
RELEASE = 0x02294ED0
WAIT = 0x012B64BC
SIGNAL = 0x012B65AC
CLEAR = 0x012B6624
HOLDERS = ORIGIN + 0x35000
TYPE = 0x1C


class PoolRun(SurfaceRun):
    def start_pool_check(self):
        # Native release starts here, after the same simulated worker steps as
        # the recorder-surface replay have produced two retained YC handles.
        self.native = self.native | {RELEASE}
        self.notifications = []
        self.wake_ready = False
        for pc in (WAIT, SIGNAL, CLEAR):
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=pc, end=pc)
        (self.pool,) = self.get(0x02D88A6C + TYPE * 4, "I")

    def hook(self, cpu, pc, size, data):
        if pc == SIGNAL:
            self.notifications.append([self.read("r0"), self.read("r1")])
            return self.ret(0)
        if pc == WAIT:
            assert self.wake_ready and self.notifications[-1] == [self.task, self.read("r0")]
            self.put(self.read("r1"), "I", self.read("r0"))
            return self.ret(0)
        if pc == CLEAR:
            return self.ret(0)
        return super().hook(cpu, pc, size, data)

    def state(self):
        cursor, held, total = self.get(self.pool + 8, "3I")
        flags = list(self.cpu.mem_read(self.pool + 0x14, total))
        assert sum(flags) == held
        return dict(
            cursor=cursor, held=held, total=total, occupied=[i + 1 for i, flag in enumerate(flags) if flag]
        )

    def holder(self, p):
        idx, kind = self.get(p, "HB")
        (address,) = self.get(p + 16, "Q")
        return dict(id=idx, type=hex(kind), address=hex(address))

    def request(self, p, nonblocking=0, end=STOP):
        self.call(ALLOC, end, r0=TYPE, r1=nonblocking, r2=0, r3=p)
        return self.read("r0")


def exercise_pool(segments, profile, compact):
    runner = None
    frames = []

    def probe(segs, source, geometry, mode_class):
        nonlocal runner
        if runner is None:
            if compact:
                geometry = bytearray(geometry)
                for offset, value in ((0x100, 3882), (0x104, 2912), (0x108, 0), (0x110, 0)):
                    struct.pack_into("<I", geometry, offset, value)
            runner = PoolRun(segs, profile, 2, bytes(geometry), mode_class)
            if compact:
                for table, value in ((0x0175A530, 3882), (0x0175A830, 2912)):
                    runner.put(table + 4 * 66, "I", value)
                for i in (0, 1):
                    runner.put(0x02725500 + 48 * i + 0x1C, "I", 7936)
        slot = len(frames) if compact else (0, 4)[len(frames)]
        f = runner.frame(source, slot)
        frames.append(f)
        return dict(
            recc_input={k: f["source"][k] for k in ("address", "span", "pitch", "row_bytes", "rows")}
        )

    recorder_input(
        segments, profile, "A1_full_input_custom_geometry" if compact else "stock_5E", probe=probe
    )
    runner.start_pool_check()
    two = runner.state()
    assert two["occupied"] == [1, 2] and two["total"] == 22
    allocated = []
    for i, f in enumerate(frames):
        p = HOLDERS + 64 * i
        runner.cpu.mem_write(p, bytes.fromhex(f["encoder_pool_holder_hex"]))
        h = runner.holder(p)
        assert h["id"] == i + 1 and h["address"] == f["encoder_surface"]["address"]
        allocated.append(h)
    for i in range(2, two["total"]):
        p = HOLDERS + 64 * i
        assert runner.request(p) == 1
        allocated.append(runner.holder(p))
    assert len(set(f["address"] for f in allocated)) == 22
    assert [f["id"] for f in allocated] == list(range(1, 23))
    full = runner.state()
    assert full["occupied"] == list(range(1, 23))
    waiting = HOLDERS + 22 * 64
    failed = runner.request(waiting, nonblocking=1)
    assert failed == 0 and runner.holder(waiting)["id"] == 0 and runner.state() == full

    # Normal producer passes zero in r1. Stop before the RTOS wait executes;
    # defer its return until the independent release has woken this task.
    runner.task = 0x29
    runner.request(waiting, end=WAIT)
    wait_mask, _, timeout = (runner.read(k) for k in ("r0", "r1", "r2"))
    assert (wait_mask, timeout) == (0x10, 0xFFFFFFFF)
    assert runner.get(0x02FECECC, "I") == (1,) and runner.get(0x02FECD65, "BB") == (TYPE, runner.task)
    suspended = runner.cpu.context_save()
    runner.task = 0x20
    for reg, val in {"sp": STACK - 0x5000, "lr": STOP, "r0": HOLDERS}.items():
        runner.cpu.reg_write(runner.reg(reg), val)
    runner.cpu.emu_start(RELEASE, STOP, count=50000)
    assert runner.read("pc") == STOP and runner.read("r0") == 1
    after_release = runner.state()
    assert after_release["occupied"] == list(range(2, 23))
    assert runner.holder(HOLDERS) == dict(id=0, type="0x21", address="0x0")
    assert runner.notifications == [[0x29, 0x10]]

    runner.task = 0x29
    runner.cpu.context_restore(suspended)
    runner.wake_ready = True
    runner.cpu.emu_start(WAIT, STOP, count=50000)
    assert runner.read("pc") == STOP and runner.read("r0") == 1
    reacquired = runner.holder(waiting)
    assert reacquired == allocated[0] and runner.state()["held"] == 22
    assert runner.get(0x02FECECC, "I") == (0,)
    return dict(
        case="A1_custom_crop_and_target_3882x2912" if compact else "stock_5E",
        after_two_frames=two,
        held=allocated,
        full=full,
        nonblocking_return=failed,
        blocking_wait_mask=hex(wait_mask),
        blocking_timeout=hex(timeout),
        released_original_holder_hex=frames[0]["encoder_pool_holder_hex"],
        released_handle=allocated[0],
        other_frame_still_held=allocated[1],
        after_release=after_release,
        signal=[dict(task=hex(t), mask=hex(m)) for t, m in runner.notifications],
        resumed_request=reacquired,
        after_retry=runner.state(),
        waiters_after_retry=runner.get(0x02FECECC, "I")[0],
        diagnostics=runner.diag,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dat", type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    print(json.dumps([exercise_pool(segments, profile, compact) for compact in (False, True)], indent=2))
