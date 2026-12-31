"""desktop/python/sidecar.py 的协议与纯函数回归测试。

运行：
    python3 -m unittest discover -s desktop/tests

协议测试会真实启动 sidecar 子进程（不需要连接手机）；纯函数测试直接 import
sidecar，不会创建 Provider 或访问设备。
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
from contextlib import redirect_stderr
from io import StringIO
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from unittest import mock
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
SIDECAR_PATH = REPO_ROOT / "desktop" / "python" / "sidecar.py"
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import sidecar  # noqa: E402


class FrameReader:
    """后台线程把 stdout 行推进队列，避免测试无限等待。"""

    def __init__(self, stream) -> None:
        self._stream = stream
        self._queue: queue.Queue[bytes] = queue.Queue()
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        while True:
            line = self._stream.readline()
            if not line:
                return
            self._queue.put(line)

    def read(self, timeout: float = 20.0) -> dict:
        raw = self._queue.get(timeout=timeout)
        return json.loads(raw.decode("utf-8"))


class SidecarProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.process = subprocess.Popen(
            [sys.executable, str(SIDECAR_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(REPO_ROOT),
        )
        assert cls.process.stdout is not None and cls.process.stdin is not None
        cls.reader = FrameReader(cls.process.stdout)
        cls.next_id = 0

    @classmethod
    def tearDownClass(cls) -> None:
        process = cls.process
        if process.poll() is None:
            try:
                cls._send_raw({"id": 9999, "method": "shutdown"})
            except Exception:
                pass
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    @classmethod
    def _send_raw(cls, payload: dict) -> None:
        assert cls.process.stdin is not None
        cls.process.stdin.write(
            (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        )
        cls.process.stdin.flush()

    def request(self, method: str, params: dict | None = None) -> dict:
        type(self).next_id += 1
        request_id = type(self).next_id
        self._send_raw({"id": request_id, "method": method, "params": params or {}})
        response = self.reader.read()
        while response.get("id") != request_id:
            response = self.reader.read()
        return response

    def test_ping_returns_protocol_and_version(self) -> None:
        response = self.request("ping")
        self.assertNotIn("error", response)
        result = response["result"]
        self.assertTrue(result["ok"])
        self.assertEqual(result["protocol"], sidecar.SIDECAR_PROTOCOL)
        self.assertRegex(result["appVersion"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(result["python"], r"^\d+\.\d+")

    def test_unknown_method_returns_unknown_method_error(self) -> None:
        response = self.request("not.a.method")
        self.assertNotIn("result", response)
        self.assertEqual(response["error"]["code"], "unknown_method")
        self.assertIn("未知方法", response["error"]["message"])

    def test_invalid_json_returns_invalid_request(self) -> None:
        assert type(self).process.stdin is not None
        type(self).process.stdin.write(b"this-is-not-json\n")
        type(self).process.stdin.flush()
        response = self.reader.read()
        self.assertEqual(response["id"], 0)
        self.assertEqual(response["error"]["code"], "invalid_request")

    def test_media_thumbnail_without_list_returns_chinese_error(self) -> None:
        response = self.request("media.thumbnail", {"id": "missing-id", "width": 240, "height": 180})
        self.assertNotIn("result", response)
        self.assertEqual(response["error"]["code"], "backend_error")
        self.assertIn("重新选择", response["error"]["message"])

    def test_release_unknown_preview_is_idempotent(self) -> None:
        response = self.request("media.release-preview", {"token": "not-a-real-token"})
        self.assertNotIn("error", response)
        self.assertTrue(response["result"]["ok"])


class SidecarShutdownTests(unittest.TestCase):
    def test_shutdown_responds_then_exits_zero(self) -> None:
        process = subprocess.Popen(
            [sys.executable, str(SIDECAR_PATH)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(REPO_ROOT),
        )
        assert process.stdin is not None and process.stdout is not None
        reader = FrameReader(process.stdout)
        try:
            process.stdin.write(b'{"id":1,"method":"shutdown"}\n')
            process.stdin.flush()
            response = reader.read()
            self.assertEqual(response["id"], 1)
            self.assertTrue(response["result"]["ok"])
            self.assertEqual(process.wait(timeout=10), 0)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


class SidecarHelperTests(unittest.TestCase):
    def setUp(self) -> None:
        sidecar._PROVIDER = None
        sidecar._ITEMS.clear()

    def tearDown(self) -> None:
        sidecar._PROVIDER = None
        sidecar._ITEMS.clear()

    def test_clamp_thumbnail_size_bounds(self) -> None:
        self.assertEqual(sidecar._clamp_thumbnail_size({}), sidecar.THUMBNAIL_MIN_SIZE)
        self.assertEqual(
            sidecar._clamp_thumbnail_size({"width": 9999, "height": 9999}),
            sidecar.THUMBNAIL_MAX_SIZE,
        )
        self.assertEqual(sidecar._clamp_thumbnail_size({"width": 240, "height": 180}), (240, 180))
        with self.assertRaises(RuntimeError):
            sidecar._clamp_thumbnail_size({"width": "abc", "height": 10})

    def test_media_payload_normalizes_kind_and_iso_time(self) -> None:
        item = SimpleNamespace(
            id="m1",
            filename="IMG_0001.HEIC",
            kind="image",
            created_at=datetime(2026, 10, 23, 11, 52, 34),
            size=1024,
            width=4032,
            height=3024,
            duration=None,
        )
        payload = sidecar._media_payload(item)
        self.assertEqual(payload["id"], "m1")
        self.assertEqual(payload["kind"], "image")
        self.assertEqual(payload["createdAt"], "2026-10-23T11:52:34")
        self.assertEqual(payload["size"], 1024)
        self.assertEqual(payload["width"], 4032)

    def test_media_payload_unknown_kind_and_video(self) -> None:
        image = SimpleNamespace(
            id="v1", filename="clip.mp4", kind="video", created_at=None,
            size=0, width=None, height=None, duration=12.5,
        )
        payload = sidecar._media_payload(image)
        self.assertEqual(payload["kind"], "video")
        self.assertEqual(payload["createdAt"], "")
        self.assertEqual(payload["duration"], 12.5)

        weird = SimpleNamespace(
            id="x", filename="a.bin", kind="document", created_at=None,
            size=3, width=None, height=None, duration=None,
        )
        self.assertEqual(sidecar._media_payload(weird)["kind"], "other")

    def test_device_payload_keeps_known_kinds(self) -> None:
        device = SimpleNamespace(key="android:1", kind="android", identifier="serial-1", name="手机", detail="USB")
        payload = sidecar._device_payload(device)
        self.assertEqual(payload["kind"], "android")
        self.assertEqual(payload["key"], "android:1")
        self.assertEqual(payload["name"], "手机")

        unknown = SimpleNamespace(key="x", kind="usb", identifier="i", name="n", detail="d")
        self.assertEqual(sidecar._device_payload(unknown)["kind"], "unsupported")

    def test_video_mime_mapping(self) -> None:
        self.assertEqual(sidecar._video_mime(Path("a.mp4")), "video/mp4")
        self.assertEqual(sidecar._video_mime(Path("a.MOV")), "video/quicktime")
        self.assertEqual(sidecar._video_mime(Path("a.bin")), "video/mp4")

    def test_thumbnail_ensures_provider_before_generating(self) -> None:
        calls: list[str] = []

        class FakeProvider:
            def ensure_thumbnails(self, items: list[object]) -> set[str]:
                calls.append("ensure:" + items[0].id)
                return {items[0].id}

            def thumbnail(self, item: object, size: tuple[int, int]):
                calls.append("thumbnail:" + item.id)
                from PIL import Image  # noqa: PLC0415

                return Image.new("RGB", size, (12, 34, 56))

        item = SimpleNamespace(
            id="android:serial:1", filename="a.jpg", kind="image",
            created_at=None, size=123, width=None, height=None, duration=None,
        )
        sidecar._PROVIDER = FakeProvider()
        sidecar._ITEMS[item.id] = item

        result = sidecar.handle_media_thumbnail(
            {"id": item.id, "width": 240, "height": 160}
        )

        # 必须先让 Provider 补齐缩略图，再取图；否则第一屏只会拿到占位图。
        self.assertEqual(calls, ["ensure:" + item.id, "thumbnail:" + item.id])
        self.assertEqual(result["mime"], "image/jpeg")
        self.assertEqual((result["width"], result["height"]), (240, 160))

        from io import BytesIO  # noqa: PLC0415
        from base64 import b64decode  # noqa: PLC0415
        from PIL import Image  # noqa: PLC0415

        with Image.open(BytesIO(b64decode(result["base64"]))) as decoded:
            self.assertEqual(decoded.size, (240, 160))

    def test_thumbnail_keeps_working_when_ensure_fails(self) -> None:
        class FakeProvider:
            def ensure_thumbnails(self, items: list[object]) -> set[str]:
                raise RuntimeError("设备读取失败")

            def thumbnail(self, item: object, size: tuple[int, int]):
                from PIL import Image  # noqa: PLC0415

                return Image.new("RGB", size, (200, 200, 200))

        item = SimpleNamespace(
            id="android:serial:2", filename="b.jpg", kind="image",
            created_at=None, size=456, width=None, height=None, duration=None,
        )
        sidecar._PROVIDER = FakeProvider()
        sidecar._ITEMS[item.id] = item

        stderr = StringIO()
        with redirect_stderr(stderr):
            result = sidecar.handle_media_thumbnail(
                {"id": item.id, "width": 240, "height": 160}
            )

        self.assertEqual(result["mime"], "image/jpeg")
        self.assertIn("thumbnail ensure failed: RuntimeError", stderr.getvalue())

    def test_lookup_item_missing_raises_chinese_error(self) -> None:
        with self.assertRaises(RuntimeError) as context:
            sidecar._lookup_item("missing")
        self.assertIn("重新选择", str(context.exception))
        with self.assertRaises(RuntimeError):
            sidecar._lookup_item(None)

    def test_release_preview_entry_removes_generated_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            generated = Path(temporary) / "preview.jpg"
            generated.write_bytes(b"jpeg")
            sidecar._release_preview_entry(
                {"token": "t", "path": generated, "cleanup": True, "source": None}
            )
            self.assertFalse(generated.exists())


class SidecarProtocolFdTests(unittest.TestCase):
    """协议 fd 隔离回归：子进程不能读写 JSONL 协议管道。

    背景：adbd 的 `shell` 子命令默认把本机 stdin 转发给设备端；app.py 的
    `_run_adb()` 没有设置 stdin，子进程会继承 sidecar 的 fd 0，执行期间把
    Electron 写入的请求行吃掉。sidecar 启动时把协议管道复制到私有 fd，并把
    fd 0 指向 /dev/null，这两条用例分别守住顺序与隔离效果。
    """

    def test_main_isolates_protocol_stdin_before_ready(self) -> None:
        environment = dict(os.environ)
        environment["PHONE_MEDIA_SIDECAR_DEBUG"] = "1"
        completed = subprocess.run(
            [sys.executable, str(SIDECAR_PATH)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=60,
            cwd=str(REPO_ROOT),
            env=environment,
        )
        stderr = completed.stderr.decode("utf-8", "replace")
        self.assertEqual(completed.returncode, 0, stderr[-2000:])
        self.assertIn("protocol stdin isolated fd0=open:mode=", stderr)
        self.assertLess(
            stderr.index("protocol stdin isolated"),
            stderr.index("ready protocol="),
            stderr[-2000:],
        )
        self.assertIn("stdin closed, exiting fd0=open:mode=", stderr)

    def test_child_process_cannot_steal_protocol_bytes(self) -> None:
        marker = '{"id":41,"method":"media.thumbnail","params":{}}'
        script = '''
import json, os, select, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import sidecar
sidecar._isolate_protocol_stdin()
protocol_fd = sidecar._PROTOCOL_FD
child = subprocess.run(
    [sys.executable, "-c", "import sys; sys.stdout.write(repr(sys.stdin.buffer.read()))"],
    capture_output=True,
    timeout=30,
)
data = b""
deadline = time.time() + 10
while time.time() < deadline and not data:
    ready, _, _ = select.select([protocol_fd], [], [], 0.2)
    if not ready:
        continue
    chunk = os.read(protocol_fd, 4096)
    if not chunk:
        break
    data += chunk
print(json.dumps({
    "protocol_fd": protocol_fd,
    "inheritable": os.get_inheritable(protocol_fd),
    "child_stdout": child.stdout.decode("utf-8", "replace"),
    "protocol_data": data.decode("utf-8", "replace"),
    "fd0_state": sidecar._fd0_state(),
}))
'''
        process = subprocess.Popen(
            [sys.executable, "-c", script, str(SIDECAR_PATH.parent)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(REPO_ROOT),
        )
        assert process.stdin is not None
        process.stdin.write(marker.encode("utf-8"))
        process.stdin.flush()
        stdout, stderr = process.communicate(timeout=60)
        self.assertEqual(
            process.returncode, 0, stderr.decode("utf-8", "replace")[-2000:]
        )
        result = json.loads(stdout.decode("utf-8").strip().splitlines()[-1])
        self.assertNotEqual(result["protocol_fd"], 0)
        self.assertFalse(result["inheritable"])
        self.assertEqual(result["child_stdout"], "b''")
        self.assertEqual(result["protocol_data"], marker)
        self.assertTrue(result["fd0_state"].startswith("open:mode="))


class SidecarWindowsProtocolReadTests(unittest.TestCase):
    """Windows 上 JSONL 协议必须走阻塞 os.read，不能用 select 等管道。

    背景：Windows 的 select 只接受 socket，stdin 管道会直接报错；把管道改成
    非阻塞模式也不可靠。main() 在 Windows 上应停在阻塞 os.read 的循环里。
    """

    def test_windows_read_is_blocking_and_never_touches_select(self) -> None:
        calls: list[tuple[int, int]] = []

        def fake_read(fd: int, size: int) -> bytes:
            calls.append((fd, size))
            return b'{"id":1,"method":"ping"}\n'

        with (
            mock.patch.object(sidecar.os, "name", "nt"),
            mock.patch.object(sidecar.os, "read", side_effect=fake_read),
            mock.patch.object(
                sidecar.os,
                "set_blocking",
                side_effect=AssertionError("Windows 分支不应调用 set_blocking"),
            ),
            mock.patch.object(
                sidecar.select,
                "select",
                side_effect=AssertionError("Windows 分支不应调用 select"),
            ),
        ):
            data = sidecar._read_request_chunk(4096)
        self.assertEqual(data, b'{"id":1,"method":"ping"}\n')
        self.assertEqual(calls, [(sidecar._PROTOCOL_FD, 4096)])

    def test_windows_read_returns_eof_without_looping(self) -> None:
        with (
            mock.patch.object(sidecar.os, "name", "nt"),
            mock.patch.object(sidecar.os, "read", return_value=b""),
        ):
            self.assertEqual(sidecar._read_request_chunk(), b"")

    def test_windows_read_turns_oserror_into_eof(self) -> None:
        with (
            mock.patch.object(sidecar.os, "name", "nt"),
            mock.patch.object(sidecar.os, "read", side_effect=OSError("broken pipe")),
        ):
            self.assertEqual(sidecar._read_request_chunk(), b"")


class SidecarMediaListCacheTests(unittest.TestCase):
    """media.list 变更指纹缓存：未变化时不得重复查询完整媒体库。"""

    def tearDown(self) -> None:
        # 先等后台兜底/整库查询收尾，避免把线程状态和缓存泄漏到下一个用例。
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if (
                not sidecar._MEDIA_RECONCILE_ACTIVE
                and not sidecar._MEDIA_REBUILD_ACTIVE
            ):
                break
            time.sleep(0.02)
        sidecar._MEDIA_REBUILD_ACTIVE = False
        sidecar._MEDIA_RECONCILE_ACTIVE = False
        sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0
        sidecar._PROVIDER = self.saved_provider
        sidecar._ITEMS.clear()
        sidecar._ITEMS.update(self.saved_items)
        sidecar._MEDIA_CACHE = self.saved_cache
        with sidecar._MEDIA_BOOTSTRAP_LOCK:
            sidecar._MEDIA_BOOTSTRAP_ATTEMPTED.clear()
            sidecar._MEDIA_BOOTSTRAP_INFLIGHT.clear()
            sidecar._MEDIA_BOOTSTRAP_FAILURES.clear()

    def setUp(self) -> None:
        super().setUp()
        self.saved_provider = sidecar._PROVIDER
        self.saved_items = dict(sidecar._ITEMS)
        self.saved_cache = sidecar._MEDIA_CACHE
        sidecar._MEDIA_CACHE = None
        sidecar._MEDIA_REBUILD_ACTIVE = False
        sidecar._MEDIA_RECONCILE_ACTIVE = False
        sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0
        with sidecar._MEDIA_BOOTSTRAP_LOCK:
            sidecar._MEDIA_BOOTSTRAP_ATTEMPTED.clear()
            sidecar._MEDIA_BOOTSTRAP_INFLIGHT.clear()
            sidecar._MEDIA_BOOTSTRAP_FAILURES.clear()

    @staticmethod
    def _items(count: int = 2) -> list[object]:
        return [
            SimpleNamespace(
                id=f"android:fake:{index}",
                filename=f"a{index}.jpg",
                kind="image",
                created_at=None,
                size=100 + index,
                width=None,
                height=None,
                duration=None,
            )
            for index in range(count)
        ]

    def _provider(self, revision: str | None = "rev-1", *, raises: bool = False):
        items = self._items()
        outer = self

        class FakeProvider:
            def __init__(self) -> None:
                self.list_calls = 0
                self.probe_calls = 0
                self.scan_started = threading.Event()
                self.revision = revision

            def active_device_key(self) -> str:
                return "android:fake"

            def connected_devices(self) -> list[object]:
                return []

            def select_device(self, key: str) -> bool:
                return key == "android:fake"

            def media_revision(self) -> str | None:
                self.probe_calls += 1
                if raises:
                    raise RuntimeError("设备读取失败")
                return self.revision

            def list_media(self) -> list[object]:
                self.list_calls += 1
                self.scan_started.set()
                if self.list_error is not None:
                    raise self.list_error
                release = self.scan_release
                if release is not None:
                    release.wait(5.0)
                if self.list_delay:
                    time.sleep(self.list_delay)
                return items

        FakeProvider.list_delay = 0.0
        FakeProvider.scan_release = None
        FakeProvider.list_error = None
        return FakeProvider()


    def test_harmony_probe_wakes_only_on_change_and_delta_preserves_full_scan_time(self) -> None:
        provider = self._provider()
        provider.active_device_key = lambda: "harmony:active"
        provider.device_connected = lambda: True
        provider.active = SimpleNamespace(
            poll_media_revision=mock.Mock(side_effect=lambda: provider.revision),
            list_media_delta=mock.Mock(return_value=self._items(3)),
        )
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        full_at = sidecar._MEDIA_CACHE["fullAt"]
        self.assertNotIn("mediaChanged", sidecar.handle_devices_refresh({}))
        provider.active.poll_media_revision.assert_not_called()
        probe = {"probeMedia": True}
        self.assertNotIn("mediaChanged", sidecar.handle_devices_refresh(probe))
        provider.revision = "rev-2"
        self.assertTrue(sidecar.handle_devices_refresh(probe)["mediaChanged"])
        second = sidecar.handle_media_list({})
        self.assertEqual(len(second["items"]), 3)
        self.assertEqual(second["scannedAt"], first["scannedAt"])
        self.assertEqual(sidecar._MEDIA_CACHE["fullAt"], full_at)
        self.assertEqual(provider.list_calls, 1)
        self.assertNotIn("mediaChanged", sidecar.handle_devices_refresh(probe))
        # 兜底核对不能再次走增量；后台读到差异后，即使指纹相同也要通知一次。
        sidecar._MEDIA_CACHE["fullAt"] -= 16.0
        sidecar.handle_media_list({})
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE))
        self.assertEqual(provider.list_calls, 2)
        self.assertEqual(provider.active.list_media_delta.call_count, 1)
        self.assertTrue(sidecar.handle_devices_refresh(probe)["mediaChanged"])
        self.assertEqual(sidecar.handle_media_list({})["items"], first["items"])
        self.assertNotIn("mediaChanged", sidecar.handle_devices_refresh(probe))

    def test_harmony_probe_discards_snapshot_when_device_switches(self) -> None:
        provider = self._provider()
        provider.key = "harmony:first"
        provider.active_device_key = lambda: provider.key
        provider.device_connected = lambda: True
        def change_during_probe():
            provider.key = "android:second"
            return "rev-2"
        provider.active = SimpleNamespace(poll_media_revision=change_during_probe)
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        snapshot = sidecar.handle_devices_refresh({"probeMedia": True})
        self.assertEqual(snapshot["activeKey"], "android:second")
        self.assertNotIn("mediaChanged", snapshot)

    def test_harmony_modified_time_is_independent_of_filename_and_size(self) -> None:
        item = self._items(1)[0]
        item.modified_at = 1700000000.1
        self.assertNotIn("sourceModifiedAt", sidecar._media_payload(item))
        item.id = "harmony:test:photo"
        first = sidecar._media_payload(item)
        item.modified_at += 0.0005
        self.assertNotEqual(first["sourceModifiedAt"], sidecar._media_payload(item)["sourceModifiedAt"])

    def test_wpd_first_page_and_screenshots_share_the_complete_cache(self) -> None:
        provider = self._provider(revision=None)
        sidecar._PROVIDER = provider
        key = "wpd:unit"
        provider.active_device_key = lambda: key
        entries = self._items(3)
        for i, item in enumerate(entries):
            item.id = f"{key}:{i}"
        entries[1].kind = "video"
        provider.list_media_fast = mock.Mock(return_value=(entries, True))
        provider.ios_screenshots = mock.Mock(return_value=({entries[2].id}, 1, 0))
        first = sidecar.handle_media_list({})
        self.assertIsNone(first["scannedAt"])
        provider.ios_screenshots.assert_not_called()
        filtered = sidecar.handle_media_list({"iosScreenshotsFor": key})
        self.assertEqual(filtered["items"], [first["items"][2]])
        self.assertEqual(filtered["screenshotScan"], {"total": 2, "pending": 1, "skipped": 0})
        self.assertEqual(provider.ios_screenshots.call_args.args[0], [entries[0], entries[2]])
        self.assertEqual(sidecar.handle_media_list({})["items"], first["items"])
        self.assertEqual(sidecar._lookup_item(entries[1].id), entries[1])
        self.assertEqual(provider.list_calls, 0)
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16
        sidecar.handle_media_list({})
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE))
        provider.list_media_fast.assert_called_once()
        self.assertEqual(provider.list_calls, 1)
        self.assertIsNotNone(sidecar._MEDIA_CACHE["scannedAt"])

    def test_screenshot_rejects_wrong_key_and_switch_away_and_back(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        key = "iphone:unit"
        provider.active_device_key = lambda: key
        for target in ["iphone:other", "android:unit", "", 123]:
            with self.assertRaisesRegex(RuntimeError, "iPhone"):
                sidecar.handle_media_list({"iosScreenshotsFor": target})
        self.assertEqual(provider.list_calls, 0)

        def switch_during_filter(images, check):
            sidecar._bump_media_device_epoch()
            return {images[0].id}, 0, 0

        provider.ios_screenshots = switch_during_filter
        with self.assertRaisesRegex(RuntimeError, "设备已切换"):
            sidecar.handle_media_list({"iosScreenshotsFor": key})

    def test_reconcile_failure_backs_off_before_retry(self) -> None:
        """后台核对失败后短暂退避，设备不稳定时不要每 3 秒又扫一次整库。"""
        provider = self._provider()
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        assert sidecar._MEDIA_CACHE is not None
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16.0
        provider.list_error = RuntimeError("设备读取失败")

        sidecar.handle_media_list({})
        self.assertTrue(
            self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE),
        )
        failed_calls = provider.list_calls
        self.assertGreater(failed_calls, 1)
        self.assertGreater(sidecar._MEDIA_RECONCILE_FAILED_AT, 0.0)

        # 退避窗口内的轮询继续返回旧列表，不再发起整库扫描。
        for _ in range(3):
            sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, failed_calls)

    def test_reuses_cached_list_until_revision_changes(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        second = sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(first["items"], second["items"])
        self.assertEqual(first["deviceKey"], "android:fake")
        self.assertEqual(sidecar._ITEMS["android:fake:0"].filename, "a0.jpg")

        provider.revision = "rev-2"
        sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)

    def test_cached_checks_do_not_advance_actual_scan_time(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        with mock.patch.object(sidecar.time, "time", return_value=1000):
            first = sidecar.handle_media_list({})
        with mock.patch.object(sidecar.time, "time", return_value=1005):
            second = sidecar.handle_media_list({})
        self.assertEqual(first["scannedAt"], 1000000)
        self.assertEqual(second["scannedAt"], first["scannedAt"])
        self.assertEqual(second["refreshedAt"], 1005000)
        self.assertEqual(provider.list_calls, 1)

    def test_changes_during_full_scan_are_not_hidden_by_a_post_scan_fingerprint(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        original = provider.list_media
        def scan_and_change():
            items = original()
            provider.revision = "rev-2"
            return items
        provider.list_media = scan_and_change
        sidecar.handle_media_list({})
        self.assertEqual(sidecar._MEDIA_CACHE["revision"], "rev-1")
        sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)
        self.assertEqual(sidecar._MEDIA_CACHE["revision"], "rev-2")
        sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)

    def test_failed_scan_keeps_the_last_successful_scan_timestamp(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        provider.revision = "rev-2"
        provider.list_error = RuntimeError("private scan failure")
        with self.assertRaises(RuntimeError):
            sidecar.handle_media_list({})
        self.assertEqual(sidecar._MEDIA_CACHE["scannedAt"], first["scannedAt"])

    def test_fallback_reconcile_updates_scan_time_only_when_scan_completes(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16
        provider.scan_release = threading.Event()
        provider.scan_started = threading.Event()
        cached = sidecar.handle_media_list({})
        try:
            self.assertTrue(provider.scan_started.wait(2))
            self.assertEqual(cached["scannedAt"], first["scannedAt"])
            self.assertEqual(sidecar._MEDIA_CACHE["scannedAt"], first["scannedAt"])
        finally:
            provider.scan_release.set()
            self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE))
        self.assertGreaterEqual(sidecar._MEDIA_CACHE["scannedAt"], first["scannedAt"])
        self.assertEqual(provider.list_calls, 2)

    def test_disk_first_screen_does_not_claim_a_successful_current_scan(self) -> None:
        provider = self._disk_provider(self._items(2))
        sidecar._PROVIDER = provider
        with mock.patch.object(sidecar, "_schedule_media_reconcile"):
            result = sidecar.handle_media_list({})
        self.assertIsNone(result["scannedAt"])
        self.assertEqual(provider.list_calls, 0)
        self.assertGreater(result["refreshedAt"], 0)

    def _disk_provider(self, cached: list[object], *, disk_error=None):
        """带磁盘列表缓存的 fake：load_cached_media() 返回上次成功列表。"""
        live_items = self._items()

        class FakeProvider:
            def __init__(self) -> None:
                self.list_calls = 0
                self.load_calls = 0
                self.scan_started = threading.Event()
                self.list_delay = 0.0
                self.revision = None
                self.disk_error = disk_error
                self.live_items = live_items

            def active_device_key(self) -> str:
                return "android:fake"

            def connected_devices(self) -> list[object]:
                return []

            def select_device(self, key: str) -> bool:
                return key == "android:fake"

            def load_cached_media(self) -> list[object]:
                self.load_calls += 1
                if self.disk_error is not None:
                    raise self.disk_error
                return list(cached)

            def media_revision(self) -> str | None:
                return self.revision

            def list_media(self) -> list[object]:
                self.list_calls += 1
                self.scan_started.set()
                if self.list_delay:
                    time.sleep(self.list_delay)
                return list(self.live_items)

        return FakeProvider()

    def test_cold_start_returns_disk_cache_before_enumeration(self) -> None:
        """冷启动时先用上次落盘的列表，首屏不再等整库枚举。"""
        provider = self._disk_provider(self._items(3))
        provider.list_delay = 0.2
        sidecar._PROVIDER = provider

        started = time.monotonic()
        result = sidecar.handle_media_list({})
        elapsed = time.monotonic() - started

        # 相对断言：必须在这次整库查询（0.2 秒）返回之前给出首屏，
        # 不依赖宿主机的绝对耗时，避免慢机器/CI 上偶发失败。
        self.assertLess(elapsed, provider.list_delay)
        self.assertEqual(provider.load_calls, 1)
        self.assertEqual(
            [item["id"] for item in result["items"]],
            ["android:fake:0", "android:fake:1", "android:fake:2"],
        )
        # 缩略图查找表也要恢复，否则首屏卡片会一直显示占位图。
        self.assertIn("android:fake:2", sidecar._ITEMS)
        # fullAt=0：15 秒兜底立即在后台核对，不阻塞这次响应。
        self.assertTrue(
            self._wait_until(lambda: provider.list_calls == 1),
            "后台核对没有在磁盘列表之后执行",
        )
        self.assertTrue(
            self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE),
        )
        assert sidecar._MEDIA_CACHE is not None
        self.assertEqual(
            [item.id for item in sidecar._MEDIA_CACHE["items"]],
            ["android:fake:0", "android:fake:1"],
        )

    def test_disk_cache_is_read_once_per_device(self) -> None:
        provider = self._disk_provider(self._items(2))
        sidecar._PROVIDER = provider

        sidecar.handle_media_list({})
        sidecar.handle_media_list({})

        self.assertEqual(provider.load_calls, 1)
        # 第二次轮询直接用内存缓存；后台核对可能已在跑，但不能再读一次磁盘。
        self.assertEqual(sidecar._MEDIA_BOOTSTRAP_ATTEMPTED, {"android:fake"})

    def test_disk_cache_is_read_again_after_device_switch(self) -> None:
        provider = self._disk_provider(self._items(2))
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        self.assertEqual(provider.load_calls, 1)

        sidecar._bump_media_device_epoch()
        sidecar._invalidate_media_cache()
        sidecar.handle_media_list({})

        self.assertEqual(provider.load_calls, 2)

    def test_disk_cache_failure_falls_back_to_full_scan(self) -> None:
        provider = self._disk_provider([], disk_error=OSError("坏缓存"))
        sidecar._PROVIDER = provider

        result = sidecar.handle_media_list({})

        self.assertEqual(provider.load_calls, 1)
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(len(result["items"]), 2)

    def test_empty_disk_cache_falls_back_to_full_scan(self) -> None:
        provider = self._disk_provider([])
        sidecar._PROVIDER = provider

        result = sidecar.handle_media_list({})

        self.assertEqual(provider.load_calls, 1)
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(len(result["items"]), 2)

    def test_empty_disk_cache_is_read_once_per_device(self) -> None:
        """空缓存不写内存，attempted 仍要拦住后续轮询的重复读盘。"""
        provider = self._disk_provider([])
        sidecar._PROVIDER = provider

        sidecar._bootstrap_media_cache(provider, "android:fake")
        sidecar._bootstrap_media_cache(provider, "android:fake")

        self.assertEqual(provider.load_calls, 1)

    def test_bootstrap_never_returns_another_device_listing(self) -> None:
        """读盘期间切设备：旧 key 不得配上新设备的列表。

        渲染层只按 deviceKey 取列表、不校验条目归属，一旦错配就会短暂显示
        另一台设备的媒体；这里让 loader 在返回前切换设备并递增代次。
        """
        other = [
            SimpleNamespace(
                id="android:other:0",
                filename="b0.jpg",
                kind="image",
                created_at=None,
                size=1,
                width=None,
                height=None,
                duration=None,
            )
        ]
        state = {"key": "android:fake"}

        class SwitchingProvider:
            def __init__(self) -> None:
                self.load_calls = 0
                self.list_calls = 0

            def active_device_key(self) -> str:
                return state["key"]

            def connected_devices(self) -> list[object]:
                return []

            def select_device(self, key: str) -> bool:
                return key in {"android:fake", "android:other"}

            def load_cached_media(self) -> list[object]:
                self.load_calls += 1
                state["key"] = "android:other"
                sidecar._bump_media_device_epoch()
                return list(other)

            def media_revision(self) -> str | None:
                return None

            def list_media(self) -> list[object]:
                self.list_calls += 1
                return list(other)

        provider = SwitchingProvider()
        sidecar._PROVIDER = provider

        result = sidecar.handle_media_list({})

        # 第一次读盘属于 android:fake，读盘期间切到 android:other，列表被丢弃；
        # 随后 _media_list_impl 复核到新 key，为 android:other 再读一次磁盘首屏，
        # 因此 load_calls 为 2，但整库查询只有 1 次。
        self.assertEqual(provider.load_calls, 2)
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(result["deviceKey"], "android:other")
        for item in result["items"]:
            self.assertTrue(item["id"].startswith(result["deviceKey"] + ":"))
        cache = sidecar._MEDIA_CACHE
        if cache is not None:
            for item in cache["items"]:
                self.assertTrue(item.id.startswith(cache["deviceKey"] + ":"))

    def test_bootstrap_discards_listing_when_device_epoch_changes(self) -> None:
        """代次变化（切走再切回）也不能把旧列表写进缓存。"""
        cached = self._items(3)

        class EpochProvider:
            def __init__(self) -> None:
                self.load_calls = 0
                self.list_calls = 0

            def active_device_key(self) -> str:
                return "android:fake"

            def connected_devices(self) -> list[object]:
                return []

            def select_device(self, key: str) -> bool:
                return key == "android:fake"

            def load_cached_media(self) -> list[object]:
                self.load_calls += 1
                sidecar._bump_media_device_epoch()
                return list(cached)

            def media_revision(self) -> str | None:
                return None

            def list_media(self) -> list[object]:
                self.list_calls += 1
                return [
                    SimpleNamespace(
                        id="android:fake:live",
                        filename="live.jpg",
                        kind="image",
                        created_at=None,
                        size=2,
                        width=None,
                        height=None,
                        duration=None,
                    )
                ]

        provider = EpochProvider()
        sidecar._PROVIDER = provider

        result = sidecar.handle_media_list({})

        self.assertEqual(provider.load_calls, 1)
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual([item["id"] for item in result["items"]], ["android:fake:live"])

    @staticmethod
    def _wait_until(predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_reconcile_expiry_returns_cached_list_then_refreshes_in_background(
        self,
    ) -> None:
        """15 秒兜底到期不得阻塞渲染层：先给旧列表，后台再核对一次。"""
        provider = self._provider()
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        assert sidecar._MEDIA_CACHE is not None
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16.0
        provider.list_delay = 0.4

        started = time.monotonic()
        second = sidecar.handle_media_list({})
        elapsed = time.monotonic() - started

        # 立即返回旧列表，不等待整库扫描；用后台查询耗时作相对阈值。
        self.assertLess(elapsed, provider.list_delay)
        self.assertEqual(second["items"], first["items"])
        # 后台核对完成后刷新缓存：下一次轮询拿到新列表、列表查询次数 +1。
        self.assertTrue(
            self._wait_until(lambda: provider.list_calls == 2),
            "后台兜底核对没有执行",
        )
        self.assertTrue(
            self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE),
        )
        assert sidecar._MEDIA_CACHE is not None
        self.assertGreater(sidecar._MEDIA_CACHE["fullAt"], time.monotonic() - 5.0)
        third = sidecar.handle_media_list({})
        self.assertEqual(third["deviceKey"], "android:fake")
        self.assertEqual(provider.list_calls, 2)

    def test_reconcile_requests_do_not_queue_multiple_scans(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        assert sidecar._MEDIA_CACHE is not None
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16.0
        provider.scan_release = threading.Event()

        # 第一个请求触发后台核对；等它真的进到扫描里，再模拟后续轮询。
        sidecar.handle_media_list({})
        self.assertTrue(
            self._wait_until(lambda: provider.list_calls == 2),
            "后台兜底核对没有启动",
        )
        # 后台核对已被卡在扫描里，后续轮询继续返回旧列表且不再排队扫描。
        for _ in range(3):
            sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)

        provider.scan_release.set()
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE))
        provider.scan_release = None

    def test_concurrent_misses_share_a_single_full_query(self) -> None:
        """两个请求同时未命中缓存时只跑一次整库查询，另一个复用结果。"""
        provider = self._provider()
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        provider.revision = "rev-2"
        provider.list_delay = 0.2

        results: list[dict] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                results.append(sidecar.handle_media_list({}))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)

        self.assertEqual(errors, [])
        self.assertEqual(len(results), 2)
        self.assertEqual(provider.list_calls, 2)
        self.assertEqual(results[0]["items"], results[1]["items"])
        assert sidecar._MEDIA_CACHE is not None
        self.assertEqual(sidecar._MEDIA_CACHE["revision"], "rev-2")

    def test_poll_during_rebuild_returns_previous_list_without_probe(self) -> None:
        """整库查询在飞时，轮询不再探测指纹（否则会白等一次 HDC 扫描）。"""
        provider = self._provider()
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        provider.revision = "rev-2"
        provider.scan_release = threading.Event()
        # 首轮 handle_media_list 已经置位过一次 scan_started，这里必须换成新事件，
        # 否则后面的 wait() 会立刻返回，主线程的轮询可能抢在 rebuild 线程置位
        # _MEDIA_REBUILD_ACTIVE 之前进入（曾导致约 5 秒的偶发失败）。
        provider.scan_started = threading.Event()

        rebuild = threading.Thread(target=lambda: sidecar.handle_media_list({}))
        rebuild.start()
        try:
            self.assertTrue(provider.scan_started.wait(5.0))
            probes_before = provider.probe_calls
            started = time.monotonic()
            polled = sidecar.handle_media_list({})
            elapsed = time.monotonic() - started
            # 在飞整库查询被事件卡住，轮询必须立即返回旧列表；0.5 秒只
            # 用于排除「等整库查询」的量级，不承诺宿主机绝对性能。
            self.assertLess(elapsed, 0.5)
            self.assertEqual(provider.probe_calls, probes_before)
            self.assertEqual(polled["items"], first["items"])
        finally:
            provider.scan_release.set()
            rebuild.join(10)
            provider.scan_release = None
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_REBUILD_ACTIVE))

    def test_without_revision_reuses_cache_then_reconciles(self) -> None:
        """无指纹通道（AFC / WPD）不能每次轮询都整库扫描。

        WPD 实测整库查询约 6.5 秒；3 秒轮询每次都排队扫描时，45 秒客户端
        超时后的重试会继续堆在锁后面（线上日志单次等到 218 秒）。
        """
        provider = self._provider()
        # 实例属性遮蔽类方法：getattr 得到 None，等价于适配器不提供指纹。
        provider.media_revision = None
        sidecar._PROVIDER = provider
        first = sidecar.handle_media_list({})
        second = sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(first["items"], second["items"])
        assert sidecar._MEDIA_CACHE is not None
        self.assertIsNone(sidecar._MEDIA_CACHE["revision"])

        # 15 秒兜底到期：立即返回旧列表，后台补一次整库查询。
        sidecar._MEDIA_CACHE["fullAt"] = time.monotonic() - 16.0
        provider.list_delay = 0.4
        started = time.monotonic()
        third = sidecar.handle_media_list({})
        # 相对阈值：必须早于被打断的后台整库查询返回。
        self.assertLess(time.monotonic() - started, provider.list_delay)
        self.assertEqual(third["items"], first["items"])
        self.assertTrue(
            self._wait_until(lambda: provider.list_calls == 2),
            "无指纹通道的后台兜底核对没有执行",
        )
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_RECONCILE_ACTIVE))

    def test_revisionless_waiting_polls_reuse_first_scan(self) -> None:
        """首次整库查询期间排队的轮询拿到结果后不再重复扫描。"""
        provider = self._provider()
        provider.media_revision = None
        provider.list_delay = 0.3
        sidecar._PROVIDER = provider
        results: list[dict] = []

        def worker() -> None:
            results.append(sidecar.handle_media_list({}))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(results), 4)
        self.assertEqual(provider.list_calls, 1)
        self.assertTrue(all(result["items"] == results[0]["items"] for result in results))

    def test_probe_failure_reuses_cache_for_fallback_window(self) -> None:
        provider = self._provider(raises=True)
        sidecar._PROVIDER = provider
        stderr = StringIO()
        with redirect_stderr(stderr):
            first = sidecar.handle_media_list({})
            second = sidecar.handle_media_list({})
        # 指纹探测失败与“无指纹”一样退化为按设备复用，15 秒兜底再核对；
        # 不能因为一次探测失败就每次轮询阻塞整库查询。
        self.assertEqual(provider.list_calls, 1)
        self.assertEqual(first["items"], second["items"])
        assert sidecar._MEDIA_CACHE is not None
        self.assertIsNone(sidecar._MEDIA_CACHE["revision"])
        self.assertIn('media revision probe failed: RuntimeError', stderr.getvalue())

    def test_select_device_invalidates_cache(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        self.assertIsNotNone(sidecar._MEDIA_CACHE)
        sidecar.handle_devices_select({"key": "android:fake"})
        self.assertIsNone(sidecar._MEDIA_CACHE)

    def test_cache_skips_with_unknown_device_key(self) -> None:
        provider = self._provider()
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        assert sidecar._MEDIA_CACHE is not None
        sidecar._MEDIA_CACHE["deviceKey"] = "android:other"
        sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)

    @staticmethod
    def _race_item(device: str, index: int) -> object:
        return SimpleNamespace(
            id=f"android:{device}:{index}",
            filename=f"{device}{index}.jpg",
            kind="image",
            created_at=None,
            size=100 + index,
            width=None,
            height=None,
            duration=None,
        )

    def _race_provider(self, items_by_key: dict[str, list[object]]):
        """第一次 list_media 卡住，允许测试在扫描中切换 active key。"""

        class RaceProvider:
            def __init__(self) -> None:
                self.key = "A"
                self.scan_started = threading.Event()
                self.release = threading.Event()
                self.calls: list[str] = []
                self.revisions = {"A": "rev-A", "B": "rev-B"}

            def active_device_key(self) -> str:
                return "android:" + self.key

            def media_revision(self) -> str:
                return self.revisions[self.key]

            def list_media(self) -> list[object]:
                key = self.key
                self.calls.append(key)
                self.scan_started.set()
                self.release.wait(5.0)
                return items_by_key[key]

        return RaceProvider()

    def test_device_change_during_full_scan_never_caches_old_items(self) -> None:
        """A 查询中切到 B：不能把 A 的 items 写成 B 的缓存或响应。"""
        items_a = [self._race_item("A", 0)]
        items_b = [self._race_item("B", 0)]
        provider = self._race_provider({"A": items_a, "B": items_b})
        sidecar._PROVIDER = provider
        results: list[dict] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                results.append(sidecar.handle_media_list({}))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(provider.scan_started.wait(5.0), "整库查询没有启动")
            provider.key = "B"
            provider.release.set()
            thread.join(10)
        finally:
            provider.release.set()
            thread.join(10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        result = results[0]
        self.assertEqual(result["deviceKey"], "android:B")
        self.assertEqual(
            [item["id"] for item in result["items"]],
            ["android:B:0"],
        )
        assert sidecar._MEDIA_CACHE is not None
        self.assertEqual(sidecar._MEDIA_CACHE["deviceKey"], "android:B")
        self.assertEqual(
            [item.id for item in sidecar._MEDIA_CACHE["items"]],
            ["android:B:0"],
        )
        self.assertEqual(
            [item["id"] for item in sidecar._MEDIA_CACHE["payload"]],
            ["android:B:0"],
        )
        self.assertEqual(set(sidecar._ITEMS), {"android:B:0"})
        # 第一次 A 的结果被丢弃，随后按 B 重试一次。
        self.assertEqual(provider.calls, ["A", "B"])

    def test_device_change_returns_current_device_cache_instead_of_old_items(
        self,
    ) -> None:
        """切设备后已有当前设备缓存时，直接返回该缓存，不重扫也不覆盖。"""
        items_a = [self._race_item("A", 0)]
        items_b = [self._race_item("B", 0)]
        provider = self._race_provider({"A": items_a, "B": items_b})
        sidecar._PROVIDER = provider
        sidecar._MEDIA_CACHE = {
            "deviceKey": "android:B",
            "revision": "rev-B",
            "fullAt": time.monotonic(),
            "items": items_b,
            "payload": [sidecar._media_payload(item) for item in items_b],
        }
        results: list[dict] = []
        errors: list[BaseException] = []

        def worker() -> None:
            try:
                results.append(sidecar.handle_media_list({}))
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        try:
            self.assertTrue(provider.scan_started.wait(5.0), "整库查询没有启动")
            provider.key = "B"
            provider.release.set()
            thread.join(10)
        finally:
            provider.release.set()
            thread.join(10)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["deviceKey"], "android:B")
        self.assertEqual(
            [item["id"] for item in results[0]["items"]],
            ["android:B:0"],
        )
        assert sidecar._MEDIA_CACHE is not None
        self.assertEqual(sidecar._MEDIA_CACHE["deviceKey"], "android:B")
        self.assertEqual(
            [item.id for item in sidecar._MEDIA_CACHE["items"]],
            ["android:B:0"],
        )
        self.assertEqual(set(sidecar._ITEMS), {"android:B:0"})
        self.assertEqual(provider.calls, ["A"])


class SidecarScrollAnchorTests(unittest.TestCase):
    def request(self, **point):
        return {"event": {"type": "scroll", "deltaX": .1, "deltaY": 0, **point},
                "deviceKey": "android:unit", "sessionId": "unit", "seq": 1}

    def test_scroll_anchor_survives_sidecar_validation_and_legacy_is_accepted(self):
        for point in ({}, {"x": .6, "y": .2}):
            request = self.request(**point)
            event, *_ = sidecar._validate_mirror_input_params(request)
            self.assertEqual(event, request["event"])

    def test_partial_nonfinite_or_out_of_bounds_anchor_is_rejected(self):
        for point in ({"x": .5}, {"y": .5}, {"x": True, "y": .5}, {"x": float("nan"), "y": .5},
                      {"x": .5, "y": float("inf")}, {"x": -1, "y": .5}, {"x": .5, "y": 2}):
            with self.subTest(point=point), self.assertRaisesRegex(RuntimeError, "起点"):
                sidecar._validate_mirror_input_params(self.request(**point))


class SidecarReconcileLockTests(unittest.TestCase):
    """兜底核对拿不到 rebuild 锁时不能误报失败并退避 5 秒。"""

    def test_reconcile_lock_busy_does_not_mark_failure(self) -> None:
        previous_failed = sidecar._MEDIA_RECONCILE_FAILED_AT
        holding = threading.Event()
        release_lock = threading.Event()

        def hold_lock() -> None:
            if not sidecar._MEDIA_REBUILD_LOCK.acquire(timeout=1.0):
                return
            try:
                holding.set()
                release_lock.wait()
            finally:
                sidecar._MEDIA_REBUILD_LOCK.release()

        holder = threading.Thread(
            target=hold_lock,
            name="test-rebuild-lock-holder",
            daemon=True,
        )
        holder.start()
        try:
            self.assertTrue(
                holding.wait(1.0),
                "测试线程未能持有 media rebuild 锁",
            )
            self.assertFalse(sidecar._MEDIA_RECONCILE_ACTIVE)
            sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0
            sidecar._schedule_media_reconcile(object(), "android:fake")
            deadline = time.monotonic() + 2.0
            while (
                sidecar._MEDIA_RECONCILE_ACTIVE
                and time.monotonic() < deadline
            ):
                time.sleep(0.01)
            self.assertFalse(sidecar._MEDIA_RECONCILE_ACTIVE)
            self.assertEqual(sidecar._MEDIA_RECONCILE_FAILED_AT, 0.0)
        finally:
            release_lock.set()
            holder.join(2.0)
            self.assertFalse(holder.is_alive())
            sidecar._MEDIA_RECONCILE_FAILED_AT = previous_failed


class SidecarControlChannelTests(unittest.TestCase):
    """控制方法不能排在 4 个媒体任务后面。"""

    def test_control_methods_route_to_control_executor(self) -> None:
        control = mock.Mock()
        media = mock.Mock()
        with (
            mock.patch.object(sidecar, "_CONTROL_EXECUTOR", control),
            mock.patch.object(sidecar, "_EXECUTOR", media),
        ):
            for method in sorted(sidecar._CONTROL_METHODS):
                control.reset_mock()
                media.reset_mock()
                sidecar._dispatch_line(
                    json.dumps({"id": 1, "method": method, "params": {}})
                )
                control.submit.assert_called_once()
                media.submit.assert_not_called()

            control.reset_mock()
            media.reset_mock()
            sidecar._dispatch_line(
                json.dumps({"id": 2, "method": "media.list", "params": {}})
            )
            media.submit.assert_called_once()
            control.submit.assert_not_called()

    def test_shutdown_executors_is_idempotent(self) -> None:
        control = mock.Mock()
        media = mock.Mock()
        mirror_pool = mock.Mock()
        mcp_pool = mock.Mock()
        with (
            mock.patch.object(sidecar, "_CONTROL_EXECUTOR", control),
            mock.patch.object(sidecar, "_EXECUTOR", media),
            mock.patch.object(sidecar, "_MIRROR_EXECUTOR", mirror_pool),
            mock.patch.object(sidecar, "_MCP_EXECUTOR", mcp_pool),
            mock.patch.object(sidecar, "_HARMONY_SCREEN_EXECUTOR") as screen_pool,
            mock.patch.object(sidecar, "_HARMONY_CLIPBOARD_EXECUTOR") as paste_pool,
            mock.patch.object(sidecar, "_EXECUTORS_SHUTDOWN", False),
        ):
            sidecar._shutdown_executors()
            sidecar._shutdown_executors()
        control.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        media.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        mirror_pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        mcp_pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        screen_pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        paste_pool.shutdown.assert_called_once_with(wait=False, cancel_futures=True)

    def test_mcp_capture_and_interaction_do_not_block_control_executor(self) -> None:
        control = mock.Mock()
        mcp_pool = mock.Mock()
        with (
            mock.patch.object(sidecar, "_CONTROL_EXECUTOR", control),
            mock.patch.object(sidecar, "_MCP_EXECUTOR", mcp_pool),
        ):
            for method in ("mcp.capture", "mcp.interact", "mcp.cancel"):
                sidecar._dispatch_line(json.dumps({"id": 4, "method": method, "params": {}}))
        self.assertEqual(mcp_pool.submit.call_count, 2)
        control.submit.assert_called_once()

    @unittest.skipIf(sys.platform == "win32", "POSIX 文件权限")
    def test_mcp_capture_file_is_private_and_release_removes_it(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(sidecar, "_PREVIEWS", {}),
            mock.patch.object(sidecar._ANDROID_MCP, "capture", return_value=(b"png fixture", {})),
        ):
            with mock.patch.object(sidecar, "PREVIEW_DIR", Path(folder)):
                result = sidecar.handle_mcp_capture({"sessionId": "session", "deviceKey": "android:unit"})
                image = Path(result["path"])
                self.assertEqual(image.stat().st_mode & 0o777, 0o600)
                self.assertEqual(image.read_bytes(), b"png fixture")
                sidecar.handle_media_release_preview({"token": result["token"]})
                self.assertFalse(image.exists())

    def test_mirror_start_routes_to_its_own_executor(self) -> None:
        # 2026-11-16 设备切换失效事故：mirror.start 会阻塞数十秒，必须单独成池，
        # 否则投屏窗口的 mirror.status 会占满控制池、devices.select 排队超时。
        control = mock.Mock()
        media = mock.Mock()
        mirror_pool = mock.Mock()
        with (
            mock.patch.object(sidecar, "_CONTROL_EXECUTOR", control),
            mock.patch.object(sidecar, "_EXECUTOR", media),
            mock.patch.object(sidecar, "_MIRROR_EXECUTOR", mirror_pool),
        ):
            sidecar._dispatch_line(
                json.dumps({"id": 3, "method": "mirror.start", "params": {}})
            )
        mirror_pool.submit.assert_called_once()
        control.submit.assert_not_called()
        media.submit.assert_not_called()
        self.assertNotIn("mirror.start", sidecar._CONTROL_METHODS)
        self.assertIn("mirror.stop", sidecar._CONTROL_METHODS)
        self.assertIn("devices.select", sidecar._CONTROL_METHODS)

    def test_blocked_mirror_start_does_not_starve_device_select(self) -> None:
        # 复现 2026-11-16 事故：投屏窗口的 mirror.status 占住一个控制线程、
        # mirror.start 阻塞数十秒时，点击切换设备必须仍然立即生效。
        # 控制池只有 2 个线程：把 mirror.start 放回控制池会让 devices.select
        # 无线程可用（回归即失败），只有路由到独立镜像池才能通过。
        start_gate = threading.Event()
        status_gate = threading.Event()
        start_entered = threading.Event()
        status_entered = threading.Event()
        select_done = threading.Event()
        frames: list[dict] = []

        def blocked_mirror_start(params: dict) -> dict:
            start_entered.set()
            start_gate.wait(5.0)
            return {}

        def blocked_mirror_status(params: dict) -> dict:
            status_entered.set()
            status_gate.wait(5.0)
            return {}

        def capture(payload: dict) -> None:
            frames.append(payload)
            if payload.get("id") == 700:
                select_done.set()

        original_start = sidecar.HANDLERS["mirror.start"]
        original_status = sidecar.HANDLERS["mirror.status"]
        original_select = sidecar.HANDLERS["devices.select"]
        sidecar.HANDLERS["mirror.start"] = blocked_mirror_start
        sidecar.HANDLERS["mirror.status"] = blocked_mirror_status
        sidecar.HANDLERS["devices.select"] = lambda params: {
            "devices": [],
            "activeKey": None,
        }
        try:
            with mock.patch.object(sidecar, "_write_frame", capture):
                # 事故现场：投屏窗口每 2 秒一次的 mirror.status 先占住一个控制线程。
                sidecar._dispatch_line(
                    json.dumps({"id": 500, "method": "mirror.status", "params": {}})
                )
                self.assertTrue(status_entered.wait(5.0), "mirror.status 未进入执行")
                sidecar._dispatch_line(
                    json.dumps({"id": 600, "method": "mirror.start", "params": {}})
                )
                self.assertTrue(start_entered.wait(5.0), "mirror.start 未进入执行")
                started = time.monotonic()
                sidecar._dispatch_line(
                    json.dumps(
                        {
                            "id": 700,
                            "method": "devices.select",
                            "params": {"key": "android:test"},
                        }
                    )
                )
                self.assertTrue(
                    select_done.wait(2.0),
                    "devices.select 被阻塞的 mirror.start 饿死",
                )
                self.assertLess(time.monotonic() - started, 2.0)
                # 放开两个阻塞请求并等它们收尾，再撤掉 _write_frame 替身，
                # 避免响应帧打到测试输出。
                start_gate.set()
                status_gate.set()
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    if any(frame.get("id") == 600 for frame in frames) and any(
                        frame.get("id") == 500 for frame in frames
                    ):
                        break
                    time.sleep(0.01)
        finally:
            start_gate.set()
            status_gate.set()
            sidecar.HANDLERS["mirror.start"] = original_start
            sidecar.HANDLERS["mirror.status"] = original_status
            sidecar.HANDLERS["devices.select"] = original_select

    def test_control_response_not_starved_by_four_blocked_media_handlers(
        self,
    ) -> None:
        gate = threading.Event()
        counter_lock = threading.Lock()
        started_count = 0
        futures: list = []
        frames: list[dict] = []
        response_done = threading.Event()

        def blocked_media(params: dict) -> dict:
            nonlocal started_count
            with counter_lock:
                started_count += 1
            gate.wait(5.0)
            return {"deviceKey": "android:test", "items": []}

        def capture(payload: dict) -> None:
            frames.append(payload)
            if payload.get("id") == 900:
                response_done.set()

        original = sidecar.HANDLERS["media.list"]
        write_patcher = mock.patch.object(sidecar, "_write_frame", capture)
        real_submit = sidecar._EXECUTOR.submit

        def tracked_submit(*args, **kwargs):
            future = real_submit(*args, **kwargs)
            with counter_lock:
                futures.append(future)
            return future

        submit_patcher = mock.patch.object(
            sidecar._EXECUTOR, "submit", side_effect=tracked_submit
        )
        sidecar.HANDLERS["media.list"] = blocked_media
        write_patcher.start()
        submit_patcher.start()
        try:
            for index in range(4):
                sidecar._dispatch_line(
                    json.dumps(
                        {"id": 100 + index, "method": "media.list", "params": {}}
                    )
                )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                with counter_lock:
                    if started_count >= 4:
                        break
                time.sleep(0.02)
            with counter_lock:
                self.assertEqual(started_count, 4)

            started = time.monotonic()
            sidecar._dispatch_line(
                json.dumps({"id": 900, "method": "mirror.status", "params": {}})
            )
            self.assertTrue(
                response_done.wait(2.0),
                "控制请求被 4 个媒体任务饿死",
            )
            self.assertLess(time.monotonic() - started, 2.0)
        finally:
            gate.set()
            try:
                with counter_lock:
                    pending = list(futures)
                for future in pending:
                    future.result(timeout=5.0)
            finally:
                write_patcher.stop()
                submit_patcher.stop()
                sidecar.HANDLERS["media.list"] = original


class SidecarIphoneChannelTests(unittest.TestCase):
    """settings.set-iphone-channel：校验参数、委托 Provider、失效设备级缓存。"""

    def setUp(self) -> None:
        self.saved_provider = sidecar._PROVIDER
        self.saved_fallback_allowed = sidecar._WPD_FALLBACK_ALLOWED
        sidecar._WPD_FALLBACK_ALLOWED = True
        self.addCleanup(self._restore)

    def _restore(self) -> None:
        sidecar._PROVIDER = self.saved_provider
        sidecar._WPD_FALLBACK_ALLOWED = self.saved_fallback_allowed

    def test_rejects_unknown_channel_before_touching_provider(self) -> None:
        class Provider:
            def set_iphone_channel(self, channel: str) -> None:
                raise AssertionError("非法参数不应到达 Provider")

        sidecar._PROVIDER = Provider()
        for value in (None, "", "AFC", "auto", 1):
            with self.assertRaises(RuntimeError) as context:
                sidecar.handle_set_iphone_channel({"channel": value})
            self.assertEqual(str(context.exception), "iPhone 连接通道参数不正确。")

    def test_reports_unsupported_when_provider_has_no_channel(self) -> None:
        sidecar._PROVIDER = SimpleNamespace()
        result = sidecar.handle_set_iphone_channel({"channel": "afc"})
        self.assertEqual(result, {"channel": "afc", "supported": False})

    def test_applies_channel_and_invalidates_media_state(self) -> None:
        calls: list[str] = []

        class Provider:
            def set_iphone_channel(self, channel: str) -> None:
                calls.append(channel)

        provider = Provider()
        sidecar._PROVIDER = provider
        sidecar._MEDIA_CACHE = {"deviceKey": "wpd:old", "items": [], "payload": {}}
        before = sidecar._media_device_epoch()

        # 连接通道只在 Windows 生效；测试宿主是 macOS，显式模拟 Windows。
        with mock.patch.object(sidecar.host_platform, "system", return_value="Windows"):
            result = sidecar.handle_set_iphone_channel({"channel": "afc"})

        self.assertEqual(result, {"channel": "afc", "supported": True})
        self.assertEqual(calls, ["afc"])
        self.assertEqual(sidecar._media_device_epoch(), before + 1)
        self.assertIsNone(sidecar._MEDIA_CACHE)

    def test_reports_unsupported_on_non_windows_host(self) -> None:
        calls: list[str] = []

        class Provider:
            def set_iphone_channel(self, channel: str) -> None:
                calls.append(channel)

        sidecar._PROVIDER = Provider()
        with mock.patch.object(sidecar.host_platform, "system", return_value="Darwin"):
            result = sidecar.handle_set_iphone_channel({"channel": "wpd"})

        # macOS/Linux 只有 AFC 一条通道：如实返回不支持，且不碰 Provider。
        self.assertEqual(result, {"channel": "wpd", "supported": False})
        self.assertEqual(calls, [])

    def test_setting_wpd_rearms_automatic_fallback(self) -> None:
        class Provider:
            def set_iphone_channel(self, channel: str) -> None:
                pass

        sidecar._PROVIDER = Provider()
        sidecar._WPD_FALLBACK_ALLOWED = False
        with mock.patch.object(sidecar.host_platform, "system", return_value="Windows"):
            result = sidecar.handle_set_iphone_channel({"channel": "wpd"})

        # 用户显式重新选择 WPD 是新的用户意图，允许再自动回退一次。
        self.assertEqual(result, {"channel": "wpd", "supported": True})
        self.assertTrue(sidecar._WPD_FALLBACK_ALLOWED)


class SidecarWpdFallbackTests(unittest.TestCase):
    """WPD 权限拒绝后的自动回退、启动耗时标记与缓存细节回归。"""

    def setUp(self) -> None:
        self.saved_provider = sidecar._PROVIDER
        self.saved_items = dict(sidecar._ITEMS)
        self.saved_cache = sidecar._MEDIA_CACHE
        self.saved_allowed = sidecar._WPD_FALLBACK_ALLOWED
        self.saved_first_media = sidecar._FIRST_MEDIA_LOGGED
        self.saved_first_devices = sidecar._FIRST_DEVICES_LOGGED
        sidecar._PROVIDER = None
        sidecar._MEDIA_CACHE = None
        sidecar._MEDIA_REBUILD_ACTIVE = False
        sidecar._MEDIA_RECONCILE_ACTIVE = False
        sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0
        sidecar._WPD_FALLBACK_ALLOWED = True
        sidecar._FIRST_MEDIA_LOGGED = False
        sidecar._FIRST_DEVICES_LOGGED = False
        with sidecar._MEDIA_BOOTSTRAP_LOCK:
            sidecar._MEDIA_BOOTSTRAP_ATTEMPTED.clear()
            sidecar._MEDIA_BOOTSTRAP_INFLIGHT.clear()
            sidecar._MEDIA_BOOTSTRAP_FAILURES.clear()

    def tearDown(self) -> None:
        sidecar._PROVIDER = self.saved_provider
        sidecar._ITEMS.clear()
        sidecar._ITEMS.update(self.saved_items)
        sidecar._MEDIA_CACHE = self.saved_cache
        sidecar._WPD_FALLBACK_ALLOWED = self.saved_allowed
        sidecar._FIRST_MEDIA_LOGGED = self.saved_first_media
        sidecar._FIRST_DEVICES_LOGGED = self.saved_first_devices
        sidecar._MEDIA_REBUILD_ACTIVE = False
        sidecar._MEDIA_RECONCILE_ACTIVE = False
        sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0
        with sidecar._MEDIA_BOOTSTRAP_LOCK:
            sidecar._MEDIA_BOOTSTRAP_ATTEMPTED.clear()
            sidecar._MEDIA_BOOTSTRAP_INFLIGHT.clear()
            sidecar._MEDIA_BOOTSTRAP_FAILURES.clear()

    @staticmethod
    def _items(count: int = 2) -> list[object]:
        return [
            SimpleNamespace(
                id="fake:item:%d" % index,
                filename="a%d.jpg" % index,
                kind="image",
                created_at=None,
                size=100 + index,
                width=None,
                height=None,
                duration=None,
            )
            for index in range(count)
        ]

    class _FallbackProvider:
        """WPD 首次读媒体被权限拒绝，回退后 AFC 可用的假 Provider。"""

        def __init__(self, items: list[object], *, afc_works: bool = True) -> None:
            self.items = items
            self.afc_works = afc_works
            self.list_calls = 0
            self.fallback_calls = 0
            self.device = "wpd:apple"
            self.connected: list[object] = []

        def active_device_key(self):
            return self.device

        def connected_devices(self):
            return self.connected

        def select_device(self, key: str) -> bool:
            return True

        def media_revision(self):
            return None

        def list_media(self):
            self.list_calls += 1
            if self.device.startswith("wpd:"):
                raise RuntimeError("access_denied 0x80070005 Access is denied")
            if not self.afc_works:
                raise RuntimeError("AFC 会话打开失败")
            return self.items

        def ensure_thumbnails(self, items: list[object]):
            if self.device.startswith("wpd:"):
                raise RuntimeError("access_denied 0x80070005")
            return None

        def fallback_from_wpd_access_denied(self, error: BaseException) -> bool:
            self.fallback_calls += 1
            # 切到 AFC 后设备 key 变化，与真实 AutoMediaProvider 一致。
            self.device = "iphone:afc"
            return True

    def test_access_denied_switches_to_afc_and_retries_once(self) -> None:
        provider = self._FallbackProvider(self._items())
        sidecar._PROVIDER = provider
        lines: list[str] = []
        with (
            mock.patch.object(sidecar.host_platform, "system", return_value="Windows"),
            mock.patch.object(sidecar, "_connection_log", lines.append),
        ):
            result = sidecar.handle_media_list({})

        self.assertEqual(result["deviceKey"], "iphone:afc")
        self.assertEqual(len(result["items"]), 2)
        # 首次 WPD 失败 + 回退后重试一次成功。
        self.assertEqual(provider.list_calls, 2)
        self.assertEqual(provider.fallback_calls, 1)
        self.assertIn(
            "iphone channel fallback wpd-to-afc reason=access_denied", lines
        )

    def test_access_denied_does_not_retry_forever_when_afc_also_fails(self) -> None:
        provider = self._FallbackProvider(self._items(), afc_works=False)
        sidecar._PROVIDER = provider
        with mock.patch.object(sidecar.host_platform, "system", return_value="Windows"):
            with self.assertRaises(RuntimeError):
                sidecar.handle_media_list({})
            first_calls = provider.list_calls
            with self.assertRaises(RuntimeError):
                sidecar.handle_media_list({})

        # 第一次已用掉唯一一次自动回退；AFC 重试仍失败，第二次不得再试。
        self.assertEqual(first_calls, 2)
        self.assertEqual(provider.list_calls, 3)
        self.assertEqual(provider.fallback_calls, 1)
        self.assertFalse(sidecar._WPD_FALLBACK_ALLOWED)

    def test_thumbnail_access_denied_returns_placeholder(self) -> None:
        provider = self._FallbackProvider(self._items())
        sidecar._PROVIDER = provider
        item = self._items(1)[0]
        with sidecar._ITEMS_LOCK:
            sidecar._ITEMS[item.id] = item
        with mock.patch.object(sidecar.host_platform, "system", return_value="Windows"):
            result = sidecar.handle_media_thumbnail(
                {"id": item.id, "width": 160, "height": 120}
            )

        self.assertEqual(result["mime"], "image/jpeg")
        self.assertEqual((result["width"], result["height"]), (160, 120))
        self.assertTrue(result["base64"])
        self.assertEqual(provider.fallback_calls, 1)

    def test_disk_cache_first_screen_does_not_log_startup_media(self) -> None:
        items = self._items()

        class DiskProvider:
            def load_cached_media(self):
                return items

            def active_device_key(self) -> str:
                return "wpd:cached"

            def media_revision(self):
                return None

            def list_media(self):
                return items

        sidecar._PROVIDER = DiskProvider()
        startup = mock.Mock()
        with mock.patch.object(sidecar, "_log_startup_first", startup), mock.patch.object(
            sidecar, "_schedule_media_reconcile"
        ):
            result = sidecar.handle_media_list({})

        self.assertEqual(len(result["items"]), 2)
        # 磁盘缓存首屏只是上次结果，不代表本次真的查到设备媒体。
        startup.assert_not_called()

    def test_live_list_logs_startup_media_with_source(self) -> None:
        items = self._items()
        provider = SimpleNamespace(
            active_device_key=lambda: "android:live",
            media_revision=lambda: None,
            list_media=lambda: items,
        )
        sidecar._PROVIDER = provider
        startup = mock.Mock()
        with mock.patch.object(sidecar, "_log_startup_first", startup):
            result = sidecar.handle_media_list({})

        self.assertEqual(len(result["items"]), 2)
        startup.assert_called_once()
        self.assertEqual(startup.call_args.args[0], "media")
        self.assertIn("source=live", startup.call_args.args[2])

    def test_disk_cache_failure_is_retried_once_per_device(self) -> None:
        class RetryProvider:
            def __init__(self) -> None:
                self.load_calls = 0
                self.fail = True
                self.items = SidecarWpdFallbackTests._items()

            def load_cached_media(self):
                self.load_calls += 1
                if self.fail:
                    self.fail = False
                    raise OSError("磁盘缓存读取失败")
                return self.items

            def active_device_key(self) -> str:
                return "android:retry"

        provider = RetryProvider()
        sidecar._bootstrap_media_cache(provider, "android:retry")
        sidecar._MEDIA_CACHE = None
        sidecar._bootstrap_media_cache(provider, "android:retry")

        self.assertEqual(provider.load_calls, 2)
        self.assertIsNotNone(sidecar._MEDIA_CACHE)
        self.assertIn("android:retry", sidecar._MEDIA_BOOTSTRAP_ATTEMPTED)

        # 达到重试上限后不再反复读盘。
        sidecar._MEDIA_CACHE = None
        sidecar._bootstrap_media_cache(provider, "android:retry")
        self.assertEqual(provider.load_calls, 2)

    def test_disk_read_runs_outside_bootstrap_lock(self) -> None:
        entered = threading.Event()
        release = threading.Event()

        class SlowProvider:
            def load_cached_media(self):
                entered.set()
                release.wait(5.0)
                return []

            def active_device_key(self) -> str:
                return "android:slow"

        class FastProvider:
            def load_cached_media(self):
                return []

            def active_device_key(self) -> str:
                return "android:fast"

        thread = threading.Thread(
            target=sidecar._bootstrap_media_cache,
            args=(SlowProvider(), "android:slow"),
            daemon=True,
        )
        try:
            thread.start()
            self.assertTrue(entered.wait(2.0))
            started = time.monotonic()
            sidecar._bootstrap_media_cache(FastProvider(), "android:fast")
            elapsed = time.monotonic() - started
        finally:
            release.set()
            thread.join(5.0)

        # 读盘在锁外：另一台设备的读盘不必等第一台读完。
        self.assertLess(elapsed, 0.5)

    def test_devices_snapshot_failure_is_logged_and_reraised(self) -> None:
        class BrokenProvider:
            def device_connected(self) -> bool:
                return True

            def active_device_key(self):
                return "wpd:apple"

            def connected_devices(self):
                raise RuntimeError("设备枚举失败 ID=00008120-000A")

        sidecar._PROVIDER = BrokenProvider()
        lines: list[str] = []
        with mock.patch.object(sidecar, "_connection_log", lines.append):
            with self.assertRaises(RuntimeError):
                sidecar.handle_devices_refresh({})

        self.assertEqual(len(lines), 1)
        self.assertIn("devices snapshot failed type=RuntimeError", lines[0])
        self.assertNotIn("00008120", lines[0])

    def test_auto_select_invalidates_media_cache(self) -> None:
        device = SimpleNamespace(
            key="wpd:auto",
            kind="iphone",
            identifier="00008120-000A",
            name="iPhone",
            detail="WPD",
        )

        class AutoProvider:
            def __init__(self) -> None:
                self.active = None

            def active_device_key(self):
                return self.active

            def connected_devices(self):
                return [device]

            def select_device(self, key: str) -> bool:
                self.active = key
                return True

        sidecar._PROVIDER = AutoProvider()
        sidecar._MEDIA_CACHE = {"deviceKey": "wpd:old", "items": []}
        with sidecar._MEDIA_BOOTSTRAP_LOCK:
            sidecar._MEDIA_BOOTSTRAP_ATTEMPTED.add("wpd:old")
        lines: list[str] = []
        with mock.patch.object(sidecar, "_connection_log", lines.append):
            snapshot = sidecar._devices_snapshot()

        self.assertEqual(snapshot["activeKey"], "wpd:auto")
        self.assertIsNone(sidecar._MEDIA_CACHE)
        self.assertNotIn("wpd:old", sidecar._MEDIA_BOOTSTRAP_ATTEMPTED)
        self.assertTrue(any("devices auto-select" in line for line in lines))


class McpPlatformGateTests(unittest.TestCase):
    """MCP 的 iPhone 会话/策略不能只在 macOS 生效（Windows 要进入既有能力校验）。"""

    status = {
        "deviceKind": "iphone",
        "active": True,
        "transport": "h264",
        "sessionId": "session-1",
        "deviceKey": "iphone:1",
        "width": 1170,
        "height": 2532,
    }

    def test_windows_ios_policy_reaches_bridge(self):
        bridge = mock.Mock()
        with (
            mock.patch.object(sidecar.sys, "platform", "win32"),
            mock.patch.object(sidecar, "_ANDROID_MCP", bridge),
            mock.patch.object(
                sidecar, "_validate_control_context", return_value=("iphone:1", "session-1")
            ),
            mock.patch.object(sidecar._MIRROR, "status", return_value={"deviceKind": "iphone"}),
        ):
            result = sidecar.handle_mcp_ios_policy(
                {
                    "allowed": True,
                    "revision": 2,
                    "deviceKey": "iphone:1",
                    "sessionId": "session-1",
                }
            )
        self.assertEqual(result, {"ok": True})
        bridge.set_ios_policy.assert_called_once_with("session-1", "iphone:1", True, 2)

    def test_linux_ios_policy_still_unsupported(self):
        bridge = mock.Mock()
        with (
            mock.patch.object(sidecar.sys, "platform", "linux"),
            mock.patch.object(sidecar, "_ANDROID_MCP", bridge),
            mock.patch.object(
                sidecar, "_validate_control_context", return_value=("iphone:1", "session-1")
            ),
            mock.patch.object(sidecar._MIRROR, "status", return_value={"deviceKind": "iphone"}),
        ):
            result = sidecar.handle_mcp_ios_policy(
                {
                    "allowed": True,
                    "revision": 2,
                    "deviceKey": "iphone:1",
                    "sessionId": "session-1",
                }
            )
        self.assertEqual(result, {"errorCode": "unsupported"})
        bridge.set_ios_policy.assert_not_called()

    def test_windows_mcp_ios_session_reuses_unified_control(self):
        unified = mock.Mock()
        controller = mock.Mock()
        controller.closed = False
        controller.status.return_value = {"ready": True}
        unified.control_channel.return_value = controller
        with (
            mock.patch.object(sidecar.sys, "platform", "win32"),
            mock.patch.object(sidecar._MIRROR, "status", return_value=dict(self.status)),
            mock.patch.object(sidecar, "_MIRROR_CONTROL", None),
            mock.patch.object(sidecar._MIRROR, "ios_coredevice_session", return_value=unified, create=True),
        ):
            session = sidecar._mcp_ios_session("session-1", "iphone:1")
        self.assertIs(session._controller, controller)
        unified.control_channel.assert_called_once_with()

    def test_windows_mcp_ios_session_requires_ready_control(self):
        unified = mock.Mock()
        controller = mock.Mock()
        controller.closed = False
        controller.status.return_value = {"ready": False}
        unified.control_channel.return_value = controller
        with (
            mock.patch.object(sidecar.sys, "platform", "win32"),
            mock.patch.object(sidecar._MIRROR, "status", return_value=dict(self.status)),
            mock.patch.object(sidecar, "_MIRROR_CONTROL", None),
            mock.patch.object(sidecar._MIRROR, "ios_coredevice_session", return_value=unified, create=True),
        ):
            with self.assertRaises(sidecar.AndroidMcpError) as raised:
                sidecar._mcp_ios_session("session-1", "iphone:1")
        self.assertEqual(raised.exception.code, "ios_control_required")

    def test_linux_mcp_ios_session_is_mirror_unavailable(self):
        with (
            mock.patch.object(sidecar.sys, "platform", "linux"),
            mock.patch.object(sidecar._MIRROR, "status", return_value=dict(self.status)),
        ):
            with self.assertRaises(sidecar.AndroidMcpError) as raised:
                sidecar._mcp_ios_session("session-1", "iphone:1")
        self.assertEqual(raised.exception.code, "mirror_unavailable")


if __name__ == "__main__":
    unittest.main()

