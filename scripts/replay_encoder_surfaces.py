"""Replay GFX100S 2.13 recorder RAW-to-YC geometry and the one-frame encoder input.

The host chooses recorder settings, schedules the native workers, and supplies
device success. Resizer register writes go to a recording sink. The encoder
boundary records the submitted address. No hardware or pixel DMA runs here.
The named custom cases change only replay memory. The upstream capture probe
implements its own separate marker test.
"""

import argparse
import json
import struct
from pathlib import Path

import unicorn
from unicorn import arm_const as arm
from replay_movie_events import read_segments_and_profile
from replay_recorder_row_input import replay as recorder_input
from replay_worker_returns import Replay, CTX, ORIGIN, SEND

PRIVATE = ORIGIN + 0x22000
TUNING = ORIGIN + 0x30000
PROFILE = 0x04E08000
RESIZE_CONFIG_RETURN = ORIGIN + 0x33FE0


class SurfaceRun(Replay):
    native = {
        0x022918AC,
        0x02338138,
        0x02337138,
        0x02293C0C,
        0x02294CDC,
        0x0229C424,
        0x0229F468,
        0x0229F78C,
    }

    def __init__(self, segments, profile, aspect, geometry, mode_class):
        super().__init__(segments)
        self.cpu.mem_map(0x78B06000, 0x2000)
        self.cpu.mem_map(PROFILE, len(profile))
        self.cpu.mem_write(PROFILE, bytes(profile))
        self.put(0x018C3CF0, "I", PROFILE)
        # The host selects still-camera recorder pool configuration 3 and a card-enabled route.
        self.put(0x02FECD64, "B", 3)
        self.cpu.mem_write(PRIVATE, geometry)
        self.mode_class = mode_class
        self.put(CTX + 0xE8C, "I", mode_class)
        # Explicit recorder settings; other optional controls retain their initial zero state.
        self.put(CTX + 0x8CC, "B", 0x2C)
        self.put(CTX + 0x8D9, "B", 8)
        self.put(CTX + 0x8E2, "B", 1)
        self.put(CTX + 0xD46, "B", 8)
        self.put(CTX + 0x8DA, "B", aspect)
        self.put(CTX + 0xCC8, "B", 1)
        self.put(CTX + 0xCDA, "B", 1)
        self.put(CTX + 0xE10, "B", 1)
        self.put(CTX + 0x7A10 + 0x2AF8, "I", TUNING)
        self.log = []
        self.diag = []
        # Ancillary tuning, synchronization, and logging calls.
        self.stubs = {0x0129D2D8, 0x012B6834, 0x012B6884, 0x0229B9BC, 0x023221C8}
        for addr in [
            *self.stubs,
            0x02295D1C,
            0x022B7BB4,
            0x022B7FD8,
            0x01202154,
            0x0005AF90,
            RESIZE_CONFIG_RETURN,
            0x0229E094,
        ]:
            self.cpu.hook_add(unicorn.UC_HOOK_CODE, self.hook, begin=addr, end=addr)
        self.call(0x02293FDC)
        self.cpu.mem_write(RESIZE_CONFIG_RETURN, bytes.fromhex("1eff2fe1"))

    def desc(self, p):
        (addr,) = self.get(p + 8, "Q")
        (region,) = self.get(p + 0x10, "Q")
        span, pitch, active, rows, flag = self.get(p + 0x18, "5I")
        return dict(
            address=hex(addr),
            allocation=hex(region),
            span=span,
            pitch=pitch,
            row_bytes=active,
            rows=rows,
            flags=hex(flag),
            raw_last_row_start=hex(addr + (rows - 1) * pitch)
            if rows and (flag & 0xFFFFFF) == 0x20001
            else None,
        )

    def ret(self, r):
        self.cpu.reg_write(arm.UC_ARM_REG_R0, r)
        self.cpu.reg_write(arm.UC_ARM_REG_PC, self.read("lr"))

    def hook(self, cpu, pc, size, data):
        if pc == SEND and self.get(self.read("r1"), "H") == (0x158F,):
            (ptr,) = self.get(self.read("r1") + 8, "I")
            self.events.append({"stage": "send_158f", "slot": self.get(ptr, "I")[0]})
        if pc in self.native:
            return
        if pc == 0x02295D1C:
            if self.mode_class == 0 and self.read("r0") == 0:
                self.ret(PRIVATE)
            return
        if pc in self.stubs:
            return self.ret(0)
        if pc == 0x022B7BB4:
            self.events.append({"stage": "isp_device"})
            src = self.read("r2")
            (dst,) = self.get(self.read("sp"), "I")
            self.log.append(dict(stage="ISP_submit_boundary", src=self.desc(src), dst=self.desc(dst)))
            return self.ret(1)
        if pc == 0x022B7FD8:
            self.events.append({"stage": "resizer_device"})
            (job,) = self.get(self.read("sp"), "I")
            (coefficients,) = self.get(job + 0x48, "I")
            self.log.append(
                dict(
                    stage="resize_device_boundary",
                    src=self.desc(self.read("r2")),
                    src_window=list(self.get(self.read("r2") + 0x30, "4I")),
                    device_job=list(self.get(job, "21I")),
                    scale_exponents_xy=list(self.get(coefficients, "2I")),
                    scale_step_q12_xy=list(self.get(coefficients + 8, "2I")),
                    dst=self.desc(self.read("r3")),
                    mmio={},
                )
            )
            # The native config translator and register writer run against a recording
            # sink. The enclosing device wrapper receives modeled success afterward.
            self.resize_caller = self.read("lr")
            cpu.reg_write(arm.UC_ARM_REG_R0, job)
            cpu.reg_write(arm.UC_ARM_REG_LR, RESIZE_CONFIG_RETURN)
            cpu.reg_write(arm.UC_ARM_REG_PC, 0x012902AC)
            return
        if pc == 0x0005AF90:
            reg = self.read("r0")
            if 0xFFF7E008 <= reg <= 0xFFF7E030:
                self.log[-1]["mmio"][hex(reg)] = hex(self.read("r1"))
            return self.ret(0)
        if pc == RESIZE_CONFIG_RETURN:
            self.log[-1]["register_config_result"] = self.read("r0")
            if self.read("r0") != 0:
                raise ValueError("Resize register configuration failed")
            cpu.reg_write(arm.UC_ARM_REG_LR, self.resize_caller)
            return self.ret(1)
        if pc == 0x01202154:
            self.events.append({"stage": "encoder_submit"})
            self.log.append(
                dict(
                    stage="encoder_submit_boundary",
                    job=hex(self.get(self.read("r0"), "I")[0]),
                    submitted_address=hex(self.get(self.read("r0") + 8, "Q")[0]),
                    desc=self.desc(CTX + 0x128),
                )
            )
            return self.ret(0)
        if pc == 0x0229E094:
            self.log.append(
                dict(
                    stage="resize_ratio_inputs",
                    source_wh=[self.read("r3"), self.get(self.read("sp"), "I")[0]],
                    crop_wh=list(self.get(self.read("sp") + 4, "2I")),
                    target_wh=list(self.get(self.read("sp") + 12, "2I")),
                )
            )
            return
        if pc == 0x02311548:
            ptr = self.read("r0")
            msg = bytes(cpu.mem_read(ptr, 80)).split(b"\0")[0].decode(errors="replace")
            self.diag.append([hex(self.read("lr") - 4), msg])
            return self.ret(0)
        return super().hook(cpu, pc, size, data)

    def frame(self, source, slot):
        self.events = []
        self.log = []
        self.diag = []
        self.cpu.mem_write(CTX + 0x38, source)
        self.put(CTX + 0x7A04, "I", slot)
        for offset in (0x7880, 0x78C0, 0x7900, 0x7940):
            self.cpu.mem_write(CTX + offset, bytes(64))
        stages = []
        msg = self.start(0)
        for expected in (0x129B, 0x129C, 0x129D):
            msgs = self.dispatch(msg)
            if len(msgs) != 1 or msgs[0][0] != expected:
                raise ValueError((self.timeline, msgs))
            (msg,) = msgs
            stages.append(
                dict(
                    sent=hex(expected), intermediate=self.desc(CTX + 0x7888), output=self.desc(CTX + 0x7908)
                )
            )
        msgs = self.dispatch(msg)
        assert [m[0] for m in msgs] == [0x158F]
        (returned,) = struct.unpack("<I", msgs[0][3])
        assert returned == slot
        desc = self.desc(CTX + 0x128)
        # Use an actual encoder-start message wrapper; this does not replay how the
        # controller schedules start relative to capture or intermediate allocation.
        self.outgoing = []
        self.task = 0x20
        self.call(0x023363D4, r0=CTX, r1=0, r2=0, r3=0)
        if not self.outgoing:
            raise ValueError("no start envelope")
        startcode = self.outgoing[-1][0]
        self.dispatch(self.outgoing[-1])
        return dict(
            source=self.desc(CTX + 0x38),
            steps=stages,
            returned=returned,
            startcode=hex(startcode),
            encoder_surface=desc,
            events=self.events,
            encoder_pool_holder_hex=bytes(self.cpu.mem_read(CTX + 0x7900, 64)).hex(),
            encoder_descriptor_hex=bytes(self.cpu.mem_read(CTX + 0x128, 48)).hex(),
            devices=self.log,
            diagnostics=self.diag,
        )


def exercise(segments, profile, case, aspect):
    full_target = case == "A1_custom_crop_and_target_3882x2912"
    full_crop = case == "A1_full_input_custom_full_vertical_crop" or full_target
    recorder_case = "A1_full_input_custom_geometry" if full_crop else case
    runner = None
    results = []

    def probe(segs, source, geometry, mode_class):
        nonlocal runner
        if runner is None:
            if full_crop:
                geometry = bytearray(geometry)
                struct.pack_into("<I", geometry, 0x104, 2912)
                struct.pack_into("<I", geometry, 0x110, 0)
                if full_target:
                    struct.pack_into("<I", geometry, 0x100, 3882)
                    struct.pack_into("<I", geometry, 0x108, 0)
            runner = SurfaceRun(segs, profile, aspect, bytes(geometry), mode_class)
            if full_target:
                # Modify only the replay's in-memory size-table entry and output pitch.
                index = 8 * 8 + aspect
                for table, value in ((0x0175A530, 3882), (0x0175A830, 2912)):
                    runner.put(table + 4 * index, "I", value)
                for i in range(2):
                    runner.put(0x02725500 + i * 48 + 0x1C, "I", 7936)
        slot = (0, 4)[len(results)] if case == "stock_5E" else len(results)
        results.append(runner.frame(source, slot))
        return {
            "recc_input": {
                k: results[-1]["source"][k] for k in ("address", "span", "pitch", "row_bytes", "rows")
            }
        }

    upper = recorder_input(segments, profile, recorder_case, probe=probe)
    keys = (
        "slot",
        "event_address",
        "event_pitch",
        "event_span",
        "class_from_native_mode",
        "geometry_record",
        "output_descriptor",
    )
    captures = [{key: frame[key] for key in keys} for frame in upper["frames"]]
    for source, frame in zip(captures, results):
        assert source["slot"] == frame["returned"]
        assert source["event_address"] == frame["source"]["address"]
    return dict(
        case=case,
        aspect=aspect,
        producer_gate_forced=upper["producer_gate_forced"],
        captures=captures,
        result=results,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dat", type=Path, required=True)
    segments, profile = read_segments_and_profile(p.parse_args().dat)
    cases = (
        ("stock_5E", 2),
        ("stock_A1", 2),
        ("A1_full_input", 2),
        ("A1_full_input_custom_geometry", 2),
        ("A1_full_input_custom_full_vertical_crop", 2),
        ("A1_custom_crop_and_target_3882x2912", 2),
        ("stock_5E", 7),
    )
    print(json.dumps([exercise(segments, profile, case, aspect) for case, aspect in cases], indent=2))
