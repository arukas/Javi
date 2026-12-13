"""Offline behavioral regressions for historical fixes. All clocks and I/O are local doubles."""
import io
import itertools
import random
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import Quartz as Q
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import userconfig

# hud loads the env file at import and styles reads it while defining presets.
with patch.multiple(userconfig, _startup_sources=[], _session_overrides={}, load=lambda: {}):
    import fill
    import generate
    import hud
    import input_region
    import judge
    import judge_jev
    import perception as p
    import settings_config as settings
    import styles


class OfflineCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(userconfig, _startup_sources=[], _session_overrides={}))


class JudgingTests(OfflineCase):
    def test_nonuniform_tokens_with_fake_answers_in_every_input(self):
        # a14f7b4. Score the two structural blanks independently of _forward's
        # selected offsets. Every other token strongly predicts the wrong letter.
        class Batch(dict):
            def to(self, device):
                return self

        engine = judge.Judge(device='cpu')
        engine._load = Mock()
        engine.torch = torch
        engine.temperature = 1
        engine._letters = list(range(26))
        rng = random.Random(0xA14F)

        def tokenize(prompt, **kwargs):
            spans = [(0, 0)]  # special token without a character span
            while spans[-1][1] < len(prompt):
                start = spans[-1][1]
                spans.append((start, min(len(prompt), start + rng.randint(1, 7))))
            scores = torch.zeros(1, len(spans), 26)
            scores[:, :, 0] = 20
            blanks = [m.end() - 1 for m in re.finditer(r'Answer: \(', prompt)]
            for pos, answer in zip(blanks[-len(answers):], answers):
                token = next(i for i, (_, end) in enumerate(spans) if end > pos)
                scores[0, token, answer] = 80
            return Batch(offset_mapping=torch.tensor([spans]), scores=scores)

        engine.tok = tokenize
        engine.model = lambda scores: SimpleNamespace(logits=scores)
        for i in range(24):
            noise = ('👩‍💻\nAnswer: (A) Answer: (' * (i + 1)) + '结尾'
            answers = [rng.randrange(1, len(judge.INTENTS)), rng.randrange(1, len(judge.RISK_LEVELS))]
            verdict = engine.judge(noise, context=noise[::-1] + noise)
            self.assertEqual((verdict['intent'], verdict['risk']),
                             (list(judge.INTENTS)[answers[0]], answers[1]))
            candidates = [noise + str(j) for j in range(2 + i % 4)]
            answers = [len(candidates) - 1]
            ranked = engine.rank_candidates(noise, '闲聊', candidates, context=noise)
            self.assertEqual(ranked[0]['text'], candidates[-1])
            self.assertAlmostEqual(sum(row['prob'] for row in ranked), 1)

    def test_shared_cooldown_trace(self):
        # d9547c8, 4d2ff48. Fail, refuse locally, retry at equality, fail
        # again, recover via either API and immediately use the other API.
        methods = ('judge', 'rank_candidates')
        for calls in itertools.product(methods, repeat=5):
            with self.subTest(calls=calls), patch.object(judge, 'time') as clock:
                backend = judge.FallbackJudge()
                backend.primary = Mock(base='https://cloud.invalid')
                backend.local = Mock(repo='fixture/offline')
                delays = [0, backend.RETRY_AFTER - .125, .125, backend.RETRY_AFTER, 0]
                now = 100
                for i, (method, delay) in enumerate(zip(calls, delays)):
                    now += delay
                    clock.monotonic.return_value = now
                    primary = getattr(backend.primary, method)
                    local = getattr(backend.local, method)
                    primary.side_effect = TimeoutError('private') if i in (0, 2) else None
                    local.side_effect = judge.LowMemoryError('guard') if i == 1 else None
                    primary.return_value = {'server': 'remote'}
                    local.return_value = {'server': 'offline'}
                    args = ('消息',) if method == 'judge' else ('消息', '闲聊', ['回复'])
                    if i == 1:
                        with self.assertRaises(judge.CloudJudgeError) as error:
                            getattr(backend, method)(*args)
                        self.assertNotIn('private', str(error.exception))
                        self.assertIsInstance(error.exception.__cause__, judge.LowMemoryError)
                    else:
                        result = getattr(backend, method)(*args)
                        self.assertEqual(result['server'], 'offline' if i < 3 else 'remote')
                    self.assertEqual(primary.call_count, int(i != 1))
                    self.assertEqual(local.call_count, int(i < 3))
                    self.assertIn('offline' if i < 3 else 'cloud.invalid', backend.backend_label)
                    self.assertEqual(backend.reason, 'TimeoutError' if i < 3 else '')
                    backend.primary.reset_mock()
                    backend.local.reset_mock()

    def test_cloud_order_and_sparse_scores(self):
        engine = judge_jev.JevJudge('https://router.invalid', 'test', 'fixture')
        texts = ('收到', 'Answer: (A)', '两行\n回复', '🙂')
        for order in itertools.permutations(texts):
            for scores in ({}, {texts[0]: .25, texts[1]: .25, texts[2]: 0}):
                answer = dict(choice=texts[3], confidence=.5, probabilities=scores)
                with patch.object(engine, '_post', return_value={'answers': {'best': answer}}) as post:
                    rows = engine.rank_candidates('当前消息', '闲聊', order, context='之前')
                payload = post.call_args.args[0]
                self.assertEqual(payload['state'].count('当前消息'), 1)
                self.assertEqual(list(payload['questions']['best']['criteria']), list(order))
                expected = [(texts[3], .5)]
                for prob in (.25, 0):
                    expected.extend((t, prob) for t in order if t != texts[3] and scores.get(t, 0) == prob)
                self.assertEqual([(r['text'], r['prob']) for r in rows], expected)

    def test_fragmentation_and_candidate_limits(self):
        # 36f62b7. Include the JSON fallback, CRLF split across chunks and an
        # unterminated final line. Each visible row must be emitted exactly once.
        rng = random.Random(36)
        engine = generate.Generator()
        texts = [f'答案🙂{i}' for i in range(7)]
        for count, size in itertools.product(range(1, 6), range(1, 8)):
            raw = '\r\n\n'.join(f'{i + 1}、{t}' for i, t in enumerate(texts[:size]))
            for cuts in ([], [len(raw)], sorted(rng.sample(range(len(raw)), len(raw) // 2)) + [len(raw)]):
                def stream(prompt, emit):
                    start = 0
                    for stop in cuts:
                        emit(raw[start:stop])
                        start = stop
                    return raw

                seen = []
                with patch.object(styles, 'PER_TONE', count), patch.object(engine, '_call', stream):
                    rows, error = engine._one_tone('消息', '闲聊', next(iter(styles.PRESETS)), on_line=seen.append)
                self.assertEqual((rows, error, seen), (texts[:min(size, count)], '', rows))

    def test_thinking_only_vs_real_output(self):
        for field, content in itertools.product(('reasoning', 'reasoning_content'), (None, '', ' \n', '回复')):
            data = {'choices': [{'message': {field: 'private', 'content': content}}]}
            with patch.object(settings, 'http_post_json', return_value=data):
                args = ('OPENAI', 'https://example.invalid', 'fixture-key', 'fixture-model')
                if content == '回复':
                    settings.test_connection(*args)
                else:
                    with self.assertRaises(generate.ThinkingOnlyError) as error:
                        settings.test_connection(*args)
                    self.assertIn('fixture-model', str(error.exception))
                    self.assertNotIn('private', str(error.exception))


class DownloadAndLogTests(OfflineCase):
    def test_memory_and_pressure_are_rechecked(self):
        for pages, pressure in itertools.product((0, 3145727, 3145728, 3145729), (None, 0, 1, 2, 4)):
            with patch.object(judge.os, 'sysconf', side_effect=[4096, pages]), \
                    patch.object(judge, '_memory_pressure_level', return_value=pressure):
                refused = judge.low_memory_reason() is not None
            self.assertEqual(refused, pages == 3145727 or pressure in (2, 4))

    def test_exact_integer_percentages(self):
        events = []
        bar_type = judge._download_progress(events.append, min_interval=0)
        with bar_type(total=100, unit='B', file=io.StringIO(), mininterval=10000) as bar:
            for done in range(1, 101):
                bar.update(1)
                with self.subTest(done=done):
                    self.assertEqual(int(re.search(r'(\d+)%', events[-1])[1]), done)

    def test_resumption_throttling_and_completion_under_chunking(self):
        rng = random.Random(0x2CD)
        total = 128
        for initial in (0, 13, total-3):
            for interval in (.125, .5, 1):
                events = []
                with patch.object(judge, 'time') as clock:
                    now = 100
                    clock.monotonic.return_value = now
                    bar_type = judge._download_progress(events.append, min_interval=interval)
                    with bar_type(total=total, initial=initial, unit='B', file=io.StringIO(),
                                  mininterval=10000, disable=True) as bar:
                        events.clear()
                        done = initial
                        next_due = now
                        expected = []
                        while done < total:
                            now += rng.choice([0, .125, interval])
                            clock.monotonic.return_value = now
                            chunk = rng.randint(1, 6)
                            done += chunk
                            bar.update(chunk)
                            if now >= next_due or done >= total:
                                expected.append(min(done * 100 // total, 100))
                                next_due = now + interval
                        observed = [int(re.search(r'(\d+)%', line)[1]) for line in events]
                        with self.subTest(initial=initial, interval=interval):
                            self.assertEqual(observed, expected)
                    self.assertEqual(events.count(judge.LOADING_STATUS), 1)
                    self.assertEqual(events[-1], judge.LOADING_STATUS)

    def test_log_rotation_and_distinct_destinations(self):
        # c13bf38. stdout keeps its open descriptor across rename/recreate.
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / '日志'
            old = path.with_suffix('.old')
            with patch.object(hud, 'LOG_PATH', path), path.open('a') as stream, redirect_stdout(stream):
                hud._log('before')
                path.rename(old)
                hud._log('rotated')
                hud._log('again')
                with path.open('a') as reopened, redirect_stdout(reopened):
                    hud._log('reopened')
                hud._log('back')
            for file, expected in ((old, ['before', 'rotated', 'again', 'back']),
                                   (path, ['rotated', 'again', 'reopened', 'back'])):
                self.assertEqual([s.split('] ', 1)[1] for s in file.read_text().splitlines()], expected)

    def test_session_transitions_against_cache(self):
        for configured, cached in itertools.product(('local', 'cloud', 'skip', ''), (True, False)):
            userconfig._startup_sources = [('fixture', {'JUDGE_BACKEND': configured})]
            userconfig._session_overrides.clear()
            with patch.object(judge, 'model_cached', return_value=cached):
                for override in (None, '', ' LOCAL ', 'cloud', 'skip', ''):
                    if override is not None:
                        userconfig.session_override('JUDGE_BACKEND', override)
                    choice = configured if override is None else override.strip().lower()
                    allowed = {'local': True, 'cloud': False, 'skip': cached, '': cached}[choice]
                    reason = judge.download_block_reason()
                    self.assertEqual(reason is None, allowed)
                    if not allowed and choice != 'cloud':
                        self.assertIn('3.8 GB', reason)


class EndpointAndSettingsTests(OfflineCase):
    def test_settings_and_runtime_send_to_the_declared_route(self):
        # 826e563, 5b6e70a. Generate bases from their intended routes, without
        # calling any of the classifiers used by the two consumers.
        for prefix, suffix in itertools.product(('', '/api', '/api/alpha'), ('', '/', '///')):
            root = 'https://v1.invalid:8443' + prefix
            routes = [(root, root + '/v1/systemone')]
            for version in ('v1', 'v4', 'V12beta'):
                versioned = root + '/' + version
                routes.append((versioned, versioned + '/systemone'))
                routes.append((versioned + '/custom', versioned + '/custom'))
            for action in ('decisions', 'systemone', 'Evaluate'):
                routes.append((root + '/' + action, root + '/' + action))
            for base, expected in routes:
                base += suffix
                response = {'answers': {'test': {'choice': '问候'}, 'intent': {'choice': '闲聊'}}}
                with self.subTest(base=base), patch.object(settings, 'http_post_json', return_value=response) as probe, \
                        patch.object(judge_jev, 'http_post_json', return_value=response) as send:
                    settings.test_connection('TYPESAFE', base, 'test', 'fixture')
                    judge_jev.JevJudge(base, 'test', 'fixture').judge('消息')
                    for transport in (probe, send):
                        transport.assert_called_once()
                        url, headers, payload, _ = transport.call_args.args
                        self.assertEqual((url, headers['authorization'], payload['model']),
                                         (expected, 'Bearer test', 'fixture'))

    def test_invalid_form_never_reaches_transport(self):
        for provider, base in itertools.product(('OPENAI', 'ANTHROPIC', 'TYPESAFE'), (
                'file:///fixture', 'https:///path', 'https://name:pw@test.invalid',
                'https://test.invalid/?key=secret', 'https://test.invalid/v1#anchor')):
            with patch.object(settings, 'http_post_json') as send:
                with self.assertRaises(ValueError):
                    settings.test_connection(provider, base, 'test', 'fixture')
                send.assert_not_called()

    def test_key_source_owns_endpoint_and_model(self):
        for present in itertools.product((False, True), repeat=3):
            sources = [(str(i), {'OPENAI_API_KEY': f'key{i}' if enabled else '',
                                 'OPENAI_BASE_URL': f'https://host{i}.invalid', 'OPENAI_MODEL': f'm{i}'})
                       for i, enabled in enumerate(present)]
            userconfig._startup_sources = sources
            actual = userconfig.provider('OPENAI')
            winner = present.index(True) if any(present) else 0
            self.assertEqual(actual, dict(source=str(winner) if any(present) else 'none',
                                          key=f'key{winner}' if any(present) else '',
                                          base=f'https://host{winner}.invalid', model=f'm{winner}'))

    def test_settings_edits_reopen_conflicts_and_invalid_batches(self):
        rng = random.Random(2387)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'env'
            doc = "# keep\nexport OPENAI_API_KEY=old # first\nOTHER=untouched\nOPENAI_API_KEY=again # last"
            path.write_text(doc)
            for i in range(40):
                value = ''.join(rng.choices("汉🙂 #$'\"\\=;\t`abc", k=i))
                changes = {'OPENAI_API_KEY': value, 'JEV_CONTEXT_MESSAGES': str(1 if i % 2 else 100)}
                stale = doc
                doc = settings.write_settings(path, doc, changes)
                self.assertEqual(userconfig.parse_env_file(path), {**changes, 'OTHER': 'untouched'})
                self.assertEqual(doc, path.read_text())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                for marker in ('# keep', '# first', '# last', 'OTHER=untouched'):
                    self.assertEqual(doc.count(marker), 1)
                with self.assertRaises(ValueError):
                    settings.write_settings(path, stale, {'OPENAI_API_KEY': 'stale'})
                bad = rng.choice([{'JEV_CONTEXT_MESSAGES': '0'}, {'JEV_CONTEXT_MESSAGES': '101'},
                                  {'JEV_CANDIDATES_PER_TONE': '6'}, {'OPENAI_MODEL': 'bad\nvalue'}])
                with self.assertRaises(ValueError):
                    settings.write_settings(path, doc, {'OPENAI_API_KEY': 'changed', **bad})
                self.assertEqual(path.read_text(), doc)
                self.assertEqual(list(path.parent.iterdir()), [path])


class FillTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.box = object()
        self.window = dict(x=0, y=0, w=900, h=700)
        self.rect = (300, 500, 500, 150)
        self.content = '草稿🙂'
        self.clock = Mock()
        self.clock.monotonic.return_value = 0
        self.write = Mock(side_effect=self.append_text)
        self.copy = Mock()
        self.find = Mock(return_value=self.box)
        self.bounds = Mock(return_value=self.rect)
        self.enterContext(patch.multiple(fill, _LAST_FILL=None, _LAST_FALLBACK=None,
                          has_accessibility=lambda: True, _wechat_app=Mock(), time=self.clock,
                          _find_input_box=self.find, _ax_rect=self.bounds, ApplicationServices=Mock(),
                          _ax_value=lambda box: self.content, _ax_set_value=self.write,
                          _copy_to_clipboard=self.copy))
        self.target = fill.locate_input(self.window)

    def append_text(self, box, text):
        self.assertIs(box, self.box)
        self.content = text
        return True

    def test_target_drift_in_each_dimension_and_replacement(self):
        for axis, delta, replace in itertools.product(range(4), (-4, -3, 0, 3, 4), (False, True)):
            rect = list(self.rect)
            rect[axis] += delta
            self.bounds.return_value = rect
            self.find.return_value = object() if replace else self.box
            self.write.reset_mock()
            before = self.content
            text = f'{axis}/{delta}/{replace}'
            ok, _ = fill.fill_text(text, self.target)
            valid = not replace and abs(delta) <= 3
            self.assertEqual((ok, self.write.call_count, self.content),
                             (valid, int(valid), before + text if valid else before))
            self.copy.assert_not_called()

    def test_double_click_edit_timeout_and_failed_write(self):
        for when, edit, text, expected in [
                (0, None, ' 收到 ', True), (.399, None, '收到', False), (.4, None, '收到', True),
                (.41, '', '收到', True), (.42, None, '另一条', True), (.43, None, '另一条', False),
                (.44, '重新输入', '另一条', True), (.45, None, '  ', False)]:
            self.clock.monotonic.return_value = when
            if edit is not None:
                self.content = edit
            before = self.content
            self.write.reset_mock()
            self.assertEqual(fill.fill_text(text, self.target)[0], expected)
            self.assertEqual(self.content, before + text.strip() if expected else before)
            self.assertEqual(self.write.call_count, int(expected))
        self.write.side_effect = [False, True]
        self.assertEqual(fill.fill_text('失败', self.target), (False, fill.REASON_WRITE_FAILED))
        self.assertEqual(fill.fill_text('失败', self.target), (False, fill.REASON_NOT_VERIFIED))
        self.write.side_effect = self.append_text
        self.assertTrue(fill.fill_text('失败', self.target)[0])

    def test_stale_readback_already_ends_in_requested_text(self):
        self.content = '草稿收到'
        self.write.side_effect = None
        self.write.return_value = True
        result = fill.fill_text('收到', self.target)
        self.write.assert_called_once_with(self.box, '草稿收到收到')
        self.assertEqual(result, (False, fill.REASON_NOT_VERIFIED))

    def test_visual_target_never_writes_even_if_ax_recovers(self):
        visual = dict(self.target, box=None, visual_rect=self.rect)
        for recovered, copied in itertools.product((True, False), repeat=2):
            self.find.return_value = self.box if recovered else None
            self.copy.return_value = copied
            self.copy.reset_mock()
            fill.ApplicationServices.AXUIElementCopyAttributeValue.return_value = (-25211, None)
            result = fill.fill_text(' 收到🙂 ', visual)
            self.assertEqual(result, (copied, fill.REASON_COPIED if copied else fill.REASON_COPY_FAILED))
            self.assertIn('已过期' if recovered else '塌树', fill.fallback_diagnosis())
            self.copy.assert_called_once_with('收到🙂')
            self.write.assert_not_called()
            self.assertEqual(fill.fill_text(f'恢复{copied}', self.target)[0], recovered)
            self.assertIsNone(fill.fallback_diagnosis())
            self.write.reset_mock()


class WindowAndRecognitionTests(OfflineCase):
    def test_window_permutations_focus_and_disappearance(self):
        # cbc044a, bc32966, 8f0c98e. IDs are deliberately in reverse priority.
        def window(wid, owner, title, w, h):
            return dict(kCGWindowNumber=wid, kCGWindowOwnerPID=7, kCGWindowOwnerName=owner,
                        kCGWindowName=title, kCGWindowBounds=dict(X=wid * 100, Y=0, Width=w, Height=h))

        main = window(1, 'Weixin', '微信', 700, 600)
        chat = window(2, 'Weixin', '王', 500, 400)
        large = window(3, 'Weixin', '张', 900, 800)
        sibling = window(4, 'Weixin Helper', '微信', 1500, 900)
        noise = [window(5, 'Weixin', '微信', 499, 900), window(6, 'Weixin', '微信', 1200, 399),
                 window(7, 'Weixin', '', 1300, 1100)]
        with patch.object(p.Quartz, 'CGWindowListCopyWindowInfo') as listing, \
                patch.object(p, '_ax_focused_frame') as focus:
            for order in itertools.permutations([main, chat, large, sibling]):
                previous = 4
                for present, frame, expected in [
                        ({1, 2, 3, 4}, None, 1), ({1, 2, 3, 4}, (202, -2, 502, 398), 2),
                        ({1, 2, 3, 4}, (203, 0, 500, 400), 1), ({2, 3, 4}, None, 3),
                        ({2, 3, 4}, (200, 0, 500, 400), 2), ({2, 4}, None, 2),
                        ({3, 4}, (400, 0, 1500, 900), 3), ({4}, None, None)]:
                    listing.return_value = noise + [w for w in order if w['kCGWindowNumber'] in present]
                    focus.return_value = frame
                    chosen = p.find_wechat_window(previous_wid=previous)
                    self.assertEqual(chosen.wid if chosen else None, expected)
                    previous = expected

    def test_header_in_points_across_sidebar_and_window_sizes(self):
        for height, left, name in itertools.product((640, 800, 1024, 1600), (.16, .32, .42), ('王', '小林', 'A')):
            blocks = [p.TextBlock(name + '（２３）', 1, left + .04, 1 - 44/height, .09, 18/height),
                      p.TextBlock('控件', 1, .88, 1 - 40/height, .08, 24/height),
                      p.TextBlock('聊天正文', 1, left + .05, 1 - 86/height, .15, 26/height),
                      p.TextBlock('侧栏', 1, left - .1, 1 - 48/height, .06, 30/height)]
            for order in (blocks, blocks[::-1]):
                self.assertEqual(p.extract_chat_title(order, window_h=height, chat_left=left), name)

    def test_multiline_bounds_sender_and_draft_cut(self):
        # 4ae7a2f, b5ee3aa, 6d5971e. Generate in top-origin pixels, feed
        # bottom-origin OCR in arbitrary order, verify the union in pixels.
        rng = random.Random(0x4AE)
        for n, side in itertools.product(range(3, 12), ('me', 'them')):
            x = 420 if side == 'them' else 720
            lefts = [x + rng.randint(-5, 5) for _ in range(n)]
            widths = [rng.randint(80, 160) for _ in range(n)]
            lines = [f'正文{i}' for i in range(n)]
            blocks = [p.TextBlock(t, 1, lefts[i]/1000, (770 - 37*i)/1000, widths[i]/1000, .03)
                      for i, t in enumerate(lines)]
            if side == 'them':
                blocks.append(p.TextBlock('昵称：', 1, .42, .82, .05, .018))
            blocks.extend([p.TextBlock('跨界', 1, .43, .24, .12, .03),
                           p.TextBlock('草稿', 1, .43, .15, .12, .03)])
            rng.shuffle(blocks)
            row, = p.extract_messages(blocks, input_top=.75)
            self.assertEqual((row.text, row.side, row.sender),
                             ('\n'.join(lines), side, '昵称' if side == 'them' else None))
            self.assertAlmostEqual(row.x * 1000, min(lefts))
            self.assertAlmostEqual((row.x + row.w) * 1000, max(a + b for a, b in zip(lefts, widths)))
            self.assertAlmostEqual(row.y * 1000, 200)
            self.assertAlmostEqual(row.h * 1000, 30 + 37 * (n - 1))

    def test_pixels_to_input_boundary_fingerprint_and_bubble_ownership(self):
        # e8c3b0e, 6d5971e, e893373, 72f6522. Derive all expected positions
        # from the drawing, including a draft drawn as a convincing bubble.
        for left, top, closed in itertools.product((100, 200), (360, 450, 510), (False, True)):
            with self.subTest(left=left, top=top, closed=closed):
                ctx = Q.CGBitmapContextCreate(None, 600, 600, 8, 2400,
                    Q.CGColorSpaceCreateDeviceRGB(), Q.kCGImageAlphaPremultipliedLast)

                def paint(x, y, width, height, color):
                    Q.CGContextSetRGBFillColor(ctx, *color, 1)
                    Q.CGContextFillRect(ctx, Q.CGRectMake(x, 600-y-height, width, height))

                def block(text, x, y):
                    return p.TextBlock(text, 1, x/600, (600-y-16)/600, 48/600, 16/600)

                paint(0, 0, 600, 600, (.98,) * 3)
                paint(left, top, 595-left, 2, (.6,) * 3)
                paint(left, top, 2, 590-top, (.6,) * 3)
                if closed:
                    paint(left, 590, 595-left, 2, (.6,) * 3)
                incoming = (.91, .91, .92)
                paint(left+40, 130, 100, 36, incoming)
                paint(480, 230, 80, 36, (.6, .94, .56))
                image = Q.CGBitmapContextCreateImage(ctx)
                x, y, _, h = input_region.input_outline(image)
                self.assertAlmostEqual(x*600, left, delta=3)
                self.assertAlmostEqual(y*600, top, delta=3)
                self.assertAlmostEqual((y+h)*600, 590 if closed else 600, delta=3)
                before = p._fingerprint(image, input_top=y, chat_left=x)
                self.assertIsNotNone(before)
                paint(left+40, top+20, 100, 36, incoming)
                draft = Q.CGBitmapContextCreateImage(ctx)
                self.assertEqual(p._fingerprint(draft, input_top=y, chat_left=x), before)
                blocks = [block('草稿', left+50, top+30), block('发出', 490, 240),
                          block('收到', left+50, 140)]
                rows = p.extract_messages(blocks, image=draft, chat_left=x, input_top=y)
                self.assertEqual([(r.side, r.text) for r in rows], [('them', '收到'), ('me', '发出')])
                paint(left+40, 290, 100, 36, (.1,) * 3)
                after = p._fingerprint(Q.CGBitmapContextCreateImage(ctx), input_top=y, chat_left=x)
                self.assertIsNotNone(after)
                self.assertFalse(p._same_frame(before, after))
