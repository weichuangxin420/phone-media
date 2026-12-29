"""iPhone USB 投屏与控制的标准库进程桥；不在 Provider 进程导入第三方 SDK。"""
from __future__ import annotations

from collections.abc import Callable
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time

from android_control import text_bytes
from mirror_control import MirrorControlError

MAX_LINE_BYTES = 512 * 1024
MCP_PNG_LIMIT = 20 * 1024 * 1024
_MCP_ERROR_CODES = frozenset({"backlight_off", "orientation_unavailable", "ios_capture_unavailable", "invalid_image", "too_large",
                             "timeout", "manual_control", "cancelled", "not_ready"})
_CREATION_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
_SAFE_LOG_RE = re.compile(r"^[A-Za-z0-9_.:=,/+ -]{1,240}$")
_SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:+-]{1,64}$")


def _screenshot_open_flags() -> int:
    """Windows 没有 O_NOFOLLOW/O_NONBLOCK；缺失时按 0 处理，POSIX 保持原标志。"""
    return (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))


def _screenshot_mode_ok(mode: int, *, platform: str | None = None) -> bool:
    """POSIX 拒绝组/其他用户可读写；Windows 的 st_mode 权限位无意义，交给 ACL。"""
    if (platform or sys.platform) == "win32":
        return True
    return not (mode & 0o077)


ERRORS = {
    "developer_image_required": "这台 iPhone 已开启开发者模式，但还没有准备好开发者镜像。点击「准备并连接控制」并确认：应用会向 Apple 申请临时开发者镜像，请保持解锁并联网；重启后需重新准备。",
    "services_unavailable": "未发现 iPhone 开发控制服务。请保持手机解锁，点击“准备并连接控制”或右侧 Dock 的“准备 USB 控制（开发者镜像）”后重连。",
    "developer_mode_required": "请先在 iPhone 设置中开启开发者模式，再重新连接。应用不会代为开启或重启手机。",
    "local_xcode_ddi_missing": "本机缺少 Xcode 开发者镜像，请先通过 Xcode 安装设备支持。",
    "ddi_download_failed": "下载 Apple 开发者镜像组件失败，请检查网络连接后重试。",
    "existing_image_not_replaced": "手机已有开发者镜像但控制服务不可用；请通过 Xcode 检查，应用不会替换现有镜像。",
    "ddi_installed_services_unavailable": "开发者镜像已存在，但服务尚未就绪；请保持手机解锁后重新连接。",
    "ddi_install_not_confirmed": "未能确认开发者镜像已就绪，请保持手机解锁后重试。",
    "ddi_confirmation_pending": "镜像请求已送达，但确认超时；请解锁手机，稍后重新连接，不要重复准备镜像。",
    "runtime_invalid": "iPhone USB 控制运行时不完整或 Python 版本不匹配，请重新准备组件。",
    "ambiguous_display": "无法唯一确认当前手机屏幕，已拒绝启动。",
    "ambiguous_touchscreen": "无法唯一确认当前触摸屏，已拒绝注入触控。",
    "ambiguous_usb_device": "检测到多台匹配的 USB iPhone，已拒绝连接以避免误控。",
    "usb_device_not_found": "未在纯 USB 通道上检测到所选 iPhone，请检查数据线连接并确认已安装 Apple USB 驱动。",
    "not_paired": "请先解锁 iPhone 并在手机上点击“信任此电脑”后重试。",
    "UserspaceTunnelUnavailableError": "当前手机未开放免驱动 USB 隧道服务（需要 iOS 17.4+ 且开启开发者模式）。",
    "stream_owner_unconfirmed": "无法确认投屏或控制会话的归属，连接未启动。",
    "media_session_in_use": "手机已有开发投屏会话；若刚断开本应用，请等约 20 秒重试，否则先关闭其他开发投屏。不会强制关闭其他会话。",
    "camera_or_mic_in_use": "手机正在使用相机或麦克风（如相机、语音备忘录），请先在手机上退出相关应用后再投屏。",
    "unsupported_ios": "当前纯 USB 投屏与高级控制需要 iOS 27 或更新版本。",
    "stream_stalled": "iPhone USB 通道已停止，请重新连接。",
    "invalid_text": "文字包含不支持的字符。",
    "text_too_large": "文字不能超过 64 KB。",
    "invalid_input": "iPhone 输入参数不正确。",
    "unsupported_input": "iPhone 暂不支持这个输入操作。",
    "clipboard_unavailable": "手机剪贴板不是可用的纯文本，未读取图片或文件。",
    "clipboard_changed": "手机剪贴板在读取期间发生变化，请重试。",
    "clipboard_not_confirmed": "手机未确认收到完整文字，请重试。",
    "backlight_off": "请先点亮 iPhone 屏幕后再截图。",
    "orientation_unavailable": "当前 iPhone 屏幕方向暂不可识别，请解锁后重试。",
    "ios_capture_unavailable": "当前 iPhone 截图服务不可用，请确认开发者镜像已挂载后重试。",
    "invalid_image": "iPhone 截图数据无效，请重试。",
    "too_large": "iPhone 截图超过 20 MB 上限，无法复制。",
    "not_ready": "iPhone USB 控制尚未连接。",
    "timeout": "iPhone 请求超时，请保持手机解锁后重试。",
    "TimeoutError": "iPhone 请求超时，请保持手机解锁后重新连接。",
    "CryptexdError": "Apple 开发者镜像准备失败，请保持手机解锁后重试。",
    "URLError": "无法通过已验证的 HTTPS 连接 Apple 授权服务，请检查网络与系统证书。",
    "HTTPError": "Apple 授权服务暂未接受请求，请检查网络后重试。",
}
STAGE_MESSAGES = {
    "checking_device": "正在检查 iPhone 开发者模式状态…",
    "opening_tunnel": "正在建立 iPhone USB 通道…",
    "downloading_ddi": "正在下载并缓存 Apple 开发者镜像组件…",
    "reading_local_image": "正在读取开发者镜像组件…",
    "apple_authorization": "正在向 Apple 请求临时开发者镜像授权…",
    "installing_temporary_image": "正在向 iPhone 挂载临时开发者镜像，请保持手机解锁…",
}
PREPARATION_CODES = frozenset({
    "developer_image_required",
    "services_unavailable",
    "local_xcode_ddi_missing",
    "ddi_download_failed",
})


class CoreDeviceMcpError(MirrorControlError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _default_log(message: str) -> None:
    try:
        sys.stderr.write("[sidecar] mirror.control " + message + "\n")
        sys.stderr.flush()
    except OSError:
        pass


def _safe_token(value: object, fallback: str = "unknown") -> str:
    raw = str(value or "").strip()
    return raw if _SAFE_TOKEN_RE.fullmatch(raw) else fallback


def error_message_for_code(
    code: object,
    *,
    platform_name: str | None = None,
    ios_version: str | None = None,
) -> str | None:
    plat = sys.platform if platform_name is None else platform_name
    ver_prefix = f"当前手机为 iOS {ios_version}；" if ios_version else ""
    if plat == "win32" and code == "ConnectionFailedToUsbmuxdError":
        return ("无法连接 Apple 移动设备服务。请在 Windows 上安装或打开“Apple 设备”（Apple Devices），"
                "用 USB 重新连接并解锁 iPhone，点按“信任此电脑”，确认侧栏显示手机后重试。")
    if plat == "win32" and code == "usb_device_not_found":
        return "Apple 设备服务未找到所选 iPhone。请用 USB 重新连接，在“Apple 设备”侧栏确认这台手机后重试。"
    if plat == "win32" and code == "not_paired":
        return "这台 iPhone 尚未信任电脑。请打开“Apple 设备”，解锁手机并点按“信任此电脑”后重试。"
    if plat == "win32" and code == "developer_mode_required":
        return "请在 iPhone 的“设置 → 隐私与安全性 → 开发者模式”中手动开启，按手机提示完成后重新连接。"
    if code == "developer_image_required" and plat == "win32":
        return (
            "这台 iPhone 已开启开发者模式，但还没有准备好开发者镜像。请保持手机解锁，"
            "点击“准备 USB 投屏与控制”完成准备；临时镜像在手机重启后失效。"
        )
    if code == "services_unavailable" and plat == "win32":
        return (
            "未发现 iPhone 开发投屏与控制服务。请确认手机已解锁、开发者模式已开启，"
            "并点击“准备 USB 投屏与控制”后重试。"
        )
    if code == "unsupported_ios":
        if plat == "darwin":
            return ver_prefix + "当前 USB 高级控制需要 iOS 27 或更新；仍可使用原有投屏与蓝牙后备控制。"
        return ver_prefix + "当前纯 USB 投屏与高级控制需要 iOS 27 或更新版本。"
    if isinstance(code, str):
        return ERRORS.get(code)
    return None


def _candidate_paths() -> tuple[Path, Path]:
    desktop = Path(__file__).resolve().parent.parent
    helper = desktop / "coredevice_helper" / "bootstrap.py"
    bundled = desktop / "native" / "coredevice-runtime"
    default = bundled if (bundled / "manifest.json").is_file() else desktop / "artifacts" / "coredevice-runtime"
    runtime = Path(os.environ.get("PMD_COREDEVICE_RUNTIME", str(default)))
    return helper, runtime


def has_coredevice_runtime() -> bool:
    if sys.platform not in {"darwin", "win32"}:
        return False
    helper, runtime = _candidate_paths()
    manifest_file = runtime / "manifest.json"
    if not helper.is_file() or not manifest_file.is_file():
        return False
    try:
        raw = manifest_file.read_bytes()
        if len(raw) > 512 * 1024:
            return False
        manifest = json.loads(raw)
    except (OSError, ValueError, UnicodeError):
        return False
    return (
        isinstance(manifest, dict)
        and manifest.get("platform") == sys.platform
        and manifest.get("pymobiledevice3") == "11.52.1"
    )


def control_paths() -> tuple[Path, Path]:
    if sys.platform not in {"darwin", "win32"}:
        raise MirrorControlError("当前系统平台不支持 iPhone USB 高级控制。")
    helper, runtime = _candidate_paths()
    if not helper.is_file() or not (runtime / "manifest.json").is_file():
        raise MirrorControlError("未打包 iPhone USB 控制组件，请按部署说明准备独立 CoreDevice 运行时。")
    return helper, runtime


class IOSCoreDeviceController:
    """One helper, one selected device, one mirror-generation lease."""

    def __init__(
        self,
        identifier: str,
        *,
        prepare_image: bool = False,
        allow_ddi_download: bool = False,
        video_port: int | None = None,
        video_token: str | None = None,
        audio: bool = False,
        no_aux: bool = False,
        log: Callable[[str], None] | None = None,
        wait_for_initial_state: bool = True,
    ) -> None:
        if not identifier:
            raise MirrorControlError("无法确认所选 iPhone，已拒绝启动控制。")
        helper, runtime = control_paths()
        self._log_fn: Callable[[str], None] = _default_log if log is None else log
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._next_id = 0
        self._closed = False
        self._landscape = False
        self._seen = threading.Event()
        self._ready_or_done = threading.Event()
        self._last_error_code: str | None = None
        self._last_ios_version: str | None = None
        self._started_at = time.perf_counter()
        self._state = {"supported": True, "ready": False, "phase": "starting", "transport": "coredevice",
                       "message": "正在连接 iPhone USB 控制…", "hostName": "", "supportedKeys": [],
                       "textInput": False, "clipboard": False, "nativeScroll": False, "needsPreparation": False}
        env = dict(os.environ, PMD_COREDEVICE_ID=identifier, PMD_COREDEVICE_RUNTIME=str(runtime),
                   PYTHONDONTWRITEBYTECODE="1")
        args = [sys.executable, "-I", "-B", str(helper)]
        if prepare_image:
            args.append("--confirm-apple-personalization")
            if allow_ddi_download or sys.platform == "win32":
                args.append("--allow-ddi-download")
        if no_aux and video_port is not None:
            raise ValueError("no_aux 不能与画面采集同时使用")
        if no_aux:
            args.append("--no-aux")
        if video_port is not None and video_token is not None:
            args.append("--video")
            env["PMD_COREDEVICE_VIDEO_PORT"] = str(int(video_port))
            env["PMD_COREDEVICE_VIDEO_TOKEN"] = str(video_token)
        if audio and video_port is not None and video_token is not None:
            args.append("--audio")
        self._emit_log(
            "coredevice spawn platform=%s prepare=%d video=%d audio=%d"
            % (sys.platform, int(bool(prepare_image)), int(video_port is not None), int(bool(audio)))
        )
        try:
            self._process = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=env,
                bufsize=0,
                creationflags=_CREATION_FLAGS,
            )
        except OSError as exc:
            self._emit_log("coredevice spawn_failed class=" + _safe_token(type(exc).__name__))
            raise MirrorControlError("无法启动 iPhone USB 控制组件。") from exc
        self._reader = threading.Thread(target=self._read, daemon=True, name="pmd-coredevice")
        self._reader.start()
        if wait_for_initial_state:
            self._seen.wait(2)

    def _emit_log(self, message: str) -> None:
        fn = getattr(self, "_log_fn", None)
        if callable(fn):
            try:
                fn(message)
            except Exception:
                pass

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or self._process.poll() is not None

    @property
    def last_error_code(self) -> str | None:
        with self._lock:
            return self._last_error_code

    @property
    def last_ios_version(self) -> str | None:
        with self._lock:
            return getattr(self, "_last_ios_version", None)

    def wait_settled(self, timeout: float) -> bool:
        return self._ready_or_done.wait(timeout)

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def set_geometry(self, width: object, height: object) -> None:
        if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width and height:
            self._landscape = width > height

    def _consume(self, item: dict) -> None:
        event_kind = item.get("event")
        if event_kind == "log":
            msg = str(item.get("msg") or "").strip()
            if _SAFE_LOG_RE.fullmatch(msg):
                self._emit_log("coredevice " + msg)
            return
        log_line: str | None = None
        with self._lock:
            if event_kind == "state":
                phase = item.get("phase")
                if phase not in {"starting", "connecting", "connected", "error"}:
                    return
                code = item.get("code")
                stage = item.get("stage")
                raw_ios = item.get("iosVersion")
                safe_ios = (
                    raw_ios
                    if isinstance(raw_ios, str) and re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}", raw_ios)
                    else None
                )
                ready = phase == "connected" and item.get("ready") is True
                if phase == "error":
                    self._last_error_code = code if isinstance(code, str) else "unknown"
                    self._last_ios_version = safe_ios
                elif ready:
                    self._last_error_code = None
                    self._last_ios_version = None
                mapped = error_message_for_code(code, ios_version=safe_ios)
                if ready:
                    message = "iPhone USB 控制已连接。"
                elif mapped:
                    message = mapped
                elif phase != "error" and isinstance(stage, str) and stage in STAGE_MESSAGES:
                    message = STAGE_MESSAGES[stage]
                elif phase != "error":
                    message = "正在连接 iPhone USB 控制…"
                else:
                    message = "iPhone USB 控制失败，请保持解锁后重试。"
                keys = [
                    key for key in item.get("supportedKeys", [])
                    if key in {"home", "power", "volume_up", "volume_down", "enter", "delete", "copy", "select_all"}
                ]
                self._state.update(
                    phase=phase,
                    ready=ready,
                    message=message,
                    needsPreparation=code in PREPARATION_CODES,
                    supportedKeys=keys,
                    textInput=ready and item.get("textInput") is True,
                    clipboard=ready and item.get("clipboard") is True,
                    nativeScroll=ready and item.get("nativeScroll") is True,
                )
                self._seen.set()
                if ready or phase == "error":
                    if hasattr(self, "_ready_or_done"):
                        self._ready_or_done.set()
                started_at = getattr(self, "_started_at", None)
                elapsed = int(round((time.perf_counter() - started_at) * 1000)) if isinstance(started_at, float) else 0
                log_line = (
                    "coredevice state phase=%s ready=%d code=%s stage=%s keys=%d clipboard=%d ms=%d"
                    % (
                        _safe_token(phase),
                        int(ready),
                        _safe_token(code, "-"),
                        _safe_token(stage, "-"),
                        len(keys),
                        int(bool(self._state.get("clipboard"))),
                        elapsed,
                    )
                )
            else:
                pending = self._pending.get(item.get("id"))
                if pending:
                    event, response = pending
                    response.update(item)
                    event.set()
        if log_line:
            self._emit_log(log_line)

    def _read(self) -> None:
        raw = self._process.stdout
        assert raw is not None
        stream = io.BufferedReader(raw)
        try:
            while line := stream.readline(MAX_LINE_BYTES + 1):
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    break
                item = json.loads(line)
                if not isinstance(item, dict):
                    break
                self._consume(item)
        except (OSError, ValueError, UnicodeError):
            pass
        finally:
            stream.close()
            unexpected_exit = False
            with self._lock:
                if not self._closed:
                    unexpected_exit = self._state.get("phase") != "error"
                    if self._state.get("phase") != "error":
                        self._state.update(
                            ready=False,
                            phase="error",
                            textInput=False,
                            clipboard=False,
                            nativeScroll=False,
                            message="iPhone USB 控制组件已退出，请重新连接控制。",
                        )
                    else:
                        self._state.update(ready=False, textInput=False, clipboard=False, nativeScroll=False)
                for event, response in self._pending.values():
                    response.update(ok=False, code="not_ready")
                    event.set()
            self._seen.set()
            if hasattr(self, "_ready_or_done"):
                self._ready_or_done.set()
            rc = self._process.poll()
            if unexpected_exit:
                self._emit_log("coredevice reader_eof unexpected=1 rc=" + _safe_token(rc, "running"))

    def _request(self, op: str, *, timeout: float = 4, **values) -> dict:
        # Serial writes AND responses preserve touch/key/clipboard ordering.
        with self._write_lock:
            with self._lock:
                if self._closed or (op != "close" and not self._state["ready"]):
                    raise MirrorControlError(ERRORS["not_ready"])
                self._next_id += 1
                request_id = self._next_id
                event, response = threading.Event(), {}
                self._pending[request_id] = (event, response)
            try:
                payload = (json.dumps({"id": request_id, "op": op, **values}, ensure_ascii=False) + "\n").encode("utf-8")
                if len(payload) > MAX_LINE_BYTES:
                    raise MirrorControlError("iPhone 控制请求超过大小限制。")
                assert self._process.stdin is not None
                self._process.stdin.write(payload)
                if not event.wait(timeout):
                    # A timed-out write may still reach the phone. Never reuse this
                    # lease: EOF triggers release/cleanup, and no replay is attempted.
                    with self._lock:
                        if not self._closed:
                            self._last_error_code = "TimeoutError"
                            self._state.update(
                                ready=False,
                                phase="error",
                                textInput=False,
                                clipboard=False,
                                nativeScroll=False,
                                message=ERRORS["TimeoutError"],
                            )
                    self._emit_log("coredevice rpc_timeout op=%s timeoutMs=%d" % (_safe_token(op), int(timeout * 1000)))
                    try:
                        self._process.stdin.close()
                    except OSError:
                        pass
                    raise MirrorControlError(ERRORS["TimeoutError"])
                if response.get("ok") is not True:
                    code = response.get("code")
                    if response.get("retire") is True:
                        with self._lock:
                            if not self._closed and self._state.get("phase") != "error":
                                self._last_error_code = code if isinstance(code, str) else "unknown"
                                self._state.update(
                                    ready=False,
                                    phase="error",
                                    textInput=False,
                                    clipboard=False,
                                    nativeScroll=False,
                                    message=(
                                        error_message_for_code(code)
                                        or "iPhone USB 控制连接已断开，请重新连接控制。"
                                    ),
                                )
                    self._emit_log("coredevice rpc_error op=%s code=%s" % (_safe_token(op), _safe_token(code)))
                    if (op.startswith("mcp_") or op == "screenshot_capture") and isinstance(code, str) and code in _MCP_ERROR_CODES:
                        raise CoreDeviceMcpError(code)
                    raise MirrorControlError(error_message_for_code(code) or "iPhone 控制失败，请重新连接控制。")
                return response
            except (OSError, ValueError) as exc:
                self._emit_log("coredevice rpc_broken op=%s class=%s" % (_safe_token(op), _safe_token(type(exc).__name__)))
                raise MirrorControlError("iPhone USB 控制连接已断开。") from exc
            finally:
                with self._lock:
                    self._pending.pop(request_id, None)

    def send(self, event: dict) -> None:
        if event.get("type") == "text":
            text_bytes(event.get("text"))
        self._request("input", event=event, landscape=self._landscape)

    def mcp_screenshot(self) -> bytes:
        # 图片不走 512 KiB JSONL。目录仅当前用户可读写，路径不由客户端指定。
        with tempfile.TemporaryDirectory(prefix="pmd-ios-mcp-") as directory:
            path = Path(directory) / "capture.png"
            reply = self._request("mcp_screenshot", timeout=8, target=str(path))
            size = reply.get("size")
            if type(size) is not int or not 33 <= size <= MCP_PNG_LIMIT:
                raise CoreDeviceMcpError("invalid_image")
            try:
                fd = os.open(path, _screenshot_open_flags())
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if (not stat.S_ISREG(info.st_mode)
                            or not _screenshot_mode_ok(info.st_mode)
                            or info.st_size != size):
                        raise CoreDeviceMcpError("invalid_image")
                    data = source.read(size + 1)
            except OSError:
                raise CoreDeviceMcpError("invalid_image") from None
            if len(data) != size:
                raise CoreDeviceMcpError("invalid_image")
            return data

    def mcp_touch(self, owner: str, event: dict, *, deadline: float | None = None) -> None:
        self._request("mcp_touch", owner=owner, event=event, deadline=deadline)

    def get_clipboard(self, *, copy: bool = False) -> str | None:
        value = self._request("clipboard_get", copy=copy).get("text")
        if value is not None:
            text_bytes(value)
        return value

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        text_bytes(text)
        self._request("clipboard_set", text=text, paste=paste)

    def screenshot_capture(self) -> bytes:
        """未投屏 F3 截图：复用控制会话内 ScreenCaptureService，返回校验过的 PNG 字节。"""
        with tempfile.TemporaryDirectory(prefix="pmd-ios-shot-") as directory:
            path = Path(directory) / "capture.png"
            reply = self._request("screenshot_capture", timeout=10, target=str(path))
            size = reply.get("size")
            if type(size) is not int or not 33 <= size <= MCP_PNG_LIMIT:
                raise CoreDeviceMcpError("invalid_image")
            try:
                fd = os.open(path, _screenshot_open_flags())
                with os.fdopen(fd, "rb") as source:
                    info = os.fstat(source.fileno())
                    if (not stat.S_ISREG(info.st_mode)
                            or not _screenshot_mode_ok(info.st_mode)
                            or info.st_size != size):
                        raise CoreDeviceMcpError("invalid_image")
                    data = source.read(size + 1)
            except OSError:
                raise CoreDeviceMcpError("invalid_image") from None
            if len(data) != size or data[:8] != b"\x89PNG\r\n\x1a\n":
                raise CoreDeviceMcpError("invalid_image")
            return data

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state.update(ready=False, phase="stopped", textInput=False, clipboard=False, nativeScroll=False,
                               message="iPhone USB 控制已停止。")
        if hasattr(self, "_ready_or_done"):
            self._ready_or_done.set()
        close_started = time.perf_counter()
        # EOF is also accepted during initialization; no blocking request is needed.
        with self._write_lock:
            if self._process.stdin is not None:
                try:
                    self._process.stdin.close()
                except OSError:
                    pass
        forced = "none"
        try:
            self._process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            forced = "terminate"
            self._process.terminate()
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                forced = "kill"
                self._process.kill()
                self._process.wait(timeout=2)
        self._reader.join(timeout=1)
        self._emit_log(
            "coredevice closed forced=%s ms=%d"
            % (forced, int(round((time.perf_counter() - close_started) * 1000)))
        )
