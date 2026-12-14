"""Windows QuickTime USB native-H.264 prototype, isolated from the sidecar."""
from __future__ import annotations

import os
import secrets
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

from h264_transport import H264StreamSession, MAX_PACKET_BYTES
from ios_quicktime_runtime import CaptureError, ERRORS, usb_identifier, verify_runtime
from ios_video import read_exact
from mirror import MirrorError, _CREATION_FLAGS, display_dimensions

FIRST_FRAME_SECONDS = 25
GRACEFUL_STOP_SECONDS = 4.0


class WindowsIOSVideoSession(H264StreamSession):
    _AUDIO_REASON = "quicktime_usb_video_only"

    def __init__(self, *, on_warning=None, **kwargs):
        super().__init__(**kwargs)
        self._closing = threading.Event()
        self._restore_failed = False
        self._warning_id = secrets.token_hex(16)
        self._on_warning = on_warning

    def _report_restore_failure(self, *, forced=False):
        # Independent of MirrorManager._session: stop/cancel may already have
        # removed this session when the worker finally reports its result.
        with self._lock:
            if self._restore_failed:
                return
            self._restore_failed = True
        self._log("usb restore warning code=40 reconnectRequired=1" + (" forcedStop=1" if forced else ""))
        if self._on_warning is not None:
            try:
                self._on_warning("usb_restore_failed", self._warning_id)
            except Exception:
                self._log("usb restore notification failed code=40")

    def start(self) -> dict:
        if sys.platform != "win32":
            raise MirrorError(ERRORS[10])
        try:
            serial = usb_identifier(self.identifier)
            verify_runtime()
        except CaptureError as exc:
            raise MirrorError(str(exc)) from exc
        self._started_at = time.perf_counter()
        self._started = True
        try:
            self._start_http_server()
            command = [sys.executable, "-I", "-B", str(Path(__file__).with_name("ios_quicktime_worker.py")),
                       "--quality", self.quality]
            # Identity is not exposed in argv, diagnostic errors, or child logs.
            environment = dict(os.environ, PMD_QT_DEVICE_ID=serial)
            with self._capture_lock:
                process = subprocess.Popen(
                    command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    bufsize=0, env=environment, creationflags=_CREATION_FLAGS,
                )
                self._procs.append(process)
            for target, name in ((self._drain_worker_stderr, "stderr"), (self._read_video, "video")):
                thread = threading.Thread(target=target, args=(process,), name="pmd-win-ios-" + name, daemon=True)
                self._threads.append(thread)
                thread.start()
            self._first_frame.wait(FIRST_FRAME_SECONDS)
            if self._closing.is_set() or self._stop.is_set() or self._error or not self._frames:
                raise MirrorError(self._error or ERRORS[23])
        except Exception as exc:
            self.stop()
            if isinstance(exc, MirrorError):
                raise
            raise MirrorError("无法启动 Windows iPhone 采集进程，请重新安装应用。") from exc
        result = self._session_payload(f"http://127.0.0.1:{self._port}/stream/{self.token}")
        # None means the source chooses its cadence, not a fabricated 60fps claim.
        result.update(transport="h264", fps=None, **self._audio_fields())
        display_w, display_h = display_dimensions(self._width, self._height, self.quality)
        scale = (display_w / self._width) if self._width else 1.0
        self._log(
            "started kind=iphone backend=quicktime-usb transport=h264 quality=%s "
            "decoded=%sx%s display=%dx%d displayScale=%.4f audio=unsupported reason=%s firstFrameMs=%.1f"
            % (
                self.quality, self._width or "?", self._height or "?",
                display_w, display_h, scale, self._AUDIO_REASON,
                (time.perf_counter() - self._started_at) * 1000,
            )
        )
        return result

    def _drain_worker_stderr(self, process):
        if process.stderr is None:
            return
        # Fixed-size chunks, bounded carry, exact whitelist. Never retain raw
        # exception output from Python/USB libraries or Windows DLLs.
        carry = b""
        try:
            while chunk := process.stderr.read(1024):
                carry = (carry + chunk)[-4096:]
                lines = carry.split(b"\n")
                carry = lines.pop()
                for line in lines:
                    if line.strip() == b"restore_failed":
                        self._report_restore_failure()
                    elif line.strip() == b"restore_ok":
                        self._log("usb restore ok backend=quicktime-usb")
        except (OSError, ValueError):
            pass

    def _read_video(self, process):
        try:
            if process.stdout is None:
                raise EOFError()
            codec, width, height = struct.unpack(">III", read_exact(process.stdout, 12))
            if codec != 0x68323634 or not (0 < width <= 16384 and 0 < height <= 16384):
                raise MirrorError(ERRORS[20])
            with self._lock:
                self._width, self._height = width, height
            # Keep draining during graceful close so the child's stdout cannot
            # fill up and prevent its finally block from restoring USB state.
            while True:
                flags, size = struct.unpack(">QI", read_exact(process.stdout, 12))
                if not 0 < size <= MAX_PACKET_BYTES:
                    raise MirrorError(ERRORS[20])
                data = read_exact(process.stdout, size)
                if not self._closing.is_set() and not self._stop.is_set():
                    self._publish_packet(flags, data)
        except (OSError, ValueError, EOFError, MirrorError) as exc:
            if not self._closing.is_set() and not self._stop.is_set():
                try:
                    code = process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    code = process.poll()
                self._error = str(exc) if isinstance(exc, MirrorError) else ERRORS.get(code, ERRORS[21])
                self._first_frame.set()
                self._stop_reason = "error"
                self._log("failed phase=capture backend=quicktime-usb class=%s" % type(exc).__name__)
                if process.poll() is None and process.stdout is not None:
                    # A malformed header must not stop draining stdout while
                    # the worker is trying to leave QuickTime mode.
                    def drain():
                        try:
                            while process.stdout.read(65536):
                                pass
                        except (OSError, ValueError):
                            pass
                    drainer = threading.Thread(target=drain, name="pmd-win-ios-drain", daemon=True)
                    self._threads.append(drainer)
                    drainer.start()
                # Error readers also release HTTP consumers and request a
                # graceful worker shutdown; do not leave an idle server behind.
                self.stop()

    def stop(self, reason: str = ""):
        self._closing.set()
        self._first_frame.set()
        with self._stop_lock:
            if self._stopped:
                return
            if reason:
                self._stop_reason = reason
            with self._capture_lock:
                processes = list(self._procs)
            deadline = time.monotonic() + GRACEFUL_STOP_SECONDS
            for process in processes:
                if process.stdin is not None:
                    try:
                        process.stdin.close()  # EOF is the worker's stop request.
                    except OSError:
                        pass
            for process in processes:
                try:
                    code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
                    if code == 40:
                        self._report_restore_failure()
                except subprocess.TimeoutExpired:
                    self._report_restore_failure(forced=True)
            super().stop()
            for thread in list(self._threads):
                if thread is not threading.current_thread():
                    thread.join(timeout=0.5)
            for process in processes:
                for stream in (process.stdout, process.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except (OSError, ValueError):
                            pass

    def _audio_fields(self) -> dict:
        """QuickTime USB 通道只有视频帧；音频能力显式标记为不可用。"""
        return {"audioSupported": False, "audioReason": self._AUDIO_REASON}

    def status(self):
        result = super().status()
        result["fps"] = None
        # 不能因为安装包带了 CoreDevice 运行时，就给 QuickTime 会话启动另一个控制进程。
        result["control"] = {
            "supported": False, "ready": False, "phase": "unsupported", "transport": None,
            "message": "QuickTime 仅支持查看画面。USB 控制需要 iOS 27 或更高版本及 CoreDevice 通道。",
            "hostName": "", "supportedKeys": [],
        }
        result.update(self._audio_fields())
        display_w, display_h = display_dimensions(self._width, self._height, self.quality)
        result["displayWidth"] = display_w
        result["displayHeight"] = display_h
        result["displayScale"] = (display_w / self._width) if self._width else 1.0
        if self._restore_failed:
            result["error"] = ERRORS[40]
        return result
