"""macOS OCR helper 与自动化环境变量注入的离线测试。

运行：
    python3 -m unittest discover -s desktop/tests -p test_ocr_helper.py

测试会生成一张英文 PNG，真实调用 desktop/native/pmd-ocr；不连接手机，
不需要 mock 设备。没有 helper 或非 macOS 宿主时整类跳过。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPO_ROOT / "desktop" / "native" / "pmd-ocr"
sys.path.insert(0, str(REPO_ROOT))

import automation_backend  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - 打包 Python 应带 Pillow
    Image = ImageDraw = ImageFont = None


def _font(size: int):
    for candidate in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except Exception:
            continue
    return ImageFont.load_default(size=size)


@unittest.skipUnless(sys.platform == "darwin" and HELPER.is_file() and Image is not None, "需要 macOS、Pillow 与已编译的 pmd-ocr")
class OcrHelperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="pmd-ocr-test-")
        cls.root = Path(cls.temp.name)
        cls.image_path = cls.root / "english.png"
        image = Image.new("RGB", (1200, 500), "white")
        draw = ImageDraw.Draw(image)
        draw.text((50, 90), "PHONE MEDIA OCR TEST", fill="black", font=_font(96))
        draw.text((50, 240), "Settings and Privacy 12345", fill="black", font=_font(96))
        image.save(cls.image_path)
        cls.image_bytes = cls.image_path.read_bytes()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temp.cleanup()

    def _run(self, args: list[str], stdin: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [str(HELPER), *args],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            check=False,
        )

    def _assert_result(self, result: subprocess.CompletedProcess[bytes]) -> dict:
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", "replace"))
        self.assertTrue(result.stdout.endswith(b"\n"))
        self.assertEqual(len(result.stdout.decode("utf-8").splitlines()), 1)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["width"], 1200)
        self.assertEqual(payload["height"], 500)
        self.assertIsInstance(payload["elapsedMs"], int)
        self.assertGreaterEqual(payload["elapsedMs"], 0)
        self.assertLessEqual(len(payload["items"]), 200)
        self.assertTrue(payload["items"])
        texts = " ".join(item["text"] for item in payload["items"])
        self.assertIn("PHONE", texts)
        self.assertIn("Settings", texts)
        for item in payload["items"]:
            self.assertIsInstance(item["text"], str)
            self.assertTrue(item["text"])
            self.assertGreaterEqual(item["confidence"], 0.0)
            self.assertLessEqual(item["confidence"], 1.0)
            for key in ("x", "y", "w", "h"):
                self.assertGreaterEqual(item["box"][key], 0)
                self.assertGreaterEqual(item["normalized"][key], 0.0)
                self.assertLessEqual(item["normalized"][key], 1.0)
            self.assertLessEqual(item["box"]["x"] + item["box"]["w"], 1200)
            self.assertLessEqual(item["box"]["y"] + item["box"]["h"], 500)
            self.assertLessEqual(item["normalized"]["x"] + item["normalized"]["w"], 1.000001)
            self.assertLessEqual(item["normalized"]["y"] + item["normalized"]["h"], 1.000001)
        return payload

    def test_image_argument_accurate_default(self) -> None:
        payload = self._assert_result(self._run(["--image", str(self.image_path)]))
        self.assertEqual(payload["width"], 1200)

    def test_stdin_png_fast_mode(self) -> None:
        self._assert_result(self._run(["--fast"], stdin=self.image_bytes))

    def test_invalid_png_and_missing_image_fail_with_stderr(self) -> None:
        bad = self._run([], stdin=b"not a png")
        self.assertNotEqual(bad.returncode, 0)
        self.assertTrue(bad.stderr)
        self.assertEqual(bad.stdout, b"")
        missing = self._run(["--image", str(self.root / "missing.png")])
        self.assertNotEqual(missing.returncode, 0)
        self.assertTrue(missing.stderr)
        self.assertEqual(missing.stdout, b"")

    def test_automation_env_points_at_real_helper(self) -> None:
        helper = automation_backend.ocr_helper_path()
        self.assertIsNotNone(helper)
        script = self.root / "demo.py"
        script.write_text("print(1)\n", encoding="utf-8")
        device = automation_backend.AutomationDevice(platform="ios", identifier="unit", name="iPhone")
        with mock.patch.dict(os.environ, {"PHONE_MEDIA_OCR": ""}):
            command = automation_backend.build_script_command(
                automation_backend.validate_script_path(script), device, platform_name="Darwin"
            )
        self.assertEqual(command.env["PHONE_MEDIA_OCR"], str(helper))


if __name__ == "__main__":
    unittest.main()