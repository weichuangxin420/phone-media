"""Validate exported real driver files without installing or changing drivers."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = Path(os.environ.get("APPLE_USB_TEST_PAYLOAD", ROOT / "dist/windows/apple-usb-driver-x64-538.0.0.0/driver"))


class DriverInstallerSourceTests(unittest.TestCase):
    def test_partial_pnputil_result_is_summarized_without_instance_ids(self):
        source = (ROOT / "packaging/windows/apple-usb-driver/install.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("$pnputilOutput = @(& $pnputil", source)
        self.assertIn("$exitCode -eq 87 -and $deviceResultCount -gt 0", source)
        self.assertIn("项设备绑定或最新版状态", source)
        self.assertNotIn("Write-Host $pnputilOutput", source)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell validation")
class DriverVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="USB 驱动 ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        if not (PAYLOAD / "appleusb.inf").is_file():
            self.skipTest("Export the original driver or set APPLE_USB_TEST_PAYLOAD")
        shutil.copytree(PAYLOAD, self.root / "driver")
        shutil.copyfile(ROOT / "packaging/windows/apple-usb-driver/install.ps1", self.root / "install.ps1")

    def verify(self, expected_code, expected_text):
        environment = os.environ.copy()
        environment["PHONE_MEDIA_LOG_DIR"] = str(self.root / "logs")
        command = [str(Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                   "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.root / "install.ps1")]
        result = subprocess.run(command, env=environment, capture_output=True, timeout=45,
                                encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        self.assertIn(expected_text, result.stdout)
        self.assertTrue((self.root / "logs/apple-usb-driver-check.log").is_file())
        self.assertFalse((self.root / "logs/apple-usb-driver-install.log").exists())

    def test_original_export(self):
        self.verify(0, "本次仅校验，未安装或改变系统驱动")

    def test_modified_inf(self):
        with (self.root / "driver/appleusb.inf").open("ab") as changed:
            changed.write(b"\r\n; modified test copy\r\n")
        self.verify(1, "驱动文件哈希不符")

    def test_missing_filter(self):
        (self.root / "driver/AppleKmdfFilter.sys").unlink()
        self.verify(1, "缺少驱动文件")


if __name__ == "__main__":
    unittest.main()
