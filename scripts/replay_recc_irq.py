"""Replay the GFX100S 2.13 RECC interrupt, RTOS flags and cleanup, with controlled inputs.

--images expects the decoded rtos.bin, stream0.bin and stream1.bin. Alternatively
use --dat GXUP0004.DAT.
An IRQ is injected by calling its registered vector. Ready bits, scheduler
identity, IRQ-controller service boundaries and event-object attributes are
model inputs. No pixel device or camera clock is emulated.
"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct

import unicorn
from unicorn import arm_const as arm

IMAGES = {
    'rtos': (0x00040000, '584d41523762a1565f49b8852543dc81ec49dbbedc9078f3d3ce1e447fe36219'),
    'stream0': (0x01021000, 'eb5372dfda41009b969ccf148f031b3976230a6a9d249d0ea3d0588e6feab157'),
    'stream1': (0x01F28000, 'cf6c76fde4415ba452b7f5ad350f0b8f30ac39e888b5889e1289bd9d4078b9f2'),
}
RAM, SP, IRQ_SP, STOP = 0x70000000, 0x7000D000, 0x7000B000, 0x7000F000
EVENT, WAIT_WORD, JOB, TCB = (RAM + i for i in (0x1000, 0x1200, 0x2000, 0x3000))
TASK = 0x24  # destination task of the 0x129E worker route under test
VEC_CELL = 0x01871C9C
DRIVER, CB, COUNT, SPLIT, TASK_TARGET = 0x02954960, 0x029549A8, 0x02954B00, 0x02954A52, 0x039A6EAB
INPUT = 0xFFF8200C
STATUS, READY = 0xFFF82094, 0xFFF82000


class Replay:
    def __init__(self, segments, attribute=4):
        u = self.u = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
        u.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
        for base, size in [(0x40000, 0x24000), (0x1000000, 0x2A00000), (RAM, 0x10000), (0xFFF80000, 0x5000)]:
            u.mem_map(base, size)
        for base, data in segments.items():
            u.mem_write(base, data)
        self.posted = []
        self.mmio_writes = []
        self.ready = {STATUS: 0x111, READY: 1}
        self.vector = None
        self.in_irq = False
        self.put(0x5B600, TASK, 'I')
        self.put(0x631F0 + (TASK - 1) * 4, EVENT)
        self.put(EVENT, attribute)
        self.put(DRIVER, 4, 'B')  # modeled state after initial geometry preparation
        self.put(0x5BB0C, 0)
        self.put(0x5B5EC, 0)
        self.put(0x5B5F0, 0)
        self.put(TCB + 0x124 + 12, TCB)  # linkage used by RTOS if this task blocks
        # IRQ controller setup/teardown, architectural critical sections and cache clean.
        for pc in (
            0x012B59AC,
            0x012B5A54,
            0x0005ACD0,
            0x0005AB68,
            0x0005ABC4,
            0x0005AC50,
            0x0005ADA8,
            0x012B5BD0,
            0x012B92F0,
            0x012B5B08,
            0x012B5B1C,
            0x00048EB4,
            0x00048F38,
        ):
            self.hook(pc, lambda: self.ret(0))
        self.hook(0x012B5BA4, self.install)
        # Supply context predicates at CPU / RTOS boundaries. Posting and wait logic run natively.
        self.hook(0x00051F2C, lambda: self.ret(int(self.in_irq)))
        self.hook(0x00048E14, lambda: self.ret(0x5BC20 if self.in_irq else TCB))
        self.hook(0x00048DE8, lambda: self.ret(0))
        self.hook(0x00057DE0, lambda: self.ret(TASK))
        self.hook(0x012B6094, lambda: self.ret(TASK))
        self.hook(0x0005542C, lambda: self.ret(TCB))
        self.hook(0x012B65AC, lambda: self.posted.append((self.reg('r0'), self.reg('r1'))))
        # Real MMIO accessors are reached through these veneers. Readback models only
        # two externally changing registers; other control registers use scratch backing.
        self.hook(0x023221D0, self.read_mmio)
        self.hook(0x02322158, self.write_mmio)

    def reg(self, name, val=None):
        ident = getattr(arm, 'UC_ARM_REG_' + name.upper())
        if val is None:
            return self.u.reg_read(ident)
        self.u.reg_write(ident, val)

    def put(self, addr, val, fmt='I'):
        self.u.mem_write(addr, struct.pack('<' + fmt, val))

    def get(self, addr, fmt='I'):
        return struct.unpack('<' + fmt, self.u.mem_read(addr, struct.calcsize('<' + fmt)))[0]

    def hook(self, pc, func):
        self.u.hook_add(unicorn.UC_HOOK_CODE, lambda *_: func(), begin=pc, end=pc)

    def ret(self, val):
        self.reg('r0', val)
        self.reg('pc', self.reg('lr'))

    def run(self, pc, end, require=True, limit=20000):
        try:
            self.u.emu_start(pc, end, count=limit)
        except unicorn.UcError as exc:
            raise RuntimeError(f'pc={self.reg("pc"):#010x}, lr={self.reg("lr"):#010x}') from exc
        if require and self.reg('pc') != end:
            raise RuntimeError(f'{pc:#010x} stopped at {self.reg("pc"):#010x}, expected {end:#010x}')

    def call(self, pc, *args, stop=STOP):
        for i, a in enumerate(args):
            self.reg('r' + str(i), a)
        self.reg('sp', IRQ_SP if self.in_irq else SP)
        self.reg('lr', STOP)
        self.run(pc, stop)
        return self.reg('r0')

    def install(self):
        assert self.reg('r0') == 0x81
        self.vector = self.reg('r3')
        assert self.vector == 0x011E814C
        self.ret(0)

    def read_mmio(self):
        a = self.reg('r0')
        self.ret(self.ready[a] if a in self.ready else self.get(a))

    def write_mmio(self):
        addr, value = self.reg('r0'), self.reg('r1')
        self.mmio_writes.append((addr, value))
        self.put(addr, value)
        self.ret(0)

    def submit(self, address, split=0, record=None):
        assert self.get(DRIVER, 'B') == 4
        self.put(SPLIT, split, 'B')
        if record is None:
            record = struct.pack('<5Q2I', address, 0, 0, 0x74000000, 0, 0x022B6CD0, 0)
        assert len(record) == 48 and struct.unpack_from('<Q', record)[0] == address
        self.u.mem_write(JOB, record)
        self.reg('r6', JOB)
        self.call(0x022B7D30, stop=0x022B7D50)
        assert self.reg('r0') == 0 and self.get(TASK_TARGET, 'B') == TASK
        assert self.get(INPUT) == address and self.get(CB) == 0x022B6CD0
        assert self.get(VEC_CELL) == 0x021E922C and self.get(DRIVER, 'B') == 2
        return {
            'source_mmio': hex(self.get(INPUT)),
            'irq_handle': hex(self.get(0x02954968)),
            'vector': hex(self.vector),
            'handler': hex(self.get(VEC_CELL)),
        }

    def irq(self):
        self.in_irq = True
        self.call(self.vector)
        self.in_irq = False
        return {
            'driver_state': self.get(DRIVER, 'B'),
            'count': self.get(COUNT),
            'callback': hex(self.get(CB)),
            'posted_total': len(self.posted),
            'pending': hex(self.get(EVENT + 8)),
        }

    def wait(self, stop=STOP, result_address=WAIT_WORD):
        self.put(result_address, 0xBAD00BAD)
        self.call(0x012B64BC, 0x30, result_address, 0xFFFFFFFF, stop=stop)
        if stop == STOP:
            assert self.reg('r0') == 0
            return self.get(result_address)
        assert self.get(result_address) == 0xBAD00BAD
        return None

    def teardown(self, word):
        # Replay the code executed after the wait, through the cleanup result.
        self.reg('r11', SP - 0x100)
        self.put(SP - 0x100 - 40, word)
        self.reg('sp', SP - 0x200)
        self.run(0x022B7D68, 0x022B7D80)
        assert self.reg('r0') == 0 and self.reg('r6') == word
        assert self.get(VEC_CELL) == 0 and self.get(CB) == 0 and self.get(TASK_TARGET, 'B') == 0
        assert self.get(DRIVER, 'B') == 4
        # Decision after the subsequent housekeeping succeeds. Skip those independent calls.
        self.run(0x022B7DF0, 0x022B7DF8)
        return self.reg('r5')


def exercise(segments):
    normal = Replay(segments)
    results = {}
    frames = []
    for src in (0x60000000, 0x62000000):
        issued = normal.submit(src)
        observed = normal.irq()
        duplicate = normal.irq()  # injected before teardown; the copied callback is one-shot
        assert observed['posted_total'] == len(frames) + 1 == duplicate['posted_total']
        word = normal.wait()
        rc = normal.teardown(word)
        assert word == 0x10 and rc == 1
        late = normal.irq()  # old wrapper invoked after unregister and before next submission
        assert late['posted_total'] == duplicate['posted_total']
        frames.append(
            dict(
                submission=issued,
                first_vector=observed,
                duplicate=duplicate,
                consumed=hex(word),
                recc_success_bit=rc,
                after_unregister=late,
            )
        )
    results['two_serial_submissions_ready_before_wait'] = frames

    split = Replay(segments)
    split.submit(0x60000000, 1)
    first, second = split.irq(), split.irq()
    assert first['posted_total'] == 0 and first['count'] == 1 and first['callback'] == '0x22b6cd0'
    assert second['posted_total'] == 1 and second['count'] == 0 and second['callback'] == '0x0'
    assert split.teardown(split.wait()) == 1
    results['injected_two_phase_config'] = [first, second]

    delayed = Replay(segments)
    delayed.submit(0x60000000)
    # The normal -1 wait queues the actual waiter and reaches the scheduler switch.
    delayed.wait(stop=0x0004541C)
    assert delayed.get(TCB + 0x4C) == 0xFFFFFFFF
    assert delayed.get(EVENT + 12) == TCB + 0x124
    waiting = delayed.u.context_save()
    wait_sp = delayed.reg('sp')
    wait_pc_after_switch = delayed.reg('lr')
    # Wake the actual queued RTOS wait record. The scheduler dequeue routine is a boundary.
    # Stop at the RTOS function that adds a now-runnable task to the real scheduler list.
    delayed.in_irq = True
    delayed.call(delayed.vector, stop=0x00044FF4)
    assert delayed.get(WAIT_WORD) == 0x10 and delayed.get(EVENT + 12) == 0
    assert delayed.get(TCB + 0x11C) == 0 and delayed.get(EVENT + 8) == 0
    delayed.in_irq = False
    delayed.u.context_restore(waiting)
    delayed.reg('sp', wait_sp)
    delayed.run(wait_pc_after_switch, STOP)
    assert delayed.reg('r0') == 0
    rc = delayed.teardown(delayed.get(WAIT_WORD))
    assert rc == 1
    results['irq_after_task_blocks'] = dict(
        time_limit='0xffffffff',
        collected_word='0x10',
        reached_scheduler_sleep='0x0004541c',
        reached_runnable_queue='0x00044ff4',
        wait_return=0,
        recc_success_bit=rc,
    )

    controls = []
    for bits in (0x20, 0x30):
        other = Replay(segments)
        other.submit(0x60000000)
        other.put(EVENT + 8, bits)  # control injection, not a discovered RECC fault source
        word = other.wait()
        assert word == bits and other.get(COUNT) == 0
        rc = other.teardown(word)
        assert rc == 0
        controls.append(dict(injected=hex(bits), observed=hex(word), recc_success_bit=rc))
    results['synthetic_non_success_flag'] = controls

    gate = Replay(segments)
    gate.submit(0x60000000)
    gate.irq()
    assert gate.wait() == 0x10
    gate.ready[STATUS] = 0x11
    gate.call(0x021EA534, stop=0x021EB024)
    gate.run(0x021EB024, 0x021EB034, require=False, limit=240)
    assert gate.reg('pc') != 0x021EB034 and gate.get(VEC_CELL) == 0x021E922C
    gate.ready[STATUS] = 0x111
    gate.run(gate.reg('pc'), 0x021EB034)
    gate.ready[READY] = 0
    gate.run(gate.reg('pc'), 0x021EA8BC)
    gate.run(0x021EA8BC, 0x021EA8CC, require=False, limit=240)
    assert gate.reg('pc') != 0x021EA8CC and gate.get(VEC_CELL) == 0
    gate.ready[READY] = 1
    gate.run(gate.reg('pc'), STOP)
    assert gate.get(DRIVER, 'B') == 4
    results['cleanup_status_gate'] = {
        'received': '0x10',
        '0xfff82094': '0x11 blocks, 0x111 passes',
        '0xfff82000': 'bit0=0 blocks after unregister, bit0=1 passes',
    }

    stale = Replay(segments)
    first_issued = stale.submit(0x60000000)
    stale.irq()
    assert stale.teardown(stale.wait()) == 1
    second_issued = stale.submit(0x62000000)
    stale.irq()  # hypothetical old IRQ delivered after re-registration, indistinguishable to vector
    assert stale.posted == [(TASK, 0x10), (TASK, 0x10)]
    assert first_issued['irq_handle'] != second_issued['irq_handle']
    results['hypothetical_old_vector_after_reregister'] = dict(
        registration_handles=[first_issued['irq_handle'], second_issued['irq_handle']],
        current_input=second_issued['source_mmio'],
        task_flag=hex(stale.get(EVENT + 8)),
        interpretation='Generation is in the registration handle. The IRQ wrapper supplies its line, not the old handle. Physical retention of IRQ is untested.',
    )
    return results


def main():
    p = argparse.ArgumentParser(description=__doc__)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument('--images', type=Path)
    group.add_argument('--dat', type=Path)
    opts = p.parse_args()
    if opts.images:
        segments = {base: (opts.images / (name + '.bin')).read_bytes() for name, (base, _) in IMAGES.items()}
    else:
        from replay_movie_events import read_segments_and_profile

        segments, _ = read_segments_and_profile(opts.dat)
    for base, digest in IMAGES.values():
        assert sha256(segments[base]).hexdigest() == digest
    result = exercise(segments)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
