"""便携包只读检查；只报告设备数量/状态，不输出设备 ID 或媒体名。"""
from __future__ import annotations

import argparse
import ctypes
import importlib
import os
from pathlib import Path
import subprocess
import sys


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent)
    root = parser.parse_args().root.resolve()
    sys.path.insert(0, str(root))
    failures = 0
    print(f"Python {sys.version.split()[0]} / {ctypes.sizeof(ctypes.c_void_p) * 8} 位")
    for name in ("tkinter", "PIL", "pi_heif", "cv2", "tkinterdnd2"):
        try:
            module = importlib.import_module(name)
            if name == "pi_heif":
                module.register_heif_opener(thumbnails=False)
            print(f"[正常] {name}")
        except Exception as exc:
            failures += 1
            print(f"[失败] {name}：{type(exc).__name__}，请重新解压完整包。")
    try:
        from afc_backend import AfcClient

        library_path = AfcClient.find_library()
        with os.add_dll_directory(str(Path(library_path).parent)):
            ctypes.CDLL(library_path)
        print("[正常] libimobiledevice DLL 及其依赖可加载")
    except Exception as exc:
        failures += 1
        print(f"[失败] iPhone 读取库：{type(exc).__name__}，请重新解压完整包。")

    commands = (
        ("ADB", root / "platform-tools" / "adb.exe", ["devices", "-l"]),
        ("iPhone USB", root / "bin" / "idevice_id.exe", ["-l"]),
        ("FFmpeg", root / "ffmpeg" / "bin" / "ffmpeg.exe", ["-version"]),
        ("ffplay", root / "ffmpeg" / "bin" / "ffplay.exe", ["-version"]),
    )
    for label, executable, arguments in commands:
        try:
            result = subprocess.run(
                [str(executable), *arguments], capture_output=True, timeout=20,
                encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode:
                failures += 1
                print(f"[失败] {label} 退出码 {result.returncode}")
            elif label == "ADB":
                states = [line.split()[1] for line in result.stdout.splitlines()
                          if line.strip() and not line.startswith(("List of", "*")) and len(line.split()) > 1]
                print(f"[正常] ADB：已授权 {states.count('device')} 台，待授权 {states.count('unauthorized')} 台，离线 {states.count('offline')} 台")
            elif label == "iPhone USB":
                count = sum(bool(line.strip()) for line in result.stdout.splitlines())
                print(f"[正常] iPhone 工具可运行，USB 可见设备 {count} 台（仍需信任与 AFC 读取验证）")
            else:
                print(f"[正常] {label}")
        except (OSError, subprocess.SubprocessError) as exc:
            failures += 1
            print(f"[失败] {label}：{type(exc).__name__}")
    try:
        result = subprocess.run(
            [str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
             "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "launch_windows.ps1"),
             "-SmokeTest", "-NoErrorDialog", "-Diagnostic"],
            capture_output=True, timeout=30, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode or "PYTHON_EXIT code=0" not in result.stdout:
            failures += 1
            print("[失败] 界面启动检查，请运行“诊断启动.cmd”查看错误。")
        else:
            print("[正常] Tk 界面、拖放组件及滚动/焦点检查")
    except (OSError, subprocess.SubprocessError) as exc:
        failures += 1
        print(f"[失败] 界面启动：{type(exc).__name__}")
    print("HDC 需另装 HarmonyOS SDK / DevEco Studio，或设置 PHONE_MEDIA_HDC。")
    print("没有连接设备时计数为 0 是正常的；本检查不会读取或上传媒体。")
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
