"""Android 媒体下载大小校验：MediaStore 的 _size 可能落后于实际文件。"""

import datetime
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

import app


class AndroidPullSizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = app.AndroidMediaProvider.__new__(app.AndroidMediaProvider)
        self.provider.records = {}
        self.provider.thumbnail_attempted_ids = set()
        self.provider.pull_size_overrides = {}
        self.item = app.MediaItem(
            id="android:serial:4484",
            filename="screenshot.jpg",
            kind="image",
            created_at=datetime.datetime(2026, 12, 7, tzinfo=datetime.timezone.utc),
            size=1000,
        )
        self.provider.records[self.item.id] = app.AndroidMediaRecord(
            "serial", "4484", "/sdcard/DCIM/Screenshots/screenshot.jpg"
        )
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.calls: list[tuple[list[str], str | None, int]] = []
        self.pull_size = 1100
        self.remote_size = 1100
        self.stat_failure = False
        self.provider._run_adb = self._fake_run_adb

    def _fake_run_adb(self, arguments, *, serial=None, timeout=30):
        self.calls.append((list(arguments), serial, timeout))
        if arguments[0] == "pull":
            target = Path(arguments[2])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * self.pull_size)
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[0] == "shell":
            if self.stat_failure:
                return subprocess.CompletedProcess(arguments, 1, "", "stat failed")
            return subprocess.CompletedProcess(arguments, 0, f"{self.remote_size}\n", "")
        raise AssertionError(f"unexpected adb call: {arguments}")

    def _destination(self) -> Path:
        return Path(self.tempdir.name) / "cached.jpg"

    def test_accepts_stale_mediastore_size_after_remote_stat(self) -> None:
        destination = self.provider._pull_to(self.item, self._destination())
        self.assertEqual(destination.stat().st_size, 1100)
        self.assertEqual(self.provider.pull_size_overrides, {self.item.id: 1100})
        shell_calls = [c for c in self.calls if c[0][0] == "shell"]
        self.assertEqual(len(shell_calls), 1)
        self.assertIn("/sdcard/DCIM/Screenshots/screenshot.jpg", shell_calls[0][0][1])

    def test_override_is_used_for_cache_hit_without_adb(self) -> None:
        self.provider.pull_size_overrides[self.item.id] = 1100
        destination = self._destination()
        destination.write_bytes(b"x" * 1100)
        result = self.provider._pull_to(self.item, destination)
        self.assertEqual(result, destination)
        self.assertEqual(self.calls, [])

    def test_matching_size_does_not_need_remote_stat(self) -> None:
        self.pull_size = 1000
        self.provider._pull_to(self.item, self._destination())
        self.assertFalse(any(c[0][0] == "shell" for c in self.calls))
        self.assertEqual(self.provider.pull_size_overrides, {})

    def test_rejects_when_device_size_also_differs(self) -> None:
        self.pull_size = 1100
        self.remote_size = 900
        destination = self._destination()
        with self.assertRaises(RuntimeError) as context:
            self.provider._pull_to(self.item, destination)
        self.assertIn("下载不完整", str(context.exception))
        self.assertIn("请刷新媒体列表", str(context.exception))
        self.assertFalse(destination.exists())
        self.assertFalse(destination.with_name("cached.jpg.part").exists())
        self.assertEqual(self.provider.pull_size_overrides, {})

    def test_rejects_when_remote_stat_fails(self) -> None:
        self.stat_failure = True
        with self.assertRaises(RuntimeError) as context:
            self.provider._pull_to(self.item, self._destination())
        self.assertIn("无法读取手机端文件大小", str(context.exception))
        shell_calls = [c for c in self.calls if c[0][0] == "shell"]
        self.assertEqual(len(shell_calls), 1)
        self.assertEqual(self.provider.pull_size_overrides, {})

    def test_reset_device_state_clears_size_overrides(self) -> None:
        self.provider.pull_size_overrides[self.item.id] = 1100
        self.provider.apk_install_process = None
        self.provider.apk_install_process_lock = threading.Lock()
        self.provider.target_serial = "serial"
        self.provider.reset_device_state()
        self.assertEqual(self.provider.pull_size_overrides, {})


if __name__ == "__main__":
    unittest.main()
