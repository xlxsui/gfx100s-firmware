"""GFX100S 2.13. Replay the native 0x15c8 worker with synthetic asynchronous input.
Usage: python scripts/replay_raw_order.py --dat GXUP0004.DAT   (unicorn==2.1.4)
"""

import argparse
import json
import struct
from collections import Counter, deque
from pathlib import Path

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments_and_profile

# Hardware init, peripheral transactions, tracing, OS lock boundaries.
# The worker, its nested ISR, actual descriptor producer and underlying mode/config
# checks continue to execute their own native instructions.
PERIPHERALS = {
    0x023221C0,
    0x024FD8B8,
    0x02366300,
    0x0235E8C4,
    0x0135D328,
    0x0135D3D4,
    0x0243CFEC,
    0x0238FD08,
    0x0236329C,
    0x01361990,
    0x013334C0,
    0x02504318,
    0x0250CE10,
    0x0250A4B0,
    0x0250A47C,
    0x0237B484,
    0x01328EE4,
    0x01328F1C,
    0x02379E88,
    0x02379EE4,
    0x023873E0,
    0x023859FC,
    0x02385888,
    0x0238204C,
    0x02382A64,
    0x0237E554,
    0x0237E60C,
    0x0238565C,
    0x0237E1A4,
    0x0237E434,
    0x0237E48C,
    0x0235CDA8,
    0x0237AEB8,
    0x023879E0,
    0x0237AEFC,
    0x0237AF2C,
    0x0237AEA4,
    0x0237A1D8,
    0x0237A590,
    0x0237AC24,
    0x0237A48C,
    0x0238F0A4,
    0x021F1F48,
    0x0237AC9C,
    0x0235DA5C,
}
ARM_RANGE = (0x024DB7B8, 0x024DC9E8)


def probe(profile, images, pick, op, d2, d3, service, irq_schedule="at_stop"):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    cfg, sp, stop = 0x04E08000, 0x70015000, 0x7001F000
    for base, size in [
        (0x40000, 0x30000),
        (0x01000000, 0x02800000),
        (cfg, 0x72000),
        (cfg + 0x720000, 0x3000),
        (0x70000000, 0x20000),
        (0xFFF6C000, 0x1000),
    ]:
        cpu.mem_map(base, size)
    for base, data in images:
        cpu.mem_write(base, data)
    cpu.mem_write(cfg, profile)
    for index, value in ((0xAC, pick), (0xD2, d2), (0xD3, d3)):
        cpu.mem_write(cfg + index, bytes([value]))

    def reg(name):
        return cpu.reg_read(getattr(arm, "UC_ARM_REG_" + name.upper()))

    def regs(**args):
        for name, value in args.items():
            cpu.reg_write(getattr(arm, "UC_ARM_REG_" + name.upper()), value)

    def get(addr, fmt="I"):
        return struct.unpack("<" + fmt, cpu.mem_read(addr, struct.calcsize("<" + fmt)))[0]

    def put(addr, value, fmt="I"):
        cpu.mem_write(addr, struct.pack("<" + fmt, value))

    def ret(value=0):
        regs(r0=value, pc=reg("lr"))

    trace = []
    stub_hits = Counter()
    recent = deque(maxlen=16)
    callback = {}
    waits = []
    modes = []
    frames = []

    def group_addr(task):
        return 0x6627C + (task - 1) * 16

    def group_flags(task):
        return get(group_addr(task) + 8)

    scheduled = []
    counted = Counter()

    if service:
        put(0x019FAE30, 1, "B")
        put(cfg + 0x80, op, "B")

    def event(kind, **values):
        trace.append(dict(event=kind, **values))

    def hook(uc, pc, size, data):
        recent.append(pc)
        if ARM_RANGE[0] <= pc <= ARM_RANGE[1]:
            counted["worker_instructions"] += 1
        if pc in (0x00048E14, 0x00048DE8, 0x00048EB4, 0x00048F38):
            # User, task, and ISR contexts are synthesized; the native posting,
            # clearing and wait-match logic operates on real RTOS event objects.
            ret()
        elif pc == 0x00057DE0:
            ret(0x4F)
        elif pc in PERIPHERALS:
            stub_hits[pc] += 1
            ret()
        elif pc == 0x012B6624:
            event("clear_task_flags", task="0x4f")
        elif pc == 0x0135E258:
            callback[2] = reg("r0")
            ret()
        elif pc == 0x01327850:
            assert reg("r0") == 0 and reg("r1") == 0x024DB3A4
            callback[1] = reg("r1")
            put(reg("r3"), 17)
            event("register_source", source=0, callback=hex(reg("r1")))
            ret()
        elif pc == 0x01327758:
            assert reg("r0") == 2 and reg("r1") == 0x024DB46C
            callback[0x2000] = reg("r1")
            event("register_source", source=2, callback=hex(reg("r1")))
            ret()
        elif pc == 0x01327B58:
            event("release_source", source=reg("r0"), handle=reg("r1"))
            ret()
        elif pc == 0x013277E8:
            event("remove_source", source=reg("r0"))
            ret()
        elif pc == 0x0250A7D8:
            packet = reg("r0")
            mode = get(packet + 9, "B")
            modes.append(mode)
            put(0x033CF4E8, mode, "B")
            put(0x0337A4E2, mode, "B")
            event("mode_request", mode=hex(mode), worker_call=hex(reg("lr") - 4))
            ret()
        elif pc == 0x0235EAD4:
            desc = reg("r2")
            base = get(desc, "Q")
            assert base == get(desc + 8, "Q") == 0x80000000 and reg("r3") == 0x024DB438
            event(
                "ccd_submit",
                callback=hex(reg("r3")),
                width=get(desc + 28),
                height=get(desc + 24),
                pitch=get(desc + 32),
                address=hex(base),
                worker_call=hex(reg("lr") - 4),
            )
            counted["submits"] += 1
        elif pc == 0x0235F080:
            if irq_schedule == "after_source0" and not counted["early_irq"]:
                counted["early_irq"] = 1
                scheduled.append(get(0x02D91FD8))
                cpu.emu_stop()
                return
            event("ccd_stop_request", before_state=get(0x02D91F88, "B"))
        elif pc == 0x0235D498:
            event("ccd_irq", driver_state=get(0x02D91F88, "B"), previous_irq_count=get(0x02D921B2, "B"))
        elif pc == 0x024DB438:
            frames.append(reg("r2"))
            event("ccd_success_callback", status=reg("r0"), address=hex(reg("r2")))
        elif pc == 0x0235E1C4:
            event("ccd_release", before_state=get(0x02D91F88, "B"))
        elif pc == 0x024DCA4C:
            event("worker_return", result=reg("r0"))
            assert reg("r0") == 1
        elif pc == 0x023A2814 or pc == 0x02206A08:
            event("completion_bridge" if pc == 0x023A2814 else "client_callback", status=reg("r0"))
        elif pc == 0x012B65AC:
            task, mask = reg("r0"), reg("r1")
            event("post", task=hex(task), mask=hex(mask), previous_flags=hex(group_flags(task)))
        elif pc == 0x024DB4D0:
            counted["wait_at"] = reg("lr") - 4
            waits.append(reg("r0"))
            event("wait", mask=hex(reg("r0")), worker_call=hex(reg("lr") - 4))
        elif pc == 0x012B64BC:
            mask = reg("r0")
            assert reg("r2") == 0xFFFFFFFF
            flags = group_flags(0x4F)
            if irq_schedule == "before_source0" and counted["wait_at"] == 0x024DC478 and not counted["early_irq"]:
                counted["early_irq"] = 1
                scheduled.append(get(0x02D91FD8))
                cpu.emu_stop()
            elif (
                irq_schedule == "after_source0"
                and counted["wait_at"] == 0x024DC600
                and not counted["terminal_irq"]
            ):
                counted["terminal_irq"] = 1
                scheduled.append(get(0x02D91FD8))
                cpu.emu_stop()
            elif flags & mask:
                event("rtos_wait_match", mask=hex(mask), available=hex(flags))
            else:
                scheduled.append(get(0x02D91FD8) if mask == 8 else callback[mask])
                cpu.emu_stop()
        elif pc == 0x0250D0A0:
            event("compute_optional_source_2_count", active_driver_service=get(0x019FAE30, "B"))
        elif pc == 0x024DBD0C:
            counted["source_2_waits"] = reg("r0") & 0xFF
            event("optional_source_2_count", count=counted["source_2_waits"])

    cpu.hook_add(unicorn.UC_HOOK_CODE, hook)

    def run(start, end, **args):
        regs(**args)
        cpu.ctl_flush_tb()
        pos = start
        while True:
            try:
                cpu.emu_start(pos, end, count=400000)
            except unicorn.UcError as error:
                raise RuntimeError(
                    f"{reg('pc'):#x}, recent={[hex(i) for i in recent]}, last={trace[-12:]}"
                ) from error
            pos = reg("pc")
            if pos == end:
                break
            if not scheduled:
                raise RuntimeError(f"stalled at {pos:#x}, trace={trace[-10:]}, recent={[hex(i) for i in recent]}")
            pending = scheduled.pop()
            assert pos in (0x012B64BC, 0x0235F080) and pending
            context = cpu.context_save()
            run(pending, 0x7001E000, sp=0x7001A000, lr=0x7001E000)
            cpu.context_restore(context)

    # Install native auto-clear event group objects. 012B5BE8 selects attr 4
    # except for task descriptors carrying its 0xa5f0a5f0 magic value.
    put(0x7000F000, 4)
    for task in (0x4F, 0x33):
        run(0x0004B104, stop, r0=task, r1=0x7000F000, sp=sp, lr=stop)
        assert get(0x631F0 + (task - 1) * 4) == group_addr(task)
    put(0x018C3CF0, cfg)
    put(0x02D91F80, 3, "B")
    # The low-level timing service and hardware prepare calls are simulated. Use
    # an already-ready capture engine and exercise the original active->stop->idle state.
    run(0x0220823C, 0x024B8BF0, sp=sp, lr=stop, r0=op)
    msg, packet, n = reg("r0"), reg("r1"), reg("r2")
    assert (msg, n) == (0x15C8, 0x38)
    mailbox = 0x034E9A00
    put(mailbox, msg, "H")
    cpu.mem_write(mailbox + 0x10, bytes(cpu.mem_read(packet, n)))
    run(0x024B8B44, stop, r0=0x028DF7FC, r1=4, r2=msg, sp=sp, lr=stop)
    assert frames == [0x80000000] * (1 if irq_schedule == "at_stop" else 2) and counted["submits"] == 1
    assert get(0x02D91F8C) == 0 and group_flags(0x33) == 0x400000 and get(0x0354C678, "B") == 0
    assert modes == [get(0x0275AC90 + pick, "B"), get(0x0275AC90 + pick, "B") if d2 & 1 else 0x7E]
    assert waits == [2, 1, 1] + [1] * d3 + [0x2000] * counted["source_2_waits"] + [1, 8, 1]
    assert get(0x02D91F80, "B") == 2
    return {
        "config": {
            "AC": pick,
            "A9": profile[0xA9],
            "D2": d2,
            "D3": d3,
            "DE": profile[0xDE],
            "C6": profile[0xC6],
            "service_active_019fae30": service,
            "service_command_key_80": (hex(op) if service else hex(profile[0x80])),
        },
        "command": hex(op),
        "worker_instructions_executed": counted["worker_instructions"],
        "submit_count": counted["submits"],
        "native_flags": {hex(t): hex(group_flags(t)) for t in (0x33, 0x4F)},
        "irq_schedule": irq_schedule,
        "callbacks": len(frames),
        "driver_state_end": get(0x02D91F80, "B"),
        "native_wait_masks": [hex(i) for i in waits],
        "mode_requests": [hex(i) for i in modes],
        "trace": trace,
        "mocked_leaf_calls_observed": {hex(k): v for k, v in sorted(stub_hits.items())},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', type=Path, required=True)
    segments, profile = read_segments_and_profile(parser.parse_args().dat)
    images = tuple(segments.items())
    cases = [
        (profile[0xAC], 0x8A, 0, 0, 0),
        (2, 0x8A, 0, 0, 0),
        (2, 0x8B, 0, 0, 0),
        (2, 0x8A, 1, 0, 0),
        (2, 0x8A, 0, 2, 0),
        (2, 0x8A, 0, 0, 1),
        (2, 0x8B, 0, 0, 1),
        (2, 0x8A, 0, 0, 1, "before_source0"),
        (2, 0x8A, 0, 0, 1, "after_source0"),
        (2, 0x8B, 0, 0, 1, "before_source0"),
        (2, 0x8B, 0, 0, 1, "after_source0"),
    ]
    print(json.dumps([probe(profile, images, *case) for case in cases], indent=2))


if __name__ == "__main__":
    main()
