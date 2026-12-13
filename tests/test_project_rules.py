"""Negative controls for rules that replaced prose in the contributor guides."""
import ast
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ci import check_rules, issue_triage


class ProjectRules(unittest.TestCase):
    def test_disallowed_capture_and_input_calls_are_caught(self):
        for name in ('CGWindowListCreateImage', 'CGEventPost', 'CGEventPostToPid',
                     'CGEventCreateKeyboardEvent', 'CGEventCreateMouseEvent'):
            for prefix in ('Quartz.', ''):
                src = f'def fill_text():\n    {prefix}{name}()'
                with self.subTest(name=name, prefix=prefix), self.assertRaises(ValueError):
                    check_rules.check_calls('src/fill.py', ast.parse(src))
        path = 'src/apps/ax_app.py'
        allowed = ast.parse('def _type_text():\n    Quartz.CGEventPost()')
        check_rules.check_calls(path, allowed)
        with self.assertRaises(ValueError):
            check_rules.check_calls('src/fill.py', allowed)
        with self.assertRaises(ValueError):
            check_rules.check_calls(path, ast.parse('def read():\n    Quartz.CGEventPost()'))

    def test_index_rejects_duplicate_or_missing_ids_and_dead_links(self):
        row = '| 1234567、abc1234 | 行为 | [入口](../tests/test_project_rules.py) |\n'
        expected = ['abc1234', '1234567']
        self.assertEqual(check_rules.check_history(row, expected), 2)
        for bad in ('', row * 2, row.replace('abc1234', 'abc9876'), row.replace('rules.py', 'gone.py')):
            with self.assertRaises(ValueError):
                check_rules.check_history(bad, expected)

    def test_changed_runtime_defaults_and_broken_installer_links_are_detected(self):
        def source(name):
            return ast.parse((ROOT / 'src' / name).read_text())
        styles, judge = source('styles.py'), source('judge.py')
        cases = check_rules.literal(source('judge_zh_test.py'), 'CASES')
        release = (ROOT / 'packaging/release.sh').read_text()
        text = (ROOT / 'README.md').read_text()
        check_rules.check_docs(text, styles, judge, cases, release)
        for marker in ('内置 ', '可配置，默认 ', '类意图', '条回归', 'latest/download/'):
            with self.subTest(marker=marker), self.assertRaises(ValueError):
                check_rules.check_docs(text.replace(marker, '旧值'), styles, judge, cases, release)
        with self.assertRaises(ValueError):
            check_rules.check_docs(text, styles, judge, [('测试', '未知')], release)

    def test_issue_template_and_automation_both_point_to_the_runtime_log(self):
        log = '~/Library/Logs/javi.log'
        self.assertIn(log, (ROOT / '.github/ISSUE_TEMPLATE/bug_report.md').read_text())
        self.assertIn(log, issue_triage.SECTION_PLACEHOLDER['bug']['日志'])
