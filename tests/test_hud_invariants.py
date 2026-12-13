"""Offline tests for the handoff between the resident worker and the settle gate."""
import threading
import unittest
from unittest.mock import Mock, patch

import test_hud_reply as fixtures


class StopLoop(BaseException):
    pass


class HudInvariants(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.HudReplyTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.incoming()
        self.fixture.flush()
        h = self.h = self.fixture.h
        self.messages = h._last_full['messages']
        self.text, self.context, self.tones, self.epoch = h._pregen_req
        self.verdict = {'intent': '约会议'}
        self.gen = {'groups': [{'slot': 0, 'tone': self.tones[0], 'texts': ['甲', '乙']}]}
        h.judge.rank_candidates.return_value = [{'text': '乙', 'prob': .9}]
        self.release = threading.Event()
        self.started = threading.Event()
        self.painted = threading.Event()
        self.errors = []
        self.threads = []
        self.addCleanup(self.cleanup_workers)

    def cleanup_workers(self):
        self.release.set()
        self.h._invalidate_reply()
        for worker in self.threads:
            self.join(worker)
        self.assertEqual(self.errors, [])

    def launch(self, fn, *args):
        def run():
            try:
                fn(*args)
            except StopLoop:
                pass
            except BaseException as exc:
                self.errors.append(exc)
        worker = threading.Thread(target=run, daemon=True)
        self.threads.append(worker)
        worker.start()
        return worker

    def join(self, worker):
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.errors, [])

    def start_resident(self, buffered=True):
        h = self.h
        h._pregen_event = Mock()
        h._pregen_event.wait.side_effect = [None, StopLoop()]

        def generate(message, intent, tones, context, on_candidate):
            self.emit = on_candidate
            if buffered:
                self.emit(0, tones[0], '甲')
            self.started.set()
            self.release.wait(5)
            return self.gen

        h.generator.generate.side_effect = generate
        dispatch = h.performSelectorOnMainThread_withObject_waitUntilDone_

        def enqueue(selector, payload, wait):
            dispatch(selector, payload, wait)
            if selector == 'applyReplyUpdate:' and payload[1] == 'applyStreamLine:':
                self.painted.set()

        h.performSelectorOnMainThread_withObject_waitUntilDone_ = enqueue
        self.resident = self.launch(h._pregen_loop)
        self.assertTrue(self.started.wait(2))
        self.assertFalse(self.painted.is_set())

    def settle(self):
        h = self.h
        h._analyzing = True
        return self.launch(h._reply_task, self.epoch, h._run_generation,
                           self.messages[-1], self.messages, self.verdict)

    def test_unchanged_frames_still_settle_once_after_stability_and_cooldown(self):
        h = self.h
        h._run_analysis = Mock()
        h._last_full['manual_calibration'] = True
        read = fixtures.HUD['read_conversation']
        read.return_value = dict(h._last_full, messages=[], chat_title='', unchanged=True)
        with patch('threading.Thread') as thread, patch('time.time', return_value=100.0):
            for elapsed, stable, since_last, ready in (
                    (.49, 3, 4, False), (.51, 1, 4, False), (.51, 2, 4, True),
                    (.81, 1, 1.9, False), (.81, 1, 2.1, True)):
                with self.subTest(elapsed=elapsed, stable=stable, since_last=since_last):
                    h._analyzing, h.analyzed_text = False, None
                    h.last_change_ts, h.last_analyze_ts = 100 - elapsed, 100 - since_last
                    h._stable_n = stable - 1
                    thread.reset_mock()
                    h._work_inner()
                    if ready:
                        h._work_inner()  # the same settled target must not start twice
                    self.assertEqual(thread.return_value.start.call_count, int(ready))
                    self.assertEqual(h.analyzed_text, self.text if ready else None)
                    if ready:
                        self.assertEqual(thread.call_args.kwargs['target'], h._reply_task)
                        self.assertEqual(thread.call_args.kwargs['args'][1], h._run_analysis)

    def test_buffer_then_live_lines_and_final_ranking(self):
        self.start_resident()
        h = self.h
        consumer = self.settle()
        self.assertTrue(self.painted.wait(2))
        h.applyStreamLine_.assert_not_called()
        self.fixture.flush()
        h.applyStreamLine_.assert_called_once_with((h._gen_epoch, 0, '甲'))
        h.applyCandidates_.assert_not_called()
        self.painted.clear()
        self.emit(0, self.tones[0], '甲')
        self.emit(0, '其他话术', '无关')
        self.emit(0, self.tones[0], '乙')
        self.assertTrue(self.painted.wait(2))
        self.release.set()
        self.join(consumer)
        self.emit(0, self.tones[0], '迟到')
        self.fixture.flush()
        self.assertEqual([c.args[0][2] for c in h.applyStreamLine_.call_args_list], ['甲', '乙'])
        self.assertEqual(h.applyCandidates_.call_count, 2)
        ranked = h.applyCandidates_.call_args.args[0][0][2]
        self.assertEqual([item['text'] for item in ranked], ['乙', '甲'])
        h.generator.generate.assert_called_once()
        self.assertIsNone(h._pregen_result)
        self.assertFalse(h._analyzing)

    def test_full_path_live_line_while_judge_and_generator_still_busy(self):
        self.start_resident(buffered=False)
        h = self.h
        judging = threading.Event()

        def judge(*args, **kwargs):
            judging.set()
            self.release.wait(5)
            return self.verdict

        h.judge.judge.side_effect = judge
        consumer = self.launch(h._reply_task, self.epoch, h._analyze, self.messages[-1], self.messages)
        self.assertTrue(judging.wait(2))
        self.emit(0, self.tones[0], '甲')
        self.assertTrue(self.painted.wait(2))
        self.fixture.flush()
        h.applyStreamLine_.assert_called_once()
        h.applyJudgment_.assert_not_called()
        self.release.set()
        self.join(consumer)
        self.fixture.flush()
        h.applyJudgment_.assert_called_once()
        h.generator.generate.assert_called_once()
        h.judge.rank_candidates.assert_called_once()

    def test_failed_resident_wakes_consumer_and_retries_once_without_replaying_line(self):
        h = self.h
        h._pregen_event = Mock()
        h._pregen_event.wait.side_effect = [None, StopLoop()]

        def generate(message, intent, tones, context, on_candidate):
            on_candidate(0, tones[0], '甲')
            if not self.started.is_set():
                self.started.set()
                self.release.wait(5)
                raise OSError('offline')
            return self.gen

        h.generator.generate.side_effect = generate
        self.launch(h._pregen_loop)
        self.assertTrue(self.started.wait(2))
        wait = h._pregen_ready.wait

        def waiting():
            self.release.set()
            return wait()

        with patch.object(h._pregen_ready, 'wait', side_effect=waiting):
            self.join(self.settle())
        self.fixture.flush()
        h.applyStreamLine_.assert_called_once_with((h._gen_epoch, 0, '甲'))
        self.assertEqual(h.generator.generate.call_count, 2)
        self.assertEqual(h.applyCandidates_.call_count, 2)
        h.judge.rank_candidates.assert_called_once()

    def test_completed_hit_skips_preview_and_consumes_once(self):
        self.start_resident()
        self.release.set()
        self.join(self.resident)
        self.join(self.settle())
        self.fixture.flush()
        self.h.applyStreamLine_.assert_not_called()
        self.assertEqual(self.h.applyCandidates_.call_count, 2)
        self.assertIsNone(self.h._take_pregen(self.text, self.tones)[0])
        self.h.generator.generate.assert_called_once()

    def test_invalidation_wakes_waiter_and_rejects_already_dispatched_line(self):
        self.start_resident()
        consumer = self.settle()
        self.assertTrue(self.painted.wait(2))
        self.fixture.read([])
        self.fixture.incoming()
        self.join(consumer)
        self.emit(0, self.tones[0], '迟到')
        self.release.set()
        self.join(self.resident)
        self.fixture.flush()
        self.h.applyStreamLine_.assert_not_called()
        self.h.applyCandidates_.assert_not_called()
        self.h.judge.rank_candidates.assert_not_called()
        self.h.generator.generate.assert_called_once()
        self.assertIsNone(self.h._pregen_result)
        self.assertEqual(self.h._pregen_req[3], self.h._reply_epoch)

    def test_pause_cancels_wait_without_fallback(self):
        self.start_resident()
        consumer = self.settle()
        self.assertTrue(self.painted.wait(2))
        self.h.pause_item = Mock()
        self.h._ov_panel = Mock()
        self.h.togglePause_(None)
        self.h.togglePause_(None)
        self.join(consumer)
        self.fixture.flush()
        self.h.applyStreamLine_.assert_not_called()
        self.h.generator.generate.assert_called_once()

    def test_tone_change_retires_wait_and_queued_preview(self):
        self.start_resident()
        consumer = self.settle()
        self.assertTrue(self.painted.wait(2))
        h = self.h
        h._dds = [Mock(titleOfSelectedItem=Mock(return_value='夸夸'))]
        h._regenerate = Mock()
        h.toneChanged_(None)
        self.join(consumer)
        self.fixture.flush()
        h.applyStreamLine_.assert_not_called()
        h.generator.generate.assert_called_once()
        h.judge.rank_candidates.assert_not_called()

    def test_verdict_between_lines_does_not_overwrite_first_row(self):
        h = self.h
        for name in ('applyPending_', 'applyJudgment_', 'applyStreamLine_'):
            delattr(h, name)
        h._context_line = Mock(return_value='')
        h._collapsed = True
        h.cand_texts = [None, None]
        verdict = dict(self.verdict, message=self.text, confidence=.9)
        with patch.object(fixtures.HUD['styles'], 'PER_TONE', 2):
            h.applyPending_((self.text, '', ''))
            h.applyStreamLine_((h._gen_epoch, 0, '甲'))
            h.applyJudgment_((verdict, '', ''))
            h.applyStreamLine_((h._gen_epoch, 0, '乙'))
            self.assertEqual(h.cand_texts, ['甲', '乙'])
            h.applyJudgment_((verdict, '', ''))
            self.assertEqual(h._stream_rows, {})
            h.applyStreamLine_((h._gen_epoch - 1, 0, '过期'))
            self.assertEqual(h._stream_rows, {})

    def test_no_timeout_retry_and_preview_failure_preserves_final(self):
        self.start_resident()
        h = self.h
        preview = Mock(side_effect=ValueError('preview'))
        def complete():
            h._pregen_result = (self.text, self.tones, self.gen, self.epoch)
            h._pregen_running = None
        with patch.object(h._pregen_ready, 'wait', side_effect=complete) as wait, \
                patch('time.perf_counter', side_effect=[0, 45]):
            result = h._gen_with_pregen(self.text, self.context, preview)
        self.assertIs(result, self.gen)
        preview.assert_called_once()
        wait.assert_called_once_with()
        h.generator.generate.assert_called_once()

    def test_prejudge_failure_is_silent_and_full_failure_is_sanitized(self):
        h = self.h
        h.judge.judge.side_effect = ValueError('private')
        for early in (True, False):
            self.assertIsNone(h._judge_message(self.text, self.context, self.epoch, early))
            self.fixture.flush()
            if early:
                h.applyError_.assert_not_called()
        h.applyError_.assert_called_once_with('判断失败: ValueError')
