"""Android 常驻 helper 的宿主侧 HTTP 客户端离线测试（本地假服务，不连接手机）。"""
from __future__ import annotations

import http.server
import socket
import threading
import time
import unittest
from unittest import mock

import app


class _FakeStdin:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeProcess:
    def __init__(self) -> None:
        self.returncode = None
        self.stdin = _FakeStdin()
        self.stdout = None
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self) -> None:
        self.terminated = True
        self.returncode = -15

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9


class _FakeProvider:
    adb_path = None


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'FakeMediaHelper/1.0'

    def log_message(self, format, *args):  # noqa: A002 - 屏蔽测试日志
        pass

    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == '/slow':
            time.sleep(0.25)
            return self._respond(200, b'slow')
        if self.path == '/fail' or getattr(self.server, 'health_fail', False):
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            self.connection.close()
            return
        if self.path == '/missing':
            return self._respond(404, b'not found')
        if self.headers.get('X-Pmd-Token') != self.server.token:
            return self._respond(403, b'forbidden')
        if self.path == '/ping':
            return self._respond(200, b'ok')
        if self.path.startswith('/list'):
            return self._respond(200, b'Row: 0')
        if self.path == '/revision':
            return self._respond(200, b'r1')
        if self.path.startswith('/thumbnail'):
            return self._respond(200, b'\xff\xd8\xff\xd9')
        return self._respond(404, b'not found')

    def _respond(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AndroidMediaHelperClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.servers: list[http.server.ThreadingHTTPServer] = []
        self.helpers: list[app._AndroidMediaHelper] = []

    def tearDown(self) -> None:
        for helper in self.helpers:
            helper.close()
        for server in self.servers:
            server.shutdown()
            server.server_close()

    def _server(self, token: str = 'secret-token') -> http.server.ThreadingHTTPServer:
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
        server.token = token
        server.paths = []
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={'poll_interval': 0.05},
            daemon=True,
        )
        thread.start()
        self.servers.append(server)
        return server

    def _helper(self, server, token: str = 'secret-token') -> app._AndroidMediaHelper:
        helper = app._AndroidMediaHelper(_FakeProvider())
        self.helpers.append(helper)
        launch_calls = []

        def launch(serial: str, *args, **kwargs):
            launch_calls.append(serial)
            proc = _FakeProcess()
            server.launch_procs = getattr(server, 'launch_procs', []) + [proc]
            return proc, server.server_address[1], token, {'marketname': 'Fake', 'release': '17'}

        helper._launch = launch  # type: ignore[method-assign]
        return helper

    def test_request_reuses_persistent_connection_and_sends_token(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertEqual(helper.ensure('SERIAL', 1.0), True)
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')
        self.assertEqual(helper.request('/list?limit=100', serial='SERIAL'), b'Row: 0')
        self.assertEqual(helper.request('/thumbnail?kind=image&id=1', serial='SERIAL'), b'\xff\xd8\xff\xd9')
        self.assertEqual(helper.device_info('SERIAL'), {'marketname': 'Fake', 'release': '17'})
        self.assertEqual(server.paths, ['/ping', '/list?limit=100', '/thumbnail?kind=image&id=1'])
        self.assertEqual(len(server.launch_procs), 1)
        self.assertEqual(server.launch_procs[0].returncode, None)

    def test_http_error_falls_back_without_restarting_helper(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertTrue(helper.ensure('SERIAL', 1.0))
        self.assertIsNone(helper.request('/missing', serial='SERIAL'))
        self.assertIsNone(helper.request('/missing', serial='SERIAL'))
        self.assertEqual(len(server.launch_procs), 1)
        self.assertIsNone(server.launch_procs[0].returncode)
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')

    def test_transport_failure_keeps_helper_when_ping_is_healthy(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertTrue(helper.ensure('SERIAL', 1.0))
        old_proc = server.launch_procs[0]
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')
        self.assertIsNone(helper.request('/fail', serial='SERIAL'))
        # 单个请求断开但 /ping 仍正常：不能杀掉健康 helper，下一次请求继续沿用。
        self.assertIsNone(old_proc.returncode)
        self.assertFalse(old_proc.stdin.closed)
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')
        self.assertEqual(len(server.launch_procs), 1)
        self.assertIsNone(server.launch_procs[0].returncode)

    def test_transport_failure_with_unhealthy_ping_restarts_helper(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertTrue(helper.ensure('SERIAL', 1.0))
        old_proc = server.launch_procs[0]
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')
        server.health_fail = True
        try:
            self.assertIsNone(helper.request('/fail', serial='SERIAL'))
        finally:
            server.health_fail = False
        self.assertEqual(old_proc.returncode, 0)
        self.assertTrue(old_proc.stdin.closed)
        self.assertGreater(helper._retry_after, time.monotonic())
        # 失效后进入退避，不会在崩溃循环中立刻重新 push/启动。
        self.assertIsNone(helper.request('/ping', serial='SERIAL'))
        self.assertEqual(len(server.launch_procs), 1)
        helper._retry_after = 0.0
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')
        self.assertEqual(len(server.launch_procs), 2)
        self.assertIsNone(server.launch_procs[1].returncode)

    def test_timeout_does_not_replay_full_timeout_and_cools_down(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertTrue(helper.ensure('SERIAL', 1.0))
        started = time.monotonic()
        self.assertIsNone(helper.request('/slow', serial='SERIAL', timeout=0.05))
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(server.paths.count('/slow'), 1)
        self.assertEqual(server.paths.count('/ping'), 1)
        self.assertGreater(helper._retry_after, time.monotonic())
        paths_before = list(server.paths)
        self.assertIsNone(helper.request('/ping', serial='SERIAL'))
        self.assertEqual(server.paths, paths_before)

    def test_failed_start_uses_backoff_and_recovers(self) -> None:
        helper = app._AndroidMediaHelper(_FakeProvider())
        self.helpers.append(helper)
        calls = []

        def fail(serial: str, *args, **kwargs):
            calls.append(serial)
            raise RuntimeError('start failed')

        helper._launch = fail  # type: ignore[method-assign]
        self.assertFalse(helper.ensure('SERIAL', 1.0))
        self.assertEqual(len(calls), 1)
        self.assertFalse(helper.ensure('SERIAL', 1.0))
        self.assertEqual(len(calls), 1)
        server = self._server()
        launch_procs = []

        def succeed(serial: str, *args, **kwargs):
            calls.append(serial)
            proc = _FakeProcess()
            launch_procs.append(proc)
            return proc, server.server_address[1], 'secret-token', {}

        helper._launch = succeed  # type: ignore[method-assign]
        helper._retry_after = 0.0
        self.assertTrue(helper.ensure('SERIAL', 1.0))
        self.assertEqual(len(calls), 2)
        self.assertEqual(helper.request('/ping', serial='SERIAL'), b'ok')

    def test_serial_change_restarts_helper(self) -> None:
        server = self._server()
        helper = self._helper(server)
        self.assertTrue(helper.ensure('A', 1.0))
        self.assertEqual(helper.request('/ping', serial='A'), b'ok')
        old_proc = server.launch_procs[0]
        self.assertEqual(helper.request('/ping', serial='B'), b'ok')
        self.assertEqual(len(server.launch_procs), 2)
        self.assertEqual(old_proc.returncode, 0)
        self.assertTrue(old_proc.stdin.closed)

    def test_close_cancels_in_flight_launch_and_clears_starting(self) -> None:
        helper = app._AndroidMediaHelper(_FakeProvider())
        self.helpers.append(helper)
        entered = threading.Event()
        cancelled = []

        def slow_launch(serial: str, deadline: float, cancel_event: threading.Event):
            entered.set()
            cancelled.append(cancel_event.wait(2.0))
            raise app._AndroidHelperStartCancelled()

        helper._launch = slow_launch  # type: ignore[method-assign]
        result: list[bool] = []
        thread = threading.Thread(target=lambda: result.append(helper.ensure('SERIAL', 5.0)))
        thread.start()
        self.assertTrue(entered.wait(1.0))
        started = __import__('time').monotonic()
        helper.close()
        elapsed = __import__('time').monotonic() - started
        thread.join(1.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [False])
        self.assertEqual(cancelled, [True])
        self.assertLess(elapsed, 1.5)
        self.assertFalse(helper._starting)


if __name__ == '__main__':
    unittest.main()
