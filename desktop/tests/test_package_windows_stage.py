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

    def test_automation_examples_are_required_and_copied_without_python_caches(self) -> None:
        required = set(stage.REQUIRED_STAGING_FILES)
        for name in stage.AUTOMATION_EXAMPLE_FILES:
            self.assertIn(f"resources/app/examples/automation/{name}", required)
            source = REPO_ROOT / "examples" / "automation" / name
            self.assertTrue(source.is_file(), f"仓库缺少预设脚本文件：{source}")
            self.assertGreater(source.stat().st_size, 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            src = root / "examples" / "automation"
            (src / "__pycache__").mkdir(parents=True)
            (src / "__pycache__" / "stale.cpython-314.pyc").write_bytes(b"cache")
            (src / "stale.pyc").write_bytes(b"cache")
            (src / "README.md").write_text("说明", encoding="utf-8")
            for name in stage.AUTOMATION_EXAMPLE_FILES:
                (src / name).write_text("# fixture\n", encoding="utf-8")
            app_dir = Path(tmp) / "staging" / "resources" / "app"
            stage.copy_automation_examples(root, app_dir)
            dst = app_dir / "examples" / "automation"
            for name in stage.AUTOMATION_EXAMPLE_FILES:
                self.assertEqual((dst / name).read_text(encoding="utf-8"), "# fixture\n")
            self.assertTrue((dst / "README.md").is_file())
            self.assertFalse((dst / "__pycache__").exists())
            self.assertFalse((dst / "stale.pyc").exists())

            (src / "pdd_goods_ocr_search.py").unlink()
            with self.assertRaises(SystemExit):
                stage.copy_automation_examples(root, app_dir)

    def test_shell_packages_copy_preset_automation_examples(self) -> None:
        macos = (REPO_ROOT / "desktop" / "scripts" / "package_macos_app.sh").read_text(encoding="utf-8")
        windows = (REPO_ROOT / "desktop" / "scripts" / "package_windows_app.sh").read_text(encoding="utf-8")
        self.assertIn('$REPO_ROOT/examples/automation', macos)
        self.assertIn('$REPO_ROOT/examples/automation', windows)
        for name in stage.AUTOMATION_EXAMPLE_FILES:
            self.assertIn(name, macos)
            self.assertIn(f'resources/app/examples/automation/{name}', windows)
        self.assertRegex(macos, r"examples/automation.*__pycache__")
        self.assertRegex(windows, r"examples/automation.*__pycache__")

    def test_shell_packages_include_adb_shell_v2(self) -> None:
        macos = (REPO_ROOT / "desktop" / "scripts" / "package_macos_app.sh").read_text(encoding="utf-8")
        windows = (REPO_ROOT / "desktop" / "scripts" / "package_windows_app.sh").read_text(encoding="utf-8")
        portable = (REPO_ROOT / "scripts" / "build_windows_portable.sh").read_text(encoding="utf-8")
        self.assertIn("adb_shell_v2.py", macos)
        self.assertIn('check_required "resources/adb_shell_v2.py"', windows)
        self.assertIn("adb_shell_v2.py", portable)
        self.assertIn("adb_shell_v2.py", stage.ROOT_PROVIDERS)
        self.assertIn("resources/adb_shell_v2.py", stage.REQUIRED_STAGING_FILES)
        import prune_windows_desktop_staging as prune  # noqa: PLC0415

        self.assertIn("resources/adb_shell_v2.py", prune.REQUIRED_KEPT_FILES)


if __name__ == "__main__":
    unittest.main()
