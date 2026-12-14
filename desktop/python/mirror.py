"""USB 有线投屏会话与 MJPEG 兼容通道。

设计约束：
- 只监听 127.0.0.1 的随机端口，每条流用随机 token 做路径校验；token 只交给
  主进程和投屏窗口，不写日志。
- 画质档位：native（默认，不缩放、不限帧、q3 / 50Mbps）、1080p（1080 高 / 30fps /
  q4 / 20Mbps）、720p（720 高 / 30fps / q5 / 10Mbps）；只影响输出，不改变只读边界。
- Android 首选 android_video.py 的 MediaCodec/H.264 直连，浏览器 WebCodecs 解码；
  此处保留组件缺失时的 screenrecord/MJPEG 兼容通道。该通道由 ffmpeg
  解码；native 保持**原生分辨率**（不 scale、不 -r），发送侧按 60Hz 重定时，把 adb
  成簇交付的帧平滑后只发最新帧；1080p/720p 按档位缩放并限帧。静态画面下 screenrecord
  可能迟迟不吐完整帧，此时用一次 screencap 截图兜底首帧。
- iPhone：ffmpeg avfoundation 采集有线投屏设备（需在手机上信任本机），
  不缩小分辨率、不额外限帧后编码成 MJPEG；不实现无线 AirPlay 接收端。
- 画面只在 127.0.0.1 上传输；Android 的触控/按键由 mirror_control.py 经 adb 注入，
  iPhone 控制另由 iphone_control.py 负责。本模块不上传任何画面。
- 不引入第三方 Python 依赖，HTTP/JPEG 分帧都用标准库完成。
"""
from __future__ import annotations

import http.server
import json
import os
import queue
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Sequence

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"


def wait_for_android_adb_device(
    adb_path: str | None,
    serial: str,
    timeout: float = 8.0,
) -> bool:
    """等待 adb server 重新枚举到设备；仅用于推送失败后的只读回退。"""
    if not adb_path or not serial:
        return False
    executable = adb_path
    if not os.path.isabs(executable):
        executable = shutil.which(executable) or executable
    deadline = time.monotonic() + timeout
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    while True:
        try:
            result = subprocess.run(
                [executable, "devices"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=6.0,
                creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            result = None
        if result is not None and result.returncode == 0:
            for line in result.stdout.decode("utf-8", "replace").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0] == serial and parts[1] == "device":
                    return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)
MAX_JPEG_BYTES = 8 * 1024 * 1024
MAX_BUFFER_BYTES = 16 * 1024 * 1024
MIRROR_JPEG_QUALITY = 3
ANDROID_CAPTURE_BITRATE = 50_000_000
BOUNDARY = "pmdframe"
FIRST_FRAME_TIMEOUT_SECONDS = 8.0
# iPhone 首次使用必须等用户在系统弹窗里允许相机/屏幕采集权限，
# helper 内部最多等 60 秒；列表调用不能按 Android 的 8 秒提前杀掉。
IPHONE_CAPTURE_PERMISSION_WAIT_SECONDS = 60.0
IPHONE_CAPTURE_LIST_TIMEOUT_SECONDS = 70.0
# 原生 helper 在同一进程完成授权、发现和采集；首次授权最多等 60 秒，
# 不能先启动一次 --list 再关闭屏幕通道。还需给发现和首帧留足时间。
IPHONE_FIRST_FRAME_TIMEOUT_SECONDS = 90.0
# 动态画面通常几百毫秒就有首帧；等不到时用 screencap 截一张静态首帧兜底。
BOOTSTRAP_FRAME_WAIT_SECONDS = 0.8
CLIENT_QUEUE_SIZE = 2
MAX_ERROR_CHARS = 240
# Android native 不锁帧：ffmpeg 用 passthrough 尽快吐出所有解码帧，Python 侧按
# 60Hz 只把“最新帧”写给客户端。屏幕静止时最多重复 0.25 秒就停下，避免空转占带宽。
NATIVE_ANDROID_FPS = 60
PACER_COAST_SECONDS = 0.25
# Windows 上每次 adb / ffmpeg 都是控制台程序，不隐藏会反复闪黑窗；POSIX 为 0。
_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class MirrorError(RuntimeError):
    """投屏不可用时抛出的中文错误。"""


MirrorQuality = Literal["native", "1080p", "720p"]
MIRROR_QUALITIES: tuple[MirrorQuality, ...] = ("native", "1080p", "720p")
_QUALITY_PROFILE_FIELDS: tuple[str, ...] = ("name", "height", "fps", "jpeg_quality", "bitrate")


@dataclass(frozen=True)
class MirrorQualityProfile:
    """一档投屏输出参数。

    冻结 dataclass 便于比较和防止运行中篡改；同时提供只读的字典式访问，
    兼容按 profile["height"] 读取的旧写法。属性值不会包含设备 ID。
    """

    name: MirrorQuality
    height: int | None
    fps: int | None
    jpeg_quality: int
    bitrate: int

    def __getitem__(self, key: str) -> object:
        if key not in _QUALITY_PROFILE_FIELDS:
            raise KeyError(key)
        return getattr(self, key)

    def get(self, key: str, default: object = None) -> object:
        if key not in _QUALITY_PROFILE_FIELDS:
            return default
        return getattr(self, key)

    def keys(self) -> tuple[str, ...]:
        return _QUALITY_PROFILE_FIELDS

    def values(self) -> tuple[object, ...]:
        return tuple(getattr(self, key) for key in _QUALITY_PROFILE_FIELDS)

    def items(self) -> tuple[tuple[str, object], ...]:
        return tuple((key, getattr(self, key)) for key in _QUALITY_PROFILE_FIELDS)

    def __iter__(self):
        return iter(_QUALITY_PROFILE_FIELDS)

    def __len__(self) -> int:
        return len(_QUALITY_PROFILE_FIELDS)


# 兼容可能按类名导入的调用方。
QualityProfile = MirrorQualityProfile

MIRROR_QUALITY_PROFILES: dict[MirrorQuality, MirrorQualityProfile] = {
    "native": MirrorQualityProfile(
        name="native",
        height=None,
        fps=None,
        jpeg_quality=MIRROR_JPEG_QUALITY,
        bitrate=ANDROID_CAPTURE_BITRATE,
    ),
    "1080p": MirrorQualityProfile(
        name="1080p",
        height=1080,
        fps=30,
        jpeg_quality=4,
        bitrate=20_000_000,
    ),
    "720p": MirrorQualityProfile(
        name="720p",
        height=720,
        fps=30,
        jpeg_quality=5,
        bitrate=10_000_000,
    ),
}
# 兼容按全大写常量名读取的调用方；不要另建一份可变副本。
QUALITY_PROFILES = MIRROR_QUALITY_PROFILES


def normalize_quality(value: str | None) -> MirrorQuality:
    """把可选档位规范成三档之一；None/空字符串按 native 处理。"""
    if value is None:
        return "native"
    if not isinstance(value, str):
        raise MirrorError("不支持的投屏画质档位；仅支持 native、1080p、720p。")
    text = value.strip()
    if not text:
        return "native"
    if text in MIRROR_QUALITY_PROFILES:
        return text  # type: ignore[return-value]
    # 不把任意长输入整段回显到界面；截断只用于错误提示。
    raise MirrorError(
        "不支持的投屏画质档位：" + text[:20] + "；仅支持 native、1080p、720p。"
    )


def quality_profile(quality: str | None = "native") -> MirrorQualityProfile:
    """返回档位的冻结参数；非法档位抛出中文 MirrorError。"""
    return MIRROR_QUALITY_PROFILES[normalize_quality(quality)]


def display_dimensions(
    width: int | None, height: int | None, quality: str | None = "native"
) -> tuple[int, int]:
    """Windows iPhone 的画质只在渲染端缩放，返回保持宽高比的显示尺寸。

    短边对齐 1080/720；长边向下取偶数，和原生采集 helper 的几何计算保持一致。
    源画面不大于目标档位时原样返回，避免无意义放大。非法尺寸返回 (0, 0)，
    由调用方保留原始日志占位。
    """
    if not width or not height or width <= 0 or height <= 0:
        return (0, 0)
    profile = quality_profile(quality)
    if profile.height is None:
        return (int(width), int(height))
    target = int(profile.height)
    short = min(width, height)
    if short <= target:
        return (int(width), int(height))
    def even_floor(value: float) -> int:
        return max(2, int(value) // 2 * 2)

    if width >= height:
        return (even_floor(width * target / height), target)
    return (target, even_floor(height * target / width))


def _quality_output_args(profile: MirrorQualityProfile) -> list[str]:
    """按档位生成输出端缩放/限帧参数；native 返回空列表。"""
    args: list[str] = []
    if profile.height is not None:
        args.extend(["-vf", f"scale=-2:{profile.height}"])
    if profile.fps is not None:
        args.extend(["-r", str(profile.fps)])
    return args


def _log(message: str) -> None:
    sys.stderr.write("[mirror] " + message + "\n")
    sys.stderr.flush()


# ---------- 性能日志窗口 ----------
# 投屏性能日志常开、按窗口聚合：默认每 5 秒收口一次，start/stop/画质切换/
# 旋转重启也收口。只保留最近 300 个耗时样本计算分位数，不累积无界列表；
# 字段里不写设备 ID、设备名或媒体文件名。逐帧明细只在前 30 帧输出。
MIRROR_STATS_WINDOW_SECONDS = 5.0
MIRROR_STATS_MAX_SAMPLES = 300
MIRROR_FRAME_DETAIL_LIMIT = 30
# 源端超过该时长没有新画面就标记 stalled=1。屏幕长时间静止时 screenrecord
# 本身就可能不吐完整帧，所以它只是诊断信号，不代表投屏故障。
MIRROR_STALL_SECONDS = 2.0
# stop 日志的固定原因词表；未知值一律回落，避免日志出现任意文本。
MIRROR_STOP_REASONS: tuple[str, ...] = (
    "user",
    "device",
    "error",
    "rotate",
    "quality-change",
)


def debug_logging_enabled() -> bool:
    """沿用 sidecar 的调试开关；默认 info 级只输出窗口汇总。"""
    return os.environ.get("PHONE_MEDIA_SIDECAR_DEBUG") == "1"


def percentile_nearest_rank(values: Sequence[float], ratio: float) -> float:
    """最近秩分位数（ratio 取 0–1）；空样本返回 0。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    index = int(round((len(ordered) - 1) * float(ratio)))
    return float(ordered[max(0, min(len(ordered) - 1, index))])


def _format_ms(value: float) -> str:
    return "%.1f" % float(value)


def _format_max(value: float) -> str:
    number = float(value)
    return str(int(number)) if number.is_integer() else _format_ms(number)


def sanitize_log_text(
    text: object, *, identifiers: Sequence[str] = (), limit: int = MAX_ERROR_CHARS
) -> str:
    """把错误文本压成单行、替换设备标识并截断；纯函数便于单测。"""
    collapsed = " ".join(str(text or "").split())
    for identifier in identifiers:
        if identifier:
            collapsed = collapsed.replace(str(identifier), "<device>")
    if len(collapsed) > int(limit):
        collapsed = collapsed[: max(0, int(limit))] + "…"
    return collapsed


def average_rate(frames: int, elapsed_ms: float) -> float:
    """按总时长折算平均 fps；时长为 0 时返回 0，避免除零。"""
    seconds = max(0.0, float(elapsed_ms)) / 1000.0
    return max(0, int(frames)) / seconds if seconds > 0.0 else 0.0


def average_kbps(byte_count: int, elapsed_ms: float) -> float:
    """按总时长折算平均码率（kbps）；时长为 0 时返回 0。"""
    seconds = max(0.0, float(elapsed_ms)) / 1000.0
    return max(0, int(byte_count)) * 8.0 / seconds / 1000.0 if seconds > 0.0 else 0.0


def normalize_stop_reason(reason: object, *, fallback: str = "user") -> str:
    """把停止原因规范成固定词表之一；未知值回落，避免日志出现任意文本。"""
    text = str(reason or "").strip().lower()
    return text if text in MIRROR_STOP_REASONS else fallback


def tag_stop_reason(session: object, reason: str) -> None:
    """给会话打上仅用于日志的停止原因。

    管理器的停止路径必须继续用无参 stop()（测试替身也按这个契约实现），
    所以这里只写私有字段，不改变调用方式。
    """
    try:
        setattr(session, "_stop_reason", normalize_stop_reason(reason))
    except Exception:  # noqa: BLE001 - 日志标记失败不能影响会话管理
        pass


class WindowStats:
    """固定窗口计数器 + 有界耗时样本，flush 时输出一行 key=value。

    采集线程、发送节流线程和每个客户端线程都会写入；所有状态由自身锁保护。
    flush 后窗口清空并重新计时，因此不会跨窗口累积，也不会无限增长。
    """

    def __init__(
        self,
        log: Callable[[str], None],
        *,
        window_seconds: float = MIRROR_STATS_WINDOW_SECONDS,
        max_samples: int = MIRROR_STATS_MAX_SAMPLES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._log = log
        self._window_seconds = max(0.1, float(window_seconds))
        self._max_samples = max(1, int(max_samples))
        self._clock = clock
        self._lock = threading.Lock()
        self._counters: dict[str, int] = {}
        self._maxima: dict[str, float] = {}
        self._samples: dict[str, deque[float]] = {}
        self._started_at = clock()
        self._seq = 0

    def count(self, name: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + int(amount)

    def observe(self, name: str, value_ms: float) -> None:
        value = float(value_ms)
        if value < 0.0 or value != value:
            return
        with self._lock:
            series = self._samples.get(name)
            if series is None:
                series = deque(maxlen=self._max_samples)
                self._samples[name] = series
            series.append(value)

    def maximum(self, name: str, value: float) -> None:
        number = float(value)
        with self._lock:
            current = self._maxima.get(name)
            if current is None or number > current:
                self._maxima[name] = number

    def maybe_flush(
        self,
        *,
        derive: Callable[[dict[str, int], float], list[tuple[str, object]]] | None = None,
        counter_order: tuple[str, ...] = (),
    ) -> bool:
        with self._lock:
            due = self._clock() - self._started_at >= self._window_seconds
        if not due:
            return False
        return self.flush(derive=derive, counter_order=counter_order)

    def flush(
        self,
        *,
        reason: str = "",
        derive: Callable[[dict[str, int], float], list[tuple[str, object]]] | None = None,
        counter_order: tuple[str, ...] = (),
    ) -> bool:
        """收口当前窗口；没有样本时返回 False（不输出空行）。"""
        with self._lock:
            now = self._clock()
            elapsed_ms = max(0.0, (now - self._started_at) * 1000.0)
            counters = dict(self._counters)
            maxima = dict(self._maxima)
            samples = {name: list(series) for name, series in self._samples.items()}
            self._counters.clear()
            self._maxima.clear()
            self._samples.clear()
            self._started_at = now
            if not counters and not maxima and not samples:
                return False
            self._seq += 1
            seq = self._seq
        fields: list[tuple[str, object]] = [
            ("seq", seq),
            ("windowMs", int(round(elapsed_ms))),
        ]
        if reason and reason != "window":
            fields.append(("reason", reason))
        if derive is not None:
            try:
                fields.extend(derive(dict(counters), elapsed_ms))
            except Exception:  # noqa: BLE001 - 派生字段失败不能影响投屏
                pass
        ordered = [name for name in counter_order if name in counters]
        ordered.extend(name for name in sorted(counters) if name not in ordered)
        for name in ordered:
            fields.append((name, counters[name]))
        for name in sorted(maxima):
            fields.append((name + "Max", _format_max(maxima[name])))
        for name in sorted(samples):
            values = samples[name]
            fields.append((name + "P50", _format_ms(percentile_nearest_rank(values, 0.5))))
            fields.append((name + "P95", _format_ms(percentile_nearest_rank(values, 0.95))))
        self._log("stats " + " ".join(str(key) + "=" + str(value) for key, value in fields))
        return True


def _which(name: str) -> str | None:
    return shutil.which(name)


def extract_jpeg_frames(buffer: bytes) -> tuple[list[bytes], bytes]:
    """从字节流里切出完整 JPEG；返回 (完整帧, 未完成的尾部)。

    不依赖 PIL：只看 SOI/EOI，足够处理 ffmpeg 的 image2pipe 输出。
    """
    frames: list[bytes] = []
    data = buffer
    while True:
        start = data.find(JPEG_SOI)
        if start < 0:
            # 分块读取时 SOI 可能被切在块边界：末尾 0xFF 是下一块 0xD8 的前缀，
            # 必须留到下一次拼接；其余无 SOI 字节可以安全丢弃，保持缓冲有界。
            if data.endswith(b"\xff"):
                return frames, b"\xff"
            return frames, b""
        if start:
            data = data[start:]
        end = data.find(JPEG_EOI, 2)
        if end < 0:
            # 超过上限仍未等来 EOI：说明这帧已损坏，整段丢弃等下一个 SOI 重新同步，
            # 不能保留尾部（丢掉 SOI 后残留字节会一直粘在后续帧前面）。
            if len(data) > MAX_BUFFER_BYTES:
                return frames, b""
            return frames, data
        frames.append(data[: end + 2])
        data = data[end + 2 :]


def jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    """读取 JPEG SOF 段里的宽高，避免为了尺寸再启动一次解码。"""
    if not data.startswith(JPEG_SOI):
        return None
    index = 2
    length = len(data)
    while index + 4 <= length:
        if data[index] != 0xFF:
            index += 1
            continue
        while index < length and data[index] == 0xFF:
            index += 1
        if index >= length:
            return None
        marker = data[index]
        index += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if index + 2 > length:
            return None
        segment_length = int.from_bytes(data[index : index + 2], "big")
        if segment_length < 2 or index + segment_length > length:
            return None
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            if segment_length < 7:
                return None
            height = int.from_bytes(data[index + 3 : index + 5], "big")
            width = int.from_bytes(data[index + 5 : index + 7], "big")
            if width > 0 and height > 0:
                return width, height
            return None
        index += segment_length
    return None


def avfoundation_video_devices(ffmpeg: str) -> list[tuple[int, str]]:
    """执行 ffmpeg 的设备列表查询，返回 [(index, name)]。失败返回空列表。"""
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    lines = (result.stderr or "").splitlines() + (result.stdout or "").splitlines()
    devices: list[tuple[int, str]] = []
    in_video = False
    for line in lines:
        if "AVFoundation video devices:" in line:
            in_video = True
            continue
        if "AVFoundation audio devices:" in line:
            break
        if not in_video:
            continue
        match = re.search(r"\[(\d+)\]\s+(.+?)\s*$", line)
        if match:
            devices.append((int(match.group(1)), match.group(2).strip()))
    return devices


_IPHONE_DEVICE_NAME = re.compile(r"iphone|ipad", re.IGNORECASE)
# ffmpeg 在多个同名采集设备后追加 " (2)" 一类的序号；这是展示后缀，不是设备
# 真实名称。比较时去掉它，才能发现“两台同名 iPhone”，而不是把序号当成区分。
_DEVICE_DUPLICATE_SUFFIX = re.compile(r"\s*\(\d+\)\s*$")


def _iphone_devices(devices: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [
        (index, name)
        for index, name in devices
        if _IPHONE_DEVICE_NAME.search(name)
    ]


def _normalize_device_label(value: str) -> str:
    text = " ".join(str(value or "").split()).strip().casefold()
    # iOS/macOS 的设备名可能用弯引号；与 ASCII 引号统一，避免同一台手机在
    # ideviceinfo（应用侧 DeviceName）与 AVFoundation 之间出现不同写法。
    return text.replace("’", "'").replace("‘", "'")


def _device_label_key(value: str) -> str:
    return _DEVICE_DUPLICATE_SUFFIX.sub("", _normalize_device_label(value)).strip()


def _ambiguous_iphone_error(devices: list[tuple[int, str]]) -> MirrorError:
    names = "、".join(name for _, name in devices[:6]) or "未知"
    return MirrorError(
        "检测到多台 iPhone，无法按设备标识唯一选择投屏通道，"
        "请断开其他 iPhone 后重试。当前可用视频设备：" + names
    )


def _unconfirmed_iphone_error(devices: list[tuple[int, str]]) -> MirrorError:
    names = "、".join(name for _, name in devices[:6]) or "未知"
    return MirrorError(
        "无法确认目标 iPhone 的 AVFoundation 通道：当前视频设备名称与所选设备的"
        "标识或名称不一致，无法安全选择投屏通道。请确认 iPhone 已通过 USB 连接并"
        "解锁，在手机上点「信任」后重试。当前可用视频设备：" + names
    )


def _ios_screen_error(devices: list[dict[str, str]], ambiguous: bool) -> MirrorError:
    names = "、".join(device["name"] for device in devices[:6]) or "未知"
    if ambiguous:
        return MirrorError(
            "检测到多台 iPhone 的屏幕采集设备，无法按设备名称唯一选择投屏通道，"
            "请断开其他 iPhone 后重试。当前可用屏幕采集设备：" + names
        )
    return MirrorError(
        "无法确认目标 iPhone 的屏幕采集设备：当前屏幕采集设备名称与所选设备的"
        "名称不一致，无法安全选择投屏通道。请确认 iPhone 已通过 USB 连接并解锁，"
        "在手机上点「信任」后重试。当前可用屏幕采集设备：" + names
    )


def select_iphone_capture_device(
    devices: list[tuple[int, str]],
    identifier: str,
    device_name: str,
) -> tuple[int, str] | None:
    """选择与当前 iPhone 对应的 AVFoundation 采集通道。

    ffmpeg 的 avfoundation 设备列表只提供 index 与 localizedName，不暴露
    AVFoundation uniqueID/UDID，因此不能把 identifier 当成采集索引。这里只
    接受确定性映射：identifier 出现在设备名中，或应用侧 DeviceName 能唯一
    对应到一台设备。即使只有一台 iPhone，也必须能通过这两种方式之一确认；
    无法确认时抛 MirrorError，绝不按列表顺序猜第一台。
    """
    candidates = _iphone_devices(devices)
    if not candidates:
        return None

    # 多台 iPhone 必须先有当前设备标识，否则无法排除按列表顺序猜测的风险。
    if len(candidates) > 1 and not str(identifier or "").strip():
        raise _ambiguous_iphone_error(candidates)

    wanted_identifier = _normalize_device_label(identifier)
    if wanted_identifier:
        id_matches = [
            candidate
            for candidate in candidates
            if wanted_identifier in _normalize_device_label(candidate[1])
        ]
        if len(id_matches) == 1:
            return id_matches[0]
        if len(id_matches) > 1:
            raise _ambiguous_iphone_error(candidates)

    wanted_name = _device_label_key(device_name)
    if wanted_name:
        keyed = [
            (candidate, _device_label_key(candidate[1]))
            for candidate in candidates
        ]
        exact = [candidate for candidate, key in keyed if key == wanted_name]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            # 同名或仅差 ffmpeg 序号后缀的两台 iPhone 无法分辨，必须拒绝。
            raise _ambiguous_iphone_error(candidates)
        # ffmpeg 可能给设备名加 “ Camera” 等展示后缀；只在唯一命中时采用。
        contained = [candidate for candidate, key in keyed if wanted_name in key]
        if len(contained) == 1:
            return contained[0]

    if len(candidates) == 1:
        raise _unconfirmed_iphone_error(candidates)
    raise _ambiguous_iphone_error(candidates)


def iphone_mirror_supported() -> bool:
    """旧 AVFoundation/MJPEG 通道门禁；Windows 使用独立 QuickTime 会话。"""
    return sys.platform == "darwin"


# iPhone 屏幕在 CoreMediaIO 里是 muxed external 设备，ffmpeg avfoundation
# 只枚举 video 设备，拿不到它；由原生 helper 设置屏幕采集开关并输出连续 JPEG。
IOS_CAPTURE_HELPER_NAME = "pmd-ios-capture"
IOS_CAPTURE_JPEG_QUALITY = {"native": 0.72, "1080p": 0.6, "720p": 0.5}


def ios_capture_helper_path() -> str | None:
    """返回原生 iOS 采集 helper 的路径；未安装或不可执行时返回 None。"""
    explicit = os.environ.get("PMD_IOS_CAPTURE")
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    # 源码树：desktop/native/pmd-ios-capture；安装包：Resources/app/native/...
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(os.path.dirname(here), "native", IOS_CAPTURE_HELPER_NAME))
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def ios_capture_devices(helper: str) -> list[dict[str, str]]:
    """返回屏幕设备；权限/组件错误抛错，成功且无设备才返回空列表。"""
    try:
        result = subprocess.run(
            [helper, "--list"],
            capture_output=True,
            text=True,
            timeout=IPHONE_CAPTURE_LIST_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MirrorError(
            "等待 iPhone 采集组件超时。首次使用请在 Mac 上允许 Phone Media 访问摄像头后重试。"
        ) from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise MirrorError("无法启动 iPhone 采集组件，请重新安装应用后重试。") from exc
    if result.returncode == 10:
        raise MirrorError(
            "Mac 未允许 Phone Media 访问摄像头。请在 Mac 系统设置 → 隐私与安全性 → "
            "摄像头中打开 Phone Media 后重试；此授权不在 iPhone 上显示。"
        )
    if result.returncode == 11:
        raise MirrorError("等待 Mac 摄像头授权超时，请在 Mac 上允许 Phone Media 后重试。")
    if result.returncode != 0:
        # helper 的任意 stderr 可能包含设备名称/标识，不直接交给界面。
        raise MirrorError("iPhone 采集组件枚举失败，请重新连接 iPhone 后重试。")
    try:
        payload = json.loads(result.stdout or "[]")
    except (TypeError, ValueError) as exc:
        raise MirrorError("iPhone 采集组件返回了无效的设备信息，请重新安装应用后重试。") from exc
    if not isinstance(payload, list):
        raise MirrorError("iPhone 采集组件返回了无效的设备信息，请重新安装应用后重试。")
    devices: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        unique_id = str(item.get("uniqueId") or "").strip()
        name = str(item.get("name") or "").strip()
        if unique_id and name:
            devices.append(
                {
                    "name": name,
                    "uniqueId": unique_id,
                    "model": str(item.get("model") or ""),
                }
            )
    return devices


def select_ios_capture_device(
    devices: list[dict[str, str]],
    device_name: str,
) -> dict[str, str]:
    """按应用侧 DeviceName 唯一选择 iPhone 屏幕采集设备。

    AVFoundation 暴露的是 iPhone 的本地名称与自家 uniqueID，不含 idevice 的
    UDID；因此只接受名称唯一匹配。没有名称、名称不匹配或同名多台都拒绝，
    绝不按列表顺序猜第一台。
    """
    wanted = _device_label_key(device_name)
    if not wanted:
        raise _ios_screen_error(devices, ambiguous=True)
    exact = [device for device in devices if _device_label_key(device["name"]) == wanted]
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        raise _ios_screen_error(exact, ambiguous=True)
    raise _ios_screen_error(devices, ambiguous=False)


def iphone_capture_command(
    helper: str,
    device_name: str,
    quality: str | None = "native",
) -> list[str]:
    profile = quality_profile(quality)
    if not isinstance(device_name, str) or not device_name.strip():
        raise MirrorError("无法读取所选 iPhone 的设备名称，请刷新设备列表后重试。")
    command = [helper, "--device-name", device_name]
    if profile.height is not None:
        command += ["--max-height", str(profile.height)]
    command += [
        "--fps",
        str(profile.fps or 30),
        "--jpeg-quality",
        str(IOS_CAPTURE_JPEG_QUALITY[profile.name]),
    ]
    return command


def android_encoder_command(ffmpeg: str, quality: str | None = "native") -> list[str]:
    profile = quality_profile(quality)
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
    if profile.height is not None:
        # 缩放档位要限帧：裸 H.264 没有时间戳，按到达时间打时间戳，避免 ffmpeg
        # 默认 25fps 假设让“限制 30fps”失效或播放节奏失真。
        args += ["-use_wallclock_as_timestamps", "1"]
    args += ["-f", "h264", "-i", "pipe:0", "-an"]
    if profile.height is None:
        # native 不锁帧：passthrough 保留所有解码帧，交给 Python 侧的 60Hz 节流器
        # 决定最终发送节奏。若让 ffmpeg 默认 CFR25，约一半源帧会被直接丢掉。
        args += ["-fps_mode", "passthrough"]
    args += _quality_output_args(profile)
    args += ["-flush_packets", "1", "-f", "mjpeg", "-q:v", str(profile.jpeg_quality), "pipe:1"]
    return args


def android_capture_command(
    adb: str, identifier: str, quality: str | None = "native"
) -> list[str]:
    profile = quality_profile(quality)
    return [
        adb,
        "-s",
        identifier,
        "exec-out",
        "screenrecord",
        "--time-limit",
        "0",
        "--bit-rate",
        str(profile.bitrate),
        "--output-format",
        "h264",
        "-",
    ]


def android_screencap_command(adb: str, identifier: str) -> list[str]:
    """静态画面下 screenrecord 可能长时间不吐首帧，用一张 PNG 截图兜底。"""
    return [adb, "-s", identifier, "exec-out", "screencap", "-p"]


def png_to_jpeg_command(ffmpeg: str, quality: str | None = "native") -> list[str]:
    profile = quality_profile(quality)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "png_pipe",
        "-i",
        "pipe:0",
        "-frames:v",
        "1",
        # 兜底首帧与真实流使用同一档位，避免静态画面和动态画面尺寸/清晰度跳变。
        *_quality_output_args(profile),
        "-f",
        "mjpeg",
        "-q:v",
        str(profile.jpeg_quality),
        "pipe:1",
    ]


def iphone_encoder_command(
    ffmpeg: str, device_index: int, quality: str | None = "native"
) -> list[str]:
    profile = quality_profile(quality)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "avfoundation",
        "-framerate",
        "30",
        "-capture_cursor",
        "0",
        "-i",
        f"{device_index}:none",
        "-an",
        # 采集率仍由上面的 -framerate 30 决定；native 不再额外缩放/限帧，
        # 1080p/720p 才按档位追加输出参数（iPhone 投屏路径尚未真机验证）。
        *_quality_output_args(profile),
        "-f",
        "mjpeg",
        "-q:v",
        str(profile.jpeg_quality),
        "pipe:1",
    ]


def _terminate_process(process: subprocess.Popen[bytes] | None, timeout: float = 2.0) -> None:
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
    except OSError:
        pass


def _terminate_processes(
    processes: list[subprocess.Popen[bytes]], timeout: float = 1.0
) -> None:
    """先给所有进程发 SIGTERM，再统一等；避免逐个等待累加成数秒。"""
    pending = [proc for proc in processes if proc.poll() is None]
    for proc in pending:
        try:
            proc.terminate()
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    for proc in pending:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            proc.wait(timeout=remaining)
        except (subprocess.TimeoutExpired, OSError):
            pass
    for proc in pending:
        if proc.poll() is not None:
            continue
        try:
            proc.kill()
            proc.wait(timeout=0.5)
        except (subprocess.TimeoutExpired, OSError):
            pass


class MirrorSession:
    """一次投屏会话：捕获进程 + MJPEG HTTP 服务 + 多客户端广播。"""

    def __init__(
        self,
        *,
        device_key: str,
        device_kind: str,
        device_name: str,
        identifier: str,
        adb_path: str | None = None,
        ffmpeg_path: str | None = None,
        quality: str | None = "native",
        audio: bool = False,
        log: Callable[[str], None] = _log,
    ) -> None:
        self.device_key = device_key
        self.device_kind = device_kind
        self.device_name = device_name
        self.identifier = identifier
        # 可注入的工具路径优先于 PATH 查找；生产调用保持 None，沿用现有行为。
        self._adb_path = adb_path
        self._ffmpeg_path = ffmpeg_path
        self.quality = normalize_quality(quality)
        # 默认不采集声音：iOS 不创建音频输出就不会请求麦克风权限。
        self._audio_enabled = bool(audio)
        self._profile = quality_profile(self.quality)
        self.token = secrets.token_urlsafe(18)
        self._log = log
        self._stop = threading.Event()
        self._first_frame = threading.Event()
        self._lock = threading.Lock()
        self._clients: set[queue.Queue[bytes | None]] = set()
        self._latest: bytes | None = None
        self._frames = 0
        self._sent_frames = 0
        # 发送给客户端的字节数，用于 stop 时给出平均码率；只做日志统计。
        self._sent_bytes = 0
        self._last_publish_at = 0.0
        self._width: int | None = None
        self._height: int | None = None
        self._error: str | None = None
        # 仅用于 stop 日志的停止原因（user/device/error/rotate/quality-change）；
        # 管理器和重启流程只写这个字段，不改变 stop() 的调用方式。
        self._stop_reason = ""
        self._server: _MirrorHTTPServer | None = None
        self._port: int | None = None
        self._procs: list[subprocess.Popen[bytes]] = []
        self._threads: list[threading.Thread] = []
        self._stderr_tail: deque[str] = deque(maxlen=12)
        self._started = False
        self._stopped = False
        self._stop_lock = threading.RLock()
        # 采集进程可以按需重建（屏幕旋转后 screenrecord 不会改帧尺寸），
        # generation 用来让旧读取线程在重建后静默退出，不把旧进程的 EOF
        # 当成新采集失败。
        self._capture_lock = threading.Lock()
        self._capture_generation = 0
        # 性能统计：start 时重置窗口；stop/重启/每 5 秒收口。
        self._started_at = 0.0
        self._stats = WindowStats(self._log)
        self._record_lock = threading.Lock()
        self._recorder: object | None = None
        self._completed_recording: dict | None = None

    _STATS_COUNTER_ORDER = (
        "captured",
        "encoded",
        "sent",
        "dropped",
        "rejected",
        "bytes",
    )

    # ---------- 状态 ----------

    @property
    def active(self) -> bool:
        return self._started and not self._stop.is_set() and self._error is None

    @property
    def port(self) -> int | None:
        return self._port

    @property
    def profile(self) -> MirrorQualityProfile:
        """本次会话实际使用的画质参数（只读）。"""
        return self._profile

    def _sanitize(self, message: str) -> str:
        return sanitize_log_text(message, identifiers=(self.identifier,))

    def status(self) -> dict:
        result = {
            "active": self.active,
            "sessionId": self.token,
            "deviceKey": self.device_key,
            "deviceName": self.device_name,
            "deviceKind": self.device_kind,
            "width": self._width,
            "height": self._height,
            "frames": self._frames,
            "sentFrames": self._sent_frames,
            "error": self._error,
            "quality": self.quality,
            "transport": "mjpeg",
            "recording": self.recording_status(),
        }
        if self.device_kind == "android":
            result["controlTransport"] = "adb"
        return result

    # ---------- 录屏 ----------

    def _discard_completed_recording_locked(self) -> None:
        old = self._completed_recording
        self._completed_recording = None
        if isinstance(old, dict) and not old.get("_registered"):
            raw_path = old.get("path")
            if isinstance(raw_path, str) and raw_path:
                try:
                    Path(raw_path).unlink(missing_ok=True)
                except OSError:
                    pass

    def _handle_recorder_auto_stop(self, result: dict) -> None:
        with self._record_lock:
            if self._recorder is not None and getattr(self._recorder, "recording_id", None) == result.get("token"):
                self._recorder = None
            self._discard_completed_recording_locked()
            self._completed_recording = dict(result)
        self._log(
            "record auto-stopped reason=%s codec=%s frames=%s durationMs=%s bytes=%s"
            % (
                result.get("autoStopReason") or "auto",
                result.get("codec") or "?",
                result.get("frames", 0),
                result.get("durationMs", 0),
                result.get("size", 0),
            )
        )

    def start_recording(self, recording_id: str, target_path: Path) -> dict:
        from mirror_recorder import MjpegFfmpegRecorder

        with self._record_lock:
            if not self.active:
                raise MirrorError("投屏尚未启动，无法开始录屏。")
            if self._recorder is not None and getattr(self._recorder, "active", False):
                raise MirrorError("当前已在录屏中。")
            self._discard_completed_recording_locked()
            with self._lock:
                initial_jpeg = self._latest
                width = self._width
                height = self._height
            ffmpeg = self._resolve_tool("ffmpeg", self._ffmpeg_path)
            recorder = MjpegFfmpegRecorder(
                recording_id=recording_id,
                target_path=target_path,
                ffmpeg_path=ffmpeg,
                initial_jpeg=initial_jpeg,
                width=width,
                height=height,
            )
            self._recorder = recorder
            self._log("record start codec=mjpeg-h264 size=%sx%s" % (width, height))
            return recorder.status()

    def stop_recording(self) -> dict:
        with self._record_lock:
            recorder = self._recorder
            self._recorder = None
            completed = self._completed_recording
            self._completed_recording = None
        if recorder is not None:
            result = recorder.stop()
            self._log(
                "record stopped codec=%s frames=%s durationMs=%s bytes=%s size=%sx%s"
                % (
                    result.get("codec") or "?",
                    result.get("frames", 0),
                    result.get("durationMs", 0),
                    result.get("size", 0),
                    result.get("width") or "?",
                    result.get("height") or "?",
                )
            )
            return result
        if completed is not None:
            return dict(completed)
        raise MirrorError("当前没有正在进行的录屏。")

    def clear_completed_recording(self, recording_id: str | None = None) -> None:
        with self._record_lock:
            if self._completed_recording is None:
                return
            if recording_id is None or self._completed_recording.get("token") == recording_id:
                self._completed_recording = None

    def mark_completed_recording_registered(self, recording_id: str) -> None:
        with self._record_lock:
            if self._completed_recording is not None and self._completed_recording.get("token") == recording_id:
                self._completed_recording["_registered"] = True

    def recording_status(self) -> dict:
        with self._record_lock:
            recorder = self._recorder
            completed = self._completed_recording
        if recorder is not None and getattr(recorder, "active", False):
            state = recorder.status()
            state["completed"] = None
            return state
        return {
            "active": False,
            "recordingId": None,
            "durationMs": 0,
            "bytes": 0,
            "completed": dict(completed) if isinstance(completed, dict) else None,
        }

    def _offer_recorder_jpeg(self, frame: bytes, width: int | None, height: int | None) -> None:
        with self._record_lock:
            recorder = self._recorder
        if recorder is not None and hasattr(recorder, "offer_jpeg"):
            recorder.offer_jpeg(frame, width, height)

    def _abort_recording(self) -> None:
        with self._record_lock:
            recorder = self._recorder
            self._recorder = None
            self._discard_completed_recording_locked()
        if recorder is not None:
            try:
                recorder.abort()
            except Exception:  # noqa: BLE001
                pass

    # ---------- 启停 ----------

    def _resolve_tool(self, name: str, explicit: str | None) -> str | None:
        """显式注入的工具路径优先，未注入时才回退到 PATH 查找。"""
        if explicit is not None:
            return explicit
        return _which(name)

    def _capture_commands(self) -> tuple[str | None, list[str] | None, list[str]]:
        """解析当前设备对应的采集与编码命令。"""
        if self.device_kind == "android":
            adb = self._resolve_tool("adb", self._adb_path)
            if adb is None:
                raise MirrorError("没有找到 adb，无法启动 Android 投屏。")
            producer_cmd = android_capture_command(adb, self.identifier, self.quality)
            ffmpeg = self._resolve_tool("ffmpeg", self._ffmpeg_path)
            if ffmpeg is None:
                raise MirrorError("没有找到 ffmpeg，无法启动 Android 投屏。")
            encoder_cmd = android_encoder_command(ffmpeg, self.quality)
            return adb, producer_cmd, encoder_cmd
        if self.device_kind == "iphone":
            helper = ios_capture_helper_path()
            if helper is not None:
                # native helper 自己按名称唯一选择，再在同一进程内绑定 uniqueID。
                # --list 探测会关闭并释放 CMIO 屏幕通道，禁止在采集前做第二次启动。
                return None, None, iphone_capture_command(
                    helper, self.device_name, self.quality
                )
            # 旧构建或未打包 helper 时保留 ffmpeg 探测，至少给出可诊断的通道列表；
            # ffmpeg 只能看到 iPhone 相机，看不到屏幕，真实投屏仍需要原生 helper。
            ffmpeg = self._resolve_tool("ffmpeg", self._ffmpeg_path)
            if ffmpeg is None:
                raise MirrorError("没有找到 iPhone 投屏组件，无法启动 iPhone 投屏。")
            devices = avfoundation_video_devices(ffmpeg)
            selected = select_iphone_capture_device(
                devices, self.identifier, self.device_name
            )
            if selected is None:
                names = "、".join(name for _, name in devices[:6]) or "无"
                raise MirrorError(
                    "没有找到 iPhone 投屏通道。请用 USB 连接并解锁 iPhone，"
                    "在手机上点「信任」后重试；当前可用视频设备：" + names
                )
            encoder_cmd = iphone_encoder_command(ffmpeg, selected[0], self.quality)
            return None, None, encoder_cmd
        raise MirrorError("当前设备不支持投屏：仅支持 Android 与 iPhone 的 USB 有线投屏。")

    def _launch_capture(self, producer_cmd: list[str] | None, encoder_cmd: list[str]) -> None:
        """启动一组 adb/ffmpeg 采集进程并接到当前 generation。"""
        generation = self._capture_generation
        try:
            if producer_cmd is not None:
                producer = subprocess.Popen(
                    producer_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=_CREATION_FLAGS,
                )
                self._procs.append(producer)
                encoder = subprocess.Popen(
                    encoder_cmd,
                    stdin=producer.stdout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=_CREATION_FLAGS,
                )
                if producer.stdout is not None:
                    producer.stdout.close()
                self._procs.append(encoder)
            else:
                encoder = subprocess.Popen(
                    encoder_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                    creationflags=_CREATION_FLAGS,
                )
                self._procs.append(encoder)
        except OSError as exc:
            raise MirrorError("无法启动投屏采集进程。") from exc

        for proc in self._procs:
            if proc.stderr is not None:
                thread = threading.Thread(
                    target=self._drain_stderr,
                    args=(proc,),
                    name="pmd-mirror-stderr",
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)
        reader = threading.Thread(
            target=self._read_frames,
            args=(encoder, generation),
            name="pmd-mirror-frames",
            daemon=True,
        )
        reader.start()
        self._threads.append(reader)

    def _target_fields(self) -> str:
        """start 日志里的目标参数：native 没有目标高度/帧率时只记码率。"""
        fields: list[str] = []
        if self._profile.height is not None:
            fields.append("targetHeight=%d" % self._profile.height)
        if self._profile.fps is not None:
            fields.append("targetFps=%d" % self._profile.fps)
        fields.append("targetKbps=%d" % max(0, int(self._profile.bitrate) // 1000))
        return "".join(" " + field for field in fields)

    def _phase(self, name: str, started_at: float, **fields: object) -> None:
        """输出一条阶段耗时；每个启动阶段只记一行。"""
        parts = [
            "phase",
            "name=" + name,
            "ms=" + _format_ms((time.perf_counter() - started_at) * 1000.0),
        ]
        parts.extend("%s=%s" % (key, value) for key, value in fields.items())
        self._log(" ".join(parts))

    def _tag_stop_reason(self, reason: str) -> None:
        """记录停止原因；只影响 stop 日志，不改变停止流程。"""
        self._stop_reason = normalize_stop_reason(reason)

    def _log_failure(self, phase: str, exc: BaseException) -> None:
        """失败只记阶段、异常类名与脱敏消息，避免命令/路径/设备信息。"""
        self._log(
            "failed phase=%s class=%s msg=%s"
            % (phase, type(exc).__name__, self._sanitize(str(exc)))
        )

    def start(self) -> dict:
        started_at = time.perf_counter()
        self._started_at = started_at
        self._stop_reason = ""
        self._log(
            "session start kind=%s quality=%s transport=mjpeg%s"
            % (self.device_kind, self.quality, self._target_fields())
        )
        # 平台门禁放在最前面：Windows 上根本不应该去查 avfoundation 设备或
        # 启动 ffmpeg，否则用户会看到一个与平台无关的“找不到设备”错误。
        if self.device_kind == "iphone" and not iphone_mirror_supported():
            error = MirrorError(
                "Windows 版暂不支持 iPhone 投屏（iPhone 采集依赖 macOS AVFoundation），"
                "请改用 Android 设备。"
            )
            self._log_failure("platform", error)
            raise error
        phase_started = time.perf_counter()
        try:
            adb, producer_cmd, encoder_cmd = self._capture_commands()
        except MirrorError as exc:
            self._log_failure("prepare", exc)
            raise
        self._phase("prepare", phase_started)

        phase_started = time.perf_counter()
        try:
            self._start_http_server()
            self._start_pacer()
        except MirrorError as exc:
            self._log_failure("bind", exc)
            raise
        self._phase("bind", phase_started)

        self._started = True
        with self._capture_lock:
            self._capture_generation += 1
        phase_started = time.perf_counter()
        try:
            self._launch_capture(producer_cmd, encoder_cmd)
        except MirrorError as exc:
            self._log_failure("spawn", exc)
            self._tag_stop_reason("error")
            self.stop()
            raise
        self._phase("spawn", phase_started)

        first_frame_timeout = (
            IPHONE_FIRST_FRAME_TIMEOUT_SECONDS
            if self.device_kind == "iphone"
            else FIRST_FRAME_TIMEOUT_SECONDS
        )
        deadline = time.monotonic() + first_frame_timeout
        bootstrap_published = False
        if self.device_kind == "android" and not self._first_frame.wait(
            BOOTSTRAP_FRAME_WAIT_SECONDS
        ):
            phase_started = time.perf_counter()
            bootstrap = self._capture_bootstrap_frame(adb)
            if bootstrap is not None and not self._first_frame.is_set():
                frames_before = self._frames
                self._publish(bootstrap)
                bootstrap_published = self._frames > frames_before
                if bootstrap_published:
                    self._log("bootstrap frame size=%d" % len(bootstrap))
            self._phase("bootstrap", phase_started, ok=int(bootstrap_published))
        remaining = max(0.0, deadline - time.monotonic())
        if not self._first_frame.wait(remaining):
            error = self._error or self._stderr_message() or "投屏画面启动超时，请重新连接。"
            self._log_failure("firstFrame", MirrorError(error))
            self._tag_stop_reason("error")
            self.stop()
            raise MirrorError(error)
        if self._error is not None:
            error = self._error
            self._log_failure("firstFrame", MirrorError(error))
            self._tag_stop_reason("error")
            self.stop()
            raise MirrorError(error)
        first_frame_ms = (time.perf_counter() - started_at) * 1000.0
        self._log(
            "phase name=firstFrame ms=%s source=%s"
            % (
                _format_ms(first_frame_ms),
                "bootstrap" if bootstrap_published else "encoder",
            )
        )
        self._log(
            "started kind=%s quality=%s transport=mjpeg size=%sx%s frames=%d totalMs=%s"
            % (
                self.device_kind,
                self.quality,
                self._width,
                self._height,
                self._frames,
                _format_ms((time.perf_counter() - started_at) * 1000.0),
            )
        )
        return self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")

    def _start_http_server(self) -> None:
        """Both video transports share the same authenticated loopback server."""
        # H.264 子类不经过 start()，也在这里记录统一会话起点，stop() 才能给出
        # totalMs；镜像通道的 start() 会更早写入自己的起点。
        if not self._started_at:
            self._started_at = time.perf_counter()
        try:
            self._server = _MirrorHTTPServer(("127.0.0.1", 0), _MirrorRequestHandler)
        except OSError as exc:
            raise MirrorError("无法启动本地投屏服务。") from exc
        self._server.session = self
        self._port = int(self._server.server_address[1])
        server_thread = threading.Thread(
            target=self._server.serve_forever,
            name="pmd-mirror-http",
            daemon=True,
        )
        server_thread.start()
        self._threads.append(server_thread)

    def _session_payload(self, url: str) -> dict:
        """start() 返回给主进程的会话信息；保留在方法里便于单测字段。"""
        # MJPEG 兼容通道由 Python 节流器按 60Hz 发送（源帧率高于 60 时丢多余帧，
        # 低于 60 时重复最新帧），所以这里返回实际发送上限；iPhone 采集固定 30 fps。
        if self._profile.fps is not None:
            fps = self._profile.fps
        else:
            fps = NATIVE_ANDROID_FPS if self.device_kind == "android" else 30
        payload = {
            "sessionId": self.token,
            "url": url,
            "deviceKey": self.device_key,
            "deviceName": self.device_name,
            "deviceKind": self.device_kind,
            "width": self._width,
            "height": self._height,
            "fps": fps,
            "quality": self.quality,
            "transport": "mjpeg",
        }
        if self.device_kind == "android":
            payload["controlTransport"] = "adb"
        return payload

    def restart_capture(self) -> bool:
        """在同一个 HTTP 会话内重建采集进程。

        Android 的 screenrecord 在启动时固定虚拟显示尺寸，手机旋转后画面仍会
        按旧尺寸输出，必须重启采集才能拿到新方向。HTTP server 与 token 不变，
        已连接客户端不用重连，新帧到达时 naturalWidth/naturalHeight 会更新。
        """
        started_at = time.perf_counter()
        with self._capture_lock:
            if not self._started or self._stop.is_set() or self._error is not None:
                return False
            self._capture_generation += 1
            procs = self._procs
            self._procs = []
        _terminate_processes(procs)
        self._stderr_tail.clear()
        try:
            adb, producer_cmd, encoder_cmd = self._capture_commands()
        except MirrorError as exc:
            self._fail(str(exc), phase="restart", error_class=type(exc).__name__)
            return False
        with self._capture_lock:
            if self._stop.is_set() or self._error is not None:
                return False
            try:
                self._launch_capture(producer_cmd, encoder_cmd)
            except MirrorError as exc:
                self._fail(str(exc), phase="restart", error_class=type(exc).__name__)
                return False
        # 静态画面下新采集可能迟迟没有完整帧，补一张当前方向的首帧，
        # 让窗口比例与画面在旋转后立刻更新。
        if adb is not None:
            generation = self._capture_generation
            before = self._frames
            deadline = time.monotonic() + BOOTSTRAP_FRAME_WAIT_SECONDS
            while time.monotonic() < deadline and self._frames == before:
                if self._stop.is_set() or generation != self._capture_generation:
                    break
                time.sleep(0.05)
            if (
                self._frames == before
                and generation == self._capture_generation
                and not self._stop.is_set()
            ):
                bootstrap = self._capture_bootstrap_frame(adb)
                if bootstrap is not None and self._frames == before:
                    self._publish(bootstrap)
                    self._log("bootstrap frame size=%d" % len(bootstrap))
        if self._error is not None:
            return False
        self._stats.flush(
            reason="rotate",
            derive=self._stats_fields,
            counter_order=self._STATS_COUNTER_ORDER,
        )
        self._log(
            "capture restarted reason=rotate size=%sx%s frames=%d restartMs=%s"
            % (
                self._width,
                self._height,
                self._frames,
                _format_ms((time.perf_counter() - started_at) * 1000.0),
            )
        )
        return True

    def stop(self, reason: str = "") -> None:
        with self._stop_lock:
            if self._stopped or (self._stop.is_set() and not self._started):
                return
            self._stopped = True
            # 优先级：显式参数 > 启动失败/采集失败/管理器标记 > 用户主动停止。
            reason_text = normalize_stop_reason(
                reason or self._stop_reason or ("error" if self._error else "user")
            )
            self._stop.set()
            self._first_frame.set()
            self._abort_recording()
            with self._capture_lock:
                self._capture_generation += 1
                procs = self._procs
                self._procs = []
            with self._lock:
                clients = list(self._clients)
                self._clients.clear()
            for client in clients:
                try:
                    client.put_nowait(None)
                except queue.Full:
                    pass
            server = self._server
            if server is not None:
                try:
                    server.shutdown()
                except OSError:
                    pass
                try:
                    server.server_close()
                except OSError:
                    pass
            _terminate_processes(procs)
            self._started = False
            # 收口日志带 reason，便于区分用户关闭、设备切换、旋转重启与错误；
            # 窗口内没有样本时 flush 不输出空行。
            self._stats.flush(
                reason=reason_text,
                derive=self._stats_fields,
                counter_order=self._STATS_COUNTER_ORDER,
            )
            total_ms = (
                (time.perf_counter() - self._started_at) * 1000.0
                if self._started_at
                else 0.0
            )
            with self._lock:
                frames = self._frames
            # H.264 通道没有逐客户端写 socket 的字节计数，用编码字节兜底；平均
            # fps/码率只是会话级观测值，不参与任何控制流程。
            sent_bytes = max(self._sent_bytes, int(getattr(self, "_encoded_bytes", 0) or 0))
            self._log(
                "stopped reason=%s frames=%d totalMs=%s avgFps=%s avgKbps=%s"
                % (
                    reason_text,
                    frames,
                    _format_ms(total_ms),
                    _format_ms(average_rate(frames, total_ms)),
                    _format_ms(average_kbps(sent_bytes, total_ms)),
                )
            )

    # ---------- 采集 ----------

    def _drain_stderr(self, process: subprocess.Popen[bytes]) -> None:
        stream = process.stderr
        if stream is None:
            return
        try:
            while True:
                line = stream.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self._stderr_tail.append(self._sanitize(text))
        except (OSError, ValueError):
            return

    def _stderr_message(self) -> str | None:
        for line in reversed(self._stderr_tail):
            if line:
                return line
        return None

    def _capture_bootstrap_frame(self, adb: str) -> bytes | None:
        """截一张当前屏幕并转成 JPEG，作为静态画面的首帧。

        screenrecord 在画面长时间不动时可能几十秒都不输出完整帧；没有首帧
        客户端就一直黑屏。截图只发生一次，之后照常按源帧率接收真实帧。
        """
        try:
            shot = subprocess.run(
                android_screencap_command(adb, self.identifier),
                capture_output=True,
                timeout=4.0,
                check=False,
                creationflags=_CREATION_FLAGS,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if shot.returncode != 0 or not shot.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
            return None
        ffmpeg = self._resolve_tool("ffmpeg", self._ffmpeg_path)
        if ffmpeg is None:
            return None
        try:
            encoded = subprocess.run(
                png_to_jpeg_command(ffmpeg, self.quality),
                input=shot.stdout,
                capture_output=True,
                timeout=3.0,
                check=False,
                creationflags=_CREATION_FLAGS,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        frame = encoded.stdout
        if encoded.returncode != 0:
            return None
        if not frame.startswith(JPEG_SOI) or not frame.endswith(JPEG_EOI):
            return None
        if len(frame) > MAX_JPEG_BYTES:
            return None
        return frame

    def _read_frames(self, process: subprocess.Popen[bytes], generation: int) -> None:
        stream = process.stdout
        if stream is None:
            self._fail("投屏采集进程没有输出。", phase="stream", error_class="no-output")
            return
        buffer = b""
        try:
            while not self._stop.is_set() and generation == self._capture_generation:
                chunk = stream.read(65536)
                if not chunk:
                    break
                buffer += chunk
                if len(buffer) > MAX_BUFFER_BYTES:
                    buffer = b""
                frames, buffer = extract_jpeg_frames(buffer)
                for frame in frames:
                    if generation == self._capture_generation:
                        self._publish(frame)
        except (OSError, ValueError):
            pass
        finally:
            # 旋转重启会先递增 generation 再结束旧进程，旧线程的 EOF 不是故障。
            if generation == self._capture_generation and not self._stop.is_set():
                self._fail(
                    self._stderr_message() or "投屏采集已停止，请重新连接。",
                    phase="capture",
                    error_class="eof",
                )

    def _publish(self, frame: bytes) -> None:
        if self._stop.is_set():
            return
        started_at = time.perf_counter()
        self._stats.count("captured")
        if len(frame) < 128 or len(frame) > MAX_JPEG_BYTES:
            self._stats.count("rejected")
            return
        dimensions = jpeg_dimensions(frame)
        now = time.monotonic()
        with self._lock:
            previous_publish_at = self._last_publish_at
            self._latest = frame
            self._frames += 1
            frame_seq = self._frames
            if dimensions is not None:
                self._width, self._height = dimensions
            self._last_publish_at = now
        self._offer_recorder_jpeg(frame, self._width, self._height)
        self._first_frame.set()
        self._stats.count("encoded")
        publish_ms = (time.perf_counter() - started_at) * 1000.0
        self._stats.observe("capMs", publish_ms)
        # 帧间隔只保留有界样本（首帧或重启后的第一帧没有前值，跳过）；
        # 异常长空档不作为分位样本，避免一次卡顿污染整窗 p50/p95。
        if previous_publish_at > 0.0:
            interval_ms = (now - previous_publish_at) * 1000.0
            if 0.0 < interval_ms <= 60_000.0:
                self._stats.observe("intervalMs", interval_ms)
                self._stats.maximum("intervalMs", interval_ms)
        # 逐帧明细只在前 30 帧或显式 debug 时输出，稳态只留 5 秒窗口汇总。
        if frame_seq <= MIRROR_FRAME_DETAIL_LIMIT or debug_logging_enabled():
            size = "%dx%d" % dimensions if dimensions is not None else "unknown"
            self._log(
                "frame seq=%d bytes=%d size=%s publishMs=%.2f"
                % (frame_seq, len(frame), size, publish_ms)
            )

    def _stats_fields(
        self, counters: dict[str, int], elapsed_ms: float
    ) -> list[tuple[str, object]]:
        """窗口派生字段：保持固定顺序，便于日志检索与对比。"""
        seconds = max(0.001, elapsed_ms / 1000.0)
        last_publish_at = self._last_publish_at
        idle_ms = (
            max(0.0, (time.monotonic() - last_publish_at) * 1000.0)
            if last_publish_at
            else 0.0
        )
        # 停止流程中的最后一次收口不算停滞；stalled 只是窗口快照，用于区分
        # “客户端没收到帧”与“采集端停了”。
        stalled = int(
            idle_ms >= MIRROR_STALL_SECONDS * 1000.0 and not self._stop.is_set()
        )
        return [
            ("transport", "mjpeg"),
            ("size", "%sx%s" % (self._width, self._height)),
            ("clients", len(self._clients)),
            ("avgFps", "%.1f" % (counters.get("sent", 0) / seconds)),
            ("srcFps", "%.1f" % (counters.get("captured", 0) / seconds)),
            (
                "bitrateKbps",
                str(int(round(counters.get("bytes", 0) * 8 / max(1.0, elapsed_ms)))),
            ),
            ("lastFrameMs", int(round(idle_ms))),
            ("stalled", stalled),
        ]

    def _target_fps(self) -> int:
        """客户端发送节奏：native Android 60Hz，其余按档位或 iPhone 30Hz。"""
        if self._profile.fps is not None:
            return self._profile.fps
        return NATIVE_ANDROID_FPS if self.device_kind == "android" else 30

    def _start_pacer(self) -> None:
        """启动单飞的发送节流线程。

        ffmpeg 收到多少帧就吐多少帧（native 可到 100fps 以上），直接写 socket 会
        在 adb 成簇交付时突然灌一大段、然后长时间没帧。这里按固定节奏只发“最新帧”，
        把到达抖动挡在服务端；屏幕静止时最多重复 PACER_COAST_SECONDS 就停，避免
        60Hz 重复帧白占带宽。
        """
        thread = threading.Thread(
            target=self._pacer_loop,
            name="pmd-mirror-pacer",
            daemon=True,
        )
        thread.start()
        self._threads.append(thread)

    def _pacer_loop(self) -> None:
        interval = 1.0 / max(1, self._target_fps())
        last_seq = -1
        next_tick = time.monotonic()
        while not self._stop.is_set() and self._error is None:
            now = time.monotonic()
            if now < next_tick:
                # 不用 sleep(整段间隔)：macOS 会把 16.7ms 的 sleep 合并到约 20ms，
                # 实际只剩 50Hz。按 5ms 小步等绝对时刻，才能稳定在目标节奏。
                time.sleep(min(0.005, next_tick - now))
                continue
            with self._lock:
                frame = self._latest
                seq = self._frames
                fresh = frame is not None and seq != last_seq
                coast = (
                    frame is not None
                    and (now - self._last_publish_at) <= PACER_COAST_SECONDS
                )
                clients = list(self._clients) if (fresh or coast) else []
                if clients:
                    self._sent_frames += 1
            if clients and frame is not None:
                last_seq = seq
                delivered = False
                for client in clients:
                    while True:
                        try:
                            client.put_nowait(frame)
                            delivered = True
                            self._stats.maximum("queue", client.qsize())
                            break
                        except queue.Full:
                            # 客户端写不动时只保留最新帧，避免旧帧排队放大延迟。
                            self._stats.count("dropped")
                            try:
                                client.get_nowait()
                            except queue.Empty:
                                break
                # 仅当至少一个客户端真的入队成功才计 sent；全部队列满只计 dropped。
                if delivered:
                    self._stats.count("sent")
            self._stats.maybe_flush(
                derive=self._stats_fields,
                counter_order=self._STATS_COUNTER_ORDER,
            )
            next_tick += interval
            if next_tick < now:
                # 线程被长时间抢占时不要补发一串旧 tick，直接从现在重新对齐。
                next_tick = now + interval

    def _fail(
        self, message: str, *, phase: str = "capture", error_class: str = "process"
    ) -> None:
        if self._stop.is_set():
            return
        self._error = self._sanitize(message)
        self._first_frame.set()
        self._stop_reason = "error"
        # 只记阶段与异常类名；msg 已脱敏（替换设备标识并截断）。
        self._log(
            "failed phase=%s class=%s msg=%s"
            % (phase, error_class or "process", self._error)
        )
        with self._lock:
            clients = list(self._clients)
            self._clients.clear()
        for client in clients:
            try:
                client.put_nowait(None)
            except queue.Full:
                pass
        for proc in reversed(self._procs):
            _terminate_process(proc, timeout=0.5)

    # ---------- HTTP ----------

    def authorized_path(self, path: str) -> bool:
        return path.split("?", 1)[0] == "/stream/" + self.token

    def authorized_audio_path(self, path: str) -> bool:
        """默认没有音频；Android / iPhone 的 H.264 会话覆盖成 /audio/<token>。"""
        return False

    def serve_audio_client(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        handler.send_error(404, "not found")

    def serve_client(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        if not self._first_frame.wait(FIRST_FRAME_TIMEOUT_SECONDS):
            # 首帧前超时：Chromium 会重连，记一行便于把重连归因到启动慢。
            self._log("client rejected reason=not-ready")
            handler.send_error(503, "mirror is not ready")
            return
        if self._error is not None or self._latest is None:
            self._log("client rejected reason=unavailable")
            handler.send_error(503, "mirror is not available")
            return
        client: queue.Queue[bytes | None] = queue.Queue(maxsize=CLIENT_QUEUE_SIZE)
        with self._lock:
            if len(self._clients) >= 4:
                self._log("client rejected reason=busy clients=%d" % len(self._clients))
                handler.send_error(503, "too many mirror clients")
                return
            self._clients.add(client)
            client_count = len(self._clients)
            latest = self._latest
        # 每个客户端的进出都记一行：重连次数、存活时长和实际发出帧数能直接对上
        # 渲染层的 "image 重新加载"，不需要再猜是服务端断流还是解码端重建。
        started_at = time.perf_counter()
        sent_frames = 0
        self._log("client joined clients=%d" % client_count)
        try:
            handler.send_response(200)
            handler.send_header(
                "Content-Type",
                "multipart/x-mixed-replace; boundary=" + BOUNDARY,
            )
            handler.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            handler.send_header("Pragma", "no-cache")
            handler.send_header("X-Content-Type-Options", "nosniff")
            handler.send_header("Connection", "close")
            handler.end_headers()
            # Chromium 的 multipart <img> 要读到下一段边界才会解码上一段；
            # 静态画面可能只有一帧（bootstrap），这里先重复写一次同一帧，
            # 否则客户端会一直停在“等待第一帧”。
            self._write_frame(handler, latest)
            self._write_frame(handler, latest)
            sent_frames += 2
            while not self._stop.is_set():
                try:
                    frame = client.get(timeout=1.0)
                except queue.Empty:
                    if self._error is not None:
                        break
                    continue
                if frame is None:
                    break
                self._write_frame(handler, frame)
                sent_frames += 1
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            return
        finally:
            with self._lock:
                self._clients.discard(client)
                client_count = len(self._clients)
            self._log(
                "client left clients=%d frames=%d totalMs=%.0f"
                % (client_count, sent_frames, (time.perf_counter() - started_at) * 1000.0)
            )

    def _write_frame(
        self, handler: http.server.BaseHTTPRequestHandler, frame: bytes
    ) -> None:
        started_at = time.perf_counter()
        written = False
        header = (
            "--"
            + BOUNDARY
            + "\r\nContent-Type: image/jpeg\r\nContent-Length: "
            + str(len(frame))
            + "\r\n\r\n"
        ).encode("ascii")
        try:
            handler.wfile.write(header)
            handler.wfile.write(frame)
            handler.wfile.write(b"\r\n")
            handler.wfile.flush()
            written = True
        finally:
            self._stats.observe("writeMs", (time.perf_counter() - started_at) * 1000.0)
            if written:
                self._stats.count("bytes", len(frame))
                with self._lock:
                    self._sent_bytes += len(frame)


class _MirrorHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    session: MirrorSession | None = None


class _MirrorRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        session = getattr(self.server, "session", None)
        if not isinstance(session, MirrorSession):
            self.send_error(404, "not found")
            return
        # 视频与音频各自独立的长连接；同一 token，其它路径一律 404。
        if session.authorized_path(self.path):
            session.serve_client(self)
            return
        if session.authorized_audio_path(self.path):
            session.serve_audio_client(self)
            return
        self.send_error(404, "not found")

    def log_message(self, _format: str, *_args: object) -> None:
        return


class MirrorManager:
    """全局单会话管理：同一时间只允许一个投屏窗口。"""

    def __init__(self, log: Callable[[str], None] = _log,
                 on_warning: Callable[[str, str], None] | None = None) -> None:
        self._lock = threading.RLock()
        self._session: MirrorSession | None = None
        # session.start() 可能要等设备握手/采集进程拉起，持续数十秒。锁内只登记
        # 会话，真正的启动放到锁外，否则 status()、stop() 以及共用控制池的
        # devices.select 会一起排队（2026-11-16：iPhone 投屏卡 88 秒，期间点击
        # 切换设备全部 30 秒超时）。_start_cancelled 记录启动期间的取消请求，
        # 由启动线程自己在结束后收尾，避免两个线程同时操作半初始化的会话。
        self._starting = False
        self._start_cancelled = False
        self._log = log
        self._on_warning = on_warning

    def android_session(self, session_id: str, device_key: str):
        """只返回请求所属的真实 scrcpy H.264 会话；不从当前选中设备猜测控制目标。"""
        with self._lock:
            session = self._session
            if session is None or not session.active:
                raise MirrorError("投屏尚未启动。")
            state = session.status()
            if state.get("sessionId") != session_id or state.get("deviceKey") != device_key:
                raise MirrorError("投屏会话已变化，请重新操作。")
            if (
                state.get("deviceKind") != "android"
                or state.get("transport") != "h264"
                or not callable(getattr(session, "control_channel", None))
                or not callable(getattr(session, "create_input_controller", None))
            ):
                raise MirrorError("当前投屏通道不支持持续控制或剪贴板。")
            return session

    def has_scrcpy_control(self, session_id: str | None, device_key: str | None) -> bool:
        """判断当前活动会话是否为带 scrcpy 持续控制通道的 Android H.264 会话。"""
        if not session_id or not device_key:
            return False
        with self._lock:
            session = self._session
            if session is None or not session.active:
                return False
            state = session.status()
            return (
                state.get("sessionId") == session_id
                and state.get("deviceKey") == device_key
                and state.get("deviceKind") == "android"
                and state.get("transport") == "h264"
                and callable(getattr(session, "control_channel", None))
                and callable(getattr(session, "create_input_controller", None))
            )

    def create_input_controller(self, session_id: str, device_key: str):
        return self.android_session(session_id, device_key).create_input_controller()

    def ios_coredevice_session(self, session_id: str | None, device_key: str | None):
        """返回当前活动的 Windows CoreDevice 视频+控制一体化会话；不匹配时返回 None。"""
        if not session_id or not device_key:
            return None
        with self._lock:
            session = self._session
            if session is None or not session.active or not hasattr(session, "control_channel"):
                return None
            state = session.status()
            if (
                state.get("sessionId") != session_id
                or state.get("deviceKey") != device_key
                or state.get("deviceKind") != "iphone"
            ):
                return None
            return session

    def start(
        self,
        *,
        device_key: str,
        device_kind: str,
        device_name: str,
        identifier: str,
        adb_path: str | None = None,
        ffmpeg_path: str | None = None,
        quality: str | None = "native",
        audio: bool = False,
        prefer_h264: bool = False,
        prefer_ios_h264: bool = False,
        prepare_image: bool = False,
        on_ios_capture_started: Callable[[str], None] | None = None,
    ) -> dict:
        # 非法档位在停掉现有会话之前就拒绝，避免一次错误请求中断正在看的流。
        # Windows iPhone 的 1080p/720p 由渲染端解码后缩放，不改变 USB 采集带宽。
        resolved_quality = normalize_quality(quality)
        with self._lock:
            if self._starting:
                raise MirrorError("投屏正在启动，请稍候再试。")
            if self._session is not None:
                previous = self._session
                # 画质变化与设备/通道切换用不同 reason，方便日志区分；测试
                # 替身没有 quality 属性时按设备切换处理。
                previous_quality = getattr(previous, "quality", resolved_quality)
                tag_stop_reason(
                    previous,
                    "device"
                    if previous_quality == resolved_quality
                    else "quality-change",
                )
                previous.stop()
                self._session = None
            session_type = MirrorSession
            extra_options: dict = {}
            allow_qt_fallback = False
            allow_android_fallback = False
            android_tier: str = ""
            if device_kind == "android" and prefer_h264:
                # Android 三级投屏架构：
                # 1. scrcpy H.264（默认完整功能）
                # 2. screenrecord H.264（免 adb push 高性能兼容）
                # 3. screenrecord MJPEG（最终兜底）
                from android_screenrecord_h264 import AndroidScreenrecordH264Session
                from android_video import AndroidVideoSession, scrcpy_server_path

                forced_android = os.environ.get("PMD_ANDROID_MIRROR_BACKEND", "").strip().lower()
                no_fallback = os.environ.get("PMD_ANDROID_VIDEO_NO_FALLBACK", "").strip() == "1"
                if forced_android == "mjpeg":
                    session_type = MirrorSession
                    android_tier = "mjpeg"
                elif forced_android == "screenrecord-h264":
                    session_type = AndroidScreenrecordH264Session
                    android_tier = "screenrecord-h264"
                    allow_android_fallback = not no_fallback
                elif scrcpy_server_path() is not None:
                    session_type = AndroidVideoSession
                    android_tier = "scrcpy-h264"
                    allow_android_fallback = not no_fallback and forced_android != "scrcpy"
                else:
                    session_type = AndroidScreenrecordH264Session
                    android_tier = "screenrecord-h264"
                    allow_android_fallback = not no_fallback
            if device_kind == "iphone" and prefer_ios_h264 and sys.platform == "darwin":
                from ios_video import IOSVideoSession

                session_type = IOSVideoSession
            if device_kind == "iphone" and sys.platform == "win32":
                # Prefer pure-usbmux CoreDevice (video + control, zero USB filter
                # driver changes) when staged; automatically fall back to QuickTime
                # when the attached iPhone runs iOS < 27.0.
                from coredevice_control import has_coredevice_runtime

                forced_backend = os.environ.get("PMD_WIN_IOS_BACKEND", "").strip().lower()
                use_coredevice = forced_backend != "quicktime" and (
                    has_coredevice_runtime() or forced_backend == "coredevice" or prepare_image
                )
                if use_coredevice:
                    from ios_coredevice_video import WindowsCoreDeviceVideoSession

                    session_type = WindowsCoreDeviceVideoSession
                    extra_options = {
                        "prepare_image": bool(prepare_image),
                        "on_warning": self._on_warning,
                    }
                    allow_qt_fallback = not prepare_image and forced_backend != "coredevice"
                    self._log("backend selected=coredevice-usb prepare=%d" % int(bool(prepare_image)))
                else:
                    from ios_quicktime import WindowsIOSVideoSession

                    session_type = WindowsIOSVideoSession
                    extra_options = {"on_warning": self._on_warning}
                    self._log("backend selected=quicktime-usb prepare=0")
            session = session_type(
                device_key=device_key,
                device_kind=device_kind,
                device_name=device_name,
                identifier=identifier,
                adb_path=adb_path,
                ffmpeg_path=ffmpeg_path,
                quality=resolved_quality,
                audio=bool(audio),
                log=self._log,
                **extra_options,
            )
            self._session = session
            self._starting = True
            self._start_cancelled = False
        # 锁外启动：见 __init__ 里的说明。status()/stop() 不再被启动阻塞。
        try:
            result = session.start()
            # 控制 helper 必须等视频采集真正启动后再连接：先起控制会让它抢占
            # DisplayService 会话，视频 helper 启动时把它顶掉，随后控制侧只能
            # 看到 media_session_in_use。预连只作为启动加速，失败不影响画面。
            if device_kind == "iphone" and prefer_ios_h264 and sys.platform == "darwin" and on_ios_capture_started:
                try:
                    on_ios_capture_started(session.token)
                except Exception as callback_exc:  # noqa: BLE001 - 控制预连不阻断画面
                    self._log("mirror.control preconnect_callback_failed class=%s" % type(callback_exc).__name__)
        except Exception as start_exc:
            from android_screenrecord_h264 import AndroidScreenrecordH264Session
            from android_video import AndroidPushBlockedError
            from ios_coredevice_video import UnsupportedCoreDeviceIOSError

            if allow_android_fallback and (
                (android_tier == "scrcpy-h264" and isinstance(start_exc, AndroidPushBlockedError))
                or android_tier == "screenrecord-h264"
            ):
                winerror = start_exc.winerror if isinstance(start_exc, AndroidPushBlockedError) else None
                tag_stop_reason(session, "fallback")
                session.stop()
                fallback_chain: list[tuple[str, type[MirrorSession]]] = (
                    [
                        ("screenrecord-h264", AndroidScreenrecordH264Session),
                        ("screenrecord-mjpeg", MirrorSession),
                    ]
                    if android_tier == "scrcpy-h264"
                    else [("screenrecord-mjpeg", MirrorSession)]
                )
                prev_tier = android_tier
                prev_reason = "adb_push_blocked" if android_tier == "scrcpy-h264" else "start_failed"
                if device_kind == "android" and prev_reason == "adb_push_blocked" and adb_path:
                    ready = wait_for_android_adb_device(adb_path, identifier)
                    self._log("backend fallback adb ready=%d" % int(ready))
                last_exc: Exception = start_exc
                result = None
                for next_tier, next_cls in fallback_chain:
                    with self._lock:
                        if self._start_cancelled or self._session is not session:
                            self._starting = False
                            self._start_cancelled = False
                            if self._session is session:
                                self._session = None
                            raise MirrorError("投屏已取消。") from None
                        if prev_reason == "adb_push_blocked":
                            self._log(
                                "backend fallback from=%s to=%s reason=%s winerror=%s"
                                % (prev_tier, next_tier, prev_reason, winerror if winerror is not None else "-")
                            )
                        else:
                            self._log(
                                "backend fallback from=%s to=%s reason=%s class=%s"
                                % (prev_tier, next_tier, prev_reason, type(last_exc).__name__)
                            )
                        session = next_cls(
                            device_key=device_key,
                            device_kind=device_kind,
                            device_name=device_name,
                            identifier=identifier,
                            adb_path=adb_path,
                            ffmpeg_path=ffmpeg_path,
                            quality=resolved_quality,
                            audio=False,
                            log=self._log,
                        )
                        self._session = session
                    try:
                        result = session.start()
                        break
                    except Exception as fb_exc:
                        last_exc = fb_exc
                        tag_stop_reason(session, "fallback")
                        session.stop()
                        prev_tier = next_tier
                        prev_reason = "start_failed"
                if result is None:
                    with self._lock:
                        self._starting = False
                        self._start_cancelled = False
                        if self._session is session:
                            self._session = None
                    if android_tier == "scrcpy-h264":
                        detail = (
                            f"（WinError {winerror}，ERROR_DEBUG_ATTACH_FAILED）"
                            if winerror == 590
                            else (f"（WinError {winerror}）" if winerror is not None else "")
                        )
                        raise MirrorError(
                            f"ADB 文件推送失败{detail}，已依次尝试免推送 H.264 与 MJPEG 兼容投屏通道但均未成功：{last_exc}"
                        ) from last_exc
                    raise MirrorError(f"Android 兼容投屏通道启动失败：{last_exc}") from last_exc
            elif allow_qt_fallback and isinstance(start_exc, UnsupportedCoreDeviceIOSError):
                ios_ver = start_exc.ios_version
                tag_stop_reason(session, "fallback")
                session.stop()
                with self._lock:
                    if self._start_cancelled or self._session is not session:
                        self._starting = False
                        self._start_cancelled = False
                        if self._session is session:
                            self._session = None
                        raise MirrorError("投屏已取消。") from None
                    from ios_quicktime import WindowsIOSVideoSession

                    self._log(
                        "backend fallback from=coredevice-usb to=quicktime-usb reason=unsupported_ios ios=%s"
                        % (ios_ver or "unknown")
                    )
                    session = WindowsIOSVideoSession(
                        device_key=device_key,
                        device_kind=device_kind,
                        device_name=device_name,
                        identifier=identifier,
                        adb_path=adb_path,
                        ffmpeg_path=ffmpeg_path,
                        quality=resolved_quality,
                        audio=bool(audio),
                        log=self._log,
                        on_warning=self._on_warning,
                    )
                    self._session = session
                try:
                    result = session.start()
                except Exception as qt_exc:
                    with self._lock:
                        self._starting = False
                        self._start_cancelled = False
                        if self._session is session:
                            self._session = None
                    tag_stop_reason(session, "error")
                    session.stop()
                    ver_text = f"iOS {ios_ver}" if ios_ver else "低于 iOS 27"
                    raise MirrorError(
                        f"检测到当前手机为 {ver_text}（免驱动纯 USB 投屏与控制需 iOS 27+）；"
                        f"已自动回退旧版 iOS 的 QuickTime 通道但未就绪：{qt_exc}"
                    ) from qt_exc
            else:
                with self._lock:
                    self._starting = False
                    self._start_cancelled = False
                    if self._session is session:
                        self._session = None
                tag_stop_reason(session, "error")
                session.stop()
                raise
        with self._lock:
            self._starting = False
            cancelled = self._start_cancelled or self._session is not session
            self._start_cancelled = False
        if cancelled:
            # 启动期间窗口已关闭或已切换设备：由启动线程自己收尾，避免另一个
            # 线程与还在初始化的会话并发 stop（会漏掉刚拉起的采集进程）。
            tag_stop_reason(session, "user")
            session.stop()
            raise MirrorError("投屏已取消。")
        # 真实 MirrorSession.start 已带 quality；这里兜底保证管理器的返回
        # 契约稳定（旧会话实现或测试替身不返回时也不会少字段）。
        if isinstance(result, dict) and "quality" not in result:
            result = dict(result)
            result["quality"] = resolved_quality
        return result

    def stop(self, reason: str = "") -> bool:
        with self._lock:
            session = self._session
            self._session = None
            if session is not None and self._starting:
                # 启动尚未结束：只登记取消，立即返回。真正的 stop() 由启动线程
                # 在 session.start() 返回后执行，避免并发操作半初始化的会话。
                self._start_cancelled = True
                return True
        if session is None:
            return False
        if reason:
            # 只接管日志原因；测试替身仍按无参 stop() 契约实现。
            tag_stop_reason(session, reason)
        session.stop()
        return True

    def restart_capture(self, expected_session_id: str | None = None) -> bool:
        """手机旋转后重建采集；会话不存在、已停止或已不是发起者时返回 False。"""
        with self._lock:
            session = self._session
        if session is None:
            return False
        if expected_session_id is not None:
            # 延迟回调可能在新会话启动后才执行；只允许重建发起旋转的那个会话。
            if str(session.status().get("sessionId") or "") != expected_session_id:
                return False
        return session.restart_capture()

    def status(self) -> dict:
        with self._lock:
            session = self._session
        if session is None:
            return {
                "active": False,
                "sessionId": None,
                "deviceKey": None,
                "deviceName": None,
                "deviceKind": None,
                "width": None,
                "height": None,
                "frames": 0,
                "error": None,
                "quality": None,
            }
        return session.status()

    def start_recording(
        self,
        *,
        session_id: str,
        device_key: str,
        recording_id: str,
        target_path: Path,
    ) -> dict:
        with self._lock:
            session = self._session
            if session is None or not session.active:
                raise MirrorError("投屏尚未启动，无法开始录屏。")
            state = session.status()
            if state.get("sessionId") != session_id or state.get("deviceKey") != device_key:
                raise MirrorError("投屏会话已变化，请重新操作。")
        return session.start_recording(recording_id, target_path)

    def stop_recording(self, *, session_id: str, device_key: str) -> dict:
        with self._lock:
            session = self._session
            if session is None:
                raise MirrorError("投屏已停止，无法完成录屏。")
            state = session.status()
            if state.get("sessionId") != session_id or state.get("deviceKey") != device_key:
                raise MirrorError("投屏会话已变化，请重新操作。")
        return session.stop_recording()

    def clear_completed_recording(self, recording_id: str | None = None) -> None:
        with self._lock:
            session = self._session
        if session is not None and hasattr(session, "clear_completed_recording"):
            session.clear_completed_recording(recording_id)

    def mark_completed_recording_registered(self, recording_id: str) -> None:
        with self._lock:
            session = self._session
        if session is not None and hasattr(session, "mark_completed_recording_registered"):
            session.mark_completed_recording_registered(recording_id)
