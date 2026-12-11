"""Windows pure-USB iPhone HEVC video + HID control session via CoreDevice."""
from __future__ import annotations

import secrets
import socket
import struct
import sys
import threading
import time

from coredevice_control import IOSCoreDeviceController
from h264_transport import H264StreamSession, MAX_PACKET_BYTES, STREAM_MAGIC_HEVC
from ios_quicktime_runtime import CaptureError, usb_identifier
from mirror import MirrorError, display_dimensions
from mirror_control import MirrorControlError

FIRST_FRAME_SECONDS = 28.0
PREPARE_FIRST_FRAME_SECONDS = 190.0


class UnsupportedCoreDeviceIOSError(MirrorError):
    """Raised when the attached iPhone runs iOS < 27.0 so Windows can fall back to QuickTime."""

    def __init__(self, message: str, *, ios_version: str | None = None) -> None:
        super().__init__(message)
        self.ios_version = ios_version


def _read_exact(sock: socket.socket, size: int, stop: threading.Event) -> bytes:
    chunks = bytearray()
    while len(chunks) < size and not stop.is_set():
        try:
            part = sock.recv(size - len(chunks))
        except socket.timeout:
            continue
        if not part:
            raise EOFError("stream closed")
        chunks.extend(part)
    if len(chunks) < size:
        raise EOFError("stream stopped")
    return bytes(chunks)


class WindowsCoreDeviceVideoSession(H264StreamSession):
    """Unified CoreDevice DisplayService HEVC stream + UniversalHID/Pasteboard lease."""

    _stream_magic = STREAM_MAGIC_HEVC
    _codec_label = "hevc"
    _AUDIO_REASON = "coredevice_windows_no_aac_eld_decoder"

    def __init__(self, *, prepare_image: bool = False, on_warning=None, **kwargs) -> None:
        super().__init__(**kwargs)
        self._prepare_image = bool(prepare_image)
        self._on_warning = on_warning
        self._stop_lock = threading.RLock()
        self._closing = threading.Event()
        self._stopped = False
        self._controller: IOSCoreDeviceController | None = None
        self._listener: socket.socket | None = None
        self._video_conn: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    def _geometry_changed(self) -> None:
        controller = self._controller
        if controller is not None:
            controller.set_geometry(self._width, self._height)

    def control_channel(self) -> IOSCoreDeviceController:
        controller = self._controller
        if controller is None:
            raise MirrorError("iPhone USB 控制尚未初始化。")
        return controller

    def start(self) -> dict:
        if sys.platform != "win32":
            raise MirrorError("当前平台不使用 Windows CoreDevice 视频会话。")
        try:
            serial = usb_identifier(self.identifier)
        except CaptureError as exc:
            raise MirrorError(str(exc)) from exc

        started_at = time.perf_counter()
        self._started_at = started_at
        self._started = True
        video_token = secrets.token_hex(16)
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        video_port = int(listener.getsockname()[1])
        self._listener = listener

        try:
            self._start_http_server()

            pump_thread = threading.Thread(
                target=self._pump_video_socket,
                args=(listener, video_token),
                name="pmd-win-ios-hevc",
                daemon=True,
            )
            pump_thread.start()
            self._threads.append(pump_thread)

            try:
                controller = IOSCoreDeviceController(
                    serial,
                    prepare_image=self._prepare_image,
                    allow_ddi_download=self._prepare_image,
                    video_port=video_port,
                    video_token=video_token,
                    log=self._log,
                )
            except MirrorControlError as exc:
                raise MirrorError(str(exc)) from exc
            self._controller = controller

            timeout = PREPARE_FIRST_FRAME_SECONDS if self._prepare_image else FIRST_FRAME_SECONDS
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and not self._stop.is_set():
                if self._first_frame.wait(timeout=0.15):
                    break
                state = controller.status()
                if state.get("phase") == "error" or controller.closed:
                    message = str(state.get("message") or "无法启动 iPhone USB 投屏。")
                    if controller.last_error_code == "unsupported_ios":
                        raise UnsupportedCoreDeviceIOSError(message, ios_version=controller.last_ios_version)
                    raise MirrorError(message)
                with self._lock:
                    if self._error:
                        raise MirrorError(self._error)

            if not self._first_frame.is_set():
                state = controller.status()
                if state.get("phase") == "error":
                    message = str(state.get("message") or "无法启动 iPhone USB 投屏。")
                    if controller.last_error_code == "unsupported_ios":
                        raise UnsupportedCoreDeviceIOSError(message, ios_version=controller.last_ios_version)
                    raise MirrorError(message)
                raise MirrorError("等待 iPhone 投屏首帧超时，请保持手机亮屏并解锁后重试。")

            if self._width and self._height:
                controller.set_geometry(self._width, self._height)
            elapsed_ms = (time.perf_counter() - started_at) * 1000.0
            display_w, display_h = display_dimensions(self._width, self._height, self.quality)
            scale = (display_w / self._width) if self._width else 1.0
            self._log(
                "started backend=coredevice-usb transport=h264 codec=hevc quality=%s "
                "decoded=%sx%s display=%dx%d displayScale=%.4f audio=unsupported reason=%s "
                "prepare=%d firstFrameMs=%.0f"
                % (
                    self.quality,
                    self._width or "?", self._height or "?",
                    display_w, display_h, scale, self._AUDIO_REASON,
                    int(self._prepare_image), elapsed_ms,
                )
            )
            result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
            result.update(transport="h264", fps=60, **self._audio_fields())
            return result
        except Exception:
            self.stop()
            raise

    def _pump_video_socket(self, listener: socket.socket, expected_token: str) -> None:
        accept_deadline = time.monotonic() + (PREPARE_FIRST_FRAME_SECONDS if self._prepare_image else 32.0)
        listener.settimeout(0.5)
        conn: socket.socket | None = None
        try:
            while not self._closing.is_set() and not self._stop.is_set() and time.monotonic() < accept_deadline:
                try:
                    conn, _addr = listener.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None:
                return
        except OSError:
            return
        finally:
            try:
                listener.close()
            except OSError:
                pass
            if self._listener is listener:
                self._listener = None

        self._video_conn = conn
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(1.0)
            hello = _read_exact(conn, 32, self._closing)
            if not secrets.compare_digest(hello, expected_token.encode("ascii")):
                self._fail("iPhone 视频流本地令牌校验失败。")
                return
            while not self._closing.is_set() and not self._stop.is_set():
                header = _read_exact(conn, 12, self._closing)
                flags, size = struct.unpack(">QI", header)
                if size == 0 or size > MAX_PACKET_BYTES:
                    self._fail("iPhone 视频帧大小超出安全上限。")
                    return
                payload = _read_exact(conn, size, self._closing)
                self._publish_packet(flags, payload)
        except EOFError:
            if not self._closing.is_set() and not self._stop.is_set():
                if self._controller is not None:
                    self._controller.wait_settled(0.3)
                state = self._controller.status() if self._controller is not None else {}
                msg = (
                    str(state.get("message"))
                    if state.get("phase") == "error" and state.get("message")
                    else "iPhone USB 视频通道已断开，请重新连接。"
                )
                self._fail(msg)
        except (OSError, MirrorError) as exc:
            if not self._closing.is_set() and not self._stop.is_set():
                self._fail(str(exc) if isinstance(exc, MirrorError) else "iPhone USB 视频流中断。")
        finally:
            try:
                conn.close()
            except OSError:
                pass
            if self._video_conn is conn:
                self._video_conn = None

    def _audio_fields(self) -> dict:
        """Windows 端没有可用的 AAC-ELD 解码链路；显式上报而不是静默失败。"""
        return {"audioSupported": False, "audioReason": self._AUDIO_REASON}

    def status(self) -> dict:
        result = super().status()
        result.update(self._audio_fields())
        display_w, display_h = display_dimensions(self._width, self._height, self.quality)
        result["displayWidth"] = display_w
        result["displayHeight"] = display_h
        result["displayScale"] = (display_w / self._width) if self._width else 1.0
        return result

    def _fail(self, message: str) -> None:
        with self._lock:
            if not self._error and not self._closing.is_set() and not self._stop.is_set():
                self._error = message
                self._log("video stream error")

    def stop(self, reason: str = "") -> None:
        self._closing.set()
        self._first_frame.set()
        with self._stop_lock:
            if self._stopped:
                return
            if reason:
                self._stop_reason = reason
            listener = self._listener
            self._listener = None
            if listener is not None:
                try:
                    listener.close()
                except OSError:
                    pass
            conn = self._video_conn
            self._video_conn = None
            if conn is not None:
                try:
                    conn.close()
                except OSError:
                    pass
            controller = self._controller
            self._controller = None
            if controller is not None:
                controller.close()
            super().stop()
            current = threading.current_thread()
            for thread in self._threads:
                if thread is not current:
                    thread.join(timeout=2.0)
