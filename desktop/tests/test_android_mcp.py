"""MCP 底层离线回归；控制报文走真实 socketpair，不连接或操作真实手机。"""
from __future__ import annotations

import io
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import android_mcp  # noqa: E402
from android_control import AndroidControlChannel, AndroidSocketController  # noqa: E402
from android_mcp import (  # noqa: E402
    AndroidMcpBridge, AndroidMcpError, CAPTURE_TTL_SECONDS, IOSMcpSession,
    display_rotation, png_dimensions, read_adb_bounded,
    _read_pipe_bounded_windows, strip_png_prefix,
)

GRANT = "g" * 43
OPERATION = "o" * 24
KEY = "android:unit-test-only"
DISPLAY = b"DisplayViewport{type=INTERNAL, valid=true, displayId=0, orientation=0, logicalFrame=[0,0,120,267]}"


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    with Image.new("RGB", (120, 267), "white") as image:
        image.save(buffer, "PNG")
    return buffer.getvalue()


class SessionFixture:
    def __init__(self):
        self.geometry = (1200, 2664, 0)
        stream, self.peer = socket.socketpair()
        self.peer.settimeout(1)
        self.channel = AndroidControlChannel(stream, lambda: self.geometry[:2])

    def control_channel(self):
        return self.channel

    def create_input_controller(self):
        return AndroidSocketController(self.channel)

    def mcp_geometry(self):
        return self.geometry

    def mcp_capture_commands(self):
        return ["screenshot-fixture"], ["display-fixture"]

    def close(self):
        self.channel.close()
        self.peer.close()


class IOSMcpTests(unittest.TestCase):
    key = "iphone:unit-test-only"

    def setUp(self):
        self.png = png_bytes()
        self.controller = SimpleNamespace(mcp_screenshot=Mock(return_value=self.png), mcp_touch=Mock(), close=Mock())
        self.bridge = AndroidMcpBridge(Mock(side_effect=AssertionError("no Android or shell route")), lambda: self.key,
                                      platform="darwin", ios_session_for=self.session_for)
        self.bridge.configure(GRANT)
        self.addCleanup(self.bridge.configure, None)

    def session_for(self, session_id, key):
        self.assertEqual((session_id, key), ("session", self.key))
        return IOSMcpSession(self.controller, 120, 267, 1)

    def capture(self):
        return self.bridge.capture(GRANT, "session", self.key, OPERATION)

    def test_requires_local_control_toggle_and_rejects_a_late_allow(self):
        self.bridge.set_ios_policy("session", self.key, False, 2)
        self.bridge.set_ios_policy("session", self.key, True, 1)
        with self.assertRaisesRegex(AndroidMcpError, "ios_control_required"):
            self.capture()
        self.controller.mcp_screenshot.assert_not_called()
        self.bridge.set_ios_policy("session", self.key, True, 3)
        data, meta = self.capture()
        self.assertEqual(data, self.png)
        self.assertEqual((meta["width"], meta["height"], meta["rotation"]), (120, 267, 0))

    def test_ios_uses_own_lease_does_not_close_shared_usb_and_consumes_capture(self):
        self.bridge.set_ios_policy("session", self.key, True, 1)
        _, frame = self.capture()
        event = {"captureId": frame["captureId"], "action": "tap", "x": 119, "y": 266}
        self.assertTrue(self.bridge.interact(GRANT, OPERATION, event)["completed"])
        sent = [call.args for call in self.controller.mcp_touch.call_args_list]
        self.assertEqual([event for _, event in sent], [
            {"type": "touch", "action": "down", "x": 1, "y": 1},
            {"type": "touch", "action": "up", "x": 1, "y": 1},
        ])
        self.assertEqual(sent[0][0], sent[1][0])
        self.controller.close.assert_not_called()
        with self.assertRaisesRegex(AndroidMcpError, "stale_capture"):
            self.bridge.interact(GRANT, OPERATION, event)

    def test_ios_usb_controller_replacement_invalidates_capture(self):
        self.bridge.set_ios_policy("session", self.key, True, 1)
        _, frame = self.capture()
        self.controller = SimpleNamespace(mcp_screenshot=Mock(), mcp_touch=Mock())
        with self.assertRaisesRegex(AndroidMcpError, "stale_capture"):
            self.bridge.interact(GRANT, OPERATION, {"captureId": frame["captureId"], "action": "tap", "x": 2, "y": 3})
        self.controller.mcp_touch.assert_not_called()


class AndroidMcpTests(unittest.TestCase):
    def setUp(self):
        self.session = SessionFixture()
        self.active_key = KEY
        self.png = png_bytes()
        self.rotation = DISPLAY
        self.calls = []

        def reader(command, cancel, limit):
            self.calls.append((command, limit))
            if cancel.is_set():
                raise AndroidMcpError("cancelled")
            return self.png if command[0] == "screenshot-fixture" else self.rotation

        self.bridge = AndroidMcpBridge(self.session_for, lambda: self.active_key, platform="darwin", reader=reader)
        self.bridge.configure(GRANT)

    def tearDown(self):
        self.bridge.configure(None)
        self.session.close()

    def session_for(self, session_id, key):
        if session_id != "session" or key != KEY:
            raise RuntimeError("stale")
        return self.session

    def capture(self):
        return self.bridge.capture(GRANT, "session", KEY, OPERATION)[1]

    def tap(self, capture, **patch):
        return {"captureId": capture["captureId"], "action": "tap", "x": 119, "y": 266, **patch}

    def assert_code(self, expected, operation):
        with self.assertRaises(AndroidMcpError) as failure:
            operation()
        self.assertEqual(failure.exception.code, expected)

    def read_packets(self):
        self.session.peer.settimeout(0.03)
        data = bytearray()
        while True:
            try:
                data.extend(self.session.peer.recv(4096))
            except socket.timeout:
                break
        self.assertEqual(len(data) % 32, 0)
        return [bytes(data[i:i + 32]) for i in range(0, len(data), 32)]

    def test_default_closed_and_platform_gate(self):
        bridge = AndroidMcpBridge(self.session_for, lambda: KEY, platform="darwin")
        self.assert_code("disabled", lambda: bridge.capture(GRANT, "session", KEY, OPERATION))
        # Windows 与 macOS 一样允许开启 MCP；Linux 仍未支持。
        windows = AndroidMcpBridge(self.session_for, lambda: KEY, platform="win32")
        windows.configure(GRANT)
        windows.configure(None)
        linux = AndroidMcpBridge(self.session_for, lambda: KEY, platform="linux")
        self.assert_code("unsupported", lambda: linux.configure(GRANT))

    def test_permission_token_is_exact_and_old_grant_revoked(self):
        self.assert_code("disabled", lambda: self.bridge.capture("x" * 43, "session", KEY, OPERATION))
        self.bridge.configure("n" * 43)
        self.assert_code("disabled", self.capture)

    def test_capture_original_png_and_metadata_only_cache(self):
        data, meta = self.bridge.capture(GRANT, "session", KEY, OPERATION)
        self.assertEqual(data, self.png)
        self.assertEqual((meta["width"], meta["height"], meta["rotation"]), (120, 267, 0))
        self.assertEqual(meta["expiresInMs"], 60000)
        self.assertNotIn("device", meta)
        self.assertNotIn("path", meta)
        self.assertNotIn("data", self.bridge._capture)
        self.assertEqual(len(self.calls), 3)

    def test_capture_strips_screencap_multi_display_warning_prefix(self):
        warning = b"[Warning] Multiple displays were found, but no display id was specified!\n"
        self.png = warning + png_bytes()
        data, meta = self.bridge.capture(GRANT, "session", KEY, OPERATION)
        self.assertEqual(data, png_bytes())
        self.assertEqual((meta["width"], meta["height"]), (120, 267))

    def test_tap_real_packet_coordinates_and_completed_receipt(self):
        frame = self.capture()
        result = self.bridge.interact(GRANT, OPERATION, self.tap(frame))
        packets = self.read_packets()
        self.assertEqual([packet[1] for packet in packets], [0, 1])
        self.assertEqual(int.from_bytes(packets[0][10:14], "big"), 1199)
        self.assertEqual(int.from_bytes(packets[0][14:18], "big"), 2663)
        self.assertTrue(result["completed"])
        self.assertFalse(self.session.channel.has_active_touch)

    def test_one_capture_only_one_action_no_duplicate_click(self):
        frame = self.capture()
        self.bridge.interact(GRANT, OPERATION, self.tap(frame))
        self.assert_code("stale_capture", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))
        self.assertEqual([packet[1] for packet in self.read_packets()], [0, 1])

    def test_new_capture_invalidates_previous_capture(self):
        previous = self.capture()
        self.capture()
        self.assert_code("stale_capture", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(previous)))

    def test_expired_capture_fails_before_sending(self):
        frame = self.capture()
        self.bridge._capture["expires"] = time.monotonic() - CAPTURE_TTL_SECONDS
        self.assert_code("stale_capture", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))
        self.assertFalse(self.session.channel.has_active_touch)

    def test_invalid_coordinates_duration_and_extra_fields_do_not_send(self):
        frame = self.capture()
        for patch in ({"x": 120}, {"y": 267}, {"x": True}, {"x": 1.5}, {"durationMs": 2001},
                      {"action": "text"}, {"endX": 0}, {"shell": "no"}, {"action": "swipe"}):
            with self.subTest(patch=patch):
                self.assert_code("invalid_request", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame, **patch)))
        self.assertEqual(self.bridge._capture["captureId"], frame["captureId"])

    def test_swipe_uses_down_move_up_and_waits_for_duration(self):
        frame = self.capture()
        started = time.monotonic()
        self.bridge.interact(GRANT, OPERATION, self.tap(frame, action="swipe", x=0, y=0, endX=119, endY=266, durationMs=100))
        self.assertGreaterEqual(time.monotonic() - started, 0.09)
        actions = [packet[1] for packet in self.read_packets()]
        self.assertEqual((actions[0], actions[-1]), (0, 1))
        self.assertGreaterEqual(actions.count(2), 5)

    def test_geometry_epoch_catches_rotate_and_back(self):
        frame = self.capture()
        self.session.geometry = (1200, 2664, 2)
        self.assert_code("stale_capture", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))

    def test_180_degree_rotation_invalidates_same_dimensions(self):
        frame = self.capture()
        self.rotation = DISPLAY.replace(b"orientation=0", b"orientation=2")
        self.assert_code("stale_capture", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))

    def test_rotation_during_capture_does_not_return_frame(self):
        count = 0

        def reader(command, cancel, limit):
            nonlocal count
            if command[0] == "screenshot-fixture":
                return self.png
            count += 1
            return DISPLAY if count == 1 else DISPLAY.replace(b"orientation=0", b"orientation=1")

        self.bridge._reader = reader
        self.assert_code("stale_capture", self.capture)
        self.assertIsNone(self.bridge._capture)

    def test_device_switch_rejects_old_capture(self):
        frame = self.capture()
        self.active_key = "android:other-unit-only"
        self.assert_code("device_changed", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))

    def test_user_touch_is_not_stolen(self):
        frame = self.capture()
        user = object()
        self.session.channel.touch("down", .5, .5, user)
        self.assert_code("manual_control", lambda: self.bridge.interact(GRANT, OPERATION, self.tap(frame)))
        self.assertTrue(self.session.channel.has_active_touch)
        self.session.channel.touch("up", .5, .5, user)

    def test_disable_mid_swipe_releases_touch_without_late_move(self):
        self._interrupt_gesture(lambda: self.bridge.configure(None))

    def test_manual_takeover_mid_swipe_releases_only_ai_touch(self):
        self._interrupt_gesture(lambda: self.bridge.interrupt(manual=True))

    def test_cancel_current_operation_but_not_old_operation(self):
        self._interrupt_gesture(lambda: self.bridge.cancel(GRANT, OPERATION))

    def test_cancel_before_request_starts_does_not_send_touch(self):
        frame = self.capture()
        delayed_id = "d" * 24
        self.bridge.cancel(GRANT, delayed_id)
        self.assert_code("cancelled", lambda: self.bridge.interact(GRANT, delayed_id, self.tap(frame)))
        self.assertEqual(self.read_packets(), [])
        # 迟到请求的取消不会影响本次授权中的下一次正常操作。
        self.assertTrue(self.bridge.interact(GRANT, OPERATION, self.tap(frame))["completed"])

    def _interrupt_gesture(self, interrupt):
        frame = self.capture()
        failures = []

        def send():
            try:
                self.bridge.interact(GRANT, OPERATION, self.tap(frame, action="swipe", endX=0, endY=0, durationMs=1000))
            except AndroidMcpError as failure:
                failures.append(failure.code)

        thread = threading.Thread(target=send)
        thread.start()
        first = self.session.peer.recv(32)
        self.assertEqual(first[1], 0)
        self.bridge.cancel(GRANT, "x" * 24)  # 旧取消请求不能中止当前动作。
        self.assertTrue(self.session.channel.has_active_touch)
        interrupt()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures)
        self.assertFalse(self.session.channel.has_active_touch)
        actions = [packet[1] for packet in self.read_packets()]
        self.assertEqual(actions[-1], 1)
        self.assertIn(3, actions)  # 真正取消，不把中止变成 fling。
        self.assertIsNone(self.bridge._capture)

    def test_capture_single_flight_and_disable_cancels_inflight_capture(self):
        started = threading.Event()
        release = threading.Event()
        failures = []
        reader = self.bridge._reader

        def blocked(*args):
            started.set()
            release.wait(1)
            return reader(*args)

        self.bridge._reader = blocked

        def capture():
            try:
                self.capture()
            except AndroidMcpError as failure:
                failures.append(failure.code)

        thread = threading.Thread(target=capture)
        thread.start()
        self.assertTrue(started.wait(1))
        self.assert_code("busy", self.capture)
        self.bridge.configure(None)
        release.set()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertTrue(failures)
        self.assertIsNone(self.bridge._capture)


class BoundedCaptureTests(unittest.TestCase):
    def test_png_header_and_content_verified(self):
        self.assertEqual(png_dimensions(png_bytes()), (120, 267))
        for data in (b"", b"not png", png_bytes()[:-20]):
            with self.assertRaises(AndroidMcpError):
                png_dimensions(data)

    def test_rotation_parser_uses_default_display_and_refuses_guessing(self):
        self.assertEqual(display_rotation(DISPLAY), 0)
        self.assertEqual(display_rotation(b"SurfaceOrientation: 3"), 3)
        for data in (b"", b"SurfaceOrientation: 9", DISPLAY.replace(b"displayId=0", b"displayId=2")):
            with self.assertRaises(AndroidMcpError):
                display_rotation(data)

    def test_window_manager_default_display_and_rotation_transition(self):
        dump = b"Display: mDisplayId=2\n  mRotation=0\nDisplay: mDisplayId=0 (organized)\n  mRotation=2\n mCurrentRotation=ROTATION_180\n"
        self.assertEqual(display_rotation(dump), 2)
        with self.assertRaises(AndroidMcpError):
            display_rotation(dump.replace(b"mRotation=2", b"mRotation=1"))

    def test_vendor_display_headers_may_share_a_line_after_mirroring(self):
        dump = b"  Display: mDisplayId=416\n mRotation=0\n mInputMethodWindow=null  Display: mDisplayId=0 (organized)\n mRotation=1\n mCurrentRotation=ROTATION_90\n"
        self.assertEqual(display_rotation(dump), 1)

    @unittest.skipIf(sys.platform == "win32", "macOS 使用非阻塞 POSIX 管道")
    def test_subprocess_read_is_bounded_cancelled_and_timed_out(self):
        def command(script):
            return [sys.executable, "-c", script]

        self.assertEqual(read_adb_bounded(command("print('ok', end='')"), threading.Event(), 2), b"ok")
        with self.assertRaises(AndroidMcpError) as overflow:
            read_adb_bounded(command("print('x'*100)"), threading.Event(), 99)
        self.assertEqual(overflow.exception.code, "too_large")
        with self.assertRaises(AndroidMcpError) as timeout:
            read_adb_bounded(command("import time;time.sleep(2)"), threading.Event(), 99, timeout=.05)
        self.assertEqual(timeout.exception.code, "timeout")
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(AndroidMcpError) as cancellation:
            read_adb_bounded(command("print('no')"), cancelled, 99)
        self.assertEqual(cancellation.exception.code, "cancelled")

    def test_windows_pipe_reader_is_bounded_without_selectors(self):
        def command(script):
            return [sys.executable, "-c", script]

        def read(script, limit, *, timeout=2.0, cancel=None):
            process = subprocess.Popen(
                command(script), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            try:
                return _read_pipe_bounded_windows(
                    process, cancel or threading.Event(), limit, time.monotonic() + timeout,
                )
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=1)
                if process.stdout is not None:
                    process.stdout.close()

        # Windows selectors 不支持普通管道；这条路径不应访问 selectors。
        with patch.object(android_mcp.sys, "platform", "win32"),                 patch.object(android_mcp.selectors, "DefaultSelector",
                             side_effect=AssertionError("Windows reader must not use selectors")):
            self.assertEqual(
                read_adb_bounded(command("print('ok', end='')"), threading.Event(), 2), b"ok",
            )
            self.assertEqual(read("print('ok', end='')", 2), b"ok")
            self.assertFalse(any(t.name == "pmd-adb-read" and t.is_alive()
                                 for t in threading.enumerate()))
            with self.assertRaises(AndroidMcpError) as overflow:
                read("print('x' * 100)", 99)
            self.assertEqual(overflow.exception.code, "too_large")
            self.assertFalse(any(t.name == "pmd-adb-read" and t.is_alive()
                                 for t in threading.enumerate()))
            with self.assertRaises(AndroidMcpError) as timeout:
                read("import time; time.sleep(2)", 99, timeout=.05)
            self.assertEqual(timeout.exception.code, "timeout")
            cancelled = threading.Event()
            cancelled.set()
            with self.assertRaises(AndroidMcpError) as cancellation:
                read("import time; time.sleep(2)", 99, cancel=cancelled)
            self.assertEqual(cancellation.exception.code, "cancelled")
            self.assertFalse(any(t.name == "pmd-adb-read" and t.is_alive()
                                 for t in threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
