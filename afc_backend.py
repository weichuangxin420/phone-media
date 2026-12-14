from __future__ import annotations

import ctypes
import ctypes.util
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path


_SUBPROCESS_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if platform.system() == "Windows"
    else 0
)


class AfcError(RuntimeError):
    pass


# 连接诊断钩子：桌面端 sidecar 注入一个轻量回调，把 idevice_id / ideviceinfo
# 这类子进程探测的返回码、耗时和是否为空写进连接日志，用于区分「USB/usbmuxd
# 层掉线」与「应用层 AFC 会话失败」。回调可选，未注入时行为完全不变。
_DIAGNOSTIC_LOGGER = None
# idevice_id 看不到设备是常态（每 2 秒轮询一次）。空结果和失败返回码都在
# 首次、每 60 秒或设备重新出现时写日志，避免 1MB 连接日志在十几分钟内被刷掉；
# 中间的探测次数累计到下一行 repeats= 里，仍能判断轮询是否还在跑。
_IDEVICE_EMPTY_LOG_INTERVAL_SECONDS = 60.0
_IDEVICE_EMPTY = False
_IDEVICE_EMPTY_REPEATS = 0
_IDEVICE_EMPTY_LOG_AT = 0.0
# 上面三个状态由本锁保护：设备探测跑在多个线程里，并发轮询不能把节流窗口
# 和 repeats 计数改乱（否则同一秒可能出现两行诊断，或计数丢失）。
_IDEVICE_STATE_LOCK = threading.Lock()
# 日志里绝不能出现完整设备 UDID，也不记录媒体文件名。
_DEVICE_ID_PATTERN = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16,}|[0-9A-Fa-f]{40,}")
_MEDIA_NAME_PATTERN = re.compile(
    r"[^\s/：（）]+\.(?:jpe?g|png|heic|heif|dng|mov|mp4|m4v|avi|mkv|webm|3gp)",
    re.IGNORECASE,
)


def set_diagnostic_logger(logger) -> None:
    """设置连接诊断回调（接收已脱敏的单行文本）；传 None 关闭。"""
    global _DIAGNOSTIC_LOGGER
    _DIAGNOSTIC_LOGGER = logger


def _sanitize_diagnostic(text: str, limit: int = 200) -> str:
    """压平换行、去掉设备 ID 与媒体文件名，限制长度。"""
    flat = " ".join(str(text).split())
    flat = _DEVICE_ID_PATTERN.sub("<device>", flat)
    flat = _MEDIA_NAME_PATTERN.sub("<media>", flat)
    return flat[:limit]


def _diagnose(message: str) -> None:
    logger = _DIAGNOSTIC_LOGGER
    if logger is None:
        return
    try:
        logger(_sanitize_diagnostic(message))
    except Exception:  # noqa: BLE001 - 诊断失败绝不影响设备探测
        pass


def _apple_mobile_device_service_status() -> str:
    """Windows 上读一次 Apple Mobile Device 服务状态；其他平台返回空串。

    只在 idevice_id 空结果实际写日志时调用（约每 60 秒一次），避免每次设备
    轮询都启动 sc.exe。状态用于区分「没插 iPhone」与「服务没起来」。
    """
    if platform.system() != "Windows":
        return ""
    try:
        result = subprocess.run(
            ["sc", "query", "Apple Mobile Device Service"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3,
            check=False,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
    except (OSError, subprocess.SubprocessError):
        return "appleService=unknown"
    if result.returncode != 0:
        return "appleService=missing"
    output = (result.stdout or "").upper()
    if "RUNNING" in output:
        return "appleService=running"
    if "STOPPED" in output:
        return "appleService=stopped"
    return "appleService=unknown"


def _darwin_library_directories(
    project_root: Path,
    interpreter_bins: list[Path],
    executable_prefix: Path | None,
) -> list[Path | None]:
    """按稳定性排列 macOS 的 libimobiledevice 搜索目录。"""
    return [
        project_root / "bin",
        *interpreter_bins,
        Path("/opt/homebrew/opt/libimobiledevice/lib"),
        Path("/usr/local/opt/libimobiledevice/lib"),
        executable_prefix / "lib" if executable_prefix else None,
    ]


class AfcClient:
    """Small read-only wrapper around libimobiledevice's AFC service."""

    _AFC_FOPEN_RDONLY = 1
    _IDEVICE_LOOKUP_USBMUX = 1 << 1

    def __init__(
        self,
        library_path: str | None = None,
        device_id: str | None = None,
    ) -> None:
        resolved_library = library_path or self.find_library()
        self.device_id = device_id
        self._session_started = time.monotonic()
        self._opened = False
        self._closed = False
        self._dll_directory = None
        if platform.system() == "Windows" and hasattr(os, "add_dll_directory"):
            self._dll_directory = os.add_dll_directory(
                str(Path(resolved_library).resolve().parent)
            )
        self._library = ctypes.CDLL(resolved_library)
        self._device = ctypes.c_void_p()
        self._client = ctypes.c_void_p()
        self._configure_api()

        result = self._library.idevice_new_with_options(
            ctypes.byref(self._device),
            device_id.encode("utf-8") if device_id else None,
            self._IDEVICE_LOOKUP_USBMUX,
        )
        if result != 0 or not self._device:
            _diagnose(
                "afc session open failed stage=usbmux ms=%.0f"
                % ((time.monotonic() - self._session_started) * 1000,)
            )
            self.close()
            raise AfcError("没有发现通过 USB 连接的 iPhone。")

        result = self._library.afc_client_start_service(
            self._device, ctypes.byref(self._client), b"iphone-media-desktop"
        )
        if result != 0 or not self._client:
            _diagnose(
                "afc session open failed stage=service ms=%.0f"
                % ((time.monotonic() - self._session_started) * 1000,)
            )
            self.close()
            raise AfcError(
                "iPhone 已连接，但 AFC 媒体服务无法启动。请解锁手机并确认信任这台电脑。"
            )
        self._opened = True
        _diagnose(
            "afc session open ok ms=%.0f"
            % ((time.monotonic() - self._session_started) * 1000,)
        )

    @staticmethod
    def find_library() -> str:
        configured = os.environ.get("IPHONE_MEDIA_LIBIMOBILEDEVICE")
        executable = shutil.which("afcclient")
        executable_prefix = Path(executable).resolve().parent.parent if executable else None
        project_root = Path(__file__).resolve().parent
        # Windows 安装包把 Provider 放在 resources/、AFC DLL 放在
        # resources/bin，Python runtime 在 resources/app/runtime；旧布局则把
        # DLL 放在 resources/app/bin。除了 __file__ 推导出的目录，再从解释器
        # 位置向上回退，避免 Provider 被复制到别处后只能靠 PATH。
        interpreter = Path(sys.executable).resolve()
        interpreter_bins = [
            interpreter.parent / "bin",
            interpreter.parent.parent / "bin",
            interpreter.parent.parent.parent / "bin",
        ]
        system = platform.system()

        if system == "Darwin":
            names = ("libimobiledevice-1.0.dylib", "libimobiledevice-1.0.6.dylib")
            # 优先使用 Homebrew 的稳定 opt 路径，再回退到 PATH 中工具所在
            # 前缀。旧安装包的 runtime.json 可能把 PATH 指向 Cellar 的某个
            # 版本；brew 升级后该版本依赖的 libplist 会消失，直接加载会失败。
            directories = _darwin_library_directories(
                project_root, interpreter_bins, executable_prefix
            )
        elif system == "Windows":
            names = ("libimobiledevice-1.0.dll", "libimobiledevice.dll")
            directories = [
                project_root / "bin",
                *interpreter_bins,
                executable_prefix / "bin" if executable_prefix else None,
            ]
        else:
            names = ("libimobiledevice-1.0.so", "libimobiledevice-1.0.so.6")
            directories = [
                project_root / "bin",
                *interpreter_bins,
                executable_prefix / "lib" if executable_prefix else None,
            ]

        candidates: list[Path] = []
        if configured:
            candidates.append(Path(configured))
        for directory in directories:
            if directory:
                candidates.extend(directory / name for name in names)
        for candidate in candidates:
            if candidate.exists():
                return str(candidate)

        detected = ctypes.util.find_library("imobiledevice-1.0") or ctypes.util.find_library("imobiledevice")
        if detected:
            return detected
        raise AfcError(
            "缺少 libimobiledevice。macOS 请执行 brew install libimobiledevice；"
            "Windows 请重新解压完整应用包。"
        )

    def _configure_api(self) -> None:
        library = self._library
        library.idevice_new_with_options.argtypes = [
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        library.idevice_new_with_options.restype = ctypes.c_int
        library.idevice_free.argtypes = [ctypes.c_void_p]
        library.idevice_free.restype = ctypes.c_int
        library.afc_client_start_service.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_char_p,
        ]
        library.afc_client_start_service.restype = ctypes.c_int
        library.afc_client_free.argtypes = [ctypes.c_void_p]
        library.afc_client_free.restype = ctypes.c_int
        library.afc_read_directory.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p)),
        ]
        library.afc_read_directory.restype = ctypes.c_int
        library.afc_get_file_info.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_char_p)),
        ]
        library.afc_get_file_info.restype = ctypes.c_int
        library.afc_dictionary_free.argtypes = [ctypes.POINTER(ctypes.c_char_p)]
        library.afc_dictionary_free.restype = None
        library.afc_file_open.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_uint64),
        ]
        library.afc_file_open.restype = ctypes.c_int
        library.afc_file_read.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        library.afc_file_read.restype = ctypes.c_int
        library.afc_file_close.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        library.afc_file_close.restype = ctypes.c_int

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._client:
            self._library.afc_client_free(self._client)
            self._client = ctypes.c_void_p()
        if self._device:
            self._library.idevice_free(self._device)
            self._device = ctypes.c_void_p()
        if self._dll_directory is not None:
            self._dll_directory.close()
            self._dll_directory = None
        if self._opened:
            _diagnose(
                "afc session close ms=%.0f"
                % ((time.monotonic() - self._session_started) * 1000,)
            )

    def __enter__(self) -> "AfcClient":
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()

    def _strings(self, function, path: str) -> list[str]:
        values = ctypes.POINTER(ctypes.c_char_p)()
        result = function(self._client, path.encode("utf-8"), ctypes.byref(values))
        if result != 0 or not values:
            raise AfcError(f"无法读取 iPhone 路径：{path}（AFC 错误 {result}）")
        try:
            result_values: list[str] = []
            index = 0
            while values[index]:
                result_values.append(values[index].decode("utf-8", errors="replace"))
                index += 1
            return result_values
        finally:
            self._library.afc_dictionary_free(values)

    def list_directory(self, path: str) -> list[str]:
        return [
            name
            for name in self._strings(self._library.afc_read_directory, path)
            if name not in (".", "..")
        ]

    def file_info(self, path: str) -> dict[str, str]:
        values = self._strings(self._library.afc_get_file_info, path)
        return dict(zip(values[::2], values[1::2]))

    @contextmanager
    def _open_readonly(self, remote_path: str):
        handle = ctypes.c_uint64()
        result = self._library.afc_file_open(
            self._client,
            remote_path.encode("utf-8"),
            self._AFC_FOPEN_RDONLY,
            ctypes.byref(handle),
        )
        if result != 0:
            raise AfcError(f"无法打开 {Path(remote_path).name}（AFC 错误 {result}）")
        try:
            yield handle
        finally:
            self._library.afc_file_close(self._client, handle)

    def _read_chunks(self, handle: ctypes.c_uint64, limit: int | None = None):
        buffer_size = 1024 * 1024 if limit is None else limit
        buffer = ctypes.create_string_buffer(buffer_size)
        while limit is None or limit > 0:
            bytes_read = ctypes.c_uint32()
            requested = buffer_size if limit is None else limit
            result = self._library.afc_file_read(
                self._client, handle, buffer, requested, ctypes.byref(bytes_read)
            )
            if result != 0 or bytes_read.value > requested:
                raise AfcError(f"读取 iPhone 文件失败（AFC 错误 {result}）")
            if bytes_read.value == 0:
                break
            yield buffer.raw[: bytes_read.value]
            if limit is not None:
                limit -= bytes_read.value

    def read_header(self, remote_path: str) -> bytes:
        """仅取图片开头的元数据，不落盘或继续下载像素数据。"""
        with self._open_readonly(remote_path) as handle:
            return b"".join(self._read_chunks(handle, 64 * 1024))

    def copy_file(self, remote_path: str, local_path: Path) -> None:
        with self._open_readonly(remote_path) as handle:
            try:
                with local_path.open("wb") as output:
                    for chunk in self._read_chunks(handle):
                        output.write(chunk)
            except Exception:
                local_path.unlink(missing_ok=True)
                raise


def _find_idevice_tool(name: str) -> str | None:
    executable = f"{name}.exe" if platform.system() == "Windows" else name
    project_root = Path(__file__).resolve().parent
    directories = [
        project_root / "bin",
        Path(sys.executable).resolve().parent / "bin",
        Path(sys.executable).resolve().parent.parent / "bin",
    ]
    if platform.system() == "Darwin":
        directories.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    elif platform.system() == "Linux":
        directories.extend([Path("/usr/local/bin"), Path("/usr/bin")])
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory:
        directories.append(Path(bundle_directory) / "bin")
    for directory in directories:
        candidate = directory / executable
        if candidate.is_file():
            return str(candidate)
    return shutil.which(executable) or shutil.which(name)


def read_device_name(device_id: str | None = None) -> str:
    command = _find_idevice_tool("ideviceinfo")
    if not command:
        _diagnose("ideviceinfo missing")
        return "iPhone"
    started = time.monotonic()
    try:
        arguments = [command]
        if device_id:
            arguments.extend(["-u", device_id])
        arguments.extend(["-k", "DeviceName"])
        result = subprocess.run(
            arguments,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        name = result.stdout.strip()
        elapsed_ms = (time.monotonic() - started) * 1000
        if result.returncode != 0 or not name or elapsed_ms >= 1500:
            _diagnose(
                "ideviceinfo name rc=%d empty=%s ms=%.0f %s"
                % (
                    result.returncode,
                    "yes" if not name else "no",
                    elapsed_ms,
                    result.stderr,
                )
            )
        return name or "iPhone"
    except subprocess.TimeoutExpired:
        _diagnose(
            "ideviceinfo timeout ms=%.0f"
            % ((time.monotonic() - started) * 1000,)
        )
        return "iPhone"
    except (OSError, subprocess.SubprocessError) as exc:
        _diagnose(
            "ideviceinfo error %s ms=%.0f"
            % (type(exc).__name__, (time.monotonic() - started) * 1000)
        )
        return "iPhone"


def _windows_usbmux_port_listening(port: int = 27015) -> bool | None:
    """Windows 上快速查询本地 usbmuxd 端口（默认 27015）是否处于 LISTEN。

    未安装 Apple Mobile Device Support / Apple Devices 时，直接执行
    `idevice_id.exe -l` 会对未监听的 127.0.0.1:27015 重试 TCP 连接，
    每次轮询固定阻塞约 5 秒。通过 iphlpapi.dll 读取内核 TCP 监听表耗时
    小于 1 毫秒且同时兼容传统 AMDS 服务与商店版 Apple Devices。

    返回：
    - True：发现 LISTEN 套接字，应正常调用 idevice_id；
    - False：确认本机无进程监听该端口，可跳过 idevice_id；
    - None：非 Windows 或系统 API 查询失败，调用方保守回退到正常执行。
    """
    if platform.system() != "Windows":
        return None
    try:
        iphlpapi = ctypes.windll.iphlpapi  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        return None

    def _scan_table(
        getter: object,
        row_size: int,
        state_offset: int,
        port_offset: int,
    ) -> bool | None:
        if not callable(getter):
            return None
        size = ctypes.c_ulong(0)
        rc = int(getter(None, ctypes.byref(size), False))
        # ERROR_INSUFFICIENT_BUFFER = 122, NO_ERROR = 0
        if rc not in (0, 122) or size.value < 4:
            return None
        for _ in range(2):
            buf = ctypes.create_string_buffer(size.value)
            rc = int(getter(buf, ctypes.byref(size), False))
            if rc == 0:
                break
            if rc != 122 or size.value < 4:
                return None
        else:
            return None
        raw = buf.raw
        count = int.from_bytes(raw[0:4], "little")
        max_rows = max(0, (len(raw) - 4) // row_size)
        for index in range(min(count, max_rows)):
            offset = 4 + index * row_size
            state = int.from_bytes(raw[offset + state_offset : offset + state_offset + 4], "little")
            if state != 2:  # MIB_TCP_STATE_LISTEN
                continue
            local_port_raw = int.from_bytes(
                raw[offset + port_offset : offset + port_offset + 4],
                "little",
            )
            if socket.ntohs(local_port_raw & 0xFFFF) == port:
                return True
        return False

    try:
        # MIB_TCPROW: dwState(0), dwLocalAddr(4), dwLocalPort(8), dwRemoteAddr(12), dwRemotePort(16)
        v4 = _scan_table(getattr(iphlpapi, "GetTcpTable", None), 20, 0, 8)
    except OSError:
        return None
    if v4 is True:
        return True
    if v4 is None:
        return None
    try:
        # MIB_TCP6ROW: LocalAddr(0..16), LocalScopeId(16..20), LocalPort(20..24),
        # RemoteAddr(24..40), RemoteScopeId(40..44), RemotePort(44..48), State(48..52)
        v6 = _scan_table(getattr(iphlpapi, "GetTcp6Table", None), 52, 48, 20)
    except OSError:
        v6 = None
    if v6 is True:
        return True
    return False


def connected_device_ids() -> list[str]:
    command = _find_idevice_tool("idevice_id")
    if not command:
        _diagnose("idevice_id missing")
        return []
    started = time.monotonic()
    global _IDEVICE_EMPTY, _IDEVICE_EMPTY_REPEATS, _IDEVICE_EMPTY_LOG_AT
    if _windows_usbmux_port_listening() is False:
        elapsed_ms = (time.monotonic() - started) * 1000
        now = started + elapsed_ms / 1000.0
        skipped_message: str | None = None
        skipped_logged = False
        with _IDEVICE_STATE_LOCK:
            _IDEVICE_EMPTY_REPEATS += 1
            if (
                not _IDEVICE_EMPTY
                or now - _IDEVICE_EMPTY_LOG_AT
                >= _IDEVICE_EMPTY_LOG_INTERVAL_SECONDS
            ):
                skipped_message = (
                    "idevice_id skipped usbmux_port=closed count=0 repeats=%d ms=%.0f"
                    % (_IDEVICE_EMPTY_REPEATS, elapsed_ms)
                )
                _IDEVICE_EMPTY_LOG_AT = now
                _IDEVICE_EMPTY_REPEATS = 0
                skipped_logged = True
            _IDEVICE_EMPTY = True
        if skipped_message is not None:
            _diagnose(skipped_message)
            if skipped_logged:
                service_status = _apple_mobile_device_service_status()
                if service_status:
                    _diagnose(service_status)
        return []
    try:
        result = subprocess.run(
            [command, "-l"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
    except subprocess.TimeoutExpired:
        _diagnose(
            "idevice_id timeout ms=%.0f"
            % ((time.monotonic() - started) * 1000,)
        )
        return []
    except (OSError, subprocess.SubprocessError) as exc:
        _diagnose(
            "idevice_id error %s ms=%.0f"
            % (type(exc).__name__, (time.monotonic() - started) * 1000)
        )
        return []
    device_ids = [
        line.strip() for line in result.stdout.splitlines() if line.strip()
    ]
    elapsed_ms = (time.monotonic() - started) * 1000
    # 正常情况（能看到设备、返回码 0、耗时短）不写日志；失败返回码和空结果
    # 共用同一个 60 秒节流窗口，避免每 2 秒一次的失败探测把连接日志刷满。
    # 中间的探测次数累计到 repeats=，仍能看出轮询有没有停；设备恢复时写
    # 一行 recovered。
    # 时钟只取一次（elapsed），节流用的 now 由 started + elapsed 推出：这样
    # 诊断状态机在最常见的失败/空结果路径上不额外调用 monotonic，也避免
    # 「记录时间」和「测量耗时」取自不同瞬间造成的窗口抖动。
    now = started + elapsed_ms / 1000.0
    message: str | None = None
    slow_message: str | None = None
    empty_logged = False
    with _IDEVICE_STATE_LOCK:
        if result.returncode != 0 or not device_ids:
            _IDEVICE_EMPTY_REPEATS += 1
            if (
                not _IDEVICE_EMPTY
                or now - _IDEVICE_EMPTY_LOG_AT
                >= _IDEVICE_EMPTY_LOG_INTERVAL_SECONDS
            ):
                if result.returncode != 0:
                    message = "idevice_id rc=%d count=%d repeats=%d ms=%.0f %s" % (
                        result.returncode,
                        len(device_ids),
                        _IDEVICE_EMPTY_REPEATS,
                        elapsed_ms,
                        result.stderr,
                    )
                else:
                    message = "idevice_id empty rc=0 count=0 repeats=%d ms=%.0f %s" % (
                        _IDEVICE_EMPTY_REPEATS,
                        elapsed_ms,
                        result.stderr,
                    )
                _IDEVICE_EMPTY_LOG_AT = now
                _IDEVICE_EMPTY_REPEATS = 0
                empty_logged = True
            _IDEVICE_EMPTY = True
        else:
            if _IDEVICE_EMPTY:
                message = "idevice_id recovered count=%d ms=%.0f" % (
                    len(device_ids),
                    elapsed_ms,
                )
            _IDEVICE_EMPTY = False
            _IDEVICE_EMPTY_REPEATS = 0
            _IDEVICE_EMPTY_LOG_AT = 0.0
            if elapsed_ms >= 500:
                slow_message = "idevice_id slow count=%d ms=%.0f" % (
                    len(device_ids),
                    elapsed_ms,
                )
    # 回调在锁外执行：日志写入磁盘可能慢，不能阻塞其它线程的设备探测。
    if message is not None:
        _diagnose(message)
        if empty_logged:
            service_status = _apple_mobile_device_service_status()
            if service_status:
                _diagnose(service_status)
    if slow_message is not None:
        _diagnose(slow_message)
    return device_ids
