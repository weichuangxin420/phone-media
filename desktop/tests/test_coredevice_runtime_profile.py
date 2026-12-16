"""Windows CoreDevice 运行时必须包含 pytun-pmd3（pymobiledevice3 的 userspace tunnel 依赖）。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "scripts"))

import prepare_coredevice_runtime as runtime  # noqa: E402


class CoreDeviceRuntimeProfileTests(unittest.TestCase):
    def test_windows_profile_includes_pytun_pmd3(self) -> None:
        win = runtime.profile_for_platform("win32")
        self.assertEqual(win.get("pytun-pmd3"), "3.0.3")
        self.assertEqual(win.get("pymobiledevice3"), "11.52.1")
        self.assertNotIn("ioregistry", win)
        self.assertEqual(win.get("win32-setctime"), "1.2.1")

    def test_macos_profile_still_has_pytun_and_ioregistry(self) -> None:
        mac = runtime.profile_for_platform("darwin")
        self.assertEqual(mac.get("pytun-pmd3"), "3.0.3")
        self.assertEqual(mac.get("ioregistry"), "0.0.6")

    def test_copyleft_sources_include_pytun_pmd3(self) -> None:
        self.assertIn("pytun-pmd3", runtime.COPYLEFT)
        self.assertIn("pytun-pmd3", runtime.profile_for_platform("win32"))


if __name__ == "__main__":
    unittest.main()
