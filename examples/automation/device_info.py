#!/usr/bin/env python3
"""打印自动化脚本当前目标设备的真实信息。

由桌面应用的“自动化脚本”窗口运行时，应用会注入 PHONE_DEVICE_PLATFORM、
PHONE_DEVICE_ID、PHONE_DEVICE_NAME 以及平台专属变量；也可以在终端手动设置
这些变量后运行本脚本。

本示例只使用 Python 标准库，调用真实的 adb / libimobiledevice 命令读取设备
信息，不读取模拟数据，也不编造设备型号或系统版本。

退出码：
    0  成功读取并打印设备信息
    1  找不到工具、设备未连接/未授权、真实命令执行失败
    2  PHONE_DEVICE_* 环境变量缺失或平台值不受支持
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

TIMEOUT_SECONDS = 20


class CommandError(RuntimeError):
    """真实设备命令无法完成时抛出。"""


def _platform_executable(name: str) -> str:
    return f"{name}.exe" if platform.system() == "Windows" else name


def _first_existing(candidates: list[Path]) -> str | None:
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _script_project_root() -> Path | None:
    """脚本位于项目/便携包内时返回其根目录；层级不足时返回 None。"""
    parents = Path(__file__).resolve().parents
    return parents[2] if len(parents) > 2 else None


def _find_tool(name: str, subdirectories: tuple[str, ...] = ("bin",)) -> str | None:
    """按应用相同的顺序查找外部工具。

    先找运行本脚本的 Python 解释器所在便携目录（Windows 便携包为
    runtime/python.exe，工具在包根目录的 bin/ 或 platform-tools/ 下），
    再找 PATH 和系统常见目录。这样从应用内运行和终端手动运行都能找到工具。
    """
    executable = _platform_executable(name)
    candidates: list[Path] = []
    python = Path(sys.executable).resolve()
    for parent in (python.parent, python.parent.parent):
        for subdirectory in subdirectories:
            candidates.append(parent / subdirectory / executable)
    # 脚本位于应用目录内时，也能找到项目/包根目录下的工具目录。
    project_root = _script_project_root()
    if project_root is not None:
        for subdirectory in subdirectories:
            candidates.append(project_root / subdirectory / executable)
    for discovered in (shutil.which(executable), shutil.which(name)):
        if discovered:
            candidates.append(Path(discovered))
    if platform.system() == "Darwin":
        candidates.extend([Path("/opt/homebrew/bin") / executable, Path("/usr/local/bin") / executable])
    elif platform.system() == "Linux":
        candidates.extend([Path("/usr/local/bin") / executable, Path("/usr/bin") / executable])
    return _first_existing(candidates)


def find_adb() -> str | None:
    """查找 adb，支持应用约定的 PHONE_MEDIA_ADB 环境变量。"""
    configured = os.environ.get("PHONE_MEDIA_ADB")
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate)
    executable = _platform_executable("adb")
    candidates: list[Path] = []
    python = Path(sys.executable).resolve()
    for parent in (python.parent, python.parent.parent):
        candidates.append(parent / "platform-tools" / executable)
    project_root = _script_project_root()
    if project_root is not None:
        candidates.append(project_root / "platform-tools" / executable)
    discovered = shutil.which(executable)
    if discovered:
        candidates.append(Path(discovered))
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = os.environ.get(variable)
        if value:
            candidates.append(Path(value) / "platform-tools" / executable)
    if platform.system() == "Darwin":
        candidates.append(Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / executable)
        candidates.append(Path("/opt/homebrew/bin") / executable)
    elif platform.system() == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / executable)
    else:
        candidates.append(Path.home() / "Android" / "Sdk" / "platform-tools" / executable)
    return _first_existing(candidates)


def run_command(command: list[str]) -> str:
    """执行真实命令并返回标准输出；失败时抛出带真实错误输出的异常。"""
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CommandError(f"找不到可执行文件：{command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CommandError(f"命令超时（{TIMEOUT_SECONDS} 秒）：{command[0]}") from exc
    except OSError as exc:
        raise CommandError(f"无法启动命令 {command[0]}：{exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip() or (result.stdout or "").strip() or "无输出"
        raise CommandError(f"命令失败（退出码 {result.returncode}）：{detail}")
    return (result.stdout or "").strip()


def run_command_optional(command: list[str]) -> str:
    """读取单个属性失败时不中止，返回真实错误说明供显示。"""
    try:
        return run_command(command)
    except CommandError as exc:
        return f"（读取失败：{exc}）"


def print_field(label: str, value: str) -> None:
    print(f"{label}: {value}")


def report_android(device_name: str, serial: str) -> None:
    adb = find_adb()
    if adb is None:
        raise CommandError(
            "未找到 adb。请安装 Android Platform Tools，或设置 PHONE_MEDIA_ADB 指向 adb 可执行文件。"
        )
    listing = run_command([adb, "devices", "-l"])
    matched = None
    for line in listing.splitlines():
        if line.startswith(serial + " ") or line.startswith(serial + "\t"):
            matched = line.strip()
            break
    if matched is None:
        raise CommandError(
            f"adb devices -l 中没有目标设备（序列号 {serial}）。"
            "请确认手机已连接、已解锁并在手机上允许 USB 调试。"
        )
    state = run_command([adb, "-s", serial, "get-state"])
    print("-- 真实 adb 查询 --")
    print_field("ADB 可执行文件", adb)
    print_field("ADB 连接状态行", matched)
    print_field("get-state", state)
    properties = (
        ("型号", "ro.product.model"),
        ("厂商", "ro.product.manufacturer"),
        ("品牌", "ro.product.brand"),
        ("Android 版本", "ro.build.version.release"),
        ("SDK 版本", "ro.build.version.sdk"),
    )
    for label, prop in properties:
        value = run_command_optional([adb, "-s", serial, "shell", "getprop", prop])
        print_field(label, value or "（空）")


def report_ios(udid: str) -> None:
    idevice_id = _find_tool("idevice_id")
    ideviceinfo = _find_tool("ideviceinfo")
    missing = [name for name, path in (("idevice_id", idevice_id), ("ideviceinfo", ideviceinfo)) if path is None]
    if missing:
        raise CommandError(
            f"未找到 libimobiledevice 工具（{'、'.join(missing)}）。"
            "请安装 libimobiledevice，或把工具所在目录加入 PATH。"
        )
    listing = run_command([idevice_id, "-l"])
    devices = [line.strip() for line in listing.splitlines() if line.strip()]
    print("-- 真实 libimobiledevice 查询 --")
    print_field("idevice_id 可执行文件", idevice_id)
    print_field("ideviceinfo 可执行文件", ideviceinfo)
    print_field("idevice_id -l 检测到的设备数", str(len(devices)))
    if udid not in devices:
        raise CommandError(
            "目标 UDID 不在 idevice_id -l 的结果中：iPhone 可能未连接、未解锁，"
            "或尚未在手机上点“信任此电脑”。"
        )
    properties = (
        ("设备名称", "DeviceName"),
        ("机型标识", "ProductType"),
        ("iOS 版本", "ProductVersion"),
        ("系统构建号", "BuildVersion"),
    )
    for label, key in properties:
        value = run_command_optional([ideviceinfo, "-u", udid, "-k", key])
        print_field(label, value or "（空）")


def report_environment(platform_value: str, device_id: str, device_name: str) -> None:
    print("== 自动化脚本目标设备 ==")
    print_field("平台（PHONE_DEVICE_PLATFORM）", platform_value)
    print_field("设备 ID（PHONE_DEVICE_ID）", device_id)
    print_field("设备名（PHONE_DEVICE_NAME）", device_name)


def main() -> int:
    platform_value = (os.environ.get("PHONE_DEVICE_PLATFORM") or "").strip().lower()
    device_id = (os.environ.get("PHONE_DEVICE_ID") or "").strip()
    device_name = (os.environ.get("PHONE_DEVICE_NAME") or "").strip() or "（未提供）"
    try:
        if platform_value not in {"android", "ios"}:
            raise ValueError(
                "PHONE_DEVICE_PLATFORM 未设置或不是 android/ios。"
                "请通过应用的“自动化脚本”窗口运行，或在终端手动设置该变量。"
            )
        if not device_id:
            raise ValueError(
                "PHONE_DEVICE_ID 未设置。"
                "请通过应用的“自动化脚本”窗口运行，或在终端手动设置该变量。"
            )
        report_environment(platform_value, device_id, device_name)
        if platform_value == "android":
            serial = (
                os.environ.get("PHONE_DEVICE_SERIAL")
                or os.environ.get("ANDROID_SERIAL")
                or device_id
            ).strip()
            print_field("序列号（PHONE_DEVICE_SERIAL / ANDROID_SERIAL）", serial)
            report_android(device_name, serial)
        else:
            udid = (
                os.environ.get("PHONE_DEVICE_UDID")
                or os.environ.get("UDID")
                or device_id
            ).strip()
            print_field("UDID（PHONE_DEVICE_UDID / UDID）", udid)
            report_ios(udid)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except CommandError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print("完成：以上信息均来自真实命令输出。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
