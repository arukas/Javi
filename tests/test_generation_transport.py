"""Exercise both response protocols over a local socket, with no real configuration."""
import itertools
import json
import sys
import threading
import unittest
import urllib.error
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
import userconfig
with patch.object(userconfig, '_startup_sources', []):
    import generate as g
    import styles


@contextmanager
def gateway(respond):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['content-length'])))
            self.server.calls.append((self.client_address, body))
            status, mime, chunks = respond(body)
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(sum(map(len, chunks))))
            self.end_headers()
            for i, chunk in enumerate(chunks):
                self.server.before_chunk(i)
                self.wfile.write(chunk)
                self.wfile.flush()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        server.calls = []
        server.before_chunk = lambda i: None
        worker = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        worker.start()
        creds = (f'http://127.0.0.1:{server.server_port}', 'fixture', 'demo', 'test', 'openai')
        try:
            with patch.object(g, 'load_credentials', return_value=creds), \
                 patch.object(userconfig, 'get', return_value=''), patch.object(styles, 'PER_TONE', 3):
                yield server
        finally:
            g.reset_runtime_caches()
            server.shutdown()
            worker.join(2)


def event(**delta):
    data = {'choices': [{'index': 0, 'delta': delta}, {'index': 1, 'delta': {'content': '其他选择'}}]}
    return b'data: ' + json.dumps(data, ensure_ascii=False).encode() + b'\n\n'


def reply(body):
    if body.get('stream'):
        return 200, 'text/event-stream', [event(content='第一条\n'), event(content='第二条\n'),
                                           event(content='第三条') + b'data: [DONE]\n\n']
    data = {'choices': [{'message': {'content': '第一条\n第二条\n第三条'}}]}
    return 200, 'application/json', [json.dumps(data).encode()]


class Transport(unittest.TestCase):
    def test_stream_and_json_agree_and_share_connection(self):
        with gateway(reply) as server:
            gen = g.Generator()
            tone = next(iter(styles.PRESETS))
            for flag in (None, False, True):
                rows = []
                with patch.object(g, '_extra_params', return_value={} if flag is None else {'stream': flag}):
                    values, error = gen._one_tone('当前', '', tone, on_line=rows.append)
                self.assertEqual((values, error, rows), (['第一条', '第二条', '第三条'], '', values))
            self.assertEqual([body.get('stream') for _, body in server.calls], [True, False, True])
            self.assertEqual(len({peer for peer, _ in server.calls}), 1)

    def test_rejected_optional_stream_falls_back_only_on_explicit_rejection(self):
        for status, response, fallback in [(400, b'unsupported stream', True), (422, b'stream', True),
                                           (400, b'invalid model', False), (401, b'stream', False),
                                           (400, b'upstream model missing', False),
                                           (422, b'streaming not supported', True),
                                           (302, b'redirect', False), (500, b'stream', False)]:
            def handle(body):
                return (status, 'application/json', [response]) if body.get('stream') else reply(body)
            with self.subTest(status=status), gateway(handle) as server:
                gen = g.Generator()
                if fallback:
                    self.assertEqual(gen._call('消息', Mock()), '第一条\n第二条\n第三条')
                else:
                    with self.assertRaises(urllib.error.HTTPError) as exc:
                        gen._call('消息', Mock())
                    self.assertEqual(exc.exception.code, status)
                self.assertEqual(len(server.calls), 2 if fallback else 1)

    def test_stream_hides_reasoning_and_never_replays_a_callback_failure(self):
        chunks = [b': keepalive\n\ndata: broken\n\n', event(reasoning='隐私'), b'data: [DONE]\n\n']
        with gateway(lambda _: (200, 'text/event-stream', chunks)) as server:
            gen = g.Generator()
            callback = Mock(side_effect=OSError('stop'))
            with self.assertRaises(g.ThinkingOnlyError) as error:
                gen._call('消息', callback)
            self.assertNotIn('隐私', str(error.exception))
            callback.assert_not_called()
            chunks.insert(-1, event(content='答复'))
            with self.assertRaises(OSError):
                gen._call('消息', callback)
            callback.assert_called_once_with('答复')
            self.assertEqual(len(server.calls), 2)

    def test_anthropic_text_and_thinking_do_not_mix_or_switch_to_sse(self):
        parts = [{'thinking': '隐藏内容', 'type': 'thinking'}]
        with gateway(lambda _: (200, 'application/json', [json.dumps({'content': parts}).encode()])) as server:
            gen = g.Generator(api='anthropic', model='chosen')
            early = Mock()
            with self.assertRaises(g.ThinkingOnlyError):
                gen._call('消息', early)
            parts.extend([{'text': '甲'}, {'text': '乙'}])
            self.assertEqual(gen._call('消息', early), '甲乙')
            early.assert_not_called()
            for _, body in server.calls:
                self.assertNotIn('stream', body)
                self.assertEqual(body['model'], 'chosen')

    def test_reused_connections_adopt_the_callers_timeout(self):
        pool = g._KeepAlivePool()
        connection = Mock(timeout=30)
        for seconds in (.2, 6, 30):
            pool._checkin(('https', 'fixture.invalid', 443), connection)
            _, reused = pool._checkout('https', 'fixture.invalid', 443, seconds)
            self.assertIs(connection, reused)
            self.assertEqual(reused.timeout, seconds)
            reused.sock.settimeout.assert_called_with(seconds)

    def test_budget_is_one_positive_integer_and_input_is_immutable(self):
        values = (None, 0, True, -1, 2.5, '5', 613)
        for maximum, completion, low in itertools.product(values, values, (True, False)):
            extra = {'max_tokens': maximum, 'max_completion_tokens': completion,
                     'reasoning': {'enabled': True, 'effort': 'low' if low else 'high'}}
            original = json.dumps(extra)
            body = g.build_request_body('demo', [], extra)
            self.assertEqual(json.dumps(extra), original)
            expected = 613 if maximum == 613 or completion == 613 else (4096 if low else 8192)
            field = 'max_completion_tokens' if completion == 613 else 'max_tokens'
            self.assertEqual({k: body[k] for k in values_for_budget if k in body}, {field: expected})
        for switch in ({'enable_thinking': False}, {'thinking': {'type': 'disabled'}},
                       {'reasoning': {'enabled': False}}, {'reasoning_effort': 'OFF'}):
            opts = {'thinking': True, 'reasoning_effort': 'low', **switch}
            self.assertTrue(g.is_thinking_disabled(opts))
            self.assertFalse(g.is_thinking_enabled(opts))
            self.assertEqual(g.request_max_tokens(opts, 'deepseek-flash'), 300)

    def test_transport_retries_network_failure_once_and_closes_the_failed_connections(self):
        pool = g._KeepAlivePool()
        with patch.object(g.http.client, 'HTTPSConnection') as connect:
            first, second = Mock(), Mock()
            first.request.side_effect = ConnectionResetError()
            second.getresponse.side_effect = TimeoutError()
            connect.side_effect = [first, second]
            with self.assertRaises(TimeoutError):
                pool.post_json('https://local.invalid/v1', {}, {}, .1)
            self.assertEqual(connect.call_count, 2)
            for conn in (first, second):
                conn.close.assert_called_once()
        with self.assertRaises(ValueError):
            pool.post_json('file:///no-host', {}, {}, .1)

    def test_runtime_bases_cannot_hide_credentials_or_move_the_action_into_a_query(self):
        import settings_config as config
        invalid = ['https://chat.invalid/v1' + tail for tail in ('?flag=1', '#item', '?', '#', '/a b')]
        invalid += ['https://user@chat.invalid', 'https://@chat.invalid', 'https://[::1',
                    'file:///local', 'https://chat.invalid:65536', 'https://chat.invalid:0']
        for base in invalid:
            for build in (config.validate_endpoint, g.jev_request_url,
                          lambda b: g._endpoint(b, 'openai'), lambda b: g._endpoint(b, 'anthropic')):
                with self.subTest(base=base), self.assertRaises(ValueError):
                    build(base)
            self.assertEqual(g.endpoint_origin(base), '地址无效')
        self.assertEqual(g.endpoint_origin('https://[::1]:443/private'), 'https://[::1]:443')

    def test_check_never_echoes_credentials_or_raw_extra_params(self):
        creds = ('https://fixture.invalid', 'PRIVATE_example_MARK', 'demo', 'test', 'openai')
        with patch.object(g, 'load_credentials', return_value=creds), \
             patch.object(g, '_extra_params', return_value={'metadata': 'sensitive'}):
            output = g.credential_status()
        for part in ('PRIVAT', 'MARK', 'sensitive'):
            self.assertNotIn(part, output)


values_for_budget = ('max_tokens', 'max_completion_tokens')
