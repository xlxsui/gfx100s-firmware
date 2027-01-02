"""R35 构建回归，合成输入验证 HYB2 可逆处理和相机要求的网格次序。"""
from pathlib import Path
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from build_r35 import DAT_START, HEADER, transform
from example_luts import samples


class SampleFirmware:
    """提供可辨识的模拟启动段和应用字。"""
    data = bytes(DAT_START) + b'X' * HEADER

    def ram(self):
        """返回一个合成字用于测试。"""
        return struct.pack('<I', 0xabcdef01)


class R35Tests(unittest.TestCase):
    """无需原厂 DAT 的单元测试。"""

    def test_roundtrip(self):
        """引导和两个指令字对称异或，地址与后续数据保留。"""
        image = bytes(HEADER) + struct.pack('<8I', 0x32425948, 36, 0, 20, 1, 0, 7, 9) + b'tail'
        encoded = transform(image, SampleFirmware())
        self.assertEqual(encoded[:HEADER], b'X' * HEADER)
        self.assertEqual(struct.unpack_from('<III', encoded, HEADER + 20), (0, 0xabcdef06, 0xabcdef08))
        self.assertEqual(encoded[-4:], b'tail')
        self.assertEqual(transform(encoded, SampleFirmware()), image)

    def test_record_bounds(self):
        """记录末端超越载荷时在恢复前中止。"""
        image = bytes(HEADER) + struct.pack('<5I', 0x32425948, 20, 0, 20, 1)
        with self.assertRaises(ValueError):
            transform(image, SampleFirmware())

    def test_cube(self):
        """核对立方体三个方向的步幅。"""
        data = list(samples())
        self.assertEqual(len(data), 33 ** 3)
        self.assertEqual([data[i] for i in (32, 1056, 34848)],
                         [(1, 0, 0), (0, 1, 0), (0, 0, 1)])
