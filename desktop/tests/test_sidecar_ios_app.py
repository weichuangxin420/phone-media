"""sidecar iOS 应用安装事件与参数校验；不启动真实下载/安装。"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import sidecar


class IosAppSidecarTests(unittest.TestCase):
    def test_event_is_bounded_and_never_contains_device_id(self):
        frames = []
        with patch.object(sidecar, "_write_frame", side_effect=frames.append):
            sidecar._emit_ios_app_event("downloading", 42, "演示应用", "1.0", None)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0]["event"], sidecar.IOS_APP_EVENT)
        data = frames[0]["data"]
        self.assertEqual(data["status"], "downloading")
        self.assertEqual(data["progress"], 42)
        self.assertEqual(data["appName"], "演示应用")
        self.assertEqual(data["version"], "1.0")
        self.assertIsNone(data["error"])
        self.assertNotIn("identifier", data)

    def test_event_clamps_progress_and_error_length(self):
        frames = []
        with patch.object(sidecar, "_write_frame", side_effect=frames.append):
            sidecar._emit_ios_app_event("failed", -5, None, None, "x" * 500)
        data = frames[0]["data"]
        self.assertEqual(data["progress"], 0)
        self.assertEqual(len(data["error"]), 300)

    def test_install_requires_an_active_iphone(self):
        with patch.object(sidecar, "_devices_snapshot", return_value={"activeKey": "android:1", "devices": [{"key": "android:1", "kind": "android", "identifier": "x", "detail": ""}]}):
            with self.assertRaisesRegex(RuntimeError, "只有 iPhone"):
                sidecar.handle_ios_app_install({"deviceKey": "android:1", "sourceUrl": "https://example.com/app.ipa"})

    def test_install_starts_a_worker_and_reports_started(self):
        snapshot = {
            "activeKey": "iphone:1",
            "devices": [{"key": "iphone:1", "kind": "iphone", "identifier": "00008150-test", "detail": "已连接"}],
        }
        emitted = []
        with (
            patch.object(sidecar, "_devices_snapshot", return_value=snapshot),
            patch.object(sidecar, "_ios_app_install_worker"),
            patch.object(sidecar, "tempfile", wraps=tempfile),
            patch.object(sidecar, "_write_frame", side_effect=lambda frame: emitted.append(frame)),
        ):
            result = sidecar.handle_ios_app_install({
                "deviceKey": "iphone:1",
                "sourceUrl": "https://volantis.pdd.net/downloadApp.html?id=3643144",
            })
        self.assertEqual(result, {"started": True})
        self.assertTrue(sidecar._IOS_APP_ACTIVE)
        self.assertTrue(any(frame["data"]["status"] == "resolving" for frame in emitted))
        work_dir = sidecar._IOS_APP_WORK_DIR
        self.assertTrue(work_dir is not None and work_dir.is_dir())
        with sidecar._IOS_APP_LOCK:
            sidecar._IOS_APP_ACTIVE = False
            sidecar._IOS_APP_TARGET_KEY = None
            sidecar._IOS_APP_TARGET_IDENTIFIER = ""
            sidecar._IOS_APP_PROCESS = None
            sidecar._IOS_APP_WORK_DIR = None
            sidecar._IOS_APP_CANCELLED = False
            sidecar._IOS_APP_CANCEL_REASON = ""
        sidecar._ios_app_workdir_remove(work_dir)

    def test_workdir_cleanup_retries_and_logs_redacted_failure(self):
        logs = []
        with (
            patch.object(sidecar.shutil, "rmtree", side_effect=OSError("busy")) as rmtree,
            patch.object(sidecar, "_log", logs.append),
            patch.object(sidecar.time, "sleep"),
        ):
            sidecar._ios_app_workdir_remove(Path("/tmp/pmd-ios-secret-path"))
        self.assertEqual(rmtree.call_count, 3)
        self.assertEqual(logs, ["ios.app cleanup failed class=OSError"])
        self.assertNotIn("pmd-ios-secret-path", logs[0])

    def test_stale_workdir_sweep_removes_old_and_keeps_new(self):
        root = Path(tempfile.mkdtemp(prefix="pmd-ios-sweep-"))
        old = root / "pmd-ios-app-old"
        new = root / "pmd-ios-app-new"
        old.mkdir()
        new.mkdir()
        (old / "source.txt").write_text("https://example.invalid/secret", encoding="utf-8")
        now = time.time()
        os.utime(old, (now - 7 * 60 * 60, now - 7 * 60 * 60))
        logs = []
        try:
            with (
                patch.object(sidecar.tempfile, "gettempdir", return_value=str(root)),
                patch.object(sidecar, "_log", logs.append),
            ):
                sidecar._sweep_stale_ios_app_workdirs()
            self.assertFalse(old.exists())
            self.assertTrue(new.exists())
            self.assertEqual(logs, ["ios.app stale cleanup removed=1"])
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_worker_passes_source_via_private_file(self):
        class FakeProcess:
            pid = 12345
            stdout = iter([json.dumps({"status": "succeeded", "progress": 100, "appName": "演示应用", "version": "1.0"}, ensure_ascii=False) + "\n"])
            stderr = io.StringIO("")

            def poll(self):
                return 0

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

            def terminate(self):
                pass

        work_dir = Path(tempfile.mkdtemp(prefix="pmd-ios-test-"))
        process = FakeProcess()
        emitted = []
        captured = []
        source = "https://volantis.pdd.net/downloadApp.html?id=3643144"

        def fake_popen(command, **kwargs):
            source_file = Path(command[command.index("--source-file") + 1])
            captured.append(
                (
                    list(command),
                    source_file.read_text(encoding="utf-8"),
                    os.stat(source_file).st_mode & 0o777,
                )
            )
            return process

        with (
            patch.object(sidecar.subprocess, "Popen", side_effect=fake_popen),
            patch.object(sidecar, "_emit_ios_app_event", side_effect=lambda *args: emitted.append(args)),
        ):
            sidecar._IOS_APP_ACTIVE = True
            sidecar._IOS_APP_CANCELLED = False
            sidecar._IOS_APP_CANCEL_REASON = ""
            sidecar._ios_app_install_worker(
                "iphone:1",
                "00008150-test",
                source,
                work_dir,
            )
        command, source_text, mode = captured[0]
        self.assertNotIn(source, command)
        self.assertIn("--source-file", command)
        self.assertEqual(source_text, source)
        self.assertEqual(mode, 0o600)
        self.assertEqual(command[command.index("--device") + 1], "00008150-test")
        self.assertEqual(command[command.index("--work-dir") + 1], str(work_dir))
        self.assertEqual(emitted[-1][0], "succeeded")
        self.assertFalse(sidecar._IOS_APP_ACTIVE)

    def test_cancel_is_noop_when_idle(self):
        with patch.object(sidecar, "_IOS_APP_ACTIVE", False):
            self.assertEqual(sidecar.handle_ios_app_cancel({}), {"cancelled": False})

    def test_windows_cancel_always_taskkills_tree_before_terminate(self):
        process = _FakeProcess()
        process.returncode = None
        calls = []

        class Result:
            returncode = 0

        with (
            patch.object(sidecar.os, "name", "nt"),
            patch.object(
                sidecar.subprocess,
                "run",
                side_effect=lambda command, **_kwargs: calls.append(command) or Result(),
            ),
        ):
            sidecar._IOS_APP_ACTIVE = True
            sidecar._IOS_APP_PROCESS = process
            self.addCleanup(_reset_ios_state)
            self.assertEqual(sidecar.handle_ios_app_cancel({}), {"cancelled": True})
        self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "12345"]])
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)

    def test_windows_taskkill_attempted_after_wrapper_exit(self):
        process = _FakeProcess(return_code=1)
        calls = []

        class Result:
            returncode = 1

        with (
            patch.object(sidecar.os, "name", "nt"),
            patch.object(
                sidecar.subprocess,
                "run",
                side_effect=lambda command, **_kwargs: calls.append(command) or Result(),
            ),
        ):
            sidecar._kill_ios_app_process(process, wait_seconds=0)
        self.assertEqual(calls, [["taskkill", "/T", "/F", "/PID", "12345"]])


def _reset_ios_state() -> None:
    with sidecar._IOS_APP_LOCK:
        sidecar._IOS_APP_ACTIVE = False
        sidecar._IOS_APP_CANCELLED = False
        sidecar._IOS_APP_CANCEL_REASON = ""
        sidecar._IOS_APP_TARGET_KEY = None
        sidecar._IOS_APP_TARGET_IDENTIFIER = ""
        sidecar._IOS_APP_PROCESS = None
        sidecar._IOS_APP_WORK_DIR = None


class _FakeProcess:
    def __init__(self, stdout_lines=None, stderr_text="", return_code=0):
        self.pid = 12345
        self.stdout = iter(stdout_lines or [])
        self.stderr = io.StringIO(stderr_text)
        self.returncode = return_code
        self.killed = False
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.killed = True

    def terminate(self):
        self.terminated = True


class WindowsIosAppTests(unittest.TestCase):
    """Windows 安装子进程：去掉 macOS gate、隐藏控制台、日志脱敏。"""

    IDENTIFIER = "00008150-000648420EC0401C"

    def setUp(self):
        _reset_ios_state()
        self.addCleanup(_reset_ios_state)

    def test_handler_starts_install_on_windows_host(self):
        snapshot = {
            "activeKey": "iphone:1",
            "devices": [
                {"key": "iphone:1", "kind": "iphone", "identifier": self.IDENTIFIER, "detail": "已连接"}
            ],
        }
        frames = []
        with (
            patch.object(sidecar.sys, "platform", "win32"),
            patch.object(sidecar, "_devices_snapshot", return_value=snapshot),
            patch.object(sidecar, "_ios_app_install_worker"),
            patch.object(sidecar, "_write_frame", side_effect=frames.append),
        ):
            result = sidecar.handle_ios_app_install(
                {
                    "deviceKey": "iphone:1",
                    "sourceUrl": "https://volantis.pdd.net/downloadApp.html?id=3643144",
                }
            )
        self.assertEqual(result, {"started": True})
        self.assertTrue(any(frame["data"]["status"] == "resolving" for frame in frames))
        work_dir = sidecar._IOS_APP_WORK_DIR
        if work_dir is not None:
            shutil.rmtree(work_dir, ignore_errors=True)

    def test_worker_uses_create_no_window_and_logs_redacted_backend(self):
        events = [
            json.dumps(
                {
                    "status": "resolving",
                    "progress": None,
                    "appName": "演示",
                    "version": "1.0",
                    "backend": "pymobiledevice3-library",
                    "error": None,
                },
                ensure_ascii=False,
            )
            + "\n",
            json.dumps(
                {
                    "status": "installing",
                    "progress": 45,
                    "appName": "演示",
                    "version": "1.0",
                    "backend": "pymobiledevice3",
                    "error": None,
                },
                ensure_ascii=False,
            )
            + "\n",
            json.dumps(
                {
                    "status": "succeeded",
                    "progress": 100,
                    "appName": "演示",
                    "version": "1.0",
                    "backend": "pymobiledevice3",
                    "error": None,
                },
                ensure_ascii=False,
            )
            + "\n",
        ]
        process = _FakeProcess(events)
        captured = {}
        logs = []
        emitted = []
        work_dir = Path(tempfile.mkdtemp(prefix="pmd-ios-win-test-"))

        def fake_popen(command, **kwargs):
            captured.update(kwargs)
            return process

        with (
            patch.object(sidecar.sys, "platform", "win32"),
            patch.object(sidecar.subprocess, "Popen", side_effect=fake_popen),
            patch.object(sidecar, "_connection_log", logs.append),
            patch.object(
                sidecar,
                "_emit_ios_app_event",
                side_effect=lambda *args, **kwargs: emitted.append((args, kwargs)),
            ),
        ):
            sidecar._IOS_APP_ACTIVE = True
            sidecar._IOS_APP_CANCELLED = False
            sidecar._IOS_APP_CANCEL_REASON = ""
            sidecar._ios_app_install_worker(
                "iphone:1", self.IDENTIFIER, "https://example.com/app.ipa", work_dir
            )
        self.assertTrue(captured["creationflags"] & 0x08000000)
        joined = "\n".join(logs)
        self.assertIn("ios.app.install backend=pymobiledevice3-library phase=resolving", joined)
        self.assertIn("ios.app.install backend=pymobiledevice3 phase=installing", joined)
        self.assertIn("ios.app.install backend=pymobiledevice3 phase=succeeded", joined)
        expected_tag = hashlib.sha256(self.IDENTIFIER.encode("utf-8")).hexdigest()[:8]
        self.assertIn("udid=" + expected_tag, joined)
        self.assertNotIn(self.IDENTIFIER, joined)
        self.assertEqual(emitted[-1][0][0], "succeeded")
        self.assertFalse(work_dir.exists())

    def test_worker_logs_only_last_sanitized_stderr_on_failure(self):
        process = _FakeProcess(
            stderr_text=(
                "first line must be dropped\n"
                "usbmuxd error for "
                + self.IDENTIFIER
                + " at C:\\Users\\bob\\AppData\\Local\\Temp\\app.ipa\n"
            ),
            return_code=1,
        )
        logs = []
        emitted = []
        work_dir = Path(tempfile.mkdtemp(prefix="pmd-ios-win-stderr-"))
        with (
            patch.object(sidecar.subprocess, "Popen", return_value=process),
            patch.object(sidecar, "_connection_log", logs.append),
            patch.object(
                sidecar,
                "_emit_ios_app_event",
                side_effect=lambda *args, **kwargs: emitted.append((args, kwargs)),
            ),
        ):
            sidecar._IOS_APP_ACTIVE = True
            sidecar._IOS_APP_CANCELLED = False
            sidecar._IOS_APP_CANCEL_REASON = ""
            sidecar._ios_app_install_worker(
                "iphone:1", self.IDENTIFIER, "https://example.com/app.ipa", work_dir
            )
        stderr_lines = [line for line in logs if "stderr=" in line]
        self.assertEqual(len(stderr_lines), 1)
        self.assertIn("usbmuxd error", stderr_lines[0])
        self.assertIn("<设备>", stderr_lines[0])
        self.assertIn("<路径>", stderr_lines[0])
        self.assertNotIn(self.IDENTIFIER, stderr_lines[0])
        self.assertNotIn("bob", stderr_lines[0])
        self.assertNotIn("first line", stderr_lines[0])
        self.assertEqual(emitted[-1][1].get("error"), "iOS 安装进程异常退出，请重试。")
        self.assertFalse(work_dir.exists())


if __name__ == "__main__":
    unittest.main()
