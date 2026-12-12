"""用合成表项验证模式参考帧率、缓冲步长和录像场景选择。"""

from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import inspect_video_readout as readout


class VideoReadoutTests(unittest.TestCase):
    def test_nominal_rate_and_drive_timing_have_separate_sources(self):
        base = readout.STREAM_BASE
        data = bytearray(0x028DF200 - base)
        mode = 0xA1
        descriptor = 0x028DE98C - base + 12 * mode
        data[descriptor + 1] = 30
        data[descriptor + 6] = 12
        data[0x0275ADCC - base + mode] = 2
        category = 0x0275AD60 - base + 9 * 2
        data[category:category + 4] = b'EXZM'
        geometry = 0x0275B60C - base + 58 * 30
        struct.pack_into('<HH', data, geometry + 0x20, 3882, 2912)
        struct.pack_into('<BB', data, geometry + 0x2C, 3, 3)
        struct.pack_into('<H', data, 0x0275B1AC - base + 2 * 12, 60)
        data[0x0283EE98 - base + 4 * mode] = 40
        struct.pack_into('<II', data, 0x0283D778 - base + 28 * 40 + 0x08, 798, 800)
        struct.pack_into('<I', data, 0x0283D778 - base + 28 * 40 + 0x14, 30216)
        self.assertEqual(readout.mode_fields(data, mode),
                         ('0xA1', 'EXZM', 30, 3882, 2912, 3, 3, 60, 40, '30.216', 798, 800))

    def test_frame_span_includes_row_padding(self):
        offset = 0x02736AA8 - readout.STREAM_BASE
        data = bytearray(offset + 0x120)
        struct.pack_into('<II', data, offset + 0x08, 8, 16)
        struct.pack_into('<II', data, offset + 0x28, 7, 3)
        struct.pack_into('<I', data, offset + 0x88, 8)
        self.assertEqual(readout.class4_capture_layout(data),
                         (4, '0x02736AA8', 7, 3, 14, 16, 48))

    def test_scenarios_use_packaged_row_and_preserve_both_mode_ids(self):
        base = readout.STREAM_BASE
        records = 0x02783AC0 - base
        data = bytearray(records + 1798 * 0x2C)
        profile = bytearray(0x7000)
        label_pos = 0x02605EE8 - base
        expected = []
        for n, scenario in enumerate(range(1786, 1798)):
            label = f'[{scenario}]4K_{23 + n}fps_F50'
            text = label.encode() + b'\0'
            data[label_pos:label_pos + len(text)] = text
            label_pos += (len(text) + 3) // 4 * 4
            key = 0x6DF0 + n
            record = records + scenario * 0x2C
            struct.pack_into('<I', data, record + 0x0C, key)
            struct.pack_into('<H', data, record + 0x14, scenario)
            row = 87 - 3 * n
            profile[key] = row
            struct.pack_into('<BB', data, 0x027687AC - base + 2 * row, 0x50 + n, 0x70 + n)
            expected.append((scenario, label, f'0x{key:04X}', row,
                             f'0x{0x50 + n:02X}', f'0x{0x70 + n:02X}'))
        self.assertEqual(list(readout.movie_scenarios(data, profile)), expected)

    def test_preview_decodes_japanese_and_selects_lcd_and_evf(self):
        base = readout.STREAM_BASE
        records = 0x02783AC0 - base
        data = bytearray(records + 150 * 0x2C)
        profile = bytes((2,))
        struct.pack_into('<BB', data, 0x027687AC - base + 2 * profile[0], 0x82, 0x83)
        label_pos = 0x025F3848 - base
        names = {0: '通常スルー:シングル_LCD_LOW_F50', 1: 'MFスルー_LCD_LOW_F50',
                 149: '通常スルー:顔ON_EVF_HIGH2_F60'}
        for scenario in range(150):
            label = f'[{scenario}]' + names.get(scenario, '通常スルー:顔ON_OVF_LOW_F60')
            text = label.encode('cp932') + b'\0'
            data[label_pos:label_pos + len(text)] = text
            label_pos += (len(text) + 3) // 4 * 4
            struct.pack_into('<H', data, records + scenario * 0x2C + 0x14, scenario)
        expected = [(i, f'[{i}]' + names[i], '0x0000', 2, '0x82', '0x83') for i in (0, 149)]
        self.assertEqual(list(readout.preview_scenarios(data, profile)), expected)
