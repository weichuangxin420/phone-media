"""sidecar 投屏输入、会话队列与画质/adb 路径透传的协议级单元测试。

只替换 sidecar 内部的 MirrorManager / AndroidInputController / 设备快照，
验证 mirror.start 的 quality 与 adb_path 透传、mirror.input 的会话/序号/有界
队列语义，以及 stop 清空旧输入后不再发送。不连接真实设备。
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))
sys.path.insert(0, str(REPO_ROOT))

import sidecar  # noqa: E402


class FakeMirrorManager:
    def __init__(self, status=None):
        self.start_kwargs = None
        self.stopped = 0
        self.restarted = 0
        self._status = dict(status or {"active": False})

    def set_status(self, status):
        self._status = dict(status)

    def start(self, **kwargs):
        self.start_kwargs = kwargs
        self._status = {
            "active": True,
            "sessionId": "s",
            "deviceKey": kwargs.get("device_key"),
            "deviceKind": kwargs.get("device_kind"),
        }
        return {"sessionId": "s", "url": "http://127.0.0.1:1/stream/x", "quality": kwargs.get("quality", "native")}

    def stop(self):
        self.stopped += 1
        self._status = {"active": False}
        return True

    def restart_capture(self, expected_session_id=None):
        self.restarted += 1
        self.restart_expected_session_id = expected_session_id
        return True

    def status(self):
        return dict(self._status)


class FakeController:
    instances = []

    def __init__(self, adb_path, identifier):
        self.adb_path = adb_path
        self.identifier = identifier
        self.sent = []
        self.closed = False
        self.block = False
        self.send_started = threading.Event()
        self.send_finished = threading.Event()
        self.release = threading.Event()
        FakeController.instances.append(self)

    def send(self, event):
        self.sent.append(event)
        self.send_started.set()
        if self.block:
            self.release.wait(5.0)
        self.send_finished.set()
        if self.closed:
            raise RuntimeError("closed")

    def close(self):
        self.closed = True
        self.release.set()


class FakeIOSController:
    instances = []

    def __init__(self, native_scroll=True):
        self.native_scroll = native_scroll
        self.sent = []
        self.closed = False
        self.block = False
        self.send_started = threading.Event()
        self.send_finished = threading.Event()
        self.release = threading.Event()
        FakeIOSController.instances.append(self)

    def status(self):
        return {"ready": True, "phase": "connected", "nativeScroll": self.native_scroll}

    def send(self, event):
        self.sent.append(event)
        self.send_started.set()
        if self.block:
            self.release.wait(5.0)
        self.send_finished.set()

    def set_geometry(self, _width, _height):
        pass

    def close(self):
        self.closed = True
        self.release.set()


def _snapshot():
    return {
        "activeKey": "android:serial",
        "devices": [
            {"key": "android:serial", "kind": "android", "identifier": "SERIAL", "name": "Android"},
            {"key": "iphone:udid", "kind": "iphone", "identifier": "UDID", "name": "iPhone"},
        ],
    }


def _active_status(session="session-1", key="android:serial", kind="android"):
    return {
        "active": True,
        "sessionId": session,
        "deviceKey": key,
        "deviceKind": kind,
        "deviceName": "Android",
    }


def _payload(event, seq=1, session="session-1", key="android:serial"):
    return {"event": event, "deviceKey": key, "sessionId": session, "seq": seq}


def _wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


class RecordingQueue:
    """不启动真实 worker 消费的有界队列替身，只记录入队/出队。"""

    def __init__(self):
        self.items = []

    def put_nowait(self, item):
        self.items.append(item)

    def get_nowait(self):
        if not self.items:
            raise queue.Empty
        return self.items.pop(0)

    def get(self, timeout=None):
        raise queue.Empty

    def empty(self):
        return not self.items

    def qsize(self):
        return len(self.items)

    def task_done(self):
        pass


class PausingLock:
    """指定线程第 N 次进入前暂停，用于命中最终提交锁。"""

    def __init__(self, real, thread_name, block_at, parked, release):
        self._real = real
        self._thread_name = thread_name
        self._block_at = block_at
        self._parked = parked
        self._release = release
        self._count = 0

    def __enter__(self):
        if threading.current_thread().name == self._thread_name:
            self._count += 1
            if self._count == self._block_at:
                self._parked.set()
                self._release.wait(5.0)
        self._real.acquire()
        return self

    def __exit__(self, exc_type, exc, tb):
        self._real.release()
        return False

    def acquire(self, *args, **kwargs):
        return self._real.acquire(*args, **kwargs)

    def release(self):
        self._real.release()


class MirrorInputTests(unittest.TestCase):
    def setUp(self):
        self._saved_provider = sidecar._PROVIDER
        sidecar._invalidate_mirror_input_queue()
        sidecar._MIRROR_CONTROL = None
        FakeController.instances = []
        FakeIOSController.instances = []

    def tearDown(self):
        for controller in (*FakeController.instances, *FakeIOSController.instances):
            controller.release.set()
        sidecar._invalidate_mirror_input_queue()
        sidecar._close_mirror_control()
        sidecar._PROVIDER = self._saved_provider
        FakeController.instances = []
        FakeIOSController.instances = []

    def _context(self, manager, adb_path="/usr/bin/adb"):
        return mock.patch.multiple(
            sidecar,
            _MIRROR=manager,
            _devices_snapshot=_snapshot,
            _resolve_adb_path=lambda: adb_path,
            AndroidInputController=FakeController,
        )

    def _send(self, params):
        return sidecar.handle_mirror_input(params)

    def _wait_for_sends(self, count, timeout=3.0):
        self.assertTrue(
            _wait_until(
                lambda: len(FakeController.instances) == 1
                and len(FakeController.instances[0].sent) >= count
            ),
            "等待投屏输入发送超时",
        )
        return FakeController.instances[0]

    # ---------- mirror.start ----------

    def test_macos_iphone_preconnect_is_owned_after_video_starts_and_cleaned_on_failure(self):
        key = "iphone:udid"
        control = mock.Mock()
        test = self

        class IOSManager(FakeMirrorManager):
            def start(self, *, on_ios_capture_started, **kwargs):
                on_ios_capture_started("starting-session")
                test.assertIs(sidecar._MIRROR_CONTROL, control)
                test.assertEqual(sidecar._MIRROR_CONTROL_OWNER[:2], ("starting-session", key))
                raise RuntimeError("video failed")

        with mock.patch.multiple(sidecar, _MIRROR=IOSManager(), _active_device_key=lambda: key,
                                 _devices_snapshot=lambda: {**_snapshot(), "activeKey": key}), \
                mock.patch.object(sidecar.sys, "platform", "darwin"), \
                mock.patch.object(sidecar, "_resolve_adb_path", return_value=None), \
                mock.patch.object(sidecar, "IOSCoreDeviceController", return_value=control) as spawn:
            with self.assertRaisesRegex(RuntimeError, "video failed"):
                sidecar.handle_mirror_start({"deviceKey": key})
        spawn.assert_called_once_with("UDID", wait_for_initial_state=False)
        control.close.assert_called_once_with()
        self.assertIsNone(sidecar._MIRROR_CONTROL)
        self.assertIsNone(sidecar._MIRROR_CONTROL_OWNER)

    def test_macos_iphone_preconnect_late_spawn_is_closed(self):
        key = "iphone:udid"
        generation = sidecar._invalidate_mirror_input_queue()
        control = mock.Mock()

        def changed(*args, **kwargs):
            sidecar._invalidate_mirror_input_queue()
            return control

        with mock.patch.object(sidecar, "_active_device_key", return_value=key), \
                mock.patch.object(sidecar, "IOSCoreDeviceController", side_effect=changed):
            self.assertFalse(sidecar._preconnect_ios_mirror_control("UDID", ("stale", key, generation)))
        control.close.assert_called_once_with()
        self.assertIsNone(sidecar._MIRROR_CONTROL)

    def test_start_passes_quality_and_resets_input_queue(self):
        manager = FakeMirrorManager()
        sidecar._MIRROR_INPUT_SESSION_ID = "stale"
        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_resolve_adb_path", return_value=None):
            sidecar.handle_mirror_start({"deviceKey": "android:serial", "quality": "720p"})
        self.assertEqual(manager.start_kwargs["quality"], "720p")
        self.assertIsNone(sidecar._MIRROR_INPUT_SESSION_ID)

    def test_start_defaults_to_native_and_rejects_unknown_quality(self):
        manager = FakeMirrorManager()
        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_resolve_adb_path", return_value=None):
            sidecar.handle_mirror_start({"deviceKey": "android:serial"})
            self.assertEqual(manager.start_kwargs["quality"], "native")
            with self.assertRaises(RuntimeError):
                sidecar.handle_mirror_start({"deviceKey": "android:serial", "quality": "4k"})
        self.assertEqual(manager.start_kwargs["quality"], "native")

    def test_start_passes_audio_flag_and_defaults_false(self):
        manager = FakeMirrorManager()
        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_resolve_adb_path", return_value=None):
            sidecar.handle_mirror_start({"deviceKey": "android:serial"})
            self.assertIs(manager.start_kwargs["audio"], False)
            sidecar.handle_mirror_start({"deviceKey": "android:serial", "audio": True})
            self.assertIs(manager.start_kwargs["audio"], True)
            with self.assertRaisesRegex(RuntimeError, "声音采集参数不正确"):
                sidecar.handle_mirror_start({"deviceKey": "android:serial", "audio": "yes"})

    def test_start_passes_provider_adb_path(self):
        provider = SimpleNamespace(active=SimpleNamespace(adb_path="/opt/android/adb"))
        manager = FakeMirrorManager()
        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_PROVIDER", provider), mock.patch.object(
            sidecar.shutil, "which", return_value="/wrong/path/adb"
        ):
            sidecar.handle_mirror_start({"deviceKey": "android:serial"})
        self.assertEqual(manager.start_kwargs["adb_path"], "/opt/android/adb")

    # ---------- adb 路径解析 ----------

    def test_resolve_adb_prefers_provider_then_env_then_path(self):
        provider = SimpleNamespace(active=SimpleNamespace(adb_path="/provider/adb"))
        with mock.patch.object(sidecar, "_PROVIDER", provider):
            self.assertEqual(sidecar._resolve_adb_path(), "/provider/adb")
        with mock.patch.object(sidecar, "_PROVIDER", None), mock.patch.dict(
            os.environ, {"PHONE_MEDIA_ADB": "/env/adb"}, clear=False
        ):
            self.assertEqual(sidecar._resolve_adb_path(), "/env/adb")
        with mock.patch.object(sidecar, "_PROVIDER", None), mock.patch.dict(
            os.environ, {}, clear=True
        ), mock.patch.object(sidecar.shutil, "which", return_value="/path/adb"):
            self.assertEqual(sidecar._resolve_adb_path(), "/path/adb")

    def test_resolve_adb_accepts_pathlike_provider_value(self):
        # 回归：Provider 的 adb_path 实际是 pathlib.Path；若只接受 str，
        # 即使 PATH 里是另一个 adb，也会静默回退到 PATH。
        provider = SimpleNamespace(active=SimpleNamespace(adb_path=Path("/provider/bin/adb")))
        with mock.patch.object(sidecar, "_PROVIDER", provider), mock.patch.object(
            sidecar.shutil, "which", return_value="/path/bin/adb"
        ):
            self.assertEqual(sidecar._resolve_adb_path(), "/provider/bin/adb")

    def test_provider_adb_path_used_by_input_controller(self):
        provider = SimpleNamespace(active=SimpleNamespace(adb_path="/provider/adb"))
        manager = FakeMirrorManager(_active_status())
        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_PROVIDER", provider), mock.patch.object(
            sidecar, "AndroidInputController", FakeController
        ), mock.patch.object(sidecar.shutil, "which", return_value="/wrong/path/adb"):
            self._send(_payload({"type": "key", "key": "home"}))
            controller = self._wait_for_sends(1)
        self.assertEqual(controller.adb_path, "/provider/adb")

    # ---------- payload 校验 ----------

    def test_trackpad_deadline_expires_in_queue_without_replaying_movement(self):
        manager = FakeMirrorManager({**_active_status(), "transport": "h264"})
        controller = FakeController("unit", "unit")
        control = {"type": "key", "key": "home"}
        motion = {"type": "scroll", "deltaX": .4, "deltaY": 0, "budgetMs": 25}
        with self._context(manager), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=controller
        ):
            result = self._send({**_payload(motion), "expiresAtMs": time.time() * 1000 - 1})
            self.assertTrue(result["dropped"])
            controller.block = True
            self._send(_payload(control, seq=2))
            self.assertTrue(controller.send_started.wait(1))
            self._send(_payload(motion, seq=3))
            self._send(_payload(control, seq=4))
            time.sleep(.04)
            controller.release.set()
            self._wait_for_sends(2)
            self.assertEqual(controller.sent, [control, control])

    def test_trackpad_release_supersedes_fresh_pending_frames_but_not_other_input(self):
        manager = FakeMirrorManager({**_active_status(), "transport": "h264"})
        controller = FakeController("unit", "unit")
        control = {"type": "key", "key": "home"}
        motion = {"type": "scroll", "deltaX": .4, "deltaY": 0, "budgetMs": 2000}
        release = {"type": "scroll", "deltaX": 0, "deltaY": 0, "finish": "end"}
        with self._context(manager), mock.patch.object(sidecar, "SCROLL_LIVE_MAX_AGE_MS", 2000), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=controller
        ):
            controller.block = True
            self._send(_payload(control))
            self.assertTrue(controller.send_started.wait(1))
            self._send(_payload(motion, seq=2))
            self._send(_payload(control, seq=3))
            self._send(_payload(release, seq=4))
            controller.release.set()
            self._wait_for_sends(3)
            self.assertEqual(controller.sent, [control, control, release])

    def test_native_release_uses_reserved_slot_without_dropping_full_ordinary_queue(self):
        manager = FakeMirrorManager({**_active_status(), "transport": "h264"})
        controller = FakeController("unit", "unit")
        key = {"type": "key", "key": "back"}
        up = {"type": "touch", "action": "up", "x": .3, "y": .4}
        release = {"type": "scroll", "deltaX": 0, "deltaY": 0, "finish": "end"}
        with self._context(manager), mock.patch.object(sidecar, "_mirror_control_for_active_session", return_value=controller):
            controller.block = True
            self._send(_payload(key))
            try:
                self.assertTrue(controller.send_started.wait(1))
                self._send(_payload(up, seq=2))
                for seq in range(3, 10):
                    self._send(_payload(key, seq=seq))
                self.assertEqual(sidecar._MIRROR_INPUT_QUEUE.qsize(), 8)
                self._send(_payload(release, seq=10))
                self._send(_payload({**release, "finish": "cancel"}, seq=11))
                self.assertEqual(sidecar._MIRROR_INPUT_QUEUE.qsize(), 9)
                with self.assertRaisesRegex(RuntimeError, "输入过于频繁"):
                    self._send(_payload(key, seq=12))
            finally:
                controller.release.set()
            self._wait_for_sends(10)
            self.assertEqual(controller.sent, [key, up, *[key] * 7, release])

    def test_ios_trackpad_rejects_a_lone_down_or_a_move_without_its_origin(self):
        move = {"type": "touch", "action": "move", "x": .5, "y": .5, "scrollGesture": True}
        sidecar._validate_mirror_input_params(_payload({**move, "scrollFrom": {"x": .5, "y": .6}}))
        for event in (move, {**move, "action": "down"}, {**move, "scrollFrom": {"x": True, "y": .6}},
                      {**move, "scrollFrom": {"x": .5, "y": .6}, "y": -1}):
            with self.subTest(event=event), self.assertRaises(RuntimeError):
                sidecar._validate_mirror_input_params(_payload(event))

    def test_trackpad_metadata_rejected_for_legacy_or_non_motion(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager):
            with self.assertRaisesRegex(RuntimeError, "不支持原生"):
                self._send(_payload({"type": "scroll", "deltaX": 0, "deltaY": .1, "budgetMs": 25}))
            for budget in (True, 0, 33, float("nan")):
                with self.assertRaisesRegex(RuntimeError, "时效不正确"):
                    self._send(_payload({"type": "scroll", "deltaX": 0, "deltaY": .1, "budgetMs": budget}))
            with self.assertRaisesRegex(RuntimeError, "时效不正确"):
                self._send({**_payload({"type": "key", "key": "home"}), "expiresAtMs": time.time() * 1000})

    @staticmethod
    def _native_event(phase="begin", **extra):
        event = {"type": "native_scroll", "phase": phase, "x": .5, "y": .5,
                 "deltaX": 4, "deltaY": -6}
        event.update(extra)
        return event

    def test_native_scroll_validation_rejects_bad_phase_momentum_coordinates_and_delta(self):
        for phase in ("begin", "change", "end", "cancel"):
            sidecar._validate_mirror_input_params(_payload(self._native_event(phase)))
        sidecar._validate_mirror_input_params(_payload(self._native_event(
            "change", momentum=True, deltaX=0, deltaY=0)))
        bad = [
            self._native_event("update"),
            self._native_event("begin", momentum=True),
            self._native_event("begin", momentum=1),
            self._native_event("begin", x=float("nan")),
            self._native_event("begin", y=True),
            self._native_event("begin", deltaX=None),
            self._native_event("begin", deltaY=20000),
            {"type": "native_scroll", "phase": "change", "x": .5, "y": .5, "deltaY": 1},
        ]
        for event in bad:
            with self.subTest(event=event), self.assertRaises(RuntimeError):
                sidecar._validate_mirror_input_params(_payload(event))

    def test_native_scroll_expiry_is_120ms_and_release_never_expires(self):
        begin = self._native_event("begin")
        self.assertEqual(sidecar._mirror_input_expiry_ms(begin, {}), 120)
        self.assertEqual(sidecar._mirror_input_expiry_ms(self._native_event("change"), {}), 120)
        self.assertIsNone(sidecar._mirror_input_expiry_ms(self._native_event("end"), {}))
        self.assertIsNone(sidecar._mirror_input_expiry_ms(self._native_event("cancel"), {}))
        self.assertLessEqual(
            sidecar._mirror_input_expiry_ms(begin, {"expiresAtMs": time.time() * 1000 + 25}), 25)

    def test_native_scroll_is_iphone_only_and_requires_capability(self):
        begin = self._native_event("begin")
        android = FakeMirrorManager(_active_status())
        with self._context(android), self.assertRaisesRegex(RuntimeError, "仅适用于 iPhone"):
            self._send(_payload(begin))
        iphone = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        unavailable = FakeIOSController(native_scroll=False)
        with self._context(iphone), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=unavailable
        ):
            with self.assertRaisesRegex(RuntimeError, "不支持原生"):
                self._send(_payload(begin, key="iphone:udid"))
        available = FakeIOSController(native_scroll=True)
        with self._context(iphone), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=available
        ):
            self.assertEqual(self._send(_payload(begin, key="iphone:udid")), {"ok": True})
            self.assertTrue(_wait_until(lambda: available.sent == [begin]))
        self.assertEqual(FakeController.instances, [])

    def test_native_scroll_two_ends_are_both_queued_without_dedupe(self):
        queue_ = sidecar._MirrorInputQueue(1)
        change = self._native_event("change")
        first_end = self._native_event("end")
        second_end = self._native_event("end")

        def item(event, seq):
            return {"event": event, "session_id": "s", "device_key": "iphone:udid",
                    "generation": 1, "seq": seq}

        queue_.put_nowait(item(change, 1))
        self.assertEqual(queue_.put_native_release(item(first_end, 2)), 0)
        self.assertEqual(queue_.put_native_release(item(second_end, 3)), 0)
        self.assertEqual([queue_.get_nowait()["event"]["phase"] for _ in range(3)],
                         ["change", "end", "end"])

    def test_native_scroll_cancel_wins_and_clears_queued_native_frames(self):
        queue_ = sidecar._MirrorInputQueue(4)

        def item(phase, seq, **extra):
            return {"event": self._native_event(phase, **extra), "session_id": "s",
                    "device_key": "iphone:udid", "generation": 1, "seq": seq}

        queue_.put_nowait(item("begin", 1))
        queue_.put_nowait(item("change", 2))
        queue_.put_native_release(item("end", 3))
        queue_.put_native_release(item("end", 4))
        self.assertEqual(queue_.put_native_release(item("cancel", 5)), 4)
        self.assertEqual(queue_.get_nowait()["event"]["phase"], "cancel")
        self.assertTrue(queue_.empty())

    def test_native_scroll_two_ends_preserve_momentum_frames_between_them(self):
        manager = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        controller = FakeIOSController(native_scroll=True)
        with self._context(manager), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=controller
        ), mock.patch.object(sidecar, "_ensure_mirror_input_worker", lambda: None):
            sidecar._invalidate_mirror_input_queue()
            frames = [
                (1, self._native_event("begin")),
                (2, self._native_event("change")),
                (3, self._native_event("end")),
                (4, self._native_event("change", momentum=True)),
                (5, self._native_event("end")),
            ]
            for seq, event in frames:
                self.assertEqual(self._send(_payload(event, seq, key="iphone:udid")), {"ok": True})
            self.assertEqual(sidecar._MIRROR_TRACKPAD_RELEASE_SEQ, 3)
            self.assertEqual(sidecar._MIRROR_NATIVE_END_SEQ, 3)
            queued = [entry["event"]["phase"] for entry in sidecar._MIRROR_INPUT_QUEUE.queue]
        self.assertEqual(queued, ["begin", "change", "end", "change", "end"])

    def test_native_scroll_frame_drops_like_scroll_when_queue_is_full(self):
        manager = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        controller = FakeIOSController(native_scroll=True)
        with self._context(manager), mock.patch.object(
            sidecar, "_mirror_control_for_active_session", return_value=controller
        ):
            controller.block = True
            try:
                self._send(_payload({"type": "key", "key": "home"}, 1, key="iphone:udid"))
                self.assertTrue(controller.send_started.wait(1))
                for seq in range(2, 10):
                    self._send(_payload({"type": "key", "key": "home"}, seq, key="iphone:udid"))
                self.assertEqual(sidecar._MIRROR_INPUT_QUEUE.qsize(), 8)
                result = self._send(_payload(self._native_event("begin"), 10, key="iphone:udid"))
            finally:
                controller.release.set()
        self.assertEqual(result, {"ok": True, "dropped": True})

    def test_input_requires_event_device_session_and_seq(self):
        manager = FakeMirrorManager(_active_status())
        wrong_params = [
            {"deviceKey": "android:serial", "sessionId": "session-1", "seq": 1},
            {"event": "tap", "deviceKey": "android:serial", "sessionId": "session-1", "seq": 1},
            {"event": {}, "deviceKey": "", "sessionId": "session-1", "seq": 1},
            {"event": {}, "deviceKey": "android:serial", "sessionId": "", "seq": 1},
            {"event": {}, "deviceKey": "android:serial", "sessionId": "session-1", "seq": 0},
            {"event": {}, "deviceKey": "android:serial", "sessionId": "session-1", "seq": True},
            {"event": {}, "deviceKey": "android:serial", "sessionId": "session-1", "seq": "1"},
        ]
        with self._context(manager):
            for params in wrong_params:
                with self.subTest(params=params), self.assertRaises(RuntimeError):
                    self._send(params)
        self.assertEqual(FakeController.instances, [])

    def test_wrong_session_or_device_is_rejected_before_controller(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager):
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "tap"}, session="other-session"))
            self.assertEqual(str(raised.exception), "投屏会话已变化，请重新操作。")
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "tap"}, key="android:other"))
            self.assertEqual(str(raised.exception), "投屏会话已变化，请重新操作。")
        self.assertEqual(FakeController.instances, [])

    def test_inactive_session_is_rejected(self):
        manager = FakeMirrorManager({"active": False})
        with self._context(manager):
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "tap"}))
        self.assertEqual(str(raised.exception), "投屏尚未启动。")

    def test_iphone_is_rejected(self):
        manager = FakeMirrorManager(_active_status(key="iphone:udid", kind="iphone"))
        with self._context(manager):
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "key", "key": "home"}, key="iphone:udid"))
        self.assertIn("iPhone", str(raised.exception))
        self.assertEqual(FakeController.instances, [])

    def test_missing_adb_is_reported(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager, adb_path=None):
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "key", "key": "home"}))
        self.assertIn("adb", str(raised.exception))

    # ---------- 队列/序号 ----------

    def test_android_input_reuses_controller_and_closes_on_stop(self):
        manager = FakeMirrorManager(_active_status())
        event = {"type": "key", "key": "home"}
        with self._context(manager):
            self.assertEqual(self._send(_payload(event, 1)), {"ok": True})
            self.assertEqual(self._send(_payload(event, 2)), {"ok": True})
            controller = self._wait_for_sends(2)
            self.assertEqual(len(FakeController.instances), 1)
            sidecar.handle_mirror_stop({})
            self.assertTrue(controller.closed)
        self.assertEqual(manager.stopped, 1)
        self.assertEqual(controller.sent, [event, event])

    def test_old_seq_is_dropped_without_sending(self):
        manager = FakeMirrorManager(_active_status())
        event = {"type": "key", "key": "home"}
        with self._context(manager):
            self._send(_payload(event, 2))
            controller = self._wait_for_sends(1)
            self.assertEqual(self._send(_payload(event, 1)), {})
            self.assertEqual(self._send(_payload(event, 2)), {})
            time.sleep(0.1)
            self.assertEqual(controller.sent, [event])

    def test_new_session_resets_seq_after_restart(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        with self._context(manager):
            self._send(_payload({"type": "key", "key": "home"}, 5, "session-1"))
            controller = self._wait_for_sends(1)
            # 真实 start 会先 invalidate：代次递增、session 置空、队列清空。
            sidecar._invalidate_mirror_input_queue()
            manager.set_status(_active_status("session-2"))
            self._send(_payload({"type": "key", "key": "back"}, 1, "session-2"))
            # 新会话不复用旧代次的控制器。
            self.assertTrue(
                _wait_until(
                    lambda: len(FakeController.instances) == 2
                    and FakeController.instances[1].sent == [{"type": "key", "key": "back"}]
                )
            )
            self.assertTrue(controller.closed)
        self.assertEqual([item["key"] for item in controller.sent], ["home"])
        self.assertEqual([item["key"] for item in FakeController.instances[1].sent], ["back"])

    def test_stale_request_cannot_install_old_controller_after_new_session(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        paused = threading.Event()
        release = threading.Event()

        class PausingController(FakeController):
            def __init__(self, adb_path, identifier):
                super().__init__(adb_path, identifier)
                if not paused.is_set():
                    paused.set()
                    release.wait(5.0)

        stale_errors = []

        def send_stale():
            try:
                self._send(_payload({"type": "key", "key": "home"}, 1, "session-1"))
            except Exception as exc:  # noqa: BLE001 - 测试记录旧请求的拒绝原因
                stale_errors.append(exc)

        with mock.patch.multiple(
            sidecar,
            _MIRROR=manager,
            _devices_snapshot=_snapshot,
            _resolve_adb_path=lambda: "/usr/bin/adb",
            AndroidInputController=PausingController,
        ):
            stale = threading.Thread(target=send_stale, daemon=True)
            stale.start()
            self.assertTrue(paused.wait(3.0))
            # 旧请求停在创建控制器期间切到 session-2；新会话正常入队。
            manager.set_status(_active_status("session-2"))
            sidecar._invalidate_mirror_input_queue()
            self.assertEqual(
                self._send(_payload({"type": "key", "key": "back"}, 1, "session-2")),
                {"ok": True},
            )
            self.assertTrue(
                _wait_until(
                    lambda: len(FakeController.instances) == 2
                    and FakeController.instances[1].sent == [{"type": "key", "key": "back"}]
                )
            )
            release.set()
            stale.join(3.0)
        self.assertFalse(stale.is_alive())
        self.assertEqual([str(item) for item in stale_errors], ["投屏会话已变化，请重新操作。"])
        old_controller, new_controller = FakeController.instances
        self.assertTrue(old_controller.closed)
        self.assertEqual(old_controller.sent, [])
        self.assertFalse(new_controller.closed)
        self.assertEqual(new_controller.identifier, "SERIAL")
        self.assertEqual([item["key"] for item in new_controller.sent], ["back"])

    def test_final_owner_check_rejects_other_session_without_draining_queue(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        fake_queue = RecordingQueue()
        parked = threading.Event()
        release = threading.Event()
        pausing_lock = PausingLock(
            sidecar._MIRROR_INPUT_LOCK,
            thread_name="stale-final-owner",
            block_at=3,
            parked=parked,
            release=release,
        )
        errors = []

        def send_stale():
            try:
                self._send(_payload({"type": "key", "key": "home"}, 1, "session-1"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with self._context(manager), mock.patch.object(
            sidecar, "_MIRROR_INPUT_LOCK", pausing_lock
        ), mock.patch.object(sidecar, "_MIRROR_INPUT_QUEUE", fake_queue):
            stale = threading.Thread(target=send_stale, name="stale-final-owner", daemon=True)
            stale.start()
            self.assertTrue(parked.wait(3.0))
            # 代次未变但队列已经归属 session-2；新会话有一条待发输入。
            sidecar._MIRROR_INPUT_SESSION_ID = "session-2"
            fake_queue.put_nowait({
                "event": {"type": "key", "key": "back"},
                "device_key": "android:serial",
                "session_id": "session-2",
                "seq": 1,
                "generation": sidecar._MIRROR_INPUT_GENERATION,
            })
            release.set()
            stale.join(3.0)
        self.assertFalse(stale.is_alive())
        self.assertEqual([str(item) for item in errors], ["投屏会话已变化，请重新操作。"])
        self.assertEqual([item["event"]["key"] for item in fake_queue.items], ["back"])
        self.assertTrue(all(not controller.sent for controller in FakeController.instances))

    def test_final_generation_check_rejects_stale_request(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        fake_queue = RecordingQueue()
        parked = threading.Event()
        release = threading.Event()
        pausing_lock = PausingLock(
            sidecar._MIRROR_INPUT_LOCK,
            thread_name="stale-final-generation",
            block_at=3,
            parked=parked,
            release=release,
        )
        errors = []

        def send_stale():
            try:
                self._send(_payload({"type": "key", "key": "home"}, 1, "session-1"))
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with self._context(manager), mock.patch.object(
            sidecar, "_MIRROR_INPUT_LOCK", pausing_lock
        ), mock.patch.object(sidecar, "_MIRROR_INPUT_QUEUE", fake_queue):
            stale = threading.Thread(
                target=send_stale, name="stale-final-generation", daemon=True
            )
            stale.start()
            self.assertTrue(parked.wait(3.0))
            # start 已递增代次，但新会话尚未写下第一个 session；队列里已有一条
            # 属于新代次的待发输入，旧请求被拒绝时绝不能顺带清空它。
            sidecar._MIRROR_INPUT_GENERATION += 1
            sidecar._MIRROR_INPUT_SESSION_ID = None
            fake_queue.put_nowait({
                "event": {"type": "key", "key": "back"},
                "device_key": "android:serial",
                "session_id": "session-2",
                "seq": 1,
                "generation": sidecar._MIRROR_INPUT_GENERATION,
            })
            release.set()
            stale.join(3.0)
        self.assertFalse(stale.is_alive())
        self.assertEqual([str(item) for item in errors], ["投屏会话已变化，请重新操作。"])
        self.assertEqual([item["event"]["key"] for item in fake_queue.items], ["back"])
        self.assertTrue(all(not controller.sent for controller in FakeController.instances))

    def test_queue_full_and_stop_clears_pending_inputs(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager):
            self._send(_payload({"type": "key", "key": "home"}, 1))
            controller = self._wait_for_sends(1)
            controller.block = True
            # 第一个输入已被 worker 取走并阻塞；再填满 8 条。
            for seq in range(2, 10):
                self._send(_payload({"type": "tap", "x": 0.5, "y": 0.5}, seq))
            with self.assertRaises(RuntimeError) as raised:
                self._send(_payload({"type": "tap", "x": 0.6, "y": 0.6}, 10))
            self.assertEqual(str(raised.exception), "投屏输入过于频繁，请稍候。")
            sidecar.handle_mirror_stop({})
            self.assertTrue(controller.closed)
            self.assertEqual(manager.stopped, 1)
            self.assertTrue(sidecar._MIRROR_INPUT_QUEUE.empty())
            controller.release.set()
            self.assertTrue(controller.send_finished.wait(2.0))
            time.sleep(0.1)
        self.assertEqual(controller.sent, [{"type": "key", "key": "home"}])

    def test_scroll_is_dropped_silently_when_queue_is_full(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager):
            self._send(_payload({"type": "key", "key": "home"}, 1))
            controller = self._wait_for_sends(1)
            controller.block = True
            seq = 2
            while True:
                try:
                    self._send(_payload({"type": "tap", "x": 0.5, "y": 0.5}, seq))
                except RuntimeError:
                    break
                seq += 1
            dropped = self._send(
                _payload({"type": "scroll", "deltaX": 0, "deltaY": 0.5}, seq)
            )
            self.assertEqual(dropped, {"ok": True, "dropped": True})
            # 被丢弃的滚动不占队列；worker 在并发送走旧事件，队列始终有界。
            self.assertLessEqual(sidecar._MIRROR_INPUT_QUEUE.qsize(), 8)
            sidecar.handle_mirror_stop({})
            controller.release.set()
            self.assertTrue(controller.send_finished.wait(2.0))
            time.sleep(0.1)
        self.assertEqual(controller.sent, [{"type": "key", "key": "home"}])

    def test_rotate_input_schedules_capture_restart(self):
        manager = FakeMirrorManager(_active_status())
        with self._context(manager), mock.patch.object(
            sidecar, "_schedule_mirror_capture_restart"
        ) as schedule:
            self._send(_payload({"type": "rotate"}, 1))
            self.assertTrue(_wait_until(lambda: schedule.call_count == 1))
            args = schedule.call_args.args
            self.assertEqual(args[0], "session-1")
            self.assertGreaterEqual(args[1], 1)
            self.assertEqual(args[2], "android:serial")
            self._send(_payload({"type": "key", "key": "home"}, 2))
            self._wait_for_sends(2)
            self.assertEqual(schedule.call_count, 1)

    def test_scheduled_restart_delegates_to_manager(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        generation = sidecar._MIRROR_INPUT_GENERATION
        sidecar._MIRROR_INPUT_SESSION_ID = "session-1"

        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self._target = target

            def start(self):
                self._target()

        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar.time, "sleep", return_value=None
        ), mock.patch.object(sidecar.threading, "Thread", ImmediateThread):
            sidecar._schedule_mirror_capture_restart(
                "session-1", generation, "android:serial"
            )
        self.assertEqual(manager.restarted, 1)
        self.assertEqual(manager.restart_expected_session_id, "session-1")

    def test_scheduled_restart_skips_changed_generation(self):
        manager = FakeMirrorManager(_active_status("session-1"))
        generation = sidecar._MIRROR_INPUT_GENERATION
        sidecar._MIRROR_INPUT_SESSION_ID = "session-1"
        # 模拟 A 旋转后 stop/start：代次变化，旧回调即使拿到同一 sessionId 也不行。
        sidecar._invalidate_mirror_input_queue()
        sidecar._MIRROR_INPUT_SESSION_ID = "session-1"

        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self._target = target

            def start(self):
                self._target()

        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar.time, "sleep", return_value=None
        ), mock.patch.object(sidecar.threading, "Thread", ImmediateThread):
            sidecar._schedule_mirror_capture_restart(
                "session-1", generation, "android:serial"
            )
        self.assertEqual(manager.restarted, 0)

    def test_scheduled_restart_skips_stale_session(self):
        manager = FakeMirrorManager(_active_status("session-2"))
        generation = sidecar._MIRROR_INPUT_GENERATION
        sidecar._MIRROR_INPUT_SESSION_ID = "session-2"

        class ImmediateThread:
            def __init__(self, target, **kwargs):
                self._target = target

            def start(self):
                self._target()

        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar.time, "sleep", return_value=None
        ), mock.patch.object(sidecar.threading, "Thread", ImmediateThread):
            sidecar._schedule_mirror_capture_restart(
                "session-1", generation, "android:serial"
            )
        self.assertEqual(manager.restarted, 0)

    def test_failed_send_emits_input_error_event(self):
        manager = FakeMirrorManager(_active_status("session-1"))

        class FailingController(FakeController):
            def send(self, event):
                super().send(event)
                raise sidecar.MirrorControlError("设备输入执行失败，请重新连接后重试。")

        with mock.patch.object(sidecar, "_MIRROR", manager), mock.patch.object(
            sidecar, "_devices_snapshot", _snapshot
        ), mock.patch.object(sidecar, "_resolve_adb_path", lambda: "/usr/bin/adb"), mock.patch.object(
            sidecar, "AndroidInputController", FailingController
        ), mock.patch.object(sidecar, "_write_frame") as write_frame:
            self._send(_payload({"type": "key", "key": "home"}, 1))
            self.assertTrue(
                _wait_until(
                    lambda: any(
                        call.args[0].get("event") == sidecar.MIRROR_INPUT_ERROR_EVENT
                        for call in write_frame.call_args_list
                    )
                )
            )
        frames = [
            call.args[0]
            for call in write_frame.call_args_list
            if call.args[0].get("event") == sidecar.MIRROR_INPUT_ERROR_EVENT
        ]
        self.assertEqual(len(frames), 1)
        self.assertEqual(
            frames[0]["data"],
            {
                "deviceKey": "android:serial",
                "sessionId": "session-1",
                "seq": 1,
                "message": "设备输入执行失败，请重新连接后重试。",
            },
        )


if __name__ == "__main__":
    unittest.main()
