#!/usr/bin/env python3
"""Windows 原生打包的 staging 组装与自检逻辑。

由 desktop/scripts/package_windows_app.ps1 调用，把目录复制、SHA-256 校验、
图标生成、Python 缓存清理、PE 头校验与产物完整性断言统一放在 Python 中，
避免 Windows PowerShell 5.1 的深层路径复制和编码转义限制。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

EXPECTED_ELECTRON_SHA256 = (
    "ae53887a23bb640369c93dbd38c408a2af5c0deb86f2fa76c6c244cb444b7f47"
)
EXPECTED_ELECTRON_VERSION = "45.0.0"
EXPECTED_PYMOBILEDEVICE3 = "11.52.1"
ROOT_PROVIDERS = (
    "app.py",
    "adb_shell_v2.py",
    "afc_backend.py",
    "automation_backend.py",
    "memory_diagnostics.py",
    "wpd_backend.py",
)
APPLE_DRIVER_DOCS = (
    "driver-manifest.json",
    "使用说明.txt",
    "安装USB驱动.cmd",
    "检查USB驱动包.cmd",
    "install.ps1",
)
SKIP_ELECTRON_ROOT_ENTRIES = {
    ".phone-media-install",
    "Uninstall.exe",
    "installer.ico",
}
REQUIRED_STAGING_FILES = (
    "Phone Media.exe",
    "installer.ico",
    "resources/app.py",
    "resources/adb_shell_v2.py",
    "resources/afc_backend.py",
    "resources/automation_backend.py",
    "resources/memory_diagnostics.py",
    "resources/wpd_backend.py",
    "resources/bin/libimobiledevice-1.0.dll",
    "resources/bin/idevice_id.exe",
    "resources/bin/ideviceinfo.exe",
    "resources/bin/wpd/wpd-helper.exe",
    "resources/bin/wpd/wpd-bridge.exe",
    "resources/bin/wpd/Interop.PortableDeviceApiLib.dll",
    "resources/app/dist/index.html",
    "resources/app/dist-electron/electron/main.js",
    "resources/app/dist-electron/electron/preload.js",
    "resources/app/dist-electron/electron/mcp-server.js",
    "resources/app/dist-electron/electron/desktop-platform.js",
    "resources/app/dist-electron/electron/mcp-licenses.txt",
    "resources/app/python/sidecar.py",
    "resources/app/python/audio_transport.py",
    "resources/app/python/mirror.py",
    "resources/app/python/mirror_recorder.py",
    "resources/app/python/mirror_control.py",
    "resources/app/python/android_video.py",
    "resources/app/python/android_screenrecord_h264.py",
    "resources/app/python/android_control.py",
    "resources/app/python/android_clipboard_watch.py",
    "resources/app/python/android_mcp.py",
    "resources/app/python/h264_transport.py",
    "resources/app/python/coredevice_control.py",
    "resources/app/python/ios_coredevice_video.py",
    "resources/app/python/aac_eld_mkv.py",
    "resources/app/python/ios_video.py",
    "resources/app/python/ios_app_install.py",
    "resources/app/python/ios_install_runtime.py",
    "resources/app/python/h264_sps.py",
    "resources/app/coredevice_helper/bootstrap.py",
    "resources/app/coredevice_helper/worker.py",
    "resources/app/coredevice_helper/prepare.py",
    "resources/app/coredevice_helper/policy.py",
    "resources/app/coredevice_helper/runtime-profile.json",
    "resources/app/python/ios_quicktime.py",
    "resources/app/python/ios_quicktime_worker.py",
    "resources/app/python/ios_quicktime_protocol.py",
    "resources/app/python/ios_quicktime_runtime.py",
    "resources/app/examples/automation/pdd_goods_ocr_search.py",
    "resources/app/examples/automation/pdd_goods_ocr_search.config.json",
    "resources/app/examples/automation/pdd_multilang_history_visit.py",
    "resources/app/vendor/ios-quicktime/runtime.json",
    "resources/app/vendor/ios-quicktime/quicktime-NOTICE.txt",
    "resources/app/vendor/ios-quicktime/usb/core.py",
    "resources/app/vendor/ios-quicktime/usb/backend/libusb0.py",
    "resources/app/native/scrcpy-server.jar",
    "resources/app/native/android-media-helper.jar",
    "resources/app/native/scrcpy-LICENSE.txt",
    "resources/app/native/scrcpy-NOTICE.txt",
    "resources/app/native/pmd_ocr.ps1",
    "resources/app/package.json",
    "resources/app/icon.png",
    "resources/app/runtime.json",
    "resources/app/runtime/python.exe",
    "resources/app/runtime/Lib/site-packages/adbutils/__init__.py",
    "resources/app/runtime/Lib/site-packages/adbutils/sync.py",
    "resources/app/runtime/Lib/site-packages/requests/__init__.py",
    "resources/app/runtime/Lib/site-packages/deprecation.py",
    "resources/app/runtime/Lib/site-packages/retry/__init__.py",
    "resources/app/ffmpeg/bin/ffmpeg.exe",
    "resources/app/platform-tools/adb.exe",
    "resources/app/platform-tools/AdbWinApi.dll",
    "resources/app/platform-tools/AdbWinUsbApi.dll",
    "resources/app/platform-tools/NOTICE.txt",
    "resources/hdc/hdc.exe",
    "resources/apple-usb-driver/driver/appleusb.inf",
    "resources/apple-usb-driver/driver/AppleUSB.cat",
    "resources/apple-usb-driver/driver/AppleLowerFilter.sys",
    "resources/apple-usb-driver/driver/AppleKmdfFilter.sys",
    "resources/apple-usb-driver/driver/AppleUsbFilter.dll",
    "resources/apple-usb-driver/driver-manifest.json",
    "resources/apple-usb-driver/使用说明.txt",
    "resources/apple-usb-driver/install.ps1",
    "resources/apple-usb-driver/安装USB驱动.cmd",
    "resources/apple-usb-driver/检查USB驱动包.cmd",
)

IOS_USB_STACK_FILE_NAMES = (
    "wdi-simple.exe",
    "netmuxd.exe",
    "libusb0.dll",
    "libusbK.dll",
    "common.ps1",
    "remove-legacy-stack.ps1",
    "start-netmuxd.ps1",
    "check-driver.ps1",
    "setup.ps1",
    "usb.nsh",
    "install-ios-usb-stack.ps1",
    "uninstall-ios-usb-stack.ps1",
    "README.txt",
    "THIRD-PARTY-NOTICES.txt",
    "libwdi-COPYING.txt",
    "libwdi-COPYING.LESSER.txt",
    "netmuxd-LICENSE.txt",
)
REQUIRED_STAGING_FILES += tuple(
    "resources/app/native/ios-usb-stack/" + name for name in IOS_USB_STACK_FILE_NAMES
)


def fail(message: str) -> None:
    print(f"错误: {message}", file=sys.stderr)
    raise SystemExit(1)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def assert_pe(path: Path) -> None:
    if not path.is_file():
        fail(f"PE 文件不存在：{path}")
    with path.open("rb") as handle:
        if handle.read(2) != b"MZ":
            fail(f"不是有效 PE 文件（缺少 MZ 头）：{path}")
        handle.seek(0x3C)
        offset = int.from_bytes(handle.read(4), "little")
        handle.seek(offset)
        if handle.read(4) != b"PE\0\0":
            fail(f"不是有效 PE 文件（缺少 PE 头）：{path}")


def verify_apple_usb_driver(driver_dir: Path, manifest_path: Path) -> None:
    if not (driver_dir / "driver" / "appleusb.inf").is_file():
        fail(f"Apple USB 驱动目录缺少 driver/appleusb.inf：{driver_dir}")
    if not manifest_path.is_file():
        fail(f"缺少驱动清单：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        target = driver_dir / entry["file"]
        if not target.is_file():
            fail(f"驱动包缺少文件：{target}")
        if sha256_file(target) != entry["sha256"] or target.stat().st_size != entry["bytes"]:
            fail(f"驱动包文件校验失败：{target}")
    print(f"    Apple USB 驱动包校验通过（{len(manifest['files'])} 个文件）")


def check_stale_dist(desktop_dir: Path, dist_dir: Path, dist_electron_dir: Path) -> None:
    index_html = dist_dir / "index.html"
    main_js = dist_electron_dir / "electron" / "main.js"
    if not index_html.is_file():
        fail(f"渲染层产物缺少 index.html：{dist_dir}")
    if not main_js.is_file():
        fail(f"主进程产物缺少 electron/main.js：{dist_electron_dir}")
    index_mtime = index_html.stat().st_mtime
    main_mtime = main_js.stat().st_mtime
    src_dir = desktop_dir / "src"
    for path in src_dir.rglob("*"):
        if path.is_file() and path.stat().st_mtime > index_mtime:
            fail(
                f"-NoBuild 检测到源码比现有 dist 新（{path}）。"
                "请先执行 npm run build，或去掉 -NoBuild 重新构建后再打包。"
            )
    for sub in ("electron", "shared"):
        for path in (src_dir / sub).rglob("*"):
            if path.is_file() and path.stat().st_mtime > main_mtime:
                fail(
                    f"-NoBuild 检测到主进程源码比现有 dist-electron 新（{path}）。"
                    "请先执行 npm run build，或去掉 -NoBuild 重新构建后再打包。"
                )


def copy_tree_contents(src: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src, dst, dirs_exist_ok=True)


def run_python_script(script: Path, *args: str) -> None:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, str(script), *args],
        env=env,
        check=False,
    )
    if result.returncode != 0:
        fail(f"辅助脚本执行失败（rc={result.returncode}）：{script}")


AUTOMATION_EXAMPLE_FILES = (
    "pdd_goods_ocr_search.py",
    "pdd_goods_ocr_search.config.json",
    "pdd_multilang_history_visit.py",
)


def copy_automation_examples(repo_root: Path, app_dir: Path) -> None:
    """复制预设脚本目录到 resources/app/examples/automation，排除 Python 缓存并校验必需文件。"""
    src = repo_root / "examples" / "automation"
    for name in AUTOMATION_EXAMPLE_FILES:
        source_file = src / name
        if not source_file.is_file() or source_file.stat().st_size == 0:
            fail(f"examples/automation 缺少必需示例脚本或配置：{name}")
    shutil.copytree(
        src,
        app_dir / "examples" / "automation",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )


def clean_pycache(root: Path) -> None:
    for pycache in list(root.rglob("__pycache__")):
        if pycache.is_dir():
            shutil.rmtree(pycache, ignore_errors=True)
    for pattern in ("*.pyc", "*.pyo"):
        for compiled in list(root.rglob(pattern)):
            if compiled.is_file():
                compiled.unlink(missing_ok=True)


def stage_electron(staging_dir: Path, electron_zip: Path | None, electron_dir: Path | None) -> None:
    if electron_zip is not None:
        if not electron_zip.is_file():
            fail(f"Electron 压缩包不存在：{electron_zip}")
        actual = sha256_file(electron_zip)
        if actual != EXPECTED_ELECTRON_SHA256:
            fail(f"Electron 压缩包 SHA-256 不匹配：实际 {actual}")
        extract_dir = staging_dir.parent / "electron-extract"
        shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(electron_zip) as archive:
            archive.extractall(extract_dir)
        exe = next(extract_dir.rglob("electron.exe"), None)
        if exe is None:
            fail("Electron 压缩包中找不到 electron.exe")
        copy_tree_contents(exe.parent, staging_dir)
        shutil.rmtree(extract_dir, ignore_errors=True)
    elif electron_dir is not None:
        if not electron_dir.is_dir():
            fail(f"Electron 目录不存在：{electron_dir}")
        exe = electron_dir / "electron.exe"
        if not exe.is_file():
            fail(f"Electron 目录缺少 electron.exe：{electron_dir}")
        ver_file = electron_dir / "version"
        if ver_file.is_file():
            ver = ver_file.read_text(encoding="utf-8").strip()
            if ver != EXPECTED_ELECTRON_VERSION:
                fail(f"Electron 目录版本不匹配：期望 {EXPECTED_ELECTRON_VERSION}，实际 {ver}")
        staging_dir.mkdir(parents=True, exist_ok=True)
        for item in electron_dir.iterdir():
            if item.name in SKIP_ELECTRON_ROOT_ENTRIES:
                continue
            if item.name == "resources":
                res_dst = staging_dir / "resources"
                res_dst.mkdir(parents=True, exist_ok=True)
                default_asar = item / "default_app.asar"
                if default_asar.is_file():
                    shutil.copy2(default_asar, res_dst / "default_app.asar")
            elif item.is_dir():
                copy_tree_contents(item, staging_dir / item.name)
            else:
                shutil.copy2(item, staging_dir / item.name)
    else:
        fail("必须提供 --electron-zip 或 --electron-dir")

    electron_exe = staging_dir / "electron.exe"
    if not electron_exe.is_file():
        fail("复制 Electron 后缺少 electron.exe")
    electron_exe.replace(staging_dir / "Phone Media.exe")


def cmd_stage(args: argparse.Namespace) -> None:
    repo_root = Path(args.repo_root).resolve()
    desktop_dir = repo_root / "desktop"
    build_dir = Path(args.build_dir).resolve()
    staging_dir = build_dir / "staging"
    resources_dir = staging_dir / "resources"
    app_dir = resources_dir / "app"

    dist_dir = Path(args.dist_dir).resolve()
    dist_electron_dir = Path(args.dist_electron_dir).resolve()
    windows_runtime = Path(args.windows_runtime).resolve()
    wpd_helper_dir = Path(args.wpd_helper_dir).resolve()
    hdc_dir = Path(args.hdc_dir).resolve()
    apple_driver_dir = Path(args.apple_usb_driver_dir).resolve()
    ios_usb_stack_dir = Path(args.ios_usb_stack_dir).resolve()
    coredevice_dir = Path(args.coredevice_dir).resolve() if args.coredevice_dir else None
    toolchains_cache = Path(args.toolchains_dir).resolve() if args.toolchains_dir else None

    if args.check_stale:
        check_stale_dist(desktop_dir, dist_dir, dist_electron_dir)
    else:
        if not (dist_dir / "index.html").is_file():
            fail(f"渲染层产物缺少 index.html：{dist_dir}")
        if not (dist_electron_dir / "electron" / "main.js").is_file():
            fail(f"主进程产物缺少 electron/main.js：{dist_electron_dir}")

    for rel in (
        "runtime/python.exe",
        "bin/idevice_id.exe",
        "bin/ideviceinfo.exe",
        "bin/libimobiledevice-1.0.dll",
        "ffmpeg/bin/ffmpeg.exe",
        "platform-tools/adb.exe",
    ):
        if not (windows_runtime / rel).is_file():
            fail(f"Windows runtime 缺少必需文件：{windows_runtime / rel}")

    for rel in ("wpd-helper.exe", "wpd-bridge.exe", "Interop.PortableDeviceApiLib.dll"):
        fp = wpd_helper_dir / rel
        if not fp.is_file() or fp.stat().st_size == 0:
            fail(f"WPD 助手目录缺少必需文件或文件为空：{fp}")

    if not (hdc_dir / "hdc.exe").is_file():
        fail(f"HDC 目录缺少 hdc.exe：{hdc_dir}")

    verify_apple_usb_driver(
        apple_driver_dir,
        repo_root / "packaging" / "windows" / "apple-usb-driver" / "driver-manifest.json",
    )

    if not (repo_root / "assets" / "app-icon.png").is_file():
        fail("缺少 assets/app-icon.png")
    for provider in ROOT_PROVIDERS:
        if not (repo_root / provider).is_file():
            fail(f"仓库根缺少 Provider：{provider}")

    # 预热本地 toolchains 缓存（scrcpy-server / pyusb wheel / adbutils wheels），避免重复走公网下载。
    if toolchains_cache and toolchains_cache.is_dir():
        target_tc = desktop_dir / "artifacts" / "toolchains"
        target_tc.mkdir(parents=True, exist_ok=True)
        for item in toolchains_cache.iterdir():
            if item.is_file() and not (target_tc / item.name).is_file():
                shutil.copy2(item, target_tc / item.name)
            elif item.is_dir() and item.name == "adbutils-wheels":
                copy_tree_contents(item, target_tc / item.name)

    print("[2/6] 组装 Electron Windows x64 到 staging...")
    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)
    stage_electron(
        staging_dir,
        Path(args.electron_zip).resolve() if args.electron_zip else None,
        Path(args.electron_dir).resolve() if args.electron_dir else None,
    )

    print("[3/6] 生成 512px 图标与多尺寸 installer.ico...")
    icon_png = build_dir / "icon.png"
    installer_ico = build_dir / "installer.ico"
    run_python_script(
        desktop_dir / "scripts" / "windows" / "make_icon.py",
        str(repo_root / "assets" / "app-icon.png"),
        str(icon_png),
        str(installer_ico),
    )

    print("[4/6] 复制 app、runtime、Providers 并清理 Python 缓存...")
    copy_tree_contents(dist_dir, app_dir / "dist")
    copy_tree_contents(dist_electron_dir, app_dir / "dist-electron")
    copy_tree_contents(desktop_dir / "python", app_dir / "python")
    copy_tree_contents(desktop_dir / "coredevice_helper", app_dir / "coredevice_helper")
    shutil.copy2(desktop_dir / "package.json", app_dir / "package.json")
    copy_automation_examples(repo_root, app_dir)

    run_python_script(
        desktop_dir / "scripts" / "prepare_android_video.py",
        str(app_dir / "native"),
    )
    shutil.copy2(
        desktop_dir / "native" / "windows" / "pmd_ocr.ps1",
        app_dir / "native" / "pmd_ocr.ps1",
    )

    bundled_coredevice = False
    if coredevice_dir and (coredevice_dir / "manifest.json").is_file():
        cd_manifest = json.loads((coredevice_dir / "manifest.json").read_text(encoding="utf-8"))
        if (
            cd_manifest.get("platform") != "win32"
            or cd_manifest.get("pymobiledevice3") != EXPECTED_PYMOBILEDEVICE3
        ):
            fail(
                "Windows CoreDevice runtime manifest 不匹配"
                f"（需要 platform=win32 且 pymobiledevice3={EXPECTED_PYMOBILEDEVICE3}）"
            )
        for rel in (
            "site-packages/pytun_pmd3/wintun.py",
            "site-packages/pytun_pmd3/wintun/bin/amd64/wintun.dll",
        ):
            if not (coredevice_dir / rel).is_file():
                fail(
                    "Windows CoreDevice runtime 缺少 pytun-pmd3 Wintun 支持："
                    f"{coredevice_dir / rel}。请用 prepare_coredevice_runtime.py 重新生成。"
                )
        copy_tree_contents(coredevice_dir, app_dir / "native" / "coredevice-runtime")
        bundled_coredevice = True
        print(f"    已内置 Windows CoreDevice 运行时：{coredevice_dir}")
    elif args.allow_no_coredevice:
        print("    警告：按 -AllowNoCoreDevice 跳过 Windows CoreDevice 运行时")
    else:
        fail(
            f"缺少 Windows CoreDevice 运行时：{coredevice_dir}。"
            "请先准备 coredevice-runtime-win32，或显式传 -AllowNoCoreDevice。"
        )

    run_python_script(
        desktop_dir / "scripts" / "prepare_windows_ios_usb_stack.py",
        "stage",
        str(ios_usb_stack_dir),
        str(app_dir / "native" / "ios-usb-stack"),
    )
    print("    已内置 Windows iPhone USB 替代驱动栈（安装器选项 /EnableIosUsbStack）")

    shutil.copy2(icon_png, app_dir / "icon.png")
    shutil.copy2(installer_ico, staging_dir / "installer.ico")
    (app_dir / "runtime.json").write_text(
        '{"pythonPath":"runtime/python.exe","pathDirs":["runtime","ffmpeg/bin","platform-tools"]}\n',
        encoding="utf-8",
    )

    copy_tree_contents(windows_runtime / "runtime", app_dir / "runtime")
    adbutils_args = [str(app_dir / "runtime" / "Lib" / "site-packages")]
    if args.adbutils_wheels:
        adbutils_args.extend(["--wheels-source", str(Path(args.adbutils_wheels).resolve())])
    run_python_script(
        desktop_dir / "scripts" / "prepare_adbutils.py",
        *adbutils_args,
    )
    if bundled_coredevice:
        py_dlls = [
            p
            for p in (app_dir / "runtime").iterdir()
            if p.is_file() and re.fullmatch(r"python3\d+\.dll", p.name, re.I)
        ]
        if not py_dlls:
            fail("Windows runtime 缺少 python3*.dll，无法校验 CoreDevice 运行时的 Python 版本")
        match = re.fullmatch(r"python(3)(\d+)\.dll", py_dlls[0].name, re.I)
        assert match is not None
        runtime_ver = f"{match.group(1)}.{match.group(2)}"
        cd_manifest = json.loads(
            (app_dir / "native" / "coredevice-runtime" / "manifest.json").read_text(
                encoding="utf-8"
            )
        )
        manifest_ver = str(cd_manifest.get("python") or "")
        if manifest_ver != runtime_ver:
            fail(
                f"Windows CoreDevice runtime Python 版本不一致：manifest={manifest_ver} runtime={runtime_ver}"
            )

    copy_tree_contents(windows_runtime / "bin", resources_dir / "bin")
    copy_tree_contents(wpd_helper_dir, resources_dir / "bin" / "wpd")
    copy_tree_contents(windows_runtime / "platform-tools", app_dir / "platform-tools")
    (app_dir / "ffmpeg" / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        windows_runtime / "ffmpeg" / "bin" / "ffmpeg.exe",
        app_dir / "ffmpeg" / "bin" / "ffmpeg.exe",
    )
    for lic in (
        windows_runtime / "licenses" / "FFmpeg-LICENSE.txt",
        windows_runtime / "ffmpeg" / "FFmpeg-LICENSE.txt",
        windows_runtime / "ffmpeg" / "LICENSE",
        windows_runtime / "ffmpeg" / "COPYING",
    ):
        if lic.is_file():
            shutil.copy2(lic, app_dir / "ffmpeg" / lic.name)
            break

    for provider in ROOT_PROVIDERS:
        shutil.copy2(repo_root / provider, resources_dir / provider)

    run_python_script(
        desktop_dir / "scripts" / "prepare_ios_quicktime.py",
        str(app_dir / "vendor" / "ios-quicktime"),
    )

    hdc_dst = resources_dir / "hdc"
    hdc_dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(hdc_dir / "hdc.exe", hdc_dst / "hdc.exe")
    for extra in hdc_dir.iterdir():
        if not extra.is_file() or extra.name.lower() == "hdc.exe":
            continue
        if extra.suffix.lower() == ".dll" or extra.name.upper().startswith(("NOTICE", "LICENSE")):
            shutil.copy2(extra, hdc_dst / extra.name)
    print(f"    已内置 hdc.exe：{hdc_dst / 'hdc.exe'}")
    print(f"    hdc.exe sha256: {sha256_file(hdc_dst / 'hdc.exe')}")

    drv_dst = resources_dir / "apple-usb-driver"
    copy_tree_contents(apple_driver_dir / "driver", drv_dst / "driver")
    for doc in APPLE_DRIVER_DOCS:
        src_doc = repo_root / "packaging" / "windows" / "apple-usb-driver" / doc
        if not src_doc.is_file() or src_doc.stat().st_size == 0:
            fail(f"缺少驱动包说明/脚本：{src_doc}")
        shutil.copy2(src_doc, drv_dst / doc)
    drv_files = sorted(p for p in drv_dst.rglob("*") if p.is_file())
    print(f"    已内置 Apple USB 驱动包：{drv_dst}（共 {len(drv_files)} 个文件）")

    clean_pycache(staging_dir)
    run_python_script(
        desktop_dir / "scripts" / "windows" / "prune_windows_desktop_staging.py",
        str(staging_dir),
    )


def cmd_verify(args: argparse.Namespace) -> None:
    repo_root = Path(args.repo_root).resolve()
    desktop_dir = repo_root / "desktop"
    staging_dir = Path(args.staging_dir).resolve()
    resources_dir = staging_dir / "resources"
    app_dir = resources_dir / "app"
    installer_path = Path(args.installer_path).resolve()

    print("[6/6] 最小自检...")
    for rel in REQUIRED_STAGING_FILES:
        target = staging_dir / rel
        if not target.is_file() or target.stat().st_size == 0:
            fail(f"staging 缺少必需文件或文件为空：{rel}")

    run_python_script(
        desktop_dir / "scripts" / "windows" / "prune_windows_desktop_staging.py",
        "--verify-only",
        str(staging_dir),
    )

    examples_dir = app_dir / "examples" / "automation"
    leftover = [
        path
        for path in examples_dir.rglob("*")
        if path.name == "__pycache__" or path.suffix.lower() in {".pyc", ".pyo"}
    ] if examples_dir.is_dir() else []
    if leftover:
        fail(f"staging 的 examples/automation 残留 Python 缓存：{leftover[0]}")

    if not args.allow_no_coredevice:
        for rel in (
            "resources/app/native/coredevice-runtime/manifest.json",
            "resources/app/native/coredevice-runtime/SOURCE-NOTICE.txt",
        ):
            target = staging_dir / rel
            if not target.is_file() or target.stat().st_size == 0:
                fail(f"staging 缺少 CoreDevice 必需文件：{rel}")
        init_py = (
            staging_dir
            / "resources/app/native/coredevice-runtime/site-packages/pymobiledevice3/__init__.py"
        )
        if not init_py.is_file():
            fail(f"staging 缺少 CoreDevice 必需文件：{init_py}")
        for rel in (
            "site-packages/pytun_pmd3/wintun.py",
            "site-packages/pytun_pmd3/wintun/bin/amd64/wintun.dll",
        ):
            wintun_file = staging_dir / "resources/app/native/coredevice-runtime" / rel
            if not wintun_file.is_file():
                fail(f"staging 缺少 CoreDevice 的 pytun-pmd3 Wintun 文件：{rel}")

    if not (app_dir / "dist" / "assets").is_dir():
        fail("staging 缺少渲染层 assets 目录")
    for forbidden in ("electron.exe", ".phone-media-install", "Uninstall.exe"):
        if (staging_dir / forbidden).exists():
            fail(f"staging 包含不应存在的文件：{forbidden}")

    assert_pe(staging_dir / "Phone Media.exe")
    assert_pe(resources_dir / "hdc" / "hdc.exe")
    assert_pe(app_dir / "native" / "ios-usb-stack" / "wdi-simple.exe")
    assert_pe(app_dir / "native" / "ios-usb-stack" / "netmuxd.exe")
    assert_pe(app_dir / "native" / "ios-usb-stack" / "libusb0.dll")
    assert_pe(app_dir / "native" / "ios-usb-stack" / "libusbK.dll")
    assert_pe(installer_path)
    run_python_script(
        desktop_dir / "scripts" / "prepare_windows_ios_usb_stack.py",
        "verify",
        str(app_dir / "native" / "ios-usb-stack"),
    )

    for bad in staging_dir.rglob("*"):
        if bad.name == "__pycache__" or bad.suffix.lower() in (".pyc", ".pyo"):
            fail(f"staging 仍包含 Python 缓存：{bad}")
    print("    Python 缓存检查：0 个（staging 全量）")

    for item in (app_dir / "ffmpeg").rglob("*"):
        if not item.is_file():
            continue
        upper = item.name.upper()
        if item.name.lower() != "ffmpeg.exe" and "LICENSE" not in upper and "COPYING" not in upper:
            fail(f"ffmpeg 目录含多余文件：{item}")

    expected_runtime_json = {
        "pythonPath": "runtime/python.exe",
        "pathDirs": ["runtime", "ffmpeg/bin", "platform-tools"],
    }
    actual_runtime_json = json.loads((app_dir / "runtime.json").read_text(encoding="utf-8"))
    if actual_runtime_json != expected_runtime_json:
        fail(f"runtime.json 内容不匹配：{actual_runtime_json!r}")
    for rel in actual_runtime_json["pathDirs"]:
        p = Path(rel)
        if p.is_absolute() or ".." in p.parts or not (app_dir / p).is_dir():
            fail(f"runtime.json pathDirs 校验失败：{rel!r}")

    run_python_script(
        desktop_dir / "scripts" / "prepare_adbutils.py",
        str(app_dir / "runtime" / "Lib" / "site-packages"),
        "--verify-only",
    )
    if sys.platform == "win32":
        check_adbutils = subprocess.run(
            [
                str(app_dir / "runtime" / "python.exe"),
                "-B",
                "-c",
                "import adbutils; assert adbutils.__version__ == '2.12.0', adbutils.__version__",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if check_adbutils.returncode != 0:
            fail(
                "Windows 内嵌 Python 导入 adbutils 2.12.0 失败："
                f"{(check_adbutils.stderr or check_adbutils.stdout).strip()}"
            )
        print("    内嵌 Python 导入检查：adbutils 2.12.0 OK")

    sys.path.insert(0, str(desktop_dir / "python"))
    from ios_quicktime_runtime import verify_runtime  # noqa: PLC0415

    verify_runtime(app_dir / "vendor" / "ios-quicktime")

    from PIL import Image  # noqa: PLC0415

    with Image.open(app_dir / "icon.png") as image:
        if image.size != (512, 512):
            fail(f"icon.png 尺寸不是 512x512：{image.size!r}")
    expected_sizes = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}
    with Image.open(staging_dir / "installer.ico") as icon:
        sizes = set(icon.info.get("sizes", set()))
        ico_obj = getattr(icon, "ico", None)
        if ico_obj is not None:
            try:
                sizes.update(ico_obj.sizes())
            except Exception:
                pass
        normalized = {s if isinstance(s, tuple) else (s, s) for s in sizes}
        missing = expected_sizes - normalized
        if missing:
            fail(f"installer.ico 缺少尺寸：{sorted(missing)!r}")

    installer_bytes = installer_path.stat().st_size
    if installer_bytes < 100_000_000:
        fail(f"安装器大小异常（小于 100 MB）：{installer_bytes} 字节")
    digest = sha256_file(installer_path)
    sha_file = installer_path.with_name(installer_path.name + ".sha256")
    sha_file.write_text(f"{digest}  {installer_path.name}\n", encoding="utf-8")

    total_staging_bytes = sum(p.stat().st_size for p in staging_dir.rglob("*") if p.is_file())
    print("")
    print("构建完成")
    print(f"  安装器: {installer_path}")
    print(f"  大小: {installer_bytes} 字节")
    print(f"  SHA-256: {digest}")
    print(f"  SHA-256 文件: {sha_file}")
    print(f"  staging: {total_staging_bytes / (1024 * 1024):.1f} MiB")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    p_stage = sub.add_parser("stage")
    p_stage.add_argument("--repo-root", required=True)
    p_stage.add_argument("--build-dir", required=True)
    p_stage.add_argument("--dist-dir", required=True)
    p_stage.add_argument("--dist-electron-dir", required=True)
    p_stage.add_argument("--electron-zip", default="")
    p_stage.add_argument("--electron-dir", default="")
    p_stage.add_argument("--windows-runtime", required=True)
    p_stage.add_argument("--wpd-helper-dir", required=True)
    p_stage.add_argument("--hdc-dir", required=True)
    p_stage.add_argument("--coredevice-dir", default="")
    p_stage.add_argument("--apple-usb-driver-dir", required=True)
    p_stage.add_argument("--ios-usb-stack-dir", required=True)
    p_stage.add_argument("--toolchains-dir", default="")
    p_stage.add_argument("--adbutils-wheels", default="")
    p_stage.add_argument("--check-stale", action="store_true")
    p_stage.add_argument("--allow-no-coredevice", action="store_true")

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--repo-root", required=True)
    p_verify.add_argument("--staging-dir", required=True)
    p_verify.add_argument("--installer-path", required=True)
    p_verify.add_argument("--allow-no-coredevice", action="store_true")

    parsed = parser.parse_args()
    if parsed.command == "stage":
        cmd_stage(parsed)
    else:
        cmd_verify(parsed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
