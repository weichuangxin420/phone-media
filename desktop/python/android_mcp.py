"""桌面端手机投屏 MCP（macOS / Windows）：有界截图和独立手势租约，无选设备或任意 shell 入口。

MCP/HTTP 鉴权由 Electron 执行；这里另持有每次开启生成的权限代次。截图只保存
一份短期元数据（不缓存图片），一次截图最多操作一次。手动输入优先，关闭权限、
切设备、停止投屏和客户端取消都会作废截图并释放本租约触点。
"""
from __future__ import annotations

import io
import math
import os
import re
import secrets
import selectors
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from typing import Callable

from coredevice_control import CoreDeviceMcpError, IOSCoreDeviceController
from mirror_control import MirrorControlError

MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024
MAX_SCREENSHOT_PIXELS = 24_000_000
CAPTURE_TTL_SECONDS = 60.0
MAX_GESTURE_SECONDS = 2.0
IOS_GESTURE_WALL_SECONDS = 4.0
MANUAL_QUIET_SECONDS = 0.3
MAX_CANCELLED_OPERATIONS = 64
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,128}$")


class AndroidMcpError(RuntimeError):
    """只带固定错误码；设备信息、ADB 输出与宿主路径不得传给 MCP。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class IOSMcpTouchLease:
    """只借用就绪的控制连接，结束 MCP 不关闭用户的 USB 控制。"""

    def __init__(self, controller: IOSCoreDeviceController) -> None:
        self._controller = controller
        self._owner = secrets.token_hex(16)
        self._deadline = time.monotonic() + IOS_GESTURE_WALL_SECONDS
        self._may_be_pressed = False

    def send(self, event: dict) -> None:
        if time.monotonic() >= self._deadline:
            raise CoreDeviceMcpError("timeout")
        if event["action"] == "down":
            self._may_be_pressed = True
        self._controller.mcp_touch(self._owner, event, deadline=self._deadline)
        if event["action"] == "up":
            self._may_be_pressed = False

    def cancel_gesture(self) -> None:
        if self._may_be_pressed:
            try:
                self._controller.mcp_touch(self._owner, {"action": "cancel"})
            except MirrorControlError:
                # 释放失败时不覆盖原手势错误；worker 不会把残留触点分给其他 MCP 租约。
                pass
            finally:
                self._may_be_pressed = False

    def close(self) -> None:
        """控制器仍由投屏会话管理。"""


class IOSMcpSession:
    def __init__(self, controller: IOSCoreDeviceController, width: int, height: int, generation: int) -> None:
        self._controller = controller
        # 控制 USB 重连时必须重新截图，即使画面会话、宽高没有变。
        self._geometry = (width, height, generation, controller)

    def mcp_geometry(self) -> tuple:
        return self._geometry

    def capture_png(self) -> bytes:
        try:
            return self._controller.mcp_screenshot()
        except CoreDeviceMcpError as exc:
            raise AndroidMcpError(exc.code) from None
        except MirrorControlError:
            raise AndroidMcpError("ios_capture_unavailable") from None

    def create_input_controller(self) -> IOSMcpTouchLease:
        return IOSMcpTouchLease(self._controller)


def _read_pipe_bounded_windows(process: subprocess.Popen, cancel: threading.Event,
                                limit: int, deadline: float) -> bytes:
    """Windows 没有可用的 selectors 管道路径；用后台线程读取、主线程有界等待。

    读线程只保留最多 limit+1 字节，超限/取消/超时/异常时由主线程终止子进程、
    关闭 stdout 并 join，避免无界缓冲或遗留读线程。调用方负责最后的清理。
    """
    assert process.stdout is not None
    data = bytearray()
    failure: list[str] = []
    done = threading.Event()

    def reader() -> None:
        try:
            while True:
                chunk = process.stdout.read(65536)
                if not chunk:
                    break
                remaining = limit + 1 - len(data)
                if remaining > 0:
                    data.extend(chunk[:remaining])
                if len(data) > limit:
                    failure.append("too_large")
                    return
        except Exception:
            failure.append("disconnected")
        finally:
            done.set()

    thread = threading.Thread(target=reader, name="pmd-adb-read", daemon=True)
    thread.start()
    try:
        while not done.wait(0.025):
            if cancel.is_set():
                raise AndroidMcpError("cancelled")
            if time.monotonic() >= deadline:
                raise AndroidMcpError("timeout")
        if cancel.is_set():
            raise AndroidMcpError("cancelled")
        if failure:
            raise AndroidMcpError(failure[0])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AndroidMcpError("timeout")
        try:
            if process.wait(timeout=remaining) != 0:
                raise AndroidMcpError("disconnected")
        except subprocess.TimeoutExpired:
            raise AndroidMcpError("timeout") from None
        thread.join(timeout=0.1)
        return bytes(data)
    except BaseException:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        try:
            process.stdout.close()
        except OSError:
            pass
        thread.join(timeout=1.0)
        raise


def read_adb_bounded(command: list[str], cancel: threading.Event, limit: int,
                     timeout: float = 8.0) -> bytes:
    """POSIX 使用 selectors；Windows 使用有界后台线程读取 adb 管道。"""
    if cancel.is_set():
        raise AndroidMcpError("cancelled")
    process = None
    selector = None
    try:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        assert process.stdout is not None
        deadline = time.monotonic() + min(timeout, 3.0 if limit <= 512 * 1024 else 8.0)
        if sys.platform == "win32":
            return _read_pipe_bounded_windows(process, cancel, limit, deadline)
        selector = selectors.DefaultSelector()
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        data = bytearray()
        while True:
            if cancel.is_set():
                raise AndroidMcpError("cancelled")
            if time.monotonic() >= deadline:
                raise AndroidMcpError("timeout")
            if not selector.select(0.025):
                continue
            chunk = os.read(process.stdout.fileno(), min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise AndroidMcpError("too_large")
        if process.wait(timeout=max(0.01, deadline - time.monotonic())) != 0:
            raise AndroidMcpError("disconnected")
        return bytes(data)
    except AndroidMcpError:
        raise
    except subprocess.TimeoutExpired:
        raise AndroidMcpError("timeout") from None
    except Exception:
        raise AndroidMcpError("disconnected") from None
    finally:
        if selector is not None:
            selector.close()
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=0.5)
            if process.stdout is not None:
                process.stdout.close()


def display_rotation(data: bytes) -> int:
    """WindowManager 默认显示方向；无法确定/正在旋转时拒绝猜测坐标。"""
    text = data.decode("utf-8", "replace")
    # 小米的 dumpsys input 只有 MI INPUT MANAGER，不含标准 Viewport；使用
    # WindowManager displays 的默认显示块，不能误取外接显示器或应用配置方向。
    # 某些 WindowManager dump 会把上一显示器结尾和下一个 Display 标题拼在一行。
    blocks = re.split(r"\bDisplay:\s*mDisplayId=(\d+)\b", text)
    for index in range(1, len(blocks), 2):
        if blocks[index] != "0":
            continue
        block = blocks[index + 1]
        rotations = {int(value) for value in re.findall(r"(?m)^\s*mRotation=([0-3])\b", block)}
        rotations.update(int(value) // 90 for value in re.findall(r"\bmCurrentRotation=ROTATION_(0|90|180|270)\b", block))
        if len(rotations) != 1:
            raise AndroidMcpError("orientation_unavailable")
        return rotations.pop()
    # 新版 Android 在 DisplayViewport 中提供方向；只接受默认显示器。
    values = set()
    for viewport in re.findall(r"DisplayViewport\s*\{([^}]+)\}", text):
        if re.search(r"\bdisplayId\s*=\s*0\b", viewport):
            match = re.search(r"\borientation\s*=\s*([0-3])\b", viewport)
            if match:
                values.add(int(match.group(1)))
    if not values:
        values = {int(value) for value in re.findall(r"\bSurfaceOrientation:\s*([0-3])\b", text)}
    if len(values) != 1:
        raise AndroidMcpError("orientation_unavailable")
    return values.pop()


def strip_png_prefix(data: bytes) -> bytes:
    """去掉 screencap 在多显示器设备上写进 stdout 的警告前缀。"""
    marker = b"\x89PNG\r\n\x1a\n"
    if data.startswith(marker):
        return data
    index = data.find(marker)
    if 0 < index <= 4096:
        return data[index:]
    return data


def png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or len(data) > MAX_SCREENSHOT_BYTES or data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR":
        raise AndroidMcpError("invalid_image")
    width, height = struct.unpack(">II", data[16:24])
    if not (1 < width <= 16384 and 1 < height <= 16384) or width * height > MAX_SCREENSHOT_PIXELS:
        raise AndroidMcpError("too_large")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            if image.format != "PNG" or image.size != (width, height):
                raise ValueError("PNG")
            image.verify()
    except Exception:
        raise AndroidMcpError("invalid_image") from None
    return width, height


class AndroidMcpBridge:
    def __init__(self, session_for: Callable, current_key: Callable,
                 *, platform: str = sys.platform, reader: Callable = read_adb_bounded,
                 clock: Callable = time.monotonic, ios_session_for: Callable | None = None) -> None:
        self._session_for = session_for
        self._ios_session_for = ios_session_for
        self._current_key = current_key
        self._platform = platform
        self._reader = reader
        self._clock = clock
        self._lock = threading.RLock()
        self._operation = threading.Lock()
        self._grant: str | None = None
        self._epoch = 0
        self._capture: dict | None = None
        self._cancel: threading.Event | None = None
        self._operation_id: str | None = None
        self._cancelled_operations: dict[str, float] = {}
        self._controller = None
        self._last_manual_at = float("-inf")
        self._ios_allowed: tuple[str, str] | None = None
        self._ios_policy_revision = 0

    def set_ios_policy(self, session_id: str, key: str, allowed: bool, revision: int) -> None:
        with self._lock:
            if revision <= self._ios_policy_revision:
                return
            self._ios_policy_revision = revision
            scope = (session_id, key) if allowed else None
            if self._ios_allowed != scope:
                self._ios_allowed = scope
                self.interrupt()

    def configure(self, grant: object) -> None:
        if grant is not None and (not isinstance(grant, str) or not _TOKEN.fullmatch(grant)):
            raise AndroidMcpError("invalid_request")
        # macOS 与 Windows 都允许开启；Linux 仍未支持。
        if grant is not None and self._platform not in {"darwin", "win32"}:
            raise AndroidMcpError("unsupported")
        with self._lock:
            self._grant = grant
            self._cancelled_operations.clear()
            self.interrupt()

    def interrupt(self, *, manual: bool = False, operation_id: str | None = None) -> None:
        with self._lock:
            if operation_id is not None and operation_id != self._operation_id:
                return
            self._epoch += 1
            self._capture = None
            if manual:
                self._last_manual_at = self._clock()
            if self._cancel is not None:
                self._cancel.set()
            controller, self._controller = self._controller, None
        if controller is not None:
            try:
                try:
                    controller.cancel_gesture()
                finally:
                    controller.close()
            except Exception:
                pass

    def cancel(self, grant: object, operation_id: object) -> None:
        with self._lock:
            self._check_grant(grant)
            if not isinstance(operation_id, str) or not _TOKEN.fullmatch(operation_id):
                raise AndroidMcpError("invalid_request")
            # 取消走控制池，可能先于 MCP 池中排队的请求到达。提前记账，
            # 防止已经结束的 HTTP 请求在手机上执行迟到的动作。
            if operation_id not in self._cancelled_operations and len(self._cancelled_operations) >= MAX_CANCELLED_OPERATIONS:
                self._cancelled_operations.pop(next(iter(self._cancelled_operations)))
            self._cancelled_operations[operation_id] = self._clock() + CAPTURE_TTL_SECONDS
            self.interrupt(operation_id=operation_id)

    def _check_grant(self, grant: object) -> None:
        if self._grant is None or not isinstance(grant, str) or not secrets.compare_digest(grant, self._grant):
            raise AndroidMcpError("disabled")

    def _session(self, session_id: str, device_key: str):
        if self._current_key() != device_key:
            raise AndroidMcpError("device_changed")
        try:
            ios = self._ios_session_for(session_id, device_key) if self._ios_session_for is not None else None
            if ios is not None:
                with self._lock:
                    if self._ios_allowed != (session_id, device_key):
                        raise AndroidMcpError("ios_control_required")
                return ios
            session = self._session_for(session_id, device_key)
            # 只能复用 Android H.264 会话的现有控制连接，不能走 ADB 输入兜底。
            session.control_channel()
            return session
        except AndroidMcpError:
            raise
        except Exception:
            raise AndroidMcpError("mirror_unavailable") from None

    def _begin(self, grant: object, operation_id: object) -> tuple[int, threading.Event]:
        if not self._operation.acquire(blocking=False):
            raise AndroidMcpError("busy")
        try:
            with self._lock:
                self._check_grant(grant)
                if not isinstance(operation_id, str) or not _TOKEN.fullmatch(operation_id):
                    raise AndroidMcpError("invalid_request")
                if self._cancelled_operations.get(operation_id, 0.0) > self._clock():
                    raise AndroidMcpError("cancelled")
                self._cancel = threading.Event()
                self._operation_id = operation_id
                return self._epoch, self._cancel
        except BaseException:
            self._operation.release()
            raise

    def _check(self, grant: object, epoch: int, cancel: threading.Event,
               session_id: str, device_key: str, geometry: tuple):
        with self._lock:
            self._check_grant(grant)
            if cancel.is_set() or epoch != self._epoch:
                raise AndroidMcpError("cancelled")
        session = self._session(session_id, device_key)
        if session.mcp_geometry() != geometry:
            raise AndroidMcpError("stale_capture")
        return session

    def _finish(self) -> None:
        with self._lock:
            controller, self._controller = self._controller, None
            self._cancel = None
            self._operation_id = None
        try:
            if controller is not None:
                try:
                    controller.cancel_gesture()
                finally:
                    controller.close()
        finally:
            self._operation.release()

    def capture(self, grant: object, session_id: str, device_key: str, operation_id: str) -> tuple[bytes, dict]:
        epoch, cancel = self._begin(grant, operation_id)
        try:
            with self._lock:
                self._capture = None
            session = self._session(session_id, device_key)
            geometry = session.mcp_geometry()
            if not (geometry[0] and geometry[1]):
                raise AndroidMcpError("mirror_unavailable")
            if isinstance(session, IOSMcpSession):
                png = session.capture_png()
                rotation = 0  # helper 已核验正向竖屏，不用宽高猜测旋转。
            else:
                screenshot_command, display_command = session.mcp_capture_commands()
                rotation = display_rotation(self._reader(display_command, cancel, 512 * 1024)) * 90
                png = strip_png_prefix(self._reader(screenshot_command, cancel, MAX_SCREENSHOT_BYTES))
                if display_rotation(self._reader(display_command, cancel, 512 * 1024)) * 90 != rotation:
                    raise AndroidMcpError("stale_capture")
            width, height = png_dimensions(png)
            self._check(grant, epoch, cancel, session_id, device_key, geometry)
            # scrcpy 编码对齐最多裁去几个像素；明显不同的显示区域不能强行映射。
            if abs(width / height / (geometry[0] / geometry[1]) - 1) > 0.03:
                raise AndroidMcpError("stale_capture")
            metadata = {
                "captureId": secrets.token_urlsafe(18), "width": width, "height": height,
                "rotation": rotation,
                "capturedAt": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "expiresInMs": int(CAPTURE_TTL_SECONDS * 1000),
            }
            with self._lock:
                self._check_grant(grant)
                if epoch != self._epoch or cancel.is_set():
                    raise AndroidMcpError("cancelled")
                self._capture = {**metadata, "session": session_id, "device": device_key,
                                 "geometry": geometry, "expires": self._clock() + CAPTURE_TTL_SECONDS}
            return png, metadata
        finally:
            self._finish()

    def interact(self, grant: object, operation_id: str, event: dict) -> dict:
        epoch, cancel = self._begin(grant, operation_id)
        try:
            with self._lock:
                capture = self._capture
                if capture is None or event.get("captureId") != capture["captureId"] or self._clock() >= capture["expires"]:
                    raise AndroidMcpError("stale_capture")
                if self._clock() - self._last_manual_at < MANUAL_QUIET_SECONDS:
                    raise AndroidMcpError("manual_control")
                # 先完整验证参数，无效参数不消耗截图；一旦开始执行便不能重放。
                action, points, duration = self._gesture(event, capture)
                self._capture = None
            session_id, device_key, geometry = capture["session"], capture["device"], capture["geometry"]
            session = self._check(grant, epoch, cancel, session_id, device_key, geometry)
            iphone = isinstance(session, IOSMcpSession)
            if not iphone:
                _, display_command = session.mcp_capture_commands()
                if display_rotation(self._reader(display_command, cancel, 512 * 1024)) * 90 != capture["rotation"]:
                    raise AndroidMcpError("stale_capture")
            self._check(grant, epoch, cancel, session_id, device_key, geometry)
            with self._lock:
                if cancel.is_set() or self._epoch != epoch:
                    raise AndroidMcpError("cancelled")
                if not iphone and session.control_channel().has_active_touch:
                    raise AndroidMcpError("manual_control")
                controller = session.create_input_controller()
                self._controller = controller

            def send(action: str, x: float, y: float) -> None:
                # 将最后一次校验与单帧发送串行化。取消可以等待当前这帧发送完，
                # 但返回后不会再有旧 DOWN/MOVE 穿过；不能在这里等待手势间隔。
                with self._lock:
                    self._check(grant, epoch, cancel, session_id, device_key, geometry)
                    controller.send({"type": "touch", "action": action, "x": x, "y": y})

            # 每次最多 2 秒、120 个 MOVE；不经过触控板惯性或可能丢弃 MOVE 的队列。
            started = self._clock()
            send("down", *points[0])
            if iphone:
                started = self._clock()  # 不把真机确认方向的耗时算进触点停留时间。
            hold = 0.5 if action == "drag" else 0.0
            if hold and cancel.wait(hold):
                raise AndroidMcpError("cancelled")
            moving_duration = duration - hold
            # iPhone HID 的每帧需要串行应答并定期复核方向；不把旧位置堆到手机端。
            steps = max(1, math.ceil(moving_duration * (30 if iphone else 60)))
            for step in range(1, steps + 1):
                if cancel.wait(max(0, started + hold + moving_duration * step / steps - self._clock())):
                    raise AndroidMcpError("cancelled")
                factor = step / steps
                x = points[0][0] + (points[1][0] - points[0][0]) * factor
                y = points[0][1] + (points[1][1] - points[0][1]) * factor
                if action in {"swipe", "drag"}:
                    send("move", x, y)
            send("up", *points[1])
            return {"completed": True, "action": action, "captureId": capture["captureId"],
                    "verification": "手势已发送；请再次截图确认页面结果，不要自动重试点击。"}
        except AndroidMcpError:
            raise
        except CoreDeviceMcpError as exc:
            raise AndroidMcpError(exc.code) from None
        except Exception:
            raise AndroidMcpError("input_failed") from None
        finally:
            self._finish()

    @staticmethod
    def _gesture(event: dict, capture: dict) -> tuple[str, tuple[tuple[float, float], tuple[float, float]], float]:
        if not isinstance(event, dict) or set(event) - {"captureId", "action", "x", "y", "endX", "endY", "durationMs"}:
            raise AndroidMcpError("invalid_request")
        action = event.get("action")
        if action not in {"tap", "long_press", "swipe", "drag"}:
            raise AndroidMcpError("invalid_request")

        def point(x, y):
            if (type(x) is not int or type(y) is not int
                    or not (0 <= x < capture["width"] and 0 <= y < capture["height"])):
                raise AndroidMcpError("invalid_request")
            return x / (capture["width"] - 1), y / (capture["height"] - 1)

        start = point(event.get("x"), event.get("y"))
        if action in {"swipe", "drag"}:
            end = point(event.get("endX"), event.get("endY"))
        else:
            if "endX" in event or "endY" in event:
                raise AndroidMcpError("invalid_request")
            end = start
        default = {"tap": 50, "long_press": 600, "swipe": 300, "drag": 1000}[action]
        duration = event.get("durationMs", default)
        minimum = {"long_press": 500, "drag": 600}.get(action, 50)
        if type(duration) is not int or not minimum <= duration <= MAX_GESTURE_SECONDS * 1000:
            raise AndroidMcpError("invalid_request")
        if action == "tap" and duration > 250:
            raise AndroidMcpError("invalid_request")
        return action, (start, end), duration / 1000
