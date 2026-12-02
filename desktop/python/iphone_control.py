"""macOS iPhone 蓝牙 HID 控制：绑定真实 USB 手机，复用持续 L2CAP 会话。"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from mirror_control import MirrorControlError

SUPPORTED_IOS_KEYS = frozenset({"home", "volume_up", "volume_down"})
CONSUMER_MASKS = {"home": 0x0004, "volume_down": 0x0200, "volume_up": 0x0400}
MAX_NATIVE_LINE = 4096
REQUEST_TIMEOUT = 3.0


def hid_paths() -> tuple[str, str]:
    if sys.platform != "darwin":
        raise MirrorControlError("当前平台尚未实现 iPhone 蓝牙控制。")
    desktop = Path(__file__).resolve().parent.parent
    candidates = [os.environ.get("PMD_IOS_HID"),
                  str(desktop / "native/pmd-ios-hid"),
                  str(desktop / "build/native/pmd-ios-hid")]
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
            service = Path(candidate).parent / "pmd_hid_service.plist"
            if service.is_file():
                return str(candidate), str(service)
    raise MirrorControlError("没有找到 iPhone 蓝牙控制组件，请重新打包安装应用。")


def read_bluetooth_address(identifier: str) -> str:
    # 只查启动控制时固定的 USB 目标，不从蓝牙设备列表中猜手机。
    from afc_backend import _find_idevice_tool
    tool = _find_idevice_tool("ideviceinfo")
    if not tool:
        raise MirrorControlError("找不到 iPhone 设备信息工具，无法确认控制目标。")
    try:
        result = subprocess.run([tool, "-u", identifier, "-k", "BluetoothAddress"],
                                capture_output=True, text=True, timeout=8, check=False,
                                stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        raise MirrorControlError("读取所选 iPhone 蓝牙地址失败，请确认 USB 连接后重试。") from exc
    value = result.stdout.strip()
    if (result.returncode or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", value)
            or value.replace(":", "") == "0" * 12):
        raise MirrorControlError("无法确认所选 iPhone 的蓝牙地址，已拒绝启动控制。")
    return value


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value):
        raise MirrorControlError("iPhone 输入坐标不正确。")
    return float(value)


def touch_report(x: object, y: object, pressed: bool, *, landscape: bool = False) -> list[int]:
    """Wormhole report 3：HIDP input + 单触点标志 + 两个 12 位绝对坐标。"""
    x, y = _number(x), _number(y)
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise MirrorControlError("iPhone 输入坐标超出画面。")
    if landscape:
        x, y = 1 - y, x
    px, py = int(x * 4095), int(y * 4095)
    return [0xA1, 3, 0x13 if pressed else 0x12, px & 255,
            ((px >> 8) & 15) | ((py & 15) << 4), (py >> 4) & 255]


class IOSInputController:
    def __init__(self, identifier: str, device_name: str, *, helper: str | None = None,
                 service: str | None = None, address: str | None = None) -> None:
        if not identifier or not device_name:
            raise MirrorControlError("无法确认所选 iPhone，已拒绝启动控制。")
        helper, service = (helper, service) if helper and service else hid_paths()
        address = address or read_bluetooth_address(identifier)
        self._lock = threading.RLock()
        self._write_lock = threading.RLock()
        self._state = {"supported": True, "ready": False, "phase": "starting",
                       "transport": "bluetooth_hid", "message": "正在启动蓝牙控制…",
                       "hostName": "", "supportedKeys": sorted(SUPPORTED_IOS_KEYS)}
        self._closed = False
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._next_id = 0
        self._state_seen = threading.Event()
        self._landscape = False
        self._point = (0.5, 0.5)
        self._pressed = False
        self._trackpad_pressed = False
        environment = dict(os.environ, PMD_HID_DEVICE_ADDRESS=address)
        try:
            self._process = subprocess.Popen([helper, service], stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                             env=environment, bufsize=0)
        except OSError as exc:
            raise MirrorControlError("无法启动 iPhone 蓝牙控制组件。") from exc
        self._reader = threading.Thread(target=self._read, daemon=True, name="pmd-ios-hid")
        self._reader.start()
        # 发布服务后即返回配对状态，不能等待用户在手机上完成配对而占住 RPC。
        self._state_seen.wait(2)
        state = self.status()
        if state["phase"] == "error":
            self.close()
            raise MirrorControlError(state["message"])

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or self._process.poll() is not None

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def set_geometry(self, width: object, height: object) -> None:
        if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width and height:
            with self._lock:
                self._landscape = width > height

    def _read(self) -> None:
        stream = self._process.stdout
        assert stream is not None
        pending = bytearray()
        try:
            while True:
                chunk = stream.read(512)
                if not chunk:
                    break
                for byte in chunk:
                    if byte != 10:
                        pending.append(byte)
                        if len(pending) > MAX_NATIVE_LINE:
                            raise ValueError("oversized native frame")
                        continue
                    try:
                        message = json.loads(pending)
                    except (ValueError, UnicodeError):
                        message = None
                    pending.clear()
                    if isinstance(message, dict):
                        self._consume(message)
        except (OSError, ValueError):
            pass
        finally:
            stream.close()
            with self._lock:
                if not self._closed and self._state.get("phase") != "error":
                    self._state.update(ready=False, phase="error", message="蓝牙控制组件已退出，请重新连接控制。")
                for event, response in self._pending.values():
                    response.update(ok=False, message="蓝牙控制连接已结束。")
                    event.set()
            self._state_seen.set()

    def _consume(self, message: dict) -> None:
        with self._lock:
            if message.get("event") == "state":
                phase = message.get("phase")
                if phase not in {"starting", "pairing", "connecting", "connected", "error"}:
                    return
                # 原生消息只由随包 helper 生成；仍限制大小，不转发设备地址。
                self._state.update(phase=phase, ready=message.get("ready") is True,
                                   message=str(message.get("message") or "")[:240],
                                   hostName=str(message.get("hostName") or "")[:120])
                self._state_seen.set()
            else:
                item = self._pending.get(message.get("id"))
                if item is not None:
                    event, response = item
                    response.update(message)
                    event.set()

    def _request(self, values: list[int]) -> None:
        with self._write_lock:
            with self._lock:
                if self._closed or not self._state["ready"]:
                    raise MirrorControlError("蓝牙控制尚未连接，请先完成 iPhone 配对。")
                self._next_id += 1
                identifier = self._next_id
                event, response = threading.Event(), {}
                self._pending[identifier] = (event, response)
            try:
                data = (json.dumps({"id": identifier, "op": "report", "data": values}) + "\n").encode()
                assert self._process.stdin is not None
                self._process.stdin.write(data)
                if not event.wait(REQUEST_TIMEOUT):
                    raise MirrorControlError("蓝牙输入发送超时，请重新连接控制。")
                if response.get("ok") is not True:
                    raise MirrorControlError(str(response.get("message") or "蓝牙输入发送失败。")[:240])
            except (OSError, ValueError) as exc:
                raise MirrorControlError("蓝牙输入连接已断开。") from exc
            finally:
                with self._lock:
                    self._pending.pop(identifier, None)

    def _touch(self, x: float, y: float, pressed: bool) -> None:
        with self._lock:
            landscape = self._landscape
        self._request(touch_report(x, y, pressed, landscape=landscape))
        self._point, self._pressed = (x, y), pressed
        if not pressed:
            self._trackpad_pressed = False

    def _trackpad_touch(self, event: dict) -> None:
        action = event.get("action")
        if action in {"up", "cancel"}:
            if self._trackpad_pressed:
                self._touch(*self._point, False)
            return
        origin = event.get("scrollFrom")
        if action != "move" or not isinstance(origin, dict):
            raise MirrorControlError("iPhone 触控板手势不正确。")
        deadline = _number(event.get("_deadlineMonotonic"))
        requested_from = (_number(origin.get("x")), _number(origin.get("y")))
        requested_to = (_number(event.get("x")), _number(event.get("y")))
        if self._pressed and not self._trackpad_pressed:
            return
        start = self._point if self._trackpad_pressed else requested_from
        delta = tuple(end - begin for begin, end in zip(requested_from, requested_to))
        scale = max(1, max(map(abs, delta)) / .12)
        end = tuple(max(.08, min(.92, value + shift / scale)) for value, shift in zip(start, delta))
        interval = 1 / 60
        if time.monotonic() + (0 if self._trackpad_pressed else interval) >= deadline:
            return
        if touch_report(*start, True, landscape=self._landscape) == touch_report(*end, True, landscape=self._landscape):
            return
        if not self._trackpad_pressed:
            self._touch(*start, True)
            self._trackpad_pressed = True
            time.sleep(interval)
        self._touch(*end, True)

    def _swipe(self, start: tuple, end: tuple, duration: int) -> None:
        self._touch(*start, True)
        try:
            steps = max(2, min(120, duration // 16))
            began = time.monotonic()
            for step in range(1, steps + 1):
                delay = began + duration / 1000 * step / steps - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                x = start[0] + (end[0] - start[0]) * step / steps
                y = start[1] + (end[1] - start[1]) * step / steps
                self._touch(x, y, True)
        finally:
            self._touch(*self._point, False)

    def send(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "touch":
            action = event.get("action")
            if action not in {"down", "move", "up", "cancel"}:
                raise MirrorControlError("iPhone 触摸事件不正确。")
            if event.get("scrollGesture") is True:
                self._trackpad_touch(event)
                return
            x, y = _number(event.get("x")), _number(event.get("y"))
            if action == "cancel":
                x, y = self._point
            if action == "move" and (not self._pressed or self._trackpad_pressed):
                return
            if action == "down" and self._trackpad_pressed:
                self._touch(*self._point, False)
            self._touch(x, y, action in {"down", "move"})
        elif kind in {"tap", "long_press"}:
            x, y = _number(event.get("x")), _number(event.get("y"))
            duration = 20 if kind == "tap" else min(2000, max(500, _number(event.get("durationMs", 600))))
            self._touch(x, y, True)
            try:
                time.sleep(duration / 1000)
            finally:
                self._touch(x, y, False)
        elif kind == "swipe":
            duration = int(min(2000, max(40, _number(event.get("durationMs", 180)))))
            start = (_number(event.get("fromX")), _number(event.get("fromY")))
            end = (_number(event.get("toX")), _number(event.get("toY")))
            touch_report(*start, True); touch_report(*end, True)
            self._swipe(start, end, duration)
        elif kind == "scroll":
            dx = max(-0.4, min(0.4, _number(event.get("deltaX", 0)) / 500))
            dy = max(-0.4, min(0.4, _number(event.get("deltaY", 0)) / 500))
            if dx or dy:
                self._swipe((0.5 + dx/2, 0.5 + dy/2), (0.5 - dx/2, 0.5 - dy/2), 160)
        elif kind == "key" and event.get("key") in CONSUMER_MASKS:
            mask = CONSUMER_MASKS[event["key"]]
            self._request([0xA1, 4, mask & 255, mask >> 8])
            try:
                time.sleep(0.02)
            finally:
                self._request([0xA1, 4, 0, 0])
        else:
            raise MirrorControlError("iPhone 暂不支持这个输入操作。")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            ready = self._state["ready"]
        if ready:
            try:
                self._touch(*self._point, False)
            except MirrorControlError:
                pass
        with self._lock:
            self._closed = True
            self._state.update(ready=False, phase="stopped", message="蓝牙控制已停止。")
        if self._process.stdin is not None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.terminate()
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2)
