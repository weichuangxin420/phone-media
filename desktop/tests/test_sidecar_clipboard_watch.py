"""无投屏 Android 剪贴板 watch.set 的 sidecar 契约与校验测试。"""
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


class FakeWatch:
    def __init__(self, session_id: str = "clip-1", identifier: str = "serial-secret") -> None:
        self.session_id = session_id
        self.identifier = identifier
        self.active = True
        self.calls: list[tuple[str, bool]] = []

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        self.calls.append((text, paste))


SNAPSHOT = {
    "activeKey": "android:test",
    "devices": [
        {
            "key": "android:test",
            "kind": "android",
            "identifier": "serial-secret",
            "detail": "USB 调试已连接",
        }
    ],
}


class ClipboardWatchSetTests(unittest.TestCase):
    def _call(self, watch: FakeWatch | None, params: dict, snapshot: dict = SNAPSHOT) -> dict:
        with (
            mock.patch.object(sidecar, "_CLIPBOARD_WATCH", watch),
            mock.patch.object(sidecar, "_devices_snapshot", return_value=snapshot),
        ):
            return sidecar.handle_clipboard_watch_set(params)

    def test_contract_and_handler_registration(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        block = contract.split("SIDECAR_METHODS = {", 1)[1].split("} as const", 1)[0]
        self.assertIn("clipboard.watch.set", re.findall(r'"([a-z][a-z0-9._-]+)"', block))
        self.assertIn('"pmd:paste-clipboard-to-device"', contract)
        self.assertIn("pasteClipboardToDevice", contract)
        self.assertIn("clipboard.watch.set", sidecar.HANDLERS)

    def test_set_pastes_text_and_logs_without_content_or_identifier(self) -> None:
        watch = FakeWatch()
        with mock.patch.object(sidecar, "_log") as log:
            result = self._call(watch, {
                "deviceKey": "android:test",
                "sessionId": "clip-1",
                "text": "电脑文字🙂",
                "paste": True,
            })
        self.assertEqual(result, {"ok": True})
        self.assertEqual(watch.calls, [("电脑文字🙂", True)])
        logged = " ".join(str(call.args[0]) for call in log.call_args_list)
        self.assertIn("clipboard.watch set paste=1 bytes=", logged)
        self.assertNotIn("电脑文字", logged)
        self.assertNotIn("serial-secret", logged)
        self.assertNotIn("android:test", logged)

    def test_rejects_missing_watch_mismatched_session_and_device(self) -> None:
        params = {"deviceKey": "android:test", "sessionId": "clip-1", "text": "文字", "paste": True}
        with self.assertRaisesRegex(RuntimeError, "尚未启动"):
            self._call(None, params)

        watch = FakeWatch()
        with self.assertRaisesRegex(RuntimeError, "会话已失效"):
            self._call(watch, {**params, "sessionId": "clip-2"})
        self.assertEqual(watch.calls, [])

        watch = FakeWatch(identifier="other-device")
        with self.assertRaisesRegex(RuntimeError, "设备已切换"):
            self._call(watch, params)
        self.assertEqual(watch.calls, [])

    def test_rejects_invalid_payload_and_inactive_device(self) -> None:
        watch = FakeWatch()
        params = {"deviceKey": "android:test", "sessionId": "clip-1", "text": "文字", "paste": True}
        with self.assertRaisesRegex(RuntimeError, "文字格式不正确"):
            self._call(watch, {**params, "text": 123})
        with self.assertRaisesRegex(RuntimeError, "剪贴板参数不正确"):
            self._call(watch, {**params, "paste": "yes"})
        other_snapshot = {**SNAPSHOT, "activeKey": "android:other"}
        with self.assertRaisesRegex(RuntimeError, "设备已切换"):
            self._call(watch, params, other_snapshot)
        self.assertEqual(watch.calls, [])

    def test_missing_identifier_or_wrong_kind_is_rejected(self) -> None:
        watch = FakeWatch()
        params = {"deviceKey": "android:test", "sessionId": "clip-1", "text": "文字", "paste": False}
        for device, message in (
            ({**SNAPSHOT["devices"][0], "kind": "iphone"}, "只有 Android 设备"),
            ({**SNAPSHOT["devices"][0], "identifier": ""}, "无法识别当前 Android 设备"),
        ):
            snapshot = {"activeKey": "android:test", "devices": [device]}
            with self.assertRaisesRegex(RuntimeError, message):
                self._call(watch, params, snapshot)
        self.assertEqual(watch.calls, [])


if __name__ == "__main__":
    unittest.main()
