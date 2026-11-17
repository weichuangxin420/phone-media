"""投屏性能日志的纯单元测试：不启动 adb/ffmpeg、不依赖设备。

运行：
    cd desktop && python3 -m unittest discover -s tests
"""
from __future__ import annotations

import os
import queue
import sys
import threading
import time
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import mirror  # noqa: E402
import sidecar  # noqa: E402


def fake_jpeg(width: int, height: int, payload: bytes = b"") -> bytes:
    import struct

    sof = (
        b"\xff\xc0"
        + struct.pack(">H", 17)
        + b"\x08"
        + struct.pack(">HH", height, width)
        + b"\x03\x01\x11\x00\x02\x11\x01\x03\x11\x01"
    )
    return (
        b"\xff\xd8"
        + b"\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        + sof
        + (payload or b"\x00\x00")
        + b"\xff\xd9"
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def make_session(**overrides: object) -> mirror.MirrorSession:
    kwargs: dict[str, object] = {
        "device_key": "android:test",
        "device_kind": "android",
        "device_name": "Test Phone",
        "identifier": "SERIAL-1234",
        "log": lambda _message: None,
    }
    kwargs.update(overrides)
    return mirror.MirrorSession(**kwargs)  # type: ignore[arg-type]


class PercentileTests(unittest.TestCase):
    def test_empty_values_return_zero(self) -> None:
        self.assertEqual(mirror.percentile_nearest_rank([], 0.5), 0.0)

    def test_nearest_rank_uses_round_index(self) -> None:
        values = [float(1 + index) for index in range(10)]
        self.assertEqual(mirror.percentile_nearest_rank(values, 0.5), 5.0)
        self.assertEqual(mirror.percentile_nearest_rank(values, 0.95), 10.0)
        self.assertEqual(mirror.percentile_nearest_rank([7.0], 0.95), 7.0)


class WindowStatsTests(unittest.TestCase):
    def test_flush_formats_counters_maxima_and_percentiles(self) -> None:
        clock = FakeClock()
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=clock)
        stats.count("captured", 3)
        stats.observe("capMs", 8.0)
        stats.observe("capMs", 10.0)
        stats.maximum("queue", 2)
        clock.now = 5.0
        self.assertTrue(
            stats.flush(
                reason="stop",
                derive=lambda counters, elapsed: [
                    ("transport", "mjpeg"),
                    ("srcFps", "%.1f" % (counters.get("captured", 0) / (elapsed / 1000.0))),
                ],
                counter_order=("captured",),
            )
        )
        line = lines[-1]
        self.assertIn("stats seq=1 windowMs=5000 reason=stop", line)
        self.assertIn("transport=mjpeg", line)
        self.assertIn("srcFps=0.6", line)
        self.assertIn("captured=3", line)
        self.assertIn("queueMax=2", line)
        self.assertIn("capMsP50=8.0", line)
        self.assertIn("capMsP95=10.0", line)

    def test_empty_flush_is_silent_and_does_not_increment_seq(self) -> None:
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=FakeClock())
        self.assertFalse(stats.flush(reason="stop"))
        self.assertEqual(lines, [])
        stats.count("sent")
        self.assertTrue(stats.flush(reason="window"))
        self.assertIn("stats seq=1", lines[-1])

    def test_window_reason_is_omitted(self) -> None:
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=FakeClock())
        stats.count("sent")
        stats.flush(reason="window")
        self.assertNotIn("reason=", lines[-1])

    def test_samples_are_bounded_to_300(self) -> None:
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=FakeClock())
        for value in range(1000):
            stats.observe("capMs", float(value))
        stats.flush()
        # 只保留最后 300 个样本（700..999）：P50=850，P95 落在 984。
        self.assertIn("capMsP50=850.0", lines[-1])
        self.assertIn("capMsP95=984.0", lines[-1])

    def test_maybe_flush_waits_for_window(self) -> None:
        clock = FakeClock()
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=clock, window_seconds=5.0)
        stats.count("sent")
        clock.now = 4.999
        self.assertFalse(stats.maybe_flush())
        clock.now = 5.0
        self.assertTrue(stats.maybe_flush())
        self.assertEqual(len(lines), 1)

    def test_derive_failure_does_not_drop_the_window(self) -> None:
        lines: list[str] = []
        stats = mirror.WindowStats(lines.append, clock=FakeClock())
        stats.count("sent")

        def broken(_counters: dict[str, int], _elapsed: float) -> list[tuple[str, object]]:
            raise RuntimeError("derive failed")

        self.assertTrue(stats.flush(derive=broken))
        self.assertIn("sent=1", lines[-1])


class PublishStatsTests(unittest.TestCase):
    def test_publish_counts_and_first_30_frame_details(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        with mock.patch.object(mirror, "debug_logging_enabled", return_value=False):
            for index in range(31):
                session._publish(fake_jpeg(1200, 2670, b"x" * 200 + bytes([index % 256])))
        frame_lines = [line for line in lines if line.startswith("frame ")]
        self.assertEqual(len(frame_lines), 30)
        self.assertIn("frame seq=1 bytes=", frame_lines[0])
        self.assertIn("size=1200x2670", frame_lines[0])
        self.assertIn("publishMs=", frame_lines[0])
        session._stats.flush(
            reason="stop",
            derive=session._stats_fields,
            counter_order=session._STATS_COUNTER_ORDER,
        )
        stats_line = [line for line in lines if line.startswith("stats ")][-1]
        self.assertIn("captured=31", stats_line)
        self.assertIn("encoded=31", stats_line)
        self.assertIn("transport=mjpeg", stats_line)
        self.assertIn("capMsP50=", stats_line)

    def test_rejected_frame_only_counts_captured_and_rejected(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._publish(b"too short")
        session._publish(fake_jpeg(100, 200, b"x" * 200))
        session._stats.flush(
            reason="stop",
            derive=session._stats_fields,
            counter_order=session._STATS_COUNTER_ORDER,
        )
        stats_line = [line for line in lines if line.startswith("stats ")][-1]
        self.assertIn("captured=2", stats_line)
        self.assertIn("rejected=1", stats_line)
        self.assertIn("encoded=1", stats_line)

    def test_debug_env_enables_every_frame_detail(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        with mock.patch.dict(os.environ, {"PHONE_MEDIA_SIDECAR_DEBUG": "1"}):
            for _ in range(31):
                session._publish(fake_jpeg(100, 200, b"x" * 200))
            self.assertTrue(mirror.debug_logging_enabled())
        self.assertEqual(len([line for line in lines if line.startswith("frame ")]), 31)

    def test_stats_fields_shape(self) -> None:
        session = make_session()
        session._width = 1200
        session._height = 2670
        session._clients.add(object())  # type: ignore[arg-type]
        fields = dict(
            session._stats_fields({"sent": 10, "captured": 12, "bytes": 8000}, 1000.0)
        )
        self.assertEqual(fields["transport"], "mjpeg")
        self.assertEqual(fields["size"], "1200x2670")
        self.assertEqual(fields["clients"], 1)
        self.assertEqual(fields["avgFps"], "10.0")
        self.assertEqual(fields["srcFps"], "12.0")
        self.assertEqual(fields["bitrateKbps"], "64")
        self.assertEqual(fields["lastFrameMs"], 0)
        self.assertEqual(fields["stalled"], 0)

    def test_stalled_is_reported_from_last_publish_age(self) -> None:
        session = make_session()
        session._last_publish_at = time.monotonic() - 3.0
        fields = dict(session._stats_fields({}, 1000.0))
        self.assertGreaterEqual(fields["lastFrameMs"], 2000)
        self.assertEqual(fields["stalled"], 1)

    def test_stalled_is_zero_once_stopped(self) -> None:
        session = make_session()
        session._last_publish_at = time.monotonic() - 3.0
        session._stop.set()
        fields = dict(session._stats_fields({}, 1000.0))
        self.assertEqual(fields["stalled"], 0)


class StartStopPhaseTests(unittest.TestCase):
    def test_start_logs_session_phases_and_total_ms(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)

        def fake_server() -> None:
            session._port = 45678

        def fake_launch(_producer: object, _encoder: object) -> None:
            session._publish(fake_jpeg(1200, 2670, b"x" * 200))

        with mock.patch.object(session, "_capture_commands", return_value=(None, None, [])), mock.patch.object(
            session, "_start_http_server", side_effect=fake_server
        ), mock.patch.object(session, "_start_pacer"), mock.patch.object(
            session, "_launch_capture", side_effect=fake_launch
        ), mock.patch.object(mirror, "debug_logging_enabled", return_value=False):
            payload = session.start()
            session.stop()

        session_start = [line for line in lines if line.startswith("session start ")][-1]
        self.assertIn("kind=android", session_start)
        self.assertIn("quality=native", session_start)
        self.assertIn("transport=mjpeg", session_start)
        self.assertIn("targetKbps=", session_start)
        for phase in ("prepare", "bind", "spawn", "firstFrame"):
            self.assertRegex(
                "\n".join(lines), r"phase name=" + phase + r" ms=\d+\.\d"
            )
        started = [line for line in lines if line.startswith("started ")][-1]
        self.assertIn("kind=android", started)
        self.assertIn("quality=native", started)
        self.assertIn("size=1200x2670", started)
        self.assertIn("frames=1", started)
        self.assertRegex(started, r"totalMs=\d+\.\d")
        self.assertNotIn("spawnMs=", started)
        self.assertNotIn("attachMs=", started)
        self.assertEqual(payload["transport"], "mjpeg")
        stopped = [line for line in lines if line.startswith("stopped ")][-1]
        self.assertIn("reason=user frames=1 totalMs=", stopped)
        self.assertRegex(stopped, r"avgFps=\d+\.\d")
        self.assertRegex(stopped, r"avgKbps=\d+")
        self.assertTrue(any(line.startswith("stats ") and "reason=user" in line for line in lines))

    def test_start_failure_logs_phase_class_and_sanitized_message(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        with mock.patch.object(
            session,
            "_capture_commands",
            side_effect=mirror.MirrorError("无法获取设备屏幕尺寸 SERIAL-1234"),
        ):
            with self.assertRaises(mirror.MirrorError):
                session.start()
        self.assertIn(
            "failed phase=prepare class=MirrorError msg=无法获取设备屏幕尺寸 <device>",
            "\n".join(lines),
        )

    def test_stop_without_start_still_reports_zero_total(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._started = True
        session.stop()
        stopped = [line for line in lines if line.startswith("stopped ")][-1]
        self.assertIn("reason=user frames=0 totalMs=0.0", stopped)


class LogSanitizeTests(unittest.TestCase):
    def test_single_line_and_identifier_are_redacted(self) -> None:
        text = mirror.sanitize_log_text(
            "第一行\n第二行 SERIAL-1234", identifiers=("SERIAL-1234",)
        )
        self.assertEqual(text, "第一行 第二行 <device>")

    def test_long_message_is_truncated(self) -> None:
        text = mirror.sanitize_log_text("x" * 500, limit=20)
        self.assertEqual(text, "x" * 20 + "…")

    def test_empty_message_stays_empty(self) -> None:
        self.assertEqual(mirror.sanitize_log_text(""), "")


class RateHelperTests(unittest.TestCase):
    def test_average_rate_handles_zero_elapsed(self) -> None:
        self.assertEqual(mirror.average_rate(10, 1000.0), 10.0)
        self.assertEqual(mirror.average_rate(10, 0.0), 0.0)

    def test_average_kbps_handles_zero_elapsed(self) -> None:
        self.assertEqual(mirror.average_kbps(1000, 1000.0), 8.0)
        self.assertEqual(mirror.average_kbps(1000, 0.0), 0.0)


class StopReasonTests(unittest.TestCase):
    def test_known_reason_is_normalized(self) -> None:
        self.assertEqual(mirror.normalize_stop_reason(" Rotate "), "rotate")

    def test_unknown_reason_falls_back(self) -> None:
        self.assertEqual(mirror.normalize_stop_reason("hack", fallback="user"), "user")
        self.assertEqual(mirror.normalize_stop_reason(""), "user")

    def test_tag_stop_reason_never_raises_on_plain_object(self) -> None:
        class Target:
            pass

        target = Target()
        mirror.tag_stop_reason(target, "device")
        self.assertEqual(getattr(target, "_stop_reason"), "device")

    def test_session_stop_uses_tagged_reason(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._started = True
        mirror.tag_stop_reason(session, "quality-change")
        session.stop()
        stopped = [line for line in lines if line.startswith("stopped ")][-1]
        self.assertIn("reason=quality-change", stopped)

    def test_fail_logs_phase_class_and_sanitized_message(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._started = True
        session._fail("采集失败 SERIAL-1234", phase="stream", error_class="no-output")
        session.stop()
        text = "\n".join(lines)
        self.assertIn("failed phase=stream class=no-output msg=采集失败 <device>", text)
        self.assertIn("reason=error", text)


class ManagerStopReasonTests(unittest.TestCase):
    def test_stop_tags_session_with_requested_reason(self) -> None:
        manager = mirror.MirrorManager(log=lambda _message: None)

        class FakeSession:
            def __init__(self) -> None:
                self.observed = ""
                self.calls = 0

            def stop(self) -> None:
                self.calls += 1
                self.observed = getattr(self, "_stop_reason", "")

        session = FakeSession()
        manager._session = session
        self.assertTrue(manager.stop("quality-change"))
        self.assertEqual(session.calls, 1)
        self.assertEqual(session.observed, "quality-change")

    def test_stop_without_reason_keeps_session_reason(self) -> None:
        manager = mirror.MirrorManager(log=lambda _message: None)

        class FakeSession:
            def stop(self) -> None:
                self.observed = getattr(self, "_stop_reason", "")

        session = FakeSession()
        manager._session = session
        self.assertTrue(manager.stop())
        self.assertEqual(session.observed, "")


class MirrorInputCommandTests(unittest.TestCase):
    def test_command_names_are_low_cardinality_and_never_include_text(self) -> None:
        self.assertEqual(
            sidecar._mirror_input_command({"type": "touch", "action": "down"}),
            "touch.down",
        )
        self.assertEqual(
            sidecar._mirror_input_command({"type": "key", "key": "home"}), "key.home"
        )
        self.assertEqual(
            sidecar._mirror_input_command({"type": "text", "text": "秘密文本"}), "text"
        )
        self.assertEqual(sidecar._mirror_input_command({"type": "scroll"}), "scroll")
        self.assertEqual(sidecar._mirror_input_command(None), "unknown")


class MirrorInputMetricsTests(unittest.TestCase):
    def test_window_line_has_counters_and_percentiles(self) -> None:
        clock = FakeClock()
        lines: list[str] = []
        metrics = sidecar.MirrorInputMetrics(lines.append, clock=clock)
        metrics.record("touch.down", 4.0)
        metrics.record("touch.down", 6.0, ok=False)
        metrics.record_drop()
        clock.now = 5.0
        self.assertTrue(metrics.maybe_flush())
        line = lines[-1]
        self.assertIn("mirror.input stats seq=1 windowMs=5000", line)
        self.assertIn("n=2 ok=1 fail=1 dropped=1", line)
        self.assertIn("p50Ms=4.0", line)
        self.assertIn("p95Ms=6.0", line)
        self.assertIn("maxMs=6.0", line)
        self.assertIn("cmds=touch.down:2", line)

    def test_empty_window_is_silent(self) -> None:
        lines: list[str] = []
        metrics = sidecar.MirrorInputMetrics(lines.append, clock=FakeClock())
        self.assertFalse(metrics.maybe_flush(force=True))
        self.assertEqual(lines, [])

    def test_samples_are_bounded_and_commands_bucket_to_other(self) -> None:
        lines: list[str] = []
        metrics = sidecar.MirrorInputMetrics(lines.append, clock=FakeClock())
        for index in range(1000):
            metrics.record("touch.move", float(index))
        for index in range(20):
            metrics.record("cmd%d" % index, 1.0)
        metrics.maybe_flush(force=True)
        line = lines[-1]
        self.assertIn("n=300", line)
        self.assertIn("other:", line)


class SidecarMirrorHandlerLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        sidecar._MIRROR_SESSION_STARTED_AT = None
        sidecar._MIRROR_STATUS_SLOW_LOGGED_AT = None
        self.lines: list[str] = []
        self.metrics = sidecar.MirrorInputMetrics(self.lines.append)
        self.snapshot = {
            "activeKey": "android:test",
            "devices": [
                {
                    "key": "android:test",
                    "kind": "android",
                    "name": "Test Phone",
                    "identifier": "SERIAL-1234",
                    "detail": "",
                }
            ],
        }

    def test_start_and_stop_log_ms_and_keep_return_shape(self) -> None:
        calls: list[str] = []

        class FakeMirror:
            def start(self, **_kwargs: object) -> dict:
                return {
                    "sessionId": "token",
                    "url": "http://127.0.0.1/stream/token",
                    "deviceKey": "android:test",
                    "deviceKind": "android",
                    "width": 1200,
                    "height": 2670,
                    "fps": 60,
                    "quality": "native",
                    "transport": "mjpeg",
                }

            def stop(self, reason: str = "") -> bool:
                calls.append(reason)
                return True

        result = None
        with mock.patch.object(sidecar, "_MIRROR", FakeMirror()), mock.patch.object(
            sidecar, "_devices_snapshot", return_value=self.snapshot
        ), mock.patch.object(
            sidecar, "_MIRROR_INPUT_METRICS", self.metrics
        ), mock.patch.object(
            sidecar, "_invalidate_mirror_input_queue"
        ), mock.patch.object(
            sidecar, "_close_mirror_control"
        ), mock.patch.object(
            sidecar, "_log", self.lines.append
        ):
            result = sidecar.handle_mirror_start({"deviceKey": "android:test", "quality": "native"})
            stopped = sidecar.handle_mirror_stop({})
        self.assertIsInstance(result, dict)
        self.assertEqual(result["transport"], "mjpeg")
        self.assertEqual(stopped, {"stopped": True})
        self.assertEqual(calls, ["user"])
        text = "\n".join(self.lines)
        self.assertIn("mirror.start attempt kind=android quality=native device=ready", text)
        self.assertRegex(
            text,
            r"mirror\.start done ms=\d+\.\d kind=android quality=native"
            r" transport=mjpeg fps=60 size=1200x2670",
        )
        self.assertRegex(
            text,
            r"mirror\.stop done ms=\d+\.\d totalMs=\d+\.\d stopped=True"
            r" reason=user",
        )

    def test_stop_reason_from_params_is_forwarded(self) -> None:
        calls: list[str] = []

        class FakeMirror:
            def stop(self, reason: str = "") -> bool:
                calls.append(reason)
                return True

        with mock.patch.object(sidecar, "_MIRROR", FakeMirror()), mock.patch.object(
            sidecar, "_MIRROR_INPUT_METRICS", self.metrics
        ), mock.patch.object(
            sidecar, "_invalidate_mirror_input_queue"
        ), mock.patch.object(
            sidecar, "_close_mirror_control"
        ), mock.patch.object(
            sidecar, "_log", self.lines.append
        ):
            sidecar.handle_mirror_stop({"reason": "device"})
        self.assertEqual(calls, ["device"])
        self.assertIn("stopped=True reason=device", self.lines[-1])

    def test_stop_falls_back_for_manager_without_reason(self) -> None:
        class FakeMirror:
            def stop(self) -> bool:
                return False

        with mock.patch.object(sidecar, "_MIRROR", FakeMirror()), mock.patch.object(
            sidecar, "_MIRROR_INPUT_METRICS", self.metrics
        ), mock.patch.object(
            sidecar, "_invalidate_mirror_input_queue"
        ), mock.patch.object(
            sidecar, "_close_mirror_control"
        ), mock.patch.object(
            sidecar, "_log", self.lines.append
        ):
            result = sidecar.handle_mirror_stop({})
        self.assertEqual(result, {"stopped": False})

    def test_failed_start_is_logged(self) -> None:
        class FakeMirror:
            def start(self, **_kwargs: object) -> dict:
                raise RuntimeError("boom")

        with mock.patch.object(sidecar, "_MIRROR", FakeMirror()), mock.patch.object(
            sidecar, "_devices_snapshot", return_value=self.snapshot
        ), mock.patch.object(
            sidecar, "_MIRROR_INPUT_METRICS", self.metrics
        ), mock.patch.object(
            sidecar, "_invalidate_mirror_input_queue"
        ), mock.patch.object(
            sidecar, "_close_mirror_control"
        ), mock.patch.object(
            sidecar, "_log", self.lines.append
        ):
            with self.assertRaises(RuntimeError):
                sidecar.handle_mirror_start({"deviceKey": "android:test", "quality": "native"})
        text = "\n".join(self.lines)
        self.assertIn("mirror.start attempt kind=android quality=native device=ready", text)
        self.assertRegex(
            text,
            r"mirror\.start failed ms=\d+\.\d kind=android quality=native"
            r" class=RuntimeError",
        )


class SidecarStartAttemptStateTests(unittest.TestCase):
    """attempt 日志只用固定词表说明设备状态，不写设备 ID/名称。"""

    def setUp(self) -> None:
        self.lines: list[str] = []
        self.snapshot = {
            "activeKey": "android:test",
            "devices": [
                {
                    "key": "android:test",
                    "kind": "android",
                    "name": "Test Phone",
                    "identifier": "SERIAL-1234",
                    "detail": "",
                }
            ],
        }

    def _start(self, params: dict, snapshot: dict | None = None) -> str:
        snapshot = snapshot if snapshot is not None else self.snapshot
        with mock.patch.object(
            sidecar, "_devices_snapshot", return_value=snapshot
        ), mock.patch.object(
            sidecar, "_invalidate_mirror_input_queue"
        ), mock.patch.object(
            sidecar, "_close_mirror_control"
        ), mock.patch.object(
            sidecar, "_log", self.lines.append
        ):
            with self.assertRaises(RuntimeError):
                sidecar.handle_mirror_start(params)
        return "\n".join(self.lines)

    def test_invalid_device_key(self) -> None:
        self.assertIn("device=invalid", self._start({"deviceKey": ""}))

    def test_stale_active_key(self) -> None:
        snapshot = {"activeKey": "android:other", "devices": self.snapshot["devices"]}
        self.assertIn("device=stale", self._start({"deviceKey": "android:test"}, snapshot))

    def test_missing_device(self) -> None:
        snapshot = {"activeKey": "android:test", "devices": []}
        self.assertIn("device=missing", self._start({"deviceKey": "android:test"}, snapshot))

    def test_unsupported_kind_is_low_cardinality(self) -> None:
        snapshot = {
            "activeKey": "android:test",
            "devices": [
                {
                    "key": "android:test",
                    "kind": "harmonyos",
                    "name": "Test Phone",
                    "identifier": "SERIAL-1234",
                    "detail": "",
                }
            ],
        }
        text = self._start({"deviceKey": "android:test"}, snapshot)
        self.assertIn("mirror.start attempt kind=other", text)
        self.assertIn("device=unsupported", text)

    def test_blocked_android_device(self) -> None:
        snapshot = {
            "activeKey": "android:test",
            "devices": [
                {
                    "key": "android:test",
                    "kind": "android",
                    "name": "Test Phone",
                    "identifier": "SERIAL-1234",
                    "detail": "未授权",
                }
            ],
        }
        self.assertIn("device=blocked", self._start({"deviceKey": "android:test"}, snapshot))

    def test_invalid_quality(self) -> None:
        text = self._start({"deviceKey": "android:test", "quality": "8k"})
        self.assertIn("quality=invalid", text)
        self.assertIn("device=invalid", text)


class SidecarStatusTimingTests(unittest.TestCase):
    def setUp(self) -> None:
        sidecar._MIRROR_STATUS_SLOW_LOGGED_AT = None

    def test_slow_status_is_logged_with_ms(self) -> None:
        class FakeMirror:
            def status(self) -> dict:
                return {"active": False}

        lines: list[str] = []
        with mock.patch.object(sidecar, "_MIRROR", FakeMirror()), mock.patch.object(
            sidecar, "_mirror_control_state", return_value={}
        ), mock.patch.object(
            sidecar.time, "perf_counter", side_effect=[0.0, 0.3]
        ), mock.patch.object(
            sidecar, "_log", lines.append
        ):
            result = sidecar.handle_mirror_status({})
        self.assertFalse(result["active"])
        self.assertEqual(lines, ["mirror.status slow ms=300.0 limitMs=200"])

    def test_warning_is_rate_limited_to_one_per_minute(self) -> None:
        lines: list[str] = []
        with mock.patch.object(sidecar, "_log", lines.append):
            self.assertTrue(sidecar._maybe_warn_slow_mirror_status(250.0, now=1000.0))
            self.assertFalse(sidecar._maybe_warn_slow_mirror_status(250.0, now=1030.0))
            self.assertTrue(sidecar._maybe_warn_slow_mirror_status(210.0, now=1061.0))
        self.assertEqual(len(lines), 2)

    def test_fast_status_is_silent(self) -> None:
        lines: list[str] = []
        with mock.patch.object(sidecar, "_log", lines.append):
            self.assertFalse(sidecar._maybe_warn_slow_mirror_status(199.9, now=1000.0))
        self.assertEqual(lines, [])


class _FakeWFile:
    """最小 wfile：写满 fail_after 次后抛 BrokenPipe，模拟客户端断流。"""

    def __init__(self, fail_after: int = 10_000) -> None:
        self.writes = 0
        self.fail_after = fail_after

    def write(self, data: bytes) -> int:
        self.writes += 1
        if self.writes > self.fail_after:
            raise BrokenPipeError()
        return len(data)

    def flush(self) -> None:
        return None


class _FakeHandler:
    def __init__(self, fail_after: int = 10_000) -> None:
        self.wfile = _FakeWFile(fail_after)
        self.status: int | None = None
        self.errors: list[tuple[int, str]] = []

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, _name: str, _value: str) -> None:
        return None

    def end_headers(self) -> None:
        return None

    def send_error(self, code: int, message: str | None = None) -> None:
        self.errors.append((code, message or ""))


class _NoFirstFrame:
    def wait(self, _timeout: float) -> bool:
        return False


class MirrorClientLoggingTests(unittest.TestCase):
    """serve_client 的客户端进出日志：只记数量、帧数与耗时，不含地址或设备信息。"""

    def test_join_and_leave_are_logged_with_frame_count(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._first_frame.set()
        session._latest = fake_jpeg(2, 2)
        handler = _FakeHandler(fail_after=1)
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.status, 200)
        self.assertIn("client joined clients=1", lines)
        self.assertTrue(
            any(
                line.startswith("client left clients=0 frames=0 totalMs=")
                for line in lines
            ),
            lines,
        )
        self.assertEqual(session._clients, set())

    def test_client_is_removed_even_when_writes_fail_late(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._first_frame.set()
        session._latest = fake_jpeg(2, 2)
        session._stop.set()
        handler = _FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.status, 200)
        self.assertTrue(any(line.startswith("client left clients=0") for line in lines))
        self.assertEqual(session._clients, set())

    def test_busy_server_rejects_fifth_client(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._first_frame.set()
        session._latest = fake_jpeg(2, 2)
        for _ in range(4):
            session._clients.add(queue.Queue(maxsize=1))
        handler = _FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.errors, [(503, "too many mirror clients")])
        self.assertIn("client rejected reason=busy clients=4", lines)

    def test_not_ready_and_unavailable_are_logged(self) -> None:
        lines: list[str] = []
        session = make_session(log=lines.append)
        session._first_frame = _NoFirstFrame()  # type: ignore[assignment]
        handler = _FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.errors, [(503, "mirror is not ready")])
        self.assertEqual(lines, ["client rejected reason=not-ready"])

        lines.clear()
        second = make_session(log=lines.append)
        second._first_frame.set()
        second._latest = None
        handler = _FakeHandler()
        second.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.errors, [(503, "mirror is not available")])
        self.assertEqual(lines, ["client rejected reason=unavailable"])


if __name__ == "__main__":
    unittest.main()

class _FakeConnection:
    """只承接 serve_client 用到的两个 socket 设置调用。"""

    def setsockopt(self, *_args: object) -> None:
        return None

    def settimeout(self, *_args: object) -> None:
        return None


class _H264FakeHandler(_FakeHandler):
    def __init__(self, fail_after: int = 10_000) -> None:
        super().__init__(fail_after)
        self.connection = _FakeConnection()


def _h264_session(log: list[str]) -> object:
    """跳过真实采集/子进程，只装配 serve_client 需要的字段。"""
    from h264_transport import H264StreamSession

    session = H264StreamSession.__new__(H264StreamSession)
    session._lock = threading.RLock()
    session._video_clients = set()
    session._error = None
    session._stop = threading.Event()
    session._gop = deque()
    session._width = 1200
    session._height = 2664
    session._log = log.append
    session._sent_frames = 0
    return session


class H264ClientLoggingTests(unittest.TestCase):
    """H.264 通道的客户端进出日志同样只记数量、帧数与耗时。"""

    def test_client_join_and_leave_are_logged(self) -> None:
        lines: list[str] = []
        session = _h264_session(lines)
        # serve_client 会一直推流到 stop；用定时器在写完后结束循环。
        threading.Timer(0.2, session._stop.set).start()
        handler = _H264FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.status, 200)
        self.assertIn("client joined clients=1 transport=h264", lines)
        self.assertTrue(
            any(
                line.startswith("client left clients=0 frames=0 totalMs=")
                and line.endswith(" transport=h264")
                for line in lines
            ),
            lines,
        )
        self.assertEqual(session._video_clients, set())

    def test_packets_sent_before_disconnect_are_counted(self) -> None:
        lines: list[str] = []
        session = _h264_session(lines)
        session._gop.append(b"packet-1")
        session._gop.append(b"packet-2")
        threading.Timer(0.2, session._stop.set).start()
        # 响应头与首个 GOP 包写入成功、第二个包失败：frames 应为 1。
        handler = _H264FakeHandler(fail_after=2)
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertTrue(
            any(line.startswith("client left clients=0 frames=1 totalMs=") for line in lines),
            lines,
        )

    def test_busy_server_is_logged_as_reason_busy(self) -> None:
        lines: list[str] = []
        session = _h264_session(lines)
        for _ in range(4):
            session._video_clients.add(object())
        handler = _H264FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.errors, [(503, "video unavailable")])
        self.assertIn("client rejected reason=busy clients=4 transport=h264", lines)
        self.assertEqual(len(session._video_clients), 4)

    def test_stopped_session_is_logged_as_reason_unavailable(self) -> None:
        lines: list[str] = []
        session = _h264_session(lines)
        session._error = mirror.MirrorError("boom")
        handler = _H264FakeHandler()
        session.serve_client(handler)  # type: ignore[arg-type]
        self.assertEqual(handler.errors, [(503, "video unavailable")])
        self.assertIn("client rejected reason=unavailable clients=0 transport=h264", lines)
