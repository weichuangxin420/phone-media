"""Bounded archive and wheel helpers for Windows portable-package builders."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tarfile
import zipfile


def extract_zstd(archive: Path, destination: Path, build_tools: Path) -> None:
    sys.path.insert(0, str(build_tools))
    import zstandard

    with archive.open("rb") as source:
        with zstandard.ZstdDecompressor().stream_reader(source) as reader:
            with tarfile.open(fileobj=reader, mode="r|") as contents:
                contents.extractall(destination, filter="data")


def verify_wheel_layout(wheels: Path, package: Path) -> None:
    """Check importable wheel payloads after installation without loading PE code."""
    site_packages = package / "runtime/Lib/site-packages"
    archives = sorted(wheels.glob("*.whl"))
    if not archives:
        raise RuntimeError("No Windows wheels to verify")
    checked = 0
    relocated = 0
    for wheel in archives:
        with zipfile.ZipFile(wheel) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                parts = PurePosixPath(member.filename).parts
                if parts[0].endswith(".data"):
                    if len(parts) < 3 or parts[1] not in {"platlib", "purelib"}:
                        continue  # pip handles scripts, headers and non-importable data.
                    parts = parts[2:]
                    relocated += 1
                # pip rewrites RECORD with installed paths and may add metadata.
                if parts[0].endswith(".dist-info") and parts[-1] == "RECORD":
                    continue
                target = site_packages.joinpath(*parts)
                if not target.is_file():
                    raise RuntimeError(f"Wheel file missing at installed path: {wheel.name}: {target.relative_to(package)}")
                with archive.open(member) as source, target.open("rb") as installed:
                    if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(installed, "sha256").digest():
                        raise RuntimeError(f"Wheel file content mismatch: {wheel.name}: {target.relative_to(package)}")
                checked += 1
    print(f"WINDOWS_WHEEL_LAYOUT_OK files={checked} relocated={relocated}")


def install_windows_wheels(wheels: Path, package: Path) -> None:
    """Use pip's wheel installation scheme for a CPython 3.12 Windows target."""
    archives = sorted(wheels.glob("*.whl"))
    if not archives:
        raise RuntimeError("No Windows wheels to install")
    subprocess.run(
        [sys.executable, "-m", "pip", "--isolated", "install",
         "--disable-pip-version-check", "--no-cache-dir", "--no-index", "--no-deps",
         "--no-compile", "--only-binary=:all:", "--platform", "win_amd64",
         "--python-version", "312", "--implementation", "cp", "--abi", "cp312",
         "--target", str(package / "runtime/Lib/site-packages"),
         *map(str, archives)],
        check=True,
    )
    verify_wheel_layout(wheels, package)


def verify(package: Path) -> None:
    # Do not let an SDK or developer tool on the host PATH hide a missing DLL.
    windows = Path(os.environ["SystemRoot"])
    os.environ["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    sys.path.insert(0, str(package))
    import PIL.Image
    import cv2
    import pi_heif
    from tkinterdnd2 import TkinterDnD

    # pi_heif defers native import errors until registration; import alone passes.
    pi_heif.register_heif_opener(thumbnails=False)
    print("HEIF_NATIVE_OK", pi_heif.libheif_version())
    assert sys.version_info[:2] == (3, 12), sys.version
    assert sys.maxsize > 2**32
    assert Path(sys.executable).resolve().is_relative_to(package)
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        print("TK_DND_OK", root.tk.call("info", "patchlevel"), root.TkdndVersion)
    finally:
        root.destroy()
    with os.add_dll_directory(str(package / "bin")):
        for library in (package / "bin").glob("*.dll"):
            ctypes.CDLL(str(library))
    print("IPHONE_DLL_OK")
    for binary, argument in (
        ("platform-tools/adb.exe", "version"),
        ("ffmpeg/bin/ffmpeg.exe", "-version"),
        ("ffmpeg/bin/ffplay.exe", "-version"),
        ("bin/idevice_id.exe", "--version"),
        ("bin/ideviceinfo.exe", "--version"),
        # The WPD helper lives in a subdirectory because its Interop.*.dll is a
        # managed assembly and the bin/*.dll sweep above would fail on it.
        ("bin/wpd/wpd-helper.exe", "version"),
    ):
        result = subprocess.run(
            [str(package / binary), argument], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError(f"{binary}: exit {result.returncode}: {result.stderr[:1000]!r}")
        print("BINARY_OK", binary, (result.stdout or result.stderr).decode("utf-8", "replace").splitlines()[0])
    versions = {
        name: importlib.metadata.version(name)
        for name in ("Pillow", "pi-heif", "opencv-python", "numpy", "tkinterdnd2")
    }
    (package / "python-dependencies.json").write_text(
        json.dumps(versions, indent=2) + "\n", encoding="utf-8"
    )
    print("PYTHON_DEPENDENCIES_OK", json.dumps(versions))


def normalize_launchers(package: Path) -> None:
    """Cross builds must retain Windows batch line endings and PS 5.1 Unicode."""
    for path in package.rglob("*"):
        if not path.is_file():
            continue
        # The embedded CPython runtime contains vendor scripts.  Re-encoding them
        # would make an otherwise byte-identical validated runtime differ from its
        # source distribution, while the launchers we own all live outside it.
        if "runtime" in path.relative_to(package).parts:
            continue
        if path.suffix.lower() not in {".cmd", ".ps1"}:
            continue
        text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        encoding = "utf-8-sig" if path.suffix.lower() == ".ps1" else "utf-8"
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
    print("WINDOWS_LAUNCHER_ENCODING_OK")


def verify_package_layout(package: Path) -> None:
    """Reject a portable package that cannot import its WPD backend at startup."""
    required = (
        "app.py",
        "adb_shell_v2.py",
        "automation_backend.py",
        "wpd_backend.py",
        "native/android-media-helper.jar",
        "bin/wpd/wpd-helper.exe",
        "bin/wpd/wpd-bridge.exe",
        "bin/wpd/Interop.PortableDeviceApiLib.dll",
    )
    missing = [
        name
        for name in required
        if not (package / name).is_file() or not (package / name).stat().st_size
    ]
    if missing:
        raise RuntimeError("Windows 便携包缺少必需文件: " + ", ".join(missing))
    print("WINDOWS_PACKAGE_LAYOUT_OK", len(required))


def _sha256(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _copy_verified_file(source: Path, destination: Path, expected_size: int, expected_hash: str) -> None:
    if not source.is_file():
        raise RuntimeError(f"Apple 离线组件缺少源文件: {source}")
    if source.stat().st_size != expected_size or _sha256(source) != expected_hash:
        raise RuntimeError(f"Apple 离线组件源文件校验失败: {source.name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    if destination.stat().st_size != expected_size or _sha256(destination) != expected_hash:
        raise RuntimeError(f"Apple 离线组件复制校验失败: {destination.relative_to(destination.parents[2])}")


def stage_apple_offline(project: Path, devices_source: Path, driver_source: Path, package: Path) -> None:
    """Stage pre-verified Apple Devices and Apple USB payloads into a full package.

    The binary payloads are intentionally ignored by Git. Builders only accept the
    pinned manifests and copy the original files after checking their byte size and
    SHA-256, so a stale or substituted local cache cannot silently enter a release.
    """
    project = project.resolve()
    package = package.resolve()
    device_templates = project / "packaging/windows/apple-devices-offline"
    driver_templates = project / "packaging/windows/apple-usb-driver"
    devices_source = devices_source.resolve()
    driver_source = driver_source.resolve()
    device_manifest_path = device_templates / "package-manifest.json"
    driver_manifest_path = driver_templates / "driver-manifest.json"
    device_manifest = json.loads(device_manifest_path.read_text(encoding="utf-8"))
    driver_manifest = json.loads(driver_manifest_path.read_text(encoding="utf-8"))
    device_target = package / "apple-devices-offline"
    driver_target = package / "apple-usb-driver"

    for wrapper in ("检查AppleDevices离线包.cmd", "安装AppleDevices.cmd", "检查USB驱动包.cmd", "安装USB驱动.cmd"):
        source = project / "packaging/windows" / wrapper
        if not source.is_file():
            raise RuntimeError(f"Apple 离线组件根目录入口缺失: {source}")
        shutil.copy2(source, package / wrapper)

    for template in ("install.ps1", "安装AppleDevices.cmd", "检查离线包.cmd", "使用说明.txt", "package-manifest.json"):
        source = device_templates / template
        if not source.is_file():
            raise RuntimeError(f"Apple Devices 模板缺失: {source}")
        device_target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, device_target / template)
    package_entries = device_manifest.get("packages")
    if not isinstance(package_entries, list) or len(package_entries) != 3:
        raise RuntimeError("Apple Devices 清单不完整")
    names: set[str] = set()
    for entry in package_entries:
        name = entry.get("file")
        if not isinstance(name, str) or Path(name).name != name or name in names:
            raise RuntimeError("Apple Devices 清单含有未知或重复文件名")
        names.add(name)
        _copy_verified_file(
            devices_source / name,
            device_target / name,
            int(entry["bytes"]),
            str(entry["sha256"]),
        )

    for template in ("install.ps1", "安装USB驱动.cmd", "检查USB驱动包.cmd", "使用说明.txt", "driver-manifest.json"):
        source = driver_templates / template
        if not source.is_file():
            raise RuntimeError(f"Apple USB 驱动模板缺失: {source}")
        driver_target.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, driver_target / template)
    driver_entries = driver_manifest.get("files")
    if not isinstance(driver_entries, list) or len(driver_entries) != 5:
        raise RuntimeError("Apple USB 驱动清单不完整")
    names.clear()
    for entry in driver_entries:
        relative = entry.get("file")
        if not isinstance(relative, str):
            raise RuntimeError("Apple USB 驱动清单文件名无效")
        parts = PurePosixPath(relative).parts
        if len(parts) != 2 or parts[0] != "driver" or parts[1] in names:
            raise RuntimeError("Apple USB 驱动清单含有未知或重复文件名")
        names.add(parts[1])
        _copy_verified_file(
            driver_source / parts[1],
            driver_target / "driver" / parts[1],
            int(entry["bytes"]),
            str(entry["sha256"]),
        )
    print("APPLE_OFFLINE_PAYLOAD_OK devices=3 driver_files=5 wrappers=4")


def archive_package(package: Path, destination: Path) -> None:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(package.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            archive.write(path, path.relative_to(package.parent))
    with zipfile.ZipFile(destination) as archive:
        failed = archive.testzip()
        if failed is not None:
            raise RuntimeError(f"ZIP verification failed: {failed}")
    print("ZIP_CRC_OK", destination)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("extract-zstd", "verify", "verify-layout", "zip", "normalize", "install-wheels", "verify-wheels", "stage-apple-offline"))
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    {"extract-zstd": extract_zstd, "verify": verify, "verify-layout": verify_package_layout, "zip": archive_package,
     "normalize": normalize_launchers, "install-wheels": install_windows_wheels,
     "verify-wheels": verify_wheel_layout, "stage-apple-offline": stage_apple_offline}[args.action](*args.paths)


if __name__ == "__main__":
    main()
