"""ADB Shell V2 二进制文件推送与 APK 流式安装客户端（纯 Python 标准库）。

通过直连 ADB Server（TCP 5037）的 ``shell,v2,raw:`` 服务完成文件推送和
单 APK 安装，避免 Windows 环境下 ``adb.exe push`` / ``adb.exe install``
子进程及标准 ``sync:``（``SEND``）协议导致的拦截、截断或空错误。

关键约束：
- 全双工并发读取远端 ``STDOUT``/``STDERR``/``EXIT``，避免大文件传输时双向
  死锁，并在远端提前报错关闭连接时仍能保留真实退出码与错误输出。
- 支持 ``CancelHandle`` 即时关闭底层 Socket，中断阻塞中的读写。
- 所有远端路径经 ``shlex.quote`` 转义；``/sdcard`` FUSE 目录推送时调用方应
  传 ``mode=None`` 禁用 ``chmod``。
"""
from __future__ import annotations

import hashlib
import os
import posixpath
import re
import secrets
import shlex
import shutil
import socket
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

SHELL_V2_ENV = "PMD_ANDROID_SHELL_V2"

SHELL_V2_STDIN = 0
SHELL_V2_STDOUT = 1
SHELL_V2_STDERR = 2
SHELL_V2_EXIT = 3
SHELL_V2_CLOSE_STDIN = 4
SHELL_V2_WINDOW_SIZE_CHANGE = 5

DEFAULT_CHUNK_SIZE = 32 * 1024
MAX_FRAME_PAYLOAD = 1024 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 5.0
IO_POLL_SECONDS = 0.5
CLEANUP_TIMEOUT_SECONDS = 5.0

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})
_WINDOWS_NAMES = frozenset({"nt", "win32", "windows"})

_DEVICE_UNAVAILABLE_MARKERS = (
    "offline",
    "unauthorized",
    "still authorizing",
    "no devices",
    "no device",
    "device not found",
)
_DEVICE_NOT_FOUND_RE = re.compile(r"\bdevice\b[^\r\n]*\bnot found\b", re.IGNORECASE)

_HIGH_PRIORITY_INSTALL_ERROR_MARKERS = (
    "failure [",
    "install_failed_",
    "install_parse_failed_",
    "install_canceled_by_user",
)
_LOW_PRIORITY_INSTALL_ERROR_MARKERS = (
    "error:",
    "exception",
    "unknown option",
    "not found",
    "can't find service",
)

# 业务/系统级安装失败绝不能回退到临时文件安装，否则会掩盖真实原因或加剧空间不足。
_NON_FALLBACK_INSTALL_MARKERS = (
    "install_failed_",
    "install_parse_failed_",
    "install_canceled_by_user",
    "failure [",
    "signatures do not match",
    "user restricted",
    "insufficient storage",
    "version downgrade",
)

# 仅在明确确认系统不支持 ``cmd package install -r -S`` 时才允许回退方案 B。
_TEMP_FALLBACK_INSTALL_MARKERS = (
    "cmd: not found",
    "cmd: inaccessible or not found",
    "unknown option",
    "unknown argument",
    "invalid option",
    "usage: pm",
    "package manager (package) commands:",
    "expected size",
    "invalid size",
)

_SHA256_LINE_RE = re.compile(r"^([0-9a-f]{64})(?:\s|$)")
_NO_SHA256SUM_MARKER = "PMD_NO_SHA256SUM"


def should_use_shell_v2(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """判断当前是否启用 Shell V2 传输（Windows 默认开启，环境变量可覆盖）。"""
    source_env = os.environ if env is None else env
    raw = str(source_env.get(SHELL_V2_ENV, "")).strip().lower()
    if raw in _TRUTHY_VALUES:
        return True
    if raw in _FALSY_VALUES:
        return False
    name = (os.name if platform_name is None else platform_name).strip().lower()
    return name in _WINDOWS_NAMES


def adb_server_host(env: Mapping[str, str] | None = None) -> str:
    """返回 ADB Server 主机名（复用 ANDROID_ADB_SERVER_HOST）。"""
    source_env = os.environ if env is None else env
    return str(source_env.get("ANDROID_ADB_SERVER_HOST", "")).strip() or "127.0.0.1"


def adb_server_port(env: Mapping[str, str] | None = None) -> int:
    """返回 ADB Server 端口（复用 ANDROID_ADB_SERVER_PORT）。"""
    source_env = os.environ if env is None else env
    raw = str(source_env.get("ANDROID_ADB_SERVER_PORT", "5037")).strip()
    try:
        port = int(raw)
    except (TypeError, ValueError):
        return 5037
    return port if 0 < port < 65536 else 5037


class AdbShellV2Error(RuntimeError):
    """ADB Shell V2 错误基类。"""


class AdbOperationCancelled(AdbShellV2Error):
    """操作被调用方取消或中断。"""


class AdbDeviceUnavailableError(AdbShellV2Error):
    """设备离线、未授权或未找到。"""


class AdbShellV2UnsupportedError(AdbShellV2Error):
    """目标设备或 adbd 不支持 ``shell_v2`` 协议。"""


class AdbTransportError(AdbShellV2Error):
    """ADB Server 连接或 Shell V2 帧传输错误。"""


class _AdbServiceRejectedError(AdbTransportError):
    """ADB Server 明确返回 FAIL 拒绝服务请求（与协议损坏/连接断开区分）。"""


class AdbShellCommandError(AdbShellV2Error):
    """远端 Shell 命令执行失败（保留退出码与截断后的输出）。"""

    def __init__(
        self,
        message: str,
        *,
        exit_code: int,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.exit_code = int(exit_code)
        self.stdout = stdout
        self.stderr = stderr


@dataclass(frozen=True)
class ShellResult:
    """一次 Shell V2 命令执行结果。"""

    exit_code: int
    stdout: bytes
    stderr: bytes
    stdout_truncated: bool = False
    stderr_truncated: bool = False


class CancelHandle:
    """线程安全的 Socket 取消句柄，用于即时打断阻塞中的读写。"""

    def __init__(self, cancel_event: threading.Event | None = None) -> None:
        self._cancel_event = cancel_event
        self._lock = threading.Lock()
        self._cancelled = False
        self._sockets: set[socket.socket] = set()

    @property
    def is_cancelled(self) -> bool:
        with self._lock:
            cancelled = self._cancelled
        return cancelled or (
            self._cancel_event is not None and self._cancel_event.is_set()
        )

    def check(self) -> None:
        if self.is_cancelled:
            raise AdbOperationCancelled("操作已取消。")

    def attach(self, sock: socket.socket) -> None:
        close_now = False
        with self._lock:
            if self._cancelled or (
                self._cancel_event is not None and self._cancel_event.is_set()
            ):
                self._cancelled = True
                close_now = True
            else:
                self._sockets.add(sock)
        if close_now:
            _close_socket_quietly(sock)
            raise AdbOperationCancelled("操作已取消。")

    def detach(self, sock: socket.socket) -> None:
        with self._lock:
            self._sockets.discard(sock)

    def close_sockets(self) -> None:
        """仅关闭当前登记的 Socket（例如超时清理），不置位取消标记或外部 Event。"""
        with self._lock:
            sockets = list(self._sockets)
            self._sockets.clear()
        for sock in sockets:
            _close_socket_quietly(sock)

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            sockets = list(self._sockets)
            self._sockets.clear()
        if self._cancel_event is not None:
            self._cancel_event.set()
        for sock in sockets:
            _close_socket_quietly(sock)


def _close_socket_quietly(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _is_device_unavailable_message(message: str) -> bool:
    text = (message or "").lower()
    if any(marker in text for marker in _DEVICE_UNAVAILABLE_MARKERS):
        return True
    return _DEVICE_NOT_FOUND_RE.search(text) is not None


def _extract_install_error(stdout: str, stderr: str) -> str:
    """优先提取高置信 Failure/错误行，避免被 Performing Streamed Install 或低优先级警告覆盖。"""
    stderr_lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    stdout_lines = [line.strip() for line in (stdout or "").splitlines() if line.strip()]
    for markers in (_HIGH_PRIORITY_INSTALL_ERROR_MARKERS, _LOW_PRIORITY_INSTALL_ERROR_MARKERS):
        for lines in (stderr_lines, stdout_lines):
            for line in reversed(lines):
                lower = line.lower()
                if any(marker in lower for marker in markers):
                    return line
    if stderr_lines:
        return stderr_lines[-1]
    filtered_stdout = [
        line for line in stdout_lines if line.lower() != "performing streamed install"
    ]
    if filtered_stdout:
        return filtered_stdout[-1]
    return stdout_lines[-1] if stdout_lines else ""


def _remaining_timeout(deadline: float, cancel_handle: CancelHandle) -> float:
    cancel_handle.check()
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("ADB Shell V2 操作超时。")
    return remaining


def _last_nonempty_line(*texts: str) -> str:
    for text in texts:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        if lines:
            return lines[-1]
    return ""


class _HashingReader:
    """流式读取文件时同步计算 SHA-256，避免对大文件二次读盘。"""

    def __init__(self, source: BinaryIO) -> None:
        self._source = source
        self._digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        chunk = self._source.read(size)
        if chunk:
            self._digest.update(chunk)
        return chunk

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _append_bounded(
    target: bytearray,
    payload: bytes,
    limit: int,
) -> bool:
    """追加数据但不超过上限，返回是否发生截断。"""
    if not payload:
        return False
    remaining = limit - len(target)
    if remaining <= 0:
        return True
    if len(payload) <= remaining:
        target.extend(payload)
        return False
    target.extend(payload[:remaining])
    return True


def _validate_remote_path(remote_path: str) -> str:
    if (
        not isinstance(remote_path, str)
        or not remote_path
        or not remote_path.startswith("/")
        or "\x00" in remote_path
        or "\r" in remote_path
        or "\n" in remote_path
    ):
        raise ValueError("远端路径不合法，必须是以 / 开头的单行绝对路径。")
    if remote_path.endswith("/"):
        raise ValueError("远端路径必须是文件路径，不能以 / 结尾。")
    if posixpath.basename(remote_path) in {".", ".."}:
        raise ValueError("远端路径不能指向目录 . 或 ..。")
    return remote_path


def _is_command_success(result: ShellResult) -> bool:
    if result.exit_code != 0:
        return False
    stdout = result.stdout.decode("utf-8", errors="replace")
    return any(line.strip().lower() == "success" for line in stdout.splitlines())


def _should_fallback_to_temp_install(
    exit_code: int,
    stdout: str,
    stderr: str,
) -> bool:
    """仅当明确确认设备不支持流式安装参数时返回 True；业务错误绝不回退。"""
    combined = f"{stdout}\n{stderr}".lower()
    if any(marker in combined for marker in _NON_FALLBACK_INSTALL_MARKERS):
        return False
    if exit_code == 127:
        return True
    return any(marker in combined for marker in _TEMP_FALLBACK_INSTALL_MARKERS)


class ShellV2Client:
    """通过 ADB Server TCP 5037 执行全双工 ``shell,v2,raw:`` 命令的客户端。"""

    def __init__(
        self,
        serial: str,
        *,
        host: str | None = None,
        port: int | None = None,
        timeout: float = 120.0,
        adb_path: str | None = None,
    ) -> None:
        if not isinstance(serial, str) or not serial.strip():
            raise ValueError("设备序列号不能为空。")
        self.serial = serial
        self.host = adb_server_host() if host is None else host
        self.port = adb_server_port() if port is None else int(port)
        self.timeout = float(timeout)
        self.adb_path = adb_path

    def _resolve_adb_executable(self) -> str | None:
        if not self.adb_path:
            return None
        if Path(self.adb_path).is_file():
            return self.adb_path
        return shutil.which(self.adb_path)

    def _start_adb_server(self, deadline: float, cancel_handle: CancelHandle) -> bool:
        executable = self._resolve_adb_executable()
        if not executable:
            return False
        remaining = min(10.0, _remaining_timeout(deadline, cancel_handle))
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        )
        try:
            proc = subprocess.Popen(
                [executable, "start-server"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError:
            return False
        end = time.monotonic() + remaining
        try:
            while proc.poll() is None:
                cancel_handle.check()
                if time.monotonic() >= end:
                    raise TimeoutError("启动 ADB Server 超时。")
                time.sleep(0.05)
            return proc.returncode == 0
        except BaseException as exc:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
            if isinstance(exc, Exception) and not isinstance(
                exc, (AdbOperationCancelled, TimeoutError)
            ):
                return False
            raise

    def _connect(
        self,
        deadline: float,
        cancel_handle: CancelHandle,
        *,
        allow_start_server: bool = True,
    ) -> socket.socket:
        last_error: OSError | None = None
        for attempt in range(2):
            remaining = _remaining_timeout(deadline, cancel_handle)
            connect_timeout = min(CONNECT_TIMEOUT_SECONDS, remaining)
            try:
                sock = socket.create_connection(
                    (self.host, self.port),
                    timeout=connect_timeout,
                )
                sock.settimeout(IO_POLL_SECONDS)
                return sock
            except ConnectionRefusedError as exc:
                last_error = exc
                if attempt == 0 and allow_start_server:
                    if self._start_adb_server(deadline, cancel_handle):
                        continue
                break
            except TimeoutError:
                raise
            except OSError as exc:
                last_error = exc
                break
        raise AdbTransportError(
            f"无法连接 ADB Server（{self.host}:{self.port}）：{last_error or '连接失败'}"
        ) from last_error

    def _send_all(
        self,
        sock: socket.socket,
        data: bytes,
        deadline: float,
        cancel_handle: CancelHandle,
        stop_event: threading.Event | None = None,
    ) -> bool:
        """发送完整字节缓冲；若 stop_event 在完成前被置位则返回 False。"""
        view = memoryview(data)
        sent = 0
        total = len(view)
        while sent < total:
            cancel_handle.check()
            if stop_event is not None and stop_event.is_set():
                return False
            if time.monotonic() >= deadline:
                raise TimeoutError("ADB Shell V2 写入超时。")
            try:
                written = sock.send(view[sent:])
            except socket.timeout:
                continue
            if written <= 0:
                raise ConnectionError("ADB 连接提前关闭。")
            sent += written
        return True

    def _read_exact(
        self,
        sock: socket.socket,
        size: int,
        deadline: float,
        cancel_handle: CancelHandle,
    ) -> bytes:
        if size == 0:
            return b""
        data = bytearray()
        while len(data) < size:
            cancel_handle.check()
            if time.monotonic() >= deadline:
                raise TimeoutError("ADB Shell V2 读取超时。")
            try:
                chunk = sock.recv(size - len(data))
            except socket.timeout:
                continue
            if not chunk:
                raise EOFError("ADB 连接提前关闭。")
            data.extend(chunk)
        return bytes(data)

    def _request(
        self,
        sock: socket.socket,
        service: str,
        deadline: float,
        cancel_handle: CancelHandle,
        *,
        classify_unavailable: bool = True,
    ) -> None:
        payload = service.encode("utf-8")
        if len(payload) > 0xFFFF:
            raise ValueError("ADB 服务请求过长。")
        header = f"{len(payload):04x}".encode("ascii")
        self._send_all(sock, header + payload, deadline, cancel_handle)
        status = self._read_exact(sock, 4, deadline, cancel_handle)
        if status == b"OKAY":
            return
        if status == b"FAIL":
            raw_length = self._read_exact(sock, 4, deadline, cancel_handle)
            try:
                length = int(raw_length, 16)
            except ValueError as exc:
                raise AdbTransportError(
                    f"ADB 错误长度头无效：{raw_length!r}"
                ) from exc
            if length < 0 or length > MAX_FRAME_PAYLOAD:
                raise AdbTransportError(f"ADB 错误响应过长：{length}")
            error_bytes = self._read_exact(sock, length, deadline, cancel_handle)
            message = error_bytes.decode("utf-8", errors="replace")
            if classify_unavailable and _is_device_unavailable_message(message):
                raise AdbDeviceUnavailableError(message or "Android 设备不可用。")
            raise _AdbServiceRejectedError(message or "ADB 服务请求被拒绝。")
        raise AdbTransportError(f"ADB 响应异常：{status!r}")

    def _send_frame(
        self,
        sock: socket.socket,
        frame_type: int,
        data: bytes,
        deadline: float,
        cancel_handle: CancelHandle,
        stop_event: threading.Event | None = None,
    ) -> bool:
        header = struct.pack("<BI", frame_type, len(data))
        if not self._send_all(sock, header, deadline, cancel_handle, stop_event):
            return False
        if not data:
            return True
        return self._send_all(sock, data, deadline, cancel_handle, stop_event)

    def _probe_supports_shell_v2(
        self,
        deadline: float,
        cancel_handle: CancelHandle,
    ) -> bool | None:
        """仅在 ``shell,v2,raw:`` 返回 FAIL 时查询设备特性以区分不支持 vs 其它故障。"""
        sock: socket.socket | None = None
        try:
            sock = self._connect(deadline, cancel_handle, allow_start_server=False)
            cancel_handle.attach(sock)
            self._request(
                sock,
                f"host-serial:{self.serial}:features",
                deadline,
                cancel_handle,
            )
            raw_length = self._read_exact(sock, 4, deadline, cancel_handle)
            length = int(raw_length, 16)
            if length < 0 or length > MAX_FRAME_PAYLOAD:
                return None
            features_bytes = self._read_exact(sock, length, deadline, cancel_handle)
            features = {
                item.strip()
                for item in features_bytes.decode("utf-8", errors="replace").split(",")
                if item.strip()
            }
            return "shell_v2" in features
        except AdbOperationCancelled:
            raise
        except Exception:  # noqa: BLE001 - 探测失败时保留原始错误
            return None
        finally:
            if sock is not None:
                cancel_handle.detach(sock)
                _close_socket_quietly(sock)

    def stream_to_shell(
        self,
        command: str,
        source: BinaryIO | None = None,
        *,
        timeout: float | None = None,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        cancel_event: threading.Event | None = None,
        cancel_handle: CancelHandle | None = None,
        on_progress: Callable[[int], None] | None = None,
        allow_start_server: bool = True,
    ) -> ShellResult:
        """全双工执行 Shell V2 命令并可选流式写入 ``source`` 至远端 STDIN。"""
        if not isinstance(command, str) or not command:
            raise ValueError("Shell V2 命令不能为空。")
        if chunk_size <= 0 or chunk_size > MAX_FRAME_PAYLOAD:
            raise ValueError("Shell V2 分块大小超出合法范围。")
        effective_timeout = self.timeout if timeout is None else float(timeout)
        if effective_timeout <= 0:
            raise ValueError("Shell V2 超时时间必须大于 0。")
        handle = cancel_handle if cancel_handle is not None else CancelHandle(cancel_event)
        deadline = time.monotonic() + effective_timeout
        handle.check()

        sock: socket.socket | None = None
        reader_thread: threading.Thread | None = None
        reader_done = threading.Event()
        stdout = bytearray()
        stderr = bytearray()
        state: dict[str, object] = {
            "exit_code": None,
            "stdout_truncated": False,
            "stderr_truncated": False,
            "reader_error": None,
        }
        write_error: BaseException | None = None
        timed_out = False

        try:
            sock = self._connect(
                deadline,
                handle,
                allow_start_server=allow_start_server,
            )
            handle.attach(sock)
            if effective_timeout < IO_POLL_SECONDS:
                sock.settimeout(max(0.05, effective_timeout))
            try:
                self._request(sock, f"host:transport:{self.serial}", deadline, handle)
            except TimeoutError:
                raise
            except (EOFError, OSError) as exc:
                raise AdbTransportError(f"选择 Android 设备失败：{exc}") from exc
            try:
                self._request(
                    sock,
                    f"shell,v2,raw:{command}",
                    deadline,
                    handle,
                    classify_unavailable=False,
                )
            except TimeoutError:
                raise
            except _AdbServiceRejectedError as exc:
                if _is_device_unavailable_message(str(exc)):
                    raise AdbDeviceUnavailableError(str(exc)) from exc
                supported = self._probe_supports_shell_v2(deadline, handle)
                if supported is False:
                    raise AdbShellV2UnsupportedError(
                        "设备不支持 ADB Shell V2 协议。"
                    ) from exc
                raise
            except (EOFError, OSError) as exc:
                raise AdbTransportError(f"启动 Shell V2 服务失败：{exc}") from exc

            assert sock is not None
            active_sock = sock

            def _reader() -> None:
                try:
                    while True:
                        header = self._read_exact(active_sock, 5, deadline, handle)
                        frame_type, length = struct.unpack("<BI", header)
                        if length > MAX_FRAME_PAYLOAD:
                            raise AdbTransportError(f"异常 Shell V2 数据帧长度：{length}")
                        payload = self._read_exact(active_sock, length, deadline, handle)
                        if frame_type == SHELL_V2_STDOUT:
                            if _append_bounded(stdout, payload, MAX_OUTPUT_BYTES):
                                state["stdout_truncated"] = True
                        elif frame_type == SHELL_V2_STDERR:
                            if _append_bounded(stderr, payload, MAX_OUTPUT_BYTES):
                                state["stderr_truncated"] = True
                        elif frame_type == SHELL_V2_EXIT:
                            if len(payload) != 1:
                                raise AdbTransportError(
                                    f"无效 Shell V2 退出码载荷长度：{len(payload)}"
                                )
                            state["exit_code"] = payload[0]
                            return
                        elif frame_type == SHELL_V2_WINDOW_SIZE_CHANGE:
                            continue
                        else:
                            raise AdbTransportError(f"未知 Shell V2 数据帧类型：{frame_type}")
                except BaseException as exc:  # noqa: BLE001 - 交由主线程统一判定
                    state["reader_error"] = exc
                finally:
                    reader_done.set()

            reader_thread = threading.Thread(
                target=_reader,
                name="pmd-adb-shell-v2-read",
                daemon=True,
            )
            reader_thread.start()

            bytes_sent = 0
            try:
                if source is not None:
                    while not reader_done.is_set():
                        handle.check()
                        if time.monotonic() >= deadline:
                            timed_out = True
                            break
                        try:
                            chunk = source.read(chunk_size)
                        except OSError:
                            # 本地文件 I/O 错误必须立即中断远端连接并抛出，不能当作
                            # Socket BrokenPipe 等待远端退出直到 600 秒超时。
                            handle.close_sockets()
                            raise
                        if not chunk:
                            break
                        try:
                            sent_ok = self._send_frame(
                                active_sock,
                                SHELL_V2_STDIN,
                                chunk,
                                deadline,
                                handle,
                                stop_event=reader_done,
                            )
                        except OSError as exc:
                            write_error = exc
                            break
                        if not sent_ok:
                            break
                        bytes_sent += len(chunk)
                        if on_progress is not None:
                            on_progress(bytes_sent)
                if not timed_out and not reader_done.is_set() and write_error is None:
                    handle.check()
                    try:
                        self._send_frame(
                            active_sock,
                            SHELL_V2_CLOSE_STDIN,
                            b"",
                            deadline,
                            handle,
                            stop_event=reader_done,
                        )
                    except OSError as exc:
                        write_error = exc
            except TimeoutError:
                timed_out = True
            except AdbOperationCancelled:
                handle.cancel()

            if timed_out:
                # 超时只关闭当前连接唤醒 reader，绝不能置位调用方的 cancel_event。
                handle.close_sockets()
            else:
                while reader_thread.is_alive():
                    if handle.is_cancelled:
                        handle.cancel()
                        break
                    if time.monotonic() >= deadline:
                        timed_out = True
                        handle.close_sockets()
                        break
                    reader_thread.join(timeout=0.2)

            if reader_thread.is_alive():
                reader_thread.join(timeout=1.0)

            exit_code = state["exit_code"]
            if handle.is_cancelled:
                raise AdbOperationCancelled("操作已取消。")
            if isinstance(exit_code, int):
                return ShellResult(
                    exit_code=exit_code,
                    stdout=bytes(stdout),
                    stderr=bytes(stderr),
                    stdout_truncated=bool(state["stdout_truncated"]),
                    stderr_truncated=bool(state["stderr_truncated"]),
                )
            if timed_out or isinstance(state["reader_error"], TimeoutError):
                raise TimeoutError("ADB Shell V2 操作超时。")
            reader_error = state["reader_error"]
            if isinstance(reader_error, AdbOperationCancelled):
                raise reader_error
            if isinstance(reader_error, AdbShellV2Error):
                raise reader_error
            if isinstance(reader_error, BaseException):
                raise AdbTransportError(
                    f"ADB Shell V2 通道中断：{reader_error}"
                ) from reader_error
            if write_error is not None:
                raise AdbTransportError(
                    f"ADB Shell V2 写入失败：{write_error}"
                ) from write_error
            raise AdbTransportError("ADB Shell V2 连接提前关闭，未收到退出码。")
        finally:
            if sock is not None:
                handle.detach(sock)
                _close_socket_quietly(sock)
            if reader_thread is not None and reader_thread.is_alive():
                reader_thread.join(timeout=0.5)

    def run_command(
        self,
        command: str,
        *,
        timeout: float | None = None,
        cancel_event: threading.Event | None = None,
        cancel_handle: CancelHandle | None = None,
        allow_start_server: bool = True,
    ) -> ShellResult:
        """执行不带 STDIN 文件流的 Shell V2 命令。"""
        return self.stream_to_shell(
            command,
            None,
            timeout=timeout,
            cancel_event=cancel_event,
            cancel_handle=cancel_handle,
            allow_start_server=allow_start_server,
        )


def _build_push_command(
    *,
    remote_path: str,
    expected_size: int,
    mode: int | None,
    atomic: bool,
    verify_size: bool,
) -> str:
    q_dst = shlex.quote(remote_path)
    if atomic:
        parent = posixpath.dirname(remote_path) or "/"
        tmp_path = posixpath.join(parent, f".pmd-tmp-{secrets.token_hex(8)}")
        q_tmp = shlex.quote(tmp_path)
        steps = [f"cat > {q_tmp}"]
        if verify_size:
            steps.append(
                f'[ "$(stat -c %s {q_tmp} 2>/dev/null || wc -c < {q_tmp})" -eq {expected_size} ]'
            )
        if mode is not None:
            steps.append(f"chmod {mode:04o} {q_tmp}")
        steps.append(f"mv -f {q_tmp} {q_dst}")
        return f'({(" && ".join(steps))}) || {{ rc=$?; rm -f {q_tmp}; exit "$rc"; }}'
    steps = [f"cat > {q_dst}"]
    if verify_size:
        steps.append(
            f'[ "$(stat -c %s {q_dst} 2>/dev/null || wc -c < {q_dst})" -eq {expected_size} ]'
        )
    if mode is not None:
        steps.append(f"chmod {mode:04o} {q_dst}")
    return " && ".join(steps)


def _cleanup_remote_file(
    client: ShellV2Client,
    q_dst: str,
) -> None:
    try:
        client.run_command(
            f"rm -f {q_dst}",
            timeout=CLEANUP_TIMEOUT_SECONDS,
            allow_start_server=False,
        )
    except Exception:  # noqa: BLE001 - 清理失败不覆盖原始错误
        pass


def _verify_remote_sha256(
    client: ShellV2Client,
    *,
    remote_path: str,
    expected_sha256: str,
    timeout: float,
    cancel_event: threading.Event | None,
    cancel_handle: CancelHandle | None,
    cleanup_on_failure: bool = True,
) -> None:
    q_dst = shlex.quote(remote_path)
    command = (
        f"if command -v sha256sum >/dev/null 2>&1; then "
        f"sha256sum {q_dst}; "
        f"else echo {_NO_SHA256SUM_MARKER}; fi"
    )
    try:
        result = client.run_command(
            command,
            timeout=timeout,
            cancel_event=cancel_event,
            cancel_handle=cancel_handle,
        )
    except Exception:
        if cleanup_on_failure:
            _cleanup_remote_file(client, q_dst)
        raise
    stdout = result.stdout.decode("utf-8", errors="replace").strip()
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    if result.exit_code != 0:
        if cleanup_on_failure:
            _cleanup_remote_file(client, q_dst)
        raise AdbShellCommandError(
            stderr or stdout or "远端 SHA-256 校验命令失败。",
            exit_code=result.exit_code,
            stdout=stdout,
            stderr=stderr,
        )
    if _NO_SHA256SUM_MARKER in stdout.splitlines():
        return
    remote_hash = ""
    for line in stdout.splitlines():
        match = _SHA256_LINE_RE.match(line.strip().lower())
        if match is not None:
            remote_hash = match.group(1)
            break
    if remote_hash != expected_sha256.lower():
        if cleanup_on_failure:
            _cleanup_remote_file(client, q_dst)
        raise AdbShellCommandError(
            "远端文件 SHA-256 校验不一致。",
            exit_code=1,
            stdout=stdout,
            stderr=stderr,
        )


def push_file(
    *,
    serial: str,
    local_path: Path | str,
    remote_path: str,
    timeout: float = 30.0,
    adb_path: str | None = None,
    mode: int | None = 0o644,
    atomic: bool = True,
    verify_size: bool = True,
    verify_sha256: bool = False,
    cancel_event: threading.Event | None = None,
    cancel_handle: CancelHandle | None = None,
    host: str | None = None,
    port: int | None = None,
    client: ShellV2Client | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> int:
    """通过 Shell V2 ``cat`` 将本地文件原子推送到 Android 设备，返回写入字节数。"""
    remote_path = _validate_remote_path(remote_path)
    if mode is not None and (
        isinstance(mode, bool) or not isinstance(mode, int) or not (0 <= mode <= 0o7777)
    ):
        raise ValueError("文件权限位 mode 必须在 0000 到 7777 之间。")
    source_path = Path(local_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"本地文件不存在：{source_path}")
    handle = cancel_handle if cancel_handle is not None else CancelHandle(cancel_event)
    handle.check()
    deadline = time.monotonic() + float(timeout)
    active_client = (
        client
        if client is not None
        else ShellV2Client(
            serial=serial,
            host=host,
            port=port,
            timeout=timeout,
            adb_path=adb_path,
        )
    )
    with source_path.open("rb") as raw_source:
        expected_size = os.fstat(raw_source.fileno()).st_size
        command = _build_push_command(
            remote_path=remote_path,
            expected_size=expected_size,
            mode=mode,
            atomic=atomic,
            verify_size=verify_size,
        )
        reader: BinaryIO | _HashingReader = (
            _HashingReader(raw_source) if verify_sha256 else raw_source
        )
        remaining = _remaining_timeout(deadline, handle)
        result = active_client.stream_to_shell(
            command,
            reader,  # type: ignore[arg-type]
            timeout=remaining,
            cancel_event=cancel_event,
            cancel_handle=handle,
            on_progress=on_progress,
        )
        local_sha256 = reader.hexdigest() if isinstance(reader, _HashingReader) else ""
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    if result.exit_code != 0:
        detail = _last_nonempty_line(stderr, stdout) or f"退出码 {result.exit_code}"
        raise AdbShellCommandError(
            detail,
            exit_code=result.exit_code,
            stdout=stdout,
            stderr=stderr,
        )
    if verify_sha256:
        remaining = _remaining_timeout(deadline, handle)
        _verify_remote_sha256(
            active_client,
            remote_path=remote_path,
            expected_sha256=local_sha256,
            timeout=remaining,
            cancel_event=cancel_event,
            cancel_handle=handle,
        )
    return expected_size


def _cleanup_remote_apk(
    *,
    serial: str,
    remote_apk: str,
    host: str | None,
    port: int | None,
    adb_path: str | None,
    provided_client: ShellV2Client | None,
) -> None:
    try:
        target = (
            provided_client
            if provided_client is not None
            else ShellV2Client(
                serial=serial,
                host=host,
                port=port,
                timeout=CLEANUP_TIMEOUT_SECONDS,
                adb_path=adb_path,
            )
        )
        target.run_command(
            f"rm -f {shlex.quote(remote_apk)}",
            timeout=CLEANUP_TIMEOUT_SECONDS,
            allow_start_server=False,
        )
    except Exception:  # noqa: BLE001 - 清理失败不覆盖原始错误
        pass


def install_apk(
    *,
    serial: str,
    apk_path: Path | str,
    timeout: float = 600.0,
    adb_path: str | None = None,
    allow_temp_fallback: bool = True,
    cancel_event: threading.Event | None = None,
    cancel_handle: CancelHandle | None = None,
    host: str | None = None,
    port: int | None = None,
    client: ShellV2Client | None = None,
    on_progress: Callable[[int], None] | None = None,
) -> None:
    """通过 Shell V2 安装单 APK：首选流式安装，仅明确不兼容时回退临时文件安装。"""
    path = Path(apk_path)
    if not path.is_file():
        raise ValueError("请选择有效的 .apk 安装包。")
    handle = cancel_handle if cancel_handle is not None else CancelHandle(cancel_event)
    handle.check()
    deadline = time.monotonic() + float(timeout)
    active_client = (
        client
        if client is not None
        else ShellV2Client(
            serial=serial,
            host=host,
            port=port,
            timeout=timeout,
            adb_path=adb_path,
        )
    )
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size
        if size <= 0:
            raise ValueError("APK 文件为空。")
        # Android 10+ AOSP：指定 -S 且无文件路径时直接读 STDIN，省略末尾 '-'。
        command = f"cmd package install -r -S {size}"
        remaining = _remaining_timeout(deadline, handle)
        result = active_client.stream_to_shell(
            command,
            source,
            timeout=remaining,
            cancel_event=cancel_event,
            cancel_handle=handle,
            on_progress=on_progress,
        )

    if _is_command_success(result):
        return
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    if not (
        allow_temp_fallback
        and _should_fallback_to_temp_install(result.exit_code, stdout, stderr)
    ):
        detail = _extract_install_error(stdout, stderr) or "ADB 未返回安装结果。"
        raise AdbShellCommandError(
            detail,
            exit_code=result.exit_code,
            stdout=stdout,
            stderr=stderr,
        )

    # 方案 B：同样完全不依赖 sync: 协议；权限位固定 0644 供 system_server 读取。
    remote_apk = f"/data/local/tmp/pmd-apk-{secrets.token_hex(8)}.apk"
    try:
        remaining = _remaining_timeout(deadline, handle)
        push_file(
            serial=serial,
            local_path=path,
            remote_path=remote_apk,
            timeout=remaining,
            adb_path=adb_path,
            mode=0o644,
            atomic=True,
            verify_size=True,
            verify_sha256=True,
            cancel_event=cancel_event,
            cancel_handle=handle,
            host=active_client.host,
            port=active_client.port,
            client=active_client,
            on_progress=on_progress,
        )
        remaining = _remaining_timeout(deadline, handle)
        pm_result = active_client.run_command(
            f"pm install -r {shlex.quote(remote_apk)}",
            timeout=remaining,
            cancel_event=cancel_event,
            cancel_handle=handle,
        )
    finally:
        _cleanup_remote_apk(
            serial=serial,
            remote_apk=remote_apk,
            host=active_client.host,
            port=active_client.port,
            adb_path=active_client.adb_path,
            provided_client=client,
        )

    if _is_command_success(pm_result):
        return
    pm_stdout = pm_result.stdout.decode("utf-8", errors="replace")
    pm_stderr = pm_result.stderr.decode("utf-8", errors="replace")
    detail = _extract_install_error(pm_stdout, pm_stderr) or "ADB 未返回安装结果。"
    raise AdbShellCommandError(
        detail,
        exit_code=pm_result.exit_code,
        stdout=pm_stdout,
        stderr=pm_stderr,
    )
