from __future__ import annotations

import argparse
import csv
import gc
import hashlib
import io
import json
import logging
import math
import os
import platform
import queue
import re
import shlex
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import tkinter as tk
import urllib.error
import urllib.request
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

from afc_backend import AfcClient, AfcError, connected_device_ids, read_device_name
from memory_diagnostics import MemoryDiagnostics
from wpd_backend import WpdError, WpdHelper, system_channel_status


APP_NAME = "手机最近媒体"
APP_VERSION = "0.6.15"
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
PRIMARY_DARK = "#1D4ED8"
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
    "http://hanshousang-charles_goods_data.test.net/msg"
)
DEVICE_MESSAGE_TIMEOUT_SECONDS = 15
MAX_DEVICE_MESSAGE_BYTES = 64 * 1024
MAX_DEVICE_MESSAGE_RESPONSE_BYTES = 256 * 1024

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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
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
    ) -> None:
        raise RuntimeError("当前设备不支持安装 Android APK。")

    def close(self) -> None:
        pass


class MediaSizeLimitError(RuntimeError):
    pass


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


class AfcMediaProvider(BoundedDiskCacheMediaProvider):
    MEDIA_LIMIT = 100
    VIDEO_RESERVE = 20
    THUMBNAIL_CACHE_MAX_BYTES = 128 * 1024 * 1024
    PREVIEW_CACHE_MAX_BYTES = 1024 * 1024 * 1024
    CACHE_MAX_FILES = 240
    IMAGE_EXTENSIONS = {".heic", ".heif", ".jpg", ".jpeg", ".png", ".dng"}
    VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}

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

    def thumbnail(self, item: MediaItem, size: tuple[int, int]) -> Image.Image:
        thumbnail_path = item.thumbnail_path or self._thumbnail_cache_path(item)
        if thumbnail_path.exists():
            try:
                with Image.open(thumbnail_path) as source:
                    return contain_image(source, size)
            except Exception:
                pass
        return make_fallback_thumbnail(item, size)

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        errors: list[str] = []
        with self._afc_session() as client:
            for item in items:
                remote_path = self._remote_path(item)
                if not remote_path.startswith("DCIM/") or ".." in PurePosixPath(remote_path).parts:
                    errors.append(f"{item.filename}: 非法的设备路径")
                    continue
                target = self._available_target(destination, item.filename)
                try:
                    client.copy_file(remote_path, target)
                    copied += 1
                except (AfcError, OSError) as exc:
                    errors.append(f"{item.filename}: {exc}")
        return copied, errors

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
        self.thumbnail_attempted_ids.clear()
        self.device_identity = self.target_device_id
        self.device_name_loaded = bool(self.target_device_id and self.name != "iPhone")
        if not self.device_name_loaded:
            self.name = "iPhone"
        self.detail = "请通过 USB 连接并解锁手机"

    @staticmethod
    def _available_target(destination: Path, filename: str) -> Path:
        safe_name = Path(filename).name or "iphone-media"
        candidate = destination / safe_name
        counter = 1
        while candidate.exists():
            candidate = destination / f"{Path(safe_name).stem} ({counter}){Path(safe_name).suffix}"
            counter += 1
        return candidate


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
                except (KeyError, TypeError, ValueError, OSError):
                    continue
                if len(items) >= self.MEDIA_LIMIT:
                    break
            # A persistent ID can be resolved in a fresh WPD session, unlike
            # an object ID. This keeps cached cards usable before enumeration.
            self.object_index.update(cached_references)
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
            if cached is not None:
                items.append(cached)
                active_cache[item_id] = cached
                continue
            created_at = obj.created or obj.modified or datetime.fromtimestamp(0)
            modified_at = obj.modified or obj.created
            media_item = MediaItem(
                id=item_id,
                filename=obj.name or "未命名",
                kind=self._kind_of(obj),
                created_at=created_at,
                size=obj.size,
                modified_at=modified_at.timestamp() if modified_at else None,
            )
            adopted = self._adopt_thumbnail(media_item, obj)
            if adopted is not None:
                media_item = replace(media_item, thumbnail_path=adopted)
            items.append(media_item)
            active_cache[item_id] = media_item

        self.media_cache = active_cache
        self.object_index = object_index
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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        errors: list[str] = []
        for item in items:
            target = AfcMediaProvider._available_target(destination, item.filename)
            try:
                self._read_object(item, target)
                if item.size and target.stat().st_size != item.size:
                    target.unlink(missing_ok=True)
                    errors.append(f"{item.filename}: 设备返回的大小与预期不符")
                    continue
                copied += 1
            except (WpdError, OSError, RuntimeError) as exc:
                target.unlink(missing_ok=True)
                errors.append(f"{item.filename}: {exc}")
        return copied, errors

    # ---- 生命周期 ---------------------------------------------------------

    def close(self) -> None:
        with self.wpd_lock:
            self.media_cache.clear()
            self.object_index.clear()
        self._prune_caches()

    def reset_device_state(self) -> None:
        with self.wpd_lock:
            self.media_cache.clear()
            self.object_index.clear()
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


class AndroidMediaProvider(BoundedDiskCacheMediaProvider):
    MEDIA_LIMIT = 100
    VIDEO_THUMBNAIL_LIMIT = 60 * 1024 * 1024
    IMAGE_THUMBNAIL_LIMIT = 30 * 1024 * 1024
    THUMBNAIL_CACHE_MAX_BYTES = 128 * 1024 * 1024
    PREVIEW_CACHE_MAX_BYTES = 1024 * 1024 * 1024
    CACHE_MAX_FILES = 240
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
        self.records: dict[str, AndroidMediaRecord] = {}
        self.thumbnail_attempted_ids: set[str] = set()
        self.device_identity: str | None = target_serial
        self.connection_state = "unknown"
        self.last_device: AndroidDevice | None = None
        self.device_properties_loaded = False
        self.android_version = ""
        self.name = device_name or "Android 手机"
        self.detail = "USB 调试已连接" if target_serial else "请连接手机并允许 USB 调试"
        self.apk_install_process: subprocess.Popen | None = None
        self.apk_install_process_lock = threading.Lock()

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

    def _devices(self) -> list[AndroidDevice]:
        if self.adb_path is None:
            return []
        result = self._run_adb(["devices", "-l"], timeout=8)
        devices: list[AndroidDevice] = []
        for raw_line in result.stdout.splitlines()[1:]:
            line = raw_line.strip()
            if not line or line.startswith("*"):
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
            devices.append(
                AndroidDevice(
                    serial=parts[0],
                    state=parts[1],
                    model=properties.get("model", "Android").replace("_", " "),
                )
            )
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
                self.device_identity = device.serial
                self.device_properties_loaded = False
                self.android_version = ""

            if not self.device_properties_loaded:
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

            items: list[MediaItem] = []
            active_records: dict[str, AndroidMediaRecord] = {}
            for line in result.stdout.splitlines():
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
            self.records = active_records
            self.thumbnail_attempted_ids.intersection_update(active_records)
            return items

    def _record(self, item: MediaItem) -> AndroidMediaRecord:
        record = self.records.get(item.id)
        if record is None:
            raise RuntimeError("Android 媒体记录已经失效，请等待列表自动刷新。")
        return record

    def _pull_to(self, item: MediaItem, destination: Path) -> Path:
        record = self._record(item)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and (item.size <= 0 or destination.stat().st_size == item.size):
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
        if item.size > 0 and partial.stat().st_size != item.size:
            partial.unlink(missing_ok=True)
            raise RuntimeError("Android 媒体下载不完整，请保持手机连接后重试。")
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
        if result.returncode != 0 or not result.stdout.startswith(b"\x89PNG"):
            error = result.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(error or "无法获取 Android 当前屏幕。")
        try:
            with Image.open(io.BytesIO(result.stdout)) as source:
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
    ) -> None:
        del device_key
        apk_path = apk_path.expanduser().resolve()
        if not apk_path.is_file() or apk_path.suffix.lower() != ".apk":
            raise RuntimeError("请选择有效的 .apk 安装包。")
        try:
            with apk_path.open("rb") as source:
                if source.read(2) != b"PK":
                    raise RuntimeError("这个文件不是有效的 APK 安装包。")
        except OSError as exc:
            raise RuntimeError("无法读取 APK 安装包。") from exc

        with self.adb_lock:
            device = self._authorized_device()
            if self.adb_path is None:
                raise RuntimeError("未找到 ADB，无法安装 APK。")
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0)
                if platform.system() == "Windows"
                else 0
            )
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
            with self.apk_install_process_lock:
                self.apk_install_process = process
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
        self._prune_caches()

    def reset_device_state(self) -> None:
        self._stop_apk_install()
        self.records.clear()
        self.thumbnail_attempted_ids.clear()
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

    def ensure_thumbnails(self, items: list[MediaItem]) -> set[str]:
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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        errors: list[str] = []
        with self.adb_lock:
            for item in items:
                target = AfcMediaProvider._available_target(destination, item.filename)
                try:
                    self._pull_to(item, target)
                    copied += 1
                except Exception as exc:
                    errors.append(f"{item.filename}: {exc}")
        return copied, errors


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
        self.records: dict[str, HarmonyMediaRecord] = {}
        self.known_metadata: dict[str, tuple[int, float]] = {}
        self.thumbnail_attempted_ids: set[str] = set()
        self.device_identity: str | None = target_identifier
        self.media_root: str | None = None
        self.api_version: int | None = None
        self.device_info_loaded = False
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
        for raw_line in output.splitlines():
            line = raw_line.strip()
            if (
                not line
                or line.lower() == "[empty]"
                or line.startswith("-")
                or line.startswith("[")
            ):
                continue
            parts = line.split()
            if not parts:
                continue
            key_match = re.search(r"(?:connectkey|key)[:=](\S+)", line, re.I)
            identifier = key_match.group(1) if key_match else parts[0]
            if identifier.lower() in {"connectkey", "connect", "device"}:
                continue
            state_match = re.search(r"(?:connstatus|status)[:=](\w+)", line, re.I)
            if state_match:
                state = state_match.group(1).lower()
            else:
                state = next(
                    (part.lower() for part in parts[1:] if part.lower() in states),
                    "connected" if len(parts) == 1 else "unknown",
                )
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
        return bool(devices)

    def media_refresh_interval_seconds(self) -> float:
        return HARMONY_MEDIA_REFRESH_INTERVAL_SECONDS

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

    def _discover_media_root(self, identifier: str) -> str | None:
        if self.media_root:
            return self.media_root
        command = (
            'for path in /mnt/data/*/media_fuse/Photo; do '
            '[ -d "$path" ] && echo "$path"; done'
        )
        result = self._run_hdc(["shell", command], identifier=identifier, timeout=12)
        roots = [
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip().startswith("/mnt/data/")
            and line.strip().endswith("/media_fuse/Photo")
        ]
        if roots:
            self.media_root = roots[0]
        return self.media_root

    def _list_direct_media(
        self,
        device: HarmonyDevice,
    ) -> tuple[list[MediaItem], bool]:
        root = self._discover_media_root(device.identifier)
        if not root:
            return [], False
        root_probe = self._run_hdc(
            ["shell", f"stat -c '%F' {shlex.quote(root)}"],
            identifier=device.identifier,
            timeout=12,
        )
        if root_probe.returncode != 0 or self._hdc_reported_failure(root_probe):
            return [], False
        command = (
            f"find {shlex.quote(root)} -type f -print0 "
            "| xargs -0 stat -c '%Y|%s|%n' 2>/dev/null "
            "| sort -t '|' -k1,1nr | head -n 400"
        )
        result = self._run_hdc(
            ["shell", command],
            identifier=device.identifier,
            timeout=30,
        )
        if result.returncode != 0 or self._hdc_reported_failure(result):
            return [], False
        items: list[MediaItem] = []
        records: dict[str, HarmonyMediaRecord] = {}
        for line in result.stdout.splitlines():
            parts = line.strip().split("|", 2)
            if len(parts) != 3:
                continue
            try:
                modified_at = float(parts[0])
                size = max(0, int(parts[1]))
            except ValueError:
                continue
            remote_path = parts[2].strip().strip("'\"")
            filename = PurePosixPath(remote_path).name
            kind = self._media_kind(filename)
            if kind is None:
                continue
            timestamp = self._infer_media_timestamp(remote_path, modified_at)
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
        self.records = {item.id: records[item.id] for item in items}
        self.known_metadata.clear()
        self.thumbnail_attempted_ids.intersection_update(self.records)
        return items, True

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
        self.records = records
        active_metadata_keys = {
            record.uri or record.remote_path for record in records.values()
        }
        self.known_metadata = {
            key: value
            for key, value in self.known_metadata.items()
            if key in active_metadata_keys
        }
        self.thumbnail_attempted_ids.intersection_update(records)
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
        return result.stdout.strip().strip('"')

    def list_media(self) -> list[MediaItem]:
        with self.hdc_lock:
            device = self._authorized_device()
            if device.identifier != self.device_identity:
                self.records.clear()
                self.known_metadata.clear()
                self.thumbnail_attempted_ids.clear()
                self.media_root = None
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
            and abs(cached_modified_at - source_modified_at) > 0.001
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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        destination.mkdir(parents=True, exist_ok=True)
        copied = 0
        errors: list[str] = []
        with self.hdc_lock:
            for item in items:
                target = AfcMediaProvider._available_target(destination, item.filename)
                try:
                    self._pull_to(item, target)
                    copied += 1
                except Exception as exc:
                    errors.append(f"{item.filename}: {exc}")
        return copied, errors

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
        self._prune_caches()

    def reset_device_state(self) -> None:
        self.records.clear()
        self.known_metadata.clear()
        self.thumbnail_attempted_ids.clear()
        self.media_root = None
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


class AutoMediaProvider(MediaProvider):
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

    def _discover_devices(self) -> list[ConnectedDevice]:
        with self.discovery_lock:
            descriptors: list[ConnectedDevice] = []
            try:
                iphone_ids = connected_device_ids()
            except Exception:
                iphone_ids = []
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

            # Windows 后备通道：libimobiledevice 一个设备都没看到时才试 WPD。
            # AFC 能看到设备时仍然优先走 AFC，那条通道已通过真机验证。
            # macOS 不进入这个分支，发现路径完全不变。
            if platform.system() == "Windows" and not iphone_ids:
                descriptors.extend(self._discover_wpd_devices())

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
            for device in harmony_devices:
                key = f"harmony:{device.identifier}"
                provider = self.providers.get(key)
                if not isinstance(provider, HarmonyMediaProvider):
                    provider = HarmonyMediaProvider(device.identifier, device.name)
                    self.providers[key] = provider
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

            # An inactive device can be released immediately. The current one
            # is kept until the UI's disconnect grace period confirms removal.
            for stale_key in set(self.providers) - connected_keys:
                if stale_key == self._active_key:
                    continue
                stale_provider = self.providers.pop(stale_key)
                stale_provider.close()

            self._connected_devices = descriptors
            if self._active_key is None and descriptors:
                self._active_key = descriptors[0].key
                self.active = self.providers[self._active_key]
            elif self._active_key in connected_keys:
                self.active = self.providers.get(self._active_key)
            return list(descriptors)

    def _discover_wpd_devices(self) -> list[ConnectedDevice]:
        """通过 Windows WPD 枚举 iPhone，作为 AFC 看不到设备时的后备。

        只枚举，不读媒体：设备枚举在任何身份下都能成功，读取媒体才需要
        SYSTEM。所以这里能发现设备却仍然在刷新照片时报权限错误，是本机的
        真实状况，不是这条通道坏了。
        """
        try:
            devices = self.wpd_scanner.devices()
        except WpdError:
            return []
        descriptors: list[ConnectedDevice] = []
        for index, device in enumerate(devices):
            key = f"wpd:{device.pnp_id}"
            provider = self.providers.get(key)
            if not isinstance(provider, WpdMediaProvider):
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
            self._active_key = device_key
            self.active = provider
            return True

    def device_connected(self) -> bool:
        devices = self._discover_devices()
        return bool(
            self._active_key
            and any(device.key == self._active_key for device in devices)
        )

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

    def media_refresh_interval_seconds(self) -> float:
        if self.active is None:
            return super().media_refresh_interval_seconds()
        return self.active.media_refresh_interval_seconds()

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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        if not items:
            return 0, []
        return self._provider_for_item(items[0]).download(items, destination)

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
    ) -> None:
        with self.discovery_lock:
            target_key = device_key or self._active_key
            provider = self.providers.get(target_key or "")
        if not isinstance(provider, AndroidMediaProvider):
            raise RuntimeError("拖入 APK 时选择的 Android 设备已经断开。")
        provider.install_apk(apk_path)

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

    def download(self, items: list[MediaItem], destination: Path) -> tuple[int, list[str]]:
        return 0, ["当前平台暂不支持真机下载。"]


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
        self.loading_id: int | None = None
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
        self.loading_id = self.canvas.create_text(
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
        self.loading_id = None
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

    @classmethod
    def _copy_file_to_system_clipboard(cls, path: Path) -> None:
        with cls.CLIPBOARD_LOCK:
            cls._copy_file_to_system_clipboard_unlocked(path)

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


class IPhoneMediaApp:
    CARD_MIN_WIDTH = 128
    CARD_MAX_WIDTH = 158
    CARD_GAP = 8

    def __init__(self, root: tk.Tk, provider: MediaProvider | None = None, *, auto_refresh: bool = True) -> None:
        self.root = root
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
        self.device_poll_job: str | None = None
        self.device_polling = False
        self.last_device_connected: bool | None = None
        self.device_detection_misses = 0
        self.device_last_seen_at: float | None = None
        self.last_media_refresh_started_at: float | None = None
        self.last_media_refresh_finished_at: float | None = None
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
        self.message_request_target_key: str | None = None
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
        self.message_request_target_key = target_key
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
                self.message_request_target_key = None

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
        self.message_request_target_key = None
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

        def worker() -> None:
            try:
                connected = self.provider.device_connected()
                error = None
            except Exception as exc:
                connected = False
                error = str(exc)
            if not self._post_to_ui(
                lambda: self._finish_device_poll(connected, error)
            ):
                self.device_polling = False

        threading.Thread(target=worker, daemon=True).start()

    def _finish_device_poll(self, connected: bool, error: str | None = None) -> None:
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
        self.last_media_refresh_finished_at = time.monotonic()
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

    def download_selected(self) -> None:
        selected_items = [item for item in self.items if item.id == self.selected_id]
        if not selected_items:
            return

        destination = filedialog.askdirectory(title="选择导入位置")
        if not destination:
            return
        destination_path = Path(destination)
        self.set_status(f"正在从手机导入 {len(selected_items)} 个文件，请勿拔出数据线…")

        def worker() -> None:
            try:
                copied, errors = self.provider.download(selected_items, destination_path)
            except Exception as exc:
                copied, errors = 0, [str(exc)]
            self._post_to_ui(
                lambda: self._finish_download(copied, errors, destination_path)
            )

        threading.Thread(target=worker, daemon=True).start()

    def _finish_download(self, copied: int, errors: list[str], destination: Path) -> None:
        self.set_status(f"已导入 {copied} 个文件到 {destination}")
        if errors:
            messagebox.showwarning("部分文件导入失败", "\n".join(errors[:8]))
        else:
            messagebox.showinfo("导入完成", f"已导入 {copied} 个文件到：\n{destination}")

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
        print("SMOKE_OK real-device UI constructed")
        app.close()
        return
    root.mainloop()


if __name__ == "__main__":
    main()
