"""生成两张自制 33 阶 LUT，供用户比较实时预览与机内 JPEG。"""
from pathlib import Path
import argparse


def samples():
    """按 Adobe Cube 的红色通道最快变化顺序遍历三维网格。"""
    for blue in range(33):
        for green in range(33):
            for red in range(33):
                yield red / 32, green / 32, blue / 32


def make(folder):
    """把黑白与暖调示例写入独立目录，保留已有同名文件。"""
    folder.mkdir(parents=True, exist_ok=True)
    for name in ['MONO', 'WARM']:
        path = folder / (name + '.CUB')
        with path.open('x', encoding='ascii', newline='\n') as stream:
            stream.write('LUT_3D_SIZE 33\n')
            for r, g, b in samples():
                if name == 'MONO':
                    r = g = b = 0.2126 * r + 0.7152 * g + 0.0722 * b
                else:
                    r += 0.18 * r * (1 - r)
                    b -= 0.20 * b * (1 - b)
                stream.write(f'{r:.6f} {g:.6f} {b:.6f}\n')
        print(path)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'sd/r35/LT6')
    make(cli.parse_args().output)
