"""desktop/python/sidecar.py 的视频复制 / Android、HarmonyOS 截图 / APK 安装测试。

运行：
    python3 -m unittest discover -s desktop/tests

测试分三层：
1. 静态契约：协议版本、IPC 通道、sidecar 方法与事件名必须与 contract.ts 一致；
2. 进程内参数校验与 APK 生命周期：用假 Provider 替换 sidecar._PROVIDER，
   验证 150MB 视频上限、截图 PNG 有界返回、APK 文件校验、单实例限制、
   取消/断开终止、事件顺序与隐私（事件不含 APK 路径、设备 ID/序列号）；
3. 真实设备集成（需要真实 iPhone/Android/HarmonyOS）：通过真实 sidecar 子进程验证
   iPhone 视频复制源文件、iPhone 截图不支持错误、Android 真实截图与
   Android 无效 APK 的失败事件。没有对应设备时跳过，不伪造任何设备数据。

测试文件只写入系统临时目录并自动清理；不打印设备 ID、媒体文件名或 APK 路径。
"""
from __future__ import annotations

import json
import re
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[2]
SIDECAR_PATH = REPO_ROOT / "desktop" / "python" / "sidecar.py"
CONTRACT_PATH = REPO_ROOT / "desktop" / "src" / "shared" / "contract.ts"
PRELOAD_PATH = REPO_ROOT / "desktop" / "src" / "electron" / "preload.ts"

sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))
sys.path.insert(0, str(REPO_ROOT / "desktop" / "tests"))
sys.path.insert(0, str(REPO_ROOT))

import sidecar  # noqa: E402
from test_sidecar_automation import SidecarHarness  # noqa: E402

UNKNOWN_MEDIA_MESSAGE = "当前列表已刷新，请重新选择媒体。"
SCREENSHOT_UNSUPPORTED_MESSAGE = "当前设备不支持屏幕截图。"
APK_ACTIVE_MESSAGE = "已有 APK 正在安装，请稍候。"
APK_CANCELLED_MESSAGE = "安装已取消。"
APK_DISCONNECTED_MESSAGE = "目标设备已断开，APK 安装已终止。"
INVALID_APK_MESSAGE = "请选择有效的 .apk 安装包。"
NOT_APK_MESSAGE = "这个文件不是有效的 APK 安装包。"

# 与 app.py 同名、不同模块的取消异常，用于验证 sidecar 按类名识别取消。
ApkInstallCancelled = type("ApkInstallCancelled", (RuntimeError,), {})


class ContractCapabilityTests(unittest.TestCase):
    """协议 21 的静态契约：TS 侧与 sidecar 必须使用同一套方法/通道/事件名。"""

    def test_protocol_bumped_to_21(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        self.assertIn("export const DESKTOP_PROTOCOL_VERSION = 21;", contract)
        self.assertEqual(sidecar.SIDECAR_PROTOCOL, 21)
        self.assertIn("scannedAt: number | null", contract)
        self.assertIn("iosScreenshotsFor: string", contract)
        self.assertIn("screenshotScan?", contract)

    def test_contract_exposes_new_ipc_and_bridge(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        for channel in (
            '"pmd:set-iphone-channel"',
            '"pmd:copy-video"',
            '"pmd:capture-screen"',
            '"pmd:install-apk"',
            '"pmd:cancel-apk-install"',
            '"pmd:apk-event"',
            '"pmd:upload-logs"',
            '"pmd:mirror-clipboard"',
            '"pmd:mirror-trackpad"',
            '"pmd:mirror-trackpad-sample"',
            '"pmd:mcp-get-state"',
            '"pmd:mcp-set-enabled"',
            '"pmd:mcp-copy-config"',
            '"pmd:mcp-state"',
            '"pmd:mirror-ios-mcp-policy"',
        ):
            self.assertIn(channel, contract)
        for bridge_method in (
            "copyVideo(",
            "captureScreen(",
            "installApk(",
            "cancelApkInstall(",
            "onApkEvent(",
            "uploadLogs(",
            "mirrorClipboard(",
            "onMirrorTrackpadSample(",
            "setMirrorIosMcpPolicy(",
            "getDroppedFilePath(",
        ):
            self.assertIn(bridge_method, contract)

    def test_contract_sidecar_methods_are_registered(self) -> None:
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        block = contract.split("SIDECAR_METHODS = {", 1)[1].split("} as const", 1)[0]
        methods = re.findall(r'"([a-z][a-z0-9._-]+)"', block)
        for method in (
            "media.copy-source",
            "device.capture-screen",
            "device.capture-screen.save-gallery",
            "apk.install",
            "apk.cancel",
            "mirror.clipboard.get",
            "mirror.clipboard.set",
            "mcp.ios-policy",
        ):
            self.assertIn(method, methods)
            self.assertIn(method, sidecar.HANDLERS, "契约方法未在 sidecar 注册：" + method)
        self.assertIn("apk.event", contract)
        self.assertEqual(sidecar.APK_EVENT, "apk.event")
        self.assertIn("mirror.input-error", contract)
        self.assertEqual(sidecar.MIRROR_INPUT_ERROR_EVENT, "mirror.input-error")
        self.assertIn('mirrorWarning: "mirror.warning"', contract)
        self.assertEqual(sidecar.MIRROR_WARNING_EVENT, "mirror.warning")
        self.assertIn('deviceCaptureScreenSaveGallery: "device.capture-screen.save-gallery"', contract)
        self.assertIn("saveToGallery?: boolean;", contract)
        self.assertIn("export interface CaptureGalleryResult", contract)
        self.assertIn("captureScreen(request: CaptureScreenRequest): Promise<CaptureScreenResult>;", contract)

    def test_preload_exposes_new_capabilities(self) -> None:
        preload = PRELOAD_PATH.read_text(encoding="utf-8")
        for expected in (
            "IPC.copyVideo",
            "IPC.captureScreen",
            "IPC.installApk",
            "IPC.cancelApkInstall",
            "IPC.apkEvent",
            "IPC.uploadLogs",
            "webUtils.getPathForFile",
        ):
            self.assertIn(expected, preload)

    def test_mirror_contract_and_renderer_assets(self) -> None:
        """投屏通道/方法/preload/CSP/渲染入口必须成套存在，避免只接入一半。"""
        contract = CONTRACT_PATH.read_text(encoding="utf-8")
        for channel in (
            "pmd:mirror-open-window",
            "pmd:mirror-start",
            "pmd:mirror-stop",
            "pmd:mirror-status",
            "pmd:mirror-close-window",
            "pmd:mirror-input",
            "pmd:mirror-input-error",
            "pmd:mirror-set-always-on-top",
            "pmd:mirror-set-fullscreen",
            "pmd:mirror-window-state",
        ):
            self.assertIn(channel, contract)
        for bridge_method in (
            "openMirrorWindow(",
            "startMirror(",
            "stopMirror(",
            "getMirrorStatus(",
            "closeMirrorWindow(",
            "sendMirrorInput(",
            "onMirrorInputError(",
            "setMirrorAlwaysOnTop(",
            "setMirrorFullscreen(",
            "getMirrorWindowState(",
        ):
            self.assertIn(bridge_method, contract)

        block = contract.split("SIDECAR_METHODS = {", 1)[1].split("} as const", 1)[0]
        methods = re.findall(r'"([a-z][a-z0-9._-]+)"', block)
        for method in ("mirror.start", "mirror.stop", "mirror.status", "mirror.input"):
            self.assertIn(method, methods)
            self.assertIn(method, sidecar.HANDLERS, "投屏方法未在 sidecar 注册：" + method)

        preload = PRELOAD_PATH.read_text(encoding="utf-8")
        for expected in (
            "IPC.mirrorOpenWindow",
            "IPC.mirrorStart",
            "IPC.mirrorStop",
            "IPC.mirrorStatus",
            "IPC.mirrorCloseWindow",
            "IPC.mirrorInput",
            "IPC.mirrorInputError",
            "IPC.mirrorSetAlwaysOnTop",
            "IPC.mirrorSetFullscreen",
            "IPC.mirrorWindowState",
        ):
            self.assertIn(expected, preload)

        csp = (REPO_ROOT / "desktop" / "src" / "renderer" / "index.html").read_text(encoding="utf-8")
        self.assertIn("img-src 'self' data: media-preview: http://127.0.0.1:*;", csp)
        self.assertTrue((REPO_ROOT / "desktop" / "src" / "renderer" / "mirror" / "MirrorWindow.tsx").is_file())
        self.assertTrue((REPO_ROOT / "desktop" / "src" / "renderer" / "styles" / "mirror.css").is_file())


class FakeAndroidProvider:
    """只实现 sidecar 用到的接口；不连接任何真实设备，也不执行 adb。"""

    def __init__(self) -> None:
        self.key = "android:test-device"
        self.identifier = "TEST-SERIAL-0001"
        self.connected = True
        self.supports_apk = True
        self.supports_harmony = False
        self.supports_screen = True
        self.block_install = False
        self.install_error: BaseException | None = None
        self.install_device_key: str | None = None
        self.install_cancel_event: threading.Event | None = None
        self.harmony_install_device_key: str | None = None
        self.harmony_install_cancel_event: threading.Event | None = None
        self.install_started = threading.Event()
        self.install_release = threading.Event()
        self.stop_called = threading.Event()
        self.stop_saw_cancelled: bool | None = None
        self.preview_file_calls = 0
        self.retained: list[str] = []
        self.released: list[str] = []
        self.screen_image = Image.new("RGB", (64, 48), (12, 34, 56))
        self.video_path: Path | None = None
        # 截图存入相册的真实 adb 命令由测试桩记录；默认返回失败，避免误以为成功。
        self.adb_calls: list[tuple[list[str], str | None, int]] = []
        self.adb_responder = None

    def _run_adb(self, arguments, *, serial=None, timeout=30):  # noqa: ANN001
        args = list(arguments)
        self.adb_calls.append((args, serial, timeout))
        if callable(self.adb_responder):
            return self.adb_responder(args, serial)
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    # -- 设备信息 --
    def supports_apk_install(self) -> bool:
        return self.supports_apk

    def supports_harmony_package_install(self) -> bool:
        return self.supports_harmony

    def supports_screen_capture(self) -> bool:
        return self.supports_screen

    def active_device_key(self) -> str | None:
        return self.key if self.connected else None

    def active_device_identifier(self) -> str:
        return self.identifier

    def connected_devices(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(key=self.key)] if self.connected else []

    def _discover_devices(self) -> list[SimpleNamespace]:
        return self.connected_devices()

    # -- 视频复制源 --
    def preview_file(self, item) -> str:  # noqa: ANN001
        # 与真实 Provider 一致：preview_file() 返回的路径自带一次保留引用。
        self.preview_file_calls += 1
        if self.video_path is None:
            raise RuntimeError("测试未准备视频文件。")
        self.retained.append(str(self.video_path))
        return str(self.video_path)

    def retain_preview_file(self, source) -> None:  # noqa: ANN001
        self.retained.append(str(source))

    def release_preview_file(self, source) -> None:  # noqa: ANN001
        self.released.append(str(source))

    # -- 截图 --
    def capture_screen(self) -> Image.Image:
        return self.screen_image.copy()

    # -- APK 安装 --
    def install_apk(  # noqa: ANN001
        self, apk_path, device_key: str | None = None, cancel_event: threading.Event | None = None
    ) -> None:
        self.install_device_key = device_key
        self.install_cancel_event = cancel_event
        self.install_started.set()
        try:
            if self.block_install:
                self.install_release.wait(10.0)
            if self.install_error is not None:
                raise self.install_error
        finally:
            self.install_started.set()

    def _stop_apk_install(self) -> None:
        event = self.install_cancel_event or self.harmony_install_cancel_event
        self.stop_saw_cancelled = bool(event is not None and event.is_set())
        self.stop_called.set()
        self.install_release.set()

    def install_harmony_package(  # noqa: ANN001
        self, package_path, device_key: str | None = None, cancel_event: threading.Event | None = None
    ) -> None:
        del package_path
        self.harmony_install_device_key = device_key
        self.harmony_install_cancel_event = cancel_event
        self.install_started.set()
        try:
            if self.block_install:
                self.install_release.wait(10.0)
            if self.install_error is not None:
                raise self.install_error
        finally:
            self.install_started.set()

    def _stop_harmony_install(self) -> None:
        self._stop_apk_install()


class _InProcessCapabilityCase(unittest.TestCase):
    """替换 sidecar 全局 Provider，直接调用处理函数，不发真实请求。"""

    def setUp(self) -> None:
        self.fake = FakeAndroidProvider()
        self._saved_provider = sidecar._PROVIDER
        self._saved_items = dict(sidecar._ITEMS)
        self._saved_previews = dict(sidecar._PREVIEWS)
        self._saved_write = sidecar._write_frame
        self._frames: list[dict] = []
        self._frames_lock = threading.Lock()
        sidecar._PROVIDER = self.fake
        sidecar._ITEMS.clear()
        sidecar._PREVIEWS.clear()
        sidecar._STOP.clear()
        self._reset_apk_state()
        sidecar._APK_CANCEL_EVENT = threading.Event()
        sidecar._write_frame = self._capture_frame
        self._temp_dir = tempfile.TemporaryDirectory(prefix="pmd-capability-")
        self.temp_path = Path(self._temp_dir.name)
        self.video_path = self.temp_path / "sample-video.mp4"
        self.video_path.write_bytes(b"\x00" * 4096)
        self.fake.video_path = self.video_path
        self._saved_gallery_interval = sidecar.ANDROID_GALLERY_VERIFY_INTERVAL_SECONDS
        sidecar.ANDROID_GALLERY_VERIFY_INTERVAL_SECONDS = 0.0

    def tearDown(self) -> None:
        self._finish_active_install()
        sidecar._write_frame = self._saved_write
        sidecar._PROVIDER = self._saved_provider
        sidecar._ITEMS.clear()
        sidecar._ITEMS.update(self._saved_items)
        sidecar._PREVIEWS.clear()
        sidecar._PREVIEWS.update(self._saved_previews)
        self._reset_apk_state()
        sidecar._STOP.clear()
        sidecar.ANDROID_GALLERY_VERIFY_INTERVAL_SECONDS = self._saved_gallery_interval
        self._temp_dir.cleanup()

    def _reset_apk_state(self) -> None:
        with sidecar._APK_LOCK:
            sidecar._APK_ACTIVE = False
            sidecar._APK_CANCELLED = False
            sidecar._APK_CANCEL_REASON = ""
            sidecar._APK_TARGET_KEY = None
            sidecar._APK_TARGET_IDENTIFIER = ""

    def _finish_active_install(self) -> None:
        self.fake.install_release.set()
        if sidecar._APK_ACTIVE:
            with sidecar._APK_LOCK:
                sidecar._APK_CANCELLED = True
                sidecar._APK_CANCEL_REASON = "测试清理。"
                target_key = sidecar._APK_TARGET_KEY
                cancel_event = sidecar._APK_CANCEL_EVENT
            cancel_event.set()
            sidecar._stop_apk_processes(target_key)
        deadline = time.monotonic() + 5.0
        while sidecar._APK_ACTIVE and time.monotonic() < deadline:
            time.sleep(0.01)
        self._reset_apk_state()

    def _capture_frame(self, payload: dict) -> None:
        with self._frames_lock:
            self._frames.append(payload)

    def _event_frames(self, status: str | None = None) -> list[dict]:
        with self._frames_lock:
            frames = [dict(frame) for frame in self._frames]
        result: list[dict] = []
        for frame in frames:
            if frame.get("event") != sidecar.APK_EVENT:
                continue
            data = frame.get("data") or {}
            if status is None or data.get("status") == status:
                result.append(data)
        return result

    def _wait_apk_event(self, status: str, timeout: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            events = self._event_frames(status)
            if events:
                return events[0]
            time.sleep(0.01)
        self.fail("等待 APK 事件超时：" + status)

    def _register_video_item(self, size: int, kind: str = "video") -> SimpleNamespace:
        item = SimpleNamespace(
            id="video-1",
            filename="sample-video.mp4",
            kind=kind,
            created_at=None,
            size=size,
        )
        sidecar._ITEMS[item.id] = item
        return item

    def _make_apk(self, content: bytes = b"PK\x03\x04fake-apk", name: str = "sample.apk") -> Path:
        apk_path = self.temp_path / name
        apk_path.write_bytes(content)
        return apk_path

    # ---------- 视频复制源 ----------

    def test_copy_source_rejects_oversize_before_download(self) -> None:
        item = self._register_video_item(sidecar.MAX_CLIPBOARD_VIDEO_BYTES + 1)
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_media_copy_source({"id": item.id})
        self.assertIn("超过 150 MB 限制", str(raised.exception))
        self.assertEqual(self.fake.preview_file_calls, 0)
        self.assertEqual(self.fake.retained, [])

    def test_copy_source_rejects_non_video(self) -> None:
        item = self._register_video_item(1024, kind="image")
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_media_copy_source({"id": item.id})
        self.assertEqual(str(raised.exception), "当前媒体不是视频。")
        self.assertEqual(self.fake.preview_file_calls, 0)

    def test_copy_source_rejects_unknown_item(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_media_copy_source({"id": "missing"})
        self.assertEqual(str(raised.exception), UNKNOWN_MEDIA_MESSAGE)

    def test_copy_source_returns_path_and_release_cleans_token(self) -> None:
        item = self._register_video_item(self.video_path.stat().st_size)
        result = sidecar.handle_media_copy_source({"id": item.id})
        self.assertEqual(result["size"], self.video_path.stat().st_size)
        self.assertEqual(result["path"], str(self.video_path))
        self.assertEqual(result["filename"], "sample-video.mp4")
        self.assertRegex(result["token"], r"^[A-Za-z0-9_-]{16,128}$")
        self.assertIn(result["token"], sidecar._PREVIEWS)
        self.assertEqual(self.fake.retained, [str(self.video_path)])
        self.assertEqual(self.fake.released, [])
        sidecar.handle_media_release_preview({"token": result["token"]})
        self.assertNotIn(result["token"], sidecar._PREVIEWS)
        self.assertEqual(self.fake.released, [str(self.video_path)])

    # ---------- Android 截图 ----------

    def test_capture_screen_rejects_unsupported_device(self) -> None:
        self.fake.supports_screen = False
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_device_capture_screen({"deviceKey": self.fake.key})
        self.assertEqual(str(raised.exception), SCREENSHOT_UNSUPPORTED_MESSAGE)

    def test_capture_screen_rejects_switched_device(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_device_capture_screen({"deviceKey": "android:other-device"})
        self.assertEqual(str(raised.exception), "设备已切换，请重新截图。")

    def test_capture_screen_rejects_missing_device_key(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_device_capture_screen({})
        self.assertEqual(str(raised.exception), "截图参数不正确。")

    def test_capture_screen_returns_bounded_png(self) -> None:
        result = sidecar.handle_device_capture_screen({"deviceKey": self.fake.key})
        self.assertEqual(result["width"], 64)
        self.assertEqual(result["height"], 48)
        self.assertGreater(result["size"], 0)
        self.assertLessEqual(result["size"], sidecar.MAX_SCREENSHOT_BYTES)
        png_path = Path(result["path"])
        self.assertEqual(png_path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertIn(result["token"], sidecar._PREVIEWS)
        sidecar.handle_media_release_preview({"token": result["token"]})
        self.assertNotIn(result["token"], sidecar._PREVIEWS)
        self.assertFalse(png_path.exists())

    # ---------- Android 截图存入手机相册 ----------

    def _capture_screen_preview(self) -> dict:
        return sidecar.handle_device_capture_screen({"deviceKey": self.fake.key})

    def _save_gallery(self, token: str, **extra) -> dict:
        params = {"deviceKey": self.fake.key, "token": token, "saveToGallery": True}
        params.update(extra)
        return sidecar.handle_device_capture_screen_save_gallery(params)

    def test_gallery_save_option_and_token_validation_never_calls_adb(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        try:
            for params in (
                {"deviceKey": self.fake.key, "token": token},
                {"deviceKey": self.fake.key, "token": token, "saveToGallery": "true"},
                {"deviceKey": self.fake.key, "token": token, "saveToGallery": 1},
                {"deviceKey": self.fake.key, "token": token, "saveToGallery": None},
            ):
                with self.assertRaises(RuntimeError) as raised:
                    sidecar.handle_device_capture_screen_save_gallery(params)
                self.assertEqual(str(raised.exception), "保存相册选项不正确。")
            skipped = sidecar.handle_device_capture_screen_save_gallery(
                {"deviceKey": self.fake.key, "token": token, "saveToGallery": False}
            )
            self.assertEqual(skipped, {"ok": True, "saved": False, "skipped": True})
            for bad in ({}, {"token": ""}, {"token": "bad token"}, {"token": 123}, {"token": "x" * 129}):
                params = {"deviceKey": self.fake.key, "saveToGallery": True, **bad}
                with self.assertRaises(RuntimeError) as raised:
                    sidecar.handle_device_capture_screen_save_gallery(params)
                self.assertEqual(str(raised.exception), "截图保存参数不正确。")
            with self.assertRaises(RuntimeError) as raised:
                self._save_gallery("unknown-token-value")
            self.assertEqual(str(raised.exception), "截图已失效，请重新截图。")
            with self.assertRaises(RuntimeError) as raised:
                sidecar.handle_device_capture_screen_save_gallery(
                    {"deviceKey": "android:other-device", "token": token, "saveToGallery": True}
                )
            self.assertEqual(str(raised.exception), "设备已切换，请重新截图。")
            self.assertEqual(self.fake.adb_calls, [])
        finally:
            sidecar.handle_media_release_preview({"token": token})

    def test_gallery_save_rejects_unsupported_device_and_non_capture_preview(self) -> None:
        self.fake.supports_screen = False
        with self.assertRaises(RuntimeError) as raised:
            self._save_gallery("some-token")
        self.assertEqual(str(raised.exception), "当前设备不支持把截图存入手机相册。")
        self.fake.supports_screen = True
        with sidecar._PREVIEWS_LOCK:
            sidecar._PREVIEWS["media-token-123"] = {
                "token": "media-token-123",
                "path": self.video_path,
                "source": None,
                "cleanup": False,
            }
        try:
            with self.assertRaises(RuntimeError) as raised:
                self._save_gallery("media-token-123")
            self.assertEqual(str(raised.exception), "截图已失效，请重新截图。")
        finally:
            sidecar.handle_media_release_preview({"token": "media-token-123"})
        result = self._capture_screen_preview()
        token = result["token"]
        sidecar.handle_media_release_preview({"token": token})
        with self.assertRaises(RuntimeError) as raised:
            self._save_gallery(token)
        self.assertEqual(str(raised.exception), "截图已失效，请重新截图。")
        self.assertEqual(self.fake.adb_calls, [])

    def test_gallery_save_pushes_broadcasts_and_verifies_mediastore_size(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        png_path = Path(result["path"])
        size = int(result["size"])
        state = {"remote": ""}

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "shell" and args[1] == "mkdir -p /sdcard/Pictures/PhoneMedia":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "push":
                state["remote"] = args[2]
                return SimpleNamespace(returncode=0, stdout="1 file pushed", stderr="")
            if args[0] == "shell" and args[1].startswith(
                "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://"
            ):
                return SimpleNamespace(returncode=0, stdout="Broadcast completed: result=0", stderr="")
            if args[0] == "shell" and args[1].startswith(
                "content query --uri content://media/external/images/media"
            ):
                filename = state["remote"].rsplit("/", 1)[-1]
                self.assertIn(filename, args[1])
                return SimpleNamespace(
                    returncode=0,
                    stdout="Row: 0, _id=88, _size=%d, _data=/storage/emulated/0/Pictures/PhoneMedia/%s\n"
                    % (size, filename),
                    stderr="",
                )
            raise AssertionError("unexpected adb call: " + repr(args))

        self.fake.adb_responder = responder
        try:
            outcome = self._save_gallery(token)
        finally:
            sidecar.handle_media_release_preview({"token": token})
        self.assertEqual(outcome, {"ok": True, "saved": True})
        args_list = [entry[0] for entry in self.fake.adb_calls]
        self.assertEqual({entry[1] for entry in self.fake.adb_calls}, {"TEST-SERIAL-0001"})
        self.assertEqual(len(args_list), 4)
        self.assertEqual(args_list[0], ["shell", "mkdir -p /sdcard/Pictures/PhoneMedia"])
        self.assertEqual(args_list[1][0], "push")
        self.assertEqual(args_list[1][1], str(png_path))
        remote = args_list[1][2]
        self.assertRegex(
            remote,
            r"^/sdcard/Pictures/PhoneMedia/pmd-screenshot-\d{8}-\d{6}-[0-9a-f]{8}\.png$",
        )
        self.assertEqual(
            args_list[2],
            ["shell", "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://" + remote],
        )
        filename = remote.rsplit("/", 1)[-1]
        self.assertEqual(
            args_list[3],
            [
                "shell",
                "content query --uri content://media/external/images/media --projection _id:_size:_data "
                + "--where \"_display_name='" + filename + "'\"",
            ],
        )

    def test_gallery_save_requires_mediastore_row_and_cleans_remote_file(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        state = {"remote": ""}

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "shell" and args[1].startswith("mkdir -p "):
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "push":
                state["remote"] = args[2]
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "shell" and args[1].startswith("content query "):
                return SimpleNamespace(returncode=0, stdout="No result found.\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.fake.adb_responder = responder
        try:
            with self.assertRaises(RuntimeError) as raised:
                self._save_gallery(token)
        finally:
            sidecar.handle_media_release_preview({"token": token})
        self.assertEqual(str(raised.exception), "手机相册未收录刚保存的截图，请稍后重试。")
        self.assertNotIn("TEST-SERIAL-0001", str(raised.exception))
        args_list = [entry[0] for entry in self.fake.adb_calls]
        queries = [a for a in args_list if a[0] == "shell" and a[1].startswith("content query ")]
        self.assertEqual(len(queries), 3 * sidecar.ANDROID_GALLERY_VERIFY_ATTEMPTS)
        self.assertIn(
            ["shell", "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://" + state["remote"]],
            args_list,
        )
        self.assertIn(
            ["shell", "content call --uri content://media --method scan_file --arg " + state["remote"]],
            args_list,
        )
        self.assertIn(
            ["shell", "cmd media_scanner scan-file " + state["remote"]],
            args_list,
        )
        self.assertEqual(args_list[-1], ["shell", "rm -f " + state["remote"]])

    def test_gallery_save_falls_back_when_broadcast_not_indexed(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        size = int(result["size"])
        state = {"remote": "", "content_call": False}

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "push":
                state["remote"] = args[2]
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "shell" and args[1].startswith("mkdir -p "):
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "shell" and args[1].startswith(
                "content call --uri content://media --method scan_file --arg "
            ):
                self.assertIn(state["remote"], args[1])
                state["content_call"] = True
                return SimpleNamespace(returncode=0, stdout="Result: Bundle[{scan_result=1}]", stderr="")
            if args[0] == "shell" and args[1].startswith("content query "):
                filename = state["remote"].rsplit("/", 1)[-1]
                row_size = size if state["content_call"] else 1
                row_id = 90 if state["content_call"] else 9
                return SimpleNamespace(
                    returncode=0,
                    stdout="Row: 0, _id=%d, _size=%d, _data=/storage/emulated/0/Pictures/PhoneMedia/%s\n"
                    % (row_id, row_size, filename),
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.fake.adb_responder = responder
        try:
            outcome = self._save_gallery(token)
        finally:
            sidecar.handle_media_release_preview({"token": token})
        self.assertEqual(outcome, {"ok": True, "saved": True})
        args_list = [entry[0] for entry in self.fake.adb_calls]
        content_call = [
            "shell",
            "content call --uri content://media --method scan_file --arg " + state["remote"],
        ]
        first_content_index = args_list.index(content_call)
        queries_before = [
            a for a in args_list[:first_content_index]
            if a[0] == "shell" and a[1].startswith("content query ")
        ]
        # 广播后只查到尺寸不匹配的记录，必须继续等待重试并回退到 scan_file。
        self.assertEqual(len(queries_before), sidecar.ANDROID_GALLERY_VERIFY_ATTEMPTS)
        first_after = args_list[first_content_index + 1]
        self.assertTrue(first_after[1].startswith("content query "))
        self.assertEqual(args_list[-1], first_after)

    def test_gallery_save_rechecks_device_after_indexing(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        size = int(result["size"])
        state = {"remote": ""}

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "push":
                state["remote"] = args[2]
                # 模拟保存期间切换设备：保存后复核必须失败，且不能谎报成功。
                self.fake.key = "android:other-device"
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "shell" and args[1].startswith("mkdir -p "):
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "shell" and args[1].startswith("content query "):
                filename = state["remote"].rsplit("/", 1)[-1]
                return SimpleNamespace(
                    returncode=0,
                    stdout="Row: 0, _id=5, _size=%d, _data=/storage/emulated/0/Pictures/PhoneMedia/%s\n"
                    % (size, filename),
                    stderr="",
                )
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        self.fake.adb_responder = responder
        try:
            with self.assertRaises(RuntimeError) as raised:
                sidecar.handle_device_capture_screen_save_gallery(
                    {"deviceKey": "android:test-device", "token": token, "saveToGallery": True}
                )
        finally:
            sidecar.handle_media_release_preview({"token": token})
        self.assertEqual(str(raised.exception), "保存期间设备已切换或断开，请回到原手机相册确认。")
        args_list = [entry[0] for entry in self.fake.adb_calls]
        self.assertFalse(any(a[0] == "shell" and a[1].startswith("rm -f ") for a in args_list))

    def test_gallery_save_push_failure_stops_without_cleanup(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        png_path = Path(result["path"])

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "shell" and args[1].startswith("mkdir -p "):
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "push":
                return SimpleNamespace(returncode=1, stdout="", stderr="adb: error: failed to copy")
            raise AssertionError("push failure must stop the save flow")

        self.fake.adb_responder = responder
        try:
            with self.assertRaises(RuntimeError) as raised:
                self._save_gallery(token)
        finally:
            sidecar.handle_media_release_preview({"token": token})
        self.assertEqual(str(raised.exception), "无法把截图写入手机相册目录。")
        args_list = [entry[0] for entry in self.fake.adb_calls]
        self.assertEqual(len(args_list), 2)
        self.assertEqual(args_list[0], ["shell", "mkdir -p /sdcard/Pictures/PhoneMedia"])
        self.assertEqual(args_list[1][0], "push")
        self.assertEqual(args_list[1][1], str(png_path))
        self.assertFalse(any("rm -f" in " ".join(a) for a in args_list))

    def test_gallery_save_shell_v2_disables_chmod_and_handles_failure(self) -> None:
        result = self._capture_screen_preview()
        token = result["token"]
        png_path = Path(result["path"])
        size = int(result["size"])
        state = {"remote": ""}

        def responder(args, serial):  # noqa: ANN001
            if args[0] == "shell" and args[1] == "mkdir -p /sdcard/Pictures/PhoneMedia":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            if args[0] == "push":
                raise AssertionError("shell v2 path must not invoke adb push")
            if args[0] == "shell" and args[1].startswith(
                "am broadcast -a android.intent.action.MEDIA_SCANNER_SCAN_FILE -d file://"
            ):
                return SimpleNamespace(returncode=0, stdout="Broadcast completed: result=0", stderr="")
            if args[0] == "shell" and args[1].startswith(
                "content query --uri content://media/external/images/media"
            ):
                filename = state["remote"].rsplit("/", 1)[-1]
                return SimpleNamespace(
                    returncode=0,
                    stdout="Row: 0, _id=99, _size=%d, _data=/storage/emulated/0/Pictures/PhoneMedia/%s\n"
                    % (size, filename),
                    stderr="",
                )
            raise AssertionError("unexpected adb call: " + repr(args))

        def fake_push(**kwargs):  # noqa: ANN001
            state["remote"] = kwargs["remote_path"]
            self.assertEqual(kwargs["serial"], "TEST-SERIAL-0001")
            self.assertEqual(kwargs["local_path"], png_path)
            self.assertIsNone(kwargs["mode"])
            self.assertTrue(kwargs["atomic"])
            self.assertTrue(kwargs["verify_size"])
            return size

        self.fake.adb_responder = responder
        try:
            with (
                mock.patch.object(sidecar.adb_shell_v2, "should_use_shell_v2", return_value=True),
                mock.patch.object(sidecar.adb_shell_v2, "push_file", side_effect=fake_push) as push_mock,
            ):
                outcome = self._save_gallery(token)
            self.assertEqual(outcome, {"ok": True, "saved": True})
            push_mock.assert_called_once()

            self.fake.adb_calls.clear()
            with (
                mock.patch.object(sidecar.adb_shell_v2, "should_use_shell_v2", return_value=True),
                mock.patch.object(
                    sidecar.adb_shell_v2,
                    "push_file",
                    side_effect=sidecar.adb_shell_v2.AdbTransportError("boom"),
                ),
            ):
                with self.assertRaises(RuntimeError) as raised:
                    self._save_gallery(token)
            self.assertEqual(str(raised.exception), "无法把截图写入手机相册目录。")
            self.assertEqual(
                [entry[0] for entry in self.fake.adb_calls],
                [["shell", "mkdir -p /sdcard/Pictures/PhoneMedia"]],
            )

            self.fake.adb_calls.clear()
            with (
                mock.patch.object(sidecar.adb_shell_v2, "should_use_shell_v2", return_value=True),
                mock.patch.object(
                    sidecar.adb_shell_v2,
                    "push_file",
                    side_effect=TimeoutError("timed out"),
                ),
            ):
                with self.assertRaises(RuntimeError) as raised_timeout:
                    self._save_gallery(token)
            self.assertEqual(str(raised_timeout.exception), "写入手机相册超时，请检查手机后重试。")
        finally:
            sidecar.handle_media_release_preview({"token": token})

    def test_media_store_verification_requires_id_size_and_matching_path(self) -> None:
        verified = sidecar._media_store_has_gallery_file
        self.assertFalse(verified("No result found.", "a.png", 10))
        self.assertFalse(
            verified(
                "Row: 0, _id=0, _size=10, _data=/storage/emulated/0/Pictures/PhoneMedia/a.png",
                "a.png",
                10,
            )
        )
        self.assertFalse(
            verified(
                "Row: 0, _id=5, _size=9, _data=/storage/emulated/0/Pictures/PhoneMedia/a.png",
                "a.png",
                10,
            )
        )
        self.assertFalse(
            verified(
                "Row: 0, _id=5, _size=10, _data=/storage/emulated/0/Pictures/PhoneMedia/b.png",
                "a.png",
                10,
            )
        )
        self.assertFalse(verified("Row: 0, _id=5, _data=/storage/emulated/0/Pictures/PhoneMedia/a.png", "a.png", 10))
        self.assertTrue(
            verified(
                "Row: 0, _id=5, _size=10, _data=/storage/emulated/0/Pictures/PhoneMedia/a.png",
                "a.png",
                10,
            )
        )

    # ---------- APK 安装 ----------

    def test_apk_install_rejects_relative_path(self) -> None:
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": "relative.apk"})
        self.assertEqual(str(raised.exception), "APK 路径参数不正确。")

    def test_apk_install_rejects_wrong_suffix(self) -> None:
        mobile = self._make_apk(name="sample.txt")
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self.assertEqual(str(raised.exception), INVALID_APK_MESSAGE)

    def test_apk_install_rejects_non_pk_header(self) -> None:
        mobile = self._make_apk(content=b"NOT-A-ZIP", name="broken.apk")
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self.assertEqual(str(raised.exception), NOT_APK_MESSAGE)

    def test_apk_install_rejects_unsupported_provider(self) -> None:
        mobile = self._make_apk()
        self.fake.supports_apk = False
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self.assertEqual(str(raised.exception), "当前设备不支持安装 Android APK。")

    def test_apk_install_rejects_switched_device(self) -> None:
        mobile = self._make_apk()
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": "android:other-device", "path": str(mobile)})
        self.assertEqual(str(raised.exception), "拖入 APK 时选择的 Android 设备已经断开。")

    def test_apk_install_success_emits_installing_then_succeeded(self) -> None:
        mobile = self._make_apk()
        result = sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self.assertTrue(result["started"])
        # 安装在工作线程里执行；先等线程真正进入 install_apk 再断言设备 key，
        # 否则会因调度先后偶发读到 None（与本用例的其它等待逻辑一致）。
        self.assertTrue(self.fake.install_started.wait(2.0), "APK 安装线程未在 2 秒内启动")
        self.assertEqual(self.fake.install_device_key, self.fake.key)
        succeeded = self._wait_apk_event("succeeded")
        self.assertIsInstance(self.fake.install_cancel_event, threading.Event)
        self.assertFalse(self.fake.install_cancel_event.is_set())
        self.assertEqual(succeeded["status"], "succeeded")
        self.assertIsNone(succeeded.get("error"))
        self.assertTrue(set(succeeded.keys()) <= {"status", "error"})
        statuses = [event["status"] for event in self._event_frames()]
        self.assertEqual(statuses, ["installing", "succeeded"])
        deadline = time.monotonic() + 5.0
        while sidecar._APK_ACTIVE and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(sidecar._APK_ACTIVE)

    def test_apk_second_install_rejected_while_running(self) -> None:
        mobile = self._make_apk()
        self.fake.block_install = True
        sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self._wait_apk_event("installing")
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self.assertEqual(str(raised.exception), APK_ACTIVE_MESSAGE)
        cancel = sidecar.handle_apk_cancel({})
        self.assertTrue(cancel["cancelled"])
        failed = self._wait_apk_event("failed")
        self.assertEqual(failed["error"], APK_CANCELLED_MESSAGE)
        self.assertTrue(self.fake.stop_called.is_set())

    def test_apk_cancel_when_idle_returns_false(self) -> None:
        self.assertEqual(sidecar.handle_apk_cancel({}), {"cancelled": False})

    def test_apk_worker_skips_provider_when_cancel_event_already_set(self) -> None:
        mobile = self._make_apk()
        with sidecar._APK_LOCK:
            sidecar._APK_ACTIVE = True
            sidecar._APK_CANCELLED = False
            sidecar._APK_CANCEL_REASON = APK_CANCELLED_MESSAGE
            sidecar._APK_TARGET_KEY = self.fake.key
            sidecar._APK_TARGET_IDENTIFIER = self.fake.identifier
        cancel_event = threading.Event()
        cancel_event.set()
        sidecar._apk_install_worker(
            mobile, self.fake.key, threading.Event(), cancel_event
        )
        self.assertFalse(self.fake.install_started.is_set())
        self.assertFalse(sidecar._APK_ACTIVE)
        frames = self._event_frames()
        self.assertEqual([frame["status"] for frame in frames], ["failed"])
        self.assertEqual(frames[0]["error"], APK_CANCELLED_MESSAGE)

    def test_apk_cancelled_exception_emits_failed_not_succeeded(self) -> None:
        mobile = self._make_apk()
        self.fake.install_error = ApkInstallCancelled("用户取消")
        sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        failed = self._wait_apk_event("failed")
        self.assertEqual(failed["error"], APK_CANCELLED_MESSAGE)
        self.assertEqual([event["status"] for event in self._event_frames()], ["installing", "failed"])

    def test_apk_cancel_sets_event_before_stopping_process(self) -> None:
        mobile = self._make_apk()
        self.fake.block_install = True
        sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self._wait_apk_event("installing")
        self.assertTrue(self.fake.install_started.wait(5.0))
        cancel = sidecar.handle_apk_cancel({})
        self.assertTrue(cancel["cancelled"])
        self.assertTrue(self.fake.stop_called.is_set())
        self.assertTrue(self.fake.stop_saw_cancelled)
        self.assertTrue(self.fake.install_cancel_event.is_set())
        self.assertEqual(self._wait_apk_event("failed")["error"], APK_CANCELLED_MESSAGE)

    def test_apk_failure_sanitizes_path_identifier_and_keeps_chinese(self) -> None:
        mobile = self._make_apk()
        self.fake.install_error = RuntimeError(
            "adb: failed to install " + str(mobile) + ": Failure [INSTALL_PARSE_FAILED_NOT_APK " + self.fake.identifier + "]"
        )
        sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        failed = self._wait_apk_event("failed")
        error = failed["error"]
        self.assertIsInstance(error, str)
        self.assertNotIn(str(mobile), error)
        self.assertNotIn(mobile.name, error)
        self.assertNotIn(self.fake.identifier, error)
        self.assertIn("安装包", error)
        self.assertIn("<设备>", error)
        self.assertLessEqual(len(error), 300)

    def test_apk_disconnect_watcher_stops_install(self) -> None:
        mobile = self._make_apk()
        self.fake.block_install = True
        saved_interval = sidecar.APK_DISCONNECT_POLL_SECONDS
        sidecar.APK_DISCONNECT_POLL_SECONDS = 0.05
        try:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
            self._wait_apk_event("installing")
            self.fake.connected = False
            failed = self._wait_apk_event("failed", timeout=10.0)
        finally:
            sidecar.APK_DISCONNECT_POLL_SECONDS = saved_interval
        self.assertEqual(failed["error"], APK_DISCONNECTED_MESSAGE)
        self.assertTrue(self.fake.stop_called.is_set())
        self.assertTrue(self.fake.stop_saw_cancelled)
        self.assertTrue(self.fake.install_cancel_event.is_set())
        deadline = time.monotonic() + 5.0
        while sidecar._APK_ACTIVE and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(sidecar._APK_ACTIVE)

    def test_apk_shutdown_terminates_install(self) -> None:
        mobile = self._make_apk()
        self.fake.block_install = True
        sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(mobile)})
        self._wait_apk_event("installing")
        sidecar._stop_apk_for_shutdown()
        self.assertTrue(self.fake.stop_called.wait(5.0))
        self.assertTrue(self.fake.stop_saw_cancelled)
        self.assertTrue(self.fake.install_cancel_event.is_set())
        deadline = time.monotonic() + 5.0
        while sidecar._APK_ACTIVE and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(sidecar._APK_ACTIVE)

    def test_harmony_hap_install_success_and_device_mismatch(self) -> None:
        hap = self._make_apk(name="demo.hap")
        self.fake.key = "harmony:hos-device-1"
        self.fake.supports_apk = False
        self.fake.supports_harmony = True
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": "harmony:other", "path": str(hap)})
        self.assertEqual(str(raised.exception), "安装时选择的 HarmonyOS 设备已经断开。")

        result = sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(hap)})
        self.assertTrue(result["started"])
        self.assertTrue(self.fake.install_started.wait(2.0))
        self.assertEqual(self.fake.harmony_install_device_key, self.fake.key)
        succeeded = self._wait_apk_event("succeeded")
        self.assertEqual(succeeded["status"], "succeeded")
        self.assertEqual([event["status"] for event in self._event_frames()], ["installing", "succeeded"])

    def test_harmony_app_disconnect_and_error_sanitization(self) -> None:
        app_pkg = self._make_apk(name="demo.app")
        self.fake.key = "harmony:hos-device-2"
        self.fake.supports_apk = False
        self.fake.supports_harmony = True
        self.fake.block_install = True
        saved_interval = sidecar.APK_DISCONNECT_POLL_SECONDS
        sidecar.APK_DISCONNECT_POLL_SECONDS = 0.05
        try:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(app_pkg)})
            self._wait_apk_event("installing")
            self.fake.connected = False
            failed = self._wait_apk_event("failed", timeout=10.0)
        finally:
            sidecar.APK_DISCONNECT_POLL_SECONDS = saved_interval
        self.assertEqual(failed["error"], "目标设备已断开，鸿蒙应用安装已终止。")
        self.assertTrue(self.fake.stop_called.is_set())
        self.assertEqual(
            sidecar._sanitize_apk_error("failed " + str(app_pkg), app_pkg, package_kind="harmony"),
            "failed 安装包",
        )
        self.assertEqual(
            sidecar._sanitize_apk_error("", app_pkg, package_kind="harmony"),
            "鸿蒙安装包安装失败。",
        )

    def test_harmony_rejects_unsupported_provider_and_non_pk(self) -> None:
        hap = self._make_apk(name="demo.hap")
        self.fake.key = "harmony:hos-device-3"
        self.fake.supports_harmony = False
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(hap)})
        self.assertEqual(str(raised.exception), "当前设备不支持安装 HarmonyOS 安装包。")

        broken = self._make_apk(content=b"NOPE", name="broken.app")
        self.fake.supports_harmony = True
        with self.assertRaises(RuntimeError) as raised:
            sidecar.handle_apk_install({"deviceKey": self.fake.key, "path": str(broken)})
        self.assertEqual(str(raised.exception), "这个文件不是有效的鸿蒙安装包。")


class _RealDeviceCapabilityTests(unittest.TestCase):
    """真实设备集成；没有对应设备时跳过，不伪造设备数据。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.harness = SidecarHarness()
        try:
            snapshot = cls.harness.request("devices.refresh", timeout=120.0)
            if "error" in snapshot:
                raise unittest.SkipTest("读取真实设备失败，跳过能力集成测试。")
            cls.devices = snapshot["result"].get("devices") or []
            cls.identifiers = {
                str(device.get("key")): str(device.get("identifier") or "")
                for device in cls.devices
            }
            cls.keys_by_kind: dict[str, str] = {}
            for device in cls.devices:
                cls.keys_by_kind.setdefault(str(device.get("kind")), str(device.get("key")))
        except Exception:
            cls.harness.close()
            raise
        if not cls.devices:
            cls.harness.close()
            raise unittest.SkipTest("没有连接真实设备，跳过能力集成测试。")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.harness.close()

    def _select(self, kind: str) -> str:
        key = self.keys_by_kind.get(kind)
        if key is None:
            raise unittest.SkipTest("没有连接 " + kind + " 设备。")
        frame = self.harness.request("devices.select", {"key": key}, timeout=120.0)
        self.assertNotIn("error", frame)
        return key

    def test_real_iphone_video_copy_source(self) -> None:
        self._select("iphone")
        media = self.harness.request("media.list", timeout=240.0)
        self.assertNotIn("error", media)
        candidates = [
            item
            for item in media["result"]["items"]
            if item.get("kind") == "video"
            and 0 < int(item.get("size") or 0) <= sidecar.MAX_CLIPBOARD_VIDEO_BYTES
        ]
        if not candidates:
            raise unittest.SkipTest("真实 iPhone 最近媒体中没有 <=150MB 的视频。")
        item = min(candidates, key=lambda entry: int(entry["size"]))
        response = self.harness.request(
            "media.copy-source", {"id": item["id"]}, timeout=240.0
        )
        self.assertNotIn("error", response, response.get("error"))
        result = response["result"]
        self.assertRegex(result["token"], r"^[A-Za-z0-9_-]{16,128}$")
        self.assertEqual(int(result["size"]), int(item["size"]))
        self.assertLessEqual(int(result["size"]), sidecar.MAX_CLIPBOARD_VIDEO_BYTES)
        source = Path(result["path"])
        self.assertTrue(source.is_file())
        self.assertEqual(source.stat().st_size, result["size"])
        self.assertNotIn("/", result["filename"])
        self.assertNotIn("\\", result["filename"])
        release = self.harness.request("media.release-preview", {"token": result["token"]})
        self.assertNotIn("error", release)
        self.assertTrue(release["result"]["ok"])

    def test_real_iphone_screenshot_rejected(self) -> None:
        key = self._select("iphone")
        response = self.harness.request("device.capture-screen", {"deviceKey": key}, timeout=90.0)
        self.assertIn("error", response)
        self.assertEqual(response["error"]["message"], SCREENSHOT_UNSUPPORTED_MESSAGE)

    def test_real_android_screenshot_returns_png_then_cleanup(self) -> None:
        key = self._select("android")
        self._assert_real_screenshot(key)

    def test_real_harmony_screenshot_returns_png_then_cleanup(self) -> None:
        key = next((
            item["key"] for item in self.devices
            if item["kind"] == "harmony" and "HDC USB 调试已连接" in item.get("detail", "")
        ), None)
        if not key:
            self.skipTest("没有在线且已授权的鸿蒙设备。")
        self.assertNotIn("error", self.harness.request("devices.select", {"key": key}))
        self._assert_real_screenshot(key)

    def _assert_real_screenshot(self, key: str) -> None:
        response = self.harness.request("device.capture-screen", {"deviceKey": key}, timeout=90.0)
        self.assertNotIn("error", response, response.get("error"))
        result = response["result"]
        png_path = Path(result["path"])
        self.assertTrue(png_path.is_file())
        self.assertEqual(png_path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(int(result["width"]), 0)
        self.assertGreater(int(result["height"]), 0)
        with Image.open(png_path) as image:
            self.assertEqual(image.size, (result["width"], result["height"]))
            image.verify()
        self.assertGreater(int(result["size"]), 0)
        self.assertLessEqual(int(result["size"]), sidecar.MAX_SCREENSHOT_BYTES)
        release = self.harness.request("media.release-preview", {"token": result["token"]})
        self.assertNotIn("error", release)
        self.assertTrue(release["result"]["ok"])
        self.assertFalse(png_path.exists())

    def test_real_android_invalid_apk_fails_without_leaking_path(self) -> None:
        key = self._select("android")
        identifier = self.identifiers.get(key, "")
        with tempfile.TemporaryDirectory(prefix="pmd-apk-") as directory:
            apk_path = Path(directory) / "broken-apk.apk"
            apk_path.write_bytes(b"PK\x03\x04" + b"\x00" * 64)
            response = self.harness.request(
                "apk.install", {"deviceKey": key, "path": str(apk_path)}, timeout=90.0
            )
            self.assertNotIn("error", response, response.get("error"))
            frame = self.harness.wait_frame(
                lambda current: current.get("event") == sidecar.APK_EVENT
                and (current.get("data") or {}).get("status") in {"succeeded", "failed"},
                timeout=180.0,
                description="APK 安装终态事件",
            )
            event_json = json.dumps(frame, ensure_ascii=False)
            self.assertNotIn(str(apk_path), event_json)
            self.assertNotIn(apk_path.name, event_json)
            if identifier:
                self.assertNotIn(identifier, event_json)
            data = frame["data"]
            self.assertEqual(data["status"], "failed")
            self.assertTrue(str(data.get("error") or ""))

    def test_real_apk_cancel_when_idle_returns_false(self) -> None:
        self.harness.request("devices.refresh", timeout=120.0)
        response = self.harness.request("apk.cancel", timeout=60.0)
        self.assertNotIn("error", response)
        self.assertEqual(response["result"], {"cancelled": False})


if __name__ == "__main__":
    unittest.main()
