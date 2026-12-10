"""macOS iPhone USB capture → VideoToolbox H.264 → bounded local stream.

Discovery, unique-name selection and capture stay in ONE native process.
This module never enables developer mode, mounts an image, or injects input.
"""
from __future__ import annotations

import hmac
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time

from audio_transport import (
    AUDIO_CHANNELS, AUDIO_FORMAT_S16LE, AUDIO_FRAME_BYTES, AUDIO_HEADER,
    AUDIO_MAGIC, AUDIO_SAMPLE_RATE, AUDIO_VERSION, PcmAudioBroadcaster,
)
from h264_sps import rewrite_low_latency_config
from h264_transport import CONFIG_FLAG, H264StreamSession, MAX_PACKET_BYTES
from mirror import (
    MirrorError, IPHONE_FIRST_FRAME_TIMEOUT_SECONDS, _CREATION_FLAGS,
    ios_capture_helper_path, normalize_quality, quality_profile,
)

# 麦克风首次授权在首个视频帧后异步请求，不阻塞 mirror.start。
# 视频等待（可含摄像头系统授权）和音频授权等待均有上限。
AUDIO_PERMISSION_GRACE_SECONDS = 30.0
AUDIO_ACCEPT_TIMEOUT_SECONDS = IPHONE_FIRST_FRAME_TIMEOUT_SECONDS + AUDIO_PERMISSION_GRACE_SECONDS
AUDIO_HANDSHAKE_TIMEOUT_SECONDS = 5.0
AUDIO_FIRST_PCM_TIMEOUT_SECONDS = 8.0

# helper stderr 可能包含设备名/路径；只转发固定前缀的采集诊断行（不含标识符），
# 其余内容继续丢弃，避免把 AVFoundation 的原始信息写进日志。
_NATIVE_STDERR_SAFE_PREFIXES = (
    "[ios-capture] audio ",
    "[ios-capture] started",
    "[ios-capture] video samples=",
)
_NATIVE_STDERR_MAX_LINES = 20


def iphone_video_command(
    helper: str,
    device_name: str,
    quality: str = "native",
    *,
    audio_port: int | None = None,
    audio_token: str | None = None,
) -> list[str]:
    quality = normalize_quality(quality)
    if not isinstance(device_name, str) or not device_name.strip():
        raise MirrorError("无法读取所选 iPhone 的名称，请刷新设备列表后重试。")
    command = [
        helper, "--device-name", device_name, "--format", "h264", "--fps", "60",
        "--bitrate", str(quality_profile(quality).bitrate),
    ]
    if quality != "native":
        command += ["--max-short-edge", "1080" if quality == "1080p" else "720"]
    if audio_port is not None and audio_token:
        if not 0 < int(audio_port) <= 65535:
            raise MirrorError("iPhone 音频端口不正确。")
        command += ["--audio-port", str(int(audio_port)), "--audio-token", audio_token]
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
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._audio_broadcaster = PcmAudioBroadcaster(log=self._log)
        self._audio_listener: socket.socket | None = None
        self._audio_conn: socket.socket | None = None
        self._audio_thread: threading.Thread | None = None
        self._audio_port = 0
        self._audio_token = ""
        self._audio_finished = threading.Event()
        self._audio_accept_timeout = AUDIO_ACCEPT_TIMEOUT_SECONDS
        self._audio_handshake_timeout = AUDIO_HANDSHAKE_TIMEOUT_SECONDS
        self._audio_first_pcm_timeout = AUDIO_FIRST_PCM_TIMEOUT_SECONDS
        self._sps_low_latency_logged = False

    def _publish_packet(self, flags: int, data: bytes) -> None:
        # VideoToolbox 默认不在 SPS VUI 写低延迟重排信息；不改码流的话，
        # macOS WebCodecs 硬件解码器会按 Level 最大 DPB 缓冲（本机约 230–300 ms）。
        # 只在配置包上重写 SPS，PPS、关键帧和帧数据保持原样。
        if flags & CONFIG_FLAG:
            try:
                data, rewritten = rewrite_low_latency_config(data)
            except Exception:  # 重写失败必须退回原配置包，不能中断视频读取线程
                rewritten = False
            if rewritten and not self._sps_low_latency_logged:
                self._log("sps low-latency=1")
                self._sps_low_latency_logged = True
        super()._publish_packet(flags, data)

    def start(self) -> dict:
        if sys.platform != "darwin":
            raise MirrorError("此 iPhone 原生采集通道仅适用于 macOS。")
        helper = ios_capture_helper_path()
        if helper is None:
            raise MirrorError("缺少 iPhone 高清采集组件，请重新构建或安装应用。")
        if self._audio_enabled:
            try:
                self._start_audio_listener()
            except OSError as exc:
                # 音频只是附加能力：监听失败时继续纯画面投屏。
                self._log("capture audio-listen failed class=%s error=%s" % (
                    type(exc).__name__, self._sanitize(str(exc)) or "-",
                ))
        # 不传 --audio-port/--audio-token 时原生 helper 不会创建音频输出，
        # 因而不会调用 AVCaptureDevice.requestAccess(for: .audio)。
        command = iphone_video_command(
            helper, self.device_name, self.quality,
            audio_port=self._audio_port if self._audio_listener is not None else None,
            audio_token=self._audio_token if self._audio_listener is not None else None,
        )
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
            if self._audio_listener is not None:
                self._audio_thread = threading.Thread(
                    target=self._accept_audio, name="pmd-ios-audio", daemon=True,
                )
                self._threads.append(self._audio_thread)
                self._audio_thread.start()
            for target, name in ((self._drain_native_stderr, "stderr"), (self._read_video, "video")):
                thread = threading.Thread(target=target, args=(process,), name="pmd-ios-" + name, daemon=True)
                self._threads.append(thread)
                thread.start()
            self._first_frame.wait(IPHONE_FIRST_FRAME_TIMEOUT_SECONDS)
            if self._stop.is_set() or self._error or self._frames == 0:
                raise MirrorError(self._error or "iPhone 画面启动超时，请保持手机解锁，并允许 Mac 摄像头权限。")
        except (OSError, MirrorError) as exc:
            # stop() 可能被测试替换；这里先独立释放音频监听，避免遗留线程。
            self._close_audio()
            self.stop()
            if isinstance(exc, MirrorError):
                raise
            raise MirrorError("无法启动 iPhone 高清采集组件，请重新安装应用。") from exc
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        result.update(transport="h264", fps=60)
        self._log("started kind=iphone transport=h264 quality=%s audio=%d size=%sx%s firstFrameMs=%.1f" % (
            self.quality, 1 if self._audio_enabled else 0,
            self._width, self._height, (time.perf_counter() - self._started_at) * 1000,
        ))
        return result

    # ---------- 音频 ----------

    def _session_payload(self, url: str) -> dict:
        payload = super()._session_payload(url)
        # 首帧不等待可选音频；如果 PCM 晚到，随同会话的 status() 增量提供。
        payload.update(self._audio_payload())
        return payload

    def _audio_payload(self) -> dict:
        if not self._audio_ready():
            return {}
        return {
            "audioUrl": f"http://127.0.0.1:{self._port}/audio/{self.token}",
            "audio": {"codec": "pcm_s16le", "sampleRate": AUDIO_SAMPLE_RATE, "channels": AUDIO_CHANNELS},
        }

    def status(self) -> dict:
        # null 是本会话权威的「未就绪/不可用」，与其他后端不报音频状态有别。
        state = super().status()
        state["audioUrl"] = None
        state.update(self._audio_payload())
        return state

    def _audio_ready(self) -> bool:
        return (self._audio_conn is not None and not self._stop.is_set()
                and not self._audio_finished.is_set() and self._audio_broadcaster.ready)

    def authorized_audio_path(self, path: str) -> bool:
        # 连接已断（EOF/格式失败）后不再对新的 /audio 请求返回 200+头。
        return self._audio_ready() and path.split("?", 1)[0] == "/audio/" + self.token

    def serve_audio_client(self, handler) -> None:
        self._audio_broadcaster.serve_client(handler)

    def _start_audio_listener(self) -> None:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            listener.settimeout(0.5)
        except OSError:
            listener.close()
            raise
        self._audio_listener = listener
        self._audio_port = int(listener.getsockname()[1])
        self._audio_token = secrets.token_hex(16)

    def _recv_audio(
        self, conn: socket.socket, count: int, deadline: float | None = None,
    ) -> bytes:
        parts = bytearray()
        while len(parts) < count and not self._stop.is_set() and not self._audio_finished.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError("audio handshake timed out")
            try:
                chunk = conn.recv(count - len(parts))
            except socket.timeout:
                continue
            if not chunk:
                raise EOFError("audio closed")
            parts.extend(chunk)
        if len(parts) != count:
            raise EOFError("audio stopped")
        return bytes(parts)

    def _read_audio_line(self, conn: socket.socket, deadline: float) -> str:
        data = bytearray()
        while len(data) < 128:
            chunk = self._recv_audio(conn, 1, deadline)
            if chunk == b"\n":
                return data.decode("ascii", "replace")
            data.extend(chunk)
        raise MirrorError("iPhone 音频握手过长。")

    def _accept_audio(self) -> None:
        """接受 helper 的回环音频连接；失败只降级为无声，不影响视频。"""
        listener = self._audio_listener
        if listener is None:
            return
        conn: socket.socket | None = None
        try:
            deadline = time.monotonic() + self._audio_accept_timeout
            first_video_observed = False
            while not self._stop.is_set() and not self._audio_finished.is_set():
                now = time.monotonic()
                if self._first_frame.is_set() and not first_video_observed:
                    first_video_observed = True
                    deadline = min(deadline, now + AUDIO_PERMISSION_GRACE_SECONDS)
                if now >= deadline:
                    raise TimeoutError("audio connect timed out")
                try:
                    conn, _ = listener.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None or self._stop.is_set() or self._audio_finished.is_set():
                return
            conn.settimeout(0.25)
            handshake_deadline = time.monotonic() + self._audio_handshake_timeout
            token = self._read_audio_line(conn, handshake_deadline)
            if not hmac.compare_digest(token, self._audio_token):
                raise MirrorError("iPhone 音频握手校验失败。")
            header = self._recv_audio(conn, AUDIO_HEADER.size, handshake_deadline)
            magic, version, fmt, rate, channels = AUDIO_HEADER.unpack(header)
            if (magic, version, fmt, rate, channels) != (
                AUDIO_MAGIC, AUDIO_VERSION, AUDIO_FORMAT_S16LE,
                AUDIO_SAMPLE_RATE, AUDIO_CHANNELS,
            ):
                raise MirrorError("iPhone 返回了不支持的音频格式。")
            self._audio_conn = conn
            # 已接受唯一合法 helper，播放由受 token 保护的 HTTP endpoint 提供。
            self._audio_listener = None
            listener.close()
            self._log("capture audio codec=pcm_s16le")
            pending = bytearray()
            started = False
            first_pcm_deadline = time.monotonic() + IPHONE_FIRST_FRAME_TIMEOUT_SECONDS + self._audio_first_pcm_timeout
            first_video_observed = False
            while not self._stop.is_set() and not self._audio_finished.is_set():
                if not started:
                    now = time.monotonic()
                    # 已授权时 helper 在 AVCaptureSession.startRunning() 前握手；给
                    # 视频初始化留出时间，不提前断开原本可正常出声的音频通道。
                    if self._first_frame.is_set() and not first_video_observed:
                        first_video_observed = True
                        first_pcm_deadline = min(first_pcm_deadline, now + self._audio_first_pcm_timeout)
                    if now >= first_pcm_deadline:
                        raise TimeoutError("audio first PCM timed out")
                try:
                    chunk = conn.recv(8192)
                except socket.timeout:
                    continue
                if not chunk:
                    raise EOFError("audio closed")
                pending.extend(chunk)
                aligned = len(pending) - len(pending) % AUDIO_FRAME_BYTES
                if aligned:
                    data = bytes(pending[:aligned])
                    del pending[:aligned]
                    self._audio_broadcaster.publish(data)
                    if not started:
                        started = True
                        self._log("capture audio pcm=started")
        except (OSError, EOFError, ValueError, TimeoutError, MirrorError) as exc:
            if not self._stop.is_set() and not self._audio_finished.is_set():
                self._log("audio failed class=%s error=%s" % (
                    type(exc).__name__, self._sanitize(str(exc)) or "-",
                ))
        finally:
            self._audio_conn = None
            if conn is not None:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
            # 只接受一个 helper 连接；accept 超时或握手/读流失败后不能一直占着
            # 监听 socket 到 stop()（失败时声音本就不会恢复）。
            listener, self._audio_listener = self._audio_listener, None
            if listener is not None:
                try:
                    listener.close()
                except OSError:
                    pass
            stats = self._audio_broadcaster.stats()
            self._log("audio stopped packets=%s bytes=%s droppedBytes=%s" % (
                stats["packets"], stats["bytes"], stats["droppedBytes"],
            ))
            self._audio_finished.set()
            # 结束已连接的音频 HTTP 客户端，避免渲染层一直等 PCM。
            self._audio_broadcaster.close()

    def _close_audio(self) -> None:
        self._audio_finished.set()
        listener, self._audio_listener = self._audio_listener, None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        conn, self._audio_conn = self._audio_conn, None
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        self._audio_broadcaster.close()
        thread = self._audio_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    def _drain_native_stderr(self, process: subprocess.Popen) -> None:
        # Native messages can contain AVFoundation's device name/path. Only a
        # small allow-list of fixed diagnostics is forwarded; the rest is drained
        # and dropped so the helper can never block on a full stderr pipe.
        if process.stderr is None:
            return
        forwarded = 0
        try:
            while True:
                raw = process.stderr.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if line.startswith("[ios-capture] audio disabled reason="):
                    # 拒绝授权或采集初始化失败时，不必等后台 listener 空转到期限。
                    self._close_audio()
                if forwarded >= _NATIVE_STDERR_MAX_LINES:
                    continue
                if not line.startswith(_NATIVE_STDERR_SAFE_PREFIXES):
                    continue
                forwarded += 1
                self._log("native %s" % (self._sanitize(line) or "-"))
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
        self._close_audio()
        for thread in self._threads:
            if thread is not threading.current_thread():
                thread.join(timeout=0.5)
