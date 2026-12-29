"""未投屏 iPhone 剪贴板常驻会话（ios.clipboard.*）与互斥回收测试。

不连接真实手机：只替换 sidecar 的 MirrorManager / IOSCoreDeviceController / 设备快照，
验证预热复用、失败退避消息、手动粘贴写入与 Cmd+V 触发、断流自愈、并发/epoch 防竞态、
投屏与切设备回收钩子，以及日志不含文字内容与设备标识。
"""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "desktop" / "src" / "shared" / "contract.ts"
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import sidecar  # noqa: E402
from coredevice_control import CoreDeviceMcpError  # noqa: E402

IPHONE_KEY = "iphone:device-1"
IPHONE_UDID = "00008150-SECRET-UDID-1"

IPHONE_SNAPSHOT = {
    "activeKey": IPHONE_KEY,
    "devices": [
        {"key": IPHONE_KEY, "kind": "iphone", "identifier": IPHONE_UDID, "detail": "已信任", "name": "iPhone"},
    ],
}

READY_STATE = {
    "ready": True,
    "phase": "connected",
    "clipboard": True,
    "message": "iPhone USB 控制已连接。",
    "needsPreparation": False,
}


class FakeMirror:
    def __init__(self, active: bool = False) -> None:
        self._status = {"active": active, "deviceKind": "iphone" if active else None, "deviceKey": IPHONE_KEY if active else None}

    def status(self) -> dict:
        return dict(self._status)

    def start(self, **kwargs):
        self._status = {
            "active": True,
            "sessionId": "mirror-s",
            "deviceKind": kwargs.get("device_kind"),
            "deviceKey": kwargs.get("device_key"),
        }
        return {
            "sessionId": "mirror-s",
            "url": "http://127.0.0.1:1/stream/s",
            "quality": kwargs.get("quality", "native"),
            "transport": "h264",
            "width": 1206,
            "height": 2622,
            "fps": 60,
        }

    def stop(self, reason=None):
        self._status = {"active": False, "deviceKind": None, "deviceKey": None}
        return True


class FakeCoreDeviceController:
    instances: list["FakeCoreDeviceController"] = []
    next_states: list[dict] = []

    def __init__(self, identifier, wait_for_initial_state=True, no_aux=False) -> None:
        self.identifier = identifier
        self.no_aux_arg = no_aux
        self.wait_for_initial_state_arg = wait_for_initial_state
        self.closed = False
        self.set_calls: list[tuple[str, bool]] = []
        self._state = {
            "ready": False,
            "phase": "starting",
            "clipboard": False,
            "message": "正在连接 iPhone USB 控制…",
            "needsPreparation": False,
        }
        self.on_wait_settled = None
        FakeCoreDeviceController.instances.append(self)

    def status(self) -> dict:
        return dict(self._state)

    def wait_settled(self, timeout: float) -> bool:
        callback, self.on_wait_settled = self.on_wait_settled, None
        if callback is not None:
            callback(self)
        if self._state.get("phase") == "starting":
            next_state = (
                FakeCoreDeviceController.next_states.pop(0)
                if FakeCoreDeviceController.next_states
                else dict(READY_STATE)
            )
            self._state.update(next_state)
        return self._state.get("ready") is True or self._state.get("phase") == "error"

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        if self.closed or not self._state.get("ready"):
            raise sidecar.MirrorControlError("iPhone USB 控制尚未连接。")
        self.set_calls.append((text, paste))

    def close(self) -> None:
        self.closed = True
        self._state.update(ready=False, phase="stopped", clipboard=False)


class IosClipboardPasteTests(unittest.TestCase):
    def setUp(self) -> None:
        sidecar._close_ios_clipboard_control()
        FakeCoreDeviceController.instances.clear()
        FakeCoreDeviceController.next_states.clear()
        self.fake_mirror = FakeMirror()
        self.patches = [
            mock.patch.object(sidecar, "_MIRROR", self.fake_mirror),
            mock.patch.object(sidecar, "_devices_snapshot", side_effect=lambda: self._snapshot),
            mock.patch.object(sidecar, "has_coredevice_runtime", return_value=True),
            mock.patch.object(sidecar, "IOSCoreDeviceController", side_effect=self._spawn),
            mock.patch.object(sidecar, "_resolve_adb_path", return_value=None),
        ]
        self._snapshot = dict(IPHONE_SNAPSHOT, devices=[dict(d) for d in IPHONE_SNAPSHOT["devices"]])
        for patcher in self.patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        sidecar._close_ios_clipboard_control()

    @staticmethod
    def _spawn(identifier, wait_for_initial_state=True, no_aux=False):
        return FakeCoreDeviceController(identifier, wait_for_initial_state=wait_for_initial_state, no_aux=no_aux)

    def _prewarm(self):
        result = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertEqual(result, {"ready": True})
        self.assertIsNotNone(sidecar._IOS_CLIPBOARD_CONTROL)
        return FakeCoreDeviceController.instances[-1]

    def test_contract_methods_protocol_and_executor_routing(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        block = contract.split("SIDECAR_METHODS = {", 1)[1].split("} as const", 1)[0]
        methods = re.findall(r"\"([a-z][a-z0-9._-]+)\"", block)
        for name in ("ios.clipboard.ensure", "ios.clipboard.paste", "ios.clipboard.stop", "ios.screenshot.capture"):
            self.assertIn(name, methods)
            self.assertIn(name, sidecar.HANDLERS)
        self.assertEqual(sidecar.SIDECAR_PROTOCOL, 21)
        self.assertIn("ios.clipboard.ensure", sidecar._MIRROR_EXECUTOR_METHODS)
        self.assertIn("ios.clipboard.paste", sidecar._CONTROL_METHODS)
        self.assertIn("ios.clipboard.stop", sidecar._CONTROL_METHODS)
        self.assertIn("ios.screenshot.capture", sidecar._CONTROL_METHODS)

    def test_ensure_prewarms_once_and_reuses_ready_session(self) -> None:
        inst = self._prewarm()
        self.assertEqual(inst.identifier, IPHONE_UDID)
        self.assertIs(inst.wait_for_initial_state_arg, False)
        self.assertIs(inst.no_aux_arg, True)
        again = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertEqual(again, {"ready": True})
        self.assertEqual(len(FakeCoreDeviceController.instances), 1)
        self.assertFalse(inst.closed)

    def test_ensure_failure_returns_actionable_message_and_closes_process(self) -> None:
        FakeCoreDeviceController.next_states.append({
            "ready": False,
            "phase": "error",
            "clipboard": False,
            "needsPreparation": True,
            "message": "底层原始文案",
        })
        result = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertFalse(result["ready"])
        self.assertIn("开发者镜像", result["message"])
        self.assertIn("投屏窗口", result["message"])
        self.assertTrue(FakeCoreDeviceController.instances[0].closed)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

        FakeCoreDeviceController.next_states.append({
            "ready": False,
            "phase": "error",
            "clipboard": False,
            "needsPreparation": False,
            "message": "当前手机为 iOS 16.7.16；当前 USB 高级控制需要 iOS 27 或更新。",
        })
        old = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertFalse(old["ready"])
        self.assertIn("iOS 27", old["message"])

    def test_ensure_rejects_non_iphone_switched_or_mirror_active_without_spawning(self) -> None:
        self._snapshot = {
            "activeKey": "android:1",
            "devices": [{"key": "android:1", "kind": "android", "identifier": "SER", "detail": "已连接"}],
        }
        r = sidecar.handle_ios_clipboard_ensure({"deviceKey": "android:1"})
        self.assertFalse(r["ready"])
        self.assertIn("仅支持 iPhone", r["message"])

        self._snapshot = dict(IPHONE_SNAPSHOT, activeKey="iphone:other")
        r = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertFalse(r["ready"])
        self.assertIn("设备已切换", r["message"])

        self._snapshot = dict(IPHONE_SNAPSHOT, devices=[dict(IPHONE_SNAPSHOT["devices"][0])])
        self.fake_mirror._status = {"active": True, "deviceKind": "iphone", "deviceKey": IPHONE_KEY}
        r = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertFalse(r["ready"])
        self.assertIn("投屏期间请在投屏窗口粘贴文字", r["message"])

        with self.assertRaisesRegex(RuntimeError, "设备参数不正确"):
            sidecar.handle_ios_clipboard_ensure({})
        self.assertEqual(FakeCoreDeviceController.instances, [])

    def test_paste_on_warm_session_is_instant_and_logs_no_content_or_id(self) -> None:
        inst = self._prewarm()
        logs: list[str] = []
        with mock.patch.object(sidecar, "_log", side_effect=logs.append):
            result = sidecar.handle_ios_clipboard_paste({
                "deviceKey": IPHONE_KEY,
                "text": "电脑文字🙂",
                "paste": True,
            })
        self.assertEqual(result, {"ok": True})
        self.assertEqual(inst.set_calls, [("电脑文字🙂", True)])
        self.assertEqual(len(FakeCoreDeviceController.instances), 1)
        joined = "\n".join(logs)
        self.assertIn("ios.clipboard paste paste=1 bytes=", joined)
        self.assertNotIn("电脑文字", joined)
        self.assertNotIn(IPHONE_UDID, joined)
        self.assertNotIn(IPHONE_KEY, joined)

    def test_paste_self_heals_when_cached_session_stalled_or_closed(self) -> None:
        first = self._prewarm()
        first._state.update(ready=False, phase="error", clipboard=False)
        result = sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "重连后粘贴"})
        self.assertEqual(result, {"ok": True})
        self.assertTrue(first.closed)
        self.assertEqual(len(FakeCoreDeviceController.instances), 2)
        self.assertEqual(FakeCoreDeviceController.instances[1].set_calls, [("重连后粘贴", True)])

        second = FakeCoreDeviceController.instances[1]
        second.closed = True
        result = sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "进程退出后再贴"})
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(FakeCoreDeviceController.instances), 3)
        self.assertEqual(FakeCoreDeviceController.instances[2].set_calls, [("进程退出后再贴", True)])

    def test_paste_disconnect_retires_broken_controller_so_next_call_reconnects(self) -> None:
        inst = self._prewarm()

        def broken(text: str, *, paste: bool = False) -> None:
            inst.closed = True
            inst._state.update(ready=False, phase="error", clipboard=False)
            raise sidecar.MirrorControlError("iPhone USB 控制连接已断开。")

        inst.set_clipboard = broken  # type: ignore[method-assign]
        with self.assertRaisesRegex(RuntimeError, "连接已断开"):
            sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "不会重放的文字"})
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)
        self.assertTrue(inst.closed)

    def test_stop_during_connect_invalidates_in_flight_session_and_skips_write(self) -> None:
        created: list[FakeCoreDeviceController] = []

        def spawn(identifier, wait_for_initial_state=True, no_aux=False):
            inst = FakeCoreDeviceController(identifier, wait_for_initial_state=wait_for_initial_state)
            inst.on_wait_settled = lambda _c: sidecar.handle_ios_clipboard_stop({})
            created.append(inst)
            return inst

        with mock.patch.object(sidecar, "IOSCoreDeviceController", side_effect=spawn):
            with self.assertRaisesRegex(RuntimeError, "已变化"):
                sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "不应发出的文字"})
        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)
        self.assertEqual(created[0].set_calls, [])
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

    def test_paste_rejects_invalid_payload_empty_text_and_mirror_active(self) -> None:
        for bad_text in (123, None, "a\x00b", "字" * 30000):
            with self.assertRaises(Exception):
                sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": bad_text})
        with self.assertRaisesRegex(RuntimeError, "没有可粘贴的纯文本"):
            sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": ""})
        with self.assertRaisesRegex(RuntimeError, "剪贴板参数不正确"):
            sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "文字", "paste": "yes"})
        self.assertEqual(FakeCoreDeviceController.instances, [])

        self.fake_mirror._status = {"active": True, "deviceKind": "iphone", "deviceKey": IPHONE_KEY}
        with self.assertRaisesRegex(RuntimeError, "投屏期间请在投屏窗口粘贴文字"):
            sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "文字"})
        self.assertEqual(FakeCoreDeviceController.instances, [])

    def test_mirror_start_and_stop_close_resident_session_before_touching_capture(self) -> None:
        inst = self._prewarm()
        sidecar.handle_mirror_start({"deviceKey": IPHONE_KEY, "quality": "1080p"})
        self.assertTrue(inst.closed)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)
        self.assertTrue(self.fake_mirror.status()["active"])

        # 投屏期间手动粘贴被拒绝且不会另起进程。
        with self.assertRaisesRegex(RuntimeError, "投屏期间请在投屏窗口粘贴文字"):
            sidecar.handle_ios_clipboard_paste({"deviceKey": IPHONE_KEY, "text": "投屏中"})
        self.assertEqual(len(FakeCoreDeviceController.instances), 1)

        # 投屏停止后重新预热可用（投屏停止本身不残留旧常驻会话）。
        sidecar.handle_mirror_stop({})
        self.assertFalse(self.fake_mirror.status()["active"])
        inst2 = self._prewarm()
        self.assertFalse(inst2.closed)

        # 显式 stop 回收并返回 stopped=True。
        self.assertEqual(sidecar.handle_ios_clipboard_stop({}), {"stopped": True})
        self.assertTrue(inst2.closed)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)
        self.assertEqual(sidecar.handle_ios_clipboard_stop({}), {"stopped": False})

    def test_devices_select_and_shutdown_close_resident_session(self) -> None:
        inst = self._prewarm()
        provider = mock.Mock()
        provider.select_device.return_value = True
        provider.active_device_key.return_value = IPHONE_KEY
        with (
            mock.patch.object(sidecar, "_PROVIDER", provider),
            mock.patch.object(sidecar, "_bump_media_device_epoch"),
            mock.patch.object(sidecar, "_invalidate_media_cache"),
        ):
            sidecar.handle_devices_select({"key": IPHONE_KEY})
        self.assertTrue(inst.closed)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

        inst2 = self._prewarm()
        with mock.patch.object(sidecar, "_ANDROID_MCP") as mcp:
            sidecar._stop_mirror_for_shutdown()
            self.assertTrue(mcp.configure.called)
        self.assertTrue(inst2.closed)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

    def test_wpd_identifier_only_resolved_on_windows(self) -> None:
        wpd_key = "wpd:iface"
        self._snapshot = {
            "activeKey": wpd_key,
            "devices": [{"key": wpd_key, "kind": "wpd", "identifier": "8", "detail": "WPD", "name": "iPhone"}],
        }
        r = sidecar.handle_ios_clipboard_ensure({"deviceKey": wpd_key})
        self.assertFalse(r["ready"])
        self.assertIn("仅支持 iPhone", r["message"])
        self.assertEqual(FakeCoreDeviceController.instances, [])

        with (
            mock.patch.object(sidecar.sys, "platform", "win32"),
            mock.patch("ios_quicktime_runtime.wpd_usb_identifier", return_value="USB-UDID-9"),
        ):
            r = sidecar.handle_ios_clipboard_ensure({"deviceKey": wpd_key})
            self.assertEqual(r, {"ready": True})
            self.assertEqual(FakeCoreDeviceController.instances[-1].identifier, "USB-UDID-9")



def _tiny_png(width: int = 1206, height: int = 2622) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00" + b"\x00" * 20
    )


class FakeShotController:
    instances: list["FakeShotController"] = []

    def __init__(self, identifier, wait_for_initial_state=True, no_aux=False) -> None:
        self.identifier = identifier
        self.no_aux_arg = no_aux
        self.closed = False
        self.shot_calls = 0
        self.on_shot = None
        self._png = _tiny_png()
        self._state = {
            "ready": True,
            "phase": "connected",
            "clipboard": True,
            "message": "iPhone USB 控制已连接。",
            "needsPreparation": False,
        }
        FakeShotController.instances.append(self)

    def status(self) -> dict:
        return dict(self._state)

    def wait_settled(self, timeout: float) -> bool:
        return True

    def screenshot_capture(self) -> bytes:
        if self.closed or not self._state.get("ready"):
            raise sidecar.MirrorControlError("iPhone USB 控制尚未连接。")
        self.shot_calls += 1
        if self.on_shot is not None:
            self.on_shot(self)
        return self._png

    def close(self) -> None:
        self.closed = True
        self._state.update(ready=False, phase="stopped", clipboard=False)


class IosScreenshotCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        sidecar._close_ios_clipboard_control()
        FakeShotController.instances.clear()
        self._prev_keys = set(sidecar._PREVIEWS.keys())
        self.fake_mirror = FakeMirror()
        self._snapshot = dict(IPHONE_SNAPSHOT, devices=[dict(d) for d in IPHONE_SNAPSHOT["devices"]])
        self.patches = [
            mock.patch.object(sidecar, "_MIRROR", self.fake_mirror),
            mock.patch.object(sidecar, "_devices_snapshot", side_effect=lambda: self._snapshot),
            mock.patch.object(sidecar, "has_coredevice_runtime", return_value=True),
            mock.patch.object(sidecar, "IOSCoreDeviceController", side_effect=FakeShotController),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        sidecar._close_ios_clipboard_control()
        for token in list(sidecar._PREVIEWS.keys()):
            if token not in self._prev_keys:
                sidecar.handle_media_release_preview({"token": token})

    def test_screenshot_reuses_prewarmed_session_and_releases_preview_file(self) -> None:
        pre = sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        self.assertEqual(pre, {"ready": True})
        inst = FakeShotController.instances[0]
        with mock.patch.object(sidecar, "_log") as log_mock:
            result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 1)
        self.assertEqual(inst.shot_calls, 1)
        self.assertFalse(inst.closed)
        self.assertEqual(result["width"], 1206)
        self.assertEqual(result["height"], 2622)
        self.assertEqual(result["size"], len(_tiny_png()))
        shot_path = Path(result["path"])
        self.assertTrue(shot_path.is_file())
        self.assertEqual(shot_path.read_bytes(), _tiny_png())
        logged = " ".join(str(call.args[0]) for call in log_mock.call_args_list)
        self.assertIn("ios.screenshot capture bytes=", logged)
        self.assertNotIn(IPHONE_UDID, logged)
        self.assertNotIn(str(shot_path), logged)

        sidecar.handle_media_release_preview({"token": result["token"]})
        self.assertFalse(shot_path.exists())

    def test_screenshot_connects_on_demand_without_prewarm(self) -> None:
        result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 1)
        self.assertTrue(Path(result["path"]).is_file())

    def test_screenshot_guards_non_iphone_and_mirror(self) -> None:
        self._snapshot = {
            "activeKey": "harmony:1",
            "devices": [{"key": "harmony:1", "kind": "harmony", "identifier": "h1", "name": "H"}],
        }
        with self.assertRaisesRegex(RuntimeError, "仅支持 iPhone"):
            sidecar.handle_ios_screenshot_capture({"deviceKey": "harmony:1"})

        self._snapshot = dict(IPHONE_SNAPSHOT)
        self.fake_mirror = FakeMirror(active=True)
        with mock.patch.object(sidecar, "_MIRROR", self.fake_mirror):
            with self.assertRaisesRegex(RuntimeError, "投屏期间请在投屏窗口截图"):
                sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(FakeShotController.instances, [])

    def test_screenshot_backlight_off_keeps_live_session_for_next_press(self) -> None:
        def raise_backlight(inst):
            raise CoreDeviceMcpError("backlight_off")

        sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        inst = FakeShotController.instances[0]
        inst.on_shot = raise_backlight
        with self.assertRaisesRegex(RuntimeError, "点亮 iPhone 屏幕"):
            sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertIs(sidecar._IOS_CLIPBOARD_CONTROL, inst)
        self.assertFalse(inst.closed)
        inst.on_shot = None
        result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertTrue(Path(result["path"]).is_file())
        self.assertEqual(len(FakeShotController.instances), 1)

    def test_screenshot_timeout_with_broken_channel_retires_cache(self) -> None:
        def break_and_timeout(inst):
            inst.closed = True
            inst._state.update(ready=False, phase="error")
            raise CoreDeviceMcpError("timeout")

        # 非复用新会话发生 timeout 时不重试，直接退役缓存并报超时。
        orig_init = FakeShotController.__init__

        def init_with_timeout(self_ctrl, identifier, wait_for_initial_state=True, no_aux=False):
            orig_init(self_ctrl, identifier, wait_for_initial_state=wait_for_initial_state, no_aux=no_aux)
            self_ctrl.on_shot = break_and_timeout

        with mock.patch.object(FakeShotController, "__init__", init_with_timeout):
            with self.assertRaisesRegex(RuntimeError, "截图超时"):
                sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 1)
        self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

        result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(Path(result["path"]).is_file())

    def test_screenshot_reused_timeout_retries_once_and_recovers(self) -> None:
        def timeout_once(inst):
            if inst is first:
                raise CoreDeviceMcpError("timeout")

        sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        first = FakeShotController.instances[0]
        first.on_shot = timeout_once
        with mock.patch.object(sidecar, "_log") as log_mock:
            result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(first.closed)
        self.assertEqual(result["width"], 1206)
        logged = " ".join(str(call.args[0]) for call in log_mock.call_args_list)
        self.assertIn("ios.screenshot stale_session_retry", logged)

    def test_screenshot_reused_mirror_error_retries_except_hard_timeout(self) -> None:
        def broken_pipe(inst):
            if inst is first:
                raise sidecar.MirrorControlError("iPhone USB 控制连接已断开。")

        sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        first = FakeShotController.instances[0]
        first.on_shot = broken_pipe
        result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(first.closed)
        self.assertTrue(Path(result["path"]).is_file())

        # 桥接层 10s 硬超时不重放，避免超过主进程预算。
        hard_msg = sidecar.error_message_for_code("TimeoutError")
        second = FakeShotController.instances[1]

        def hard_timeout(inst):
            inst._state.update(ready=False, phase="error")
            raise sidecar.MirrorControlError(hard_msg)

        second.on_shot = hard_timeout
        with self.assertRaisesRegex(RuntimeError, "重新连接"):
            sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(second.closed)

    def test_retire_helpers_release_clipboard_lock_before_closing(self) -> None:
        for fn in (sidecar._retire_ios_clipboard_control_if_broken, sidecar._force_retire_ios_clipboard_control):
            with self.subTest(fn=fn.__name__):
                sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
                inst = FakeShotController.instances[-1]
                if fn is sidecar._retire_ios_clipboard_control_if_broken:
                    inst._state.update(ready=False, phase="error")
                lock_states: list[bool] = []
                orig_close = inst.close

                def checked_close(_orig=orig_close, _states=lock_states):
                    _states.append(sidecar._IOS_CLIPBOARD_LOCK.locked())
                    _orig()

                inst.close = checked_close
                fn(inst)
                self.assertEqual(lock_states, [False])
                self.assertIsNone(sidecar._IOS_CLIPBOARD_CONTROL)

    def test_screenshot_stale_session_retries_once_and_succeeds(self) -> None:
        def stale_fail(inst):
            if inst is first:
                raise CoreDeviceMcpError("ios_capture_unavailable")

        sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        first = FakeShotController.instances[0]
        first.on_shot = stale_fail
        with mock.patch.object(sidecar, "_log") as log_mock:
            result = sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(first.closed)
        second = FakeShotController.instances[1]
        self.assertIs(sidecar._IOS_CLIPBOARD_CONTROL, second)
        self.assertFalse(second.closed)
        self.assertEqual(result["width"], 1206)
        self.assertEqual(result["height"], 2622)
        self.assertEqual(Path(result["path"]).read_bytes(), _tiny_png())
        logged = " ".join(str(call.args[0]) for call in log_mock.call_args_list)
        self.assertIn("ios.screenshot stale_session_retry", logged)
        self.assertNotIn(IPHONE_UDID, logged)

    def test_screenshot_stale_session_stops_after_single_retry(self) -> None:
        def always_unavailable(inst):
            raise CoreDeviceMcpError("ios_capture_unavailable")

        sidecar.handle_ios_clipboard_ensure({"deviceKey": IPHONE_KEY})
        first = FakeShotController.instances[0]
        first.on_shot = always_unavailable
        orig_init = FakeShotController.__init__

        def init_with_fail(self_ctrl, identifier, wait_for_initial_state=True, no_aux=False):
            orig_init(self_ctrl, identifier, wait_for_initial_state=wait_for_initial_state, no_aux=no_aux)
            self_ctrl.on_shot = always_unavailable

        with mock.patch.object(FakeShotController, "__init__", init_with_fail):
            with self.assertRaisesRegex(RuntimeError, "开发者镜像"):
                sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        self.assertEqual(len(FakeShotController.instances), 2)
        self.assertTrue(first.closed)
        self.assertEqual(FakeShotController.instances[0].shot_calls, 1)
        self.assertEqual(FakeShotController.instances[1].shot_calls, 1)

    def test_screenshot_switch_device_during_capture_discards_result(self) -> None:
        def switch_mid_shot(inst):
            self._snapshot = {
                "activeKey": "android:x",
                "devices": [{"key": "android:x", "kind": "android", "identifier": "s2", "name": "A"}],
            }

        inst = FakeShotController("placeholder")
        FakeShotController.instances.clear()
        with sidecar._IOS_CLIPBOARD_LOCK:
            sidecar._IOS_CLIPBOARD_CONTROL = inst
            sidecar._IOS_CLIPBOARD_DEVICE_KEY = IPHONE_KEY
            sidecar._IOS_CLIPBOARD_EPOCH += 1
        inst.on_shot = switch_mid_shot
        with self.assertRaisesRegex(RuntimeError, "设备已切换"):
            sidecar.handle_ios_screenshot_capture({"deviceKey": IPHONE_KEY})
        new_tokens = [t for t in sidecar._PREVIEWS if t not in self._prev_keys]
        self.assertEqual(new_tokens, [])


if __name__ == "__main__":
    unittest.main()
