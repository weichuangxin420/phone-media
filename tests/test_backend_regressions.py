"""Python 后端诊断与耗时指标的回归测试（P3-12 / P3-13）。

这些用例不创建 Tk 窗口、不访问真实设备：_finish_refresh 用最小假 self 调用，
load_cached_media 用假 Provider 注入读盘失败。
"""
from __future__ import annotations

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import app


def _item(index: int = 0) -> app.MediaItem:
    return app.MediaItem(
        id="wpd:test:%d" % index,
        filename="a%d.jpg" % index,
        kind="image",
        created_at=datetime.now(),
        size=10 + index,
        modified_at=0.0,
    )


class _FakeApp:
    """只提供 _finish_refresh 走到的最小窗口状态，其余 UI 依赖用 Mock。"""

    def __init__(self) -> None:
        self.device_generation = 7
        self.loading = True
        self.closed = False
        self.last_media_refresh_started_at = None
        self.last_media_refresh_finished_at = 0.0
        self.first_media_logged = False
        self.items = [_item()]
        self.provider = SimpleNamespace(name="iPhone", detail="WPD")
        self.selected_id = None
        self.force_progressive_refresh = False
        self.metrics: list[tuple[float, bool]] = []
        self.events: list[tuple[str, dict]] = []

    def _record_media_refresh_metrics(self, elapsed_ms, success) -> None:
        self.metrics.append((elapsed_ms, success))

    def _log_memory_event(self, name, **kwargs) -> None:
        self.events.append((name, kwargs))

    def __getattr__(self, name):
        value = mock.Mock()
        setattr(self, name, value)
        return value


class MediaRefreshMetricsTests(unittest.TestCase):
    """没有开始时间时不能把一次刷新记成 0 ms 或启动首屏（P3-12）。"""

    def test_missing_started_at_skips_metrics_and_startup_event(self) -> None:
        fake = _FakeApp()
        with mock.patch.object(app.time, "monotonic", return_value=100.0):
            app.IPhoneMediaApp._finish_refresh(fake, 7, [_item(1)], None)

        self.assertEqual(fake.metrics, [])
        names = [name for name, _kwargs in fake.events]
        self.assertNotIn("startup_first_media", names)
        self.assertIn("media_updated", names)

    def test_started_at_records_metrics_and_startup_event(self) -> None:
        fake = _FakeApp()
        fake.last_media_refresh_started_at = 10.0
        with mock.patch.object(app.time, "monotonic", return_value=11.5):
            app.IPhoneMediaApp._finish_refresh(fake, 7, [_item(1)], None)

        self.assertEqual(fake.metrics, [(1500.0, True)])
        self.assertTrue(fake.first_media_logged)
        self.assertIn(
            ("startup_first_media", {"elapsed_ms": 1500, "item_count": 1}),
            fake.events,
        )


class WpdListingCacheDiagnosticTests(unittest.TestCase):
    """WPD 磁盘列表缓存读失败要留一行脱敏诊断（P3-13）。"""

    def tearDown(self) -> None:
        app.set_diagnostic_logger(None)

    def test_cache_failure_reports_type_without_path(self) -> None:
        lines: list[str] = []
        app.set_diagnostic_logger(lines.append)
        provider = app.AutoMediaProvider()
        self.addCleanup(provider.close)

        def boom():
            raise OSError("拒绝访问，路径包含设备 ID 00008120-000A")

        provider.active = SimpleNamespace(load_cached_media=boom)
        self.assertEqual(provider.load_cached_media(), [])

        self.assertEqual(lines, ["wpd listing cache read failed type=OSError"])
        self.assertNotIn("00008120", lines[0])

    def test_broken_logger_does_not_break_fallback(self) -> None:
        def broken(_message: str) -> None:
            raise RuntimeError("日志后端不可用")

        app.set_diagnostic_logger(broken)
        provider = app.AutoMediaProvider()
        self.addCleanup(provider.close)

        def boom():
            raise OSError("读取失败")

        provider.active = SimpleNamespace(load_cached_media=boom)
        # 诊断日志自身失败不能影响首屏回退。
        self.assertEqual(provider.load_cached_media(), [])


if __name__ == "__main__":
    unittest.main()
