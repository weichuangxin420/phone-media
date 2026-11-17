"""macOS iPhone USB capture → VideoToolbox H.264 → bounded local stream.

Discovery, unique-name selection and capture stay in ONE native process.
This module never enables developer mode, mounts an image, or injects input.
"""
from __future__ import annotations

import struct
import subprocess
import sys
import threading
import time

from h264_transport import H264StreamSession, MAX_PACKET_BYTES
from mirror import (
    MirrorError, IPHONE_FIRST_FRAME_TIMEOUT_SECONDS, _CREATION_FLAGS,
    ios_capture_helper_path, normalize_quality, quality_profile,
)


def iphone_video_command(helper: str, device_name: str, quality: str = "native") -> list[str]:
    quality = normalize_quality(quality)
    if not isinstance(device_name, str) or not device_name.strip():
        raise MirrorError("无法读取所选 iPhone 的名称，请刷新设备列表后重试。")
    command = [
        helper, "--device-name", device_name, "--format", "h264", "--fps", "60",
        "--bitrate", str(quality_profile(quality).bitrate),
    ]
    if quality != "native":
        command += ["--max-short-edge", "1080" if quality == "1080p" else "720"]
    return command


def read_exact(stream, size: int) -> bytes:
    """Pipes may return a partial read, including in the middle of a header."""
    parts = bytearray()
    while len(parts) < size:
        chunk = stream.read(size - len(parts))
        if not chunk:
            raise EOFError("capture ended")
        parts.extend(chunk)
    return bytes(parts)


class IOSVideoSession(H264StreamSession):
    def start(self) -> dict:
        if sys.platform != "darwin":
            raise MirrorError("此 iPhone 原生采集通道仅适用于 macOS。")
        helper = ios_capture_helper_path()
        if helper is None:
            raise MirrorError("缺少 iPhone 高清采集组件，请重新构建或安装应用。")
        command = iphone_video_command(helper, self.device_name, self.quality)
        self._started_at = time.perf_counter()
        self._started = True
        try:
            self._start_http_server()
            with self._capture_lock:
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, bufsize=0, creationflags=_CREATION_FLAGS,
                )
                self._procs.append(process)
            for target, name in ((self._drain_native_stderr, "stderr"), (self._read_video, "video")):
                thread = threading.Thread(target=target, args=(process,), name="pmd-ios-" + name, daemon=True)
                self._threads.append(thread)
                thread.start()
            self._first_frame.wait(IPHONE_FIRST_FRAME_TIMEOUT_SECONDS)
            if self._stop.is_set() or self._error or self._frames == 0:
                raise MirrorError(self._error or "iPhone 画面启动超时，请保持手机解锁，并允许 Mac 摄像头权限。")
        except (OSError, MirrorError) as exc:
            self.stop()
            if isinstance(exc, MirrorError):
                raise
            raise MirrorError("无法启动 iPhone 高清采集组件，请重新安装应用。") from exc
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        result.update(transport="h264", fps=60)
        self._log("started kind=iphone transport=h264 quality=%s size=%sx%s firstFrameMs=%.1f" % (
            self.quality, self._width, self._height, (time.perf_counter() - self._started_at) * 1000,
        ))
        return result

    def _drain_native_stderr(self, process: subprocess.Popen) -> None:
        # Native messages can contain AVFoundation's device name/path. Do not
        # expose raw stderr in logs/UI; only retain explicit safe error codes.
        if process.stderr is None:
            return
        try:
            while process.stderr.read(4096):
                pass
        except (OSError, ValueError):
            pass

    def _capture_error(self, code: int | None) -> str:
        if code in {10, 11}:
            return "Mac 未允许摄像头采集。请在系统设置 → 隐私与安全性 → 摄像头中允许 Phone Media 后重试。"
        if code == 12:
            return "iPhone H.264 编码失败，请切换至较低画质后重试。"
        if code == 2:
            return "iPhone 采集参数不正确，请刷新设备列表后重试。"
        if code == 13:
            return "所选 iPhone 的 USB 屏幕通道不可用。请保持屏幕解锁，断开其他同名设备后重试。"
        return "iPhone USB 画面已断开，请保持手机解锁并重新连接。"

    def _read_video(self, process: subprocess.Popen) -> None:
        try:
            if process.stdout is None:
                raise EOFError()
            codec, width, height = struct.unpack(">III", read_exact(process.stdout, 12))
            if codec != 0x68323634 or not (0 < width <= 16384 and 0 < height <= 16384):
                raise MirrorError("iPhone 返回了不支持的视频格式。")
            with self._lock:
                self._width, self._height = width, height
            while not self._stop.is_set():
                flags, size = struct.unpack(">QI", read_exact(process.stdout, 12))
                if not 0 < size <= MAX_PACKET_BYTES:
                    raise MirrorError("iPhone 视频帧超出大小限制。")
                self._publish_packet(flags, read_exact(process.stdout, size))
        except (OSError, ValueError, EOFError, MirrorError) as exc:
            if not self._stop.is_set():
                try:
                    code = process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    code = process.poll()
                self._fail(str(exc) if isinstance(exc, MirrorError) else self._capture_error(code))

    def stop(self) -> None:
        super().stop()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout=0.5)
