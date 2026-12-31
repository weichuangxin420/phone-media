from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import http.client
import io
import json
import logging
import math
import os
import platform
import queue
import re
import secrets
import shlex
import signal
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import tkinter as tk
import urllib.error
import urllib.request
import zipfile
from collections import deque
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk
from urllib.parse import quote, unquote, urlparse

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageTk

try:
    from pi_heif import register_heif_opener
except ImportError:
    register_heif_opener = None
else:
    register_heif_opener(thumbnails=False)

try:
    from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP, TkinterDnD
except ImportError:
    COPY = "copy"
    DND_FILES = "DND_Files"
    REFUSE_DROP = "refuse_drop"
    TkinterDnD = None

import adb_shell_v2
from afc_backend import AfcClient, AfcError, connected_device_ids, read_device_name
from automation_backend import (
    AutomationDevice,
    AutomationScriptRunner,
    ScriptRunResult,
    supported_script_suffixes,
    validate_script_path,
)
from memory_diagnostics import MemoryDiagnostics
from wpd_backend import (
    WpdAccessDeniedError,
    WpdError,
    WpdHelper,
    system_channel_status,
)


APP_NAME = "Phone Media"
APP_VERSION = "0.7.0"
_SUBPROCESS_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if platform.system() == "Windows"
    else 0
)

BG = "#F4F6F8"
PANEL = "#FFFFFF"
TEXT = "#18202A"
MUTED = "#6B7280"
SUBTLE = "#9CA3AF"
BORDER = "#E5E7EB"
PRIMARY = "#2563EB"
PRIMARY_SOFT = "#EFF6FF"
SUCCESS = "#16A34A"
VIDEO = "#7C3AED"
HEADER_ICON_SIZE = 60
HEADER_ICON_CONTENT_SIZE = 56
FILE_SCROLL_INCREMENT = 24
SCROLL_FRAME_INTERVAL_MS = 16
MAC_SCROLL_PIXELS_PER_DELTA = 12
DEVICE_POLL_INTERVAL_MS = 3000
HARMONY_MEDIA_REFRESH_INTERVAL_SECONDS = 9.0
DEVICE_DISCONNECT_GRACE_SECONDS = 15.0
RECENT_IMAGE_CACHE_COUNT = 5
THUMBNAIL_RENDER_BATCH_SIZE = 6
DEVICE_MESSAGE_API_BASE_URL = (
    "http://hanshousang-hss.test.net/msg"
)
DEVICE_MESSAGE_TIMEOUT_SECONDS = 15
MAX_DEVICE_MESSAGE_BYTES = 64 * 1024
MAX_DEVICE_MESSAGE_RESPONSE_BYTES = 256 * 1024
AUTOMATION_LOG_MAX_LINES = 600
AUTOMATION_LOG_MAX_CHARS = 256 * 1024
AUTOMATION_LOG_TRIM_LINES = 100
AUTOMATION_POLL_INTERVAL_MS = 150
AUTOMATION_DEVICE_REFRESH_INTERVAL_MS = 2000

# 诊断日志钩子：Tk 默认不安装，只有桌面端 sidecar 启动时注入一个写
# connection.log 的脱敏函数。用于记录「磁盘列表缓存读失败」这类不致命、
# 也不该弹到界面上的问题；钩子本身失败时静默，不能影响主流程。
_DIAGNOSTIC_LOGGER = None
_DIAGNOSTIC_LOCK = threading.Lock()


def set_diagnostic_logger(logger) -> None:
    """安装上层诊断日志函数（传入 None 可卸载）。"""
    global _DIAGNOSTIC_LOGGER
    with _DIAGNOSTIC_LOCK:
        _DIAGNOSTIC_LOGGER = logger


def _diagnose(message: str) -> None:
    with _DIAGNOSTIC_LOCK:
        logger = _DIAGNOSTIC_LOGGER
    if logger is None:
        return
    try:
        logger(message)
    except Exception:  # noqa: BLE001 - 诊断失败不能影响业务流程
        pass


def _strip_screencap_warning_prefix(data: bytes) -> bytes:
    """去掉 screencap 在多显示器设备上写进 stdout 的警告前缀。"""
    marker = b"\x89PNG\r\n\x1a\n"
    if data.startswith(marker):
        return data
    index = data.find(marker)
    if 0 < index <= 4096:
        return data[index:]
    return data


def find_media_tool(name: str) -> str | None:
    executable = f"{name}.exe" if platform.system() == "Windows" else name
    application_directory = Path(__file__).resolve().parent
    candidates = [
        application_directory / "ffmpeg" / "bin" / executable,
        Path(sys.executable).resolve().parent / "ffmpeg" / "bin" / executable,
        Path(sys.executable).resolve().parent.parent / "ffmpeg" / "bin" / executable,
    ]
    if platform.system() == "Darwin":
        candidates.extend(
            [Path("/opt/homebrew/bin") / executable, Path("/usr/local/bin") / executable]
        )
    elif platform.system() == "Linux":
        candidates.extend(
            [Path("/usr/local/bin") / executable, Path("/usr/bin") / executable]
        )
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory:
        candidates.append(Path(bundle_directory) / "ffmpeg" / "bin" / executable)
    bundled = next((candidate for candidate in candidates if candidate.is_file()), None)
    return str(bundled) if bundled else shutil.which(executable)


def find_app_icon() -> Path | None:
    candidates = [
        Path(__file__).resolve().parent / "assets" / "app-icon.png",
        Path(sys.executable).resolve().parent.parent / "assets" / "app-icon.png",
    ]
    bundle_directory = getattr(sys, "_MEIPASS", None)
    if bundle_directory:
        candidates.append(Path(bundle_directory) / "assets" / "app-icon.png")
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def release_unused_process_memory() -> None:
    """Ask the native allocator to return free pages after a device session."""
    gc.collect()
    system = platform.system()
    if system not in {"Darwin", "Linux"}:
        return
    try:
        import ctypes

        allocator = ctypes.CDLL(None)
        if system == "Darwin":
            pressure_relief = allocator.malloc_zone_pressure_relief
            pressure_relief.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
            pressure_relief.restype = ctypes.c_size_t
            pressure_relief(None, 0)
        elif system == "Linux":
            malloc_trim = allocator.malloc_trim
            malloc_trim.argtypes = [ctypes.c_size_t]
            malloc_trim.restype = ctypes.c_int
            malloc_trim(0)
    except (AttributeError, OSError):
        pass


def _parse_device_message_response(raw_data: bytes, *, required: bool) -> str:
    text = raw_data.decode("utf-8", "replace").strip()
    if not text:
        if required:
            raise RuntimeError("后端没有返回文案。")
        return ""
    try:
        payload = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return text
    if isinstance(payload, str):
        return payload
    if isinstance(payload, dict):
        for key in ("message", "msg", "text", "data"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
    if required:
        raise RuntimeError("后端 JSON 响应中缺少 message 文案字段。")
    return ""


def request_device_message(
    device_id: str,
    message: str | None = None,
    *,
    opener: Callable | None = None,
) -> str:
    """Send or fetch the text bound to one real device identifier."""
    if not device_id:
        raise RuntimeError("当前手机缺少可用的设备 ID。")
    url = f"{DEVICE_MESSAGE_API_BASE_URL}/{quote(device_id, safe='')}"
    if message is None:
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json, text/plain"},
            method="GET",
        )
    else:
        encoded_message = message.encode("utf-8")
        if len(encoded_message) > MAX_DEVICE_MESSAGE_BYTES:
            raise RuntimeError("文案超过 64 KB，未发送。")
        payload = json.dumps(
            {"message": message},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={
                "Accept": "application/json, text/plain",
                "Content-Type": "application/json; charset=utf-8",
            },
            method="POST",
        )

    open_request = opener or urllib.request.urlopen
    try:
        with open_request(
            request,
            timeout=DEVICE_MESSAGE_TIMEOUT_SECONDS,
        ) as response:
            raw_data = response.read(MAX_DEVICE_MESSAGE_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read(4096).decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        suffix = f"：{detail}" if detail else ""
        raise RuntimeError(f"文案后端返回 HTTP {exc.code}{suffix}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接文案后端：{exc.reason}") from exc
    except (OSError, TimeoutError) as exc:
        raise RuntimeError(f"文案后端请求失败：{exc}") from exc

    if len(raw_data) > MAX_DEVICE_MESSAGE_RESPONSE_BYTES:
        raise RuntimeError("文案后端响应超过 256 KB，已拒绝处理。")
    return _parse_device_message_response(
        raw_data,
        required=message is None,
    )


def prune_cache_directory(
    directory: Path,
    *,
    max_bytes: int,
    max_files: int,
    protected_paths: set[Path] | None = None,
) -> None:
    """Keep the newest cache files within a bounded size and file count."""
    protected = protected_paths or set()
    try:
        files = [path for path in directory.iterdir() if path.is_file()]
    except OSError:
        return

    entries: list[tuple[float, int, Path]] = []
    for path in files:
        if path.name.endswith(".part") and path not in protected:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        entries.append((stat.st_mtime, stat.st_size, path))
    entries.sort(key=lambda entry: entry[0], reverse=True)

    kept_bytes = 0
    kept_files = 0
    for _modified_at, size, path in entries:
        keep = path in protected or (
            kept_files < max_files and kept_bytes + size <= max_bytes
        )
        if keep:
            kept_bytes += size
            kept_files += 1
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def media_refresh_due(
    now: float,
    interval: float,
    started_at: float | None,
    finished_at: float | None,
    *,
    after_completion: bool,
) -> bool:
    anchor = finished_at if after_completion and finished_at is not None else started_at
    return anchor is None or now - anchor >= interval

def human_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def human_duration(seconds: int | None) -> str:
    if seconds is None:
        return ""
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def relative_date(value: datetime) -> str:
    now = datetime.now()
    if value.date() == now.date():
        return f"今天 {value:%H:%M}"
    if value.date() == (now - timedelta(days=1)).date():
        return f"昨天 {value:%H:%M}"
    return value.strftime("%Y-%m-%d %H:%M")


def ui_font(size: int, weight: str = "normal") -> tuple[str, int, str]:
    system = platform.system()
    family = "Microsoft YaHei UI" if system == "Windows" else "PingFang SC"
    return family, size, weight


def contain_image(source: Image.Image, size: tuple[int, int], background: str = "#E8EDF5") -> Image.Image:
    """Show the complete image without cropping, centered on a fixed-size canvas."""
    oriented = ImageOps.exif_transpose(source).convert("RGB")
    scaled = ImageOps.contain(oriented, size, Image.Resampling.LANCZOS)
    blurred = ImageOps.fit(oriented, size, Image.Resampling.LANCZOS).filter(
        ImageFilter.GaussianBlur(radius=max(5, round(max(size) * 0.045)))
    )
    canvas = Image.blend(blurred, Image.new("RGB", size, background), 0.38)
    position = ((size[0] - scaled.width) // 2, (size[1] - scaled.height) // 2)
    canvas.paste(scaled, position)
    return canvas


@dataclass(frozen=True)
class MediaItem:
    id: str
    filename: str
    kind: str
    created_at: datetime
    size: int
    width: int | None = None
    height: int | None = None
    duration: int | None = None
    thumbnail_path: Path | None = None
    modified_at: float | None = None


@dataclass(frozen=True)
class ConnectedDevice:
    key: str
    kind: str
    identifier: str
    name: str
    detail: str


@dataclass
class DeviceViewState:
    items: list[MediaItem]
    selected_id: str | None
    scroll_position: float
    message_text: str
    thumbnail_ready_ids: set[str]
    thumbnail_failed_ids: set[str]
    thumbnail_retry_after: dict[str, float]


class MediaProvider:
    name = "正在检测手机"
    detail = "请通过 USB 连接并解锁手机"

    def list_media(self) -> list[MediaItem]:
        raise NotImplementedError

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        raise NotImplementedError

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        return set()

    def preview_file(self, item: MediaItem) -> Path:
        raise RuntimeError("当前媒体适配器不支持高清预览。")

    def retain_preview_file(self, path: Path) -> None:
        pass

    def release_preview_file(self, path: Path) -> None:
        pass

    def device_connected(self) -> bool:
        return False

    def connected_devices(self) -> list[ConnectedDevice]:
        return []

    def active_device_key(self) -> str | None:
        return None

    def active_device_identifier(self) -> str | None:
        return None

    def select_device(self, _device_key: str) -> bool:
        return False

    def reset_device_state(self) -> None:
        """Release in-memory state that belongs to a disconnected device."""
        pass

    def media_refresh_interval_seconds(self) -> float:
        return DEVICE_POLL_INTERVAL_MS / 1000

    def media_revision(self) -> str | None:
        """返回当前媒体列表的轻量变更指纹（供桌面端轮询跳过完整查询）。

        默认适配器不提供指纹，返回 None。桌面端允许按设备 key 短暂复用
        上次列表（15 秒兜底周期），再由后台整库核对补上变化；不能把 None
        当作“列表未变化”长期不查，也不该每次轮询都阻塞整库查询。
        """
        return None

    def supports_screen_capture(self) -> bool:
        return False

    def capture_screen(self) -> Image.Image:
        raise RuntimeError("当前设备不支持屏幕截图。")

    def supports_apk_install(self) -> bool:
        return False

    def install_apk(
        self,
        apk_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        raise RuntimeError("当前设备不支持安装 Android APK。")

    def supports_harmony_package_install(self) -> bool:
        return False

    def install_harmony_package(
        self,
        package_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        raise RuntimeError("当前设备不支持安装 HarmonyOS 安装包。")

    def close(self) -> None:
        pass


class MediaSizeLimitError(RuntimeError):
    pass


class ApkInstallCancelled(RuntimeError):
    """APK 安装被调用方取消。"""

    def __init__(self, message: str = "安装已取消。") -> None:
        super().__init__(message)


class HarmonyMediaUnavailable(RuntimeError):
    """鸿蒙媒体库当前扫描失败，调用方应保留旧列表并提示用户。"""


class BoundedDiskCacheMediaProvider(MediaProvider):
    """Shared bounded on-disk cache behavior for USB media providers."""

    VIDEO_THUMBNAIL_LIMIT = 60 * 1024 * 1024
    IMAGE_THUMBNAIL_LIMIT = 30 * 1024 * 1024
    THUMBNAIL_CACHE_MAX_BYTES = 128 * 1024 * 1024
    PREVIEW_CACHE_MAX_BYTES = 1024 * 1024 * 1024
    CACHE_MAX_FILES = 240

    def _cache_companion_paths(self, _path: Path) -> set[Path]:
        return set()

    def _protected_cache_paths(self, paths: set[Path] | None) -> set[Path]:
        protected = set(paths or set())
        for path in tuple(protected):
            protected.update(self._cache_companion_paths(path))
        return protected

    def _prune_caches(
        self,
        *,
        protected_thumbnails: set[Path] | None = None,
        protected_previews: set[Path] | None = None,
    ) -> None:
        with self.cache_lock:
            retained_previews = set(self.retained_preview_paths)
            retained_previews.update(protected_previews or set())
            prune_cache_directory(
                self.thumbnail_directory,
                max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
                max_files=self.CACHE_MAX_FILES,
                protected_paths=self._protected_cache_paths(protected_thumbnails),
            )
            prune_cache_directory(
                self.preview_directory,
                max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
                max_files=160,
                protected_paths=self._protected_cache_paths(retained_previews),
            )

    def retain_preview_file(self, path: Path) -> None:
        if path.parent != self.preview_directory:
            return
        with self.cache_lock:
            self.retained_preview_paths[path] = (
                self.retained_preview_paths.get(path, 0) + 1
            )

    def release_preview_file(self, path: Path) -> None:
        with self.cache_lock:
            remaining = self.retained_preview_paths.get(path, 0) - 1
            if remaining > 0:
                self.retained_preview_paths[path] = remaining
            else:
                self.retained_preview_paths.pop(path, None)

    @staticmethod
    def _cache_fingerprint(item_id: str, size: int, timestamp: float) -> str:
        value = f"{item_id}\0{size}\0{timestamp}".encode("utf-8")
        return hashlib.sha256(value).hexdigest()[:24]

    def _thumbnail_cache_path_values(
        self,
        item_id: str,
        size: int,
        timestamp: float,
    ) -> Path:
        cache_name = self._cache_fingerprint(item_id, size, timestamp)
        return self.thumbnail_directory / f"{cache_name}.jpg"

    def _thumbnail_cache_path(self, item: MediaItem) -> Path:
        return self._thumbnail_cache_path_values(
            item.id,
            item.size,
            item.modified_at or item.created_at.timestamp(),
        )

    def _preview_cache_path(self, item: MediaItem) -> Path:
        cache_name = self._cache_fingerprint(
            item.id,
            item.size,
            item.modified_at or item.created_at.timestamp(),
        )
        suffix = PurePosixPath(item.filename).suffix.lower() or ".media"
        return self.preview_directory / f"{cache_name}{suffix}"

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        thumbnail_path = item.thumbnail_path or self._thumbnail_cache_path(item)
        if thumbnail_path.exists():
            try:
                with Image.open(thumbnail_path) as source:
                    return contain_image(source, size)
            except Exception:
                pass
        return make_fallback_thumbnail(item, size)


def _has_ios_screenshot_marker(header: bytes) -> bool:
    """只认原图 EXIF UserComment 中的 Screenshot，不根据尺寸或扩展名推断。"""
    if b"Screenshot" not in header:
        return False
    try:
        if header[4:8] == b"ftyp":
            # 只处理文件头内完整的 HEIF Exif 段，不用解码器打开截断的 HEIF。
            marker = re.search(rb"Exif\x00\x00(?:MM\x00\*|II\*\x00)", header)
            if marker is None:
                return False
            metadata = header[marker.start():]
        else:
            with Image.open(io.BytesIO(header), formats=("PNG", "JPEG")) as image:
                metadata = image.info.get("exif")
        if not metadata:
            return False
        exif = Image.Exif()
        exif.load(metadata)
        comment = exif.get_ifd(0x8769).get(0x9286)  # ExifIFD → UserComment
        if isinstance(comment, bytes):
            return comment.removeprefix(b"ASCII\0\0\0").rstrip(b"\0") == b"Screenshot"
        return comment == "Screenshot"
    except Exception:
        # 截断、编辑器移除或损坏的元数据不影响其它图片，也不写出原始元数据。
        return False


class AfcMediaProvider(BoundedDiskCacheMediaProvider):
    MEDIA_LIMIT = 100
    VIDEO_RESERVE = 20
    THUMBNAIL_CACHE_MAX_BYTES = 128 * 1024 * 1024
    PREVIEW_CACHE_MAX_BYTES = 1024 * 1024 * 1024
    CACHE_MAX_FILES = 240
    IMAGE_EXTENSIONS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".dng"}
    VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}
    MEDIA_REVISION_MAX_DIRECTORIES = 128
    MEDIA_REVISION_MAX_ROOT_ENTRIES = 512

    def __init__(self, device_id: str | None = None, device_name: str | None = None) -> None:
        self.target_device_id = device_id
        namespace = hashlib.sha256(
            (device_id or "default").encode("utf-8")
        ).hexdigest()[:16]
        cache_root = Path(tempfile.gettempdir()) / "iphone-media-desktop"
        self.thumbnail_directory = cache_root / "afc-thumbnails" / namespace
        self.preview_directory = cache_root / "previews" / namespace
        self.cache_lock = threading.Lock()
        self.retained_preview_paths: dict[Path, int] = {}
        prune_cache_directory(
            self.thumbnail_directory,
            max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
            max_files=self.CACHE_MAX_FILES,
        )
        prune_cache_directory(
            self.preview_directory,
            max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
            max_files=160,
        )
        self.thumbnail_attempted_ids: set[str] = set()
        self.afc_lock = threading.RLock()
        self.afc_client: AfcClient | None = None
        self.media_cache: dict[str, MediaItem] = {}
        self.screenshot_cache: dict[tuple[str, int, datetime], bool] = {}
        self.device_identity: str | None = device_id
        self.device_name_loaded = bool(device_name)
        self.name = device_name or "iPhone"
        self.detail = "USB · 已信任 · AFC 媒体通道" if device_name else "请连接手机并解锁"

    def device_connected(self) -> bool:
        # libimobiledevice can briefly report no device while another AFC
        # operation is opening/closing a session. Serialize the probe with
        # media access so a transport hiccup is not treated as a disconnect.
        with self.afc_lock:
            # A working persistent AFC session is stronger evidence than a
            # separate idevice_id process, which can briefly return no rows
            # while lockdown services are busy. The following media refresh
            # validates the session and closes it on any transport error.
            if self.afc_client is not None:
                return True
            device_ids = connected_device_ids()
            if self.target_device_id:
                return self.target_device_id in device_ids
            if device_ids:
                identity = device_ids[0]
                if identity != self.device_identity:
                    self.media_cache.clear()
                    self.screenshot_cache.clear()
                    self.device_identity = identity
            return bool(device_ids)

    def _afc_client_locked(self) -> AfcClient:
        if self.afc_client is None:
            self.afc_client = AfcClient(device_id=self.target_device_id)
        return self.afc_client

    def _item_id(self, remote_path: str) -> str:
        if not self.target_device_id:
            return remote_path
        return f"iphone:{self.target_device_id}:{remote_path}"

    def _remote_path(self, item: MediaItem) -> str:
        prefix = (
            f"iphone:{self.target_device_id}:"
            if self.target_device_id
            else ""
        )
        if prefix and item.id.startswith(prefix):
            return item.id[len(prefix):]
        return item.id

    def _close_afc_client_locked(self) -> None:
        client = self.afc_client
        self.afc_client = None
        if client is not None:
            client.close()

    @contextmanager
    def _afc_session(self):
        """Reuse one AFC service and discard it when the transport fails."""
        with self.afc_lock:
            try:
                yield self._afc_client_locked()
            except (AfcError, OSError):
                self._close_afc_client_locked()
                raise

    @staticmethod
    def _sequence_number(value: str) -> int:
        matches = re.findall(r"\d+", value)
        return int(matches[-1]) if matches else -1

    def media_revision(self) -> str | None:
        """macOS 桌面端只探测一级相册目录，不枚举或下载媒体文件。

        目录指纹是提示，不是强一致保证：文件原地编辑可能不改目录 mtime，
        因此 sidecar 的 15 秒完整核对仍保留。其它平台继续沿用无指纹路径。
        """
        if sys.platform != "darwin":
            return None
        try:
            with self._afc_session() as client:
                names = client.list_directory("DCIM")
                if len(names) > self.MEDIA_REVISION_MAX_ROOT_ENTRIES:
                    return None
                directories = []
                for name in names:
                    if not name.upper().endswith("APPLE"):
                        continue
                    if len(name) > 64 or not re.fullmatch(r"[0-9]+APPLE", name, re.I):
                        return None
                    directories.append(name)
                directories.sort()
                if len(directories) > self.MEDIA_REVISION_MAX_DIRECTORIES:
                    return None  # 不把截断的目录集合误当作完整指纹。
                records = []
                for path in ["DCIM", *(f"DCIM/{name}" for name in directories)]:
                    info = client.file_info(path)
                    mtime = info.get("st_mtime", "")
                    if (
                        info.get("st_ifmt") != "S_IFDIR"
                        or not isinstance(mtime, str)
                        or not re.fullmatch(r"[0-9]{1,24}", mtime)
                        or int(mtime) <= 0
                    ):
                        return None
                    extra = [info.get("st_birthtime"), info.get("st_size")]
                    if any(
                        value is not None
                        and (not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,24}", value))
                        for value in extra
                    ):
                        return None
                    records.append((path, mtime, *extra))
                data = json.dumps(records, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
                return hashlib.sha256(data).hexdigest()
        except (AfcError, OSError, ValueError, TypeError):
            # _afc_session 已负责在传输失败时关闭坏连接；不记录路径或设备 ID。
            return None

    def list_media(self) -> list[MediaItem]:
        extensions = self.IMAGE_EXTENSIONS | self.VIDEO_EXTENSIONS
        self.thumbnail_attempted_ids.clear()
        with self._afc_session() as client:
            directories = [
                name
                for name in client.list_directory("DCIM")
                if name.upper().endswith("APPLE")
            ]
            directories.sort(key=self._sequence_number, reverse=True)
            candidates: list[tuple[int, int, str, str]] = []
            for directory in directories:
                base = f"DCIM/{directory}"
                for filename in client.list_directory(base):
                    extension = PurePosixPath(filename).suffix.lower()
                    if extension not in extensions:
                        continue
                    remote_path = f"{base}/{filename}"
                    candidates.append(
                        (
                            self._sequence_number(directory),
                            # MP4/M4V 扩展名中的数字不属于媒体文件序号。
                            self._sequence_number(PurePosixPath(filename).stem),
                            filename,
                            remote_path,
                        )
                    )
                if len(candidates) >= self.MEDIA_LIMIT:
                    break

            candidates.sort(reverse=True)
            video_candidates = [
                candidate
                for candidate in candidates
                if PurePosixPath(candidate[2]).suffix.lower() in self.VIDEO_EXTENSIONS
            ]
            image_candidates = [
                candidate
                for candidate in candidates
                if PurePosixPath(candidate[2]).suffix.lower() in self.IMAGE_EXTENSIONS
            ]
            selected_videos = video_candidates[: self.VIDEO_RESERVE]
            remaining_slots = self.MEDIA_LIMIT - len(selected_videos)
            selected_paths = selected_videos + image_candidates[:remaining_slots]
            if len(selected_paths) < self.MEDIA_LIMIT:
                selected_ids = {candidate[3] for candidate in selected_paths}
                selected_paths.extend(
                    candidate
                    for candidate in candidates
                    if candidate[3] not in selected_ids
                )
                selected_paths = selected_paths[: self.MEDIA_LIMIT]
            items: list[MediaItem] = []
            active_cache: dict[str, MediaItem] = {}
            for _directory_number, _file_number, filename, remote_path in selected_paths:
                item_id = self._item_id(remote_path)
                cached = self.media_cache.get(item_id)
                if cached is not None:
                    items.append(cached)
                    active_cache[item_id] = cached
                    continue
                extension = PurePosixPath(filename).suffix.lower()
                try:
                    info = client.file_info(remote_path)
                except AfcError:
                    continue
                nanoseconds = int(info.get("st_birthtime") or info.get("st_mtime") or 0)
                timestamp = nanoseconds / 1_000_000_000 if nanoseconds > 0 else 0
                media_item = MediaItem(
                    id=item_id,
                    filename=filename,
                    kind="video" if extension in self.VIDEO_EXTENSIONS else "image",
                    created_at=(
                        datetime.fromtimestamp(timestamp)
                        if timestamp > 0
                        else datetime.fromtimestamp(0)
                    ),
                    size=int(info.get("st_size") or 0),
                )
                items.append(media_item)
                active_cache[item_id] = media_item

            self.media_cache = active_cache
            items.sort(key=lambda item: item.created_at, reverse=True)
            items = self._attach_recent_thumbnails(client, items)

        if not self.device_name_loaded:
            self.name = read_device_name(self.target_device_id)
            self.device_name_loaded = True
        self.detail = "USB · 已信任 · AFC 媒体通道"
        return items

    def is_ios_screenshot(self, item: MediaItem) -> bool:
        """桌面端按需筛选当前设备最近图片，普通列表和 Tk 不额外读取文件。"""
        if item.kind != "image" or item.size <= 0:
            return False
        path = self._remote_path(item)
        if not re.fullmatch(r"DCIM/[0-9]+APPLE/[^/\\]+", path, re.IGNORECASE):
            return False
        key = (item.id, item.size, item.created_at)
        with self.afc_lock:
            if key in self.screenshot_cache:
                return self.screenshot_cache[key]
            try:
                with self._afc_session() as client:
                    header = client.read_header(path)
            except (AfcError, OSError) as exc:
                raise RuntimeError("无法读取截图信息，请保持 iPhone 解锁后重试。") from exc
            matched = _has_ios_screenshot_marker(header)
            if len(self.screenshot_cache) >= self.MEDIA_LIMIT:
                expired = next((k for k in self.screenshot_cache if k[0] not in self.media_cache), None)
                self.screenshot_cache.pop(expired or next(iter(self.screenshot_cache)))
            self.screenshot_cache[key] = matched
            return matched

    def _attach_recent_thumbnails(
        self, client: AfcClient, items: list[MediaItem]
    ) -> list[MediaItem]:
        self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        result = list(items)
        loaded = self._generate_thumbnails(
            client,
            result,
            max_items=16,
            max_bytes=48 * 1024 * 1024,
            prefetch_image_count=RECENT_IMAGE_CACHE_COUNT,
        )
        for index, item in enumerate(result):
            if item.id in loaded:
                result[index] = replace(item, thumbnail_path=self._thumbnail_cache_path(item))
        return result

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        candidates = [
            item
            for item in items
            if item.kind in {"image", "video"} and item.id not in self.thumbnail_attempted_ids
        ]
        if not candidates:
            return set()
        with self._afc_session() as client:
            return self._generate_thumbnails(
                client,
                candidates,
                max_items=12,
                max_bytes=200 * 1024 * 1024,
            )

    def _generate_thumbnails(
        self,
        client: AfcClient,
        items: list[MediaItem],
        *,
        max_items: int,
        max_bytes: int,
        prefetch_image_count: int = 0,
    ) -> set[str]:
        self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        loaded: set[str] = set()
        remaining_bytes = max_bytes
        recent_images = [item for item in items if item.kind == "image"]
        prefetched_image_ids = {
            item.id for item in recent_images[:prefetch_image_count]
        }
        protected_prefetches: set[Path] = set()

        for item in items:
            if len(loaded) >= max_items or remaining_bytes <= 0:
                break
            maximum_item_size = (
                150 * 1024 * 1024 if item.kind == "video" else 20 * 1024 * 1024
            )
            if (
                item.kind not in {"image", "video"}
                or item.size <= 0
                or item.size > maximum_item_size
                or item.size > remaining_bytes
            ):
                continue
            self.thumbnail_attempted_ids.add(item.id)

            thumbnail_path = self._thumbnail_cache_path(item)
            thumbnail_ready = thumbnail_path.exists()
            prefetch_image = item.id in prefetched_image_ids
            keep_source = item.kind == "video" or prefetch_image
            if keep_source:
                source_path = self._preview_cache_path(item)
            else:
                cache_name = thumbnail_path.stem
                source_path = self.thumbnail_directory / (
                    f"{cache_name}.source{PurePosixPath(item.filename).suffix.lower()}"
                )
            source_ready = (
                source_path.exists() and source_path.stat().st_size == item.size
            )
            if not thumbnail_ready or (prefetch_image and not source_ready):
                try:
                    if not source_ready:
                        partial = source_path.with_name(f"{source_path.name}.part")
                        partial.unlink(missing_ok=True)
                        source_path.parent.mkdir(parents=True, exist_ok=True)
                        client.copy_file(self._remote_path(item), partial)
                        if partial.stat().st_size != item.size:
                            raise RuntimeError("媒体文件下载不完整。")
                        partial.replace(source_path)
                        source_ready = True
                    if not thumbnail_ready:
                        self._create_thumbnail(
                            source_path,
                            thumbnail_path,
                            is_video=item.kind == "video",
                        )
                except Exception:
                    if not thumbnail_ready:
                        thumbnail_path.unlink(missing_ok=True)
                finally:
                    if not keep_source:
                        source_path.unlink(missing_ok=True)

            if prefetch_image and source_ready:
                protected_prefetches.add(source_path)

            if thumbnail_path.exists():
                loaded.add(item.id)
                remaining_bytes -= item.size
        self._prune_caches(
            protected_thumbnails={
                self._thumbnail_cache_path(item)
                for item in items
                if item.id in loaded
            },
            protected_previews={
                self._preview_cache_path(item)
                for item in items
                if item.id in loaded and item.kind == "video"
            }
            | protected_prefetches,
        )
        return loaded

    def _thumbnail_cache_path(self, item: MediaItem) -> Path:
        fingerprint = f"{item.id}\0{item.size}\0{item.created_at.timestamp()}".encode("utf-8")
        cache_name = hashlib.sha256(fingerprint).hexdigest()[:24]
        return self.thumbnail_directory / f"{cache_name}.jpg"

    @staticmethod
    def _create_thumbnail(
        source_path: Path,
        thumbnail_path: Path,
        *,
        is_video: bool = False,
    ) -> None:
        if is_video:
            # Keep OpenCV (and its large native dependency graph) out of the
            # long-lived UI process during normal browsing. The standalone
            # FFmpeg process releases all of its memory as soon as it exits.
            ffmpeg = find_media_tool("ffmpeg")
            if ffmpeg:
                try:
                    result = subprocess.run(
                        [
                            ffmpeg,
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-ss",
                            "0.5",
                            "-i",
                            str(source_path),
                            "-frames:v",
                            "1",
                            "-vf",
                            "scale=720:720:force_original_aspect_ratio=decrease",
                            "-q:v",
                            "3",
                            "-y",
                            str(thumbnail_path),
                        ],
                        capture_output=True,
                        timeout=90,
                        check=False,
                        creationflags=_SUBPROCESS_CREATION_FLAGS,
                    )
                except (OSError, subprocess.SubprocessError):
                    result = None
                if (
                    result is not None
                    and result.returncode == 0
                    and thumbnail_path.exists()
                ):
                    return
                thumbnail_path.unlink(missing_ok=True)

            capture = None
            try:
                import cv2

                capture = cv2.VideoCapture(str(source_path))
                capture.set(cv2.CAP_PROP_POS_MSEC, 500)
                success, frame = capture.read()
                if not success:
                    capture.set(cv2.CAP_PROP_POS_MSEC, 0)
                    success, frame = capture.read()
                if success:
                    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    image = Image.fromarray(rgb)
                    image = ImageOps.contain(image, (720, 720), Image.Resampling.LANCZOS)
                    image.save(thumbnail_path, "JPEG", quality=84, optimize=True)
                    return
            except Exception:
                pass
            finally:
                if capture is not None:
                    capture.release()
            return

        try:
            with Image.open(source_path) as source:
                oriented = ImageOps.exif_transpose(source)
                image = ImageOps.contain(
                    oriented.convert("RGB"), (480, 480), Image.Resampling.LANCZOS
                )
                image.save(thumbnail_path, "JPEG", quality=82, optimize=True)
                return
        except Exception:
            pass

        sips = shutil.which("sips") if platform.system() == "Darwin" else None
        if not sips:
            return
        result = subprocess.run(
            [sips, "-s", "format", "jpeg", "-Z", "480", str(source_path), "--out", str(thumbnail_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=45,
            check=False,
        )
        if result.returncode != 0:
            thumbnail_path.unlink(missing_ok=True)

    def preview_file(self, item: MediaItem) -> Path:
        self.preview_directory.mkdir(parents=True, exist_ok=True)
        destination = self._preview_cache_path(item)
        # Reserve the final cache path before it is checked or downloaded. This
        # closes the gap where another thumbnail worker could prune the file
        # between preview_file() returning and its caller retaining the path.
        self.retain_preview_file(destination)
        try:
            if destination.exists() and destination.stat().st_size == item.size:
                try:
                    destination.touch()
                except OSError:
                    pass
                self._prune_caches(protected_previews={destination})
                return destination

            partial = destination.with_name(f"{destination.name}.part")
            retry_delays = (0.75, 1.5, 3.0, 3.0, 3.0)
            last_error: Exception | None = None
            for attempt in range(len(retry_delays) + 1):
                partial.unlink(missing_ok=True)
                try:
                    with self._afc_session() as client:
                        client.copy_file(self._remote_path(item), partial)
                    if partial.stat().st_size != item.size:
                        raise RuntimeError(
                            "高清媒体下载不完整，请保持 iPhone 解锁后重试。"
                        )
                    last_error = None
                    break
                except (AfcError, OSError, RuntimeError) as exc:
                    last_error = exc
                    partial.unlink(missing_ok=True)
                    with self.afc_lock:
                        self._close_afc_client_locked()
                    if attempt < len(retry_delays):
                        time.sleep(retry_delays[attempt])
            if last_error is not None:
                raise last_error
            partial.replace(destination)
            self._prune_caches(protected_previews={destination})
            return destination
        except Exception:
            self.release_preview_file(destination)
            raise

    def _preview_cache_path(self, item: MediaItem) -> Path:
        self.preview_directory.mkdir(parents=True, exist_ok=True)
        fingerprint = f"{item.id}\0{item.size}\0{item.created_at.timestamp()}".encode("utf-8")
        cache_name = hashlib.sha256(fingerprint).hexdigest()[:24]
        suffix = PurePosixPath(item.filename).suffix.lower() or ".img"
        return self.preview_directory / f"{cache_name}{suffix}"

    def close(self) -> None:
        with self.afc_lock:
            self._close_afc_client_locked()
        self._prune_caches()

    def reset_device_state(self) -> None:
        with self.afc_lock:
            self._close_afc_client_locked()
        self.media_cache.clear()
        self.screenshot_cache.clear()
        self.thumbnail_attempted_ids.clear()
        self.device_identity = self.target_device_id
        self.device_name_loaded = bool(self.target_device_id and self.name != "iPhone")
        if not self.device_name_loaded:
            self.name = "iPhone"
        self.detail = "请通过 USB 连接并解锁手机"


class WpdMediaProvider(BoundedDiskCacheMediaProvider):
    """iPhone 媒体适配器：Windows Portable Devices (WPD/PTP) 通道。

    与 AfcMediaProvider 的区别只在传输层：底层是 wpd-helper.exe 子进程，而不是
    libimobiledevice。缓存、缩略图、预览的约定与 AFC 完全一致，所以上层界面不
    需要区分这两条通道。

    实测约束（详见 native/windows/WpdHelper.cs）：设备枚举在任何身份下都能成功，
    但读取媒体需要 SYSTEM 上下文。因此权限不足时这里不会静默返回空列表，而是
    抛出带说明的错误——"没有照片"和"读不到照片"是两件必须分清的事。

    WPD 相对 AFC 的两点优势：设备直接提供 JPEG 缩略图资源，不需要像 AFC 那样
    下载整个视频再解码取封面；另外能提供设备上报的宽高和时长，AFC 通道拿不到。
    """

    MEDIA_LIMIT = 300
    FAST_SCAN_CAP = 600
    FAST_THUMBNAIL_BATCH = 12
    LISTING_CACHE_MAX_FILE_BYTES = 1024 * 1024
    LISTING_CACHE_MAX_BYTES = 8 * 1024 * 1024
    LISTING_CACHE_MAX_FILES = 16
    REFRESH_INTERVAL_SECONDS = 15.0
    VIDEO_RESERVE = 20
    IMAGE_EXTENSIONS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".dng"}
    VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}
    # 缩略图由设备直接提供，首屏可以比 AFC 多取一些：AFC 每张都要下载原图解码。
    THUMBNAIL_BATCH = 48
    # WPD 缩略图缺少 EXIF。仅当用户打开截图筛选时，分批读取原图。
    SCREENSHOT_BATCH = 4
    SCREENSHOT_MAX_BYTES = 20 * 1024 * 1024

    def __init__(
        self,
        pnp_id: str,
        device_index: int = 0,
        device_name: str | None = None,
    ) -> None:
        self.identifier = pnp_id
        self.target_device_id = pnp_id
        self.device_index = device_index
        namespace = hashlib.sha256(str(pnp_id).encode("utf-8")).hexdigest()[:16]
        cache_root = Path(tempfile.gettempdir()) / "iphone-media-desktop"
        self.thumbnail_directory = cache_root / "wpd-thumbnails" / namespace
        self.preview_directory = cache_root / "previews" / namespace
        self.listing_cache_path = cache_root / "wpd-listings" / f"{namespace}.json"
        prune_cache_directory(
            self.listing_cache_path.parent,
            max_bytes=self.LISTING_CACHE_MAX_BYTES,
            max_files=self.LISTING_CACHE_MAX_FILES,
            protected_paths={self.listing_cache_path},
        )
        self.cache_lock = threading.Lock()
        self.retained_preview_paths: dict[Path, int] = {}
        prune_cache_directory(
            self.thumbnail_directory,
            max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
            max_files=self.CACHE_MAX_FILES,
        )
        prune_cache_directory(
            self.preview_directory,
            max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
            max_files=160,
        )
        self.thumbnail_attempted_ids: set[str] = set()
        self.wpd_lock = threading.RLock()
        self.helper = WpdHelper(device_index=device_index)
        self.media_cache: dict[str, MediaItem] = {}
        # None 表示本轮对象不可读，下一次枚举后重试，不作为识别结论落盘。
        self.screenshot_cache: dict[tuple[str, int, float], bool | None] = {}
        # item.id → (会话内 object_id, persistent_id)。WPD 的 object_id 只在
        # 一次设备会话里有效，每次枚举后必须重新登记。
        self.object_index: dict[str, tuple[str, str | None]] = {}
        self.name = device_name or "iPhone"
        self.detail = self._channel_detail()

    def _channel_detail(self) -> str:
        """设备详情里带上 SYSTEM 通道的状态。

        读媒体需要 SYSTEM 身份，拿不到时列表必然是空的。把原因写在设备详情
        上，用户不必对着空相册猜是自己没照片还是没权限。
        """
        available, reason = system_channel_status()
        if available:
            return "USB · WPD 媒体通道"
        return f"USB · WPD 媒体通道 · {reason}"

    # ---- 标识 -------------------------------------------------------------

    def _item_id(self, obj) -> str:
        """缓存指纹用的稳定 id。

        WPD 的 object_id 是会话级的，重新插拔就会变。如果拿它当 item.id，
        缓存指纹会跟着变，每次重连都白白重算。所以优先用持久唯一 id。
        """
        stable = obj.persistent_id or obj.object_id
        return f"wpd:{self.identifier}:{stable}"

    @staticmethod
    def _kind_of(obj) -> str:
        suffix = PurePosixPath(obj.name or "").suffix.lower()
        return "video" if suffix in WpdMediaProvider.VIDEO_EXTENSIONS else "image"

    @staticmethod
    def _screenshot_key(item: MediaItem) -> tuple[str, int, float]:
        return (item.id, item.size, item.modified_at or item.created_at.timestamp())

    def load_cached_media(self) -> list[MediaItem]:
        """Return the last successful listing for an instant first render.

        This is display-only until the current WPD session completes enumeration;
        session object ids are deliberately never persisted.
        """
        try:
            if self.listing_cache_path.stat().st_size > self.LISTING_CACHE_MAX_FILE_BYTES:
                return []
            payload = json.loads(self.listing_cache_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("version") != 2 or payload.get("device") != self.identifier:
                return []
            records = payload.get("items")
            if not isinstance(records, list):
                return []
            items: list[MediaItem] = []
            cached_references: dict[str, tuple[str, str]] = {}
            screenshot_flags: dict[tuple[str, int, float], bool | None] = {}
            for record in records:
                try:
                    persistent_id = record["persistent_id"]
                    if not isinstance(persistent_id, str):
                        continue
                    item_id = str(record["id"])
                    if not persistent_id or item_id != f"wpd:{self.identifier}:{persistent_id}":
                        continue
                    created = datetime.fromisoformat(record["created_at"])
                    kind = str(record["kind"])
                    if kind not in {"image", "video"}:
                        continue
                    raw_modified = record.get("modified_at")
                    modified_at = float(raw_modified) if raw_modified is not None else None
                    if modified_at is not None and not math.isfinite(modified_at):
                        continue
                    item = MediaItem(
                        id=item_id,
                        filename=str(record["filename"]),
                        kind=kind,
                        created_at=created,
                        size=max(0, int(record.get("size", 0))),
                        modified_at=modified_at,
                    )
                    thumb = self._thumbnail_cache_path(item)
                    if thumb.is_file():
                        item = replace(item, thumbnail_path=thumb)
                    items.append(item)
                    cached_references[item_id] = ("", persistent_id)
                    flag = record.get("screenshot")
                    if kind == "image" and isinstance(flag, bool):
                        screenshot_flags[self._screenshot_key(item)] = flag
                except (KeyError, TypeError, ValueError, OSError):
                    continue
                if len(items) >= self.MEDIA_LIMIT:
                    break
            # A persistent ID can be resolved in a fresh WPD session, unlike
            # an object ID. This keeps cached cards usable before enumeration.
            self.object_index.update(cached_references)
            self.screenshot_cache = screenshot_flags
            return items[: self.MEDIA_LIMIT]
        except (OSError, ValueError, TypeError):
            return []

    def _save_listing_cache(self, items: list[MediaItem]) -> None:
        """Keep one bounded, metadata-only snapshot per connected iPhone."""
        try:
            self.listing_cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 2,
                "device": self.identifier,
                "saved_at": datetime.now().isoformat(timespec="seconds"),
                "items": [
                    {
                        "id": item.id,
                        "persistent_id": self.object_index[item.id][1],
                        "filename": item.filename,
                        "kind": item.kind,
                        "created_at": item.created_at.isoformat(),
                        "size": item.size,
                        "modified_at": item.modified_at,
                        "screenshot": self.screenshot_cache.get(self._screenshot_key(item)),
                    }
                    for item in items[: self.MEDIA_LIMIT]
                    if item.id in self.object_index and self.object_index[item.id][1]
                ],
            }
            encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(encoded) > self.LISTING_CACHE_MAX_FILE_BYTES:
                return
            temporary = self.listing_cache_path.with_suffix(".json.tmp")
            temporary.write_bytes(encoded)
            temporary.replace(self.listing_cache_path)
            prune_cache_directory(
                self.listing_cache_path.parent,
                max_bytes=self.LISTING_CACHE_MAX_BYTES,
                max_files=self.LISTING_CACHE_MAX_FILES,
                protected_paths={self.listing_cache_path},
            )
        except (OSError, TypeError, ValueError):
            # A cache write must never turn a successful phone read into a failure.
            pass

    # ---- 设备状态 ---------------------------------------------------------

    def device_connected(self) -> bool:
        with self.wpd_lock:
            try:
                devices = self.helper.devices()
            except WpdError:
                return False
        if not devices:
            return False
        if self.target_device_id:
            return any(device.pnp_id == self.target_device_id for device in devices)
        return self.device_index < len(devices)

    def active_device_key(self) -> str | None:
        return f"wpd:{self.identifier}"

    def active_device_identifier(self) -> str | None:
        return self.identifier

    def media_refresh_interval_seconds(self) -> float:
        return self.REFRESH_INTERVAL_SECONDS

    # ---- 枚举 -------------------------------------------------------------

    def list_media(self) -> list[MediaItem]:
        return self._list_media(scan_cap=0)[0]

    def list_media_fast(self) -> tuple[list[MediaItem], bool]:
        """Build a quick first page; the app follows it with an exact full scan."""
        return self._list_media(scan_cap=self.FAST_SCAN_CAP)

    def _list_media(self, *, scan_cap: int) -> tuple[list[MediaItem], bool]:
        self.thumbnail_attempted_ids.clear()
        with self.wpd_lock:
            self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
            objects, meta = self.helper.list_media(
                limit=self.MEDIA_LIMIT,
                thumbnail_directory=self.thumbnail_directory,
                thumbnail_count=(
                    self.FAST_THUMBNAIL_BATCH if scan_cap else self.THUMBNAIL_BATCH
                ),
                scan_cap=scan_cap,
            )
        if meta.get("device_id") and meta["device_id"] != self.identifier:
            raise RuntimeError("iPhone 连接顺序已变化，请刷新设备后重试。")
        if meta.get("device_name"):
            self.name = str(meta["device_name"])

        # 与 AFC 相同的取舍：先给视频留出固定名额，再按时间补齐，避免整个
        # 列表被照片占满。助手已经按拍摄时间倒序返回。
        videos = [obj for obj in objects if self._kind_of(obj) == "video"]
        images = [obj for obj in objects if self._kind_of(obj) != "video"]
        selected_videos = videos[: self.VIDEO_RESERVE]
        remaining_slots = self.MEDIA_LIMIT - len(selected_videos)
        selected = selected_videos + images[:remaining_slots]
        if len(selected) < self.MEDIA_LIMIT:
            chosen = {obj.object_id for obj in selected}
            selected.extend(obj for obj in objects if obj.object_id not in chosen)
            selected = selected[: self.MEDIA_LIMIT]
        selected.sort(
            key=lambda obj: obj.created or obj.modified or datetime.fromtimestamp(0),
            reverse=True,
        )

        items: list[MediaItem] = []
        active_cache: dict[str, MediaItem] = {}
        object_index: dict[str, tuple[str, str | None]] = {}
        for obj in selected:
            item_id = self._item_id(obj)
            object_index[item_id] = (obj.object_id, obj.persistent_id)
            cached = self.media_cache.get(item_id)
            created_at = obj.created or obj.modified or datetime.fromtimestamp(0)
            modified = obj.modified or obj.created
            modified_at = modified.timestamp() if modified else None
            if (
                cached is not None and cached.size == obj.size and cached.created_at == created_at
                and cached.modified_at == modified_at and cached.filename == obj.name
            ):
                items.append(cached)
                active_cache[item_id] = cached
                continue
            media_item = MediaItem(
                id=item_id,
                filename=obj.name or "未命名",
                kind=self._kind_of(obj),
                created_at=created_at,
                size=obj.size,
                modified_at=modified_at,
            )
            adopted = self._adopt_thumbnail(media_item, obj)
            if adopted is not None:
                media_item = replace(media_item, thumbnail_path=adopted)
            items.append(media_item)
            active_cache[item_id] = media_item

        with self.wpd_lock:
            self.media_cache = active_cache
            self.object_index = object_index
            self.screenshot_cache = {
                key: flag for key, flag in self.screenshot_cache.items()
                if key[0] in object_index and flag is not None
            }
        self.detail = self._channel_detail()
        partial = bool(meta.get("partial"))
        if not partial:
            self._save_listing_cache(items)
        return items, partial

    def _adopt_thumbnail(self, item: MediaItem, obj) -> Path | None:
        """把助手顺手取回的缩略图挪到缓存指纹路径上。

        挪过去之后它就归 _prune_caches 统一管理，不必再单独维护一套清理逻辑。
        """
        source = obj.thumbnail_path
        if source is None or obj.thumbnail_is_original:
            # 设备没有单独的缩略图资源时拿到的是原图，不能当缩略图放进缓存。
            return None
        target = self._thumbnail_cache_path(item)
        try:
            if not source.exists():
                return None
            if target.exists():
                source.unlink(missing_ok=True)
            else:
                source.replace(target)
        except OSError:
            return None
        return target

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        candidates = [
            item
            for item in items
            if item.kind in {"image", "video"}
            and item.id not in self.thumbnail_attempted_ids
            and item.id in self.object_index
            and self.object_index[item.id][0]
        ][: self.THUMBNAIL_BATCH]
        if not candidates:
            return set()
        self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        loaded: set[str] = set()
        loaded_paths: set[Path] = set()
        for item in candidates:
            self.thumbnail_attempted_ids.add(item.id)
            destination = self._thumbnail_cache_path(item)
            if destination.exists():
                loaded.add(item.id)
                loaded_paths.add(destination)
                continue
            object_id, persistent_id = self.object_index[item.id]
            try:
                with self.wpd_lock:
                    transfer = self.helper.thumbnail(
                        destination,
                        object_id=object_id,
                        persistent_id=persistent_id,
                    )
            except WpdError:
                continue
            if transfer.is_original or (item.size and transfer.bytes_written == item.size):
                # 设备没提供缩略图，这一项交给兜底图，不要为它留下原图副本。
                destination.unlink(missing_ok=True)
                continue
            loaded.add(item.id)
            loaded_paths.add(destination)
        if loaded_paths:
            self._prune_caches(protected_thumbnails=loaded_paths)
        return loaded

    # ---- 读取 -------------------------------------------------------------

    def _read_screenshot_marker(self, item: MediaItem, *, keep_preview: bool) -> bool | None:
        preview = self._preview_cache_path(item)
        if preview.is_file() and preview.stat().st_size == item.size:
            with preview.open("rb") as stream:
                return _has_ios_screenshot_marker(stream.read(64 * 1024))
        # WPD 助手只支持整文件读取。最近几张匹配项转入有界预览缓存，
        # 避免双击后又排在缩略图和整库枚举后面，重新读取同一张原图。
        with tempfile.TemporaryDirectory(prefix="pmd-ios-") as directory:
            target = Path(directory) / "source"
            try:
                self._read_object(item, target)
            except WpdError as exc:
                if exc.code in ("object_not_found", "read_failed"):
                    return None
                raise
            if target.stat().st_size != item.size:
                return None
            with target.open("rb") as stream:
                matched = _has_ios_screenshot_marker(stream.read(64 * 1024))
            if matched and keep_preview:
                try:
                    preview.parent.mkdir(parents=True, exist_ok=True)
                    target.replace(preview)
                    self._prune_caches(protected_previews={preview})
                except OSError:
                    pass  # 缓存失败不改变识别结果
            return matched

    def ios_screenshots(
        self, images: list[MediaItem], ensure_current: Callable[[], None]
    ) -> tuple[set[str], int, int]:
        """从最新图片开始，每次可见轮询只处理一小批。未完成时保留已识别项。"""
        keys = {
            self._screenshot_key(item): item
            for item in images[:self.MEDIA_LIMIT]
            if 0 < item.size <= self.SCREENSHOT_MAX_BYTES
        }
        skipped = len(images) - len(keys)
        started = time.monotonic()
        reads = recent_matches = 0
        for key, item in keys.items():
            if key in self.screenshot_cache:
                recent_matches += int(self.screenshot_cache.get(key) is True)
                continue
            # 后台整库核对可能持锁几十秒，这时立即显示已有识别结果。
            if reads >= self.SCREENSHOT_BATCH or time.monotonic() - started >= 2.0:
                break
            if not self.wpd_lock.acquire(blocking=False):
                break
            try:
                ensure_current()
                # 磁盘首屏只有持久 ID，等待本轮枚举补齐会话 ID。
                if not self.object_index.get(item.id, ("", None))[0]:
                    continue
                if key in self.screenshot_cache:
                    continue
                found = self._read_screenshot_marker(
                    item, keep_preview=recent_matches < RECENT_IMAGE_CACHE_COUNT,
                )
                ensure_current()
                recent_matches += int(found is True)
                reads += 1
                if len(self.screenshot_cache) >= self.MEDIA_LIMIT:
                    self.screenshot_cache = {k: v for k, v in self.screenshot_cache.items() if k in keys}
                self.screenshot_cache[key] = found
            except (OSError, WpdError) as exc:
                raise RuntimeError("无法读取截图信息，请保持 iPhone 解锁后重试。") from exc
            finally:
                self.wpd_lock.release()
        flags = self.screenshot_cache.copy()
        matched = {key[0] for key in keys if flags.get(key)}
        skipped += sum(key in flags and flags[key] is None for key in keys)
        return matched, len(keys.keys() - flags.keys()), skipped

    def _read_object(self, item: MediaItem, destination: Path) -> None:
        with self.wpd_lock:
            # A cold-start card may initially only have a persistent ID. If a
            # scan finishes while this read waits for the lock, use its fresh
            # session object ID instead of forcing a second full ID walk.
            reference = self.object_index.get(item.id)
            if reference is None:
                raise RuntimeError("媒体标识已失效，请刷新设备后重试。")
            object_id, persistent_id = reference
            self.helper.read(
                destination,
                object_id=object_id,
                persistent_id=persistent_id,
            )

    def preview_file(self, item: MediaItem) -> Path:
        self.preview_directory.mkdir(parents=True, exist_ok=True)
        destination = self._preview_cache_path(item)
        # 先占位再检查，堵住"另一个缩略图任务在返回和持有之间把文件清掉"的空隙。
        self.retain_preview_file(destination)
        try:
            if destination.exists() and destination.stat().st_size == item.size:
                try:
                    destination.touch()
                except OSError:
                    pass
                self._prune_caches(protected_previews={destination})
                return destination

            partial = destination.with_name(f"{destination.name}.part")
            retry_delays = (0.75, 1.5, 3.0, 3.0, 3.0)
            last_error: Exception | None = None
            for attempt in range(len(retry_delays) + 1):
                partial.unlink(missing_ok=True)
                try:
                    self._read_object(item, partial)
                    if item.size and partial.stat().st_size != item.size:
                        raise RuntimeError(
                            "高清媒体下载不完整，请保持 iPhone 解锁后重试。"
                        )
                    last_error = None
                    break
                except (WpdError, OSError, RuntimeError) as exc:
                    last_error = exc
                    partial.unlink(missing_ok=True)
                    if attempt < len(retry_delays):
                        time.sleep(retry_delays[attempt])
            if last_error is not None:
                raise last_error
            partial.replace(destination)
            self._prune_caches(protected_previews={destination})
            return destination
        except Exception:
            self.release_preview_file(destination)
            raise

    # ---- 生命周期 ---------------------------------------------------------

    def close(self) -> None:
        with self.wpd_lock:
            self.media_cache.clear()
            self.object_index.clear()
            self.screenshot_cache.clear()
        self._prune_caches()

    def reset_device_state(self) -> None:
        with self.wpd_lock:
            self.media_cache.clear()
            self.object_index.clear()
            self.screenshot_cache.clear()
            self.thumbnail_attempted_ids.clear()
        self.detail = "请通过 USB 连接并解锁手机"


@dataclass(frozen=True)
class AndroidDevice:
    serial: str
    state: str
    model: str


@dataclass(frozen=True)
class AndroidMediaRecord:
    serial: str
    media_id: str
    remote_path: str


_ANDROID_HELPER_JAR_SHA256 = "ab15272ed075db8aa24c75249a2a2eb253d70ab019a980010788a033085e6368"
_ANDROID_HELPER_REMOTE_JAR = "/data/local/tmp/pmd-media-helper.jar"
_ANDROID_HELPER_START_TIMEOUT = 6.0
_ANDROID_HELPER_MIN_SDK = 31
_ANDROID_HELPER_MAX_RESPONSE = 5 * 1024 * 1024
_ANDROID_HELPER_MAX_THUMBNAIL_BYTES = 512 * 1024
_ANDROID_HELPER_MAX_THUMBNAIL_SIDE = 4096


class _AndroidHelperStartCancelled(Exception):
    """helper 启动被 close() 或调用截止时间取消。"""


class _AndroidHelperUnsupported(Exception):
    """设备 Android API 低于 helper 支持的最低版本（API 31）。"""


class _AndroidMediaHelper:
    """常驻 Android shell-UID helper：加速 MediaStore 列表、缩略图和变更指纹。

    所有请求走 adb forward 的本地回环 + 随机 token；helper 进程随 adb shell
    存活，stdin 关闭时退出。任何失败都由 AndroidMediaProvider 回退原 ADB 路径，
    不影响原有功能、协议或界面。
    """

    def __init__(self, provider: "AndroidMediaProvider") -> None:
        self.provider = provider
        self._cond = threading.Condition(threading.RLock())
        self._process: subprocess.Popen[str] | None = None
        self._local_port: int | None = None
        self._serial: str | None = None
        self._token: str | None = None
        self._generation = 0
        self._starting = False
        self._closed = False
        self._retry_after = 0.0
        self._failure_count = 0
        self._jar_path: Path | None = None
        self._jar_checked = False
        self._device_info: dict[str, str] | None = None
        self._connections: queue.LifoQueue[tuple[int, int, http.client.HTTPConnection]] = queue.LifoQueue()
        self._warm_thread: threading.Thread | None = None
        self._cancel_event: threading.Event | None = None
        self._launch_proc: subprocess.Popen[str] | None = None
        self._launch_port: int | None = None
        self._launch_serial: str | None = None
        self._pending_cleanup = 0
        self._sdk_by_serial: dict[str, int] = {}
        self._unsupported_serial: str | None = None

    @staticmethod
    def _find_jar() -> Path | None:
        explicit = os.environ.get("PMD_ANDROID_HELPER_JAR")
        here = Path(__file__).resolve().parent
        candidates: list[Path] = []
        if explicit:
            candidates.append(Path(explicit).expanduser())
        candidates.extend(
            [
                here / "desktop" / "native" / "android-media-helper.jar",
                here / "app" / "native" / "android-media-helper.jar",
                here / "native" / "android-media-helper.jar",
                Path(sys.executable).resolve().parent / "native" / "android-media-helper.jar",
            ]
        )
        for candidate in candidates:
            try:
                if not candidate.is_file() or candidate.stat().st_size > 2 * 1024 * 1024:
                    continue
                if hashlib.sha256(candidate.read_bytes()).hexdigest() == _ANDROID_HELPER_JAR_SHA256:
                    return candidate
            except OSError:
                continue
        return None

    def warm(self, serial: str | None) -> None:
        if not serial:
            return
        with self._cond:
            if self._closed or self._starting or serial == self._unsupported_serial:
                return
            proc = self._process
            if proc is not None and proc.poll() is None and self._serial == serial:
                return
            if self._warm_thread is not None and self._warm_thread.is_alive():
                return
            if time.monotonic() < self._retry_after:
                return
            thread = threading.Thread(
                target=self._warm_worker,
                args=(serial,),
                name="pmd-android-helper-warm",
                daemon=True,
            )
            self._warm_thread = thread
        thread.start()

    def _warm_worker(self, serial: str) -> None:
        try:
            self._ensure_ready(serial, _ANDROID_HELPER_START_TIMEOUT)
        except Exception:  # noqa: BLE001 - 预热失败由调用方自动回退原路径
            pass

    def _snapshot_locked(self, serial: str | None) -> tuple[int, int, str, dict[str, str] | None] | None:
        proc = self._process
        if (
            self._closed
            or proc is None
            or proc.poll() is not None
            or not self._local_port
            or not self._token
            or (serial is not None and self._serial != serial)
        ):
            return None
        return self._generation, self._local_port, self._token, self._device_info

    def _record_start_failure_locked(self) -> None:
        self._failure_count = min(self._failure_count + 1, 6)
        delay = min(30.0, 1.5 * (2 ** (self._failure_count - 1)))
        self._retry_after = time.monotonic() + delay

    def _ensure_ready(
        self,
        serial: str | None,
        timeout: float = 2.0,
        *,
        allow_start: bool = True,
    ) -> tuple[int, int, str] | None:
        if not serial:
            return None
        deadline = time.monotonic() + max(0.0, timeout)
        old: tuple[subprocess.Popen[str] | None, int | None, str | None] | None = None
        cancel_event: threading.Event
        with self._cond:
            while True:
                if self._closed or serial == self._unsupported_serial:
                    return None
                if time.monotonic() < self._retry_after:
                    return None
                snapshot = self._snapshot_locked(serial)
                if snapshot is not None:
                    return snapshot[0], snapshot[1], snapshot[2]
                if self._starting:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not allow_start:
                        return None
                    self._cond.wait(min(remaining, 0.2))
                    continue
                if not allow_start:
                    return None
                if self._process is not None or self._local_port is not None:
                    old = (self._process, self._local_port, self._serial)
                    self._process = None
                    self._local_port = None
                    self._serial = None
                    self._token = None
                    self._device_info = None
                    self._generation += 1
                self._starting = True
                cancel_event = threading.Event()
                self._cancel_event = cancel_event
                self._launch_serial = serial
                self._launch_proc = None
                self._launch_port = None
                break
        if old is not None:
            try:
                self._stop_process(*old)
            except Exception:  # noqa: BLE001 - 旧进程清理失败不能卡住启动状态
                pass
        with self._cond:
            if self._closed or cancel_event.is_set():
                self._starting = False
                if self._cancel_event is cancel_event:
                    self._cancel_event = None
                    self._launch_proc = None
                    self._launch_port = None
                    self._launch_serial = None
                self._cond.notify_all()
                return None
            if time.monotonic() >= deadline:
                self._starting = False
                if self._cancel_event is cancel_event:
                    self._cancel_event = None
                    self._launch_proc = None
                    self._launch_port = None
                    self._launch_serial = None
                self._record_start_failure_locked()
                self._cond.notify_all()
                return None
        started: tuple[subprocess.Popen[str], int, str, dict[str, str]] | None = None
        unsupported = False
        cancelled = False
        try:
            started = self._launch(serial, deadline, cancel_event)
        except _AndroidHelperUnsupported:
            unsupported = True
        except _AndroidHelperStartCancelled:
            cancelled = True
        except Exception:  # noqa: BLE001 - 失败后回退原 ADB 路径
            started = None
        cleanup: tuple[subprocess.Popen[str], int, str, dict[str, str]] | None = None
        with self._cond:
            self._starting = False
            if self._cancel_event is cancel_event:
                self._cancel_event = None
                self._launch_proc = None
                self._launch_port = None
                self._launch_serial = None
            if started is not None and not self._closed and not cancel_event.is_set():
                proc, local_port, token, device_info = started
                self._process = proc
                self._local_port = local_port
                self._serial = serial
                self._token = token
                self._device_info = device_info
                self._generation += 1
                self._retry_after = 0.0
                self._failure_count = 0
                self._cond.notify_all()
                return self._generation, local_port, token
            if unsupported:
                self._unsupported_serial = serial
            else:
                cleanup = started
                if cleanup is not None:
                    self._pending_cleanup += 1
                if not self._closed and not cancelled:
                    self._record_start_failure_locked()
            self._cond.notify_all()
        if cleanup is not None:
            proc, local_port, _token, _info = cleanup
            try:
                self._stop_process(proc, local_port, serial)
            except Exception:  # noqa: BLE001 - 已关闭/超时后清理尽力而为
                pass
            finally:
                with self._cond:
                    self._pending_cleanup -= 1
                    self._cond.notify_all()
        return None

    @staticmethod
    def _check_start(deadline: float, cancel_event: threading.Event) -> float:
        if cancel_event.is_set():
            raise _AndroidHelperStartCancelled()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("helper launch timeout")
        return remaining

    def _run_command(
        self,
        command: list[str],
        *,
        timeout: float,
        deadline: float,
        cancel_event: threading.Event,
        capture_stdout: bool = False,
    ) -> subprocess.CompletedProcess[bytes]:
        remaining = min(timeout, self._check_start(deadline, cancel_event))
        stdout = subprocess.PIPE if capture_stdout else subprocess.DEVNULL
        proc = subprocess.Popen(
            command,
            stdout=stdout,
            stderr=subprocess.DEVNULL,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        try:
            end = time.monotonic() + remaining
            while proc.poll() is None:
                if cancel_event.is_set():
                    raise _AndroidHelperStartCancelled()
                if time.monotonic() >= end:
                    raise subprocess.TimeoutExpired(command, timeout)
                time.sleep(0.02)
            output = b""
            if capture_stdout and proc.stdout is not None:
                output = proc.stdout.read()
            return subprocess.CompletedProcess(command, proc.returncode, output, b"")
        except BaseException:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
            raise
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

    def _launch(
        self,
        serial: str,
        deadline: float,
        cancel_event: threading.Event,
    ) -> tuple[subprocess.Popen[str], int, str, dict[str, str]]:
        adb = self.provider.adb_path
        if adb is None:
            raise RuntimeError("adb unavailable")
        with self._cond:
            if self._closed or cancel_event.is_set():
                raise _AndroidHelperStartCancelled()
            if not self._jar_checked:
                self._jar_path = self._find_jar()
                self._jar_checked = True
            jar = self._jar_path
            sdk = self._sdk_by_serial.get(serial)
        if jar is None:
            raise RuntimeError("helper jar unavailable")
        # host 侧先核对 API 级别：D8 在 --min-api 31 下会折叠 jar 内的
        # Build.VERSION.SDK_INT 判断，低版本不能靠 dex 门禁。
        if sdk is None:
            sdk_result = self._run_command(
                [
                    str(adb),
                    "-s",
                    serial,
                    "shell",
                    "getprop",
                    "ro.build.version.sdk",
                ],
                timeout=4.0,
                deadline=deadline,
                cancel_event=cancel_event,
                capture_stdout=True,
            )
            if sdk_result.returncode != 0:
                raise RuntimeError("helper sdk probe failed")
            sdk_text = (sdk_result.stdout or b"").decode("utf-8", "replace").strip()
            if not sdk_text.isdigit():
                raise RuntimeError("helper sdk unknown")
            sdk = int(sdk_text)
            with self._cond:
                self._sdk_by_serial[serial] = sdk
        if sdk < _ANDROID_HELPER_MIN_SDK:
            raise _AndroidHelperUnsupported()
        if adb_shell_v2.should_use_shell_v2():
            remaining = min(10.0, self._check_start(deadline, cancel_event))
            try:
                adb_shell_v2.push_file(
                    serial=serial,
                    local_path=jar,
                    remote_path=_ANDROID_HELPER_REMOTE_JAR,
                    timeout=remaining,
                    adb_path=str(adb),
                    mode=0o644,
                    atomic=True,
                    verify_size=True,
                    cancel_event=cancel_event,
                )
            except adb_shell_v2.AdbOperationCancelled:
                raise _AndroidHelperStartCancelled() from None
            except (adb_shell_v2.AdbShellV2Error, TimeoutError, OSError) as exc:
                raise RuntimeError("helper push failed") from exc
        else:
            pushed = self._run_command(
                [str(adb), "-s", serial, "push", str(jar), _ANDROID_HELPER_REMOTE_JAR],
                timeout=10.0,
                deadline=deadline,
                cancel_event=cancel_event,
            )
            if pushed.returncode != 0:
                raise RuntimeError("helper push failed")
        self._check_start(deadline, cancel_event)
        token = secrets.token_urlsafe(24)
        command = [
            str(adb),
            "-s",
            serial,
            "shell",
            f"CLASSPATH={_ANDROID_HELPER_REMOTE_JAR} app_process /system/bin com.pmd.media.MediaHelper",
        ]
        proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=_SUBPROCESS_CREATION_FLAGS,
        )
        output: queue.Queue[str | None] = queue.Queue(maxsize=64)
        ready_event = threading.Event()

        def read_output() -> None:
            try:
                if proc.stdout is not None:
                    for line in proc.stdout:
                        if ready_event.is_set():
                            continue
                        try:
                            output.put_nowait(line.rstrip("\r\n"))
                        except queue.Full:
                            pass
            except Exception:  # noqa: BLE001 - 管道关闭
                pass
            finally:
                if not ready_event.is_set():
                    try:
                        output.put_nowait(None)
                    except queue.Full:
                        pass

        threading.Thread(
            target=read_output,
            name="pmd-android-helper-read",
            daemon=True,
        ).start()
        local_port: int | None = None
        try:
            with self._cond:
                if self._closed or cancel_event.is_set():
                    raise _AndroidHelperStartCancelled()
                self._launch_proc = proc
                self._launch_serial = serial
            if proc.stdin is None:
                raise RuntimeError("helper stdin unavailable")
            try:
                proc.stdin.write(token + "\n")
                proc.stdin.flush()
            except OSError as exc:
                raise RuntimeError("helper stdin unavailable") from exc
            ready_deadline = min(deadline, time.monotonic() + 5.0)
            device_port: int | None = None
            while True:
                self._check_start(ready_deadline, cancel_event)
                remaining = max(0.01, min(0.1, ready_deadline - time.monotonic()))
                try:
                    line = output.get(timeout=remaining)
                except queue.Empty:
                    continue
                if line is None:
                    raise RuntimeError("helper exited during startup")
                match = re.search(r"PMD_MEDIA_HELPER_READY\s+pid=\d+\s+port=(\d+)", line)
                if match:
                    device_port = int(match.group(1))
                    break
            ready_event.set()
            if device_port is None:
                raise RuntimeError("helper ready timeout")
            forwarded = self._run_command(
                [str(adb), "-s", serial, "forward", "tcp:0", f"tcp:{device_port}"],
                timeout=5.0,
                deadline=deadline,
                cancel_event=cancel_event,
                capture_stdout=True,
            )
            if forwarded.returncode != 0:
                raise RuntimeError("helper forward failed")
            port_text = (forwarded.stdout or b"").decode("utf-8", "replace")
            port_lines = [line.strip() for line in port_text.splitlines() if line.strip()]
            if not port_lines or not port_lines[-1].isdigit():
                raise RuntimeError("helper forward bad port")
            local_port = int(port_lines[-1])
            with self._cond:
                if self._closed or cancel_event.is_set():
                    raise _AndroidHelperStartCancelled()
                self._launch_port = local_port
                self._launch_serial = serial
            info = self._fetch_device_info(local_port, token, deadline, cancel_event)
            self._check_start(deadline, cancel_event)
            return proc, local_port, token, info
        except BaseException:
            ready_event.set()
            if local_port is not None:
                self._remove_forward(adb, serial, local_port)
            self._stop_process(proc, None, serial)
            with self._cond:
                if self._launch_proc is proc:
                    self._launch_proc = None
                if self._launch_port == local_port:
                    self._launch_port = None
                if self._launch_serial == serial:
                    self._launch_serial = None
            raise

    @staticmethod
    def _fetch_device_info(
        local_port: int,
        token: str,
        deadline: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, str]:
        if cancel_event is not None and cancel_event.is_set():
            return {}
        timeout = 2.0
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {}
            timeout = min(timeout, remaining)
        conn: http.client.HTTPConnection | None = None
        try:
            conn = http.client.HTTPConnection("127.0.0.1", local_port, timeout=timeout)
            conn.request("GET", "/device", headers={"X-Pmd-Token": token, "Connection": "close"})
            response = conn.getresponse()
            body = response.read(65536)
            if cancel_event is not None and cancel_event.is_set():
                return {}
            if response.status != 200:
                return {}
            result: dict[str, str] = {}
            for line in body.decode("utf-8", "replace").splitlines():
                if "=" in line:
                    key, value = line.split("=", 1)
                    result[key] = value
            return result
        except Exception:  # noqa: BLE001 - 设备属性另有 getprop 回退
            return {}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _acquire_connection(
        self, generation: int, port: int, timeout: float, *, allow_pool: bool
    ) -> tuple[int, int, http.client.HTTPConnection]:
        if allow_pool:
            while True:
                try:
                    item = self._connections.get_nowait()
                except queue.Empty:
                    break
                gen, conn_port, conn = item
                if gen != generation or conn_port != port:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    continue
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except Exception:
                        pass
                conn.timeout = timeout
                return gen, conn_port, conn
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        return generation, port, conn

    def _http_fetch(
        self,
        generation: int,
        port: int,
        token: str,
        path: str,
        timeout: float,
        *,
        allow_pool: bool,
    ) -> tuple[bytes | None, str | None]:
        """Return (body, failure). failure is "timeout"/"transport"/None.

        Non-200 responses are not retried. A timeout is not a generic transport
        failure: callers must not replay the full timeout synchronously.
        """
        gen, conn_port, conn = self._acquire_connection(
            generation, port, timeout, allow_pool=allow_pool
        )
        try:
            conn.request(
                "GET",
                path,
                headers={"X-Pmd-Token": token, "Connection": "keep-alive"},
            )
            response = conn.getresponse()
            body = response.read(_ANDROID_HELPER_MAX_RESPONSE + 1)
            status = response.status
            close = (response.getheader("Connection", "") or "").lower() == "close"
        except (TimeoutError, socket.timeout):
            try:
                conn.close()
            except Exception:
                pass
            return None, "timeout"
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            return None, "transport"
        if status != 200 or len(body) > _ANDROID_HELPER_MAX_RESPONSE:
            try:
                conn.close()
            except Exception:
                pass
            return None, None
        if close:
            try:
                conn.close()
            except Exception:
                pass
        else:
            with self._cond:
                keep = (
                    not self._closed
                    and gen == self._generation
                    and conn_port == port
                    and self._local_port == port
                )
            if keep:
                self._connections.put((gen, conn_port, conn))
            else:
                try:
                    conn.close()
                except Exception:
                    pass
        return body, None

    def request(
        self,
        path: str,
        *,
        serial: str | None,
        timeout: float = 5.0,
        start_timeout: float = 2.0,
        allow_start: bool = True,
    ) -> bytes | None:
        snapshot = self._ensure_ready(
            serial, start_timeout, allow_start=allow_start
        )
        if snapshot is None:
            return None
        generation, port, token = snapshot
        for attempt in range(2):
            body, failure = self._http_fetch(
                generation,
                port,
                token,
                path,
                timeout,
                allow_pool=attempt == 0,
            )
            if body is not None:
                return body
            if failure is None:
                return None
            if failure == "timeout":
                # 超时不重复等待第二个完整超时；先短 ping 判断是否仍健康，
                # 健康则短暂冷却后下一次走原 ADB 回退，不误杀正在工作的 helper。
                if not self._helper_alive(generation, port, token):
                    self._invalidate(generation)
                else:
                    with self._cond:
                        if generation == self._generation:
                            self._retry_after = max(
                                self._retry_after, time.monotonic() + 1.5
                            )
                return None
            if attempt == 1:
                if not self._helper_alive(generation, port, token):
                    self._invalidate(generation)
                return None
        return None

    def _helper_alive(self, generation: int, port: int, token: str) -> bool:
        with self._cond:
            if self._closed or generation != self._generation or self._local_port != port:
                return False
        body, failure = self._http_fetch(
            generation,
            port,
            token,
            "/ping",
            0.75,
            allow_pool=False,
        )
        return failure is None and body == b"ok"

    def ensure(self, serial: str | None, timeout: float = 1.5) -> bool:
        return self._ensure_ready(serial, timeout, allow_start=True) is not None

    def device_info(self, serial: str | None) -> dict[str, str] | None:
        with self._cond:
            if self._snapshot_locked(serial) is None:
                return None
            return dict(self._device_info) if self._device_info is not None else None

    def _invalidate(self, generation: int) -> None:
        state: tuple[subprocess.Popen[str] | None, int | None, str | None] | None = None
        with self._cond:
            if generation != self._generation:
                return
            if self._process is None and self._local_port is None:
                return
            state = (self._process, self._local_port, self._serial)
            self._process = None
            self._local_port = None
            self._serial = None
            self._token = None
            self._device_info = None
            self._generation += 1
            self._record_start_failure_locked()
            self._cond.notify_all()
        self._close_connections()
        if state is not None:
            self._stop_process(*state)

    def _close_connections(self) -> None:
        while True:
            try:
                _gen, _port, conn = self._connections.get_nowait()
            except queue.Empty:
                return
            try:
                conn.close()
            except Exception:
                pass

    def _remove_forward(self, adb: Path, serial: str | None, local_port: int) -> None:
        commands = []
        if serial:
            commands.append([str(adb), "-s", serial, "forward", "--remove", f"tcp:{local_port}"])
        commands.append([str(adb), "forward", "--remove", f"tcp:{local_port}"])
        for command in commands:
            try:
                result = subprocess.run(
                    command,
                    capture_output=True,
                    timeout=1.0,
                    check=False,
                    creationflags=_SUBPROCESS_CREATION_FLAGS,
                )
                if result.returncode == 0:
                    return
            except Exception:  # noqa: BLE001 - 清理尽力而为
                continue

    def _stop_process(
        self,
        proc: subprocess.Popen[str] | None,
        local_port: int | None,
        serial: str | None,
    ) -> None:
        if proc is not None:
            try:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except Exception:
                        pass
                try:
                    proc.wait(timeout=0.4)
                except subprocess.TimeoutExpired:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=0.4)
                    except subprocess.TimeoutExpired:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        try:
                            proc.wait(timeout=0.4)
                        except Exception:
                            pass
            except Exception:  # noqa: BLE001 - 清理尽力而为
                pass
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
        if local_port is not None and serial:
            adb = self.provider.adb_path
            if adb is not None:
                self._remove_forward(adb, serial, local_port)

    def close(self) -> None:
        state: tuple[subprocess.Popen[str] | None, int | None, str | None] | None = None
        pending: tuple[subprocess.Popen[str] | None, int | None, str | None] | None = None
        already_closed = False
        with self._cond:
            if self._closed:
                already_closed = True
            else:
                self._closed = True
                if self._cancel_event is not None:
                    self._cancel_event.set()
                state = (self._process, self._local_port, self._serial)
                pending = (self._launch_proc, self._launch_port, self._launch_serial)
                self._process = None
                self._local_port = None
                self._serial = None
                self._token = None
                self._device_info = None
                self._launch_proc = None
                self._launch_port = None
                self._launch_serial = None
                self._generation += 1
                self._cond.notify_all()
        self._close_connections()
        if state is not None:
            try:
                self._stop_process(*state)
            except Exception:  # noqa: BLE001 - 关闭时清理尽力而为
                pass
        if (
            not already_closed
            and pending is not None
            and (pending[0] is not None or pending[1] is not None)
        ):
            try:
                self._stop_process(*pending)
            except Exception:  # noqa: BLE001
                pass
        if not already_closed:
            wait_deadline = time.monotonic() + 4.0
            with self._cond:
                while self._starting or self._pending_cleanup > 0:
                    remaining = wait_deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._cond.wait(min(0.1, remaining))


class AndroidMediaProvider(BoundedDiskCacheMediaProvider):
    MEDIA_LIMIT = 100
    VIDEO_THUMBNAIL_LIMIT = 60 * 1024 * 1024
    IMAGE_THUMBNAIL_LIMIT = 30 * 1024 * 1024
    THUMBNAIL_CACHE_MAX_BYTES = 128 * 1024 * 1024
    PREVIEW_CACHE_MAX_BYTES = 1024 * 1024 * 1024
    CACHE_MAX_FILES = 240
    ADB_PROBE_TIMEOUT_SECONDS = 8
    ADB_CONFLICT_PATTERN = re.compile(
        r"adb server version \((\d+)\) doesn't match this client \((\d+)\)"
    )
    name = "Android 手机"
    detail = "请连接手机并允许 USB 调试"

    MEDIA_ROW_PATTERN = re.compile(
        r"^Row: \d+ _id=(?P<media_id>.*?), "
        r"_data=(?P<remote_path>.*?), "
        r"_display_name=(?P<filename>.*?), "
        r"date_added=(?P<date_added>.*?), "
        r"date_modified=(?P<date_modified>.*?), "
        r"_size=(?P<size>.*?), "
        r"media_type=(?P<media_type>.*?), "
        r"mime_type=(?P<mime_type>.*?), "
        r"width=(?P<width>.*?), "
        r"height=(?P<height>.*?), "
        r"duration=(?P<duration>.*)$"
    )

    def __init__(
        self,
        target_serial: str | None = None,
        device_name: str | None = None,
    ) -> None:
        self.target_serial = target_serial
        self.adb_path = self._find_adb()
        cache_root = Path(tempfile.gettempdir()) / "phone-media-desktop"
        namespace = hashlib.sha256(
            (target_serial or "scanner").encode("utf-8")
        ).hexdigest()[:16]
        self.thumbnail_directory = cache_root / "android-thumbnails" / namespace
        self.preview_directory = cache_root / "android-previews" / namespace
        self.cache_lock = threading.Lock()
        self.retained_preview_paths: dict[Path, int] = {}
        prune_cache_directory(
            self.thumbnail_directory,
            max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
            max_files=self.CACHE_MAX_FILES,
        )
        prune_cache_directory(
            self.preview_directory,
            max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
            max_files=160,
        )
        self.adb_lock = threading.RLock()
        # ADB 版本/冲突诊断：设备轮询与连接日志共用，只保留最近一次探测结果。
        self.adb_diagnostics_lock = threading.Lock()
        self.adb_client_version: str | None = None
        self.adb_build_version: str | None = None
        self.adb_server_version: str | None = None
        self.adb_conflict = False
        self.adb_version_checked = False
        self.adb_probe_count = 0
        self.adb_probe_failures = 0
        self.adb_last_probe_ms: float | None = None
        self.adb_last_returncode: int | None = None
        self.adb_last_command = ""
        self.adb_last_error = ""
        self.adb_last_stderr = ""
        self._device_models: dict[str, str] = {}
        self.records: dict[str, AndroidMediaRecord] = {}
        self.thumbnail_attempted_ids: set[str] = set()
        # MediaStore 的 _size 偶尔落后于文件实际大小（例如 vivo 截图会在
        # JPEG 尾部追加元数据），下载校验通过后按 item id 记住设备端 stat
        # 得到的真实大小，避免同一文件每次都被误判为下载不完整。
        self.pull_size_overrides: dict[str, int] = {}
        self.device_identity: str | None = target_serial
        self.connection_state = "unknown"
        self.last_device: AndroidDevice | None = None
        self.device_properties_loaded = False
        self.android_version = ""
        self.name = device_name or "Android 手机"
        self.detail = "USB 调试已连接" if target_serial else "请连接手机并允许 USB 调试"
        self.apk_install_process: subprocess.Popen | None = None
        self.apk_install_cancel_hook: Callable[[], None] | None = None
        self.apk_install_process_lock = threading.Lock()
        self.media_helper = _AndroidMediaHelper(self)

    def warm_media_helper(self) -> None:
        """在当前选中的 Android 设备上后台启动常驻 helper，隐藏启动耗时。"""
        serial = self._helper_serial()
        if not serial:
            return
        helper = getattr(self, "media_helper", None)
        if helper is None:
            helper = _AndroidMediaHelper(self)
            self.media_helper = helper
        helper.warm(serial)

    def stop_media_helper(self) -> None:
        """设备切走或离线时停止 helper，避免未选中设备持续后台访问。"""
        helper = getattr(self, "media_helper", None)
        if helper is None:
            return
        try:
            helper.close()
        except Exception:  # noqa: BLE001 - 停止失败不能阻塞设备切换
            pass
        self.media_helper = None

    def _helper_serial(self) -> str | None:
        serial = getattr(self, "target_serial", None)
        if serial:
            return serial
        last_device = getattr(self, "last_device", None)
        return last_device.serial if last_device is not None else None

    def _helper_device_properties(self, device: AndroidDevice) -> bool:
        helper = getattr(self, "media_helper", None)
        if helper is None:
            return False
        if helper.device_info(device.serial) is None:
            helper.ensure(device.serial, 1.5)
        info = helper.device_info(device.serial)
        if info is None:
            return False
        release = info.get("release", "").strip()
        market_name = info.get("marketname", "").strip()
        if market_name == "NULL":
            market_name = ""
        if release == "NULL":
            release = ""
        # 两项属性必须完整才跳过原 getprop 回退；否则交回 0.1.50 原路径补齐。
        if not release or not market_name:
            return False
        self.name = market_name or device.model or "Android 手机"
        self.android_version = release
        self.device_properties_loaded = True
        return True

    def _helper_media_list(self, device: AndroidDevice) -> str | None:
        helper = getattr(self, "media_helper", None)
        if helper is None:
            return None
        try:
            body = helper.request(
                f"/list?limit={self.MEDIA_LIMIT}",
                serial=device.serial,
                timeout=15.0,
                start_timeout=2.0,
            )
            if body is None:
                return None
            return body.decode("utf-8")
        except Exception:  # noqa: BLE001 - helper 任何异常都回退原 ADB 查询
            return None

    def _parse_media_rows(
        self, device: AndroidDevice, lines: list[str]
    ) -> tuple[list[MediaItem], dict[str, AndroidMediaRecord]]:
        items: list[MediaItem] = []
        active_records: dict[str, AndroidMediaRecord] = {}
        for line in lines:
            match = self.MEDIA_ROW_PATTERN.match(line.strip())
            if not match:
                continue
            values = match.groupdict()
            media_type = self._integer(values["media_type"])
            if media_type not in {1, 3}:
                continue
            remote_path = values["remote_path"]
            if not remote_path.startswith("/") or "\n" in remote_path:
                continue
            size = self._integer(values["size"])
            date_added = self._integer(values["date_added"])
            date_modified = self._integer(values["date_modified"])
            timestamp = self._timestamp(date_added or date_modified)
            modified_at = self._timestamp(date_modified) if date_modified else timestamp
            media_id = values["media_id"]
            item_id = f"android:{device.serial}:{media_id}"
            thumbnail_path = self._thumbnail_cache_path_values(
                item_id,
                size,
                modified_at,
            )
            item = MediaItem(
                id=item_id,
                filename=values["filename"] or PurePosixPath(remote_path).name,
                kind="video" if media_type == 3 else "image",
                created_at=(
                    datetime.fromtimestamp(timestamp)
                    if timestamp > 0
                    else datetime.fromtimestamp(0)
                ),
                size=size,
                width=self._integer(values["width"]) or None,
                height=self._integer(values["height"]) or None,
                duration=(
                    round(self._integer(values["duration"]) / 1000)
                    if media_type == 3 and self._integer(values["duration"])
                    else None
                ),
                thumbnail_path=thumbnail_path if thumbnail_path.exists() else None,
                modified_at=modified_at,
            )
            items.append(item)
            active_records[item_id] = AndroidMediaRecord(
                serial=device.serial,
                media_id=media_id,
                remote_path=remote_path,
            )
        return items, active_records

    def _prune_caches(
        self,
        *,
        protected_thumbnails: set[Path] | None = None,
        protected_previews: set[Path] | None = None,
    ) -> None:
        with self.cache_lock:
            retained_previews = set(self.retained_preview_paths)
            retained_previews.update(protected_previews or set())
            prune_cache_directory(
                self.thumbnail_directory,
                max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
                max_files=self.CACHE_MAX_FILES,
                protected_paths=protected_thumbnails,
            )
            prune_cache_directory(
                self.preview_directory,
                max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
                max_files=160,
                protected_paths=retained_previews,
            )

    def retain_preview_file(self, path: Path) -> None:
        if path.parent != self.preview_directory:
            return
        with self.cache_lock:
            self.retained_preview_paths[path] = (
                self.retained_preview_paths.get(path, 0) + 1
            )

    def release_preview_file(self, path: Path) -> None:
        with self.cache_lock:
            remaining = self.retained_preview_paths.get(path, 0) - 1
            if remaining > 0:
                self.retained_preview_paths[path] = remaining
            else:
                self.retained_preview_paths.pop(path, None)

    @staticmethod
    def _find_adb() -> Path | None:
        executable = "adb.exe" if platform.system() == "Windows" else "adb"
        candidates: list[Path] = []
        configured_adb = os.environ.get("PHONE_MEDIA_ADB")
        if configured_adb:
            candidates.append(Path(configured_adb).expanduser())
        application_directory = Path(__file__).resolve().parent
        candidates.extend(
            [
                application_directory / "platform-tools" / executable,
                Path(sys.executable).resolve().parent / "platform-tools" / executable,
                Path(sys.executable).resolve().parent.parent / "platform-tools" / executable,
            ]
        )
        bundle_directory = getattr(sys, "_MEIPASS", None)
        if bundle_directory:
            candidates.append(Path(bundle_directory) / "platform-tools" / executable)
        discovered = shutil.which("adb")
        if discovered:
            candidates.append(Path(discovered))
        for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
            value = os.environ.get(variable)
            if value:
                candidates.append(Path(value) / "platform-tools" / executable)
        if platform.system() == "Darwin":
            candidates.extend(
                [
                    Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / executable,
                    Path("/opt/homebrew/bin") / executable,
                    Path("/usr/local/bin") / executable,
                ]
            )
        elif platform.system() == "Windows":
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                candidates.append(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / executable)
        else:
            candidates.append(Path.home() / "Android" / "Sdk" / "platform-tools" / executable)
        return next((candidate for candidate in candidates if candidate.is_file()), None)

    def _run_adb(
        self,
        arguments: list[str],
        *,
        serial: str | None = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        if self.adb_path is None:
            raise RuntimeError("未找到 ADB，请安装 Android Platform Tools。")
        command = [str(self.adb_path)]
        if serial:
            command.extend(["-s", serial])
        command.extend(arguments)
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                creationflags=_SUBPROCESS_CREATION_FLAGS,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("ADB 操作超时，请重新连接 Android 手机。") from exc

    def _remember_adb_version(self) -> None:
        """只读一次 adb client 版本，供冲突诊断与日志使用。"""
        if self.adb_version_checked or self.adb_path is None:
            return
        self.adb_version_checked = True
        try:
            result = self._run_adb(["version"], timeout=5)
        except Exception as exc:  # noqa: BLE001 - 诊断失败不能阻断设备发现
            with self.adb_diagnostics_lock:
                self.adb_last_error = "adb version 读取失败：" + type(exc).__name__
            return
        text = "\n".join(part for part in (result.stdout, result.stderr) if part)
        client = re.search(r"Android Debug Bridge version ([0-9][0-9.]*)", text)
        build = re.search(r"^Version ([^\s]+)", text, re.MULTILINE)
        with self.adb_diagnostics_lock:
            if client is not None:
                self.adb_client_version = client.group(1)
            if build is not None:
                self.adb_build_version = build.group(1)
            if client is None and result.returncode != 0:
                self.adb_last_error = "adb version 返回码 %d" % result.returncode

    def _record_adb_probe(
        self,
        command: str,
        result: subprocess.CompletedProcess[str],
        elapsed_ms: float,
    ) -> None:
        """记录一次 adb 探测，并识别 server/client 版本冲突。"""
        stderr = (result.stderr or "").strip()
        conflict = self.ADB_CONFLICT_PATTERN.search(stderr)
        with self.adb_diagnostics_lock:
            self.adb_probe_count += 1
            self.adb_last_command = command
            self.adb_last_probe_ms = round(elapsed_ms, 1)
            self.adb_last_returncode = result.returncode
            self.adb_last_stderr = stderr[-1024:]
            if conflict is not None:
                self.adb_server_version = conflict.group(1)
                if self.adb_client_version is None:
                    self.adb_client_version = "1.0." + conflict.group(2)
                self.adb_conflict = True
                self.adb_last_error = "adb server/client 版本不一致"
                self.adb_probe_failures += 1
            elif "failed to check server version" in stderr:
                self.adb_conflict = False
                self.adb_last_error = "adb server 版本检查失败"
                self.adb_probe_failures += 1
            elif result.returncode != 0:
                first = next(
                    (line.strip() for line in stderr.splitlines() if line.strip()),
                    "",
                )
                self.adb_conflict = False
                self.adb_last_error = first[:240] or (
                    "adb 返回码 %d" % result.returncode
                )
                self.adb_probe_failures += 1
            else:
                # 一次成功探测说明 server 已恢复（例如用户关掉了冲突工具）。
                self.adb_conflict = False
                self.adb_last_error = ""

    def _record_adb_exception(
        self, command: str, exc: BaseException, elapsed_ms: float
    ) -> None:
        """探测异常（超时/无法启动 adb）单独记录，不把冲突状态误清掉。"""
        with self.adb_diagnostics_lock:
            self.adb_probe_count += 1
            self.adb_probe_failures += 1
            self.adb_last_command = command
            self.adb_last_probe_ms = round(elapsed_ms, 1)
            self.adb_last_returncode = None
            self.adb_last_error = type(exc).__name__ + ": " + str(exc)[:240]
            self.adb_last_stderr = ""

    def adb_diagnostics(self) -> dict[str, object]:
        """返回脱敏前的 ADB 探测诊断快照；sidecar 负责日志脱敏。"""
        with self.adb_diagnostics_lock:
            conflict = self.adb_conflict
            message: str | None = None
            if conflict:
                if self.adb_server_version and self.adb_client_version:
                    message = (
                        "检测到其他 ADB 工具冲突（server %s / client %s）。"
                        "请关闭其他 adb/手机助手后重试。"
                        % (self.adb_server_version, self.adb_client_version)
                    )
                else:
                    message = (
                        "检测到其他 ADB 工具冲突，请关闭其他 adb/手机助手后重试。"
                    )
            return {
                "adbConflict": conflict,
                "adbConflictMessage": message,
                "adbClientVersion": self.adb_client_version,
                "adbBuildVersion": self.adb_build_version,
                "adbServerVersion": self.adb_server_version,
                "adbProbeCount": self.adb_probe_count,
                "adbProbeFailures": self.adb_probe_failures,
                "adbLastProbeMs": self.adb_last_probe_ms,
                "adbLastReturncode": self.adb_last_returncode,
                "adbLastCommand": self.adb_last_command,
                "adbLastError": self.adb_last_error,
                "adbLastStderr": self.adb_last_stderr,
            }

    @staticmethod
    def _parse_adb_devices(
        output: str, models: dict[str, str]
    ) -> list[AndroidDevice]:
        """解析 adb devices / adb devices -l 输出；无属性时用缓存的型号。"""
        devices: list[AndroidDevice] = []
        in_list = False
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("*"):
                continue
            if line.startswith("List of devices attached"):
                in_list = True
                continue
            if not in_list:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            properties = {
                key: value
                for part in parts[2:]
                if ":" in part
                for key, value in [part.split(":", 1)]
            }
            model = properties.get("model") or models.get(parts[0]) or "Android"
            devices.append(
                AndroidDevice(
                    serial=parts[0],
                    state=parts[1],
                    model=model.replace("_", " "),
                )
            )
        return devices

    def _devices(self) -> list[AndroidDevice]:
        """快速探测设备；只有出现新设备时才补一次 -l 获取型号。"""
        if self.adb_path is None:
            return []
        with self.adb_lock:
            self._remember_adb_version()
            started = time.monotonic()
            command = "devices"
            try:
                result = self._run_adb(
                    ["devices"], timeout=self.ADB_PROBE_TIMEOUT_SECONDS
                )
            except Exception as exc:
                self._record_adb_exception(
                    command, exc, (time.monotonic() - started) * 1000
                )
                raise
            self._record_adb_probe(
                command, result, (time.monotonic() - started) * 1000
            )
            devices = self._parse_adb_devices(result.stdout, self._device_models)
            need_full = any(
                device.state == "device"
                and device.serial not in self._device_models
                for device in devices
            )
            if need_full:
                full_started = time.monotonic()
                full_command = "devices -l"
                try:
                    full = self._run_adb(
                        ["devices", "-l"], timeout=self.ADB_PROBE_TIMEOUT_SECONDS
                    )
                except Exception as exc:
                    # 型号补充失败不能抹掉已经发现的设备。
                    self._record_adb_exception(
                        full_command, exc, (time.monotonic() - full_started) * 1000
                    )
                    full = None
                if full is not None:
                    self._record_adb_probe(
                        full_command, full, (time.monotonic() - full_started) * 1000
                    )
                    parsed_full = self._parse_adb_devices(
                        full.stdout, self._device_models
                    )
                    if parsed_full:
                        devices = parsed_full
            for device in devices:
                if device.model and device.model != "Android":
                    self._device_models[device.serial] = device.model
            return devices

    def device_connected(self) -> bool:
        # Keep discovery from racing pulls and thumbnail generation.
        with self.adb_lock:
            devices = self._devices()
        if self.target_serial:
            devices = [device for device in devices if device.serial == self.target_serial]
        if devices:
            device = next((device for device in devices if device.state == "device"), devices[0])
            self.last_device = device
            self.connection_state = device.state
            self.name = device.model or "Android 手机"
            if device.state == "unauthorized":
                self.detail = "USB 调试尚未授权"
            elif device.state == "device":
                self.detail = "USB 调试已连接"
            else:
                self.detail = f"ADB 状态：{device.state}"
        else:
            self.last_device = None
            self.connection_state = "unknown"
        return bool(devices)

    def _authorized_device(self, *, allow_cached: bool = False) -> AndroidDevice:
        cached = self.last_device
        if (
            allow_cached
            and cached is not None
            and cached.state == "device"
            and self.connection_state == "device"
            and (not self.target_serial or cached.serial == self.target_serial)
        ):
            return cached
        devices = self._devices()
        if self.target_serial:
            devices = [device for device in devices if device.serial == self.target_serial]
        authorized = next((device for device in devices if device.state == "device"), None)
        if authorized:
            self.last_device = authorized
            self.connection_state = authorized.state
            return authorized
        self.last_device = devices[0] if devices else None
        if any(device.state == "unauthorized" for device in devices):
            raise RuntimeError("请解锁 Android 手机，并在手机上点击“允许 USB 调试”。")
        if devices:
            raise RuntimeError(f"Android 设备当前不可用：{devices[0].state}")
        raise RuntimeError("未检测到通过 USB 连接的 Android 手机。")

    @staticmethod
    def _integer(value: str) -> int:
        if not value or value == "NULL":
            return 0
        try:
            return int(value)
        except ValueError:
            return 0

    @staticmethod
    def _timestamp(value: int) -> float:
        if value > 100_000_000_000:
            return value / 1000
        return float(value)

    def list_media(self) -> list[MediaItem]:
        with self.adb_lock:
            # The immediately preceding discovery pass already confirmed this
            # descriptor. The MediaStore command below remains the transport
            # check if the cable disappears between discovery and refresh.
            device = self._authorized_device(allow_cached=True)
            if device.serial != self.device_identity:
                self.records.clear()
                self.thumbnail_attempted_ids.clear()
                self.pull_size_overrides.clear()
                self.device_identity = device.serial
                self.device_properties_loaded = False
                self.android_version = ""

            if not self.device_properties_loaded:
                if not self._helper_device_properties(device):
                    market_name_result = self._run_adb(
                        ["shell", "getprop", "ro.product.marketname"],
                        serial=device.serial,
                        timeout=8,
                    )
                    self.name = (
                        market_name_result.stdout.strip()
                        or device.model
                        or "Android 手机"
                    )
                    version_result = self._run_adb(
                        ["shell", "getprop", "ro.build.version.release"],
                        serial=device.serial,
                        timeout=8,
                    )
                    self.android_version = version_result.stdout.strip()
                    self.device_properties_loaded = True
            self.detail = (
                f"Android {self.android_version} · USB 调试 · MediaStore"
                if self.android_version
                else "USB 调试 · MediaStore"
            )

            helper_text = self._helper_media_list(device)
            if helper_text is not None:
                items, active_records = self._parse_media_rows(
                    device, helper_text.splitlines()
                )
            else:
                query = (
                    "content query --uri content://media/external/file "
                    "--projection _id:_data:_display_name:date_added:date_modified:_size:"
                    "media_type:mime_type:width:height:duration "
                    "--where \"media_type=1 OR media_type=3\" "
                    "--sort \"date_added DESC\" "
                    f"| head -n {self.MEDIA_LIMIT}"
                )
                result = self._run_adb(
                    ["shell", query],
                    serial=device.serial,
                    timeout=30,
                )
                if result.returncode != 0 and not result.stdout.strip():
                    raise RuntimeError(result.stderr.strip() or "Android MediaStore 查询失败。")
                items, active_records = self._parse_media_rows(
                    device, result.stdout.splitlines()
                )
            self.records = active_records
            self.thumbnail_attempted_ids.intersection_update(active_records)
            return items

    # 桌面端每 2–3 秒轮询一次 media.list；完整查询要在设备端启动 `content`
    # 命令，本身约 1.2–1.5 秒。这里用一次 adb shell 的 stat 建立变更指纹：
    # 固定媒体根目录 + 各根目录下的一级相册目录（由手机端 shell 展开 glob）
    # + 已缓存媒体所在目录。覆盖全部相册，而不是只看最近 100 项落到的那几个
    # 目录，与 iPhone 的 AFC 目录探测保持同一思路。目录 mtime 只有整秒精度，
    # 因此同时读目录 size，提高同一秒内新增内容的判别力。原地编辑、正在录制
    # 的视频等不改变目录元数据的变化，仍由 sidecar 的 15 秒完整核对兜底。
    MEDIA_REVISION_TIMEOUT_SECONDS = 10
    MEDIA_REVISION_MAX_DIRECTORIES = 128
    MEDIA_REVISION_MAX_LINES = 256
    MEDIA_REVISION_EMULATED_ROOT = "/storage/emulated/0"
    MEDIA_REVISION_ROOTS = (
        "/sdcard",
        "/sdcard/DCIM",
        "/sdcard/Pictures",
        "/sdcard/Movies",
        "/sdcard/Download",
        "/sdcard/Android/media",
    )
    # 只在相册根目录下展开一层：不遍历相册内的文件，也不碰 /sdcard 下的
    # 其它应用目录。glob 由手机端 shell 展开，新增相册无需改代码即可纳入。
    MEDIA_REVISION_ALBUM_ROOTS = (
        "/sdcard/DCIM",
        "/sdcard/Pictures",
        "/sdcard/Movies",
        "/sdcard/Download",
        "/sdcard/Android/media",
    )

    @classmethod
    def _normalize_media_directory(cls, path: str) -> str:
        """把 MediaStore 的 /storage/emulated/0 路径归一到 /sdcard，便于去重。"""
        if path == cls.MEDIA_REVISION_EMULATED_ROOT:
            return "/sdcard"
        prefix = cls.MEDIA_REVISION_EMULATED_ROOT + "/"
        if path.startswith(prefix):
            return "/sdcard/" + path[len(prefix):]
        return path

    def media_revision(self) -> str | None:
        serial = self._helper_serial()
        helper = getattr(self, "media_helper", None)
        if serial and helper is not None:
            try:
                body = helper.request(
                    "/revision",
                    serial=serial,
                    timeout=5.0,
                    start_timeout=0.0,
                    allow_start=False,
                )
                if body is not None:
                    revision = body.decode("utf-8", "replace").strip()
                    if revision:
                        return revision
            except Exception:  # noqa: BLE001 - helper 失败走原 ADB 指纹
                pass
        try:
            with self.adb_lock:
                device = self._authorized_device(allow_cached=True)
                directories = {
                    self._normalize_media_directory(
                        PurePosixPath(record.remote_path).parent.as_posix()
                    )
                    for record in self.records.values()
                }
                directories.update(self.MEDIA_REVISION_ROOTS)
                ordered = sorted(
                    directory
                    for directory in directories
                    if directory.startswith("/") and "\n" not in directory
                )
                if not ordered:
                    return None
                if len(ordered) > self.MEDIA_REVISION_MAX_DIRECTORIES:
                    # 与 iOS 一致：不把截断的目录集合当成完整指纹。
                    return None
                script = " ".join(
                    (
                        "stat -c '%Y %s %n'",
                        *(shlex.quote(directory) for directory in ordered),
                        *(f"{root}/*/" for root in self.MEDIA_REVISION_ALBUM_ROOTS),
                        "2>/dev/null",
                        "| sed 's:/$::'",
                        "| sort -u",
                        f"| head -n {self.MEDIA_REVISION_MAX_LINES}",
                    )
                )
                result = self._run_adb(
                    ["shell", script],
                    serial=device.serial,
                    timeout=self.MEDIA_REVISION_TIMEOUT_SECONDS,
                )
                fingerprint = result.stdout.strip()
                if not fingerprint:
                    return None
                return hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
        except Exception:
            # 指纹只用于省流量；任何失败都返回 None，让调用方完整刷新，
            # 不能影响原有列表的正确性。
            return None

    def _expected_download_size(self, item: MediaItem) -> int:
        override = self.pull_size_overrides.get(item.id)
        if override is not None and override > 0:
            return override
        return item.size

    @staticmethod
    def _parse_remote_file_size(stdout: str) -> int | None:
        for line in reversed(stdout.splitlines()):
            candidate = line.strip()
            if candidate.isdigit():
                return int(candidate)
        return None

    def _remote_file_size(self, record: AndroidMediaRecord) -> int:
        script = "stat -c %s " + shlex.quote(record.remote_path)
        try:
            result = self._run_adb(
                ["shell", script],
                serial=record.serial,
                timeout=15,
            )
        except Exception as exc:
            raise RuntimeError(
                "无法读取手机端文件大小，请保持手机连接后重试。"
            ) from exc
        if result.returncode != 0:
            raise RuntimeError("无法读取手机端文件大小，请保持手机连接后重试。")
        remote_size = self._parse_remote_file_size(result.stdout)
        if remote_size is None:
            raise RuntimeError("无法读取手机端文件大小，请保持手机连接后重试。")
        return remote_size

    def _record(self, item: MediaItem) -> AndroidMediaRecord:
        record = self.records.get(item.id)
        if record is None:
            raise RuntimeError("Android 媒体记录已经失效，请等待列表自动刷新。")
        return record

    def _pull_to(self, item: MediaItem, destination: Path) -> Path:
        record = self._record(item)
        expected_size = self._expected_download_size(item)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and (
            expected_size <= 0 or destination.stat().st_size == expected_size
        ):
            return destination
        partial = destination.with_name(f"{destination.name}.part")
        partial.unlink(missing_ok=True)
        result = self._run_adb(
            ["pull", record.remote_path, str(partial)],
            serial=record.serial,
            timeout=600,
        )
        if result.returncode != 0 or not partial.exists():
            partial.unlink(missing_ok=True)
            raise RuntimeError(result.stderr.strip() or f"无法读取 {item.filename}")
        pulled_size = partial.stat().st_size
        if expected_size > 0 and pulled_size != expected_size:
            # MediaStore 的 _size 可能落后于文件实际大小：以设备端 stat 的
            # 结果为准。设备端大小与本地拉取结果不一致时才判定下载不完整。
            try:
                remote_size = self._remote_file_size(record)
            except RuntimeError:
                partial.unlink(missing_ok=True)
                raise
            if pulled_size != remote_size:
                partial.unlink(missing_ok=True)
                raise RuntimeError(
                    "Android 媒体下载不完整（手机端文件与媒体记录不一致），请刷新媒体列表后重试。"
                )
            self.pull_size_overrides[item.id] = remote_size
        partial.replace(destination)
        return destination

    def preview_file(self, item: MediaItem) -> Path:
        destination = self._preview_cache_path(item)
        # preview_file() returns one retained cache reference. Callers release
        # it after decoding/copying or transfer it to the active preview.
        self.retain_preview_file(destination)
        try:
            with self.adb_lock:
                destination = self._pull_to(item, destination)
            try:
                destination.touch()
            except OSError:
                pass
            self._prune_caches(protected_previews={destination})
            return destination
        except Exception:
            self.release_preview_file(destination)
            raise

    def supports_screen_capture(self) -> bool:
        return bool(
            self.adb_path is not None
            and self.target_serial
            and self.connection_state == "device"
        )

    def capture_screen(self) -> Image.Image:
        device = self._authorized_device()
        if self.adb_path is None:
            raise RuntimeError("未找到 ADB，无法获取 Android 截图。")
        try:
            result = subprocess.run(
                [
                    str(self.adb_path),
                    "-s",
                    device.serial,
                    "exec-out",
                    "screencap",
                    "-p",
                ],
                capture_output=True,
                timeout=20,
                check=False,
                creationflags=_SUBPROCESS_CREATION_FLAGS,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("获取 Android 当前屏幕超时。") from exc
        png = _strip_screencap_warning_prefix(result.stdout)
        if result.returncode != 0 or not png.startswith(b"\x89PNG"):
            error = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(error or "无法获取 Android 当前屏幕。")
        try:
            with Image.open(io.BytesIO(png)) as source:
                source.load()
                return source.convert("RGB").copy()
        except Exception as exc:
            raise RuntimeError("Android 截图解码失败。") from exc

    def supports_apk_install(self) -> bool:
        return (
            self.adb_path is not None
            and self.target_serial is not None
            and self.connection_state == "device"
        )

    def install_apk(
        self,
        apk_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        del device_key
        if cancel_event is not None and cancel_event.is_set():
            raise ApkInstallCancelled()
        apk_path = apk_path.expanduser().resolve()
        if not apk_path.is_file() or apk_path.suffix.lower() != ".apk":
            raise RuntimeError("请选择有效的 .apk 安装包。")
        try:
            with apk_path.open("rb") as source:
                if source.read(2) != b"PK":
                    raise RuntimeError("这个文件不是有效的 APK 安装包。")
        except OSError as exc:
            raise RuntimeError("无法读取 APK 安装包。") from exc

        if adb_shell_v2.should_use_shell_v2():
            with self.adb_lock:
                device = self._authorized_device()
                adb_path = self.adb_path
                if adb_path is None:
                    raise RuntimeError("未找到 ADB，无法安装 APK。")
            handle = adb_shell_v2.CancelHandle(cancel_event)
            with self.apk_install_process_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise ApkInstallCancelled()
                if (
                    getattr(self, "apk_install_cancel_hook", None) is not None
                    or getattr(self, "apk_install_process", None) is not None
                ):
                    raise RuntimeError("已有 APK 正在安装，请稍候。")
                self.apk_install_cancel_hook = handle.cancel
            if cancel_event is not None and cancel_event.is_set():
                self._stop_apk_install()
                raise ApkInstallCancelled()
            try:
                adb_shell_v2.install_apk(
                    serial=device.serial,
                    apk_path=apk_path,
                    timeout=600.0,
                    adb_path=str(adb_path),
                    allow_temp_fallback=True,
                    cancel_event=cancel_event,
                    cancel_handle=handle,
                )
                return
            except adb_shell_v2.AdbOperationCancelled:
                raise ApkInstallCancelled() from None
            except TimeoutError as exc:
                raise RuntimeError("APK 安装超过 10 分钟，已停止安装。") from exc
            except adb_shell_v2.AdbShellV2UnsupportedError as exc:
                raise RuntimeError("Android 安装失败：设备不支持 ADB Shell V2 传输。") from exc
            except adb_shell_v2.AdbDeviceUnavailableError as exc:
                raise RuntimeError("Android 安装失败：设备已断开或未授权 USB 调试。") from exc
            except (OSError, ValueError) as exc:
                raise RuntimeError("Android 安装失败：无法读取安装包。") from exc
            except adb_shell_v2.AdbShellV2Error as exc:
                detail = str(exc).strip() or "ADB 未返回安装结果。"
                if device.serial:
                    detail = detail.replace(device.serial, "<设备>")
                raise RuntimeError(f"Android 安装失败：{detail}") from exc
            finally:
                with self.apk_install_process_lock:
                    if self.apk_install_cancel_hook == handle.cancel:
                        self.apk_install_cancel_hook = None

        with self.adb_lock:
            device = self._authorized_device()
            if self.adb_path is None:
                raise RuntimeError("未找到 ADB，无法安装 APK。")
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if platform.system() == "Windows"
                else 0
            )
            # 检查取消、启动 ADB、登记进程必须在同一把锁内完成：
            # 调用方在 Popen 之前置位 cancel_event 时绝不能启动新进程；在
            # Popen 之后、登记之前置位时，登记后也能立即终止，不会留下孤儿。
            cancelled_after_register = False
            with self.apk_install_process_lock:
                if cancel_event is not None and cancel_event.is_set():
                    raise ApkInstallCancelled()
                try:
                    process = subprocess.Popen(
                        [
                            str(self.adb_path),
                            "-s",
                            device.serial,
                            "install",
                            "-r",
                            str(apk_path),
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=creation_flags,
                    )
                except OSError as exc:
                    raise RuntimeError("无法启动 ADB 安装命令。") from exc
                self.apk_install_process = process
                if cancel_event is not None and cancel_event.is_set():
                    cancelled_after_register = True
            if cancelled_after_register:
                self._stop_apk_install()
                raise ApkInstallCancelled()
            # 取消也可能发生在登记之后、进入 communicate 之前，再检查一次。
            if cancel_event is not None and cancel_event.is_set():
                self._stop_apk_install()
                raise ApkInstallCancelled()
            try:
                stdout, stderr = process.communicate(timeout=600)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.communicate()
                raise RuntimeError("APK 安装超过 10 分钟，已停止安装。") from exc
            finally:
                with self.apk_install_process_lock:
                    if self.apk_install_process is process:
                        self.apk_install_process = None

        output_lines = [
            line.strip()
            for line in f"{stdout}\n{stderr}".splitlines()
            if line.strip()
        ]
        if process.returncode == 0 and any(
            line.lower() == "success" for line in output_lines
        ):
            return
        detail = output_lines[-1] if output_lines else "ADB 未返回安装结果。"
        raise RuntimeError(f"Android 安装失败：{detail}")

    def _stop_apk_install(self) -> None:
        with self.apk_install_process_lock:
            process = self.apk_install_process
            self.apk_install_process = None
            cancel_hook = getattr(self, "apk_install_cancel_hook", None)
            self.apk_install_cancel_hook = None
        if cancel_hook is not None:
            try:
                cancel_hook()
            except Exception:
                pass
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    def close(self) -> None:
        self._stop_apk_install()
        helper = getattr(self, "media_helper", None)
        if helper is not None:
            helper.close()
        self._prune_caches()

    def reset_device_state(self) -> None:
        self._stop_apk_install()
        self.stop_media_helper()
        self.records.clear()
        self.thumbnail_attempted_ids.clear()
        self.pull_size_overrides.clear()
        self.device_identity = self.target_serial
        self.connection_state = "unknown"
        self.last_device = None
        self.device_properties_loaded = False
        self.android_version = ""
        if not self.target_serial:
            self.name = "Android 手机"
        self.detail = (
            "USB 调试已连接"
            if self.target_serial
            else "请连接手机并允许 USB 调试"
        )

    @staticmethod
    def _valid_helper_thumbnail(body: bytes) -> bool:
        if not body or len(body) > _ANDROID_HELPER_MAX_THUMBNAIL_BYTES:
            return False
        if not body.startswith(b"\xff\xd8\xff"):
            return False
        try:
            with Image.open(io.BytesIO(body)) as image:
                if image.format != "JPEG":
                    return False
                width, height = image.size
                if (
                    width <= 0
                    or height <= 0
                    or width > _ANDROID_HELPER_MAX_THUMBNAIL_SIDE
                    or height > _ANDROID_HELPER_MAX_THUMBNAIL_SIDE
                ):
                    return False
                # Image.verify() 不保证能真正解码；load() 负责发现截断/损坏
                # 的 JPEG，避免把坏缩略图写入缓存后永久丢失重试机会。
                image.load()
            return True
        except Exception:  # noqa: BLE001 - 损坏/非 JPEG 响应必须回退原 ADB 路径
            return False

    def _ensure_thumbnails_from_helper(
        self, items: list[MediaItem]
    ) -> tuple[set[str], list[MediaItem]]:
        loaded: set[str] = set()
        fallback: list[MediaItem] = []
        helper = getattr(self, "media_helper", None)
        serial = self._helper_serial()
        if not serial or helper is None:
            return loaded, list(items[:12])
        for item in items[:12]:
            thumbnail_path = self._thumbnail_cache_path(item)
            if thumbnail_path.exists():
                loaded.add(item.id)
                continue
            if item.id in self.thumbnail_attempted_ids:
                continue
            record = self.records.get(item.id)
            if record is None:
                fallback.append(item)
                continue
            self.thumbnail_attempted_ids.add(item.id)
            kind = "video" if item.kind == "video" else "image"
            try:
                body = helper.request(
                    f"/thumbnail?kind={kind}&id={record.media_id}",
                    serial=serial,
                    timeout=20.0,
                    start_timeout=1.0,
                )
            except Exception:  # noqa: BLE001 - 单项失败回退原路径
                body = None
            if body is not None and not self._valid_helper_thumbnail(body):
                body = None
            if body is not None:
                try:
                    self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
                    temporary = thumbnail_path.with_name(
                        f"{thumbnail_path.name}.{secrets.token_hex(4)}.part"
                    )
                    try:
                        temporary.write_bytes(body)
                        os.replace(temporary, thumbnail_path)
                    finally:
                        temporary.unlink(missing_ok=True)
                except OSError:
                    thumbnail_path.unlink(missing_ok=True)
                if thumbnail_path.exists():
                    loaded.add(item.id)
                    continue
            self.thumbnail_attempted_ids.discard(item.id)
            fallback.append(item)
        return loaded, fallback

    def _ensure_thumbnails_via_adb(self, items: list[MediaItem]) -> set[str]:
        loaded: set[str] = set()
        remaining_bytes = 96 * 1024 * 1024
        self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        with self.adb_lock:
            for item in items[:12]:
                thumbnail_path = self._thumbnail_cache_path(item)
                if thumbnail_path.exists():
                    loaded.add(item.id)
                    continue
                if item.id in self.thumbnail_attempted_ids:
                    continue
                maximum_size = (
                    self.VIDEO_THUMBNAIL_LIMIT
                    if item.kind == "video"
                    else self.IMAGE_THUMBNAIL_LIMIT
                )
                if item.size > maximum_size:
                    self.thumbnail_attempted_ids.add(item.id)
                    continue
                if item.size <= 0 or item.size > remaining_bytes:
                    continue
                self.thumbnail_attempted_ids.add(item.id)
                keep_source = item.kind == "video"
                if keep_source:
                    source_path = self._preview_cache_path(item)
                else:
                    suffix = PurePosixPath(item.filename).suffix.lower() or ".image"
                    source_path = self.thumbnail_directory / f"{thumbnail_path.stem}.source{suffix}"
                try:
                    self._pull_to(item, source_path)
                    AfcMediaProvider._create_thumbnail(
                        source_path,
                        thumbnail_path,
                        is_video=item.kind == "video",
                    )
                except Exception:
                    thumbnail_path.unlink(missing_ok=True)
                    self.thumbnail_attempted_ids.discard(item.id)
                finally:
                    if not keep_source:
                        source_path.unlink(missing_ok=True)
                if thumbnail_path.exists():
                    loaded.add(item.id)
                    remaining_bytes -= item.size
                else:
                    self.thumbnail_attempted_ids.discard(item.id)
        return loaded

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        if not items:
            return set()
        loaded, fallback = self._ensure_thumbnails_from_helper(items)
        if fallback:
            loaded.update(self._ensure_thumbnails_via_adb(fallback))
        self._prune_caches(
            protected_thumbnails={
                self._thumbnail_cache_path(item)
                for item in items
                if item.id in loaded
            },
            protected_previews={
                self._preview_cache_path(item)
                for item in items
                if item.id in loaded and item.kind == "video"
            },
        )
        return loaded



@dataclass(frozen=True)
class HarmonyDevice:
    identifier: str
    state: str
    name: str = "HarmonyOS 设备"


@dataclass(frozen=True)
class HarmonyMediaRecord:
    identifier: str
    remote_path: str
    uri: str | None
    transfer_mode: str
    source_size: int = 0
    source_modified_at: float = 0.0


class HarmonyMediaProvider(BoundedDiskCacheMediaProvider):
    """Read HarmonyOS media through the official HDC/Media Library tools.

    Device discovery and every remote operation below use HDC. Only the common
    bounded disk-cache abstraction is shared with Android; ADB methods
    are not part of this provider's type or capability surface.
    """

    MEDIA_LIMIT = 100
    IMAGE_EXTENSIONS = {
        ".jpg",
        ".jpeg",
        ".png",
        ".heic",
        ".heif",
        ".webp",
        ".dng",
    }
    VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".3gp", ".mkv"}
    READY_STATES = {"connected", "ready", "device"}
    name = "HarmonyOS 设备"
    detail = "请连接设备并开启 USB 调试"

    def __init__(
        self,
        target_identifier: str | None = None,
        device_name: str | None = None,
    ) -> None:
        self.target_identifier = target_identifier
        self.hdc_path = self._find_hdc()
        namespace = hashlib.sha256(
            (target_identifier or "scanner").encode("utf-8")
        ).hexdigest()[:16]
        cache_root = Path(tempfile.gettempdir()) / "phone-media-desktop"
        self.thumbnail_directory = cache_root / "harmony-thumbnails" / namespace
        self.preview_directory = cache_root / "harmony-previews" / namespace
        self.cache_lock = threading.Lock()
        self.retained_preview_paths: dict[Path, int] = {}
        prune_cache_directory(
            self.thumbnail_directory,
            max_bytes=self.THUMBNAIL_CACHE_MAX_BYTES,
            max_files=self.CACHE_MAX_FILES,
        )
        prune_cache_directory(
            self.preview_directory,
            max_bytes=self.PREVIEW_CACHE_MAX_BYTES,
            max_files=160,
        )
        self.hdc_lock = threading.RLock()
        self.connection_state: str = "unknown"
        self.last_device: HarmonyDevice | None = None
        self.harmony_install_process: subprocess.Popen[str] | None = None
        self.harmony_install_process_lock = threading.Lock()
        self.records: dict[str, HarmonyMediaRecord] = {}
        self.known_metadata: dict[str, tuple[int, float]] = {}
        self.thumbnail_attempted_ids: set[str] = set()
        self.device_identity: str | None = target_identifier
        # 最近几轮探测的目录状态，仅用于对比完整列表的扫描前指纹和当前指纹。
        self._album_revisions: dict[str, dict[str, str]] = {}
        # 只保存最近一次直接扫描的有界候选行，不缓存图片字节。
        self._direct_rows: list[tuple[float, int, str]] = []
        self._initial_root_probe_done = False
        self.media_root: str | None = None
        self.api_version: int | None = None
        self.device_info_loaded = False
        # 最近一次整库扫描失败的内部诊断信息；只用于日志/排查，不作为
        # 是否向调用方报错的依据（失败必须抛 HarmonyMediaUnavailable）。
        self.last_scan_error: str | None = None
        self.last_device_scan_at = 0.0
        self.cached_devices: list[HarmonyDevice] = []
        self.name = device_name or "HarmonyOS 设备"
        self.detail = (
            "HDC USB 调试已连接"
            if target_identifier
            else "请连接设备并开启 USB 调试"
        )

    @staticmethod
    def _find_hdc() -> Path | None:
        executable = "hdc.exe" if platform.system() == "Windows" else "hdc"
        candidates: list[Path] = []
        configured = os.environ.get("PHONE_MEDIA_HDC")
        if configured:
            candidates.append(Path(configured).expanduser())
        application_directory = Path(__file__).resolve().parent
        candidates.extend(
            [
                application_directory / "hdc" / executable,
                application_directory / "toolchains" / executable,
                Path(sys.executable).resolve().parent / "hdc" / executable,
            ]
        )
        bundle_directory = getattr(sys, "_MEIPASS", None)
        if bundle_directory:
            candidates.extend(
                [
                    Path(bundle_directory) / "hdc" / executable,
                    Path(bundle_directory) / "toolchains" / executable,
                ]
            )
        discovered = shutil.which(executable)
        if discovered:
            candidates.append(Path(discovered))
        for variable in ("HARMONYOS_SDK_HOME", "OHOS_SDK_HOME"):
            value = os.environ.get(variable)
            if value:
                sdk_root = Path(value).expanduser()
                candidates.extend(
                    [
                        sdk_root / "toolchains" / executable,
                        sdk_root / "openharmony" / "toolchains" / executable,
                    ]
                )
        if platform.system() == "Darwin":
            candidates.extend(
                [
                    Path("/Applications/DevEco-Studio.app/Contents/sdk/default/openharmony/toolchains")
                    / executable,
                    Path("/Volumes/ExtSSD/Applications/DevEco-Studio.app/Contents/sdk/default/openharmony/toolchains")
                    / executable,
                ]
            )
            for sdk_root in (
                Path.home() / "Library" / "Huawei" / "Sdk",
                Path.home() / "Library" / "OpenHarmony" / "Sdk",
            ):
                candidates.extend(sdk_root.glob("*/toolchains/hdc"))
                candidates.extend(sdk_root.glob("*/openharmony/toolchains/hdc"))
                candidates.extend(sdk_root.glob("openharmony/*/toolchains/hdc"))
                candidates.extend(sdk_root.glob("*/openharmony/*/toolchains/hdc"))
        elif platform.system() == "Windows":
            program_files = os.environ.get("ProgramFiles")
            if program_files:
                candidates.append(
                    Path(program_files)
                    / "Huawei"
                    / "DevEco Studio"
                    / "sdk"
                    / "default"
                    / "openharmony"
                    / "toolchains"
                    / executable
                )
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                windows_sdk_root = Path(local_app_data) / "Huawei" / "Sdk"
                candidates.append(
                    windows_sdk_root
                    / "openharmony"
                    / "toolchains"
                    / executable
                )
                candidates.extend(
                    windows_sdk_root.glob(
                        f"openharmony/*/toolchains/{executable}"
                    )
                )
                candidates.extend(
                    windows_sdk_root.glob(f"*/toolchains/{executable}")
                )
        return next((candidate for candidate in candidates if candidate.is_file()), None)

    def _run_hdc(
        self,
        arguments: list[str],
        *,
        identifier: str | None = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        if self.hdc_path is None:
            raise RuntimeError(
                "未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"
            )
        command = [str(self.hdc_path)]
        if identifier:
            command.extend(["-t", identifier])
        command.extend(arguments)
        try:
            return subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                creationflags=_SUBPROCESS_CREATION_FLAGS,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("HDC 操作超时，请保持鸿蒙设备解锁并重新连接。") from exc

    @staticmethod
    def _parse_devices(output: str) -> list[HarmonyDevice]:
        devices: list[HarmonyDevice] = []
        states = {"unknown", "ready", "connected", "offline", "unauthorized"}
        # Windows 版 hdc 在无设备时会输出两行：`[Empty]` 和缩进的 `hdc`。
        # 前者按前缀跳过，后者只有可执行名；hdc 的报错/聊天行都不能当成设备。
        noise_markers = (
            "[fail]",
            "not match target",
            "connect-key",
            "please confirm",
            "need connect",
        )
        noise_identifiers = {
            "connectkey",
            "connect",
            "device",
            "hdc",
            "hdc.exe",
            "hdc_std",
            "empty",
        }
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if (
                not line
                or line.lower() == "[empty]"
                or line.startswith("-")
                or line.startswith("[")
            ):
                continue
            lowered = line.lower()
            if any(marker in lowered for marker in noise_markers):
                continue
            parts = line.split()
            if not parts:
                continue
            key_match = re.search(r"(?:connectkey|key)[:=](\S+)", line, re.I)
            identifier = key_match.group(1) if key_match else parts[0]
            if identifier.lower() in noise_identifiers:
                continue
            # Windows 主板自带串口（如 `COM1  UART  Ready  unknown...  hdc`）会被
            # `hdc list targets -v` 列为 Ready，绝不是 USB/TCP 鸿蒙手机；跳过
            # UART 传输与 COM* 串口目标，避免无鸿蒙设备时凭空显示假设备并报错。
            if re.fullmatch(r"com\d+", identifier, re.I):
                continue
            if any(
                part.lower() == "uart"
                or re.fullmatch(r"(?:conn)?type[:=]uart", part, re.I)
                for part in parts[1:]
            ):
                continue
            state_match = re.search(r"(?:connstatus|status)[:=](\w+)", line, re.I)
            if state_match:
                state = state_match.group(1).lower()
            else:
                state = next(
                    (part.lower() for part in parts[1:] if part.lower() in states),
                    "connected" if len(parts) == 1 else "unknown",
                )
            if len(parts) == 1:
                # 单列输出可能是 USB 序列号（允许纯字母）或 TCP 的 host:port。
                # 只按噪声词与形态丢弃：device:abc123、key:xxx 这类带冒号的
                # 字段不是设备（真正的 TCP 目标必须形如 IPv4:端口）。
                if key_match is not None:
                    # 单列里出现 connectkey:/key: 是 hdc 的诊断/回显行（例如
                    # connectkey:19d2f3），不是设备序列号。
                    continue
                if ":" in identifier:
                    host, _, port = identifier.partition(":")
                    if not (
                        port.isdigit()
                        and host.count(".") == 3
                        and all(part.isdigit() for part in host.split("."))
                    ):
                        continue
                if identifier.lower() in noise_identifiers:
                    continue
            name_match = re.search(
                r"(?:devicename|model)[:=]([^\t,]+)", line, re.I
            )
            name = name_match.group(1).strip() if name_match else "HarmonyOS 设备"
            devices.append(HarmonyDevice(identifier, state, name))
        return devices

    def _devices(self) -> list[HarmonyDevice]:
        if self.hdc_path is None:
            return []
        now = time.monotonic()
        if now - self.last_device_scan_at < 6.0:
            return list(self.cached_devices)
        result = self._run_hdc(["list", "targets", "-v"], timeout=8)
        devices = self._parse_devices(result.stdout)
        if not devices and result.returncode != 0:
            fallback = self._run_hdc(["list", "targets"], timeout=8)
            devices = self._parse_devices(fallback.stdout)
        self.cached_devices = devices
        self.last_device_scan_at = now
        return list(devices)

    def _authorized_device(self) -> HarmonyDevice:
        devices = self._devices()
        if self.target_identifier:
            devices = [
                device
                for device in devices
                if device.identifier == self.target_identifier
            ]
        ready = next(
            (device for device in devices if device.state in self.READY_STATES),
            None,
        )
        if ready:
            return ready
        if any(device.state == "unauthorized" for device in devices):
            raise RuntimeError(
                "请解锁鸿蒙设备，并在开发者选项中允许 USB 调试授权。"
            )
        if devices:
            raise RuntimeError(f"鸿蒙设备当前不可用：HDC {devices[0].state}")
        raise RuntimeError("未检测到通过 HDC 连接的鸿蒙设备。")

    def device_connected(self) -> bool:
        with self.hdc_lock:
            devices = self._devices()
        if self.target_identifier:
            devices = [
                device
                for device in devices
                if device.identifier == self.target_identifier
            ]
        if devices:
            device = next(
                (item for item in devices if item.state in self.READY_STATES),
                devices[0],
            )
            if device.name != "HarmonyOS 设备":
                self.name = device.name
            if device.state in self.READY_STATES:
                self.detail = "HarmonyOS · HDC USB 调试已连接"
            elif device.state == "unauthorized":
                self.detail = "HarmonyOS · 等待 USB 调试授权"
            else:
                self.detail = f"HarmonyOS · HDC {device.state}"
            self.connection_state = device.state
            self.last_device = device
        else:
            self.connection_state = "unknown"
            self.last_device = None
        return bool(devices)

    HARMONY_PACKAGE_SUFFIXES = (".hap", ".app")
    HARMONY_EXTRACT_MAX_FILES = 64
    HARMONY_EXTRACT_MAX_BYTES = 2 * 1024 * 1024 * 1024

    def supports_harmony_package_install(self) -> bool:
        return (
            self.hdc_path is not None
            and self.target_identifier is not None
            and self.connection_state in self.READY_STATES
        )

    def _stop_harmony_install(self) -> None:
        lock = getattr(self, "harmony_install_process_lock", None)
        if lock is not None:
            with lock:
                process = getattr(self, "harmony_install_process", None)
                self.harmony_install_process = None
        else:
            process = getattr(self, "harmony_install_process", None)
            self.harmony_install_process = None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass

    def _run_hdc_cancellable(
        self,
        arguments: list[str],
        *,
        identifier: str,
        timeout: int,
        cancel_event: threading.Event | None,
        timeout_message: str,
    ) -> subprocess.CompletedProcess[str]:
        if self.hdc_path is None:
            raise RuntimeError(
                "未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"
            )
        command = [str(self.hdc_path), "-t", identifier, *arguments]
        cancelled_after_register = False
        with self.harmony_install_process_lock:
            if cancel_event is not None and cancel_event.is_set():
                raise ApkInstallCancelled()
            if self.harmony_install_process is not None:
                raise RuntimeError("已有鸿蒙安装包正在安装，请稍候。")
            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_SUBPROCESS_CREATION_FLAGS,
                )
            except OSError as exc:
                raise RuntimeError("无法启动 HDC 安装命令。") from exc
            self.harmony_install_process = process
            if cancel_event is not None and cancel_event.is_set():
                cancelled_after_register = True
        if cancelled_after_register:
            self._stop_harmony_install()
            raise ApkInstallCancelled()
        if cancel_event is not None and cancel_event.is_set():
            self._stop_harmony_install()
            raise ApkInstallCancelled()
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            try:
                process.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                pass
            raise RuntimeError(timeout_message) from exc
        finally:
            with self.harmony_install_process_lock:
                if self.harmony_install_process is process:
                    self.harmony_install_process = None
        if cancel_event is not None and cancel_event.is_set():
            raise ApkInstallCancelled()
        return subprocess.CompletedProcess(
            command,
            process.returncode if process.returncode is not None else 1,
            stdout or "",
            stderr or "",
        )

    @classmethod
    def _prepare_harmony_install_files(
        cls,
        package_path: Path,
        staging_dir: Path,
        *,
        device_type: str | None = None,
    ) -> list[Path]:
        try:
            resolved = package_path.expanduser().resolve()
        except OSError as exc:
            raise RuntimeError("鸿蒙安装包路径参数不正确。") from exc
        suffix = resolved.suffix.lower()
        if not resolved.is_file() or suffix not in cls.HARMONY_PACKAGE_SUFFIXES:
            raise RuntimeError("请选择有效的 .hap 或鸿蒙 .app 安装包。")
        try:
            with resolved.open("rb") as source:
                if source.read(2) != b"PK":
                    raise RuntimeError("这个文件不是有效的鸿蒙安装包。")
        except OSError as exc:
            raise RuntimeError("无法读取鸿蒙安装包。") from exc
        try:
            zf = zipfile.ZipFile(resolved, "r")
        except (OSError, zipfile.BadZipFile) as exc:
            raise RuntimeError("这个文件不是有效的鸿蒙安装包。") from exc
        with zf:
            if suffix == ".hap":
                return [resolved]
            members: list[zipfile.ZipInfo] = []
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = info.filename
                if name.startswith("__MACOSX/"):
                    continue
                posix = PurePosixPath(name)
                if (
                    name.startswith("/")
                    or name.startswith("\\")
                    or ".." in posix.parts
                    or (posix.parts and ":" in posix.parts[0])
                ):
                    raise RuntimeError("鸿蒙安装包内存在不安全的文件路径。")
                if posix.suffix.lower() in {".hap", ".hsp"}:
                    members.append(info)
            if not members:
                raise RuntimeError(
                    "这个 .app 文件里没有可安装的 .hap 或 .hsp 模块，可能不是有效的鸿蒙安装包。"
                )
            normalized_device_type = (device_type or "").strip().lower()
            if normalized_device_type:
                try:
                    pack_raw = zf.read("pack.info")
                    pack_data = json.loads(pack_raw.decode("utf-8"))
                    pkg_device_types: dict[str, set[str]] = {}
                    for entry in pack_data.get("packages", []):
                        if not isinstance(entry, dict):
                            continue
                        pkg_name = str(entry.get("name") or "").strip().lower()
                        raw_types = entry.get("deviceType")
                        if pkg_name and isinstance(raw_types, list):
                            pkg_device_types[pkg_name] = {
                                str(item).strip().lower()
                                for item in raw_types
                                if isinstance(item, str)
                            }
                    if pkg_device_types:
                        matched: list[zipfile.ZipInfo] = []
                        for info in members:
                            stem = PurePosixPath(info.filename).stem.lower()
                            allowed_types = pkg_device_types.get(stem)
                            if allowed_types is None:
                                allowed_types = next(
                                    (
                                        types
                                        for name_key, types in pkg_device_types.items()
                                        if stem.startswith(name_key + "-")
                                    ),
                                    None,
                                )
                            if (
                                allowed_types is None
                                or normalized_device_type in allowed_types
                            ):
                                matched.append(info)
                        if matched:
                            members = matched
                except Exception:
                    pass
            if len(members) > cls.HARMONY_EXTRACT_MAX_FILES:
                raise RuntimeError("鸿蒙 .app 安装包包含的模块数量超出限制。")
            staging_dir.mkdir(parents=True, exist_ok=True)
            extracted: list[Path] = []
            total_bytes = 0
            for index, info in enumerate(members):
                member_suffix = PurePosixPath(info.filename).suffix.lower()
                dest = staging_dir / f"pkg_{index:02d}{member_suffix}"
                with zf.open(info, "r") as src, dest.open("wb") as out:
                    while True:
                        chunk = src.read(256 * 1024)
                        if not chunk:
                            break
                        total_bytes += len(chunk)
                        if total_bytes > cls.HARMONY_EXTRACT_MAX_BYTES:
                            raise RuntimeError("鸿蒙 .app 安装包解压后体积超出限制。")
                        out.write(chunk)
                extracted.append(dest)
            return extracted

    @staticmethod
    def _format_harmony_install_error(output: str, identifier: str) -> str:
        text = " ".join(str(output or "").split())
        if identifier:
            text = text.replace(identifier, "<设备>")
        text = re.sub(r"/data/local/tmp/pmd-hos-[^\s,;'\"]*", "临时安装包", text)
        lowered = text.lower()
        if any(
            token in lowered
            for token in ("9568266", "install permission denied")
        ):
            return "鸿蒙安装失败：系统拒绝通过 USB 调试安装（9568266，通常为 Release/企业发布签名包，请改用 Debug 调试签名包或通过应用市场/企业分发安装）。"
        if any(
            token in lowered
            for token in (
                "9568332",
                "different signature",
                "signature not match",
                "inconsistent signature",
            )
        ):
            return "鸿蒙安装失败：安装包与手机已有应用签名不一致，请先卸载旧版后重试。"
        if any(
            token in lowered
            for token in (
                "9568322",
                "9568323",
                "signature verification",
                "verify signature",
                "invalid signature",
                "not allowed to install",
                "check_signature",
            )
        ):
            return "鸿蒙安装失败：安装包签名校验未通过（请确认使用调试/内测签名且包含当前设备 UDID）。"
        if any(
            token in lowered for token in ("9568321", "9568289", "downgrade")
        ):
            return "鸿蒙安装失败：手机上已有更高版本的应用，无法降级覆盖安装。"
        if any(
            token in lowered
            for token in ("9568295", "no space", "insufficient storage", "disk full")
        ):
            return "鸿蒙安装失败：手机存储空间不足。"
        if any(
            token in lowered
            for token in ("9568347", "9568265", "device type", "not support")
        ):
            return "鸿蒙安装失败：该安装包不支持当前设备类型或系统版本。"
        if any(
            token in lowered for token in ("parse", "invalid hap", "invalid bundle")
        ):
            return "鸿蒙安装失败：安装包格式或清单解析失败，请确认文件完整。"
        if any(token in lowered for token in ("unauthorized", "please confirm")):
            return "鸿蒙安装失败：请解锁鸿蒙设备并允许 USB 调试授权。"
        if any(
            token in lowered
            for token in ("not match target", "offline", "connect-key")
        ):
            return "鸿蒙安装失败：鸿蒙设备已断开或不可用。"
        lines = [
            line.strip()
            for line in str(output or "").splitlines()
            if line.strip()
        ]
        detail = lines[-1] if lines else "HDC 未返回安装结果。"
        if identifier:
            detail = detail.replace(identifier, "<设备>")
        detail = re.sub(r"/data/local/tmp/pmd-hos-[^\s,;'\"]*", "临时安装包", detail)
        return f"鸿蒙安装失败：{detail[:240]}"

    def install_harmony_package(
        self,
        package_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        del device_key
        if cancel_event is not None and cancel_event.is_set():
            raise ApkInstallCancelled()
        try:
            resolved = package_path.expanduser().resolve()
        except OSError as exc:
            raise RuntimeError("鸿蒙安装包路径参数不正确。") from exc
        if (
            not resolved.is_file()
            or resolved.suffix.lower() not in self.HARMONY_PACKAGE_SUFFIXES
        ):
            raise RuntimeError("请选择有效的 .hap 或鸿蒙 .app 安装包。")
        try:
            with resolved.open("rb") as source:
                if source.read(2) != b"PK":
                    raise RuntimeError("这个文件不是有效的鸿蒙安装包。")
        except OSError as exc:
            raise RuntimeError("无法读取鸿蒙安装包。") from exc

        with self.hdc_lock:
            if self.hdc_path is None:
                raise RuntimeError(
                    "未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"
                )
            device = self._authorized_device()
            identifier = device.identifier

        device_type: str | None = None
        if resolved.suffix.lower() == ".app":
            try:
                probe = self._run_hdc(
                    ["shell", "param get const.product.devicetype"],
                    identifier=identifier,
                    timeout=6,
                )
                if probe.returncode == 0 and not self._hdc_reported_failure(probe):
                    candidate = probe.stdout.strip().splitlines()
                    if candidate:
                        device_type = candidate[0].strip()
            except Exception:
                device_type = None

        remote_dir = f"/data/local/tmp/pmd-hos-{secrets.token_hex(6)}"
        remote_created = False
        with tempfile.TemporaryDirectory(prefix="pmd-hos-install-") as temp_root:
            local_files = self._prepare_harmony_install_files(
                resolved,
                Path(temp_root),
                device_type=device_type,
            )
            try:
                mkdir_res = self._run_hdc_cancellable(
                    ["shell", f"mkdir -p {remote_dir}"],
                    identifier=identifier,
                    timeout=15,
                    cancel_event=cancel_event,
                    timeout_message="创建鸿蒙设备临时目录超时。",
                )
                mkdir_combined = f"{mkdir_res.stdout}\n{mkdir_res.stderr}"
                if mkdir_res.returncode != 0 or self._hdc_reported_failure(mkdir_res):
                    raise RuntimeError(
                        self._format_harmony_install_error(mkdir_combined, identifier)
                    )
                remote_created = True
                for index, local_file in enumerate(local_files):
                    remote_file = (
                        f"{remote_dir}/pkg_{index:02d}{local_file.suffix.lower()}"
                    )
                    send_res = self._run_hdc_cancellable(
                        ["file", "send", str(local_file), remote_file],
                        identifier=identifier,
                        timeout=300,
                        cancel_event=cancel_event,
                        timeout_message="向鸿蒙设备传输安装包超过 5 分钟，已停止安装。",
                    )
                    send_combined = f"{send_res.stdout}\n{send_res.stderr}"
                    send_lower = send_combined.lower()
                    if (
                        send_res.returncode != 0
                        or self._hdc_reported_failure(send_res)
                        or "transfer fail" in send_lower
                        or "file send fail" in send_lower
                        or "no space" in send_lower
                    ):
                        raise RuntimeError(
                            self._format_harmony_install_error(send_combined, identifier)
                        )
                install_res = self._run_hdc_cancellable(
                    ["shell", f"bm install -r -p {remote_dir}"],
                    identifier=identifier,
                    timeout=600,
                    cancel_event=cancel_event,
                    timeout_message="鸿蒙安装包安装超过 10 分钟，已停止安装。",
                )
                combined = f"{install_res.stdout}\n{install_res.stderr}"
                if (
                    install_res.returncode == 0
                    and "install bundle successfully" in combined.lower()
                    and not self._hdc_reported_failure(install_res)
                ):
                    return
                raise RuntimeError(
                    self._format_harmony_install_error(combined, identifier)
                )
            finally:
                if remote_created:
                    try:
                        self._run_hdc(
                            ["shell", f"rm -rf {remote_dir}"],
                            identifier=identifier,
                            timeout=15,
                        )
                    except Exception:
                        pass

    def media_refresh_interval_seconds(self) -> float:
        return HARMONY_MEDIA_REFRESH_INTERVAL_SECONDS

    # 桌面端每 2–3 秒轮询一次 media.list；鸿蒙没有 MediaStore 那样可增量的
    # 查询接口，完整列表必须在手机上 find 整个媒体库（真机实测 4.5–7 秒）。
    # 这里只 stat 媒体库下的相册目录（一次 hdc shell，真机实测 0.09–0.15 秒）
    # 作为变更指纹；调用方在指纹未变时复用上次结果，并另有 15 秒兜底全量刷新，
    # 因此未监控到的变化最多晚一个兜底周期被发现，不会永久漏掉。
    #
    # 用 glob 直接列出全部一级子目录，而不是从已缓存记录反推目录：反推只能覆盖
    # 「当前列表里出现过的相册」，新内容落在其它相册时（哪个相册出现在最近 100
    # 项里取决于当前构成）指纹不会变，要等兜底周期才刷新。glob 一次 stat 全部
    # 子目录的成本几乎与 stat 一个目录相同（HDC 往返占主要成本），覆盖更完整。
    #
    # 媒体库根目录不能进指纹：真机（ALT-AL10 / HarmonyOS 的 media_fuse 视图）
    # 上它每次 stat 都返回“当前时间”（2026-10-26 实测 9 次采样里 mtime 每秒 +1
    # 秒），一旦纳入就会让指纹每次都变、缓存永远不命中，等于白跑一轮全量扫描。
    # 一级相册在空闲时 mtime 稳定，增删截图后可能稍晚才变化，也可能保留删除时间。
    #
    # 只做一级子目录：`<root>/*/*/` 这类二级 glob 会让手机端 shell 为每个子目录
    # 反查目录项（真机实测 3.1–5.1 秒，比一级 glob 慢约 30 倍），因此二级相册的
    # 变化交给 15 秒兜底。glob 没有匹配时 stat 会失败并输出空，按指纹不可用处理。
    MEDIA_REVISION_TIMEOUT_SECONDS = 10
    MEDIA_REVISION_MAX_DIRECTORIES = 32

    def _read_album_revision(self, identifier: str, *, timeout: int) -> str | None:
        root = (self.media_root or "").rstrip("/")
        if root and "\n" not in root:
            # 先按 mtime 降序再截断。相册超过上限时，新截图也能进入指纹。
            script = (
                "date +PMD_NOW=%s; "
                f"stat -c '%Y:%s %n' {shlex.quote(root)}/*/ 2>/dev/null "
                f"| sort -rn | head -n {self.MEDIA_REVISION_MAX_DIRECTORIES}"
            )
        else:
            # mediatool 回退路径只能探测已有记录所在的相册。
            directories = {
                PurePosixPath(record.remote_path).parent.as_posix()
                for record in self.records.values() if record.remote_path
            }
            ordered = sorted(
                path for path in directories if path.startswith("/") and "\n" not in path
            )[: self.MEDIA_REVISION_MAX_DIRECTORIES]
            if not ordered:
                return None
            script = (
                "stat -c '%Y %n' " + " ".join(shlex.quote(path) for path in ordered)
                + " 2>/dev/null | sort"
            )
        result = self._run_hdc(["shell", script], identifier=identifier, timeout=timeout)
        fingerprint = result.stdout.strip()
        if result.returncode != 0 or self._hdc_reported_failure(result) or not fingerprint:
            return None
        lines = fingerprint.splitlines()
        if root and lines[0].startswith("PMD_NOW="):
            # media_fuse 目录 mtime 只有整秒，部分固件的目录大小也不随张数变化。
            # 用手机时钟标记最近两秒的目录，离开该时间段时再读一次，覆盖同秒连拍。
            now = int(lines.pop(0).removeprefix("PMD_NOW="))
            if not lines:
                return None
            for i, line in enumerate(lines):
                stamp, _, path = line.partition(" ")
                seconds = stamp.partition(":")[0]
                if seconds.isdecimal() and abs(now - int(seconds)) <= 1:
                    lines[i] = f"{stamp}:recent {path}"
            fingerprint = "\n".join(lines)
        revision = hashlib.sha256(fingerprint.encode("utf-8")).hexdigest()
        # 只将完整、可核对的一级目录集合用于增量读取。截断或异常时仍可用指纹触发全量。
        if root and len(lines) < self.MEDIA_REVISION_MAX_DIRECTORIES:
            albums: dict[str, str] = {}
            for line in lines:
                stamp, _, path = line.partition(" ")
                folder = path.rstrip("/")
                if (
                    not re.fullmatch(r"[0-9]+(?::[0-9]+)?(?::recent)?", stamp) or not path.endswith("/")
                    or PurePosixPath(folder).parent.as_posix() != root
                    or PurePosixPath(folder).name in ("", ".", "..")
                    or folder in albums
                ):
                    return revision
                albums[folder] = stamp
            self._album_revisions[revision] = albums
            if len(self._album_revisions) > 4:
                self._album_revisions.pop(next(iter(self._album_revisions)))
        return revision

    def poll_media_revision(self) -> str | None:
        """可见窗口设备轮询的轻量探测，遇到下载、全量扫描等操作直接跳过。"""
        if not self.hdc_lock.acquire(blocking=False):
            return None
        try:
            if not self.media_root or not self.target_identifier or self.connection_state not in self.READY_STATES:
                return None
            return self._read_album_revision(self.target_identifier, timeout=1)
        except (OSError, RuntimeError, ValueError):
            return None
        finally:
            self.hdc_lock.release()

    def media_revision(self) -> str | None:
        try:
            with self.hdc_lock:
                cold = not self.media_root and not self.records
                if cold:
                    if self._initial_root_probe_done or self.connection_state not in self.READY_STATES:
                        return None
                    self._initial_root_probe_done = True
                device = self._authorized_device()
                if cold:
                    # 首屏前只尝试一次，失败交给正常列表流程，避免 mediatool 机型反复等待。
                    self._discover_media_root(device.identifier, timeout=1)
                return self._read_album_revision(
                    device.identifier, timeout=self.MEDIA_REVISION_TIMEOUT_SECONDS,
                )
        except Exception:
            return None

    @staticmethod
    def _media_kind(filename: str) -> str | None:
        suffix = PurePosixPath(filename).suffix.lower()
        if suffix in HarmonyMediaProvider.IMAGE_EXTENSIONS:
            return "image"
        if suffix in HarmonyMediaProvider.VIDEO_EXTENSIONS:
            return "video"
        return None

    @staticmethod
    def _infer_media_timestamp(value: str, fallback: float = 0) -> float:
        epoch_match = re.search(r"(?:IMG|VID|Screenshot)[_-](1\d{9}|2\d{9})", value, re.I)
        if epoch_match:
            try:
                return float(epoch_match.group(1))
            except ValueError:
                pass
        date_match = re.search(
            r"(20\d{2})[-_]?([01]\d)[-_]?([0-3]\d)[-_ T]?([0-2]\d)[-_]?([0-5]\d)[-_]?([0-5]\d)",
            value,
        )
        if date_match:
            try:
                return datetime(
                    *(int(part) for part in date_match.groups())
                ).timestamp()
            except ValueError:
                pass
        return fallback if fallback >= 946684800 else 0.0

    @staticmethod
    def _hdc_command_unavailable(result: subprocess.CompletedProcess[str]) -> bool:
        output = (result.stdout + result.stderr).lower()
        return "not found" in output or "unknown command" in output

    @staticmethod
    def _hdc_reported_failure(result: subprocess.CompletedProcess[str]) -> bool:
        output = (result.stdout + result.stderr).lower()
        return any(
            marker in output
            for marker in (
                "[fail]",
                "[error]",
                "query issue failed",
                "permission denied",
                "operation not permitted",
            )
        )

    def _discover_media_root(self, identifier: str, *, timeout: int = 12) -> str | None:
        if self.media_root:
            return self.media_root
        command = (
            'for path in /mnt/data/*/media_fuse/Photo; do '
            '[ -d "$path" ] && echo "$path"; done'
        )
        result = self._run_hdc(["shell", command], identifier=identifier, timeout=timeout)
        roots = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip().startswith("/mnt/data/")
            and line.strip().endswith("/media_fuse/Photo")
        ]
        if roots:
            self.media_root = roots[0]
        return self.media_root

    # 真机实测（鸿蒙 ALT-AL10、3109 个文件）：`find -print0 | xargs -0 stat`
    # 整库扫描约 6.6 秒，其中约 3.4 秒花在给每个文件单独起 stat 进程上；
    # `find -printf` 让 find 在遍历时直接输出，同一次扫描降到约 4.5 秒（−32%）。
    # -printf 是 GNU/busybox 扩展，不是所有设备的 find 都支持，因此两条路径都保留，
    # 输出格式一致（mtime|size|path），由调用方在快路径失败或没有条目时回退。
    MEDIA_SCAN_LIMIT = 400
    # hdc 客户端不会把远端 shell 的退出码传回来（失败也常是 0），所以命令
    # 必须在 stdout 末尾打印成功标记；缺少标记即视为扫描失败。
    MEDIA_SCAN_OK = "PMD_SCAN_OK"
    MEDIA_SCAN_FAIL_PREFIX = "PMD_SCAN_FAIL"

    def _media_scan_command(self, root: str, *, fast: bool) -> str:
        """构造整库扫描命令，并显式报告 find/xargs/sort 的成功或失败。

        历史上命令以 sort ... | head 结尾，管道最后一段 head 的 0 退出码
        会掩蔽 find/stat 的权限、IO 或 -printf 不支持等失败，调用方会把
        失败当成空相册。这里先把结果落到设备临时文件，逐段检查退出码；
        注意 hdc 客户端并不会把远端 exit 1 传回来（失败也常是 rc=0），
        因此成功时在 stdout 末尾打印 PMD_SCAN_OK，失败时打印
        PMD_SCAN_FAIL:<阶段>，调用方必须看到成功标记才接受结果。临时文件
        在正常和失败路径都会清理。
        """
        quoted_root = shlex.quote(root)
        head = f"head -n {self.MEDIA_SCAN_LIMIT}"
        if fast:
            return (
                "d=/data/local/tmp; [ -w \"$d\" ] || d=/tmp; "
                f"tmp=$d/pmd_scan_$$.rows; sorted=$tmp.sorted; "
                f"find {quoted_root} -type f -printf '%T@|%s|%p\\n' "
                "> \"$tmp\" 2>/dev/null; find_rc=$?; sort_rc=0; head_rc=0; "
                "if [ \"$find_rc\" -eq 0 ]; then "
                "LC_ALL=C sort -t '|' -k1,1nr -k2,2nr -k3 \"$tmp\" > \"$sorted\" 2>/dev/null; "
                "sort_rc=$?; "
                "if [ \"$sort_rc\" -eq 0 ]; then "
                f"{head} \"$sorted\"; head_rc=$?; "
                "fi; fi; "
                "rm -f \"$tmp\" \"$sorted\"; "
                "if [ \"$find_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:find; exit 1; fi; "
                "if [ \"$sort_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:sort; exit 1; fi; "
                "if [ \"$head_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:head; exit 1; fi; "
                "echo PMD_SCAN_OK"
            )
        return (
            "d=/data/local/tmp; [ -w \"$d\" ] || d=/tmp; "
            f"tmp=$d/pmd_scan_$$.names; rows=$tmp.rows; sorted=$rows.sorted; "
            f"find {quoted_root} -type f -print0 > \"$tmp\" 2>/dev/null; find_rc=$?; "
            "rows_rc=0; xargs_rc=0; sort_rc=0; head_rc=0; "
            "if [ \"$find_rc\" -eq 0 ]; then "
            # 先生成空的 $rows：真正空相册时 xargs 会被跳过，后续 sort
            # 仍需要一个存在的输入文件，否则 sort 会以 rc=2 退出。
            "printf '' > \"$rows\" 2>/dev/null; rows_rc=$?; "
            "if [ \"$rows_rc\" -eq 0 ] && [ -s \"$tmp\" ]; then "
            "xargs -0 stat -c '%Y|%s|%n' < \"$tmp\" > \"$rows\" 2>/dev/null; "
            "xargs_rc=$?; "
            "fi; "
            "if [ \"$rows_rc\" -eq 0 ] && [ \"$xargs_rc\" -eq 0 ]; then "
            "LC_ALL=C sort -t '|' -k1,1nr -k2,2nr -k3 \"$rows\" > \"$sorted\" 2>/dev/null; "
            "sort_rc=$?; "
            "if [ \"$sort_rc\" -eq 0 ]; then "
            f"{head} \"$sorted\"; head_rc=$?; "
            "fi; fi; fi; "
            "rm -f \"$tmp\" \"$rows\" \"$sorted\"; "
            "if [ \"$find_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:find; exit 1; fi; "
            "if [ \"$rows_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:tmp; exit 1; fi; "
            "if [ \"$xargs_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:xargs; exit 1; fi; "
            "if [ \"$sort_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:sort; exit 1; fi; "
            "if [ \"$head_rc\" -ne 0 ]; then echo PMD_SCAN_FAIL:head; exit 1; fi; "
            "echo PMD_SCAN_OK"
        )

    def _scan_media_entries(
        self,
        device: HarmonyDevice,
        root: str,
        *,
        fast: bool,
        timeout: int = 30,
    ) -> tuple[list[tuple[float, int, str]], str | None]:
        """扫描整库，返回 (条目列表, 错误原因)。

        error_reason 为 None 表示 HDC 命令成功执行；空条目列表表示扫描成功但
        确实没有文件。命令非零、超时、HDC 报告失败、缺少成功标记或输出完全
        无法解析时返回错误原因，调用方据此区分“真正空相册”和“临时扫描失败”，
        不能把失败当成空列表继续展示。
        """
        try:
            result = self._run_hdc(
                ["shell", self._media_scan_command(root, fast=fast)],
                identifier=device.identifier,
                timeout=timeout,
            )
        except RuntimeError as exc:
            return [], str(exc) or "HDC 扫描命令执行失败"
        if result.returncode != 0:
            return [], "HDC 扫描命令返回非零退出码"
        if self._hdc_reported_failure(result):
            return [], "HDC 扫描命令报告失败"
        scan_ok = False
        data_lines: list[str] = []
        for line in result.stdout.splitlines():
            stripped = line.strip()
            if stripped == self.MEDIA_SCAN_OK:
                scan_ok = True
                continue
            if stripped.startswith(self.MEDIA_SCAN_FAIL_PREFIX):
                return [], f"HDC 扫描命令报告失败（{stripped}）"
            data_lines.append(line)
        if not scan_ok:
            # hdc 客户端失败时也可能返回 rc=0，不能只看退出码。
            return [], "HDC 扫描命令未返回成功标记"
        entries: list[tuple[float, int, str]] = []
        for line in data_lines:
            parts = line.strip().split("|", 2)
            if len(parts) != 3:
                continue
            try:
                # 保留 find 的小数秒，避免连拍排序和同名覆盖的文件版本丢失。
                modified_at = float(parts[0])
                if not math.isfinite(modified_at):
                    continue
                size = max(0, int(parts[1]))
            except ValueError:
                continue
            remote_path = parts[2].strip().strip("'\"")
            if not remote_path:
                continue
            entries.append((modified_at, size, remote_path))
        if not entries and any(line.strip() for line in data_lines):
            # 有输出却解析不出任何条目：find 输出格式不对、命令只打印了错误
            # 文本，或输出被截断。这不是空相册，必须让调用方尝试慢路径/报错。
            return [], "HDC 扫描输出无法解析"
        return entries, None

    def _list_direct_media(
        self,
        device: HarmonyDevice,
    ) -> tuple[list[MediaItem], bool]:
        self.last_scan_error = None
        try:
            root = self._discover_media_root(device.identifier)
        except RuntimeError as exc:
            self.last_scan_error = str(exc) or "无法探测鸿蒙媒体库根目录"
            return [], False
        if not root:
            return [], False
        try:
            root_probe = self._run_hdc(
                ["shell", f"stat -c '%F' {shlex.quote(root)}"],
                identifier=device.identifier,
                timeout=12,
            )
        except RuntimeError as exc:
            self.last_scan_error = str(exc) or "无法探测鸿蒙媒体库根目录"
            return [], False
        if root_probe.returncode != 0 or self._hdc_reported_failure(root_probe):
            self.last_scan_error = "鸿蒙媒体库根目录当前不可用"
            return [], False
        rows, fast_error = self._scan_media_entries(device, root, fast=True)
        if fast_error is not None or not rows:
            # 快路径失败（-printf 不支持、权限或 IO 错误）或一个条目都没拿到时，
            # 都退回逐个 stat 的通用写法。快路径即使输出了部分条目，只要退出码
            # 非零也不能用——那会是一份不完整列表。慢路径成功后才能把空结果当
            # 作真正空相册；两条路径都失败时向上抛错，由渲染层保留旧列表并提示。
            rows, slow_error = self._scan_media_entries(device, root, fast=False)
            if slow_error is not None:
                self.last_scan_error = slow_error
                raise HarmonyMediaUnavailable(
                    "鸿蒙媒体库扫描失败，请保持设备解锁并重新连接。"
                )
        # 快路径失败但慢路径成功时按成功处理；只有两条路径都失败才报错。
        self.last_scan_error = None
        return self._direct_media_items(device, rows), True

    @staticmethod
    def _media_scan_order(row: tuple[float, int, str]) -> tuple[float, int, str]:
        # 与手机端 sort 一致，不能让待更新相册中的同秒记录无条件插到最前面。
        return -row[0], -row[1], row[2]

    def list_media_delta(
        self, previous_revision: str, revision: str, previous_items: list[MediaItem],
    ) -> list[MediaItem] | None:
        """重读单个相册，用整库扫描的候选集合合并，无法补齐边界时退回全量。"""
        with self.hdc_lock:
            before = self._album_revisions.get(previous_revision)
            after = self._album_revisions.get(revision)
            if not before or not after or before.keys() - after.keys():
                return None
            changed = [path for path, stamp in after.items() if before.get(path) != stamp]
            if len(changed) != 1 or {item.id for item in previous_items} != self.records.keys():
                return None
            album = changed[0]
            device = self._authorized_device()
            if not self._direct_rows or any(
                record.transfer_mode != "direct" or record.identifier != device.identifier
                for record in self.records.values()
            ):
                return None
            replaced = {path for _, _, path in self._direct_rows if path.startswith(album + "/")}
            retained = [row for row in self._direct_rows if row[2] not in replaced]
            # 增量只是优化，限制慢相册的额外耗时，仍给完整查询留出时间。
            rows, error = self._scan_media_entries(device, album, fast=True, timeout=5)
            if error or not rows or any(
                size <= 0 or not path.startswith(album + "/") for _, size, path in rows
            ):
                return None
            paths = {path for _, _, path in rows}
            if len(paths) != len(rows) or not replaced.issubset(paths):
                return None
            combined = sorted(rows + retained, key=self._media_scan_order)[: self.MEDIA_SCAN_LIMIT]
            if len(self._direct_rows) == self.MEDIA_SCAN_LIMIT and (
                len(combined) < self.MEDIA_SCAN_LIMIT
                or self._media_scan_order(combined[-1]) > self._media_scan_order(self._direct_rows[-1])
            ):
                # 原边界向后移动，未缓存的其它相册文件可能需要补进候选集。
                return None
            return self._direct_media_items(device, combined)

    def _replace_records(self, records: dict[str, HarmonyMediaRecord]) -> None:
        # 仅保留相同源文件版本的尝试标记。同一个路径覆盖后必须允许重新生成缩略图。
        unchanged = {key for key, record in records.items() if self.records.get(key) == record}
        self.thumbnail_attempted_ids.intersection_update(unchanged)
        self.records = records

    def _direct_media_items(
        self, device: HarmonyDevice, rows: list[tuple[float, int, str]],
    ) -> list[MediaItem]:
        rows = sorted(rows, key=self._media_scan_order)[: self.MEDIA_SCAN_LIMIT]
        items: list[MediaItem] = []
        records: dict[str, HarmonyMediaRecord] = {}
        for modified_at, size, remote_path in rows:
            filename = PurePosixPath(remote_path).name
            kind = self._media_kind(filename)
            if kind is None:
                continue
            timestamp = self._infer_media_timestamp(remote_path, int(modified_at))
            stable_id = hashlib.sha256(remote_path.encode("utf-8")).hexdigest()[:24]
            item_id = f"harmony:{device.identifier}:{stable_id}"
            thumbnail_path = self._thumbnail_cache_path_values(
                item_id,
                size,
                timestamp,
            )
            thumbnail_ready = self._cache_entry_valid_values(
                thumbnail_path,
                item_id=item_id,
                source_size=size,
                source_modified_at=modified_at,
            )
            items.append(
                MediaItem(
                    id=item_id,
                    filename=filename,
                    kind=kind,
                    created_at=datetime.fromtimestamp(timestamp),
                    size=size,
                    thumbnail_path=(
                        thumbnail_path if thumbnail_ready else None
                    ),
                    modified_at=modified_at,
                )
            )
            records[item_id] = HarmonyMediaRecord(
                identifier=device.identifier,
                remote_path=remote_path,
                uri=None,
                transfer_mode="direct",
                source_size=size,
                source_modified_at=modified_at,
            )
        items.sort(key=lambda item: item.created_at, reverse=True)
        items = items[: self.MEDIA_LIMIT]
        self._direct_rows = rows
        self._replace_records({item.id: records[item.id] for item in items})
        self.known_metadata.clear()
        return items

    @staticmethod
    def _parse_mediatool_output(output: str) -> list[tuple[str, str, str]]:
        records: list[tuple[str, str, str]] = []
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if not line.startswith(('"file://media/Photo/', "file://media/Photo/")):
                continue
            try:
                row = next(csv.reader([line], skipinitialspace=True))
            except (csv.Error, StopIteration):
                continue
            if len(row) < 3:
                continue
            uri, display_name, data_path = (value.strip() for value in row[:3])
            if not uri.startswith("file://media/Photo/") or not data_path.startswith("/"):
                continue
            records.append((uri, display_name, data_path))
        return records

    def _stat_remote_paths(
        self,
        identifier: str,
        paths: list[str],
    ) -> dict[str, tuple[int, float]]:
        if not paths:
            return {}
        quoted_paths = " ".join(shlex.quote(path) for path in paths[: self.MEDIA_LIMIT])
        command = (
            f"for path in {quoted_paths}; do "
            "stat -c '%Y|%s|%n' \"$path\" 2>/dev/null; done"
        )
        result = self._run_hdc(
            ["shell", command],
            identifier=identifier,
            timeout=25,
        )
        metadata: dict[str, tuple[int, float]] = {}
        for line in result.stdout.splitlines():
            parts = line.strip().split("|", 2)
            if len(parts) != 3:
                continue
            try:
                modified_at = float(parts[0])
                size = max(0, int(parts[1]))
            except ValueError:
                continue
            metadata[parts[2].strip().strip("'\"")] = (size, modified_at)
        return metadata

    def _list_mediatool_media(
        self,
        device: HarmonyDevice,
    ) -> tuple[list[MediaItem], bool]:
        result = self._run_hdc(
            ["shell", "mediatool list all"],
            identifier=device.identifier,
            timeout=35,
        )
        if self._hdc_command_unavailable(result):
            return [], False
        if result.returncode != 0 or self._hdc_reported_failure(result):
            message = (result.stderr.strip() or result.stdout.strip()).splitlines()
            detail = message[-1] if message else "未知错误"
            raise RuntimeError(f"鸿蒙媒体库查询失败：{detail}")
        parsed = self._parse_mediatool_output(result.stdout)
        candidates: list[tuple[float, int, str, str, str, str]] = []
        seen: set[str] = set()
        for index, (uri, display_name, data_path) in enumerate(parsed):
            if uri in seen:
                continue
            seen.add(uri)
            filename = display_name or PurePosixPath(data_path).name
            kind = self._media_kind(filename)
            if kind is None:
                continue
            timestamp = self._infer_media_timestamp(
                f"{uri}/{display_name}/{data_path}"
            )
            candidates.append(
                (timestamp, -index, uri, filename, data_path, kind)
            )
        candidates.sort(reverse=True)
        candidates = candidates[: self.MEDIA_LIMIT]
        remote_metadata = self._stat_remote_paths(
            device.identifier,
            [candidate[4] for candidate in candidates],
        )
        items: list[MediaItem] = []
        records: dict[str, HarmonyMediaRecord] = {}
        for inferred_at, _order, uri, filename, data_path, kind in candidates:
            metadata_key = uri or data_path
            remote_size, remote_modified_at = remote_metadata.get(
                data_path, (0, 0.0)
            )
            known_size, known_modified_at = self.known_metadata.get(
                metadata_key, (0, 0.0)
            )
            size = remote_size or known_size
            modified_at = remote_modified_at or known_modified_at
            timestamp = inferred_at or self._infer_media_timestamp(data_path, modified_at)
            stable_id = hashlib.sha256(uri.encode("utf-8")).hexdigest()[:24]
            item_id = f"harmony:{device.identifier}:{stable_id}"
            thumbnail_path = self._thumbnail_cache_path_values(
                item_id,
                size,
                timestamp,
            )
            thumbnail_ready = self._cache_entry_valid_values(
                thumbnail_path,
                item_id=item_id,
                source_size=size,
                source_modified_at=modified_at or timestamp,
            )
            items.append(
                MediaItem(
                    id=item_id,
                    filename=filename,
                    kind=kind,
                    created_at=datetime.fromtimestamp(timestamp),
                    size=size,
                    thumbnail_path=(
                        thumbnail_path if thumbnail_ready else None
                    ),
                    modified_at=modified_at or timestamp,
                )
            )
            records[item_id] = HarmonyMediaRecord(
                identifier=device.identifier,
                remote_path=data_path,
                uri=uri,
                transfer_mode="mediatool",
                source_size=size,
                source_modified_at=modified_at,
            )
        self._direct_rows.clear()
        self._replace_records(records)
        active_metadata_keys = {
            record.uri or record.remote_path for record in records.values()
        }
        self.known_metadata = {
            key: value
            for key, value in self.known_metadata.items()
            if key in active_metadata_keys
        }
        return items, True

    def _read_device_property(
        self,
        identifier: str,
        parameter: str,
    ) -> str:
        result = self._run_hdc(
            ["shell", f"param get {shlex.quote(parameter)}"],
            identifier=identifier,
            timeout=8,
        )
        value = result.stdout.strip().strip('"')
        # hdc 出错时会把报错写到 stdout，例如
        # "[Fail]ExecuteCommand need connect-key? please confirm a device"。
        # 这些文本不能被当成设备型号/名称显示到界面上。
        if not value or len(value) > 96:
            return ""
        lowered = value.lower()
        # 只拒绝「已知的整行报错」或「已知前缀」：合法参数值里出现 error 等
        # 字样（例如厂商自定义型号）不能一律丢弃，否则界面会显示空名称。
        if lowered.startswith(
            (
                "[fail]",
                "[error]",
                "[empty]",
                "error:",
                "fail:",
                "executecommand",
                "connect server",
            )
        ):
            return ""
        if lowered in {"empty", "hdc", "hdc.exe", "hdc_std", "unknown"}:
            return ""
        # hdc 的「请确认设备」整句（不以 [ 开头）仍按完整句式拒绝。
        if "connect-key" in lowered and ("please" in lowered or "?" in lowered):
            return ""
        return value

    def list_media(self) -> list[MediaItem]:
        with self.hdc_lock:
            # 每次刷新都从干净状态开始；成功路径结束时再清空一次。
            self.last_scan_error = None
            device = self._authorized_device()
            if device.identifier != self.device_identity:
                self.records.clear()
                self.known_metadata.clear()
                self.thumbnail_attempted_ids.clear()
                self.media_root = None
                self._album_revisions.clear()
                self._direct_rows.clear()
                self._initial_root_probe_done = False
                self.api_version = None
                self.device_info_loaded = False
                self.device_identity = device.identifier

            if not self.device_info_loaded:
                market_name = self._read_device_property(
                    device.identifier, "const.product.model"
                )
                if not market_name:
                    market_name = self._read_device_property(
                        device.identifier, "const.product.name"
                    )
                api_text = self._read_device_property(
                    device.identifier, "const.ohos.apiversion"
                )
                try:
                    self.api_version = int(re.search(r"\d+", api_text).group())
                except (AttributeError, ValueError):
                    self.api_version = None
                self.name = market_name or device.name or "HarmonyOS 设备"
                self.device_info_loaded = True

            items, direct_supported = self._list_direct_media(device)
            source_name = "HDC Media Library"
            if not direct_supported:
                items, mediatool_supported = self._list_mediatool_media(device)
                source_name = "HDC mediatool"
                if not mediatool_supported:
                    raise RuntimeError(
                        "当前鸿蒙系统/HDC 未开放媒体库读取。请升级 HarmonyOS SDK，"
                        "并确认设备已开启开发者选项和 USB 调试。"
                    )
            api_label = f" API {self.api_version}" if self.api_version else ""
            self.detail = f"HarmonyOS{api_label} · USB 调试 · {source_name}"
            self.last_scan_error = None
            return items[: self.MEDIA_LIMIT]

    def _record(self, item: MediaItem) -> HarmonyMediaRecord:
        record = self.records.get(item.id)
        if record is None:
            raise RuntimeError("鸿蒙媒体记录已经失效，请等待列表自动刷新。")
        return record

    def _thumbnail_cache_path_values(
        self,
        item_id: str,
        _size: int,
        _timestamp: float,
    ) -> Path:
        # Keep the disk path stable when mediatool initially reports size=0.
        # A sidecar below validates source size/mtime before this file is reused.
        cache_name = hashlib.sha256(item_id.encode("utf-8")).hexdigest()[:24]
        return self.thumbnail_directory / f"{cache_name}.jpg"

    def _preview_cache_path(self, item: MediaItem) -> Path:
        cache_name = hashlib.sha256(item.id.encode("utf-8")).hexdigest()[:24]
        suffix = PurePosixPath(item.filename).suffix.lower() or ".media"
        return self.preview_directory / f"{cache_name}{suffix}"

    @staticmethod
    def _cache_metadata_path(path: Path) -> Path:
        return path.with_name(f"{path.name}.source.json")

    def _cache_companion_paths(self, path: Path) -> set[Path]:
        return {self._cache_metadata_path(path)}

    def _is_cache_path(self, path: Path) -> bool:
        return path.parent in {self.thumbnail_directory, self.preview_directory}

    @staticmethod
    def _read_cache_metadata(path: Path) -> dict[str, object] | None:
        metadata_path = HarmonyMediaProvider._cache_metadata_path(path)
        try:
            data = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    def _source_version(self, item: MediaItem) -> tuple[int, float]:
        record = self.records.get(item.id)
        size = record.source_size if record and record.source_size > 0 else item.size
        modified_at = (
            record.source_modified_at
            if record and record.source_modified_at >= 946684800
            else self._infer_media_timestamp(
                record.remote_path if record else item.filename,
                item.created_at.timestamp(),
            )
        )
        return max(0, size), modified_at

    def _cache_entry_valid_values(
        self,
        path: Path,
        *,
        item_id: str,
        source_size: int,
        source_modified_at: float,
        media_file: bool = False,
    ) -> bool:
        if not path.is_file():
            return False
        metadata = self._read_cache_metadata(path)
        if metadata is None or metadata.get("item_id") != item_id:
            return False
        try:
            cached_source_size = max(0, int(metadata.get("source_size", 0)))
            cached_modified_at = float(metadata.get("source_modified_at", 0.0))
            cached_content_size = max(0, int(metadata.get("content_size", 0)))
            actual_content_size = path.stat().st_size
        except (OSError, TypeError, ValueError):
            return False
        if cached_content_size <= 0 or actual_content_size != cached_content_size:
            return False
        if source_size > 0 and cached_source_size != source_size:
            return False
        if (
            source_modified_at >= 946684800
            and cached_modified_at != source_modified_at
        ):
            return False
        if media_file and cached_source_size > 0 and actual_content_size != cached_source_size:
            return False
        return True

    def _cache_entry_valid(
        self,
        path: Path,
        item: MediaItem,
        *,
        media_file: bool = False,
    ) -> bool:
        source_size, source_modified_at = self._source_version(item)
        return self._cache_entry_valid_values(
            path,
            item_id=item.id,
            source_size=source_size,
            source_modified_at=source_modified_at,
            media_file=media_file,
        )

    def _write_cache_metadata(
        self,
        path: Path,
        item: MediaItem,
        *,
        source_size: int | None = None,
        source_modified_at: float | None = None,
    ) -> None:
        if not self._is_cache_path(path):
            return
        current_size, current_modified_at = self._source_version(item)
        metadata = {
            "version": 1,
            "item_id": item.id,
            "source_size": max(0, source_size if source_size is not None else current_size),
            "source_modified_at": (
                source_modified_at
                if source_modified_at is not None
                else current_modified_at
            ),
            "content_size": path.stat().st_size,
        }
        metadata_path = self._cache_metadata_path(path)
        partial = metadata_path.with_name(f"{metadata_path.name}.part")
        partial.write_text(
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        partial.replace(metadata_path)

    def _remove_cache_entry(self, path: Path) -> None:
        path.unlink(missing_ok=True)
        self._cache_metadata_path(path).unlink(missing_ok=True)

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        thumbnail_path = item.thumbnail_path or self._thumbnail_cache_path(item)
        if self._cache_entry_valid(thumbnail_path, item):
            try:
                with Image.open(thumbnail_path) as source:
                    return contain_image(source, size)
            except Exception:
                self._remove_cache_entry(thumbnail_path)
        return make_fallback_thumbnail(item, size)

    def preview_file(self, item: MediaItem) -> Path:
        destination = self._preview_cache_path(item)
        self.retain_preview_file(destination)
        try:
            with self.hdc_lock:
                destination = self._pull_to(item, destination)
            try:
                destination.touch()
                metadata_path = self._cache_metadata_path(destination)
                if metadata_path.exists():
                    metadata_path.touch()
            except OSError:
                pass
            self._prune_caches(protected_previews={destination})
            return destination
        except Exception:
            self.release_preview_file(destination)
            raise

    def _pull_to(
        self,
        item: MediaItem,
        destination: Path,
        *,
        maximum_size: int | None = None,
    ) -> Path:
        record = self._record(item)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            existing_size = destination.stat().st_size
            cache_destination = self._is_cache_path(destination)
            valid = (
                self._cache_entry_valid(destination, item, media_file=True)
                if cache_destination
                else item.size <= 0 or existing_size == item.size
            )
            if valid:
                if maximum_size is not None and existing_size > maximum_size:
                    raise MediaSizeLimitError(
                        f"{item.filename} 体积过大，未生成缩略图。"
                    )
                return destination
            if cache_destination:
                self._remove_cache_entry(destination)
        partial = destination.with_name(f"{destination.name}.part")
        partial.unlink(missing_ok=True)
        temporary_remote: str | None = None
        try:
            remote_path = record.remote_path
            if record.transfer_mode == "mediatool":
                if not record.uri:
                    raise RuntimeError("鸿蒙媒体 URI 无效，请等待列表自动刷新。")
                suffix = PurePosixPath(item.filename).suffix.lower() or ".media"
                token = hashlib.sha256(record.uri.encode("utf-8")).hexdigest()[:20]
                temporary_remote = f"/data/local/tmp/phone-media-desktop-{token}{suffix}"
                export_result = self._run_hdc(
                    [
                        "shell",
                        f"rm -f {shlex.quote(temporary_remote)}; "
                        f"mediatool recv {shlex.quote(record.uri)} "
                        f"{shlex.quote(temporary_remote)}",
                    ],
                    identifier=record.identifier,
                    timeout=300,
                )
                if (
                    export_result.returncode != 0
                    or self._hdc_reported_failure(export_result)
                ):
                    raise RuntimeError(
                        export_result.stderr.strip()
                        or export_result.stdout.strip()
                        or f"无法从鸿蒙媒体库导出 {item.filename}"
                    )
                stat_result = self._run_hdc(
                    ["shell", f"stat -c '%s' {shlex.quote(temporary_remote)}"],
                    identifier=record.identifier,
                    timeout=12,
                )
                try:
                    remote_size = max(0, int(stat_result.stdout.strip()))
                except ValueError:
                    remote_size = 0
                if remote_size <= 0:
                    raise RuntimeError(f"无法从鸿蒙媒体库导出 {item.filename}")
                if maximum_size is not None and remote_size > maximum_size:
                    raise MediaSizeLimitError(
                        f"{item.filename} 体积过大，未生成缩略图。"
                    )
                remote_path = temporary_remote
            result = self._run_hdc(
                ["file", "recv", "-a", remote_path, str(partial)],
                identifier=record.identifier,
                timeout=600,
            )
            if (
                result.returncode != 0
                or self._hdc_reported_failure(result)
                or not partial.exists()
            ):
                raise RuntimeError(
                    result.stderr.strip()
                    or result.stdout.strip()
                    or f"无法读取 {item.filename}"
                )
            actual_size = partial.stat().st_size
            if maximum_size is not None and actual_size > maximum_size:
                raise MediaSizeLimitError(
                    f"{item.filename} 体积过大，未生成缩略图。"
                )
            expected_size = record.source_size or item.size
            if expected_size > 0 and actual_size != expected_size:
                raise RuntimeError("鸿蒙媒体下载不完整，请保持设备连接后重试。")
            metadata_key = record.uri or record.remote_path
            source_modified_at = record.source_modified_at or self._infer_media_timestamp(
                record.remote_path,
                item.created_at.timestamp(),
            )
            if record.transfer_mode == "mediatool":
                self.known_metadata[metadata_key] = (
                    actual_size,
                    source_modified_at,
                )
            partial.replace(destination)
            self._write_cache_metadata(
                destination,
                item,
                source_size=actual_size,
                source_modified_at=source_modified_at,
            )
            return destination
        finally:
            partial.unlink(missing_ok=True)
            if temporary_remote:
                try:
                    self._run_hdc(
                        ["shell", f"rm -f {shlex.quote(temporary_remote)}"],
                        identifier=record.identifier,
                        timeout=12,
                    )
                except Exception:
                    pass

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        loaded: set[str] = set()
        remaining_bytes = 96 * 1024 * 1024
        self.thumbnail_directory.mkdir(parents=True, exist_ok=True)
        with self.hdc_lock:
            for item in items[:12]:
                thumbnail_path = self._thumbnail_cache_path(item)
                if self._cache_entry_valid(thumbnail_path, item):
                    loaded.add(item.id)
                    continue
                if thumbnail_path.exists():
                    self._remove_cache_entry(thumbnail_path)
                if item.id in self.thumbnail_attempted_ids:
                    continue
                maximum_size = (
                    self.VIDEO_THUMBNAIL_LIMIT
                    if item.kind == "video"
                    else self.IMAGE_THUMBNAIL_LIMIT
                )
                if item.size > maximum_size:
                    self.thumbnail_attempted_ids.add(item.id)
                    continue
                if item.size > 0 and item.size > remaining_bytes:
                    continue
                self.thumbnail_attempted_ids.add(item.id)
                keep_source = item.kind == "video"
                if keep_source:
                    source_path = self._preview_cache_path(item)
                else:
                    suffix = PurePosixPath(item.filename).suffix.lower() or ".image"
                    source_path = self.thumbnail_directory / (
                        f"{thumbnail_path.stem}.source{suffix}"
                    )
                permanent_failure = False
                try:
                    source_path = self._pull_to(
                        item,
                        source_path,
                        maximum_size=min(maximum_size, remaining_bytes),
                    )
                    source_size = source_path.stat().st_size
                    AfcMediaProvider._create_thumbnail(
                        source_path,
                        thumbnail_path,
                        is_video=item.kind == "video",
                    )
                    if thumbnail_path.exists():
                        self._write_cache_metadata(
                            thumbnail_path,
                            item,
                            source_size=source_size,
                        )
                    remaining_bytes = max(0, remaining_bytes - source_size)
                except MediaSizeLimitError:
                    permanent_failure = True
                    self._remove_cache_entry(thumbnail_path)
                except Exception:
                    self._remove_cache_entry(thumbnail_path)
                    self.thumbnail_attempted_ids.discard(item.id)
                finally:
                    if not keep_source:
                        self._remove_cache_entry(source_path)
                if self._cache_entry_valid(thumbnail_path, item):
                    loaded.add(item.id)
                elif not permanent_failure:
                    self.thumbnail_attempted_ids.discard(item.id)
        self._prune_caches(
            protected_thumbnails={
                self._thumbnail_cache_path(item)
                for item in items
                if item.id in loaded
            },
            protected_previews={
                self._preview_cache_path(item)
                for item in items
                if item.id in loaded and item.kind == "video"
            },
        )
        return loaded

    def close(self) -> None:
        self._stop_harmony_install()
        self._prune_caches()

    def reset_device_state(self) -> None:
        self.records.clear()
        self.known_metadata.clear()
        self.thumbnail_attempted_ids.clear()
        self.media_root = None
        self._album_revisions.clear()
        self._direct_rows.clear()
        self._initial_root_probe_done = False
        self.api_version = None
        self.device_info_loaded = False
        self.last_device_scan_at = 0.0
        self.cached_devices.clear()
        self.device_identity = self.target_identifier
        self.name = "HarmonyOS 设备"
        self.detail = (
            "HDC USB 调试已连接"
            if self.target_identifier
            else "请连接设备并开启 USB 调试"
        )


# Windows 非管理员读不到 WPD 媒体时，系统/助手会给出下面这些形态的错误；
# 命中任意一个才自动改走 AFC，避免把网络抖动、设备拔出之类误判成权限问题。
_WPD_ACCESS_DENIED_MARKERS = (
    "access_denied",
    "accessdenied",
    "access is denied",
    "e_accessdenied",
    "0x80070005",
    "拒绝访问",
)


def _is_wpd_access_denied(error: object) -> bool:
    """判断异常是否属于 WPD 权限拒绝（含助手结构化错误与系统错误文本）。"""
    if isinstance(error, WpdAccessDeniedError):
        return True
    if str(getattr(error, "code", "") or "").lower() in {
        "access_denied",
        "e_accessdenied",
    }:
        return True
    # wpd_backend.EXIT_ACCESS_DENIED = 4（与 native/windows/WpdHelper.cs 约定一致）
    if getattr(error, "exit_code", None) == 4:
        return True
    text = str(error).lower()
    return any(marker in text for marker in _WPD_ACCESS_DENIED_MARKERS)


class AutoMediaProvider(MediaProvider):
    # 在线设备优先：当前选中的设备仍然出现在发现结果里、但状态已经不可用
    # （鸿蒙 HDC Offline、ADB unauthorized 等）时，连续这么多轮发现都不可用
    # 且另有在线设备，就自动切到在线设备。桌面端每 2 秒发现一次，约 4 秒生效；
    # 单轮抖动（拔插瞬间、HDC 刚重连）不会触发切换。
    ACTIVE_UNAVAILABLE_SWITCH_ROUNDS = 2

    def __init__(self) -> None:
        self.providers: dict[str, MediaProvider] = {}
        self.android_scanner = AndroidMediaProvider()
        self.harmony_scanner = HarmonyMediaProvider()
        # 仅在 Windows 上作为 AFC 的后备通道使用；在 macOS 上构造它没有代价
        # （WpdHelper 不发子进程，直到真的被调用）。
        self.wpd_scanner = WpdHelper()
        self.active: MediaProvider | None = None
        self._active_key: str | None = None
        self._connected_devices: list[ConnectedDevice] = []
        self._active_unavailable_rounds = 0
        # Windows 上 iPhone 的优先通道：auto 保持历史行为（AFC 优先、WPD 后备），
        # wpd / afc 由桌面端设置页切换；Tk 不调用设置接口，因此仍是 auto。
        self._iphone_channel = "auto"
        # 上一轮 WPD 枚举里是否有 Apple 设备。WPD 也会列出 U 盘/移动硬盘，
        # 只有它认出 iPhone 时才值得让 WPD 优先，否则应回退到 AFC。
        self._wpd_apple_present = False
        self.discovery_lock = threading.RLock()

    @property
    def name(self) -> str:
        if self.active:
            return self.active.name
        return "等待连接手机"

    @property
    def detail(self) -> str:
        if self.active:
            return self.active.detail
        return "支持 iPhone、Android 与 HarmonyOS USB 连接"

    def _provider_for_item(self, item: MediaItem) -> MediaProvider:
        parts = item.id.split(":", 2)
        if len(parts) >= 2 and parts[0] in {"iphone", "android", "harmony", "wpd"}:
            provider = self.providers.get(f"{parts[0]}:{parts[1]}")
            if provider is not None:
                return provider
        if self.active is not None:
            return self.active
        raise RuntimeError("媒体所属设备已经断开。")

    def set_iphone_channel(self, channel: str) -> None:
        """设置 Windows 上 iPhone 的连接通道优先级。

        auto 保持历史行为（AFC 优先、看不到设备时再试 WPD）；wpd 先读 WPD、
        失败再回 AFC；afc 先读 AFC、失败再回 WPD。非 Windows 上只记录不生效。
        """
        if channel not in {"auto", "wpd", "afc"}:
            raise ValueError("iPhone 连接通道参数不正确。")
        with self.discovery_lock:
            self._iphone_channel = channel

    def iphone_channel(self) -> str:
        """当前 iPhone 通道优先级（auto / wpd / afc）。"""
        with self.discovery_lock:
            return self._iphone_channel

    def fallback_from_wpd_access_denied(self, error: object) -> bool:
        """WPD 读媒体/缩略图被系统拒绝时，自动把通道切到 AFC。

        只在 Windows、用户选择 wpd、且当前设备确实由 WPD 承载时生效。切换后
        重新发现一次设备：AFC 能接上就返回 True（调用方重试一次读媒体）；
        接不上则恢复用户原来的 wpd 选择并返回 False，不能把设备列表卡死在
        AFC 上。Tk 默认通道是 auto，不受这里影响。
        """
        if platform.system() != "Windows":
            return False
        if not _is_wpd_access_denied(error):
            return False
        with self.discovery_lock:
            if self._iphone_channel != "wpd":
                return False
            if not isinstance(self.active, WpdMediaProvider):
                return False
            self._iphone_channel = "afc"
        try:
            self._discover_devices()
        except Exception:  # noqa: BLE001 - 回退失败按原错误上报
            with self.discovery_lock:
                self._iphone_channel = "wpd"
            return False
        with self.discovery_lock:
            if isinstance(self.active, AfcMediaProvider):
                return True
            # AFC 枚举不到设备（或只看到别的设备）：恢复原选择，由上层报原错误。
            self._iphone_channel = "wpd"
            return False

    def _discover_afc_devices(self) -> list[ConnectedDevice]:
        try:
            iphone_ids = connected_device_ids()
        except Exception:
            iphone_ids = []
        descriptors: list[ConnectedDevice] = []
        for device_id in iphone_ids:
            key = f"iphone:{device_id}"
            provider = self.providers.get(key)
            if not isinstance(provider, AfcMediaProvider):
                device_name = read_device_name(device_id)
                provider = AfcMediaProvider(device_id, device_name)
                self.providers[key] = provider
            descriptors.append(
                ConnectedDevice(
                    key=key,
                    kind="iphone",
                    identifier=device_id,
                    name=provider.name,
                    detail="iPhone · USB 已信任",
                )
            )
        return descriptors

    def _discover_iphone_descriptors(self) -> list[ConnectedDevice]:
        """按当前通道优先级发现 iPhone（只有 Windows 才有第二条通道）。"""
        windows = platform.system() == "Windows"
        if windows and self._iphone_channel == "wpd":
            wpd = self._discover_wpd_devices()
            if wpd and self._wpd_apple_present:
                return wpd
            # WPD 只看到 U 盘/移动硬盘时，不能让它们把 AFC 上的 iPhone 挤掉。
            afc = self._discover_afc_devices()
            if afc:
                return afc
            return wpd
        afc = self._discover_afc_devices()
        if windows and not afc:
            # 历史行为：AFC 一个设备都看不到时才用 WPD 后备。
            return self._discover_wpd_devices()
        return afc

    def _discover_devices(self) -> list[ConnectedDevice]:
        with self.discovery_lock:
            descriptors: list[ConnectedDevice] = []
            # 出现在发现结果里但当前不可用的设备 key（鸿蒙 HDC Offline、
            # Android unauthorized/offline 等）。iPhone 不在此列：它只要被
            # libimobiledevice 列出来就算在线，读写失败由 AFC 会话自己判定。
            unavailable_keys: set[str] = set()
            # iPhone 的通道优先级由桌面端设置（auto/wpd/afc）。macOS/Linux 上
            # 只有 AFC 一条路径，发现结果与历史行为完全一致。
            descriptors.extend(self._discover_iphone_descriptors())

            # Clear the cached Android descriptor before each discovery pass.
            # Providers found below receive the fresh descriptor; a missing
            # device therefore cannot keep stale screenshot/APK capabilities.
            for provider in self.providers.values():
                if isinstance(provider, AndroidMediaProvider):
                    provider.connection_state = "unknown"
                    provider.last_device = None
            try:
                android_devices = self.android_scanner._devices()
            except Exception:
                android_devices = []
            for device in android_devices:
                key = f"android:{device.serial}"
                provider = self.providers.get(key)
                if not isinstance(provider, AndroidMediaProvider):
                    provider = AndroidMediaProvider(device.serial, device.model)
                    self.providers[key] = provider
                provider.connection_state = device.state
                provider.last_device = device
                if device.state != "device":
                    unavailable_keys.add(key)
                if device.state == "device":
                    detail = "Android · USB 调试已连接"
                elif device.state == "unauthorized":
                    detail = "Android · 等待 USB 调试授权"
                else:
                    detail = f"Android · ADB {device.state}"
                descriptors.append(
                    ConnectedDevice(
                        key=key,
                        kind="android",
                        identifier=device.serial,
                        name=provider.name or device.model or "Android 手机",
                        detail=detail,
                    )
                )

            try:
                harmony_devices = self.harmony_scanner._devices()
            except Exception:
                harmony_devices = []
            seen_harmony_keys: set[str] = set()
            for device in harmony_devices:
                key = f"harmony:{device.identifier}"
                seen_harmony_keys.add(key)
                provider = self.providers.get(key)
                if not isinstance(provider, HarmonyMediaProvider):
                    provider = HarmonyMediaProvider(device.identifier, device.name)
                    self.providers[key] = provider
                provider.connection_state = device.state
                provider.last_device = device
                if device.state not in HarmonyMediaProvider.READY_STATES:
                    unavailable_keys.add(key)
                if device.state in HarmonyMediaProvider.READY_STATES:
                    detail = "HarmonyOS · HDC USB 调试已连接"
                elif device.state == "unauthorized":
                    detail = "HarmonyOS · 等待 USB 调试授权"
                else:
                    detail = f"HarmonyOS · HDC {device.state}"
                descriptors.append(
                    ConnectedDevice(
                        key=key,
                        kind="harmony",
                        identifier=device.identifier,
                        name=provider.name or device.name or "HarmonyOS 设备",
                        detail=detail,
                    )
                )
            for key, provider in self.providers.items():
                if isinstance(provider, HarmonyMediaProvider) and key not in seen_harmony_keys:
                    provider.connection_state = "unknown"
                    provider.last_device = None

            connected_keys = {device.key for device in descriptors}
            # Keep the selected iPhone visible for one refresh cycle when
            # idevice_id briefly returns no rows. Its next AFC list operation
            # validates the persistent session and closes it on real failure.
            active_provider = self.providers.get(self._active_key or "")
            if (
                self._active_key
                and self._active_key not in connected_keys
                and isinstance(active_provider, AfcMediaProvider)
                and active_provider.device_connected()
            ):
                descriptor = next(
                    (
                        previous
                        for previous in self._connected_devices
                        if previous.key == self._active_key
                    ),
                    ConnectedDevice(
                        key=self._active_key,
                        kind="iphone",
                        identifier=active_provider.target_device_id or "",
                        name=active_provider.name,
                        detail="iPhone · USB 已信任",
                    ),
                )
                descriptors.append(descriptor)
                connected_keys.add(self._active_key)

            # 当前设备已确认断开（iPhone 的 AFC 会话在刷新失败后也会在上面的
            # 分支里失效）：清掉 active 指针，让它所在 Provider 被下面的清理逻辑
            # 释放，并改选第一台仍在连接的设备。
            #
            # 不能只保留旧 active 指针：AutoMediaProvider.device_connected() 以
            # active key 是否出现在本轮发现里为准，保留旧指针会让它永远返回
            # False。Tk 界面还有 15 秒重试窗口兜底，TypeScript 桌面端没有这层
            # 兜底，会一直停留在已拔掉的设备上持续刷新失败——用户从 iPhone
            # 换成 Android 时表现为“检测不到新手机”。
            if self._active_key and self._active_key not in connected_keys:
                self._active_key = None
                self.active = None

            # 在线设备优先：鸿蒙设备拔线/休眠后 HDC 仍会把它列成 Offline，
            # 旧逻辑因为它“还在列表里”就一直把它当当前设备，界面只能对着
            # 掉线的手机反复报「HDC offline」，而旁边插着的 iPhone 明明在线
            # （2026-10-26 用户截图现场：iPhone 在线、鸿蒙 Offline、界面卡在
            # 鸿蒙错误）。这里只在连续多轮确认不可用、且另有在线设备时切走。
            active_unavailable = bool(
                self._active_key
                and self._active_key in connected_keys
                and self._active_key in unavailable_keys
            )
            self._active_unavailable_rounds = (
                self._active_unavailable_rounds + 1 if active_unavailable else 0
            )
            if (
                self._active_unavailable_rounds
                >= self.ACTIVE_UNAVAILABLE_SWITCH_ROUNDS
            ):
                replacement = next(
                    (
                        device.key
                        for device in descriptors
                        if device.key in connected_keys
                        and device.key not in unavailable_keys
                    ),
                    None,
                )
                if replacement is not None and replacement != self._active_key:
                    self._active_key = replacement
                    self.active = self.providers.get(replacement)
                    self._active_unavailable_rounds = 0

            for stale_key in set(self.providers) - connected_keys:
                stale_provider = self.providers.pop(stale_key)
                stale_provider.close()

            self._connected_devices = descriptors
            if self._active_key is None and descriptors:
                # HDC 可能优先列出旧的 Offline 记录。还没有用户选择时直接使用在线设备。
                self._active_key = next(
                    (device.key for device in descriptors if device.key not in unavailable_keys),
                    descriptors[0].key,
                )
                self.active = self.providers[self._active_key]
            elif self._active_key in connected_keys:
                self.active = self.providers.get(self._active_key)
            # 只对当前选中且在线的 Android 设备保留 helper；切走、离线或未选中的
            # 设备不应继续在手机侧常驻进程/轮询。
            for key, provider in self.providers.items():
                if isinstance(provider, AndroidMediaProvider) and (
                    key != self._active_key or key in unavailable_keys
                ):
                    provider.stop_media_helper()
            if (
                isinstance(self.active, AndroidMediaProvider)
                and self._active_key not in unavailable_keys
            ):
                self.active.warm_media_helper()
            return list(descriptors)

    def _discover_wpd_devices(self) -> list[ConnectedDevice]:
        """通过 Windows WPD 枚举 iPhone（可作为默认通道或 AFC 的后备）。

        只枚举，不读媒体：设备枚举在任何身份下都能成功，读取媒体才需要
        SYSTEM。所以这里能发现设备却仍然在刷新照片时报权限错误，是本机的
        真实状况，不是这条通道坏了。

        WPD 不区分 iPhone、Android/鸿蒙 MTP 与 U 盘/移动硬盘，会把它们一起列出来。
        本通道只用于 Windows 下的 iPhone：只保留 Apple/iPhone/iPad（含 USB
        VID_05AC）设备，过滤掉 Android MTP 与外部存储，避免同一台 Android 手机
        同时以 WPD 和 ADB 出现并抢占默认选中；provider 的 device_index 仍使用
        助手的原始枚举序号，不能因过滤而错位。
        """
        try:
            devices = list(self.wpd_scanner.devices())
        except WpdError:
            self._wpd_apple_present = False
            return []

        def is_apple_wpd(device: object) -> bool:
            pnp_id = (getattr(device, "pnp_id", "") or "").lower()
            if "vid_05ac" in pnp_id:
                return True
            label = " ".join(
                (
                    getattr(device, "name", "") or "",
                    getattr(device, "description", "") or "",
                    getattr(device, "manufacturer", "") or "",
                )
            ).lower()
            return "apple" in label or "iphone" in label or "ipad" in label

        apple_devices = [
            (index, device)
            for index, device in enumerate(devices)
            if is_apple_wpd(device)
        ]
        self._wpd_apple_present = bool(apple_devices)
        descriptors: list[ConnectedDevice] = []
        for index, device in apple_devices:
            key = f"wpd:{device.pnp_id}"
            provider = self.providers.get(key)
            if not isinstance(provider, WpdMediaProvider) or provider.device_index != index:
                provider = WpdMediaProvider(
                    device.pnp_id, index, device.name or None
                )
                self.providers[key] = provider
            descriptors.append(
                ConnectedDevice(
                    key=key,
                    kind="wpd",
                    identifier=device.pnp_id,
                    name=provider.name,
                    detail=provider.detail,
                )
            )
        return descriptors

    def connected_devices(self) -> list[ConnectedDevice]:
        with self.discovery_lock:
            return list(self._connected_devices)

    def active_device_key(self) -> str | None:
        return self._active_key

    def active_device_identifier(self) -> str | None:
        with self.discovery_lock:
            active_key = self._active_key
            descriptor = next(
                (
                    device
                    for device in self._connected_devices
                    if device.key == active_key
                ),
                None,
            )
        return descriptor.identifier if descriptor is not None else None

    def select_device(self, device_key: str) -> bool:
        with self.discovery_lock:
            if device_key not in {device.key for device in self._connected_devices}:
                return False
            provider = self.providers.get(device_key)
            if provider is None:
                return False
            previous = self.active
            self._active_key = device_key
            self.active = provider
            # 用户手动选中的设备从头计数：刚点掉线设备时不立刻被切走。
            self._active_unavailable_rounds = 0
            if isinstance(previous, AndroidMediaProvider) and previous is not provider:
                previous.stop_media_helper()
            if isinstance(provider, AndroidMediaProvider):
                provider.warm_media_helper()
            return True

    def device_connected(self) -> bool:
        devices = self._discover_devices()
        return bool(
            self._active_key
            and any(device.key == self._active_key for device in devices)
        )

    def adb_diagnostics(self) -> dict[str, object] | None:
        """透传 Android 扫描器的 ADB 版本/冲突诊断；其他 Provider 没有。"""
        getter = getattr(self.android_scanner, "adb_diagnostics", None)
        if not callable(getter):
            return None
        try:
            diagnostics = getter()
        except Exception:  # noqa: BLE001 - 诊断失败不影响设备发现
            return None
        return diagnostics if isinstance(diagnostics, dict) else None

    def list_media(self) -> list[MediaItem]:
        provider = self.active
        if provider is None:
            raise RuntimeError(
                "未检测到通过 USB 连接的 iPhone、Android 或鸿蒙设备。"
            )
        return provider.list_media()

    def list_media_fast(self) -> tuple[list[MediaItem], bool] | None:
        provider = self.active
        if isinstance(provider, WpdMediaProvider):
            return provider.list_media_fast()
        return None

    def load_cached_media(self) -> list[MediaItem]:
        """Last successful listing of the active channel, for a fast first paint.

        Only the WPD (Windows iPhone) provider keeps a listing on disk today;
        every other channel returns an empty list. The sidecar uses this to
        avoid blocking the first media.list on a 30-200 s cold WPD enumeration.
        """
        provider = self.active
        loader = getattr(provider, "load_cached_media", None)
        if not callable(loader):
            return []
        try:
            return list(loader())
        except Exception as exc:  # noqa: BLE001 - 缓存只是首屏优化
            # 缓存文件损坏/读取被拒时退回一次完整枚举；只记异常类型，不写路径、
            # 设备 ID 或媒体名。
            _diagnose("wpd listing cache read failed type=" + type(exc).__name__)
            return []

    def media_refresh_interval_seconds(self) -> float:
        if self.active is None:
            return super().media_refresh_interval_seconds()
        return self.active.media_refresh_interval_seconds()

    def media_revision(self) -> str | None:
        provider = self.active
        if provider is None:
            return None
        return provider.media_revision()

    def ios_screenshots(
        self, images: list[MediaItem], ensure_current: Callable[[], None]
    ) -> tuple[set[str], int, int]:
        ensure_current()
        provider = self.active
        if (
            not isinstance(provider, (AfcMediaProvider, WpdMediaProvider))
            or any(not item.id.startswith(f"{self._active_key}:") for item in images)
        ):
            raise RuntimeError("请先选择已连接的 iPhone。")
        if isinstance(provider, WpdMediaProvider):
            return provider.ios_screenshots(images, ensure_current)
        matched = set()
        for item in images:
            ensure_current()
            if provider.is_ios_screenshot(item):
                matched.add(item.id)
        return matched, 0, 0

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        return self._provider_for_item(item).thumbnail(item, size)

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
        if not items:
            return set()
        return self._provider_for_item(items[0]).ensure_thumbnails(items)

    def preview_file(self, item: MediaItem) -> Path:
        return self._provider_for_item(item).preview_file(item)

    def retain_preview_file(self, path: Path) -> None:
        for provider in self.providers.values():
            provider.retain_preview_file(path)

    def release_preview_file(self, path: Path) -> None:
        for provider in self.providers.values():
            provider.release_preview_file(path)

    def supports_screen_capture(self) -> bool:
        return (
            isinstance(self.active, AndroidMediaProvider)
            and self.active.supports_screen_capture()
        )

    def reset_device_state(self) -> None:
        if self.active is not None:
            self.active.reset_device_state()
        self.active = None
        self._active_key = None

    def capture_screen(self) -> Image.Image:
        if not isinstance(self.active, AndroidMediaProvider):
            raise RuntimeError("请先连接 Android 手机。")
        return self.active.capture_screen()

    def supports_apk_install(self) -> bool:
        return (
            isinstance(self.active, AndroidMediaProvider)
            and self.active.supports_apk_install()
        )

    def install_apk(
        self,
        apk_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        with self.discovery_lock:
            target_key = device_key or self._active_key
            provider = self.providers.get(target_key or "")
        if not isinstance(provider, AndroidMediaProvider):
            raise RuntimeError("拖入 APK 时选择的 Android 设备已经断开。")
        provider.install_apk(
            apk_path,
            device_key=device_key,
            cancel_event=cancel_event,
        )

    def supports_harmony_package_install(self) -> bool:
        return (
            isinstance(self.active, HarmonyMediaProvider)
            and self.active.supports_harmony_package_install()
        )

    def install_harmony_package(
        self,
        package_path: Path,
        *,
        device_key: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        with self.discovery_lock:
            target_key = device_key or self._active_key
            provider = self.providers.get(target_key or "")
        if not isinstance(provider, HarmonyMediaProvider):
            raise RuntimeError("安装时选择的 HarmonyOS 设备已经断开。")
        provider.install_harmony_package(
            package_path,
            device_key=device_key,
            cancel_event=cancel_event,
        )

    def close(self) -> None:
        for provider in self.providers.values():
            provider.close()
        self.providers.clear()
        self.android_scanner.close()
        self.harmony_scanner.close()


class UnsupportedProvider(MediaProvider):
    """兜底适配器：这条通道上没有任何可用设备时使用。

    Windows 侧的 WPD 通道已经接入（见 WpdMediaProvider），所以这个类现在只
    在"确实没发现设备"或"设备不支持"时出现，原因会写在 detail 里。
    """

    name = "未找到可用适配器"
    detail = "当前平台未发现可用真机"

    def list_media(self) -> list[MediaItem]:
        if platform.system() == "Windows":
            available, reason = system_channel_status()
            detail = "" if available else f"（SYSTEM 助手不可用：{reason}）"
            raise RuntimeError(
                "未发现可用真机。Windows 上走 WPD 通道读取媒体需要 SYSTEM 助手，"
                "它在首次使用时自动注册，需要管理员权限。" + detail
            )
        raise RuntimeError("未发现可用真机；当前平台的真机适配器仅支持 macOS。")

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        return make_fallback_thumbnail(item, size)



def make_fallback_thumbnail(item: MediaItem, size: tuple[int, int]) -> Image.Image:
    width, height = size
    image = Image.new("RGB", size, "#E8EDF5")
    draw = ImageDraw.Draw(image)
    if item.kind == "video":
        radius = min(width, height) * 0.20
        cx, cy = width / 2, height / 2
        draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=VIDEO)
        draw.polygon(
            [(cx - radius * 0.25, cy - radius * 0.48), (cx - radius * 0.25, cy + radius * 0.48), (cx + radius * 0.55, cy)],
            fill="white",
        )
    else:
        draw.rectangle((width * 0.27, height * 0.25, width * 0.73, height * 0.75), outline="#8FA0B8", width=4)
        draw.ellipse((width * 0.36, height * 0.34, width * 0.46, height * 0.47), fill="#8FA0B8")
        draw.polygon(
            [(width * 0.31, height * 0.68), (width * 0.48, height * 0.50), (width * 0.57, height * 0.60), (width * 0.68, height * 0.47), (width * 0.70, height * 0.70)],
            fill="#8FA0B8",
        )
    return image


class MediaCard(tk.Frame):
    def __init__(self, master: tk.Misc, app: "IPhoneMediaApp", item: MediaItem) -> None:
        super().__init__(
            master,
            bg=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
            bd=0,
        )
        self.app = app
        self.item = item
        self.current_width = 0
        self.click_job: str | None = None
        self.photo: ImageTk.PhotoImage | None = None
        self.grid_propagate(False)

        self.thumbnail_label = tk.Label(self, bg="#E8EDF5")
        self.thumbnail_label.bind("<Button-1>", self._on_thumbnail_click)
        self.thumbnail_label.bind("<Double-Button-1>", self._on_thumbnail_double_click)

        self.badge: tk.Label | None = None
        if item.kind == "video":
            duration = human_duration(item.duration) or "视频"
            self.badge = tk.Label(
                self,
                text=f"▶ {duration}",
                bg="#17131F",
                fg="white",
                font=ui_font(8, "bold"),
                padx=5,
                pady=2,
            )

        self.filename_label = tk.Label(
            self,
            text=item.filename,
            bg=PANEL,
            fg=TEXT,
            font=ui_font(9, "bold"),
            anchor="w",
        )
        self.meta_label = tk.Label(
            self,
            text=f"{relative_date(item.created_at)} · {human_size(item.size)}",
            bg=PANEL,
            fg=MUTED,
            font=ui_font(8),
            anchor="w",
        )

    def resize_card(self, width: int) -> None:
        if width == self.current_width:
            return
        self.current_width = width
        thumbnail_width = max(104, width - 12)
        thumbnail_height = round(thumbnail_width * 4 / 3)
        card_height = thumbnail_height + 52

        self.configure(width=width, height=card_height)
        # PhotoImage allocation is deferred until this card enters the
        # current/next viewport. A resize invalidates only an existing render.
        self.clear_thumbnail()
        self.thumbnail_label.place(x=6, y=6, width=thumbnail_width, height=thumbnail_height)
        if self.badge:
            self.badge.place(x=width - 8, y=thumbnail_height, anchor="se")

        text_y = thumbnail_height + 10
        self.filename_label.place(x=8, y=text_y, width=width - 16, height=18)
        self.meta_label.place(x=8, y=text_y + 19, width=width - 16, height=16)

    def refresh_thumbnail(self) -> None:
        if self.current_width <= 0:
            return
        thumbnail_width = max(104, self.current_width - 12)
        thumbnail_height = round(thumbnail_width * 4 / 3)
        image = self.app.provider.thumbnail(self.item, (thumbnail_width, thumbnail_height))
        photo = ImageTk.PhotoImage(image)
        self.thumbnail_label.configure(image=photo)
        self.photo = photo

    def clear_thumbnail(self) -> None:
        if self.photo is None:
            return
        try:
            self.thumbnail_label.configure(image="")
        except tk.TclError:
            pass
        self.photo = None

    def update_item(self, item: MediaItem) -> None:
        previous = self.item
        self.item = item
        self.filename_label.configure(text=item.filename)
        self.meta_label.configure(
            text=f"{relative_date(item.created_at)} · {human_size(item.size)}"
        )
        if self.badge is not None:
            self.badge.configure(text=f"▶ {human_duration(item.duration) or '视频'}")
        thumbnail_changed = (
            previous.size != item.size
            or previous.created_at != item.created_at
            or previous.modified_at != item.modified_at
            or previous.thumbnail_path != item.thumbnail_path
        )
        if thumbnail_changed and self.photo is not None:
            self.refresh_thumbnail()

    def destroy(self) -> None:
        if self.click_job:
            try:
                self.after_cancel(self.click_job)
            except (tk.TclError, RuntimeError):
                pass
            self.click_job = None
        self.clear_thumbnail()
        super().destroy()

    def _on_thumbnail_click(self, _event) -> None:
        self.app.focus_media_grid()
        if self.click_job:
            self.after_cancel(self.click_job)
        self.click_job = self.after(220, self._finish_thumbnail_click)

    def _finish_thumbnail_click(self) -> None:
        self.click_job = None
        self.app.toggle_item(self.item.id)

    def _on_thumbnail_double_click(self, _event) -> str:
        self.app.focus_media_grid()
        if self.click_job:
            self.after_cancel(self.click_job)
            self.click_job = None
        self.app.set_selected(self.item.id, True)
        self.app.preview_item(self.item)
        return "break"

    def set_checked(self, checked: bool) -> None:
        color = PRIMARY if checked else BORDER
        self.configure(highlightbackground=color, highlightthickness=2 if checked else 1)


class ImagePreviewWindow:
    MAX_CLIPBOARD_VIDEO_SIZE = 150 * 1024 * 1024
    MAX_RENDER_PIXELS = 16_000_000
    MEMORY_TASK_SEMAPHORE = threading.Semaphore(1)
    CLIPBOARD_LOCK = threading.Lock()

    def __init__(
        self,
        root: tk.Tk,
        provider: MediaProvider,
        items: list[MediaItem],
        start_index: int,
        items_provider: Callable[[], list[MediaItem]] | None = None,
        post_to_ui: Callable[[Callable[[], None]], bool] | None = None,
    ) -> None:
        self.root = root
        self.provider = provider
        self.items = items
        self.items_provider = items_provider
        self.post_to_ui = post_to_ui or self._post_to_ui_fallback
        self.index = start_index
        self.generation = 0
        self.closed = False
        self.load_worker_running = False
        self.pending_load: tuple[int, MediaItem] | None = None
        self.copying = False
        self.source_image: Image.Image | None = None
        self.media_kind = "image"
        self.rendered_photo: ImageTk.PhotoImage | None = None
        self.render_cache_key: tuple[int, int, int] | None = None
        self.image_id: int | None = None
        self.zoom = 1.0
        self.fit_scale = 1.0
        self.current_scale = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.rendered_width = 0
        self.rendered_height = 0
        self.drag_start: tuple[int, int, float, float] | None = None
        self.resize_job: str | None = None
        self.toast_job: str | None = None
        self.video_capture = None
        self.video_capture_lock = threading.Lock()
        self.video_job: str | None = None
        self.video_decode_stop = threading.Event()
        self.video_decode_wakeup = threading.Event()
        self.video_decode_thread: threading.Thread | None = None
        self.video_pending_lock = threading.Lock()
        self.video_pending_frame: tuple[int, Image.Image | None, float, bool] | None = None
        self.video_render_scheduled = False
        self.video_fps = 30.0
        self.video_duration = 0.0
        self.video_elapsed = 0.0
        self.video_path: Path | None = None
        self.preview_path: Path | None = None
        self.video_playing = False
        self.video_muted = False
        self.playback_rates = (1.0, 1.25, 1.5, 2.0, 0.5, 0.75)
        self.playback_rate = 1.0
        self.video_seeking = False
        self.video_was_playing_before_seek = False
        self.control_progress_left = 52.0
        self.control_progress_right = 120.0
        self.video_clock_started_at: float | None = None
        self.video_clock_media_start = 0.0
        self.audio_process: subprocess.Popen | None = None
        self.audio_paused = False
        self.nav_left_photo: ImageTk.PhotoImage | None = None
        self.nav_right_photo: ImageTk.PhotoImage | None = None
        self.nav_left_id: int | None = None
        self.nav_right_id: int | None = None
        self.fit_window_pending = True

        self.window = tk.Toplevel(root)
        self.window.title("媒体预览")
        self.window.geometry("720x540")
        self.window.configure(bg="#090B0F")
        self.window.protocol("WM_DELETE_WINDOW", self.close)

        self.canvas = tk.Canvas(self.window, bg="#090B0F", highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._on_resize)
        self.canvas.bind("<Double-Button-1>", self._toggle_zoom)
        self.canvas.bind("<ButtonPress-1>", self._start_drag)
        self.canvas.bind("<B1-Motion>", self._drag_image)
        self.canvas.bind("<MouseWheel>", self._wheel_zoom)
        self._build_video_controls()

        self.window.bind("<Escape>", lambda _event: self.close())
        self.window.bind("<Left>", lambda _event: self.previous_image())
        self.window.bind("<Right>", lambda _event: self.next_image())
        self.window.bind("<Command-c>", self.copy_image)
        self.window.bind("<Command-C>", self.copy_image)
        self.window.bind("<Control-c>", self.copy_image)
        self.window.bind("<Control-C>", self.copy_image)
        self.window.bind("<space>", self._toggle_video_playback)
        self.window.focus_force()
        self.load_image(start_index)

    def _post_to_ui_fallback(self, callback: Callable[[], None]) -> bool:
        try:
            self.root.after(0, callback)
            return True
        except (tk.TclError, RuntimeError):
            return False

    def _build_video_controls(self) -> None:
        self.video_controls = tk.Canvas(
            self.window,
            bg="#111827",
            bd=0,
            highlightthickness=0,
            height=44,
        )
        self.video_controls.bind("<Configure>", lambda _event: self._draw_video_controls())
        self.video_controls.bind("<ButtonPress-1>", self._video_control_press)
        self.video_controls.bind("<B1-Motion>", self._video_control_drag)
        self.video_controls.bind("<ButtonRelease-1>", self._video_control_release)

    def _draw_video_controls(self) -> None:
        controls = self.video_controls
        if not controls.winfo_exists():
            return
        controls.delete("all")
        width = max(240, controls.winfo_width())
        height = max(40, controls.winfo_height())
        center_y = height / 2

        controls.create_line(0, 0, width, 0, fill="#253044")

        # 播放/暂停图标完全由 Canvas 绘制，避免系统主题将按钮渲染成白色方块。
        if self.video_playing:
            controls.create_rectangle(20, center_y - 7, 24, center_y + 7, fill="#F8FAFC", outline="")
            controls.create_rectangle(29, center_y - 7, 33, center_y + 7, fill="#F8FAFC", outline="")
        else:
            controls.create_polygon(
                20,
                center_y - 8,
                20,
                center_y + 8,
                34,
                center_y,
                fill="#F8FAFC",
                outline="",
            )

        self.control_progress_left = 52.0
        self.control_progress_right = float(max(82, width - 188))
        track_y = center_y
        controls.create_line(
            self.control_progress_left,
            track_y,
            self.control_progress_right,
            track_y,
            fill="#475569",
            width=4,
        )
        ratio = 0.0
        if self.video_duration > 0:
            ratio = max(0.0, min(1.0, self.video_elapsed / self.video_duration))
        progress_x = self.control_progress_left + (
            self.control_progress_right - self.control_progress_left
        ) * ratio
        controls.create_line(
            self.control_progress_left,
            track_y,
            progress_x,
            track_y,
            fill="#F8FAFC",
            width=4,
        )
        controls.create_oval(
            progress_x - 5,
            track_y - 5,
            progress_x + 5,
            track_y + 5,
            fill="#FFFFFF",
            outline="",
        )

        time_text = (
            f"{self._format_video_time(self.video_elapsed)} / "
            f"{self._format_video_time(self.video_duration)}"
        )
        controls.create_text(
            self.control_progress_right + 10,
            center_y,
            text=time_text,
            fill="#CBD5E1",
            font=ui_font(8),
            anchor="w",
        )

        speed_left = width - 96
        speed_right = width - 51
        controls.create_rectangle(
            speed_left,
            center_y - 13,
            speed_right,
            center_y + 13,
            fill="#263244",
            outline="#3A475C",
            width=1,
        )
        controls.create_text(
            (speed_left + speed_right) / 2,
            center_y,
            text=f"{self.playback_rate:g}×",
            fill="#F8FAFC",
            font=ui_font(8, "bold"),
        )

        # 线条扬声器图标在不同系统上保持相同外观。
        speaker_x = width - 27
        controls.create_polygon(
            speaker_x - 10,
            center_y - 4,
            speaker_x - 5,
            center_y - 4,
            speaker_x + 1,
            center_y - 9,
            speaker_x + 1,
            center_y + 9,
            speaker_x - 5,
            center_y + 4,
            speaker_x - 10,
            center_y + 4,
            fill="#E2E8F0",
            outline="",
        )
        if self.video_muted:
            controls.create_line(
                speaker_x + 5,
                center_y - 6,
                speaker_x + 13,
                center_y + 6,
                fill="#F87171",
                width=2,
            )
            controls.create_line(
                speaker_x + 13,
                center_y - 6,
                speaker_x + 5,
                center_y + 6,
                fill="#F87171",
                width=2,
            )
        else:
            controls.create_arc(
                speaker_x - 3,
                center_y - 9,
                speaker_x + 11,
                center_y + 9,
                start=-55,
                extent=110,
                style="arc",
                outline="#E2E8F0",
                width=2,
            )

    def _video_control_press(self, event) -> str:
        if self.video_capture is None:
            return "break"
        width = max(240, self.video_controls.winfo_width())
        if event.x <= 46:
            return self._toggle_video_playback()
        if event.x >= width - 48:
            self._toggle_mute()
            return "break"
        if width - 104 <= event.x < width - 48:
            self._cycle_playback_rate()
            return "break"
        if self.control_progress_left - 8 <= event.x <= self.control_progress_right + 8:
            self.video_seeking = True
            self.video_was_playing_before_seek = self.video_playing
            if self.video_playing:
                self.video_playing = False
                self.video_clock_started_at = None
                if self.video_job:
                    self.window.after_cancel(self.video_job)
                    self.video_job = None
                self._pause_audio()
            self._set_seek_preview_from_x(event.x)
        return "break"

    def _video_control_drag(self, event) -> str:
        if self.video_seeking:
            self._set_seek_preview_from_x(event.x)
        return "break"

    def _video_control_release(self, event) -> str:
        if self.video_capture is None or not self.video_seeking:
            return "break"
        self._set_seek_preview_from_x(event.x)
        seconds = self.video_elapsed
        self.video_seeking = False
        self._seek_video(seconds, render_frame=True)
        if self.video_was_playing_before_seek:
            self.video_playing = True
            self._reset_video_clock(self.video_elapsed)
            self._start_audio(self.video_elapsed)
            self._next_video_frame()
        self.video_was_playing_before_seek = False
        self._update_video_controls()
        return "break"

    def _set_seek_preview_from_x(self, x: float) -> None:
        track_width = max(1.0, self.control_progress_right - self.control_progress_left)
        ratio = max(0.0, min(1.0, (x - self.control_progress_left) / track_width))
        self.video_elapsed = self.video_duration * ratio
        self._update_video_controls()

    def _reset_video_clock(self, seconds: float | None = None) -> None:
        media_time = self.video_elapsed if seconds is None else seconds
        if self.video_duration > 0:
            media_time = min(media_time, self.video_duration)
        self.video_clock_media_start = max(0.0, media_time)
        self.video_clock_started_at = time.monotonic()

    def _current_video_clock_time(self) -> float:
        if not self.video_playing or self.video_clock_started_at is None:
            return self.video_elapsed
        media_time = self.video_clock_media_start + (
            time.monotonic() - self.video_clock_started_at
        ) * self.playback_rate
        if self.video_duration > 0:
            media_time = min(media_time, self.video_duration)
        return max(0.0, media_time)

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.generation += 1
        self.pending_load = None
        for job in (self.resize_job, self.toast_job):
            if job:
                try:
                    self.window.after_cancel(job)
                except tk.TclError:
                    pass
        self.resize_job = None
        self.toast_job = None
        self._stop_video()
        self._set_preview_path(None)
        self.canvas.delete("all")
        self.source_image = None
        self.rendered_photo = None
        self.render_cache_key = None
        self.nav_left_photo = None
        self.nav_right_photo = None
        self.items = []
        self.items_provider = None
        self.window.destroy()

    def load_image(self, index: int) -> None:
        if self.closed or not self.items:
            return
        if index < 0 or index >= len(self.items):
            return
        self.index = index
        self.generation += 1
        generation = self.generation
        item = self.items[self.index]
        self._stop_video()
        self._set_preview_path(None)
        self.media_kind = item.kind
        self.fit_window_pending = True
        self.source_image = None
        self.rendered_photo = None
        self.render_cache_key = None
        self.image_id = None
        self.nav_left_id = None
        self.nav_right_id = None
        self.drag_start = None
        self.zoom = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.canvas.delete("all")
        self.canvas.create_text(
            max(1, self.canvas.winfo_width()) / 2,
            max(1, self.canvas.winfo_height()) / 2,
            text="正在读取高清媒体…",
            fill="#CBD5E1",
            font=ui_font(11),
        )

        self.pending_load = (generation, item)
        self._start_pending_load()

    def _start_pending_load(self) -> None:
        if self.closed or self.load_worker_running or self.pending_load is None:
            return
        generation, item = self.pending_load
        self.pending_load = None
        self.load_worker_running = True

        def worker() -> None:
            path: Path | None = None
            with self.MEMORY_TASK_SEMAPHORE:
                if self.closed or generation != self.generation:
                    image = None
                    error = None
                else:
                    try:
                        path = self.provider.preview_file(item)
                        image = (
                            self._open_high_resolution(path)
                            if item.kind == "image"
                            and not self.closed
                            and generation == self.generation
                            else None
                        )
                        error = None
                    except Exception as exc:
                        image = None
                        error = str(exc)
            posted = self.post_to_ui(
                lambda: self._finish_load_task(
                    generation,
                    item.kind,
                    path,
                    image,
                    error,
                )
            )
            if not posted:
                if path is not None:
                    self.provider.release_preview_file(path)
                self.load_worker_running = False

        threading.Thread(target=worker, daemon=True).start()

    def _set_preview_path(self, path: Path | None) -> None:
        if path == self.preview_path:
            return
        if self.preview_path is not None:
            self.provider.release_preview_file(self.preview_path)
        self.preview_path = path
        if path is not None:
            self.provider.retain_preview_file(path)

    def _finish_load_task(
        self,
        generation: int,
        media_kind: str,
        path: Path | None,
        image: Image.Image | None,
        error: str | None,
    ) -> None:
        self.load_worker_running = False
        try:
            self._finish_load(generation, media_kind, path, image, error)
        finally:
            if path is not None:
                self.provider.release_preview_file(path)
        self._start_pending_load()

    @staticmethod
    def _open_high_resolution(path: Path) -> Image.Image:
        try:
            with Image.open(path) as source:
                source.load()
                oriented = ImageOps.exif_transpose(source)
                converted = oriented if oriented.mode == "RGB" else oriented.convert("RGB")
                return converted.copy()
        except Exception as original_error:
            if platform.system() != "Darwin" or not shutil.which("sips"):
                raise RuntimeError(f"无法解码高清图片：{original_error}") from original_error

        converted = path.with_name(f"{path.name}.preview.png")
        result = subprocess.run(
            ["sips", "-s", "format", "png", str(path), "--out", str(converted)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
        )
        if result.returncode != 0 or not converted.exists():
            raise RuntimeError("系统无法转换这张高清图片。")
        try:
            with Image.open(converted) as source:
                source.load()
                oriented = ImageOps.exif_transpose(source)
                decoded = oriented if oriented.mode == "RGB" else oriented.convert("RGB")
                return decoded.copy()
        finally:
            converted.unlink(missing_ok=True)

    def _finish_load(
        self,
        generation: int,
        media_kind: str,
        path: Path | None,
        image: Image.Image | None,
        error: str | None,
    ) -> None:
        if self.closed or generation != self.generation:
            return
        self.canvas.delete("all")
        if error or path is None:
            self.canvas.create_text(
                max(1, self.canvas.winfo_width()) / 2,
                max(1, self.canvas.winfo_height()) / 2,
                text=error or "无法读取高清媒体",
                fill="#FCA5A5",
                font=ui_font(11),
                width=max(300, self.canvas.winfo_width() - 120),
            )
            return
        self._set_preview_path(path)
        if media_kind == "video":
            self._start_video(path)
            return
        if image is None:
            return
        self.source_image = image
        self.render_cache_key = None
        self._fit_window_to_source()

    def _start_video(self, path: Path) -> None:
        try:
            import cv2
        except ImportError:
            self.canvas.create_text(
                max(1, self.canvas.winfo_width()) / 2,
                max(1, self.canvas.winfo_height()) / 2,
                text="缺少 OpenCV，无法播放视频。",
                fill="#FCA5A5",
                font=ui_font(11),
            )
            return

        capture = cv2.VideoCapture(str(path))
        if not capture.isOpened():
            capture.release()
            self.canvas.create_text(
                max(1, self.canvas.winfo_width()) / 2,
                max(1, self.canvas.winfo_height()) / 2,
                text="无法解码这个视频。",
                fill="#FCA5A5",
                font=ui_font(11),
            )
            return
        self.video_capture = capture
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0)
        self.video_fps = fps if 1 <= fps <= 120 else 30.0
        frame_count = float(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        self.video_duration = frame_count / self.video_fps if frame_count > 0 else 0.0
        self.video_elapsed = 0.0
        self.video_path = path
        self.playback_rate = 1.0
        self.video_playing = False
        self.video_clock_started_at = None
        self.video_clock_media_start = 0.0
        self.video_decode_stop.clear()
        self.video_decode_wakeup.clear()
        with self.video_pending_lock:
            self.video_pending_frame = None
            self.video_render_scheduled = False
        self.video_decode_thread = threading.Thread(
            target=self._video_decode_loop,
            daemon=True,
            name="media-preview-video-decoder",
        )
        self.video_decode_thread.start()
        self._show_video_controls()
        self._seek_video(0.0, render_frame=True)

    def _next_video_frame(self) -> None:
        self.video_job = None
        if self.closed or self.video_capture is None or not self.video_playing:
            return
        self.video_decode_wakeup.set()

    def _video_decode_loop(self) -> None:
        import cv2

        generation = self.generation
        while not self.video_decode_stop.is_set():
            if not self.video_playing:
                self.video_decode_wakeup.wait(timeout=0.1)
                self.video_decode_wakeup.clear()
                continue

            target_time = self._current_video_clock_time()
            frame_interval = 1.0 / max(1.0, self.video_fps)
            with self.video_capture_lock:
                capture = self.video_capture
                if capture is None:
                    return
                capture_time = max(
                    0.0,
                    float(capture.get(cv2.CAP_PROP_POS_MSEC) or 0) / 1000,
                )
                if target_time - capture_time > max(0.08, frame_interval * 2):
                    capture.set(cv2.CAP_PROP_POS_MSEC, target_time * 1000)
                success, frame = capture.read()
                frame_time = max(
                    0.0,
                    float(capture.get(cv2.CAP_PROP_POS_MSEC) or 0) / 1000,
                )

            if self.video_decode_stop.is_set():
                return
            if not success:
                self.video_playing = False
                self._queue_decoded_video_frame(
                    generation,
                    None,
                    self.video_duration,
                    ended=True,
                )
                continue

            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            image = Image.fromarray(rgb)
            elapsed = min(frame_time, self.video_duration or frame_time)
            self._queue_decoded_video_frame(
                generation,
                image,
                elapsed,
                ended=False,
            )
            current_target = self._current_video_clock_time()
            next_frame_time = elapsed + frame_interval
            delay = max(
                0.001,
                (next_frame_time - current_target) / max(0.1, self.playback_rate),
            )
            self.video_decode_stop.wait(timeout=min(0.1, delay))

    def _queue_decoded_video_frame(
        self,
        generation: int,
        image: Image.Image | None,
        elapsed: float,
        *,
        ended: bool,
    ) -> None:
        with self.video_pending_lock:
            self.video_pending_frame = (generation, image, elapsed, ended)
            if self.video_render_scheduled:
                return
            self.video_render_scheduled = True
        if not self.post_to_ui(self._display_pending_video_frame):
            with self.video_pending_lock:
                self.video_pending_frame = None
                self.video_render_scheduled = False

    def _display_pending_video_frame(self) -> None:
        with self.video_pending_lock:
            pending = self.video_pending_frame
            self.video_pending_frame = None
            self.video_render_scheduled = False
        if pending is None:
            return
        generation, image, elapsed, ended = pending
        if self.closed or generation != self.generation or self.video_capture is None:
            return
        if ended:
            self.video_playing = False
            self.video_clock_started_at = None
            self.video_elapsed = self.video_duration
            self._update_video_controls()
            self._stop_audio()
            return
        if image is None or not self.video_playing:
            return
        self.video_elapsed = elapsed
        self.source_image = image
        self.render_cache_key = None
        if self.fit_window_pending:
            self.fit_window_pending = False
            self._fit_window_to_source()
        else:
            self._render_image()
        self._update_video_controls()

    def _stop_video(self) -> None:
        if self.video_job:
            try:
                self.window.after_cancel(self.video_job)
            except (tk.TclError, RuntimeError):
                pass
            self.video_job = None
        self.video_playing = False
        self.video_decode_stop.set()
        self.video_decode_wakeup.set()
        decode_thread = self.video_decode_thread
        self.video_decode_thread = None
        if (
            decode_thread is not None
            and decode_thread is not threading.current_thread()
            and decode_thread.is_alive()
        ):
            decode_thread.join(timeout=1)
        with self.video_capture_lock:
            if self.video_capture is not None:
                self.video_capture.release()
                self.video_capture = None
        with self.video_pending_lock:
            self.video_pending_frame = None
            self.video_render_scheduled = False
        self.video_clock_started_at = None
        self.video_clock_media_start = 0.0
        self.video_path = None
        self.video_duration = 0.0
        self.video_elapsed = 0.0
        self._stop_audio()
        self.video_controls.place_forget()

    def _show_video_controls(self) -> None:
        self.video_controls.place(
            relx=0.5,
            rely=1.0,
            y=-14,
            anchor="s",
            relwidth=0.86,
            height=44,
        )
        self.video_controls.tk.call("raise", self.video_controls._w)
        self._update_video_controls()

    @staticmethod
    def _format_video_time(seconds: float) -> str:
        total = max(0, round(seconds))
        minutes, remaining = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{remaining:02d}"
        return f"{minutes}:{remaining:02d}"

    def _update_video_controls(self) -> None:
        self._draw_video_controls()

    def _toggle_video_playback(self, _event=None) -> str:
        if self.media_kind != "video" or self.video_capture is None:
            return "break"
        if self.video_playing:
            self.video_elapsed = self._current_video_clock_time()
            self.video_playing = False
            self.video_clock_started_at = None
            if self.video_job:
                self.window.after_cancel(self.video_job)
                self.video_job = None
            self._pause_audio()
        else:
            if self.video_duration and self.video_elapsed >= self.video_duration - 0.05:
                self._seek_video(0.0, render_frame=False)
            else:
                self._seek_video(self.video_elapsed, render_frame=False)
            self.video_playing = True
            self._reset_video_clock(self.video_elapsed)
            self._resume_audio()
            self._next_video_frame()
        self._update_video_controls()
        return "break"

    def _seek_video(self, seconds: float, *, render_frame: bool) -> None:
        if self.video_capture is None:
            return
        import cv2

        seconds = max(0.0, min(seconds, self.video_duration or seconds))
        with self.video_capture_lock:
            capture = self.video_capture
            if capture is None:
                return
            capture.set(cv2.CAP_PROP_POS_MSEC, seconds * 1000)
            success, frame = capture.read() if render_frame else (False, None)
        self.video_elapsed = seconds
        if render_frame and success:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            self.source_image = Image.fromarray(rgb)
            self.render_cache_key = None
            if self.fit_window_pending:
                self.fit_window_pending = False
                self._fit_window_to_source()
            else:
                self._render_image()
        self._update_video_controls()

    def _toggle_mute(self) -> None:
        self.video_muted = not self.video_muted
        if self.video_muted:
            self._stop_audio()
        elif self.video_playing:
            self._start_audio(self.video_elapsed)
        self._update_video_controls()

    def _cycle_playback_rate(self) -> None:
        current_time = self._current_video_clock_time()
        try:
            index = self.playback_rates.index(self.playback_rate)
        except ValueError:
            index = 0
        self.playback_rate = self.playback_rates[(index + 1) % len(self.playback_rates)]
        self.video_elapsed = current_time
        if self.video_playing:
            self._reset_video_clock(current_time)
            if not self.video_muted:
                self._start_audio(current_time)
        self._update_video_controls()

    def _start_audio(self, seconds: float) -> None:
        self._stop_audio()
        if self.video_muted or self.video_path is None:
            return
        ffplay = self._find_ffplay()
        if not ffplay:
            return
        creation_flags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            if platform.system() == "Windows"
            else 0
        )
        self.audio_process = subprocess.Popen(
            [
                ffplay,
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                "-ss",
                f"{max(0.0, seconds):.3f}",
                "-af",
                f"atempo={self.playback_rate:g}",
                str(self.video_path),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creation_flags,
        )
        self.audio_paused = False

    @staticmethod
    def _find_ffplay() -> str | None:
        return find_media_tool("ffplay")

    def _pause_audio(self) -> None:
        if self.audio_process is None or self.audio_process.poll() is not None:
            return
        if platform.system() in {"Darwin", "Linux"}:
            self.audio_process.send_signal(signal.SIGSTOP)
            self.audio_paused = True
        else:
            self._stop_audio()

    def _resume_audio(self) -> None:
        if (
            self.audio_process is not None
            and self.audio_process.poll() is None
            and self.audio_paused
            and platform.system() in {"Darwin", "Linux"}
        ):
            self.audio_process.send_signal(signal.SIGCONT)
            self.audio_paused = False
        else:
            self._start_audio(self.video_elapsed)

    def _stop_audio(self) -> None:
        if self.audio_process is not None:
            if self.audio_process.poll() is None:
                if self.audio_paused and platform.system() in {"Darwin", "Linux"}:
                    self.audio_process.send_signal(signal.SIGCONT)
                self.audio_process.terminate()
                try:
                    self.audio_process.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    self.audio_process.kill()
            self.audio_process = None
        self.audio_paused = False

    def _on_resize(self, _event) -> None:
        if self.resize_job:
            self.window.after_cancel(self.resize_job)
        self.resize_job = self.window.after(100, self._render_image)

    def _fit_window_to_source(self) -> None:
        if self.closed or self.source_image is None:
            return
        image_width, image_height = self.source_image.size
        screen_width = max(640, self.window.winfo_screenwidth())
        screen_height = max(480, self.window.winfo_screenheight())
        maximum_width = max(320, screen_width - 120)
        maximum_height = max(240, screen_height - 170)
        scale = min(1.0, maximum_width / image_width, maximum_height / image_height)
        target_width = max(1, round(image_width * scale))
        target_height = max(1, round(image_height * scale))
        left = max(0, round((screen_width - target_width) / 2))
        top = max(0, round((screen_height - target_height) / 2))
        try:
            self.window.aspect(image_width, image_height, image_width, image_height)
        except tk.TclError:
            pass
        self.window.geometry(f"{target_width}x{target_height}+{left}+{top}")
        self.zoom = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.window.after(80, self._render_image)

    def _render_image(self) -> None:
        self.resize_job = None
        if self.closed or self.source_image is None:
            return
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        image_width, image_height = self.source_image.size
        self.fit_scale = min(canvas_width / image_width, canvas_height / image_height)
        requested_scale = self.fit_scale * self.zoom
        maximum_scale = min(
            1.0,
            8192 / max(image_width, image_height),
            math.sqrt(self.MAX_RENDER_PIXELS / max(1, image_width * image_height)),
        )
        self.current_scale = min(requested_scale, maximum_scale)
        self.zoom = self.current_scale / self.fit_scale
        self.rendered_width = max(1, round(image_width * self.current_scale))
        self.rendered_height = max(1, round(image_height * self.current_scale))
        render_cache_key = (
            id(self.source_image),
            self.rendered_width,
            self.rendered_height,
        )
        render_changed = (
            render_cache_key != self.render_cache_key or self.rendered_photo is None
        )
        if render_changed:
            resampling = (
                Image.Resampling.BILINEAR
                if self.media_kind == "video"
                else Image.Resampling.LANCZOS
            )
            rendered = self.source_image.resize(
                (self.rendered_width, self.rendered_height),
                resampling,
            )
            new_photo = ImageTk.PhotoImage(rendered)
            if self.image_id is None:
                self.image_id = self.canvas.create_image(0, 0, image=new_photo)
            else:
                self.canvas.itemconfigure(self.image_id, image=new_photo)
            self.rendered_photo = new_photo
            self.render_cache_key = render_cache_key
        elif self.image_id is None and self.rendered_photo is not None:
            self.image_id = self.canvas.create_image(0, 0, image=self.rendered_photo)
        self._place_image()
        self._ensure_navigation_buttons()

    @staticmethod
    def _navigation_icon(direction: str) -> Image.Image:
        size = 54
        icon = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(icon)
        draw.ellipse((2, 2, size - 3, size - 3), fill=(15, 23, 42, 138))
        if direction == "left":
            points = [(31, 16), (21, 27), (31, 38)]
        else:
            points = [(23, 16), (33, 27), (23, 38)]
        draw.line(points, fill=(255, 255, 255, 235), width=4, joint="curve")
        return icon

    def _ensure_navigation_buttons(self) -> None:
        if len(self.items) <= 1:
            return
        if self.nav_left_photo is None:
            self.nav_left_photo = ImageTk.PhotoImage(self._navigation_icon("left"))
            self.nav_right_photo = ImageTk.PhotoImage(self._navigation_icon("right"))
        if self.nav_left_id is None or not self.canvas.type(self.nav_left_id):
            self.nav_left_id = self.canvas.create_image(0, 0, image=self.nav_left_photo, tags=("nav_left",))
            self.nav_right_id = self.canvas.create_image(0, 0, image=self.nav_right_photo, tags=("nav_right",))
            self.canvas.tag_bind("nav_left", "<Button-1>", lambda _event: self.previous_image())
            self.canvas.tag_bind("nav_right", "<Button-1>", lambda _event: self.next_image())
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        inset = 36
        self.canvas.coords(self.nav_left_id, inset, canvas_height / 2)
        self.canvas.coords(self.nav_right_id, canvas_width - inset, canvas_height / 2)
        self.canvas.tag_raise(self.nav_left_id)
        self.canvas.tag_raise(self.nav_right_id)

    def _place_image(self) -> None:
        if self.image_id is None:
            return
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        limit_x = max(0.0, (self.rendered_width - canvas_width) / 2)
        limit_y = max(0.0, (self.rendered_height - canvas_height) / 2)
        self.offset_x = max(-limit_x, min(limit_x, self.offset_x))
        self.offset_y = max(-limit_y, min(limit_y, self.offset_y))
        self.canvas.coords(
            self.image_id,
            canvas_width / 2 + self.offset_x,
            canvas_height / 2 + self.offset_y,
        )
        self._ensure_navigation_buttons()

    def _toggle_zoom(self, event) -> str:
        if self.source_image is None:
            return "break"
        if self.zoom > 1.05:
            self.zoom = 1.0
            self.offset_x = 0.0
            self.offset_y = 0.0
            self._render_image()
        else:
            actual_size_zoom = 1 / max(self.fit_scale, 0.0001)
            self._zoom_at(min(6.0, max(2.0, actual_size_zoom)), event.x, event.y)
        return "break"

    def _wheel_zoom(self, event) -> str:
        if self.source_image is None or not getattr(event, "delta", 0):
            return "break"
        factor = 1.18 if event.delta > 0 else 1 / 1.18
        self._zoom_at(max(1.0, min(8.0, self.zoom * factor)), event.x, event.y)
        return "break"

    def _zoom_at(self, new_zoom: float, focus_x: int, focus_y: int) -> None:
        if self.source_image is None:
            return
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        old_scale = max(self.current_scale, 0.0001)
        old_left = canvas_width / 2 + self.offset_x - self.rendered_width / 2
        old_top = canvas_height / 2 + self.offset_y - self.rendered_height / 2
        source_x = (focus_x - old_left) / old_scale
        source_y = (focus_y - old_top) / old_scale

        self.zoom = new_zoom
        self._render_image()
        new_left = focus_x - source_x * self.current_scale
        new_top = focus_y - source_y * self.current_scale
        self.offset_x = new_left + self.rendered_width / 2 - canvas_width / 2
        self.offset_y = new_top + self.rendered_height / 2 - canvas_height / 2
        self._place_image()

    def _start_drag(self, event) -> None:
        if self.source_image is not None and self.zoom > 1.0:
            self.drag_start = (event.x, event.y, self.offset_x, self.offset_y)

    def _drag_image(self, event) -> None:
        if not self.drag_start or self.image_id is None:
            return
        start_x, start_y, offset_x, offset_y = self.drag_start
        self.offset_x = offset_x + event.x - start_x
        self.offset_y = offset_y + event.y - start_y
        self._place_image()

    def previous_image(self) -> str:
        self._synchronize_items()
        if self.index <= 0:
            self._show_toast("已经是第一张")
            return "break"
        self.load_image(self.index - 1)
        return "break"

    def next_image(self) -> str:
        self._synchronize_items()
        if self.index >= len(self.items) - 1:
            self._show_toast("已经是最后一张")
            return "break"
        self.load_image(self.index + 1)
        return "break"

    def _synchronize_items(self) -> None:
        if self.items_provider is None or not self.items:
            return
        current_id = self.items[self.index].id
        latest_items = self.items_provider()
        if not latest_items:
            return
        try:
            latest_index = next(
                index for index, item in enumerate(latest_items) if item.id == current_id
            )
        except StopIteration:
            return
        self.items = latest_items
        self.index = latest_index

    def copy_image(self, _event=None) -> str:
        if self.copying:
            self._show_toast("正在复制，请稍候…")
            return "break"
        if self.media_kind == "video":
            self._copy_video_file()
            return "break"
        if self.source_image is None:
            return "break"
        self.copying = True
        image = self.source_image
        source_path = self.preview_path
        if source_path is not None:
            self.provider.retain_preview_file(source_path)
        self._show_toast("正在复制高清图片…", duration=3000)

        def worker() -> None:
            with self.MEMORY_TASK_SEMAPHORE:
                try:
                    if not (
                        source_path is not None
                        and self._try_copy_encoded_image_file_to_system_clipboard(
                            source_path
                        )
                    ):
                        self._copy_to_system_clipboard(image)
                    error = None
                except Exception as exc:
                    error = str(exc)
                finally:
                    if source_path is not None:
                        self.provider.release_preview_file(source_path)
            if not self.post_to_ui(lambda: self._finish_copy(error)):
                self.copying = False

        threading.Thread(target=worker, daemon=True).start()
        return "break"

    def _copy_video_file(self) -> None:
        if self.video_path is None or not self.video_path.exists():
            messagebox.showerror("复制失败", "视频文件尚未准备完成。", parent=self.window)
            return
        size = self.video_path.stat().st_size
        if size > self.MAX_CLIPBOARD_VIDEO_SIZE:
            messagebox.showerror(
                "复制失败",
                f"视频大小为 {human_size(size)}，超过 150 MB 限制。",
                parent=self.window,
            )
            return
        source_path = self.video_path
        filename = Path(self.items[self.index].filename).name or source_path.name
        self.copying = True
        self.provider.retain_preview_file(source_path)
        self._show_toast("正在复制视频…", duration=3000)

        def worker() -> None:
            with self.MEMORY_TASK_SEMAPHORE:
                try:
                    self._copy_video_to_system_clipboard(source_path, filename)
                    error = None
                except Exception as exc:
                    error = str(exc)
                finally:
                    self.provider.release_preview_file(source_path)
            if not self.post_to_ui(lambda: self._finish_copy(error)):
                self.copying = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_copy(self, error: str | None) -> None:
        self.copying = False
        if self.closed:
            return
        if error:
            messagebox.showerror("复制失败", error, parent=self.window)
        else:
            self._show_toast("复制成功")

    def _show_toast(self, message: str, duration: int = 1500) -> None:
        if self.closed:
            return
        if self.toast_job:
            try:
                self.window.after_cancel(self.toast_job)
            except (tk.TclError, RuntimeError):
                pass
        self.canvas.delete("toast")
        canvas_width = max(1, self.canvas.winfo_width())
        canvas_height = max(1, self.canvas.winfo_height())
        bottom_offset = 82 if self.media_kind == "video" else 34
        center_x = canvas_width / 2
        center_y = max(28, canvas_height - bottom_offset)
        text_id = self.canvas.create_text(
            center_x,
            center_y,
            text=message,
            fill="white",
            font=ui_font(9, "bold"),
            tags=("toast",),
        )
        bounds = self.canvas.bbox(text_id)
        if bounds:
            left, top, right, bottom = bounds
            background_id = self.canvas.create_rectangle(
                left - 14,
                top - 8,
                right + 14,
                bottom + 8,
                fill="#111827",
                outline="",
                tags=("toast",),
            )
            self.canvas.tag_lower(background_id, text_id)
        self.canvas.tag_raise("toast")
        self.toast_job = self.window.after(duration, lambda: self.canvas.delete("toast"))

    @classmethod
    def _copy_to_system_clipboard(cls, image: Image.Image) -> None:
        with cls.CLIPBOARD_LOCK:
            cls._copy_image_to_system_clipboard_unlocked(image)

    @classmethod
    def _try_copy_encoded_image_file_to_system_clipboard(cls, path: Path) -> bool:
        """Copy an orientation-safe JPEG/PNG without a full decode/re-encode."""
        if platform.system() != "Darwin":
            return False
        image_type = cls._macos_direct_clipboard_image_type(path)
        if image_type is None:
            return False
        try:
            with cls.CLIPBOARD_LOCK:
                cls._copy_encoded_image_file_to_macos_clipboard_unlocked(
                    path,
                    image_type,
                )
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # The existing decoded PNG path remains the compatibility fallback.
            return False
        return True

    @staticmethod
    def _macos_direct_clipboard_image_type(path: Path) -> str | None:
        try:
            with Image.open(path) as source:
                image_format = (source.format or "").upper()
                orientation = source.getexif().get(274, 1)
        except (OSError, SyntaxError, TypeError, ValueError):
            return None
        if orientation not in (None, 1):
            return None
        return {
            "JPEG": "public.jpeg",
            "PNG": "public.png",
        }.get(image_format)

    @staticmethod
    def _copy_encoded_image_file_to_macos_clipboard_unlocked(
        path: Path,
        image_type: str,
    ) -> None:
        script = (
            'ObjC.import("AppKit");\n'
            'ObjC.import("Foundation");\n'
            "function run(argv) {\n"
            "  const path = argv[0];\n"
            "  const imageType = argv[1];\n"
            "  const data = $.NSData.dataWithContentsOfFile(path);\n"
            '  if (!data) throw new Error("无法读取图片文件。");\n'
            "  const item = $.NSPasteboardItem.alloc.init;\n"
            "  if (!item.setDataForType(data, imageType)) {\n"
            '    throw new Error("无法准备图片剪贴板数据。");\n'
            "  }\n"
            "  const board = $.NSPasteboard.generalPasteboard;\n"
            "  board.clearContents;\n"
            "  if (!board.writeObjects($([item]))) {\n"
            '    throw new Error("无法写入 macOS 剪贴板。");\n'
            "  }\n"
            "  const copied = board.dataForType(imageType);\n"
            "  if (!copied || copied.length !== data.length) {\n"
            '    throw new Error("图片数据写入剪贴板不完整。");\n'
            "  }\n"
            "  return String(copied.length);\n"
            "}"
        )
        result = subprocess.run(
            [
                "osascript",
                "-l",
                "JavaScript",
                "-e",
                script,
                str(path.resolve()),
                image_type,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "macOS 图片复制失败。")
        try:
            copied_size = int(result.stdout.strip())
        except ValueError as exc:
            raise RuntimeError("无法确认 macOS 图片剪贴板内容。") from exc
        if copied_size != path.stat().st_size:
            raise RuntimeError("图片数据写入剪贴板不完整。")

    @staticmethod
    def _copy_payload_to_windows_clipboard(
        clipboard_format: int,
        payload: bytes,
        failure_message: str,
    ) -> None:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32 = ctypes.WinDLL("user32", use_last_error=True)

        # ctypes defaults undeclared return values to 32-bit c_int. On 64-bit
        # Windows that truncates the HGLOBAL/pointer returned by GlobalAlloc
        # and GlobalLock, so memmove can write to an address such as 0x20.
        kernel32.GlobalAlloc.argtypes = (ctypes.c_uint, ctypes.c_size_t)
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
        kernel32.GlobalUnlock.restype = ctypes.c_bool
        kernel32.GlobalFree.argtypes = (ctypes.c_void_p,)
        kernel32.GlobalFree.restype = ctypes.c_void_p
        user32.OpenClipboard.argtypes = (ctypes.c_void_p,)
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.EmptyClipboard.argtypes = ()
        user32.EmptyClipboard.restype = ctypes.c_bool
        user32.SetClipboardData.argtypes = (ctypes.c_uint, ctypes.c_void_p)
        user32.SetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = ()
        user32.CloseClipboard.restype = ctypes.c_bool

        handle = kernel32.GlobalAlloc(0x0002, len(payload))
        if not handle:
            raise OSError(ctypes.get_last_error(), "Windows 剪贴板内存分配失败。")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            error_code = ctypes.get_last_error()
            kernel32.GlobalFree(handle)
            raise OSError(error_code, "Windows 剪贴板内存锁定失败。")
        try:
            ctypes.memmove(pointer, payload, len(payload))
        finally:
            kernel32.GlobalUnlock(handle)

        if not user32.OpenClipboard(None):
            kernel32.GlobalFree(handle)
            raise RuntimeError("Windows 剪贴板正被其他程序占用。")
        transferred = False
        try:
            if not user32.EmptyClipboard():
                raise RuntimeError("Windows 剪贴板清理失败。")
            if not user32.SetClipboardData(clipboard_format, handle):
                raise RuntimeError(failure_message)
            transferred = True
        finally:
            user32.CloseClipboard()
            if not transferred:
                kernel32.GlobalFree(handle)

    @staticmethod
    def _copy_image_to_system_clipboard_unlocked(image: Image.Image) -> None:
        system = platform.system()

        if system == "Darwin":
            clipboard_directory = Path(tempfile.gettempdir()) / "iphone-media-desktop"
            clipboard_directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                prefix="clipboard-image-",
                suffix=".png",
                dir=clipboard_directory,
                delete=False,
            ) as temporary_file:
                clipboard_file = Path(temporary_file.name)
            script = (
                "on run argv\n"
                "set imageFile to POSIX file (item 1 of argv)\n"
                "set the clipboard to (read imageFile as «class PNGf»)\n"
                "end run"
            )
            try:
                image.save(clipboard_file, "PNG")
                result = subprocess.run(
                    ["osascript", "-e", script, str(clipboard_file)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                    check=False,
                )
            finally:
                clipboard_file.unlink(missing_ok=True)
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or "macOS 剪贴板写入失败。")
            return

        if system == "Windows":
            bmp = io.BytesIO()
            rgb_image = image if image.mode == "RGB" else image.convert("RGB")
            rgb_image.save(bmp, "BMP")
            dib = bmp.getvalue()[14:]
            ImagePreviewWindow._copy_payload_to_windows_clipboard(
                8,
                dib,
                "Windows 图片复制失败。",
            )
            return

        output = io.BytesIO()
        image.save(output, "PNG")
        png_data = output.getvalue()
        if shutil.which("wl-copy"):
            command = ["wl-copy", "--type", "image/png"]
        elif shutil.which("xclip"):
            command = ["xclip", "-selection", "clipboard", "-t", "image/png", "-i"]
        else:
            raise RuntimeError("系统缺少 wl-copy 或 xclip，无法复制图片。")
        result = subprocess.run(command, input=png_data, timeout=30, check=False)
        if result.returncode != 0:
            raise RuntimeError("系统剪贴板写入失败。")

    @classmethod
    def _copy_video_to_system_clipboard(
        cls,
        source_path: Path,
        filename: str,
    ) -> None:
        with cls.CLIPBOARD_LOCK:
            clipboard_directory = (
                Path(tempfile.gettempdir()) / "iphone-media-desktop" / "clipboard-files"
            )
            clipboard_directory.mkdir(parents=True, exist_ok=True)
            for old_file in clipboard_directory.iterdir():
                if old_file.is_file():
                    old_file.unlink(missing_ok=True)
            safe_filename = Path(filename).name or source_path.name
            clipboard_file = clipboard_directory / safe_filename
            shutil.copy2(source_path, clipboard_file)
            cls._copy_file_to_system_clipboard_unlocked(clipboard_file)

    @staticmethod
    def _copy_file_to_system_clipboard_unlocked(path: Path) -> None:
        system = platform.system()
        if system == "Darwin":
            suffix = path.suffix.lower()
            video_type = (
                "com.apple.quicktime-movie"
                if suffix == ".mov"
                else "public.mpeg-4"
            )
            script = (
                'ObjC.import("AppKit");\n'
                'ObjC.import("Foundation");\n'
                "function run(argv) {\n"
                "  const path = argv[0];\n"
                "  const videoType = argv[1];\n"
                "  const url = $.NSURL.fileURLWithPath(path);\n"
                "  const data = $.NSData.dataWithContentsOfFile(path);\n"
                '  if (!data) throw new Error("无法读取视频文件。");\n'
                "  const item = $.NSPasteboardItem.alloc.init;\n"
                '  item.setStringForType(url.absoluteString, "public.file-url");\n'
                "  item.setDataForType(data, videoType);\n"
                "  const board = $.NSPasteboard.generalPasteboard;\n"
                "  board.clearContents;\n"
                "  if (!board.writeObjects($([item]))) {\n"
                '    throw new Error("无法写入 macOS 剪贴板。");\n'
                "  }\n"
                "  const copied = board.dataForType(videoType);\n"
                "  if (!copied || copied.length !== data.length) {\n"
                '    throw new Error("视频数据写入剪贴板不完整。");\n'
                "  }\n"
                "  return String(copied.length);\n"
                "}"
            )
            result = subprocess.run(
                [
                    "osascript",
                    "-l",
                    "JavaScript",
                    "-e",
                    script,
                    str(path.resolve()),
                    video_type,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
            if result.returncode != 0:
                raise RuntimeError(result.stderr.strip() or "macOS 视频文件复制失败。")
            try:
                copied_size = int(result.stdout.strip())
            except ValueError as exc:
                raise RuntimeError("无法确认 macOS 视频剪贴板内容。") from exc
            if copied_size != path.stat().st_size:
                raise RuntimeError("视频数据写入剪贴板不完整。")
            return

        if system == "Windows":
            import ctypes

            class Point(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            class DropFiles(ctypes.Structure):
                _fields_ = [
                    ("pFiles", ctypes.c_uint32),
                    ("pt", Point),
                    ("fNC", ctypes.c_int),
                    ("fWide", ctypes.c_int),
                ]

            names = (str(path.resolve()) + "\0\0").encode("utf-16le")
            header = DropFiles(ctypes.sizeof(DropFiles), Point(0, 0), 0, 1)
            payload = bytes(header) + names
            ImagePreviewWindow._copy_payload_to_windows_clipboard(
                15,
                payload,
                "Windows 视频文件复制失败。",
            )
            return

        uri_data = f"{path.resolve().as_uri()}\r\n".encode("utf-8")
        if shutil.which("wl-copy"):
            command = ["wl-copy", "--type", "text/uri-list"]
        elif shutil.which("xclip"):
            command = ["xclip", "-selection", "clipboard", "-t", "text/uri-list", "-i"]
        else:
            raise RuntimeError("系统缺少 wl-copy 或 xclip，无法复制视频文件。")
        result = subprocess.run(command, input=uri_data, timeout=30, check=False)
        if result.returncode != 0:
            raise RuntimeError("系统视频文件复制失败。")


class AutomationConsoleWindow:
    """自动化脚本控制台：选择本地脚本，绑定当前选中的真机运行并实时显示输出。

    窗口只负责界面、设备快照和日志；子进程、进程组终止与环境变量全部交给
    AutomationScriptRunner，避免 Tk 主线程直接操作子进程或跨线程改写控件。
    """

    def __init__(self, app: "IPhoneMediaApp") -> None:
        self.app = app
        self.root = app.root
        self.closed = False
        self.runner = AutomationScriptRunner()
        self.poll_job: str | None = None
        self.device_refresh_job: str | None = None
        self.reported_dropped_lines = 0
        self.run_started_at = 0.0
        self.settle_polls = 0
        self.initial_directory = app.automation_browse_directory
        self.script_var = tk.StringVar(
            master=self.root,
            value=(
                str(app.automation_script_path)
                if app.automation_script_path is not None
                else ""
            ),
        )
        self.status_var = tk.StringVar(master=self.root, value="未运行")
        self.device_var = tk.StringVar(master=self.root, value="")

        self.window = tk.Toplevel(self.root)
        self.window.title(f"自动化脚本 · {APP_NAME}")
        self.window.geometry("880x660")
        self.window.minsize(720, 500)
        self.window.configure(bg=BG)
        self.window.transient(self.root)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Escape>", lambda _event: self.close())

        self._build_ui()
        self._refresh_device_state()
        self._schedule_device_refresh()

    # ----- 界面 -----

    def _build_ui(self) -> None:
        header = tk.Frame(
            self.window,
            bg=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        header.pack(fill="x")
        title_box = tk.Frame(header, bg=PANEL)
        title_box.pack(side="left", padx=18, pady=12)
        tk.Label(
            title_box,
            text="自动化脚本",
            bg=PANEL,
            fg=TEXT,
            font=ui_font(13, "bold"),
        ).pack(anchor="w")
        tk.Label(
            title_box,
            text="选择本地脚本，在当前选中的 Android / iPhone 上运行；脚本以当前用户权限在本机执行。",
            bg=PANEL,
            fg=MUTED,
            font=ui_font(9),
        ).pack(anchor="w", pady=(2, 0))
        self.device_label = tk.Label(
            header,
            textvariable=self.device_var,
            bg=PRIMARY_SOFT,
            fg=PRIMARY,
            font=ui_font(9, "bold"),
            padx=10,
            pady=5,
        )
        self.device_label.pack(side="right", padx=16)

        body = tk.Frame(self.window, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=(14, 12))

        script_panel = tk.Frame(
            body,
            bg=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        script_panel.pack(fill="x")
        row = tk.Frame(script_panel, bg=PANEL)
        row.pack(fill="x", padx=12, pady=10)
        tk.Label(
            row,
            text="脚本",
            bg=PANEL,
            fg=TEXT,
            font=ui_font(9, "bold"),
        ).pack(side="left", padx=(0, 10))
        self.script_entry = tk.Entry(
            row,
            textvariable=self.script_var,
            bg="#FFFFFF",
            fg=TEXT,
            disabledbackground="#F3F4F6",
            disabledforeground=SUBTLE,
            insertbackground=TEXT,
            relief="flat",
            highlightbackground="#D1D5DB",
            highlightcolor=PRIMARY,
            highlightthickness=1,
            font=ui_font(10),
        )
        self.script_entry.pack(side="left", fill="x", expand=True, ipady=5)
        self.script_entry.bind("<Return>", lambda _event: self._on_run())
        self.choose_button = self.app._message_button(row, "选择…", self._choose_script)
        self.choose_button.configure(width=7)
        self.choose_button.pack(side="left", padx=(8, 0))
        self.run_button = self.app._message_button(row, "运行", self._on_run)
        self.run_button.pack(side="left", padx=(8, 0))
        self.stop_button = self.app._message_button(row, "停止", self._on_stop)
        self.stop_button.pack(side="left", padx=(6, 0))

        self.script_hint_label = tk.Label(
            script_panel,
            text=self._script_hint_text(),
            bg=PANEL,
            fg=SUBTLE,
            font=ui_font(8),
            anchor="w",
            justify="left",
        )
        self.script_hint_label.pack(fill="x", padx=12, pady=(0, 10))

        log_panel = tk.Frame(
            body,
            bg=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        log_panel.pack(fill="both", expand=True, pady=(12, 0))
        log_header = tk.Frame(log_panel, bg=PANEL)
        log_header.pack(fill="x", padx=12, pady=(9, 6))
        tk.Label(
            log_header,
            text="运行日志",
            bg=PANEL,
            fg=TEXT,
            font=ui_font(9, "bold"),
        ).pack(side="left")
        self.clear_button = self.app._message_button(log_header, "清空", self._clear_log)
        self.clear_button.pack(side="right")

        log_body = tk.Frame(log_panel, bg=PANEL)
        log_body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.log_text = tk.Text(
            log_body,
            bg="#0B1220",
            fg="#DCE6F2",
            insertbackground="#DCE6F2",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            wrap="char",
            font=self._log_font(),
            padx=10,
            pady=8,
            state="disabled",
        )
        self.log_scrollbar = ttk.Scrollbar(
            log_body,
            orient="vertical",
            command=self.log_text.yview,
            style="Media.Vertical.TScrollbar",
            takefocus=False,
        )
        self.log_text.configure(yscrollcommand=self.log_scrollbar.set)
        self.log_scrollbar.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        footer = tk.Frame(body, bg=BG)
        footer.pack(fill="x", pady=(10, 0))
        self.status_label = tk.Label(
            footer,
            textvariable=self.status_var,
            bg=BG,
            fg=MUTED,
            font=ui_font(9, "bold"),
            anchor="w",
        )
        self.status_label.pack(side="left")
        tk.Label(
            footer,
            text="关闭窗口会停止正在运行的脚本",
            bg=BG,
            fg=SUBTLE,
            font=ui_font(8),
        ).pack(side="right")

    @staticmethod
    def _log_font() -> tuple[str, int]:
        if platform.system() == "Darwin":
            return ("Menlo", 10)
        if platform.system() == "Windows":
            return ("Consolas", 10)
        return ("TkFixedFont", 10)

    @staticmethod
    def _script_hint_text() -> str:
        suffixes = "、".join(supported_script_suffixes())
        return (
            f"支持 {suffixes}；工作目录为脚本所在目录；"
            "应用会注入 PHONE_DEVICE_PLATFORM / PHONE_DEVICE_ID / PHONE_DEVICE_NAME 等环境变量。"
        )

    @staticmethod
    def _device_text(device: AutomationDevice) -> str:
        platform_label = "Android" if device.platform == "android" else "iPhone"
        return f"{platform_label} · {device.name}"

    # ----- 选择脚本 -----

    def _choose_script(self) -> None:
        if self.closed:
            return
        patterns = [
            (f"{suffix.lstrip('.')} 脚本", f"*{suffix}")
            for suffix in supported_script_suffixes()
        ]
        patterns.append(("所有文件", "*"))
        try:
            selected = filedialog.askopenfilename(
                parent=self.window,
                title="选择自动化脚本",
                initialdir=str(self.initial_directory),
                filetypes=patterns,
            )
        except tk.TclError:
            return
        if not selected:
            return
        path = Path(selected)
        self.script_var.set(str(path))
        self.app.automation_script_path = path
        self.app.automation_browse_directory = path.parent
        self.initial_directory = path.parent
        self.settle_polls = 0
        self._set_status("已选择脚本，点击“运行”开始。", MUTED)

    # ----- 设备状态 -----

    def _refresh_device_state(self) -> None:
        if self.closed:
            return
        try:
            target = self.app.automation_target()
        except Exception:
            target = None
        if self.runner.running:
            device = self.runner.device
            if device is not None:
                self.device_var.set(f"运行目标：{self._device_text(device)}")
                self.device_label.configure(bg="#ECFDF5", fg="#047857")
        elif target is not None:
            self.device_var.set(f"当前设备：{self._device_text(target)}")
            self.device_label.configure(bg=PRIMARY_SOFT, fg=PRIMARY)
        else:
            current = self.app.current_device_key
            if current is None:
                text = "请先连接并选中 Android 或 iPhone"
            else:
                text = "当前设备不支持脚本执行（仅 Android / iPhone）"
            self.device_var.set(text)
            self.device_label.configure(bg="#FEF3C7", fg="#B45309")
        self._update_controls(target)

    def _update_controls(self, target: AutomationDevice | None) -> None:
        running = self.runner.running
        self.run_button.configure(
            state="normal" if target is not None and not running else "disabled"
        )
        self.stop_button.configure(state="normal" if running else "disabled")
        self.script_entry.configure(state="disabled" if running else "normal")
        self.choose_button.configure(state="disabled" if running else "normal")

    def _schedule_device_refresh(self) -> None:
        if self.closed or self.device_refresh_job is not None:
            return
        try:
            self.device_refresh_job = self.window.after(
                AUTOMATION_DEVICE_REFRESH_INTERVAL_MS,
                self._on_device_refresh,
            )
        except tk.TclError:
            self.device_refresh_job = None

    def _on_device_refresh(self) -> None:
        self.device_refresh_job = None
        if self.closed:
            return
        try:
            self._refresh_device_state()
        finally:
            self._schedule_device_refresh()

    # ----- 运行与停止 -----

    def _on_run(self) -> None:
        if self.closed or self.runner.running:
            return
        raw_path = self.script_var.get().strip()
        if not raw_path:
            self._set_status("请先选择要运行的本地脚本。", "#B45309")
            self.script_entry.focus_set()
            return
        try:
            script_path = validate_script_path(Path(raw_path))
        except RuntimeError as exc:
            self._set_status(str(exc), "#B45309")
            self._append_log_lines([f"无法运行：{exc}"])
            return
        target = self.app.automation_target()
        if target is None:
            self._set_status("当前没有可用的 Android 或 iPhone 设备。", "#B45309")
            return
        try:
            self.runner.start(script_path, target)
        except RuntimeError as exc:
            self._set_status(str(exc), "#B45309")
            self._append_log_lines([f"无法运行：{exc}"])
            return
        self.app.automation_script_path = script_path
        self.app.automation_browse_directory = script_path.parent
        self.initial_directory = script_path.parent
        self.reported_dropped_lines = 0
        self.settle_polls = 0
        self.run_started_at = time.monotonic()
        self._append_log_lines(
            ["", f"──── 运行 {script_path.name} · {self._device_text(target)} ────"]
        )
        self._set_status("运行中…", PRIMARY)
        self._refresh_device_state()
        self._start_poll()
        self.app._log_memory_event(
            "automation_script_started",
            platform=target.platform,
            script_suffix=script_path.suffix.lower(),
        )

    def _on_stop(self) -> None:
        if self.closed or not self.runner.running:
            return
        self._set_status("正在停止脚本…", "#B45309")
        self.stop_button.configure(state="disabled")
        threading.Thread(
            target=self.runner.stop,
            name="automation-script-stop",
            daemon=True,
        ).start()

    def _start_poll(self, delay_ms: int = AUTOMATION_POLL_INTERVAL_MS) -> None:
        if self.closed or self.poll_job is not None:
            return
        try:
            self.poll_job = self.window.after(delay_ms, self._poll)
        except tk.TclError:
            self.poll_job = None

    def _poll(self) -> None:
        self.poll_job = None
        if self.closed:
            return
        new_lines = self.runner.drain_output()
        if new_lines:
            self._append_log_lines(new_lines)
        dropped = self.runner.dropped_output_lines
        if dropped > self.reported_dropped_lines:
            skipped = dropped - self.reported_dropped_lines
            self.reported_dropped_lines = dropped
            self._append_log_lines(
                [f"…已省略 {skipped} 行输出（界面日志最多保留 {AUTOMATION_LOG_MAX_LINES} 行）"]
            )
        # Tk 控制台没有「下一步」按钮：脚本请求等待下一步时自动发信号继续，保持原有的连续运行体验。
        # 桌面端（desktop/）控制台由用户点击「下一步」按钮逐步推进。
        if self.runner.running and self.runner.awaiting_next:
            self.runner.signal_next()
        result = self.runner.poll_result()
        if result is not None:
            self._finish_run(result)
            return
        if self.runner.running:
            elapsed = max(0.0, time.monotonic() - self.run_started_at)
            self._set_status(f"运行中 · {elapsed:.0f} 秒", PRIMARY)
            self.settle_polls = 0
            self._start_poll()
            return
        # 子进程刚刚退出、输出线程可能还没写完 ScriptRunResult；短暂重试，
        # 避免界面永久停在“运行中”。超过约 3 秒仍拿不到结果就明确收尾。
        self.settle_polls += 1
        if self.settle_polls <= 20:
            self._set_status("脚本已结束，正在收集退出状态…", MUTED)
            self._start_poll(50)
            return
        self._set_status("脚本已结束，但未能读取退出状态。", "#B45309")
        self._append_log_lines(["", "──── 脚本已结束（退出状态读取超时）────", ""])
        self._refresh_device_state()

    def _finish_run(self, result: ScriptRunResult) -> None:
        remaining = self.runner.drain_output()
        if remaining:
            self._append_log_lines(remaining)
        duration = max(0.0, result.elapsed_seconds)
        if result.stopped:
            summary = f"已停止 · 耗时 {duration:.1f} 秒"
            color = "#B45309"
        elif result.succeeded:
            summary = f"完成 · 退出码 0 · 耗时 {duration:.1f} 秒"
            color = SUCCESS
        else:
            code = "未知" if result.returncode is None else str(result.returncode)
            summary = f"失败 · 退出码 {code} · 耗时 {duration:.1f} 秒"
            color = "#DC2626"
        self._append_log_lines(["", f"──── {summary} ────", ""])
        self._set_status(summary, color)
        self._refresh_device_state()
        self.app._log_memory_event(
            "automation_script_finished",
            platform=result.device_platform,
            success=result.succeeded,
            stopped=result.stopped,
            returncode=result.returncode,
            elapsed_seconds=round(duration, 1),
        )

    # ----- 日志 -----

    def _set_status(self, text: str, color: str = MUTED) -> None:
        self.status_var.set(text)
        try:
            self.status_label.configure(fg=color)
        except tk.TclError:
            pass

    def _append_log_lines(self, lines: list[str]) -> None:
        if self.closed or not lines:
            return
        try:
            if not self.log_text.winfo_exists():
                return
            at_bottom = self._log_view_at_bottom()
            self.log_text.configure(state="normal")
            self.log_text.insert("end", "\n".join(lines) + "\n")
            self._trim_log()
            if at_bottom:
                self.log_text.see("end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            return

    def _log_view_at_bottom(self) -> bool:
        try:
            return self.log_text.yview()[1] >= 0.999
        except tk.TclError:
            return True

    def _trim_log(self) -> None:
        text = self.log_text
        line_count = int(text.index("end-1c").split(".")[0])
        if line_count > AUTOMATION_LOG_MAX_LINES:
            excess = line_count - (AUTOMATION_LOG_MAX_LINES - AUTOMATION_LOG_TRIM_LINES)
            text.delete("1.0", f"{excess + 1}.0")
        content_length = len(text.get("1.0", "end-1c"))
        while content_length > AUTOMATION_LOG_MAX_CHARS:
            remove_lines = max(1, (content_length - AUTOMATION_LOG_MAX_CHARS) // 200)
            text.delete("1.0", f"{remove_lines + 1}.0")
            content_length = len(text.get("1.0", "end-1c"))

    def _clear_log(self) -> None:
        if self.closed:
            return
        try:
            self.log_text.configure(state="normal")
            self.log_text.delete("1.0", "end")
            self.log_text.configure(state="disabled")
        except tk.TclError:
            return
        self.reported_dropped_lines = self.runner.dropped_output_lines

    # ----- 关闭 -----

    def close(self, *, force: bool = False) -> None:
        if self.closed:
            return
        if self.runner.running and not force:
            if not messagebox.askyesno(
                "脚本仍在运行",
                "自动化脚本仍在运行，停止脚本并关闭窗口？",
                parent=self.window,
            ):
                return
        self.closed = True
        for job in (self.poll_job, self.device_refresh_job):
            if job:
                try:
                    self.window.after_cancel(job)
                except tk.TclError:
                    pass
        self.poll_job = None
        self.device_refresh_job = None
        try:
            self.runner.close()
        except Exception:
            pass
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        if self.app.automation_console is self:
            self.app.automation_console = None


class IPhoneMediaApp:
    CARD_MIN_WIDTH = 128
    CARD_MAX_WIDTH = 158
    CARD_GAP = 8

    def __init__(self, root: tk.Tk, provider: MediaProvider | None = None, *, auto_refresh: bool = True) -> None:
        self.root = root
        self.started_at = time.monotonic()
        self.provider: MediaProvider = provider or build_provider()
        self.force_progressive_refresh = False
        self.current_device_key: str | None = None
        self.device_view_states: dict[str, DeviceViewState] = {}
        self.device_selector_buttons: dict[str, tk.Button] = {}
        self.device_selector_signature: tuple | None = None
        self.closed = False
        self.memory_diagnostics: MemoryDiagnostics | None = None
        self.ui_callbacks: queue.Queue[Callable[[], None]] = queue.Queue()
        self.ui_queue_job: str | None = None
        self.items: list[MediaItem] = []
        self.filtered_items: list[MediaItem] = []
        self.selected_id: str | None = None
        self.cards: list[MediaCard] = []
        self.layout_job: str | None = None
        self.scroll_update_job: str | None = None
        self.pending_scroll_fraction: float | None = None
        self.pending_scroll_pixels = 0.0
        self.thumbnail_job: str | None = None
        self.thumbnail_loading = False
        self.thumbnail_ready_ids: set[str] = set()
        self.thumbnail_failed_ids: set[str] = set()
        self.thumbnail_retry_after: dict[str, float] = {}
        self.recent_image_cache_job: str | None = None
        self.recent_image_cache_running = False
        self.recent_image_cache_queue: list[MediaItem] = []
        self.preview_window: ImagePreviewWindow | None = None
        self.automation_console: AutomationConsoleWindow | None = None
        self.automation_script_path: Path | None = None
        self.automation_browse_directory = Path.home()
        self.device_poll_job: str | None = None
        self.device_polling = False
        self.last_device_connected: bool | None = None
        self.device_detection_misses = 0
        self.device_last_seen_at: float | None = None
        self.last_media_refresh_started_at: float | None = None
        self.last_media_refresh_finished_at: float | None = None
        self.media_refresh_samples: deque[float] = deque(maxlen=512)
        self.media_refresh_metrics_started_at = self.started_at
        self.media_refresh_failures = 0
        self.first_media_logged = False
        self.first_device_logged = False
        self.device_generation = 0
        self.last_columns = 0
        self.last_card_width = 0
        self.loading = False
        self.copying = False
        self.device_message_var = tk.StringVar(master=root, value="")
        self.message_down_at_end_armed = False
        self.message_text_trace = self.device_message_var.trace_add(
            "write",
            self._on_message_text_changed,
        )
        self.message_request_running = False
        self.installing_apk = False
        self.apk_install_target_key: str | None = None
        self.apk_drop_available = False
        self.apk_drop_hint_visible = False
        self.apk_drop_highlighted = False
        self.toast_job: str | None = None
        self.toast_label: tk.Label | None = None
        self.app_icon_photo: ImageTk.PhotoImage | None = None
        self.header_icon_photo: ImageTk.PhotoImage | None = None
        self.empty_message = "请通过 USB 连接并解锁手机，程序会在 3 秒内自动读取。"

        root.title(f"{APP_NAME} · {APP_VERSION}")
        root.geometry("1240x800")
        root.minsize(980, 680)
        root.configure(bg=BG)
        self._configure_window_icon()

        self._configure_styles()
        self._build_layout()
        self._update_message_controls()
        self._configure_apk_drop()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.bind("<Command-c>", self._handle_root_copy)
        self.root.bind("<Command-C>", self._handle_root_copy)
        self.root.bind("<Control-c>", self._handle_root_copy)
        self.root.bind("<Control-C>", self._handle_root_copy)
        self.root.bind(
            "<Left>",
            lambda event: self._handle_card_selection_key(event, -1),
        )
        self.root.bind(
            "<Right>",
            lambda event: self._handle_card_selection_key(event, 1),
        )
        self.root.bind("<Up>", self._handle_media_focus_up)
        self.ui_queue_job = self.root.after(16, self._drain_ui_callbacks)
        if auto_refresh:
            self.device_poll_job = self.root.after(150, self._poll_device)
        try:
            self.memory_diagnostics = MemoryDiagnostics(
                self._memory_diagnostic_state,
                interval_seconds=5,
            )
            self.memory_diagnostics.start()
            self.memory_diagnostics.event("app_started", version=APP_VERSION)
            print(f"内存诊断日志：{self.memory_diagnostics.log_path}", file=sys.stderr)
        except Exception as exc:
            self.memory_diagnostics = None
            print(f"无法启动内存诊断日志：{exc}", file=sys.stderr)
        self._log_memory_event(
            "startup_ready",
            elapsed_ms=round((time.monotonic() - self.started_at) * 1000),
        )

    def _configure_window_icon(self) -> None:
        icon_path = find_app_icon()
        if icon_path is None:
            return
        try:
            with Image.open(icon_path) as source:
                icon_image = source.convert("RGBA")
            try:
                alpha_bounds = icon_image.getchannel("A").getbbox()
                header_source = icon_image.crop(alpha_bounds) if alpha_bounds else icon_image.copy()
                try:
                    header_source.thumbnail(
                        (HEADER_ICON_CONTENT_SIZE, HEADER_ICON_CONTENT_SIZE),
                        Image.Resampling.LANCZOS,
                    )
                    header_canvas = Image.new(
                        "RGB",
                        (HEADER_ICON_SIZE, HEADER_ICON_SIZE),
                        (255, 255, 255),
                    )
                    try:
                        offset = (
                            (HEADER_ICON_SIZE - header_source.width) // 2,
                            (HEADER_ICON_SIZE - header_source.height) // 2,
                        )
                        header_canvas.paste(header_source, offset, header_source)
                        sharpened_header = header_canvas.filter(
                            ImageFilter.UnsharpMask(radius=0.6, percent=160, threshold=2)
                        )
                        try:
                            self.header_icon_photo = ImageTk.PhotoImage(
                                sharpened_header,
                                master=self.root,
                            )
                        finally:
                            sharpened_header.close()
                    finally:
                        header_canvas.close()
                finally:
                    header_source.close()

                icon_image.thumbnail((256, 256), Image.Resampling.LANCZOS)
                self.app_icon_photo = ImageTk.PhotoImage(
                    icon_image,
                    master=self.root,
                )
            finally:
                icon_image.close()
            self.root.iconphoto(True, self.app_icon_photo)
        except (OSError, RuntimeError, tk.TclError, ValueError) as exc:
            self.app_icon_photo = None
            self.header_icon_photo = None
            print(f"无法加载项目图标：{exc}", file=sys.stderr)

    def _post_to_ui(self, callback: Callable[[], None]) -> bool:
        if self.closed:
            return False
        self.ui_callbacks.put(callback)
        return True

    def _memory_diagnostic_state(self) -> dict:
        preview = self.preview_window
        preview_source = (
            preview.source_image
            if preview is not None and not preview.closed
            else None
        )
        child_pids: dict[str, int] = {}
        audio_process = preview.audio_process if preview is not None else None
        if audio_process is not None and audio_process.poll() is None:
            child_pids["audio"] = audio_process.pid
        console = self.automation_console
        automation_runner = (
            console.runner if console is not None and not console.closed else None
        )
        if automation_runner is not None and automation_runner.running:
            automation_pid = automation_runner.process_id
            if automation_pid:
                child_pids["automation"] = automation_pid

        return {
            "closed": self.closed,
            "device_connected": self.last_device_connected,
            "connected_device_count": len(self.provider.connected_devices()),
            "active_device_key": self.current_device_key,
            "device_detection_misses": self.device_detection_misses,
            "device_last_seen_seconds_ago": (
                round(time.monotonic() - self.device_last_seen_at, 1)
                if self.device_last_seen_at is not None
                else None
            ),
            "device_generation": self.device_generation,
            "items": len(self.items),
            "filtered_items": len(self.filtered_items),
            "cards": len(self.cards),
            "selected": self.selected_id is not None,
            "loading": self.loading,
            "copying": self.copying,
            "message_request_running": self.message_request_running,
            "installing_apk": self.installing_apk,
            "automation_console_open": automation_runner is not None,
            "automation_script_running": (
                automation_runner is not None and automation_runner.running
            ),
            "thumbnail_loading": self.thumbnail_loading,
            "thumbnail_ready": len(self.thumbnail_ready_ids),
            "thumbnail_photos": sum(card.photo is not None for card in self.cards),
            "recent_image_cache_running": self.recent_image_cache_running,
            "recent_image_cache_queued": len(self.recent_image_cache_queue),
            "ui_queue_size": self.ui_callbacks.qsize(),
            "preview_open": preview is not None and not preview.closed,
            "preview_kind": (
                preview.media_kind
                if preview is not None and not preview.closed
                else None
            ),
            "preview_dimensions": preview_source.size if preview_source is not None else None,
            "preview_load_running": (
                preview.load_worker_running
                if preview is not None and not preview.closed
                else False
            ),
            "video_playing": (
                preview.video_playing
                if preview is not None and not preview.closed
                else False
            ),
            "thread_count": len(threading.enumerate()),
            "child_pids": child_pids,
        }

    def _log_memory_event(self, name: str, **fields) -> None:
        diagnostics = self.memory_diagnostics
        if diagnostics is not None:
            diagnostics.event(name, **fields)

    def _record_media_refresh_metrics(self, elapsed_ms: float, success: bool) -> None:
        """每 60 秒汇总一次媒体刷新耗时，避免每 3 秒写一行撑大 memory.jsonl。"""
        self.media_refresh_samples.append(max(0.0, float(elapsed_ms)))
        if not success:
            self.media_refresh_failures += 1
        now = time.monotonic()
        if now - self.media_refresh_metrics_started_at < 60.0:
            return
        values = sorted(self.media_refresh_samples)
        count = len(values)
        self._log_memory_event(
            "media_refresh_metrics",
            count=count,
            avg_ms=round(sum(values) / count),
            p95_ms=round(values[min(count - 1, int(round((count - 1) * 0.95)))]),
            max_ms=round(values[-1]),
            failures=self.media_refresh_failures,
            window_seconds=60,
        )
        self.media_refresh_samples.clear()
        self.media_refresh_failures = 0
        self.media_refresh_metrics_started_at = now

    def _drain_ui_callbacks(self) -> None:
        self.ui_queue_job = None
        if self.closed:
            self._clear_ui_callbacks()
            return
        for _ in range(64):
            try:
                callback = self.ui_callbacks.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except tk.TclError:
                pass
            except Exception as exc:
                logging.getLogger("phone_media.startup").error(
                    "UI callback failed: %s\n%s", type(exc).__name__,
                    "".join(traceback.format_tb(exc.__traceback__)),
                )
        if not self.closed:
            self.ui_queue_job = self.root.after(16, self._drain_ui_callbacks)

    def _clear_ui_callbacks(self) -> None:
        while True:
            try:
                self.ui_callbacks.get_nowait()
            except queue.Empty:
                return

    def _configure_styles(self) -> None:
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Vertical.TScrollbar", background="#CDD5DF", troughcolor=BG, bordercolor=BG, arrowcolor=MUTED)
        style.configure("TProgressbar", background=PRIMARY, troughcolor="#E5E7EB", borderwidth=0)
        style.layout(
            "Media.Vertical.TScrollbar",
            [
                (
                    "Vertical.Scrollbar.trough",
                    {
                        "sticky": "ns",
                        "children": [
                            (
                                "Vertical.Scrollbar.thumb",
                                {"expand": "1", "sticky": "nswe"},
                            ),
                        ],
                    },
                ),
            ],
        )
        style.configure(
            "Media.Vertical.TScrollbar",
            width=10,
            background="#CBD5E1",
            troughcolor=BG,
            bordercolor=BG,
            lightcolor="#CBD5E1",
            darkcolor="#CBD5E1",
            relief="flat",
            borderwidth=0,
        )
        style.map(
            "Media.Vertical.TScrollbar",
            background=[("pressed", "#64748B"), ("active", "#94A3B8")],
            lightcolor=[("pressed", "#64748B"), ("active", "#94A3B8")],
            darkcolor=[("pressed", "#64748B"), ("active", "#94A3B8")],
        )
        style.layout(
            "Message.TButton",
            [
                (
                    "Button.border",
                    {
                        "sticky": "nswe",
                        "border": "1",
                        "children": [
                            (
                                "Button.padding",
                                {
                                    "sticky": "nswe",
                                    "children": [
                                        ("Button.label", {"sticky": "nswe"}),
                                    ],
                                },
                            ),
                        ],
                    },
                ),
            ],
        )
        style.configure(
            "Message.TButton",
            background=PANEL,
            foreground=TEXT,
            bordercolor="#D1D5DB",
            lightcolor="#D1D5DB",
            darkcolor="#D1D5DB",
            relief="flat",
            borderwidth=1,
            padding=(12, 5),
            anchor="center",
            font=ui_font(9, "bold"),
        )
        style.map(
            "Message.TButton",
            background=[
                ("disabled", "#F9FAFB"),
                ("pressed", "#EEF2F7"),
                ("active", "#F8FAFC"),
            ],
            foreground=[("disabled", SUBTLE), ("!disabled", TEXT)],
            bordercolor=[
                ("disabled", BORDER),
                ("pressed", "#BFC7D1"),
                ("active", "#CBD5E1"),
            ],
        )

    def _build_layout(self) -> None:
        self._build_topbar()

        self.body = tk.Frame(self.root, bg=BG)
        self.body.pack(fill="both", expand=True)

        self.sidebar = tk.Frame(self.body, bg=PANEL, width=244, highlightbackground=BORDER, highlightthickness=1)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self._build_sidebar()

        self.main = tk.Frame(self.body, bg=BG)
        self.main.pack(side="left", fill="both", expand=True)
        self._build_main()

        self.status = tk.Label(
            self.root,
            text="准备就绪",
            bg="#F9FAFB",
            fg=MUTED,
            font=ui_font(9),
            anchor="w",
            padx=16,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        self.status.pack(side="bottom", fill="x", ipady=5)

    def _build_topbar(self) -> None:
        top = tk.Frame(self.root, bg=PANEL, height=66, highlightbackground=BORDER, highlightthickness=1)
        top.pack(fill="x")
        top.pack_propagate(False)

        if self.header_icon_photo is not None:
            logo = tk.Label(
                top,
                image=self.header_icon_photo,
                bg=PANEL,
                borderwidth=0,
                highlightthickness=0,
            )
            logo.pack(side="left", padx=(6, 0))
        else:
            logo = tk.Canvas(top, bg=PANEL, width=38, height=38, highlightthickness=0)
            logo.pack(side="left", padx=(18, 10))
            logo.create_round_rectangle = lambda x1, y1, x2, y2, radius, **kwargs: logo.create_polygon(
                x1 + radius, y1, x2 - radius, y1, x2, y1 + radius, x2, y2 - radius,
                x2 - radius, y2, x1 + radius, y2, x1, y2 - radius, x1, y1 + radius,
                smooth=True, **kwargs
            )
            logo.create_round_rectangle(2, 2, 36, 36, 9, fill=PRIMARY, outline="")
            logo.create_rectangle(12, 8, 26, 30, fill="white", outline="")
            logo.create_rectangle(14, 11, 24, 26, fill=PRIMARY_SOFT, outline="")
            logo.create_oval(17, 27, 21, 31, fill=PRIMARY, outline="")

        title_box = tk.Frame(top, bg=PANEL)
        title_box.pack(side="left", pady=9)
        tk.Label(title_box, text=APP_NAME, bg=PANEL, fg=TEXT, font=ui_font(15, "bold")).pack(anchor="w")
        tk.Label(title_box, text="安全读取 iPhone、Android 与鸿蒙本地媒体", bg=PANEL, fg=MUTED, font=ui_font(9)).pack(anchor="w")

        badge = tk.Label(top, text="USB 真机 · iPhone / Android / HarmonyOS", bg="#ECFDF5", fg="#047857", font=ui_font(9, "bold"), padx=10, pady=4)
        badge.pack(side="left", padx=14)

        self.automation_button = ttk.Button(
            top,
            text="自动化脚本",
            command=self.open_automation_console,
            style="Message.TButton",
            takefocus=False,
            cursor="pointinghand" if platform.system() == "Darwin" else "hand2",
        )
        self.automation_button.pack(side="right", padx=(0, 16))

    def _build_sidebar(self) -> None:
        self.device_section_label = tk.Label(
            self.sidebar,
            text="设备",
            bg=PANEL,
            fg=SUBTLE,
            font=ui_font(9, "bold"),
            anchor="w",
        )
        self.device_section_label.pack(fill="x", padx=18, pady=(20, 8))

        self.device_list_frame = tk.Frame(self.sidebar, bg=PANEL)
        self.device_list_frame.pack(fill="x", padx=14)
        device = tk.Frame(
            self.device_list_frame,
            bg=PRIMARY_SOFT,
            highlightbackground="#BFDBFE",
            highlightthickness=1,
        )
        device.pack(fill="x")
        self.active_device_card = device
        device_top = tk.Frame(device, bg=PRIMARY_SOFT)
        device_top.pack(fill="x", padx=12, pady=(12, 4))
        tk.Label(device_top, text="●", bg=PRIMARY_SOFT, fg=SUCCESS, font=ui_font(10)).pack(side="left")
        self.device_name = tk.Label(device_top, text=self.provider.name, bg=PRIMARY_SOFT, fg=TEXT, font=ui_font(11, "bold"), anchor="w")
        self.device_name.pack(side="left", padx=6)
        self.device_detail = tk.Label(device, text=self.provider.detail, bg=PRIMARY_SOFT, fg=MUTED, font=ui_font(8), anchor="w")
        self.device_detail.pack(fill="x", padx=12)

        self.device_status = tk.Label(
            device,
            text="等待读取真实媒体",
            bg=PRIMARY_SOFT,
            fg=PRIMARY,
            font=ui_font(8, "bold"),
            anchor="w",
        )
        self.device_status.pack(fill="x", padx=12, pady=(12, 12))

        self.apk_drop_hint = tk.Label(
            device,
            text="↓  拖入 APK 安装到此设备",
            bg="#DBEAFE",
            fg=PRIMARY,
            font=ui_font(8, "bold"),
            anchor="center",
            padx=8,
            pady=7,
        )

        self.device_switch_frame = tk.Frame(self.device_list_frame, bg=PANEL)

    def _build_main(self) -> None:
        message_panel = tk.Frame(
            self.main,
            bg=PANEL,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        message_panel.pack(fill="x", padx=28, pady=(24, 12))
        tk.Label(
            message_panel,
            text="传输文字",
            bg=PANEL,
            fg=TEXT,
            font=ui_font(9, "bold"),
        ).pack(side="left", padx=(12, 8), pady=10)
        self.message_send_button = self._message_button(
            message_panel,
            "发送",
            self.send_device_message,
        )
        self.message_send_button.pack(side="right", padx=(6, 10), pady=7)
        self.message_fetch_button = self._message_button(
            message_panel,
            "获取",
            self.fetch_device_message,
        )
        self.message_fetch_button.pack(side="right", padx=(6, 0), pady=7)
        self.message_entry = tk.Entry(
            message_panel,
            textvariable=self.device_message_var,
            bg="#FFFFFF",
            fg=TEXT,
            disabledbackground="#F3F4F6",
            disabledforeground=SUBTLE,
            insertbackground=TEXT,
            relief="flat",
            highlightbackground="#D1D5DB",
            highlightcolor=PRIMARY,
            highlightthickness=1,
            font=ui_font(10),
        )
        self.message_entry.pack(
            side="left",
            fill="x",
            expand=True,
            padx=(0, 2),
            pady=8,
            ipady=5,
        )
        self.message_entry.bind("<Return>", self.send_device_message)
        self.message_entry.bind("<Up>", self._move_message_cursor_to_start)
        self.message_entry.bind("<Down>", self._move_message_cursor_to_end_or_media)
        self.message_entry.bind("<FocusIn>", self._on_message_entry_focus)
        self.message_entry.bind(
            "<Button-1>",
            self._reset_message_down_navigation,
            add="+",
        )
        self.message_entry.bind(
            "<KeyPress>",
            self._on_message_entry_keypress,
            add="+",
        )

        heading = tk.Frame(self.main, bg=BG)
        heading.pack(fill="x", padx=28, pady=(0, 14))

        heading_left = tk.Frame(heading, bg=BG)
        heading_left.pack(side="left")
        self.heading_title = tk.Label(heading_left, text="最近项目", bg=BG, fg=TEXT, font=ui_font(21, "bold"), anchor="w")
        self.heading_title.pack(anchor="w")
        self.heading_meta = tk.Label(heading_left, text="正在读取媒体…", bg=BG, fg=MUTED, font=ui_font(9), anchor="w")
        self.heading_meta.pack(anchor="w", pady=(3, 0))

        toolbar = tk.Frame(self.main, bg=BG)
        toolbar.pack(fill="x", padx=28, pady=(0, 12))
        self.selection_label = tk.Label(toolbar, text="未选择项目", bg=BG, fg=MUTED, font=ui_font(9), anchor="w")
        self.selection_label.pack(side="left")

        grid_panel = tk.Frame(self.main, bg=BG)
        grid_panel.pack(fill="both", expand=True, padx=(28, 15), pady=(0, 12))

        self.canvas = tk.Canvas(
            grid_panel,
            bg=BG,
            highlightthickness=0,
            takefocus=True,
            yscrollincrement=FILE_SCROLL_INCREMENT,
        )
        self.media_scrollbar = ttk.Scrollbar(
            grid_panel,
            orient="vertical",
            command=self._scroll_canvas,
            style="Media.Vertical.TScrollbar",
            takefocus=False,
        )
        self.canvas.configure(yscrollcommand=self.media_scrollbar.set)
        self.media_scrollbar.pack(side="right", fill="y", padx=(8, 0))
        self.canvas.pack(side="left", fill="both", expand=True)

        self.grid_frame = tk.Frame(self.canvas, bg=BG)
        self.canvas_window = self.canvas.create_window((0, 0), window=self.grid_frame, anchor="nw")
        self.grid_frame.bind("<Configure>", self._on_grid_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.canvas.bind_all("<Button-4>", self._on_mousewheel, add="+")
        self.canvas.bind_all("<Button-5>", self._on_mousewheel, add="+")

        self.empty_state = tk.Frame(self.grid_frame, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        self.empty_title = tk.Label(self.empty_state, text="等待手机", bg=PANEL, fg=TEXT, font=ui_font(15, "bold"))
        self.empty_title.pack(pady=(50, 8))
        self.empty_detail = tk.Label(self.empty_state, text=self.empty_message, bg=PANEL, fg=MUTED, font=ui_font(10))
        self.empty_detail.pack(pady=(0, 50))

    def _handle_root_copy(self, event) -> str | None:
        if getattr(event, "widget", None) is self.message_entry:
            return None
        return self.copy_selected_media(event)

    def _handle_card_selection_key(self, event, direction: int) -> str | None:
        if getattr(event, "widget", None) is self.message_entry:
            return None
        return self.move_card_selection(direction)

    def _handle_media_focus_up(self, event) -> str | None:
        if getattr(event, "widget", None) is self.message_entry:
            return None
        if self.root.focus_get() is not self.canvas or not self.filtered_items:
            return None
        if self.selected_id != self.filtered_items[0].id:
            return None
        if self._focus_message_entry_at_end():
            return "break"
        return None

    def focus_media_grid(self) -> None:
        if self.closed or not self.canvas.winfo_exists():
            return
        try:
            self.canvas.focus_set()
        except tk.TclError:
            pass

    def _move_message_cursor_to_start(self, _event=None) -> str:
        self.message_down_at_end_armed = False
        self.message_entry.selection_clear()
        self.message_entry.icursor(0)
        self.message_entry.xview_moveto(0.0)
        return "break"

    def _move_message_cursor_to_end_or_media(self, _event=None) -> str:
        self.message_entry.selection_clear()
        end_index = self.message_entry.index(tk.END)
        insert_index = self.message_entry.index(tk.INSERT)
        if insert_index != end_index or not self.message_down_at_end_armed:
            self.message_entry.icursor(tk.END)
            self.message_entry.xview_moveto(1.0)
            self.message_down_at_end_armed = True
            return "break"
        if self._focus_first_media_from_message():
            self.message_down_at_end_armed = False
        return "break"

    def _focus_first_media_from_message(self) -> bool:
        if not self.filtered_items or not self.cards:
            return False
        first_id = self.filtered_items[0].id
        self.focus_media_grid()
        self.set_selected(first_id, True)
        self._scroll_card_into_view(first_id)
        return True

    def _focus_message_entry_at_end(self) -> bool:
        if str(self.message_entry.cget("state")) != "normal":
            return False
        self.message_entry.focus_set()
        self.message_entry.selection_clear()
        self.message_entry.icursor(tk.END)
        self.message_entry.xview_moveto(1.0)
        self.message_down_at_end_armed = False
        return True

    def _on_message_entry_focus(self, _event=None) -> None:
        self.message_down_at_end_armed = False
        if self.selected_id is not None:
            self.clear_selection()

    def _reset_message_down_navigation(self, _event=None) -> None:
        self.message_down_at_end_armed = False

    def _on_message_entry_keypress(self, event) -> None:
        if getattr(event, "keysym", "") != "Down":
            self.message_down_at_end_armed = False

    def _on_message_text_changed(self, *_args) -> None:
        self.message_down_at_end_armed = False

    def _current_message_target(self) -> tuple[str, str, str] | None:
        device_key = self.current_device_key
        device_id = self.provider.active_device_identifier()
        if not device_key or not device_id:
            return None
        return device_key, device_id, self.provider.name

    def _update_message_controls(self) -> None:
        available = self._current_message_target() is not None
        controls_state = (
            "normal"
            if available and not self.message_request_running
            else "disabled"
        )
        entry_state = "normal" if available else "disabled"
        if self.message_request_running:
            entry_state = "disabled"
        self.message_entry.configure(state=entry_state)
        self.message_send_button.configure(state=controls_state)
        self.message_fetch_button.configure(state=controls_state)

    def send_device_message(self, _event=None) -> str:
        if self.message_request_running:
            self._show_toast("文字请求正在进行，请稍候")
            return "break"
        message = self.device_message_var.get()
        if not message.strip():
            self._show_toast("请输入要发送的文案")
            return "break"
        if len(message.encode("utf-8")) > MAX_DEVICE_MESSAGE_BYTES:
            self._show_toast("文案超过 64 KB，未发送", duration=2600)
            return "break"
        self._start_device_message_request("send", message)
        return "break"

    def fetch_device_message(self) -> str:
        if self.message_request_running:
            self._show_toast("文字请求正在进行，请稍候")
            return "break"
        self._start_device_message_request("fetch", None)
        return "break"

    def _start_device_message_request(
        self,
        action: str,
        message: str | None,
    ) -> None:
        target = self._current_message_target()
        if target is None:
            self._show_toast("请先连接并选择手机")
            return
        target_key, device_id, device_name = target
        self.message_request_running = True
        self._save_current_device_view()
        self._update_message_controls()
        action_label = "发送" if action == "send" else "获取"
        self.set_status(f"正在为 {device_name}{action_label}文字…")
        self._show_toast(f"正在{action_label}文字…", duration=4000)
        self._log_memory_event(
            "device_message_request_started",
            action=action,
        )

        def worker() -> None:
            try:
                result = request_device_message(
                    device_id,
                    message if action == "send" else None,
                )
                error = None
            except Exception as exc:
                result = ""
                error = str(exc)
            if not self._post_to_ui(
                lambda: self._finish_device_message_request(
                    action,
                    target_key,
                    device_name,
                    result,
                    error,
                )
            ):
                self.message_request_running = False

        threading.Thread(
            target=worker,
            daemon=True,
            name="device-message-request",
        ).start()

    def _finish_device_message_request(
        self,
        action: str,
        target_key: str,
        device_name: str,
        result: str,
        error: str | None,
    ) -> None:
        self.message_request_running = False
        if self.closed:
            return
        self._update_message_controls()
        self._log_memory_event(
            "device_message_request_finished",
            action=action,
            success=error is None,
        )
        if error:
            action_label = "发送" if action == "send" else "获取"
            self.set_status(f"{device_name} 文字{action_label}失败：{error}")
            messagebox.showerror(
                f"文字{action_label}失败",
                error,
                parent=self.root,
            )
            return
        if action == "fetch":
            state = self.device_view_states.get(target_key)
            if state is not None:
                state.message_text = result
            if target_key == self.current_device_key:
                self.device_message_var.set(result)
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(result)
                self.root.update_idletasks()
            except (tk.TclError, RuntimeError) as exc:
                self._log_memory_event("device_message_clipboard_copy_failed")
                self.set_status(
                    f"已获取 {device_name} 的文字，但自动复制失败：{exc}"
                )
                self._show_toast("文字已获取，自动复制失败", duration=2600)
            else:
                self.set_status(f"已获取并复制 {device_name} 的文字")
                self._show_toast("文字已获取并复制")
        else:
            self.set_status(f"已发送 {device_name} 的文字")
            self._show_toast("文字已发送")

    def _configure_apk_drop(self) -> None:
        if TkinterDnD is None or not hasattr(self.root, "drop_target_register"):
            return
        try:
            self.root.drop_target_register(DND_FILES)
            self.root.dnd_bind("<<DropEnter>>", self._on_apk_drag_enter)
            self.root.dnd_bind("<<DropPosition>>", self._on_apk_drag_position)
            self.root.dnd_bind("<<DropLeave>>", self._on_apk_drag_leave)
            self.root.dnd_bind("<<Drop>>", self._on_apk_drop)
        except (tk.TclError, RuntimeError) as exc:
            print(f"无法启用 APK 文件拖放：{exc}", file=sys.stderr)
            return
        self.apk_drop_available = True
        self._update_apk_drop_hint()

    def _update_apk_drop_hint(self) -> None:
        visible = self.apk_drop_available and self.provider.supports_apk_install()
        if visible:
            if not self.apk_drop_hint_visible:
                self.apk_drop_hint.pack(
                    fill="x",
                    padx=12,
                    pady=(0, 12),
                )
                self.apk_drop_hint_visible = True
            if self.installing_apk:
                text = (
                    "正在安装 APK…"
                    if self.current_device_key == self.apk_install_target_key
                    else "另一台设备正在安装 APK…"
                )
                self.apk_drop_hint.configure(
                    text=text,
                    bg="#FEF3C7",
                    fg="#B45309",
                )
            elif not self.apk_drop_highlighted:
                self.apk_drop_hint.configure(
                    text="↓  拖入 APK 安装到此设备",
                    bg="#DBEAFE",
                    fg=PRIMARY,
                )
        elif self.apk_drop_hint_visible:
            self.apk_drop_hint.pack_forget()
            self.apk_drop_hint_visible = False

    def _set_apk_drop_highlight(self, active: bool) -> None:
        self.apk_drop_highlighted = active
        if not self.apk_drop_hint_visible:
            return
        if active:
            self.active_device_card.configure(highlightbackground=PRIMARY)
            self.apk_drop_hint.configure(
                text="松开即可安装到当前 Android",
                bg=PRIMARY,
                fg="white",
            )
        else:
            self.active_device_card.configure(highlightbackground="#BFDBFE")
            self._update_apk_drop_hint()

    def _on_apk_drag_enter(self, _event) -> str:
        if self.installing_apk or not self.provider.supports_apk_install():
            return REFUSE_DROP
        self._set_apk_drop_highlight(True)
        return COPY

    def _on_apk_drag_position(self, _event) -> str:
        if self.installing_apk or not self.provider.supports_apk_install():
            self._set_apk_drop_highlight(False)
            return REFUSE_DROP
        self._set_apk_drop_highlight(True)
        return COPY

    def _on_apk_drag_leave(self, _event) -> str:
        self._set_apk_drop_highlight(False)
        return COPY

    def _drop_file_paths(self, raw_data: object) -> list[Path]:
        try:
            values = self.root.tk.splitlist(str(raw_data or ""))
        except tk.TclError:
            values = (str(raw_data or ""),)
        paths: list[Path] = []
        for raw_value in values:
            value = str(raw_value).strip()
            if not value:
                continue
            parsed = urlparse(value)
            if parsed.scheme.lower() == "file":
                decoded_path = unquote(parsed.path)
                if platform.system() == "Windows" and re.match(
                    r"^/[A-Za-z]:", decoded_path
                ):
                    decoded_path = decoded_path[1:]
                if parsed.netloc:
                    decoded_path = f"//{parsed.netloc}{decoded_path}"
                value = decoded_path
            paths.append(Path(value).expanduser())
        return paths

    def _on_apk_drop(self, event) -> str:
        self._set_apk_drop_highlight(False)
        if self.installing_apk:
            self._show_toast("已有 APK 正在安装，请稍候")
            return REFUSE_DROP
        if not self.provider.supports_apk_install() or not self.current_device_key:
            self._show_toast("请先选择已授权的 Android 设备")
            return REFUSE_DROP

        paths = self._drop_file_paths(getattr(event, "data", ""))
        if len(paths) != 1:
            self._show_toast("一次只能拖入一个 APK 安装包")
            return REFUSE_DROP
        apk_path = paths[0]
        if not apk_path.is_file() or apk_path.suffix.lower() != ".apk":
            self._show_toast("只支持拖入 .apk 安装包")
            return REFUSE_DROP
        self._start_apk_install(apk_path)
        return COPY

    def _start_apk_install(self, apk_path: Path) -> None:
        if self.installing_apk or not self.current_device_key:
            return
        target_device_key = self.current_device_key
        target_device_name = self.provider.name
        self.installing_apk = True
        self.apk_install_target_key = target_device_key
        self._update_apk_drop_hint()
        self.device_status.configure(text="正在安装 APK…", fg="#B45309")
        self.set_status(f"正在将 {apk_path.name} 安装到 {target_device_name}…")
        self._show_toast("正在通过 ADB 安装 APK…", duration=5000)
        try:
            apk_size = apk_path.stat().st_size
        except OSError:
            apk_size = 0
        self._log_memory_event("apk_install_started", apk_size_bytes=apk_size)

        def worker() -> None:
            try:
                self.provider.install_apk(
                    apk_path,
                    device_key=target_device_key,
                )
                error = None
            except Exception as exc:
                error = str(exc)
            self._post_to_ui(
                lambda: self._finish_apk_install(
                    target_device_key,
                    target_device_name,
                    error,
                )
            )

        threading.Thread(
            target=worker,
            daemon=True,
            name="android-apk-installer",
        ).start()

    def _finish_apk_install(
        self,
        target_device_key: str,
        target_device_name: str,
        error: str | None,
    ) -> None:
        self.installing_apk = False
        self.apk_install_target_key = None
        if self.closed:
            return
        self._update_apk_drop_hint()
        self._log_memory_event("apk_install_finished", success=error is None)
        if error:
            if target_device_key == self.current_device_key:
                self.device_status.configure(text="APK 安装失败", fg="#DC2626")
            self.set_status(f"{target_device_name} 的 APK 安装失败：{error}")
            messagebox.showerror(
                "APK 安装失败",
                f"{target_device_name}：{error}",
                parent=self.root,
            )
            return
        if target_device_key == self.current_device_key:
            self.device_status.configure(
                text=f"已读取 {len(self.items)} 个最近项目",
                fg=SUCCESS,
            )
        self.set_status(f"APK 已安装到 {target_device_name}")
        self._show_toast(f"APK 已安装到 {target_device_name}")

    def _message_button(
        self,
        master: tk.Misc,
        text: str,
        command,
    ) -> ttk.Button:
        return ttk.Button(
            master,
            text=text,
            command=command,
            style="Message.TButton",
            takefocus=False,
            width=6,
            cursor="pointinghand" if platform.system() == "Darwin" else "hand2",
        )

    def open_automation_console(self) -> None:
        if self.closed:
            return
        console = self.automation_console
        if console is None or console.closed:
            self.automation_console = AutomationConsoleWindow(self)
            return
        try:
            console.window.deiconify()
            console.window.lift()
            console.window.focus_force()
        except tk.TclError:
            self.automation_console = None

    def automation_target(self) -> AutomationDevice | None:
        """返回当前选中真机的脚本运行目标。

        只读取缓存的设备描述，不启动 adb/idevice 子进程，因此可以在每次界面
        刷新时安全调用。WPD 与 HarmonyOS 没有真实的脚本运行通道，返回 None。
        """
        key = self.current_device_key or self.provider.active_device_key()
        if not key:
            return None
        try:
            devices = self.provider.connected_devices()
        except Exception:
            return None
        descriptor = next((device for device in devices if device.key == key), None)
        if descriptor is None or descriptor.kind not in {"android", "iphone"}:
            return None
        if not descriptor.identifier:
            return None
        model = "android" if descriptor.kind == "android" else "ios"
        return AutomationDevice(model, descriptor.identifier, descriptor.name)

    def _render_device_selector(self) -> None:
        devices = self.provider.connected_devices()
        signature = tuple(
            (device.key, device.name, device.detail, device.key == self.current_device_key)
            for device in devices
        )
        if signature == self.device_selector_signature:
            return
        self.device_selector_signature = signature
        for child in self.device_switch_frame.winfo_children():
            child.destroy()
        self.device_selector_buttons.clear()
        self.device_section_label.configure(
            text=f"设备 · {len(devices)} 台" if devices else "设备"
        )

        other_devices = [
            device for device in devices if device.key != self.current_device_key
        ]
        if not other_devices:
            self.device_switch_frame.pack_forget()
            return

        self.device_switch_frame.pack(
            fill="x",
            pady=(6, 0),
        )
        for device in other_devices:
            button = tk.Button(
                self.device_switch_frame,
                text=f"○  {device.name}\n    {device.detail}",
                command=lambda key=device.key: self.select_connected_device(key),
                bg=PANEL,
                fg=TEXT,
                activebackground=PRIMARY_SOFT,
                activeforeground=PRIMARY,
                relief="flat",
                bd=0,
                highlightbackground=BORDER,
                highlightthickness=1,
                anchor="w",
                justify="left",
                font=ui_font(8),
                padx=10,
                pady=7,
            )
            button.pack(fill="x", pady=(0, 5))
            self.device_selector_buttons[device.key] = button

    def _save_current_device_view(self) -> None:
        if not self.current_device_key:
            return
        scroll_position = self.canvas.yview()[0] if self.cards else 0.0
        self.device_view_states[self.current_device_key] = DeviceViewState(
            items=list(self.items),
            selected_id=self.selected_id,
            scroll_position=scroll_position,
            message_text=self.device_message_var.get(),
            thumbnail_ready_ids=set(self.thumbnail_ready_ids),
            thumbnail_failed_ids=set(self.thumbnail_failed_ids),
            thumbnail_retry_after=dict(self.thumbnail_retry_after),
        )

    def select_connected_device(self, device_key: str) -> None:
        if device_key == self.current_device_key:
            return
        if not self.provider.select_device(device_key):
            self._show_toast("设备已断开，请重新连接")
            return
        self._activate_device_view(device_key, refresh=True)

    def _activate_device_view(self, device_key: str, *, refresh: bool) -> None:
        if device_key == self.current_device_key:
            return
        previous_key = self.current_device_key
        self._save_current_device_view()

        if self.preview_window is not None:
            if not self.preview_window.closed:
                self.preview_window.close()
            self.preview_window = None

        for attribute in (
            "layout_job",
            "scroll_update_job",
            "thumbnail_job",
            "recent_image_cache_job",
        ):
            job = getattr(self, attribute)
            if job:
                try:
                    self.root.after_cancel(job)
                except (tk.TclError, RuntimeError):
                    pass
                setattr(self, attribute, None)
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels = 0.0
        self.recent_image_cache_queue.clear()
        self.device_generation += 1
        self.loading = False
        self.thumbnail_loading = False
        self.last_media_refresh_started_at = None
        self.last_media_refresh_finished_at = None
        self.current_device_key = device_key
        self.force_progressive_refresh = isinstance(
            getattr(self.provider, "active", None), WpdMediaProvider
        )

        for card in self.cards:
            card.destroy()
        self.cards = []
        state = self.device_view_states.get(device_key)
        if state is None:
            self.items = []
            self.selected_id = None
            self.device_message_var.set("")
            self.thumbnail_ready_ids.clear()
            self.thumbnail_failed_ids.clear()
            self.thumbnail_retry_after.clear()
            scroll_position = 0.0
            device_provider = getattr(self.provider, "providers", {}).get(device_key)
            if isinstance(device_provider, WpdMediaProvider):
                self.items = device_provider.load_cached_media()
                if self.items:
                    self.selected_id = self.items[0].id
                    self.thumbnail_ready_ids = {
                        item.id for item in self.items
                        if item.thumbnail_path and item.thumbnail_path.is_file()
                    }
        else:
            self.items = list(state.items)
            self.selected_id = state.selected_id
            self.device_message_var.set(state.message_text)
            self.thumbnail_ready_ids = set(state.thumbnail_ready_ids)
            self.thumbnail_failed_ids = set(state.thumbnail_failed_ids)
            self.thumbnail_retry_after = dict(state.thumbnail_retry_after)
            scroll_position = state.scroll_position

        self.device_name.configure(text=self.provider.name)
        self.device_detail.configure(text=self.provider.detail)
        self._refresh_visible_items()
        self.canvas.yview_moveto(scroll_position)
        self._update_message_controls()
        self._update_apk_drop_hint()
        self.device_selector_signature = None
        self._render_device_selector()
        self._log_memory_event(
            "active_device_changed",
            previous_device=previous_key,
            active_device=device_key,
            restored_items=len(self.items),
        )
        if self.items:
            self.device_status.configure(
                text=(f"显示 {len(self.items)} 个本地缓存，正在后台刷新…"
                      if state is None and self.force_progressive_refresh
                      else f"已读取 {len(self.items)} 个最近项目"),
                fg=PRIMARY if state is None and self.force_progressive_refresh else SUCCESS,
            )
        else:
            self.device_status.configure(text="正在读取真实媒体…", fg=PRIMARY)
        if refresh:
            self.refresh_media(automatic=True)

    def _poll_device(self) -> None:
        self.device_poll_job = None
        if self.closed or self.device_polling:
            return
        self.device_polling = True
        started = time.monotonic()

        def worker() -> None:
            try:
                connected = self.provider.device_connected()
                error = None
            except Exception as exc:
                connected = False
                error = str(exc)
            elapsed_ms = (time.monotonic() - started) * 1000
            if not self._post_to_ui(
                lambda: self._finish_device_poll(connected, error, elapsed_ms)
            ):
                self.device_polling = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_device_poll(
        self,
        connected: bool,
        error: str | None = None,
        elapsed_ms: float = 0.0,
    ) -> None:
        self.device_polling = False
        if self.closed:
            return
        self._render_device_selector()
        active_key = self.provider.active_device_key()
        if connected and active_key and active_key != self.current_device_key:
            self._activate_device_view(active_key, refresh=False)
        previous = self.last_device_connected
        now = time.monotonic()
        if error:
            self._log_memory_event(
                "device_poll_error",
                previous_connected=previous,
                error_type=error.split(":", 1)[0][:80],
            )
            self.device_status.configure(text="设备检测暂时失败", fg="#D97706")
            self.set_status(error)
        elif connected:
            recovered_misses = self.device_detection_misses
            self.device_detection_misses = 0
            self.device_last_seen_at = now
            self.last_device_connected = True
            self._update_message_controls()
            self._update_apk_drop_hint()
            if previous is not True:
                self.device_generation += 1
                self._log_memory_event("device_connected")
                if not self.first_device_logged:
                    self._log_memory_event(
                        "startup_first_device",
                        elapsed_ms=round((now - self.started_at) * 1000),
                        poll_ms=round(elapsed_ms),
                    )
                    self.first_device_logged = True
            elif recovered_misses:
                self._log_memory_event(
                    "device_detection_recovered",
                    missed_polls=recovered_misses,
                )
            refresh_interval = self.provider.media_refresh_interval_seconds()
            refresh_due = media_refresh_due(
                now,
                refresh_interval,
                self.last_media_refresh_started_at,
                self.last_media_refresh_finished_at,
                after_completion=isinstance(
                    getattr(self.provider, "active", self.provider), WpdMediaProvider
                ),
            )
            if not self.loading and refresh_due:
                self.refresh_media(automatic=True)
        else:
            has_device_state = bool(
                self.items
                or self.cards
                or self.preview_window is not None
            )
            if previous is True:
                self.device_detection_misses += 1
                last_seen_at = self.device_last_seen_at or now
                missing_seconds = max(0.0, now - last_seen_at)
                if missing_seconds < DEVICE_DISCONNECT_GRACE_SECONDS:
                    self._log_memory_event(
                        "device_detection_miss",
                        missed_polls=self.device_detection_misses,
                        seconds_since_last_seen=round(missing_seconds, 1),
                        grace_seconds=DEVICE_DISCONNECT_GRACE_SECONDS,
                    )
                    self.device_status.configure(
                        text="设备响应有波动，正在重试…",
                        fg="#D97706",
                    )
                    self.set_status("手机暂时未响应，当前内容会保留并继续自动重试")
                else:
                    self.last_device_connected = False
                    self.device_detection_misses = 0
                    self._update_message_controls()
                    self._update_apk_drop_hint()
                    self._log_memory_event(
                        "device_disconnect_confirmed",
                        seconds_since_last_seen=round(missing_seconds, 1),
                    )
                    self._handle_device_disconnected()
            else:
                self.last_device_connected = False
                self.device_detection_misses = 0
                self._update_message_controls()
                self._update_apk_drop_hint()
                if previous is not False or has_device_state:
                    self._handle_device_disconnected()
        if not self.closed:
            self.device_poll_job = self.root.after(
                DEVICE_POLL_INTERVAL_MS,
                self._poll_device,
            )

    def _handle_device_disconnected(self) -> None:
        disconnected_key = self.current_device_key
        diagnostics = self.memory_diagnostics
        if diagnostics is not None:
            diagnostics.sample_once("before_device_disconnect")
        self._log_memory_event(
            "device_disconnected",
            previous_items=len(self.items),
            previous_cards=len(self.cards),
            preview_open=(
                self.preview_window is not None and not self.preview_window.closed
            ),
        )
        self.device_generation += 1
        self.loading = False
        self.thumbnail_loading = False
        self.last_media_refresh_started_at = None
        self.last_media_refresh_finished_at = None

        for attribute in (
            "layout_job",
            "scroll_update_job",
            "thumbnail_job",
            "recent_image_cache_job",
        ):
            job = getattr(self, attribute)
            if job:
                try:
                    self.root.after_cancel(job)
                except (tk.TclError, RuntimeError):
                    pass
                setattr(self, attribute, None)
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels = 0.0
        self.recent_image_cache_queue.clear()

        if self.preview_window is not None:
            if not self.preview_window.closed:
                self.preview_window.close()
            self.preview_window = None

        self.provider.reset_device_state()
        if disconnected_key:
            self.device_view_states.pop(disconnected_key, None)
        self.current_device_key = None
        self.device_selector_signature = None
        self.items = []
        self.filtered_items = []
        self.selected_id = None
        self.device_message_var.set("")
        self.thumbnail_ready_ids.clear()
        self.thumbnail_failed_ids.clear()
        self.thumbnail_retry_after.clear()
        self.empty_message = "请通过 USB 连接并解锁手机，程序会在 3 秒内自动读取。"
        self.empty_title.configure(text="等待手机")
        self.empty_detail.configure(text=self.empty_message)
        self.device_name.configure(text="等待连接手机")
        self.device_detail.configure(text="支持 iPhone、Android 与 HarmonyOS USB 连接")
        self.device_status.configure(text="等待手机连接", fg=MUTED)
        self.heading_meta.configure(text="未连接设备 · 媒体仅在电脑本地处理")
        self._update_message_controls()
        self._update_apk_drop_hint()
        self._refresh_visible_items()
        self._render_device_selector()
        self.set_status("未检测到通过 USB 连接的 iPhone、Android 或鸿蒙设备")

        # PhotoImage/Tk resources are released synchronously by card.destroy().
        # Collect the remaining Python wrapper cycles once per disconnect.
        release_unused_process_memory()
        if diagnostics is not None:
            diagnostics.sample_once("after_device_disconnect")

    def refresh_media(self, automatic: bool = False, *, full_scan: bool = False) -> None:
        if self.closed or self.loading:
            return
        self.loading = True
        self.last_media_refresh_started_at = time.monotonic()
        generation = self.device_generation
        if not automatic or not self.items:
            self.empty_title.configure(text="正在读取手机…")
            self.empty_detail.configure(text="正在优先读取相册，请保持手机解锁。")
            self.device_status.configure(text="正在快速读取相册…", fg=PRIMARY)
            self.heading_meta.configure(text="正在通过 USB 快速读取相册…")
            self.set_status("正在连接手机，请保持设备解锁…")

        def worker() -> None:
            partial = False
            try:
                quick_loader = getattr(self.provider, "list_media_fast", None)
                quick_result = None
                if quick_loader and not full_scan and (
                    not automatic or self.force_progressive_refresh
                ):
                    quick_result = quick_loader()
                if quick_result is None:
                    items = self.provider.list_media()
                else:
                    items, partial = quick_result
                error = None
            except Exception as exc:
                items = []
                error = str(exc)
            if not self._post_to_ui(
                lambda: self._finish_refresh(
                    generation,
                    items,
                    error,
                    automatic,
                    partial,
                )
            ):
                if generation == self.device_generation:
                    self.loading = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_refresh(
        self,
        generation: int,
        items: list[MediaItem],
        error: str | None,
        automatic: bool = False,
        partial: bool = False,
    ) -> None:
        if generation != self.device_generation:
            return
        self.loading = False
        if self.closed:
            return
        finished_at = time.monotonic()
        self.last_media_refresh_finished_at = finished_at
        started_at = self.last_media_refresh_started_at
        # 没有起点（例如刷新不是由 start 流程发起）时跳过耗时指标：记 0 ms 会
        # 拉低平均值，也会把一次「无起点刷新」误报成启动首屏。
        elapsed_ms: float | None = None
        if started_at is not None:
            elapsed_ms = max(0.0, (finished_at - started_at) * 1000)
            self._record_media_refresh_metrics(elapsed_ms, error is None)
        if (
            elapsed_ms is not None
            and not self.first_media_logged
            and error is None
            and items
        ):
            self._log_memory_event(
                "startup_first_media",
                elapsed_ms=round(elapsed_ms),
                item_count=len(items),
            )
            self.first_media_logged = True
        if automatic and error and self.items:
            self._log_memory_event(
                "media_refresh_error",
                retained_items=len(self.items),
            )
            self.device_status.configure(text="自动刷新暂时失败", fg="#D97706")
            self.set_status(error)
            return
        previous_signature = [
            (item.id, item.size, item.created_at, item.modified_at)
            for item in self.items
        ]
        current_signature = [
            (item.id, item.size, item.created_at, item.modified_at)
            for item in items
        ]
        if automatic and not error and previous_signature == current_signature:
            self.device_name.configure(text=self.provider.name)
            self.device_detail.configure(text=self.provider.detail)
            self.device_status.configure(text=f"已读取 {len(items)} 个最近项目", fg=SUCCESS)
            self.set_status("设备已连接 · 最近 100 个媒体没有变化")
            if self.force_progressive_refresh:
                # Cached cards may have been shown before their current-session
                # WPD references existed. Their thumbnail misses are retryable now.
                self.thumbnail_failed_ids.clear()
                self.thumbnail_retry_after.clear()
            self._schedule_thumbnail_load()
            if partial:
                self._schedule_full_media_refresh(generation, len(items))
            elif not error:
                self.force_progressive_refresh = False
            return
        self.items = items
        self._log_memory_event(
            "media_updated",
            item_count=len(items),
            image_count=sum(item.kind == "image" for item in items),
            video_count=sum(item.kind == "video" for item in items),
            error=bool(error),
        )
        self.thumbnail_ready_ids = {
            item.id for item in items if item.thumbnail_path and item.thumbnail_path.exists()
        }
        self.thumbnail_failed_ids.clear()
        self.thumbnail_retry_after.clear()
        if self.selected_id not in {item.id for item in self.items}:
            self.selected_id = None
        self.device_name.configure(text=self.provider.name)
        self.device_detail.configure(text=self.provider.detail)
        self._update_message_controls()
        self._update_apk_drop_hint()
        if error:
            self.empty_message = error
            self.empty_title.configure(text="无法读取手机")
            self.empty_detail.configure(text=error)
            self.device_status.configure(text="需要解锁或重新连接", fg="#DC2626")
            self.set_status(error)
        else:
            self.empty_message = "手机中没有找到可通过 USB 读取的本地媒体。"
            self.empty_title.configure(text="没有找到媒体")
            self.empty_detail.configure(text=self.empty_message)
            if partial:
                self.device_status.configure(text=f"已快速显示 {len(items)} 项，正在后台补齐…", fg=PRIMARY)
                self.set_status("相册已先行显示，正在后台完整核对手机媒体…")
            else:
                self.device_status.configure(text=f"已读取 {len(items)} 个最近项目", fg=SUCCESS)
                self.set_status(f"已从真实手机读取 {len(items)} 个媒体项目")
        self._refresh_visible_items()
        self._save_current_device_view()
        self._schedule_recent_image_cache()
        if partial:
            self._schedule_full_media_refresh(generation, len(items))
        elif not error:
            self.force_progressive_refresh = False

    def _schedule_full_media_refresh(self, generation: int, visible_count: int) -> None:
        self.force_progressive_refresh = False
        self.device_status.configure(
            text=f"已快速显示 {visible_count} 项，正在后台补齐…",
            fg=PRIMARY,
        )
        self.set_status("相册已先行显示，后台正在完整扫描并校正列表…")

        def start_full_scan() -> None:
            if not self.closed and generation == self.device_generation:
                self.refresh_media(automatic=True, full_scan=True)

        self.root.after(150, start_full_scan)

    def _refresh_visible_items(self) -> None:
        self.filtered_items = sorted(
            self.items,
            key=lambda item: item.created_at,
            reverse=True,
        )
        visible_ids = {item.id for item in self.filtered_items}
        if self.filtered_items and self.selected_id not in visible_ids:
            entry_focused = (
                hasattr(self, "message_entry")
                and self.root.focus_get() is self.message_entry
            )
            self.selected_id = None if entry_focused else self.filtered_items[0].id
        elif not self.filtered_items:
            self.selected_id = None
        self.heading_meta.configure(
            text=f"共 {len(self.filtered_items)} 项 · 更新于 {datetime.now():%H:%M} · 媒体仅在电脑本地处理"
        )
        self._render_cards()
        self._update_selection_ui()
        self._schedule_thumbnail_load()

    def _render_cards(self) -> None:
        previous_scroll = self.canvas.yview()[0] if self.cards else 0.0
        existing_cards = {card.item.id: card for card in self.cards}
        updated_cards: list[MediaCard] = []
        self.empty_state.grid_forget()

        if not self.filtered_items:
            for card in existing_cards.values():
                card.destroy()
            self.cards.clear()
            self.empty_detail.configure(text=self.empty_message)
            self.empty_state.grid(row=0, column=0, sticky="ew", pady=8)
            self.grid_frame.grid_columnconfigure(0, weight=1)
            self.canvas.yview_moveto(0)
            return

        for item in self.filtered_items:
            card = existing_cards.pop(item.id, None)
            if card is None or card.item.kind != item.kind:
                if card is not None:
                    card.destroy()
                card = MediaCard(self.grid_frame, self, item)
            else:
                card.update_item(item)
            card.set_checked(item.id == self.selected_id)
            updated_cards.append(card)
        for card in existing_cards.values():
            card.destroy()
        self.cards = updated_cards
        self._layout_cards(force=True)
        self.canvas.yview_moveto(previous_scroll)

    def _layout_cards(self, force: bool = False) -> None:
        available = max(360, self.canvas.winfo_width())
        columns = max(2, available // (self.CARD_MIN_WIDTH + self.CARD_GAP))
        column_width = available // columns
        card_width = max(
            self.CARD_MIN_WIDTH,
            min(self.CARD_MAX_WIDTH, column_width - self.CARD_GAP),
        )
        if not force and columns == self.last_columns and card_width == self.last_card_width:
            return
        previous_columns = self.last_columns
        self.last_columns = columns
        self.last_card_width = card_width
        for index in range(max(columns, previous_columns, 1)):
            active = index < columns
            self.grid_frame.grid_columnconfigure(
                index,
                weight=1 if active else 0,
                uniform="media" if active else "",
            )
        for index, card in enumerate(self.cards):
            card.resize_card(card_width)
            card.grid(
                row=index // columns,
                column=index % columns,
                padx=(0, self.CARD_GAP),
                pady=(0, self.CARD_GAP),
                sticky="n",
            )
        self._schedule_thumbnail_load()

    def _on_canvas_configure(self, event) -> None:
        self.canvas.itemconfigure(self.canvas_window, width=event.width)
        if self.layout_job:
            self.root.after_cancel(self.layout_job)
        self.layout_job = self.root.after(80, self._layout_cards)

    def _scroll_canvas(self, *arguments) -> None:
        if len(arguments) >= 2 and arguments[0] == "moveto":
            try:
                fraction = float(arguments[1])
            except (TypeError, ValueError):
                return
            self.pending_scroll_fraction = max(0.0, min(1.0, fraction))
            self.pending_scroll_pixels = 0.0
            self._schedule_scroll_update()
            return
        self._cancel_pending_scroll_update()
        self.canvas.yview(*arguments)
        self._schedule_thumbnail_load()

    def _schedule_scroll_update(self) -> None:
        if self.closed or self.scroll_update_job is not None:
            return
        self.scroll_update_job = self.root.after(
            SCROLL_FRAME_INTERVAL_MS,
            self._flush_scroll_update,
        )

    def _cancel_pending_scroll_update(self) -> None:
        if self.scroll_update_job is not None:
            try:
                self.root.after_cancel(self.scroll_update_job)
            except (tk.TclError, RuntimeError):
                pass
        self.scroll_update_job = None
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels = 0.0

    def _queue_pixel_scroll(self, pixels: float) -> None:
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels += pixels
        self._schedule_scroll_update()

    def _flush_scroll_update(self) -> None:
        self.scroll_update_job = None
        if self.closed or not self.canvas.winfo_exists():
            self.pending_scroll_fraction = None
            self.pending_scroll_pixels = 0.0
            return

        fraction = self.pending_scroll_fraction
        pixels = self.pending_scroll_pixels
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels = 0.0
        if fraction is not None:
            self.canvas.yview_moveto(fraction)
        elif pixels:
            scrollregion = self.canvas.bbox("all")
            if scrollregion is None:
                return
            region_height = max(1, scrollregion[3] - scrollregion[1])
            current_top = self.canvas.yview()[0]
            self.canvas.yview_moveto(current_top + pixels / region_height)
        else:
            return
        self._schedule_thumbnail_load()

    def _on_grid_configure(self, _event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._schedule_thumbnail_load()

    def _schedule_thumbnail_load(self) -> None:
        if self.closed:
            return
        if self.thumbnail_job:
            try:
                self.root.after_cancel(self.thumbnail_job)
            except tk.TclError:
                pass
        self.thumbnail_job = self.root.after(120, self._load_visible_thumbnails)

    def _thumbnail_viewport_bounds(self) -> tuple[float, float]:
        top = self.canvas.canvasy(0)
        viewport_height = max(1, self.canvas.winfo_height())
        return (
            max(0.0, top - viewport_height * 0.35),
            top + viewport_height * 2.0,
        )

    @staticmethod
    def _card_in_thumbnail_window(
        card: MediaCard,
        bounds: tuple[float, float],
    ) -> bool:
        card_top = card.winfo_y()
        card_bottom = card_top + card.winfo_height()
        return card_bottom >= bounds[0] and card_top <= bounds[1]

    def _load_visible_thumbnails(self) -> None:
        self.thumbnail_job = None
        if (
            self.closed
            or not self.cards
            or not self.canvas.winfo_exists()
        ):
            return

        bounds = self._thumbnail_viewport_bounds()
        candidates: list[MediaItem] = []
        render_budget = THUMBNAIL_RENDER_BATCH_SIZE
        render_pending = False
        now = time.monotonic()
        for card in self.cards:
            item = card.item
            if not self._card_in_thumbnail_window(card, bounds):
                card.clear_thumbnail()
                continue
            if item.kind not in {"image", "video"}:
                continue
            if card.photo is None:
                if render_budget > 0:
                    card.refresh_thumbnail()
                    render_budget -= 1
                else:
                    render_pending = True
            if item.id in self.thumbnail_ready_ids:
                continue
            if item.id in self.thumbnail_failed_ids:
                if now < self.thumbnail_retry_after.get(item.id, 0.0):
                    continue
                self.thumbnail_failed_ids.discard(item.id)
                self.thumbnail_retry_after.pop(item.id, None)
            if len(candidates) < 12:
                candidates.append(item)

        if render_pending:
            self._schedule_thumbnail_load()
        if self.thumbnail_loading or not candidates:
            return

        self.thumbnail_loading = True
        generation = self.device_generation
        candidate_ids = {item.id for item in candidates}

        def worker() -> None:
            try:
                loaded_ids = self.provider.ensure_thumbnails(candidates)
            except Exception:
                loaded_ids = set()
            if not self._post_to_ui(
                lambda: self._finish_thumbnail_load(
                    generation,
                    candidate_ids,
                    loaded_ids,
                )
            ):
                if generation == self.device_generation:
                    self.thumbnail_loading = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_thumbnail_load(
        self,
        generation: int,
        candidate_ids: set[str],
        loaded_ids: set[str],
    ) -> None:
        if generation != self.device_generation:
            return
        self.thumbnail_loading = False
        if self.closed:
            return
        self.thumbnail_ready_ids.update(loaded_ids)
        failed_ids = candidate_ids - loaded_ids
        self.thumbnail_failed_ids.update(failed_ids)
        retry_at = time.monotonic() + 30.0
        for item_id in failed_ids:
            self.thumbnail_retry_after[item_id] = retry_at
        for item_id in loaded_ids:
            self.thumbnail_retry_after.pop(item_id, None)
        bounds = self._thumbnail_viewport_bounds()
        render_budget = THUMBNAIL_RENDER_BATCH_SIZE
        for card in self.cards:
            if (
                card.item.id in loaded_ids
                and self._card_in_thumbnail_window(card, bounds)
            ):
                if render_budget > 0:
                    card.refresh_thumbnail()
                    render_budget -= 1
                else:
                    # Leave overflow cards unrendered so the scheduled batch
                    # can decode them without blocking one long Tk callback.
                    card.clear_thumbnail()
        self._schedule_thumbnail_load()

    def _schedule_recent_image_cache(self) -> None:
        if self.recent_image_cache_job:
            try:
                self.root.after_cancel(self.recent_image_cache_job)
            except (tk.TclError, RuntimeError):
                pass
            self.recent_image_cache_job = None
        self.recent_image_cache_queue = [
            item for item in self.items if item.kind == "image"
        ][:RECENT_IMAGE_CACHE_COUNT]
        if self.recent_image_cache_queue and not self.recent_image_cache_running:
            self.recent_image_cache_job = self.root.after(
                800,
                self._cache_next_recent_image,
            )

    def _cache_next_recent_image(self) -> None:
        self.recent_image_cache_job = None
        if (
            self.closed
            or self.recent_image_cache_running
            or not self.recent_image_cache_queue
        ):
            return
        preview = self.preview_window
        interactive_reading = bool(
            self.copying
            or self.loading
            or self.thumbnail_loading
            or (
                preview is not None
                and not preview.closed
                and preview.load_worker_running
            )
        )
        if interactive_reading:
            self.recent_image_cache_job = self.root.after(
                500,
                self._cache_next_recent_image,
            )
            return

        item = self.recent_image_cache_queue.pop(0)
        generation = self.device_generation
        self.recent_image_cache_running = True

        def worker() -> None:
            path: Path | None = None
            try:
                path = self.provider.preview_file(item)
                error = None
            except Exception as exc:
                error = str(exc)
            finally:
                if path is not None:
                    self.provider.release_preview_file(path)
            if not self._post_to_ui(
                lambda: self._finish_recent_image_cache(generation, item, error)
            ):
                self.recent_image_cache_running = False

        threading.Thread(
            target=worker,
            daemon=True,
            name="recent-image-cache",
        ).start()

    def _finish_recent_image_cache(
        self,
        generation: int,
        item: MediaItem,
        error: str | None,
    ) -> None:
        self.recent_image_cache_running = False
        if self.closed:
            return
        if generation == self.device_generation:
            self._log_memory_event(
                "recent_image_cached" if error is None else "recent_image_cache_error",
                media_size_bytes=item.size,
                remaining=len(self.recent_image_cache_queue),
            )
        if self.recent_image_cache_queue:
            self.recent_image_cache_job = self.root.after(
                350,
                self._cache_next_recent_image,
            )

    def _on_mousewheel(self, event) -> str | None:
        if not self.canvas.winfo_exists():
            return None

        button = getattr(event, "num", None)
        if button == 4:
            units = -3
        elif button == 5:
            units = 3
        else:
            delta = int(getattr(event, "delta", 0))
            if delta == 0:
                return None
            if platform.system() == "Darwin":
                # Merge high-frequency trackpad events into one pixel-based
                # update per display frame instead of stepping 24 px/event.
                clamped_delta = max(-8, min(8, delta))
                self._queue_pixel_scroll(
                    -clamped_delta * MAC_SCROLL_PIXELS_PER_DELTA
                )
                return "break"
            else:
                units = -int(delta / 120)
                if units == 0:
                    units = -1 if delta > 0 else 1

        self.canvas.yview_scroll(units, "units")
        self._schedule_thumbnail_load()
        return "break"

    def toggle_item(self, item_id: str) -> None:
        self.set_selected(item_id, item_id != self.selected_id)

    def set_selected(self, item_id: str, selected: bool) -> None:
        self.selected_id = item_id if selected else None
        for card in self.cards:
            card.set_checked(card.item.id == self.selected_id)
        self._update_selection_ui()
        self._save_current_device_view()

    def move_card_selection(self, direction: int) -> str:
        if not self.filtered_items or not self.cards:
            return "break"
        visible_ids = [item.id for item in self.filtered_items]
        try:
            current_index = visible_ids.index(self.selected_id)
        except ValueError:
            current_index = -1
        if current_index < 0:
            target_index = 0
        else:
            target_index = max(
                0,
                min(len(visible_ids) - 1, current_index + (1 if direction > 0 else -1)),
            )
        target_id = visible_ids[target_index]
        self.set_selected(target_id, True)
        self._scroll_card_into_view(target_id)
        return "break"

    def _scroll_card_into_view(self, item_id: str) -> None:
        card = next((card for card in self.cards if card.item.id == item_id), None)
        if card is None or not self.canvas.winfo_exists():
            return
        self.root.update_idletasks()
        card_top = card.winfo_y()
        card_bottom = card_top + card.winfo_height()
        viewport_top = self.canvas.canvasy(0)
        viewport_height = max(1, self.canvas.winfo_height())
        viewport_bottom = viewport_top + viewport_height
        if card_top < viewport_top:
            target_top = card_top
        elif card_bottom > viewport_bottom:
            target_top = card_bottom - viewport_height
        else:
            return
        scrollregion = self.canvas.bbox("all")
        if scrollregion is None:
            return
        region_height = max(1, scrollregion[3] - scrollregion[1])
        self.canvas.yview_moveto(max(0.0, min(1.0, target_top / region_height)))
        self._schedule_thumbnail_load()

    def clear_selection(self) -> None:
        self.selected_id = None
        for card in self.cards:
            card.set_checked(False)
        self._update_selection_ui()
        self._save_current_device_view()

    def _update_selection_ui(self) -> None:
        item = next((item for item in self.items if item.id == self.selected_id), None)
        if item:
            self.selection_label.configure(
                text=f"已选择 {item.filename} · 按 ⌘C / Ctrl+C 复制",
                fg=PRIMARY,
            )
            return
        if self.provider.supports_screen_capture():
            self.selection_label.configure(
                text="未选择媒体 · 按 ⌘C / Ctrl+C 复制当前 Android 屏幕",
                fg=MUTED,
            )
        else:
            self.selection_label.configure(text="单击选择一个项目", fg=MUTED)

    def preview_item(self, item: MediaItem) -> None:
        media_items = [
            media for media in self.filtered_items if media.kind in {"image", "video"}
        ]
        if not media_items:
            return
        self._log_memory_event(
            "preview_requested",
            media_kind=item.kind,
            media_count=len(media_items),
            media_size_bytes=item.size,
        )
        try:
            start_index = next(index for index, media in enumerate(media_items) if media.id == item.id)
        except StopIteration:
            return
        if self.preview_window and not self.preview_window.closed:
            self.preview_window.items = media_items
            self.preview_window.load_image(start_index)
            self.preview_window.window.deiconify()
            self.preview_window.window.lift()
            self.preview_window.window.focus_force()
            return
        self.preview_window = ImagePreviewWindow(
            self.root,
            self.provider,
            media_items,
            start_index,
            items_provider=lambda: [
                media
                for media in self.filtered_items
                if media.kind in {"image", "video"}
            ],
            post_to_ui=self._post_to_ui,
        )

    def copy_selected_media(self, _event=None) -> str:
        if self.copying:
            self._show_toast("正在复制，请稍候…")
            return "break"
        item = next((item for item in self.items if item.id == self.selected_id), None)
        if item is None:
            if self.provider.supports_screen_capture():
                return self.copy_current_android_screen()
            self._show_toast("请先单击选择一个项目")
            return "break"
        if item.kind == "video" and item.size > ImagePreviewWindow.MAX_CLIPBOARD_VIDEO_SIZE:
            messagebox.showerror(
                "复制失败",
                f"视频大小为 {human_size(item.size)}，超过 150 MB 限制。",
                parent=self.root,
            )
            return "break"

        self.copying = True
        self._show_toast("正在读取高清媒体…", duration=5000)
        self.set_status(f"正在从手机读取并复制 {item.filename}…")

        def worker() -> None:
            with ImagePreviewWindow.MEMORY_TASK_SEMAPHORE:
                source_path: Path | None = None
                try:
                    source_path = self.provider.preview_file(item)
                    if item.kind == "image":
                        copied_directly = (
                            ImagePreviewWindow._try_copy_encoded_image_file_to_system_clipboard(
                                source_path
                            )
                        )
                        if not copied_directly:
                            image = ImagePreviewWindow._open_high_resolution(source_path)
                            try:
                                ImagePreviewWindow._copy_to_system_clipboard(image)
                            finally:
                                image.close()
                    else:
                        self._copy_video_path_to_clipboard(source_path, item.filename)
                    error = None
                except Exception as exc:
                    error = str(exc)
                finally:
                    if source_path is not None:
                        self.provider.release_preview_file(source_path)
            if not self._post_to_ui(
                lambda: self._finish_selected_copy(item, error)
            ):
                self.copying = False

        threading.Thread(target=worker, daemon=True).start()
        return "break"

    def copy_current_android_screen(self) -> str:
        if self.copying:
            self._show_toast("正在复制，请稍候…")
            return "break"
        self.copying = True
        self._show_toast("正在获取 Android 当前屏幕…", duration=4000)
        self.set_status("正在复制 Android 当前屏幕…")

        def worker() -> None:
            with ImagePreviewWindow.MEMORY_TASK_SEMAPHORE:
                try:
                    image = self.provider.capture_screen()
                    try:
                        ImagePreviewWindow._copy_to_system_clipboard(image)
                    finally:
                        image.close()
                    error = None
                except Exception as exc:
                    error = str(exc)
            if not self._post_to_ui(lambda: self._finish_screen_copy(error)):
                self.copying = False

        threading.Thread(target=worker, daemon=True).start()
        return "break"

    def _finish_screen_copy(self, error: str | None) -> None:
        self.copying = False
        if error:
            self.set_status(f"截图复制失败：{error}")
            messagebox.showerror("截图复制失败", error, parent=self.root)
            return
        self.set_status("已复制 Android 当前屏幕截图")
        self._show_toast("当前屏幕截图已复制")

    @staticmethod
    def _copy_video_path_to_clipboard(source_path: Path, filename: str) -> None:
        size = source_path.stat().st_size
        if size > ImagePreviewWindow.MAX_CLIPBOARD_VIDEO_SIZE:
            raise RuntimeError(f"视频大小为 {human_size(size)}，超过 150 MB 限制。")
        ImagePreviewWindow._copy_video_to_system_clipboard(source_path, filename)

    def _finish_selected_copy(self, item: MediaItem, error: str | None) -> None:
        self.copying = False
        if error:
            self.set_status(f"复制失败：{error}")
            messagebox.showerror("复制失败", error, parent=self.root)
            return
        self.set_status(f"已复制 {item.filename}")
        self._show_toast("复制成功")

    def _show_toast(self, message: str, duration: int = 1600) -> None:
        if self.toast_job:
            try:
                self.root.after_cancel(self.toast_job)
            except tk.TclError:
                pass
        if self.toast_label is None or not self.toast_label.winfo_exists():
            self.toast_label = tk.Label(
                self.root,
                bg="#111827",
                fg="white",
                font=ui_font(9, "bold"),
                padx=16,
                pady=9,
                bd=0,
            )
        self.toast_label.configure(text=message)
        self.toast_label.place(relx=0.5, rely=1.0, y=-48, anchor="s")
        self.toast_label.lift()
        self.toast_job = self.root.after(duration, self._hide_toast)

    def _hide_toast(self) -> None:
        self.toast_job = None
        if self.toast_label is not None and self.toast_label.winfo_exists():
            self.toast_label.place_forget()

    def set_status(self, text: str) -> None:
        self.status.configure(text=text)

    def close(self) -> None:
        if self.closed:
            return
        self._log_memory_event("app_close_requested")
        self.closed = True
        for job in (
            self.ui_queue_job,
            self.device_poll_job,
            self.layout_job,
            self.scroll_update_job,
            self.thumbnail_job,
            self.recent_image_cache_job,
            self.toast_job,
        ):
            if job:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        self.device_poll_job = None
        self.ui_queue_job = None
        self.layout_job = None
        self.scroll_update_job = None
        self.pending_scroll_fraction = None
        self.pending_scroll_pixels = 0.0
        self.thumbnail_job = None
        self.recent_image_cache_job = None
        self.recent_image_cache_queue.clear()
        self.toast_job = None
        if self.preview_window and not self.preview_window.closed:
            self.preview_window.close()
        if self.automation_console is not None and not self.automation_console.closed:
            try:
                self.automation_console.close(force=True)
            except tk.TclError:
                pass
        self.automation_console = None
        if self.apk_drop_available and hasattr(self.root, "drop_target_unregister"):
            try:
                self.root.drop_target_unregister()
            except (tk.TclError, RuntimeError):
                pass
        self.apk_drop_available = False
        if self.message_text_trace is not None:
            try:
                self.device_message_var.trace_remove("write", self.message_text_trace)
            except tk.TclError:
                pass
            self.message_text_trace = None
        self._clear_ui_callbacks()
        self.provider.close()
        diagnostics = self.memory_diagnostics
        self.memory_diagnostics = None
        if diagnostics is not None:
            diagnostics.close()
        self.app_icon_photo = None
        self.header_icon_photo = None
        self.root.destroy()


def build_provider() -> MediaProvider:
    if platform.system() in {"Darwin", "Windows", "Linux"}:
        return AutoMediaProvider()
    return UnsupportedProvider()


def build_root() -> tk.Tk:
    if TkinterDnD is not None:
        return TkinterDnD.Tk()
    return tk.Tk()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="通过 USB 读取 iPhone、Android 或鸿蒙设备最近媒体"
    )
    parser.add_argument("--smoke-test", action="store_true", help="构建界面后立即退出，用于自动检查")
    return parser.parse_args()


def main(*, on_ready: Callable[[], None] | None = None) -> None:
    args = parse_args()
    root = build_root()
    if args.smoke_test:
        root.withdraw()
    app = IPhoneMediaApp(root, build_provider(), auto_refresh=not args.smoke_test)
    if on_ready is not None:
        on_ready()
    if args.smoke_test:
        root.update_idletasks()
        assert app.provider is not None
        assert not hasattr(app, "mirror_button")
        assert not hasattr(app, "mirror_panel")
        assert not hasattr(app.provider, "launch_mirror")
        assert not hasattr(app, "media_section_label")
        assert not hasattr(app, "nav_buttons")
        assert isinstance(app.message_send_button, ttk.Button)
        assert "Button.focus" not in repr(ttk.Style().layout("Message.TButton"))
        scrollbar_layout = repr(ttk.Style().layout("Media.Vertical.TScrollbar"))
        assert "uparrow" not in scrollbar_layout
        assert "downarrow" not in scrollbar_layout
        assert str(app.media_scrollbar.cget("style")) == "Media.Vertical.TScrollbar"
        assert app.message_entry.bind("<FocusIn>")
        assert app.message_entry.bind("<Down>")
        assert app.root.bind("<Up>")
        app.device_message_var.set("焦点测试文字")
        app.message_entry.icursor(2)
        app._move_message_cursor_to_start()
        assert app.message_entry.index(tk.INSERT) == 0
        app.message_entry.icursor(2)
        app._move_message_cursor_to_end_or_media()
        assert app.message_entry.index(tk.INSERT) == app.message_entry.index(tk.END)
        assert app.message_down_at_end_armed
        app.canvas.configure(scrollregion=(0, 0, 100, 10_000))
        first_scroll_job = None
        for step in range(121):
            app._scroll_canvas("moveto", str(step / 120))
            if first_scroll_job is None:
                first_scroll_job = app.scroll_update_job
            else:
                assert app.scroll_update_job == first_scroll_job
        assert app.pending_scroll_fraction == 1.0
        assert app.scroll_update_job is not None
        app.root.after_cancel(app.scroll_update_job)
        app.scroll_update_job = None
        app._flush_scroll_update()
        assert app.pending_scroll_fraction is None
        assert app.pending_scroll_pixels == 0.0
        print("SCROLL_OK 121 drag callbacks coalesced into one frame")
        assert app.header_icon_photo is not None
        assert app.header_icon_photo.width() == HEADER_ICON_SIZE
        assert app.header_icon_photo.height() == HEADER_ICON_SIZE
        assert isinstance(app.automation_button, ttk.Button)
        assert ".py" in supported_script_suffixes()
        assert app.automation_target() is None
        app.open_automation_console()
        console = app.automation_console
        assert console is not None and console.window.winfo_exists()
        console.window.withdraw()
        assert str(console.run_button.cget("state")) == "disabled"
        assert str(console.stop_button.cget("state")) == "disabled"
        assert console.script_hint_label.cget("text")
        console.close()
        assert app.automation_console is None
        print("AUTOMATION_OK console constructed and closed")
        print("SMOKE_OK real-device UI constructed")
        app.close()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
