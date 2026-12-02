"""Android MediaStore 目录变更指纹；测试替身只在本文件内，不访问手机或真实缓存。

与 iPhone 的 AFC 指纹保持同一目标：普通轮询只 stat 目录，不启动 `content`
全量查询；覆盖全部一级相册目录，而不是只看最近 100 项落到的那几个目录。
"""
from __future__ import annotations

import hashlib
import threading
import unittest
from unittest.mock import Mock

import app


class AndroidMediaRevisionTests(unittest.TestCase):
    def setUp(self):
        self.provider = app.AndroidMediaProvider.__new__(app.AndroidMediaProvider)
        self.provider.adb_lock = threading.RLock()
        self.provider.records = {}
        self.device = app.AndroidDevice(serial="SERIAL", state="device", model="Xiaomi 14")
        self.provider._authorized_device = Mock(return_value=self.device)
        self.output = "\n".join(
            (
                "1700000000 4096 /sdcard",
                "1700000000 4096 /sdcard/DCIM",
                "1700000000 4096 /sdcard/DCIM/Camera",
                "1700000000 4096 /sdcard/DCIM/Screenshots",
                "1700000000 4096 /sdcard/Pictures",
                "1700000000 4096 /sdcard/Pictures/Twitter",
            )
        )
        self.provider._run_adb = Mock(
            return_value=Mock(returncode=0, stdout=self.output, stderr="")
        )

    def script(self) -> str:
        call = self.provider._run_adb.call_args
        self.assertIsNotNone(call)
        arguments = call.args[0]
        self.assertEqual(arguments[0], "shell")
        return arguments[1]

    def revision(self, output: str | None = None) -> str | None:
        if output is not None:
            self.provider._run_adb.return_value = Mock(
                returncode=0, stdout=output, stderr=""
            )
        return self.provider.media_revision()

    def test_probe_uses_one_cheap_stat_over_all_album_roots(self):
        first = self.revision()
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(self.provider._run_adb.call_count, 1)
        script = self.script()
        self.assertIn("stat -c '%Y %s %n'", script)
        for root in (
            "/sdcard/DCIM",
            "/sdcard/Pictures",
            "/sdcard/Movies",
            "/sdcard/Download",
            "/sdcard/Android/media",
        ):
            with self.subTest(root=root):
                self.assertIn(root + "/*/", script)
        # glob 必须交给手机端 shell 展开，不能被宿主引号固定成字面量。
        self.assertNotIn("'" + "/sdcard/DCIM/*/" + "'", script)
        self.assertIn("| sort -u", script)
        self.assertIn("head -n %d" % self.provider.MEDIA_REVISION_MAX_LINES, script)
        self.assertNotIn("content query", script)

    def test_idle_directory_fingerprint_is_stable(self):
        first = self.revision()
        self.assertEqual(first, self.revision())
        self.assertEqual(first, self.revision())
        self.assertEqual(self.provider._run_adb.call_count, 3)

    def test_new_file_in_previously_unwatched_album_changes_fingerprint(self):
        first = self.revision()
        # 相册目录 mtime 变化只影响这一行，其余目录保持不变。
        changed = self.output.replace(
            "1700000000 4096 /sdcard/Pictures/Twitter",
            "1700000001 4096 /sdcard/Pictures/Twitter",
        )
        self.assertNotEqual(first, self.revision(changed))

    def test_same_second_addition_is_detected_through_directory_size(self):
        first = self.revision()
        changed = self.output.replace(
            "1700000000 4096 /sdcard/DCIM/Screenshots",
            "1700000000 8192 /sdcard/DCIM/Screenshots",
        )
        self.assertNotEqual(first, self.revision(changed))

    def test_cached_record_directories_are_normalized_and_probed(self):
        self.provider.records = {
            "1": app.AndroidMediaRecord(
                serial="SERIAL",
                media_id="1",
                remote_path="/storage/emulated/0/DCIM/Screenshots/a.jpg",
            ),
            "2": app.AndroidMediaRecord(
                serial="SERIAL",
                media_id="2",
                remote_path="/storage/1A2B-3C4D/DCIM/Camera/b.jpg",
            ),
            "3": app.AndroidMediaRecord(
                serial="SERIAL",
                media_id="3",
                remote_path="relative/c.jpg",
            ),
        }
        self.assertRegex(self.revision(), r"^[0-9a-f]{64}$")
        script = self.script()
        self.assertIn(" /sdcard/DCIM/Screenshots", script)
        self.assertIn(" /storage/1A2B-3C4D/DCIM/Camera", script)
        self.assertNotIn("/storage/emulated/0/DCIM/Screenshots", script)
        self.assertNotIn("relative", script)

    def test_cached_directory_with_spaces_stays_a_single_shell_argument(self):
        self.provider.records = {
            "1": app.AndroidMediaRecord(
                serial="SERIAL",
                media_id="1",
                remote_path="/sdcard/DCIM/WPS Office/a.jpg",
            ),
        }
        self.assertRegex(self.revision(), r"^[0-9a-f]{64}$")
        self.assertIn("'/sdcard/DCIM/WPS Office'", self.script())

    def test_unbounded_cached_directories_fail_closed(self):
        self.provider.records = {
            str(index): app.AndroidMediaRecord(
                serial="SERIAL",
                media_id=str(index),
                remote_path=f"/sdcard/Album{index}/p.jpg",
            )
            for index in range(self.provider.MEDIA_REVISION_MAX_DIRECTORIES + 1)
        }
        self.assertIsNone(self.revision())
        self.provider._run_adb.assert_not_called()

    def test_empty_or_failed_probe_falls_back_to_full_refresh(self):
        self.assertIsNone(self.revision(""))
        self.assertIsNone(self.revision("   \n  "))
        self.provider._run_adb.return_value = Mock(
            returncode=1, stdout="", stderr="stat: not found"
        )
        self.assertIsNone(self.revision())
        self.provider._run_adb.side_effect = RuntimeError("adb timed out")
        self.assertIsNone(self.revision())

    def test_fingerprint_hashes_the_full_directory_metadata(self):
        first = self.revision()
        expected = hashlib.sha256(self.output.strip().encode("utf-8")).hexdigest()
        self.assertEqual(first, expected)


if __name__ == "__main__":
    unittest.main()
