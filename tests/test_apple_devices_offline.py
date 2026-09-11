"""Exercise the real PowerShell verifier with local package files; never install."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "packaging/windows/apple-devices-offline"
PAYLOAD = Path(os.environ.get("APPLE_DEVICES_TEST_PAYLOAD", ROOT / "dist/windows/apple-devices-offline-x64"))


@unittest.skipUnless(os.name == "nt", "Windows PowerShell validation")
class OfflineVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="Apple 验证 ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = json.loads((TEMPLATES / "package-manifest.json").read_text(encoding="utf-8"))
        for entry in self.manifest["packages"]:
            source = PAYLOAD / entry["file"]
            if not source.is_file():
                self.skipTest("Set APPLE_DEVICES_TEST_PAYLOAD to the downloaded original packages")
            try:
                os.link(source, self.root / entry["file"])
            except OSError:
                shutil.copyfile(source, self.root / entry["file"])
        shutil.copyfile(TEMPLATES / "install.ps1", self.root / "install.ps1")

    def verify(self, expected_code, expected_text):
        (self.root / "package-manifest.json").write_text(json.dumps(self.manifest), encoding="utf-8")
        environment = os.environ.copy()
        environment["PHONE_MEDIA_LOG_DIR"] = str(self.root / "logs")
        command = [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                   "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.root / "install.ps1"), "-CheckOnly"]
        result = subprocess.run(command, env=environment, capture_output=True, timeout=90,
                                encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        self.assertIn(expected_text, result.stdout)
        self.assertTrue((self.root / "logs/apple-devices-offline-check.log").is_file())
        self.assertFalse((self.root / "logs/apple-devices-offline-install.log").exists())

    def test_original_signed_packages(self):
        self.verify(0, "本次仅检查")

    def test_missing_payload(self):
        (self.root / self.manifest["packages"][0]["file"]).unlink()
        self.verify(1, "缺少安装文件")

    def test_wrong_hash(self):
        self.manifest["packages"][0]["sha256"] = "0" * 64
        self.verify(1, "文件校验失败")

    def test_unsigned_payload_even_with_matching_hash(self):
        entry = self.manifest["packages"][0]
        target = self.root / entry["file"]
        target.unlink()  # Remove the test link before writing, preserving the original.
        content = b"unsigned test payload"
        target.write_bytes(content)
        entry.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        self.verify(1, "数字签名验证失败")

    def test_unknown_manifest_filename(self):
        self.manifest["packages"][0]["file"] = "../unexpected.msix"
        self.verify(1, "未知或重复的文件")


if __name__ == "__main__":
    unittest.main()
