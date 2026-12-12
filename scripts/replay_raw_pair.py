"""用 GFX100S 2.13 两次 RAW 请求和两幅合成图案核对缓冲复用及整帧平均。

原始 ARM 代码提交请求、处理成功回调、设置和消费事件标志、累加并回写均值。
任务切换、队列分配与投递、两次设备写入由模型提供。仅在内存中将 AC 和 81 设为 2。
"""

import argparse
from array import array
import csv
from hashlib import sha256
from pathlib import Path
import struct
import sys

import unicorn
from unicorn import arm_const as arm

from replay_movie_events import read_segments_and_profile


RAW = 0x80000000
PITCH = 7936
SPAN = PITCH * 2956
SUMS = RAW + SPAN
GUARD = SUMS + 2 * SPAN
SCRATCH = 0x70000000
PROFILE = 0x04E08000
WAITER = 0x33
WORKER = 0x4F
FLAG = 0x400000
COLUMNS = (
    'point',
    'request',
    'mode',
    'address',
    'span_bytes',
    'raw_sha256',
    'accumulator_sha256',
    'raw_last_u16',
    'sum_last_u32',
    'mask',
)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def pattern_bytes(kind, values):
    """将同一已知图案扩展到全部 11,729,408 个位置，以小端字节作为预期值。"""
    block = array(kind, values)
    check(block.itemsize == {'H': 2, 'I': 4}[kind], '系统的整数宽度与回放格式不一致')
    if sys.byteorder != 'little':
        block.byteswap()
    encoded = block.tobytes()
    repeats, tail = divmod(SPAN // 2 * block.itemsize, len(encoded))
    return encoded * repeats + encoded[:tail]


def replay(segments, profile):
    cpu = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_ARM)
    cpu.ctl_set_cpu_model(arm.UC_CPU_ARM_CORTEX_A15)
    for address, data in segments.items():
        cpu.mem_map(address, (len(data) + 4095) & ~4095, unicorn.UC_PROT_READ | unicorn.UC_PROT_EXEC)
        cpu.mem_write(address, data)
    for address, size in (
        (0x018C3000, 0x1000),
        (0x019D7000, 0x1000),
        (0x019F9000, 0x2000),
        (0x02DA1000, 0x1000),
        (0x0337A000, 0x1000),
        (0x033CF000, 0x1000),
        (0x0343E000, 0x2000),
        (0x03444000, 0x1000),
        (0x034E9000, 0x1000),
        (0x0354C000, 0x1000),
        (0x63000, 0x1000),
        (SCRATCH, 0x20000),
        (PROFILE, len(profile)),
        (PROFILE + 0x720000, 0x3000),
        (RAW, (GUARD + 4 - RAW + 4095) & ~4095),
    ):
        cpu.mem_map(address, size, unicorn.UC_PROT_READ | unicorn.UC_PROT_WRITE)
    # RTOS 数据段在同一映射末页。保留这一页的原代码。
    cpu.mem_protect(0x5B000, 0x1000, unicorn.UC_PROT_ALL)

    def get(address, fmt):
        return struct.unpack('<' + fmt, cpu.mem_read(address, struct.calcsize('<' + fmt)))

    def put(address, fmt, *values):
        cpu.mem_write(address, struct.pack('<' + fmt, *values))

    def reg(name):
        return cpu.reg_read(getattr(arm, 'UC_ARM_REG_' + name.upper()))

    def registers(**values):
        for name, value in values.items():
            cpu.reg_write(getattr(arm, 'UC_ARM_REG_' + name.upper()), value)

    cpu.mem_write(PROFILE, bytes(profile))
    put(0x018C3CF0, 'I', PROFILE)
    put(PROFILE + 0xAC, 'B', 2)
    put(PROFILE + 0x81, 'B', 2)
    check(get(PROFILE + 0xDC, 'B') == (0,), '该配置会走文件输出分支')
    handler, parameter = get(0x0270BF78, '2I')
    check(
        (handler, parameter) == (0x0220844C, 0x0270CCE4) and get(parameter, 'H') == (0x81,),
        '0x8B 命令表或计数键不符',
    )

    pattern1 = [(i * 123 + 5) & 0xFFFF for i in range(65536)]
    pattern2 = [(i * 47 + 119) & 0xFFFF for i in range(65536)]
    totals = [a + b for a, b in zip(pattern1, pattern2)]
    frames = [pattern_bytes('H', pattern) for pattern in (pattern1, pattern2)]
    frame_hashes = [sha256(frame).hexdigest() for frame in frames]
    widened = sha256(pattern_bytes('I', pattern1)).hexdigest()
    summed = sha256(pattern_bytes('I', totals)).hexdigest()
    averaged = sha256(pattern_bytes('H', (v // 2 for v in totals))).hexdigest()
    initial = bytes([0x5A]) * SPAN
    before_capture = sha256(initial).hexdigest()
    cleared = sha256(bytes(2 * SPAN)).hexdigest()
    cpu.mem_write(RAW, initial)
    cpu.mem_write(SUMS, bytes([0xA5]) * (2 * SPAN))
    cpu.mem_write(GUARD, b'AVG2')

    def region_hash(address, length):
        digest = sha256()
        for offset in range(0, length, 0x100000):
            digest.update(cpu.mem_read(address + offset, min(0x100000, length - offset)))
        return digest.hexdigest()

    flag_object = SCRATCH + 0x1900
    queue_message = SCRATCH + 0x2000
    put(0x034E99F8, 'I', WORKER)
    put(0x019D7284 + 4 * (WORKER - 1), 'I', 0xF8)
    put(0x631F0 + 4 * (WAITER - 1), 'I', flag_object)
    put(flag_object, '4I', 4, 0, 0, 0)  # 成功等待清除标志位的合成 RTOS 对象
    task = WAITER
    posted = 0
    sets = 0
    waits = 0
    stop = None

    def boundary(machine, pc, size, user):
        nonlocal posted, sets, waits
        if pc == stop:
            machine.emu_stop()
        elif pc == 0x00057DE0:
            registers(r0=task, pc=reg('lr'))
        elif pc == 0x0004F4D0:
            check(reg('r0') == WORKER, '队列分配目标错误')
            put(reg('r1'), 'I', queue_message)
            registers(r0=0, pc=reg('lr'))
        elif pc == 0x0004F9C8:
            check((reg('r0'), reg('r1')) == (WORKER, queue_message), '投递对象错误')
            posted += 1
            registers(r0=0, pc=reg('lr'))
        elif pc == 0x00051780:
            check((reg('r0'), reg('r1')) == (WAITER, FLAG), '回调通知对象错误')
            sets += 1
        elif pc == 0x00054F94:
            check(
                (reg('r0'), reg('r1'), reg('r2')) == (WAITER, FLAG, 1)
                and get(reg('sp'), 'I') == (0xFFFFFFFF,)
                and get(flag_object + 8, 'I') == (FLAG,),
                '等待调用或旗标状态不符',
            )
            waits += 1

    for address in (0x0220823C, 0x02200964, 0x00057DE0, 0x0004F4D0, 0x0004F9C8, 0x00051780, 0x00054F94):
        cpu.hook_add(unicorn.UC_HOOK_CODE, boundary, begin=address, end=address)

    def run(address, end):
        nonlocal stop
        stop = end
        try:
            cpu.emu_start(address, end, count=550_000_000)
        except unicorn.UcError as exc:
            raise RuntimeError(f'ARM 回放停在 {reg("pc"):#x}') from exc
        check(reg('pc') == end, f'从 {address:#x} 开始的回放未到达 {end:#x}')

    def snapshot(label, number, expected_raw, expected_acc):
        raw_hash = region_hash(RAW, SPAN)
        acc_hash = region_hash(SUMS, 2 * SPAN)
        check((raw_hash, acc_hash) == (expected_raw, expected_acc), f'{label} 的完整缓冲摘要不符')
        check(bytes(cpu.mem_read(GUARD, 4)) == b'AVG2', f'{label} 的累加区尾部哨兵不符')
        return (
            label,
            number,
            '0xa1',
            hex(RAW),
            SPAN,
            raw_hash,
            acc_hash,
            get(SUMS - 2, 'H')[0],
            get(GUARD - 4, 'I')[0],
            hex(get(flag_object + 8, 'I')[0]),
        )

    return_pc = SCRATCH + 0x1F000
    registers(r0=parameter, sp=SCRATCH + 0x18000, lr=return_pc)
    run(handler, 0x0220823C)
    yield snapshot('request entry', 1, before_capture, cleared)
    for number, frame in enumerate(frames, 1):
        check(reg('r0') == 0x8B, 'RAW 采集调用参数错误')
        run(0x0220823C, 0x00054F94)
        check(
            posted == number and get(queue_message, 'HBBI') == (0x15C8, WAITER, WORKER, 0x38), 'RAW 消息信封不符'
        )
        packet = queue_message + 8
        check(
            get(packet + 2, 'B') == (0xA1,)
            and get(packet + 0x10, 'I') == (RAW,)
            and get(packet + 0x1C, '2I') == (PITCH, SPAN),
            'RAW 请求源、行距或长度不符',
        )
        (callback,) = get(packet + 0x34, 'I')
        check(callback == 0x023A2814 and get(0x02DA16B0, 'I') == (0x02206A08,), '完成回调未正确登记')
        prior, acc = (before_capture, cleared) if number == 1 else (frame_hashes[0], widened)
        yield snapshot('submitted; before modeled device write', number, prior, acc)

        # 暂停等待方，在独立栈上交付合成传感器数据和原请求登记的成功回调。
        waiter_context = cpu.context_save()
        task = WORKER
        cpu.mem_write(RAW, frame)
        yield snapshot('modeled device write complete', number, frame_hashes[number - 1], acc)
        payload = SCRATCH + 0x5000
        worker_sp = SCRATCH + 0x10000
        put(payload, '6I', 0x100 + number, 0, 0x200 + number, 0, 0x300 + number, 0)
        put(worker_sp, 'I', payload + 16)
        registers(r0=0, r1=0, r2=payload, r3=payload + 8, sp=worker_sp, lr=return_pc)
        run(callback, return_pc)
        check(
            get(0x0354C678, 'B') == (0,) and get(0x0354C67C, 'I') == (0x100 + number,),
            '上层完成回调状态或参数不符',
        )
        check(get(flag_object + 8, 'I') == (FLAG,) and sets == number, '内核没有收到完成标志')
        yield snapshot('upper success callback signaled', number, frame_hashes[number - 1], acc)
        cpu.context_restore(waiter_context)
        task = WAITER
        run(0x00054F94, 0x0220823C if number == 1 else 0x02200964)
        check(waits == number and get(flag_object + 8, 'I') == (0,), '等待返回后旗标不符')
        if number == 1:
            yield snapshot('second request entry; after first full sum', 2, frame_hashes[0], widened)
        else:
            check(reg('r0') == 0, '双帧平均未完成')
            yield snapshot('final averaged frame', 2, averaged, summed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dat', required=True, type=Path)
    args = parser.parse_args()
    try:
        rows = list(replay(*read_segments_and_profile(args.dat)))
    except (OSError, ValueError, RuntimeError, unicorn.UcError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')
    table = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    table.writerow(COLUMNS)
    table.writerows(rows)


if __name__ == '__main__':
    main()
