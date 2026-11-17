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
        c._state = {"ready": True, "phase": "connected"}
        c._seen = threading.Event()
        c._reader = mock.Mock()
        c._process = mock.Mock()
        c._process.poll.return_value = None
        return c

    def test_child_codes_are_mapped_not_echoed(self):
        c = self.controller()
        c._consume({"event": "state", "phase": "error", "code": "private-device-id-secret"})
        self.assertNotIn("secret", c.status()["message"])
        c._consume({"event": "state", "phase": "error", "code": "services_unavailable"})
        self.assertTrue(c.status()["needsPreparation"])
        self.assertFalse(c.status()["ready"])

    def test_caps_only_after_connected(self):
        c = self.controller()
        c._consume({"event": "state", "phase": "connecting", "ready": True, "clipboard": True})
        self.assertFalse(c.status()["clipboard"])
        c._consume({"event": "state", "phase": "connected", "ready": True, "clipboard": True, "textInput": True,
                    "supportedKeys": ["copy", "delete", "not-a-key"]})
        self.assertEqual(c.status()["supportedKeys"], ["copy", "delete"])
        self.assertTrue(c.status()["textInput"])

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

    def test_preparation_flag_is_explicit_and_mac_only(self):
        with mock.patch.object(self.sidecar.sys, "platform", "win32"), self.assertRaises(RuntimeError):
            self.sidecar.handle_mirror_control_start({**self.context, "prepareImage": True})
        self.assertEqual(self.instances, [])
        with mock.patch.object(self.sidecar.sys, "platform", "darwin"):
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


if __name__ == "__main__":
    unittest.main()
