"""只验证文件头解析、缓存与读取边界，不枚举设备或访问用户相册。"""

from __future__ import annotations

import ctypes
import io
import tempfile
import unittest
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from PIL import Image

import app
from afc_backend import AfcClient, AfcError


def exif_bytes(comment: bytes = b"ASCII\0\0\0Screenshot") -> bytes:
    exif = Image.Exif()
    exif[0x8769] = {0x9286: comment}
    return exif.tobytes()


def file_bytes(fmt: str, exif: bytes) -> bytes:
    buffer = io.BytesIO()
    with Image.new("RGB", (1, 1)) as image:
        image.save(buffer, fmt, exif=exif)
    return buffer.getvalue()


class ScreenshotMetadataTests(unittest.TestCase):
    def test_exact_exif_comment(self):
        for fmt in ("PNG", "JPEG"):
            with self.subTest(fmt=fmt):
                self.assertTrue(app._has_ios_screenshot_marker(file_bytes(fmt, exif_bytes())))
                self.assertFalse(app._has_ios_screenshot_marker(file_bytes(fmt, exif_bytes(b"Screenshot export"))))
        self.assertTrue(app._has_ios_screenshot_marker(b"\0\0\0\x18ftypheic" + exif_bytes()))

    def test_missing_truncated_or_unrelated_exif(self):
        exif = Image.Exif()
        exif[270] = "Screenshot"  # ImageDescription，不能代替 UserComment
        for data in (b"", b"Screenshot", b"\x89PNG\r\n\x1a\nScreenshot", file_bytes("PNG", exif.tobytes()),
                     file_bytes("PNG", b"") + b"Screenshot", b"\0\0\0\x18ftypheicScreenshot"):
            self.assertFalse(app._has_ios_screenshot_marker(data))

    def test_afc_read_is_bounded_even_with_short_reads_and_always_closes(self):
        client = AfcClient.__new__(AfcClient)
        client._library, client._client = Mock(), None
        client._library.afc_file_open.return_value = 0
        payload = io.BytesIO(b"x" * 70000)

        def read(_client, _handle, buf, count, read_count):
            chunk = payload.read(min(3000, count))
            ctypes.memmove(buf, chunk, len(chunk))
            ctypes.cast(read_count, ctypes.POINTER(ctypes.c_uint32))[0] = len(chunk)
            return 0

        client._library.afc_file_read.side_effect = read
        self.assertEqual(client.read_header("image"), b"x" * 65536)
        self.assertEqual(payload.tell(), 65536)
        client._library.afc_file_close.assert_called_once()
        payload.seek(0)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "image"
            client.copy_file("image", dest)
            self.assertEqual(dest.read_bytes(), payload.getvalue())
        client._library.afc_file_read.side_effect = None
        client._library.afc_file_read.return_value = 5
        with self.assertRaises(AfcError):
            client.read_header("image")
        self.assertEqual(client._library.afc_file_close.call_count, 3)

    def test_afc_checks_current_album_and_caches_both_results(self):
        provider = app.AfcMediaProvider.__new__(app.AfcMediaProvider)
        provider.target_device_id = "unit"
        provider.afc_lock = nullcontext()
        provider.screenshot_cache = {}
        client = Mock(spec=AfcClient)
        client.read_header.side_effect = [file_bytes("PNG", exif_bytes()), b""]
        provider._afc_session = lambda: nullcontext(client)
        item = app.MediaItem("iphone:unit:DCIM/101APPLE/A.PNG", "A.PNG", "image", datetime.now(), 10)
        for _ in range(2):
            self.assertTrue(provider.is_ios_screenshot(item))
            self.assertFalse(provider.is_ios_screenshot(app.replace(item, size=11)))
            self.assertFalse(provider.is_ios_screenshot(app.replace(item, id="iphone:other:DCIM/101APPLE/A.PNG")))
            self.assertFalse(provider.is_ios_screenshot(app.replace(item, id="iphone:unit:DCIM/101APPLE/../A.PNG")))
        self.assertEqual(client.read_header.call_count, 2)
