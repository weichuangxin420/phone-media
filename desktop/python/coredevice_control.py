"""iPhone USB 控制的标准库进程桥；不在 Provider 进程导入第三方 SDK。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from android_control import text_bytes
from mirror_control import MirrorControlError

MAX_LINE_BYTES = 512 * 1024
ERRORS = {
    "services_unavailable": "未发现 iPhone 开发控制服务。请先开启开发者模式，再点击“准备 USB 控制”。",
    "developer_mode_required": "请先在 iPhone 设置中开启开发者模式，再重新连接。应用不会代为开启或重启手机。",
    "local_xcode_ddi_missing": "本机缺少 Xcode 开发者镜像，请先通过 Xcode 安装设备支持。",
    "existing_image_not_replaced": "手机已有开发者镜像但控制服务不可用；请通过 Xcode 检查，应用不会替换现有镜像。",
    "ddi_installed_services_unavailable": "开发者镜像已存在，但控制服务尚未就绪；请重新连接或通过 Xcode 检查。",
    "ddi_install_not_confirmed": "未能确认开发者镜像已就绪，请通过 Xcode 检查设备支持。",
    "ddi_confirmation_pending": "镜像请求已送达，但确认超时；请解锁手机，稍后点击连接控制，不要重复准备镜像。",
    "runtime_invalid": "iPhone USB 控制运行时不完整或 Python 版本不匹配，请重新准备组件。",
    "ambiguous_display": "无法唯一确认当前手机屏幕，已拒绝注入触控。",
    "ambiguous_touchscreen": "无法唯一确认当前触摸屏，已拒绝注入触控。",
    "stream_owner_unconfirmed": "无法确认辅助控制会话的归属，USB 控制未启动。",
    "media_session_in_use": "手机已有开发投屏会话；若刚断开本应用，请等约 20 秒重试，否则先关闭其他开发投屏。不会强制关闭其他会话。",
    "unsupported_ios": "当前 USB 高级控制需要 iOS 27 或更新；仍可使用原有投屏与蓝牙后备控制。",
    "stream_stalled": "iPhone 辅助控制通道已停止，请重新连接控制。",
    "invalid_text": "文字包含不支持的字符。",
    "text_too_large": "文字不能超过 64 KB。",
    "invalid_input": "iPhone 输入参数不正确。",
    "unsupported_input": "iPhone 暂不支持这个输入操作。",
    "clipboard_unavailable": "手机剪贴板不是可用的纯文本，未读取图片或文件。",
    "clipboard_changed": "手机剪贴板在读取期间发生变化，请重试。",
    "clipboard_not_confirmed": "手机未确认收到完整文字，请重试。",
    "not_ready": "iPhone USB 控制尚未连接。",
    "TimeoutError": "iPhone 控制请求超时，请保持手机解锁后重新连接。",
    "CryptexdError": "Apple 开发者镜像准备失败，请保持手机解锁并通过 Xcode 检查设备支持。",
    "URLError": "无法通过已验证的 HTTPS 连接 Apple 授权服务，请检查网络与系统证书。",
    "HTTPError": "Apple 授权服务暂未接受请求，请检查网络后重试。",
}
PREPARATION_CODES = frozenset({"services_unavailable", "local_xcode_ddi_missing"})


def control_paths() -> tuple[Path, Path]:
    if sys.platform != "darwin":
        raise MirrorControlError("iPhone USB 高级控制本轮仅支持 macOS；Windows 暂不准备开发者镜像。")
    desktop = Path(__file__).resolve().parent.parent
    helper = desktop / "coredevice_helper" / "bootstrap.py"
    bundled = desktop / "native" / "coredevice-runtime"
    default = bundled if (bundled / "manifest.json").is_file() else desktop / "artifacts" / "coredevice-runtime"
    runtime = Path(os.environ.get("PMD_COREDEVICE_RUNTIME", str(default)))
    if not helper.is_file() or not (runtime / "manifest.json").is_file():
        raise MirrorControlError("未打包 iPhone USB 控制组件，请按部署说明准备独立 CoreDevice 运行时。")
    return helper, runtime


class IOSCoreDeviceController:
    """One helper, one selected device, one mirror-generation lease."""

    def __init__(self, identifier: str, *, prepare_image: bool = False) -> None:
        if not identifier:
            raise MirrorControlError("无法确认所选 iPhone，已拒绝启动控制。")
        helper, runtime = control_paths()
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._next_id = 0
        self._closed = False
        self._landscape = False
        self._seen = threading.Event()
        self._state = {"supported": True, "ready": False, "phase": "starting", "transport": "coredevice",
                       "message": "正在连接 iPhone USB 控制…", "hostName": "", "supportedKeys": [],
                       "textInput": False, "clipboard": False, "needsPreparation": False}
        env = dict(os.environ, PMD_COREDEVICE_ID=identifier, PMD_COREDEVICE_RUNTIME=str(runtime),
                   PYTHONDONTWRITEBYTECODE="1")
        args = [sys.executable, "-I", "-B", str(helper)]
        if prepare_image:
            args.append("--confirm-apple-personalization")
        try:
            self._process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, env=env, bufsize=0)
        except OSError as exc:
            raise MirrorControlError("无法启动 iPhone USB 控制组件。") from exc
        self._reader = threading.Thread(target=self._read, daemon=True, name="pmd-coredevice")
        self._reader.start()
        self._seen.wait(2)

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed or self._process.poll() is not None

    def status(self) -> dict:
        with self._lock:
            return dict(self._state)

    def set_geometry(self, width: object, height: object) -> None:
        if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width and height:
            self._landscape = width > height

    def _consume(self, item: dict) -> None:
        with self._lock:
            if item.get("event") == "state":
                phase = item.get("phase")
                if phase not in {"starting", "connecting", "connected", "error"}:
                    return
                code = item.get("code")
                ready = phase == "connected" and item.get("ready") is True
                self._state.update(phase=phase, ready=ready,
                                   message="iPhone USB 控制已连接。" if ready else ERRORS.get(code, "正在连接 iPhone USB 控制…" if phase != "error" else "iPhone USB 控制失败，请保持解锁后重试。"),
                                   needsPreparation=code in PREPARATION_CODES,
                                   supportedKeys=[key for key in item.get("supportedKeys", []) if key in {"home", "power", "volume_up", "volume_down", "enter", "delete", "copy", "select_all"}],
                                   textInput=ready and item.get("textInput") is True,
                                   clipboard=ready and item.get("clipboard") is True)
                self._seen.set()
            else:
                pending = self._pending.get(item.get("id"))
                if pending:
                    event, response = pending
                    response.update(item)
                    event.set()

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
            with self._lock:
                if not self._closed:
                    self._state.update(ready=False, phase="error", textInput=False, clipboard=False,
                                       message="iPhone USB 控制组件已退出，请重新连接控制。")
                for event, response in self._pending.values():
                    response.update(ok=False, code="not_ready")
                    event.set()
            self._seen.set()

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
                    self._state.update(ready=False, phase="error", textInput=False, clipboard=False,
                                       message=ERRORS["TimeoutError"])
                    try:
                        self._process.stdin.close()
                    except OSError:
                        pass
                    raise MirrorControlError(ERRORS["TimeoutError"])
                if response.get("ok") is not True:
                    raise MirrorControlError(ERRORS.get(response.get("code"), "iPhone 控制失败，请重新连接控制。"))
                return response
            except (OSError, ValueError) as exc:
                raise MirrorControlError("iPhone USB 控制连接已断开。") from exc
            finally:
                with self._lock:
                    self._pending.pop(request_id, None)

    def send(self, event: dict) -> None:
        if event.get("type") == "text":
            text_bytes(event.get("text"))
        self._request("input", event=event, landscape=self._landscape)

    def get_clipboard(self, *, copy: bool = False) -> str | None:
        value = self._request("clipboard_get", copy=copy).get("text")
        if value is not None:
            text_bytes(value)
        return value

    def set_clipboard(self, text: str, *, paste: bool = False) -> None:
        text_bytes(text)
        self._request("clipboard_set", text=text, paste=paste)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._state.update(ready=False, phase="stopped", textInput=False, clipboard=False,
                               message="iPhone USB 控制已停止。")
        # EOF is also accepted during initialization; no blocking request is needed.
        with self._write_lock:
            if self._process.stdin is not None:
                try:
                    self._process.stdin.close()
                except OSError:
                    pass
        try:
            self._process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self._process.terminate()
            try:
                self._process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait(timeout=2)
        self._reader.join(timeout=1)
