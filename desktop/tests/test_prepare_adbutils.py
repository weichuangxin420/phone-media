"""Windows 打包内置 adbutils 2.12.0 依赖的离线单元测试。"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "scripts"))

import prepare_adbutils as prep  # noqa: E402


def _make_wheel(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return path


def _build_synthetic_bundle(directory: Path, *, include_pillow: bool = False) -> dict[str, Path]:
    """构建最小合法的 10 个依赖 wheel（含需要剔除的 adbutils/binaries/adb.exe）。"""
    specs: dict[str, dict[str, bytes]] = {
        "adbutils-2.12.0-py3-none-any.whl": {
            "adbutils/__init__.py": b"__version__ = '2.12.0'\n",
            "adbutils/_adb.py": b"pass\n",
            "adbutils/_device.py": b"pass\n",
            "adbutils/sync.py": b"pass\n",
            "adbutils/errors.py": b"class AdbError(Exception): pass\n",
            "adbutils/binaries/__init__.py": b"# ok\n",
            "adbutils/binaries/adb.exe": b"MZ-legacy-adb",
            "adbutils/binaries/AdbWinApi.dll": b"MZ-dll",
            "adbutils/binaries/AdbWinUsbApi.dll": b"MZ-usb-dll",
            "adbutils-2.12.0.dist-info/METADATA": b"Name: adbutils\nVersion: 2.12.0\n",
        },
        "deprecation-2.1.0-py2.py3-none-any.whl": {
            "deprecation.py": b"pass\n",
            "deprecation-2.1.0.dist-info/METADATA": b"Name: deprecation\nVersion: 2.1.0\n",
        },
        "packaging-26.2-py3-none-any.whl": {
            "packaging/__init__.py": b"pass\n",
            "packaging-26.2.dist-info/METADATA": b"Name: packaging\nVersion: 26.2\n",
        },
        "retry2-0.9.5-py2.py3-none-any.whl": {
            "retry/__init__.py": b"pass\n",
            "retry2-0.9.5.dist-info/METADATA": b"Name: retry2\nVersion: 0.9.5\n",
        },
        "decorator-5.2.1-py3-none-any.whl": {
            "decorator.py": b"pass\n",
            "decorator-5.2.1.dist-info/METADATA": b"Name: decorator\nVersion: 5.2.1\n",
        },
        "requests-2.34.1-py3-none-any.whl": {
            "requests/__init__.py": b"pass\n",
            "requests-2.34.1.dist-info/METADATA": b"Name: requests\nVersion: 2.34.1\n",
        },
        "urllib3-2.7.0-py3-none-any.whl": {
            "urllib3/__init__.py": b"pass\n",
            "urllib3-2.7.0.dist-info/METADATA": b"Name: urllib3\nVersion: 2.7.0\n",
        },
        "idna-3.15-py3-none-any.whl": {
            "idna/__init__.py": b"pass\n",
            "idna-3.15.dist-info/METADATA": b"Name: idna\nVersion: 3.15\n",
        },
        "certifi-2026.4.22-py3-none-any.whl": {
            "certifi/__init__.py": b"pass\n",
            "certifi-2026.4.22.dist-info/METADATA": b"Name: certifi\nVersion: 2026.4.22\n",
        },
        "charset_normalizer-3.4.7-cp312-cp312-win_amd64.whl": {
            "charset_normalizer/__init__.py": b"pass\n",
            "charset_normalizer/md.cp312-win_amd64.pyd": b"MZ-pyd",
            "charset_normalizer-3.4.7.dist-info/METADATA": b"Name: charset-normalizer\nVersion: 3.4.7\n",
        },
    }
    if include_pillow:
        specs["pillow-12.2.0-cp312-cp312-win_amd64.whl"] = {
            "PIL/__init__.py": b"# should be ignored\n",
            "pillow-12.2.0.dist-info/METADATA": b"Name: pillow\nVersion: 12.2.0\n",
        }
    created: dict[str, Path] = {}
    for filename, content in specs.items():
        created[filename] = _make_wheel(directory / filename, content)
    return created


class PrepareAdbutilsTests(unittest.TestCase):
    def test_stages_from_offline_zip_strips_legacy_adb_and_ignores_pillow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            built = _build_synthetic_bundle(wheels_dir, include_pillow=True)

            offline_zip = root / "adbutils-2.12.0-py312-win_amd64-offline.zip"
            with zipfile.ZipFile(offline_zip, "w") as archive:
                archive.writestr("README.txt", "offline bundle")
                for wheel_path in built.values():
                    archive.write(wheel_path, arcname=f"wheels/{wheel_path.name}")

            site_packages = root / "site-packages"
            # 模拟旧版 dist-info 残留与既有 Pillow 不被覆盖
            old_meta = site_packages / "adbutils-2.0.0.dist-info"
            old_meta.mkdir(parents=True)
            (old_meta / "METADATA").write_text("Version: 2.0.0\n", encoding="utf-8")
            pil_dir = site_packages / "PIL"
            pil_dir.mkdir(parents=True)
            (pil_dir / "__init__.py").write_text("# existing runtime pillow\n", encoding="utf-8")

            with patch.object(prep, "PINNED_BY_FILENAME", {}):
                info = prep.prepare(site_packages, wheels_source=offline_zip)

            self.assertEqual(info["adbutils"], "2.12.0")
            self.assertEqual(info["wheels"], 10)
            self.assertFalse(old_meta.exists())
            self.assertEqual(
                (pil_dir / "__init__.py").read_text(encoding="utf-8"),
                "# existing runtime pillow\n",
            )
            self.assertTrue((site_packages / "adbutils" / "sync.py").is_file())
            self.assertTrue((site_packages / "adbutils" / "binaries" / "__init__.py").is_file())
            self.assertFalse((site_packages / "adbutils" / "binaries" / "adb.exe").exists())
            self.assertFalse((site_packages / "adbutils" / "binaries" / "AdbWinApi.dll").exists())
            self.assertFalse((site_packages / "adbutils" / "binaries" / "AdbWinUsbApi.dll").exists())
            self.assertTrue(
                (site_packages / "charset_normalizer" / "md.cp312-win_amd64.pyd").is_file()
            )
            prep.verify_adbutils_site_packages(site_packages)

    def test_rejects_tampered_pinned_adbutils_wheel_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            _build_synthetic_bundle(wheels_dir)
            (wheels_dir / "adbutils-2.12.0-py3-none-any.whl").unlink()
            _make_wheel(
                wheels_dir / "adbutils-2.12.0-py3-none-win_amd64.whl",
                {"adbutils/__init__.py": b"tampered"},
            )
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                prep.prepare(root / "site-packages", wheels_source=wheels_dir)

    def test_rejects_unknown_wheel_in_offline_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            _build_synthetic_bundle(wheels_dir)
            _make_wheel(
                wheels_dir / "evilpkg-1.0.0-py3-none-any.whl",
                {"evilpkg/__init__.py": b"pass\n"},
            )
            with patch.object(prep, "PINNED_BY_FILENAME", {}):
                with self.assertRaisesRegex(RuntimeError, "未允许的包"):
                    prep.prepare(root / "site-packages", wheels_source=wheels_dir)

    def test_rejects_path_traversal_inside_wheel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_wheel = _make_wheel(
                root / "requests-2.34.1-py3-none-any.whl",
                {"../escape.py": b"boom"},
            )
            with self.assertRaisesRegex(RuntimeError, "非法路径"):
                prep._extract_wheel(bad_wheel, root / "site-packages")

    def test_verify_rejects_bundled_adb_binary_and_missing_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            _build_synthetic_bundle(wheels_dir)
            site_packages = root / "site-packages"
            with patch.object(prep, "PINNED_BY_FILENAME", {}):
                prep.prepare(site_packages, wheels_source=wheels_dir)

            (site_packages / "adbutils" / "binaries" / "adb.exe").write_bytes(b"MZ")
            with self.assertRaisesRegex(RuntimeError, "内置 adb"):
                prep.verify_adbutils_site_packages(site_packages)
            (site_packages / "adbutils" / "binaries" / "adb.exe").unlink()

            (site_packages / "adbutils" / "sync.py").unlink()
            with self.assertRaisesRegex(RuntimeError, "缺少必需 adbutils 依赖文件"):
                prep.verify_adbutils_site_packages(site_packages)

    def test_offline_mode_accepts_preinstalled_site_packages_and_strips_adb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wheels_dir = root / "wheels"
            wheels_dir.mkdir()
            _build_synthetic_bundle(wheels_dir)
            site_packages = root / "site-packages"
            with patch.object(prep, "PINNED_BY_FILENAME", {}):
                prep.prepare(site_packages, wheels_source=wheels_dir)
            # 模拟已有 runtime 里残留了 adbutils/binaries/adb.exe
            (site_packages / "adbutils" / "binaries" / "adb.exe").write_bytes(b"MZ")

            info = prep.prepare(
                site_packages,
                cache_dir=root / "empty-cache",
                offline=True,
            )
            self.assertEqual(info["source"], "preinstalled")
            self.assertFalse((site_packages / "adbutils" / "binaries" / "adb.exe").exists())

    def test_real_cached_wheels_import_cleanly_in_isolated_python(self) -> None:
        cache = prep.DEFAULT_CACHE_DIR
        if not all(
            (cache / item.filename).is_file()
            and hashlib.sha256((cache / item.filename).read_bytes()).hexdigest() == item.sha256
            for item in prep.PINNED_WHEELS
        ):
            self.skipTest("本地尚未缓存全部 10 个 adbutils wheel")
        with tempfile.TemporaryDirectory() as tmp:
            site_packages = Path(tmp) / "site-packages"
            prep.prepare(site_packages, cache_dir=cache, offline=True)
            res = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-c",
                    f"import sys; sys.path.insert(0, {str(site_packages)!r}); "
                    "import adbutils; assert adbutils.__version__ == '2.12.0'; "
                    "from adbutils.errors import AdbError, AdbConnectionError, AdbTimeout; "
                    "assert hasattr(adbutils.AdbClient().device(serial='test').sync, 'push')",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
