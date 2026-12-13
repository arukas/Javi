"""Shared offline fixtures for the HUD/perception test files.

Not collected by `unittest discover` (the file name does not start with `test`):
test files import `hud_harness()`/`Harness`/`HUD` and `block()` from here.
hud_harness() AST-loads the actual HudController methods so tests never start
Cocoa, read the screen, load user credentials, or make model calls; block()
builds synthetic OCR text blocks.
"""
import ast
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from perception import TextBlock
import chat_context
import fill
import styles
from judge import CloudJudgeError, LowMemoryError, ModelNotDownloadedError


def hud_harness():
    tree = ast.parse((ROOT / 'src/hud.py').read_text())
    source = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'HudController')
    names = {'_work_inner', '_set_foreground_state', '_push', '_reply_task', '_reply_current', '_push_reply',
             'applyReplyUpdate_', 'applyWaiting_', '_context_text', '_stream_hook',
             '_reset_reply_target', '_clear_prework', '_take_pregen', '_gen_with_pregen', '_finish_generate', '_enqueue_prework',
             '_invalidate_reply', '_retire_capture', '_reset_read_failures', '_conversation_store',
             '_set_chat_tones', '_clear_pregen', '_pregen_current', '_judge_message', '_generation_error',
             '_prejudge_loop', '_pregen_loop', '_analyze', '_run_generation', 'reload_conversations',
             '_context_changed', 'save_background', 'configure_context', 'clear_history',
             '_regen_work', '_regenerate_work', 'regenerateReply_', '_rank_payload', '_payload_from_gen',
             'fillCandidate_', '_warm', '_warm_apps', 'configure_enabled_apps',
             'toggleAlwaysOnTop_', 'togglePause_', 'tick_',
             'applyStreamLine_', 'applyJudgment_', 'applyPending_',
             '_chat_is_ignored', 'applyChatState_',
             '_tones_for_chat', 'configure_tones', 'reset_chat_tones', 'applySlotTones_', 'toneChanged_'}
    methods = [n for n in source.body if isinstance(n, ast.FunctionDef) and n.name in names]
    for method in methods:
        method.decorator_list = []
    # The switch has no NSButton here; record what the tick wanted to show instead.
    methods.append(ast.parse(
        "def _show_ignore_button(self, title, ignored):\n"
        "    self.ignore_state = (title, bool(ignored))\n").body[0])
    klass = ast.ClassDef(name='Harness', bases=[], keywords=[], body=methods, decorator_list=[])
    from apps.registry import UNKNOWN
    locate = Mock(return_value={'box': None, 'rect': None, 'reason': 'test'})
    read_conv = Mock()
    fake_app = SimpleNamespace(key='wechat', display_name='微信', needs_screen_capture=True,
                               read_conversation=read_conv, locate_input=locate,
                               fill_text=Mock(return_value=(True, '已填入')), warm=Mock(return_value=0.0))
    scope = {'CloudJudgeError': CloudJudgeError, 'LowMemoryError': LowMemoryError, 'ModelNotDownloadedError': ModelNotDownloadedError,
             'chat_context': chat_context, 'styles': styles,
             'fill': SimpleNamespace(locate_input=locate, has_accessibility=Mock(return_value=True),
                                     request_accessibility=Mock(),
                                     # real constants, not copies: the fallback log keys off
                                     # these, and the fake must track the module's contract
                                     REASON_COPIED=fill.REASON_COPIED,
                                     REASON_COPY_FAILED=fill.REASON_COPY_FAILED,
                                     fallback_diagnosis=Mock(return_value=None)),
             'time': time, 'threading': threading, '_log': lambda *_: None,
             'AppKit': SimpleNamespace(NSFloatingWindowLevel=3, NSNormalWindowLevel=0,
                                       NSOnState=1, NSOffState=0),
             'frontmost_app': Mock(return_value=fake_app), 'FAKE_APP': fake_app, 'UNKNOWN': UNKNOWN,
             'APPS': (fake_app,),
             'enabled_apps': lambda: (fake_app,),
             'is_app_enabled': lambda key: True,
             'screen_capture_ok': Mock(return_value=True), 'request_screen_capture': Mock(),
             'read_conversation': read_conv,
             'find_wechat_window': Mock(return_value=None),
             'PALETTE': {'text': 'TEXT', 'muted': None, 'red': 'RED', 'green': 'GREEN', 'amber': None}}
    timing = set('SLOW_TICK BURST_TICK FAST_TICK BURST_READS READ_FAILURE_HIDE_S EMPTY_FRAME_REUSE_S '
                 'SETTLE_S STABLE_READS EARLY_SETTLE_S MIN_GAP_S'.split())
    constants = [n for n in tree.body if isinstance(n, ast.Assign)
                 and isinstance(n.targets[0], ast.Name) and n.targets[0].id in timing]
    module = ast.fix_missing_locations(ast.Module(body=[*constants, klass], type_ignores=[]))
    exec(compile(module, str(ROOT / 'src/hud.py'), 'exec'), scope)
    class OfflineHarness(scope['Harness']):
        # Fixtures supply their own context lock after construction.
        _pregen_lines = ()

        @property
        def _pregen_ready(self):
            if not hasattr(self, '_condition'):
                self._condition = threading.Condition(self._context_lock)
            return self._condition

    return OfflineHarness, scope


Harness, HUD = hud_harness()


def block(text, x, y, w, h=.035):
    return TextBlock(text, 1.0, x, y, w, h)
