"""HarmonyOS .hap / .app 安装能力单元测试（离线，不连接真机）。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import app  # noqa: E402


def _make_zip_file(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path


class HarmonyPackageInstallTests(unittest.TestCase):
    def _make_provider(self, identifier: str = "fake-hos-id") -> app.HarmonyMediaProvider:
        provider = app.HarmonyMediaProvider.__new__(app.HarmonyMediaProvider)
        provider.target_identifier = identifier
        provider.hdc_path = Path("/usr/bin/hdc")
        provider.hdc_lock = threading.RLock()
        provider.connection_state = "connected"
        provider.last_device = app.HarmonyDevice(identifier, "connected", "测试鸿蒙")
        provider.harmony_install_process = None
        provider.harmony_install_process_lock = threading.Lock()
        provider.last_device_scan_at = 0.0
        provider.cached_devices = []
        provider._authorized_device = mock.Mock(
            return_value=app.HarmonyDevice(identifier, "connected", "测试鸿蒙")
        )
        return provider

    def test_supports_harmony_package_install_checks_state(self) -> None:
        provider = self._make_provider()
        self.assertTrue(provider.supports_harmony_package_install())
        provider.connection_state = "offline"
        self.assertFalse(provider.supports_harmony_package_install())
        provider.connection_state = "connected"
        provider.target_identifier = None
        self.assertFalse(provider.supports_harmony_package_install())
        provider.target_identifier = "fake-hos-id"
        provider.hdc_path = None
        self.assertFalse(provider.supports_harmony_package_install())

    def test_auto_provider_keeps_apk_android_only_and_dispatches_harmony(self) -> None:
        auto = app.AutoMediaProvider.__new__(app.AutoMediaProvider)
        auto.discovery_lock = threading.RLock()
        hos = self._make_provider("hos-1")
        hos.install_harmony_package = mock.Mock()
        auto.providers = {"harmony:hos-1": hos}
        auto._active_key = "harmony:hos-1"
        auto.active = hos
        self.assertFalse(auto.supports_apk_install())
        self.assertTrue(auto.supports_harmony_package_install())
        cancel_event = threading.Event()
        auto.install_harmony_package(
            Path("/tmp/sample.hap"),
            device_key="harmony:hos-1",
            cancel_event=cancel_event,
        )
        hos.install_harmony_package.assert_called_once_with(
            Path("/tmp/sample.hap"),
            device_key="harmony:hos-1",
            cancel_event=cancel_event,
        )
        with self.assertRaises(RuntimeError) as raised:
            auto.install_harmony_package(Path("/tmp/sample.hap"), device_key="android:other")
        self.assertIn("HarmonyOS", str(raised.exception))

    def test_hap_install_sequence_and_remote_cleanup(self) -> None:
        provider = self._make_provider("hos-serial-999")
        calls: list[list[str]] = []

        def fake_cancellable(args, *, identifier, timeout, cancel_event, timeout_message):
            del timeout, cancel_event, timeout_message
            calls.append([identifier, *args])
            if args[:2] == ["shell", "bm install -r -p " + args[1].split()[-1]]:
                return subprocess.CompletedProcess(args, 0, "install bundle successfully.\n", "")
            return subprocess.CompletedProcess(args, 0, "FileTransfer finish\n", "")

        cleaned: list[list[str]] = []

        def fake_run_hdc(args, *, identifier=None, timeout=30):
            del timeout
            cleaned.append([identifier or "", *args])
            return subprocess.CompletedProcess(args, 0, "", "")

        provider._run_hdc_cancellable = fake_cancellable
        provider._run_hdc = fake_run_hdc

        with tempfile.TemporaryDirectory() as tmp:
            hap = _make_zip_file(Path(tmp) / "demo.hap", {"module.json": b"{}"})
            provider.install_harmony_package(hap)

        self.assertEqual(len(calls), 3)
        self.assertTrue(calls[0][2].startswith("mkdir -p /data/local/tmp/pmd-hos-"))
        self.assertEqual(calls[1][1:3], ["file", "send"])
        self.assertTrue(calls[1][4].endswith("/pkg_00.hap"))
        self.assertTrue(calls[2][2].startswith("bm install -r -p /data/local/tmp/pmd-hos-"))
        self.assertEqual(len(cleaned), 1)
        self.assertTrue(cleaned[0][2].startswith("rm -rf /data/local/tmp/pmd-hos-"))

    def test_app_pack_extracts_matching_modules_and_rejects_bad_archives(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            inner_hap = _make_zip_file(root / "inner.hap", {"module.json": b"{}"}).read_bytes()
            pack_info = json.dumps(
                {
                    "packages": [
                        {"name": "entry-phone", "deviceType": ["phone", "tablet"]},
                        {"name": "entry-wearable", "deviceType": ["wearable"]},
                    ]
                }
            ).encode("utf-8")
            app_zip = _make_zip_file(
                root / "bundle.app",
                {
                    "pack.info": pack_info,
                    "entry-phone-signed.hap": inner_hap,
                    "entry-wearable-signed.hap": inner_hap,
                    "shared-lib.hsp": inner_hap,
                    "__MACOSX/._entry.hap": b"junk",
                },
            )
            staging = root / "out"
            files = app.HarmonyMediaProvider._prepare_harmony_install_files(
                app_zip,
                staging,
                device_type="phone",
            )
            self.assertEqual([f.suffix for f in files], [".hap", ".hsp"])

            empty_app = _make_zip_file(root / "empty.app", {"pack.info": b"{}"})
            with self.assertRaises(RuntimeError) as raised:
                app.HarmonyMediaProvider._prepare_harmony_install_files(empty_app, root / "out2")
            self.assertIn("没有可安装的 .hap 或 .hsp 模块", str(raised.exception))

            slip_app = _make_zip_file(root / "slip.app", {"../evil.hap": inner_hap})
            with self.assertRaises(RuntimeError) as raised:
                app.HarmonyMediaProvider._prepare_harmony_install_files(slip_app, root / "out3")
            self.assertIn("不安全", str(raised.exception))

            dir_bundle = root / "Finder.app"
            dir_bundle.mkdir()
            with self.assertRaises(RuntimeError) as raised:
                app.HarmonyMediaProvider._prepare_harmony_install_files(dir_bundle, root / "out4")
            self.assertIn("有效的 .hap 或鸿蒙 .app 安装包", str(raised.exception))

    def test_bm_exit_zero_failure_raises_sanitized_chinese_error(self) -> None:
        provider = self._make_provider("SECRET-HOS-SERIAL")
        cleaned: list[list[str]] = []
        provider._run_hdc = lambda args, identifier=None, timeout=30: (
            cleaned.append(args),
            subprocess.CompletedProcess(args, 0, "", ""),
        )[1]

        cases = [
            ("error: install permission denied. SECRET-HOS-SERIAL", "系统拒绝通过 USB 调试安装（9568266"),
            ("code:9568266 error: install permission denied. SECRET-HOS-SERIAL", "系统拒绝通过 USB 调试安装（9568266"),
            ("error: failed to install bundle. code:9568322 verify signature failed SECRET-HOS-SERIAL", "签名校验未通过"),
            ("error: code:9568332 different signature SECRET-HOS-SERIAL", "签名不一致"),
            ("error: code:9568321 downgrade not allowed SECRET-HOS-SERIAL", "无法降级"),
            ("[Fail] no space left on device SECRET-HOS-SERIAL", "存储空间不足"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            hap = _make_zip_file(Path(tmp) / "demo.hap", {"module.json": b"{}"})
            for bm_output, expected in cases:
                cleaned.clear()

                def fake_cancellable(args, *, identifier, timeout, cancel_event, timeout_message, _out=bm_output):
                    del identifier, timeout, cancel_event, timeout_message
                    if args[0] == "shell" and args[1].startswith("bm install"):
                        return subprocess.CompletedProcess(args, 0, _out, "")
                    return subprocess.CompletedProcess(args, 0, "", "")

                provider._run_hdc_cancellable = fake_cancellable
                with self.assertRaises(RuntimeError) as raised:
                    provider.install_harmony_package(hap)
                message = str(raised.exception)
                self.assertIn(expected, message)
                self.assertNotIn("SECRET-HOS-SERIAL", message)
                self.assertEqual(len(cleaned), 1)
                self.assertTrue(cleaned[0][1].startswith("rm -rf /data/local/tmp/pmd-hos-"))

    def test_cancel_before_install_raises_cancelled(self) -> None:
        provider = self._make_provider()
        cancel_event = threading.Event()
        cancel_event.set()
        with tempfile.TemporaryDirectory() as tmp:
            hap = _make_zip_file(Path(tmp) / "demo.hap", {"module.json": b"{}"})
            with self.assertRaises(app.ApkInstallCancelled):
                provider.install_harmony_package(hap, cancel_event=cancel_event)

    def test_stop_harmony_install_handles_missing_lock(self) -> None:
        provider = app.HarmonyMediaProvider.__new__(app.HarmonyMediaProvider)
        provider.harmony_install_process = None
        provider._stop_harmony_install()

    def test_discover_devices_preserves_harmony_state_during_scan(self) -> None:
        auto = app.AutoMediaProvider.__new__(app.AutoMediaProvider)
        auto.discovery_lock = threading.RLock()
        online = self._make_provider("hos-online")
        missing = self._make_provider("hos-missing")
        missing.close = mock.Mock()
        online.close = mock.Mock()
        auto.providers = {
            "harmony:hos-online": online,
            "harmony:hos-missing": missing,
        }
        auto._active_key = "harmony:hos-online"
        auto._unavailable_keys = set()
        auto._discover_iphone_descriptors = lambda: []
        auto.android_scanner = mock.Mock()
        auto.android_scanner._devices.return_value = []
        observed_states: list[str] = []

        def fake_harmony_devices():
            observed_states.append(online.connection_state)
            return [app.HarmonyDevice("hos-online", "device", "在线鸿蒙")]

        auto.harmony_scanner = mock.Mock()
        auto.harmony_scanner._devices.side_effect = fake_harmony_devices
        devices = auto._discover_devices()
        self.assertEqual(observed_states, ["connected"])
        self.assertEqual(online.connection_state, "device")
        self.assertEqual(missing.connection_state, "unknown")
        self.assertIsNone(missing.last_device)
        self.assertEqual([d.key for d in devices], ["harmony:hos-online"])


if __name__ == "__main__":
    unittest.main()
