"""Deterministic generated input families, independent oracles and frame sequences."""
from collections import deque
from dataclasses import replace
from itertools import combinations, product
from random import Random
import unittest
import warnings
from unittest.mock import patch

import numpy as np
from test_calibration import block, canvas
from calibrated_messages import _near_color, component, recover_numeric_bubbles
from calibration import Calibration
from apps.ax_app import _utf16_chunks, fingerprint, plain_text
from perception import Message, TextBlock, extract_messages


def connected(mask, sx, sy):
    if not mask[sy, sx]:
        return set()
    found = {(sx, sy)}
    todo = deque(found)
    h, w = mask.shape
    while todo:
        x, y = todo.pop()
        for p, q in ((x-1, y), (x+1, y), (x, y-1), (x, y+1)):
            if 0 <= p < w and 0 <= q < h and mask[q, p] and (p, q) not in found:
                found.add((p, q))
                todo.append((p, q))
    return found


class RecognitionProperties(unittest.TestCase):
    def test_components_match_four_neighbour_search(self):
        rng = np.random.default_rng(946)
        for i in range(256):
            h, w = rng.integers(1, 25, size=2)
            mask = rng.random((h, w)) < (i % 11)/10
            x, y = int(rng.integers(w)), int(rng.integers(h))
            points = connected(mask, x, y)
            expected = None
            if points:
                xs, ys = zip(*points)
                expected = min(xs), min(ys), max(xs)+1, max(ys)+1, len(xs)
            with self.subTest(i=i, seed=(x, y)):
                self.assertEqual(component(mask, x, y, len(points)), expected)
                self.assertIsNone(component(mask, x, y, len(points)-1))
                self.assertEqual(connected(mask, x, y), points)
        self.assertIsNone(component(np.ones((501, 1000), dtype=bool), 0, 0, 999999))

    def test_color_tolerance_includes_both_ends_without_channel_wrap(self):
        rng = np.random.default_rng(948)
        for tolerance, extreme in product((0, 3, 4, 6), (0, 128, 255)):
            rgb = rng.integers(0, 256, size=(16, 32, 3), dtype=np.int16)
            color = np.array([extreme, 128, 255-extreme], dtype=np.int16)
            rgb[:4] = np.clip(color + np.arange(-1, 3)[:, None, None] + tolerance, 0, 255)
            np.testing.assert_array_equal(_near_color(rgb, color, tolerance),
                                          np.max(np.abs(rgb-color), axis=2) <= tolerance)

    def test_each_missing_numeric_bubble_is_considered_independently(self):
        ys = (110, 210, 310)
        image = canvas([(160, y, 48, 36, (.91, .91, .92)) for y in ys])
        for count in range(4):
            for seen in combinations(ys, count):
                known = [block('1', 170, y+10, 10) for y in seen]
                with self.subTest(seen=seen), patch('perception.ocr_image',
                        return_value=[TextBlock('2', .9, .2, .3, .25, .4)]) as ocr:
                    out = recover_numeric_bubbles(image, known, (.2, .1, .75, .8))
                    self.assertEqual(len(out), 3)
                    self.assertEqual(out[:count], known)
                    self.assertEqual(ocr.call_count, 3-count)

    def test_calibration_round_trip_at_subpixel_boundaries(self):
        rng = Random(110)
        for y in [.0001, 399.99999] + [rng.uniform(.00001, 399.99999) for _ in range(150)]:
            rect = Calibration(600, 600, 100.1, y, 499.9, 200)
            self.assertEqual(Calibration.parse(rect.serialize()), rect)
        self.assertEqual(Calibration.parse("600.000,600,100,20,300,80"),
                         Calibration(600, 600, 100, 20, 300, 80))

    def test_crop_rounded_to_zero_has_no_pixels_to_classify(self):
        from calibrated_messages import extract
        image, known = canvas([]), [block('已知', 100, 100, 56)]
        for w, h in ((.1, .0001), (.0001, .1), (.0001, .0001)):
            rect = (.2, .2, w, h)
            with warnings.catch_warnings():
                warnings.simplefilter('error')
                self.assertEqual(extract(image, known, rect), [])
                self.assertEqual(recover_numeric_bubbles(image, known, rect), known)

    def test_legacy_extraction_can_replay_the_same_ocr(self):
        for lines in range(1, 10):
            blocks = [TextBlock('正文', 1, .4, .83-i*.04, .12, .04) for i in range(lines)]
            original = [replace(b) for b in blocks]
            messages = extract_messages(blocks)
            self.assertEqual(blocks, original)
            self.assertEqual(extract_messages(blocks), messages)

    def test_message_limit_is_a_suffix_across_all_readers(self):
        from test_ax_adapter import FakeAX, chat_window, message
        import apps.ax_app as ax
        from calibrated_messages import extract
        image = canvas([(160, 110, 90, 36, (.91, .91, .92)), (160, 270, 90, 36, (.91, .91, .92))])
        blocks = [block('一', 170, 120, 16), block('二', 170, 280, 16)]
        win = chat_window([message('一', 'them', 280), message('二', 'them', 400)])
        tree = FakeAX()
        editor = ax.find_editor(tree, win)
        for read in (lambda n: extract(image, blocks, (.2, .1, .75, .8), n),
                     lambda n: extract_messages([replace(b, x=.4, h=.035) for b in blocks], n),
                     lambda n: ax.extract_messages(tree, win, editor, n)):
            all_rows = read(10)
            self.assertEqual(len(all_rows), 2)
            for n in range(-1, 5):
                self.assertEqual(read(n), all_rows[-n:] if n > 0 else [])

    def test_ax_fingerprint_distinguishes_framing_speaker_and_geometry(self):
        for sep in ['\nthem\t', '\nme\t']:
            who = sep.strip()
            a = Message('甲', who, .1, 1, sender='王')
            b = replace(a, text='乙')
            one = [replace(a, text=a.text+sep+b.text)]
            self.assertNotEqual(fingerprint('群', one), fingerprint('群', [a, b]))
            self.assertNotEqual(fingerprint('群', [a]), fingerprint('群'+sep+a.text, []))
            for field in ('x', 'y', 'h', 'w', 'sender'):
                other = replace(a, **{field: '李' if field == 'sender' else .4})
                self.assertNotEqual(fingerprint('群', [a]), fingerprint('群', [other]))

    def test_utf16_and_plain_text_round_trip(self):
        rng = Random(46)
        alphabet = '甲A😀𐀀😁\r\n\t\u0085\u2028\u2029\x00\ud800'
        for size in range(2, 33):
            raw = ''.join(rng.choices(alphabet, k=300))
            clean = plain_text(raw)
            expected = ''.join(' ' if c in '\r\n\t\u0085\u2028\u2029' else c
                               for c in raw if c not in '\x00\ud800')
            self.assertEqual(clean, expected)
            chunks = _utf16_chunks(clean, size)
            self.assertEqual(''.join(chunks), clean)
            self.assertTrue(all(0 < len(c.encode('utf-16-le')) <= 2*size for c in chunks))
        for size in (-1, 0, 1):
            with self.assertRaises(ValueError):
                _utf16_chunks('😀', size)
