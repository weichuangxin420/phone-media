"""Windows 原生打包脚本与 staging 校验逻辑的离线单元测试。"""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "scripts" / "windows"))

import package_windows_stage as stage  # noqa: E402


class PackageWindowsNativeTests(unittest.TestCase):
    def test_powershell_script_has_utf8_bom_and_crlf(self) -> None:
        script = REPO_ROOT / "desktop" / "scripts" / "package_windows_app.ps1"
        raw = script.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "含中文 .ps1 必须带 UTF-8 BOM")
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf\xef\xbb\xbf"), ".ps1 不能有重复 BOM")
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), ".ps1 必须统一使用 CRLF")

    def test_required_staging_files_cover_shell_script_checks(self) -> None:
        sh_text = (REPO_ROOT / "desktop" / "scripts" / "package_windows_app.sh").read_text(
            encoding="utf-8"
        )
        required_in_sh = set()
        for line in sh_text.splitlines():
            stripped = line.strip()
            if stripped.startswith('check_required "') and stripped.endswith('"'):
                rel = stripped[len('check_required "') : -1]
                if "coredevice-runtime/" not in rel:
                    required_in_sh.add(rel)
        missing = required_in_sh - set(stage.REQUIRED_STAGING_FILES)
        self.assertEqual(missing, set(), f"package_windows_stage 漏掉必需文件：{sorted(missing)}")

    def test_assert_pe_accepts_minimal_pe_and_rejects_non_pe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            valid = Path(tmp) / "valid.exe"
            header = bytearray(0x80)
            header[0:2] = b"MZ"
            header[0x3C:0x40] = (0x40).to_bytes(4, "little")
            header[0x40:0x44] = b"PE\0\0"
            valid.write_bytes(header)
            stage.assert_pe(valid)

            bad = Path(tmp) / "bad.exe"
            bad.write_bytes(b"NOT_A_PE_BINARY")
            with self.assertRaises(SystemExit):
                stage.assert_pe(bad)

    def test_verify_apple_usb_driver_rejects_hash_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            drv = root / "driver"
            drv.mkdir()
            inf = drv / "appleusb.inf"
            inf.write_bytes(b"inf-data")
            manifest = root / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "files": [
                            {
                                "file": "driver/appleusb.inf",
                                "bytes": len(b"inf-data"),
                                "sha256": hashlib.sha256(b"inf-data").hexdigest(),
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            stage.verify_apple_usb_driver(root, manifest)

            inf.write_bytes(b"tampered")
            with self.assertRaises(SystemExit):
                stage.verify_apple_usb_driver(root, manifest)

    def test_stage_electron_skips_install_markers_and_renames_exe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            el_src = root / "electron"
            (el_src / "resources").mkdir(parents=True)
            (el_src / "electron.exe").write_bytes(b"MZ-fake")
            (el_src / "version").write_text(stage.EXPECTED_ELECTRON_VERSION, encoding="utf-8")
            (el_src / "resources" / "default_app.asar").write_bytes(b"asar")
            (el_src / ".phone-media-install").write_text("old", encoding="utf-8")
            (el_src / "Uninstall.exe").write_bytes(b"old-uninst")

            staging = root / "staging"
            stage.stage_electron(staging, None, el_src)
            self.assertTrue((staging / "Phone Media.exe").is_file())
            self.assertFalse((staging / "electron.exe").exists())
            self.assertFalse((staging / ".phone-media-install").exists())
            self.assertFalse((staging / "Uninstall.exe").exists())
            self.assertTrue((staging / "resources" / "default_app.asar").is_file())


if __name__ == "__main__":
    unittest.main()
