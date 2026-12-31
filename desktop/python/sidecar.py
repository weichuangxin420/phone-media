#!/usr/bin/env python3
"""Phone Media TS 桌面前端 sidecar。

通过 stdin/stdout 的 JSON Lines 协议（每行一帧 JSON），把 app.py 中真实的
设备发现、媒体列表、缩略图与预览、视频原文件、手机截图、APK 安装以及
自动化脚本能力暴露给 Electron 主进程。本进程不创建 Tk 窗口、不使用 mock
数据，所有内容都来自当前连接的真实手机。

请求:  {"id": 1, "method": "media.list", "params": {}}
响应:  {"id": 1, "result": {...}}
错误:  {"id": 1, "error": {"code": "backend_error", "message": "中文错误"}}
事件:  {"event": "automation.log", "data": {...}}（无 id，主进程按事件名分发）
方法名见 desktop/src/shared/contract.ts 的 SIDECAR_METHODS 与 SIDECAR_EVENTS。
"""
from __future__ import annotations

import base64
import hashlib
import inspect
import io
import json
from collections import deque
import os
import queue
import platform as host_platform
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from mirror import (  # noqa: E402
    MIRROR_STATS_MAX_SAMPLES,
    MirrorError,
    MirrorManager,
    normalize_stop_reason,
    percentile_nearest_rank,
)
from mirror_control import AndroidInputController, MirrorControlError  # noqa: E402
from android_control import AndroidSocketController, SCROLL_LIVE_MAX_AGE_MS, text_bytes  # noqa: E402
from android_mcp import AndroidMcpBridge, AndroidMcpError, IOSMcpSession, png_dimensions  # noqa: E402
from iphone_control import IOSInputController  # noqa: E402
from coredevice_control import (  # noqa: E402
    CoreDeviceMcpError,
    IOSCoreDeviceController,
    error_message_for_code,
    has_coredevice_runtime,
)
from android_clipboard_watch import AndroidClipboardWatch  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import adb_shell_v2  # noqa: E402

SIDECAR_PROTOCOL = 21
# 64 KiB Unicode 原文经 JSON 转义最坏约 384 KiB；仍在协议入口设置硬上限。
MAX_REQUEST_LINE_CHARS = 512 * 1024
PREVIEW_MAX_SIDE = 2560
PREVIEW_JPEG_QUALITY = 88
THUMBNAIL_JPEG_QUALITY = 82
THUMBNAIL_MIN_SIZE = (96, 64)
THUMBNAIL_MAX_SIZE = (640, 480)
MAX_PREVIEWS = 4
PREVIEW_DIR = Path(tempfile.gettempdir()) / "phone-media-desktop" / "desktop-preview"
PREVIEW_ENCODED_DIR = (
    Path(tempfile.gettempdir()) / "phone-media-desktop" / "preview-encoded"
)
MAX_ENCODED_PREVIEWS = 64
MAX_ENCODED_PREVIEW_BYTES = 128 * 1024 * 1024
MAX_ENCODED_PREVIEW_AGE_SECONDS = 24 * 60 * 60
MAX_RECORDINGS = 2
RECORDING_DIR = Path(tempfile.gettempdir()) / "phone-media-desktop" / "mirror-recordings"
# 媒体列表缓存：桌面端每 3 秒调用一次 media.list，Android 的完整 MediaStore
# 查询在设备端启动 content 命令本身就约 1.2 秒。Provider 能提供廉价变更指纹
# 时，只在指纹变化或到达兜底间隔后才真正查询；兜底间隔避免漏掉未监控目录、
# 文件元数据改写等不改变目录 mtime 的变化。
MEDIA_LIST_RECONCILE_SECONDS = 15.0
# 视频复制上限与 app.py 的 MAX_CLIPBOARD_VIDEO_SIZE 一致；超过时在下载前拒绝。
MAX_CLIPBOARD_VIDEO_BYTES = 150 * 1024 * 1024
# 截图 PNG 上限；实际截图通常只有数 MB，超出直接拒绝。
MAX_SCREENSHOT_BYTES = 20 * 1024 * 1024
# APK 安装事件：installing / succeeded / failed；事件不含设备 ID 与 APK 路径。
APK_EVENT = "apk.event"
# iOS 应用安装事件：resolving / downloading / installing / succeeded / failed。
# 事件只带应用名、版本、进度与中文错误，不包含设备 ID、IPA 路径或源链接。
IOS_APP_EVENT = "ios.app-event"
# 下载 38 MB IPA + 安装通常十几秒到一分钟；给慢网络和系统安装留足余量。
IOS_APP_INSTALL_TIMEOUT_SECONDS = 900
# 投屏输入入队成功后 adb 失败无法走 RPC 响应，改为推送带会话上下文的事件；
# 渲染层按当前 session 过滤，避免旧会话的失败提示弹到新会话。
MIRROR_INPUT_ERROR_EVENT = "mirror.input-error"
# Capture restoration warnings outlive the session/window that initiated stop.
MIRROR_WARNING_EVENT = "mirror.warning"
# 安装期间轮询目标设备是否仍连接；确认断开即终止 adb install。
APK_DISCONNECT_POLL_SECONDS = 2.0

# automation.* 事件：脚本输出逐行推送，单行不超过 4000 字符；控制台负责
# 600 行 / 256KB 的展示上限。后端不记录脚本输出，也不把设备 ID 写进事件。
AUTOMATION_LOG_EVENT = "automation.log"
AUTOMATION_STATE_EVENT = "automation.state"
AUTOMATION_ERROR_EVENT = "automation.error"
# 监控线程空闲时的轮询间隔；有输出时会连续排空，避免突发大量输出被后端
# 默认 400 行缓冲截断而丢行。
AUTOMATION_MONITOR_INTERVAL_SECONDS = 0.01
# 后端待取缓冲上限。默认 400 行对突发输出（如脚本瞬时打印数百行）偏小；
# 这里放大到 2048 行作为排空线程的突发余量，仍是有界内存。
AUTOMATION_MAX_PENDING_LINES = 2048
AUTOMATION_MAX_GOODS_IDS_LENGTH = 8000
AUTOMATION_MAX_EXPECTED_TEXT_LENGTH = 1000
AUTOMATION_MAX_MULTILANG_TARGETS_LENGTH = 2000
AUTOMATION_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "stopped"})

# _provider() 持有 _APP_LOCK 时会再次调用 _load_app()，必须使用可重入锁，
# 否则第一次创建设备 Provider 就会死锁。
_APP_MODULE = None
_PROVIDER = None
_APP_LOCK = threading.RLock()
_ITEMS: dict[str, object] = {}
_ITEMS_LOCK = threading.Lock()
# 变更指纹缓存。deviceKey 变化（切设备）或 select_device 成功时失效。
_MEDIA_CACHE: dict[str, object] | None = None
_MEDIA_CACHE_LOCK = threading.Lock()
# 冷启动首屏：WPD 通道会把上一次成功的列表落盘（app.py 的
# load_cached_media），但新建一个 WPD 会话要整库枚举 30–200 秒。首次见到
# 某个 deviceKey 时先把磁盘列表交给渲染层，15 秒兜底再在后台核对；同一
# deviceKey 只尝试一次，切设备后重新允许读取。
_MEDIA_BOOTSTRAP_LOCK = threading.Lock()
_MEDIA_BOOTSTRAP_ATTEMPTED: set[str] = set()
# 读盘在锁外进行：慢盘/杀毒扫描时不能阻塞其它媒体请求或 devices.refresh。
# INFLIGHT 拦住同一设备的并发重复读盘；FAILURES 记录失败次数——失败不登记
# attempted（下一次轮询允许重试），连续失败到上限后本设备生命周期内不再读盘。
_MEDIA_BOOTSTRAP_INFLIGHT: set[str] = set()
_MEDIA_BOOTSTRAP_FAILURES: dict[str, int] = {}
_MEDIA_BOOTSTRAP_MAX_ATTEMPTS = 2
# WPD 读媒体被系统拒绝时是否还允许自动回退到 AFC（见 _retry_after_wpd_fallback）。
# 每个进程只自动回退一次；用户在设置页重新选择 WPD 时重置。
_WPD_FALLBACK_LOCK = threading.Lock()
_WPD_FALLBACK_ALLOWED = True
# 整库查询的并发控制。渲染层是单飞轮询，但切设备、预览关闭后的补刷、手动刷新
# 与 15 秒兜底叠在一起时，仍可能有两个请求同时未命中缓存：真机实测两次并发
# 整库扫描会把 6.6 秒叠加成约 14 秒的停顿（HDC 在设备端串行执行）。这里用
# _MEDIA_REBUILD_LOCK 保证同一时刻只做一次整库查询，后来的请求直接复用结果。
_MEDIA_REBUILD_LOCK = threading.Lock()
# 下面两个状态位由 _MEDIA_STATE_LOCK 保护：
# - _MEDIA_REBUILD_ACTIVE：有整库查询在飞。轮询看到它时直接返回上一次列表，
#   不再探测指纹（探测要排在同一条 HDC 锁后面，会让这次轮询白等 4–7 秒）。
# - _MEDIA_RECONCILE_ACTIVE：15 秒兜底核对正在后台执行，不重复排队。
_MEDIA_STATE_LOCK = threading.Lock()
_MEDIA_REBUILD_ACTIVE = False
_MEDIA_RECONCILE_ACTIVE = False
# 设备代次：成功切换设备时递增。整库查询开始/结束各取一次，既能拦住
# 「A 查询中切到 B」，也能拦住「A→B→A」这种 key 又变回原值的竞态。
_MEDIA_DEVICE_EPOCH_LOCK = threading.Lock()
_MEDIA_DEVICE_EPOCH = 0
# 后台核对失败后的短暂退避：设备不稳定时不要每 3 秒轮询又发起一次整库扫描。
_MEDIA_RECONCILE_RETRY_SECONDS = 5.0
_MEDIA_RECONCILE_FAILED_AT = 0.0
_PREVIEWS: dict[str, dict] = {}
_PREVIEWS_LOCK = threading.Lock()
_PREVIEW_ENCODED_META: dict[str, tuple[int, int, int]] = {}
_PREVIEW_ENCODED_LOCK = threading.Lock()
_RECORDINGS: dict[str, dict] = {}
_RECORDINGS_LOCK = threading.Lock()
_WRITE_LOCK = threading.Lock()
_STOP = threading.Event()
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pmd-rpc")
# 控制/生命周期方法与媒体查询分池，避免 4 个媒体扫描把投屏输入、停止脚本、
# 取消安装和 shutdown 一起堵在队列里。控制方法本身都应当是短操作；真正
# 耗时的扫描仍留在 _EXECUTOR，不能把长任务挪进控制池。
_CONTROL_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="pmd-ctl")
# mirror.start 会阻塞到设备握手/采集进程拉起（实测最坏 88 秒），必须与控制池
# 分开：否则它占一个控制线程、投屏窗口 2 秒一次的 mirror.status 再占另一个，
# devices.select 就会排队到客户端 30 秒超时（2026-11-16 设备切换失效事故）。
# 单线程池同时保证同一时间只有一个启动请求在跑。
_MIRROR_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pmd-mirror")
_MIRROR_EXECUTOR_METHODS = frozenset({"mirror.start", "clipboard.watch.start", "ios.clipboard.ensure"})
# 截图与有时长的 AI 手势不占用设备切换/取消所在的控制池。
_MCP_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pmd-mcp")
_MCP_EXECUTOR_METHODS = frozenset({"mcp.capture", "mcp.interact"})
# 鸿蒙未投屏粘贴会执行多步 HDC 传输与命令（含回退预算最高 40s），
# 独立单线程池避免占满 2 线程 _CONTROL_EXECUTOR 饿死设备切换/停止投屏/shutdown。
_HARMONY_CLIPBOARD_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="pmd-harmony-clip",
)
_HARMONY_CLIPBOARD_EXECUTOR_METHODS = frozenset({"harmony.clipboard.paste"})
# 截屏不能排在整库扫描和三个缩略图下载后面，也不能占用切设备/退出的控制池。
_HARMONY_SCREEN_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pmd-harmony-shot")
_HARMONY_SCREEN_LOCK = threading.Lock()
_HARMONY_SCREEN_BUDGET = 20.0
_CONTROL_METHODS = frozenset(
    {
        "devices.select",
        "apk.install",
        "apk.cancel",
        "ios.app.install",
        "ios.app.cancel",
        "automation.run",
        "automation.stop",
        "automation.next",
        "mirror.stop",
        "mirror.status",
        "mirror.record.start",
        "mirror.record.stop",
        "mirror.record.release",
        "mirror.input",
        "mirror.control.start",
        "mirror.control.stop",
        "mirror.clipboard.get",
        "mirror.clipboard.set",
        "clipboard.watch.read",
        "clipboard.watch.set",
        "clipboard.watch.stop",
        "ios.clipboard.paste",
        "ios.clipboard.stop",
        "ios.screenshot.capture",
        "mcp.configure",
        "mcp.cancel",
        "mcp.ios-policy",
        "shutdown",
    }
)
_EXECUTORS_SHUTDOWN = False
# 用 RLock：SIGTERM 处理器运行在主线程，可能在 _shutdown_executors() 持锁
# 期间重入；普通 Lock 会让信号处理器自锁。
_EXECUTORS_SHUTDOWN_LOCK = threading.RLock()


def _shutdown_executors() -> None:
    """进程退出/收到终止信号时关闭全部执行池；重复调用只生效一次。"""
    global _EXECUTORS_SHUTDOWN
    with _EXECUTORS_SHUTDOWN_LOCK:
        if _EXECUTORS_SHUTDOWN:
            return
        _EXECUTORS_SHUTDOWN = True
    for executor in (_HARMONY_SCREEN_EXECUTOR, _HARMONY_CLIPBOARD_EXECUTOR, _MCP_EXECUTOR, _MIRROR_EXECUTOR, _CONTROL_EXECUTOR, _EXECUTOR):
        try:
            executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


# JSONL 协议输入 fd。默认是 fd 0，但 app.py 启动的子进程（`adb shell` 等）
# 会继承 stdin：adb 默认把本机 stdin 的字节转发给设备端，于是执行期间会把主
# 进程刚写入的请求行吃掉，sidecar 根本收不到（表现为 Electron 侧 60 秒超时、
# 缩略图偶发失败）。main() 在打印 ready 前把协议管道复制到这个私有 fd，并把
# fd 0 指向 /dev/null，所有子进程都拿不到协议数据。
_PROTOCOL_FD = 0
# 投屏会话是全局单例：同一时间只允许一个投屏窗口采集画面。
_MIRROR = MirrorManager(on_warning=lambda code, warning_id: _emit_mirror_warning(code, warning_id))
_ANDROID_MCP = AndroidMcpBridge(
    lambda session_id, key: _MIRROR.android_session(session_id, key),
    lambda: _active_device_key(),
    ios_session_for=lambda session_id, key: _mcp_ios_session(session_id, key),
)
# Android / iPhone 输入控制器与当前投屏会话绑定；切换设备/停止投屏/退出时关闭。
_MIRROR_CONTROL: AndroidInputController | AndroidSocketController | IOSInputController | IOSCoreDeviceController | None = None
# 控制器只能服务创建时的会话/设备/代次；旧请求在创建期间遇到 stop/start 时
# 不能再把旧设备的控制器装回全局缓存。
_MIRROR_CONTROL_OWNER: tuple[str, str, int] | None = None
_MIRROR_CONTROL_LOCK = threading.Lock()
# 旋转后 screenrecord 仍按旧方向输出，需延迟重建采集；用 token 去抖，
# 连续点旋转时只让最后一次生效。
_MIRROR_ROTATE_RESTART_DELAY_SECONDS = 1.5
_MIRROR_ROTATE_LOCK = threading.Lock()
_MIRROR_ROTATE_TOKEN = 0


class _MirrorInputQueue(queue.Queue[dict]):
    """普通输入之外只预留一条精确滚动收尾，所有操作仍按顺序消费。"""

    def __init__(self, regular_limit: int) -> None:
        # 两个预留槽：普通 release 一个，原生滚动的首次/最终 end 各需要一个。
        super().__init__(maxsize=regular_limit + 2)
        self._regular_limit = regular_limit

    def _append_locked(self, item: dict) -> None:
        if self._qsize() >= self.maxsize:
            raise queue.Full
        self._put(item)
        self.unfinished_tasks += 1
        self.not_empty.notify()

    def _discard_locked(self, remove: Callable[[dict], bool]) -> int:
        before = self._qsize()
        self.queue = deque(item for item in self.queue if not remove(item))
        count = before - self._qsize()
        self.unfinished_tasks -= count
        if count:
            self.not_full.notify_all()
            if not self.unfinished_tasks:
                self.all_tasks_done.notify_all()
        return count

    def put_nowait(self, item: dict) -> None:
        with self.not_full:
            if self._qsize() >= self._regular_limit:
                regular = sum(not _is_trackpad_release(queued["event"]) for queued in self.queue)
                if regular >= self._regular_limit:
                    raise queue.Full
            self._append_locked(item)

    def put_trackpad_release(self, item: dict) -> int:
        def same_session(queued: dict) -> bool:
            return (queued["session_id"] == item["session_id"] and queued["device_key"] == item["device_key"]
                    and queued["generation"] == item["generation"] and queued["seq"] < item["seq"])

        with self.not_full:
            # 队列中尚未执行的轨迹可以作废；不能为了松手丢掉普通按键或鼠标输入。
            dropped = self._discard_locked(lambda queued: same_session(queued) and _is_trackpad_motion(queued["event"]))
            if not any(same_session(queued) and _is_trackpad_release(queued["event"]) for queued in self.queue):
                self._append_locked(item)
            return dropped


    def put_native_release(self, item: dict) -> int:
        """入队原生滚动 end/cancel：不按普通 touch release 去重。

        Device Hub 的一次惯性滚动会发两个 end：第一个 0x04 保持 active 接
        momentum，第二个才真正释放。两次 end 都可能在 worker 忙时排队，若按
        普通 release 去重会丢掉第二次，helper 会永远停在 momentum 等待。
        cancel 是终态：清掉同会话已排队的原生事件后优先入队。
        """
        def same_session(queued: dict) -> bool:
            return (queued["session_id"] == item["session_id"] and queued["device_key"] == item["device_key"]
                    and queued["generation"] == item["generation"] and queued["seq"] < item["seq"])

        phase = item["event"].get("phase")
        if phase == "cancel":
            with self.not_full:
                dropped = self._discard_locked(
                    lambda queued: same_session(queued) and queued["event"].get("type") == "native_scroll"
                )
                try:
                    self._append_locked(item)
                except queue.Full:
                    # 极端混合队列：作废同会话任一 release 给 cancel 让位。
                    if not self._discard_locked(
                        lambda queued: same_session(queued) and _is_trackpad_release(queued["event"])
                    ):
                        raise
                    self._append_locked(item)
                return dropped

        with self.not_full:
            if any(same_session(queued) and _is_trackpad_release(queued["event"])
                   and queued["event"].get("type") == "native_scroll"
                   and queued["event"].get("phase") == "cancel" for queued in self.queue):
                return 0
            try:
                self._append_locked(item)
            except queue.Full:
                # 不能丢掉先前已排队的 native end；先作废过时的原生运动或
                # 非原生 release，给第二次 end 让位。
                if not self._discard_locked(
                    lambda queued: same_session(queued) and (
                        _is_trackpad_motion(queued["event"])
                        or (_is_trackpad_release(queued["event"])
                            and queued["event"].get("type") != "native_scroll"))
                ):
                    return 0
                self._append_locked(item)
            return 0

    def put_legacy_touch_release(self, item: dict) -> None:
        with self.not_full:
            # 保持原先普通触控在过载时的释放语义，但不覆盖已接受的触控板收尾。
            self._discard_locked(lambda queued: not _is_trackpad_release(queued["event"]))
            self._append_locked(item)


# 投屏输入按会话串行发送：渲染层高频触摸不能同步阻塞控制通道，也不能在
# 停止投屏后又把排队中的旧输入发到设备。generation 在 start/stop 时递增，
# 清空队列后已出队但尚未发送的旧条目会因代次不符被丢弃。
_MIRROR_INPUT_MAX_QUEUE = 8
# 原生滚动 begin 在 helper 内要先发 pointer + 0x80 + 0x01（约 40ms），
# 不能沿用 Android 精确滚动的 32ms 时效，否则第一帧会在出队前被丢掉。
NATIVE_SCROLL_LIVE_MAX_AGE_MS = 120
_MIRROR_INPUT_LOCK = threading.Lock()
_MIRROR_INPUT_QUEUE = _MirrorInputQueue(_MIRROR_INPUT_MAX_QUEUE)
_MIRROR_INPUT_WORKER: threading.Thread | None = None
_MIRROR_INPUT_WORKER_LOCK = threading.Lock()
_MIRROR_INPUT_GENERATION = 0
_MIRROR_INPUT_SESSION_ID: str | None = None
_MIRROR_INPUT_LAST_SEQ = 0
_MIRROR_INPUT_LAST_SENT = 0
_MIRROR_TRACKPAD_RELEASE_SEQ = 0
_MIRROR_NATIVE_END_SEQ = 0
# 成功启动的投屏会话起点：mirror.stop 日志用它给出 totalMs（含 start 等待首帧）。
_MIRROR_SESSION_STARTED_AT: float | None = None
# 渲染层约每秒轮询一次 mirror.status：只在明显变慢时记一条，并按 60 秒限频，
# 避免设备卡顿时把日志刷满。
_MIRROR_STATUS_SLOW_MS = 200.0
_MIRROR_STATUS_SLOW_LOG_INTERVAL_SECONDS = 60.0
_MIRROR_STATUS_SLOW_LOCK = threading.Lock()
_MIRROR_STATUS_SLOW_LOGGED_AT: float | None = None
# 画质值集合：attempt 日志对非法值只记 invalid，避免任意参数串进入日志。
_MIRROR_QUALITIES = ("native", "1080p", "720p")
_MIRROR_KINDS = ("android", "iphone")

# 无投屏时的 Android 剪贴板同步：控制-only scrcpy 会话，不抓屏不编码。
# 后台只读手机→电脑；主窗口手动粘贴才经同一通道写手机并触发粘贴。
# 与投屏会话互斥（投屏自带同步），切设备/退出时关闭。
_CLIPBOARD_WATCH: AndroidClipboardWatch | None = None
_CLIPBOARD_WATCH_LOCK = threading.Lock()


def _stop_clipboard_watch() -> bool:
    global _CLIPBOARD_WATCH
    with _CLIPBOARD_WATCH_LOCK:
        watch, _CLIPBOARD_WATCH = _CLIPBOARD_WATCH, None
    if watch is None:
        return False
    try:
        watch.stop()
    except Exception as exc:  # noqa: BLE001 - 清理失败不阻断切设备/退出
        _log("clipboard.watch stop failed class=" + type(exc).__name__)
    return True


def _current_clipboard_watch(session_id: object) -> AndroidClipboardWatch:
    with _CLIPBOARD_WATCH_LOCK:
        watch = _CLIPBOARD_WATCH
    if watch is None or not watch.active:
        raise RuntimeError("手机剪贴板同步尚未启动。")
    if not isinstance(session_id, str) or not session_id or watch.session_id != session_id:
        raise RuntimeError("手机剪贴板同步会话已失效，请重新连接手机。")
    return watch


# 无投屏时的 iPhone 剪贴板常驻会话：复用 CoreDevice 控制-only 通道（不开画面采集），
# 只服务主窗口手动 Cmd(Ctrl)+V 写文字并触发粘贴，绝不后台轮询或改写电脑剪贴板。
# 与投屏会话、切设备互斥（mirror.start / devices.select / shutdown 同步回收）。
_IOS_CLIPBOARD_CONTROL: IOSCoreDeviceController | None = None
_IOS_CLIPBOARD_DEVICE_KEY: str | None = None
_IOS_CLIPBOARD_LOCK = threading.Lock()
# stop/切设备/投屏开始时递增：即使会话尚在 wait_settled、尚未装回缓存，也会被作废并回收。
_IOS_CLIPBOARD_EPOCH = 0
_IOS_CLIPBOARD_PASTE_LOCK = threading.Lock()
_HARMONY_CLIPBOARD_PASTE_LOCK = threading.Lock()
_IOS_SCREENSHOT_LOCK = threading.Lock()
# 串行化「检查缓存 → 建连 → 装回缓存」整段，防止两个并发 ensure 同时起两个 CoreDevice 进程；
# stop/切设备/投屏回收只取 _IOS_CLIPBOARD_LOCK，不会被本锁阻塞（靠 epoch 作废在飞建连）。
_IOS_CLIPBOARD_ENSURE_LOCK = threading.Lock()
_IOS_CLIPBOARD_CONNECT_TIMEOUT = 15.0


def _close_ios_clipboard_control() -> bool:
    global _IOS_CLIPBOARD_CONTROL, _IOS_CLIPBOARD_DEVICE_KEY, _IOS_CLIPBOARD_EPOCH
    with _IOS_CLIPBOARD_LOCK:
        controller, _IOS_CLIPBOARD_CONTROL = _IOS_CLIPBOARD_CONTROL, None
        key, _IOS_CLIPBOARD_DEVICE_KEY = _IOS_CLIPBOARD_DEVICE_KEY, None
        _IOS_CLIPBOARD_EPOCH += 1
    if controller is None:
        return False
    _close_controller_quietly(controller)
    _log("ios.clipboard close device=%s" % _device_tag(key))
    return True


def _ios_clipboard_target(params: dict, action_label: str = "粘贴文字") -> tuple[str, str]:
    """校验未投屏 iPhone 控制目标并返回 (deviceKey, USB identifier)；规则与 mirror.start 一致。"""
    key = params.get("deviceKey")
    if not isinstance(key, str) or not key:
        raise RuntimeError("设备参数不正确。")
    if _MIRROR.status().get("active"):
        raise RuntimeError("投屏期间请在投屏窗口" + action_label + "。")
    snapshot = _devices_snapshot()
    if snapshot.get("activeKey") != key:
        raise RuntimeError("设备已切换，请重新选择手机。")
    device = next((item for item in snapshot["devices"] if item.get("key") == key), None)
    if device is None:
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    kind = str(device.get("kind") or "")
    identifier = str(device.get("identifier") or "")
    if kind == "wpd" and sys.platform == "win32":
        from ios_quicktime_runtime import CaptureError, wpd_usb_identifier
        try:
            identifier = wpd_usb_identifier(identifier)
        except CaptureError as exc:
            raise RuntimeError("无法确认所选 iPhone 的 USB 身份。请重新连接并在“Apple 设备”中确认手机，或在设置中切换 AFC。") from exc
        kind = "iphone"
    if kind != "iphone":
        raise RuntimeError("该未投屏操作仅支持 iPhone 设备。")
    if not identifier:
        raise RuntimeError("无法识别当前 iPhone 设备。")
    if not has_coredevice_runtime():
        raise RuntimeError("未打包 iPhone USB 控制组件，无法使用未投屏控制功能。")
    return key, identifier


def _ios_clipboard_status_message(status: dict) -> str:
    if status.get("needsPreparation") is True:
        return (
            "iPhone 尚未准备好开发者镜像。请先开启一次投屏，在投屏窗口点击「准备并连接控制」"
            "（或「准备 USB 控制」）完成开发者镜像准备后，再使用未投屏粘贴或截屏。"
        )
    message = str(status.get("message") or "").strip()
    return message or "iPhone USB 控制尚未就绪，请保持手机解锁后重试。"


def _ensure_ios_clipboard_control(key: str, identifier: str) -> tuple[IOSCoreDeviceController | None, str | None]:
    """串行确保常驻控制会话可用；并发调用在锁内直接复用先完成的会话，不重复起子进程。"""
    with _IOS_CLIPBOARD_ENSURE_LOCK:
        return _ensure_ios_clipboard_control_inner(key, identifier)


def _ensure_ios_clipboard_control_inner(key: str, identifier: str) -> tuple[IOSCoreDeviceController | None, str | None]:
    global _IOS_CLIPBOARD_CONTROL, _IOS_CLIPBOARD_DEVICE_KEY, _IOS_CLIPBOARD_EPOCH
    stale: IOSCoreDeviceController | None = None
    wait_ctrl: IOSCoreDeviceController | None = None
    with _IOS_CLIPBOARD_LOCK:
        epoch = _IOS_CLIPBOARD_EPOCH
        cached = _IOS_CLIPBOARD_CONTROL
        if cached is not None and (_IOS_CLIPBOARD_DEVICE_KEY != key or cached.closed):
            stale = cached
            _IOS_CLIPBOARD_CONTROL = None
            _IOS_CLIPBOARD_DEVICE_KEY = None
            _IOS_CLIPBOARD_EPOCH += 1
            epoch = _IOS_CLIPBOARD_EPOCH
            cached = None
        if cached is not None:
            st = cached.status()
            if st.get("ready") is True and st.get("clipboard") is True:
                return cached, None
            if st.get("phase") == "starting":
                wait_ctrl = cached
            else:
                stale = cached
                _IOS_CLIPBOARD_CONTROL = None
                _IOS_CLIPBOARD_DEVICE_KEY = None
                _IOS_CLIPBOARD_EPOCH += 1
                epoch = _IOS_CLIPBOARD_EPOCH
    if stale is not None:
        _close_controller_quietly(stale)
    if wait_ctrl is not None:
        # 已有请求在为同一台手机建连：等它出结果，不并发起第二个 CoreDevice 进程。
        wait_ctrl.wait_settled(_IOS_CLIPBOARD_CONNECT_TIMEOUT)
        with _IOS_CLIPBOARD_LOCK:
            still_cached = _IOS_CLIPBOARD_CONTROL is wait_ctrl and _IOS_CLIPBOARD_EPOCH == epoch
        if not still_cached:
            return None, "iPhone 剪贴板会话已变化，请重试。"
        st = wait_ctrl.status()
        if st.get("ready") is True and st.get("clipboard") is True and not wait_ctrl.closed:
            return wait_ctrl, None
        with _IOS_CLIPBOARD_LOCK:
            if _IOS_CLIPBOARD_CONTROL is wait_ctrl and _IOS_CLIPBOARD_EPOCH == epoch:
                _IOS_CLIPBOARD_CONTROL = None
                _IOS_CLIPBOARD_DEVICE_KEY = None
                _IOS_CLIPBOARD_EPOCH += 1
                epoch = _IOS_CLIPBOARD_EPOCH
        _close_controller_quietly(wait_ctrl)

    started_at = time.perf_counter()
    try:
        controller = IOSCoreDeviceController(identifier, wait_for_initial_state=False, no_aux=True)
    except Exception as exc:  # noqa: BLE001
        _log("ios.clipboard spawn failed class=%s" % type(exc).__name__)
        return None, "无法启动 iPhone USB 控制组件，请重新安装应用或重试。"
    controller.wait_settled(_IOS_CLIPBOARD_CONNECT_TIMEOUT)
    st = controller.status()
    ready = st.get("ready") is True and st.get("clipboard") is True and not controller.closed

    # 先在锁内检查代次并摘除旧缓存，再在锁外关旧进程；期间若 epoch 变了（stop/切设备/投屏），本会话也不安装。
    install = False
    displaced: IOSCoreDeviceController | None = None
    with _IOS_CLIPBOARD_LOCK:
        if epoch == _IOS_CLIPBOARD_EPOCH:
            install = True
            displaced = _IOS_CLIPBOARD_CONTROL
            _IOS_CLIPBOARD_CONTROL = None
            _IOS_CLIPBOARD_DEVICE_KEY = None
    if displaced is not None and displaced is not controller:
        _close_controller_quietly(displaced)
    if not install or not ready:
        _close_controller_quietly(controller)
        if not install:
            return None, "设备或投屏状态已变化，请重试。"
        _log("ios.clipboard start failed ms=%.1f device=%s" % ((time.perf_counter() - started_at) * 1000.0, _device_tag(key)))
        return None, _ios_clipboard_status_message(st)

    # 建连期间可能切设备或开始投屏：装回前按真实设备与投屏状态复核一次。
    try:
        target_key, target_id = _ios_clipboard_target({"deviceKey": key})
        if target_key != key or target_id != identifier:
            raise RuntimeError("设备已切换，请重新选择手机。")
    except RuntimeError as exc:
        _close_controller_quietly(controller)
        return None, str(exc)

    with _IOS_CLIPBOARD_LOCK:
        if epoch == _IOS_CLIPBOARD_EPOCH:
            _IOS_CLIPBOARD_CONTROL = controller
            _IOS_CLIPBOARD_DEVICE_KEY = key
            installed = True
        else:
            installed = False
    if not installed:
        _close_controller_quietly(controller)
        return None, "设备或投屏状态已变化，请重试。"
    _log("ios.clipboard ready ms=%.1f device=%s" % ((time.perf_counter() - started_at) * 1000.0, _device_tag(key)))
    return controller, None


# ---------- 基础设施 ----------

def _log(message: str) -> None:
    try:
        sys.stderr.write("[sidecar] " + message + "\n")
        sys.stderr.flush()
    except OSError:
        pass


def _fd0_state() -> str:
    try:
        stat_result = os.fstat(0)
    except OSError as exc:
        return "CLOSED(" + str(exc) + ")"
    return "open:mode=" + oct(stat_result.st_mode)


def _watch_fd0() -> None:
    previous = _fd0_state()
    _debug("watch fd0 initial " + previous)
    while True:
        time.sleep(0.2)
        current = _fd0_state()
        if current != previous:
            _log("fd0 changed: " + previous + " -> " + current)
            previous = current


def _protocol_fd_state() -> str:
    try:
        stat_result = os.fstat(_PROTOCOL_FD)
    except OSError as exc:
        return "fd=" + str(_PROTOCOL_FD) + " CLOSED(" + str(exc) + ")"
    return "fd=" + str(_PROTOCOL_FD) + " mode=" + oct(stat_result.st_mode)


def _isolate_protocol_stdin() -> None:
    """把 JSONL 协议管道复制到私有 fd，并让 fd 0 指向 /dev/null。

    app.py 里 `_run_adb()` 等子进程没有传 `stdin=`，会继承父进程的 fd 0；
    `adb shell <命令>` 默认把本机 stdin 的字节转发给设备端（`adb shell -n`
    才关闭）。协议直接跑在 fd 0 上时，这些子进程会在执行期间吃掉主进程刚
    写入的请求行，sidecar 完全收不到请求，Electron 只能等到超时。隔离后
    子进程拿到的是 /dev/null，协议字节只留在私有 fd 上。
    """

    global _PROTOCOL_FD
    if _PROTOCOL_FD != 0:
        return
    try:
        protocol_fd = os.dup(0)
    except OSError as exc:
        _log("protocol fd isolation skipped: " + type(exc).__name__)
        return
    # 子进程只允许拿到 0/1/2；协议 fd 绝不能被子进程继承或关闭。
    try:
        os.set_inheritable(protocol_fd, False)
    except OSError:
        pass
    try:
        devnull_fd = os.open(os.devnull, os.O_RDONLY)
    except OSError as exc:
        os.close(protocol_fd)
        _log("protocol fd isolation skipped: " + type(exc).__name__)
        return
    try:
        os.dup2(devnull_fd, 0)
    except OSError as exc:
        os.close(devnull_fd)
        os.close(protocol_fd)
        _log("protocol fd isolation skipped: " + type(exc).__name__)
        return
    os.close(devnull_fd)
    _PROTOCOL_FD = protocol_fd
    _debug(
        "protocol stdin isolated fd0=" + _fd0_state() + " " + _protocol_fd_state()
    )


def _load_app():
    global _APP_MODULE
    with _APP_LOCK:
        if _APP_MODULE is None:
            import app as app_module  # noqa: PLC0415

            _APP_MODULE = app_module
        return _APP_MODULE


def _provider():
    global _PROVIDER
    with _APP_LOCK:
        if _PROVIDER is None:
            provider = _load_app().build_provider()
            # Windows 默认优先 WPD：libimobiledevice/AFC 在目标机上常常枚举不到
            # 设备，而 WPD 能直接看到同一台 iPhone。渲染层随后会用用户保存的
            # 偏好覆盖这里（AFC 优先时仍需手动切回）；Tk 路径不经过本函数。
            if host_platform.system() == "Windows":
                setter = getattr(provider, "set_iphone_channel", None)
                if callable(setter):
                    setter("wpd")
            # Provider 内部的非致命失败（例如 WPD 磁盘列表缓存读失败）接到
            # connection.log；Tk 不安装这个钩子，所以不会多写日志文件。
            install = getattr(_load_app(), "set_diagnostic_logger", None)
            if callable(install):
                install(
                    lambda message: _connection_log(
                        _sanitize_connection_text(message, 200)
                    )
                )
            _PROVIDER = provider
        return _PROVIDER


def _debug(message: str) -> None:
    if os.environ.get("PHONE_MEDIA_SIDECAR_DEBUG") == "1":
        _log(message)


# ---------- 投屏输入往返 ----------
# mirror.input 在后台单飞队列里执行；这里统计从出队到 controller.send 返回的
# 耗时（含排队等待与 adb 往返）。5 秒窗口、最多 300 个样本，逐条明细只在
# PHONE_MEDIA_SIDECAR_DEBUG=1 时写，稳定态只输出窗口汇总。
MIRROR_INPUT_STATS_WINDOW_SECONDS = 5.0
MIRROR_INPUT_STATS_MAX_CMDS = 12


def _mirror_input_command(event: object) -> str:
    """把输入事件压成低基数命令名；绝不带坐标、键入文本或设备信息。"""
    if not isinstance(event, dict):
        return "unknown"
    kind = str(event.get("type") or "unknown")
    if kind == "touch":
        action = str(event.get("action") or "")
        return "touch." + action if action else "touch"
    if kind == "native_scroll":
        phase = str(event.get("phase") or "")
        return "native_scroll." + phase if phase else "native_scroll"
    if kind == "key":
        key = str(event.get("key") or "")
        return "key." + key if key else "key"
    return kind


class MirrorInputMetrics:
    """mirror.input 往返耗时的有界窗口统计，按命令计数。"""

    def __init__(
        self,
        log: Callable[[str], None] = _log,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._log = log
        self._clock = clock
        self._lock = threading.Lock()
        self._seq = 0
        self._started_at = clock()
        self._samples: deque[float] = deque(maxlen=MIRROR_STATS_MAX_SAMPLES)
        self._commands: dict[str, int] = {}
        self._ok = 0
        self._fail = 0
        self._dropped = 0
        self._max_ms = 0.0

    def record(self, command: str, elapsed_ms: float, *, ok: bool = True) -> None:
        value = max(0.0, float(elapsed_ms))
        with self._lock:
            if ok:
                self._ok += 1
            else:
                self._fail += 1
            if command in self._commands or len(self._commands) < MIRROR_INPUT_STATS_MAX_CMDS:
                self._commands[command] = self._commands.get(command, 0) + 1
            else:
                self._commands["other"] = self._commands.get("other", 0) + 1
            self._samples.append(value)
            if value > self._max_ms:
                self._max_ms = value

    def record_drop(self, count: int = 1) -> None:
        with self._lock:
            self._dropped += count

    def maybe_flush(self, *, force: bool = False) -> bool:
        """收口窗口；无样本时不输出空行。"""
        with self._lock:
            now = self._clock()
            if not force and now - self._started_at < MIRROR_INPUT_STATS_WINDOW_SECONDS:
                return False
            if not self._samples and not self._dropped:
                self._started_at = now
                return False
            window_ms = int(round(max(0.0, now - self._started_at) * 1000.0))
            samples = list(self._samples)
            commands = dict(self._commands)
            ok, fail, dropped, max_ms = self._ok, self._fail, self._dropped, self._max_ms
            self._samples.clear()
            self._commands.clear()
            self._ok = self._fail = self._dropped = 0
            self._max_ms = 0.0
            self._started_at = now
            self._seq += 1
            seq = self._seq
        cmd_text = (
            ",".join(
                command + ":" + str(count)
                for command, count in sorted(
                    commands.items(), key=lambda item: (-item[1], item[0])
                )
            )
            or "-"
        )
        self._log(
            "mirror.input stats seq=%d windowMs=%d n=%d ok=%d fail=%d dropped=%d"
            " p50Ms=%.1f p95Ms=%.1f maxMs=%.1f cmds=%s"
            % (
                seq,
                window_ms,
                len(samples),
                ok,
                fail,
                dropped,
                percentile_nearest_rank(samples, 0.5),
                percentile_nearest_rank(samples, 0.95),
                max_ms,
                cmd_text,
            )
        )
        return True


_MIRROR_INPUT_METRICS = MirrorInputMetrics()


# ---------- 连接诊断日志 ----------
# 「iOS 连接不太稳定」需要能事后回看：设备什么时候消失/恢复、idevice_id 多久
# 返回、media.list 在哪一步失败。stderr 日志只有 PHONE_MEDIA_SIDECAR_DEBUG=1
# 才完整、且被 512KB 上限滚动；这里再写一份常开的 connection.log（1MB + 1 份
# 历史）。只记录连接状态、返回码与耗时，不写设备 ID、设备名和媒体文件名。
CONNECTION_LOG_MAX_BYTES = 1024 * 1024
CONNECTION_LOG_HEARTBEAT_SECONDS = 60.0
CONNECTION_LOG_SLOW_MS = 1000.0
# 从 sidecar 模块加载完成起算，用来记录「启动到 ready / 首帧数据」的耗时。
_CONNECTION_STARTED_AT = time.monotonic()
_CONNECTION_LOG_LOCK = threading.Lock()
_CONNECTION_LOG_PATH: Path | None = None
_CONNECTION_LOG_READY = False
_LAST_DEVICES_SIGNATURE: str | None = None
_LAST_DEVICES_LOG_AT = 0.0
_LAST_DEVICES_STATES: dict[str, tuple[str, str]] | None = None
_LAST_ACTIVE_TAG: str | None = None
_LAST_MEDIA_ITEMS: int | None = None
_LAST_ADB_CONFLICT: bool | None = None
_LAST_ADB_TOOL_SIGNATURE: tuple[str | None, str | None] | None = None
_LAST_ADB_ERROR = ""
_DEVICE_ID_PATTERN = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16,}|[0-9A-Fa-f]{40,}")
# adb / hdc 的错误原文形如「device 'a1b2c3d4' not found」「device 68Q0000000000000
# USB Offline」，其中的设备序列号既不是 UDID，也不是 40+ 位十六进制，单靠上面的
# 正则识别不出来。这里按「device 关键字后面的 token」补一层：token 里含数字才当
# 设备标识替换（"device offline" 这类状态词保留原样）。
_DEVICE_CONTEXT_PATTERN = re.compile(
    r"(?<![0-9A-Za-z])device\s+['\"]?([0-9A-Za-z][0-9A-Za-z._:-]{5,63})",
    re.IGNORECASE,
)
_MEDIA_NAME_PATTERN = re.compile(
    r"[^\s/：（）]+\.(?:jpe?g|png|heic|heif|dng|mov|mp4|m4v|avi|mkv|webm|3gp)",
    re.IGNORECASE,
)
# 已发现的设备标识（UDID / Android 序列号 / 鸿蒙序列号）登记表：错误文本里可能
# 不带 "device " 前缀，登记后可以整串替换。按最近使用排序并限制长度，避免长期
# 运行时无限增长；只存标识本身，不写日志。
_KNOWN_DEVICE_IDS: list[str] = []
_KNOWN_DEVICE_IDS_LOCK = threading.Lock()
_KNOWN_DEVICE_ID_LIMIT = 64


def _connection_log_target() -> Path:
    """连接日志路径：环境变量覆盖 > 证据目录 > 系统日志目录。"""
    override = os.environ.get("PMD_CONNECTION_LOG", "").strip()
    if override:
        return Path(override).expanduser()
    artifacts = os.environ.get("PMD_ARTIFACTS_DIR", "").strip()
    if artifacts:
        return Path(artifacts).expanduser() / "logs" / "connection.log"
    home = Path.home()
    if host_platform.system() == "Darwin":
        return home / "Library" / "Logs" / "Phone Media" / "connection.log"
    if host_platform.system() == "Windows":
        base = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(base) / "Phone Media" / "Logs" / "connection.log"
    state = os.environ.get("XDG_STATE_HOME") or str(home / ".local" / "state")
    return Path(state) / "phone-media" / "connection.log"


def connection_log_path() -> Path:
    """连接日志的最终路径（只解析，不创建文件）。"""
    with _CONNECTION_LOG_LOCK:
        path = _CONNECTION_LOG_PATH or _connection_log_target()
    return path


def _connection_log(message: str) -> None:
    """追加一行带时间戳的连接日志，并同步到 stderr（sidecar.log）。"""
    global _CONNECTION_LOG_PATH, _CONNECTION_LOG_READY
    line = time.strftime("%Y-%m-%d %H:%M:%S") + " " + " ".join(str(message).split())
    with _CONNECTION_LOG_LOCK:
        if not _CONNECTION_LOG_READY:
            try:
                target = _connection_log_target()
                target.parent.mkdir(parents=True, exist_ok=True)
                _CONNECTION_LOG_PATH = target
            except OSError:
                # 目录不可写时只保留 stderr，不让诊断影响主流程。
                _CONNECTION_LOG_PATH = None
            _CONNECTION_LOG_READY = True
        path = _CONNECTION_LOG_PATH
        if path is not None:
            try:
                if path.exists() and path.stat().st_size >= CONNECTION_LOG_MAX_BYTES:
                    os.replace(path, path.with_name(path.name + ".1"))
                with path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError:
                pass
    _log(line)


class _RefreshMetrics:
    """按 60 秒窗口汇总刷新耗时；只记耗时，不记设备名或媒体名。"""

    def __init__(
        self,
        name: str,
        slow_ms: float,
        window_seconds: float = 60.0,
        max_samples: int = 512,
    ) -> None:
        self.name = name
        self.slow_ms = slow_ms
        self.window_seconds = window_seconds
        self._samples: deque[float] = deque(maxlen=max_samples)
        self._last_logged_at: float | None = None
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self._samples.clear()
            self._last_logged_at = None

    def record(self, elapsed_ms: float, now: float | None = None) -> str | None:
        """记录一次耗时；满一个窗口返回汇总行，否则返回 None。"""
        current = time.monotonic() if now is None else now
        with self._lock:
            self._samples.append(max(0.0, float(elapsed_ms)))
            if self._last_logged_at is None:
                self._last_logged_at = current
                return None
            if current - self._last_logged_at < self.window_seconds:
                return None
            self._last_logged_at = current
            summary = self._summary_locked()
            self._samples.clear()
            return summary

    def _summary_locked(self) -> str:
        if not self._samples:
            return ""
        values = sorted(self._samples)
        count = len(values)
        average = sum(values) / count
        p95 = values[min(count - 1, int(round((count - 1) * 0.95)))]
        slow = sum(1 for value in values if value >= self.slow_ms)
        return "metrics %s n=%d avgMs=%.0f p95Ms=%.0f maxMs=%.0f slow=%d" % (
            self.name,
            count,
            average,
            p95,
            values[-1],
            slow,
        )


_DEVICES_REFRESH_METRICS = _RefreshMetrics("devices.refresh", CONNECTION_LOG_SLOW_MS)
_MEDIA_REFRESH_METRICS = _RefreshMetrics("media.refresh", 2000.0)
_STARTUP_LOCK = threading.Lock()
_FIRST_DEVICES_LOGGED = False
_FIRST_MEDIA_LOGGED = False


def _log_startup_first(name: str, elapsed_ms: float, detail: str) -> None:
    """首次成功拿到设备/媒体时各写一行启动耗时。"""
    global _FIRST_DEVICES_LOGGED, _FIRST_MEDIA_LOGGED
    with _STARTUP_LOCK:
        if name == "devices":
            if _FIRST_DEVICES_LOGGED:
                return
            _FIRST_DEVICES_LOGGED = True
        elif name == "media":
            if _FIRST_MEDIA_LOGGED:
                return
            _FIRST_MEDIA_LOGGED = True
        else:
            return
    _connection_log("startup first %s ms=%.0f %s" % (name, elapsed_ms, detail))


def _register_device_identifiers(devices: object) -> None:
    """登记本轮发现的设备 ID/序列号，供连接日志脱敏使用。"""
    if not isinstance(devices, list):
        return
    candidates: list[str] = []
    for device in devices:
        if not isinstance(device, dict):
            continue
        identifier = str(device.get("identifier") or "").strip()
        if len(identifier) >= 6 and identifier not in candidates:
            candidates.append(identifier)
        _, _, key_identifier = str(device.get("key") or "").partition(":")
        if len(key_identifier) >= 6 and key_identifier not in candidates:
            candidates.append(key_identifier)
    if not candidates:
        return
    with _KNOWN_DEVICE_IDS_LOCK:
        for candidate in candidates:
            if candidate not in _KNOWN_DEVICE_IDS:
                _KNOWN_DEVICE_IDS.append(candidate)
        overflow = len(_KNOWN_DEVICE_IDS) - _KNOWN_DEVICE_ID_LIMIT
        if overflow > 0:
            del _KNOWN_DEVICE_IDS[:overflow]


def _redact_device_context(match: "re.Match[str]") -> str:
    """只替换看起来像设备标识的 token，保留 offline/not found 等状态词。"""
    token = match.group(1)
    if not any(char.isdigit() for char in token):
        return match.group(0)
    prefix = match.group(0)[: match.start(1) - match.start(0)]
    return prefix + "<device>"


def _sanitize_connection_text(text: object, limit: int = 220) -> str:
    """压平换行，去掉设备 ID 与媒体文件名，限制长度。"""
    flat = " ".join(str(text).split())
    # 先替换已登记的长标识（UDID/序列号可能互为前缀，长的先来）。
    with _KNOWN_DEVICE_IDS_LOCK:
        known = sorted(_KNOWN_DEVICE_IDS, key=len, reverse=True)
    for identifier in known:
        flat = flat.replace(identifier, "<device>")
    flat = _DEVICE_ID_PATTERN.sub("<device>", flat)
    flat = _DEVICE_CONTEXT_PATTERN.sub(_redact_device_context, flat)
    flat = _MEDIA_NAME_PATTERN.sub("<media>", flat)
    return flat[:limit]


def _device_tag(key: object) -> str:
    """设备 key → 「类型#短哈希」，日志里绝不出现完整设备 ID。"""
    text = str(key or "")
    if not text:
        return "none"
    kind, _, identifier = text.partition(":")
    if not identifier:
        return kind or "none"
    return kind + "#" + hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:8]


def _device_state(device: dict) -> str:
    """把设备详情压成稳定的状态词，便于日志里按状态做时间线。"""
    detail = str(device.get("detail") or "").lower()
    if "offline" in detail:
        return "offline"
    if "unauthorized" in detail or "未授权" in detail:
        return "unauthorized"
    if "等待" in detail or "waiting" in detail or "authorizing" in detail:
        return "waiting"
    if "wpd" in detail:
        return "wpd"
    if "已信任" in detail or "trusted" in detail:
        return "trusted"
    if "已连接" in detail or "connected" in detail:
        return "connected"
    return "present"


def _describe_device_states(snapshot: dict) -> str:
    """输出 kind:state 摘要；同类型多台时附短哈希，绝不写完整设备 ID。"""
    devices = snapshot.get("devices")
    if not isinstance(devices, list):
        devices = []
    kinds: dict[str, int] = {}
    for device in devices:
        kind = str((device or {}).get("kind") or "")
        if kind:
            kinds[kind] = kinds.get(kind, 0) + 1
    parts: list[str] = []
    for device in devices:
        if not isinstance(device, dict):
            continue
        kind = str(device.get("kind") or "")
        tag = kind if kinds.get(kind, 0) <= 1 else _device_tag(device.get("key"))
        parts.append("%s:%s" % (tag, _device_state(device)))
    return "states=" + (",".join(parts) if parts else "none")


def _describe_devices(snapshot: dict) -> str:
    devices = snapshot.get("devices")
    if not isinstance(devices, list):
        devices = []
    counts = {"iphone": 0, "android": 0, "harmony": 0, "wpd": 0}
    for device in devices:
        kind = str((device or {}).get("kind") or "")
        if kind in counts:
            counts[kind] += 1
    kinds = " ".join(
        "%s=%d" % (kind, count) for kind, count in counts.items() if count
    )
    return "total=%d %s %s active=%s" % (
        len(devices),
        kinds or "kinds=none",
        _describe_device_states(snapshot),
        _device_tag(snapshot.get("activeKey")),
    )


def _devices_state_map(snapshot: dict) -> dict[str, tuple[str, str]]:
    """设备 key → (kind, state)，只用于检测上下线与状态变化。"""
    devices = snapshot.get("devices")
    if not isinstance(devices, list):
        devices = []
    states: dict[str, tuple[str, str]] = {}
    for device in devices:
        if not isinstance(device, dict):
            continue
        key = str(device.get("key") or "")
        if not key:
            key = "unknown:" + _device_tag(device.get("kind"))
        states[key] = (str(device.get("kind") or "unknown"), _device_state(device))
    return states


def _log_device_transitions(states: dict[str, tuple[str, str]]) -> None:
    """设备上线、下线或状态变化时各写一行（首次快照不写，避免启动噪音）。"""
    global _LAST_DEVICES_STATES
    previous = _LAST_DEVICES_STATES
    _LAST_DEVICES_STATES = states
    if previous is None:
        return
    for key, (kind, state) in states.items():
        tag = _device_tag(key)
        if key not in previous:
            _connection_log("device online kind=%s tag=%s state=%s" % (kind, tag, state))
            continue
        old_kind, old_state = previous[key]
        if old_state != state:
            _connection_log(
                "device state kind=%s tag=%s old=%s new=%s"
                % (old_kind, tag, old_state, state)
            )
    for key, (kind, state) in previous.items():
        if key not in states:
            _connection_log(
                "device offline kind=%s tag=%s last=%s" % (kind, _device_tag(key), state)
            )


def _log_active_transition(active_key: object) -> None:
    """当前设备变化时写 from/to；调用方负责保证前后顺序。"""
    global _LAST_ACTIVE_TAG
    active_tag = _device_tag(active_key)
    if _LAST_ACTIVE_TAG is not None and active_tag != _LAST_ACTIVE_TAG:
        _connection_log(
            "devices active from=%s to=%s" % (_LAST_ACTIVE_TAG, active_tag)
        )
    _LAST_ACTIVE_TAG = active_tag


def _adb_diagnostics(provider: object) -> dict | None:
    """读取 Provider 的 ADB 诊断；旧 Provider/测试替身没有该方法时返回 None。"""
    getter = getattr(provider, "adb_diagnostics", None)
    if not callable(getter):
        return None
    try:
        diagnostics = getter()
    except Exception:  # noqa: BLE001 - 诊断失败不影响设备发现
        return None
    return diagnostics if isinstance(diagnostics, dict) else None


def _adb_probe_summary(diagnostics: dict | None) -> str:
    """拼一行不含 stderr 明文的结构化摘要，附在 devices 慢轮询日志后。"""
    if not diagnostics:
        return ""
    probe_ms = diagnostics.get("adbLastProbeMs")
    returncode = diagnostics.get("adbLastReturncode")
    client = diagnostics.get("adbClientVersion") or "-"
    build = diagnostics.get("adbBuildVersion") or "-"
    server = diagnostics.get("adbServerVersion") or "-"
    conflict = "yes" if diagnostics.get("adbConflict") else "no"
    parts = [
        "adb=probeMs=%s" % ("-" if probe_ms is None else "%.0f" % float(probe_ms)),
        "rc=%s" % ("-" if returncode is None else returncode),
        "client=%s" % client,
        "build=%s" % build,
        "server=%s" % server,
        "conflict=%s" % conflict,
    ]
    error = diagnostics.get("adbLastError")
    if isinstance(error, str) and error.strip():
        parts.append("error=" + _sanitize_connection_text(error)[:240])
    return " ".join(parts)


def _public_adb_diagnostics(diagnostics: dict | None) -> dict | None:
    """只把可展示字段交给渲染层；原始 stderr/路径留在连接日志侧。"""
    if not diagnostics:
        return None
    client = diagnostics.get("adbClientVersion")
    server = diagnostics.get("adbServerVersion")
    last_error = diagnostics.get("adbLastError")
    message = diagnostics.get("adbConflictMessage")
    probe_ms = diagnostics.get("adbLastProbeMs")
    return {
        "adbConflict": bool(diagnostics.get("adbConflict")),
        "adbConflictMessage": (
            message[:400] if isinstance(message, str) and message else None
        ),
        "adbClientVersion": client if isinstance(client, str) and client else None,
        "adbServerVersion": server if isinstance(server, str) and server else None,
        "lastProbeMs": (
            float(probe_ms)
            if isinstance(probe_ms, (int, float)) and probe_ms > 0
            else None
        ),
        "lastError": (
            _sanitize_connection_text(last_error)[:400]
            if isinstance(last_error, str) and last_error
            else None
        ),
    }


def _log_adb_tool_and_conflict(diagnostics: dict | None) -> None:
    """ADB 版本/冲突变化各写一行；正常轮询不重复刷屏。"""
    global _LAST_ADB_CONFLICT, _LAST_ADB_TOOL_SIGNATURE, _LAST_ADB_ERROR
    if not diagnostics:
        return
    client = diagnostics.get("adbClientVersion")
    build = diagnostics.get("adbBuildVersion")
    signature = (
        client if isinstance(client, str) and client else None,
        build if isinstance(build, str) and build else None,
    )
    if signature != (None, None) and signature != _LAST_ADB_TOOL_SIGNATURE:
        _connection_log(
            "adb tool client=%s build=%s probe=devices"
            % (signature[0] or "-", signature[1] or "-")
        )
        _LAST_ADB_TOOL_SIGNATURE = signature
    conflict = bool(diagnostics.get("adbConflict"))
    if conflict and _LAST_ADB_CONFLICT is not True:
        stderr = diagnostics.get("adbLastStderr")
        detail = (
            _sanitize_connection_text(stderr)[-400:]
            if isinstance(stderr, str) and stderr.strip()
            else "-"
        )
        _connection_log(
            "adb conflict client=%s server=%s action=hint stderr=%s"
            % (
                diagnostics.get("adbClientVersion") or "-",
                diagnostics.get("adbServerVersion") or "-",
                detail,
            )
        )
    elif not conflict and _LAST_ADB_CONFLICT is True:
        _connection_log("adb conflict cleared")
    _LAST_ADB_CONFLICT = conflict

    error = diagnostics.get("adbLastError")
    error_text = (
        _sanitize_connection_text(error)[:300]
        if isinstance(error, str) and error.strip()
        else ""
    )
    if error_text and error_text != _LAST_ADB_ERROR:
        _connection_log("adb probe error=" + error_text)
    _LAST_ADB_ERROR = error_text


def _log_devices_snapshot(
    snapshot: dict,
    elapsed_ms: float,
    error: str | None = None,
    now: float | None = None,
    *,
    probe_ms: float | None = None,
    snapshot_ms: float | None = None,
    adb_summary: str | None = None,
) -> None:
    """设备变化/60 秒心跳/慢轮询/出错时写一行；其余轮询不写。"""
    global _LAST_DEVICES_SIGNATURE, _LAST_DEVICES_LOG_AT
    current = time.monotonic() if now is None else now
    signature = _describe_devices(snapshot)
    changed = signature != _LAST_DEVICES_SIGNATURE
    heartbeat = current - _LAST_DEVICES_LOG_AT >= CONNECTION_LOG_HEARTBEAT_SECONDS
    slow = elapsed_ms >= CONNECTION_LOG_SLOW_MS
    if not (changed or heartbeat or error or slow):
        return
    _LAST_DEVICES_SIGNATURE = signature
    _LAST_DEVICES_LOG_AT = current
    suffix = "" if not error else " error=" + _sanitize_connection_text(error)
    if adb_summary:
        cleaned_adb = adb_summary.strip()
        if cleaned_adb:
            suffix = suffix + " " + cleaned_adb
    state = "changed" if changed else ("slow" if slow else "steady")
    timing = ""
    if probe_ms is not None and snapshot_ms is not None:
        timing = " probeMs=%.0f snapshotMs=%.0f" % (probe_ms, snapshot_ms)
    _connection_log(
        "devices %s ms=%.0f%s %s%s"
        % (state, elapsed_ms, timing, signature, suffix)
    )
    _log_device_transitions(_devices_state_map(snapshot))
    _log_active_transition(snapshot.get("activeKey"))


def _install_connection_diagnostics() -> None:
    """把 AFC 子进程探测的失败/变慢记录接进连接日志。"""
    try:
        import afc_backend  # noqa: PLC0415

        afc_backend.set_diagnostic_logger(
            lambda message: _connection_log("afc " + message)
        )
    except Exception as exc:  # noqa: BLE001
        _log("afc diagnostics unavailable: " + type(exc).__name__)


def _log_connection_start() -> None:
    _connection_log(
        "sidecar start protocol=%d python=%s platform=%s pid=%d ppid=%d log=%s"
        % (
            SIDECAR_PROTOCOL,
            host_platform.python_version(),
            host_platform.system() + "-" + host_platform.release(),
            os.getpid(),
            os.getppid(),
            connection_log_path(),
        )
    )


def _write_frame(payload: dict) -> None:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _WRITE_LOCK:
        try:
            sys.stdout.write(data)
            sys.stdout.flush()
        except (BrokenPipeError, OSError) as exc:
            _log("write_frame failed: " + type(exc).__name__)
            _STOP.set()


def _ok(request_id: int, result: object) -> None:
    _write_frame({"id": request_id, "result": result})


def _fail(request_id: int, message: str, code: str = "backend_error") -> None:
    _write_frame({"id": request_id, "error": {"code": code, "message": message}})


def _device_kind(kind: str) -> str:
    if kind in {"iphone", "android", "harmony", "wpd"}:
        return kind
    return "unsupported"


def _media_kind(item) -> str:
    kind = getattr(item, "kind", "")
    if kind in {"image", "video"}:
        return kind
    return "other"


def _media_payload(item) -> dict:
    created_at = getattr(item, "created_at", None)
    payload = {
        "id": str(item.id),
        "filename": str(item.filename),
        "kind": _media_kind(item),
        "createdAt": created_at.isoformat() if created_at is not None else "",
        "size": int(getattr(item, "size", 0) or 0),
        "width": getattr(item, "width", None),
        "height": getattr(item, "height", None),
        "duration": getattr(item, "duration", None),
    }
    # 鸿蒙文件名里的拍摄时间不会随覆盖更新，单独透传源文件版本。
    modified = getattr(item, "modified_at", None)
    if str(item.id).startswith("harmony:") and modified is not None:
        payload["sourceModifiedAt"] = modified
    return payload


def _device_payload(device) -> dict:
    return {
        "key": str(device.key),
        "kind": _device_kind(str(device.kind)),
        "identifier": str(device.identifier),
        "name": str(device.name),
        "detail": str(device.detail),
    }


def _lookup_item(item_id) -> object:
    if not isinstance(item_id, str) or not item_id:
        raise RuntimeError("媒体参数不正确。")
    with _ITEMS_LOCK:
        item = _ITEMS.get(item_id)
    if item is None:
        raise RuntimeError("当前列表已刷新，请重新选择媒体。")
    return item


def _clamp_thumbnail_size(params: dict) -> tuple[int, int]:
    try:
        width = int(params.get("width", THUMBNAIL_MIN_SIZE[0]))
        height = int(params.get("height", THUMBNAIL_MIN_SIZE[1]))
    except (TypeError, ValueError) as exc:
        raise RuntimeError("缩略图尺寸参数不正确。") from exc
    width = min(THUMBNAIL_MAX_SIZE[0], max(THUMBNAIL_MIN_SIZE[0], width))
    height = min(THUMBNAIL_MAX_SIZE[1], max(THUMBNAIL_MIN_SIZE[1], height))
    return width, height


def _release_preview_entry(entry: dict) -> None:
    target = entry.get("path")
    if entry.get("cleanup") and isinstance(target, Path):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    provider = _PROVIDER
    source = entry.get("source")
    if provider is not None and isinstance(source, Path):
        try:
            provider.release_preview_file(source)
        except Exception:
            pass


def _register_preview(entry: dict) -> None:
    with _PREVIEWS_LOCK:
        while len(_PREVIEWS) >= MAX_PREVIEWS:
            oldest_token = next(iter(_PREVIEWS))
            _release_preview_entry(_PREVIEWS.pop(oldest_token))
        _PREVIEWS[entry["token"]] = entry


def _release_recording_entry(entry: dict) -> None:
    target = entry.get("path")
    if isinstance(target, Path):
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass


def _register_recording(info: dict) -> dict:
    token = str(info.get("token") or "")
    raw_path = info.get("path")
    if not token or not isinstance(raw_path, (str, Path)):
        raise RuntimeError("录屏文件尚未就绪。")
    target = Path(raw_path)
    entry = {
        "token": token,
        "path": target,
        "size": max(0, int(info.get("size") or 0)),
        "durationMs": max(0, int(info.get("durationMs") or 0)),
        "width": info.get("width"),
        "height": info.get("height"),
        "autoStopReason": info.get("autoStopReason"),
    }
    with _RECORDINGS_LOCK:
        if token in _RECORDINGS:
            return dict(_RECORDINGS[token])
        while len(_RECORDINGS) >= MAX_RECORDINGS:
            oldest_token = next(iter(_RECORDINGS))
            _release_recording_entry(_RECORDINGS.pop(oldest_token))
        _RECORDINGS[token] = entry
    return dict(entry)


def _clear_all_recordings() -> None:
    with _RECORDINGS_LOCK:
        entries = list(_RECORDINGS.values())
        _RECORDINGS.clear()
    for entry in entries:
        _release_recording_entry(entry)
    try:
        if RECORDING_DIR.is_dir():
            for leftover in RECORDING_DIR.glob("*.mp4"):
                leftover.unlink(missing_ok=True)
    except OSError:
        pass


def _preview_source_key(source: Path) -> str | None:
    try:
        stat = source.stat()
        resolved = str(source.resolve())
    except OSError:
        return None
    # 路径 + 大小 + 设备/inode：Harmony 等固定路径重新拉取后通过 os.replace
    # 换入新文件，inode 会变化；仅用路径+大小会把同大小新内容误命中旧缓存。
    value = (
        f"v2\0{resolved}\0{stat.st_size}\0"
        f"{getattr(stat, 'st_dev', 0)}\0{getattr(stat, 'st_ino', 0)}"
    ).encode("utf-8")
    return hashlib.sha256(value).hexdigest()[:32]


def _prune_encoded_previews() -> None:
    now = time.time()
    try:
        for stale_part in PREVIEW_ENCODED_DIR.glob("*.part"):
            try:
                if now - stale_part.stat().st_mtime > 60:
                    stale_part.unlink(missing_ok=True)
            except OSError:
                pass
        files = [path for path in PREVIEW_ENCODED_DIR.glob("*.jpg") if path.is_file()]
    except OSError:
        return
    entries: list[tuple[int, int, Path]] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            continue
        if now - stat.st_mtime > MAX_ENCODED_PREVIEW_AGE_SECONDS:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            _PREVIEW_ENCODED_META.pop(path.stem, None)
            continue
        entries.append((stat.st_mtime_ns, stat.st_size, path))
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    kept = 0
    kept_bytes = 0
    for _mtime, size, path in entries:
        if kept < MAX_ENCODED_PREVIEWS and kept_bytes + size <= MAX_ENCODED_PREVIEW_BYTES:
            kept += 1
            kept_bytes += size
            continue
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        _PREVIEW_ENCODED_META.pop(path.stem, None)


def _restrict_preview_mode(path: Path, mode: int) -> None:
    if os.name == "nt":
        return
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _link_cached_preview(cached: Path, target: Path) -> tuple[int, int] | None:
    if not cached.is_file():
        _PREVIEW_ENCODED_META.pop(cached.stem, None)
        return None
    key = cached.stem
    dimensions: tuple[int, int] | None = None
    try:
        stat = cached.stat()
        if stat.st_size < 4:
            raise OSError("truncated preview cache")
        with cached.open("rb") as source:
            header = source.read(3)
            source.seek(stat.st_size - 2)
            trailer = source.read(2)
        if header != b"\xff\xd8\xff" or trailer != b"\xff\xd9":
            raise OSError("invalid preview cache")
        meta = _PREVIEW_ENCODED_META.get(key)
        if meta is not None and len(meta) == 3:
            width, height, expected_size = meta
            if expected_size != stat.st_size:
                raise OSError("preview cache size mismatch")
            dimensions = (int(width), int(height))
            if dimensions[0] <= 0 or dimensions[1] <= 0:
                raise OSError("invalid preview dimensions")
        else:
            from PIL import Image  # noqa: PLC0415

            with Image.open(cached) as image:
                if image.format != "JPEG":
                    raise OSError("not a JPEG preview")
                image.load()
                dimensions = image.size
            if dimensions[0] <= 0 or dimensions[1] <= 0:
                raise OSError("invalid preview dimensions")
            _PREVIEW_ENCODED_META[key] = (
                dimensions[0],
                dimensions[1],
                stat.st_size,
            )
    except Exception:  # noqa: BLE001 - 损坏/截断缓存删除后重新编码
        try:
            cached.unlink(missing_ok=True)
        except OSError:
            pass
        _PREVIEW_ENCODED_META.pop(key, None)
        return None
    try:
        target.unlink(missing_ok=True)
        try:
            os.link(cached, target)
        except OSError:
            target.write_bytes(cached.read_bytes())
        _restrict_preview_mode(target, 0o600)
        os.utime(cached, None)
    except OSError:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return dimensions


def _cache_encoded_preview(target: Path, cached: Path, key: str, dimensions: tuple[int, int]) -> None:
    try:
        PREVIEW_ENCODED_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            try:
                os.chmod(PREVIEW_ENCODED_DIR, 0o700)
            except OSError:
                pass
        temporary = cached.with_name(f"{key}.{secrets.token_hex(4)}.part")
        try:
            try:
                os.link(target, temporary)
            except OSError:
                shutil.copyfile(target, temporary)
            _restrict_preview_mode(temporary, 0o600)
            os.replace(temporary, cached)
            _restrict_preview_mode(cached, 0o600)
            cached_size = cached.stat().st_size
        finally:
            temporary.unlink(missing_ok=True)
        _PREVIEW_ENCODED_META[key] = (dimensions[0], dimensions[1], cached_size)
        _prune_encoded_previews()
    except OSError:
        pass


def _write_preview_jpeg(source: Path, token: str) -> tuple[Path, int, int]:
    from PIL import Image, ImageOps  # noqa: PLC0415

    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    _restrict_preview_mode(PREVIEW_DIR, 0o700)
    target = PREVIEW_DIR / (token + ".jpg")
    cache_key = _preview_source_key(source)
    if cache_key is not None:
        cached = PREVIEW_ENCODED_DIR / f"{cache_key}.jpg"
        with _PREVIEW_ENCODED_LOCK:
            hit = _link_cached_preview(cached, target)
        if hit is not None:
            return target, hit[0], hit[1]
    try:
        with Image.open(source) as image:
            oriented = ImageOps.exif_transpose(image)
            oriented.thumbnail(
                (PREVIEW_MAX_SIDE, PREVIEW_MAX_SIDE), Image.Resampling.LANCZOS
            )
            if oriented.mode not in {"RGB", "L"}:
                oriented = oriented.convert("RGB")
            oriented.save(
                target, "JPEG", quality=PREVIEW_JPEG_QUALITY, optimize=True
            )
            width, height = oriented.width, oriented.height
        _restrict_preview_mode(target, 0o600)
    except Exception:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        if cache_key is not None:
            with _PREVIEW_ENCODED_LOCK:
                _PREVIEW_ENCODED_META.pop(cache_key, None)
        raise
    if cache_key is not None:
        cached = PREVIEW_ENCODED_DIR / f"{cache_key}.jpg"
        with _PREVIEW_ENCODED_LOCK:
            _cache_encoded_preview(target, cached, cache_key, (width, height))
    return target, width, height


def _video_mime(source: Path) -> str:
    suffix = source.suffix.lower()
    return {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".mov": "video/quicktime",
        ".webm": "video/webm",
        ".mkv": "video/x-matroska",
    }.get(suffix, "video/mp4")


# ---------- 方法实现 ----------

def handle_ping(params: dict) -> dict:
    return {
        "ok": True,
        "protocol": SIDECAR_PROTOCOL,
        "appVersion": str(getattr(_load_app(), "APP_VERSION", "")),
        "python": host_platform.python_version(),
    }


def _devices_snapshot() -> dict:
    provider = _provider()
    active_key = provider.active_device_key()
    devices = provider.connected_devices()
    if active_key is None and devices:
        provider.select_device(devices[0].key)
        # 自动选择首台设备同样是一次设备切换；正在进行的旧设备扫描必须作废，
        # 上一台设备（或另一条通道）的列表缓存与缩略图查找表也不能再命中。
        _bump_media_device_epoch()
        _invalidate_media_cache()
        _connection_log(
            "devices auto-select active=" + _device_tag(devices[0].key)
        )
        active_key = provider.active_device_key()
    payload = [_device_payload(device) for device in devices]
    # 把真实标识登记给连接日志脱敏用（设备掉线后错误原文里仍可能出现它）。
    _register_device_identifiers(payload)
    diagnostics = _adb_diagnostics(provider)
    _log_adb_tool_and_conflict(diagnostics)
    snapshot = {
        "devices": payload,
        "activeKey": active_key,
    }
    public_diagnostics = _public_adb_diagnostics(diagnostics)
    if public_diagnostics is not None:
        snapshot["diagnostics"] = public_diagnostics
    return snapshot


def handle_devices_refresh(params: dict) -> dict:
    provider = _provider()
    started = time.monotonic()
    error: str | None = None
    probe_started = time.monotonic()
    try:
        provider.device_connected()
    except Exception as exc:
        error = type(exc).__name__ + ": " + _sanitize_connection_text(exc)
        _log("device_connected failed: " + type(exc).__name__)
    probe_ms = (time.monotonic() - probe_started) * 1000
    snapshot_started = time.monotonic()
    try:
        snapshot = _devices_snapshot()
    except Exception as exc:
        # 发现/选择设备可能因为驱动、权限或设备拔出失败；写一行脱敏诊断再
        # 原样抛出，渲染层照旧显示错误，不能静默变成空设备列表。
        _connection_log(
            "devices snapshot failed type=%s ms=%.0f error=%s"
            % (
                type(exc).__name__,
                (time.monotonic() - snapshot_started) * 1000,
                _sanitize_connection_text(exc),
            )
        )
        raise
    active_key = snapshot.get("activeKey")
    if params.get("probeMedia") is True and isinstance(active_key, str) and active_key.startswith("harmony:"):
        # 设备轮询比空闲时的列表轮询更频繁。只传变化信号，不暴露相册名或路径。
        probe_epoch = _media_device_epoch()
        cached = _media_cache_lookup_device(active_key)
        poll = getattr(getattr(provider, "active", None), "poll_media_revision", None)
        if cached and callable(poll) and not _media_rebuild_active():
            revision = poll()
            if provider.active_device_key() != active_key or _media_device_epoch() != probe_epoch:
                snapshot = _devices_snapshot()
            elif (revision and revision != cached.get("revision")) or cached.get("pendingChange"):
                snapshot["mediaChanged"] = True
    snapshot_ms = (time.monotonic() - snapshot_started) * 1000
    elapsed_ms = (time.monotonic() - started) * 1000
    metrics_line = _DEVICES_REFRESH_METRICS.record(elapsed_ms)
    if metrics_line:
        _connection_log(metrics_line)
    diagnostics = _adb_diagnostics(provider)
    _log_devices_snapshot(
        snapshot,
        elapsed_ms,
        error=error,
        probe_ms=probe_ms,
        snapshot_ms=snapshot_ms,
        adb_summary=_adb_probe_summary(diagnostics),
    )
    devices = snapshot.get("devices")
    if error is None and isinstance(devices, list) and devices:
        _log_startup_first(
            "devices",
            (time.monotonic() - _CONNECTION_STARTED_AT) * 1000,
            "total=%d" % len(devices),
        )
    return snapshot


def handle_set_iphone_channel(params: dict) -> dict:
    global _WPD_FALLBACK_ALLOWED
    channel = params.get("channel")
    if channel not in ("wpd", "afc"):
        raise RuntimeError("iPhone 连接通道参数不正确。")
    if host_platform.system() != "Windows":
        # 连接通道只在 Windows 上存在（macOS/Linux 走 libimobiledevice AFC）；
        # 与设置页隐藏该行的行为一致，这里如实返回不支持而不是假装生效。
        return {"channel": channel, "supported": False}
    provider = _provider()
    setter = getattr(provider, "set_iphone_channel", None)
    if not callable(setter):
        # 非 Windows Provider（macOS/Linux）没有这条通道，按 no-op 处理。
        return {"channel": channel, "supported": False}
    _close_ios_clipboard_control()
    setter(channel)
    # 通道优先级变了：旧设备 key 的缓存可能对应另一条通道，代次与列表缓存
    # 都必须失效，下一轮 devices.refresh 会重新发现并按新优先级选设备。
    _bump_media_device_epoch()
    _invalidate_media_cache()
    if channel == "wpd":
        # 用户显式重新选择 WPD = 新的用户意图，重新允许一次自动回退。
        with _WPD_FALLBACK_LOCK:
            _WPD_FALLBACK_ALLOWED = True
    _connection_log("iphone channel set " + channel)
    return {"channel": channel, "supported": True}


def handle_devices_select(params: dict) -> dict:
    key = params.get("key")
    if not isinstance(key, str) or not key:
        raise RuntimeError("设备参数不正确。")
    _ANDROID_MCP.interrupt()
    _stop_clipboard_watch()
    _close_ios_clipboard_control()
    select_started = time.monotonic()
    _connection_log("devices.select request target=" + _device_tag(key))
    provider = _provider()
    previous_active = provider.active_device_key()
    if not provider.select_device(key):
        _connection_log("devices.select failed target=" + _device_tag(key))
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    # 先递增代次再清缓存：即使一次旧扫描恰好在两步之间结束，它也会在写缓存
    # 前发现代次变化而放弃；切设备后上一台设备的媒体列表与指纹都不再适用。
    _bump_media_device_epoch()
    _invalidate_media_cache()
    snapshot = _devices_snapshot()
    if snapshot["activeKey"] != key:
        _connection_log(
            "devices.select mismatch target=%s active=%s"
            % (_device_tag(key), _device_tag(snapshot.get("activeKey")))
        )
        raise RuntimeError("切换设备失败，请重试。")
    if snapshot.get("activeKey") != previous_active:
        _log_active_transition(snapshot.get("activeKey"))
    _connection_log(
        "devices.select ok active=%s ms=%.0f %s"
        % (
            _device_tag(key),
            (time.monotonic() - select_started) * 1000,
            _describe_devices(snapshot),
        )
    )
    return snapshot


def _store_items(
    items: list,
    device_key: str | None = None,
    device_epoch: int | None = None,
) -> None:
    # 带 device_key/device_epoch 时只在它仍是当前设备的情况下更新缩略图
    # 查找表。旧设备的慢响应即使晚到，也不能把新设备已经装好的 _ITEMS
    # 覆盖回去；epoch 同时拦住 A→B→A 这种 key 又变回原值的竞态。
    with _MEDIA_DEVICE_EPOCH_LOCK:
        if device_key is not None and device_key != _active_device_key():
            return
        if device_epoch is not None and device_epoch != _MEDIA_DEVICE_EPOCH:
            return
        with _ITEMS_LOCK:
            _ITEMS.clear()
            _ITEMS.update({str(item.id): item for item in items})


def _probe_media_revision(provider: object) -> str | None:
    probe = getattr(provider, "media_revision", None)
    if not callable(probe):
        return None
    try:
        revision = probe()
    except Exception as exc:  # noqa: BLE001
        _log("media revision probe failed: " + type(exc).__name__)
        return None
    return revision if isinstance(revision, str) and revision else None


def _invalidate_media_cache() -> None:
    global _MEDIA_CACHE
    with _MEDIA_CACHE_LOCK:
        _MEDIA_CACHE = None
    # 缩略图查找表也属于设备级状态；切设备后旧设备 id 不应继续命中。
    with _ITEMS_LOCK:
        _ITEMS.clear()
    # 新设备（或切回原设备）重新允许用磁盘列表做首屏；失败计数与在飞标记
    # 也一并清掉，避免上一次设备读盘失败的记录影响新设备。
    with _MEDIA_BOOTSTRAP_LOCK:
        _MEDIA_BOOTSTRAP_ATTEMPTED.clear()
        _MEDIA_BOOTSTRAP_INFLIGHT.clear()
        _MEDIA_BOOTSTRAP_FAILURES.clear()


def _bootstrap_media_cache(provider: object, active_key: str | None) -> None:
    """先用磁盘上上一次成功的列表渲染首屏，避免冷启动阻塞整库枚举。

    只有 WPD（Windows 上的 iPhone）通道提供 load_cached_media()：重新建立
    WPD 会话要 30–200 秒整库枚举，而磁盘列表通常已经在。写入缓存时把
    fullAt 置 0，15 秒兜底会立即在后台核对，拿到新内容后替换，因此界面不会
    停在旧列表；核对失败时仍可保留这份列表继续浏览。
    """
    global _MEDIA_CACHE
    if active_key is None:
        return
    loader = getattr(provider, "load_cached_media", None)
    if not callable(loader):
        return
    if _media_cache_lookup_device(active_key) is not None:
        return
    # 状态登记在锁内、读盘在锁外：读盘可能被慢盘或杀毒扫描拖到几十毫秒以上，
    # 不能占着 _MEDIA_BOOTSTRAP_LOCK 让 devices.refresh 和其它媒体请求排队。
    with _MEDIA_BOOTSTRAP_LOCK:
        if active_key in _MEDIA_BOOTSTRAP_ATTEMPTED:
            return
        if active_key in _MEDIA_BOOTSTRAP_INFLIGHT:
            # 另一个请求正在读同一台设备的磁盘列表：这次先走缓存/整库路径，
            # 不重复读盘，也不阻塞等待。
            return
        _MEDIA_BOOTSTRAP_INFLIGHT.add(active_key)
        # 读盘期间用户可能切设备：先记下代次，写缓存前复核。
        epoch = _media_device_epoch()
    try:
        items = list(loader())
    except Exception as exc:  # noqa: BLE001
        with _MEDIA_BOOTSTRAP_LOCK:
            _MEDIA_BOOTSTRAP_INFLIGHT.discard(active_key)
            failures = _MEDIA_BOOTSTRAP_FAILURES.get(active_key, 0) + 1
            _MEDIA_BOOTSTRAP_FAILURES[active_key] = failures
            if failures >= _MEDIA_BOOTSTRAP_MAX_ATTEMPTS:
                # 连续失败到上限：不再每 3 秒轮询都去碰同一个坏文件，
                # 本次设备生命周期内放弃磁盘首屏。
                _MEDIA_BOOTSTRAP_ATTEMPTED.add(active_key)
        _log(
            "media disk cache read failed: %s attempt=%d"
            % (type(exc).__name__, failures)
        )
        return
    # 读盘成功（含空缓存）后才登记 attempted：失败允许下一次轮询再试一次，
    # 但空列表也算成功——再读还是空，只会白费 I/O。
    with _MEDIA_BOOTSTRAP_LOCK:
        _MEDIA_BOOTSTRAP_INFLIGHT.discard(active_key)
        _MEDIA_BOOTSTRAP_FAILURES.pop(active_key, None)
        _MEDIA_BOOTSTRAP_ATTEMPTED.add(active_key)
    if not items:
        return
    # loader 读的是 provider 当前设备的缓存；读盘期间切了设备就丢弃，绝不能
    # 挂到旧 key 下（渲染层只按 deviceKey 取列表，不校验条目归属）。
    active_key_of = getattr(provider, "active_device_key", None)
    if callable(active_key_of) and active_key_of() != active_key:
        _log("media disk cache discarded: device changed")
        return
    payload = [_media_payload(item) for item in items]
    with _MEDIA_CACHE_LOCK:
        if _MEDIA_CACHE is not None:
            return
        current_epoch = _media_device_epoch()
        if current_epoch != epoch:
            _log("media disk cache discarded: device epoch changed")
            return
        _MEDIA_CACHE = {
            "deviceKey": active_key,
            "revision": None,
            "fullAt": 0.0,
            "scannedAt": None,  # 磁盘列表不冒充本次进程已完成扫描。
            "items": items,
            "payload": payload,
        }
    _store_items(items, active_key, current_epoch)
    _log("media list restored from disk cache items=%d" % len(items))


def _media_device_epoch() -> int:
    with _MEDIA_DEVICE_EPOCH_LOCK:
        return _MEDIA_DEVICE_EPOCH


def _bump_media_device_epoch() -> None:
    global _MEDIA_DEVICE_EPOCH
    # 与整库查询的缓存提交通道共用 _MEDIA_CACHE_LOCK：提交方在锁内复核
    # key/epoch 后写缓存，切换方必须等它写完再递增；否则两者交错时，旧设备
    # 的扫描结果可能在失效之后又写回缓存。
    with _MEDIA_CACHE_LOCK:
        with _MEDIA_DEVICE_EPOCH_LOCK:
            _MEDIA_DEVICE_EPOCH += 1


def _media_cache_lookup(
    active_key: str | None,
    revision: str | None,
) -> dict | None:
    """取当前设备可用的缓存条目（不检查兜底期限）。

    指纹是判断「列表有没有变」的唯一便宜手段，但不是所有通道都提供：
    WPD / 非 macOS AFC 无轻量指纹（WPD 约 6.5 秒），探测失败也会得到 None。
    这类情况不能按「无缓存」处理——否则 3 秒轮询每次都要排队做一次整库
    查询，45 秒客户端超时后重试还会继续堆在锁后面（实测单次等 218 秒）。
    因此 revision 为 None 时只按 deviceKey 复用缓存，由 15 秒兜底在后台
    重新核对；最多让界面晚 15 秒看到新内容，但轮询不再被扫描拖住。
    """
    if active_key is None:
        return None
    with _MEDIA_CACHE_LOCK:
        cached = _MEDIA_CACHE
    if not isinstance(cached, dict) or cached.get("deviceKey") != active_key:
        return None
    if revision is None:
        return cached
    if cached.get("revision") == revision:
        return cached
    return None


def _media_cache_lookup_device(active_key: str | None) -> dict | None:
    """只按设备 key 取缓存（不看指纹），用于整库查询在飞时的快速返回。"""
    if active_key is None:
        return None
    with _MEDIA_CACHE_LOCK:
        cached = _MEDIA_CACHE
    if isinstance(cached, dict) and cached.get("deviceKey") == active_key:
        return cached
    return None


def _media_list_response(active_key: str | None, cached: dict) -> dict:
    # 缓存条目和响应必须是同一台设备；否则宁可报错让渲染层重试，也不能把
    # A 设备的 items 挂在 B 设备的 deviceKey 下返回。
    if cached.get("deviceKey") != active_key:
        raise RuntimeError("媒体列表设备不一致，请重新刷新。")
    items = cached.get("items") or []
    _store_items(items, active_key, _media_device_epoch())
    with _MEDIA_CACHE_LOCK:
        if _MEDIA_CACHE is cached:
            cached.pop("pendingChange", None)
    return {
        "deviceKey": active_key,
        "items": cached.get("payload") or [],
        "refreshedAt": int(time.time() * 1000),
        "scannedAt": cached.get("scannedAt"),
    }


def _media_rebuild_active() -> bool:
    with _MEDIA_STATE_LOCK:
        return _MEDIA_REBUILD_ACTIVE


def _set_media_rebuild_active(active: bool) -> None:
    global _MEDIA_REBUILD_ACTIVE
    with _MEDIA_STATE_LOCK:
        _MEDIA_REBUILD_ACTIVE = active


def _cache_is_fresh(cached: dict) -> bool:
    """fullAt<=0 是磁盘缓存的冷启动首屏标记，必须立刻排后台核对。

    不能直接拿 fullAt=0 参与 "now - fullAt < 15 秒" 判断：monotonic 的起点
    不保证远大于 15 秒（例如进程刚启动时），否则首屏会误判成新鲜缓存，
    新内容要等满 15 秒才被扫到。
    """
    try:
        full_at = float(cached.get("fullAt") or 0.0)
    except (TypeError, ValueError):
        full_at = 0.0
    if full_at <= 0.0:
        return False
    return time.monotonic() - full_at < MEDIA_LIST_RECONCILE_SECONDS


def _run_full_media_list(
    provider: object,
    fallback_revision: str | None,
    *,
    expected_key: str | None = None,
    expected_epoch: int | None = None,
    allow_retry: bool = True,
    background: bool = False,
) -> dict:
    """执行一次列表重建并刷新缓存，前台允许复用未变化的鸿蒙相册。

    调用方必须持有 _MEDIA_REBUILD_LOCK，并负责把 _MEDIA_REBUILD_ACTIVE 置位
    （见 _refresh_media_list 与 _schedule_media_reconcile）。

    整库查询期间设备可能被切换。开始前固定 deviceKey 与设备代次，list_media()
    返回后再校验一次；变化时绝不把本次 items 写进缓存，也不返回
    「新 key + 旧 items」。优先返回当前设备的旧缓存；没有缓存则重试一次，
    重试期间仍变化就返回当前设备的空列表（响应 key 与 items 仍然同源）。
    """
    global _MEDIA_CACHE

    def recover(current_key: str | None, current_epoch: int, can_retry: bool) -> dict:
        cached = _media_cache_lookup_device(current_key)
        if cached is not None:
            _log("media full scan device changed, use current cache")
            return _media_list_response(current_key, cached)
        if can_retry and current_key is not None:
            _log("media full scan device changed, retrying once")
            return _run_full_media_list(
                provider,
                None,
                expected_key=current_key,
                expected_epoch=current_epoch,
                allow_retry=False,
            )
        _log("media full scan device changed, returning empty list")
        return {
            "deviceKey": current_key,
            "items": [],
            "refreshedAt": int(time.time() * 1000),
            "scannedAt": None,
        }

    scan_key = provider.active_device_key()
    scan_epoch = _media_device_epoch()
    if (
        (expected_key is not None and scan_key != expected_key)
        or (expected_epoch is not None and scan_epoch != expected_epoch)
    ):
        return recover(scan_key, scan_epoch, allow_retry)

    started = time.monotonic()
    # 缓存必须绑定扫描开始前的指纹。若扫描期间又新增媒体，下一次探测会
    # 再次失效；不能把未扫描到的变化用“扫描后指纹”盖住，拖到兜底才发现。
    full_revision = fallback_revision or _probe_media_revision(provider)
    # WPD 整库枚举可能超过 IPC 的 45 秒。本轮尚无会话 ID 时先扫描最新相册，
    # 15 秒后的后台核对仍走无上限枚举，临时首屏不冒充一次完整扫描。
    fast_list = getattr(provider, "list_media_fast", None)
    first_page = None
    previous = _media_cache_lookup_device(scan_key)
    delta = None
    harmony = isinstance(scan_key, str) and scan_key.startswith("harmony:")
    if harmony and not background and previous and full_revision and previous.get("revision"):
        scan_delta = getattr(getattr(provider, "active", None), "list_media_delta", None)
        if callable(scan_delta):
            delta = scan_delta(previous["revision"], full_revision, previous["items"])
    if isinstance(scan_key, str) and scan_key.startswith("wpd:") and callable(fast_list):
        if previous is None or _cache_entry_source(previous) == "disk":
            first_page = fast_list()
    if delta is not None:
        # 增量读取不推迟 15 秒全量核对，也不更新最近一次全量扫描时间。
        items, scanned_at, full_at = delta, previous["scannedAt"], previous["fullAt"]
        scan_type = "album"
    else:
        _log("media full scan start")
        items, partial = first_page if first_page is not None else (provider.list_media(), False)
        scanned_at = None if partial else int(time.time() * 1000)
        full_at = time.monotonic()
        scan_type = "partial" if partial else "full"
    current_key = provider.active_device_key()
    current_epoch = _media_device_epoch()
    if current_key != scan_key or current_epoch != scan_epoch:
        return recover(current_key, current_epoch, allow_retry)

    payload = [_media_payload(item) for item in items]
    # 指纹探测与查询都可能跨过设备切换，写缓存前仍须复核 key / epoch。
    final_key = provider.active_device_key()
    final_epoch = _media_device_epoch()
    if final_key != scan_key or final_epoch != scan_epoch:
        return recover(final_key, final_epoch, allow_retry)

    # 写缓存本身也必须和设备切换互斥：_bump_media_device_epoch() 会拿
    # _MEDIA_CACHE_LOCK，所以在这个锁内复核 key/epoch 后写下的结果，不会
    # 在切换之后又被旧扫描覆盖。
    with _MEDIA_CACHE_LOCK:
        commit_key = provider.active_device_key()
        commit_epoch = _media_device_epoch()
        committed = commit_key == scan_key and commit_epoch == scan_epoch
        if committed:
            _store_items(items, scan_key, scan_epoch)
            # 无指纹也照样缓存：WPD / 非 macOS AFC 等通道整库查询一次要
            # 零点几秒到 6.5 秒；不缓存会让 3 秒轮询反复整库扫描、客户端
            # 45 秒超时后重试继续堆在锁后面。缓存只按 deviceKey 复用，
            # 15 秒兜底会在后台重新核对（见 _media_cache_lookup 注释）。
            _MEDIA_CACHE = {
                "deviceKey": scan_key,
                "revision": full_revision,
                "fullAt": full_at,
                "scannedAt": scanned_at,
                "items": items,
                "payload": payload,
            }
            if harmony and background and previous and previous.get("payload") != payload:
                # 后台核对已消费指纹，下一次设备轮询仍须通知窗口取回新列表。
                _MEDIA_CACHE["pendingChange"] = True
    if not committed:
        return recover(commit_key, commit_epoch, allow_retry)
    _log(
        "media %s scan done ms=%.0f items=%d"
        % (scan_type, (time.monotonic() - started) * 1000, len(items))
    )
    return {
        "deviceKey": scan_key,
        "items": payload,
        "refreshedAt": int(time.time() * 1000),
        "scannedAt": scanned_at,
    }


def _refresh_media_list(
    provider: object,
    fallback_revision: str | None,
) -> dict:
    """必须给出新数据时调用：串行化整库查询，并复用刚完成的结果。"""
    with _MEDIA_REBUILD_LOCK:
        # 一拿到锁就置位：探测指纹本身要 0.1–0.2 秒，落在探测窗口里的轮询不应该
        # 排在整个 4.5–7 秒扫描后面白等，直接拿上一次结果即可。
        _set_media_rebuild_active(True)
        try:
            # 等锁期间可能已经有别的请求完成了整库查询：只要指纹仍然一致就直接
            # 复用，避免同一轮跑两次 4.5–7 秒的扫描。指纹又变了就重查。
            request_epoch = _media_device_epoch()
            current_key = provider.active_device_key()
            current_revision = _probe_media_revision(provider)
            cached = _media_cache_lookup(current_key, current_revision)
            if cached is not None and _cache_is_fresh(cached):
                return _media_list_response(current_key, cached)
            _log("media blocking rebuild")
            return _run_full_media_list(
                provider,
                current_revision or fallback_revision,
                expected_key=current_key,
                expected_epoch=request_epoch,
            )
        finally:
            _set_media_rebuild_active(False)


def _schedule_media_reconcile(provider: object, active_key: str | None) -> None:
    """15 秒兜底到期但指纹未变：先把旧列表还给渲染层，后台再核对一次。

    兜底扫描本身只是维护性核对，没必要让界面每 15 秒停 4.5–7 秒；后台线程
    扫描完成后会刷新缓存时间戳，下一次轮询（≤3 秒）就能拿到核对后的列表。
    """
    global _MEDIA_RECONCILE_ACTIVE
    now = time.monotonic()
    scheduled_epoch = _media_device_epoch()
    with _MEDIA_STATE_LOCK:
        if _MEDIA_RECONCILE_ACTIVE:
            return
        if (
            _MEDIA_RECONCILE_FAILED_AT
            and now - _MEDIA_RECONCILE_FAILED_AT < _MEDIA_RECONCILE_RETRY_SECONDS
        ):
            return
        _MEDIA_RECONCILE_ACTIVE = True

    def run() -> None:
        global _MEDIA_RECONCILE_ACTIVE, _MEDIA_RECONCILE_FAILED_AT
        # acquire() 失败时不能在 finally 里 release()，否则会抛
        # "release unlocked lock"，被下面 except 误记成一次 reconcile 失败。
        acquired = False
        try:
            acquired = _MEDIA_REBUILD_LOCK.acquire(blocking=False)
            if not acquired:
                return
            _set_media_rebuild_active(True)
            try:
                if (
                    provider.active_device_key() != active_key
                    or _media_device_epoch() != scheduled_epoch
                ):
                    return
                revision = _probe_media_revision(provider)
                cached = _media_cache_lookup(active_key, revision)
                if cached is not None and _cache_is_fresh(cached):
                    return
                _log("media reconcile start")
                _run_full_media_list(
                    provider,
                    revision,
                    expected_key=active_key,
                    expected_epoch=scheduled_epoch,
                    background=True,
                )
                _log("media reconcile done")
                _MEDIA_RECONCILE_FAILED_AT = 0.0
            finally:
                _set_media_rebuild_active(False)
        except Exception as exc:  # noqa: BLE001
            _MEDIA_RECONCILE_FAILED_AT = time.monotonic()
            _log("media reconcile failed: " + type(exc).__name__)
        finally:
            if acquired:
                _MEDIA_REBUILD_LOCK.release()
            with _MEDIA_STATE_LOCK:
                _MEDIA_RECONCILE_ACTIVE = False

    try:
        threading.Thread(
            target=run,
            name="pmd-media-reconcile",
            daemon=True,
        ).start()
    except RuntimeError as exc:
        _log("media reconcile thread failed: " + type(exc).__name__)
        with _MEDIA_STATE_LOCK:
            _MEDIA_RECONCILE_ACTIVE = False


def _retry_after_wpd_fallback(provider: object, error: BaseException) -> bool:
    """WPD 读媒体/缩略图被系统拒绝时，自动切到 AFC，成功返回 True。

    Windows 标准用户下默认 WPD 通道只能枚举 iPhone，读取媒体会被系统拒绝
    （access_denied / 0x80070005）。这里替用户做一次自动回退：调用 Provider
    的 fallback_from_wpd_access_denied()（只有真实 AutoMediaProvider 提供，
    且仅在 Windows + 用户选择 wpd 时生效）。成功后失效设备级缓存并写一行
    脱敏诊断；每个进程只自动回退一次，AFC 也失败时不再来回切换。
    """
    global _WPD_FALLBACK_ALLOWED
    if host_platform.system() != "Windows":
        # WPD 只存在于 Windows；同时也避免测试里的 Mock Provider 被误判成
        # 可回退对象（Mock 的任意属性都可调用）。
        return False
    fallback = getattr(provider, "fallback_from_wpd_access_denied", None)
    if not callable(fallback):
        return False
    with _WPD_FALLBACK_LOCK:
        if not _WPD_FALLBACK_ALLOWED:
            return False
    try:
        switched = bool(fallback(error))
    except Exception as exc:  # noqa: BLE001 - 回退失败按原错误上报
        _log("wpd fallback failed: " + type(exc).__name__)
        switched = False
    if not switched:
        # 不是权限拒绝（或 AFC 接不上）时不消耗这一次机会，返回 False 由
        # 调用方按原错误处理；只有真的切换成功才关闭自动回退。
        return False
    with _WPD_FALLBACK_LOCK:
        _WPD_FALLBACK_ALLOWED = False
    # 通道变了：旧设备 key 的列表、缩略图查找表与磁盘首屏都作废，下一次
    # 查询按 AFC 重新发现并整库枚举。
    _bump_media_device_epoch()
    _invalidate_media_cache()
    _connection_log("iphone channel fallback wpd-to-afc reason=access_denied")
    return True


def _log_media_list_failure(
    provider: object, error: BaseException, started: float
) -> None:
    elapsed_ms = (time.monotonic() - started) * 1000
    _connection_log(
        "media.list failed active=%s type=%s ms=%.0f error=%s"
        % (
            _device_tag(provider.active_device_key()),
            type(error).__name__,
            elapsed_ms,
            _sanitize_connection_text(error),
        )
    )
    metrics_line = _MEDIA_REFRESH_METRICS.record(elapsed_ms)
    if metrics_line:
        _connection_log(metrics_line)


def handle_media_list(params: dict) -> dict:
    global _LAST_MEDIA_ITEMS
    provider = _provider()
    started = time.monotonic()
    screenshot_key = params.get("iosScreenshotsFor")
    if screenshot_key is not None:
        epoch = _media_device_epoch()
        if (
            not isinstance(screenshot_key, str)
            or not screenshot_key.startswith(("iphone:", "wpd:"))
            or screenshot_key != provider.active_device_key()
        ):
            raise RuntimeError("请先选择已连接的 iPhone 或 iPad。")
    source: list[str] = []
    try:
        result = _media_list_impl(provider, source)
    except Exception as exc:
        # Windows 上 WPD 被系统拒绝（典型：非管理员）时自动改走 AFC 并重试
        # 一次；回退不成立或 AFC 也失败就直接报原错误，不再来回切换。
        if not _retry_after_wpd_fallback(provider, exc):
            _log_media_list_failure(provider, exc, started)
            raise
        try:
            result = _media_list_impl(provider, source)
        except Exception as retry_exc:
            _log_media_list_failure(provider, retry_exc, started)
            raise
    if screenshot_key is not None:
        # 只筛本次响应，不修改完整媒体缓存、缩略图查找表或扫描时间。
        def ensure_current() -> None:
            if (
                result.get("deviceKey") != screenshot_key
                or provider.active_device_key() != screenshot_key
                or _media_device_epoch() != epoch
            ):
                raise RuntimeError("设备已切换，请重新读取截图。")

        ensure_current()
        images = [entry for entry in result["items"] if entry["kind"] == "image"]
        matches, pending, skipped = provider.ios_screenshots(
            [_lookup_item(entry["id"]) for entry in images], ensure_current
        )
        ensure_current()
        result = {
            **result,
            "items": [entry for entry in images if entry["id"] in matches],
            "screenshotScan": {"pending": pending, "skipped": skipped, "total": len(images)},
        }
    elapsed_ms = (time.monotonic() - started) * 1000
    metrics_line = _MEDIA_REFRESH_METRICS.record(elapsed_ms)
    if metrics_line:
        _connection_log(metrics_line)
    items = result.get("items")
    count = len(items) if isinstance(items, list) else 0
    count_changed = _LAST_MEDIA_ITEMS is not None and _LAST_MEDIA_ITEMS != count
    _LAST_MEDIA_ITEMS = count
    # 成功且很快时返回列表不写日志（每 3 秒一次会刷屏）；变慢或条目数变化
    # 才记录，方便对照连接日志看「是连接掉了还是媒体列表变了」。
    if elapsed_ms >= 2000 or count_changed:
        _connection_log(
            "media.list ok active=%s items=%d ms=%.0f countChanged=%s"
            % (
                _device_tag(result.get("deviceKey")),
                count,
                elapsed_ms,
                "yes" if count_changed else "no",
            )
        )
    if count > 0 and (not source or source[0] != "disk"):
        # 磁盘列表只是首屏回放，不能当成「首屏读取真实完成」的耗时记录；
        # 只有真实查询（整库或本进程缓存）才记 startup first media。
        _log_startup_first(
            "media",
            (time.monotonic() - _CONNECTION_STARTED_AT) * 1000,
            "items=%d source=%s" % (count, source[0] if source else "live"),
        )
    return result


def _cache_entry_source(cached: dict) -> str:
    """区分磁盘首屏与内存缓存（fullAt=0 表示这份列表来自磁盘缓存）。"""
    try:
        return "disk" if float(cached.get("fullAt") or 0.0) <= 0.0 else "cache"
    except (TypeError, ValueError):
        return "cache"


def _media_list_impl(provider: object, source: list[str] | None = None) -> dict:
    def mark(value: str, result: dict) -> dict:
        # 用调用方传入的单元素列表回传来源，避免改动既有返回结构（协议不变）。
        if source is not None:
            source[:] = [value]
        return result

    started = time.monotonic()
    active_key = provider.active_device_key()
    # 冷启动先给磁盘列表；_media_list_impl 稍后会因 fullAt=0 立刻排一次
    # 后台核对，不阻塞这一次轮询。
    _bootstrap_media_cache(provider, active_key)
    # 读盘期间用户可能切了设备：以最新 key 为准，并给新设备补一次磁盘首屏
    # （同一 key 不会重复读盘），否则会拿旧列表去查新设备。
    latest_key = provider.active_device_key()
    if latest_key != active_key:
        active_key = latest_key
        _bootstrap_media_cache(provider, active_key)
    # 整库查询在飞时（启动加载、新内容触发的刷新、15 秒兜底）不探测指纹：
    # 指纹探测要排在同一条 HDC 锁后面，会让这一次轮询白等 4.5–7 秒。直接给
    # 同一设备的上一次结果，下一次轮询（≤3 秒）就能拿到新数据。
    if _media_rebuild_active():
        stale = _media_cache_lookup_device(active_key)
        if stale is not None:
            return mark(
                _cache_entry_source(stale),
                _media_list_response(active_key, stale),
            )
    revision = _probe_media_revision(provider)
    cached = _media_cache_lookup(active_key, revision)
    if cached is not None:
        cache_source = _cache_entry_source(cached)
        if _cache_is_fresh(cached):
            return mark(cache_source, _media_list_response(active_key, cached))
        # 只是兜底周期到期：先返回现有列表，后台核对，界面不再每 15 秒停顿。
        _schedule_media_reconcile(provider, active_key)
        return mark(cache_source, _media_list_response(active_key, cached))
    result = _refresh_media_list(provider, revision)
    # 连续拍摄时也不能用多轮增量更新顶替到期的全量核对。
    if active_key and active_key.startswith("harmony:"):
        updated = _media_cache_lookup_device(active_key)
        if updated and not _cache_is_fresh(updated):
            _schedule_media_reconcile(provider, active_key)
    return mark("live", result)


def _prepare_thumbnail(item: object) -> BaseException | None:
    """按需补齐单张缩略图，失败时返回异常（由调用方决定是否回退通道）。

    Provider.thumbnail() 只读取磁盘缓存，缓存缺失时直接返回占位图
    （Android 设备的缩略图由 ensure_thumbnails() 拉取并生成，Tk 界面
    是在后台批量预取）。桌面端必须在这里先补一次，否则第一屏卡片会
    长期停留在占位图。
    """
    try:
        _provider().ensure_thumbnails([item])
    except Exception as exc:  # noqa: BLE001
        # 失败时仍返回占位图；不记录媒体名或设备 ID。
        _log("thumbnail ensure failed: " + type(exc).__name__)
        return exc
    return None


def _placeholder_thumbnail(width: int, height: int) -> object:
    """生成纯色缩略图占位（WPD 回退 AFC 后旧条目无法原地重试时使用）。"""
    from PIL import Image  # 延迟导入：只有占位路径才需要

    return Image.new("RGB", (width, height), (244, 244, 244))


def handle_media_thumbnail(params: dict) -> dict:
    item = _lookup_item(params.get("id"))
    width, height = _clamp_thumbnail_size(params)
    error = _prepare_thumbnail(item)
    if error is not None and _retry_after_wpd_fallback(_provider(), error):
        # WPD 被系统拒绝、已切到 AFC：换通道后这条旧条目 id 不再属于 AFC，
        # 无法原地重试；先返回纯色占位图，下一次 media.list 就会返回 AFC
        # 的真实条目。
        image = _placeholder_thumbnail(width, height)
    else:
        # ensure 失败（非权限问题）时仍按原行为尝试读缓存缩略图。
        try:
            image = _provider().thumbnail(item, (width, height))
        except Exception as exc:  # noqa: BLE001
            if not _retry_after_wpd_fallback(_provider(), exc):
                raise
            image = _placeholder_thumbnail(width, height)
    buffer = io.BytesIO()
    image.convert("RGB").save(
        buffer, "JPEG", quality=THUMBNAIL_JPEG_QUALITY, optimize=True
    )
    return {
        "mime": "image/jpeg",
        "base64": base64.b64encode(buffer.getvalue()).decode("ascii"),
        "width": image.width,
        "height": image.height,
    }


def handle_media_preview(params: dict) -> dict:
    item = _lookup_item(params.get("id"))
    provider = _provider()
    kind = _media_kind(item)
    # preview_file() 已保留一次引用；登记预览表后由释放令牌释放，避免重复保留。
    source = provider.preview_file(item)
    token = secrets.token_urlsafe(18)
    try:
        if kind == "video":
            preview_path = Path(source)
            mime = _video_mime(preview_path)
            cleanup = False
            width, height = item.width, item.height
        else:
            preview_path, width, height = _write_preview_jpeg(Path(source), token)
            mime = "image/jpeg"
            cleanup = True
    except Exception:
        try:
            provider.release_preview_file(source)
        except Exception:
            pass
        raise
    _register_preview(
        {
            "token": token,
            "path": preview_path,
            "source": Path(source),
            "cleanup": cleanup,
        }
    )
    return {
        "token": token,
        "path": str(preview_path),
        "mime": mime,
        "kind": kind,
        "filename": str(item.filename),
        "width": width,
        "height": height,
    }


def handle_media_release_preview(params: dict) -> dict:
    token = params.get("token")
    if not isinstance(token, str) or not token:
        raise RuntimeError("预览参数不正确。")
    with _PREVIEWS_LOCK:
        entry = _PREVIEWS.pop(token, None)
    if entry is not None:
        _release_preview_entry(entry)
    return {"ok": True}


def _is_screen_preview(params: dict) -> bool:
    token = params.get("token")
    with _PREVIEWS_LOCK:
        return isinstance(token, str) and _PREVIEWS.get(token, {}).get("kind") == "screen_capture"


# ---------- 视频复制 / Android 截图 / APK 安装 ----------

# 这三个能力都绑定当前真实设备：视频复制只返回原文件路径（主进程负责写系统
# 文件剪贴板），截图返回有界 PNG 临时文件，APK 安装通过独立线程非阻塞执行。
# 事件与错误文案不得包含设备 ID、APK 路径或媒体文件名。

_APK_LOCK = threading.RLock()
_APK_ACTIVE = False
_APK_CANCELLED = False
_APK_CANCEL_REASON = ""
_APK_TARGET_KEY: str | None = None
_APK_TARGET_IDENTIFIER = ""
_APK_TARGET_PACKAGE_KIND = "android"
# 每次安装独立一个事件：取消先 set，再终止 adb 进程。provider 在 Popen 登记
# 之前看到该事件时必须直接放弃，不能装完再报取消。
_APK_CANCEL_EVENT = threading.Event()

# iOS 应用安装同样是非阻塞任务：sidecar 只拉起独立的 ios_app_install.py，
# 由它下载/校验 IPA 并调用 ideviceinstaller；取消/退出时杀整个进程组。
_IOS_APP_LOCK = threading.RLock()
_IOS_APP_ACTIVE = False
_IOS_APP_CANCELLED = False
_IOS_APP_CANCEL_REASON = ""
_IOS_APP_TARGET_KEY: str | None = None
_IOS_APP_TARGET_IDENTIFIER = ""
_IOS_APP_PROCESS: subprocess.Popen | None = None
_IOS_APP_WORK_DIR: Path | None = None
_IOS_APP_BACKEND_LABELS = frozenset(
    {"pymobiledevice3", "pymobiledevice3-library", "ideviceinstaller"}
)


def _ios_app_udid_tag(identifier: str) -> str:
    """诊断日志只写 UDID 的 sha256 前 8 位，绝不写完整值。"""
    if not identifier:
        return "none"
    return hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:8]


def _ios_app_creation_flags() -> int:
    """Windows 上安装子进程不弹控制台窗口。"""
    if sys.platform != "win32":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _sanitize_ios_install_text(
    message: object, identifier: str, work_dir: Path | None = None
) -> str:
    """去掉 UDID、临时目录和 Windows/macOS 用户目录，只留一行短诊断。"""
    text = " ".join(str(message or "").split())
    if identifier:
        text = text.replace(identifier, "<设备>")
    if work_dir is not None:
        text = text.replace(str(work_dir), "<路径>")
    text = re.sub(
        r"(?:[A-Za-z]:\\Users\\[^\s]+|/Users/[^\s/]+|/var/folders/[^\s]+)",
        "<路径>",
        text,
    )
    return text[:300]


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text)


def _human_size(size: int) -> str:
    try:
        return str(_load_app().human_size(int(size)))
    except Exception:
        value = float(max(0, int(size)))
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                if unit == "B":
                    return f"{int(value)} {unit}"
                return f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} TB"


def _active_device_key() -> str | None:
    try:
        key = _provider().active_device_key()
    except Exception:
        return None
    return str(key) if key else None


def handle_media_copy_source(params: dict) -> dict:
    """返回视频原文件路径 + 预览令牌；体积超限时在下载前拒绝。

    与 app.py 的 copy_selected_media 一致：先按列表里的真实大小判断 150MB，
    再下载原文件并复核实际大小；主进程复制完成后通过 media.release-preview
    释放令牌。不做任何日志记录（文件名与路径都不写日志）。
    """
    item = _lookup_item(params.get("id"))
    provider = _provider()
    if _media_kind(item) != "video":
        raise RuntimeError("当前媒体不是视频。")
    size = int(getattr(item, "size", 0) or 0)
    if size > MAX_CLIPBOARD_VIDEO_BYTES:
        raise RuntimeError(
            "视频大小为 " + _human_size(size) + "，超过 150 MB 限制。"
        )
    # preview_file() 返回的本身就是一次保留引用；登记预览表后由释放令牌转移该引用。
    source = provider.preview_file(item)
    token = secrets.token_urlsafe(18)
    try:
        source_path = Path(source)
        actual = source_path.stat().st_size
        if actual <= 0:
            raise RuntimeError("视频文件尚未准备完成。")
        if actual > MAX_CLIPBOARD_VIDEO_BYTES:
            raise RuntimeError(
                "视频大小为 " + _human_size(actual) + "，超过 150 MB 限制。"
            )
        filename = Path(str(getattr(item, "filename", "") or "")).name or source_path.name
        _register_preview(
            {
                "token": token,
                "path": source_path,
                "source": source_path,
                "cleanup": False,
            }
        )
    except Exception:
        try:
            provider.release_preview_file(source)
        except Exception:
            pass
        raise
    return {
        "token": token,
        "path": str(source_path),
        "filename": filename,
        "size": actual,
    }


def _register_screen_capture(
    device_key: str, target: Path, width: int, height: int, size: int,
) -> dict:
    """只把本机 PNG 交给主进程，剪贴板写入后由预览令牌负责删除。"""
    token = target.stem
    _register_preview(
        {
            "token": token,
            "path": target,
            "source": None,
            "cleanup": True,
            "kind": "screen_capture",
            "device_key": device_key,
        }
    )
    return {
        "token": token,
        "path": str(target),
        "width": width,
        "height": height,
        "size": size,
    }


def handle_device_capture_screen(params: dict) -> dict:
    """Android 通过 adb 截图，HarmonyOS 使用 HDC，iPhone 由独立的常驻会话处理。"""
    device_key = params.get("deviceKey")
    if not isinstance(device_key, str) or not device_key:
        raise RuntimeError("截图参数不正确。")
    if device_key.startswith("harmony:"):
        return _capture_harmony_screen(params)
    provider = _provider()
    if not provider.supports_screen_capture():
        raise RuntimeError("当前设备不支持屏幕截图。")
    active_key = _active_device_key()
    if active_key is not None and active_key != device_key:
        raise RuntimeError("设备已切换，请重新截图。")
    try:
        image = provider.capture_screen()
    except Exception as exc:  # noqa: BLE001
        message = str(exc).strip()
        if message and _has_cjk(message):
            raise
        raise RuntimeError("获取 Android 当前屏幕失败。") from exc
    try:
        buffer = io.BytesIO()
        # 不用 optimize=True：1200×2670 上多花约 150 ms，而这张 PNG 只进剪贴板，
        # 不值得为几 KB 体积拖慢整条截图链路。
        image.convert("RGB").save(buffer, "PNG")
        png = buffer.getvalue()
        width, height = image.size
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError("Android 截图编码失败。") from exc
    finally:
        try:
            image.close()
        except Exception:
            pass
    if not png:
        raise RuntimeError("Android 截图为空。")
    if len(png) > MAX_SCREENSHOT_BYTES:
        raise RuntimeError("截图数据超过 20 MB，已拒绝处理。")
    active_after_capture = _active_device_key()
    if active_after_capture is not None and active_after_capture != device_key:
        raise RuntimeError("设备已切换，请重新截图。")
    token = secrets.token_urlsafe(18)
    try:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        target = PREVIEW_DIR / (token + ".png")
        target.write_bytes(png)
    except OSError as exc:
        raise RuntimeError("无法保存当前屏幕截图。") from exc
    return _register_screen_capture(device_key, target, width, height, len(png))


# ---------- Android 截图存入手机相册 ----------
# 截图先由主进程写入电脑剪贴板，再按同一张预览 PNG 调用这里。只通过真实 adb
# 推送到公共 Pictures 目录、触发 MediaStore 扫描并查询确认，绝不伪造成功。

ANDROID_SCREENSHOT_GALLERY_DIR = "/sdcard/Pictures/PhoneMedia"
ANDROID_GALLERY_ADB_TIMEOUT_SECONDS = 20
ANDROID_GALLERY_VERIFY_ATTEMPTS = 4
ANDROID_GALLERY_VERIFY_INTERVAL_SECONDS = 0.25


def _android_gallery_serial(provider: object, device_key: str) -> str:
    """取当前 Android 设备的序列号；仅用于 adb -s，绝不写日志或错误文案。"""
    getter = getattr(provider, "active_device_identifier", None)
    if callable(getter):
        try:
            serial = getter()
        except Exception:  # noqa: BLE001 - 由后续兜底或报错处理
            serial = None
        if isinstance(serial, str) and serial.strip():
            return serial.strip()
    target = getattr(provider, "active", None) or provider
    serial = getattr(target, "target_serial", None)
    if isinstance(serial, str) and serial.strip():
        return serial.strip()
    prefix, separator, tail = device_key.partition(":")
    if separator and prefix == "android" and tail.strip():
        return tail.strip()
    raise RuntimeError("未找到 Android 设备，无法将截图存入手机相册。")


def _run_gallery_adb(
    provider: object,
    serial: str,
    arguments: list[str],
    *,
    timeout: int = ANDROID_GALLERY_ADB_TIMEOUT_SECONDS,
) -> object:
    """复用 Android Provider 的 adb 执行器（含路径与超时）；测试可注入同名方法。"""
    target = getattr(provider, "active", None) or provider
    runner = getattr(target, "_run_adb", None)
    if callable(runner):
        return runner(arguments, serial=serial, timeout=timeout)
    runner = getattr(provider, "_run_adb", None)
    if callable(runner):
        return runner(arguments, serial=serial, timeout=timeout)
    adb_path = _resolve_adb_path()
    if not adb_path:
        raise RuntimeError("未找到 ADB，无法将截图存入手机相册。")
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if host_platform.system() == "Windows"
        else 0
    )
    try:
        return subprocess.run(
            [adb_path, "-s", serial, *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("写入手机相册超时，请检查手机后重试。") from exc
    except OSError as exc:
        raise RuntimeError("无法启动 ADB，将截图存入手机相册失败。") from exc


def _media_store_has_gallery_file(
    stdout: str,
    filename: str,
    expected_size: int,
) -> bool:
    """只认可 MediaStore 查询返回的 _id、_size 与 _data 同时匹配的记录。"""
    for line in (stdout or "").splitlines():
        if filename not in line:
            continue
        id_match = re.search(r"\b_id=(\d+)", line)
        size_match = re.search(r"\b_size=(\d+)", line)
        data_match = re.search(r"\b_data=([^,\r\n]+)", line)
        if id_match is None or size_match is None:
            continue
        if int(id_match.group(1)) <= 0 or int(size_match.group(1)) != expected_size:
            continue
        if data_match is not None:
            value = data_match.group(1).strip().strip("'\"")
            if not value.endswith("/" + filename):
                continue
        return True
    return False


def _verify_gallery_file(
    provider: object,
    serial: str,
    filename: str,
    expected_size: int,
) -> bool:
    where = "\"_display_name='" + filename + "'\""
    # content 命令的 --projection 用冒号分隔列名（不是逗号）。
    command = (
        "content query --uri content://media/external/images/media "
        "--projection _id:_size:_data --where " + where
    )
    try:
        result = _run_gallery_adb(provider, serial, ["shell", command])
    except Exception:  # noqa: BLE001 - 查询失败按未入库处理，后续继续重试/回退
        return False
    if getattr(result, "returncode", 1) != 0:
        return False
    stdout = getattr(result, "stdout", "") or ""
    return _media_store_has_gallery_file(stdout, filename, expected_size)


def _remove_gallery_file(provider: object, serial: str, remote_path: str) -> None:
    try:
        _run_gallery_adb(provider, serial, ["shell", "rm -f " + remote_path], timeout=10)
    except Exception:  # noqa: BLE001 - 清理失败不覆盖原始错误
        pass


def _save_android_screenshot_to_gallery(
    provider: object,
    device_key: str,
    source_path: Path,
    expected_size: int,
) -> None:
    """把已截好的 PNG 推到 /sdcard/Pictures/PhoneMedia 并确认 MediaStore 收录。"""
    serial = _android_gallery_serial(provider, device_key)
    filename = (
        "pmd-screenshot-"
        + time.strftime("%Y%m%d-%H%M%S")
        + "-"
        + secrets.token_hex(4)
        + ".png"
    )
    remote_path = ANDROID_SCREENSHOT_GALLERY_DIR + "/" + filename
    pushed = False
    verified = False
    try:
        mkdir = _run_gallery_adb(
            provider,
            serial,
            ["shell", "mkdir -p " + ANDROID_SCREENSHOT_GALLERY_DIR],
        )
        if getattr(mkdir, "returncode", 1) != 0:
            raise RuntimeError("无法在手机相册目录创建截图文件。")
        if adb_shell_v2.should_use_shell_v2():
            try:
                adb_shell_v2.push_file(
                    serial=serial,
                    local_path=source_path,
                    remote_path=remote_path,
                    timeout=30.0,
                    adb_path=_resolve_adb_path(),
                    mode=None,
                    atomic=True,
                    verify_size=True,
                )
            except TimeoutError as exc:
                raise RuntimeError("写入手机相册超时，请检查手机后重试。") from exc
            except (adb_shell_v2.AdbShellV2Error, OSError) as exc:
                raise RuntimeError("无法把截图写入手机相册目录。") from exc
        else:
            push = _run_gallery_adb(
                provider,
                serial,
                ["push", str(source_path), remote_path],
                timeout=30,
            )
            if getattr(push, "returncode", 1) != 0:
                raise RuntimeError("无法把截图写入手机相册目录。")
        pushed = True
        # 实测 Xiaomi 14 Android 16：push + 媒体扫描广播可被 MediaStore 收录。
        # 广播在部分新系统可能被忽略，因此再依次尝试 MediaProvider 与 scanner 入口；
        # 每次扫描后都查询确认，只有确认入库才返回成功。
        triggers = (
            "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://" + remote_path,
            "content call --uri content://media --method scan_file --arg " + remote_path,
            "cmd media_scanner scan-file " + remote_path,
        )
        for trigger in triggers:
            try:
                _run_gallery_adb(provider, serial, ["shell", trigger])
            except Exception:  # noqa: BLE001 - 入口不可用时继续调用后续扫描方式
                pass
            for attempt in range(ANDROID_GALLERY_VERIFY_ATTEMPTS):
                if _verify_gallery_file(provider, serial, filename, expected_size):
                    verified = True
                    break
                if attempt + 1 < ANDROID_GALLERY_VERIFY_ATTEMPTS:
                    time.sleep(ANDROID_GALLERY_VERIFY_INTERVAL_SECONDS)
            if verified:
                break
        if not verified:
            raise RuntimeError("手机相册未收录刚保存的截图，请稍后重试。")
    except Exception:
        if pushed and not verified:
            _remove_gallery_file(provider, serial, remote_path)
        raise


def handle_device_capture_screen_save_gallery(params: dict) -> dict:
    """把同一张截图预览 PNG 存入当前 Android 手机相册；保存前后都核对设备。"""
    device_key = params.get("deviceKey")
    if not isinstance(device_key, str) or not device_key:
        raise RuntimeError("截图保存参数不正确。")
    if "saveToGallery" not in params or not isinstance(params.get("saveToGallery"), bool):
        raise RuntimeError("保存相册选项不正确。")
    if params.get("saveToGallery") is not True:
        return {"ok": True, "saved": False, "skipped": True}
    token = params.get("token")
    if not isinstance(token, str) or not token or len(token) > 128 or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        raise RuntimeError("截图保存参数不正确。")
    provider = _provider()
    if not provider.supports_screen_capture():
        raise RuntimeError("当前设备不支持把截图存入手机相册。")
    if _active_device_key() != device_key:
        raise RuntimeError("设备已切换，请重新截图。")
    with _PREVIEWS_LOCK:
        entry = _PREVIEWS.get(token)
    if (
        not isinstance(entry, dict)
        or entry.get("kind") != "screen_capture"
        or entry.get("device_key") != device_key
    ):
        raise RuntimeError("截图已失效，请重新截图。")
    source_path = entry.get("path")
    if not isinstance(source_path, Path):
        raise RuntimeError("截图已失效，请重新截图。")
    try:
        inside_preview = source_path.parent == PREVIEW_DIR
        file_size = source_path.stat().st_size
    except OSError:
        raise RuntimeError("截图文件不可用，请重新截图。") from None
    if (
        not inside_preview
        or source_path.suffix != ".png"
        or file_size <= 0
        or file_size > MAX_SCREENSHOT_BYTES
    ):
        raise RuntimeError("截图文件不可用，请重新截图。")
    try:
        with source_path.open("rb") as handle:
            header = handle.read(24)
    except OSError:
        raise RuntimeError("截图文件不可用，请重新截图。") from None
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n" or header[12:16] != b"IHDR":
        raise RuntimeError("截图文件不可用，请重新截图。")
    started_at = time.perf_counter()
    try:
        _save_android_screenshot_to_gallery(provider, device_key, source_path, file_size)
    except Exception as exc:
        _log("screenshot gallery failed reason=" + type(exc).__name__)
        raise
    if _active_device_key() != device_key:
        raise RuntimeError("保存期间设备已切换或断开，请回到原手机相册确认。")
    _log(
        "screenshot gallery saved bytes=%d ms=%.1f device=%s"
        % (file_size, (time.perf_counter() - started_at) * 1000.0, _device_tag(device_key))
    )
    return {"ok": True, "saved": True}


def _emit_apk_event(status: str, error: str | None = None) -> None:
    if _STOP.is_set():
        return
    data: dict = {"status": status}
    if error:
        data["error"] = error[:300]
    try:
        _write_frame({"event": APK_EVENT, "data": data})
    except Exception:
        pass


def _sanitize_apk_error(
    message: object,
    apk_path: Path,
    *,
    package_kind: str = "android",
) -> str:
    """去掉可能出现在 adb/hdc 输出里的安装包路径、文件名与设备 ID。"""
    text = " ".join(str(message or "").split())
    for secret, replacement in (
        (str(apk_path), "安装包"),
        (apk_path.name, "安装包"),
        (_APK_TARGET_IDENTIFIER, "<设备>"),
    ):
        if secret:
            text = text.replace(secret, replacement)
    if not text:
        return "鸿蒙安装包安装失败。" if package_kind == "harmony" else "APK 安装失败。"
    return text[:300]


def _apk_provider_for(key: str | None):
    provider = _provider()
    providers = getattr(provider, "providers", None)
    if isinstance(providers, dict) and key:
        return providers.get(key)
    return provider


def _stop_apk_processes(key: str | None = None) -> None:
    """终止目标设备当前的 adb/hdc 安装子进程；找不到专用方法时重置设备状态。"""
    provider = _apk_provider_for(key)
    if provider is None:
        return
    for method_name in ("_stop_apk_install", "_stop_harmony_install"):
        stopper = getattr(provider, method_name, None)
        if callable(stopper):
            try:
                stopper()
            except Exception:
                pass
            return
    reset = getattr(provider, "reset_device_state", None)
    if callable(reset):
        try:
            reset()
        except Exception:
            pass


def _apk_install_accepts_cancel_event(install) -> bool:
    try:
        parameters = inspect.signature(install).parameters
    except (TypeError, ValueError):
        return False
    if "cancel_event" in parameters:
        return True
    return any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )


def _is_apk_cancelled(exc: BaseException) -> bool:
    """兼容 app.py 与测试替身：按类名识别 ApkInstallCancelled。"""
    if any(cls.__name__ == "ApkInstallCancelled" for cls in type(exc).__mro__):
        return True
    try:
        cancellation = getattr(_load_app(), "ApkInstallCancelled", None)
    except Exception:
        cancellation = None
    return isinstance(cancellation, type) and isinstance(exc, cancellation)


def _apk_install_worker(
    apk_path: Path,
    target_key: str,
    watch_stop: threading.Event,
    cancel_event: threading.Event,
    package_kind: str = "android",
) -> None:
    global _APK_ACTIVE, _APK_CANCELLED, _APK_CANCEL_REASON, _APK_TARGET_KEY
    error: str | None = None
    cancelled = False
    try:
        if cancel_event.is_set():
            cancelled = True
        else:
            provider = _provider()
            install = (
                provider.install_harmony_package
                if package_kind == "harmony"
                else provider.install_apk
            )
            kwargs: dict = {"device_key": target_key}
            # 真实 app.py 正在并行增加 cancel_event 参数；签名没有时保持旧接口。
            if _apk_install_accepts_cancel_event(install):
                kwargs["cancel_event"] = cancel_event
            install(apk_path, **kwargs)
    except Exception as exc:  # noqa: BLE001
        if cancel_event.is_set() or _is_apk_cancelled(exc):
            cancelled = True
        else:
            error = _sanitize_apk_error(exc, apk_path, package_kind=package_kind)
    finally:
        watch_stop.set()
        with _APK_LOCK:
            cancelled = cancelled or cancel_event.is_set() or _APK_CANCELLED
            reason = _APK_CANCEL_REASON
            _APK_ACTIVE = False
            _APK_TARGET_KEY = None
    if cancelled:
        _emit_apk_event("failed", reason or "安装已取消。")
    elif error is not None:
        _emit_apk_event("failed", error)
    else:
        _emit_apk_event("succeeded")


def _apk_disconnect_watcher(target_key: str, watch_stop: threading.Event) -> None:
    """安装期间轮询真实设备连接；目标设备确认断开时终止 adb/hdc 安装。"""
    global _APK_CANCELLED, _APK_CANCEL_REASON
    while not watch_stop.wait(APK_DISCONNECT_POLL_SECONDS):
        try:
            provider = _provider()
        except Exception:
            continue
        try:
            discover = getattr(provider, "_discover_devices", None)
            devices = discover() if callable(discover) else provider.connected_devices()
            keys = {str(device.key) for device in devices}
        except Exception:
            continue
        if target_key in keys:
            continue
        with _APK_LOCK:
            if not _APK_ACTIVE or _APK_TARGET_KEY != target_key:
                return
            _APK_CANCELLED = True
            _APK_CANCEL_REASON = (
                "目标设备已断开，鸿蒙应用安装已终止。"
                if _APK_TARGET_PACKAGE_KIND == "harmony"
                else "目标设备已断开，APK 安装已终止。"
            )
            key = _APK_TARGET_KEY
            cancel_event = _APK_CANCEL_EVENT
        cancel_event.set()
        _stop_apk_processes(key)
        return


def _validate_install_package_path(
    params: dict,
    *,
    target_kind: str | None = None,
) -> tuple[Path, str]:
    raw = params.get("path")
    bad_path_message = (
        "鸿蒙安装包路径参数不正确。" if target_kind == "harmony" else "APK 路径参数不正确。"
    )
    if not isinstance(raw, str) or not raw.strip() or not os.path.isabs(raw):
        raise RuntimeError(bad_path_message)
    try:
        path = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise RuntimeError(bad_path_message) from exc
    suffix = path.suffix.lower()
    if suffix == ".apk":
        package_kind = "android"
        not_zip_message = "这个文件不是有效的 APK 安装包。"
        read_error_message = "无法读取 APK 安装包。"
    elif suffix in {".hap", ".app"}:
        package_kind = "harmony"
        not_zip_message = "这个文件不是有效的鸿蒙安装包。"
        read_error_message = "无法读取鸿蒙安装包。"
    else:
        if target_kind == "harmony":
            raise RuntimeError("请选择有效的 .hap 或鸿蒙 .app 安装包。")
        raise RuntimeError("请选择有效的 .apk 安装包。")
    if not path.is_file():
        if package_kind == "harmony":
            raise RuntimeError("请选择有效的 .hap 或鸿蒙 .app 安装包。")
        raise RuntimeError("请选择有效的 .apk 安装包。")
    try:
        with path.open("rb") as source:
            header = source.read(2)
    except OSError as exc:
        raise RuntimeError(read_error_message) from exc
    if header != b"PK":
        raise RuntimeError(not_zip_message)
    return path, package_kind


def _validate_apk_path(params: dict) -> Path:
    path, _kind = _validate_install_package_path(params)
    return path


def handle_apk_install(params: dict) -> dict:
    """非阻塞安装 Android APK 或鸿蒙 .hap/.app：立即返回 started，状态通过 apk.event 推送。

    开始安装时固定 deviceKey，安装期间切换设备不会改变目标；同一时间只允许一个安装。
    """
    global _APK_ACTIVE, _APK_CANCELLED, _APK_CANCEL_REASON
    global _APK_TARGET_KEY, _APK_TARGET_IDENTIFIER, _APK_TARGET_PACKAGE_KIND, _APK_CANCEL_EVENT
    with _APK_LOCK:
        if _APK_ACTIVE:
            raise RuntimeError(
                "已有鸿蒙安装包正在安装，请稍候。"
                if _APK_TARGET_PACKAGE_KIND == "harmony"
                else "已有 APK 正在安装，请稍候。"
            )
    raw_device_key = params.get("deviceKey")
    target_kind = (
        "harmony"
        if isinstance(raw_device_key, str) and raw_device_key.startswith("harmony:")
        else None
    )
    pkg_path, pkg_kind = _validate_install_package_path(params, target_kind=target_kind)
    device_key = raw_device_key
    if not isinstance(device_key, str) or not device_key:
        raise RuntimeError("设备参数不正确。")
    provider = _provider()
    if pkg_kind == "harmony":
        supports = getattr(provider, "supports_harmony_package_install", None)
        if not callable(supports) or not supports():
            raise RuntimeError("当前设备不支持安装 HarmonyOS 安装包。")
        active_key = _active_device_key()
        if active_key is None or active_key != device_key:
            raise RuntimeError("安装时选择的 HarmonyOS 设备已经断开。")
    else:
        if not provider.supports_apk_install():
            raise RuntimeError("当前设备不支持安装 Android APK。")
        active_key = _active_device_key()
        if active_key is None or active_key != device_key:
            raise RuntimeError("拖入 APK 时选择的 Android 设备已经断开。")
    try:
        identifier = str(provider.active_device_identifier() or "")
    except Exception:
        identifier = ""
    watch_stop = threading.Event()
    cancel_event = threading.Event()
    with _APK_LOCK:
        if _APK_ACTIVE:
            raise RuntimeError(
                "已有鸿蒙安装包正在安装，请稍候。"
                if _APK_TARGET_PACKAGE_KIND == "harmony"
                else "已有 APK 正在安装，请稍候。"
            )
        _APK_ACTIVE = True
        _APK_CANCELLED = False
        _APK_CANCEL_REASON = ""
        _APK_TARGET_KEY = device_key
        _APK_TARGET_IDENTIFIER = identifier
        _APK_TARGET_PACKAGE_KIND = pkg_kind
        _APK_CANCEL_EVENT = cancel_event
        # 先推送 installing，再启动工作线程，保证事件顺序稳定。
        _emit_apk_event("installing")
        worker = threading.Thread(
            target=_apk_install_worker,
            args=(pkg_path, device_key, watch_stop, cancel_event, pkg_kind),
            name="pmd-apk-install",
            daemon=True,
        )
        worker.start()
    watcher = threading.Thread(
        target=_apk_disconnect_watcher,
        args=(device_key, watch_stop),
        name="pmd-apk-watch",
        daemon=True,
    )
    watcher.start()
    return {"started": True}


def handle_apk_cancel(params: dict) -> dict:
    global _APK_CANCELLED, _APK_CANCEL_REASON
    with _APK_LOCK:
        if not _APK_ACTIVE:
            return {"cancelled": False}
        _APK_CANCELLED = True
        _APK_CANCEL_REASON = "安装已取消。"
        target_key = _APK_TARGET_KEY
        cancel_event = _APK_CANCEL_EVENT
    cancel_event.set()
    _stop_apk_processes(target_key)
    return {"cancelled": True}


def _emit_ios_app_event(
    status: str,
    progress: int | None = None,
    app_name: str | None = None,
    version: str | None = None,
    error: str | None = None,
) -> None:
    """推送 iOS 应用安装状态；事件不含设备 ID、路径或源链接。"""
    if _STOP.is_set():
        return
    data: dict = {"status": status}
    if progress is not None:
        data["progress"] = max(0, min(100, int(progress)))
    else:
        data["progress"] = None
    if app_name:
        data["appName"] = str(app_name)[:120]
    else:
        data["appName"] = None
    if version:
        data["version"] = str(version)[:80]
    else:
        data["version"] = None
    if error:
        data["error"] = str(error)[:300]
    else:
        data["error"] = None
    try:
        _write_frame({"event": IOS_APP_EVENT, "data": data})
    except Exception:
        pass


def _ios_app_workdir_remove(path: Path | None) -> None:
    """删除安装临时目录；Windows 上文件句柄可能延迟释放，失败时重试并留日志。"""
    if path is None:
        return
    for attempt in range(3):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            if attempt == 2:
                # 只记录异常类型，不把临时路径或用户目录写进 sidecar.log。
                _log("ios.app cleanup failed class=" + type(exc).__name__)
                return
            time.sleep(0.1)


IOS_APP_STALE_WORKDIR_SECONDS = 6 * 60 * 60


def _sweep_stale_ios_app_workdirs() -> None:
    """清理上次崩溃/强杀遗留的安装临时目录；只处理 6 小时前的 pmd-ios-app-*。"""
    root = Path(tempfile.gettempdir())
    try:
        entries = list(root.iterdir())
    except OSError:
        return
    now = time.time()
    removed = 0
    for entry in entries:
        if not entry.name.startswith("pmd-ios-app-"):
            continue
        try:
            if not entry.is_dir() or now - entry.stat().st_mtime < IOS_APP_STALE_WORKDIR_SECONDS:
                continue
        except OSError:
            continue
        _ios_app_workdir_remove(entry)
        if not entry.exists():
            removed += 1
    if removed:
        _log("ios.app stale cleanup removed=" + str(removed))


def _signal_ios_app_process(proc: subprocess.Popen, force: bool) -> None:
    # Windows 上先按包装进程 PID 杀掉整棵进程树：安装后端可能已 fork/exec，
    # 只 terminate 包装进程会让 pymobiledevice3/ideviceinstaller 继续跑。
    # 即使 force=False 也必须先 taskkill；失败才回退 terminate/kill。
    if proc.poll() is not None and os.name != "nt":
        return
    if os.name == "posix":
        sig = signal.SIGKILL if force else signal.SIGTERM
        try:
            os.killpg(proc.pid, sig)
            return
        except (OSError, ProcessLookupError):
            pass
    if os.name == "nt":
        try:
            result = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            if result.returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        proc.kill() if force else proc.terminate()
    except OSError:
        pass


def _kill_ios_app_process(proc: subprocess.Popen | None, wait_seconds: float = 0.0) -> None:
    if proc is None:
        return
    # Windows 不信 poll()：包装进程可能已经退出，但 taskkill 仍能按父 PID
    # 找到它的子进程；交给 _signal 先做整棵树清理。
    if proc.poll() is not None and os.name != "nt":
        return
    _signal_ios_app_process(proc, proc.poll() is not None)
    if wait_seconds <= 0:
        return
    try:
        proc.wait(timeout=wait_seconds)
        return
    except subprocess.TimeoutExpired:
        pass
    _signal_ios_app_process(proc, True)
    try:
        proc.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        pass


def _drain_ios_app_stderr(
    proc: subprocess.Popen,
    identifier: str = "",
    work_dir: Path | None = None,
    state: dict[str, str] | None = None,
) -> None:
    """只保留最后一行脱敏 stderr，不把整段 CLI 日志写进 sidecar.log。"""
    stream = proc.stderr
    if stream is None:
        return
    if state is None:
        state = {}
    try:
        for line in stream:
            text = _sanitize_ios_install_text(line, identifier, work_dir)
            if text:
                state["last"] = text
    except (OSError, ValueError):
        pass


def _ios_app_install_worker(
    device_key: str,
    identifier: str,
    source_url: str,
    work_dir: Path,
) -> None:
    """独立子进程执行下载/校验/安装；stdout 的 JSON 行转成主进程事件。"""
    global _IOS_APP_ACTIVE, _IOS_APP_CANCELLED, _IOS_APP_CANCEL_REASON
    global _IOS_APP_TARGET_KEY, _IOS_APP_PROCESS, _IOS_APP_WORK_DIR
    terminal = False
    failure: str | None = None
    cancelled = False
    process: subprocess.Popen | None = None
    timer: threading.Timer | None = None
    stderr_thread: threading.Thread | None = None
    stderr_state = {"last": ""}
    backend_label = "unknown"
    logged_phases: set[str] = set()
    udid_tag = _ios_app_udid_tag(identifier)
    try:
        with _IOS_APP_LOCK:
            if _IOS_APP_CANCELLED:
                cancelled = True
            else:
                script = Path(__file__).resolve().parent / "ios_app_install.py"
                if not script.is_file():
                    failure = "iOS 安装组件缺失，请重新安装 Phone Media。"
                else:
                    source_path = work_dir / "source.txt"
                    try:
                        source_path.write_text(source_url, encoding="utf-8")
                        source_path.chmod(0o600)
                    except OSError:
                        failure = "无法创建安装临时文件。"
                    if failure is None:
                        command = [
                            sys.executable,
                            "-u",
                            str(script),
                            "--source-file",
                            str(source_path),
                            "--device",
                            identifier,
                            "--work-dir",
                            str(work_dir),
                        ]
                        process = subprocess.Popen(
                            command,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            bufsize=1,
                            start_new_session=os.name == "posix",
                            creationflags=_ios_app_creation_flags(),
                            env=dict(
                                os.environ,
                                PYTHONDONTWRITEBYTECODE="1",
                                PYTHONIOENCODING="utf-8",
                            ),
                        )
                        _IOS_APP_PROCESS = process
        if failure is not None:
            _emit_ios_app_event("failed", error=failure)
            return
        if cancelled and process is None:
            _emit_ios_app_event("failed", error="安装已取消。")
            return
        assert process is not None
        stderr_thread = threading.Thread(
            target=_drain_ios_app_stderr,
            args=(process, identifier, work_dir, stderr_state),
            name="pmd-ios-install-stderr",
            daemon=True,
        )
        stderr_thread.start()
        timed_out = threading.Event()

        def on_install_timeout() -> None:
            timed_out.set()
            _kill_ios_app_process(process)

        timer = threading.Timer(IOS_APP_INSTALL_TIMEOUT_SECONDS, on_install_timeout)
        timer.daemon = True
        timer.start()
        assert process.stdout is not None
        for line in process.stdout:
            text = line.strip()
            if not text:
                continue
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                _debug("ios install unexpected output")
                continue
            if not isinstance(payload, dict):
                continue
            status = payload.get("status")
            if status not in {"resolving", "downloading", "installing", "succeeded", "failed"}:
                continue
            raw_backend = payload.get("backend")
            if isinstance(raw_backend, str) and raw_backend in _IOS_APP_BACKEND_LABELS:
                backend_label = raw_backend
            if status not in logged_phases:
                # sidecar.log 只记录后端和阶段；UDID 只写 sha256 前 8 位。
                logged_phases.add(status)
                _connection_log(
                    "ios.app.install backend=%s phase=%s udid=%s"
                    % (backend_label, status, udid_tag)
                )
            progress = payload.get("progress")
            if isinstance(progress, bool) or not isinstance(progress, int):
                progress = None
            app_name = payload.get("appName")
            version = payload.get("version")
            error = payload.get("error")
            if isinstance(error, str):
                error = _sanitize_ios_install_text(error, identifier, work_dir)
            _emit_ios_app_event(
                status,
                progress,
                app_name if isinstance(app_name, str) else None,
                version if isinstance(version, str) else None,
                error if isinstance(error, str) else None,
            )
            if status in {"succeeded", "failed"}:
                terminal = True
                with _IOS_APP_LOCK:
                    cancelled = cancelled or _IOS_APP_CANCELLED
                    failure = error if isinstance(error, str) else failure
                if status == "failed" and failure is None:
                    failure = "iOS 应用安装失败。"
        try:
            return_code = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _kill_ios_app_process(process, wait_seconds=3)
            try:
                return_code = process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                return_code = None
        with _IOS_APP_LOCK:
            cancelled = cancelled or _IOS_APP_CANCELLED
            reason = _IOS_APP_CANCEL_REASON
        if (
            stderr_state["last"]
            and not cancelled
            and (return_code != 0 or failure is not None)
        ):
            # pymobiledevice3 的 stderr 可能很长：只记录脱敏后的最后一行。
            _connection_log(
                "ios.app.install backend=%s phase=failed stderr=%s"
                % (backend_label, stderr_state["last"])
            )
        if timed_out.is_set() and not terminal and not cancelled:
            _emit_ios_app_event("failed", error="iOS 安装超时，请重启手机后重试。")
            terminal = True
        if cancelled:
            if not terminal:
                _emit_ios_app_event("failed", error=reason or "安装已取消。")
                terminal = True
        elif failure is None and (return_code != 0 or not terminal):
            if return_code != 0:
                _emit_ios_app_event("failed", error="iOS 安装进程异常退出，请重试。")
            else:
                _emit_ios_app_event("failed", error="安装进程没有返回结果，请重试。")
            terminal = True
    except Exception as exc:  # noqa: BLE001
        _debug("ios install worker failed: " + type(exc).__name__)
        if not terminal:
            _emit_ios_app_event("failed", error="启动 iOS 安装失败，请重试。")
            terminal = True
    finally:
        if timer is not None:
            timer.cancel()
        if process is not None:
            _kill_ios_app_process(process, wait_seconds=3)
            try:
                process.wait(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                pass
        if stderr_thread is not None:
            stderr_thread.join(timeout=1)
        _ios_app_workdir_remove(work_dir)
        with _IOS_APP_LOCK:
            _IOS_APP_ACTIVE = False
            _IOS_APP_TARGET_KEY = None
            _IOS_APP_TARGET_IDENTIFIER = ""
            _IOS_APP_PROCESS = None
            _IOS_APP_WORK_DIR = None
            _IOS_APP_CANCELLED = False
            _IOS_APP_CANCEL_REASON = ""


def handle_ios_app_install(params: dict) -> dict:
    """非阻塞安装 iPhone 应用：立即返回 started，状态通过 ios.app-event 推送。"""
    global _IOS_APP_ACTIVE, _IOS_APP_CANCELLED, _IOS_APP_CANCEL_REASON
    global _IOS_APP_TARGET_KEY, _IOS_APP_TARGET_IDENTIFIER, _IOS_APP_WORK_DIR, _IOS_APP_PROCESS
    source_url = params.get("sourceUrl")
    if not isinstance(source_url, str) or not source_url.strip():
        raise RuntimeError("请粘贴 Volantis 下载页或 .ipa 链接。")
    source_url = source_url.strip()
    if len(source_url) > 4096:
        raise RuntimeError("安装链接过长。")
    device_key = params.get("deviceKey")
    if not isinstance(device_key, str) or not device_key:
        raise RuntimeError("设备参数不正确。")
    snapshot = _devices_snapshot()
    active_key = snapshot.get("activeKey")
    if active_key != device_key:
        raise RuntimeError("安装目标已经改变，请重新选择 iPhone 后重试。")
    device = next(
        (entry for entry in snapshot.get("devices", []) if isinstance(entry, dict) and entry.get("key") == device_key),
        None,
    )
    if device is None or device.get("kind") != "iphone":
        raise RuntimeError("只有 iPhone 支持安装 iOS 应用。")
    identifier = str(device.get("identifier") or "").strip()
    if not identifier:
        raise RuntimeError("当前 iPhone 没有可用的设备标识。")
    detail = str(device.get("detail") or "")
    if "离线" in detail or "未授权" in detail:
        raise RuntimeError("iPhone 当前不可用，请重新连接后重试。")
    with _IOS_APP_LOCK:
        if _IOS_APP_ACTIVE:
            raise RuntimeError("已有 iOS 应用正在安装，请稍候。")
        try:
            work_dir = Path(tempfile.mkdtemp(prefix="pmd-ios-app-", dir=tempfile.gettempdir()))
        except OSError as exc:
            raise RuntimeError("无法创建安装临时目录。") from exc
        _IOS_APP_ACTIVE = True
        _IOS_APP_CANCELLED = False
        _IOS_APP_CANCEL_REASON = ""
        _IOS_APP_TARGET_KEY = device_key
        _IOS_APP_TARGET_IDENTIFIER = identifier
        _IOS_APP_WORK_DIR = work_dir
        _emit_ios_app_event("resolving")
        worker = threading.Thread(
            target=_ios_app_install_worker,
            args=(device_key, identifier, source_url, work_dir),
            name="pmd-ios-install",
            daemon=True,
        )
        try:
            worker.start()
        except Exception as exc:  # noqa: BLE001
            _IOS_APP_ACTIVE = False
            _IOS_APP_CANCELLED = False
            _IOS_APP_CANCEL_REASON = ""
            _IOS_APP_TARGET_KEY = None
            _IOS_APP_TARGET_IDENTIFIER = ""
            _IOS_APP_PROCESS = None
            _IOS_APP_WORK_DIR = None
            _ios_app_workdir_remove(work_dir)
            _emit_ios_app_event("failed", error="启动 iOS 安装失败，请重试。")
            raise RuntimeError("启动 iOS 安装失败，请重试。") from exc
    return {"started": True}


def handle_ios_app_cancel(params: dict) -> dict:
    """取消正在进行的 iOS 应用安装；空闲时返回 cancelled=false。"""
    global _IOS_APP_CANCELLED, _IOS_APP_CANCEL_REASON
    with _IOS_APP_LOCK:
        if not _IOS_APP_ACTIVE:
            return {"cancelled": False}
        _IOS_APP_CANCELLED = True
        _IOS_APP_CANCEL_REASON = "安装已取消。"
        process = _IOS_APP_PROCESS
    _kill_ios_app_process(process, wait_seconds=3)
    return {"cancelled": True}


def _stop_ios_app_for_shutdown() -> None:
    """应用退出/收到终止信号时杀掉 iOS 安装子进程，避免留下孤儿下载器。"""
    global _IOS_APP_CANCELLED, _IOS_APP_CANCEL_REASON
    with _IOS_APP_LOCK:
        if not _IOS_APP_ACTIVE:
            return
        _IOS_APP_CANCELLED = True
        _IOS_APP_CANCEL_REASON = ""
        process = _IOS_APP_PROCESS
        work_dir = _IOS_APP_WORK_DIR
    _kill_ios_app_process(process, wait_seconds=3)
    _ios_app_workdir_remove(work_dir)


def _stop_apk_for_shutdown() -> None:
    """应用退出 / sidecar 断开时终止安装，退出后不得残留 adb install 进程。"""
    global _APK_CANCELLED, _APK_CANCEL_REASON
    with _APK_LOCK:
        if not _APK_ACTIVE:
            return
        _APK_CANCELLED = True
        _APK_CANCEL_REASON = ""
        target_key = _APK_TARGET_KEY
        cancel_event = _APK_CANCEL_EVENT
    cancel_event.set()
    _stop_apk_processes(target_key)


# ---------- 自动化脚本 ----------

# 复用仓库根 automation_backend.py 的后缀校验、设备环境变量与进程组停止语义。
# sidecar 只负责把事件翻译成 JSON Lines，不记录脚本输出或设备 ID。

_automation_lock = threading.RLock()
_automation_runner: object | None = None
_automation_monitor_thread: threading.Thread | None = None
_automation_monitor_stop = threading.Event()
_automation_seq = 0
_automation_state: dict | None = None
_automation_context: dict | None = None


def _automation_backend():
    import automation_backend as backend  # noqa: PLC0415

    return backend


def _emit_automation_event(event_name: str, data: dict) -> None:
    _write_frame({"event": event_name, "data": data})


def _automation_device_payload(device) -> dict:
    kind = _device_kind(str(device.kind))
    return {
        "name": str(device.name),
        "kind": kind,
        "supported": kind in {"iphone", "android"},
    }


def _automation_state_payload(
    status: str,
    *,
    device: dict | None = None,
    script_path: str | None = None,
    script_name: str | None = None,
    exit_code: int | None = None,
    started_at: float | None = None,
    finished_at: float | None = None,
    error: str | None = None,
    awaiting_next: bool = False,
) -> dict:
    return {
        "status": status,
        "device": device,
        "scriptPath": script_path,
        "scriptName": script_name,
        "exitCode": exit_code,
        "startedAt": int(started_at * 1000) if started_at is not None else None,
        "finishedAt": int(finished_at * 1000) if finished_at is not None else None,
        "error": error,
        # 脚本是否已打印 @@PMD_NEXT@@ 并正在等待「下一步」信号。
        "awaitingNext": bool(awaiting_next),
    }


def _automation_platform_for_kind(kind: str) -> str | None:
    if kind == "iphone":
        return "ios"
    if kind == "android":
        return "android"
    return None


def _resolve_automation_device(device_key: str):
    """按 deviceKey 从真实 Provider 解析设备；WPD/Harmony 明确拒绝。"""

    provider = _provider()
    target = None
    for device in provider.connected_devices():
        if str(device.key) == device_key:
            target = device
            break
    if target is None:
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    kind = _device_kind(str(getattr(target, "kind", "")))
    platform_name = _automation_platform_for_kind(kind)
    if platform_name is None:
        raise RuntimeError("当前设备不支持运行自动化脚本，请选择 Android 或 iPhone。")
    backend = _automation_backend()
    resolved = backend.AutomationDevice(
        platform=platform_name,
        identifier=str(target.identifier),
        name=str(target.name),
    )
    return resolved, _automation_device_payload(target)


def _emit_automation_log(line: str) -> None:
    """按行推送脚本输出；长度上限由 automation_backend 保证（4000 字符 + …）。"""

    global _automation_seq
    with _automation_lock:
        _automation_seq += 1
        seq = _automation_seq
    _emit_automation_event(
        AUTOMATION_LOG_EVENT,
        {"seq": seq, "stream": "stdout", "line": line},
    )


def _finish_automation(runner, result) -> None:
    global _automation_runner, _automation_monitor_thread, _automation_state
    with _automation_lock:
        if runner is not _automation_runner:
            return
        context = _automation_context or {}
        if result.stopped:
            status = "stopped"
            error = None
        elif result.returncode == 0:
            status = "succeeded"
            error = None
        else:
            status = "failed"
            error = "脚本运行失败（退出码 " + str(result.returncode) + "）。"
        state = _automation_state_payload(
            status,
            device=context.get("device"),
            script_path=context.get("script_path"),
            script_name=context.get("script_name"),
            exit_code=result.returncode,
            started_at=result.started_at,
            finished_at=result.finished_at,
            error=error,
        )
        _automation_state = state
        _automation_runner = None
        _automation_monitor_thread = None
        _automation_monitor_stop.set()
        dropped = runner.dropped_output_lines
    if dropped > 0:
        # 极端突发下才可能发生；把丢弃行数作为系统日志告知控制台。
        _emit_automation_log("（输出过快，已省略 " + str(dropped) + " 行）")
    _log(
        "automation finished status="
        + status
        + " suffix="
        + str(context.get("suffix", ""))
        + " elapsed="
        + str(round(result.elapsed_seconds, 2))
    )
    _emit_automation_event(AUTOMATION_STATE_EVENT, state)


def _sync_automation_awaiting(runner) -> dict | None:
    """把 runner.awaiting_next 同步进状态；有变化时返回新状态供广播。

    必须与 handle_automation_next / 停止收尾共用 _automation_lock：等待
    信号被消费后 script 可能马上打印下一个 marker，每轮比较当前状态与
    runner.awaiting_next 才能及时把 UI 从 false 切回 true，同时不会用旧
    快照覆盖 handler 刚广播的 false。
    """

    global _automation_state
    with _automation_lock:
        if runner is not _automation_runner:
            return None
        current = _automation_state
        if current is None or current.get("status") != "running":
            return None
        awaiting = bool(getattr(runner, "awaiting_next", False))
        if bool(current.get("awaitingNext", False)) == awaiting:
            return None
        updated = dict(current)
        updated["awaitingNext"] = awaiting
        _automation_state = updated
        return updated


def _automation_monitor_loop(runner) -> None:
    global _automation_runner, _automation_state
    try:
        while not _automation_monitor_stop.is_set():
            emitted = False
            for line in runner.drain_output():
                _emit_automation_log(line)
                emitted = True
            result = runner.poll_result()
            if result is None:
                # 等待状态每轮都与 runner 实际状态对齐；marker 由后端拦截，
                # 不进入输出队列，这里只广播状态变化。
                awaiting_state = _sync_automation_awaiting(runner)
                if awaiting_state is not None:
                    _emit_automation_event(AUTOMATION_STATE_EVENT, awaiting_state)
                # 有输出时立即继续排空；没有新行才短暂休眠。
                if not emitted and awaiting_state is None:
                    time.sleep(AUTOMATION_MONITOR_INTERVAL_SECONDS)
                continue
            # 进程已结束：结果写入前可能还有尾部输出，再取一次避免漏行。
            for line in runner.drain_output():
                _emit_automation_log(line)
            _finish_automation(runner, result)
            return
    except Exception as exc:  # noqa: BLE001
        # 输出读取/回调异常时降级为 failed 状态，避免控制台永远停在运行中。
        _log("automation monitor failed: " + type(exc).__name__)
        with _automation_lock:
            if runner is not _automation_runner:
                return
            context = _automation_context or {}
            state = _automation_state_payload(
                "failed",
                device=context.get("device"),
                script_path=context.get("script_path"),
                script_name=context.get("script_name"),
                started_at=context.get("started_at"),
                finished_at=time.time(),
                error="自动化脚本输出处理已中断。",
            )
            _automation_state = state
            _automation_runner = None
        _emit_automation_event(AUTOMATION_ERROR_EVENT, {"message": state["error"]})
        _emit_automation_event(AUTOMATION_STATE_EVENT, state)


def _wait_automation_terminal(runner, timeout: float) -> None:
    deadline = time.time() + max(0.0, timeout)
    while time.time() < deadline:
        with _automation_lock:
            active = _automation_runner
            state = _automation_state
        if active is not runner or (
            state is not None and state.get("status") in AUTOMATION_TERMINAL_STATUSES
        ):
            return
        time.sleep(0.05)


def _stop_automation_for_shutdown() -> None:
    """应用退出/进程收到信号时停止仍在运行的脚本，避免留下孤儿进程组。"""

    with _automation_lock:
        runner = _automation_runner
    if runner is None:
        return
    try:
        runner.stop()
    except Exception as exc:  # noqa: BLE001
        _log("automation shutdown stop failed: " + type(exc).__name__)
    _wait_automation_terminal(runner, timeout=2.0)


def handle_automation_run(params: dict) -> dict:
    global _automation_runner, _automation_monitor_thread, _automation_seq
    global _automation_state, _automation_context

    script_value = params.get("scriptPath")
    device_key_value = params.get("deviceKey")
    if not isinstance(script_value, str) or not script_value.strip():
        raise RuntimeError("脚本参数不正确。")
    if not isinstance(device_key_value, str) or not device_key_value.strip():
        raise RuntimeError("设备参数不正确。")
    goods_value = params.get("goodsIds")
    if goods_value is not None:
        if not isinstance(goods_value, str):
            raise RuntimeError("goodsId 参数不正确。")
        goods_text = goods_value.strip()
        if len(goods_text) > AUTOMATION_MAX_GOODS_IDS_LENGTH:
            raise RuntimeError("goodsId 输入过长，请删减后再运行。")
        if "\x00" in goods_text:
            raise RuntimeError("goodsId 参数包含不支持的控制字符。")
    else:
        goods_text = ""
    expected_value = params.get("expectedText")
    if expected_value is not None:
        if not isinstance(expected_value, str):
            raise RuntimeError("OCR 目标参数不正确。")
        expected_text = expected_value.strip()
        if len(expected_text) > AUTOMATION_MAX_EXPECTED_TEXT_LENGTH:
            raise RuntimeError("OCR 目标输入过长，请删减后再运行。")
        if "\x00" in expected_text:
            raise RuntimeError("OCR 目标参数包含不支持的控制字符。")
    else:
        expected_text = ""
    multilang_value = params.get("multilangTargets")
    if multilang_value is not None:
        if not isinstance(multilang_value, str):
            raise RuntimeError("目标国家/语言参数不正确。")
        multilang_text = multilang_value.strip()
        if len(multilang_text) > AUTOMATION_MAX_MULTILANG_TARGETS_LENGTH:
            raise RuntimeError("目标国家/语言输入过长，请删减后再运行。")
        if "\x00" in multilang_text:
            raise RuntimeError("目标国家/语言参数包含不支持的控制字符。")
    else:
        multilang_text = ""

    backend = _automation_backend()
    script_path = backend.validate_script_path(Path(script_value.strip()))
    device, device_payload = _resolve_automation_device(device_key_value.strip())

    with _automation_lock:
        if _automation_runner is not None:
            raise RuntimeError("已有自动化脚本正在运行，请先停止或等待结束。")
        runner = backend.AutomationScriptRunner(
            max_pending_lines=AUTOMATION_MAX_PENDING_LINES
        )
        started_at = time.time()
        extra_env: dict[str, str] = {}
        if goods_text:
            extra_env["PDD_GOODS_IDS"] = goods_text
        if expected_text:
            extra_env["PDD_EXPECTED_TEXT"] = expected_text
        if multilang_text:
            extra_env["PDD_MULTILANG_TARGETS"] = multilang_text
        runner.start(script_path, device, extra_env=extra_env or None)
        context = {
            "device": device_payload,
            "script_path": str(script_path),
            "script_name": script_path.name,
            "suffix": script_path.suffix.lower(),
            "started_at": started_at,
        }
        state = _automation_state_payload(
            "running",
            device=device_payload,
            script_path=str(script_path),
            script_name=script_path.name,
            started_at=started_at,
        )
        _automation_runner = runner
        _automation_context = context
        _automation_state = state
        _automation_seq = 0
        _automation_monitor_stop.clear()
        monitor = threading.Thread(
            target=_automation_monitor_loop,
            args=(runner,),
            name="automation-monitor",
            daemon=True,
        )
        _automation_monitor_thread = monitor
        monitor.start()
    _log("automation started platform=" + device.platform + " suffix=" + context["suffix"])
    _emit_automation_event(AUTOMATION_STATE_EVENT, state)
    return state


def handle_automation_stop(params: dict) -> dict:
    global _automation_state
    with _automation_lock:
        runner = _automation_runner
        if runner is None:
            return _automation_state or _automation_state_payload("idle")
        current = _automation_state
        state = (
            dict(current)
            if current is not None
            else _automation_state_payload("running")
        )
        state["status"] = "stopping"
        state["error"] = None
        state["awaitingNext"] = False
        _automation_state = state
    _emit_automation_event(AUTOMATION_STATE_EVENT, state)
    try:
        runner.stop()
    except Exception as exc:  # noqa: BLE001
        _log("automation stop failed: " + type(exc).__name__)
    _wait_automation_terminal(runner, timeout=2.0)
    with _automation_lock:
        return _automation_state or state


def handle_automation_next(params: dict) -> dict:
    """通知正在等待下一步的脚本继续；返回最新状态。"""

    global _automation_state
    with _automation_lock:
        runner = _automation_runner
        current = _automation_state
        if (
            runner is None
            or current is None
            or current.get("status") != "running"
            or not current.get("awaitingNext")
            or not getattr(runner, "awaiting_next", False)
        ):
            raise RuntimeError("当前没有等待继续的自动化脚本。")
        signalled = runner.signal_next()
        updated = dict(current)
        updated["awaitingNext"] = False
        _automation_state = updated
        error = (
            None
            if signalled
            else "向脚本发送继续信号失败，请重新运行脚本。"
        )
    _emit_automation_event(AUTOMATION_STATE_EVENT, updated)
    if error is not None:
        raise RuntimeError(error)
    return updated


def _resolve_adb_path() -> str | None:
    """解析 adb 路径：已选 Android Provider 的路径优先，其次环境变量与 PATH。

    不在这里主动构建 Provider：mirror.start 和输入控制器都发生在设备快照之后，
    真实运行时 _PROVIDER 已就绪；主动构建只会在测试或异常路径里触发一次昂贵
    且不必要的设备发现。
    """
    provider = _PROVIDER
    if provider is not None:
        active = getattr(provider, "active", None)
        for candidate in (
            getattr(active, "adb_path", None),
            getattr(provider, "adb_path", None),
        ):
            # Provider 的 adb_path 可能是 pathlib.Path（_find_adb 返回 Path），
            # 不能只接受 str，否则会静默回退到 PATH 中另一个 adb。
            try:
                resolved = os.fspath(candidate)
            except TypeError:
                continue
            if isinstance(resolved, str) and resolved.strip():
                return resolved.strip()
    configured = os.environ.get("PHONE_MEDIA_ADB")
    if configured and configured.strip():
        return configured.strip()
    return shutil.which("adb")


def _drain_mirror_input_queue() -> None:
    while True:
        try:
            _MIRROR_INPUT_QUEUE.get_nowait()
        except queue.Empty:
            return
        _MIRROR_INPUT_QUEUE.task_done()


def _invalidate_mirror_input_queue() -> int:
    """作废当前会话的已排队/已出队输入；调用方随后再停止控制器。"""
    with _MIRROR_INPUT_LOCK:
        _invalidate_mirror_input_queue_locked()
        return _MIRROR_INPUT_GENERATION


def _invalidate_mirror_input_queue_locked() -> None:
    """调用方已持有输入锁；避免控制断开在同一非重入锁上自锁。"""
    global _MIRROR_INPUT_GENERATION, _MIRROR_INPUT_SESSION_ID
    global _MIRROR_INPUT_LAST_SEQ, _MIRROR_INPUT_LAST_SENT, _MIRROR_TRACKPAD_RELEASE_SEQ
    global _MIRROR_NATIVE_END_SEQ
    _MIRROR_INPUT_GENERATION += 1
    _MIRROR_INPUT_SESSION_ID = None
    _MIRROR_INPUT_LAST_SEQ = 0
    _MIRROR_INPUT_LAST_SENT = 0
    _MIRROR_TRACKPAD_RELEASE_SEQ = 0
    _MIRROR_NATIVE_END_SEQ = 0
    _drain_mirror_input_queue()


def _mirror_input_error_message(exc: BaseException) -> str:
    """把后台发送失败翻译成可展示的中文；其它异常不泄露内部细节。"""
    text = str(exc).strip() if isinstance(exc, MirrorControlError) else ""
    if not text:
        text = "投屏输入执行失败，请重试。"
    # 事件走单行 JSON；压平换行并限制长度，避免设备侧输出撑大界面提示。
    return " ".join(text.split())[:300]


def _emit_mirror_warning(code: str, warning_id: str) -> None:
    # Fixed code + opaque random ID only. Never forward USB text or identities.
    if code == "usb_restore_failed" and re.fullmatch(r"[0-9a-f]{32}", warning_id):
        _write_frame({"event": MIRROR_WARNING_EVENT, "data": {"code": code, "warningId": warning_id}})


def _emit_mirror_input_error(item: dict, message: str) -> None:
    _write_frame(
        {
            "event": MIRROR_INPUT_ERROR_EVENT,
            "data": {
                "deviceKey": str(item.get("device_key") or ""),
                "sessionId": str(item.get("session_id") or ""),
                "seq": int(item.get("seq") or 0),
                "message": message,
            },
        }
    )


def _mirror_input_worker() -> None:
    """单 worker 串行发送输入；每次发送前复核会话、代次与序号。"""
    global _MIRROR_INPUT_LAST_SENT
    while not _STOP.is_set():
        try:
            item = _MIRROR_INPUT_QUEUE.get(timeout=0.5)
        except queue.Empty:
            # 空闲时也检查窗口：最后一批输入不会因为用户停手而永远不汇总。
            _MIRROR_INPUT_METRICS.maybe_flush()
            continue
        sent = False
        started_at = time.perf_counter()
        event = item["event"]
        command = _mirror_input_command(event)
        trackpad_motion = _is_trackpad_motion(event)
        try:
            with _MIRROR_INPUT_LOCK:
                if item.get("generation") != _MIRROR_INPUT_GENERATION:
                    continue
                if item.get("session_id") != _MIRROR_INPUT_SESSION_ID:
                    continue
                if int(item.get("seq") or 0) <= _MIRROR_INPUT_LAST_SENT:
                    continue
            status = _MIRROR.status()
            if not status.get("active"):
                continue
            if str(status.get("sessionId") or "") != item.get("session_id"):
                continue
            if str(status.get("deviceKey") or "") != item.get("device_key"):
                continue
            controller = _mirror_control_for_active_session(
                str(item["session_id"]),
                str(item["device_key"]),
                int(item["generation"]),
            )
            # 控制器校验期间可能已经 stop/start；发送前再确认一次代次。
            with _MIRROR_INPUT_LOCK:
                if item.get("generation") != _MIRROR_INPUT_GENERATION:
                    continue
                if item.get("session_id") != _MIRROR_INPUT_SESSION_ID:
                    continue
                if trackpad_motion and item["seq"] < _MIRROR_TRACKPAD_RELEASE_SEQ:
                    _MIRROR_INPUT_METRICS.record_drop()
                    continue
                _MIRROR_INPUT_LAST_SENT = int(item["seq"])
            if isinstance(controller, (IOSInputController, IOSCoreDeviceController)):
                controller.set_geometry(status.get("width"), status.get("height"))
            deadline = item.get("expires_at")
            if deadline is not None:
                remaining_ms = (deadline - time.monotonic()) * 1000
                if remaining_ms <= 0:
                    _MIRROR_INPUT_METRICS.record_drop()
                    continue
                if event["type"] == "scroll":
                    event = {**event, "budgetMs": min(event["budgetMs"], remaining_ms)}
                elif isinstance(controller, (IOSCoreDeviceController, IOSInputController)):
                    # helper 与 sidecar 同机，使用同一单调时钟；不得用新预算重播旧移动。
                    event = {**event, "_deadlineMonotonic": deadline}
            controller.send(event)
            sent = True
            input_ms = (time.perf_counter() - started_at) * 1000.0
            _MIRROR_INPUT_METRICS.record(command, input_ms)
            _debug(
                "mirror.input cmd=%s ms=%.1f seq=%d"
                % (command, input_ms, int(item["seq"]))
            )
            if item["event"].get("type") == "rotate":
                _schedule_mirror_capture_restart(
                    str(item["session_id"]),
                    int(item["generation"]),
                    str(item["device_key"]),
                )
        except Exception as exc:  # noqa: BLE001 - 后台输入失败不能崩掉 worker
            _log("mirror input failed: " + type(exc).__name__)
            if sent:
                # 输入已经送达，后续重建采集失败不应提示“输入失败”。
                continue
            _MIRROR_INPUT_METRICS.record(
                command,
                (time.perf_counter() - started_at) * 1000.0,
                ok=False,
            )
            with _MIRROR_INPUT_LOCK:
                still_current = (
                    item.get("generation") == _MIRROR_INPUT_GENERATION
                    and item.get("session_id") == _MIRROR_INPUT_SESSION_ID
                )
            if still_current:
                _emit_mirror_input_error(item, _mirror_input_error_message(exc))
        finally:
            _MIRROR_INPUT_METRICS.maybe_flush()
            try:
                _MIRROR_INPUT_QUEUE.task_done()
            except ValueError:
                pass


def _ensure_mirror_input_worker() -> None:
    global _MIRROR_INPUT_WORKER
    with _MIRROR_INPUT_WORKER_LOCK:
        worker = _MIRROR_INPUT_WORKER
        if worker is not None and worker.is_alive():
            return
        worker = threading.Thread(
            target=_mirror_input_worker,
            name="pmd-mirror-input",
            daemon=True,
        )
        _MIRROR_INPUT_WORKER = worker
        worker.start()


def _is_native_scroll_live(event: dict) -> bool:
    """原生滚动只有 begin/change 需要时效；end/cancel 必须立即放行。"""
    return (event.get("type") == "native_scroll"
            and event.get("phase") in ("begin", "change"))


def _is_trackpad_motion(event: dict) -> bool:
    return (event.get("type") == "scroll" and "budgetMs" in event
            or event.get("type") == "touch" and event.get("scrollGesture") is True
            and event.get("action") == "move"
            or _is_native_scroll_live(event) and event.get("phase") == "change")


def _is_trackpad_release(event: dict) -> bool:
    return (event.get("type") == "scroll" and "finish" in event
            or event.get("type") == "touch" and event.get("scrollGesture") is True
            and event.get("action") in ("up", "cancel")
            or event.get("type") == "native_scroll"
            and event.get("phase") in ("end", "cancel"))


def _mirror_input_expiry_ms(event: dict, params: dict) -> float | None:
    """返回排队时效；None 表示这条输入不过期（原生 end/cancel、普通输入）。"""
    if event.get("type") == "native_scroll":
        if event.get("phase") not in ("begin", "change"):
            return None
        remaining = NATIVE_SCROLL_LIVE_MAX_AGE_MS
    elif _is_trackpad_motion(event):
        remaining = event.get("budgetMs", SCROLL_LIVE_MAX_AGE_MS)
    else:
        return None
    if "expiresAtMs" in params:
        remaining = min(remaining, params["expiresAtMs"] - time.time() * 1000)
    return remaining


def _validate_mirror_input_params(params: dict) -> tuple[dict, str, str, int]:
    event = params.get("event")
    if not isinstance(event, dict):
        raise RuntimeError("投屏输入格式不正确。")
    if event.get("type") == "scroll" and ("x" in event or "y" in event):
        for axis in ("x", "y"):
            value = event.get(axis)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise RuntimeError("投屏滚动起点不正确。")
    if "finish" in event and (event.get("type") != "scroll" or event["finish"] not in ("end", "cancel")):
        raise RuntimeError("投屏滚动收尾不正确。")
    if "budgetMs" in event:
        budget = event["budgetMs"]
        if (event.get("type") != "scroll" or "finish" in event or isinstance(budget, bool)
            or not isinstance(budget, (int, float)) or not 0 < budget <= SCROLL_LIVE_MAX_AGE_MS):
            raise RuntimeError("投屏滚动时效不正确。")
    if "scrollGesture" in event and (event["scrollGesture"] is not True or event.get("type") != "touch"
        or event.get("action") not in ("move", "up", "cancel")):
        raise RuntimeError("投屏触摸事件不正确。")
    if event.get("scrollGesture") is True and event.get("action") == "move":
        start = event.get("scrollFrom")
        if not isinstance(start, dict):
            raise RuntimeError("投屏滚动起点不正确。")
        for point in (start, event):
            for axis in ("x", "y"):
                value = point.get(axis)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                    raise RuntimeError("投屏滚动坐标不正确。")
    elif "scrollFrom" in event:
        raise RuntimeError("投屏滚动起点不正确。")
    if event.get("type") == "native_scroll":
        phase = event.get("phase")
        if phase not in ("begin", "change", "end", "cancel"):
            raise RuntimeError("原生触控板滚动阶段不正确。")
        for axis in ("x", "y"):
            value = event.get(axis)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
                raise RuntimeError("原生触控板滚动坐标不正确。")
        momentum = event.get("momentum", False)
        if not isinstance(momentum, bool) or (momentum and phase != "change"):
            raise RuntimeError("原生触控板滚动惯性参数不正确。")
        for axis in ("deltaX", "deltaY"):
            value = event.get(axis)
            if phase in ("begin", "change") and value is None:
                raise RuntimeError("原生触控板滚动位移不正确。")
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not -10000 <= value <= 10000
            ):
                raise RuntimeError("原生触控板滚动位移不正确。")
    if "expiresAtMs" in params:
        expires = params["expiresAtMs"]
        if (not (_is_trackpad_motion(event) or _is_native_scroll_live(event))
            or isinstance(expires, bool) or not isinstance(expires, (int, float))
            or not 0 < expires <= 9e15):
            raise RuntimeError("投屏输入时效不正确。")
    device_key = params.get("deviceKey")
    if not isinstance(device_key, str) or not device_key:
        raise RuntimeError("投屏输入设备参数不正确。")
    session_id = params.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        raise RuntimeError("投屏输入会话参数不正确。")
    seq = params.get("seq")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise RuntimeError("投屏输入序号不正确。")
    return event, device_key, session_id, seq


def _close_mirror_control(*, owner: tuple[str, str, int] | None = None) -> None:
    global _MIRROR_CONTROL, _MIRROR_CONTROL_OWNER
    with _MIRROR_CONTROL_LOCK:
        if owner is not None and _MIRROR_CONTROL_OWNER != owner:
            return
        controller = _MIRROR_CONTROL
        _MIRROR_CONTROL = None
        _MIRROR_CONTROL_OWNER = None
    if controller is not None:
        try:
            controller.close()
        except Exception:  # noqa: BLE001
            pass


def _close_controller_quietly(controller: AndroidInputController | IOSInputController | IOSCoreDeviceController | None) -> None:
    if controller is None:
        return
    try:
        controller.close()
    except Exception:  # noqa: BLE001
        pass


def _preconnect_ios_mirror_control(identifier: str, owner: tuple[str, str, int]) -> bool:
    """视频首帧已出后，为同一台真实手机预连控制；不等待 USB 就绪。"""
    global _MIRROR_CONTROL, _MIRROR_CONTROL_OWNER
    _, key, generation = owner
    with _MIRROR_INPUT_LOCK:
        if generation != _MIRROR_INPUT_GENERATION:
            return False
    if _active_device_key() != key:
        return False
    try:
        controller = IOSCoreDeviceController(identifier, wait_for_initial_state=False)
    except Exception as exc:
        _log("mirror.control preconnect_failed class=" + type(exc).__name__)
        # 控制故障不阻断图像；原有手动重试继续可用。
        return False
    current_key = _active_device_key()
    with _MIRROR_CONTROL_LOCK:
        with _MIRROR_INPUT_LOCK:
            if (generation == _MIRROR_INPUT_GENERATION and current_key == key
                    and _MIRROR_CONTROL is None):
                _MIRROR_CONTROL = controller
                _MIRROR_CONTROL_OWNER = owner
                return True
    _close_controller_quietly(controller)
    return False


def _is_android_scrcpy_session(status: dict) -> bool:
    """判断当前 Android 会话是否具备 scrcpy 持久控制通道（与 screenrecord H.264 解耦）。"""
    if not status.get("active") or status.get("deviceKind") != "android":
        return False
    checker = getattr(_MIRROR, "has_scrcpy_control", None)
    if callable(checker):
        return bool(checker(status.get("sessionId"), status.get("deviceKey")))
    control_transport = status.get("controlTransport")
    if control_transport is not None:
        return control_transport == "scrcpy"
    return status.get("transport") == "h264"


def _check_windows_iphone_control(status: dict) -> None:
    """控制只属于当前选择和同一投屏会话，不能用另一台手机或只读通道顶替。"""
    if sys.platform != "win32" or status.get("deviceKind") != "iphone":
        return
    control = status.get("control")
    if isinstance(control, dict) and control.get("supported") is False:
        raise RuntimeError(control["message"])
    if _active_device_key() != status.get("deviceKey"):
        raise RuntimeError("设备已切换，请重新打开投屏。")


def _mirror_control_for_active_session(
    session_id: str,
    device_key: str,
    generation: int,
    *, allow_start_ios: bool = False,
    ios_transport: str = "coredevice",
    prepare_image: bool = False,
) -> AndroidInputController | IOSInputController | IOSCoreDeviceController:
    """按指定投屏会话获取输入控制器；会话已变时拒绝且不污染控制器缓存。

    控制器创建可能被 stop/start 打断。创建完成后必须复核代次和归属，旧请求
    不能把上一会话、上一台设备的控制器装回全局缓存，否则新会话的输入会被
    发给旧设备。
    """
    global _MIRROR_CONTROL, _MIRROR_CONTROL_OWNER
    status = _MIRROR.status()
    if not status.get("active"):
        raise RuntimeError("投屏尚未启动。")
    if (
        str(status.get("sessionId") or "") != session_id
        or str(status.get("deviceKey") or "") != device_key
    ):
        raise RuntimeError("投屏会话已变化，请重新操作。")
    kind = str(status.get("deviceKind") or "")
    if kind not in {"android", "iphone"}:
        raise RuntimeError("当前设备不支持投屏控制。")
    # Windows 控制已绑定投屏时解析出的 USB 手机。每一帧拖动都只检查当前选择和
    # 会话归属，避免重复枚举设备或把 WPD 的接口位置号传给第二个控制进程。
    if kind == "iphone":
        _check_windows_iphone_control(status)
        ios_finder = getattr(_MIRROR, "ios_coredevice_session", None)
        unified = ios_finder(session_id, device_key) if callable(ios_finder) else None
        if unified is not None:
            if ios_transport != "coredevice" or prepare_image:
                raise RuntimeError("当前投屏已使用 USB 控制。如需重新准备，请关闭投屏后重试。")
            channel = unified.control_channel()
            channel.set_geometry(status.get("width"), status.get("height"))
            return channel
        if sys.platform == "win32" and device_key.startswith("wpd:"):
            raise RuntimeError("当前 iPhone USB 控制通道已断开，请重新连接投屏。")
    snapshot = _devices_snapshot()
    device = next((item for item in snapshot.get("devices", []) if item.get("key") == device_key), None)
    if device is None:
        raise RuntimeError("该设备已经断开，请重新打开投屏。")
    identifier = str(device.get("identifier") or "")
    if not identifier:
        raise RuntimeError("无法读取设备标识，投屏控制不可用。")
    target = (session_id, device_key, generation)
    with _MIRROR_CONTROL_LOCK:
        cached = _MIRROR_CONTROL
        if (
            cached is not None
            and not cached.closed
            and _MIRROR_CONTROL_OWNER == target
        ):
            return cached

    # 构造控制器不持锁：真实实现会启动子进程，旧实现持锁期间 stop/start
    # 只能排队，反而放大竞态窗口。
    if kind == "iphone":
        if not allow_start_ios:
            raise RuntimeError("请先连接 iPhone 控制。")
        controller = (IOSInputController(identifier, str(device.get("name") or "iPhone"))
                      if ios_transport == "bluetooth_hid"
                      else IOSCoreDeviceController(identifier, prepare_image=prepare_image))
    elif _is_android_scrcpy_session(status):
        controller = _MIRROR.create_input_controller(session_id, device_key)
    else:
        adb_path = _resolve_adb_path()
        if not adb_path:
            raise RuntimeError("找不到 adb，无法控制 Android 设备。")
        controller = AndroidInputController(adb_path, identifier)

    stale: AndroidInputController | IOSInputController | IOSCoreDeviceController | None = None
    install = False
    reject = False
    with _MIRROR_CONTROL_LOCK:
        # 代次在 stop/start 时递增；这里同时在输入队列锁内读取，避免和
        # start 的「先作废旧代次、再关闭控制器」顺序交错。
        with _MIRROR_INPUT_LOCK:
            current_generation = _MIRROR_INPUT_GENERATION
            current_session = _MIRROR_INPUT_SESSION_ID
        if current_generation != generation or (
            current_session is not None and current_session != session_id
        ):
            reject = True
        else:
            cached = _MIRROR_CONTROL
            if (
                cached is not None
                and not cached.closed
                and _MIRROR_CONTROL_OWNER == target
            ):
                # 并发请求已经装好同一目标的控制器，复用并丢弃本次新建。
                stale = controller
            else:
                if cached is not None and not cached.closed:
                    stale = cached
                _MIRROR_CONTROL = controller
                _MIRROR_CONTROL_OWNER = target
                install = True

    if reject:
        _close_controller_quietly(controller)
        raise RuntimeError("投屏会话已变化，请重新操作。")
    _close_controller_quietly(stale)
    if install:
        return controller
    cached = _MIRROR_CONTROL
    if cached is None or cached.closed:
        raise RuntimeError("投屏控制不可用。")
    return cached


def _mirror_start_labels(params: dict, kind: str = "") -> tuple[str, str]:
    """把 attempt 日志的 kind/quality 收敛到低基数值。"""
    kind_text = str(kind or "")
    if kind_text not in _MIRROR_KINDS:
        kind_text = "other"
    quality = params.get("quality", "native")
    if quality not in _MIRROR_QUALITIES:
        quality = "invalid"
    return kind_text, str(quality)


def _log_mirror_start_attempt(kind: str, quality: str, device: str) -> None:
    _log(
        "mirror.start attempt kind=%s quality=%s device=%s" % (kind, quality, device)
    )


def handle_mirror_start(params: dict) -> dict:
    global _MIRROR_SESSION_STARTED_AT
    started_at = time.perf_counter()
    _ANDROID_MCP.interrupt()
    # 投屏会话自带剪贴板同步；后台 watch 与未投屏 iPhone 剪贴板会话都必须让位。
    _stop_clipboard_watch()
    _close_ios_clipboard_control()
    # 新会话开始前作废旧队列：即使本次 start 最终失败，也不能把上一会话
    # 排队中的触摸事件发到新会话。
    generation = _invalidate_mirror_input_queue()
    _close_mirror_control()
    key = params.get("deviceKey")
    if not isinstance(key, str) or not key:
        kind_label, quality_label = _mirror_start_labels(params)
        _log_mirror_start_attempt(kind_label, quality_label, "invalid")
        raise RuntimeError("投屏设备参数不正确。")
    snapshot = _devices_snapshot()
    if snapshot.get("activeKey") != key:
        kind_label, quality_label = _mirror_start_labels(params)
        _log_mirror_start_attempt(kind_label, quality_label, "stale")
        raise RuntimeError("设备已切换，请重新打开投屏。")
    device = next((item for item in snapshot["devices"] if item.get("key") == key), None)
    if device is None:
        kind_label, quality_label = _mirror_start_labels(params)
        _log_mirror_start_attempt(kind_label, quality_label, "missing")
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    kind = str(device.get("kind") or "")
    identifier = str(device.get("identifier") or "")
    if kind == "wpd" and sys.platform == "win32":
        # 保留媒体设备 key，只有投屏和控制使用该 WPD 接口所属手机的 USB 身份。
        from ios_quicktime_runtime import CaptureError, wpd_usb_identifier

        try:
            identifier = wpd_usb_identifier(identifier)
        except CaptureError as exc:
            raise RuntimeError("无法确认所选 iPhone 的 USB 身份。请重新连接并在“Apple 设备”中确认手机，或在设置中切换 AFC。") from exc
        kind = "iphone"
    kind_label, quality_label = _mirror_start_labels(params, kind)
    if kind not in {"android", "iphone"}:
        _log_mirror_start_attempt(kind_label, quality_label, "unsupported")
        raise RuntimeError("当前设备不支持投屏。")
    detail = str(device.get("detail") or "")
    if kind == "android" and ("未授权" in detail or "离线" in detail):
        _log_mirror_start_attempt(kind_label, quality_label, "blocked")
        raise RuntimeError("Android 设备未授权或离线，无法投屏。")
    quality = params.get("quality", "native")
    if quality not in {"native", "1080p", "720p"}:
        _log_mirror_start_attempt(kind_label, "invalid", "invalid")
        raise RuntimeError("投屏画质参数不正确。")
    prepare_image = params.get("prepareImage", False)
    if not isinstance(prepare_image, bool):
        _log_mirror_start_attempt(kind_label, quality_label, "invalid")
        raise RuntimeError("镜像准备参数不正确。")
    audio = params.get("audio", False)
    if not isinstance(audio, bool):
        _log_mirror_start_attempt(kind_label, quality_label, "invalid")
        raise RuntimeError("声音采集参数不正确。")
    if prepare_image and (kind != "iphone" or sys.platform not in {"darwin", "win32"}):
        _log_mirror_start_attempt(kind_label, quality_label, "blocked")
        raise RuntimeError("只允许为当前 iPhone 显式准备开发者镜像。")
    if prepare_image:
        _log("mirror.start attempt kind=%s quality=%s device=ready prepare=1" % (kind, quality))
    else:
        _log_mirror_start_attempt(kind, quality, "ready")
    start_params = {
        "device_key": key,
        "device_kind": kind,
        "device_name": str(device.get("name") or "手机"),
        "identifier": identifier,
        "quality": quality,
    }
    # mirror.py 与本文件由不同成员并行修改：旧版 MirrorManager.start 没有
    # adb_path 参数，直接传入会 TypeError。按签名检测后再透传。
    try:
        parameters = inspect.signature(_MIRROR.start).parameters
    except (TypeError, ValueError):
        parameters = {}
    has_var_kw = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    )
    if "adb_path" in parameters or has_var_kw:
        start_params["adb_path"] = _resolve_adb_path()
    if "audio" in parameters or has_var_kw:
        start_params["audio"] = audio
    if kind == "android" and "prefer_h264" in parameters:
        start_params["prefer_h264"] = True
    if prepare_image and ("prepare_image" in parameters or has_var_kw):
        start_params["prepare_image"] = True
    preconnected_owner = None

    def preconnect(session_id: str) -> None:
        nonlocal preconnected_owner
        owner = (session_id, key, generation)
        if _preconnect_ios_mirror_control(identifier, owner):
            preconnected_owner = owner

    if (kind == "iphone" and sys.platform == "darwin" and not prepare_image
            and "on_ios_capture_started" in parameters):
        start_params["on_ios_capture_started"] = preconnect
    try:
        result = _MIRROR.start(**start_params)
    except Exception as exc:
        if preconnected_owner is not None:
            _close_mirror_control(owner=preconnected_owner)
        _MIRROR_SESSION_STARTED_AT = None
        _log(
            "mirror.start failed ms=%.1f kind=%s quality=%s class=%s"
            % (
                (time.perf_counter() - started_at) * 1000.0,
                kind,
                quality,
                type(exc).__name__,
            )
        )
        raise
    transport = "?"
    fps: object = "?"
    size = "?x?"
    if isinstance(result, dict):
        transport = str(result.get("transport") or "mjpeg")
        fps = result.get("fps", "?")
        size = "%sx%s" % (result.get("width", "?"), result.get("height", "?"))
    _MIRROR_SESSION_STARTED_AT = started_at
    _log(
        "mirror.start done ms=%.1f kind=%s quality=%s transport=%s fps=%s size=%s"
        % ((time.perf_counter() - started_at) * 1000.0, kind, quality, transport, fps, size)
    )
    _MIRROR_INPUT_METRICS.maybe_flush(force=True)
    return result


def _stop_mirror_with_reason(reason: str) -> bool:
    """把停止原因传给管理器；测试替身只有无参 stop()，按签名兼容。"""
    try:
        parameters = inspect.signature(_MIRROR.stop).parameters
    except (TypeError, ValueError):
        parameters = {}
    if "reason" in parameters:
        return _MIRROR.stop(reason)
    return _MIRROR.stop()


def handle_mirror_stop(params: dict) -> dict:
    global _MIRROR_SESSION_STARTED_AT
    started_at = time.perf_counter()
    _ANDROID_MCP.interrupt()
    session_started_at = _MIRROR_SESSION_STARTED_AT
    reason = normalize_stop_reason(params.get("reason"))
    # 先作废代次并清空队列，停止请求不会被仍在排队的旧输入拖在后面。
    _invalidate_mirror_input_queue()
    _close_mirror_control()
    stopped = _stop_mirror_with_reason(reason)
    _MIRROR_INPUT_METRICS.maybe_flush(force=True)
    total_ms = (
        (time.perf_counter() - session_started_at) * 1000.0
        if session_started_at is not None
        else 0.0
    )
    _MIRROR_SESSION_STARTED_AT = None
    _log(
        "mirror.stop done ms=%.1f totalMs=%.1f stopped=%s reason=%s"
        % ((time.perf_counter() - started_at) * 1000.0, total_ms, stopped, reason)
    )
    return {"stopped": stopped}


def _schedule_mirror_capture_restart(
    session_id: str,
    generation: int,
    device_key: str,
) -> None:
    """旋转输入后延迟重建采集；回调必须仍属于发起它的会话与代次。"""
    global _MIRROR_ROTATE_TOKEN
    with _MIRROR_ROTATE_LOCK:
        _MIRROR_ROTATE_TOKEN += 1
        token = _MIRROR_ROTATE_TOKEN

    def run() -> None:
        time.sleep(_MIRROR_ROTATE_RESTART_DELAY_SECONDS)
        # 连续旋转只让最后一次生效。
        with _MIRROR_ROTATE_LOCK:
            if token != _MIRROR_ROTATE_TOKEN:
                return
        status = _MIRROR.status()
        if (
            not status.get("active")
            or str(status.get("sessionId") or "") != session_id
            or str(status.get("deviceKey") or "") != device_key
        ):
            _log("mirror capture restart skipped: session changed")
            return
        # 1.5 秒内可能已经 stop/start 了另一个设备：旧回调绝不能重建新会话。
        with _MIRROR_INPUT_LOCK:
            if (
                generation != _MIRROR_INPUT_GENERATION
                or session_id != _MIRROR_INPUT_SESSION_ID
            ):
                _log("mirror capture restart skipped: generation changed")
                return
        restarted_at = time.perf_counter()
        try:
            restarted = _MIRROR.restart_capture(expected_session_id=session_id)
            _log(
                "mirror capture restart after rotate=%s ms=%.1f"
                % (restarted, (time.perf_counter() - restarted_at) * 1000.0)
            )
        except Exception as exc:  # noqa: BLE001 - 后台重启失败不能影响输入响应
            _log("mirror capture restart failed: %s" % exc)

    threading.Thread(
        target=run,
        name="pmd-mirror-rotate-restart",
        daemon=True,
    ).start()


def handle_mirror_input(params: dict) -> dict:
    global _MIRROR_INPUT_SESSION_ID, _MIRROR_INPUT_LAST_SEQ, _MIRROR_TRACKPAD_RELEASE_SEQ
    global _MIRROR_NATIVE_END_SEQ
    event, device_key, session_id, seq = _validate_mirror_input_params(params)
    trackpad_release = _is_trackpad_release(event)
    trackpad_motion = _is_trackpad_motion(event)
    expires_at = None
    remaining = _mirror_input_expiry_ms(event, params)
    if remaining is not None:
        if remaining <= 0:
            _MIRROR_INPUT_METRICS.record_drop()
            return {"ok": True, "dropped": True}
        expires_at = time.monotonic() + remaining / 1000

    # 在任何 status / 控制器操作之前固定代次。这条请求可能在控制器创建时
    # 暂停，期间用户 stop/start 换了会话；恢复后只能拒绝，绝不能改写或
    # 清空新会话已经排队的输入。
    with _MIRROR_INPUT_LOCK:
        generation = _MIRROR_INPUT_GENERATION

    status = _MIRROR.status()
    if not status.get("active"):
        raise RuntimeError("投屏尚未启动。")
    if (
        str(status.get("sessionId") or "") != session_id
        or str(status.get("deviceKey") or "") != device_key
    ):
        raise RuntimeError("投屏会话已变化，请重新操作。")
    if event.get("type") == "native_scroll" and status.get("deviceKind") != "iphone":
        raise RuntimeError("原生触控板滚动仅适用于 iPhone 投屏。")
    if trackpad_motion or trackpad_release:
        if event["type"] == "scroll":
            if not _is_android_scrcpy_session(status):
                raise RuntimeError("当前投屏不支持原生滚动输入。")
        elif status.get("deviceKind") != "iphone":
            raise RuntimeError("当前投屏不支持原生触摸滚动。")

    # 只有属于这个投屏会话的手动输入才作废 AI 的截图或手势。
    # 在排队之前停止 AI，不等待队列实际发到手机才接管。
    _ANDROID_MCP.interrupt(manual=True)

    # 同步确认控制器可创建（iPhone、设备已断开、缺少 adb 等在这里直接报错），
    # 但实际的 adb 发送交给单 worker，高频输入不阻塞控制通道。
    controller = _mirror_control_for_active_session(
        session_id, device_key, generation
    )
    if controller is None:
        raise RuntimeError("投屏控制不可用。")
    if event.get("type") == "native_scroll":
        controller_status = controller.status() if callable(getattr(controller, "status", None)) else {}
        if controller_status.get("nativeScroll") is not True:
            raise RuntimeError("当前 iPhone 不支持原生触控板滚动，请使用合成触摸滚动。")

    # 控制器创建期间会话可能已经停止或切换；提交队列前再核对一次。
    status = _MIRROR.status()
    if (
        not status.get("active")
        or str(status.get("sessionId") or "") != session_id
        or str(status.get("deviceKey") or "") != device_key
    ):
        raise RuntimeError("投屏会话已变化，请重新操作。")

    with _MIRROR_INPUT_LOCK:
        if generation != _MIRROR_INPUT_GENERATION:
            raise RuntimeError("投屏会话已变化，请重新操作。")
        if _MIRROR_INPUT_SESSION_ID is None:
            # 只有代次仍然有效的请求才能初始化当前队列。
            _MIRROR_INPUT_SESSION_ID = session_id
        elif _MIRROR_INPUT_SESSION_ID != session_id:
            # 代次未变却出现另一个 session，只能拒绝，不能清空已有队列。
            raise RuntimeError("投屏会话已变化，请重新操作。")
        if seq <= _MIRROR_INPUT_LAST_SEQ:
            # 重复/乱序的旧触摸事件直接丢弃，避免重放成第二次点击。
            return {}
        if trackpad_release:
            if event.get("type") == "native_scroll":
                if event.get("phase") == "cancel":
                    _MIRROR_NATIVE_END_SEQ = 0
                    _MIRROR_TRACKPAD_RELEASE_SEQ = seq
                elif _MIRROR_NATIVE_END_SEQ == 0:
                    # 只有第一次 end 作废之前的物理滚动帧；momentum change 的
                    # seq 更大，必须继续放行，最终 end 不能再更新这个阈值。
                    _MIRROR_NATIVE_END_SEQ = seq
                    _MIRROR_TRACKPAD_RELEASE_SEQ = seq
            else:
                _MIRROR_TRACKPAD_RELEASE_SEQ = seq
        elif event.get("type") == "native_scroll" and event.get("phase") == "begin":
            _MIRROR_NATIVE_END_SEQ = 0
        item = {
            "event": event,
            "device_key": device_key,
            "session_id": session_id,
            "seq": seq,
            "generation": _MIRROR_INPUT_GENERATION,
            "expires_at": expires_at,
        }
        dropped = False
        if trackpad_release:
            if event.get("type") == "native_scroll":
                count = _MIRROR_INPUT_QUEUE.put_native_release(item)
            else:
                count = _MIRROR_INPUT_QUEUE.put_trackpad_release(item)
            if count:
                _MIRROR_INPUT_METRICS.record_drop(count)
        else:
            try:
                _MIRROR_INPUT_QUEUE.put_nowait(item)
            except queue.Full as exc:
                if event.get("type") == "touch" and event.get("action") in {"up", "cancel"}:
                    _MIRROR_INPUT_QUEUE.put_legacy_touch_release(item)
                elif event.get("type") in {"scroll", "native_scroll"} or (event.get("type") == "touch" and event.get("action") == "move"):
                    _log("mirror input scroll dropped: queue full")
                    _MIRROR_INPUT_METRICS.record_drop()
                    dropped = True
                else:
                    raise RuntimeError("投屏输入过于频繁，请稍候。") from exc
        _MIRROR_INPUT_LAST_SEQ = seq
    _ensure_mirror_input_worker()
    if dropped:
        return {"ok": True, "dropped": True}
    return {"ok": True}


def _mirror_control_state(status: dict) -> dict:
    if status.get("deviceKind") == "iphone" and isinstance(status.get("control"), dict):
        return status["control"]
    if _is_android_scrcpy_session(status):
        try:
            return _MIRROR.android_session(status["sessionId"], status["deviceKey"]).control_channel().status()
        except MirrorError:
            return {"supported": True, "ready": False, "phase": "error", "transport": "scrcpy",
                    "message": "Android 控制通道已断开，请重新连接投屏。", "hostName": "", "supportedKeys": []}
    with _MIRROR_CONTROL_LOCK:
        controller, owner = _MIRROR_CONTROL, _MIRROR_CONTROL_OWNER
        with _MIRROR_INPUT_LOCK:
            generation = _MIRROR_INPUT_GENERATION
        target = (status.get("sessionId"), status.get("deviceKey"), generation)
        if isinstance(controller, (IOSInputController, IOSCoreDeviceController)) and owner == target and not controller.closed:
            return controller.status()
    if status.get("active") and status.get("deviceKind") == "iphone":
        ios_finder = getattr(_MIRROR, "ios_coredevice_session", None)
        unified = ios_finder(status.get("sessionId"), status.get("deviceKey")) if callable(ios_finder) else None
        if unified is not None:
            try:
                return unified.control_channel().status()
            except MirrorError:
                return {"supported": True, "ready": False, "phase": "error", "transport": "coredevice",
                        "message": "iPhone USB 控制通道已断开，请重新连接投屏。", "hostName": "", "supportedKeys": []}
    android = status.get("deviceKind") == "android" and status.get("active")
    from coredevice_control import has_coredevice_runtime
    ios_supported = status.get("deviceKind") == "iphone" and (sys.platform == "darwin" or has_coredevice_runtime())
    supported = android or ios_supported
    return {"supported": bool(supported), "ready": bool(android),
            "phase": "connected" if android else "idle" if supported else "unsupported",
            "transport": "adb" if android else "coredevice" if supported else None,
            "message": "Android USB 控制已连接。" if android else "连接 USB 高级控制可使用触控、中文输入与纯文本剪贴板；蓝牙为后备。" if supported else "当前平台不支持 iPhone 控制。",
            "hostName": "", "supportedKeys": []}


def _validate_control_context(params: dict) -> tuple[str, str]:
    key, session_id = params.get("deviceKey"), params.get("sessionId")
    status = _MIRROR.status()
    if (not isinstance(key, str) or not key or not isinstance(session_id, str) or not session_id
            or not status.get("active") or status.get("deviceKey") != key or status.get("sessionId") != session_id):
        raise RuntimeError("投屏会话已变化，请重新操作。")
    return key, session_id


def handle_mirror_control_start(params: dict) -> dict:
    started_at = time.perf_counter()
    transport = params.get("transport", "coredevice")
    prepare_image = params.get("prepareImage", False)
    if transport not in {"coredevice", "bluetooth_hid"} or not isinstance(prepare_image, bool) or (prepare_image and transport != "coredevice"):
        raise RuntimeError("iPhone 控制参数不正确。")
    with _MIRROR_INPUT_LOCK:
        generation = _MIRROR_INPUT_GENERATION
    key, session_id = _validate_control_context(params)
    status = _MIRROR.status()
    _check_windows_iphone_control(status)
    if status.get("deviceKind") == "iphone":
        _ANDROID_MCP.interrupt()
    if prepare_image and (status.get("deviceKind") != "iphone" or sys.platform not in {"darwin", "win32"}):
        raise RuntimeError("只允许为当前 iPhone 显式准备开发者镜像。")
    ios_finder = getattr(_MIRROR, "ios_coredevice_session", None)
    unified = ios_finder(session_id, key) if callable(ios_finder) else None
    if unified is not None and transport == "coredevice" and not prepare_image:
        state = unified.control_channel().status()
        _log(
            "mirror.control.start unified=1 transport=%s phase=%s ready=%d ms=%.1f"
            % (transport, state.get("phase", "?"), int(bool(state.get("ready"))), (time.perf_counter() - started_at) * 1000.0)
        )
        return state
    # Explicit retry/transport switch retires the previous lease before creating
    # a helper. Ordinary input/status requests must never start either transport.
    with _MIRROR_CONTROL_LOCK:
        existing = _MIRROR_CONTROL
        restart = (isinstance(existing, (IOSInputController, IOSCoreDeviceController))
                   and (existing.status().get("phase") == "error"
                        or existing.status().get("transport") != transport or prepare_image))
    if restart:
        handle_mirror_control_stop(params)
        with _MIRROR_INPUT_LOCK:
            generation = _MIRROR_INPUT_GENERATION
    controller = _mirror_control_for_active_session(session_id, key, generation, allow_start_ios=True,
                                                     ios_transport=transport, prepare_image=prepare_image)
    state = controller.status() if isinstance(controller, (IOSInputController, IOSCoreDeviceController)) else _mirror_control_state(_MIRROR.status())
    _log(
        "mirror.control.start unified=0 transport=%s prepare=%d phase=%s ready=%d ms=%.1f"
        % (
            transport,
            int(prepare_image),
            state.get("phase", "?"),
            int(bool(state.get("ready"))),
            (time.perf_counter() - started_at) * 1000.0,
        )
    )
    return state


def handle_mirror_control_stop(params: dict) -> dict:
    global _MIRROR_CONTROL, _MIRROR_CONTROL_OWNER
    started_at = time.perf_counter()
    _validate_control_context(params)
    _ANDROID_MCP.interrupt()
    with _MIRROR_CONTROL_LOCK:
        with _MIRROR_INPUT_LOCK:
            _validate_control_context(params)
            _invalidate_mirror_input_queue_locked()
            controller = _MIRROR_CONTROL
            _MIRROR_CONTROL = None
            _MIRROR_CONTROL_OWNER = None
    _close_controller_quietly(controller)
    _log("mirror.control.stop done ms=%.1f" % ((time.perf_counter() - started_at) * 1000.0))
    return _mirror_control_state(_MIRROR.status())


def _maybe_warn_slow_mirror_status(
    elapsed_ms: float, *, now: float | None = None
) -> bool:
    """mirror.status 约每秒一次：只在明显变慢时记一条，并按 60 秒限频。"""
    global _MIRROR_STATUS_SLOW_LOGGED_AT
    if elapsed_ms < _MIRROR_STATUS_SLOW_MS:
        return False
    moment = time.monotonic() if now is None else now
    with _MIRROR_STATUS_SLOW_LOCK:
        last = _MIRROR_STATUS_SLOW_LOGGED_AT
        if last is not None and moment - last < _MIRROR_STATUS_SLOW_LOG_INTERVAL_SECONDS:
            return False
        _MIRROR_STATUS_SLOW_LOGGED_AT = moment
    _log(
        "mirror.status slow ms=%.1f limitMs=%d"
        % (elapsed_ms, int(_MIRROR_STATUS_SLOW_MS))
    )
    return True


def handle_mirror_status(params: dict) -> dict:
    started_at = time.perf_counter()
    status = _MIRROR.status()
    rec = status.get("recording")
    if isinstance(rec, dict) and isinstance(rec.get("completed"), dict):
        completed = rec["completed"]
        try:
            entry = _register_recording(completed)
            mark_reg = getattr(_MIRROR, "mark_completed_recording_registered", None)
            if callable(mark_reg):
                mark_reg(entry["token"])
            rec = {
                **rec,
                "completed": {
                    "token": entry["token"],
                    "path": str(entry["path"]),
                    "size": entry["size"],
                    "durationMs": entry["durationMs"],
                    "width": entry["width"],
                    "height": entry["height"],
                    "autoStopReason": entry["autoStopReason"],
                },
            }
            status = {**status, "recording": rec}
        except Exception:  # noqa: BLE001
            pass
    result = {**status, "control": _mirror_control_state(status)}
    _maybe_warn_slow_mirror_status((time.perf_counter() - started_at) * 1000.0)
    return result


def handle_mirror_record_start(params: dict) -> dict:
    started_at = time.perf_counter()
    key, session_id = _validate_control_context(params)
    token = secrets.token_urlsafe(18)
    RECORDING_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(RECORDING_DIR, 0o700)
    except OSError:
        pass
    target = RECORDING_DIR / (token + ".mp4")
    state = _MIRROR.start_recording(
        session_id=session_id,
        device_key=key,
        recording_id=token,
        target_path=target,
    )
    _log("mirror.record.start ok=1 ms=%.1f" % ((time.perf_counter() - started_at) * 1000.0))
    return {
        "recordingId": token,
        "active": bool(state.get("active", True)),
        "durationMs": int(state.get("durationMs") or 0),
        "bytes": int(state.get("bytes") or 0),
    }


def handle_mirror_record_stop(params: dict) -> dict:
    started_at = time.perf_counter()
    key, session_id = _validate_control_context(params)
    info = _MIRROR.stop_recording(session_id=session_id, device_key=key)
    entry = _register_recording(info)
    _log(
        "mirror.record.stop ok=1 durationMs=%d bytes=%d ms=%.1f"
        % (entry["durationMs"], entry["size"], (time.perf_counter() - started_at) * 1000.0)
    )
    return {
        "token": entry["token"],
        "path": str(entry["path"]),
        "size": entry["size"],
        "durationMs": entry["durationMs"],
        "width": entry["width"],
        "height": entry["height"],
        "autoStopReason": entry["autoStopReason"],
    }


def handle_mirror_record_release(params: dict) -> dict:
    token = params.get("token")
    if not isinstance(token, str) or not (16 <= len(token) <= 128):
        raise RuntimeError("录屏令牌不正确。")
    with _RECORDINGS_LOCK:
        entry = _RECORDINGS.pop(token, None)
    if entry is not None:
        _release_recording_entry(entry)
    clear_completed = getattr(_MIRROR, "clear_completed_recording", None)
    if callable(clear_completed):
        clear_completed(token)
    return {"released": True}


def handle_mirror_clipboard_get(params: dict) -> dict:
    started_at = time.perf_counter()
    key, session_id = _validate_control_context(params)
    copy = params.get("copy", False)
    if not isinstance(copy, bool):
        raise RuntimeError("剪贴板参数不正确。")
    if copy and _MIRROR.status().get("deviceKind") == "iphone":
        _ANDROID_MCP.interrupt(manual=True)
    channel = _mirror_clipboard_channel(session_id, key)
    text = channel.get_clipboard(copy=copy)
    _validate_control_context(params)  # 等待期间切设备，不把旧手机文字交给新窗口。
    _check_windows_iphone_control(_MIRROR.status())
    if copy:
        _log(
            "mirror.clipboard get copy=1 hasText=%d ms=%.1f"
            % (int(text is not None), (time.perf_counter() - started_at) * 1000.0)
        )
    return {"text": text}


def handle_mirror_clipboard_set(params: dict) -> dict:
    started_at = time.perf_counter()
    text = params.get("text")
    size = len(text_bytes(text))
    paste = params.get("paste", False)
    if not isinstance(paste, bool):
        raise RuntimeError("剪贴板参数不正确。")
    key, session_id = _validate_control_context(params)
    if paste and _MIRROR.status().get("deviceKind") == "iphone":
        _ANDROID_MCP.interrupt(manual=True)
    channel = _mirror_clipboard_channel(session_id, key)
    channel.set_clipboard(text, paste=paste)
    _validate_control_context(params)
    _log(
        "mirror.clipboard set paste=%d bytes=%d ms=%.1f"
        % (int(paste), size, (time.perf_counter() - started_at) * 1000.0)
    )
    return {"ok": True}


def _mirror_clipboard_channel(session_id: str, key: str):
    status = _MIRROR.status()
    _check_windows_iphone_control(status)
    if status.get("deviceKind") == "android":
        return _MIRROR.android_session(session_id, key).control_channel()
    ios_finder = getattr(_MIRROR, "ios_coredevice_session", None)
    unified = ios_finder(session_id, key) if callable(ios_finder) else None
    if unified is not None:
        channel = unified.control_channel()
        if channel.status().get("clipboard") is True:
            return channel
    with _MIRROR_INPUT_LOCK:
        generation = _MIRROR_INPUT_GENERATION
    controller = _mirror_control_for_active_session(session_id, key, generation)
    if not isinstance(controller, IOSCoreDeviceController) or controller.status().get("clipboard") is not True:
        raise RuntimeError("请先连接支持纯文本剪贴板的 iPhone USB 控制。")
    return controller


def _stop_mirror_for_shutdown() -> None:
    _stop_clipboard_watch()
    _close_ios_clipboard_control()
    _ANDROID_MCP.configure(None)
    _invalidate_mirror_input_queue()
    _close_mirror_control()
    try:
        _MIRROR.stop()
    except Exception:  # noqa: BLE001
        pass
    _clear_all_recordings()


def _mcp_ios_session(session_id: str, key: str) -> IOSMcpSession | None:
    status = _MIRROR.status()
    if status.get("deviceKind") != "iphone":
        return None
    if (sys.platform not in {"darwin", "win32"} or not status.get("active") or status.get("transport") != "h264"
            or status.get("sessionId") != session_id or status.get("deviceKey") != key):
        raise AndroidMcpError("mirror_unavailable")
    width, height = status.get("width"), status.get("height")
    if type(width) is not int or type(height) is not int or not 0 < width < height:
        raise AndroidMcpError("ios_portrait_required")
    with _MIRROR_INPUT_LOCK:
        generation = _MIRROR_INPUT_GENERATION
    controller = None
    with _MIRROR_CONTROL_LOCK:
        cached = _MIRROR_CONTROL
        if (isinstance(cached, IOSCoreDeviceController) and not cached.closed
                and _MIRROR_CONTROL_OWNER == (session_id, key, generation)
                and cached.status().get("ready") is True):
            controller = cached
    if controller is None:
        # Windows 的 CoreDevice 画面与控制共用同一个 helper，控制通道不会
        # 写进 _MIRROR_CONTROL；MCP 必须复用该 unified 会话，不能另起一个
        # helper 争用 USB。macOS 仍优先使用预连的独立控制器。
        ios_finder = getattr(_MIRROR, "ios_coredevice_session", None)
        unified = ios_finder(session_id, key) if callable(ios_finder) else None
        if unified is not None:
            try:
                channel = unified.control_channel()
            except Exception:  # noqa: BLE001 - 控制尚未就绪时按固定码拒绝
                channel = None
            if (channel is not None and not channel.closed
                    and channel.status().get("ready") is True):
                controller = channel
    if controller is None:
        raise AndroidMcpError("ios_control_required")
    return IOSMcpSession(controller, width, height, generation)


def _mcp_result(operation: Callable) -> dict:
    try:
        return operation()
    except AndroidMcpError as exc:
        return {"errorCode": exc.code}
    except Exception:
        # MCP 错误只能是固定码，不能携带 ADB 输出、设备 ID、路径或图片内容。
        return {"errorCode": "internal_error"}


def handle_mcp_configure(params: dict) -> dict:
    def configure():
        if set(params) != {"grant"}:
            raise AndroidMcpError("invalid_request")
        _ANDROID_MCP.configure(params.get("grant"))
        return {"ok": True}
    return _mcp_result(configure)


def handle_mcp_cancel(params: dict) -> dict:
    def cancel():
        _ANDROID_MCP.cancel(params.get("grant"), params.get("operationId"))
        return {"ok": True}
    return _mcp_result(cancel)


def handle_mcp_ios_policy(params: dict) -> dict:
    def set_policy():
        allowed, revision = params.get("allowed"), params.get("revision")
        if (type(allowed) is not bool or type(revision) is not int or not 0 < revision < 2 ** 53
                or set(params) != {"allowed", "revision", "deviceKey", "sessionId"}):
            raise AndroidMcpError("invalid_request")
        try:
            key, session_id = _validate_control_context(params)
        except RuntimeError:
            raise AndroidMcpError("device_changed") from None
        if sys.platform not in {"darwin", "win32"} or _MIRROR.status().get("deviceKind") != "iphone":
            raise AndroidMcpError("unsupported")
        _ANDROID_MCP.set_ios_policy(session_id, key, allowed, revision)
        return {"ok": True}
    return _mcp_result(set_policy)


def handle_mcp_capture(params: dict) -> dict:
    def capture():
        session_id, key = params.get("sessionId"), params.get("deviceKey")
        if not isinstance(session_id, str) or not isinstance(key, str) or not key or not session_id:
            raise AndroidMcpError("invalid_request")
        png, metadata = _ANDROID_MCP.capture(params.get("grant"), session_id, key, params.get("operationId"))
        # 仍复用已有的有界临时预览令牌，不把数 MB base64 塞进 2 MiB JSONL 管道。
        token = secrets.token_urlsafe(18)
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        target = PREVIEW_DIR / (token + ".png")
        # PNG 可能含敏感画面：只允许当前系统用户读取，并拒绝替换既有文件。
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(png)
            _register_preview({"token": token, "path": target, "source": None, "cleanup": True})
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return {**metadata, "token": token, "path": str(target), "size": len(png)}
    return _mcp_result(capture)


def handle_mcp_interact(params: dict) -> dict:
    def interact():
        event = params.get("event")
        if not isinstance(event, dict):
            raise AndroidMcpError("invalid_request")
        return _ANDROID_MCP.interact(params.get("grant"), params.get("operationId"), event)
    return _mcp_result(interact)


def _clipboard_watch_device(params: dict) -> tuple[str, str, str]:
    """校验设备参数并返回 (key, kind, identifier)；规则与 mirror.start 一致。"""
    key = params.get("deviceKey")
    if not isinstance(key, str) or not key:
        raise RuntimeError("设备参数不正确。")
    snapshot = _devices_snapshot()
    if snapshot.get("activeKey") != key:
        raise RuntimeError("设备已切换，请重新连接。")
    device = next((item for item in snapshot["devices"] if item.get("key") == key), None)
    if device is None:
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    kind = str(device.get("kind") or "")
    if kind != "android":
        raise RuntimeError("只有 Android 设备支持后台剪贴板同步。")
    detail = str(device.get("detail") or "")
    if "未授权" in detail or "离线" in detail:
        raise RuntimeError("Android 设备未授权或离线，无法同步剪贴板。")
    identifier = str(device.get("identifier") or "")
    if not identifier:
        raise RuntimeError("无法识别当前 Android 设备。")
    return key, kind, identifier


def handle_clipboard_watch_start(params: dict) -> dict:
    global _CLIPBOARD_WATCH
    session_id = params.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        raise RuntimeError("剪贴板同步参数不正确。")
    key, _kind, identifier = _clipboard_watch_device(params)
    _stop_clipboard_watch()
    started_at = time.perf_counter()
    watch = AndroidClipboardWatch(
        identifier=identifier,
        session_id=session_id,
        adb_path=_resolve_adb_path(),
    )
    try:
        watch.start()
    except Exception:
        watch.stop()
        _log(
            "clipboard.watch start failed ms=%.1f"
            % ((time.perf_counter() - started_at) * 1000.0)
        )
        raise
    with _CLIPBOARD_WATCH_LOCK:
        _CLIPBOARD_WATCH = watch
    _log(
        "clipboard.watch start done ms=%.1f device=%s"
        % ((time.perf_counter() - started_at) * 1000.0, _device_tag(key))
    )
    return {"active": True, "sessionId": session_id}


def handle_clipboard_watch_read(params: dict) -> dict:
    watch = _current_clipboard_watch(params.get("sessionId"))
    return {"text": watch.get_clipboard(copy=False)}


def handle_clipboard_watch_set(params: dict) -> dict:
    """无投屏快捷粘贴：经既有控制-only 会话写入文字并触发粘贴。"""
    started_at = time.perf_counter()
    text = params.get("text")
    if not isinstance(text, str):
        raise RuntimeError("剪贴板文字格式不正确。")
    paste = params.get("paste", False)
    if not isinstance(paste, bool):
        raise RuntimeError("剪贴板参数不正确。")
    key, _kind, identifier = _clipboard_watch_device(params)
    watch = _current_clipboard_watch(params.get("sessionId"))
    if watch.identifier != identifier:
        raise RuntimeError("设备已切换，请重新粘贴文字。")
    watch.set_clipboard(text, paste=paste)
    # 等待期间切换设备/断开：不把后续状态记到新设备上。
    _clipboard_watch_device(params)
    _log(
        "clipboard.watch set paste=%d bytes=%d ms=%.1f device=%s"
        % (
            int(paste),
            len(text.encode("utf-8")),
            (time.perf_counter() - started_at) * 1000.0,
            _device_tag(key),
        )
    )
    return {"ok": True}


def handle_clipboard_watch_stop(params: dict) -> dict:
    session_id = params.get("sessionId")
    with _CLIPBOARD_WATCH_LOCK:
        watch = _CLIPBOARD_WATCH
    if watch is not None and (
        not isinstance(session_id, str) or watch.session_id == session_id
    ):
        _stop_clipboard_watch()
        return {"stopped": True}
    return {"stopped": False}


def handle_ios_clipboard_ensure(params: dict) -> dict:
    """预热或健康检查未投屏 iPhone 常驻剪贴板会话；预期内不可用返回 ready=False 而不抛错。"""
    key_param = params.get("deviceKey")
    if not isinstance(key_param, str) or not key_param:
        raise RuntimeError("设备参数不正确。")
    try:
        key, identifier = _ios_clipboard_target(params)
    except RuntimeError as exc:
        return {"ready": False, "message": str(exc)}
    controller, error = _ensure_ios_clipboard_control(key, identifier)
    if controller is None:
        return {"ready": False, "message": error or "iPhone USB 剪贴板尚未就绪，请稍后重试。"}
    return {"ready": True}


def _retire_ios_clipboard_control_if_broken(controller: IOSCoreDeviceController) -> None:
    """通道已断开/超时时退役本地缓存，下次粘贴/截图自动重连；不影响已发出的动作。"""
    global _IOS_CLIPBOARD_CONTROL, _IOS_CLIPBOARD_DEVICE_KEY, _IOS_CLIPBOARD_EPOCH
    st = controller.status()
    to_close: IOSCoreDeviceController | None = None
    if controller.closed or st.get("ready") is not True:
        with _IOS_CLIPBOARD_LOCK:
            if _IOS_CLIPBOARD_CONTROL is controller:
                to_close = controller
                _IOS_CLIPBOARD_CONTROL = None
                _IOS_CLIPBOARD_DEVICE_KEY = None
                _IOS_CLIPBOARD_EPOCH += 1
    if to_close is not None:
        _close_controller_quietly(to_close)


def _force_retire_ios_clipboard_control(controller: IOSCoreDeviceController) -> None:
    """强制退役指定的常驻会话缓存（如远端隧道已失效但本地尚未收到退出事件）。"""
    global _IOS_CLIPBOARD_CONTROL, _IOS_CLIPBOARD_DEVICE_KEY, _IOS_CLIPBOARD_EPOCH
    to_close: IOSCoreDeviceController | None = None
    with _IOS_CLIPBOARD_LOCK:
        if _IOS_CLIPBOARD_CONTROL is controller:
            to_close = controller
            _IOS_CLIPBOARD_CONTROL = None
            _IOS_CLIPBOARD_DEVICE_KEY = None
            _IOS_CLIPBOARD_EPOCH += 1
    if to_close is not None:
        _close_controller_quietly(to_close)


def handle_ios_clipboard_paste(params: dict) -> dict:
    """未投屏 iPhone 手动粘贴：写入电脑纯文本到手机剪贴板并触发 Cmd+V。"""
    global _IOS_CLIPBOARD_CONTROL, _IOS_CLIPBOARD_DEVICE_KEY, _IOS_CLIPBOARD_EPOCH
    text = params.get("text")
    data = text_bytes(text)
    paste = params.get("paste", True)
    if not isinstance(paste, bool):
        raise RuntimeError("剪贴板参数不正确。")
    if not data:
        raise RuntimeError("电脑剪贴板没有可粘贴的纯文本。")
    key, identifier = _ios_clipboard_target(params)
    started_at = time.perf_counter()
    with _IOS_CLIPBOARD_PASTE_LOCK:
        controller, error = _ensure_ios_clipboard_control(key, identifier)
        if controller is None:
            raise RuntimeError(error or "iPhone USB 剪贴板尚未就绪，请稍后重试。")
        with _IOS_CLIPBOARD_LOCK:
            current = _IOS_CLIPBOARD_CONTROL is controller and _IOS_CLIPBOARD_DEVICE_KEY == key
        if not current:
            raise RuntimeError("iPhone 剪贴板会话已变化，请重试。")
        # 真正写手机前最后确认一次仍是未投屏且未切设备。
        _ios_clipboard_target(params)
        try:
            controller.set_clipboard(text, paste=paste)
        except MirrorControlError as exc:
            # 已发出的内容不重放；断链则退役缓存，下次手动操作自动重连。
            _retire_ios_clipboard_control_if_broken(controller)
            raise RuntimeError(str(exc) or "粘贴文字失败，请稍后重试。") from None
        # 等待期间切设备/开始投屏：不把成功记到新状态（文字已写入原目标手机）。
        _ios_clipboard_target(params)
    _log(
        "ios.clipboard paste paste=%d bytes=%d ms=%.1f device=%s"
        % (int(paste), len(data), (time.perf_counter() - started_at) * 1000.0, _device_tag(key))
    )
    return {"ok": True}


def handle_ios_clipboard_stop(params: dict) -> dict:
    """释放未投屏 iPhone 常驻会话；总是递增代次以作废在飞启动。"""
    return {"stopped": _close_ios_clipboard_control()}


def handle_ios_screenshot_capture(params: dict) -> dict:
    """未投屏 iPhone F3 截图：复用常驻 CoreDevice 会话经 ScreenCaptureService 截屏并返回 PNG 预览令牌。

    与 Android 截图一致的边界：不经过投屏窗口；主进程读完文件后释放预览令牌并删除临时 PNG。
    """
    key, identifier = _ios_clipboard_target(params, action_label="截图")
    started_at = time.perf_counter()
    png = None
    with _IOS_SCREENSHOT_LOCK:
        for attempt in range(2):
            with _IOS_CLIPBOARD_LOCK:
                prev_controller = (
                    _IOS_CLIPBOARD_CONTROL
                    if _IOS_CLIPBOARD_DEVICE_KEY == key
                    else None
                )
            controller, error = _ensure_ios_clipboard_control(key, identifier)
            if controller is None:
                raise RuntimeError(error or "iPhone USB 控制尚未就绪，请保持手机解锁后重试。")
            was_reused = prev_controller is not None and controller is prev_controller
            with _IOS_CLIPBOARD_LOCK:
                current = _IOS_CLIPBOARD_CONTROL is controller and _IOS_CLIPBOARD_DEVICE_KEY == key
            if not current:
                raise RuntimeError("iPhone 控制会话已变化，请重新截图。")
            _ios_clipboard_target(params, action_label="截图")
            try:
                png = controller.screenshot_capture()
                break
            except CoreDeviceMcpError as exc:
                if attempt == 0 and was_reused and exc.code in {"ios_capture_unavailable", "timeout"}:
                    _force_retire_ios_clipboard_control(controller)
                    key, identifier = _ios_clipboard_target(params, action_label="截图")
                    _log("ios.screenshot stale_session_retry device=%s" % _device_tag(key))
                    continue
                _retire_ios_clipboard_control_if_broken(controller)
                if exc.code == "timeout":
                    raise RuntimeError("iPhone 截图超时，请点亮屏幕后重试。") from None
                raise RuntimeError(error_message_for_code(exc.code) or "iPhone 截图失败，请稍后重试。") from None
            except MirrorControlError as exc:
                is_hard_timeout = str(exc) == error_message_for_code("TimeoutError")
                if attempt == 0 and was_reused and not is_hard_timeout:
                    _force_retire_ios_clipboard_control(controller)
                    key, identifier = _ios_clipboard_target(params, action_label="截图")
                    _log("ios.screenshot stale_session_retry device=%s" % _device_tag(key))
                    continue
                _retire_ios_clipboard_control_if_broken(controller)
                raise RuntimeError(str(exc) or "iPhone 截图失败，请稍后重试。") from None
        # 截图等待期间切设备或开始投屏：不把旧手机画面交给新目标。
        _ios_clipboard_target(params, action_label="截图")
    if not isinstance(png, bytes) or len(png) < 33 or png[:8] != b"\x89PNG\r\n\x1a\n" or png[12:16] != b"IHDR":
        raise RuntimeError("iPhone 截图解码失败，请重试。")
    if len(png) > MAX_SCREENSHOT_BYTES:
        raise RuntimeError("截图数据超过 20 MB，已拒绝处理。")
    width = int.from_bytes(png[16:20], "big")
    height = int.from_bytes(png[20:24], "big")
    if not (0 < width <= 20000 and 0 < height <= 20000):
        raise RuntimeError("iPhone 截图尺寸无效，请重试。")
    token = secrets.token_urlsafe(18)
    try:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        target = PREVIEW_DIR / (token + ".png")
        target.write_bytes(png)
    except OSError as exc:
        raise RuntimeError("无法保存 iPhone 屏幕截图。") from exc
    _log(
        "ios.screenshot capture bytes=%d ms=%.1f device=%s"
        % (len(png), (time.perf_counter() - started_at) * 1000.0, _device_tag(key))
    )
    return _register_screen_capture(key, target, width, height, len(png))


def _resolve_harmony_hdc_path(device_key: str) -> Path:
    """解析可用的 HDC 可执行文件路径；优先复用当前 Provider 已发现的路径。"""
    try:
        provider = _provider()
    except Exception:
        provider = None
    candidates: list[object] = []
    if provider is not None:
        providers_map = getattr(provider, "providers", None)
        if isinstance(providers_map, dict):
            candidates.append(providers_map.get(device_key))
        candidates.append(getattr(provider, "harmony_scanner", None))
        candidates.append(provider)
    for candidate in candidates:
        hdc_path = getattr(candidate, "hdc_path", None)
        path_obj: Path | None = None
        if isinstance(hdc_path, Path):
            path_obj = hdc_path
        elif isinstance(hdc_path, str) and hdc_path:
            path_obj = Path(hdc_path)
        if path_obj is not None:
            try:
                if path_obj.is_file():
                    return path_obj
            except OSError:
                continue
    app_module = _load_app()
    found = app_module.HarmonyMediaProvider._find_hdc()
    if found is None:
        raise RuntimeError(
            "未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"
        )
    return Path(found)


def _harmony_clipboard_target(params: dict, *, action_label: str = "粘贴文字") -> tuple[str, str]:
    """校验未投屏 HarmonyOS 截图或粘贴的目标并返回 (deviceKey, HDC identifier)。"""
    key = params.get("deviceKey")
    if not isinstance(key, str) or not key:
        raise RuntimeError("设备参数不正确。")
    if _MIRROR.status().get("active"):
        raise RuntimeError(f"投屏期间请在投屏窗口{action_label}。")
    snapshot = _devices_snapshot()
    if snapshot.get("activeKey") != key:
        raise RuntimeError("设备已切换，请重新选择手机。")
    device = next((item for item in snapshot["devices"] if item.get("key") == key), None)
    if device is None:
        raise RuntimeError("该设备已经断开，请刷新设备列表。")
    kind = str(device.get("kind") or "")
    if kind != "harmony":
        raise RuntimeError("当前设备不是 HarmonyOS 设备。")
    detail = str(device.get("detail") or "")
    detail_lower = detail.lower()
    if "未授权" in detail or "等待 USB 调试授权" in detail or "unauthorized" in detail_lower:
        raise RuntimeError("请解锁鸿蒙设备，并在开发者选项中允许 USB 调试授权。")
    if "离线" in detail or "offline" in detail_lower:
        raise RuntimeError("鸿蒙设备当前离线，请重新连接后重试。")
    if "hdc " in detail_lower and "hdc usb 调试已连接" not in detail_lower:
        raise RuntimeError("鸿蒙设备当前不可用，请重新连接并解锁设备后重试。")
    identifier = str(device.get("identifier") or "")
    if not identifier:
        raise RuntimeError("无法识别当前 HarmonyOS 设备。")
    return key, identifier


def _run_harmony_hdc(
    hdc_path: Path,
    identifier: str,
    args: list[str],
    *,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    command = [str(hdc_path), "-t", identifier, *args]
    creationflags = (
        getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        if sys.platform == "win32"
        else 0
    )
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("HDC 操作超时，请保持鸿蒙设备解锁并重新连接。") from None
    except FileNotFoundError:
        raise RuntimeError(
            "未找到 HDC，请安装 DevEco Studio/HarmonyOS SDK，或设置 PHONE_MEDIA_HDC。"
        ) from None
    except OSError:
        raise RuntimeError("无法启动 HDC，请检查 HDC 安装环境后重试。") from None


def _hdc_command_failed(combined: str) -> bool:
    lowered = combined.lower()
    return any(
        marker in lowered
        for marker in (
            "[fail]",
            "connect server failed",
            "target not found",
            "not match target",
            "transfer fail",
            "file send fail",
            "no space",
        )
    )


_HARMONY_PASTE_TOTAL_TIMEOUT_SECONDS = 40.0
_HARMONY_CLEANUP_TIMEOUT_SECONDS = 3.0
_HARMONY_NO_TESTHELPER_MARKER = "__PMD_NO_TESTHELPER__"
_HARMONY_REMOTE_REMOVED_MARKER = "__PMD_REMOTE_REMOVED__"
_HARMONY_TESTHELPER_RC_PREFIX = "__PMD_TESTHELPER_RC__="


def _remaining_harmony_timeout(
    deadline: float,
    cap: float,
    *,
    min_required: float = 0.5,
) -> float:
    remaining = deadline - time.monotonic()
    if remaining < min_required:
        raise RuntimeError("HDC 操作超时，请保持鸿蒙设备解锁并重新连接。")
    return min(cap, remaining)


def _harmony_screen_deadline(params: dict) -> float:
    """将主进程发起时的截止时间转换一次，之后排队和 HDC 全部使用单调时钟。"""
    remaining = _HARMONY_SCREEN_BUDGET
    expires = params.get("expiresAtMs")
    if expires is not None:
        if type(expires) is not int or not 0 < expires < 2**53:
            raise RuntimeError("截图参数不正确。")
        remaining = min(remaining, expires / 1000 - time.time())
    return time.monotonic() + remaining


def _check_harmony_screen(deadline: float) -> None:
    if _STOP.is_set():
        raise RuntimeError("设备服务正在退出，已取消截图。")
    if time.monotonic() >= deadline:
        raise RuntimeError("鸿蒙截屏请求已超时，请重新截图。")


def _receive_harmony_screen(hdc_path: Path, identifier: str, target: Path, deadline: float) -> int:
    """用临时文件传 PNG，避开 HDC 文本通道。远端路径不含用户输入或本地令牌。"""
    remote = f"/data/local/tmp/pmd-screen-{secrets.token_hex(12)}.png"
    # HDC 的退出码可能是 0；仅在截屏和取大小都成功时输出标记，超限不下载。
    command = (
        f"umask 077; uitest screenCap -p {remote} && "
        f"n=$(wc -c < {remote}) && echo __PMD_SCREEN_SIZE__=$n"
    )
    _check_harmony_screen(deadline)
    shot_timeout = _remaining_harmony_timeout(deadline, 12.0)
    try:
        shot = _run_harmony_hdc(
            hdc_path, identifier, ["shell", command],
            timeout=shot_timeout,
        )
        _check_harmony_screen(deadline)
        output = f"{shot.stdout}\n{shot.stderr}"
        match = re.search(r"(?m)^__PMD_SCREEN_SIZE__=[ \t]*(\d{1,16})[ \t]*\r?$", shot.stdout)
        if shot.returncode != 0 or _hdc_command_failed(output) or not match:
            if "uitest: not found" in output.lower() or "inaccessible or not found" in output.lower():
                raise RuntimeError("当前鸿蒙设备缺少 uitest 工具，无法截屏。")
            raise RuntimeError("鸿蒙设备截屏失败，请确认设备已解锁并允许 USB 调试。")
        size = int(match.group(1))
        if size <= 0:
            raise RuntimeError("鸿蒙设备截图为空，请重试。")
        if size > MAX_SCREENSHOT_BYTES:
            raise RuntimeError("截图数据超过 20 MB，已拒绝处理。")
        received = _run_harmony_hdc(
            hdc_path, identifier, ["file", "recv", remote, str(target)],
            timeout=_remaining_harmony_timeout(deadline, 12.0),
        )
        if (
            received.returncode != 0
            or _hdc_command_failed(f"{received.stdout}\n{received.stderr}")
            or not target.is_file()
            or target.stat().st_size != size
        ):
            raise RuntimeError("鸿蒙设备截图传输失败，请检查 USB 连接后重试。")
        return size
    finally:
        # 截屏超时、传输中断或切换设备时，也只清理本次请求在原设备创建的文件。
        try:
            result = _run_harmony_hdc(
                hdc_path, identifier, ["shell", f"rm -f {remote} && echo {_HARMONY_REMOTE_REMOVED_MARKER}"],
                timeout=_HARMONY_CLEANUP_TIMEOUT_SECONDS,
            )
            if result.returncode != 0 or _HARMONY_REMOTE_REMOVED_MARKER not in result.stdout.splitlines():
                _log("harmony.screenshot cleanup failed")
        except RuntimeError:
            _log("harmony.screenshot cleanup failed")


def _capture_harmony_screen(params: dict) -> dict:
    # 仅由分发器写入内部单调时间，直接调用时也按相同的预算执行。
    deadline = params.get("_screenDeadline")
    if deadline is None:
        deadline = _harmony_screen_deadline(params)
    _check_harmony_screen(deadline)
    if not _HARMONY_SCREEN_LOCK.acquire(blocking=False):
        raise RuntimeError("正在获取屏幕截图，请稍候。")
    try:
        return _capture_harmony_screen_locked(params, deadline)
    finally:
        _HARMONY_SCREEN_LOCK.release()


def _capture_harmony_screen_locked(params: dict, deadline: float) -> dict:
    started = time.monotonic()
    epoch = _media_device_epoch()
    key, identifier = _harmony_clipboard_target(params, action_label="截图")
    hdc_path = _resolve_harmony_hdc_path(key)
    target = PREVIEW_DIR / (secrets.token_urlsafe(18) + ".png")
    registered = False
    try:
        PREVIEW_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        _restrict_preview_mode(PREVIEW_DIR, 0o700)
        size = _receive_harmony_screen(hdc_path, identifier, target, deadline)
        _check_harmony_screen(deadline)
        _restrict_preview_mode(target, 0o600)
        # 复用已有 PNG 签名、像素上限和 CRC 校验，保留原始分辨率，不重编码。
        with target.open("rb") as stream:
            width, height = png_dimensions(stream.read(size))
        current = _harmony_clipboard_target(params, action_label="截图")
        if current != (key, identifier) or _media_device_epoch() != epoch:
            raise RuntimeError("设备已切换，请重新截图。")
        _check_harmony_screen(deadline)
        result = _register_screen_capture(key, target, width, height, size)
        registered = True
        _log(
            "harmony.screenshot capture bytes=%d ms=%.1f device=%s"
            % (size, (time.monotonic() - started) * 1000.0, _device_tag(key))
        )
        return result
    except AndroidMcpError:
        raise RuntimeError("鸿蒙设备截图无效，请重新截屏。") from None
    except OSError:
        raise RuntimeError("无法保存鸿蒙设备截图，请检查电脑可用空间。") from None
    finally:
        if not registered:
            _release_preview_entry({"path": target, "cleanup": True})


class _HarmonyPasteboardUnsupported(RuntimeError):
    """当前鸿蒙固件缺少 testhelper 或不支持剪贴板服务，可安全回退到 uitest uiInput text。"""


def _format_harmony_paste_error(combined: str, *, stage: str = "uitest") -> str:
    """将常见 HDC / uitest 报错映射为中文提示，不泄露原始设备号、临时路径或剪贴板文字。"""
    lowered = combined.lower()
    if any(marker in lowered for marker in ("unauthorized", "permission denied", "未授权")):
        return "请解锁鸿蒙设备，并在开发者选项中允许 USB 调试授权。"
    if any(
        marker in lowered
        for marker in (
            "target not found",
            "not match target",
            "offline",
            "connect server failed",
            "disconnected",
        )
    ):
        return "鸿蒙设备未连接或已离线，请重新连接后重试。"
    if "no space" in lowered:
        return "鸿蒙设备存储空间不足，无法粘贴文字。"
    if "text is too long" in lowered:
        return "文字超过鸿蒙设备剪贴板上限，无法粘贴。"
    if "set pasteboard data failed" in lowered or "setpastedata failed" in lowered:
        return "写入鸿蒙设备剪贴板失败，请保持手机解锁并处于可输入界面后重试。"
    if "accessibilityuitestability" in lowered or "connect to accessibility" in lowered:
        return "鸿蒙界面输入服务暂不可用，请保持手机解锁并稍后重试。"
    if (
        "uitest: not found" in lowered
        or "uitest: inaccessible or not found" in lowered
        or (stage == "uitest" and "inaccessible or not found" in lowered)
    ):
        return "当前鸿蒙设备缺少 uitest 工具，无法粘贴文字。"
    return "向鸿蒙设备粘贴文字失败，请确保手机已解锁并点中输入框后重试。"


def _harmony_paste_chunks(text: str) -> tuple[str, ...]:
    """规避实测鸿蒙 uitest uiInput text 将精确参数 "help" 解释为帮助命令的固件行为。"""
    if text == "help":
        return ("he", "lp")
    return (text,)


def _harmony_run_with_remote_text(
    hdc_path: Path,
    identifier: str,
    text: str,
    command_body: str,
    *,
    timeout: float,
    deadline: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """将原始 UTF-8 写入远端临时文件并在 shell 变量 $t 中执行 command_body，保证本地与远端清理。"""
    if deadline is None:
        deadline = time.monotonic() + max(timeout + 10.0, _HARMONY_PASTE_TOTAL_TIMEOUT_SECONDS)
    remote_path = f"/data/local/tmp/pmd-paste-{secrets.token_hex(6)}.txt"
    local_path: str | None = None
    needs_remote_cleanup = False
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            prefix="pmd-harmony-paste-",
            suffix=".txt",
            delete=False,
        ) as temp_file:
            local_path = temp_file.name
            temp_file.write(text.encode("utf-8"))
        send_timeout = _remaining_harmony_timeout(deadline, 10.0)
        # 先在 file send 前标记待清理，避免传输超时或部分写入失败残留明文临时文件。
        needs_remote_cleanup = True
        # 先关闭本地文件句柄再交给 hdc file send，避免 Windows 共享锁报错。
        send_res = _run_harmony_hdc(
            hdc_path,
            identifier,
            ["file", "send", local_path, remote_path],
            timeout=send_timeout,
        )
        send_combined = f"{send_res.stdout}\n{send_res.stderr}"
        if send_res.returncode != 0 or _hdc_command_failed(send_combined):
            raise RuntimeError(_format_harmony_paste_error(send_combined, stage="send"))
        shell_timeout = _remaining_harmony_timeout(deadline, timeout)
        shell_cmd = (
            f"trap 'rm -f {remote_path}' EXIT; "
            f"t=$(cat {remote_path} && printf x) || exit 1; "
            f"rm -f {remote_path}; "
            f"printf '%s\\n' {_HARMONY_REMOTE_REMOVED_MARKER}; "
            "t=${t%x}; "
            f"{command_body}"
        )
        run_res = _run_harmony_hdc(
            hdc_path,
            identifier,
            ["shell", shell_cmd],
            timeout=shell_timeout,
        )
        if _HARMONY_REMOTE_REMOVED_MARKER in (run_res.stdout or "").splitlines():
            needs_remote_cleanup = False
        return run_res
    finally:
        if local_path is not None:
            try:
                os.unlink(local_path)
            except OSError:
                pass
        if needs_remote_cleanup:
            try:
                _run_harmony_hdc(
                    hdc_path,
                    identifier,
                    ["shell", f"rm -f {remote_path}"],
                    timeout=_HARMONY_CLEANUP_TIMEOUT_SECONDS,
                )
            except Exception:
                pass


def _parse_harmony_testhelper_stdout(stdout: str) -> tuple[str, int | None]:
    """剔除清理与退出码标记，拆分直连 PTY 的 testhelper 输出与远端退出码。"""
    output_lines: list[str] = []
    testhelper_rc: int | None = None
    for line in (stdout or "").splitlines():
        if line == _HARMONY_REMOTE_REMOVED_MARKER:
            continue
        if line.startswith(_HARMONY_TESTHELPER_RC_PREFIX):
            raw_rc = line[len(_HARMONY_TESTHELPER_RC_PREFIX):].strip()
            try:
                testhelper_rc = int(raw_rc)
            except ValueError:
                testhelper_rc = None
            continue
        output_lines.append(line)
    return "\n".join(output_lines), testhelper_rc


def _harmony_paste_via_pasteboard(
    hdc_path: Path,
    identifier: str,
    text: str,
    *,
    timeout: float = 15.0,
    deadline: float | None = None,
) -> None:
    """首选路径：两步独立直连 PTY 的 hdc shell（写剪贴板确认成功后再发 Ctrl+V 2072+2038）。"""
    # 真机实测 testhelper set-pastedata 会将精确 "--" 吞成空串且仍报告成功，直接走回退路径。
    if text == "--":
        raise _HarmonyPasteboardUnsupported()
    if deadline is None:
        deadline = time.monotonic() + max(timeout + 10.0, _HARMONY_PASTE_TOTAL_TIMEOUT_SECONDS)
    # 实测 HarmonyOS /bin/testhelper 在管道 $(...) 或文件重定向下退出时不 flush stdio，
    # 导致输出全丢；因此禁止捕获其 stdout，改为直连 PTY 并显式打印远端退出码标记。
    command_body = (
        "if command -v testhelper >/dev/null 2>&1; then "
        'testhelper set-pastedata "$t"; '
        f"printf '%s%d\\n' {_HARMONY_TESTHELPER_RC_PREFIX} \"$?\"; "
        f"else printf '%s\\n' {_HARMONY_NO_TESTHELPER_MARKER}; fi"
    )
    run_res = _harmony_run_with_remote_text(
        hdc_path,
        identifier,
        text,
        command_body,
        timeout=timeout,
        deadline=deadline,
    )
    pasteboard_stdout, testhelper_rc = _parse_harmony_testhelper_stdout(run_res.stdout)
    step1_combined = f"{pasteboard_stdout}\n{run_res.stderr}"
    step1_lower = step1_combined.lower()
    step1_lines = set(pasteboard_stdout.splitlines())
    pasteboard_set = (
        run_res.returncode == 0
        and testhelper_rc == 0
        and not _hdc_command_failed(step1_combined)
        and "pasteboard text set successfully" in pasteboard_stdout.lower()
    )
    if not pasteboard_set:
        if (
            _HARMONY_NO_TESTHELPER_MARKER in step1_lines
            or _HARMONY_NO_TESTHELPER_MARKER.lower() in step1_lower
            or "testhelper: not found" in step1_lower
            or "testhelper: inaccessible or not found" in step1_lower
            or "pasteboard is not supported" in step1_lower
            or "pasteboard feature is not supported" in step1_lower
            or "operation is not supported" in step1_lower
        ):
            raise _HarmonyPasteboardUnsupported()
        raise RuntimeError(_format_harmony_paste_error(step1_combined, stage="pasteboard"))
    key_timeout = _remaining_harmony_timeout(deadline, timeout)
    key_res = _run_harmony_hdc(
        hdc_path,
        identifier,
        ["shell", "uitest uiInput keyEvent 2072 2038"],
        timeout=key_timeout,
    )
    key_combined = f"{key_res.stdout}\n{key_res.stderr}"
    key_lower = key_combined.lower()
    if (
        key_res.returncode != 0
        or "[fail]" in key_lower
        or _hdc_command_failed(key_combined)
        or "no error" not in (key_res.stdout or "").lower()
    ):
        raise RuntimeError(_format_harmony_paste_error(key_combined, stage="uitest"))


def _harmony_paste_chunk(
    hdc_path: Path,
    identifier: str,
    chunk: str,
    *,
    timeout: float = 25.0,
    deadline: float | None = None,
) -> None:
    """兼容回退路径：直接调用 uitest uiInput text 注入焦点输入框。"""
    run_res = _harmony_run_with_remote_text(
        hdc_path,
        identifier,
        chunk,
        'uitest uiInput text "$t"',
        timeout=timeout,
        deadline=deadline,
    )
    cleaned_stdout = "\n".join(
        line
        for line in (run_res.stdout or "").splitlines()
        if line != _HARMONY_REMOTE_REMOVED_MARKER
    )
    run_combined = f"{cleaned_stdout}\n{run_res.stderr}"
    run_lower = run_combined.lower()
    if (
        run_res.returncode != 0
        or "[fail]" in run_lower
        or _hdc_command_failed(run_combined)
        or "no error" not in cleaned_stdout.lower()
    ):
        raise RuntimeError(_format_harmony_paste_error(run_combined, stage="uitest"))


def handle_harmony_clipboard_paste(params: dict) -> dict:
    """未投屏 HarmonyOS 手动粘贴：优先剪贴板整段秒贴，老固件自动回退 uitest uiInput text。"""
    text = params.get("text")
    data = text_bytes(text)
    if not data:
        raise RuntimeError("电脑剪贴板没有可粘贴的纯文本。")
    key, identifier = _harmony_clipboard_target(params)
    hdc_path = _resolve_harmony_hdc_path(key)
    started_at = time.perf_counter()
    deadline = time.monotonic() + _HARMONY_PASTE_TOTAL_TIMEOUT_SECONDS
    mode = "pasteboard"
    chunk_count = 1
    if not _HARMONY_CLIPBOARD_PASTE_LOCK.acquire(blocking=False):
        raise RuntimeError("上一次鸿蒙粘贴仍在进行中，请稍后再试。")
    try:
        # 真正写手机前再次核验目标未切换、未断开、未进入投屏。
        current_key, current_identifier = _harmony_clipboard_target(params)
        if current_key != key or current_identifier != identifier:
            raise RuntimeError("设备已切换，请重新选择手机。")
        try:
            _harmony_paste_via_pasteboard(hdc_path, identifier, text, deadline=deadline)
        except _HarmonyPasteboardUnsupported:
            chunks = _harmony_paste_chunks(text)
            mode = "uitest_text"
            chunk_count = len(chunks)
            for chunk in chunks:
                _harmony_paste_chunk(hdc_path, identifier, chunk, deadline=deadline)
        # 等待期间切设备/断开：不把成功记到新状态。
        _harmony_clipboard_target(params)
    except Exception as exc:
        _log(
            "harmony.clipboard paste failed mode=%s class=%s ms=%.1f device=%s"
            % (mode, type(exc).__name__, (time.perf_counter() - started_at) * 1000.0, _device_tag(key))
        )
        raise
    finally:
        _HARMONY_CLIPBOARD_PASTE_LOCK.release()
    _log(
        "harmony.clipboard paste mode=%s bytes=%d chunks=%d ms=%.1f device=%s"
        % (
            mode,
            len(data),
            chunk_count,
            (time.perf_counter() - started_at) * 1000.0,
            _device_tag(key),
        )
    )
    return {"ok": True}


def _stop_harmony_capture_for_shutdown() -> None:
    # 先阻止新命令。已发出的单步 HDC 有 12 秒上限，另留 3 秒在原设备删除临时文件。
    # os._exit 不执行其他线程的 finally，必须在清理本机预览和回复 shutdown 前等待。
    _STOP.set()
    if _HARMONY_SCREEN_LOCK.acquire(timeout=17.0):
        _HARMONY_SCREEN_LOCK.release()
    else:
        _log("harmony.screenshot shutdown wait timed out")


def handle_shutdown(params: dict) -> dict:
    _connection_log("sidecar shutdown begin")
    _stop_harmony_capture_for_shutdown()
    _stop_mirror_for_shutdown()
    _stop_automation_for_shutdown()
    _stop_apk_for_shutdown()
    _stop_ios_app_for_shutdown()
    provider = _PROVIDER
    if provider is not None:
        try:
            provider.close()
        except Exception:
            pass
    try:
        if PREVIEW_DIR.is_dir():
            for pattern in ("*.jpg", "*.png"):
                for leftover in PREVIEW_DIR.glob(pattern):
                    leftover.unlink(missing_ok=True)
        if PREVIEW_ENCODED_DIR.is_dir():
            for pattern in ("*.jpg", "*.part"):
                for leftover in PREVIEW_ENCODED_DIR.glob(pattern):
                    leftover.unlink(missing_ok=True)
        with _PREVIEW_ENCODED_LOCK:
            _PREVIEW_ENCODED_META.clear()
    except OSError:
        pass
    _connection_log("sidecar shutdown done")
    return {"ok": True}


HANDLERS = {
    "mcp.configure": handle_mcp_configure,
    "mcp.capture": handle_mcp_capture,
    "mcp.interact": handle_mcp_interact,
    "mcp.cancel": handle_mcp_cancel,
    "mcp.ios-policy": handle_mcp_ios_policy,
    "ping": handle_ping,
    "devices.refresh": handle_devices_refresh,
    "devices.select": handle_devices_select,
    "settings.set-iphone-channel": handle_set_iphone_channel,
    "media.list": handle_media_list,
    "media.thumbnail": handle_media_thumbnail,
    "media.preview": handle_media_preview,
    "media.release-preview": handle_media_release_preview,
    "media.copy-source": handle_media_copy_source,
    "device.capture-screen": handle_device_capture_screen,
    "device.capture-screen.save-gallery": handle_device_capture_screen_save_gallery,
    "apk.install": handle_apk_install,
    "apk.cancel": handle_apk_cancel,
    "ios.app.install": handle_ios_app_install,
    "ios.app.cancel": handle_ios_app_cancel,
    "automation.run": handle_automation_run,
    "automation.stop": handle_automation_stop,
    "automation.next": handle_automation_next,
    "mirror.start": handle_mirror_start,
    "mirror.stop": handle_mirror_stop,
    "mirror.status": handle_mirror_status,
    "mirror.record.start": handle_mirror_record_start,
    "mirror.record.stop": handle_mirror_record_stop,
    "mirror.record.release": handle_mirror_record_release,
    "mirror.control.start": handle_mirror_control_start,
    "mirror.control.stop": handle_mirror_control_stop,
    "mirror.input": handle_mirror_input,
    "mirror.clipboard.get": handle_mirror_clipboard_get,
    "mirror.clipboard.set": handle_mirror_clipboard_set,
    "clipboard.watch.start": handle_clipboard_watch_start,
    "clipboard.watch.read": handle_clipboard_watch_read,
    "clipboard.watch.set": handle_clipboard_watch_set,
    "clipboard.watch.stop": handle_clipboard_watch_stop,
    "ios.clipboard.ensure": handle_ios_clipboard_ensure,
    "ios.clipboard.paste": handle_ios_clipboard_paste,
    "ios.clipboard.stop": handle_ios_clipboard_stop,
    "ios.screenshot.capture": handle_ios_screenshot_capture,
    "harmony.clipboard.paste": handle_harmony_clipboard_paste,
    "shutdown": handle_shutdown,
}


# ---------- 主循环 ----------

def _dispatch_line(line: str) -> None:
    if not line:
        return
    if len(line) > MAX_REQUEST_LINE_CHARS:
        _fail(0, "请求过大，已拒绝。", "request_too_large")
        return
    try:
        request = json.loads(line)
    except json.JSONDecodeError:
        _fail(0, "请求不是合法 JSON。", "invalid_request")
        return
    if not isinstance(request, dict):
        _fail(0, "请求格式不正确。", "invalid_request")
        return
    request_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}
    if (
        not isinstance(request_id, int)
        or not isinstance(method, str)
        or not isinstance(params, dict)
    ):
        _fail(0, "请求格式不正确。", "invalid_request")
        return
    if method not in HANDLERS:
        _fail(request_id, "未知方法：" + method, "unknown_method")
        return
    _debug("submit " + method + " #" + str(request_id))
    if (
        method == "device.capture-screen"
        and isinstance(params.get("deviceKey"), str)
        and params["deviceKey"].startswith("harmony:")
    ):
        try:
            params["_screenDeadline"] = _harmony_screen_deadline(params)
        except RuntimeError as exc:
            _fail(request_id, str(exc))
            return
        executor = _HARMONY_SCREEN_EXECUTOR
    elif method == "media.release-preview" and _is_screen_preview(params):
        # 截屏令牌只需删除本地文件。媒体池繁忙时，不能让剪贴板成功还要等待 10 秒。
        executor = _CONTROL_EXECUTOR
    elif method in _MIRROR_EXECUTOR_METHODS:
        executor = _MIRROR_EXECUTOR
    elif method in _MCP_EXECUTOR_METHODS:
        executor = _MCP_EXECUTOR
    elif method in _HARMONY_CLIPBOARD_EXECUTOR_METHODS:
        executor = _HARMONY_CLIPBOARD_EXECUTOR
    elif method in _CONTROL_METHODS:
        executor = _CONTROL_EXECUTOR
    else:
        executor = _EXECUTOR
    try:
        executor.submit(_run_handler, request_id, method, params)
    except RuntimeError:
        # 理论主循环在 shutdown 后不再分发；这里兜住「执行池已关闭」的窗口，
        # 至少给渲染层一个明确错误而不是静默丢请求。
        _fail(request_id, "服务正在退出。", "shutting_down")


def _run_handler(request_id: int, method: str, params: dict) -> None:
    started_at = time.perf_counter()
    _debug("start " + method + " #" + str(request_id))
    try:
        result = HANDLERS[method](params)
    except Exception as exc:  # noqa: BLE001
        message = str(exc).strip() or type(exc).__name__
        if os.environ.get("PHONE_MEDIA_SIDECAR_DEBUG") == "1":
            _log(traceback.format_exc())
        _fail(request_id, message)
        return
    _debug(
        "done %s #%d ms=%.1f"
        % (method, request_id, (time.perf_counter() - started_at) * 1000.0)
    )
    _ok(request_id, result)
    if method == "shutdown":
        _shutdown_executors()
        os._exit(0)


def _read_request_chunk(size: int = 65536) -> bytes:
    """读取一条或多条 JSONL 请求。

    macOS 上 adb 等子进程可能把共享的 stdin open file description 改成
    非阻塞模式（O_NONBLOCK 属于打开文件描述，而不是单个 fd，子进程改动
    会影响父进程）。表现为阻塞读取立即返回 EAGAIN，而 sys.stdin.buffer
    会把 EAGAIN 当作 EOF，导致 sidecar 在 media.list 期间提前退出。
    这里每轮都恢复阻塞模式，并在遇到 EAGAIN 时用 select 等待后重试。

    fd 0 在 main() 里已被换成 /dev/null，协议数据只从 _isolate_protocol_stdin()
    复制出来的私有 fd 读，因此子进程无法偷走请求行。
    """
    fd = _PROTOCOL_FD
    if os.name == "nt":
        # Windows 的 select 只支持 socket，不能用来等 stdin 管道；管道本身是
        # 阻塞读，也不需要 set_blocking。这里直接阻塞 os.read，避免进入
        # BlockingIOError -> select 分支（也不能把管道改成非阻塞模式）。
        while True:
            try:
                return os.read(fd, size)
            except InterruptedError:
                continue
            except OSError as exc:
                _log("protocol fd read failed: " + type(exc).__name__)
                return b""
    while True:
        try:
            os.set_blocking(fd, True)
        except OSError:
            pass
        try:
            return os.read(fd, size)
        except BlockingIOError:
            try:
                select.select([fd], [], [], 1.0)
            except (InterruptedError, OSError):
                pass
        except InterruptedError:
            continue
        except OSError as exc:
            # 协议 fd 被意外关闭时不能死循环；交给主循环按 EOF 退出。
            _log("protocol fd read failed: " + type(exc).__name__)
            return b""


def _handle_termination_signal(signum, frame) -> None:  # noqa: ANN001
    """Electron 直接结束 sidecar 前先杀脚本进程组，避免留下孤儿脚本。"""

    _log("received signal " + str(signum) + ", stopping automation")
    _connection_log("sidecar signal signum=" + str(signum))
    _stop_harmony_capture_for_shutdown()
    _stop_mirror_for_shutdown()
    _stop_automation_for_shutdown()
    _stop_apk_for_shutdown()
    _stop_ios_app_for_shutdown()
    _shutdown_executors()
    os._exit(0)


def _install_signal_handlers() -> None:
    for signum in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(signum, _handle_termination_signal)
        except (ValueError, OSError):
            pass


def _ensure_utf8_streams() -> None:
    """Windows 下即使调用方未传 PYTHONIOENCODING，协议管道也固定按 UTF-8 输出。"""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("_", "-")
        if callable(reconfigure) and encoding not in ("utf-8", "utf8"):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main() -> None:
    _ensure_utf8_streams()
    # 必须在打印 ready 之前隔离：主进程看到 ready 才开始写请求，此后的任何
    # 子进程（adb shell/hdc/ffmpeg/自动化脚本）都拿不到协议管道。
    _isolate_protocol_stdin()
    _install_connection_diagnostics()
    _log_connection_start()
    _connection_log(
        "sidecar ready ms=%.0f" % ((time.monotonic() - _CONNECTION_STARTED_AT) * 1000)
    )
    _log("ready protocol=" + str(SIDECAR_PROTOCOL))
    threading.Thread(
        target=_sweep_stale_ios_app_workdirs,
        name="pmd-ios-app-sweep",
        daemon=True,
    ).start()
    _install_signal_handlers()
    if os.environ.get("PHONE_MEDIA_SIDECAR_DEBUG") == "1":
        threading.Thread(target=_watch_fd0, name="pmd-fd0-watch", daemon=True).start()
    # 直接读 fd 0，而不是 sys.stdin.buffer：后者在部分 macOS/Python 组合下
    # 会在长时间后台任务期间被意外置为已关闭，导致主循环提前结束。
    pending = b""
    _debug(
        "stdin loop start fd0=" + _fd0_state() + " " + _protocol_fd_state()
    )
    while True:
        chunk = _read_request_chunk()
        _debug("read chunk " + str(len(chunk)))
        if not chunk:
            break
        pending += chunk
        while b"\n" in pending:
            raw_line, pending = pending.split(b"\n", 1)
            if _STOP.is_set():
                break
            _dispatch_line(raw_line.decode("utf-8", "replace").strip())
        # 注意：这里不能因为 _STOP 已置位就退出。shutdown 处理器会在写完
        # 响应后自行 os._exit(0)，主线程若抢先退出会把响应截断。
    _log(
        "stdin closed, exiting fd0="
        + _fd0_state()
        + " "
        + _protocol_fd_state()
        + " stdin_closed="
        + str(sys.stdin.closed)
        + " buffer_closed="
        + str(getattr(sys.stdin, "buffer", None) and sys.stdin.buffer.closed)
    )
    _connection_log("sidecar stdin closed, exiting")
    _stop_harmony_capture_for_shutdown()
    _stop_mirror_for_shutdown()
    _stop_automation_for_shutdown()
    _stop_apk_for_shutdown()
    _stop_ios_app_for_shutdown()
    _shutdown_executors()
    os._exit(0)


if __name__ == "__main__":
    main()
