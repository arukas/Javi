import itertools
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_hud_reply as fixtures
import chat_context as ctx


class ContextProperties(TestCase):
    def test_concurrent_writers_retry_from_the_winning_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        import fcntl
        import os
        from threading import Event

        with TemporaryDirectory() as temp:
            path = Path(temp) / 'chats.json'
            first, second = ctx.Conversations(path), ctx.Conversations(path)
            at_replace, competing = Event(), Event()
            real_flock, real_replace = fcntl.flock, os.replace

            def lock(fd, operation):
                if at_replace.is_set():
                    competing.set()
                return real_flock(fd, operation)

            def replace(src, dst):
                if at_replace.is_set():
                    real_replace(src, dst)
                    competing.set()
                else:
                    at_replace.set()
                    self.assertTrue(competing.wait(5))
                    real_replace(src, dst)

            with patch('os.replace', side_effect=replace), patch('fcntl.flock', side_effect=lock), \
                 ThreadPoolExecutor(2) as pool:
                a = pool.submit(first.save_background, '甲', '第一份')
                self.assertTrue(at_replace.wait(5))
                b = pool.submit(second.save_background, '乙', '第二份')
                a.result(timeout=5)
                with self.assertRaises(OSError):
                    b.result(timeout=5)
            second.save_background('乙', '第二份')
            self.assertEqual([first.background(k) for k in ('甲', '乙')], ['第一份', '第二份'])

    def test_different_group_members_cannot_overwrite_each_others_identical_message(self):
        from dataclasses import replace
        from perception import Message
        for first, second in itertools.permutations(('甲', '乙', '甲。'), 2):
            with TemporaryDirectory() as temp:
                store = ctx.Conversations(Path(temp) / 'chats.json')
                old = Message('收到', 'them', .2, 1, sender=first)
                new = replace(old, sender=second)
                original, latest = [ctx.message_record(old)], [ctx.message_record(new)]
                store.observe('群', original)
                revision = ctx.recognition_revision([old], [new])
                self.assertIsNone(revision)
                self.assertEqual(store.observe('群', latest, previous=revision), (latest, 0))
                self.assertEqual(store.history('群'), original)
                store.observe('群', latest + [('继续', 'them', second)])
                self.assertEqual(store.history('群'), original + latest + [('继续', 'them', second)])

    def test_documented_retention_agrees_with_the_store(self):
        root = Path(__file__).resolve().parents[1]
        for name in ('README.md', 'PRIVACY.md'):
            with self.subTest(name=name):
                text = (root / name).read_text().replace('**', '')
                self.assertRegex(text, rf'每个(?:可确认)?聊天[^。\n]*最近\s*{ctx.HISTORY_LIMIT}\s*条')

    def test_unidentified_chat_cannot_create_or_edit_a_record(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / 'chats.json'
            store = ctx.Conversations(path)
            for name in (None, '', '  '):
                for setter, value in ((store.set_muted, True), (store.save_background, '背景'),
                                      (store.save_tones, ['简短'])):
                    with self.subTest(name=name, setter=setter.__name__), self.assertRaises(ValueError):
                        setter(name, value)
            self.assertFalse(path.exists())

    def test_count_omission_notice_in_the_request_budget(self):
        for limit, current_size, delta in itertools.product((1, 2, 3, 100), (1, 97, 8192), range(-20, 20)):
            current = '新'*current_size
            prior = '旧'*max(0, ctx.CONTEXT_CHARS-current_size-55+delta)
            messages = [('更早'*1000, 'them', ''), (prior, 'me', ''), (current, 'them', '')]
            context = ctx.context_text(messages, 2, limit)
            present = ctx.model_message(current, context)
            self.assertLessEqual(len(context)+len(present), ctx.CONTEXT_CHARS)
            if current_size <= ctx.CONTEXT_CHARS//2:
                self.assertEqual(present, current)
            self.assertNotIn(current, context)

    def test_alias_matches_are_unique_and_refreshed_after_external_changes(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/'chats.json'
            for keys in itertools.permutations(('陈主管A', '陈主管B')):
                path.write_text(json.dumps(dict.fromkeys(keys, {})))
                store = ctx.Conversations(path)
                self.assertEqual(store.resolve_title('陈主管'), '陈主管')
                self.assertEqual(store.resolve_title('陈主管A。'), '陈主管A')
                store.observe('陈主管A', [('一', 'them', '')])
                store.clear_history('陈主管A。')
                self.assertEqual(store.history('陈主管A'), [])
                path.write_text(json.dumps({'陈主管A。': {'background': '新背景'}}))
                self.assertEqual(store.background('陈主管A。'), '新背景')
                self.assertEqual(store.resolve_title('陈主管A。'), '陈主管A。')

    def test_empty_frame_reuse_requires_same_capture_target_and_known_input(self):
        for change in ({'chat_title': '新聊天'}, {'window': {'wid': 2}},
                       {'layout': (1, 700, 600, .8)}, {'input_unresolved': True}):
            with self.subTest(change=change):
                fixture = fixtures.HudReplyTests()
                fixture.setUp()
                try:
                    fixture.incoming()
                    result = dict(fixtures.HUD['read_conversation'].return_value,
                                  messages=[], n_blocks=0, **change)
                    fixtures.HUD['read_conversation'].return_value = result
                    fixture.h._work_inner()
                    self.assertIsNone(fixture.h._reply_key)
                    self.assertIsNone(fixture.h._pregen_req)
                finally:
                    fixture.doCleanups()

    def test_matching_empty_pixels_get_a_new_ocr_until_the_grace_period_expires(self):
        fixture = fixtures.HudReplyTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.incoming()
        result = dict(fixtures.HUD['read_conversation'].return_value, messages=[],
                      n_blocks=0, fingerprint=b'blank')
        fixtures.HUD['read_conversation'].return_value = result
        fixture.h._work_inner()
        self.assertIsNone(fixture.h._fingerprint)
        fixture.h._empty_frame_since -= 60
        fixture.h._work_inner()
        self.assertIsNone(fixture.h._reply_key)
        self.assertIsNone(fixtures.HUD['read_conversation'].call_args.kwargs['prev_fingerprint'])

    def test_settled_work_claims_queued_generation_without_waiting_for_another_request(self):
        fixture = fixtures.HudReplyTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.incoming()
        h = fixture.h
        req = h._pregen_req
        text, _, tones, epoch = req
        for other in [('另一条', tones, epoch), (text, ('别的话术',), epoch), (text, tones, epoch-1)]:
            h._pregen_req, h._pregen_running = req, other
            with patch.object(h._pregen_ready, 'wait', side_effect=AssertionError('waited for unrelated generation')), \
                    patch('time.sleep', side_effect=AssertionError('polled unrelated generation')):
                self.assertIsNone(h._take_pregen(text, tones)[0])
            self.assertIsNone(h._pregen_req)
        h._pregen_running = (text, tones, epoch)
        gen = {'groups': []}
        def finish():
            h._pregen_result = (text, tones, gen, epoch)
            h._pregen_running = None
        with patch.object(h._pregen_ready, 'wait', side_effect=finish) as waits, \
                patch('time.sleep', side_effect=AssertionError('polled matching generation')):
            self.assertIs(h._take_pregen(text, tones)[0], gen)
        waits.assert_called_once()
        self.assertIsNone(h._take_pregen(text, tones)[0])
