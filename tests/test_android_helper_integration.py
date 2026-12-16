"""Android 常驻媒体 helper 集成路径的离线单元测试（不连接真实手机）。"""
from __future__ import annotations

import datetime
import hashlib
import importlib.util
import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

import app


REPO_ROOT = Path(__file__).resolve().parents[1]


class AndroidHelperIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tempdir.cleanup)
        self.cache_root = Path(self.tempdir.name)

    def provider_for_tests(self) -> app.AndroidMediaProvider:
        provider = app.AndroidMediaProvider.__new__(app.AndroidMediaProvider)
        provider.adb_lock = threading.RLock()
        provider.cache_lock = threading.Lock()
        provider.retained_preview_paths = {}
        provider.records = {}
        provider.thumbnail_attempted_ids = set()
        provider.pull_size_overrides = {}
        provider.device_identity = "SERIAL"
        provider.target_serial = "SERIAL"
        provider.last_device = app.AndroidDevice(
            serial="SERIAL", state="device", model="Xiaomi 14"
        )
        provider.device_properties_loaded = True
        provider.android_version = "17"
        provider.name = "Xiaomi 14"
        provider.detail = ""
        provider.thumbnail_directory = self.cache_root / "thumbnails"
        provider.preview_directory = self.cache_root / "previews"
        provider.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        provider.preview_directory.mkdir(parents=True, exist_ok=True)
        return provider

    def test_helper_jar_sha_matches_app_and_packaging(self) -> None:
        jar = REPO_ROOT / "desktop" / "native" / "android-media-helper.jar"
        self.assertTrue(jar.is_file())
        digest = hashlib.sha256(jar.read_bytes()).hexdigest()
        self.assertEqual(digest, app._ANDROID_HELPER_JAR_SHA256)
        spec = importlib.util.spec_from_file_location(
            "prepare_android_video",
            REPO_ROOT / "desktop" / "scripts" / "prepare_android_video.py",
        )
        self.assertIsNotNone(spec)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        self.addCleanup(lambda: sys.modules.pop(spec.name, None))
        spec.loader.exec_module(module)
        self.assertEqual(digest, module.ANDROID_HELPER_SHA256)

    def test_parse_helper_rows_matches_content_cli_shape(self) -> None:
        provider = self.provider_for_tests()
        lines = [
            "Row: 0 _id=4485, _data=/storage/emulated/0/DCIM/Camera/IMG_4485.jpg, "
            "_display_name=IMG_4485.jpg, date_added=1797400000, date_modified=1797400001, "
            "_size=2048, media_type=1, mime_type=image/jpeg, width=4080, height=3072, duration=0",
            "Row: 1 _id=4484, _data=/storage/emulated/0/DCIM/Camera/VID_4484.MOV, "
            "_display_name=VID_4484.MOV, date_added=1797390000, date_modified=1797390001, "
            "_size=8192, media_type=3, mime_type=video/quicktime, width=1920, height=1080, duration=3456",
            "noise line",
        ]
        items, records = provider._parse_media_rows(provider.last_device, lines)
        self.assertEqual([item.id for item in items], ["android:SERIAL:4485", "android:SERIAL:4484"])
        self.assertEqual([item.kind for item in items], ["image", "video"])
        self.assertEqual(items[0].filename, "IMG_4485.jpg")
        self.assertEqual(items[1].duration, 3)
        self.assertEqual(
            records["android:SERIAL:4485"].remote_path,
            "/storage/emulated/0/DCIM/Camera/IMG_4485.jpg",
        )

    def test_list_media_falls_back_to_adb_when_helper_unavailable(self) -> None:
        provider = self.provider_for_tests()
        provider.media_helper = Mock()
        provider.media_helper.request.return_value = None
        provider.media_helper.device_info.return_value = None
        provider.media_helper.ensure.return_value = False
        provider.media_helper.warm = Mock()
        provider._authorized_device = Mock(return_value=provider.last_device)
        provider._run_adb = Mock(
            return_value=Mock(
                returncode=0,
                stdout=(
                    "Row: 0 _id=4485, _data=/storage/emulated/0/DCIM/Camera/IMG_4485.jpg, "
                    "_display_name=IMG_4485.jpg, date_added=1797400000, date_modified=1797400001, "
                    "_size=2048, media_type=1, mime_type=image/jpeg, width=4080, height=3072, duration=0\n"
                ),
                stderr="",
            )
        )
        # 设备属性已加载，直接进入 MediaStore 列表；helper 返回 None 时必须走原 ADB 命令。
        items = provider.list_media()
        self.assertEqual(len(items), 1)
        arguments = provider._run_adb.call_args.args[0]
        self.assertEqual(arguments[0], "shell")
        self.assertIn("content query --uri content://media/external/file", arguments[1])
        self.assertEqual(provider.records[items[0].id].media_id, "4485")

    def test_helper_properties_require_release_or_market(self) -> None:
        provider = self.provider_for_tests()
        provider.device_properties_loaded = False
        helper = Mock()
        helper.device_info.return_value = {"marketname": "Xiaomi 14", "release": "17"}
        provider.media_helper = helper
        self.assertTrue(provider._helper_device_properties(provider.last_device))
        self.assertEqual(provider.name, "Xiaomi 14")
        self.assertEqual(provider.android_version, "17")
        helper.device_info.return_value = {"marketname": "", "release": ""}
        provider.device_properties_loaded = False
        self.assertFalse(provider._helper_device_properties(provider.last_device))
        helper.device_info.return_value = {"marketname": "Xiaomi 14", "release": ""}
        provider.device_properties_loaded = False
        self.assertFalse(provider._helper_device_properties(provider.last_device))
        helper.device_info.return_value = {"marketname": "NULL", "release": "17"}
        provider.device_properties_loaded = False
        self.assertFalse(provider._helper_device_properties(provider.last_device))

    def test_helper_list_exception_falls_back(self) -> None:
        provider = self.provider_for_tests()
        helper = Mock()
        helper.request.side_effect = RuntimeError("boom")
        provider.media_helper = helper
        self.assertIsNone(provider._helper_media_list(provider.last_device))

    @staticmethod
    def _jpeg_bytes(size: tuple[int, int] = (100, 80)) -> bytes:
        buffer = io.BytesIO()
        Image.new("RGB", size, (220, 30, 30)).save(buffer, "JPEG", quality=85)
        return buffer.getvalue()

    @staticmethod
    def _item() -> app.MediaItem:
        return app.MediaItem(
            id="android:SERIAL:4485",
            filename="IMG_4485.jpg",
            kind="image",
            created_at=datetime.datetime(2026, 12, 16, tzinfo=datetime.timezone.utc),
            size=2048,
        )

    def _provider_with_item(self) -> tuple[app.AndroidMediaProvider, app.MediaItem]:
        provider = self.provider_for_tests()
        item = self._item()
        provider.records[item.id] = app.AndroidMediaRecord(
            serial="SERIAL",
            media_id="4485",
            remote_path="/storage/emulated/0/DCIM/Camera/IMG_4485.jpg",
        )
        return provider, item

    def test_thumbnail_helper_writes_cache_without_pull(self) -> None:
        provider, item = self._provider_with_item()
        expected = self._jpeg_bytes()
        provider.media_helper = Mock()
        provider.media_helper.request.return_value = expected
        loaded = provider.ensure_thumbnails([item])
        self.assertEqual(loaded, {item.id})
        thumbnail_path = provider._thumbnail_cache_path(item)
        self.assertEqual(thumbnail_path.read_bytes(), expected)
        provider.media_helper.request.assert_called_once()
        path = provider.media_helper.request.call_args.args[0]
        self.assertEqual(path, "/thumbnail?kind=image&id=4485")

    def test_invalid_helper_thumbnail_falls_back_without_writing_cache(self) -> None:
        provider, item = self._provider_with_item()
        provider.media_helper = Mock()
        truncated_jpeg = self._jpeg_bytes()[:-10]
        for bad_body in (
            b"not-a-jpeg",
            b"\xff\xd8\xff\xd9",
            self._bad_png_bytes(),
            self._jpeg_bytes((5000, 10)),
            truncated_jpeg,
        ):
            provider.thumbnail_attempted_ids.clear()
            provider.media_helper.request.return_value = bad_body
            loaded, fallback = provider._ensure_thumbnails_from_helper([item])
            self.assertEqual(loaded, set())
            self.assertEqual([entry.id for entry in fallback], [item.id])
            self.assertNotIn(item.id, provider.thumbnail_attempted_ids)
            self.assertFalse(provider._thumbnail_cache_path(item).exists())

    @staticmethod
    def _bad_png_bytes() -> bytes:
        buffer = io.BytesIO()
        Image.new("RGB", (100, 80), (20, 200, 30)).save(buffer, "PNG")
        return buffer.getvalue()

    def test_helper_thumbnail_request_exception_uses_adb_fallback(self) -> None:
        provider, item = self._provider_with_item()
        provider.media_helper = Mock()
        provider.media_helper.request.side_effect = RuntimeError("helper crashed")
        fallback = Mock(return_value={item.id})
        provider._ensure_thumbnails_via_adb = fallback
        loaded = provider.ensure_thumbnails([item])
        self.assertEqual(loaded, {item.id})
        self.assertEqual(len(fallback.call_args.args[0]), 1)

    def test_helper_thumbnail_failure_uses_adb_fallback(self) -> None:
        provider, item = self._provider_with_item()
        provider.media_helper = Mock()
        provider.media_helper.request.return_value = None
        fallback = Mock(return_value={item.id})
        provider._ensure_thumbnails_via_adb = fallback
        loaded = provider.ensure_thumbnails([item])
        self.assertEqual(loaded, {item.id})
        self.assertEqual(len(fallback.call_args.args[0]), 1)

    def test_stop_media_helper_closes_and_clears_helper(self) -> None:
        provider = self.provider_for_tests()
        helper = Mock()
        provider.media_helper = helper
        provider.stop_media_helper()
        helper.close.assert_called_once()
        self.assertIsNone(provider.media_helper)


if __name__ == "__main__":
    unittest.main()
