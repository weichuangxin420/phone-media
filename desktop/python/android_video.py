"""Android MediaCodec H.264 transport, using the pinned Apache-2.0 scrcpy server.

Only a temporary dex/JAR is pushed; no package is installed. Audio and automatic
clipboard monitoring are disabled. A separate persistent control socket is
owned by this video session, including explicit Unicode paste/clipboard reads.
"""
from __future__ import annotations

import hashlib
import os
import re
import secrets
import shlex
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from mirror import MirrorError, MirrorSession, _CREATION_FLAGS, _terminate_processes
from android_control import AndroidControlChannel, AndroidSocketController

SERVER_VERSION = "3.3.4"
SERVER_SHA256 = "8588238c9a5a00aa542906b6ec7e6d5541d9ffb9b5d0f6e1bc0e365e2303079e"
SERVER_URL = f"https://github.com/Genymobile/scrcpy/releases/download/v{SERVER_VERSION}/scrcpy-server-v{SERVER_VERSION}"
from h264_transport import (
    H264StreamSession, CONFIG_FLAG, KEY_FLAG, MAX_PACKET_BYTES, MAX_GOP_BYTES,
    MAX_GOP_PACKETS, CLIENT_PACKETS, _Client, h264_dimensions,
)

def scrcpy_server_path() -> Path | None:
    explicit = os.environ.get("PMD_ANDROID_VIDEO_SERVER")
    root = Path(__file__).resolve().parents[1]
    candidates = [Path(explicit)] if explicit else [
        root / "native" / "scrcpy-server.jar",
        root / "artifacts" / "toolchains" / f"scrcpy-server-v{SERVER_VERSION}.jar",
        Path("/opt/homebrew/opt/scrcpy/share/scrcpy/scrcpy-server"),
        Path("/usr/local/opt/scrcpy/share/scrcpy/scrcpy-server"),
    ]
    for path in candidates:
        if not path.is_file():
            continue
        if path.stat().st_size > 2 * 1024 * 1024:
            if explicit:
                raise MirrorError("Android 投屏组件校验失败，请重新构建安装包。")
            continue
        if hashlib.sha256(path.read_bytes()).hexdigest() == SERVER_SHA256:
            return path
        if explicit or path == candidates[0]:
            raise MirrorError("Android 投屏组件校验失败，请重新构建安装包。")
    return None


def capture_max_size(quality: str, wm_size: str) -> int:
    if quality == "native":
        return 0
    matches = re.findall(r"(?:Physical|Override) size:\s*(\d+)x(\d+)", wm_size)
    if not matches:
        raise MirrorError("无法读取 Android 屏幕尺寸，请重新连接。")
    width, height = (int(value) for value in matches[-1])
    if not (0 < width <= 16384 and 0 < height <= 16384):
        raise MirrorError("Android 屏幕尺寸不正确。")
    short_edge = 1080 if quality == "1080p" else 720
    return max(8, int(max(width, height) * min(1.0, short_edge / min(width, height))) // 8 * 8)


class AndroidVideoSession(H264StreamSession):
    """Forward timestamped H.264 access units without FFmpeg or JPEG encoding."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._video_socket: socket.socket | None = None
        self._forward_port: int | None = None
        self._remote_jar: str | None = None
        self._adb: str | None = None
        self._capture_thread: threading.Thread | None = None
        self._control_channel: AndroidControlChannel | None = None

    def _video_geometry(self) -> tuple[int, int]:
        # 尺寸由 SPS 更新，scrcpy 按编码画面尺寸映射回真实显示坐标；不再猜 user_rotation。
        with self._lock:
            return self._width or 0, self._height or 0

    def create_input_controller(self) -> AndroidSocketController:
        channel = self._control_channel
        if channel is None or channel.closed:
            raise MirrorError("Android 持续控制不可用，请重新连接投屏。")
        return AndroidSocketController(channel)

    def control_channel(self) -> AndroidControlChannel:
        channel = self._control_channel
        if channel is None or channel.closed:
            raise MirrorError("Android 持续控制不可用，请重新连接投屏。")
        return channel

    def _run_adb(self, *arguments: str, timeout: float = 3.0) -> subprocess.CompletedProcess:
        if not self._adb:
            raise MirrorError("没有找到 adb，无法启动 Android 投屏。")
        return subprocess.run(
            [self._adb, "-s", self.identifier, *arguments],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
            creationflags=_CREATION_FLAGS,
        )

    def start(self) -> dict:
        server = scrcpy_server_path()
        if server is None:
            raise MirrorError("缺少 Android 高清投屏组件，请重新构建安装包。")
        self._adb = self._resolve_tool("adb", self._adb_path)
        if not self._adb:
            raise MirrorError("没有找到 adb，无法启动 Android 投屏。")
        self._started = True
        self._start_http_server()
        self._capture_thread = threading.Thread(target=self._capture_video, args=(server,), name="pmd-h264", daemon=True)
        self._capture_thread.start()
        if not self._first_frame.wait(15.0) or self._error or self._stop.is_set():
            error = self._error or "Android 高清投屏启动超时，请保持手机解锁后重试。"
            self.stop()
            raise MirrorError(error)
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        result.update(transport="h264", fps=60)
        self._log("started kind=android transport=h264 quality=%s size=%sx%s" % (self.quality, self._width, self._height))
        return result

    def _recv(self, count: int) -> bytes:
        parts = bytearray()
        while len(parts) < count and not self._stop.is_set():
            assert self._video_socket is not None
            try:
                chunk = self._video_socket.recv(count - len(parts))
            except socket.timeout:
                continue
            if not chunk:
                raise EOFError("video closed")
            parts.extend(chunk)
        if len(parts) != count:
            raise EOFError("video stopped")
        return bytes(parts)

    def _capture_video(self, server: Path) -> None:
        try:
            scid = secrets.randbits(31)
            self._remote_jar = f"/data/local/tmp/pmd-video-{scid:08x}.jar"
            pushed = self._run_adb("push", str(server), self._remote_jar)
            if pushed.returncode:
                raise MirrorError("无法准备 Android 投屏组件，请重新确认 USB 调试授权。")
            if self._stop.is_set():
                return
            forwarded = self._run_adb("forward", "tcp:0", f"localabstract:scrcpy_{scid:08x}")
            if forwarded.returncode:
                raise MirrorError("无法建立 Android USB 视频通道。")
            self._forward_port = int(forwarded.stdout.strip())
            if self._stop.is_set():
                return
            # Keep 1080p/720p on the shorter edge, rather than shrinking a tall
            # portrait screen to only 486x1080 in the old desktop scaler.
            wm_size = self._run_adb("shell", "wm", "size").stdout.decode("utf-8", "replace") if self.quality != "native" else ""
            max_size = capture_max_size(self.quality, wm_size)
            if self._stop.is_set():
                return
            arguments = [
                f"CLASSPATH={self._remote_jar}", "app_process", "/", "com.genymobile.scrcpy.Server", SERVER_VERSION,
                f"scid={scid:08x}", "log_level=warn", "tunnel_forward=true", "audio=false", "control=true",
                "clipboard_autosync=false", "power_on=false", "cleanup=false", "send_device_meta=false",
                "video_codec=h264", "max_fps=60", f"max_size={max_size}",
                f"video_bit_rate={self.profile.bitrate}", "video_codec_options=i-frame-interval=1",
            ]
            process = subprocess.Popen(
                [self._adb, "-s", self.identifier, "shell", shlex.join(arguments)],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=_CREATION_FLAGS,
            )
            with self._capture_lock:
                if self._stop.is_set():
                    _terminate_processes([process])
                    return
                self._procs.append(process)
            threading.Thread(target=self._drain_server_log, args=(process,), daemon=True).start()
            deadline = time.monotonic() + 8.0
            while not self._stop.is_set():
                try:
                    self._video_socket = socket.create_connection(("127.0.0.1", self._forward_port), timeout=0.5)
                    if self._video_socket.recv(1) == b"\x00":
                        break
                except (OSError, socket.timeout):
                    pass
                if self._video_socket:
                    self._video_socket.close()
                    self._video_socket = None
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise MirrorError(self._stderr_message() or "Android 视频编码器没有响应。")
                self._stop.wait(0.05)
            # scrcpy 依次 accept 视频、控制 socket，接齐后才发送 codec header。
            # 同一 session 的第二条连接，不创建第二个手机进程或 adb shell。
            with self._capture_lock:
                if self._stop.is_set():
                    return
                control_stream = socket.create_connection(("127.0.0.1", self._forward_port), timeout=0.5)
                self._control_channel = AndroidControlChannel(control_stream, self._video_geometry)
            codec, self._width, self._height = struct.unpack(">III", self._recv(12))
            if codec != 0x68323634 or not (0 < self._width <= 16384 and 0 < self._height <= 16384):
                raise MirrorError("Android 返回了不支持的视频格式。")
            while not self._stop.is_set():
                flags, size = struct.unpack(">QI", self._recv(12))
                if not 0 < size <= MAX_PACKET_BYTES:
                    raise MirrorError("Android 视频帧超出大小限制。")
                self._publish_packet(flags, self._recv(size))
        except (OSError, ValueError, EOFError, subprocess.SubprocessError, MirrorError) as exc:
            if not self._stop.is_set():
                self._fail(str(exc) if isinstance(exc, MirrorError) else "Android 视频通道已断开，请重新连接。")
        finally:
            self._cleanup_capture()

    def _drain_server_log(self, process: subprocess.Popen) -> None:
        if process.stdout is None:
            return
        try:
            for line in process.stdout:
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self._stderr_tail.append(self._sanitize(text))
        except (OSError, ValueError):
            pass

    def _geometry_changed(self) -> None:
        if self._control_channel:
            self._control_channel.cancel_touch()

    def _cleanup_capture(self) -> None:
        self._close_control()
        stream = self._video_socket
        self._video_socket = None
        if stream:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            stream.close()
        for arguments in (
            ("forward", "--remove", f"tcp:{self._forward_port}") if self._forward_port else None,
            ("shell", "rm", "-f", self._remote_jar) if self._remote_jar else None,
        ):
            if arguments:
                try:
                    self._run_adb(*arguments, timeout=2.0)
                except (OSError, subprocess.SubprocessError):
                    pass
        self._forward_port = None
        self._remote_jar = None

    def _close_control(self) -> None:
        with self._capture_lock:
            channel, self._control_channel = self._control_channel, None
        if channel:
            channel.close()

    def stop(self) -> None:
        self._stop.set()
        self._close_control()
        stream = self._video_socket
        if stream:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        super().stop()
        if self._capture_thread and self._capture_thread is not threading.current_thread():
            self._capture_thread.join(timeout=6.5)
        with self._lock:
            self._video_clients.clear()
            self._gop.clear()
            self._gop_bytes = 0
