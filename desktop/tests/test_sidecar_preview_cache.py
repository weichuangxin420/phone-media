from __future__ import annotations

import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / 'desktop' / 'python'))

import sidecar  # noqa: E402


class PreviewEncodedCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.preview_dir = self.root / 'preview'
        self.encoded_dir = self.root / 'encoded'
        self.patches = [
            mock.patch.object(sidecar, 'PREVIEW_DIR', self.preview_dir),
            mock.patch.object(sidecar, 'PREVIEW_ENCODED_DIR', self.encoded_dir),
            mock.patch.object(sidecar, '_PREVIEW_ENCODED_META', {}),
        ]
        for patcher in self.patches:
            patcher.start()
        self.addCleanup(self._cleanup)

    def _cleanup(self) -> None:
        for patcher in reversed(self.patches):
            patcher.stop()
        self.temp.cleanup()

    def _image(self, name: str, size: tuple[int, int], color: tuple[int, int, int]) -> Path:
        path = self.root / name
        Image.new('RGB', size, color).save(path, 'JPEG', quality=95)
        return path

    def test_second_encode_from_touched_source_reuses_cached_jpeg(self) -> None:
        source = self._image('source.jpg', (1600, 900), (200, 30, 30))
        first, width, height = sidecar._write_preview_jpeg(source, 'token-one')
        self.assertTrue(first.exists())
        self.assertEqual((width, height), (1600, 900))
        self.assertEqual(len(list(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))), 1)
        os.utime(source, None)
        open_calls = []
        real_open = Image.open

        def counting_open(*args, **kwargs):
            open_calls.append(args[0])
            return real_open(*args, **kwargs)

        with mock.patch.object(Image, 'open', side_effect=counting_open):
            second, width2, height2 = sidecar._write_preview_jpeg(source, 'token-two')
        self.assertEqual(open_calls, [])
        self.assertTrue(second.exists())
        self.assertNotEqual(first, second)
        self.assertEqual((width2, height2), (1600, 900))
        if sys.platform != 'win32':
            cached = next(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
            self.assertEqual(second.stat().st_ino, cached.stat().st_ino)
        first.unlink()
        self.assertTrue(second.exists())

    def test_replacing_source_with_same_size_new_inode_invalidates_key(self) -> None:
        source = self._image('source.jpg', (1600, 900), (200, 30, 30))
        first, _, _ = sidecar._write_preview_jpeg(source, 'token-one')
        original_size = source.stat().st_size
        first_key = sidecar._preview_source_key(source)
        replacement = self._image('replacement.jpg', (640, 360), (20, 30, 200))
        data = replacement.read_bytes()
        self.assertLessEqual(len(data), original_size)
        replacement.write_bytes(data + b'\x00' * (original_size - len(data)))
        self.assertEqual(replacement.stat().st_size, original_size)
        first.unlink()
        os.replace(replacement, source)
        second_key = sidecar._preview_source_key(source)
        self.assertNotEqual(first_key, second_key)
        second, width, height = sidecar._write_preview_jpeg(source, 'token-two')
        self.assertTrue(second.exists())
        self.assertEqual((width, height), (640, 360))

    def test_os_link_failure_falls_back_to_copy(self) -> None:
        source = self._image('source.jpg', (800, 600), (30, 200, 30))
        with mock.patch.object(sidecar.os, 'link', side_effect=OSError('no hardlinks')):
            first, width, height = sidecar._write_preview_jpeg(source, 'token-one')
            second, width2, height2 = sidecar._write_preview_jpeg(source, 'token-two')
        self.assertEqual((width, height), (800, 600))
        self.assertEqual((width2, height2), (800, 600))
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        cached = list(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        self.assertEqual(len(cached), 1)
        self.assertEqual(cached[0].read_bytes()[:3], b'\xff\xd8\xff')

    def test_utime_failure_removes_partial_target_on_cache_hit(self) -> None:
        source = self._image('source.jpg', (800, 600), (30, 200, 30))
        first, _, _ = sidecar._write_preview_jpeg(source, 'token-one')
        cached = next(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        target = sidecar.PREVIEW_DIR / 'token-two.jpg'
        with mock.patch.object(sidecar.os, 'utime', side_effect=OSError('denied')):
            hit = sidecar._link_cached_preview(cached, target)
        self.assertIsNone(hit)
        self.assertFalse(target.exists())
        self.assertTrue(first.exists())

    def test_corrupt_cached_jpeg_is_rebuilt(self) -> None:
        source = self._image('source.jpg', (800, 600), (30, 30, 200))
        first, _, _ = sidecar._write_preview_jpeg(source, 'token-one')
        cached = next(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        cached.write_bytes(b'corrupt')
        open_calls = []
        real_open = Image.open

        def counting_open(*args, **kwargs):
            open_calls.append(args[0])
            return real_open(*args, **kwargs)

        with mock.patch.object(Image, 'open', side_effect=counting_open):
            second, width, height = sidecar._write_preview_jpeg(source, 'token-two')
        self.assertTrue(open_calls)
        self.assertTrue(second.exists())
        self.assertEqual((width, height), (800, 600))
        self.assertEqual(cached.read_bytes()[:3], b'\xff\xd8\xff')

    def test_truncated_cached_jpeg_is_rebuilt_with_and_without_metadata(self) -> None:
        source = self._image('source.jpg', (1600, 900), (80, 40, 200))
        sidecar._write_preview_jpeg(source, 'token-one')
        cached = next(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        original = cached.read_bytes()
        self.assertGreater(len(original), 100)
        cached.write_bytes(original[:10])
        second, width, height = sidecar._write_preview_jpeg(source, 'token-two')
        self.assertTrue(second.exists())
        with Image.open(second) as image:
            image.load()
            self.assertEqual(image.size, (width, height))
        self.assertEqual((width, height), (1600, 900))
        self.assertGreater(cached.stat().st_size, 10)
        # 即使清空内存元数据，截断的缓存（保留合法 SOI、无 EOI）也必须重建。
        sidecar._PREVIEW_ENCODED_META.clear()
        complete = cached.read_bytes()
        cached.write_bytes(complete[: max(100, len(complete) // 2)])
        third, width3, height3 = sidecar._write_preview_jpeg(source, 'token-three')
        with Image.open(third) as image:
            image.load()
        self.assertEqual((width3, height3), (1600, 900))
        self.assertTrue(third.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX 权限位断言')
    def test_preview_and_cache_files_are_private(self) -> None:
        source = self._image('source.jpg', (800, 600), (30, 120, 200))
        target, _, _ = sidecar._write_preview_jpeg(source, 'token-one')
        cached = next(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        self.assertEqual(stat.S_IMODE(sidecar.PREVIEW_DIR.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(sidecar.PREVIEW_ENCODED_DIR.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cached.stat().st_mode), 0o600)

    def test_stale_part_files_are_pruned(self) -> None:
        sidecar.PREVIEW_ENCODED_DIR.mkdir(parents=True, exist_ok=True)
        stale = sidecar.PREVIEW_ENCODED_DIR / 'old.part'
        fresh = sidecar.PREVIEW_ENCODED_DIR / 'new.part'
        stale.write_bytes(b'old')
        fresh.write_bytes(b'new')
        old_time = time.time() - 120
        os.utime(stale, (old_time, old_time))
        sidecar._prune_encoded_previews()
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())

    def test_cache_is_bounded_and_cleans_metadata(self) -> None:
        sources = [
            self._image('a.jpg', (800, 600), (255, 0, 0)),
            self._image('b.jpg', (800, 600), (0, 255, 0)),
            self._image('c.jpg', (800, 600), (0, 0, 255)),
        ]
        with mock.patch.object(sidecar, 'MAX_ENCODED_PREVIEWS', 2):
            for index, source in enumerate(sources):
                sidecar._write_preview_jpeg(source, f'token-{index}')
        cached = list(sidecar.PREVIEW_ENCODED_DIR.glob('*.jpg'))
        self.assertEqual(len(cached), 2)
        self.assertEqual(len(sidecar._PREVIEW_ENCODED_META), 2)
        self.assertLessEqual(
            sum(path.stat().st_size for path in cached),
            sidecar.MAX_ENCODED_PREVIEW_BYTES,
        )


if __name__ == '__main__':
    unittest.main()
