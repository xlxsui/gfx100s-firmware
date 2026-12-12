"""Replay GFX100S 2.13 RECC geometry preparation and device submission through ARM instructions.

Resolves recorder descriptors using the repository's replay_recorder_row_input module.
Run with --dat GXUP0004.DAT. Memory-mapped device status
is a model input. No DMA timing or pixels are generated.

The fresh phase-7 slice reproduces its mode-3 flags and the job+0x0c pointer
they unconditionally enable. The other ISP pointers and tuning values are zero.
The no-options control omits that pointer. The experimental-halves control
changes only the class-0 top-height lookup; both 1456 values are test inputs.
Interrupts are injected at the registered driver's callback, not measured.
"""

import json
import struct
from argparse import ArgumentParser
from pathlib import Path

import replay_recorder_row_input as upstream
import unicorn
from replay_movie_events import read_segments_and_profile
from unicorn import arm_const as arm

RAM = 0x70000000
STOP = RAM + 0x3F000
SP = RAM + 0x38000
CONTEXT = RAM + 0x7000
JOB = RAM + 0x25000
GEO = RAM + 0x2000
SRC = RAM + 0x1000
DST = RAM + 0x1100
MMIO = 0xFFF82000


def device_case(
    segments,
    profile,
    source,
    geometry_bytes,
    mode_class,
    split=True,
    capture_submit=None,
    experimental_halves=False,
):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for base, size in (
        (0x40000, 0x20000),
        (0x01000000, 0x02A00000),
        (RAM, 0x40000),
        (0x04E08000, len(profile)),
        (0xFFF00000, 0x100000),
    ):
        cpu.mem_map(base, size)
    for base, data in segments.items():
        cpu.mem_write(base, data)
    cpu.mem_write(0x04E08000, bytes(profile))

    def get(addr, fmt):
        return struct.unpack("<" + fmt, cpu.mem_read(addr, struct.calcsize("<" + fmt)))

    def put(addr, fmt, *vals):
        cpu.mem_write(addr, struct.pack("<" + fmt, *vals))

    def rd(name):
        return cpu.reg_read(getattr(arm, "UC_ARM_REG_" + name.upper()))

    def reg(**kwargs):
        for name, value in kwargs.items():
            cpu.reg_write(getattr(arm, "UC_ARM_REG_" + name.upper()), value)

    def run(start, end, **kwargs):
        reg(**kwargs)
        try:
            cpu.emu_start(start, end, count=250000)
        except unicorn.UcError as exc:
            raise RuntimeError(f"{start:#010x}: {rd('pc'):#010x} LR {rd('lr'):#010x}") from exc
        if rd("pc") != end:
            raise AssertionError(
                f"{start:#010x}: {rd('pc'):#010x} != {end:#010x}, LR {rd('lr'):#010x} R0 {rd('r0'):#x}"
            )

    def call(start, *args):
        regs = {f"r{i}": v for i, v in enumerate(args[:4])}
        if len(args) > 4:
            put(SP, "I" * (len(args) - 4), *args[4:])
        run(start, STOP, sp=SP, lr=STOP, **regs)
        return rd("r0")

    def hook(pc, f):
        def wrap(uc, address, size, _):
            f()

        cpu.hook_add(unicorn.UC_HOOK_CODE, wrap, begin=pc, end=pc)

    def descriptor(a):
        return dict(
            address=hex(get(a + 8, "Q")[0]),
            **dict(zip(("span", "pitch", "row_bytes", "rows"), get(a + 0x18, "4I"))),
        )

    put(0x018C3CF0, "I", 0x04E08000)
    cpu.mem_write(SRC, source)
    cpu.mem_write(DST, source)
    put(DST + 8, "Q", 0x74000000)
    put(CONTEXT + 0xE8C, "I", mode_class)
    if not mode_class:
        cpu.mem_write(GEO, geometry_bytes)
        hook(0x02295D1C, lambda: reg(r0=GEO, pc=rd("lr")))
    else:
        assert bytes(cpu.mem_read(0x2736AA8, 0x120)) == geometry_bytes
    hook(0x023221C8, lambda: reg(pc=rd("lr")))
    diagnostics = []

    def diagnostic():
        diagnostics.append(
            bytes(cpu.mem_read(rd("r0"), 60)).split(b"\0")[0].decode("ascii", errors="replace")
        )
        reg(pc=rd("lr"))

    hook(0x02311548, diagnostic)
    # Phase 7 builds a job for phase 0x0B. Run the geometry-specific part of
    # 0x0229AC08 with the real source and an independent raw output, leaving
    # optional ISP adjustment pointers zero in model RAM.
    call(0x02293C0C, DST, 0x20001)
    if experimental_halves:
        assert mode_class == 0 and split

        def test_halves():
            assert rd("r0") == 0 and rd("r1") in (0, 1)
            reg(r0=1456, pc=rd("lr"))

        hook(0x022ACC24, test_halves)
    stage_flags = RAM + 0x21000
    call(0x022AB9A4, CONTEXT, 3, stage_flags)
    mask = get(stage_flags, "I")[0]
    assert mask & 2
    if split:
        fp = RAM + 0x24000
        put(fp - 0x28, "I", CONTEXT)
        run(0x022B4240, 0x022B4274, r4=JOB, r5=stage_flags, r11=fp, sp=SP)
        assert get(JOB + 0x0C, "I")[0] == JOB + 0x4E
    call(0x022B2CBC, CONTEXT, 0, SRC, 0, DST, JOB + 0xE18, JOB, JOB + 0xD10, JOB + 0x2B68)
    # 0x021E951C can add front-end working lines. Probe one independent
    # preparation using job+0x38 enabled on copied structures to isolate its
    # effect on this count. This auxiliary does not submit the resulting job.
    aux_cfg = RAM + 0x15800
    aux_job = RAM + 0x13000
    aux_table = RAM + 0x15900
    baseline_before = bytes(cpu.mem_read(JOB + 0x2B68, 0xAC))
    cpu.mem_write(aux_cfg, baseline_before)
    # 0x022B2CBC sets +0x51 from job+0x38 != 0. Vary just that derived flag
    # to test the geometry calculator, without modeling the other ISP block.
    put(aux_cfg + 0x51, "B", 1)
    assert call(0x021E951C, aux_cfg, aux_table, aux_job, aux_job + 0xD10) == 0
    (aux_first,) = get(aux_cfg + 0x14, "H")
    (aux_second,) = get(aux_cfg + 0x9A, "H")
    pre_height = get(JOB + 0x2B68 + 0x14, "H")[0]
    pre_secondary = get(JOB + 0x2B68 + 0x9A, "H")[0]
    pre_offset = get(JOB + 0x2B68 + 0x9E, "H")[0]
    call(0x022ACCC4, JOB)
    rc = call(0x021E951C, JOB + 0x2B68, JOB + 0x2C14, JOB, JOB + 0xD10)
    assert rc == 0, (rc, diagnostics)
    put(JOB + 11000, "I", JOB + 0xE18)
    prepared = {
        "geometry_only_control_with_option_0x51_set": [aux_first, aux_second],
        "mask": hex(mask),
        "pre_height": pre_height,
        "pre_secondary_height": pre_secondary,
        "second_origin": pre_offset,
        "mode": get(JOB + 0x2B68, "B")[0],
        "split": get(JOB + 0x2B68 + 0xA2, "B")[0],
        "input_pitch": get(JOB + 0x2B68 + 8, "H")[0],
        "input_xy": get(JOB + 0x2B68 + 0xE, "2H"),
        "input_width": get(JOB + 0x2B68 + 0x12, "H")[0],
        "input_height": get(JOB + 0x2B68 + 0x14, "H")[0],
        "table_index": get(JOB + 0x2B68 + 0x38, "B")[0],
    }
    lifecycle = []
    mmio = []
    starts = []

    def write(uc, access, address, size, val, _):
        if MMIO <= address <= MMIO + 0x94:
            mmio.append({"reg": hex(address), "value": val, "pc": hex(rd("pc")), "caller": hex(rd("lr"))})
            if address == MMIO + 4 and val == 1:
                # All geometry/base writes precede the start write; take a fresh
                # register image to retain values inherited by the second pass.
                def word(offset):
                    return get(MMIO + offset, "I")[0]

                starts.append(
                    {
                        "source": hex(word(0x0C) | ((word(0x10) & 3) << 32)),
                        "pitch": word(0x14),
                        "xy": [word(0x1C) & 0x3FFF, (word(0x1C) >> 16) & 0x3FFF],
                        "width": word(0x20) & 0x3FFF,
                        "height": (word(0x24) >> 16) & 0x3FFF,
                        "registers": {
                            hex(MMIO + j): hex(1 if j == 4 else word(j)) for j in range(4, 0x95, 4)
                        },
                    }
                )

    cpu.hook_add(unicorn.UC_HOOK_MEM_WRITE, write, begin=MMIO, end=MMIO + 0x97)

    def status(uc, access, address, size, val, _):
        if address == MMIO:
            put(address, "I", 1)
        if address == MMIO + 0x94:
            put(address, "I", 0x111)

    cpu.hook_add(unicorn.UC_HOOK_MEM_READ, status, begin=MMIO, end=MMIO + 0x97)

    def invalid(uc, access, address, size, value, data):
        raise RuntimeError(f"unmapped {address:#010x} at {rd('pc'):#010x}, LR {rd('lr'):#010x}")

    cpu.hook_add(unicorn.UC_HOOK_MEM_INVALID, invalid)
    # Power and clock gates, optional camera image adjustments and RTOS synchronization
    # are outside this device geometry slice. The original open/config/submit run.
    for pc in (0x011F7820, 0x011F79F8, 0x022AD244, 0x023120C8, 0x012B92F0):
        hook(pc, lambda: reg(r0=0, pc=rd("lr")))
    hook(0x012B6094, lambda: reg(r0=0x24, pc=rd("lr")))

    def register_irq():
        assert rd("r1") == 0x021E922C and rd("r2") == 0x02954968
        lifecycle.append(
            {
                "event": "irq_registration_request",
                "descriptor": hex(rd("r0")),
                "callback": hex(rd("r1")),
            }
        )
        reg(r0=0, pc=rd("lr"))

    hook(0x011E8BA8, register_irq)
    for pc in (0x021E93C0, 0x021E9E40, 0x021EA8E4, 0x021EA2C0, 0x021EAE14):
        hook(
            pc,
            lambda addr=pc: lifecycle.append({"event": hex(addr), "state": get(0x02954960, "B")[0]}),
        )
    for pc, name in ((0x022B7C8C, "configure_return"), (0x022B7D50, "submit_return")):
        hook(pc, lambda event=name: lifecycle.append({"event": event, "value": rd("r0")}))

    def record_submit():
        record = rd("r0")
        if capture_submit is not None:
            capture_submit(cpu, record)
        lifecycle.append(
            {
                "event": "submitted_record",
                "record_hex": bytes(cpu.mem_read(record, 48)).hex(),
                "geometry_hex": bytes(cpu.mem_read(0x029549B0, 0xE4)).hex(),
                "source": hex(get(record, "Q")[0]),
                "dest": hex(get(record + 24, "Q")[0]),
                "done": hex(get(record + 40, "I")[0]),
            }
        )

    hook(0x021EA2C0, record_submit)
    put(SP, "3I", JOB, 0, 1)
    run(0x0229BE90, 0x022B7BB4, r0=CONTEXT, r1=SRC, r2=DST, r3=0, sp=SP, lr=STOP)
    at_recc = descriptor(rd("r2"))
    assert at_recc == descriptor(SRC)
    run(0x022B7BB4, 0x012B64BC)
    assert rd("r0") == 0x30
    registers = {entry["reg"]: entry["value"] for entry in mmio}
    lifecycle.append({"event": "wait_boundary", "events": hex(rd("r0")), "timeout": hex(rd("r2"))})
    phase1 = list(mmio)
    fired = 0

    def usr_callback():
        nonlocal fired
        fired += 1
        reg(pc=rd("lr"))

    hook(0x022B6CD0, usr_callback)
    callback_runs = []
    for sequence in range(2 if split else 1):
        n = len(mmio)
        call(0x021E922C)
        callback_runs.append(
            {
                "injected_device_interrupt": sequence + 1,
                "upper_callback_count": fired,
                "writes": mmio[n:],
            }
        )
    assert [irq["upper_callback_count"] for irq in callback_runs] == ([0, 1] if split else [1])
    assert [e["value"] for e in lifecycle if e["event"].endswith("_return")] == [0, 0]
    assert len(starts) == (2 if split else 1)
    if not split:
        expected_base_heights = [at_recc["rows"]]
    elif experimental_halves:
        expected_base_heights = [1456, 1456]
    elif mode_class == 4:
        expected_base_heights = [1112, 1092]
    else:
        expected_base_heights = [0, 0]
    actual_base_heights = [pre_height, pre_secondary] if split else [pre_height]
    assert actual_base_heights == expected_base_heights
    assert [p["height"] for p in starts] == [h + 12 for h in expected_base_heights]
    assert [p["xy"][1] for p in starts] == ([0, pre_height] if split else [0])
    assert all(
        p["source"] == at_recc["address"] and p["pitch"] == at_recc["pitch"] and p["width"] == 3888
        for p in starts
    )
    assert len(diagnostics) == (4 if split and mode_class == 0 and not experimental_halves else 0)
    assert all(m == "recfGetTopHeight()" for m in diagnostics)
    assert [aux_first, aux_second] == [pre_height, pre_secondary]
    return {
        "recc_input": at_recc,
        "original_flags": hex(get(SRC + 0x28, "I")[0]),
        "prepared": prepared,
        "starts": starts,
        "diagnostics": diagnostics,
        "lifecycle": lifecycle,
        "registers": registers,
        "mmio": phase1,
        "interrupts": callback_runs,
    }


def replay_variant(segments, profile, label, split, halves):
    frames = []

    def inspect(segs, source, geometry, mode_class):
        frame = device_case(segs, profile, source, geometry, mode_class, split, experimental_halves=halves)
        frames.append(frame)
        return frame

    upper = upstream.replay(segments, profile, label, probe=inspect)
    assert len(frames) == len(upper["frames"]) == 2
    for frame, upper_frame in zip(frames, upper["frames"]):
        frame["slot"] = upper_frame["slot"]
    return frames


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--dat", type=Path, required=True)
    args = p.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    result = {}
    variants = []
    for label in ("stock_5E", "A1_full_input_class4", "A1_full_input_custom_geometry"):
        variants.append((label, "fresh_phase7_split", True, False))
        variants.append((label, "no_options_control", False, False))
    variants.append(("A1_full_input_custom_geometry", "experimental_1456_plus_1456", True, True))
    for label, name, split, halves in variants:
        result[f"{label}_{name}"] = replay_variant(segments, profile, label, split, halves)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
