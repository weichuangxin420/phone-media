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

    def setUp(self) -> None:
        super().setUp()
        self.saved_provider = sidecar._PROVIDER
        self.saved_items = dict(sidecar._ITEMS)
        self.saved_cache = sidecar._MEDIA_CACHE
        sidecar._MEDIA_CACHE = None
        sidecar._MEDIA_REBUILD_ACTIVE = False
        sidecar._MEDIA_RECONCILE_ACTIVE = False
        sidecar._MEDIA_RECONCILE_FAILED_AT = 0.0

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
        provider.list_delay = 0.1

        started = time.monotonic()
        second = sidecar.handle_media_list({})
        elapsed = time.monotonic() - started

        # 立即返回旧列表，不等待整库扫描。
        self.assertLess(elapsed, 0.1)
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
            self.assertLess(elapsed, 0.1)
            self.assertEqual(provider.probe_calls, probes_before)
            self.assertEqual(polled["items"], first["items"])
        finally:
            provider.scan_release.set()
            rebuild.join(10)
            provider.scan_release = None
        self.assertTrue(self._wait_until(lambda: not sidecar._MEDIA_REBUILD_ACTIVE))

    def test_without_revision_probe_always_refreshes(self) -> None:
        provider = self._provider()
        # 实例属性遮蔽类方法：getattr 得到 None，等价于适配器不提供指纹。
        provider.media_revision = None
        sidecar._PROVIDER = provider
        sidecar.handle_media_list({})
        sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)

    def test_probe_failure_falls_back_to_full_refresh(self) -> None:
        provider = self._provider(raises=True)
        sidecar._PROVIDER = provider
        stderr = StringIO()
        with redirect_stderr(stderr):
            sidecar.handle_media_list({})
            sidecar.handle_media_list({})
        self.assertEqual(provider.list_calls, 2)
        self.assertIsNone(sidecar._MEDIA_CACHE)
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
        with (
            mock.patch.object(sidecar, "_CONTROL_EXECUTOR", control),
            mock.patch.object(sidecar, "_EXECUTOR", media),
            mock.patch.object(sidecar, "_EXECUTORS_SHUTDOWN", False),
        ):
            sidecar._shutdown_executors()
            sidecar._shutdown_executors()
        control.shutdown.assert_called_once_with(wait=False, cancel_futures=True)
        media.shutdown.assert_called_once_with(wait=False, cancel_futures=True)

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


if __name__ == "__main__":
    unittest.main()

