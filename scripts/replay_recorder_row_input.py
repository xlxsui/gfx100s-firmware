"""Replay a recorder input descriptor with two producer events from GFX100S 2.13.

The event generator, address lookup, metadata-to-class basic block, crop arithmetic
and first recorder descriptor constructor execute original code. Mode/class/registry
overrides are explicit positive controls. The scheduler, sensor and encoder are not
emulated. Pixel accesses count original CPU instructions in these tested segments.
"""

import argparse
import json
from hashlib import sha256
import struct
from pathlib import Path

import unicorn
from unicorn import arm_const as arm
from recorder_processing_input import processing_input
from replay_movie_events import read_segments_and_profile
from replay_recorder_slots import slot_cpu

RAM, STOP = 0x70000000, 0x7004F000
CFG = 0x04E08000
EVENT, MESSAGE, CTX = RAM + 0x4000, RAM + 0x6000, RAM + 0x9000
STACK, TEMP_FP = RAM + 0x42000, RAM + 0x47000
PRIVATE_GEOMETRY = RAM + 0x28000
STOCK_CLASS4 = 0x02736AA8
FULL = (7936, 7764, 2912)


def replay(segments, profile, case, probe=processing_input):
    full_input = case in ("A1_full_input", "A1_full_input_class4", "A1_full_input_custom_geometry")
    custom = case == "A1_full_input_custom_geometry"
    mode = 0x5E if case == "stock_5E" else 0xA1
    cpu = slot_cpu(segments)
    for base, amount in [
        (0x018C3000, 4096),
        (CFG, len(profile)),
        (0x01B1D000, 0x2000),
        (0x02D78000, 4096),
        (0x02D7D000, 4096),
        (0x02DA3000, 0x3000),
        (0x02FEC000, 4096),
        (0x033CF000, 4096),
        (0x0343E000, 0x2000),
        (0x03440000, 0x2000),
        (0x03505000, 4096),
        (0x0350F000, 0x2000),
        (0x03517000, 0x2000),
        (0x02D69000, 4096),
        (0x02A35000, 0x3000),
        (0x02A1E000, 4096),
        (0x0399B000, 4096),
        (0x034E9000, 4096),
        (0x0337A000, 4096),
        (RAM, 0x50000),
    ]:
        cpu.mem_map(base, amount)

    def put(a, fmt, *values):
        cpu.mem_write(a, struct.pack("<" + fmt, *values))

    def get(a, fmt):
        return struct.unpack("<" + fmt, cpu.mem_read(a, struct.calcsize("<" + fmt)))

    def rd(name):
        return cpu.reg_read(getattr(arm, "UC_ARM_REG_" + name.upper()))

    def reg(**vals):
        for n, v in vals.items():
            cpu.reg_write(getattr(arm, "UC_ARM_REG_" + n.upper()), v)

    def run(start, end, **vals):
        reg(**vals)
        cpu.ctl_flush_tb()
        try:
            cpu.emu_start(start, end, count=250000)
        except unicorn.UcError as exc:
            raise RuntimeError(f"{case}: {start:#x} stopped at {rd('pc'):#x}") from exc
        assert rd("pc") == end, (hex(rd("pc")), hex(end))

    def call(start, end=STOP, **vals):
        run(start, end, sp=STACK, lr=STOP, **vals)

    def skip(uc, pc, size, data):
        reg(pc=rd("lr"))

    for pc in (0x01328EE4, 0x01328F1C, 0x025B52B8):
        cpu.hook_add(unicorn.UC_HOOK_CODE, skip, begin=pc, end=pc)
    current_task = 0x4A

    def task_id(uc, pc, size, data):
        reg(r0=current_task, pc=rd("lr"))

    cpu.hook_add(unicorn.UC_HOOK_CODE, task_id, begin=0x012B6094, end=0x012B6094)

    def clock(uc, pc, size, data):
        reg(r0=0, pc=rd("lr"))

    cpu.hook_add(unicorn.UC_HOOK_CODE, clock, begin=0x012B5F28, end=0x012B5F28)
    diagnostics = []

    def log(uc, pc, size, data):
        diagnostics.append(bytes(cpu.mem_read(rd("r0"), 32)).split(b"\0")[0].decode("ascii"))
        reg(pc=rd("lr"))

    cpu.hook_add(unicorn.UC_HOOK_CODE, log, begin=0x02311548, end=0x02311548)
    cpu.mem_write(CFG, bytes(profile))
    put(0x018C3CF0, "I", CFG)
    put(0x02FECD64, "B", 3)
    put(0x035059C0, "B", 1)
    put(0x0350FD60, "B", mode)
    bank = RAM + 0x1000
    call(0x0232CF20, r0=bank - 0x10)
    indices = (0, 1) if full_input else (0, 4)
    timeline = []
    if custom:
        from marker_frames import write_tagged_frame, read_tagged_frame
    if full_input:
        # Supply two device regions at the allocator input. The slot builder, 0x24D3ED4
        # and its broadcast helper must produce every downstream address and dimension.
        records = RAM + 0x27000
        put(0x02734DA0 + (3 * 0x21 + 0x19) * 8, "H", 2)
        put(0x02734DA4 + (3 * 0x21 + 0x19) * 8, "I", records)
        put(bank + 0x400, "I", 2)
        for index, address in enumerate((0x60000000, 0x62000000)):
            put(bank + 16 * index, "QI", address, FULL[0] * FULL[2])
            put(records + index * 48 + 0x10, "QI", address, FULL[0] * FULL[2])
        assert get(0x0275B5AC, "8I") == tuple([0] * 8)
        put(0x0275B5AC + 16, "4I", 0, 0, 2912, 3882)
    call(0x024D0564, r0=bank, r1=mode)
    put(0x035179B8 + 0x5BC, "B", 1)  # entry forced for the unsupported A1 configuration
    call(0x024D3ED4, 0x024D4328, r0=mode)
    count, slots = get(0x02DA5730, "2I")
    assert count == (2 if full_input else 10)
    if full_input:
        first_descriptor = 0x02DA39F0
        for at in (0x38, 0x40):
            assert get(first_descriptor + at, "Q") == (0x60000000,)
        assert get(first_descriptor + 0x50, "3I") == (2912, 3882, 7936)
        for index, address in enumerate((0x60000000, 0x62000000)):
            assert get(slots + index * 64 + 0x18, "Q") == (address,)
            assert get(slots + index * 64 + 0x20, "4I") == (2912, 3882, 2912, 3968)
        timeline.append(
            dict(
                step="native_input_descriptor",
                address="0x60000000",
                width=3882,
                height=2912,
                pitch=7936,
                selected_slot_count=count,
            )
        )
    if custom:
        # Use a private recorder geometry for the unclassified mode in this case.
        cpu.mem_write(PRIVATE_GEOMETRY, bytes(cpu.mem_read(STOCK_CLASS4, 0x120)))
        put(PRIVATE_GEOMETRY + 0x28, "2I", 3882, 2912)
        put(PRIVATE_GEOMETRY + 0x88, "I", 3968)

        def geometry(uc, pc, size, data):
            assert rd("r0") == 0
            reg(r0=PRIVATE_GEOMETRY, pc=rd("lr"))

        cpu.hook_add(unicorn.UC_HOOK_CODE, geometry, begin=0x02295D1C, end=0x02295D1C)

    def invalid(uc, access, address, size, value, data):
        raise RuntimeError(f"{case}: unmapped {address:#x} at {rd('pc'):#x}")

    cpu.hook_add(unicorn.UC_HOOK_MEM_INVALID, invalid)

    def state(i):
        slot = slots + i * 64
        return [get(slot + 0x30, "B")[0], get(slot + 0x34, "I")[0], get(slot + 0x38, "B")[0]]

    base = 0x035179B8
    put(base + 0x5BC, "B", 1)  # conditional entry to the event writer; native A1 gate is closed
    if custom:
        put(base + 0x5C8, "I", 2)
        put(0x034E99F8, "I", 0x4F)
        call(0x024D360C)
        assert state(0) == [3, 0, 0]
        call(0x024D441C, 0x0235ED9C)
        assert get(rd("r0") + 0x40, "Q") == (0x62000000,) and state(1)[0] == 1, (
            hex(get(rd("r0") + 0x40, "Q")[0]),
            state(0),
            state(1),
        )
        timeline.append({"step": "next_target_requested", "slot": 1, "address": "0x62000000"})

    def complete_and_hold(index):
        put(base + 0x5C4, "I", index)
        put(EVENT + 0x78, "I", 0)
        for irq in (1, 2):
            call(0x024D8338, r0=irq, r1=0, r2=0x02404188)
        call(0x024D8338, 0x02404188, r0=4, r1=0, r2=0x02404188)
        assert rd("r1") == index and rd("lr") == 0x024D8440
        run(0x02404188, 0x0239EE5C)
        assert rd("r0") == 0x98 and get(rd("r1"), "I") == (index,)
        call(0x024D8440, 0x024D846C, r4=base, r11=TEMP_FP)
        call(0x024D360C)
        assert state(index) == [4, 0x10, 1]
        timeline.append({"step": "held", "slot": index, "state": state(index)})

    def release(index):
        nonlocal current_task
        current_task = 0x20
        call(0x023392AC, 0x012B6C9C, r9=CTX)
        msg, _, dst, size, payload = get(rd("r1"), "HBBII")
        assert (rd("r0"), msg, dst, size, get(payload, "I")[0]) == (0x4F, 0x158F, 0x4F, 4, index)
        put(0x035059BC, "I", payload - 16)
        run(0x024B8B44, 0x024CD654, sp=RAM + 0x30000, lr=STOP, r0=0x028DF924, r1=6, r2=msg)
        run(0x024CD654, 0x024D36E8)
        assert rd("r0") == index
        run(0x024D36E8, STOP)
        assert state(index) == [0, 0, 0]
        timeline.append({"step": "returned_0x158f", "slot": index, "state": state(index)})
        current_task = 0x4A

    events = []
    access_log = []

    def access(uc, op, address, size, value, data):
        access_log.append((rd("pc"), address, size))

    for frame, index in enumerate(indices, 1):
        native = get(slots + index * 64 + 0x18, "Q")[0]
        pitch, active, rows = FULL if full_input else (8192, 7774, 2204)
        # Stock allocations have room for 2204 of these rows. The conditional full
        # input maps all 2912 rows. The first and last active samples both carry
        # the frame ID plus row number; writes come from the host, not the recorder.
        mapped = native & ~4095
        cpu.mem_map(mapped, ((native - mapped + pitch * rows + 4095) // 4096) * 4096)
        pixels = bytearray(pitch * rows)
        for y in range(rows):
            marker = (frame << 13) | y
            struct.pack_into("<H", pixels, y * pitch, marker)
            struct.pack_into("<H", pixels, y * pitch + active - 2, marker)
        if custom:
            write_tagged_frame(cpu, native, pitch, frame)
        else:
            cpu.mem_write(native, bytes(pixels))
        pixel_watch = cpu.hook_add(
            unicorn.UC_HOOK_MEM_READ | unicorn.UC_HOOK_MEM_WRITE,
            access,
            begin=native,
            end=native + len(pixels) - 1,
        )
        access_log.clear()
        diagnostics.clear()
        cpu.mem_write(EVENT, bytes(4096))
        if frame == 1 or not custom:
            cpu.mem_write(CTX, bytes(0x9000))
        else:
            assert get(CTX + 0x7A04, "I") == (0,)
        if custom:
            if frame == 2:
                call(0x024D360C)
            assert state(index) == [3, 0, 0]
        else:
            put(slots + index * 64 + 0x30, "B", 3)
            put(base + 0x5C8, "I", count)
        put(0x035059BC + 4 * (0x4972 + index), "I", EVENT)
        call(0x024D849C, 0x024D852C)
        assert get(EVENT, "I") == (index,)
        call(0x024D85F0, 0x024D85F8, r6=0x0350F9B8, r4=EVENT)
        call(0x024D86F8, 0x024D8788, r4=EVENT, r5=index, r11=TEMP_FP)
        addr = get(EVENT + 8, "Q")[0]
        evpitch, evspan = get(EVENT + 0x18, "2I")
        assert addr == native and get(EVENT + 0xDD, "B") == (mode,)
        assert (evpitch, evspan) == (
            (7936, 23109632) if full_input else ((8192, 18055168) if mode == 0x5E else (0, 0))
        )
        put(0x02D7821C, "I", 0x0232EB68)
        if custom:
            complete_and_hold(index)
        call(0x0239FB7C, 0x012B6C9C, r0=0x17, r1=EVENT)
        msg, _, dst, size, payload = get(rd("r1"), "HBBII")
        assert (rd("r0"), msg, dst, size, get(payload, "I")[0]) == (0x20, 0x126E, 0x20, 0x30, EVENT)
        put(MESSAGE, "H", msg)
        cpu.mem_write(MESSAGE + 0x10, bytes(cpu.mem_read(payload, size)))
        call(0x0232DF88, 0x02313D20, r0=CTX, r1=MESSAGE, r2=1)
        assert get(CTX + 0x7A04, "I") == (index,)
        args = cpu.context_save()
        (substruct,) = get(rd("sp") + 4, "I")
        assert substruct == EVENT + 0xBC
        # Replay the mode-reading block of this metadata helper on its own stack.
        # Other metadata and unrelated ISP configuration calls are not emulated.
        put(TEMP_FP + 8, "I", substruct)
        run(0x02314F30, 0x02314F48, r11=TEMP_FP, r4=CTX, sp=TEMP_FP - 0x300)
        (cls,) = get(CTX + 0xE8C, "I")
        assert cls == (4 if mode == 0x5E else 0)
        if case == "A1_full_input_class4":
            put(CTX + 0xE8C, "I", 4)
        cpu.context_restore(args)
        run(0x0232E114, 0x0232E11C)
        geom = rd("r0")
        descriptor = None
        downstream = None
        if geom != 0x02736F28:
            assert geom == (PRIVATE_GEOMETRY if custom else STOCK_CLASS4)
            run(0x0232E11C, 0x0232E1A0)
            out = CTX + 0x38
            assert get(out + 8, "Q") == (addr,)
            span, stride, rowbytes, nrows = get(out + 0x18, "4I")
            assert (stride, rowbytes, nrows) == (FULL if custom else (8192, 7774, 2208))
            assert span == stride * nrows
            descriptor = {
                "address": hex(addr),
                "span": span,
                "pitch": stride,
                "row_bytes": rowbytes,
                "rows": nrows,
            }
            downstream = probe(
                segments, bytes(cpu.mem_read(out, 0x30)), bytes(cpu.mem_read(geom, 0x120)), 0 if custom else 4
            )
            assert downstream['recc_input'] == descriptor

        else:
            assert cls == 0 and get(geom + 8, "I") == (0,)
        assert not access_log
        cpu.hook_del(pixel_watch)
        check_tags = []
        synced = None
        if custom:
            assert state(index) == [4, 0x10, 1]
            timeline.append({"step": "recorder_descriptor", "slot": index, "descriptor": descriptor})
            synced = read_tagged_frame(cpu, index, descriptor, frame)
            assert state(index) == [4, 0x10, 1]
            timeline.append(
                {"step": "test_reader_completed", "slot": index, "matched_rows": synced["matched_rows"]}
            )
            release(index)
        else:
            for y in range(rows):
                marker = (frame << 13) | y
                assert get(native + y * pitch, "H") == (marker,) and get(native + y * pitch + active - 2, "H") == (
                    marker,
                )
                if y in (0, rows - 1):
                    check_tags.append(marker)
        events.append(
            dict(
                slot=index,
                event_address=hex(addr),
                event_pitch=evpitch,
                event_span=evspan,
                class_from_native_mode=cls,
                geometry_record=hex(geom),
                output_descriptor=descriptor,
                processing_probe=downstream,
                injected_marker_rows=rows,
                first_last_marker=check_tags,
                observed_cpu_pixel_accesses=len(access_log),
                diagnostics=list(diagnostics),
                synchronized_marker_read=synced,
            )
        )
        if not custom:
            # Each original-layout or negative receive probe supplies an independent ready slot.
            put(slots + index * 64 + 0x30, "B", 0)
    if custom:
        call(0x024D441C, 0x0235ED9C)
        assert get(rd("r0") + 0x40, "Q") == (0x60000000,) and state(0) == [1, 0, 0]
        timeline.append({"step": "next_target_requested", "slot": 0, "address": "0x60000000"})
        # Reuse the selected and returned A address with a different existing marker
        # pattern; this is a host-scheduled device write, not virtual sensor timing.
        source_a = 0x60000000
        first, second = (item["synchronized_marker_read"] for item in events)
        old_source_digest = sha256(cpu.mem_read(source_a, FULL[0] * FULL[2])).hexdigest()
        write_tagged_frame(cpu, source_a, FULL[0], 2)
        reused_digest = sha256(cpu.mem_read(source_a, FULL[0] * FULL[2])).hexdigest()
        assert old_source_digest != reused_digest
        assert reused_digest == sha256(cpu.mem_read(0x62000000, FULL[0] * FULL[2])).hexdigest()
        for retained in (first, second):
            data = cpu.mem_read(int(retained["saved_copy_address"], 16), retained["checked_bytes"])
            assert sha256(data).hexdigest() == retained["sha256"]
        timeline.append(
            {
                "step": "modeled_overwrite_after_return",
                "slot": 0,
                "source_now_has_frame": 2,
                "source_changed": True,
                "saved_frame_hashes_after_overwrite": [first["sha256"], second["sha256"]],
            }
        )
    return {"case": case, "producer_gate_forced": mode == 0xA1, "frames": events, "timeline": timeline}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dat", type=Path, required=True)
    args = parser.parse_args()
    segments, profile = read_segments_and_profile(args.dat)
    cases = ("stock_5E", "stock_A1", "A1_full_input", "A1_full_input_class4", "A1_full_input_custom_geometry")
    print(json.dumps([replay(segments, profile, case) for case in cases], indent=2))


if __name__ == "__main__":
    main()
