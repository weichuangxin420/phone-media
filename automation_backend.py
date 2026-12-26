"""本机自动化脚本执行后端。

职责：
- 按当前操作系统限制允许执行的脚本类型；
- 为脚本准备命令行、工作目录和手机设备环境变量；
- 在后台线程中启动脚本，收集有界输出并跟踪退出状态；
- 支持停止正在运行的脚本。

模块只使用标准库，不导入 Tkinter，导入时不会启动线程、子进程或写入日志。
面向用户的异常消息使用简体中文，且不包含设备 ID。
"""

from __future__ import annotations

import os
import platform
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

__all__ = [
    "MAX_OUTPUT_LINE_CHARS",
    "DEFAULT_MAX_PENDING_LINES",
    "STOP_GRACE_SECONDS",
    "NEXT_SIGNAL_MARKER",
    "NEXT_SIGNAL_COMMAND",
    "AutomationDevice",
    "ScriptCommand",
    "ScriptRunResult",
    "AutomationScriptRunner",
    "supported_script_suffixes",
    "validate_script_path",
    "build_script_command",
    "ocr_helper_path",
]

# 单行输出在进入待取缓冲区前的最大字符数，超出后截断并补省略号。
MAX_OUTPUT_LINE_CHARS = 4000
# 默认最多保留多少行待取输出，避免脚本无限输出撑爆内存。
DEFAULT_MAX_PENDING_LINES = 400
# 停止脚本时先等待多久再强制结束。
STOP_GRACE_SECONDS = 3.0
# 脚本请求用户推进下一步时输出的精确控制行；不会进入输出队列或日志。
NEXT_SIGNAL_MARKER = "@@PMD_NEXT@@"
# 用户点击「下一步」时写入脚本 stdin 的继续指令。
NEXT_SIGNAL_COMMAND = "next"

_ANDROID_PLATFORM = "android"
_IOS_PLATFORM = "ios"
_SUPPORTED_DEVICE_PLATFORMS = frozenset({_ANDROID_PLATFORM, _IOS_PLATFORM})
_TRUNCATION_MARK = "…"
_OUTPUT_ENCODING = "utf-8"
# 读取脚本输出时每次最多请求的字符数，避免 readline() 无界读取。
_OUTPUT_READ_CHUNK_CHARS = 4096
_INVALID_SCRIPT_MESSAGE = "请选择有效的自动化脚本文件。"
_OCR_HELPER_NAME = "pmd-ocr"


@dataclass(frozen=True)
class AutomationDevice:
    """执行自动化脚本时固定下来的手机设备。

    identifier 是 Android serial 或 iPhone UDID；只通过环境变量交给脚本，
    不会出现在异常消息或界面提示中。
    """

    platform: str
    identifier: str
    name: str

    def __post_init__(self) -> None:
        if self.platform not in _SUPPORTED_DEVICE_PLATFORMS:
            raise ValueError("不支持的设备平台，仅支持 android 或 ios。")


@dataclass(frozen=True)
class ScriptCommand:
    """一次脚本执行所需的命令行、工作目录和环境变量。"""

    argv: tuple[str, ...]
    cwd: Path
    env: dict[str, str]


@dataclass(frozen=True)
class ScriptRunResult:
    """一次自动化脚本执行结束后的结果。"""

    script_name: str
    device_platform: str
    device_name: str
    returncode: int | None
    stopped: bool
    started_at: float
    finished_at: float

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, self.finished_at - self.started_at)

    @property
    def succeeded(self) -> bool:
        return self.returncode == 0 and not self.stopped


def _platform_name(platform_name: str | None) -> str:
    return platform_name if platform_name is not None else platform.system()


def supported_script_suffixes(platform_name: str | None = None) -> tuple[str, ...]:
    """返回当前系统允许直接执行的脚本后缀（小写，含点）。"""

    system = _platform_name(platform_name)
    if system == "Darwin":
        return (".py", ".sh", ".command")
    if system == "Linux":
        return (".py", ".sh")
    if system == "Windows":
        return (".py", ".bat", ".cmd", ".ps1")
    return (".py",)


def _unsupported_suffix_message(suffix: str, supported: tuple[str, ...]) -> str:
    readable_suffix = suffix if suffix else "无扩展名"
    return f"当前系统不支持 {readable_suffix} 脚本，可用类型：{'、'.join(supported)}"


def validate_script_path(
    script_path: Path,
    *,
    platform_name: str | None = None,
) -> Path:
    """校验用户选择的脚本文件，返回展开并解析后的绝对路径。"""

    candidate = Path(script_path).expanduser()
    try:
        resolved = candidate.resolve()
        is_file = resolved.is_file()
    except OSError as exc:
        raise RuntimeError(_INVALID_SCRIPT_MESSAGE) from exc
    if not is_file:
        raise RuntimeError(_INVALID_SCRIPT_MESSAGE)
    supported = supported_script_suffixes(platform_name)
    if resolved.suffix.lower() not in supported:
        raise RuntimeError(_unsupported_suffix_message(resolved.suffix, supported))
    return resolved


def ocr_helper_path() -> Path | None:
    """返回可用的 macOS OCR helper 路径；其它系统或未安装时返回 None。

    安装包的 automation_backend.py 位于 Resources 根目录，helper 在
    Resources/app/native；开发态 automation_backend.py 位于仓库根目录，
    helper 在 desktop/native。只做本地路径探测，不启动 helper。
    """
    if sys.platform != "darwin":
        return None
    override = os.environ.get("PHONE_MEDIA_OCR", "").strip()
    if override:
        candidate = Path(override).expanduser()
        return candidate.resolve() if candidate.is_file() and os.access(candidate, os.X_OK) else None
    root = Path(__file__).resolve().parent
    for candidate in (
        root / "desktop" / "native" / _OCR_HELPER_NAME,
        root / "app" / "native" / _OCR_HELPER_NAME,
        root / "native" / _OCR_HELPER_NAME,
    ):
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate.resolve()
        except OSError:
            continue
    return None


def build_script_command(
    script_path: Path,
    device: AutomationDevice,
    *,
    platform_name: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> ScriptCommand:
    """为已校验的脚本构造命令行、工作目录和设备环境变量。"""

    script = Path(script_path).expanduser()
    supported = supported_script_suffixes(platform_name)
    suffix = script.suffix.lower()
    if suffix not in supported:
        raise RuntimeError(_unsupported_suffix_message(script.suffix, supported))

    if suffix == ".py":
        argv = (sys.executable, str(script))
    elif suffix in (".sh", ".command"):
        argv = ("/bin/sh", str(script))
    elif suffix in (".bat", ".cmd"):
        argv = ("cmd.exe", "/c", str(script))
    elif suffix == ".ps1":
        argv = (
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
        )
    else:  # pragma: no cover - supported_script_suffixes 已穷举
        raise RuntimeError("当前系统暂不支持执行该脚本。")

    env = dict(os.environ)
    env.update(
        {
            "PHONE_DEVICE_PLATFORM": device.platform,
            "PHONE_DEVICE_ID": device.identifier,
            "PHONE_DEVICE_NAME": device.name,
            "PYTHONUNBUFFERED": "1",
            "PYTHONIOENCODING": _OUTPUT_ENCODING,
            "PHONE_MEDIA_AUTOMATION_CONTROL": "1",
        }
    )
    if device.platform == _ANDROID_PLATFORM:
        env["PHONE_DEVICE_SERIAL"] = device.identifier
        env["ANDROID_SERIAL"] = device.identifier
    else:
        env["PHONE_DEVICE_UDID"] = device.identifier
        env["UDID"] = device.identifier

    helper = ocr_helper_path()
    if helper is not None and not env.get("PHONE_MEDIA_OCR"):
        env["PHONE_MEDIA_OCR"] = str(helper)
    if extra_env:
        env.update(extra_env)
    # 自动化控制协议开关必须始终为 1，extra_env 也不能覆盖它。
    env["PHONE_MEDIA_AUTOMATION_CONTROL"] = "1"
    return ScriptCommand(argv=argv, cwd=script.parent, env=env)


def _spawn_script(command: ScriptCommand) -> subprocess.Popen[str]:
    """启动脚本子进程；POSIX 下建立独立进程组，便于停止整个脚本树。"""

    options: dict[str, Any] = {
        # stdin 保持可写管道：脚本打印 NEXT_SIGNAL_MARKER 后从 stdin 读取
        # 一行，runner 通过 signal_next() 写入 NEXT_SIGNAL_COMMAND。
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "text": True,
        "encoding": _OUTPUT_ENCODING,
        "errors": "replace",
        "bufsize": 1,
        "cwd": str(command.cwd),
        "env": command.env,
    }
    if os.name == "posix":
        options["start_new_session"] = True
    elif os.name == "nt":
        options["creationflags"] = getattr(
            subprocess, "CREATE_NO_WINDOW", 0
        ) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        return subprocess.Popen(command.argv, **options)
    except OSError as exc:
        raise RuntimeError("无法启动自动化脚本，请检查脚本权限和运行环境。") from exc


def _signal_process_group(
    process: subprocess.Popen[str],
    signum: int,
) -> None:
    """优先向脚本所在进程组发送信号，失败时退回单进程信号。"""

    try:
        os.killpg(process.pid, signum)
        return
    except OSError:
        pass
    try:
        process.send_signal(signum)
    except (OSError, ValueError):
        pass


def _posix_process_exists(pid: int) -> bool:
    """判断 PID 是否仍被某个进程占用（用于识别 PID 复用）。"""

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _posix_process_group_exists(pgid: int) -> bool:
    """判断进程组是否仍有成员。"""

    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for_process_group_exit(pgid: int, timeout: float) -> bool:
    """在 timeout 内等待进程组消失，返回是否已经消失。"""

    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        if not _posix_process_group_exists(pgid):
            return True
        if time.monotonic() >= deadline:
            return False
        # 子进程通常会在几十毫秒内响应 SIGTERM，避免立即升级为 SIGKILL。
        time.sleep(0.05)


class _WindowsJob:
    """Windows Job Object 封装，用于根进程退出后清理整棵进程树。

    Job 设置 JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE：关闭句柄时系统会结束
    仍留在 Job 中的进程。父进程分配进 Job 后启动的子进程会自动继承，
    因此不需要按 PID 做易受复用影响的进程树枚举。
    """

    _KILL_ON_JOB_CLOSE = 0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _PROCESS_SET_QUOTA = 0x0100
    _PROCESS_TERMINATE = 0x0001

    def __init__(self) -> None:
        self._handle: int | None = None

    @property
    def active(self) -> bool:
        return self._handle is not None

    def assign(self, process: subprocess.Popen[str]) -> bool:
        """把刚启动的根进程放进新 Job；失败时返回 False。"""

        if os.name != "nt":
            return False
        try:
            import ctypes
            from ctypes import wintypes

            class _BasicLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("PerProcessUserTimeLimit", ctypes.c_longlong),
                    ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD),
                ]

            class _IoCounters(ctypes.Structure):
                _fields_ = [
                    ("ReadOperationCount", ctypes.c_ulonglong),
                    ("WriteOperationCount", ctypes.c_ulonglong),
                    ("OtherOperationCount", ctypes.c_ulonglong),
                    ("ReadTransferCount", ctypes.c_ulonglong),
                    ("WriteTransferCount", ctypes.c_ulonglong),
                    ("OtherTransferCount", ctypes.c_ulonglong),
                ]

            class _ExtendedLimitInformation(ctypes.Structure):
                _fields_ = [
                    ("BasicLimitInformation", _BasicLimitInformation),
                    ("IoInfo", _IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t),
                ]

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.restype = wintypes.HANDLE
            kernel32.CreateJobObjectW.argtypes = [
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
            ]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [
                wintypes.DWORD,
                wintypes.BOOL,
                wintypes.DWORD,
            ]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.SetInformationJobObject.argtypes = [
                wintypes.HANDLE,
                ctypes.c_int,
                ctypes.c_void_p,
                wintypes.DWORD,
            ]
            kernel32.SetInformationJobObject.restype = wintypes.BOOL
            kernel32.AssignProcessToJobObject.argtypes = [
                wintypes.HANDLE,
                wintypes.HANDLE,
            ]
            kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
            handle = kernel32.CreateJobObjectW(None, None)
            if not handle:
                return False
            try:
                info = _ExtendedLimitInformation()
                info.BasicLimitInformation.LimitFlags = (
                    self._KILL_ON_JOB_CLOSE
                )
                configured = kernel32.SetInformationJobObject(
                    handle,
                    self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                    ctypes.byref(info),
                    ctypes.sizeof(info),
                )
                if not configured:
                    return False
                process_handle = kernel32.OpenProcess(
                    self._PROCESS_SET_QUOTA | self._PROCESS_TERMINATE,
                    False,
                    int(process.pid),
                )
                if not process_handle:
                    return False
                try:
                    assigned = kernel32.AssignProcessToJobObject(
                        handle, process_handle
                    )
                finally:
                    kernel32.CloseHandle(process_handle)
                if not assigned:
                    return False
                self._handle = int(handle)
                return True
            finally:
                if self._handle is None:
                    kernel32.CloseHandle(handle)
        except Exception:
            self._handle = None
            return False

    def terminate(self) -> bool:
        """立即结束 Job 中仍在运行的进程。"""

        if self._handle is None:
            return False
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.TerminateJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_uint,
            ]
            kernel32.TerminateJobObject.restype = ctypes.c_int
            return bool(kernel32.TerminateJobObject(self._handle, 1))
        except Exception:
            return False

    def close(self) -> None:
        """关闭 Job 句柄；KILL_ON_JOB_CLOSE 会同时结束遗留进程。"""

        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle(handle)
        except Exception:
            pass

    def __del__(self) -> None:
        self.close()


def _create_windows_job(process: subprocess.Popen[str]) -> _WindowsJob | None:
    """为一次脚本运行创建 Job；非 Windows 或分配失败时返回 None。"""

    if os.name != "nt":
        return None
    candidate = _WindowsJob()
    if candidate.assign(process):
        return candidate
    candidate.close()
    return None


def _terminate_exited_process_tree(
    process: subprocess.Popen[str],
    grace: float,
    windows_job: _WindowsJob | None = None,
) -> None:
    """根进程已退出后，仍尝试清理它遗留在原进程组中的后代。

    POSIX 下进程组 ID 就是根进程 PID。若根进程 PID 已被系统复用，
    再 killpg 可能误杀无关进程，因此这里直接放弃清理；正常退出后
    没有后代时进程组不存在，killpg 会得到 ProcessLookupError，也不
    会误伤其他进程。Windows 优先结束 Job Object，没有 Job 时才退回
    taskkill 尽力尝试。
    """

    if os.name != "posix":
        if windows_job is not None:
            windows_job.terminate()
            windows_job.close()
        else:
            _terminate_windows_process_tree(process)
        return
    pgid = process.pid
    if _posix_process_exists(pgid):
        return
    _signal_process_group(process, signal.SIGTERM)
    if _wait_for_process_group_exit(pgid, grace):
        return
    _signal_process_group(process, signal.SIGKILL)
    _wait_for_process_group_exit(pgid, STOP_GRACE_SECONDS)


def _iter_bounded_output_lines(
    stream: Any,
    *,
    max_chars: int = MAX_OUTPUT_LINE_CHARS,
) -> Iterator[str]:
    """按行读取脚本输出，保证单行占用有界。

    使用带长度上限的 readline()，并在遇到超长行时丢弃后续分块直到
    换行；不会像无参数 readline() 那样把整行读入内存。返回的行已去掉
    行尾 CR/LF，超长时截断并补省略号。
    """

    if max_chars < 1:
        raise ValueError("输出行长度上限必须大于 0。")
    # 多留两个字符：一行可能有 max_chars 个内容 + "\r\n"，必须能在
    # 不误判溢出、也不提前截断的情况下读到换行。
    line_limit = max_chars + 2
    pending = ""
    try:
        while True:
            if pending:
                newline_index = pending.find("\n")
                if newline_index >= 0:
                    raw_line = pending[: newline_index + 1]
                    pending = pending[newline_index + 1 :]
                elif len(pending) >= line_limit:
                    raw_line = pending
                    pending = ""
                else:
                    prefix = pending
                    pending = ""
                    extra = stream.readline(line_limit - len(prefix))
                    raw_line = prefix + extra if extra else prefix
            else:
                raw_line = stream.readline(line_limit)
            if not raw_line:
                break
            truncated = False
            if not raw_line.endswith("\n") and len(raw_line) >= line_limit:
                # 达到单次读取上限仍没有换行，说明该行超长。继续用固定
                # 大小分块读取并丢弃剩余内容，直到换行或 EOF；换行之后
                # 的内容属于下一行，留在 pending 中继续处理。
                truncated = True
                while True:
                    tail = stream.readline(_OUTPUT_READ_CHUNK_CHARS)
                    if not tail:
                        break
                    newline_index = tail.find("\n")
                    if newline_index >= 0:
                        pending = tail[newline_index + 1 :]
                        break
            line = raw_line.rstrip("\r\n")
            if truncated or len(line) > max_chars:
                line = line[:max_chars] + _TRUNCATION_MARK
            yield line
    except (OSError, ValueError):
        return


def _terminate_windows_process_tree(
    process: subprocess.Popen[str],
) -> bool:
    """Windows 下优先用 taskkill /T /F 结束脚本整棵进程树。

    返回 True 表示 taskkill 已成功结束进程树；False 表示需要由调用方
    回落到 terminate()/kill() 结束根进程。
    """

    try:
        completed = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=STOP_GRACE_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


class AutomationScriptRunner:
    """在后台线程中执行单个自动化脚本，并保留有界输出。

    调用 start 之后可通过 drain_output 取得新输出、通过 poll_result
    取得结束结果、通过 stop 终止脚本。所有公开方法都可以跨线程调用。
    """

    def __init__(
        self,
        *,
        max_pending_lines: int = DEFAULT_MAX_PENDING_LINES,
    ) -> None:
        if max_pending_lines < 1:
            raise ValueError("输出缓存行数上限必须大于 0。")
        self._lock = threading.RLock()
        self._pending: deque[str] = deque(maxlen=max_pending_lines)
        self._dropped_output_lines = 0
        self._process: subprocess.Popen[str] | None = None
        self._device: AutomationDevice | None = None
        self._script_path: Path | None = None
        self._started_at: float | None = None
        self._result: ScriptRunResult | None = None
        self._stop_requested = False
        self._reader_thread: threading.Thread | None = None
        self._generation = 0
        self._process_tree_cleaned = False
        self._windows_job: _WindowsJob | None = None
        self._awaiting_next = False
        self._stdin: Any | None = None

    @property
    def running(self) -> bool:
        # 语义与契约一致：进程退出即为 False。进程刚退出、读取线程尚未
        # 写完结果时 poll_result 仍可能返回 None，调用方需短暂重试。
        with self._lock:
            process = self._process
        return process is not None and process.poll() is None

    @property
    def device(self) -> AutomationDevice | None:
        with self._lock:
            return self._device

    @property
    def script_path(self) -> Path | None:
        with self._lock:
            return self._script_path

    @property
    def process_id(self) -> int | None:
        with self._lock:
            process = self._process
        if process is None or process.poll() is not None:
            return None
        return process.pid

    @property
    def dropped_output_lines(self) -> int:
        with self._lock:
            return self._dropped_output_lines

    @property
    def awaiting_next(self) -> bool:
        """脚本是否已输出 NEXT_SIGNAL_MARKER 并正在等待下一步信号。"""
        with self._lock:
            return self._awaiting_next

    def start(
        self,
        script_path: Path,
        device: AutomationDevice,
        *,
        platform_name: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        """校验并启动脚本；已有脚本运行时拒绝再次启动。"""

        validated = validate_script_path(script_path, platform_name=platform_name)
        command = build_script_command(
            validated,
            device,
            platform_name=platform_name,
            extra_env=extra_env,
        )
        with self._lock:
            current = self._process
            if current is not None and current.poll() is None:
                raise RuntimeError("已有自动化脚本正在运行，请先停止或等待结束。")
            previous_job = self._windows_job
            self._windows_job = None
            if previous_job is not None:
                previous_job.close()
            started_at = time.time()
            process = _spawn_script(command)
            self._windows_job = _create_windows_job(process)
            self._generation += 1
            generation = self._generation
            self._process = process
            self._stdin = process.stdin
            self._awaiting_next = False
            self._device = device
            self._script_path = validated
            self._started_at = started_at
            self._result = None
            self._stop_requested = False
            self._process_tree_cleaned = False
            self._pending.clear()
            self._dropped_output_lines = 0
            reader = threading.Thread(
                target=self._reader_loop,
                args=(
                    process,
                    generation,
                    validated.name,
                    device,
                    started_at,
                ),
                name="automation-script-output",
                daemon=True,
            )
            self._reader_thread = reader
            reader.start()

    def drain_output(self) -> list[str]:
        """取走并清空当前待取的输出行。"""

        with self._lock:
            lines = list(self._pending)
            self._pending.clear()
        return lines

    def signal_next(self) -> bool:
        """通知等待中的脚本继续下一步。

        仅当脚本仍在运行且已输出 NEXT_SIGNAL_MARKER 时，才向 stdin 写入
        NEXT_SIGNAL_COMMAND 并刷新。写入成功返回 True；未在等待或管道已
        关闭/写入失败时返回 False，且不会抛出未捕获异常（由调用方转成
        中文提示）。任何失败都会清掉等待状态，避免界面卡在等待中。
        """

        with self._lock:
            process = self._process
            stdin = self._stdin
            if (
                not self._awaiting_next
                or process is None
                or process.poll() is not None
            ):
                return False
            if stdin is None:
                self._awaiting_next = False
                return False
            try:
                stdin.write(NEXT_SIGNAL_COMMAND + "\n")
                stdin.flush()
            except (BrokenPipeError, OSError, ValueError):
                self._awaiting_next = False
                self._close_stdin_locked()
                return False
            self._awaiting_next = False
            return True

    def _close_stdin_locked(self) -> None:
        """在持有锁时关闭脚本 stdin；关闭失败不影响停止/收尾流程。"""

        stdin = self._stdin
        self._stdin = None
        if stdin is not None:
            try:
                stdin.close()
            except (OSError, ValueError):
                pass

    def poll_result(self) -> ScriptRunResult | None:
        """脚本结束后返回结果；运行中返回 None，可重复调用。"""

        with self._lock:
            return self._result

    def stop(self, *, timeout: float = STOP_GRACE_SECONDS) -> None:
        """停止正在运行的脚本；未运行时直接返回。

        POSIX 向脚本所在进程组发送 SIGTERM/SIGKILL；Windows 先用
        taskkill /T /F 结束整棵进程树，失败时回落到终止根进程。
        """

        grace = max(0.0, float(timeout))
        with self._lock:
            self._awaiting_next = False
            self._close_stdin_locked()
            process = self._process
            if process is None:
                job = self._windows_job
                self._windows_job = None
                if job is not None:
                    job.close()
                return
            root_alive = process.poll() is None
            if root_alive:
                self._stop_requested = True
            generation = self._generation
            reader = self._reader_thread

        if not root_alive:
            # 根脚本已经退出，但它启动的后台子进程仍可能留在原进程组/
            # 进程树中。此时不能直接 return，否则关闭控制台/应用后这些
            # 子进程会继续运行。
            with self._lock:
                already_cleaned = self._process_tree_cleaned
                windows_job = self._windows_job
            if not already_cleaned:
                _terminate_exited_process_tree(process, grace, windows_job)
                with self._lock:
                    self._process_tree_cleaned = True
                    self._windows_job = None
            if reader is not None and reader is not threading.current_thread():
                reader.join(timeout=STOP_GRACE_SECONDS)
            return

        with self._lock:
            windows_job = self._windows_job
        if os.name == "posix":
            _signal_process_group(process, signal.SIGTERM)
        else:
            if windows_job is not None:
                windows_job.terminate()
            if not _terminate_windows_process_tree(process):
                try:
                    process.terminate()
                except OSError:
                    pass
        try:
            process.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                _signal_process_group(process, signal.SIGKILL)
            else:
                try:
                    process.kill()
                except OSError:
                    pass
            try:
                process.wait(timeout=STOP_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
        if process.poll() is not None:
            # 根进程可能在收到 SIGTERM 后先退出，而它启动的子进程仍留在
            # 原进程组中并继续占着 stdout。此处在 join reader 之前再次清理
            # 进程组，超时升级 SIGKILL，避免关闭控制台/应用后留下孤儿进程。
            with self._lock:
                already_cleaned = self._process_tree_cleaned
                windows_job = self._windows_job
            if not already_cleaned:
                _terminate_exited_process_tree(process, grace, windows_job)
                with self._lock:
                    self._process_tree_cleaned = True
                    self._windows_job = None
        if reader is not None and reader is not threading.current_thread():
            reader.join(timeout=STOP_GRACE_SECONDS)
        self._ensure_stopped_result(process, generation)

    def close(self) -> None:
        """释放执行器；仍在运行时先停止脚本。"""

        self.stop()

    def _reader_loop(
        self,
        process: subprocess.Popen[str],
        generation: int,
        script_name: str,
        device: AutomationDevice,
        started_at: float,
    ) -> None:
        stream = process.stdout
        try:
            if stream is not None:
                for line in _iter_bounded_output_lines(stream):
                    with self._lock:
                        if generation != self._generation:
                            break
                        if line == NEXT_SIGNAL_MARKER:
                            # 控制行只切换等待状态，不进入输出队列/日志。
                            self._awaiting_next = True
                            continue
                        if (
                            self._pending.maxlen is not None
                            and len(self._pending) == self._pending.maxlen
                        ):
                            self._dropped_output_lines += 1
                        self._pending.append(line)
        finally:
            self._finish_run(
                process,
                generation,
                script_name,
                device,
                started_at,
            )

    def _finish_run(
        self,
        process: subprocess.Popen[str],
        generation: int,
        script_name: str,
        device: AutomationDevice,
        started_at: float,
    ) -> None:
        try:
            returncode = process.wait()
        except OSError:
            returncode = process.poll()
        stream = process.stdout
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass
        job: _WindowsJob | None = None
        with self._lock:
            if generation == self._generation and process is self._process:
                job = self._windows_job
                self._windows_job = None
                self._awaiting_next = False
                self._close_stdin_locked()
            else:
                stale_stdin = getattr(process, "stdin", None)
                if stale_stdin is not None:
                    try:
                        stale_stdin.close()
                    except (OSError, ValueError):
                        pass
        if job is not None:
            # 根进程已结束且输出已关闭；关闭 Job 会一并结束它遗留的
            # 后台子进程，避免脚本进程树继续驻留。
            job.close()
        finished_at = time.time()
        with self._lock:
            if generation != self._generation or self._result is not None:
                return
            self._result = ScriptRunResult(
                script_name=script_name,
                device_platform=device.platform,
                device_name=device.name,
                returncode=returncode,
                stopped=self._stop_requested,
                started_at=started_at,
                finished_at=finished_at,
            )

    def _ensure_stopped_result(
        self,
        process: subprocess.Popen[str],
        generation: int,
    ) -> None:
        """后台线程未能及时收尾时，由 stop 补写停止结果。"""

        finished_at = time.time()
        with self._lock:
            if generation != self._generation or process is not self._process:
                return
            if self._result is not None:
                return
            returncode = process.poll()
            if returncode is None:
                return
            self._awaiting_next = False
            device = self._device
            script_path = self._script_path
            started_at = self._started_at
            self._result = ScriptRunResult(
                script_name=script_path.name if script_path is not None else "",
                device_platform=device.platform if device is not None else "",
                device_name=device.name if device is not None else "",
                returncode=returncode,
                stopped=True,
                started_at=(
                    started_at if started_at is not None else finished_at
                ),
                finished_at=finished_at,
            )
