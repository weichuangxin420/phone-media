from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import app


SERIAL = "R58M123456A"
DEVICE_KEY = f"android:{SERIAL}"
APK_BYTES = b"PK\x03\x04fake-apk"


class FakeInstallProcess:
    """最小 ADB 安装子进程替身，用来检查取消和登记行为。"""

    def __init__(
        self,
        *,
        stdout: str = "Success\n",
        stderr: str = "",
        returncode: int = 0,
        running: bool = False,
    ) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self._running = running
        self.terminated = False
        self.killed = False
        self.waited = False
        self.communicate_calls = 0

    def poll(self) -> int | None:
        return None if self._running else self.returncode

    def communicate(self, timeout: float | None = None) -> tuple[str, str]:
        self.communicate_calls += 1
        return self.stdout, self.stderr

    def terminate(self) -> None:
        self.terminated = True
        self._running = False
        self.returncode = -15

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        self._running = False
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self._running = False
        self.returncode = -9


class AndroidApkCancelTests(unittest.TestCase):
    """F4：APK 安装可以取消，且取消不会留下未登记的 ADB 子进程。"""

    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.apk_path = Path(self.temporary_directory.name) / "demo.apk"
        self.apk_path.write_bytes(APK_BYTES)

        self.provider = app.AndroidMediaProvider(SERIAL, "测试 Android")
        self.addCleanup(self.provider.close)
        self.provider.adb_path = Path("/fake/adb")
        self.provider._authorized_device = (  # type: ignore[method-assign]
            lambda **kwargs: app.AndroidDevice(
                serial=SERIAL,
                state="device",
                model="测试 Android",
            )
        )

    def _install(self, *, cancel_event: threading.Event | None = None) -> None:
        self.provider.install_apk(
            self.apk_path,
            device_key=DEVICE_KEY,
            cancel_event=cancel_event,
        )

    def test_preset_cancel_does_not_spawn_adb(self) -> None:
        cancel_event = threading.Event()
        cancel_event.set()

        with mock.patch("app.subprocess.Popen") as popen:
            with self.assertRaises(app.ApkInstallCancelled) as context:
                self._install(cancel_event=cancel_event)

        self.assertEqual(str(context.exception), "安装已取消。")
        popen.assert_not_called()
        self.assertIsNone(self.provider.apk_install_process)

    def test_preset_cancel_skips_apk_validation_and_device_lookup(self) -> None:
        cancel_event = threading.Event()
        cancel_event.set()
        self.apk_path.unlink()
        self.provider._authorized_device = mock.Mock(  # type: ignore[method-assign]
            side_effect=AssertionError("取消时不应探测设备")
        )

        with mock.patch("app.subprocess.Popen") as popen:
            with self.assertRaises(app.ApkInstallCancelled):
                self._install(cancel_event=cancel_event)

        popen.assert_not_called()
        self.provider._authorized_device.assert_not_called()  # type: ignore[attr-defined]

    def test_cancel_after_popen_terminates_registered_process(self) -> None:
        cancel_event = threading.Event()
        process = FakeInstallProcess(running=True)

        def spawn(*args, **kwargs):
            # 模拟 Popen 返回后、登记前调用方置位：此时还没有登记，但登记后
            # 必须立即发现并终止，不能继续 communicate。
            cancel_event.set()
            return process

        with mock.patch("app.subprocess.Popen", side_effect=spawn) as popen:
            with self.assertRaises(app.ApkInstallCancelled) as context:
                self._install(cancel_event=cancel_event)

        self.assertEqual(str(context.exception), "安装已取消。")
        popen.assert_called_once()
        self.assertTrue(process.terminated)
        self.assertTrue(process.waited)
        self.assertEqual(process.communicate_calls, 0)
        self.assertIsNone(self.provider.apk_install_process)

    def test_normal_success_still_registers_and_clears_process(self) -> None:
        cancel_event = threading.Event()
        process = FakeInstallProcess()

        with mock.patch("app.subprocess.Popen", return_value=process) as popen:
            self._install(cancel_event=cancel_event)

        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertEqual(
            command,
            [
                str(self.provider.adb_path),
                "-s",
                SERIAL,
                "install",
                "-r",
                str(self.apk_path.resolve()),
            ],
        )
        self.assertEqual(process.communicate_calls, 1)
        self.assertFalse(process.terminated)
        self.assertIsNone(self.provider.apk_install_process)

    def test_auto_provider_forwards_cancel_event_and_device_key(self) -> None:
        auto = object.__new__(app.AutoMediaProvider)
        auto.providers = {DEVICE_KEY: self.provider}
        auto._active_key = DEVICE_KEY
        auto.discovery_lock = threading.RLock()
        cancel_event = threading.Event()
        self.provider.install_apk = mock.Mock()  # type: ignore[method-assign]

        auto.install_apk(
            self.apk_path,
            device_key=DEVICE_KEY,
            cancel_event=cancel_event,
        )

        self.provider.install_apk.assert_called_once_with(  # type: ignore[attr-defined]
            self.apk_path,
            device_key=DEVICE_KEY,
            cancel_event=cancel_event,
        )


if __name__ == "__main__":
    unittest.main()
