"""USB 有线投屏的 Android 输入控制：把归一化输入事件翻译成 adb shell 命令。

设计约束：
- 纯标准库，不导入 tkinter/第三方库；只在本机调用 adb，不上传任何数据。
- 所有错误都抛 MirrorControlError，消息为简体中文，且不含设备标识。
- 本模块只负责构造/执行命令，不读取画面；rotate 会显式关闭自动旋转并写入
  user_rotation（与用户主动旋转的语义一致，不自动恢复自动旋转）。
- 坐标使用 [0,1] 归一化值，映射到 [0,width-1] / [0,height-1]，四舍五入。
- 文本只支持 ASCII 可打印字符；空格写成 %s，中文/特殊 shell 字符直接拒绝，
  不把输入交给 shell 拼接。
"""
from __future__ import annotations

import math
import os
import queue
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from typing import Callable

DEFAULT_SWIPE_DURATION_MS = 180
SCROLL_SWIPE_DURATION_MS = 120
MIN_SWIPE_DURATION_MS = 40
MAX_SWIPE_DURATION_MS = 2000
DEFAULT_LONG_PRESS_DURATION_MS = 600
MIN_LONG_PRESS_DURATION_MS = 500
MAX_LONG_PRESS_DURATION_MS = 2000
MAX_TEXT_LENGTH = 256
MAX_SCROLL_RATIO = 0.45
DEFAULT_TIMEOUT_SECONDS = 8.0
# 外部旋转（用户自己转手机）不会经过控制器的 rotate 事件；点按前最多每
# 0.5 秒复核一次 user_rotation，既避免缓存导致横竖屏坐标错位，也不让每次
# 点击都多一次 adb 往返。
ROTATION_CACHE_SECONDS = 0.5
# Windows 上 adb 是控制台程序，默认运行会闪黑窗；每次点按都调用，必须隐藏。
_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def _default_runner(argv: list[str], **kwargs: object) -> object:
    """默认 runner：调用真实 adb，并在 Windows 上隐藏控制台窗口。"""

    return subprocess.run(argv, creationflags=_CREATION_FLAGS, **kwargs)


class _ShellResult:
    __slots__ = ("returncode", "stdout")

    def __init__(self, returncode: int, stdout: str) -> None:
        self.returncode = returncode
        self.stdout = stdout


class _ShellBrokenError(RuntimeError):
    """常驻 adb shell 管道意外中断时抛出，由调用方按需重连或报错。"""


class _PersistentAdbShell:
    """复用单个常驻 `adb -s <id> shell` 子进程，省去 Windows 每次点按新建进程的 ~45 ms 开销。"""

    def __init__(
        self,
        adb_path: str,
        identifier: str,
        *,
        popen_factory: Callable[..., subprocess.Popen[bytes]] | None = None,
    ) -> None:
        self._adb_path = adb_path
        self._identifier = identifier
        self._popen_factory = popen_factory or subprocess.Popen
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._reader: threading.Thread | None = None
        self._closed = False

    def _start(self, timeout: float) -> None:
        if self._closed:
            raise _ShellBrokenError("shell closed")
        self._reset_proc()
        self._lines = queue.Queue()
        proc = self._popen_factory(
            [self._adb_path, "-s", self._identifier, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=_CREATION_FLAGS,
        )
        with self._proc_lock:
            if self._closed:
                self._terminate_proc(proc)
                raise _ShellBrokenError("shell closed")
            self._proc = proc
        self._reader = threading.Thread(
            target=self._read_loop,
            args=(proc, self._lines),
            name="pmd-adb-shell",
            daemon=True,
        )
        self._reader.start()
        # 启动握手：排空可能存在的初始提示行，同时确认 shell 已就绪。
        nonce = secrets.token_hex(6)
        marker = f"__PMD_INIT_{nonce}__"
        self._write_line(proc, f"echo {marker}\n")
        deadline = time.monotonic() + min(timeout, 4.0)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._reset_proc()
                raise subprocess.TimeoutExpired([self._adb_path, "shell"], timeout)
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                self._reset_proc()
                raise subprocess.TimeoutExpired([self._adb_path, "shell"], timeout) from exc
            if line is None:
                self._reset_proc()
                raise _ShellBrokenError("shell exited during handshake")
            if marker in line:
                return

    @staticmethod
    def _read_loop(proc: subprocess.Popen[bytes], out_queue: queue.Queue[str | None]) -> None:
        stdout = proc.stdout
        if stdout is None:
            out_queue.put(None)
            return
        try:
            for raw in iter(stdout.readline, b""):
                out_queue.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        finally:
            out_queue.put(None)

    @staticmethod
    def _write_line(proc: subprocess.Popen[bytes], text: str) -> None:
        stdin = proc.stdin
        if stdin is None:
            raise _ShellBrokenError("stdin closed")
        try:
            stdin.write(text.encode("utf-8"))
            stdin.flush()
        except OSError as exc:
            raise _ShellBrokenError("write failed") from exc

    def run(self, command: list[str], timeout: float) -> _ShellResult:
        """在常驻 shell 中串行执行一条命令；若连接在命令前已断开则自动重建一次。"""
        for attempt in range(2):
            if self._proc is None or self._proc.poll() is not None:
                self._start(timeout)
            proc = self._proc
            assert proc is not None
            nonce = secrets.token_hex(6)
            prefix = f"__PMD_RC_{nonce}__:"
            quoted = " ".join(shlex.quote(part) for part in command)
            payload = f"{quoted}; __pmd_rc=$?; echo ''; echo '{prefix}'$__pmd_rc\n"
            try:
                self._write_line(proc, payload)
                return self._collect_until(prefix, timeout)
            except _ShellBrokenError:
                self._reset_proc()
                if attempt == 1 or self._closed:
                    raise
        raise _ShellBrokenError("shell unavailable")

    def _collect_until(self, prefix: str, timeout: float) -> _ShellResult:
        deadline = time.monotonic() + timeout
        output_lines: list[str] = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._reset_proc()
                raise subprocess.TimeoutExpired([self._adb_path, "shell"], timeout)
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                self._reset_proc()
                raise subprocess.TimeoutExpired([self._adb_path, "shell"], timeout) from exc
            if line is None:
                raise _ShellBrokenError("shell EOF before sentinel")
            if line.startswith(prefix):
                raw_rc = line[len(prefix) :].strip()
                try:
                    rc = int(raw_rc)
                except ValueError:
                    rc = 1
                # 去掉我们在 echo '' 里人为插入的分隔空行（如果有）。
                if output_lines and output_lines[-1] == "":
                    output_lines.pop()
                return _ShellResult(rc, "\n".join(output_lines))
            output_lines.append(line)

    def _reset_proc(self) -> None:
        with self._proc_lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        self._terminate_proc(proc)

    @staticmethod
    def _terminate_proc(proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.stdin is not None:
                try:
                    proc.stdin.write(b"exit\n")
                    proc.stdin.flush()
                except OSError:
                    pass
                try:
                    proc.stdin.close()
                except OSError:
                    pass
        except OSError:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        pass
        except OSError:
            pass

    def close(self) -> None:
        self._closed = True
        self._reset_proc()


def _command_label(command: list[str]) -> str:
    """只保留前两个 token：text 事件带用户键入内容，坐标也不该进明细。"""
    return ".".join(part for part in command[:2] if part) or "unknown"


def _debug_adb(command: str, started_at: float, result: str) -> None:
    """逐条 adb 明细只在 PHONE_MEDIA_SIDECAR_DEBUG=1 时输出。"""
    if os.environ.get("PHONE_MEDIA_SIDECAR_DEBUG") != "1":
        return
    try:
        sys.stderr.write(
            "[mirror-control] adb cmd=%s ms=%.1f rc=%s\n"
            % (command, (time.perf_counter() - started_at) * 1000.0, result)
        )
        sys.stderr.flush()
    except OSError:
        return

# 除 notification / quick_settings 外的按键都走 input keyevent。
SUPPORTED_KEYS: dict[str, str] = {
    "home": "KEYCODE_HOME",
    "back": "KEYCODE_BACK",
    "recent": "KEYCODE_APP_SWITCH",
    "power": "KEYCODE_POWER",
    "volume_up": "KEYCODE_VOLUME_UP",
    "volume_down": "KEYCODE_VOLUME_DOWN",
    "enter": "KEYCODE_ENTER",
    "delete": "KEYCODE_DEL",
    "wakeup": "KEYCODE_WAKEUP",
    # 这两个键在 build_input_commands 中改用 cmd statusbar，占位值不会被使用；
    # 放在映射里是为了让调用方可以用同一张表做白名单。
    "notification": "KEYCODE_STATUSBAR",
    "quick_settings": "KEYCODE_STATUSBAR",
}

# notification / quick_settings 使用 statusbar 命令，比 KEYCODE_STATUSBAR 稳定。
STATUS_BAR_ACTIONS: dict[str, tuple[str, str, str]] = {
    "notification": ("cmd", "statusbar", "expand-notifications"),
    "quick_settings": ("cmd", "statusbar", "expand-settings"),
}

SUPPORTED_KEY_NAMES = frozenset(SUPPORTED_KEYS)

_KNOWN_EVENT_TYPES = frozenset(
    {"tap", "long_press", "swipe", "scroll", "key", "text", "rotate"}
)
_POINT_EVENT_TYPES = frozenset({"tap", "long_press", "swipe", "scroll"})

_SPECIAL_TEXT_CHARS = frozenset("'\";$&|<>()*?[]{}~\\")
_SIZE_PATTERN = re.compile(
    r"^\s*(Physical|Override)\s+size:\s*(\d+)\s*[x×]\s*(\d+)\s*$",
    re.IGNORECASE,
)

Runner = Callable[..., object]


class MirrorControlError(RuntimeError):
    """Android 输入控制不可用时抛出的中文错误；消息不包含设备标识。"""


def parse_android_size(output: str) -> tuple[int, int]:
    """解析 adb shell wm size 的输出，返回 (width, height)。

    同时支持 Physical size: 1200x2670 与 Override size: 1080x2400；
    Override 优先（用户设置过显示尺寸时以实际可用尺寸为准）。解析失败或尺寸
    非正数时抛 MirrorControlError。
    """

    if not isinstance(output, str):
        raise MirrorControlError("无法读取设备屏幕尺寸。")
    physical: tuple[int, int] | None = None
    override: tuple[int, int] | None = None
    for line in output.splitlines():
        matched = _SIZE_PATTERN.match(line)
        if matched is None:
            continue
        width = int(matched.group(2))
        height = int(matched.group(3))
        if width <= 0 or height <= 0:
            continue
        if matched.group(1).lower() == "override":
            if override is None:
                override = (width, height)
        elif physical is None:
            physical = (width, height)
    if override is not None:
        return override
    if physical is not None:
        return physical
    raise MirrorControlError("无法读取设备屏幕尺寸。")


def build_input_commands(
    event: dict,
    width: int,
    height: int,
    *,
    rotation: int | None = None,
) -> list[list[str]]:
    """把契约中的 MirrorInputEvent 翻译成不含 adb 前缀的 shell 命令列表。

    - tap / long_press / swipe / scroll 需要有效屏幕尺寸；
    - key / text 不使用 width/height（调用方可传 1,1）；
    - rotate 使用 rotation 参数（0–3）计算下一档；未提供时读 event["rotation"]，
      缺省按 0 处理。控制器会先查询设备当前 user_rotation 再传入。
    """

    event_type = _event_type(event)
    if event_type == "rotate":
        return _rotate_commands(event, rotation)
    _validate_size(width, height)
    if event_type == "tap":
        return _tap_commands(event, width, height)
    if event_type == "long_press":
        return _long_press_commands(event, width, height)
    if event_type == "swipe":
        return _swipe_commands(event, width, height)
    if event_type == "scroll":
        return _scroll_commands(event, width, height)
    if event_type == "key":
        return _key_commands(event)
    if event_type == "text":
        return _text_commands(event)
    # _event_type 已过滤未知类型；这里只是防御。
    raise MirrorControlError("不支持的输入事件。")


class AndroidInputController:
    """串行执行 Android 输入命令的控制器。

    runner 可注入（默认 subprocess.run），便于单测完全脱离真机；调用方式是
    runner(argv, timeout=..., capture_output=True, text=True)。任何 adb 命令
    失败、超时或无法执行都会转成中文 MirrorControlError，且不会把 stderr
    （可能包含设备序列号）暴露给调用方。
    """

    def __init__(
        self,
        adb_path: str,
        identifier: str,
        *,
        runner: Runner | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        persistent_shell: bool | None = None,
    ) -> None:
        if not isinstance(adb_path, str) or not adb_path.strip():
            raise MirrorControlError("ADB 路径不正确。")
        if not isinstance(identifier, str) or not identifier.strip():
            raise MirrorControlError("设备标识不正确。")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise MirrorControlError("超时参数不正确。")
        if not math.isfinite(float(timeout)) or float(timeout) <= 0:
            raise MirrorControlError("超时参数不正确。")
        self._adb_path = adb_path
        self._identifier = identifier
        self._runner: Runner = runner if runner is not None else _default_runner
        self._timeout = float(timeout)
        use_shell = (runner is None) if persistent_shell is None else bool(persistent_shell)
        self._shell: _PersistentAdbShell | None = (
            _PersistentAdbShell(adb_path, identifier) if use_shell else None
        )
        self._lock = threading.Lock()
        # wm size 给的是设备自然方向尺寸，横屏时必须按 user_rotation 交换宽高。
        self._physical_size: tuple[int, int] | None = None
        self._rotation: int | None = None
        self._rotation_checked_at = 0.0
        self._closed = False

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def screen_size(self) -> tuple[int, int]:
        """读取当前方向下的可点击尺寸（wm size 按 user_rotation 交换宽高）。"""

        with self._lock:
            self._ensure_open_locked()
            return self._screen_size_locked()

    def current_rotation(self) -> int:
        """读取系统 user_rotation；读取失败或数值非法时按 0 处理。"""

        with self._lock:
            self._ensure_open_locked()
            return self._read_rotation_locked()

    def send(self, event: dict) -> None:
        """执行一个输入事件；命令逐条串行执行，任一步失败立即抛错。"""

        with self._lock:
            self._ensure_open_locked()
            event_type = _event_type(event)
            if event_type == "rotate":
                rotation = self._read_rotation_locked()
                commands = build_input_commands(event, 1, 1, rotation=rotation)
            elif event_type in _POINT_EVENT_TYPES:
                # 先用假尺寸做一次纯校验，参数错误时不触发任何 adb 调用。
                build_input_commands(event, 1, 1)
                width, height = self._screen_size_locked()
                commands = build_input_commands(event, width, height)
            else:
                # key / text 不需要屏幕尺寸，避免无意义的 adb 往返。
                commands = build_input_commands(event, 1, 1)
            for command in commands:
                self._execute_locked(command)
            if event_type == "rotate":
                # rotate 写入的下一档已知，直接更新缓存；否则紧随其后的点击
                # 仍会按旧方向映射坐标。
                self._rotation = (rotation + 1) % 4
                self._rotation_checked_at = time.monotonic()

    def close(self) -> None:
        """标记控制器不可再用并立即关闭常驻 adb shell；幂等，可重复调用。"""

        self._closed = True
        shell, self._shell = self._shell, None
        if shell is not None:
            shell.close()

    # ---------- 内部控制 ----------

    def _ensure_open_locked(self) -> None:
        if self._closed:
            raise MirrorControlError("输入控制器已关闭。")

    def _screen_size_locked(self) -> tuple[int, int]:
        if self._physical_size is None:
            completed = self._execute_locked(["wm", "size"])
            self._physical_size = parse_android_size(_stdout_text(completed))
        width, height = self._physical_size
        rotation = self._rotation_cached_locked()
        if rotation % 2 == 1:
            return height, width
        return width, height

    def _rotation_cached_locked(self) -> int:
        now = time.monotonic()
        if (
            self._rotation is not None
            and now - self._rotation_checked_at < ROTATION_CACHE_SECONDS
        ):
            return self._rotation
        return self._read_rotation_locked()

    def _read_rotation_locked(self) -> int:
        try:
            completed = self._execute_locked(
                ["settings", "get", "system", "user_rotation"]
            )
        except MirrorControlError:
            return 0
        text = _stdout_text(completed).strip()
        try:
            value = int(text)
        except (TypeError, ValueError):
            value = 0
        if value not in (0, 1, 2, 3):
            value = 0
        self._rotation = value
        self._rotation_checked_at = time.monotonic()
        return value

    def _execute_locked(self, command: list[str]) -> object:
        label = _command_label(command)
        started_at = time.perf_counter()
        shell = self._shell
        if shell is not None:
            try:
                completed = shell.run(command, timeout=self._timeout)
            except subprocess.TimeoutExpired as exc:
                _debug_adb(label, started_at, "timeout")
                raise MirrorControlError("设备输入执行超时，请重试。") from exc
            except OSError as exc:
                _debug_adb(label, started_at, "oserror")
                raise MirrorControlError("无法执行 ADB 命令，请确认 ADB 已安装。") from exc
            except _ShellBrokenError as exc:
                _debug_adb(label, started_at, "broken")
                raise MirrorControlError("设备输入执行失败，请重新连接后重试。") from exc
            _debug_adb(label, started_at, "ok" if completed.returncode == 0 else str(completed.returncode))
            if completed.returncode != 0:
                raise MirrorControlError("设备输入执行失败，请重新连接后重试。")
            return completed

        argv = [self._adb_path, "-s", self._identifier, "shell", *command]
        try:
            completed = self._runner(
                argv,
                timeout=self._timeout,
                capture_output=True,
                text=True,
            )
        except subprocess.TimeoutExpired as exc:
            _debug_adb(label, started_at, "timeout")
            raise MirrorControlError("设备输入执行超时，请重试。") from exc
        except OSError as exc:
            _debug_adb(label, started_at, "oserror")
            raise MirrorControlError("无法执行 ADB 命令，请确认 ADB 已安装。") from exc
        returncode = getattr(completed, "returncode", None)
        _debug_adb(label, started_at, "ok" if returncode == 0 else str(returncode))
        if returncode != 0:
            raise MirrorControlError("设备输入执行失败，请重新连接后重试。")
        return completed


def _event_type(event: dict) -> str:
    if not isinstance(event, dict):
        raise MirrorControlError("设备输入事件不正确。")
    event_type = event.get("type")
    if not isinstance(event_type, str) or not event_type:
        raise MirrorControlError("设备输入事件不正确。")
    if event_type not in _KNOWN_EVENT_TYPES:
        raise MirrorControlError("不支持的输入事件。")
    return event_type


def _validate_size(width: int, height: int) -> None:
    for value in (width, height):
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise MirrorControlError("屏幕尺寸参数不正确。")


def _tap_commands(event: dict, width: int, height: int) -> list[list[str]]:
    x = _coordinate(event, "x")
    y = _coordinate(event, "y")
    return [["input", "tap", str(_pixel(x, width)), str(_pixel(y, height))]]


def _long_press_commands(event: dict, width: int, height: int) -> list[list[str]]:
    x = _coordinate(event, "x")
    y = _coordinate(event, "y")
    duration_ms = _long_press_duration_ms(event.get("durationMs"))
    pixel_x = str(_pixel(x, width))
    pixel_y = str(_pixel(y, height))
    # Android 没有单独的 long_press 命令；起止点相同的 swipe 就是按住。
    return [["input", "swipe", pixel_x, pixel_y, pixel_x, pixel_y, str(duration_ms)]]


def _swipe_commands(event: dict, width: int, height: int) -> list[list[str]]:
    from_x = _coordinate(event, "fromX")
    from_y = _coordinate(event, "fromY")
    to_x = _coordinate(event, "toX")
    to_y = _coordinate(event, "toY")
    duration_ms = _duration_ms(event.get("durationMs"))
    return [
        [
            "input",
            "swipe",
            str(_pixel(from_x, width)),
            str(_pixel(from_y, height)),
            str(_pixel(to_x, width)),
            str(_pixel(to_y, height)),
            str(duration_ms),
        ]
    ]


def _scroll_commands(event: dict, width: int, height: int) -> list[list[str]]:
    delta_x = _scroll_delta(event.get("deltaX", 0))
    delta_y = _scroll_delta(event.get("deltaY", 0))
    center_x = _pixel(0.5, width)
    center_y = _pixel(0.5, height)
    end_x = _scroll_endpoint(delta_x, width, center_x)
    end_y = _scroll_endpoint(delta_y, height, center_y)
    # 内容向上滚（deltaY>0，通常对应滚轮向下）时手指从下往上滑；
    # 内容向左滚（deltaX>0）时手指从右往左滑。
    return [
        [
            "input",
            "swipe",
            str(center_x),
            str(center_y),
            str(end_x),
            str(end_y),
            str(SCROLL_SWIPE_DURATION_MS),
        ]
    ]


def _key_commands(event: dict) -> list[list[str]]:
    key = event.get("key")
    if not isinstance(key, str) or not key:
        raise MirrorControlError("不支持的按键。")
    status_bar = STATUS_BAR_ACTIONS.get(key)
    if status_bar is not None:
        return [list(status_bar)]
    keycode = SUPPORTED_KEYS.get(key)
    if keycode is None:
        raise MirrorControlError("不支持的按键。")
    return [["input", "keyevent", keycode]]


def _text_commands(event: dict) -> list[list[str]]:
    text = event.get("text")
    if not isinstance(text, str):
        raise MirrorControlError("文字参数不正确。")
    if not text:
        raise MirrorControlError("请输入要发送的文字。")
    if len(text) > MAX_TEXT_LENGTH:
        raise MirrorControlError("输入文字不能超过 256 个字符。")
    escaped_chars: list[str] = []
    for char in text:
        if char == " ":
            escaped_chars.append("%s")
            continue
        codepoint = ord(char)
        if codepoint < 32 or codepoint == 127:
            raise MirrorControlError("文字不能包含换行或控制字符。")
        if codepoint > 126:
            raise MirrorControlError("暂不支持中文输入（可先配置 ADBKeyboard）。")
        if char in _SPECIAL_TEXT_CHARS:
            raise MirrorControlError("文字包含暂不支持的特殊字符。")
        escaped_chars.append(char)
    return [["input", "text", "".join(escaped_chars)]]


def _rotate_commands(event: dict, rotation: int | None) -> list[list[str]]:
    current = event.get("rotation", 0) if rotation is None else rotation
    if isinstance(current, bool) or not isinstance(current, int):
        raise MirrorControlError("旋转参数不正确。")
    if current not in (0, 1, 2, 3):
        raise MirrorControlError("旋转参数不正确。")
    next_rotation = (current + 1) % 4
    return [
        ["settings", "put", "system", "accelerometer_rotation", "0"],
        ["settings", "put", "system", "user_rotation", str(next_rotation)],
    ]


def _coordinate(event: dict, name: str) -> float:
    value = event.get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MirrorControlError("坐标参数不正确。")
    number = float(value)
    if not math.isfinite(number):
        raise MirrorControlError("坐标参数不正确。")
    return min(1.0, max(0.0, number))


def _long_press_duration_ms(value: object) -> int:
    if value is None:
        return DEFAULT_LONG_PRESS_DURATION_MS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MirrorControlError("长按时长不正确。")
    number = float(value)
    if not math.isfinite(number):
        raise MirrorControlError("长按时长不正确。")
    duration = _round_half_up(number)
    return min(
        MAX_LONG_PRESS_DURATION_MS,
        max(MIN_LONG_PRESS_DURATION_MS, duration),
    )


def _duration_ms(value: object) -> int:
    if value is None:
        return DEFAULT_SWIPE_DURATION_MS
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MirrorControlError("滑动时长不正确。")
    number = float(value)
    if not math.isfinite(number):
        raise MirrorControlError("滑动时长不正确。")
    duration = _round_half_up(number)
    return min(MAX_SWIPE_DURATION_MS, max(MIN_SWIPE_DURATION_MS, duration))


def _scroll_delta(value: object) -> float:
    if value is None:
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MirrorControlError("滚动参数不正确。")
    number = float(value)
    if not math.isfinite(number):
        raise MirrorControlError("滚动参数不正确。")
    return min(1.0, max(-1.0, number))


def _scroll_endpoint(delta: float, size: int, center: int) -> int:
    if delta == 0:
        return center
    offset = MAX_SCROLL_RATIO * size * abs(delta)
    endpoint = center - math.copysign(offset, delta)
    return _clamp_pixel(_round_half_up(endpoint), size)


def _pixel(value: float, size: int) -> int:
    return _clamp_pixel(_round_half_up(min(1.0, max(0.0, value)) * (size - 1)), size)


def _clamp_pixel(value: int, size: int) -> int:
    return min(size - 1, max(0, value))


def _round_half_up(value: float) -> int:
    if value >= 0:
        return int(math.floor(value + 0.5))
    return -int(math.floor(-value + 0.5))


def _stdout_text(completed: object) -> str:
    stdout = getattr(completed, "stdout", "")
    if isinstance(stdout, bytes):
        return stdout.decode("utf-8", "replace")
    if isinstance(stdout, str):
        return stdout
    return ""
