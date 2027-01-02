"""并行编译 R35 公开的 ARM 模块及 Qin 的 GXO1 C 接口，无需相机和原厂文件。"""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import shutil
import subprocess

BASE = Path(__file__).resolve().parent
OUT = BASE.parents[1] / '.build/arm35'
CPU = ['clang', '--target=armv7-none-eabi', '-mcpu=cortex-a7', '-mfloat-abi=soft']
COMMON = ['-ffreestanding', '-fno-stack-protector']


def compile_unit(path):
    """保留 AI 的 ARM 与 Thumb 分工并启用各模块的发布宏。"""
    unit = path.parent.name
    thumb = path.name in ('ai_models.c', 'ai_nn.c', 'ai_tracker_v4.c')
    flags = ['-mthumb' if thumb else '-marm', '-Oz', *COMMON]
    if unit == 'ai':
        flags[1] = '-Os' if path.name in ('dual.c', 'ai_tracker_v4.c') else '-O2'
        flags.append('-fno-builtin')
    if unit == 'transfer':
        flags.append('-DPCSS_P10')
    if unit == 'video':
        flags.append('-DAF_SD')
    if unit == 'color':
        flags += ['-mno-unaligned-access', '-DPRO_CARD_FILES', '-DPRO_HWLUT_ENABLE_LIVE_HOOKS=1']
    if unit == 'firmware':
        flags += ['-mfpu=vfpv4-d16', '-mfloat-abi=softfp', '-DPRO_STILLS=1',
                  '-DPRO_OTA_ENABLE_HW_PROBE=1', '-Iinclude', '-I', str(OUT)]
    subprocess.run([*CPU, *flags, '-c', path.name, '-o', str(OUT / (path.name + '.o'))],
                   cwd=path.parent, check=True)


def main():
    """仅用示例配对头文件编译，独立链接 AI、触控和裁切标识。"""
    OUT.mkdir(exist_ok=True, parents=True)
    gx = BASE.parent / 'wifi-ota-hil/firmware'
    shutil.copyfile(gx / 'pro_ota_secret.h.example', OUT / 'pro_ota_secret.h')
    units = [p for d in ('ai', 'boot', 'color', 'crop', 'transfer', 'video')
             for p in (BASE / d).iterdir() if p.suffix in ('.c', '.S')
             and p.name not in ('pro_card_load.c', 'jpeg_profiles.S')]
    units.extend(gx.glob('*.c'))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(compile_unit, units))
    for folder, script, entry, objects in [
        ('ai', 'dual', 'pool', 'ai_smlad.S ai_nn.c ai_models.c ai_tracker_v4.c dual.c'),
        ('color', 'touch', 'touch_recv', 'pro_curve.c pro_lut_pick.c touch.c brands.c'),
        ('crop', 'badge', 'pet_osd_wrap', 'crop_fn.S badge.c'),
    ]:
        subprocess.run([*CPU, '-nostdlib', '-fuse-ld=lld', '-Xlinker', '-T', '-Xlinker',
                        str(BASE / folder / (script + '.ld')), '-Wl,-e,' + entry,
                        *(s + '.o' for s in objects.split()), '-o', script + '.elf'],
                       cwd=OUT, check=True)
    print(f'ARM units {len(units)}, ELF 3')


if __name__ == '__main__':
    main()
