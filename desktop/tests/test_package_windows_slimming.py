"""Windows 桌面端 staging 瘦身的离线单元测试。"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "desktop" / "scripts" / "windows"
sys.path.insert(0, str(SCRIPTS_DIR))

import package_windows_stage as stage  # noqa: E402
import prune_windows_desktop_staging as prune  # noqa: E402


def _touch(path: Path, data: bytes = b"data") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _make_staging(root: Path) -> Path:
    staging = root / "staging"
    for rel in prune.REQUIRED_KEPT_FILES:
        _touch(staging / rel, b"MZ" if rel.endswith(".exe") else b"data")
    for name in prune.KEEP_LOCALES:
        _touch(staging / "locales" / name, b"pak")
    for name in ("fr.pak", "de.pak", "af.pak"):
        _touch(staging / "locales" / name, b"pak")
    site_packages = staging / "resources" / "app" / "runtime" / "Lib" / "site-packages"
    for rel in (
        "cv2/cv2.pyd",
        "numpy/__init__.py",
        "numpy.libs/libopenblas.dll",
        "pip/__init__.py",
        "tkinterdnd2/__init__.py",
        "opencv_python-5.0.0.93.dist-info/METADATA",
        "numpy-2.5.3.dist-info/METADATA",
        "pip-26.2.dist-info/METADATA",
        "tkinterdnd2-0.6.2.dist-info/METADATA",
    ):
        _touch(site_packages / rel)
    for rel in (
        "libheif-75127e764628a95f6db9f5070bfc87cb.dll",
        "libstdc++-6-abc.dll",
        "pymobiledevice3/__init__.py",
        "pytun_pmd3/wintun.py",
    ):
        _touch(site_packages / rel)
    _touch(
        staging / "resources" / "app" / "native" / "coredevice-runtime" / "manifest.json",
        b"{}",
    )
    runtime = staging / "resources" / "app" / "runtime"
    for rel in (
        "Lib/idlelib/__init__.py",
        "Lib/ensurepip/__init__.py",
        "Lib/lib2to3/__init__.py",
        "Lib/pydoc_data/__init__.py",
        "Lib/unittest/__init__.py",
        "Lib/venv/__init__.py",
        "Lib/turtle.py",
        "Lib/turtledemo/__main__.py",
        "include/Python.h",
        "libs/python312.lib",
        "Scripts/pip.exe",
    ):
        _touch(runtime / rel)
    for rel in (
        "Lib/tkinter/__init__.py",
        "tcl/tcl8.6/init.tcl",
        "DLLs/_tkinter.pyd",
    ):
        _touch(runtime / rel)
    platform_tools = staging / "resources" / "app" / "platform-tools"
    for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "source.properties"):
        _touch(platform_tools / name)
    for name in (
        "sqlite3.exe",
        "fastboot.exe",
        "mke2fs.exe",
        "make_f2fs.exe",
        "etc1tool.exe",
        "libwinpthread-1.dll",
        "hprof-conv.exe",
        "mke2fs.conf",
    ):
        _touch(platform_tools / name)
    _touch(staging / "resources" / "app" / "ffmpeg" / "LICENSE", b"lic")
    return staging


class PruneWindowsStagingTests(unittest.TestCase):
    def test_prune_removes_unused_components_and_keeps_runtime_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            staging = _make_staging(Path(tmp))
            stats = prune.prune_staging(staging)
            self.assertGreater(stats["files"], 20)
            self.assertGreater(stats["bytes"], 0)

            for rel in prune.REQUIRED_KEPT_FILES:
                self.assertTrue((staging / rel).is_file(), rel)
            for name in prune.KEEP_LOCALES:
                self.assertTrue((staging / "locales" / name).is_file(), name)
            for name in ("fr.pak", "de.pak", "af.pak"):
                self.assertFalse((staging / "locales" / name).exists(), name)
            site_packages = staging / "resources" / "app" / "runtime" / "Lib" / "site-packages"
            for name in ("cv2", "numpy", "numpy.libs", "pip", "tkinterdnd2"):
                self.assertFalse((site_packages / name).exists(), name)
            for rel in (
                "libheif-75127e764628a95f6db9f5070bfc87cb.dll",
                "libstdc++-6-abc.dll",
                "pymobiledevice3/__init__.py",
                "pytun_pmd3/wintun.py",
            ):
                self.assertTrue((site_packages / rel).is_file(), rel)
            self.assertTrue(
                (staging / "resources" / "app" / "native" / "coredevice-runtime" / "manifest.json").is_file()
            )
            runtime = staging / "resources" / "app" / "runtime"
            for rel in (
                "Lib/idlelib",
                "Lib/ensurepip",
                "Lib/lib2to3",
                "Lib/pydoc_data",
                "Lib/unittest",
                "Lib/venv",
                "Lib/turtle.py",
                "Lib/turtledemo",
                "include",
                "libs",
                "Scripts",
            ):
                self.assertFalse((runtime / rel).exists(), rel)
            for rel in ("Lib/tkinter/__init__.py", "tcl/tcl8.6/init.tcl", "DLLs/_tkinter.pyd"):
                self.assertTrue((runtime / rel).is_file(), rel)
            platform_tools = staging / "resources" / "app" / "platform-tools"
            self.assertEqual(
                sorted(item.name for item in platform_tools.iterdir()),
                ["AdbWinApi.dll", "AdbWinUsbApi.dll", "NOTICE.txt", "adb.exe", "source.properties"],
            )
            prune.verify_staging(staging)
            again = prune.prune_staging(staging)
            self.assertEqual(again, {"files": 0, "bytes": 0})

    def test_prune_preflight_refuses_missing_environment_before_deleting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            staging = _make_staging(Path(tmp))
            (staging / "resources" / "app" / "runtime" / "Lib" / "site-packages" / "adbutils" / "__init__.py").unlink()
            with self.assertRaises(SystemExit):
                prune.prune_staging(staging)
            self.assertTrue((staging / "locales" / "fr.pak").is_file())
            self.assertTrue((staging / "resources" / "app" / "runtime" / "Lib" / "site-packages" / "cv2").is_dir())

    def test_verify_rejects_leftover_forbidden_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            staging = _make_staging(Path(tmp))
            prune.prune_staging(staging)
            _touch(staging / "resources" / "app" / "platform-tools" / "fastboot.exe")
            with self.assertRaises(SystemExit):
                prune.verify_staging(staging)
            (staging / "resources" / "app" / "platform-tools" / "fastboot.exe").unlink()
            _touch(staging / "locales" / "fr.pak", b"pak")
            with self.assertRaises(SystemExit):
                prune.verify_staging(staging)

    def test_both_windows_packaging_paths_use_shared_prune_and_keep_env_checks(self) -> None:
        sh_text = (REPO_ROOT / "desktop" / "scripts" / "package_windows_app.sh").read_text(
            encoding="utf-8"
        )
        stage_text = (SCRIPTS_DIR / "package_windows_stage.py").read_text(encoding="utf-8")
        self.assertIn('prune_windows_desktop_staging.py" "$STAGING_DIR"', sh_text)
        self.assertIn('prune_windows_desktop_staging.py" --verify-only "$STAGING_DIR"', sh_text)
        self.assertIn('prune_windows_desktop_staging.py', stage_text)
        self.assertIn('"--verify-only"', stage_text)
        for name in ("netmuxd.exe", "libusb0.dll", "libusbK.dll", "setup.ps1", "check-driver.ps1"):
            rel = "resources/app/native/ios-usb-stack/" + name
            self.assertIn(rel, prune.REQUIRED_KEPT_FILES)
            self.assertIn(rel, stage.REQUIRED_STAGING_FILES)
            self.assertIn(f'check_required "{rel}"', sh_text)
        for rel in (
            "resources/app/platform-tools/AdbWinApi.dll",
            "resources/app/platform-tools/AdbWinUsbApi.dll",
            "resources/app/platform-tools/NOTICE.txt",
        ):
            self.assertIn(f'check_required "{rel}"', sh_text)
            self.assertIn(rel, stage.REQUIRED_STAGING_FILES)


if __name__ == "__main__":
    unittest.main()
