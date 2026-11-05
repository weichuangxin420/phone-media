from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import app
from scripts.windows_build_helpers import verify_package_layout
from wpd_backend import WpdObject


class WpdProgressiveTests(unittest.TestCase):
    def test_long_wpd_scan_waits_after_completion_before_rescanning(self) -> None:
        self.assertFalse(
            app.media_refresh_due(147.0, 15.0, 0.0, 146.0, after_completion=True)
        )
        self.assertTrue(
            app.media_refresh_due(161.0, 15.0, 0.0, 146.0, after_completion=True)
        )
        self.assertTrue(
            app.media_refresh_due(4.0, 3.0, 0.0, 1.0, after_completion=False)
        )

    def _provider(self, cache_root: Path) -> app.WpdMediaProvider:
        with patch("app.tempfile.gettempdir", return_value=str(cache_root)), patch(
            "app.system_channel_status", return_value=(False, "test")
        ):
            provider = app.WpdMediaProvider("test-device")
        provider._channel_detail = lambda: "test"
        return provider

    @staticmethod
    def _object(*, persistent_id: str | None = "stable-1") -> WpdObject:
        now = datetime.now()
        return WpdObject(
            object_id="session-1",
            name="photo.jpg",
            kind="image",
            size=123,
            created=now,
            modified=now,
            persistent_id=persistent_id,
        )

    def test_fast_and_full_scans_prefetch_thumbnails_in_batches(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            provider = self._provider(Path(temporary))
            self.assertEqual(provider.media_refresh_interval_seconds(), 15.0)
            provider.helper.list_media = Mock(
                side_effect=[
                    ([self._object()], {"partial": True}),
                    ([self._object()], {"partial": False}),
                ]
            )

            items, partial = provider.list_media_fast()
            self.assertTrue(partial)
            self.assertEqual(len(items), 1)
            self.assertFalse(provider.listing_cache_path.exists())

            provider.list_media()
            self.assertTrue(provider.listing_cache_path.exists())
            first, second = provider.helper.list_media.call_args_list
            self.assertEqual(first.kwargs["scan_cap"], provider.FAST_SCAN_CAP)
            self.assertEqual(first.kwargs["thumbnail_count"], provider.FAST_THUMBNAIL_BATCH)
            self.assertEqual(second.kwargs["scan_cap"], 0)
            self.assertEqual(second.kwargs["thumbnail_count"], provider.THUMBNAIL_BATCH)

    def test_cached_persistent_id_remains_readable_before_enumeration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            provider = self._provider(root)
            provider.helper.list_media = Mock(return_value=([self._object()], {"partial": False}))
            provider.list_media()

            restored = self._provider(root)
            cached = restored.load_cached_media()
            self.assertEqual(len(cached), 1)
            self.assertEqual(restored.object_index[cached[0].id], ("", "stable-1"))
            restored.helper.read = Mock()
            restored._read_object(cached[0], root / "download.jpg")
            restored.helper.read.assert_called_once_with(
                root / "download.jpg", object_id="", persistent_id="stable-1"
            )
            self.assertEqual(restored.ensure_thumbnails(cached), set())

    def test_session_only_ids_are_not_written_to_listing_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            provider = self._provider(Path(temporary))
            provider.helper.list_media = Mock(
                return_value=([self._object(persistent_id=None)], {"partial": False})
            )
            provider.list_media()
            payload = json.loads(provider.listing_cache_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["version"], 2)
            self.assertEqual(payload["items"], [])

    def test_oversized_listing_cache_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            provider = self._provider(Path(temporary))
            provider.listing_cache_path.parent.mkdir(parents=True, exist_ok=True)
            provider.listing_cache_path.write_bytes(
                b" " * (provider.LISTING_CACHE_MAX_FILE_BYTES + 1)
            )
            self.assertEqual(provider.load_cached_media(), [])

    def test_package_layout_requires_wpd_backend_and_native_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            package = Path(temporary)
            (package / "app.py").write_bytes(b"x")
            with self.assertRaisesRegex(RuntimeError, "automation_backend.py"):
                verify_package_layout(package)
            for name in (
                "automation_backend.py",
                "wpd_backend.py",
                "bin/wpd/wpd-helper.exe",
                "bin/wpd/wpd-bridge.exe",
                "bin/wpd/Interop.PortableDeviceApiLib.dll",
            ):
                target = package / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"x")
            verify_package_layout(package)

    def test_both_builders_stage_the_backend_and_check_layout(self) -> None:
        project = Path(__file__).resolve().parents[1]
        for relative in (
            "scripts/build_windows_portable.ps1",
            "scripts/build_windows_portable.sh",
        ):
            with self.subTest(builder=relative):
                source = (project / relative).read_text(encoding="utf-8-sig")
                self.assertIn("wpd_backend.py", source)
                self.assertIn("automation_backend.py", source)
                self.assertIn("verify-layout", source)


if __name__ == "__main__":
    unittest.main()
