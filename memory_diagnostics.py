from __future__ import annotations

import ctypes
import json
import logging
import os
import platform
import subprocess
import threading
from collections.abc import Callable, Mapping
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

try:
    import resource
except ImportError:  # Windows
    resource = None


LOG_DIRECTORY_ENV = "PHONE_MEDIA_LOG_DIR"
DEFAULT_INTERVAL_SECONDS = 5.0
WARNING_RSS_BYTES = 512 * 1024 * 1024
WARNING_JUMP_BYTES = 256 * 1024 * 1024
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 4


def default_log_directory() -> Path:
    configured = os.environ.get(LOG_DIRECTORY_ENV)
    if configured:
        return Path(configured).expanduser()
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Logs" / "PhoneMediaDesktop"
    if system == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA")
        root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return root / "PhoneMediaDesktop" / "Logs"
    state_home = os.environ.get("XDG_STATE_HOME")
    root = Path(state_home) if state_home else Path.home() / ".local" / "state"
    return root / "phone-media-desktop"


class _TimeValue(ctypes.Structure):
    _fields_ = [("seconds", ctypes.c_int), ("microseconds", ctypes.c_int)]


class _MachTaskBasicInfo(ctypes.Structure):
    _fields_ = [
        ("virtual_size", ctypes.c_uint64),
        ("resident_size", ctypes.c_uint64),
        ("resident_size_max", ctypes.c_uint64),
        ("user_time", _TimeValue),
        ("system_time", _TimeValue),
        ("policy", ctypes.c_int),
        ("suspend_count", ctypes.c_int),
    ]


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.c_ulong),
        ("PageFaultCount", ctypes.c_ulong),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _darwin_current_rss() -> int:
    library = ctypes.CDLL(None)
    library.mach_task_self.restype = ctypes.c_uint
    library.task_info.argtypes = [
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_uint),
    ]
    library.task_info.restype = ctypes.c_int
    info = _MachTaskBasicInfo()
    count = ctypes.c_uint(ctypes.sizeof(info) // ctypes.sizeof(ctypes.c_uint))
    result = library.task_info(
        library.mach_task_self(),
        20,  # MACH_TASK_BASIC_INFO
        ctypes.byref(info),
        ctypes.byref(count),
    )
    return int(info.resident_size) if result == 0 else 0


def _linux_process_rss(pid: int) -> int:
    try:
        lines = Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    for line in lines:
        if line.startswith("VmRSS:"):
            parts = line.split()
            return int(parts[1]) * 1024 if len(parts) >= 2 else 0
    return 0


def _windows_process_memory(pid: int) -> tuple[int, int]:
    process_query_information = 0x0400
    process_vm_read = 0x0010
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    handle = kernel32.OpenProcess(
        process_query_information | process_vm_read,
        False,
        pid,
    )
    if not handle:
        return 0, 0
    counters = _ProcessMemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    try:
        if not psapi.GetProcessMemoryInfo(
            handle,
            ctypes.byref(counters),
            counters.cb,
        ):
            return 0, 0
        return int(counters.WorkingSetSize), int(counters.PeakWorkingSetSize)
    finally:
        kernel32.CloseHandle(handle)


def current_process_memory() -> tuple[int, int]:
    """Return current RSS and historical peak RSS for this process."""
    system = platform.system()
    try:
        if system == "Darwin":
            current = _darwin_current_rss()
        elif system == "Windows":
            return _windows_process_memory(os.getpid())
        else:
            current = _linux_process_rss(os.getpid())
    except (AttributeError, OSError, ValueError):
        current = 0

    if resource is None:
        return current, current
    peak_value = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    peak = peak_value if system == "Darwin" else peak_value * 1024
    return current, peak


def child_process_rss(pid: int) -> int:
    if pid <= 0:
        return 0
    system = platform.system()
    if system == "Windows":
        return _windows_process_memory(pid)[0]
    if system == "Linux":
        return _linux_process_rss(pid)
    try:
        result = subprocess.run(
            ["/bin/ps", "-o", "rss=", "-p", str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=2,
            check=False,
        )
        return int(result.stdout.strip() or 0) * 1024
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return str(value)


class MemoryDiagnostics:
    def __init__(
        self,
        state_provider: Callable[[], Mapping[str, Any]],
        *,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        log_directory: Path | None = None,
        role: str = "main",
    ) -> None:
        self.state_provider = state_provider
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.role = role
        self.pid = os.getpid()
        self.parent_pid = os.getppid()
        directory = log_directory or default_log_directory()
        directory.mkdir(parents=True, exist_ok=True)
        self.log_path = directory / "memory.jsonl"
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.closed = False
        self.last_rss = 0
        self.last_peak = 0

        self.logger = logging.getLogger(f"phone-media-memory-{self.pid}-{id(self)}")
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False
        handler = RotatingFileHandler(
            self.log_path,
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUP_COUNT,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.addHandler(handler)

    def _write(self, kind: str, **fields: Any) -> None:
        if self.closed:
            return
        payload = {
            "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "kind": kind,
            "role": self.role,
            "pid": self.pid,
            "parent_pid": self.parent_pid,
        }
        payload.update({key: _json_safe(value) for key, value in fields.items()})
        self.logger.info(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def event(self, name: str, **fields: Any) -> None:
        self._write("event", name=name, **fields)

    def start(self) -> None:
        if self.thread is not None:
            return
        self.event(
            "session_start",
            platform=platform.platform(),
            python=platform.python_version(),
            log_path=str(self.log_path),
        )
        self.thread = threading.Thread(
            target=self._run,
            daemon=True,
            name="memory-diagnostics",
        )
        self.thread.start()

    def _run(self) -> None:
        while not self.stop_event.is_set():
            self.sample_once("periodic")
            self.stop_event.wait(self.interval_seconds)

    def sample_once(self, reason: str) -> None:
        if self.closed:
            return
        current_rss, peak_rss = current_process_memory()
        try:
            state = dict(self.state_provider())
            state_error = None
        except Exception as exc:
            state = {}
            state_error = f"{exc.__class__.__name__}: {exc}"

        raw_children = state.pop("child_pids", {})
        children: dict[str, dict[str, int]] = {}
        child_total = 0
        if isinstance(raw_children, Mapping):
            for name, raw_pid in raw_children.items():
                try:
                    child_pid = int(raw_pid)
                except (TypeError, ValueError):
                    continue
                child_rss = child_process_rss(child_pid)
                child_total += child_rss
                children[str(name)] = {"pid": child_pid, "rss_bytes": child_rss}

        rss_jump = current_rss - self.last_rss if self.last_rss else 0
        peak_jump = peak_rss - self.last_peak if self.last_peak else 0
        warning = (
            current_rss >= WARNING_RSS_BYTES
            or rss_jump >= WARNING_JUMP_BYTES
            or peak_jump >= WARNING_JUMP_BYTES
            or child_total >= WARNING_RSS_BYTES
        )
        self._write(
            "memory_warning" if warning else "memory_sample",
            reason=reason,
            rss_bytes=current_rss,
            peak_rss_bytes=peak_rss,
            rss_jump_bytes=rss_jump,
            peak_jump_bytes=peak_jump,
            child_rss_bytes=child_total,
            total_observed_rss_bytes=current_rss + child_total,
            children=children,
            state=state,
            state_error=state_error,
            gc_counts=__import__("gc").get_count(),
            thread_names=(
                [thread.name for thread in threading.enumerate()]
                if warning
                else None
            ),
        )
        self.last_rss = current_rss
        self.last_peak = peak_rss

    def close(self) -> None:
        if self.closed:
            return
        self.stop_event.set()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2)
        self.sample_once("session_stop")
        self.event("session_stop")
        self.closed = True
        for handler in list(self.logger.handlers):
            handler.flush()
            handler.close()
            self.logger.removeHandler(handler)
