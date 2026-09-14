"""Cross-platform wheel layout checks; no Windows code or phone data is executed."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
import zipfile

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("windows_build_helpers", REPO / "scripts/windows_build_helpers.py")
helpers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helpers)


class WindowsWheelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="windows-wheel-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.wheels = self.root / "wheels"
        self.wheels.mkdir()
        self.package = self.root / "中文 package"
        self.site = self.package / "runtime/Lib/site-packages"
        self.archive = self.wheels / "fixture_native-1.0-cp312-cp312-win_amd64.whl"
        # Dummy payloads exercise packaging only; never import the PE fixtures.
        self.files = {
            "_fixture_native.cp312-win_amd64.pyd": b"extension fixture",
            "fixture_native-1.0.data/platlib/fixture.dll": b"native dependency fixture",
            "fixture_native-1.0.data/purelib/fixture_pkg/__init__.py": b"# fixture\n",
            "fixture_native.libs/codec.dll": b"private dependency fixture",
            "fixture_native-1.0.dist-info/WHEEL": (
                b"Wheel-Version: 1.0\nRoot-Is-Purelib: false\nTag: cp312-cp312-win_amd64\n"
            ),
            "fixture_native-1.0.dist-info/METADATA": (
                b"Metadata-Version: 2.1\nName: fixture-native\nVersion: 1.0\n"
            ),
        }
        record_path = "fixture_native-1.0.dist-info/RECORD"
        record = ""
        for name, payload in self.files.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(payload).digest()).rstrip(b"=").decode("ascii")
            record += f"{name},sha256={digest},{len(payload)}\n"
        record += f"{record_path},,\n"
        self.files[record_path] = record.encode("utf-8")
        with zipfile.ZipFile(self.archive, "w") as archive:
            for name, payload in self.files.items():
                archive.writestr(name, payload)

    def install_fixture_layout(self):
        for name, payload in self.files.items():
            if name.startswith("fixture_native-1.0.data/"):
                name = name.split("/", 2)[2]
            target = self.site / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)

    def test_raw_unzip_leaves_required_dll_at_wrong_path(self):
        with zipfile.ZipFile(self.archive) as archive:
            archive.extractall(self.site)
        with self.assertRaisesRegex(RuntimeError, "missing at installed path:.*fixture.dll"):
            helpers.verify_wheel_layout(self.wheels, self.package)

    def test_real_pip_relocates_native_and_python_payloads(self):
        helpers.install_windows_wheels(self.wheels, self.package)
        self.assertEqual((self.site / "fixture.dll").read_bytes(), b"native dependency fixture")
        self.assertTrue((self.site / "fixture_pkg/__init__.py").is_file())
        self.assertTrue((self.site / "fixture_native.libs/codec.dll").is_file())
        self.assertFalse((self.site / "fixture_native-1.0.data").exists())
        record = (self.site / "fixture_native-1.0.dist-info/RECORD").read_text(encoding="utf-8")
        self.assertIn("fixture.dll,sha256=", record)
        self.assertNotIn(".data/platlib", record)

    def test_modified_dependency_is_rejected(self):
        self.install_fixture_layout()
        (self.site / "fixture.dll").write_bytes(b"corrupted dependency")
        with self.assertRaisesRegex(RuntimeError, "content mismatch:.*fixture.dll"):
            helpers.verify_wheel_layout(self.wheels, self.package)

    def test_missing_private_dependency_is_rejected(self):
        self.install_fixture_layout()
        (self.site / "fixture_native.libs/codec.dll").unlink()
        with self.assertRaisesRegex(RuntimeError, "missing at installed path:.*codec.dll"):
            helpers.verify_wheel_layout(self.wheels, self.package)

    def test_rewritten_record_is_allowed(self):
        self.install_fixture_layout()
        (self.site / "fixture_native-1.0.dist-info/RECORD").write_text("updated by pip\n", encoding="utf-8")
        helpers.verify_wheel_layout(self.wheels, self.package)

    def test_empty_wheels_are_rejected(self):
        self.archive.unlink()
        for action in (helpers.install_windows_wheels, helpers.verify_wheel_layout):
            with self.subTest(action=action.__name__):
                with self.assertRaisesRegex(RuntimeError, "No Windows wheels"):
                    action(self.wheels, self.package)


if __name__ == "__main__":
    unittest.main()
