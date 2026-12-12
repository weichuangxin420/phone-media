"""sidecar ADB 诊断透传与脱敏；不启动真实设备。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
import sidecar  # noqa: E402


def diagnostics(**overrides):
    value = {
        "adbConflict": True,
        "adbConflictMessage": "检测到其他 ADB 工具冲突（server 36 / client 37）。",
        "adbClientVersion": "37.0.1",
        "adbBuildVersion": "37.0.1-1",
        "adbServerVersion": "36",
        "adbProbeCount": 4,
        "adbProbeFailures": 2,
        "adbLastProbeMs": 812.4,
        "adbLastReturncode": 0,
        "adbLastCommand": "devices",
        "adbLastError": "adb server/client 版本不一致",
        "adbLastStderr": "adb server version (36) doesn't match this client (37); killing...",
    }
    value.update(overrides)
    return value


class SidecarAdbDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        sidecar._LAST_ADB_CONFLICT = None
        sidecar._LAST_ADB_TOOL_SIGNATURE = None
        sidecar._LAST_ADB_ERROR = ""

    def test_public_payload_exposes_only_renderer_fields_and_sanitizes_error(self):
        public = sidecar._public_adb_diagnostics(
            diagnostics(adbLastError="device 00008150-0000000000000000 failed")
        )
        self.assertEqual(
            set(public),
            {
                "adbConflict",
                "adbConflictMessage",
                "adbClientVersion",
                "adbServerVersion",
                "lastProbeMs",
                "lastError",
            },
        )
        self.assertNotIn("00008150", public["lastError"])
        self.assertNotIn("adbLastStderr", public)
        self.assertEqual(public["lastProbeMs"], 812.4)

    def test_probe_summary_does_not_include_stderr_text(self):
        summary = sidecar._adb_probe_summary(diagnostics())
        self.assertIn("probeMs=812", summary)
        self.assertIn("client=37.0.1", summary)
        self.assertIn("server=36", summary)
        self.assertIn("conflict=yes", summary)
        self.assertNotIn("killing", summary)

    def test_conflict_logs_once_and_clear_logs_once(self):
        sidecar._LAST_ADB_TOOL_SIGNATURE = ("37.0.1", "37.0.1-1")
        with patch.object(sidecar, "_connection_log") as log:
            sidecar._log_adb_tool_and_conflict(diagnostics())
            sidecar._log_adb_tool_and_conflict(diagnostics())
            sidecar._log_adb_tool_and_conflict(diagnostics(adbConflict=False))
        messages = [call.args[0] for call in log.call_args_list]
        self.assertEqual(
            sum(1 for line in messages if line.startswith("adb conflict client=")), 1
        )
        self.assertEqual(messages.count("adb conflict cleared"), 1)

    def test_devices_snapshot_attaches_diagnostics(self):
        provider = Mock()
        provider.active_device_key.return_value = None
        provider.connected_devices.return_value = []
        provider.adb_diagnostics.return_value = diagnostics()
        with (
            patch.object(sidecar, "_provider", return_value=provider),
            patch.object(sidecar, "_connection_log"),
        ):
            snapshot = sidecar._devices_snapshot()
        self.assertEqual(snapshot["devices"], [])
        self.assertTrue(snapshot["diagnostics"]["adbConflict"])


if __name__ == "__main__":
    unittest.main()
