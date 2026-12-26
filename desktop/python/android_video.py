"""Android MediaCodec H.264 transport, using the pinned Apache-2.0 scrcpy server.

Only a temporary dex/JAR is pushed; no package is installed. The server also
streams raw PCM audio over a second local socket, broadcast to the mirror window
through the same authenticated loopback HTTP server. Automatic clipboard
monitoring stays disabled. A separate persistent control socket is owned by this
video session, including explicit Unicode paste/clipboard reads.
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import secrets
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import adb_shell_v2  # noqa: E402
from audio_transport import PcmAudioBroadcaster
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


def _adb_server_host() -> str:
    return adb_shell_v2.adb_server_host()


def _adb_server_port() -> int:
    return adb_shell_v2.adb_server_port()


def _use_shell_v2_push() -> bool:
    return adb_shell_v2.should_use_shell_v2(platform_name=os.name)


def push_file_via_shell_v2(
    *,
    serial: str,
    local_path: Path | str,
    remote_path: str,
    timeout: float = 10.0,
    adb_path: str | None = None,
    cancel_event: threading.Event | None = None,
) -> int:
    """通过 ADB Shell V2 原子推送文件到 Android 设备，不调用 `adb push` 或 `sync:`。"""
    return adb_shell_v2.push_file(
        serial=serial,
        local_path=local_path,
        remote_path=remote_path,
        timeout=timeout,
        adb_path=adb_path,
        mode=0o644,
        atomic=True,
        verify_size=True,
        cancel_event=cancel_event,
    )


def _adbutils_error_types() -> tuple[type[BaseException], ...]:
    """返回 adbutils 异常基类；未安装时返回空元组，避免模块导入期强依赖。"""
    try:
        from adbutils.errors import AdbError

        return (AdbError,)
    except ModuleNotFoundError:
        return ()


def _is_adbutils_transport_error(exc: BaseException) -> bool:
    """判断异常是否属于可重试的连接/传输错误，而非设备离线/未授权等协议拒绝。"""
    if isinstance(exc, (OSError, EOFError)):
        return True
    return type(exc).__name__ in {"AdbConnectionError", "AdbTimeout"}


_DEVICE_UNAVAILABLE_MARKERS = (
    "offline",
    "unauthorized",
    "not found",
    "no devices",
    "no device",
    "device not found",
)


def _adbutils_error_is_device_unavailable(exc: BaseException) -> bool:
    """识别设备已离线/未授权；这类失败不应重试 adb server 或回退投屏通道。"""
    text = str(exc).lower()
    return any(marker in text for marker in _DEVICE_UNAVAILABLE_MARKERS)


def push_file_via_adbutils(
    *,
    serial: str,
    local_path: Path | str,
    remote_path: str,
    timeout: float = 10.0,
    adb_path: str | None = None,
) -> int:
    """通过 adbutils SYNC 协议推送文件到 Android 设备，不调用 `adb push` 子进程。"""
    try:
        import adbutils
    except ModuleNotFoundError as exc:
        raise MirrorError("缺少 adbutils 依赖，无法推送 Android 组件。") from exc

    if adb_path and not os.environ.get("ADBUTILS_ADB_PATH") and Path(adb_path).is_file():
        os.environ["ADBUTILS_ADB_PATH"] = adb_path

    client = adbutils.AdbClient(
        host=_adb_server_host(),
        port=_adb_server_port(),
        socket_timeout=timeout,
    )
    device = client.device(serial=serial)
    # 使用 adbutils 默认的 check=False：数据通道拿到 OKAY 即成功。
    # check=True 会在推送结束后再开一条 SYNC 连接做 stat；Windows 上
    # USB 传输偶发抖动时，第二次 stat 抛出的空 AdbError 会被误判为
    # 推送失败，而实际文件已经写入。是否需要校验由调用方按场景决定。
    return int(device.sync.push(Path(local_path), remote_path, mode=0o644, check=False))


class AndroidPushBlockedError(MirrorError):
    """ADB 文件推送不可用（WinError 590 或 adbutils 传输失败）。

    供 MirrorManager 识别并安全回退到不推送任何文件的只读 screenrecord 兼容通道。
    """

    def __init__(self, message: str, *, winerror: int | None = None) -> None:
        super().__init__(message)
        self.winerror = winerror


class AndroidEncoderError(MirrorError):
    """设备硬件编码器无法按当前画质启动 scrcpy 视频流。

    MirrorManager 会在原生画质失败时用 1080p 参数重试；仍失败则交给
    screenrecord 兼容通道。不要把这类错误误判为 ADB 推送失败。
    """


def is_scrcpy_encoder_failure(text: str) -> bool:
    """识别 scrcpy server 的编码器/采集启动失败，不匹配普通的编码器初始化日志。"""
    if "Capture/encoding error:" not in text:
        return False
    return any(
        marker in text
        for marker in (
            "MediaCodec",
            "CodecException",
            "IllegalArgumentException",
            "ERROR_INSUFFICIENT_RESOURCE",
            "0xfffffc0e",
        )
    )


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
        self._mcp_geometry_version = 0
        self._push_blocked = False
        self._push_blocked_winerror: int | None = None
        self._encoder_start_failed = False
        # 音频与视频共用一次 scrcpy server 启动；没有音频时只影响声音，不影响画面。
        self._audio_socket: socket.socket | None = None
        self._audio_thread: threading.Thread | None = None
        self._audio_broadcaster = PcmAudioBroadcaster(log=self._log)

    def mcp_geometry(self) -> tuple[int, int, int]:
        with self._lock:
            return self._width or 0, self._height or 0, self._mcp_geometry_version

    def mcp_capture_commands(self) -> tuple[list[str], list[str]]:
        """只返回本会话固定设备的两个只读命令；不接受外部命令参数。"""
        if not self._adb or not self.active:
            raise MirrorError("Android 投屏尚未连接。")
        prefix = [self._adb, "-s", self.identifier]
        return prefix + ["exec-out", "screencap", "-p"], prefix + ["shell", "dumpsys", "window", "displays"]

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

    def _adb_server_port(self) -> int:
        return _adb_server_port()

    def _adb_server_state(self) -> str:
        """只用本机 TCP 探测 adb server，不额外启动任何 adb 进程。"""
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.4)
            code = probe.connect_ex((_adb_server_host(), self._adb_server_port()))
            return "listening" if code == 0 else "down:%s" % code
        except OSError as exc:
            return "down:%s" % type(exc).__name__
        finally:
            try:
                probe.close()
            except OSError:
                pass

    def _adb_log_value(self, value: object, limit: int = 400) -> str:
        text = self._sanitize(str(value)) or "-"
        text = text.replace("\r", "\\r").replace("\n", "\\n")
        if len(text) > limit:
            text = text[:limit] + "…"
        return text

    def _adb_error_detail(self, exc: BaseException) -> str:
        """记录 OSError 的结构化字段；不写入完整可执行文件路径或设备 ID。"""
        adb_name = self._adb_log_value(Path(self._adb).name if self._adb else "-", 80)
        if isinstance(exc, OSError):
            errno = getattr(exc, "errno", None)
            winerror = getattr(exc, "winerror", None)
            return (
                "class=%s errno=%s winerror=%s strerror=%s adb=%s"
                % (
                    type(exc).__name__,
                    errno if errno is not None else "-",
                    winerror if winerror is not None else "-",
                    self._adb_log_value(getattr(exc, "strerror", None) or "-"),
                    adb_name,
                )
            )
        return "class=%s error=%s adb=%s" % (
            type(exc).__name__,
            self._adb_log_value(str(exc) or "-"),
            adb_name,
        )

    def _adb_result_output(self, result: subprocess.CompletedProcess, limit: int = 400) -> str:
        output = b"\n".join(part for part in (result.stdout, result.stderr) if part)
        return self._adb_log_value(output.decode("utf-8", "replace") or "-", limit)

    def _probe_child_process(self, name: str, command: list[str]) -> int | None:
        """push 进程创建失败后，判断是个别 adb 还是所有子进程都启动不了。"""
        started = time.perf_counter()
        try:
            result = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True,
                timeout=5.0, creationflags=_CREATION_FLAGS,
            )
        except OSError as exc:
            self._log(
                "capture adb probe name=%s outcome=oserror %s elapsedMs=%d"
                % (name, self._adb_error_detail(exc), round((time.perf_counter() - started) * 1000))
            )
            return None
        except subprocess.TimeoutExpired:
            self._log(
                "capture adb probe name=%s outcome=timeout elapsedMs=%d"
                % (name, round((time.perf_counter() - started) * 1000))
            )
            return None
        self._log(
            "capture adb probe name=%s outcome=exited rc=%s elapsedMs=%d output=%s"
            % (
                name,
                result.returncode,
                round((time.perf_counter() - started) * 1000),
                self._adb_result_output(result, limit=300),
            )
        )
        return result.returncode

    def _probe_adb_processes(self) -> bool | None:
        adb_version_ok: bool | None = None
        if self._adb:
            rc = self._probe_child_process("adb-version", [self._adb, "version"])
            adb_version_ok = rc == 0
        if os.name == "nt":
            command = [os.environ.get("ComSpec", "cmd.exe"), "/d", "/c", "exit", "0"]
            self._probe_child_process("cmd", command)
        else:
            self._probe_child_process("true", ["/bin/true"])
        return adb_version_ok

    def _log_capture_environment(self) -> None:
        adb = Path(self._adb) if self._adb else None
        bundled = int(bool(adb and "platform-tools" in adb.parts))
        self._log(
            "capture env os=%s release=%s version=%s python=%s adb=%s adbBundled=%d "
            "creationflags=0x%x serverPort=%s"
            % (
                os.name,
                platform.release() or "-",
                platform.version() or "-",
                platform.python_version(),
                self._adb_log_value(adb.name if adb else "-", 80),
                bundled,
                _CREATION_FLAGS,
                self._adb_server_port(),
            )
        )

    def _server_arguments(self, scid: int, max_size: int) -> list[str]:
        """Build the scrcpy server command for the current audio preference."""
        audio_options = ["audio=true", "audio_codec=raw"] if self._audio_enabled else ["audio=false"]
        return [
            f"CLASSPATH={self._remote_jar}", "app_process", "/", "com.genymobile.scrcpy.Server", SERVER_VERSION,
            f"scid={scid:08x}", "log_level=warn", "tunnel_forward=true",
            *audio_options, "control=true",
            "clipboard_autosync=false", "power_on=false", "cleanup=false", "send_device_meta=false",
            "video_codec=h264", "max_fps=60", f"max_size={max_size}",
            f"video_bit_rate={self.profile.bitrate}", "video_codec_options=i-frame-interval=1",
        ]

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
            push_blocked = self._push_blocked
            push_winerror = self._push_blocked_winerror
            encoder_failed = self._encoder_start_failed or (
                not push_blocked and self._frames == 0 and self._encoder_error_in_output()
            )
            self.stop()
            if push_blocked:
                raise AndroidPushBlockedError(error, winerror=push_winerror)
            if encoder_failed:
                raise AndroidEncoderError(
                    "设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。"
                )
            raise MirrorError(error)
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        result.update(transport="h264", controlTransport="scrcpy", fps=60)
        self._log("started kind=android transport=h264 control=scrcpy quality=%s audio=%d size=%sx%s" % (
            self.quality, 1 if self._audio_enabled else 0, self._width, self._height,
        ))
        return result

    def status(self) -> dict:
        result = super().status()
        result["controlTransport"] = "scrcpy"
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

    # ---------- 音频 ----------

    def _session_payload(self, url: str) -> dict:
        payload = super()._session_payload(url)
        # scrcpy 的音频流比首帧稍晚就绪：最多等 2 秒，拿不到就只投画面。
        if (
            self._audio_socket is not None
            and self._audio_broadcaster.wait_ready(2.0)
        ):
            payload["audioUrl"] = f"http://127.0.0.1:{self._port}/audio/{self.token}"
            payload["audio"] = {
                "codec": "pcm_s16le",
                "sampleRate": 48000,
                "channels": 2,
            }
        return payload

    def authorized_audio_path(self, path: str) -> bool:
        return self._audio_broadcaster.ready and path.split("?", 1)[0] == "/audio/" + self.token

    def serve_audio_client(self, handler) -> None:
        self._audio_broadcaster.serve_client(handler)

    def _recv_stream(self, stream: socket.socket, count: int) -> bytes:
        parts = bytearray()
        while len(parts) < count and not self._stop.is_set():
            try:
                chunk = stream.recv(count - len(parts))
            except socket.timeout:
                continue
            if not chunk:
                raise EOFError("audio closed")
            parts.extend(chunk)
        if len(parts) != count:
            raise EOFError("audio stopped")
        return bytes(parts)

    def _start_audio(self) -> bool:
        """连接 scrcpy 音频 socket 并启动读取线程。

        OSError（连接被拒/超时）不能静默跳过：scrcpy server 固定按
        video → audio → control 的顺序 accept，跳过音频连接会让控制通道
        被当成音频，随后卡在 codec header 等待启动超时。因此这里直接抛出
        MirrorError，让 start() 立即给出准确提示。
        RuntimeError（线程无法启动，且音频 socket 已被 server accept）可以
        关闭音频后降级为无声投屏，返回 False 继续视频/控制通道。
        """
        try:
            with self._capture_lock:
                if self._stop.is_set():
                    return False
                self._audio_socket = socket.create_connection(
                    ("127.0.0.1", self._forward_port), timeout=1.0
                )
                self._audio_thread = threading.Thread(
                    target=self._read_audio, name="pmd-h264-audio", daemon=True
                )
                self._audio_thread.start()
            return True
        except RuntimeError as exc:
            self._log(
                "capture audio-thread failed class=%s error=%s"
                % (type(exc).__name__, self._sanitize(str(exc)) or "-")
            )
            with self._capture_lock:
                self._close_audio()
            return False
        except OSError as exc:
            self._log(
                "capture audio-connect failed class=%s error=%s"
                % (type(exc).__name__, self._sanitize(str(exc)) or "-")
            )
            with self._capture_lock:
                self._close_audio()
            raise MirrorError("手机声音通道握手失败，请重新连接手机后重试。") from exc

    def _read_audio(self) -> None:
        """读取 raw PCM 并广播；音频失败只记一行，不影响视频会话。"""
        stream = self._audio_socket
        if stream is None:
            return
        try:
            stream.settimeout(1.0)
            # 音频 socket 不是第一条连接，scrcpy 不会发 dummy 字节，直接以 4 字节
            # codec id 开头（只有第一条视频 socket 才有 dummy；音频 socket 若被误
            # 当成首条，前面会多一个 0x00，首个 u32 变成 0x00007261）。
            first = self._recv_stream(stream, 4)
            codec = struct.unpack(">I", first)[0]
            if codec == 0x00007261:
                if self._recv_stream(stream, 1) != b"\x77":
                    raise MirrorError("Android 返回了不支持的音频格式。")
                codec = 0x00726177
            if codec == 0:
                # scrcpy 用 4 字节 0 表示音频采集被系统禁用。
                raise MirrorError("Android 音频采集不可用，已只投屏画面。")
            if codec != 0x00726177:
                raise MirrorError("Android 返回了不支持的音频格式。")
            self._log("capture audio codec=pcm_s16le")
            while not self._stop.is_set():
                flags, size = struct.unpack(">QI", self._recv_stream(stream, 12))
                if not 0 < size <= 1024 * 1024:
                    raise MirrorError("Android 音频帧超出大小限制。")
                data = self._recv_stream(stream, size)
                if flags & (1 << 63):
                    continue  # 编码配置包，不是 PCM
                self._audio_broadcaster.publish(data, flags & ((1 << 62) - 1))
        except (OSError, EOFError, ValueError, struct.error, MirrorError) as exc:
            if not self._stop.is_set():
                self._log(
                    "audio failed class=%s error=%s"
                    % (type(exc).__name__, self._sanitize(str(exc)) or "-")
                )
        finally:
            stats = self._audio_broadcaster.stats()
            self._log(
                "audio stopped packets=%s bytes=%s droppedBytes=%s"
                % (stats["packets"], stats["bytes"], stats["droppedBytes"])
            )

    def _close_audio(self) -> None:
        stream, self._audio_socket = self._audio_socket, None
        if stream is not None:
            try:
                stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                stream.close()
            except OSError:
                pass
        self._audio_broadcaster.close()

    def _log_adb_failure(self, stage: str, result: subprocess.CompletedProcess) -> None:
        """记录 ADB 的失败阶段和脱敏输出，不把设备 ID 写进日志。"""
        output = b"\n".join(part for part in (result.stdout, result.stderr) if part)
        self._log(
            "capture adb stage=%s rc=%s output=%s"
            % (stage, result.returncode, self._sanitize(output.decode("utf-8", "replace")) or "-")
        )

    def _encoder_error_in_output(self, exc: BaseException | None = None) -> bool:
        """scrcpy server 是否报告了编码器/采集错误；只读已脱敏的尾部日志。"""
        if any(is_scrcpy_encoder_failure(line) for line in self._stderr_tail):
            return True
        return exc is not None and is_scrcpy_encoder_failure(str(exc))

    def _capture_failed(
        self, stage: str, exc: Exception, process: subprocess.Popen | None
    ) -> None:
        """保留投屏断开位置与 scrcpy 尾部；界面仍显示简洁的中文错误。"""
        server_rc = process.poll() if process is not None else None
        self._log(
            "capture diagnostic stage=%s class=%s error=%s serverRc=%s server=%s"
            % (
                stage,
                type(exc).__name__,
                self._sanitize(str(exc)) or "-",
                server_rc,
                self._stderr_message() or "-",
            )
        )
        encoder_failure = self._frames == 0 and self._encoder_error_in_output(exc)
        if encoder_failure:
            self._encoder_start_failed = True
            message = "设备视频编码器不支持当前画质，请切换到 1080p 或 720p 后重试。"
        else:
            message = str(exc) if isinstance(exc, MirrorError) else "Android 视频通道已断开，请重新连接。"
        self._fail(message, phase="android-" + stage, error_class=type(exc).__name__)

    def _restart_adb_server(self, *, deadline: float | None = None) -> None:
        """ADB 文件推送被 Windows 拒绝时，重启共享 adb server 后重试一次。

        现场日志出现 WinError 590（DebugActiveProcess 意外失败），常见原因是
        另一个 adb/手机助手留下的旧 server。只在本会话的 push 失败时执行，
        不改变设备轮询使用的 adb 进程。
        """
        self._log(
            "capture adb recover begin port=%s state=%s"
            % (self._adb_server_port(), self._adb_server_state())
        )
        for command in ("kill-server", "start-server"):
            if self._stop.is_set():
                break
            cmd_timeout = 10.0
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    self._log("capture adb recover command=%s skipped=budget" % command)
                    break
                cmd_timeout = min(4.0, remaining)
            try:
                result = self._run_adb(command, timeout=cmd_timeout)
                self._log(
                    "capture adb recover command=%s rc=%s output=%s"
                    % (command, result.returncode, self._adb_result_output(result))
                )
            except (OSError, subprocess.SubprocessError) as exc:
                self._log(
                    "capture adb recover command=%s %s"
                    % (command, self._adb_error_detail(exc))
                )
        self._log(
            "capture adb recover end port=%s state=%s"
            % (self._adb_server_port(), self._adb_server_state())
        )

    def _wait_for_adb_device(self, timeout: float = 8.0) -> bool:
        """重启 adb server 后，等待目标设备重新进入 device 状态。

        adb kill-server/start-server 后设备枚举可能滞后几秒；立即重试
        sync.push 会得到 'device not found'，从而错误地回退到低画质
        screenrecord 通道。这里只轮询 get-state，不启动投屏 server。
        """
        deadline = time.monotonic() + max(0.5, timeout)
        while not self._stop.is_set() and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                result = self._run_adb("get-state", timeout=min(2.0, max(0.2, remaining)))
            except (OSError, subprocess.SubprocessError):
                result = None
            output = (
                (result.stdout or b"").decode("utf-8", "replace").strip()
                if result is not None
                else ""
            )
            if result is not None and result.returncode == 0 and output == "device":
                return True
            self._stop.wait(0.5)
        return False

    def _push_server_once(
        self,
        server: Path,
        *,
        use_shell_v2: bool | None = None,
        timeout: float = 10.0,
    ) -> int:
        if not self._remote_jar:
            raise MirrorError("Android 投屏目标路径未初始化。")
        if use_shell_v2 is None:
            use_shell_v2 = _use_shell_v2_push()
        if use_shell_v2:
            return push_file_via_shell_v2(
                serial=self.identifier,
                local_path=server,
                remote_path=self._remote_jar,
                timeout=timeout,
                adb_path=self._adb,
                cancel_event=self._stop,
            )
        return push_file_via_adbutils(
            serial=self.identifier,
            local_path=server,
            remote_path=self._remote_jar,
            timeout=timeout,
            adb_path=self._adb,
        )

    def _adb_push_server(self, server: Path) -> int:
        """推送 scrcpy server（Windows 默认 Shell V2，其余平台默认 adbutils）；首次连接/传输故障时重启 adb server 再试一次。"""
        use_shell_v2 = _use_shell_v2_push()
        transport = "shell_v2" if use_shell_v2 else "adbutils"
        # 控制在 start() 的 15 秒首帧等待预算内，确保两次失败能触发兼容回退。
        budget_deadline = time.monotonic() + 12.0 if use_shell_v2 else None
        first_timeout = 5.0 if use_shell_v2 else 10.0
        try:
            server_bytes = server.stat().st_size
        except OSError:
            server_bytes = -1
        self._log(
            "capture adb push start attempt=1 transport=%s remoteJar=%s server=%s serverBytes=%s "
            "timeout=%g port=%s state=%s"
            % (
                transport,
                self._remote_jar or "-",
                self._adb_log_value(server.name, 80),
                server_bytes,
                first_timeout,
                self._adb_server_port(),
                self._adb_server_state(),
            )
        )
        push_errors = (
            OSError,
            EOFError,
            subprocess.SubprocessError,
            adb_shell_v2.AdbShellV2Error,
            *_adbutils_error_types(),
        )
        try:
            pushed_bytes = self._push_server_once(
                server, use_shell_v2=use_shell_v2, timeout=first_timeout
            )
            self._log(
                "capture adb push done attempt=1 transport=%s remoteJar=%s pushedBytes=%s"
                % (transport, self._remote_jar or "-", pushed_bytes)
            )
            return pushed_bytes
        except push_errors as exc:
            self._log(
                "capture adb push failed attempt=1 transport=%s %s remoteJar=%s server=%s "
                "port=%s state=%s"
                % (
                    transport,
                    self._adb_error_detail(exc),
                    self._remote_jar or "-",
                    self._adb_log_value(server.name, 80),
                    self._adb_server_port(),
                    self._adb_server_state(),
                )
            )
            if self._stop.is_set() or isinstance(
                exc,
                (
                    adb_shell_v2.AdbOperationCancelled,
                    adb_shell_v2.AdbDeviceUnavailableError,
                    adb_shell_v2.AdbShellV2UnsupportedError,
                    adb_shell_v2.AdbShellCommandError,
                ),
            ):
                raise
            if isinstance(exc, _adbutils_error_types()):
                # adbutils 的错误文本可能为空（error=-）；只有明确离线/未授权
                # 才直接失败，其余按传输故障处理，重启 server 后重试一次。
                if _adbutils_error_is_device_unavailable(exc):
                    raise
            elif not (
                use_shell_v2
                and isinstance(exc, (adb_shell_v2.AdbTransportError, TimeoutError))
            ) and not _is_adbutils_transport_error(exc):
                raise
            adb_version_ok = self._probe_adb_processes()
            winerror = getattr(exc, "winerror", None)
            plain_adb_error = type(exc).__name__ == "AdbError"
            restarted = False
            if os.name == "nt" and adb_version_ok is True and winerror == 590:
                # WinError 590 是子进程创建/DebugActiveProcess 失败，不是 USB
                # 传输抖动；保持原有快速回退，避免无意义地重启 server。
                self._log(
                    "capture adb push blocked winerror=590 adbVersionOk=1 skipRecover=1"
                )
                raise
            if self._stop.is_set():
                raise
            if use_shell_v2 and isinstance(
                exc,
                (
                    adb_shell_v2.AdbTransportError,
                    TimeoutError,
                    OSError,
                    EOFError,
                ),
            ):
                self._log(
                    "capture adb push recover reason=shell_v2=%s adbVersionOk=%d"
                    % (type(exc).__name__, int(bool(adb_version_ok)))
                )
                try:
                    self._restart_adb_server(deadline=budget_deadline)
                except TypeError:
                    self._restart_adb_server()
                except Exception:
                    pass
                restarted = True
                wait_seconds = 8.0
                if budget_deadline is not None:
                    remaining_for_wait = budget_deadline - time.monotonic() - 1.5
                    if remaining_for_wait <= 0.2:
                        self._log("capture adb push retry skipped reason=budget")
                        raise
                    wait_seconds = min(8.0, remaining_for_wait)
                if self._stop.is_set() or not self._wait_for_adb_device(wait_seconds):
                    self._log(
                        "capture adb push retry skipped reason=device-not-ready"
                    )
                    raise
            elif os.name == "nt" and adb_version_ok is True and plain_adb_error:
                # 空文本 AdbError 常见于 adb server 的 USB 传输短暂失效：
                # 数据可能尚未写入，也可能刚写完。重启 server 后先等设备
                # 重新进入 device 状态，再真实地重试一次 sync.push；成功则
                # 继续 scrcpy 高清通道，失败才交给 MirrorManager 回退。
                self._log(
                    "capture adb push recover reason=adbutils=AdbError adbVersionOk=1"
                )
                try:
                    self._restart_adb_server()
                except Exception:
                    pass
                restarted = True
                if self._stop.is_set() or not self._wait_for_adb_device(8.0):
                    self._log(
                        "capture adb push retry skipped reason=device-not-ready"
                    )
                    raise
            if not restarted:
                if self._stop.is_set():
                    raise
                self._restart_adb_server()
            if self._stop.is_set():
                raise
            retry_timeout = 10.0
            if budget_deadline is not None:
                remaining = budget_deadline - time.monotonic()
                if remaining <= 0.5:
                    self._log("capture adb push retry skipped reason=budget")
                    raise
                retry_timeout = min(5.0, remaining)
            self._log(
                "capture adb push retry attempt=2 transport=%s remoteJar=%s server=%s port=%s state=%s"
                % (
                    transport,
                    self._remote_jar or "-",
                    self._adb_log_value(server.name, 80),
                    self._adb_server_port(),
                    self._adb_server_state(),
                )
            )
            try:
                pushed_bytes = self._push_server_once(
                    server, use_shell_v2=use_shell_v2, timeout=retry_timeout
                )
                self._log(
                    "capture adb push done attempt=2 transport=%s remoteJar=%s pushedBytes=%s"
                    % (transport, self._remote_jar or "-", pushed_bytes)
                )
                return pushed_bytes
            except push_errors as retry_exc:
                self._log(
                    "capture adb push failed attempt=2 transport=%s %s remoteJar=%s server=%s "
                    "port=%s state=%s"
                    % (
                        transport,
                        self._adb_error_detail(retry_exc),
                        self._remote_jar or "-",
                        self._adb_log_value(server.name, 80),
                        self._adb_server_port(),
                        self._adb_server_state(),
                    )
                )
                self._probe_adb_processes()
                raise

    def _capture_video(self, server: Path) -> None:
        stage = "prepare"
        process: subprocess.Popen | None = None
        try:
            self._log("capture start quality=%s server=%s" % (self.quality, SERVER_VERSION))
            self._log_capture_environment()
            scid = secrets.randbits(31)
            self._remote_jar = f"/data/local/tmp/pmd-video-{scid:08x}.jar"
            stage = "push"
            self._log("capture stage=push")
            transport = "shell_v2" if _use_shell_v2_push() else "adbutils"
            try:
                self._adb_push_server(server)
            except adb_shell_v2.AdbOperationCancelled:
                self._remote_jar = None
                if self._stop.is_set():
                    return
                raise MirrorError("无法准备 Android 投屏组件，请重新确认 USB 调试授权。") from None
            except adb_shell_v2.AdbShellV2Error as exc:
                self._log(
                    "capture adb stage=push transport=%s %s"
                    % (transport, self._adb_error_detail(exc))
                )
                if isinstance(exc, adb_shell_v2.AdbDeviceUnavailableError):
                    self._remote_jar = None
                    raise MirrorError("无法准备 Android 投屏组件，请重新确认 USB 调试授权。") from exc
                self._push_blocked = True
                self._push_blocked_winerror = getattr(exc, "winerror", None)
                if isinstance(exc, adb_shell_v2.AdbShellV2UnsupportedError):
                    self._remote_jar = None
                    raise MirrorError("当前 Android 设备不支持 Shell V2 文件推送，正在尝试兼容投屏通道。") from exc
                raise MirrorError("无法推送 Android 投屏组件，正在尝试兼容投屏通道。") from exc
            except TimeoutError as exc:
                self._log(
                    "capture adb stage=push transport=%s %s"
                    % (transport, self._adb_error_detail(exc))
                )
                self._push_blocked = True
                self._push_blocked_winerror = getattr(exc, "winerror", None)
                raise MirrorError("Android 投屏组件推送超时，正在尝试兼容投屏通道。") from exc
            except OSError as exc:
                winerror = getattr(exc, "winerror", None)
                self._push_blocked = True
                self._push_blocked_winerror = winerror
                self._remote_jar = None
                if os.name == "nt":
                    if winerror == 590:
                        msg = (
                            "Windows 启动 ADB 文件推送失败（WinError 590，ERROR_DEBUG_ATTACH_FAILED），"
                            "可能受系统环境或安全策略限制。"
                        )
                    else:
                        msg = (
                            "Windows 启动 ADB 文件推送失败（WinError %s），可能受系统环境或安全策略限制。"
                            % (winerror or "未知",)
                        )
                else:
                    msg = "无法启动 ADB 文件推送，请重新连接手机后重试。"
                raise MirrorError(msg) from exc
            except MirrorError:
                self._remote_jar = None
                raise
            except (EOFError, subprocess.SubprocessError, struct.error, AssertionError, *_adbutils_error_types()) as exc:
                self._log(
                    "capture adb stage=push transport=%s %s"
                    % (transport, self._adb_error_detail(exc))
                )
                if _adbutils_error_is_device_unavailable(exc):
                    self._remote_jar = None
                    raise MirrorError("无法准备 Android 投屏组件，请重新确认 USB 调试授权。") from exc
                # adbutils 在 Windows 上也可能被系统策略拦截（错误文本为空），
                # 此时和 WinError 590 一样交给 MirrorManager 回退到只读投屏。
                self._push_blocked = True
                self._push_blocked_winerror = getattr(exc, "winerror", None)
                self._remote_jar = None
                raise MirrorError("无法准备 Android 投屏组件，请重新确认 USB 调试授权。") from exc
            if self._stop.is_set():
                return
            stage = "forward"
            self._log("capture stage=forward")
            forwarded = self._run_adb("forward", "tcp:0", f"localabstract:scrcpy_{scid:08x}")
            if forwarded.returncode:
                self._log_adb_failure(stage, forwarded)
                raise MirrorError("无法建立 Android USB 视频通道。")
            self._forward_port = int(forwarded.stdout.strip())
            if self._stop.is_set():
                return
            # Keep 1080p/720p on the shorter edge, rather than shrinking a tall
            # portrait screen to only 486x1080 in the old desktop scaler.
            stage = "screen-size"
            if self.quality != "native":
                self._log("capture stage=screen-size")
                wm_result = self._run_adb("shell", "wm", "size")
                if wm_result.returncode:
                    self._log_adb_failure(stage, wm_result)
                wm_size = wm_result.stdout.decode("utf-8", "replace")
            else:
                wm_size = ""
            max_size = capture_max_size(self.quality, wm_size)
            if self._stop.is_set():
                return
            arguments = self._server_arguments(scid, max_size)
            stage = "server-start"
            self._log("capture stage=server-start")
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
            stage = "video-connect"
            self._log("capture stage=video-connect")
            deadline = time.monotonic() + 8.0
            last_video_error = ""
            while not self._stop.is_set():
                try:
                    self._video_socket = socket.create_connection(("127.0.0.1", self._forward_port), timeout=0.5)
                    if self._video_socket.recv(1) == b"\x00":
                        break
                    last_video_error = "unexpected-dummy-byte"
                except (OSError, socket.timeout) as exc:
                    last_video_error = type(exc).__name__
                if self._video_socket:
                    self._video_socket.close()
                    self._video_socket = None
                if process.poll() is not None or time.monotonic() >= deadline:
                    if last_video_error:
                        self._log("capture video-connect lastError=%s" % last_video_error)
                    raise MirrorError(self._stderr_message() or "Android 视频编码器没有响应。")
                self._stop.wait(0.05)
            # 音频 socket 必须接在 video 之后、control 之前：scrcpy server 按
            # video → audio → control 的顺序 accept，错位会让控制通道读到音频数据。
            # 关闭音频时 scrcpy 只 accept video → control，不能再连音频 socket。
            if self._audio_enabled:
                stage = "audio-connect"
                self._log("capture stage=audio-connect")
                # scrcpy server 固定按 video → audio → control 顺序 accept：
                # 音频连接失败不能跳过，否则控制通道会错位并卡到启动超时，
                # 因此 _start_audio 对 OSError 直接抛出明确错误；只有音频线程
                # 无法启动（socket 已被 accept）时才降级为无声投屏。
                if not self._start_audio():
                    if self._stop.is_set():
                        return
                    self._log("capture audio-thread degraded=silent")
            # scrcpy 依次 accept 视频、音频、控制 socket，接齐后才发送 codec header。
            # 同一 session 的第三条连接，不创建第二个手机进程或 adb shell。
            stage = "control-connect"
            self._log("capture stage=control-connect")
            with self._capture_lock:
                if self._stop.is_set():
                    return
                control_stream = socket.create_connection(("127.0.0.1", self._forward_port), timeout=0.5)
                self._control_channel = AndroidControlChannel(control_stream, self._video_geometry)
            stage = "codec-header"
            self._log("capture stage=codec-header")
            codec, self._width, self._height = struct.unpack(">III", self._recv(12))
            if codec != 0x68323634 or not (0 < self._width <= 16384 and 0 < self._height <= 16384):
                raise MirrorError("Android 返回了不支持的视频格式。")
            self._log("capture codec=h264 size=%sx%s" % (self._width, self._height))
            self._log("capture streaming")
            while not self._stop.is_set():
                stage = "frame-header"
                flags, size = struct.unpack(">QI", self._recv(12))
                if not 0 < size <= MAX_PACKET_BYTES:
                    raise MirrorError("Android 视频帧超出大小限制。")
                stage = "frame-payload"
                self._publish_packet(flags, self._recv(size))
        except (OSError, ValueError, EOFError, subprocess.SubprocessError, MirrorError) as exc:
            if not self._stop.is_set():
                self._capture_failed(stage, exc, process)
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
        with self._lock:
            self._mcp_geometry_version += 1
        if self._control_channel:
            self._control_channel.cancel_touch()

    def _cleanup_capture(self) -> None:
        self._close_control()
        self._close_audio()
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
        self._close_audio()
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
