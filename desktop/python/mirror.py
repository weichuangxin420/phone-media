"""USB 有线投屏：把当前 Android / iPhone 的屏幕转成本地 MJPEG 流。

设计约束：
- 只监听 127.0.0.1 的随机端口，每条流用随机 token 做路径校验；token 只交给
  主进程和投屏窗口，不写日志。
- 画质档位：native（默认，不缩放、不限帧、q3 / 50Mbps）、1080p（1080 高 / 30fps /
  q4 / 20Mbps）、720p（720 高 / 30fps / q5 / 10Mbps）；只影响输出，不改变只读边界。
- Android：adb exec-out screenrecord --output-format=h264 - 产生 H.264，再由 ffmpeg
  解码；native 保持**原生分辨率**（不 scale、不 -r），发送侧按 60Hz 重定时，把 adb
  成簇交付的帧平滑后只发最新帧；1080p/720p 按档位缩放并限帧。静态画面下 screenrecord
  可能迟迟不吐完整帧，此时用一次 screencap 截图兜底首帧。
- iPhone：ffmpeg avfoundation 采集有线投屏设备（需在手机上信任本机），
  不缩小分辨率、不额外限帧后编码成 MJPEG；不实现无线 AirPlay 接收端。
- 画面只在 127.0.0.1 上传输；Android 的触控/按键由 mirror_control.py 经 adb 注入，
  iPhone 仍只读。不读取媒体、不上传任何画面。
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
from typing import Callable, Literal

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"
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
    """iPhone 投屏依赖 macOS AVFoundation；Windows/Linux 宿主暂不支持。"""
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
        self._last_publish_at = 0.0
        self._width: int | None = None
        self._height: int | None = None
        self._error: str | None = None
        self._server: _MirrorHTTPServer | None = None
        self._port: int | None = None
        self._procs: list[subprocess.Popen[bytes]] = []
        self._threads: list[threading.Thread] = []
        self._stderr_tail: deque[str] = deque(maxlen=12)
        self._started = False
        # 采集进程可以按需重建（屏幕旋转后 screenrecord 不会改帧尺寸），
        # generation 用来让旧读取线程在重建后静默退出，不把旧进程的 EOF
        # 当成新采集失败。
        self._capture_lock = threading.Lock()
        self._capture_generation = 0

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
        text = " ".join(str(message or "").split())
        if self.identifier:
            text = text.replace(self.identifier, "<device>")
        if len(text) > MAX_ERROR_CHARS:
            text = text[:MAX_ERROR_CHARS] + "…"
        return text

    def status(self) -> dict:
        return {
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
        }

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

    def start(self) -> dict:
        # 平台门禁放在最前面：Windows 上根本不应该去查 avfoundation 设备或
        # 启动 ffmpeg，否则用户会看到一个与平台无关的“找不到设备”错误。
        if self.device_kind == "iphone" and not iphone_mirror_supported():
            raise MirrorError(
                "Windows 版暂不支持 iPhone 投屏（iPhone 采集依赖 macOS AVFoundation），"
                "请改用 Android 设备。"
            )
        adb, producer_cmd, encoder_cmd = self._capture_commands()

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
        self._start_pacer()

        self._started = True
        with self._capture_lock:
            self._capture_generation += 1
        try:
            self._launch_capture(producer_cmd, encoder_cmd)
        except MirrorError:
            self.stop()
            raise

        first_frame_timeout = (
            IPHONE_FIRST_FRAME_TIMEOUT_SECONDS
            if self.device_kind == "iphone"
            else FIRST_FRAME_TIMEOUT_SECONDS
        )
        deadline = time.monotonic() + first_frame_timeout
        if self.device_kind == "android" and not self._first_frame.wait(
            BOOTSTRAP_FRAME_WAIT_SECONDS
        ):
            bootstrap = self._capture_bootstrap_frame(adb)
            # 截图期间可能已经等来真实帧；那时不要再补一张稍旧的首帧。
            if bootstrap is not None and not self._first_frame.is_set():
                self._publish(bootstrap)
                self._log("bootstrap frame size=%d" % len(bootstrap))
        remaining = max(0.0, deadline - time.monotonic())
        if not self._first_frame.wait(remaining):
            error = self._error or self._stderr_message() or "投屏画面启动超时，请重新连接。"
            self.stop()
            raise MirrorError(error)
        if self._error is not None:
            error = self._error
            self.stop()
            raise MirrorError(error)
        self._log(
            "started kind=%s quality=%s size=%sx%s frames=%d"
            % (self.device_kind, self.quality, self._width, self._height, self._frames)
        )
        return self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")

    def _session_payload(self, url: str) -> dict:
        """start() 返回给主进程的会话信息；保留在方法里便于单测字段。"""
        # native Android 由 Python 节流器按 60Hz 发送（源帧率高于 60 时丢多余帧，
        # 低于 60 时重复最新帧），所以这里返回实际发送上限；iPhone 采集固定 30 fps。
        if self._profile.fps is not None:
            fps = self._profile.fps
        else:
            fps = NATIVE_ANDROID_FPS if self.device_kind == "android" else 30
        return {
            "sessionId": self.token,
            "url": url,
            "deviceKey": self.device_key,
            "deviceName": self.device_name,
            "deviceKind": self.device_kind,
            "width": self._width,
            "height": self._height,
            "fps": fps,
            "quality": self.quality,
        }

    def restart_capture(self) -> bool:
        """在同一个 HTTP 会话内重建采集进程。

        Android 的 screenrecord 在启动时固定虚拟显示尺寸，手机旋转后画面仍会
        按旧尺寸输出，必须重启采集才能拿到新方向。HTTP server 与 token 不变，
        已连接客户端不用重连，新帧到达时 naturalWidth/naturalHeight 会更新。
        """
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
            self._fail(str(exc))
            return False
        with self._capture_lock:
            if self._stop.is_set() or self._error is not None:
                return False
            try:
                self._launch_capture(producer_cmd, encoder_cmd)
            except MirrorError as exc:
                self._fail(str(exc))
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
        self._log(
            "capture restarted size=%sx%s frames=%d"
            % (self._width, self._height, self._frames)
        )
        return True

    def stop(self) -> None:
        if self._stop.is_set() and not self._started:
            return
        self._stop.set()
        self._first_frame.set()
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
        self._log("stopped frames=%d" % self._frames)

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
            self._fail("投屏采集进程没有输出。")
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
                self._fail(self._stderr_message() or "投屏采集已停止，请重新连接。")

    def _publish(self, frame: bytes) -> None:
        if self._stop.is_set() or len(frame) < 128 or len(frame) > MAX_JPEG_BYTES:
            return
        dimensions = jpeg_dimensions(frame)
        with self._lock:
            self._latest = frame
            self._frames += 1
            if dimensions is not None:
                self._width, self._height = dimensions
            self._last_publish_at = time.monotonic()
        self._first_frame.set()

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
                for client in clients:
                    while True:
                        try:
                            client.put_nowait(frame)
                            break
                        except queue.Full:
                            # 客户端写不动时只保留最新帧，避免旧帧排队放大延迟。
                            try:
                                client.get_nowait()
                            except queue.Empty:
                                break
            next_tick += interval
            if next_tick < now:
                # 线程被长时间抢占时不要补发一串旧 tick，直接从现在重新对齐。
                next_tick = now + interval

    def _fail(self, message: str) -> None:
        if self._stop.is_set():
            return
        self._error = self._sanitize(message)
        self._first_frame.set()
        self._log("failed: " + self._error)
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

    def serve_client(self, handler: http.server.BaseHTTPRequestHandler) -> None:
        if not self._first_frame.wait(FIRST_FRAME_TIMEOUT_SECONDS):
            handler.send_error(503, "mirror is not ready")
            return
        if self._error is not None or self._latest is None:
            handler.send_error(503, "mirror is not available")
            return
        client: queue.Queue[bytes | None] = queue.Queue(maxsize=CLIENT_QUEUE_SIZE)
        with self._lock:
            if len(self._clients) >= 4:
                handler.send_error(503, "too many mirror clients")
                return
            self._clients.add(client)
            latest = self._latest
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
        except (BrokenPipeError, ConnectionResetError, OSError, ValueError):
            return
        finally:
            with self._lock:
                self._clients.discard(client)

    @staticmethod
    def _write_frame(handler: http.server.BaseHTTPRequestHandler, frame: bytes) -> None:
        header = (
            "--"
            + BOUNDARY
            + "\r\nContent-Type: image/jpeg\r\nContent-Length: "
            + str(len(frame))
            + "\r\n\r\n"
        ).encode("ascii")
        handler.wfile.write(header)
        handler.wfile.write(frame)
        handler.wfile.write(b"\r\n")
        handler.wfile.flush()


class _MirrorHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    session: MirrorSession | None = None


class _MirrorRequestHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        session = getattr(self.server, "session", None)
        if not isinstance(session, MirrorSession) or not session.authorized_path(self.path):
            self.send_error(404, "not found")
            return
        session.serve_client(self)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class MirrorManager:
    """全局单会话管理：同一时间只允许一个投屏窗口。"""

    def __init__(self, log: Callable[[str], None] = _log) -> None:
        self._lock = threading.RLock()
        self._session: MirrorSession | None = None
        self._log = log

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
    ) -> dict:
        # 非法档位在停掉现有会话之前就拒绝，避免一次错误请求中断正在看的流。
        resolved_quality = normalize_quality(quality)
        with self._lock:
            if self._session is not None:
                self._session.stop()
                self._session = None
            session = MirrorSession(
                device_key=device_key,
                device_kind=device_kind,
                device_name=device_name,
                identifier=identifier,
                adb_path=adb_path,
                ffmpeg_path=ffmpeg_path,
                quality=resolved_quality,
                log=self._log,
            )
            self._session = session
            try:
                result = session.start()
            except Exception:
                session.stop()
                self._session = None
                raise
            # 真实 MirrorSession.start 已带 quality；这里兜底保证管理器的返回
            # 契约稳定（旧会话实现或测试替身不返回时也不会少字段）。
            if isinstance(result, dict) and "quality" not in result:
                result = dict(result)
                result["quality"] = resolved_quality
            return result

    def stop(self) -> bool:
        with self._lock:
            session = self._session
            self._session = None
        if session is None:
            return False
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
