"""未投屏 HarmonyOS 剪贴板粘贴与截屏离线单测。

不连接真实手机：替换 sidecar 的 MirrorManager、设备快照、HDC 路径发现与 subprocess.run，
验证独立单线程执行池、首选 testhelper 剪贴板整段秒贴及 rc=0 报错门控、老固件与精确 "--"
自动回退 uitest uiInput text（含 "help" 拆段）、已写剪贴板时不重放回退、file send /
shell 建连失败 / 超时远端清理、非阻塞锁、总超时预算、输入校验、错误归因及脱敏日志。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "desktop" / "src" / "shared" / "contract.ts"
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import sidecar  # noqa: E402
from mirror_control import MirrorControlError  # noqa: E402

HARMONY_KEY = "harmony:SECRET-HOS-1"
HARMONY_ID = "SECRET-HOS-SERIAL-123456"
FAKE_HDC = Path("/opt/fake-sdk/toolchains/hdc")
PASTEBOARD_OK = (
    f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\n"
    "Pasteboard text set successfully.\n"
    f"{sidecar._HARMONY_TESTHELPER_RC_PREFIX}0"
)
UITEST_OK = f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\nNo Error"

HARMONY_SNAPSHOT = {
    "activeKey": HARMONY_KEY,
    "devices": [
        {
            "key": HARMONY_KEY,
            "kind": "harmony",
            "identifier": HARMONY_ID,
            "detail": "HarmonyOS · HDC USB 调试已连接",
            "name": "HUAWEI Mate",
        },
    ],
}


class _FakeMirror:
    def __init__(self, active: bool = False) -> None:
        self._active = active

    def status(self) -> dict:
        return {"active": self._active}


def _completed(args: list[str], returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout, stderr=stderr)


class HarmonyScreenCaptureTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.preview_dir = Path(temp.name)
        self.stop = self.enterContext(mock.patch.object(sidecar, "_STOP", threading.Event()))
        self.enterContext(mock.patch.object(sidecar, "PREVIEW_DIR", self.preview_dir))
        self.snapshot = self.enterContext(mock.patch.object(sidecar, "_devices_snapshot", return_value=HARMONY_SNAPSHOT))
        self.enterContext(mock.patch.object(sidecar, "_resolve_harmony_hdc_path", return_value=FAKE_HDC))
        self.run = self.enterContext(mock.patch.object(sidecar.subprocess, "run"))

    def capture(self) -> dict:
        return sidecar.handle_device_capture_screen({"deviceKey": HARMONY_KEY})

    def assert_cleaned(self) -> None:
        commands = [call.args[0] for call in self.run.call_args_list]
        for command in commands:
            self.assertEqual(command[:3], [str(FAKE_HDC), "-t", HARMONY_ID])
        self.assertIn("uitest screenCap -p", commands[0][4])
        path = commands[0][4].split("screenCap -p ")[1].split()[0]
        self.assertRegex(path, r"^/data/local/tmp/pmd-screen-[0-9a-f]{24}\.png$")
        self.assertEqual(commands[-1][3:], ["shell", f"rm -f {path} && echo {sidecar._HARMONY_REMOTE_REMOVED_MARKER}"])
        self.assertEqual(list(self.preview_dir.iterdir()), [])

    def test_reject_offline_unauthorized_or_switched_before_capture(self) -> None:
        for detail in ("HDC Offline", "等待 USB 调试授权", "HDC Unknown"):
            device = dict(HARMONY_SNAPSHOT["devices"][0], detail=detail)
            self.snapshot.return_value = dict(HARMONY_SNAPSHOT, devices=[device])
            with self.assertRaises(RuntimeError):
                self.capture()
        self.snapshot.return_value = dict(HARMONY_SNAPSHOT, activeKey=None)
        with self.assertRaisesRegex(RuntimeError, "切换"):
            self.capture()
        self.run.assert_not_called()

    def test_dispatch_uses_separate_pool_and_counts_waiting_time(self) -> None:
        params = {"deviceKey": HARMONY_KEY, "_screenDeadline": 99999, "expiresAtMs": 105000}
        with (
            mock.patch.object(sidecar, "_HARMONY_SCREEN_EXECUTOR") as shots,
            mock.patch.object(sidecar, "_EXECUTOR") as media,
            mock.patch.object(sidecar.time, "time", return_value=100),
            mock.patch.object(sidecar.time, "monotonic", return_value=200) as clock,
        ):
            sidecar._dispatch_line(json.dumps({"id": 1, "method": "device.capture-screen", "params": params}))
            media.submit.assert_not_called()
            shots.submit.assert_called_once()
            handler, request, method, queued = shots.submit.call_args.args
            self.assertEqual(queued["_screenDeadline"], 205)
            clock.return_value = 206
            with mock.patch.object(sidecar, "_fail") as failed:
                handler(request, method, queued)
            self.assertIn("超时", failed.call_args.args[1])
            self.run.assert_not_called()
            self.snapshot.assert_not_called()

    def test_expired_or_stopped_capture_never_executes_hdc(self) -> None:
        for expires in (0, "invalid", True, int(time.time() * 1000) - 1):
            with self.assertRaises(RuntimeError):
                sidecar.handle_device_capture_screen({"deviceKey": HARMONY_KEY, "expiresAtMs": expires})
        self.stop.set()
        with self.assertRaisesRegex(RuntimeError, "退出"):
            self.capture()
        self.run.assert_not_called()

    def test_shutdown_waits_for_cleanup_and_does_not_publish_late_preview(self) -> None:
        png = (REPO_ROOT / "assets/app-icon.png").read_bytes()
        for stage in ("capture", "recv"):
            self.run.reset_mock()
            self.stop.clear()
            started = threading.Event()
            resume = threading.Event()
            cleaned = threading.Event()
            def run(command, **kwargs):
                if command[4].startswith("rm -f"):
                    cleaned.set()
                    return _completed(command, stdout=sidecar._HARMONY_REMOTE_REMOVED_MARKER)
                if (stage == "recv") == (command[3] == "file"):
                    started.set()
                    self.assertTrue(resume.wait(3))
                if command[3] == "file":
                    Path(command[6]).write_bytes(png)
                return _completed(command, stdout=f"__PMD_SCREEN_SIZE__={len(png)}")
            self.run.side_effect = run
            with ThreadPoolExecutor(max_workers=2) as workers:
                capture = workers.submit(self.capture)
                self.assertTrue(started.wait(2))
                stop = workers.submit(sidecar._stop_harmony_capture_for_shutdown)
                try:
                    self.assertTrue(self.stop.wait(2))
                    self.assertFalse(stop.done())
                finally:
                    resume.set()
                stop.result(timeout=2)
                self.assertTrue(cleaned.is_set())
                with self.assertRaisesRegex(RuntimeError, "退出"):
                    capture.result(timeout=2)
            self.assertEqual(self.run.call_count, 2 if stage == "capture" else 3)
            self.assert_cleaned()

    def test_no_transfer_if_command_failed_or_size_invalid(self) -> None:
        for output in (
            "[Fail]" + HARMONY_ID + "\n__PMD_SCREEN_SIZE__=32",
            "uitest: not found", "ScreenCap saved", "__PMD_SCREEN_SIZE__=0",
            f"__PMD_SCREEN_SIZE__={sidecar.MAX_SCREENSHOT_BYTES + 1}",
        ):
            self.run.reset_mock()
            self.run.side_effect = [_completed([], stdout=output), _completed([], stdout=sidecar._HARMONY_REMOTE_REMOVED_MARKER)]
            with self.assertRaises(RuntimeError) as failure:
                self.capture()
            self.assertNotIn(HARMONY_ID, str(failure.exception))
            self.assertEqual(self.run.call_count, 2)
            self.assert_cleaned()

    def test_partial_corrupt_or_timed_out_transfer_releases_both_files(self) -> None:
        for case in ("partial", "corrupt", "timeout", "fail"):
            def run(command, **kwargs):
                if command[3] == "file":
                    self.assertEqual(command[4], "recv")
                    Path(command[6]).write_bytes(b"bad" if case == "partial" else b"not png")
                    if case == "timeout":
                        raise subprocess.TimeoutExpired(command, 10)
                    return _completed(command, stdout="[Fail]" if case == "fail" else "")
                if command[4].startswith("rm -f"):
                    return _completed(command, stdout=sidecar._HARMONY_REMOTE_REMOVED_MARKER)
                return _completed(command, stdout="__PMD_SCREEN_SIZE__=7")

            self.run.reset_mock()
            self.run.side_effect = run
            with self.assertRaises(RuntimeError):
                self.capture()
            self.assert_cleaned()

    def test_discard_after_device_switch_even_if_key_is_restored(self) -> None:
        png = (REPO_ROOT / "assets" / "app-icon.png").read_bytes()

        def run(command, **kwargs):
            if command[3] == "file":
                Path(command[6]).write_bytes(png)
            elif command[4].startswith("rm -f"):
                return _completed(command, stdout=sidecar._HARMONY_REMOTE_REMOVED_MARKER)
            return _completed(command, stdout=f"__PMD_SCREEN_SIZE__={len(png)}")

        self.run.side_effect = run
        with mock.patch.object(sidecar, "_media_device_epoch", side_effect=[1, 3]):
            with self.assertRaisesRegex(RuntimeError, "切换"):
                self.capture()
        self.assert_cleaned()


class HarmonyClipboardPasteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.logs: list[str] = []

    def _run_with_fakes(
        self,
        params: dict,
        *,
        snapshot: dict | None = None,
        mirror_active: bool = False,
        hdc_path: Path | None = FAKE_HDC,
        run_side_effect=None,
    ):
        captured: list[dict] = []

        def fake_run(cmd, **kwargs):
            record: dict = {"cmd": list(cmd), "kwargs": dict(kwargs)}
            if len(cmd) >= 6 and cmd[3] == "file" and cmd[4] == "send":
                local_file = Path(cmd[5])
                record["local_exists"] = local_file.exists()
                if local_file.exists():
                    record["payload"] = local_file.read_bytes()
            captured.append(record)
            if run_side_effect is not None:
                return run_side_effect(cmd, record, len(captured))
            if len(cmd) >= 5 and cmd[3] == "file" and cmd[4] == "send":
                return _completed(cmd, 0, "FileTransfer finish")
            if cmd[3:] == ["shell", "uitest uiInput keyEvent 2072 2038"]:
                return _completed(cmd, 0, "No Error")
            return _completed(cmd, 0, PASTEBOARD_OK)

        snap = HARMONY_SNAPSHOT if snapshot is None else snapshot
        with (
            mock.patch.object(sidecar, "_MIRROR", _FakeMirror(active=mirror_active)),
            mock.patch.object(sidecar, "_devices_snapshot", return_value=snap),
            mock.patch.object(sidecar, "_resolve_harmony_hdc_path", return_value=hdc_path)
            if hdc_path is not None
            else mock.patch.object(
                sidecar,
                "_resolve_harmony_hdc_path",
                side_effect=RuntimeError("未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"),
            ),
            mock.patch.object(sidecar.subprocess, "run", side_effect=fake_run),
            mock.patch.object(sidecar, "_log", side_effect=self.logs.append),
        ):
            result = sidecar.handle_harmony_clipboard_paste(params)
        return result, captured

    def test_contract_and_sidecar_registration(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        self.assertIn('harmonyClipboardPaste: "harmony.clipboard.paste"', contract)
        self.assertIn("harmony.clipboard.paste", sidecar.HANDLERS)
        self.assertIs(sidecar.HANDLERS["harmony.clipboard.paste"], sidecar.handle_harmony_clipboard_paste)
        self.assertNotIn("harmony.clipboard.paste", sidecar._CONTROL_METHODS)
        self.assertIn("harmony.clipboard.paste", sidecar._HARMONY_CLIPBOARD_EXECUTOR_METHODS)

    def test_pasteboard_primary_path_url_utf8_and_redacted_log(self) -> None:
        cases = [
            "https://mobile.yangkeduo.com/goods.html?goods_id=991759644807&a=1",
            "你好 鸿蒙 'single' \"double\" $HOME `id` ; & |\r\n第二行\n",
            "help",
        ]
        for secret_text in cases:
            with self.subTest(text=secret_text[:12]):
                self.logs.clear()
                result, captured = self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": secret_text})
                self.assertEqual(result, {"ok": True})
                self.assertEqual(len(captured), 3)

                send_call, shell_call, key_call = captured
                self.assertEqual(send_call["cmd"][:5], [str(FAKE_HDC), "-t", HARMONY_ID, "file", "send"])
                self.assertTrue(send_call["local_exists"])
                self.assertEqual(send_call["payload"], secret_text.encode("utf-8"))
                self.assertIs(send_call["kwargs"]["stdin"], subprocess.DEVNULL)
                local_temp_path = send_call["cmd"][5]
                remote_path = send_call["cmd"][6]
                self.assertFalse(os.path.exists(local_temp_path))
                self.assertRegex(remote_path, r"^/data/local/tmp/pmd-paste-[0-9a-f]{12}\.txt$")

                self.assertEqual(shell_call["cmd"][:4], [str(FAKE_HDC), "-t", HARMONY_ID, "shell"])
                shell_cmd = shell_call["cmd"][4]
                self.assertIn(f"trap 'rm -f {remote_path}' EXIT;", shell_cmd)
                self.assertIn(f"t=$(cat {remote_path} && printf x) || exit 1;", shell_cmd)
                self.assertIn(f"rm -f {remote_path};", shell_cmd)
                self.assertIn(f"printf '%s\\n' {sidecar._HARMONY_REMOTE_REMOVED_MARKER};", shell_cmd)
                self.assertIn('t=${t%x}; ', shell_cmd)
                self.assertIn('testhelper set-pastedata "$t";', shell_cmd)
                self.assertIn(f"printf '%s%d\\n' {sidecar._HARMONY_TESTHELPER_RC_PREFIX} \"$?\";", shell_cmd)
                self.assertNotIn("out=$(testhelper", shell_cmd)
                self.assertNotIn('testhelper set-pastedata "$t" && uitest', shell_cmd)
                self.assertNotIn("testhelper set-pastedata \"$t\" |", shell_cmd)
                self.assertIn(sidecar._HARMONY_NO_TESTHELPER_MARKER, shell_cmd)
                self.assertEqual(key_call["cmd"][3:], ["shell", "uitest uiInput keyEvent 2072 2038"])

                self.assertEqual(len(self.logs), 1)
                log_line = self.logs[0]
                self.assertIn("mode=pasteboard", log_line)
                self.assertIn(f"bytes={len(secret_text.encode('utf-8'))}", log_line)
                self.assertIn("chunks=1", log_line)
                self.assertNotIn("你好", log_line)
                self.assertNotIn("991759644807", log_line)
                self.assertNotIn("help", log_line)
                self.assertNotIn(HARMONY_ID, log_line)

    def test_testhelper_rc0_error_does_not_misattribute_missing_uitest_or_fallback(self) -> None:
        failure_cases = (
            (
                "nonzero_rc",
                f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\n"
                "Error: Invalid arguments. Usage: testhelper set-pastedata <text>\n"
                f"{sidecar._HARMONY_TESTHELPER_RC_PREFIX}1\n",
            ),
            (
                "rc0_missing_success",
                f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\n"
                f"{sidecar._HARMONY_TESTHELPER_RC_PREFIX}0\n",
            ),
        )
        for label, step1_out in failure_cases:
            with self.subTest(label=label):
                self.logs.clear()
                calls: list[list[str]] = []

                def side_effect(cmd, _rec, idx, _out=step1_out):
                    calls.append(list(cmd))
                    if idx == 1:
                        return _completed(cmd, 0, "FileTransfer finish")
                    return _completed(cmd, 0, _out)

                with self.assertRaises(RuntimeError) as ctx:
                    self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "secret"}, run_side_effect=side_effect)
                self.assertEqual(len(calls), 2)
                self.assertIn("向鸿蒙设备粘贴文字失败", str(ctx.exception))
                self.assertNotIn("uitest", str(ctx.exception))
                self.assertEqual(len(self.logs), 1)
                self.assertIn("harmony.clipboard paste failed mode=pasteboard class=RuntimeError", self.logs[0])
                self.assertNotIn("secret", self.logs[0])
                self.assertNotIn(HARMONY_ID, self.logs[0])

        self.logs.clear()

        def inaccessible_side_effect(cmd, _rec, idx):
            if idx == 1:
                return _completed(cmd, 0, "FileTransfer finish")
            return _completed(
                cmd,
                0,
                f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\ntesthelper: inaccessible or not found\n{sidecar._HARMONY_TESTHELPER_RC_PREFIX}127\n",
            )

        result, captured = self._run_with_fakes(
            {"deviceKey": HARMONY_KEY, "text": "hello"},
            run_side_effect=lambda cmd, rec, idx: (
                inaccessible_side_effect(cmd, rec, idx)
                if idx <= 2
                else (_completed(cmd, 0, "FileTransfer finish") if idx == 3 else _completed(cmd, 0, UITEST_OK))
            ),
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(captured), 4)
        self.assertIn("mode=uitest_text", self.logs[0])

    def test_double_dash_bypasses_pasteboard_and_uses_uitest_text(self) -> None:
        def side_effect(cmd, _rec, idx):
            if idx == 1:
                return _completed(cmd, 0, "FileTransfer finish")
            return _completed(cmd, 0, UITEST_OK)

        result, captured = self._run_with_fakes(
            {"deviceKey": HARMONY_KEY, "text": "--"},
            run_side_effect=side_effect,
        )
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["payload"], b"--")
        self.assertIn('uitest uiInput text "$t"', captured[1]["cmd"][4])
        self.assertIn("mode=uitest_text", self.logs[0])
        self.assertIn("chunks=1", self.logs[0])

    def test_fallback_to_uitest_text_when_testhelper_missing_or_unsupported(self) -> None:
        self.assertEqual(sidecar._harmony_paste_chunks("help"), ("he", "lp"))
        for single in ("please help me", "HELP", "--help", " help "):
            self.assertEqual(sidecar._harmony_paste_chunks(single), (single,))

        unsupported_outputs = [
            f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\n{sidecar._HARMONY_NO_TESTHELPER_MARKER}",
            f"{sidecar._HARMONY_REMOTE_REMOVED_MARKER}\nError: Operation is not supported. Pasteboard is not supported on this device.",
        ]
        for first_out in unsupported_outputs:
            with self.subTest(output=first_out[:24]):
                self.logs.clear()

                def side_effect(cmd, _rec, idx, _first=first_out):
                    if len(cmd) >= 5 and cmd[3] == "file" and cmd[4] == "send":
                        return _completed(cmd, 0, "FileTransfer finish")
                    if idx == 2:
                        return _completed(cmd, 0, _first)
                    return _completed(cmd, 0, UITEST_OK)

                result, captured = self._run_with_fakes(
                    {"deviceKey": HARMONY_KEY, "text": "help"},
                    run_side_effect=side_effect,
                )
                self.assertEqual(result, {"ok": True})
                self.assertEqual(len(captured), 6)
                self.assertEqual(captured[2]["payload"], b"he")
                self.assertEqual(captured[4]["payload"], b"lp")
                self.assertIn('uitest uiInput text "$t"', captured[3]["cmd"][4])
                self.assertIn('uitest uiInput text "$t"', captured[5]["cmd"][4])
                self.assertIn("mode=uitest_text", self.logs[0])
                self.assertIn("chunks=2", self.logs[0])
                self.assertNotIn("help", self.logs[0])

    def test_no_fallback_replay_after_pasteboard_already_set(self) -> None:
        calls: list[list[str]] = []

        def side_effect(cmd, _rec, idx):
            calls.append(list(cmd))
            if idx == 1:
                return _completed(cmd, 0, "FileTransfer finish")
            if idx == 2:
                return _completed(cmd, 0, PASTEBOARD_OK)
            return _completed(cmd, 1, "[Fail] keyEvent failed")

        with self.assertRaisesRegex(RuntimeError, "向鸿蒙设备粘贴文字失败"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"}, run_side_effect=side_effect)
        self.assertEqual(len(calls), 3)
        self.assertIn("harmony.clipboard paste failed mode=pasteboard", self.logs[0])

    def test_no_fallback_when_keyevent_missing_no_error(self) -> None:
        calls: list[list[str]] = []

        def side_effect(cmd, _rec, idx):
            calls.append(list(cmd))
            if idx == 1:
                return _completed(cmd, 0, "FileTransfer finish")
            if idx == 2:
                return _completed(cmd, 0, PASTEBOARD_OK)
            return _completed(cmd, 0, "")

        with self.assertRaisesRegex(RuntimeError, "向鸿蒙设备粘贴文字失败"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"}, run_side_effect=side_effect)
        self.assertEqual(len(calls), 3)
        self.assertIn("harmony.clipboard paste failed mode=pasteboard", self.logs[0])

    def test_validation_guards(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": ""})
        self.assertEqual(str(ctx.exception), "电脑剪贴板没有可粘贴的纯文本。")

        for bad_text in (None, 123, "a\x00b", "x" * (64 * 1024 + 1)):
            with self.assertRaises(MirrorControlError):
                self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": bad_text})

        with self.assertRaisesRegex(RuntimeError, "投屏期间"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "ok"}, mirror_active=True)

        with self.assertRaisesRegex(RuntimeError, "设备已切换"):
            self._run_with_fakes(
                {"deviceKey": HARMONY_KEY, "text": "ok"},
                snapshot={"activeKey": "harmony:other", "devices": HARMONY_SNAPSHOT["devices"]},
            )

        with self.assertRaisesRegex(RuntimeError, "已经断开"):
            self._run_with_fakes(
                {"deviceKey": HARMONY_KEY, "text": "ok"},
                snapshot={"activeKey": HARMONY_KEY, "devices": []},
            )

        with self.assertRaisesRegex(RuntimeError, "不是 HarmonyOS"):
            self._run_with_fakes(
                {"deviceKey": "android:a1", "text": "ok"},
                snapshot={
                    "activeKey": "android:a1",
                    "devices": [{"key": "android:a1", "kind": "android", "identifier": "a1", "detail": "在线"}],
                },
            )

        with self.assertRaisesRegex(RuntimeError, "离线"):
            self._run_with_fakes(
                {"deviceKey": HARMONY_KEY, "text": "ok"},
                snapshot={
                    "activeKey": HARMONY_KEY,
                    "devices": [
                        {
                            "key": HARMONY_KEY,
                            "kind": "harmony",
                            "identifier": HARMONY_ID,
                            "detail": "HarmonyOS · HDC Offline",
                        }
                    ],
                },
            )

        with self.assertRaisesRegex(RuntimeError, "授权"):
            self._run_with_fakes(
                {"deviceKey": HARMONY_KEY, "text": "ok"},
                snapshot={
                    "activeKey": HARMONY_KEY,
                    "devices": [
                        {
                            "key": HARMONY_KEY,
                            "kind": "harmony",
                            "identifier": HARMONY_ID,
                            "detail": "HarmonyOS · 等待 USB 调试授权",
                        }
                    ],
                },
            )

        with self.assertRaisesRegex(RuntimeError, "不可用"):
            self._run_with_fakes(
                {"deviceKey": HARMONY_KEY, "text": "ok"},
                snapshot={
                    "activeKey": HARMONY_KEY,
                    "devices": [
                        {
                            "key": HARMONY_KEY,
                            "kind": "harmony",
                            "identifier": HARMONY_ID,
                            "detail": "HarmonyOS · HDC Unknown",
                        }
                    ],
                },
            )

        with self.assertRaisesRegex(RuntimeError, "未找到 HDC"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "ok"}, hdc_path=None)

    def test_error_mapping_and_cleanup(self) -> None:
        cases = [
            ("file send fail", "send", 1, "[Fail] Target not found", "", "未连接或已离线"),
            ("setpastedata error", "shell", 1, "SetPasteData failed with error: -1", "", "写入鸿蒙设备剪贴板失败"),
            ("text too long", "shell", 1, "Error: Text is too long.", "", "超过鸿蒙设备剪贴板上限"),
            ("pasteboard fail", "shell", 0, "Set pasteBoard data failed.", "", "写入鸿蒙设备剪贴板失败"),
            ("accessibility", "shell", 1, "Connect to AccessibilityUITestAbility failed", "", "界面输入服务暂不可用"),
            ("missing uitest", "shell", 127, "", "uitest: not found", "缺少 uitest 工具"),
        ]
        for label, stage, rc, stdout, stderr, expected in cases:
            with self.subTest(label=label):
                seen_local: list[str] = []

                def side_effect(cmd, _rec, idx, _stage=stage, _rc=rc, _out=stdout, _err=stderr):
                    if idx == 1:
                        seen_local.append(cmd[5])
                        if _stage == "send":
                            return _completed(cmd, _rc, _out, _err)
                        return _completed(cmd, 0, "FileTransfer finish")
                    if idx == 2 and _stage == "shell":
                        return _completed(cmd, _rc, _out, _err)
                    return _completed(cmd, 0, "")

                with self.assertRaisesRegex(RuntimeError, expected) as ctx:
                    self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "secret"}, run_side_effect=side_effect)
                self.assertNotIn(HARMONY_ID, str(ctx.exception))
                self.assertNotIn("secret", str(ctx.exception))
                self.assertFalse(os.path.exists(seen_local[0]))

    def test_file_send_timeout_and_shell_connect_fail_trigger_remote_cleanup(self) -> None:
        captured_cmds: list[list[str]] = []
        remote_paths: list[str] = []
        local_paths: list[str] = []

        def send_timeout_effect(cmd, _rec, idx):
            captured_cmds.append(list(cmd))
            if idx == 1:
                local_paths.append(cmd[5])
                remote_paths.append(cmd[6])
                raise subprocess.TimeoutExpired(cmd, 10.0)
            return _completed(cmd, 0, "")

        with self.assertRaisesRegex(RuntimeError, "HDC 操作超时"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"}, run_side_effect=send_timeout_effect)

        self.assertEqual(len(captured_cmds), 2)
        self.assertFalse(os.path.exists(local_paths[0]))
        self.assertEqual(captured_cmds[1][3:], ["shell", f"rm -f {remote_paths[0]}"])

        captured_cmds.clear()
        remote_paths.clear()
        local_paths.clear()

        def shell_connect_fail_effect(cmd, _rec, idx):
            captured_cmds.append(list(cmd))
            if idx == 1:
                local_paths.append(cmd[5])
                remote_paths.append(cmd[6])
                return _completed(cmd, 0, "FileTransfer finish")
            if idx == 2:
                return _completed(cmd, 1, "[Fail] Connect server failed")
            return _completed(cmd, 0, "")

        with self.assertRaisesRegex(RuntimeError, "未连接或已离线"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"}, run_side_effect=shell_connect_fail_effect)

        self.assertEqual(len(captured_cmds), 3)
        self.assertFalse(os.path.exists(local_paths[0]))
        self.assertEqual(captured_cmds[2][3:], ["shell", f"rm -f {remote_paths[0]}"])

    def test_shell_timeout_triggers_remote_cleanup(self) -> None:
        captured_cmds: list[list[str]] = []
        remote_paths: list[str] = []
        local_paths: list[str] = []

        def side_effect(cmd, _rec, idx):
            captured_cmds.append(list(cmd))
            if idx == 1:
                local_paths.append(cmd[5])
                remote_paths.append(cmd[6])
                return _completed(cmd, 0, "FileTransfer finish")
            if idx == 2:
                raise subprocess.TimeoutExpired(cmd, 15.0)
            return _completed(cmd, 0, "")

        with self.assertRaisesRegex(RuntimeError, "HDC 操作超时"):
            self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"}, run_side_effect=side_effect)

        self.assertEqual(len(captured_cmds), 3)
        self.assertFalse(os.path.exists(local_paths[0]))
        self.assertEqual(captured_cmds[2][3:], ["shell", f"rm -f {remote_paths[0]}"])

    def test_resolve_harmony_hdc_path_skips_missing_cached_path(self) -> None:
        missing = Path("/nonexistent/cached/hdc")
        fallback = Path("/opt/fallback/hdc")
        fake_provider = mock.Mock()
        fake_provider.providers = {HARMONY_KEY: types.SimpleNamespace(hdc_path=missing)}
        fake_provider.harmony_scanner = types.SimpleNamespace(hdc_path=str(missing))
        fake_provider.hdc_path = missing
        fake_app = mock.Mock()
        fake_app.HarmonyMediaProvider._find_hdc.return_value = str(fallback)
        with (
            mock.patch.object(sidecar, "_provider", return_value=fake_provider),
            mock.patch.object(sidecar, "_load_app", return_value=fake_app),
        ):
            self.assertEqual(sidecar._resolve_harmony_hdc_path(HARMONY_KEY), fallback)

    def test_non_blocking_lock_and_total_deadline_budget(self) -> None:
        self.assertTrue(sidecar._HARMONY_CLIPBOARD_PASTE_LOCK.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(RuntimeError, "上一次鸿蒙粘贴仍在进行中"):
                self._run_with_fakes({"deviceKey": HARMONY_KEY, "text": "abc"})
        finally:
            sidecar._HARMONY_CLIPBOARD_PASTE_LOCK.release()

        with mock.patch.object(sidecar.subprocess, "run") as mock_run:
            with self.assertRaisesRegex(RuntimeError, "HDC 操作超时"):
                sidecar._harmony_paste_chunk(
                    FAKE_HDC,
                    HARMONY_ID,
                    "abc",
                    deadline=time.monotonic() - 1.0,
                )
            mock_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
