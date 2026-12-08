import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import fill

class InputTargetTests(unittest.TestCase):
    def test_coordinates_tolerate_rounding_not_resize(self):
        self.assertTrue(fill._same_rect((0, 25, 800, 600), (1, 25, 800, 601)))
        self.assertFalse(fill._same_rect((0, 25, 800, 600), (0, 25, 900, 600)))

    def test_no_permission_does_not_traverse(self):
        with patch.object(fill, 'has_accessibility', return_value=False), patch.object(fill, '_find_input_box') as locate:
            result = fill.locate_input({'x': 0, 'y': 25, 'w': 800, 'h': 600})
            self.assertIsNone(result['rect'])
            self.assertEqual(result['reason'], fill.REASON_NO_ACCESS)
            locate.assert_not_called()

    def test_changed_target_never_writes(self):
        old = {'window': {}, 'box': 'old', 'rect': (0, 400, 600, 100)}
        new = dict(old, box='new')
        with patch.object(fill, 'has_accessibility', return_value=True), patch.object(fill, '_wechat_app', return_value=Mock()), patch.object(fill, 'locate_input', return_value=new), patch.object(fill, '_ax_set_value') as write:
            ok, reason = fill.fill_text('test', target=old)
            self.assertFalse(ok)
            self.assertIn('目标已变化', reason)
            write.assert_not_called()

    def test_same_target_appends_and_verifies(self):
        target = {'window': {}, 'box': 'box', 'rect': (0, 400, 600, 100)}
        with patch.object(fill, 'has_accessibility', return_value=True), patch.object(fill, '_wechat_app', return_value=Mock()), patch.object(fill, 'locate_input', return_value=target), patch.object(fill, '_ax_value', side_effect=['draft', 'drafttest']), patch.object(fill, '_ax_set_value', return_value=True) as write, patch.object(fill, '_LAST_FILL', None), patch.object(fill, '_LAST_FALLBACK', 'stale'):
            self.assertEqual(fill.fill_text('test', target=target), (True, '已填入'))
            write.assert_called_once_with('box', 'drafttest')
            self.assertIsNone(fill.fallback_diagnosis())

    def test_fallback_diagnosis_uses_ax_app_element_for_collapse_code(self):
        target = {'window': {}, 'box': None, 'visual_rect': (0, 400, 600, 100)}
        fake_app = Mock()
        fake_app.processIdentifier.return_value = 4321
        fake_ax_el = object()
        with patch.object(fill, 'has_accessibility', return_value=True), \
             patch.object(fill, '_wechat_app', return_value=fake_app), \
             patch.object(fill, '_find_input_box', return_value=None), \
             patch.object(fill.ApplicationServices, 'AXUIElementCreateApplication', return_value=fake_ax_el) as create_ax, \
             patch.object(fill.ApplicationServices, 'AXUIElementCopyAttributeValue', return_value=(-25211, None)) as copy_attr, \
             patch.object(fill, '_copy_to_clipboard', return_value=True):
            ok, reason = fill.fill_text('你好', target=target)
        self.assertEqual((ok, reason), (True, fill.REASON_COPIED))
        create_ax.assert_called_once_with(4321)
        copy_attr.assert_called_once_with(fake_ax_el, fill.ApplicationServices.kAXWindowsAttribute, None)
        self.assertIn('塌树特征', fill.fallback_diagnosis())

    def test_missing_editor_can_only_copy_for_manual_paste(self):
        from itertools import product
        import Quartz
        for manual, copied in product((False, True), repeat=2):
            target = {'window': {}, 'box': None, 'visual_rect': (0, 400, 600, 100)}
            if manual:
                target['manual_region'] = object()
            with self.subTest(manual=manual, copied=copied), \
                 patch.object(fill, 'has_accessibility', return_value=True), \
                 patch.object(fill, '_wechat_app', return_value=Mock()), \
                 patch.object(fill, '_find_input_box', return_value=object()), \
                 patch.object(fill, '_copy_to_clipboard', return_value=copied) as copy, \
                 patch.object(fill, '_ax_set_value') as write, patch.object(Quartz, 'CGEventPost') as post:
                ok, reason = fill.fill_text('合成候选', target)
                self.assertEqual((ok, reason), (copied, fill.REASON_COPIED if copied else fill.REASON_COPY_FAILED))
                copy.assert_called_once_with('合成候选')
                write.assert_not_called()
                post.assert_not_called()

    def test_wechat_names_include_weixin_alias(self):
        self.assertIn('Weixin', fill.WECHAT_NAMES)
