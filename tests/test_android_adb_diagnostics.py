"""ADB 探测诊断与快速轮询；不访问真实 adb 或手机。"""
from __future__ import annotations

import subprocess
import threading
import unittest
from unittest.mock import Mock

import app


LIST = "List of devices attached\nSERIAL\tdevice\n"


class AndroidAdbDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.provider = app.AndroidMediaProvider.__new__(app.AndroidMediaProvider)
        self.provider.adb_path = "/fake/adb"
        self.provider.adb_lock = threading.RLock()
        self.provider.adb_diagnostics_lock = threading.Lock()
        self.provider.adb_client_version = "37.0.1"
        self.provider.adb_build_version = "37.0.1-1234567"
        self.provider.adb_server_version = None
        self.provider.adb_conflict = False
        self.provider.adb_version_checked = True
        self.provider.adb_probe_count = 0
        self.provider.adb_probe_failures = 0
        self.provider.adb_last_probe_ms = None
        self.provider.adb_last_returncode = None
        self.provider.adb_last_command = ""
        self.provider.adb_last_error = ""
        self.provider.adb_last_stderr = ""
        self.provider._device_models = {}

    def test_fast_devices_probe_only_uses_full_list_for_model_cache(self):
        calls: list[list[str]] = []

        def fake_run(arguments, **kwargs):
            calls.append(list(arguments))
            if arguments == ["devices"]:
                return subprocess.CompletedProcess(arguments, 0, LIST, "")
            self.assertEqual(arguments, ["devices", "-l"])
            return subprocess.CompletedProcess(
                arguments,
                0,
                "List of devices attached\nSERIAL\tdevice product:test model:Pixel_9 device:test\n",
                "",
            )

        self.provider._run_adb = fake_run
        first = self.provider._devices()
        self.assertEqual([(item.serial, item.model) for item in first], [("SERIAL", "Pixel 9")])
        self.assertEqual(self.provider._device_models["SERIAL"], "Pixel 9")
        self.assertEqual(calls, [["devices"], ["devices", "-l"]])

        calls.clear()
        second = self.provider._devices()
        self.assertEqual([(item.serial, item.model) for item in second], [("SERIAL", "Pixel 9")])
        self.assertEqual(calls, [["devices"]])

    def test_adb_version_keeps_protocol_version_and_build(self):
        # 第一行 1.0.41 的末位是 adb server/client 协议版本，冲突报文比较的是它；
        # 第二行才是 platform-tools 包版本，不能拿 37.0.1 冒充协议版本。
        self.provider.adb_version_checked = False
        self.provider.adb_client_version = None
        self.provider.adb_build_version = None
        self.provider._run_adb = Mock(
            return_value=subprocess.CompletedProcess(
                ["version"],
                0,
                "Android Debug Bridge version 1.0.41\n"
                "Version 37.0.1-1234567\n"
                "Installed as /opt/homebrew/bin/adb\n",
                "",
            )
        )
        self.provider._remember_adb_version()
        diagnostics = self.provider.adb_diagnostics()
        self.assertEqual(diagnostics["adbClientVersion"], "1.0.41")
        self.assertEqual(diagnostics["adbBuildVersion"], "37.0.1-1234567")

    def test_conflict_stderr_is_recorded_without_exposing_it_to_renderer(self):
        stderr = (
            "adb server version (36) doesn't match this client (37); killing...\n"
            "* daemon started successfully\n"
        )
        self.provider._device_models["SERIAL"] = "Pixel 9"
        self.provider._run_adb = Mock(
            return_value=subprocess.CompletedProcess(["devices"], 0, LIST, stderr)
        )
        self.provider._devices()
        diagnostics = self.provider.adb_diagnostics()
        self.assertTrue(diagnostics["adbConflict"])
        self.assertEqual(diagnostics["adbServerVersion"], "36")
        self.assertIn("检测到其他 ADB 工具冲突", diagnostics["adbConflictMessage"])
        self.assertEqual(diagnostics["adbProbeCount"], 1)
        self.assertEqual(diagnostics["adbProbeFailures"], 1)

    def test_exception_keeps_conflict_state_and_records_failure(self):
        self.provider.adb_conflict = True
        self.provider.adb_server_version = "36"
        self.provider._run_adb = Mock(side_effect=subprocess.TimeoutExpired("adb", 8))
        with self.assertRaises(subprocess.TimeoutExpired):
            self.provider._devices()
        diagnostics = self.provider.adb_diagnostics()
        self.assertTrue(diagnostics["adbConflict"])
        self.assertEqual(diagnostics["adbProbeFailures"], 1)
        self.assertIn("TimeoutExpired", diagnostics["adbLastError"])


if __name__ == "__main__":
    unittest.main()
