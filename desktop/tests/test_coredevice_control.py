"""Offline boundary/lifecycle tests; never connect to a phone."""
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest import mock
import uuid

PYTHON = Path(__file__).resolve().parents[1] / "python"
sys.path.insert(0, str(PYTHON))
import coredevice_control as bridge
from mirror_control import MirrorControlError

spec = importlib.util.spec_from_file_location("coredevice_policy_test", PYTHON.parent / "coredevice_helper/policy.py")
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class PolicyTests(unittest.TestCase):
    def test_unicode_is_exact_and_bounded_in_utf8_bytes(self):
        value = "中文🙂 $&\n" * 100
        self.assertEqual(policy.text_value(value), value)
        self.assertEqual(policy.text_value("x" * 65536), "x" * 65536)
        for value in ["中" * 22000, "\0", "\ud800", None]:
            with self.subTest(value=type(value).__name__), self.assertRaises(ValueError):
                policy.text_value(value)

    def test_no_synthetic_or_ambiguous_display(self):
        for reply in [{}, {"displays": [{"displayId": 1}, {"displayId": 2}]},
                      {"displays": [{"displayId": True}]},
                      {"displays": [{"displayId": 1, "active": True}, {"displayId": 2, "active": True}]}]:
            with self.assertRaisesRegex(ValueError, "ambiguous_display"):
                policy.choose_display(reply)
        selected = {"displayId": 2, "active": True}
        self.assertIs(policy.choose_display({"displays": [{"displayId": 1}, selected]}), selected)

    def test_touchscreen_must_be_enumerated(self):
        display = {"displayId": 1}
        with self.assertRaises(ValueError):
            policy.touchscreen_id({"connectedServices": []}, display)
        with self.assertRaises(ValueError):
            policy.touchscreen_id({"connectedServices": [{"_ServiceID": 257}]}, display)
        self.assertEqual(policy.touchscreen_id({"connectedServices": [{"_ServiceID": 257, "PrimaryUsagePage": 13, "PrimaryUsage": 4}]}, display), 257)
        self.assertEqual(policy.touchscreen_id({"connectedServices": [{"_ServiceID": 258, "displayUUID": "inside"}]}, {"uniqueId": "inside"}), 258)

    def test_pasteboard_metadata_gate_rejects_image_rich_primary_and_oversize(self):
        def snap(types, size=10):
            return {"pasteboard": {"items": [{"types": types, "data": {types[0]: {"size": size}}}]}}
        self.assertTrue(policy.pure_text_primary(snap(["public.utf8-plain-text", "public.rtf"])))
        for value in [snap(["public.png"]), snap(["public.rtf", "public.utf8-plain-text"]),
                      snap(["public.utf8-plain-text"], 65537), {"pasteboard": {"items": []}}]:
            self.assertFalse(policy.pure_text_primary(value))

    def test_only_explicit_owned_numeric_tokens_can_be_stopped(self):
        own, other = uuid.uuid4(), uuid.uuid4()
        def session(sid, **extra):
            return {"connection": {"options": {"avcMediaStreamOptionClientSessionID": {"uuid": sid}}}, **extra}
        status = {"sessions": [session(own, identifier=17), session(other, identifier=99),
                               session(own, id=True), session(own, token=2**40)]}
        self.assertEqual(policy.owned_stream_tokens(status, own), [17])
        self.assertEqual(policy.owned_stream_tokens({"sessions": [session(own)]}, own), [])


class BridgeTests(unittest.TestCase):
    def controller(self):
        c = object.__new__(bridge.IOSCoreDeviceController)
        c._lock, c._write_lock = threading.RLock(), threading.Lock()
        c._pending, c._next_id, c._closed, c._landscape = {}, 0, False, False
        c._state = {"ready": True, "phase": "connected", "nativeScroll": False}
        c._seen = threading.Event()
        c._reader = mock.Mock()
        c._process = mock.Mock()
        c._process.poll.return_value = None
        return c

    def test_audio_preference_is_forwarded_to_worker(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled), \
                 mock.patch.object(bridge, "control_paths", return_value=(Path("/h"), Path("/r"))), \
                 mock.patch.object(bridge.IOSCoreDeviceController, "_read", return_value=None), \
                 mock.patch.object(bridge.subprocess, "Popen") as popen:
                bridge.IOSCoreDeviceController(
                    "00008130001a2b3c4d5e6f70", video_port=4567, video_token="a" * 32,
                    audio=enabled, wait_for_initial_state=False,
                )
                args = popen.call_args.args[0]
                self.assertEqual("--audio" in args, enabled)
                self.assertIn("--video", args)

    def test_no_aux_flag_forwarded_and_rejects_video_mode(self):
        with mock.patch.object(bridge, "control_paths", return_value=(Path("/h"), Path("/r"))), \
             mock.patch.object(bridge.IOSCoreDeviceController, "_read", return_value=None), \
             mock.patch.object(bridge.subprocess, "Popen") as popen:
            bridge.IOSCoreDeviceController("00008130001a2b3c4d5e6f70", no_aux=True, wait_for_initial_state=False)
            self.assertIn("--no-aux", popen.call_args.args[0])
            popen.reset_mock()
            bridge.IOSCoreDeviceController("00008130001a2b3c4d5e6f70", wait_for_initial_state=False)
            self.assertNotIn("--no-aux", popen.call_args.args[0])
        with self.assertRaisesRegex(ValueError, "no_aux"):
            bridge.IOSCoreDeviceController("00008130001a2b3c4d5e6f70", no_aux=True, video_port=1234, video_token="a" * 32)

    def test_child_codes_are_mapped_not_echoed(self):
        c = self.controller()
        c._consume({"event": "state", "phase": "error", "code": "private-device-id-secret"})
        self.assertNotIn("secret", c.status()["message"])
        c._consume({"event": "state", "phase": "error", "code": "services_unavailable"})
        self.assertTrue(c.status()["needsPreparation"])
        self.assertNotIn("先开启开发者模式", c.status()["message"])
        self.assertFalse(c.status()["ready"])

    def test_missing_developer_image_has_distinct_message_and_needs_preparation(self):
        self.assertIn("developer_image_required", bridge.PREPARATION_CODES)
        for platform, label in (("darwin", "准备并连接控制"), ("win32", "准备 USB 投屏与控制")):
            with self.subTest(platform=platform):
                message = bridge.error_message_for_code("developer_image_required", platform_name=platform)
                self.assertIn("已开启开发者模式", message)
                self.assertIn("还没有准备好开发者镜像", message)
                self.assertIn(label, message)
                self.assertNotIn("先开启开发者模式", message)
                c = self.controller()
                with mock.patch.object(bridge.sys, "platform", platform):
                    c._consume({"event": "state", "phase": "error", "code": "developer_image_required"})
                    self.assertTrue(c.status()["needsPreparation"])
                    self.assertIn("还没有准备好开发者镜像", c.status()["message"])
                    self.assertNotIn("先开启开发者模式", c.status()["message"])

    def test_windows_setup_errors_do_not_request_a_developer_image(self):
        for code, hint in (
            ("ConnectionFailedToUsbmuxdError", "Apple 移动设备服务"),
            ("usb_device_not_found", "所选 iPhone"),
            ("not_paired", "信任此电脑"),
            ("developer_mode_required", "开发者模式"),
        ):
            with self.subTest(code=code), mock.patch.object(bridge.sys, "platform", "win32"):
                c = self.controller()
                c._consume({"event": "state", "phase": "error", "code": code})
                self.assertIn(hint, c.status()["message"])
                self.assertFalse(c.status()["needsPreparation"])
                self.assertNotIn("准备 USB", c.status()["message"])
        self.assertIsNone(bridge.error_message_for_code("ConnectionFailedToUsbmuxdError", platform_name="darwin"))

    def test_caps_only_after_connected(self):
        c = self.controller()
        c._consume({"event": "state", "phase": "connecting", "ready": True, "clipboard": True})
        self.assertFalse(c.status()["clipboard"])
        c._consume({"event": "state", "phase": "connected", "ready": True, "clipboard": True, "textInput": True,
                    "supportedKeys": ["copy", "delete", "not-a-key"]})
        self.assertEqual(c.status()["supportedKeys"], ["copy", "delete"])
        self.assertTrue(c.status()["textInput"])

    def test_native_scroll_only_after_connected(self):
        c = self.controller()
        self.assertFalse(c.status().get("nativeScroll"))
        c._consume({"event": "state", "phase": "connecting", "ready": True, "nativeScroll": True})
        self.assertFalse(c.status()["nativeScroll"])
        c._consume({"event": "state", "phase": "connected", "ready": True, "nativeScroll": True,
                    "clipboard": True, "textInput": True, "supportedKeys": []})
        self.assertTrue(c.status()["nativeScroll"])
        c._consume({"event": "state", "phase": "error", "code": "services_unavailable"})
        self.assertFalse(c.status()["nativeScroll"])

    def test_close_clears_native_scroll(self):
        c = self.controller()
        c._state["nativeScroll"] = True
        c.close()
        self.assertFalse(c.status()["nativeScroll"])
        self.assertEqual(c.status()["phase"], "stopped")

    def test_unicode_request_does_not_go_to_shell_or_argv(self):
        c = self.controller()
        frames = []
        def write(payload):
            request = json.loads(payload)
            frames.append(request)
            c._consume({"id": request["id"], "ok": True})
        c._process.stdin.write.side_effect = write
        c.send({"type": "text", "text": "中文🙂 $&'\""})
        self.assertEqual(frames[0]["event"]["text"], "中文🙂 $&'\"")
        self.assertEqual(frames[0]["op"], "input")
        c._process.stdin.close.assert_not_called()

    def test_response_text_is_size_checked(self):
        c = self.controller()
        c._request = mock.Mock(return_value={"text": "中" * 22000})
        with self.assertRaises(MirrorControlError):
            c.get_clipboard()

    def test_ambiguous_timeout_retires_stdin_and_never_replays(self):
        c = self.controller()
        with mock.patch.object(threading.Event, "wait", return_value=False), self.assertRaises(MirrorControlError):
            c._request("input", event={"type": "key", "key": "home"}, timeout=.001)
        c._process.stdin.write.assert_called_once()
        c._process.stdin.close.assert_called_once()
        self.assertFalse(c.status()["ready"])
        self.assertEqual(c._pending, {})

    def test_close_uses_eof_then_bounded_terminate_kill(self):
        c = self.controller()
        c._process.wait.side_effect = [subprocess.TimeoutExpired("helper", 4), subprocess.TimeoutExpired("helper", 3), 0]
        c.close(); c.close()
        c._process.stdin.close.assert_called_once()
        c._process.terminate.assert_called_once()
        c._process.kill.assert_called_once()


class SidecarCoreDeviceTests(unittest.TestCase):
    def setUp(self):
        import sidecar
        from test_sidecar_mirror_input import FakeMirrorManager, _active_status, _snapshot
        self.sidecar = sidecar
        self.context = {"deviceKey": "iphone:udid", "sessionId": "session-1"}
        sidecar._invalidate_mirror_input_queue(); sidecar._close_mirror_control()
        self.manager = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        instances = self.instances = []
        class FakeUSB:
            def __init__(self, identifier, *, prepare_image=False):
                self.identifier, self.prepared, self.closed = identifier, prepare_image, False
                self.on_get = lambda: None
                self.on_create()
                instances.append(self)
            on_create = staticmethod(lambda: None)
            def status(self):
                return {"transport": "coredevice", "phase": "connected", "ready": True, "clipboard": True, "textInput": True}
            def get_clipboard(self, **_kw):
                self.on_get()
                return "中文🙂"
            def set_clipboard(self, text, **_kw): self.last_text = text
            def close(self): self.closed = True
        self.fake = FakeUSB
        self.patch = mock.patch.multiple(sidecar, _MIRROR=self.manager, _devices_snapshot=_snapshot,
                                        _active_device_key=lambda: self.context["deviceKey"],
                                        IOSCoreDeviceController=FakeUSB, _ensure_mirror_input_worker=lambda: None)
        self.patch.start()

    def tearDown(self):
        self.sidecar._invalidate_mirror_input_queue(); self.sidecar._close_mirror_control()
        self.patch.stop()

    def test_default_is_usb_and_never_prepares_implicitly(self):
        result = self.sidecar.handle_mirror_control_start(self.context)
        self.assertEqual(result["transport"], "coredevice")
        self.assertEqual(self.instances[0].identifier, "UDID")
        self.assertFalse(self.instances[0].prepared)

    def test_preparation_flag_is_explicit_and_platform_gated(self):
        with mock.patch.object(self.sidecar.sys, "platform", "linux"), self.assertRaises(RuntimeError):
            self.sidecar.handle_mirror_control_start({**self.context, "prepareImage": True})
        self.assertEqual(self.instances, [])
        for plat in ("darwin", "win32"):
            self.instances.clear()
            self.sidecar._close_mirror_control()
            with mock.patch.object(self.sidecar.sys, "platform", plat):
                self.sidecar.handle_mirror_control_start({**self.context, "prepareImage": True})
            self.assertTrue(self.instances[0].prepared)

    def test_stop_closes_only_control_not_native_video(self):
        self.sidecar.handle_mirror_control_start(self.context)
        self.sidecar.handle_mirror_control_stop(self.context)
        self.assertTrue(self.instances[0].closed)
        self.assertEqual(self.manager.stopped, 0)

    def test_stale_create_is_closed_and_cannot_reinstall_old_phone(self):
        self.fake.on_create = staticmethod(self.sidecar._invalidate_mirror_input_queue)
        with self.assertRaisesRegex(RuntimeError, "会话已变化"):
            self.sidecar.handle_mirror_control_start(self.context)
        self.assertTrue(self.instances[0].closed)
        self.assertIsNone(self.sidecar._MIRROR_CONTROL)

    def test_clipboard_requires_existing_usb_lease(self):
        with self.assertRaisesRegex(RuntimeError, "先连接"):
            self.sidecar.handle_mirror_clipboard_get(self.context)
        self.assertEqual(self.instances, [])
        self.sidecar.handle_mirror_control_start(self.context)
        self.assertEqual(self.sidecar.handle_mirror_clipboard_get(self.context), {"text": "中文🙂"})
        self.sidecar.handle_mirror_clipboard_set({**self.context, "text": "完整文字🙂", "paste": True})
        self.assertEqual(self.instances[0].last_text, "完整文字🙂")

    def test_clipboard_result_is_discarded_after_session_change(self):
        self.sidecar.handle_mirror_control_start(self.context)
        self.instances[0].on_get = lambda: self.manager._status.update(sessionId="new-session")
        with self.assertRaisesRegex(RuntimeError, "会话已变化"):
            self.sidecar.handle_mirror_clipboard_get(self.context)


def _encode_ue(value: int) -> str:
    code = value + 1
    bits = bin(code)[2:]
    return "0" * (len(bits) - 1) + bits


def _build_hevc_sps(width: int, height: int, crop_right: int = 0, crop_bottom: int = 0) -> bytes:
    ptl = bytes([0x01, 0x60, 0x00, 0x00, 0x00, 0xB0, 0x00, 0x00, 0x00, 0x00, 0x00, 150])
    bitstream = (
        "0000" + "000" + "1"  # vps_id=0, max_sub_layers_minus1=0, nesting=1
        + "".join(f"{b:08b}" for b in ptl)
        + _encode_ue(0)  # sps_id=0
        + _encode_ue(1)  # chroma_format_idc=1 (4:2:0)
        + _encode_ue(width)
        + _encode_ue(height)
    )
    if crop_right or crop_bottom:
        bitstream += "1" + _encode_ue(0) + _encode_ue(crop_right) + _encode_ue(0) + _encode_ue(crop_bottom)
    else:
        bitstream += "0"
    bitstream += "1"
    while len(bitstream) % 8 != 0:
        bitstream += "0"
    rbsp = int(bitstream, 2).to_bytes(len(bitstream) // 8, "big")
    return b"\x42\x01" + rbsp


class WindowsCoreDeviceVideoTests(unittest.TestCase):
    def test_hevc_dimensions_parses_cropped_and_rotated_sps(self):
        from h264_transport import hevc_dimensions

        portrait = b"\x00\x00\x00\x01\x40\x01\x0c\x00\x00\x00\x01" + _build_hevc_sps(1184, 2560, crop_right=2, crop_bottom=2)
        self.assertEqual(hevc_dimensions(portrait), (1180, 2556))
        landscape = b"\x00\x00\x00\x01" + _build_hevc_sps(2560, 1184, crop_right=2, crop_bottom=2)
        self.assertEqual(hevc_dimensions(landscape), (2556, 1180))

    def test_worker_log_event_enforces_strict_ascii_whitelist(self):
        logs: list[str] = []
        c = object.__new__(bridge.IOSCoreDeviceController)
        c._lock, c._write_lock = threading.RLock(), threading.Lock()
        c._pending, c._next_id, c._closed, c._landscape = {}, 0, False, False
        c._state = {"ready": False, "phase": "starting"}
        c._seen = threading.Event()
        c._log_fn = logs.append
        c._consume({"event": "log", "msg": "video rtp windowMs=5000 pkts=1200 aus=300 keys=2 gaps=0"})
        c._consume({"event": "log", "msg": "leaked_clipboard=机密中文"})
        c._consume({"event": "log", "msg": "bad\\path;drop"})
        self.assertEqual(logs, ["coredevice video rtp windowMs=5000 pkts=1200 aus=300 keys=2 gaps=0"])

    def test_windows_coredevice_video_session_streams_hevc_and_shares_single_control_lease(self):
        import socket
        import struct
        import urllib.request
        from h264_transport import CONFIG_FLAG, KEY_FLAG, STREAM_MAGIC_HEVC
        import ios_coredevice_video as win_video
        import sidecar

        serial = "00008130-0011223344556677"
        sps = _build_hevc_sps(1184, 2560, crop_right=2, crop_bottom=2)
        config_data = b"\x00\x00\x00\x01\x40\x01\x0c\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01\x44\x01\xc1"
        idr_data = b"\x00\x00\x00\x01\x26\x01\xaa\xbb"
        logs: list[str] = []

        class FakeWorkerController:
            created = 0

            def __init__(self, identifier, *, prepare_image=False, allow_ddi_download=False, video_port=None, video_token=None, audio=False, log=None):
                FakeWorkerController.created += 1
                self.identifier = identifier
                self.prepare_image = prepare_image
                self.allow_ddi_download = allow_ddi_download
                self.audio = audio
                self.closed = False
                self.geometry = None
                self.events: list[dict] = []
                self.sent = threading.Event()
                self._sock = socket.create_connection(("127.0.0.1", video_port), timeout=3)
                self._sock.sendall(video_token.encode("ascii"))
                self._sock.sendall(struct.pack(">QI", CONFIG_FLAG, len(config_data)) + config_data)
                self._sock.sendall(struct.pack(">QI", KEY_FLAG | 16667, len(idr_data)) + idr_data)

            def status(self):
                return {
                    "supported": True,
                    "ready": not self.closed,
                    "phase": "connected" if not self.closed else "stopped",
                    "transport": "coredevice",
                    "message": "iPhone USB 控制已连接。",
                    "hostName": "",
                    "supportedKeys": ["home", "power", "volume_up", "volume_down"],
                    "textInput": True,
                    "clipboard": True,
                    "needsPreparation": False,
                }

            def set_geometry(self, width, height):
                self.geometry = (width, height)

            def send(self, event):
                self.events.append(event)
                self.sent.set()

            def get_clipboard(self, copy=False):
                return "Windows纯USB剪贴板"

            def set_clipboard(self, text, paste=False):
                self.events.append({"clipboard": text, "paste": paste})

            def close(self):
                self.closed = True
                try:
                    self._sock.close()
                except OSError:
                    pass

        session = win_video.WindowsCoreDeviceVideoSession(
            device_key="wpd:selected",
            device_kind="iphone",
            device_name="iPhone",
            identifier="USB\\VID_05AC&PID_12A8\\000081300011223344556677#{guid}",
            quality="native",
            prepare_image=True,
            log=logs.append,
        )
        with mock.patch.object(win_video.sys, "platform", "win32"), \
             mock.patch.object(win_video, "IOSCoreDeviceController", FakeWorkerController):
            try:
                info = session.start()
                self.assertEqual(info["transport"], "h264")
                self.assertEqual((info["width"], info["height"]), (1180, 2556))
                self.assertEqual(session.control_channel().geometry, (1180, 2556))
                self.assertTrue(session.control_channel().prepare_image)
                self.assertTrue(session.control_channel().allow_ddi_download)
                self.assertEqual(FakeWorkerController.created, 1)

                # Verify HTTP endpoint serves 0x68657663 ("hevc") stream header + cached GOP keyframe.
                import http.client
                import urllib.parse

                parsed = urllib.parse.urlparse(info["url"])
                conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=3)
                try:
                    conn.request("GET", parsed.path)
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 200)
                    stream_header = resp.read(12)
                    pkt_header = resp.read(12)
                finally:
                    conn.close()
                magic, w, h = struct.unpack(">III", stream_header)
                self.assertEqual((magic, w, h), (STREAM_MAGIC_HEVC, 1180, 2556))
                flags, pkt_size = struct.unpack(">QI", pkt_header)
                self.assertTrue(bool(flags & KEY_FLAG))
                self.assertEqual(pkt_size, len(config_data) + len(idr_data))

                # Verify sidecar reuses the unified session controller without spawning a second worker!
                fake_manager = mock.Mock()
                fake_manager.status.return_value = session.status()
                fake_manager.ios_coredevice_session.return_value = session
                selected = "wpd:selected"
                context = {"deviceKey": selected, "sessionId": info["sessionId"]}
                sidecar._invalidate_mirror_input_queue()
                sidecar._close_mirror_control()
                with mock.patch.multiple(sidecar, _MIRROR=fake_manager, _active_device_key=lambda: selected,
                                         _devices_snapshot=mock.Mock(side_effect=AssertionError("不能重复枚举"))):
                    state = sidecar.handle_mirror_status({})
                    self.assertTrue(state["control"]["ready"])
                    self.assertEqual(state["control"]["transport"], "coredevice")
                    self.assertTrue(sidecar.handle_mirror_control_start(context)["ready"])
                    self.assertEqual(
                        sidecar.handle_mirror_clipboard_get(context),
                        {"text": "Windows纯USB剪贴板"},
                    )
                    events = [{"type": "touch", "action": action, "x": 0.5, "y": y}
                              for action, y in (("down", 0.8), ("move", 0.6), ("up", 0.4))]
                    events.append({"type": "key", "key": "home"})
                    for seq, event in enumerate(events, 1):
                        session.control_channel().sent.clear()
                        sidecar.handle_mirror_input({**context, "seq": seq, "event": event})
                        self.assertTrue(session.control_channel().sent.wait(2))
                    self.assertEqual(session.control_channel().events, events)
                    selected = "wpd:other"
                    with self.assertRaisesRegex(RuntimeError, "已切换"):
                        sidecar.handle_mirror_input({**context, "seq": 5, "event": events[-1]})
                    with self.assertRaisesRegex(RuntimeError, "已切换"):
                        sidecar.handle_mirror_clipboard_set({**context, "text": "other"})
                    self.assertEqual(session.control_channel().events, events)
                    self.assertEqual(FakeWorkerController.created, 1)
            finally:
                sidecar._invalidate_mirror_input_queue()
                session.stop()
        self.assertTrue(any("started backend=coredevice-usb" in line for line in logs))
        self.assertEqual(sum("stopped reason=" in line for line in logs), 1)
        self.assertFalse(any("0011223344556677" in line for line in logs))

    def test_eof_while_connected_never_stores_connected_message_as_error(self):
        import socket
        import struct
        from h264_transport import CONFIG_FLAG, KEY_FLAG
        import ios_coredevice_video as win_video

        sps = _build_hevc_sps(1184, 2560, crop_right=2, crop_bottom=2)
        config_data = b"\x00\x00\x00\x01\x40\x01\x0c\x00\x00\x00\x01" + sps + b"\x00\x00\x00\x01\x44\x01\xc1"
        idr_data = b"\x00\x00\x00\x01\x26\x01\xaa\xbb"

        class AbruptCloseWorker:
            def __init__(self, _id, *, video_port=None, video_token=None, **_kw):
                self.closed = False
                self.sock = socket.create_connection(("127.0.0.1", video_port), timeout=3)
                self.sock.sendall(video_token.encode("ascii"))
                self.sock.sendall(struct.pack(">QI", CONFIG_FLAG, len(config_data)) + config_data)
                self.sock.sendall(struct.pack(">QI", KEY_FLAG | 1000, len(idr_data)) + idr_data)

            def wait_settled(self, _timeout):
                return False

            def status(self):
                # Simulates stdout still reporting connected at the instant video socket hits EOF.
                return {"phase": "connected", "ready": True, "message": "iPhone USB 控制已连接。"}

            def set_geometry(self, *_args):
                pass

            def close(self):
                self.closed = True
                self.sock.close()

        session = win_video.WindowsCoreDeviceVideoSession(
            device_key="iphone:test",
            device_kind="iphone",
            device_name="iPhone",
            identifier="00008130-001A2B3C4D5E6F70",
            quality="native",
            log=lambda _m: None,
        )
        with mock.patch.object(win_video.sys, "platform", "win32"), \
             mock.patch.object(win_video, "IOSCoreDeviceController", AbruptCloseWorker):
            try:
                session.start()
                session.control_channel().sock.close()
                for _ in range(40):
                    if session.status()["error"]:
                        break
                    threading.Event().wait(0.02)
                err = session.status()["error"]
                self.assertIsNotNone(err)
                self.assertNotIn("已连接", err)
                self.assertIn("断开", err)
            finally:
                session.stop()

    def test_strategy_a_windows_falls_back_to_quicktime_for_pre_ios_27(self):
        import ios_coredevice_video as win_video
        import ios_quicktime as qt_video
        from mirror import MirrorError, MirrorManager

        logs: list[str] = []
        manager = MirrorManager(log=logs.append)

        class Pre27CoreDeviceSession:
            def __init__(self, **_kw):
                self.quality = "native"
                self._stop_reason = ""

            def start(self):
                raise win_video.UnsupportedCoreDeviceIOSError(
                    "当前手机为 iOS 18.2；当前纯 USB 投屏与高级控制需要 iOS 27 或更新版本。",
                    ios_version="18.2",
                )

            def stop(self, *_args):
                pass

        class WorkingQuickTimeSession:
            def __init__(self, **kw):
                self.quality = kw.get("quality", "native")
                self._stop_reason = ""

            def start(self):
                return {
                    "sessionId": "qt-session-1",
                    "url": "http://127.0.0.1:12345/stream/tok",
                    "deviceKey": "iphone:old",
                    "deviceName": "iPhone 15",
                    "deviceKind": "iphone",
                    "width": 1179,
                    "height": 2556,
                    "fps": None,
                    "quality": "native",
                    "transport": "h264",
                }

            def stop(self, *_args):
                pass

        with mock.patch("mirror.sys.platform", "win32"), \
             mock.patch("coredevice_control.has_coredevice_runtime", return_value=True), \
             mock.patch.object(win_video, "WindowsCoreDeviceVideoSession", Pre27CoreDeviceSession), \
             mock.patch.object(qt_video, "WindowsIOSVideoSession", WorkingQuickTimeSession):
            result = manager.start(
                device_key="iphone:old",
                device_kind="iphone",
                device_name="iPhone 15",
                identifier="00008120-001A2B3C4D5E6F70",
            )
            self.assertEqual(result["sessionId"], "qt-session-1")
            self.assertTrue(any("backend fallback from=coredevice-usb to=quicktime-usb reason=unsupported_ios ios=18.2" in line for line in logs))
            manager.stop("user")

        # When QuickTime libusb0 filter is ALSO absent on Windows, error explains both iOS 18.2 and QT reason (no DDI prep prompt).
        class MissingDriverQuickTimeSession(WorkingQuickTimeSession):
            def start(self):
                raise MirrorError("未检测到 libusb0 设备过滤驱动。")

        with mock.patch("mirror.sys.platform", "win32"), \
             mock.patch("coredevice_control.has_coredevice_runtime", return_value=True), \
             mock.patch.object(win_video, "WindowsCoreDeviceVideoSession", Pre27CoreDeviceSession), \
             mock.patch.object(qt_video, "WindowsIOSVideoSession", MissingDriverQuickTimeSession):
            with self.assertRaises(MirrorError) as ctx:
                manager.start(
                    device_key="iphone:old",
                    device_kind="iphone",
                    device_name="iPhone 15",
                    identifier="00008120-001A2B3C4D5E6F70",
                )
            msg = str(ctx.exception)
            self.assertIn("iOS 18.2", msg)
            self.assertIn("libusb0", msg)
            self.assertNotIn("准备 USB", msg)


if __name__ == "__main__":
    unittest.main()
