from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import afc_backend
import wpd_backend


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    return path


class DesktopWindowsLayoutTests(unittest.TestCase):
    def test_afc_library_falls_back_to_interpreter_resources_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _touch(root / "provider" / "afc_backend.py")
            library = _touch(root / "resources" / "bin" / "libimobiledevice-1.0.dll")
            python = _touch(root / "resources" / "app" / "runtime" / "python.exe")
            with patch.object(afc_backend, "__file__", str(provider)), patch.object(
                sys, "executable", str(python)
            ), patch("afc_backend.platform.system", return_value="Windows"), patch(
                "afc_backend.shutil.which", return_value=None
            ):
                self.assertEqual(afc_backend.AfcClient.find_library(), str(library.resolve()))

    def test_afc_library_falls_back_to_old_app_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _touch(root / "provider" / "afc_backend.py")
            library = _touch(root / "resources" / "app" / "bin" / "libimobiledevice-1.0.dll")
            python = _touch(root / "resources" / "app" / "runtime" / "python.exe")
            with patch.object(afc_backend, "__file__", str(provider)), patch.object(
                sys, "executable", str(python)
            ), patch("afc_backend.platform.system", return_value="Windows"), patch(
                "afc_backend.shutil.which", return_value=None
            ):
                self.assertEqual(afc_backend.AfcClient.find_library(), str(library.resolve()))

    def test_afc_darwin_prefers_stable_opt_paths(self) -> None:
        root = Path("/tmp/pmd-afc-root")
        prefix = Path("/opt/homebrew/Cellar/libimobiledevice/1.4.0")
        directories = afc_backend._darwin_library_directories(
            root, [Path("/opt/homebrew/bin")], prefix
        )
        self.assertLess(
            directories.index(Path("/opt/homebrew/opt/libimobiledevice/lib")),
            directories.index(prefix / "lib"),
        )
        self.assertEqual(directories[-1], prefix / "lib")

    def test_wpd_helper_in_resources_bin_wpd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _touch(root / "resources" / "wpd_backend.py")
            helper = _touch(root / "resources" / "bin" / "wpd" / "wpd-helper.exe")
            with patch.object(wpd_backend, "__file__", str(provider)), patch.object(
                sys, "executable", str(root / "resources" / "app" / "runtime" / "python.exe")
            ), patch.dict(os.environ, {wpd_backend.HELPER_ENV_VAR: ""}), patch(
                "wpd_backend.shutil.which", return_value=None
            ):
                self.assertEqual(wpd_backend.helper_path(), helper.resolve())

    def test_wpd_helper_falls_back_to_interpreter_resources_bin_wpd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _touch(root / "provider" / "wpd_backend.py")
            helper = _touch(root / "resources" / "bin" / "wpd" / "wpd-helper.exe")
            with patch.object(wpd_backend, "__file__", str(provider)), patch.object(
                sys, "executable", str(root / "resources" / "app" / "runtime" / "python.exe")
            ), patch.dict(os.environ, {wpd_backend.HELPER_ENV_VAR: ""}), patch(
                "wpd_backend.shutil.which", return_value=None
            ):
                self.assertEqual(wpd_backend.helper_path(), helper.resolve())

    def test_wpd_helper_in_old_app_bin_wpd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            provider = _touch(root / "resources" / "wpd_backend.py")
            helper = _touch(root / "resources" / "app" / "bin" / "wpd" / "wpd-helper.exe")
            with patch.object(wpd_backend, "__file__", str(provider)), patch.object(
                sys, "executable", str(root / "resources" / "app" / "runtime" / "python.exe")
            ), patch.dict(os.environ, {wpd_backend.HELPER_ENV_VAR: ""}), patch(
                "wpd_backend.shutil.which", return_value=None
            ):
                self.assertEqual(wpd_backend.helper_path(), helper.resolve())

    def test_invalid_wpd_helper_override_does_not_fall_back(self) -> None:
        with patch.dict(os.environ, {wpd_backend.HELPER_ENV_VAR: "/definitely/missing/wpd-helper.exe"}):
            self.assertIsNone(wpd_backend.helper_path())


if __name__ == "__main__":
    unittest.main()