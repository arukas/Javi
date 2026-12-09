"""Observable contracts from fixes to judging, presentation, launch and CI."""
import io
import itertools
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import tomllib
from types import MethodType
import unittest
from unittest.mock import Mock, patch

import yaml
from Foundation import NSMakeRect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import hud
import judge
import perception


class HistoricalRuntimeTests(unittest.TestCase):
    def test_model_warmup_trace_is_logged_and_failure_is_visible(self):
        for exc in (UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'invalid'), OSError('fixture')):
            with self.subTest(exc=type(exc).__name__), patch.object(hud.userconfig, 'get', return_value=''), \
                 patch.object(hud, '_log') as log:
                controller = Mock()
                controller.judge.warm.side_effect = exc
                hud.HudController._warm(controller)
                controller._push.assert_any_call('applyStatus:', hud.WARM_STATUS)
                controller._push.assert_called_with('applyWarmFailed:',
                                                    '判断模型加载失败 · 可配置 TYPESAFE_API_KEY 走云端判断')
                note = log.call_args.args[0]
                self.assertIn('Traceback', note)
                self.assertIn(type(exc).__name__, note)

    def test_reduce_transparency_restores_cards_and_preserves_risk_colors(self):
        import Quartz
        panel, card, risk = Mock(), Mock(), Mock()
        panel._appearance_surfaces = [(card, 12, hud.PALETTE['surface'], None),
                                      (risk, 4, hud.PALETTE['red'], None)]
        panel._appearance_buttons = []
        for reduced in (False, True, False):
            hud.HudController._apply_accessibility_palette(panel, reduced)
            palette = hud.ui_style.SOLID_PALETTE if reduced else hud.PALETTE
            for view, color in ((card, palette['surface']), (risk, hud.PALETTE['red'])):
                actual = view.layer().setBackgroundColor_.call_args.args[0]
                self.assertTrue(Quartz.CGColorEqualToColor(actual, color.CGColor()))
            card.layer().setBorderWidth_.assert_called_with(.75 if reduced else 0)

    def test_candidate_rows_match_the_latest_tones_and_returned_count(self):
        controller = Mock()
        for name in ('_payload_current', '_cand_header', '_clear_candidate_row', '_row_controls',
                     '_clear_candidates', '_render_groups', '_show_refreshed_candidates'):
            setattr(controller, name, MethodType(getattr(hud.HudController, name), controller))
        controller.slot_tones = ['语气'] * hud.styles.MAX_SLOTS
        controller._slot_active.return_value = True
        controller._rows = [[{k: Mock() for k in ('box', 'prob', 'text', 'btn', 'fill_btn', 'track', 'fill')}
                             for _ in range(hud.styles.PER_TONE)] for _ in controller.slot_tones]
        count = len(controller.slot_tones) * hud.styles.PER_TONE
        for action, label in ((hud.HudController.applyRegenerated_, '已重新生成'),
                              (hud.HudController.applyTones_, '已换话术')):
            for n in range(hud.styles.PER_TONE + 1):
                controller.reset_mock()
                controller.cand_texts = ['过期'] * count
                items = [dict(text=f'回复{i}', prob=None) for i in range(n)]
                action.callable(controller, [(0, '已失效', items)])
                controller._render.assert_not_called()
                self.assertEqual(controller.cand_texts, ['过期'] * count)
                action.callable(controller, [(0, '语气', items)])
                self.assertEqual(controller.cand_texts, [i['text'] for i in items]+[None]*(count-n))
                controller._render.assert_called_once_with('status', f'{label} · {n} 条', hud.PALETTE['muted'])
                controller._clear_candidates()
                self.assertEqual(controller.cand_texts, [None] * count)
                for slot in controller._rows:
                    for row in slot:
                        row['fill_btn'].setHidden_.assert_called_with(True)

    def test_cloud_cooldown_shared_by_ranking_and_judgment(self):
        for failed_method, next_method in itertools.product(('judge', 'rank_candidates'), repeat=2):
            with self.subTest(first=failed_method, next=next_method), patch('judge_jev.JevJudge'):
                service = judge.FallbackJudge()
                service.primary.base = 'router'
                service.local = Mock(repo='fixture/local')
                service.local.judge.return_value = {}
                args = {'judge': ('一',), 'rank_candidates': ('一', '意图', ['候选'])}
                first = getattr(service.primary, failed_method)
                first.side_effect = OSError('private-detail')
                with patch('judge.time.monotonic', return_value=100) as clock:
                    getattr(service, failed_method)(*args[failed_method])
                    self.assertIn('本地', service.backend_label)
                    clock.return_value = 100 + service.RETRY_AFTER - .01
                    getattr(service, next_method)(*args[next_method])
                    self.assertEqual(len(service.primary.method_calls), 1)
                    first.side_effect = None
                    clock.return_value += .01
                    getattr(service, next_method)(*args[next_method])
                    self.assertEqual(len(service.primary.method_calls), 2)
                    self.assertEqual(service.backend_label, 'Jev router')
                    self.assertFalse(service.reason)

    def test_cloud_error_keeps_local_guard_and_never_echoes_cloud_response(self):
        for guard in (judge.LowMemoryError, judge.ModelNotDownloadedError):
            with patch('judge_jev.JevJudge'):
                service = judge.FallbackJudge()
            service.primary.judge.side_effect = OSError('private cloud body')
            service.local = Mock()
            service.local.judge.side_effect = guard('local guard')
            with self.assertRaises(judge.CloudJudgeError) as cm:
                service.judge('hello')
            self.assertEqual(cm.exception.cloud_detail, 'OSError')
            self.assertEqual(cm.exception.local_detail, 'local guard')
            self.assertNotIn('private', str(cm.exception))

    def test_local_memory_guard_on_both_sides_of_threshold(self):
        for ram, pressure in itertools.product((0, judge.MIN_TOTAL_BYTES-1,
                                                judge.MIN_TOTAL_BYTES, 32*2**30), (None, 1, 2, 4)):
            with patch('judge.os.sysconf', side_effect=[1, ram]), \
                 patch('judge._memory_pressure_level', return_value=pressure):
                refused = bool(judge.low_memory_reason())
            self.assertEqual(refused, 0 < ram < judge.MIN_TOTAL_BYTES or (pressure or 0) >= 2)

    def test_logs_once_for_each_launch_destination(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'log'
            with patch.object(hud, 'LOG_PATH', path):
                with redirect_stdout(io.StringIO()) as terminal:
                    hud._log('terminal-stage')
                self.assertEqual(path.read_text(), terminal.getvalue())
                with path.open('a') as stream, redirect_stdout(stream):
                    hud._log('app-stage')
                self.assertEqual(path.read_text().count('app-stage'), 1)

    def test_risk_badge_agrees_with_selected_dot_for_all_levels(self):
        for value in (n/4 for n in range(37)):
            panel = Mock()
            verdict = {'risk': value, 'confidence': .5, 'message': '测试', 'intent': '闲聊'}
            hud.HudController.applyJudgment_.callable(panel, (verdict, '', ''))
            n = round(value)
            label, color = ('安全', 'green') if n <= 3 else (('留神', 'amber') if n <= 6 else ('危险', 'red'))
            panel._render.assert_any_call('risk', f'● {label}  {n}/9', hud.PALETTE[color])
            panel._set_risk_scale.assert_called_once_with(n)
            self.assertEqual(panel._stream_rows, {})

    def test_docking_uses_content_height_on_every_window_height(self):
        screen = Mock()
        screen.frame.return_value = NSMakeRect(0, 0, 2500, 2200)
        for panel_height, win_height in itertools.product((320, 600, 910), (360, 700, 1400)):
            controller = Mock(_last_origin=None)
            controller._display_height.return_value = 2200
            controller.panel.frame.return_value = NSMakeRect(0, 0, 360, panel_height)
            with patch.object(hud, 'NSScreen') as screens:
                screens.screens.return_value = [screen]
                hud.HudController._position_near(controller, dict(x=10, y=200, w=600, h=win_height))
            controller.panel.setFrameOrigin_.assert_called_once_with((618, 2000-panel_height))
            controller.panel.setFrameSize_.assert_not_called()

    def test_each_vision_path_keeps_accurate_recognition(self):
        import Vision
        for region in (None, (.25, .15, .75, .65)):
            for chat_only in (True, False):
                handler = Mock()
                perception._vision_blocks(handler, ('zh-Hans',), chat_only, region=region)
                req = handler.performRequests_error_.call_args.args[0][0]
                self.assertEqual(req.recognitionLevel(), Vision.VNRequestTextRecognitionLevelAccurate)
                self.assertTrue(req.usesLanguageCorrection())

    def test_project_and_locked_package_agree(self):
        metadata = tomllib.loads((ROOT/'pyproject.toml').read_text())['project']
        lock = tomllib.loads((ROOT/'uv.lock').read_text())['package']
        self.assertEqual([p['version'] for p in lock if p['name'] == metadata['name']], [metadata['version']])

    def test_workflow_dispatch_and_release_prerequisites(self):
        workflows = ROOT/'.github/workflows'
        docs = {p.name: yaml.load(p.read_text(), Loader=yaml.BaseLoader) for p in workflows.glob('*.yml')}
        for name, workflow in docs.items():
            for job in workflow['jobs'].values():
                for step in job.get('steps', []):
                    if 'env' in step:
                        self.assertIsInstance(step['env'], dict, name)
        review = docs['pullfrog.yml']
        self.assertEqual(set(review['on']), {'workflow_dispatch'})
        self.assertIn('github.run_id', review['concurrency']['group'])
        runner = next(s for s in review['jobs']['agent']['steps'] if s.get('uses', '').startswith('pullfrog/'))
        self.assertEqual(runner['with']['prompt'], '${{ inputs.prompt }}')
        self.assertNotIn('GH_TOKEN', runner.get('env', {}))
        workflow = docs['release.yml']
        self.assertEqual(workflow['on']['push']['tags'], ['v*'])
        self.assertEqual(workflow['on']['release']['types'], ['published'])
        self.assertEqual(workflow['permissions']['contents'], 'write')
        release = workflow['jobs']['release']['steps']
        install = next(i for i, s in enumerate(release) if s.get('uses', '').startswith('astral-sh/setup-uv@'))
        build = next(i for i, s in enumerate(release) if 'packaging/release.sh' in s.get('run', ''))
        self.assertLess(install, build)
