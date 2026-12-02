"""固定 scrcpy 3.3.4 的常驻控制通道；只传本机 USB 数据，不安装输入法。

协议依据 Genymobile/scrcpy v3.3.4 app/src/control_msg.c（Apache-2.0）。
视频会话拥有 socket；输入租约只拥有自己的触点，不能关闭其他租约或视频。
剪贴板不自动监听，只在显式操作或用户开启互通后按需读取。
"""
from __future__ import annotations

import math
import socket
import struct
import threading
import time
from typing import Callable

from mirror_control import MirrorControlError

MAX_TEXT_BYTES = 64 * 1024
MAX_DEVICE_MESSAGE = 1 << 18
FINGER_ID = (1 << 64) - 2
KEYS = {"home": 3, "back": 4, "recent": 187, "power": 26,
        "volume_up": 24, "volume_down": 25, "enter": 66, "delete": 67,
        "wakeup": 224, "copy": 278, "select_all": 29}
# 渲染层用 ±1.0 表示一屏左右的内容量；0.45 与旧 ADB 手势上限保持一致。
SCROLL_CONTENT_RATIO = 0.45
SCROLL_ANCHOR = 0.5
SCROLL_MARGIN = 0.42
# 一步最多移动 4.5% 屏：真机上单次大跨度位移会被系统判成无效手势，必须拆成连续小步。
SCROLL_STEP_MAX = 0.045
# 步进间隔约 125 Hz，接近 60 fps 画面上看到的连续拖动。
SCROLL_STEP_SECONDS = 0.008
# 原生精确输入的节奏和时效；旧滚轮仍走原来的 8ms 兼容路径。
SCROLL_LIVE_STEP_SECONDS = 0.004
SCROLL_LIVE_MAX_AGE_MS = 32
# 系统 wheel 已带惯性尾巴，手势空闲后取消而不是再触发 Android fling。
SCROLL_IDLE_SECONDS = 0.045
# 超过约 4 帧的旧位移宁可丢弃，不在用户停手后继续播放。
SCROLL_MAX_PENDING_AGE_SECONDS = 0.06
# 按下与第一次移动之间必须隔开真实时间，否则系统会把整段拖动压成一次跳跃。
SCROLL_GRAB_SETTLE_SECONDS = 0.01
# 排队上限：限制松手后列表继续滑动的尾巴，也避免一次滚轮留下很长的延迟。
SCROLL_PENDING_MAX = 0.35
# 浮点累加会留下极小残差，低于该值按零处理，避免补出一段没有位移的空拖动。
SCROLL_EPSILON = 1e-6
# 微小横向漂移不能用普通 UP 变成一次点击；超过此位移才让轮播完成吸附。
SCROLL_HORIZONTAL_COMMIT_MIN = 0.025


def text_bytes(text: object) -> bytes:
    if not isinstance(text, str) or "\x00" in text:
        raise MirrorControlError("文字格式不正确。")
    try:
        data = text.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise MirrorControlError("文字包含无效字符。") from exc
    if len(data) > MAX_TEXT_BYTES:
        raise MirrorControlError("文字不能超过 64 KB。")
    return data


def _unit(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
        raise MirrorControlError("触控坐标不正确。")
    return float(value)


def _number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise MirrorControlError("滚动参数不正确。")
    return float(value)


def _clamp_point(value: float) -> float:
    return max(SCROLL_ANCHOR - SCROLL_MARGIN, min(SCROLL_ANCHOR + SCROLL_MARGIN, value))


def _has_shift(pending: list[float]) -> bool:
    return abs(pending[0]) > SCROLL_EPSILON or abs(pending[1]) > SCROLL_EPSILON


def _clamp_shift(value: float) -> float:
    return max(-SCROLL_PENDING_MAX, min(SCROLL_PENDING_MAX, value))


class AndroidControlChannel:
    def __init__(self, stream: socket.socket, geometry: Callable[[], tuple[int, int]]) -> None:
        self._stream = stream
        self._geometry = geometry
        self._write_lock = threading.RLock()
        self._clipboard_lock = threading.RLock()
        self._condition = threading.Condition()
        self._closed = threading.Event()
        self._clipboard_version = 0
        self._clipboard_text: str | None = None
        self._clipboard_sequence = 0
        self._acked_sequence = 0
        self._pressed_owner: object | None = None
        self._point = (0.5, 0.5)
        self._reader = threading.Thread(target=self._read_messages, name="pmd-android-control", daemon=True)
        self._reader.start()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    def status(self) -> dict:
        ready = not self.closed
        return {"supported": True, "ready": ready, "phase": "connected" if ready else "error",
                "transport": "scrcpy", "message": "Android USB 持续控制已连接。" if ready else "Android 控制通道已断开，请重新连接投屏。",
                "hostName": "", "supportedKeys": [*KEYS, "notification", "quick_settings"]}

    def _write(self, packet: bytes) -> None:
        with self._write_lock:
            if self.closed:
                raise MirrorControlError("Android 控制通道已断开，请重新连接投屏。")
            try:
                self._stream.sendall(packet)
            except OSError as exc:
                self._closed.set()
                with self._condition:
                    self._condition.notify_all()
                raise MirrorControlError("Android 控制发送失败，请重新连接投屏。") from exc

    def geometry(self) -> tuple[int, int]:
        return self._geometry()

    @property
    def has_active_touch(self) -> bool:
        """AI 不能在用户已经按住时取得触点租约。"""
        with self._write_lock:
            return self._pressed_owner is not None

    def _position(self, x: float, y: float) -> bytes:
        width, height = self._geometry()
        if not (0 < width <= 65535 and 0 < height <= 65535):
            raise MirrorControlError("尚未取得手机画面尺寸。")
        return struct.pack(">IIHH", int(x * (width - 1) + 0.5), int(y * (height - 1) + 0.5), width, height)

    def _touch_packet(self, action: int, x: float, y: float) -> bytes:
        return struct.pack(">BBQ", 2, action, FINGER_ID) + self._position(x, y) + struct.pack(">HII", 0 if action in (1, 3) else 65535, 0, 0)

    def touch(self, action: str, x: object, y: object, owner: object) -> None:
        x, y = _unit(x), _unit(y)
        if action not in {"down", "move", "up", "cancel"}:
            raise MirrorControlError("触控动作不正确。")
        with self._write_lock:
            if action == "down":
                self.cancel_touch()
                self._write(self._touch_packet(0, x, y))
                self._pressed_owner = owner
            elif self._pressed_owner is owner:
                self._write(self._touch_packet({"move": 2, "up": 1, "cancel": 1}[action], x, y))
                if action in {"up", "cancel"}:
                    self._pressed_owner = None
            else:
                return  # 没有本租约的 DOWN，不把乱序 MOVE/UP 变成点击。
            self._point = (x, y)

    def cancel_touch(self, owner: object | None = None) -> None:
        with self._write_lock:
            if self._pressed_owner is not None and (owner is None or self._pressed_owner is owner):
                try:
                    # scrcpy 的 PointersState 在 ACTION_UP 移除指针；不能只发
                    # ACTION_CANCEL，否则下一次 DOWN 仍可能带着旧 pointer state。
                    self._write(self._touch_packet(1, *self._point))
                finally:
                    self._pressed_owner = None

    def finish_scroll(self, owner: object, *, cancel: bool = True) -> None:
        """纵向取消防二次 fling；横向正常抬手以完成轮播/分页吸附。"""
        with self._write_lock:
            if self._pressed_owner is not owner:
                return
            try:
                # scrcpy 3.3.4 仅在 ACTION_UP 删除 pointer。两帧原子发送，
                # Android 已收到 CANCEL，不应把清理 UP 当成新的手势。
                prefix = self._touch_packet(3, *self._point) if cancel else b""
                self._write(prefix + self._touch_packet(1, *self._point))
            finally:
                self._pressed_owner = None

    def key(self, key: str) -> None:
        if key in {"notification", "quick_settings"}:
            self._write(bytes([5 if key == "notification" else 6]))
            return
        code = KEYS.get(key)
        if code is None:
            raise MirrorControlError("不支持的手机按键。")
        meta = 0x1000 if key == "select_all" else 0  # CTRL+A
        self._write(struct.pack(">BBIII", 0, 0, code, 0, meta) + struct.pack(">BBIII", 0, 1, code, 0, meta))

    def scroll(self, dx: object, dy: object) -> None:
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (dx, dy)):
            raise MirrorControlError("滚动参数不正确。")
        # renderer 以一屏的比例传递滚轮量；协议以 1/16 缩放的有符号定点数传递。
        h, v = (max(-32768, min(32767, round(-float(n) * 3 / 16 * 32768))) for n in (dx, dy))
        self._write(bytes([3]) + self._position(*self._point) + struct.pack(">hhI", h, v, 0))

    def _recv(self, size: int) -> bytes:
        result = bytearray()
        while len(result) < size and not self.closed:
            try:
                part = self._stream.recv(size - len(result))
            except socket.timeout:
                continue
            if not part:
                raise EOFError
            result.extend(part)
        if len(result) != size:
            raise EOFError
        return bytes(result)

    def _read_messages(self) -> None:
        try:
            while not self.closed:
                kind = self._recv(1)[0]
                if kind == 0:
                    size = struct.unpack(">I", self._recv(4))[0]
                    if size > MAX_DEVICE_MESSAGE:
                        raise ValueError("oversized clipboard")
                    data = self._recv(size)
                    # 手机已有超大剪贴板也不让它进入 JSONL / Electron。
                    value = data.decode("utf-8", "strict") if size <= MAX_TEXT_BYTES else None
                    with self._condition:
                        self._clipboard_text = value
                        self._clipboard_version += 1
                        self._condition.notify_all()
                elif kind == 1:
                    sequence = struct.unpack(">Q", self._recv(8))[0]
                    with self._condition:
                        self._acked_sequence = max(self._acked_sequence, sequence)
                        self._condition.notify_all()
                else:
                    raise ValueError("unexpected device message")
        except (OSError, EOFError, ValueError):
            pass  # 不记录剪贴板内容或设备错误原文。
        finally:
            self._closed.set()
            with self._condition:
                self._condition.notify_all()

    def _wait_for(self, predicate: Callable[[], bool], timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        with self._condition:
            while not self.closed and not predicate():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            if self.closed:
                raise MirrorControlError("Android 控制通道已断开，请重新连接投屏。")
            return predicate()

    def get_clipboard(self, *, copy: bool = False, timeout: float = 0.8) -> str | None:
        with self._clipboard_lock:
            with self._condition:
                version = self._clipboard_version
            self._write(bytes([8, 1 if copy else 0]))
            if not self._wait_for(lambda: self._clipboard_version > version, timeout):
                return None  # Android 空剪贴板可能不返回消息，绝不回用旧内容。
            with self._condition:
                return self._clipboard_text

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        data = text_bytes(text)
        with self._clipboard_lock:
            with self._condition:
                self._clipboard_sequence += 1
                sequence = self._clipboard_sequence
            self._write(struct.pack(">BQBI", 9, sequence, int(paste), len(data)) + data)
            if not self._wait_for(lambda: self._acked_sequence >= sequence, 1.0):
                raise MirrorControlError("手机未确认文字操作，请重试。")
            # 官方 ACK 表示命令处理完成，不能单凭 ACK 断言系统写剪贴板成功。
            if self.get_clipboard() != text:
                raise MirrorControlError("手机未能写入剪贴板，请检查设备权限后重试。")

    def close(self) -> None:
        try:
            if not self.closed:
                self.cancel_touch()
        except MirrorControlError:
            pass
        self._closed.set()
        try:
            self._stream.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self._stream.close()
        with self._condition:
            self._clipboard_text = None
            self._condition.notify_all()
        if threading.current_thread() is not self._reader:
            self._reader.join(timeout=1.0)


class AndroidSocketController:
    """输入租约；销毁租约只释放本租约触点，socket 生命周期由视频会话管理。"""

    def __init__(self, channel: AndroidControlChannel) -> None:
        self.channel = channel
        self._owner = object()
        self._closed = False
        self._scroll_owner = object()
        self._scroll_lock = threading.Lock()
        self._scroll_wake = threading.Event()
        self._scroll_thread: threading.Thread | None = None
        self._scroll_pending = [0.0, 0.0]
        self._scroll_active = False
        self._scroll_horizontal = False
        self._scroll_point = (SCROLL_ANCHOR, SCROLL_ANCHOR)
        self._scroll_anchor = self._scroll_point
        self._scroll_start = self._scroll_point
        self._scroll_epoch = 0
        self._scroll_extracted: tuple[float, float] | None = None
        self._scroll_last_input_at = 0.0
        self._scroll_deadline: float | None = None

    @property
    def closed(self) -> bool:
        return self._closed or self.channel.closed

    def send(self, event: dict) -> None:
        if self.closed:
            raise MirrorControlError("Android 控制通道已断开，请重新连接投屏。")
        kind = event.get("type")
        if kind == "touch":
            if event.get("action") in {"down", "cancel"}:
                self._interrupt_scroll()
            self.channel.touch(event.get("action"), event.get("x"), event.get("y"), self._owner)
        elif kind == "tap":
            self._interrupt_scroll()
            self.channel.touch("down", event.get("x"), event.get("y"), self._owner)
            self.channel.touch("up", event.get("x"), event.get("y"), self._owner)
        elif kind == "scroll":
            finish = event.get("finish")
            if finish in ("end", "cancel"):
                self._interrupt_scroll(cancelled=finish == "cancel")
            else:
                self._scroll(event.get("deltaX", 0), event.get("deltaY", 0), event.get("x", .5), event.get("y", .5),
                             event.get("budgetMs"))
        elif kind == "key":
            self._interrupt_scroll()
            self.channel.key(event.get("key"))
        elif kind == "rotate":
            self._interrupt_scroll()
            self.channel.cancel_touch(self._owner)
            self.channel._write(bytes([11]))
        elif kind == "text":
            self._interrupt_scroll()
            if not event.get("text"):
                raise MirrorControlError("请输入要发送的文字。")
            self.channel.set_clipboard(event["text"], paste=True)
        else:
            raise MirrorControlError("请使用持续触控操作。")

    def cancel_gesture(self) -> None:
        """仅取消本租约手势；先 CANCEL 再 UP 清理，避免中止 AI 时产生惯性滑动。"""
        self._interrupt_scroll()
        self.channel.finish_scroll(self._owner, cancel=True)

    def _scroll(self, dx: object, dy: object, x: object = .5, y: object = .5, budget_ms: object = None) -> None:
        """把滚轮量排进拖动队列，由后台线程逐步模拟真实手指。

        scrcpy 的 AXIS_VSCROLL 注入在部分厂商系统（HyperOS / Android 16）上不会
        触发列表滚动，触摸拖动则处处有效；但真机上单次大跨度 MOVE 会被判成无效
        位移，所以按约 125 Hz 拆成小步连续发送，接近手指跟手的观感。
        """
        delta_x = _number(dx)
        delta_y = _number(dy)
        anchor = (_clamp_point(_unit(x)), _clamp_point(_unit(y)))
        deadline = None
        if budget_ms is not None:
            budget = _number(budget_ms)
            if not 0 < budget <= SCROLL_LIVE_MAX_AGE_MS:
                raise MirrorControlError("投屏滚动时效不正确。")
            deadline = time.monotonic() + budget / 1000
        self.channel.geometry()  # 还没拿到画面尺寸时直接报错，不进入队列。
        with self._scroll_lock:
            if self.closed:
                raise MirrorControlError("Android 控制通道已断开，请重新连接投屏。")
            now = time.monotonic()
            if deadline is not None and deadline <= now:
                return
            if ((deadline is None) != (self._scroll_deadline is None)
                or self._scroll_pending_expired(now)):
                self._scroll_pending = [0.0, 0.0]
                self._scroll_epoch += 1
            self._scroll_last_input_at = now
            if not self._scroll_active:
                self._scroll_anchor = anchor
                self._scroll_point = anchor
            reversed_direction = False
            for axis, delta in enumerate((delta_x, delta_y)):
                if (self._scroll_pending[axis] * delta < 0
                    or self._scroll_extracted is not None and self._scroll_extracted[axis] * delta < 0):
                    self._scroll_pending[axis] = 0.0
                    reversed_direction = True
            if reversed_direction:
                self._scroll_epoch += 1
                self._scroll_extracted = None
            # 新一帧不能给上一帧没发完的位移续期。
            self._scroll_deadline = (min(self._scroll_deadline, deadline)
                                     if self._scroll_deadline is not None and deadline is not None
                                     and _has_shift(self._scroll_pending) else deadline)
            for axis, delta in enumerate((delta_x, delta_y)):
                self._scroll_pending[axis] = _clamp_shift(self._scroll_pending[axis] + delta * SCROLL_CONTENT_RATIO)
            if self._scroll_thread is None or not self._scroll_thread.is_alive():
                thread = threading.Thread(target=self._scroll_loop, name="pmd-android-scroll", daemon=True)
                self._scroll_thread = thread
                thread.start()
        self._scroll_wake.set()

    def _scroll_pending_expired(self, now: float) -> bool:
        if self._scroll_deadline is not None:
            return now >= self._scroll_deadline
        return now - self._scroll_last_input_at > SCROLL_MAX_PENDING_AGE_SECONDS

    def _scroll_loop(self) -> None:
        last_step_at = 0.0
        while not self.closed:
            self._scroll_wake.clear()
            with self._scroll_lock:
                if self._scroll_pending_expired(time.monotonic()):
                    self._scroll_pending = [0.0, 0.0]
                pending = _has_shift(self._scroll_pending)
                active = self._scroll_active
                interval = SCROLL_LIVE_STEP_SECONDS if self._scroll_deadline is not None else SCROLL_STEP_SECONDS
            if not pending:
                if active:
                    self._end_scroll_gesture()
                else:
                    self._scroll_wake.wait(1.0)
                continue
            remaining = interval - (time.monotonic() - last_step_at)
            if remaining > 0:
                self._scroll_wake.wait(remaining)
                continue
            with self._scroll_lock:
                if self.closed:
                    return
                if self._scroll_pending_expired(time.monotonic()):
                    self._scroll_pending = [0.0, 0.0]
                if not _has_shift(self._scroll_pending):
                    continue
                step_x = max(-SCROLL_STEP_MAX, min(SCROLL_STEP_MAX, self._scroll_pending[0]))
                step_y = max(-SCROLL_STEP_MAX, min(SCROLL_STEP_MAX, self._scroll_pending[1]))
                self._scroll_pending[0] -= step_x
                self._scroll_pending[1] -= step_y
                if not _has_shift(self._scroll_pending):
                    self._scroll_pending[0] = 0.0
                    self._scroll_pending[1] = 0.0
                epoch = self._scroll_epoch
                self._scroll_extracted = (step_x, step_y)
                deadline = self._scroll_deadline
                drained = not _has_shift(self._scroll_pending)
            try:
                if deadline is not None:
                    self._scroll_step(step_x, step_y, epoch, deadline)
                else:
                    self._scroll_step(step_x, step_y, epoch)
                last_step_at = time.monotonic()
            except MirrorControlError:
                return
            if drained:
                self._end_scroll_gesture()

    def _settle_scroll_touch_locked(self, epoch: int, deadline: float | None) -> bool:
        # 等待首个 MOVE 时允许新的方向/松手作废这一步；真正写入时仍持同一把锁。
        self._scroll_lock.release()
        try:
            time.sleep(SCROLL_GRAB_SETTLE_SECONDS)
        finally:
            self._scroll_lock.acquire()
        if self.closed or epoch != self._scroll_epoch:
            return False
        if deadline is not None and deadline <= time.monotonic():
            self._finish_scroll_locked(cancelled=True)
            return False
        return True

    def _scroll_step(self, step_x: float, step_y: float, epoch: int, deadline: float | None = None) -> None:
        with self._scroll_lock:
            if self.closed or epoch != self._scroll_epoch or (deadline is not None and deadline <= time.monotonic()):
                self._scroll_extracted = None
                return
            x, y = self._scroll_point
            started = self._scroll_active
            self._scroll_active = True
            try:
                if not started:
                    self._scroll_horizontal = abs(step_x) > abs(step_y)
                    self._scroll_start = (x, y)
                    # 在光标所指的控件上起手，而非固定触碰屏幕中心。
                    self.channel.touch("down", x, y, self._scroll_owner)
                    if not self._settle_scroll_touch_locked(epoch, deadline):
                        return
                next_x = _clamp_point(x - step_x)
                next_y = _clamp_point(y - step_y)
                if (next_x, next_y) == (x, y):
                    # 触点已经顶到可拖动边界：原地抬手、回中心重新按下，继续同方向滚动。
                    self.channel.finish_scroll(self._scroll_owner, cancel=self._cancel_scroll_end())
                    x, y = self._scroll_anchor
                    self._scroll_point = self._scroll_start = (x, y)
                    self.channel.touch("down", x, y, self._scroll_owner)
                    if not self._settle_scroll_touch_locked(epoch, deadline):
                        return
                    next_x = _clamp_point(x - step_x)
                    next_y = _clamp_point(y - step_y)
                if self._scroll_point == self._scroll_start:
                    self._scroll_horizontal = abs(step_x) > abs(step_y)
                self._scroll_point = (next_x, next_y)
                self.channel.touch("move", next_x, next_y, self._scroll_owner)
            except MirrorControlError:
                self._scroll_active = False
                self._scroll_point = (SCROLL_ANCHOR, SCROLL_ANCHOR)
                raise
            finally:
                self._scroll_extracted = None

    def _cancel_scroll_end(self) -> bool:
        return not self._scroll_horizontal or abs(self._scroll_point[0] - self._scroll_start[0]) < SCROLL_HORIZONTAL_COMMIT_MIN

    def _end_scroll_gesture(self) -> None:
        """由新输入直接唤醒，空闲则取消；不轮询加 sleep 再制造一段尾巴。"""
        while not self.closed:
            self._scroll_wake.clear()
            with self._scroll_lock:
                if _has_shift(self._scroll_pending) or not self._scroll_active:
                    return
                remaining = self._scroll_last_input_at + SCROLL_IDLE_SECONDS - time.monotonic()
                if remaining <= 0:
                    self._finish_scroll_locked(cancelled=False)
                    return
            self._scroll_wake.wait(remaining)

    def _finish_scroll_locked(self, *, cancelled: bool) -> None:
        cancel = cancelled or not self._scroll_active or self._cancel_scroll_end()
        self._scroll_epoch += 1
        self._scroll_extracted = None
        self._scroll_pending = [0.0, 0.0]
        self._scroll_deadline = None
        self._scroll_active = False
        self._scroll_point = self._scroll_anchor
        try:
            self.channel.finish_scroll(self._scroll_owner, cancel=cancel)
        except MirrorControlError:
            pass

    def _interrupt_scroll(self, *, cancelled: bool = True) -> None:
        """用户开始自己的触控或旋转时，立刻放弃排队中的滚动量。

        同时取消本滚动租约，不影响新租约已经接管的触点。
        """
        with self._scroll_lock:
            self._finish_scroll_locked(cancelled=cancelled)
        self._scroll_wake.set()

    def close(self) -> None:
        self._closed = True
        self._interrupt_scroll()
        self._scroll_wake.set()
        thread = self._scroll_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        for owner in (self._scroll_owner, self._owner):
            try:
                self.channel.cancel_touch(owner)
            except MirrorControlError:
                pass
