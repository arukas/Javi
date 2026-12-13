"""Replay captured files through the real manual-mode cache and its invalidation paths."""
import random
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from calibration import Calibration
import perception as p


class CalibratedFrames(unittest.TestCase):
    def setUp(self):
        self.win = SimpleNamespace(wid=41, x=0, y=0, w=600, h=600, title='Chat')
        self.cal = Calibration(600, 600, 120, 60, 450, 480)
        self.data = bytearray(random.Random(83).randbytes(4096))
        self.title = [p.TextBlock('讨论组', 1, .3, .92, .2, .04)]
        self.messages = [p.Message('收到', 'them', .4, 1)]
        self.enterContext(patch.object(p, 'find_wechat_window', return_value=self.win))
        self.capture = self.enterContext(patch.object(p, 'capture_window',
                                        side_effect=lambda _, path: bool(path.write_bytes(self.data))))
        self.load = self.enterContext(patch.object(p, '_load_png_image', return_value=object()))
        self.ocr = self.enterContext(patch.object(p, 'ocr_image', side_effect=lambda *a, **kw: self.title))
        self.enterContext(patch('calibrated_messages.recover_numeric_bubbles', return_value=[]))
        self.enterContext(patch('calibrated_messages.extract', side_effect=lambda *a: self.messages))

    def read(self, prev=None, limit=12):
        prev = prev or {}
        return p.read_conversation(limit, calibration=self.cal, prev_layout=prev.get('layout'),
                                   prev_fingerprint=prev.get('fingerprint'))

    def test_every_bit_change_and_every_layout_input_invalidates_reuse(self):
        first = self.read()
        self.assertTrue(first['fingerprint'])
        self.win.x, self.win.y = 132, 212
        hit = self.read(first)
        self.assertTrue(hit['unchanged'])
        self.assertEqual(hit['window']['x'], 132)
        self.assertEqual(hit['timing_ms']['ocr'], 0)
        self.assertEqual(self.load.call_count, 1)
        self.assertEqual(self.ocr.call_count, 2)
        for pos in (0, len(self.data)-1, *random.Random(110).sample(range(len(self.data)), 24)):
            for bit in range(8):
                self.data[pos] ^= 1 << bit
                self.assertFalse(self.read(hit)['unchanged'], (pos, bit))
                self.data[pos] ^= 1 << bit
        self.assertFalse(self.read(first, limit=1)['unchanged'])
        self.win.wid += 1
        self.assertFalse(self.read(first)['unchanged'])
        self.win.wid -= 1
        self.win.title = 'New chat'
        self.assertFalse(self.read(first)['unchanged'])
        self.win.title = 'Chat'
        self.cal = replace(self.cal, x=self.cal.x+.001)
        self.assertFalse(self.read(first)['unchanged'])
        self.win.h += 10
        self.assertIn('calibration_error', self.read(first))

    def test_empty_unidentified_or_unreadable_frames_are_retried(self):
        for field in (self.title, self.messages):
            saved = field.copy()
            field.clear()
            empty = self.read()
            self.assertIsNone(empty['fingerprint'])
            field.extend(saved)
            self.assertFalse(self.read(empty)['unchanged'])
        first = self.read()
        self.capture.side_effect = None
        self.capture.return_value = False
        self.assertFalse(self.read(first)['ok'])
        self.capture.return_value = True  # file lost before hashing
        self.assertIsNone(self.read(first)['fingerprint'])
        self.load.return_value = None
        self.assertFalse(self.read(first)['ok'])
