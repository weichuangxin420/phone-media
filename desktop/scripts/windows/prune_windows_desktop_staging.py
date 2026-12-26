#!/usr/bin/env python3
"""精简 Windows 桌面端 staging，只删除桌面端不使用的组件。

只允许处理已经组装好的 staging 目录，绝不修改共享的 Windows runtime 源资产。
保留 adbutils、Pillow/HEIF、FFmpeg、HDC、Apple USB 驱动、iPhone USB 替代栈、
CoreDevice 运行时、Electron 必需的 Chromium/DLL 文件以及 Tcl/Tk（app.py 顶层导入）。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

KEEP_LOCALES = ("en-US.pak", "zh-CN.pak", "zh-TW.pak")
RUNTIME_REL = "resources/app/runtime"
SITE_PACKAGES_REL = RUNTIME_REL + "/Lib/site-packages"
REMOVE_SITE_PACKAGE_DIRS = ("cv2", "numpy", "numpy.libs", "pip", "tkinterdnd2")
REMOVE_SITE_PACKAGE_DISTINFO_PREFIXES = (
    "opencv_python-",
    "numpy-",
    "pip-",
    "tkinterdnd2-",
)
REMOVE_RUNTIME_LIB_ENTRIES = (
    "idlelib",
    "ensurepip",
    "lib2to3",
    "pydoc_data",
    "unittest",
    "venv",
    "turtle.py",
    "turtledemo",
    "test",
    "tests",
)
REMOVE_RUNTIME_TOP_ENTRIES = ("include", "libs", "Scripts")
PLATFORM_TOOLS_KEEP = (
    "adb.exe",
    "AdbWinApi.dll",
    "AdbWinUsbApi.dll",
    "NOTICE.txt",
    "source.properties",
)
REQUIRED_KEPT_FILES = (
    "resources/app.py",
    "resources/adb_shell_v2.py",
    "resources/afc_backend.py",
    "resources/automation_backend.py",
    "resources/memory_diagnostics.py",
    "resources/wpd_backend.py",
    "resources/bin/wpd/wpd-helper.exe",
    "resources/bin/wpd/wpd-bridge.exe",
    "resources/hdc/hdc.exe",
    "resources/apple-usb-driver/driver/appleusb.inf",
    "resources/app/runtime/python.exe",
    "resources/app/runtime/Lib/site-packages/adbutils/__init__.py",
    "resources/app/runtime/Lib/site-packages/PIL/__init__.py",
    "resources/app/runtime/Lib/site-packages/pi_heif/__init__.py",
    "resources/app/ffmpeg/bin/ffmpeg.exe",
    "resources/app/platform-tools/adb.exe",
    "resources/app/platform-tools/AdbWinApi.dll",
    "resources/app/platform-tools/AdbWinUsbApi.dll",
    "resources/app/platform-tools/NOTICE.txt",
    "resources/app/native/scrcpy-server.jar",
    "resources/app/native/android-media-helper.jar",
    "resources/app/native/pmd_ocr.ps1",
    "resources/app/native/ios-usb-stack/wdi-simple.exe",
    "resources/app/native/ios-usb-stack/netmuxd.exe",
    "resources/app/native/ios-usb-stack/libusb0.dll",
    "resources/app/native/ios-usb-stack/libusbK.dll",
    "resources/app/native/ios-usb-stack/common.ps1",
    "resources/app/native/ios-usb-stack/remove-legacy-stack.ps1",
    "resources/app/native/ios-usb-stack/start-netmuxd.ps1",
    "resources/app/native/ios-usb-stack/check-driver.ps1",
    "resources/app/native/ios-usb-stack/setup.ps1",
    "resources/app/native/ios-usb-stack/usb.nsh",
)


def fail(message: str) -> None:
    print(f"错误: {message}", file=sys.stderr)
    raise SystemExit(1)


def _inside(staging: Path, target: Path) -> None:
    resolved = target.resolve(strict=False)
    if not resolved.is_relative_to(staging):
        fail(f"目标越出 staging 目录，拒绝删除：{target}")


def _remove(staging: Path, target: Path, stats: dict[str, int]) -> None:
    if not target.exists() and not target.is_symlink():
        return
    _inside(staging, target)
    if target.is_symlink() or target.is_file():
        stats["files"] += 1
        stats["bytes"] += target.stat().st_size if target.is_file() else 0
        target.unlink()
        return
    for item in target.rglob("*"):
        if item.is_file() or item.is_symlink():
            stats["files"] += 1
            if item.is_file():
                stats["bytes"] += item.stat().st_size
    shutil.rmtree(target)


def _preflight(staging: Path) -> None:
    if not staging.is_dir():
        fail(f"staging 目录不存在：{staging}")
    for rel in REQUIRED_KEPT_FILES:
        target = staging / rel
        if not target.is_file() or target.stat().st_size == 0:
            fail(f"staging 缺少必须保留的文件或文件为空：{rel}")
    locales = staging / "locales"
    if not locales.is_dir():
        fail(f"staging 缺少 locales 目录：{locales}")
    for name in KEEP_LOCALES:
        if not (locales / name).is_file():
            fail(f"staging 缺少必须保留的 Electron 语言包：locales/{name}")
    runtime = staging / RUNTIME_REL
    if not (runtime / "Lib" / "site-packages").is_dir():
        fail(f"staging 缺少 Python site-packages：{runtime}")
    platform_tools = staging / "resources/app/platform-tools"
    if not platform_tools.is_dir():
        fail(f"staging 缺少 platform-tools：{platform_tools}")


def prune_staging(staging_dir: str | Path) -> dict[str, int]:
    staging = Path(staging_dir).resolve()
    _preflight(staging)
    stats = {"files": 0, "bytes": 0}

    # 只保留简体/繁体中文与英文 Chromium 语言包。
    locales = staging / "locales"
    for item in sorted(locales.iterdir()):
        if item.is_file() and item.suffix.lower() == ".pak" and item.name not in KEEP_LOCALES:
            _remove(staging, item, stats)

    # 桌面端只运行 Electron + sidecar；Tk 视频预览（cv2）与可选 Tk 拖放不可达，
    # FFmpeg 负责视频缩略图，numpy/pip 不被应用代码引用。
    site_packages = staging / RUNTIME_REL / "Lib" / "site-packages"
    for name in REMOVE_SITE_PACKAGE_DIRS:
        _remove(staging, site_packages / name, stats)
    for item in sorted(site_packages.iterdir()):
        if item.name.endswith(".dist-info") and item.name.startswith(
            REMOVE_SITE_PACKAGE_DISTINFO_PREFIXES
        ):
            _remove(staging, item, stats)

    runtime = staging / RUNTIME_REL
    runtime_lib = runtime / "Lib"
    for name in REMOVE_RUNTIME_LIB_ENTRIES:
        _remove(staging, runtime_lib / name, stats)
    for name in REMOVE_RUNTIME_TOP_ENTRIES:
        _remove(staging, runtime / name, stats)

    # platform-tools 只保留 adb 与 Windows USB API 运行库、许可证和版本说明。
    platform_tools = staging / "resources/app/platform-tools"
    for item in sorted(platform_tools.iterdir()):
        if item.name not in PLATFORM_TOOLS_KEEP:
            _remove(staging, item, stats)

    verify_staging(staging)
    print(
        "    staging 瘦身：删除 "
        f"{stats['files']} 个文件（{stats['bytes'] / (1024 * 1024):.1f} MiB）；"
        "保留 adbutils/Pillow/FFmpeg/HDC/Apple USB/CoreDevice/iPhone USB 栈"
    )
    return stats


def verify_staging(staging_dir: str | Path) -> None:
    staging = Path(staging_dir).resolve()
    _preflight(staging)
    locales = staging / "locales"
    extra_locales = sorted(
        item.name for item in locales.iterdir()
        if item.is_file() and item.suffix.lower() == ".pak" and item.name not in KEEP_LOCALES
    )
    if extra_locales:
        fail(f"locales 仍包含未保留的语言包：{extra_locales}")
    site_packages = staging / SITE_PACKAGES_REL
    for name in REMOVE_SITE_PACKAGE_DIRS:
        if (site_packages / name).exists():
            fail(f"runtime 仍包含桌面端不使用的组件：Lib/site-packages/{name}")
    for item in site_packages.iterdir():
        if item.name.endswith(".dist-info") and item.name.startswith(
            REMOVE_SITE_PACKAGE_DISTINFO_PREFIXES
        ):
            fail(f"runtime 仍包含已移除组件的元数据：Lib/site-packages/{item.name}")
    runtime = staging / RUNTIME_REL
    for name in REMOVE_RUNTIME_LIB_ENTRIES:
        if (runtime / "Lib" / name).exists():
            fail(f"runtime 仍包含已移除的标准库组件：Lib/{name}")
    for name in REMOVE_RUNTIME_TOP_ENTRIES:
        if (runtime / name).exists():
            fail(f"runtime 仍包含已移除的开发/脚本目录：{name}")
    platform_tools = staging / "resources/app/platform-tools"
    extra_tools = sorted(
        item.name for item in platform_tools.iterdir() if item.name not in PLATFORM_TOOLS_KEEP
    )
    if extra_tools:
        fail(f"platform-tools 仍包含未保留的文件：{extra_tools}")
    print("    staging 精简校验通过（必需运行环境与保留文件齐备）")


def main() -> int:
    parser = argparse.ArgumentParser(description="精简 Windows 桌面端 staging（仅处理 staging）")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("staging_dir")
    args = parser.parse_args()
    if args.verify_only:
        verify_staging(args.staging_dir)
    else:
        prune_staging(args.staging_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
