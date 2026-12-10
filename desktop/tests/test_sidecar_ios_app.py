"""sidecar iOS 应用安装事件与参数校验；不启动真实下载/安装。"""
import io
import json
import os
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()