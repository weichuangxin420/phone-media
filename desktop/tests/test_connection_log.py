"""连接诊断日志的纯函数与接线回归测试。

运行：
    python3 -m unittest discover -s desktop/tests

只测纯函数、路径解析与脱敏；不启动 sidecar 子进程、不访问真实设备。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "desktop" / "python"))

import afc_backend  # noqa: E402
import sidecar  # noqa: E402


class SidecarStateMixin:
    """保存/恢复 sidecar 的模块级连接日志状态，避免用例互相污染。"""

    _STATE_NAMES = (
        "_CONNECTION_LOG_PATH",
        "_CONNECTION_LOG_READY",
        "_LAST_DEVICES_SIGNATURE",
        "_LAST_DEVICES_LOG_AT",
        "_LAST_DEVICES_STATES",
        "_LAST_ACTIVE_TAG",
        "_LAST_MEDIA_ITEMS",
        "_KNOWN_DEVICE_IDS",
        "_DEVICES_REFRESH_METRICS",
        "_MEDIA_REFRESH_METRICS",
        "_FIRST_DEVICES_LOGGED",
        "_FIRST_MEDIA_LOGGED",
    )

    def setUp(self) -> None:
        self._saved_state = {name: getattr(sidecar, name) for name in self._STATE_NAMES}
        sidecar._CONNECTION_LOG_PATH = None
        sidecar._CONNECTION_LOG_READY = False
        sidecar._LAST_DEVICES_SIGNATURE = None
        sidecar._LAST_DEVICES_LOG_AT = 0.0
        sidecar._LAST_DEVICES_STATES = None
        sidecar._LAST_ACTIVE_TAG = None
        sidecar._LAST_MEDIA_ITEMS = None
        sidecar._KNOWN_DEVICE_IDS = []
        sidecar._DEVICES_REFRESH_METRICS = sidecar._RefreshMetrics(
            "devices.refresh", sidecar.CONNECTION_LOG_SLOW_MS
        )
        sidecar._MEDIA_REFRESH_METRICS = sidecar._RefreshMetrics(
            "media.refresh", 2000.0
        )
        sidecar._FIRST_DEVICES_LOGGED = False
        sidecar._FIRST_MEDIA_LOGGED = False

    def tearDown(self) -> None:
        for name, value in self._saved_state.items():
            setattr(sidecar, name, value)


class ConnectionLogPathTests(SidecarStateMixin, unittest.TestCase):
    def test_explicit_env_wins(self) -> None:
        env = {
            "PMD_CONNECTION_LOG": "~/tmp/pmd-connection.log",
            "PMD_ARTIFACTS_DIR": "/tmp/pmd-artifacts",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(
                sidecar._connection_log_target(),
                Path("~/tmp/pmd-connection.log").expanduser(),
            )

    def test_artifacts_dir_used_when_no_override(self) -> None:
        env = {"PMD_ARTIFACTS_DIR": "/tmp/pmd-artifacts"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("PMD_CONNECTION_LOG", None)
            self.assertEqual(
                sidecar._connection_log_target(),
                Path("/tmp/pmd-artifacts/logs/connection.log"),
            )

    def test_platform_default_path(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("PMD_CONNECTION_LOG", None)
            os.environ.pop("PMD_ARTIFACTS_DIR", None)
            target = sidecar._connection_log_target()
        self.assertEqual(target.name, "connection.log")
        text = str(target)
        self.assertTrue("Phone Media" in text or "phone-media" in text, text)


class DeviceTagTests(unittest.TestCase):
    def test_iphone_tag_hides_udid_and_is_stable(self) -> None:
        udid = "00008150-0000000000000000"
        tag = sidecar._device_tag("iphone:" + udid)
        self.assertRegex(tag, r"^iphone#[0-9a-f]{8}$")
        self.assertNotIn(udid, tag)
        self.assertEqual(tag, sidecar._device_tag("iphone:" + udid))

    def test_android_serial_not_leaked(self) -> None:
        tag = sidecar._device_tag("android:a1b2c3d4")
        self.assertNotIn("a1b2c3d4", tag)
        self.assertRegex(tag, r"^android#[0-9a-f]{8}$")

    def test_missing_or_kind_only(self) -> None:
        self.assertEqual(sidecar._device_tag(None), "none")
        self.assertEqual(sidecar._device_tag(""), "none")
        self.assertEqual(sidecar._device_tag("harmony"), "harmony")


class SanitizeConnectionTextTests(SidecarStateMixin, unittest.TestCase):
    def test_removes_udid_media_name_and_newlines(self) -> None:
        text = "AfcError: IMG_1234.HEIC 读取失败 00008150-0000000000000000\n第二行"
        cleaned = sidecar._sanitize_connection_text(text)
        self.assertNotIn("00008150", cleaned)
        self.assertNotIn("IMG_1234.HEIC", cleaned)
        self.assertIn("<device>", cleaned)
        self.assertIn("<media>", cleaned)
        self.assertNotIn("\n", cleaned)

    def test_truncates_long_text(self) -> None:
        self.assertEqual(len(sidecar._sanitize_connection_text("x" * 500)), 220)

    def test_redacts_android_serial_after_device_keyword(self) -> None:
        cleaned = sidecar._sanitize_connection_text(
            "media.list failed error=adb: device 'a1b2c3d4' not found"
        )
        self.assertNotIn("a1b2c3d4", cleaned)
        self.assertIn("<device>", cleaned)
        self.assertIn("not found", cleaned)

    def test_redacts_harmony_serial_after_device_keyword(self) -> None:
        cleaned = sidecar._sanitize_connection_text(
            "hdc: device 68Q0000000000000 USB Offline"
        )
        self.assertNotIn("68Q0000000000000", cleaned)
        self.assertIn("<device>", cleaned)
        self.assertIn("USB Offline", cleaned)

    def test_keeps_plain_status_words_after_device_keyword(self) -> None:
        cleaned = sidecar._sanitize_connection_text("adb: device offline")
        self.assertEqual(cleaned, "adb: device offline")

    def test_redacts_registered_identifier_without_device_keyword(self) -> None:
        sidecar._register_device_identifiers(
            [
                {"key": "android:a1b2c3d4", "identifier": "a1b2c3d4"},
                {"key": "harmony:68Q0000000000000", "identifier": "68Q0000000000000"},
            ]
        )
        cleaned = sidecar._sanitize_connection_text(
            "probe a1b2c3d4 -> 68Q0000000000000 failed"
        )
        self.assertNotIn("a1b2c3d4", cleaned)
        self.assertNotIn("68Q0000000000000", cleaned)
        self.assertIn("<device>", cleaned)


class MediaListFailureLogTests(SidecarStateMixin, unittest.TestCase):
    def test_failure_error_is_redacted(self) -> None:
        lines: list[str] = []
        provider = mock.Mock()
        provider.active_device_key.return_value = "android:a1b2c3d4"
        provider.fallback_from_wpd_access_denied.return_value = False
        error = RuntimeError("adb: device 'a1b2c3d4' not found")
        with mock.patch.object(sidecar, "_provider", lambda: provider), mock.patch.object(
            sidecar, "_media_list_impl", side_effect=error
        ), mock.patch.object(
            sidecar, "_connection_log", lambda message: lines.append(message)
        ):
            with self.assertRaises(RuntimeError):
                sidecar.handle_media_list({})
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("media.list failed", lines[0])
        self.assertNotIn("a1b2c3d4", lines[0])
        self.assertIn("<device>", lines[0])


class DescribeDevicesTests(unittest.TestCase):
    def test_counts_kinds_and_active_tag(self) -> None:
        snapshot = {
            "devices": [{"kind": "iphone"}, {"kind": "android"}, {"kind": "iphone"}],
            "activeKey": "iphone:00008150-0000000000000000",
        }
        text = sidecar._describe_devices(snapshot)
        self.assertIn("total=3", text)
        self.assertIn("iphone=2", text)
        self.assertIn("android=1", text)
        self.assertIn("active=iphone#", text)
        self.assertNotIn("00008150", text)

    def test_empty_snapshot(self) -> None:
        text = sidecar._describe_devices({"devices": [], "activeKey": None})
        self.assertIn("total=0", text)
        self.assertIn("active=none", text)


class DevicesSnapshotLogTests(SidecarStateMixin, unittest.TestCase):
    def test_logs_on_change_heartbeat_error_and_transitions(self) -> None:
        lines: list[str] = []
        snapshot = {"devices": [{"kind": "iphone"}], "activeKey": "iphone:UDID"}
        with mock.patch.object(sidecar, "_connection_log", lambda message: lines.append(message)):
            sidecar._log_devices_snapshot(snapshot, 12.0, now=100.0)
            self.assertEqual(len(lines), 1)
            self.assertIn("devices changed", lines[0])
            self.assertIn("total=1", lines[0])
            self.assertIn("states=iphone:present", lines[0])
            self.assertIn("ms=12", lines[0])
            sidecar._log_devices_snapshot(snapshot, 13.0, now=101.0)
            self.assertEqual(len(lines), 1, "未到心跳周期且状态未变时不应写日志")
            sidecar._log_devices_snapshot(snapshot, 14.0, now=160.0)
            self.assertEqual(len(lines), 2)
            self.assertIn("devices steady", lines[1])
            sidecar._log_devices_snapshot(
                {"devices": [], "activeKey": None},
                900.0,
                error="RuntimeError: boom 00008150-0000000000000000",
                now=161.0,
            )
            self.assertEqual(len(lines), 5)
            self.assertIn("devices changed", lines[2])
            self.assertIn("error=", lines[2])
            self.assertNotIn("00008150", lines[2])
            self.assertIn("device offline kind=iphone", lines[3])
            self.assertIn("devices active from=iphone#", lines[4])

    def test_slow_poll_is_logged_even_when_unchanged(self) -> None:
        lines: list[str] = []
        snapshot = {"devices": [{"kind": "android", "detail": "Android · USB 调试已连接"}],
                    "activeKey": "android:ABC123"}
        with mock.patch.object(sidecar, "_connection_log", lambda message: lines.append(message)):
            sidecar._log_devices_snapshot(snapshot, 20.0, now=200.0)
            sidecar._log_devices_snapshot(snapshot, 1500.0, now=201.0)
        self.assertEqual(len(lines), 2)
        self.assertIn("devices slow", lines[1])
        self.assertIn("ms=1500", lines[1])

    def test_active_transition_is_logged_once(self) -> None:
        lines: list[str] = []
        with mock.patch.object(sidecar, "_connection_log", lambda message: lines.append(message)):
            sidecar._log_active_transition("iphone:UDID")
            sidecar._log_active_transition("iphone:UDID")
            sidecar._log_active_transition("android:ABC123")
            sidecar._log_active_transition("android:ABC123")
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("devices active from=iphone#", lines[0])
        self.assertIn("to=android#", lines[0])

    def test_state_change_is_logged(self) -> None:
        lines: list[str] = []
        healthy = {
            "devices": [{"kind": "iphone", "key": "iphone:UDID",
                         "detail": "iPhone · USB 已信任"}],
            "activeKey": "iphone:UDID",
        }
        detached = {
            "devices": [{"kind": "iphone", "key": "iphone:UDID",
                         "detail": "iPhone · USB Offline"}],
            "activeKey": "iphone:UDID",
        }
        with mock.patch.object(sidecar, "_connection_log", lambda message: lines.append(message)):
            sidecar._log_devices_snapshot(healthy, 20.0, now=300.0)
            sidecar._log_devices_snapshot(detached, 21.0, now=301.0)
        self.assertEqual(len(lines), 3)
        self.assertIn("devices changed", lines[1])
        self.assertIn("states=iphone:offline", lines[1])
        self.assertIn("device state kind=iphone tag=iphone#", lines[2])


class ConnectionLogWriteTests(SidecarStateMixin, unittest.TestCase):
    def test_appends_timestamped_line_and_mirrors_to_stderr(self) -> None:
        mirrored: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "connection.log"
            sidecar._CONNECTION_LOG_PATH = path
            sidecar._CONNECTION_LOG_READY = True
            with mock.patch.object(sidecar, "_log", lambda message: mirrored.append(message)):
                sidecar._connection_log("devices changed total=1\niphone=1")
            content = path.read_text(encoding="utf-8")
        self.assertRegex(
            content,
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} devices changed total=1 iphone=1\n$",
        )
        self.assertEqual(len(mirrored), 1)

    def test_rotates_when_max_bytes_reached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "connection.log"
            sidecar._CONNECTION_LOG_PATH = path
            sidecar._CONNECTION_LOG_READY = True
            with mock.patch.object(sidecar, "_log", lambda message: None), mock.patch.object(
                sidecar, "CONNECTION_LOG_MAX_BYTES", 60
            ):
                for index in range(3):
                    sidecar._connection_log("line-" * 3 + str(index))
            rotated = Path(tmp) / "connection.log.1"
            self.assertTrue(rotated.exists())
            self.assertIn("2", path.read_text(encoding="utf-8"))

    def test_unwritable_directory_degrades_silently(self) -> None:
        sidecar._CONNECTION_LOG_READY = False
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "not-a-dir"
            blocker.write_text("file", encoding="utf-8")
            bad_target = blocker / "connection.log"
            with mock.patch.object(sidecar, "_connection_log_target", return_value=bad_target), mock.patch.object(
                sidecar, "_log", lambda message: None
            ):
                sidecar._connection_log("should not raise")
            self.assertIsNone(sidecar._CONNECTION_LOG_PATH)


class InstallDiagnosticsTests(unittest.TestCase):
    def tearDown(self) -> None:
        afc_backend.set_diagnostic_logger(None)

    def test_routes_afc_messages_into_connection_log(self) -> None:
        captured: dict[str, object] = {}
        lines: list[str] = []
        with mock.patch.object(
            afc_backend, "set_diagnostic_logger", lambda logger: captured.setdefault("logger", logger)
        ), mock.patch.object(sidecar, "_connection_log", lambda message: lines.append(message)):
            sidecar._install_connection_diagnostics()
            logger = captured.get("logger")
            self.assertTrue(callable(logger))
            logger("idevice_id rc=1 count=0 ms=0 ")  # type: ignore[operator]
        self.assertEqual(lines, ["afc idevice_id rc=1 count=0 ms=0 "])


class AfcDiagnosticHookTests(unittest.TestCase):
    def setUp(self) -> None:
        afc_backend._IDEVICE_EMPTY = False
        afc_backend._IDEVICE_EMPTY_REPEATS = 0
        afc_backend._IDEVICE_EMPTY_LOG_AT = 0.0
        # 既有子进程测试默认屏蔽 Windows 宿主相关的 usbmux 端口预检和 sc.exe 查询，
        # 避免在未装 Apple 服务的 Windows 主机上运行单测时跳过或额外消费 subprocess.run mock。
        self._usbmux_patch = mock.patch.object(
            afc_backend, "_windows_usbmux_port_listening", return_value=None
        )
        self._apple_service_patch = mock.patch.object(
            afc_backend, "_apple_mobile_device_service_status", return_value=""
        )
        self._usbmux_patch.start()
        self._apple_service_patch.start()
        self.addCleanup(self._usbmux_patch.stop)
        self.addCleanup(self._apple_service_patch.stop)

    def tearDown(self) -> None:
        afc_backend.set_diagnostic_logger(None)
        afc_backend._IDEVICE_EMPTY = False
        afc_backend._IDEVICE_EMPTY_REPEATS = 0
        afc_backend._IDEVICE_EMPTY_LOG_AT = 0.0

    def test_diagnose_silent_without_logger(self) -> None:
        afc_backend.set_diagnostic_logger(None)
        afc_backend._diagnose("silent")  # 不抛异常即通过

    def test_logger_errors_do_not_break_diagnostics(self) -> None:
        def broken(message: str) -> None:
            raise RuntimeError("logger boom")

        afc_backend.set_diagnostic_logger(broken)
        afc_backend._diagnose("still safe")  # 回调异常必须被吞掉

    def test_connected_device_ids_reports_missing_tool(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value=None):
            self.assertEqual(afc_backend.connected_device_ids(), [])
        self.assertEqual(lines, ["idevice_id missing"])

    def test_connected_device_ids_reports_empty_result_with_sanitized_stderr(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        fake = mock.Mock(returncode=1, stdout="", stderr="boom 00008150-0000000000000000")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", return_value=fake
        ), mock.patch.object(afc_backend.time, "monotonic", side_effect=[10.0, 10.2]):
            self.assertEqual(afc_backend.connected_device_ids(), [])
        self.assertEqual(len(lines), 1)
        self.assertIn("idevice_id rc=1 count=0", lines[0])
        self.assertNotIn("00008150", lines[0])

    def test_connected_device_ids_fast_success_is_silent(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        fake = mock.Mock(returncode=0, stdout="00008150-0000000000000000\n", stderr="")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", return_value=fake
        ), mock.patch.object(afc_backend.time, "monotonic", side_effect=[20.0, 20.1]):
            self.assertEqual(
                afc_backend.connected_device_ids(),
                ["00008150-0000000000000000"],
            )
        self.assertEqual(lines, [], "正常快速成功不应写日志")

    def test_connected_device_ids_empty_success_is_rate_limited(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        fake = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", return_value=fake
        ), mock.patch.object(
            afc_backend.time,
            "monotonic",
            side_effect=[30.0, 30.05, 30.1, 31.0, 31.05, 31.1],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(afc_backend.connected_device_ids(), [])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("idevice_id empty rc=0 count=0 repeats=1", lines[0])

    def test_connected_device_ids_logs_recovery_after_empty(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        empty = mock.Mock(returncode=0, stdout="", stderr="")
        present = mock.Mock(returncode=0, stdout="00008150-0000000000000000\n", stderr="")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", side_effect=[empty, present]
        ), mock.patch.object(
            afc_backend.time,
            # 每次探测只取两次时钟：开始时刻 + 结束时刻（节流用的 now 由两者推出）。
            "monotonic",
            side_effect=[40.0, 40.05, 40.1, 40.15],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(
                afc_backend.connected_device_ids(),
                ["00008150-0000000000000000"],
            )
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("idevice_id empty", lines[0])
        self.assertIn("idevice_id recovered count=1 ms=50", lines[1])

    def test_connected_device_ids_failure_is_rate_limited(self) -> None:
        """rc!=0 与 rc=0 空结果共用同一个 60 秒窗口，不能每 2 秒刷一行。"""
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        fake = mock.Mock(returncode=1, stdout="", stderr="boom")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", return_value=fake
        ), mock.patch.object(
            afc_backend.time,
            "monotonic",
            side_effect=[50.0, 50.05, 50.1, 50.2],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(afc_backend.connected_device_ids(), [])
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("idevice_id rc=1 count=0 repeats=1", lines[0])

    def test_connected_device_ids_failure_logs_again_after_interval(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        fake = mock.Mock(returncode=1, stdout="", stderr="boom")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", return_value=fake
        ), mock.patch.object(
            afc_backend.time,
            # 第二轮距第一轮的记录时刻已超过 60 秒，允许再写一行。
            "monotonic",
            side_effect=[60.0, 60.05, 125.0, 125.05],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(afc_backend.connected_device_ids(), [])
        self.assertEqual(len(lines), 2, lines)
        # repeats 是「本个日志窗口内累计次数」，写出一行后归零；第二行是新窗口。
        self.assertIn("idevice_id rc=1 count=0 repeats=1", lines[0])
        self.assertIn("idevice_id rc=1 count=0 repeats=1 ms=50", lines[1])

    def test_connected_device_ids_failure_then_recovery(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        failed = mock.Mock(returncode=1, stdout="", stderr="boom")
        present = mock.Mock(returncode=0, stdout="00008150-0000000000000000\n", stderr="")
        with mock.patch.object(afc_backend, "_find_idevice_tool", return_value="/bin/idevice_id"), mock.patch.object(
            afc_backend.subprocess, "run", side_effect=[failed, present]
        ), mock.patch.object(
            afc_backend.time,
            "monotonic",
            side_effect=[70.0, 70.05, 71.0, 71.05],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(
                afc_backend.connected_device_ids(),
                ["00008150-0000000000000000"],
            )
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("idevice_id rc=1", lines[0])
        self.assertIn("idevice_id recovered count=1 ms=50", lines[1])

    def test_windows_apple_service_status_is_bounded(self) -> None:
        self._apple_service_patch.stop()
        with mock.patch.object(afc_backend.platform, "system", return_value="Windows"), mock.patch.object(
            afc_backend.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="STATE : 4  RUNNING", stderr=""),
        ):
            self.assertEqual(afc_backend._apple_mobile_device_service_status(), "appleService=running")
        with mock.patch.object(afc_backend.platform, "system", return_value="Windows"), mock.patch.object(
            afc_backend.subprocess,
            "run",
            return_value=mock.Mock(returncode=1060, stdout="", stderr=""),
        ):
            self.assertEqual(afc_backend._apple_mobile_device_service_status(), "appleService=missing")
        with mock.patch.object(afc_backend.platform, "system", return_value="Darwin"):
            self.assertEqual(afc_backend._apple_mobile_device_service_status(), "")

    def test_windows_skips_idevice_id_when_usbmux_port_closed(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        with mock.patch.object(
            afc_backend, "_find_idevice_tool", return_value="idevice_id.exe"
        ), mock.patch.object(
            afc_backend, "_windows_usbmux_port_listening", return_value=False
        ), mock.patch.object(
            afc_backend, "_apple_mobile_device_service_status", return_value="appleService=missing"
        ), mock.patch.object(
            afc_backend.subprocess, "run"
        ) as mock_run, mock.patch.object(
            afc_backend.time,
            "monotonic",
            side_effect=[100.0, 100.001, 102.0, 102.001],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(afc_backend.connected_device_ids(), [])
        mock_run.assert_not_called()
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("idevice_id skipped usbmux_port=closed count=0 repeats=1", lines[0])
        self.assertEqual(lines[1], "appleService=missing")

    def test_windows_recovers_after_usbmux_port_opens(self) -> None:
        lines: list[str] = []
        afc_backend.set_diagnostic_logger(lines.append)
        present = mock.Mock(returncode=0, stdout="00008150-0000000000000000\n", stderr="")
        with mock.patch.object(
            afc_backend, "_find_idevice_tool", return_value="idevice_id.exe"
        ), mock.patch.object(
            afc_backend, "_windows_usbmux_port_listening", side_effect=[False, True]
        ), mock.patch.object(
            afc_backend, "_apple_mobile_device_service_status", return_value="appleService=missing"
        ), mock.patch.object(
            afc_backend.subprocess, "run", return_value=present
        ) as mock_run, mock.patch.object(
            afc_backend.time,
            "monotonic",
            side_effect=[200.0, 200.001, 202.0, 202.05],
        ):
            self.assertEqual(afc_backend.connected_device_ids(), [])
            self.assertEqual(
                afc_backend.connected_device_ids(),
                ["00008150-0000000000000000"],
            )
        mock_run.assert_called_once()
        self.assertIn("idevice_id skipped usbmux_port=closed", lines[0])
        self.assertIn("idevice_id recovered count=1 ms=50", lines[-1])


class RefreshMetricsTests(unittest.TestCase):
    def test_window_summary_includes_p95_and_slow_count(self) -> None:
        metrics = sidecar._RefreshMetrics(
            "media.refresh", 2000.0, window_seconds=60.0
        )
        self.assertIsNone(metrics.record(100.0, now=1000.0))
        self.assertIsNone(metrics.record(300.0, now=1030.0))
        line = metrics.record(2500.0, now=1061.0)
        assert line is not None
        self.assertIn("metrics media.refresh n=3", line)
        self.assertIn("avgMs=967", line)
        self.assertIn("p95Ms=2500", line)
        self.assertIn("maxMs=2500", line)
        self.assertIn("slow=1", line)

    def test_each_window_reports_only_its_own_samples(self) -> None:
        metrics = sidecar._RefreshMetrics("x", 1000.0, window_seconds=60.0)
        self.assertIsNone(metrics.record(10.0, now=0.0))
        first = metrics.record(20.0, now=61.0)
        assert first is not None
        self.assertIn("n=2", first)
        self.assertIsNone(metrics.record(30.0, now=62.0))
        second = metrics.record(40.0, now=123.0)
        assert second is not None
        self.assertIn("n=2", second, second)
        self.assertIn("avgMs=35", second)
        self.assertNotIn("n=4", second)

    def test_does_not_log_before_window_elapses(self) -> None:
        metrics = sidecar._RefreshMetrics(
            "devices.refresh", 1000.0, window_seconds=60.0
        )
        self.assertIsNone(metrics.record(10.0, now=0.0))
        self.assertIsNone(metrics.record(20.0, now=59.9))
        self.assertIsNotNone(metrics.record(30.0, now=60.0))

    def test_reset_clears_window(self) -> None:
        metrics = sidecar._RefreshMetrics("x", 1.0, window_seconds=1.0)
        metrics.record(1.0, now=0.0)
        self.assertIsNotNone(metrics.record(1.0, now=2.0))
        metrics.reset()
        self.assertIsNone(metrics.record(1.0, now=3.0))


class StartupTimingLogTests(SidecarStateMixin, unittest.TestCase):
    def test_startup_first_is_written_once(self) -> None:
        lines: list[str] = []
        with mock.patch.object(sidecar, "_connection_log", side_effect=lines.append):
            sidecar._log_startup_first("devices", 1234.4, "total=1")
            sidecar._log_startup_first("devices", 9999.0, "total=1")
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("startup first devices ms=1234 total=1", lines[0])

    def test_devices_snapshot_log_includes_probe_and_snapshot_timing(self) -> None:
        lines: list[str] = []
        snapshot = {"devices": [], "activeKey": None}
        with mock.patch.object(sidecar, "_connection_log", side_effect=lines.append):
            sidecar._log_devices_snapshot(
                snapshot, 42.2, probe_ms=10.4, snapshot_ms=31.6
            )
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("devices changed ms=42 probeMs=10 snapshotMs=32", lines[0])

    def test_devices_snapshot_log_separates_active_tag_and_adb_summary(self) -> None:
        lines: list[str] = []
        snapshot = {
            "devices": [{"key": "android:d490e50d", "kind": "android", "detail": "Android · USB 调试已连接"}],
            "activeKey": "android:d490e50d",
        }
        with mock.patch.object(sidecar, "_connection_log", side_effect=lines.append):
            sidecar._log_devices_snapshot(
                snapshot,
                42.0,
                probe_ms=40.0,
                snapshot_ms=2.0,
                adb_summary="adb=probeMs=15 rc=0 client=1.0.41 build=37.0.1 server=- conflict=no",
            )
        self.assertGreaterEqual(len(lines), 1)
        self.assertRegex(lines[0], r"active=android#[0-9a-f]{8} adb=probeMs=15\b")


if __name__ == "__main__":
    unittest.main()
