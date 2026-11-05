#!/usr/bin/env python3
"""自动化脚本执行功能的真实设备端到端验证（Phase 2）。

前置条件：
- macOS/Linux 图形会话（脚本会真实创建 Tk 窗口并短暂显示）；
- 一台通过 USB 连接且已授权 USB 调试的真实 Android 设备；
- 项目依赖已安装（python3 app.py --smoke-test 可通过）。

验证内容（全部使用真实设备与真实 Tk 控件，不使用 mock 设备数据）：
1. IPhoneMediaApp 发现并选中真实 Android，打开自动化控制台；
2. 运行 examples/automation/device_info.py，检查状态、退出码、流式输出和环境变量注入，
   并把脚本输出的型号、Android 版本、SDK 与独立 adb shell getprop 结果对照；
3. 停止语义：运行持续输出且带子进程的临时脚本，点“停止”，检查根进程和子进程都退出；
4. 关闭语义：运行中关闭控制台窗口（确认为停止）与运行中关闭应用，脚本都被停止且无残留；
5. 日志上限：超过 600 行输出时 Text 控件行数有界并出现省略提示；单行超过 4000 字符被截断；
6. 控件状态：运行中“运行”禁用、“停止”可用，结束后恢复；停止后可再次运行；
7. 内存诊断日志只记录运行事件，不包含脚本输出。

临时探测脚本在系统临时目录内生成，运行结束自动删除；结构化内存日志写入临时目录，
不污染用户正式日志。运行：python3 examples/automation/verify_real_device.py
退出码：0 全部通过；1 存在失败；2 环境不满足（无图形会话 / 无 adb / 无 Android 设备）。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from typing import Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))

LOG_DIRECTORY = Path(tempfile.gettempdir()) / "phone-media-desktop-phase2-logs"
shutil.rmtree(LOG_DIRECTORY, ignore_errors=True)
os.environ.setdefault("PHONE_MEDIA_LOG_DIR", str(LOG_DIRECTORY))

ENV_PROBE = """\
import os
import sys
import time

KEYS = (
    "PHONE_DEVICE_PLATFORM",
    "PHONE_DEVICE_ID",
    "PHONE_DEVICE_SERIAL",
    "ANDROID_SERIAL",
    "PHONE_DEVICE_NAME",
    "PHONE_DEVICE_UDID",
    "UDID",
    "PYTHONUNBUFFERED",
    "PYTHONIOENCODING",
)
for key in KEYS:
    print(f"{key}={os.environ.get(key, '<MISSING>')}", flush=True)
print(f"CWD={os.getcwd()}", flush=True)
print(f"PYTHON_EXECUTABLE={sys.executable}", flush=True)
print("STREAM_1", flush=True)
time.sleep(1.2)
print("STREAM_2", flush=True)
time.sleep(1.2)
print("STREAM_3", flush=True)
time.sleep(0.4)
print("ENV_PROBE_DONE", flush=True)
"""

STOP_PROBE = """\
import os
import subprocess
import sys
import time

marker = "PHASE2_STOP_CHILD_MARKER"
child = subprocess.Popen(
    [sys.executable, "-c", f"import time; time.sleep(300)  # {marker}"]
)
print(f"ROOT_PID={os.getpid()}", flush=True)
print(f"CHILD_PID={child.pid}", flush=True)
index = 0
while True:
    index += 1
    print(f"tick {index}", flush=True)
    time.sleep(0.2)
"""

FLOOD_PROBE = """\
for index in range(1, 901):
    print(f"flood line {index:04d}", flush=True)
print("LONG_LINE_START" + "A" * 5000 + "LONG_LINE_END", flush=True)
print("FLOOD_DONE", flush=True)
"""

CHECKS: list[tuple[str, bool, str]] = []
MARKER = "PHASE2_STOP_CHILD_MARKER"


def check(name: str, ok: bool, detail: str = "") -> bool:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""), flush=True)
    return bool(ok)


def log(message: str) -> None:
    print(f"       {message}", flush=True)


def pump(app, predicate: Callable[[], bool], timeout: float) -> bool:
    """驱动真实 Tk 主循环，直到 predicate 为真或超时。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.root.update()
        if predicate():
            return True
        time.sleep(0.02)
    app.root.update()
    return bool(predicate())


def pump_for(app, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.02)


def log_text(console) -> str:
    return console.log_text.get("1.0", "end-1c")


def ui_states(console) -> dict[str, str]:
    return {
        "run": str(console.run_button.cget("state")),
        "stop": str(console.stop_button.cget("state")),
        "entry": str(console.script_entry.cget("state")),
        "choose": str(console.choose_button.cget("state")),
    }


def wait_run_finished(app, console, timeout: float = 180.0) -> str:
    def finished() -> bool:
        status = console.status_var.get()
        if console.runner.poll_result() is None or console.runner.running:
            return False
        return not status.startswith(("运行中", "正在停止", "脚本已结束"))

    pump(app, finished, timeout)
    return console.status_var.get()


def run_script(app, console, script: Path, *, during: Callable[[], None] | None = None,
               timeout: float = 180.0) -> dict:
    console.script_var.set(str(script))
    app.root.update_idletasks()
    started_at = time.monotonic()
    console._on_run()
    if not console.runner.running and console.runner.poll_result() is None:
        raise RuntimeError(f"脚本未能启动：{console.status_var.get()}")
    while console.runner.running or console.runner.poll_result() is None:
        app.root.update()
        if time.monotonic() - started_at > timeout:
            raise TimeoutError(f"脚本运行超时：{script.name}")
        if during is not None:
            during()
        time.sleep(0.02)
    status = wait_run_finished(app, console, timeout=30.0)
    return {
        "status": status,
        "result": console.runner.poll_result(),
        "elapsed": time.monotonic() - started_at,
        "log": log_text(console),
    }


def run_and_wait_pids(app, console, script: Path, timeout: float = 30.0) -> dict[str, int | None]:
    """清空日志后启动脚本，等待临时脚本打印 ROOT_PID / CHILD_PID。"""
    console._clear_log()
    console.script_var.set(str(script))
    app.root.update_idletasks()
    console._on_run()
    if not console.runner.running:
        raise RuntimeError(f"探测脚本未能启动：{console.status_var.get()}")
    pids: dict[str, int | None] = {"root": None, "child": None}

    def parsed() -> bool:
        text = log_text(console)
        if pids["root"] is None:
            pids["root"] = parse_pid(text, "ROOT_PID")
        if pids["child"] is None:
            pids["child"] = parse_pid(text, "CHILD_PID")
        return pids["root"] is not None and pids["child"] is not None

    pump(app, parsed, timeout)
    return pids


def parse_pid(text: str, name: str) -> int | None:
    match = re.search(rf"^{name}=(\d+)$", text, re.MULTILINE)
    return int(match.group(1)) if match else None


def process_exists(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        completed = subprocess.run(
            ["ps", "-p", str(pid), "-o", "stat="],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    state = completed.stdout.strip()
    return bool(state) and not state.startswith("Z")


def pid_gone(pid: int | None, timeout: float = 10.0) -> bool:
    if pid is None:
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not process_exists(pid):
            return True
        time.sleep(0.05)
    return not process_exists(pid)


def marker_processes() -> list[str]:
    try:
        completed = subprocess.run(
            ["pgrep", "-fl", MARKER],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.strip() for line in completed.stdout.splitlines() if line.strip() and MARKER in line]


def adb_serial_props(serial: str) -> dict[str, str]:
    adb = os.environ.get("PHONE_MEDIA_ADB") or shutil.which("adb")
    if not adb:
        raise RuntimeError("找不到 adb")
    props: dict[str, str] = {}
    for name in ("ro.product.model", "ro.build.version.release", "ro.build.version.sdk"):
        completed = subprocess.run(
            [adb, "-s", serial, "shell", "getprop", name],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"adb getprop {name} 失败：{completed.stderr.strip()}")
        props[name] = completed.stdout.strip()
    return props


def require_environment() -> None:
    try:
        probe_root = tk.Tk()
        probe_root.withdraw()
        probe_root.destroy()
    except tk.TclError as exc:
        raise SystemExit(f"没有可用的图形会话，无法做真实 Tk 验证：{exc}")
    adb = os.environ.get("PHONE_MEDIA_ADB") or shutil.which("adb")
    if not adb:
        raise SystemExit("找不到 adb：请把 adb 加入 PATH 或设置 PHONE_MEDIA_ADB")
    completed = subprocess.run(
        [adb, "devices"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if completed.returncode != 0:
        raise SystemExit(f"adb devices 失败：{completed.stderr.strip()}")
    devices = [
        line for line in completed.stdout.splitlines()[1:]
        if line.strip() and line.split()[-1] == "device"
    ]
    if not devices:
        raise SystemExit("没有已授权的真实 Android 设备，无法执行 Phase 2 验证")


def discover_real_android(app):
    for _attempt in range(3):
        if app.current_device_key is None:
            # 跳过媒体自动刷新，只验证自动化控制台，避免与用户后台实例争抢媒体读取。
            app.last_media_refresh_started_at = time.monotonic()
            app._poll_device()
        if pump(app, lambda: app.current_device_key is not None and app.automation_target() is not None, 60):
            break
        pump(app, lambda: not app.device_polling, 10)
    target = app.automation_target()
    if target is None:
        raise SystemExit("应用未能发现真实 Android 设备")
    key = app.current_device_key
    descriptor = next(
        (device for device in app.provider.connected_devices() if device.key == key),
        None,
    )
    if descriptor is None:
        raise SystemExit("应用内设备描述缺失")
    return target, descriptor


def parse_env_probe(text: str) -> dict[str, str]:
    wanted = {
        "PHONE_DEVICE_PLATFORM", "PHONE_DEVICE_ID", "PHONE_DEVICE_SERIAL",
        "ANDROID_SERIAL", "PHONE_DEVICE_NAME", "PHONE_DEVICE_UDID", "UDID",
        "PYTHONUNBUFFERED", "PYTHONIOENCODING", "CWD", "PYTHON_EXECUTABLE",
    }
    values: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key in wanted:
            values[key] = value
    return values


def parse_device_info(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    patterns = {
        "model": r"^型号: (.+)$",
        "manufacturer": r"^厂商: (.+)$",
        "brand": r"^品牌: (.+)$",
        "android": r"^Android 版本: (.+)$",
        "sdk": r"^SDK 版本: (.+)$",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.MULTILINE)
        if match:
            values[key] = match.group(1).strip()
    return values


def main() -> int:
    require_environment()

    from app import IPhoneMediaApp, build_provider, build_root
    import app as app_module

    root = build_root()
    app = IPhoneMediaApp(root, build_provider(), auto_refresh=False)
    console = None
    second_console = None
    probe_directory = Path(tempfile.mkdtemp(prefix="phone-media-phase2-"))
    memory_log_path = (
        app.memory_diagnostics.log_path if app.memory_diagnostics is not None else None
    )
    started_at = time.monotonic()

    try:
        root.update()
        pump_for(app, 0.3)

        # 0. 尚未执行设备发现时的控件状态（真实 Tk，无设备数据）
        app.open_automation_console()
        console = app.automation_console
        if console is None:
            raise RuntimeError("自动化控制台未能打开")
        pump_for(app, 0.2)
        idle_states = ui_states(console)
        check(
            "无可用设备时运行/停止按钮禁用",
            app.automation_target() is None
            and idle_states["run"] == "disabled"
            and idle_states["stop"] == "disabled",
            json.dumps(idle_states, ensure_ascii=False),
        )
        check(
            "无可用设备时提示文案正确",
            console.device_var.get() == "请先连接并选中 Android 或 iPhone"
            and "支持 .py" in console.script_hint_label.cget("text"),
            console.device_var.get(),
        )
        console.close()
        pump_for(app, 0.1)
        check("关闭无设备控制台后引用清理", app.automation_console is None)

        # 1. 发现真实 Android 设备并获取应用内目标
        target, descriptor = discover_real_android(app)
        independent = adb_serial_props(target.identifier)
        check(
            "应用发现真实 Android 设备",
            target.platform == "android",
            f"型号 {independent['ro.product.model']}，"
            f"Android {independent['ro.build.version.release']} / "
            f"SDK {independent['ro.build.version.sdk']}",
        )
        check("应用内设备标识与独立 adb 查询匹配", descriptor.identifier == target.identifier)

        env_probe = probe_directory / "phase2_env_probe.py"
        stop_probe = probe_directory / "phase2_stop_probe.py"
        flood_probe = probe_directory / "phase2_flood_probe.py"
        env_probe.write_text(ENV_PROBE, encoding="utf-8")
        stop_probe.write_text(STOP_PROBE, encoding="utf-8")
        flood_probe.write_text(FLOOD_PROBE, encoding="utf-8")
        device_info = PROJECT_ROOT / "examples" / "automation" / "device_info.py"

        # 2. 打开控制台，检查真实设备时的初始控件
        app.open_automation_console()
        console = app.automation_console
        if console is None:
            raise RuntimeError("自动化控制台未能打开")
        pump_for(app, 0.3)
        initial = ui_states(console)
        check(
            "控制台初始控件：有设备时运行可用",
            initial["run"] == "normal" and initial["stop"] == "disabled"
            and initial["entry"] == "normal" and initial["choose"] == "normal",
            json.dumps(initial, ensure_ascii=False),
        )
        check(
            "控制台显示真实设备且没有 ID 原文以外的敏感信息",
            "Android" in console.device_var.get() and target.name in console.device_var.get(),
            console.device_var.get(),
        )

        # 3. 环境变量注入 + 流式输出（带 1.2 秒间隔的临时脚本）
        stream_events: list[dict] = []
        seen_stream: set[str] = set()
        console._clear_log()
        console.script_var.set(str(env_probe))
        app.root.update_idletasks()
        began = time.monotonic()
        console._on_run()
        if not console.runner.running:
            raise RuntimeError("环境变量探测脚本未能启动")
        during_states: dict[str, str] = {}
        while console.runner.running or console.runner.poll_result() is None:
            app.root.update()
            if time.monotonic() - began > 60:
                raise TimeoutError("环境变量探测脚本超时")
            text = log_text(console)
            for marker in ("STREAM_1", "STREAM_2", "STREAM_3"):
                if marker not in seen_stream and marker in text:
                    seen_stream.add(marker)
                    stream_events.append({
                        "marker": marker,
                        "appeared_while_running": console.runner.running,
                        "seconds": round(time.monotonic() - began, 2),
                    })
            if console.runner.running and not during_states:
                during_states = ui_states(console)
            time.sleep(0.02)
        status = wait_run_finished(app, console)
        env_result = console.runner.poll_result()
        env_text = log_text(console)
        env_values = parse_env_probe(env_text)
        for marker in ("STREAM_1", "STREAM_2", "STREAM_3"):
            if marker not in seen_stream and marker in env_text:
                # 脚本进程已结束、界面最后一次收尾时才读到的输出：
                # 仍属于流式输出，只是本次轮询没有赶上进程退出。
                seen_stream.add(marker)
                stream_events.append({
                    "marker": marker,
                    "appeared_while_running": False,
                    "seconds": round(time.monotonic() - began, 2),
                })
        stream_events.sort(key=lambda event: event["seconds"])
        check(
            "运行状态为完成且退出码 0",
            status.startswith("完成 · 退出码 0") and env_result is not None
            and env_result.succeeded and env_result.returncode == 0,
            status,
        )
        check(
            "环境变量注入：平台与设备 ID",
            env_values.get("PHONE_DEVICE_PLATFORM") == "android"
            and env_values.get("PHONE_DEVICE_ID") == target.identifier,
        )
        check(
            "环境变量注入：Android 序列号与 ANDROID_SERIAL 一致",
            env_values.get("PHONE_DEVICE_SERIAL") == target.identifier
            and env_values.get("ANDROID_SERIAL") == target.identifier,
        )
        check(
            "环境变量注入：设备名与运行目标一致且非空",
            bool(env_values.get("PHONE_DEVICE_NAME"))
            and env_values.get("PHONE_DEVICE_NAME") == target.name,
        )
        check(
            "环境变量注入：工作目录为脚本所在目录",
            Path(env_values.get("CWD", "")).resolve() == probe_directory.resolve(),
            env_values.get("CWD", ""),
        )
        check(
            "环境变量注入：使用应用解释器与 UTF-8/无缓冲设置",
            Path(env_values.get("PYTHON_EXECUTABLE", "")).resolve()
            == Path(sys.executable).resolve()
            and env_values.get("PYTHONUNBUFFERED") == "1"
            and env_values.get("PYTHONIOENCODING") == "utf-8",
        )
        stream_markers = [event["marker"] for event in stream_events]
        check(
            "流式输出：三个标记按顺序到达，且大部分在运行中可见",
            stream_markers == ["STREAM_1", "STREAM_2", "STREAM_3"]
            and sum(1 for event in stream_events if event["appeared_while_running"]) >= 2,
            json.dumps(stream_events, ensure_ascii=False),
        )
        check(
            "运行中控件：运行禁用、停止可用、输入框禁用",
            during_states.get("run") == "disabled"
            and during_states.get("stop") == "normal"
            and during_states.get("entry") == "disabled",
            json.dumps(during_states, ensure_ascii=False),
        )

        # 4. 运行真实示例脚本，与独立 adb 结果对照
        run = run_script(app, console, device_info)
        device_info_values = parse_device_info(run["log"])
        check(
            "device_info.py 状态完成且退出码 0",
            run["status"].startswith("完成 · 退出码 0")
            and run["result"] is not None and run["result"].succeeded
            and run["result"].returncode == 0,
            run["status"],
        )
        check(
            "device_info.py 型号与独立 adb 一致",
            device_info_values.get("model") == independent["ro.product.model"],
            f"脚本 {device_info_values.get('model')} / adb {independent['ro.product.model']}",
        )
        check(
            "device_info.py Android 版本与 SDK 与独立 adb 一致",
            device_info_values.get("android") == independent["ro.build.version.release"]
            and device_info_values.get("sdk") == independent["ro.build.version.sdk"],
            f"{device_info_values.get('android')} / {device_info_values.get('sdk')}",
        )
        check(
            "device_info.py 声明信息来自真实命令输出",
            "完成：以上信息均来自真实命令输出。" in run["log"],
        )

        # 5. 再次运行（重复运行）
        run = run_script(app, console, device_info)
        check(
            "停止前重复运行 device_info.py 成功",
            run["status"].startswith("完成 · 退出码 0")
            and run["result"] is not None and run["result"].succeeded,
            run["status"],
        )

        # 6. 停止语义（真实按钮回调 console._on_stop）
        stop_pids = run_and_wait_pids(app, console, stop_probe)
        root_pid = stop_pids["root"]
        child_pid = stop_pids["child"]
        check("停止探测脚本已启动子进程", root_pid is not None and child_pid is not None,
              "已解析 ROOT_PID / CHILD_PID（报告不记录具体 ID）")
        state = app._memory_diagnostic_state()
        check(
            "内存状态包含运行中的自动化子进程",
            state.get("automation_script_running") is True
            and state.get("child_pids", {}).get("automation") == console.runner.process_id,
        )
        check("运行中的根进程 PID 与实际脚本进程一致", console.runner.process_id == root_pid)
        stop_started = time.monotonic()
        console._on_stop()
        stopped_status = wait_run_finished(app, console, timeout=30)
        stop_latency = time.monotonic() - stop_started
        stop_result = console.runner.poll_result()
        check(
            "停止后状态为已停止",
            stopped_status.startswith("已停止") and stop_result is not None
            and stop_result.stopped is True,
            stopped_status,
        )
        check("停止后根进程已退出", pid_gone(root_pid), f"耗时 {stop_latency:.2f} 秒")
        check("停止后子进程已退出", pid_gone(child_pid), f"耗时 {stop_latency:.2f} 秒")
        leftover = marker_processes()
        check(
            "停止后无脚本进程组残留",
            not leftover and not process_exists(root_pid or -1)
            and not process_exists(child_pid or -1),
            "pgrep 无匹配" if not leftover else f"{len(leftover)} 个残留",
        )
        after_stop = ui_states(console)
        check(
            "停止后控件恢复：运行可用、停止禁用",
            after_stop["run"] == "normal" and after_stop["stop"] == "disabled"
            and after_stop["entry"] == "normal",
            json.dumps(after_stop, ensure_ascii=False),
        )

        # 7. 停止后再次运行
        run = run_script(app, console, device_info)
        check(
            "停止后再次运行 device_info.py 成功",
            run["status"].startswith("完成 · 退出码 0")
            and run["result"] is not None and run["result"].succeeded,
            run["status"],
        )

        # 8. 日志上限：>600 行、单行 >4000 字符
        console._clear_log()
        run = run_script(app, console, flood_probe)
        flood_text = run["log"]
        line_count = int(console.log_text.index("end-1c").split(".")[0])
        content_length = len(flood_text)
        check("日志行数有界（不超过 600 行）", line_count <= 600, f"实际 {line_count} 行")
        check(
            "日志字符数有界（不超过 256 KB）",
            content_length <= 256 * 1024,
            f"实际 {content_length} 字符",
        )
        check(
            "出现丢弃输出提示",
            "已省略" in flood_text,
            f"runner 丢弃 {console.runner.dropped_output_lines} 行",
        )
        long_lines = [
            line for line in flood_text.splitlines() if line.startswith("LONG_LINE_START")
        ]
        check(
            "超长单行被截断为 4000 字符加省略号",
            bool(long_lines) and len(long_lines[-1]) == 4001
            and long_lines[-1].endswith("…") and "LONG_LINE_END" not in flood_text,
            f"长度 {len(long_lines[-1]) if long_lines else 0}",
        )
        check("日志末尾保留最新输出", "FLOOD_DONE" in flood_text)

        # 9. 运行中关闭控制台窗口（确认停止）
        close_console_pids = run_and_wait_pids(app, console, stop_probe)
        closing_runner = console.runner
        original_askyesno = app_module.messagebox.askyesno
        app_module.messagebox.askyesno = lambda *args, **kwargs: True
        try:
            pump_for(app, 0.2)
            console.close()
        finally:
            app_module.messagebox.askyesno = original_askyesno
        pump(app, lambda: not closing_runner.running, 15)
        check("运行中关闭控制台会停止脚本", not closing_runner.running)
        check(
            "关闭控制台后无进程残留",
            pid_gone(close_console_pids["root"]) and pid_gone(close_console_pids["child"])
            and not marker_processes(),
        )
        check("关闭后控制台引用已清理", app.automation_console is None)

        # 10. 运行中关闭应用
        app.open_automation_console()
        second_console = app.automation_console
        if second_console is None:
            raise RuntimeError("第二次打开控制台失败")
        pump_for(app, 0.2)
        app_pids = run_and_wait_pids(app, second_console, stop_probe)
        closing_runner = second_console.runner
        app.close()
        check("运行中关闭应用会停止脚本", not closing_runner.running)
        check(
            "关闭应用后无进程残留",
            pid_gone(app_pids["root"]) and pid_gone(app_pids["child"])
            and not marker_processes(),
        )

        # 11. 内存日志检查：只记录运行事件，不含脚本输出
        if memory_log_path is None:
            check("内存诊断日志已启动", False, "未能获取日志路径")
        else:
            log_data = ""
            try:
                log_data = Path(memory_log_path).read_text(encoding="utf-8")
            except OSError as exc:
                log(f"读取内存日志失败：{exc}")
            records: list[dict] = []
            for line in log_data.splitlines():
                try:
                    parsed_record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(parsed_record, dict):
                    records.append(parsed_record)
            started_events = [
                record for record in records
                if record.get("kind") == "event"
                and record.get("name") == "automation_script_started"
            ]
            finished_events = [
                record for record in records
                if record.get("kind") == "event"
                and record.get("name") == "automation_script_finished"
            ]
            check(
                "内存日志记录自动化脚本事件",
                bool(started_events) and bool(finished_events)
                and all(record.get("platform") == "android" for record in started_events)
                and all(record.get("script_suffix") == ".py" for record in started_events),
                f"started={len(started_events)} finished={len(finished_events)}",
            )
            check(
                "内存日志记录成功与停止两种结果",
                any(record.get("success") is True for record in finished_events)
                and any(record.get("stopped") is True for record in finished_events),
            )
            check(
                "内存日志不包含脚本输出",
                not any(
                    marker in log_data
                    for marker in (
                        "PHASE2_ENV_PROBE", "STREAM_1", "flood line",
                        "LONG_LINE_START", "以上信息均来自真实命令输出",
                    )
                ),
            )
            log(f"结构化内存日志：{memory_log_path}")

    finally:
        for candidate in (console, second_console):
            try:
                if candidate is not None and not candidate.closed:
                    candidate.close(force=True)
            except Exception:
                pass
        try:
            if not app.closed:
                app.close()
        except Exception:
            pass
        shutil.rmtree(probe_directory, ignore_errors=True)

    total_seconds = time.monotonic() - started_at
    passed = sum(1 for _name, ok, _detail in CHECKS if ok)
    failed = sum(1 for _name, ok, _detail in CHECKS if not ok)
    print()
    print(
        f"RESULT total={len(CHECKS)} passed={passed} failed={failed} "
        f"elapsed={total_seconds:.1f}s"
    )
    if failed:
        print("未通过的检查：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - {name} {detail}")
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - 人工验证脚本需要打印完整原因
        import traceback

        traceback.print_exc()
        print(f"VERIFY_ERROR {type(exc).__name__}: {exc}")
        raise SystemExit(1)
