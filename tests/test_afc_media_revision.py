"""AFC 一级目录变更指纹；测试替身只在本文件内，不访问手机或真实缓存。"""
from __future__ import annotations

import threading
import unittest
from unittest.mock import Mock, patch

import app


class AfcMediaRevisionTests(unittest.TestCase):
    def setUp(self):
        self.platform = patch.object(app.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        self.names = ["101APPLE", "100APPLE", "misc"]
        self.info = {
            path: {"st_ifmt": "S_IFDIR", "st_mtime": "1700000000000000000",
                   "st_birthtime": "1600000000000000000", "st_size": "64"}
            for path in ("DCIM", "DCIM/100APPLE", "DCIM/101APPLE")
        }
        self.client = Mock(spec=app.AfcClient)
        self.client.list_directory.side_effect = lambda _path: list(self.names)
        self.client.file_info.side_effect = lambda path: dict(self.info[path])
        self.provider = app.AfcMediaProvider.__new__(app.AfcMediaProvider)
        self.provider.afc_lock = threading.RLock()
        self.provider.afc_client = self.client

    def test_idle_directory_fingerprint_is_stable_and_never_enumerates_files(self):
        first = self.provider.media_revision()
        self.names.reverse()
        self.assertEqual(first, self.provider.media_revision())
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual([call.args[0] for call in self.client.list_directory.call_args_list], ["DCIM", "DCIM"])
        self.assertEqual(self.client.file_info.call_count, 6)
        self.client.copy_file.assert_not_called()

    def test_screenshot_child_mtime_changes_fingerprint_even_if_root_is_unchanged(self):
        first = self.provider.media_revision()
        self.info["DCIM/101APPLE"]["st_mtime"] = "1700000001000000000"
        self.assertNotEqual(first, self.provider.media_revision())

    def test_older_album_is_also_probed(self):
        first = self.provider.media_revision()
        self.info["DCIM/100APPLE"]["st_size"] = "80"
        self.assertNotEqual(first, self.provider.media_revision())

    def test_added_and_removed_album_changes_fingerprint(self):
        first = self.provider.media_revision()
        self.names.append("102APPLE")
        self.info["DCIM/102APPLE"] = dict(self.info["DCIM/101APPLE"])
        second = self.provider.media_revision()
        self.assertNotEqual(first, second)
        self.names.remove("100APPLE")
        self.assertNotEqual(second, self.provider.media_revision())

    def test_missing_invalid_or_zero_timestamp_uses_fallback_not_a_false_fingerprint(self):
        for value in (None, "", "0", "-1", "NaN", "1.2", "x" * 100000, 123):
            with self.subTest(value_type=type(value).__name__):
                self.info["DCIM/101APPLE"]["st_mtime"] = value
                self.assertIsNone(self.provider.media_revision())

    def test_non_directory_or_unbounded_metadata_uses_fallback(self):
        self.info["DCIM/101APPLE"]["st_ifmt"] = "S_IFREG"
        self.assertIsNone(self.provider.media_revision())
        self.info["DCIM/101APPLE"]["st_ifmt"] = "S_IFDIR"
        self.info["DCIM/101APPLE"]["st_size"] = "9" * 100000
        self.assertIsNone(self.provider.media_revision())

    def test_root_and_album_count_limits_do_not_accept_partial_fingerprints(self):
        self.names[:] = [f"{index}APPLE" for index in range(self.provider.MEDIA_REVISION_MAX_DIRECTORIES + 1)]
        self.assertIsNone(self.provider.media_revision())
        self.client.file_info.assert_not_called()
        self.names[:] = ["misc"] * (self.provider.MEDIA_REVISION_MAX_ROOT_ENTRIES + 1)
        self.assertIsNone(self.provider.media_revision())
        self.client.file_info.assert_not_called()

    def test_unknown_album_paths_fail_closed(self):
        for name in ("../123APPLE", "123/456APPLE", "oddAPPLE", "1" * 100 + "APPLE"):
            self.names[:] = [name]
            self.assertIsNone(self.provider.media_revision())
        self.client.file_info.assert_not_called()

    def test_empty_dcim_still_has_a_stable_fingerprint(self):
        self.names.clear()
        self.assertEqual(self.provider.media_revision(), self.provider.media_revision())
        self.assertIsNotNone(self.provider.media_revision())

    def test_transport_failure_closes_bad_session_and_keeps_fallback_available(self):
        self.client.file_info.side_effect = app.AfcError("private error")
        self.assertIsNone(self.provider.media_revision())
        self.assertIsNone(self.provider.afc_client)
        self.client.close.assert_called_once()

    def test_non_macos_afc_does_not_start_new_probes(self):
        for platform in ("win32", "linux"):
            with patch.object(app.sys, "platform", platform):
                self.assertIsNone(self.provider.media_revision())
        self.client.list_directory.assert_not_called()
        self.client.file_info.assert_not_called()


if __name__ == "__main__":
    unittest.main()
