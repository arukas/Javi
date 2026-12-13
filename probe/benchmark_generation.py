"""Loopback HTTP to a native, offscreen HUD. No real chats, settings, display or cloud calls."""
import argparse
import queue
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'tests')]
import userconfig
with patch.object(userconfig, '_startup_sources', []), patch.object(userconfig, 'load'):
    from test_generation_transport import gateway, reply, g, styles
    import support_hud
    import test_hud_reply as fixtures


def baseline():
    # Both schedulers get the same transport, gateway and native controls.
    old = subprocess.check_output(['git', 'show', '225185d:src/hud.py'], cwd=ROOT, text=True)
    with patch.object(Path, 'read_text', return_value=old):
        return support_hud.hud_harness()[0]


def native_panel():
    import AppKit
    AppKit.NSApplication.sharedApplication()
    with patch.object(userconfig, 'load'), patch.object(userconfig, 'config_stamp', return_value=()):
        import hud
        with patch.object(hud, 'make_judge', return_value=Mock(load_status=None)), \
             patch.object(hud.chat_context, 'Conversations', return_value=None), patch.object(hud, '_log'):
            panel = hud.HudController.alloc().init()
    panel.slot_tones = [next(iter(styles.PRESETS))] + [styles.NONE_LABEL] * (styles.MAX_SLOTS - 1)
    panel._app, panel._reply_key = object(), ('test',)
    return panel


class StopWorker(BaseException):
    pass


def once(harness, panel, server, gaps, settle):
    fixture = fixtures.HudReplyTests()
    with patch.object(fixtures, 'Harness', harness):
        fixture.setUp()
    h = fixture.h
    tone = panel.slot_tones[0]
    h.slot_tones = [tone]
    h._app, h._reply_key, h.last_seen = object(), ('test',), '会议几点？'
    h.generator = g.Generator(timeout=3)
    h._pregen_req = (h.last_seen, None, (tone,), h._reply_epoch)
    h._pregen_event = Mock()
    h._pregen_event.wait.side_effect = [None, StopWorker()]
    requested = threading.Event()
    updates = queue.Queue()
    panel._clear_candidates()
    panel._stream_rows = {}
    panel._reply_epoch, panel._gen_epoch = h._reply_epoch, h._gen_epoch + 1

    def delay(i):
        requested.set()
        time.sleep(gaps[i] if server.calls[-1][1].get('stream') else sum(gaps))

    def receive(selector, data, wait):
        assert selector == 'applyReplyUpdate:' and not wait
        updates.put((time.perf_counter(), data))

    def produce():
        try:
            h._pregen_loop()
        except StopWorker:
            pass

    server.before_chunk = delay
    h.performSelectorOnMainThread_withObject_waitUntilDone_ = receive
    initial = len(server.calls)
    producer = threading.Thread(target=produce, daemon=True)
    producer.start()
    assert requested.wait(3)
    time.sleep(settle)
    assert updates.empty()
    newest = SimpleNamespace(text=h.last_seen)
    consumer = threading.Thread(target=h._reply_task, daemon=True,
                                args=(h._reply_epoch, h._run_generation, newest, [newest], {}))
    start = time.perf_counter()
    consumer.start()
    times = []
    while True:
        ready, update = updates.get(timeout=4)
        assert update[1] in ('applyStreamLine:', 'applyCandidates:'), update[1]
        panel.applyReplyUpdate_(update)
        panel.panel.displayIfNeeded()
        field = panel._rows[0][0]['text']
        assert field.stringValue() == '第一条' and not field.isHidden()
        times.append((ready, time.perf_counter()))
        if update[1] == 'applyCandidates:':
            break
    producer.join(3)
    consumer.join(3)
    assert not producer.is_alive() and not consumer.is_alive() and updates.empty()
    assert len(server.calls) == initial + 1
    assert [r['text'].stringValue() for r in panel._rows[0]] == ['第一条', '第二条', '第三条']
    return [(t-start)*1000 for t in (*times[0], times[-1][1])]


def main(n):
    old = baseline()
    with gateway(reply) as server:
        panel = native_panel()
        for gaps in ((.025, .050, .050), (.105, .010, .010)):
            versions = [('poll', old, {}), ('notify', support_hud.Harness, {'stream': False}),
                        ('stream', support_hud.Harness, {})]
            stats = {name: [] for name, *_ in versions}
            for i in range(n+1):
                versions.append(versions.pop(0))
                for label, cls, options in versions:
                    with patch.object(g, '_extra_params', return_value=options):
                        result = once(cls, panel, server, gaps, settle=.015)
                    if i:
                        stats[label].append(result)
            for label, samples in stats.items():
                ready, first, final = zip(*samples)
                print(f'{gaps} {label:6s} n={n} dispatch={statistics.median(ready):.2f}ms '
                      f'first={statistics.median(first):.2f}ms '
                      f'p95={statistics.quantiles(first, n=20, method="inclusive")[18]:.2f}ms '
                      f'final={statistics.median(final):.2f}ms')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs', type=int, default=21)
    count = parser.parse_args().runs
    if count < 2:
        parser.error('--runs must be at least 2')
    main(count)
