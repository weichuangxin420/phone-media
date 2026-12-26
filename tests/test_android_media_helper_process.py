"""Android 常驻 helper 宿主机真实子进程路径的离线测试（假 adb + 本地 HTTP，不连接手机）。"""
from __future__ import annotations

import base64
import io
import os
import platform
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import app


FAKE_ADB_SCRIPT = r'''#!/usr/bin/env python3
import base64
import http.server
import os
import sys
import threading
import time

args = sys.argv[1:]
mode = os.environ.get("PMD_FAKE_ADB_MODE", "")
log_path = os.environ.get("PMD_FAKE_ADB_LOG", "")
if log_path:
    with open(log_path, "a", encoding="utf-8") as log_file:
        log_file.write(" ".join(args) + "\n")
if "push" in args:
    if mode == "slow_push":
        time.sleep(5)
    sys.exit(0)
if "shell" in args:
    if "getprop" in args:
        sys.stdout.write(os.environ.get("PMD_FAKE_SDK", "34") + "\n")
        sys.exit(0)
    if mode == "slow_ready":
        sys.stdin.readline()
        time.sleep(5)
        sys.exit(0)
    token = sys.stdin.readline().strip()
    jpeg = base64.b64decode(os.environ.get("PMD_FAKE_JPEG_B64", ""))

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *a):
            pass

        def do_GET(self):
            if self.headers.get("X-Pmd-Token") != token:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            path = self.path.split("?", 1)[0]
            if path == "/device":
                body = b"marketname=FakePhone\nrelease=17\n"
            elif path == "/ping":
                body = b"ok"
            elif path == "/list":
                body = (
                    b"Row: 0 _id=1, _data=/sdcard/DCIM/Camera/a.jpg, "
                    b"_display_name=a.jpg, date_added=1797400000, date_modified=1797400001, "
                    b"_size=2048, media_type=1, mime_type=image/jpeg, width=100, height=80, duration=0\n"
                )
            elif path == "/revision":
                body = b"rev-test"
            elif path == "/thumbnail":
                body = jpeg
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    print(f"PMD_MEDIA_HELPER_READY pid={os.getpid()} port={port}", flush=True)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    while sys.stdin.read(1) != "":
        pass
    os._exit(0)
if "forward" in args:
    if "--remove" in args:
        sys.exit(0)
    ports = [item.split(":", 1)[1] for item in args if item.startswith("tcp:") and item != "tcp:0"]
    if not ports:
        sys.exit(1)
    sys.stdout.write(ports[-1] + "\n")
    sys.exit(0)
sys.exit(1)
'''


class _Provider:
    def __init__(self, adb_path: Path) -> None:
        self.adb_path = adb_path


@unittest.skipIf(sys.platform == "win32", "假 adb shell 脚本路径只在 POSIX 上可执行")
class AndroidMediaHelperProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name)
        self.adb = self.root / "adb"
        self.adb.write_text(FAKE_ADB_SCRIPT, encoding="utf-8")
        self.adb.chmod(0o755)
        buffer = io.BytesIO()
        Image.new("RGB", (100, 80), (210, 40, 40)).save(buffer, "JPEG", quality=85)
        self.jpeg = buffer.getvalue()
        env = {"PMD_FAKE_JPEG_B64": base64.b64encode(self.jpeg).decode("ascii")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("PMD_FAKE_ADB_MODE", None)
        self.addCleanup(lambda: os.environ.pop("PMD_FAKE_ADB_MODE", None))
        self.helpers: list[app._AndroidMediaHelper] = []

    def tearDown(self) -> None:
        for helper in self.helpers:
            helper.close()

    def _helper(self) -> app._AndroidMediaHelper:
        helper = app._AndroidMediaHelper(_Provider(self.adb))
        self.helpers.append(helper)
        return helper

    def test_real_launch_http_requests_and_close_cleanup(self) -> None:
        helper = self._helper()
        self.assertTrue(helper.ensure("SERIAL", 5.0))
        self.assertEqual(
            helper.device_info("SERIAL"),
            {"marketname": "FakePhone", "release": "17"},
        )
        self.assertEqual(helper.request("/ping", serial="SERIAL"), b"ok")
        listing = helper.request("/list?limit=100", serial="SERIAL")
        self.assertIsNotNone(listing)
        self.assertIn(b"Row: 0 _id=1", listing)
        self.assertEqual(
            helper.request("/revision", serial="SERIAL", timeout=2.0),
            b"rev-test",
        )
        self.assertEqual(
            helper.request("/thumbnail?kind=image&id=1", serial="SERIAL"),
            self.jpeg,
        )
        proc = helper._process
        self.assertIsNotNone(proc)
        helper.close()
        self.assertIsNone(helper._process)
        self.assertIsNotNone(proc.wait(timeout=2.0))

    def test_low_sdk_skips_push_and_helper_launch(self) -> None:
        log = self.root / "adb.log"
        with mock.patch.dict(
            os.environ,
            {"PMD_FAKE_SDK": "30", "PMD_FAKE_ADB_LOG": str(log)},
        ):
            helper = self._helper()
            self.assertFalse(helper.ensure("SERIAL", 5.0))
            self.assertFalse(helper.ensure("SERIAL", 5.0))
        self.assertEqual(helper._unsupported_serial, "SERIAL")
        self.assertIsNone(helper._process)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("shell getprop ro.build.version.sdk", lines[0])
        self.assertNotIn("push", lines[0])

    def test_launch_is_bounded_by_start_timeout(self) -> None:
        os.environ["PMD_FAKE_ADB_MODE"] = "slow_push"
        helper = self._helper()
        started = time.monotonic()
        self.assertFalse(helper.ensure("SERIAL", 0.4))
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertFalse(helper._starting)
        self.assertIsNone(helper._process)
        self.assertGreater(helper._retry_after, time.monotonic())

    def test_close_cancels_in_flight_launch_and_terminates_child(self) -> None:
        os.environ["PMD_FAKE_ADB_MODE"] = "slow_ready"
        helper = self._helper()
        result: list[bool] = []
        thread = threading.Thread(target=lambda: result.append(helper.ensure("SERIAL", 8.0)))
        thread.start()
        deadline = time.monotonic() + 5.0
        pending = None
        while time.monotonic() < deadline:
            with helper._cond:
                if helper._launch_proc is not None:
                    pending = helper._launch_proc
                    break
            if not thread.is_alive():
                break
            time.sleep(0.01)
        self.assertIsNotNone(pending, f"ensure returned early: result={result}")
        started = time.monotonic()
        helper.close()
        elapsed = time.monotonic() - started
        thread.join(2.0)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [False])
        self.assertLess(elapsed, 2.5)
        self.assertFalse(helper._starting)
        self.assertIsNotNone(pending.wait(timeout=2.0))

    def test_shell_v2_push_used_for_helper_launch_and_handles_cancel_or_error(self) -> None:
        log = self.root / "adb-v2.log"
        with (
            mock.patch.dict(os.environ, {"PMD_FAKE_ADB_LOG": str(log)}),
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch("app.adb_shell_v2.push_file", return_value=1024) as push_mock,
        ):
            helper = self._helper()
            self.assertTrue(helper.ensure("SERIAL", 5.0))
            helper.close()
        push_mock.assert_called_once()
        kwargs = push_mock.call_args.kwargs
        self.assertEqual(kwargs["serial"], "SERIAL")
        self.assertEqual(kwargs["remote_path"], app._ANDROID_HELPER_REMOTE_JAR)
        self.assertEqual(kwargs["mode"], 0o644)
        self.assertTrue(kwargs["atomic"])
        self.assertTrue(kwargs["verify_size"])
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertFalse(any("push" in line for line in lines))

        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch(
                "app.adb_shell_v2.push_file",
                side_effect=app.adb_shell_v2.AdbTransportError("boom"),
            ),
        ):
            helper2 = self._helper()
            self.assertFalse(helper2.ensure("SERIAL", 5.0))
            self.assertIsNone(helper2._process)

        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch(
                "app.adb_shell_v2.push_file",
                side_effect=app.adb_shell_v2.AdbOperationCancelled("cancelled"),
            ),
        ):
            helper3 = self._helper()
            self.assertFalse(helper3.ensure("SERIAL", 5.0))
            self.assertEqual(helper3._failure_count, 0)


if __name__ == "__main__":
    unittest.main()
