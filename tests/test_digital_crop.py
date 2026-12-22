# SPDX-License-Identifier: GPL-2.0-only
"""Zero-dependency unit tests for GFX100S 2.13 V1.8-SidePose & V1.9.4 Digital Crop."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts' / 'digital_crop'))

import patch_v194 as pv  # noqa: E402


class DigitalCropAndV18Tests(unittest.TestCase):
    def test_still_crop_geometry_and_centering(self):
        full_w, full_h = 11648, 8736
        base_x2, base_y2 = 16, 12
        for name, m in pv.CROP_MODES.items():
            with self.subTest(mode=name):
                w, h = m['width'], m['height']
                self.assertEqual(w % 32, 0)
                self.assertEqual(h % 8, 0)
                self.assertEqual(w * 3, h * 4, 'Must preserve exact 4:3 aspect ratio')
                # Fujifilm Q14 centering uses 2x pixel offsets: x2 = base_x2 + (full_w - w)
                self.assertEqual(m['x2'], base_x2 + (full_w - w))
                self.assertEqual(m['y2'], base_y2 + (full_h - h))
                self.assertAlmostEqual(full_w / w, m['zoom'], places=3)
                self.assertAlmostEqual((w * h) / 1e6, m['mp'], places=2)
                self.assertEqual(round(1024 * w / full_w), m['scale_q10'])

    def test_postview_q10_crop_preserves_4_3_and_alignment(self):
        for w, h in ((1024, 768), (1280, 960)):
            for name, m in pv.CROP_MODES.items():
                with self.subTest(display=(w, h), mode=name):
                    sq = m['scale_q10']
                    cw = ((w * sq) >> 10) & ~7
                    ch = ((h * sq) >> 10) & ~3
                    self.assertGreaterEqual(cw, 64)
                    self.assertGreaterEqual(ch, 64)
                    self.assertLess(cw, w)
                    self.assertLess(ch, h)
                    self.assertEqual(cw % 8, 0)
                    self.assertEqual(ch % 4, 0)
                    self.assertAlmostEqual(cw / ch, w / h, delta=0.01, msg='Postview crop aspect ratio drift > 1%')

    def test_arm32_instruction_encoders(self):
        # Verify movw r6, #0x6c50 == 0xE3066C50 (exact stock word at 0x022D0370)
        self.assertEqual(pv.encode_movw(6, 0x6C50), pv.POSTVIEW_HOOK_OLD)
        # Verify movt r6, #0x038E == 0xE340638E
        self.assertEqual(pv.encode_movt(6, 0x038E), 0xE340638E)
        # Verify branch at 0x0229F9C8 -> 0x0229F8E8 (unconditional vs conditional low 24 bits)
        self.assertEqual(pv.encode_b(pv.RSZ_BRANCH_ADDR, pv.RSZ_HOOK_ADDR) & 0x00FFFFFF,
                         pv.RSZ_BRANCH_NEW & 0x00FFFFFF)
        # Verify bl 0x022D0370 -> 0x03EB8E00 stays within +/-32 MiB ARM32 branch range
        bl_word = pv.encode_bl(pv.POSTVIEW_HOOK_ADDR, pv.POSTVIEW_BODY_ADDR)
        self.assertEqual(bl_word & 0xFF000000, 0xEB000000)

    def test_v18_face_luts_and_tones(self):
        self.assertEqual(sorted(pv.OLD_TONES13), list(range(13)))
        self.assertEqual(sorted(pv.NEW_TONES13), list(range(13)))
        self.assertEqual(len(pv.NEW_TONES6), 6)
        for lut, max_v in ((pv.LUT_TONE3, 210), (pv.LUT_TONE4, 248)):
            self.assertEqual(len(lut), 256)
            self.assertEqual(lut[0], 0)
            self.assertEqual(lut[255], max_v)
            self.assertTrue(all(a <= b for a, b in zip(lut, lut[1:])))

    def test_allowed_patch_ranges_disjoint_and_valid(self):
        ranges = sorted((*pv.ALLOWED_R2_RANGES, *pv.ALLOWED_FACE_RANGES, *pv.ALLOWED_CROP_RANGES))
        for lo, hi in ranges:
            self.assertLess(lo, hi)
        for (_, prev_hi), (lo, _) in zip(ranges, ranges[1:]):
            self.assertLessEqual(prev_hi, lo, f'Overlapping patch range around {lo:#x}')

    def test_sources_present_and_portable(self):
        required = (
            ROOT / 'src' / 'digital_crop' / 'crop_rsz.S',
            ROOT / 'src' / 'digital_crop' / 'crop_osd.c',
            ROOT / 'src' / 'digital_crop' / 'crop_fn.S',
            ROOT / 'src' / 'digital_crop' / 'crop_postview.c',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'advisory.c',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'd342_public.h',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'd342_retry.h',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'native_eye_window36_r2.c',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'single_v15.c',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'single.h',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'tiny.inc',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'side.inc',
            ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'weights_v14.h',
            ROOT / 'scripts' / 'eye_search' / 'train_r2lite_v14.py',
        )
        for p in required:
            self.assertTrue(p.is_file(), f'Missing source file: {p}')
            text = p.read_text(encoding='utf-8')
            self.assertNotIn('D:\\', text, f'Hardcoded local drive path found in {p}')
            self.assertNotIn('../af42-lite-r2/', text, f'Non-portable relative include in {p}')
        adv = (ROOT / 'src' / 'eye_search' / 'r2lite_v18' / 'advisory.c').read_text(encoding='utf-8')
        self.assertIn('scale<40', adv, 'R2 Lite adoption threshold should allow 40..63px faces')


if __name__ == '__main__':
    unittest.main()
