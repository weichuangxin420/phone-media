from __future__ import annotations

import tempfile
import threading
import time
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

    def test_shell_v2_install_success_and_does_not_hold_adb_lock(self) -> None:
        lock_free_during_install: list[bool] = []

        def fake_install(**kwargs):  # noqa: ANN001
            acquired = self.provider.adb_lock.acquire(blocking=False)
            lock_free_during_install.append(acquired)
            if acquired:
                self.provider.adb_lock.release()
            self.assertEqual(kwargs["serial"], SERIAL)
            self.assertEqual(kwargs["apk_path"], self.apk_path.resolve())
            self.assertTrue(kwargs["allow_temp_fallback"])

        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch("app.adb_shell_v2.install_apk", side_effect=fake_install) as mock_install,
            mock.patch("app.subprocess.Popen") as popen,
        ):
            self._install(cancel_event=threading.Event())

        mock_install.assert_called_once()
        popen.assert_not_called()
        self.assertEqual(lock_free_during_install, [True])
        self.assertIsNone(self.provider.apk_install_cancel_hook)

    def test_shell_v2_install_error_mapping(self) -> None:
        cases = (
            (app.adb_shell_v2.AdbOperationCancelled("cancel"), app.ApkInstallCancelled, "安装已取消。"),
            (TimeoutError("timeout"), RuntimeError, "超过 10 分钟"),
            (
                app.adb_shell_v2.AdbShellV2UnsupportedError("no shell_v2"),
                RuntimeError,
                "不支持 ADB Shell V2",
            ),
            (
                app.adb_shell_v2.AdbDeviceUnavailableError("offline"),
                RuntimeError,
                "断开或未授权",
            ),
            (
                app.adb_shell_v2.AdbShellCommandError(
                    "Failure [INSTALL_FAILED_UPDATE_INCOMPATIBLE]", exit_code=1
                ),
                RuntimeError,
                "INSTALL_FAILED_UPDATE_INCOMPATIBLE",
            ),
        )
        for error, expected_type, expected_text in cases:
            with self.subTest(error=type(error).__name__):
                with (
                    mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
                    mock.patch("app.adb_shell_v2.install_apk", side_effect=error),
                ):
                    with self.assertRaisesRegex(expected_type, expected_text):
                        self._install(cancel_event=threading.Event())
                self.assertIsNone(self.provider.apk_install_cancel_hook)

    def test_shell_v2_stop_apk_install_cancels_registered_handle(self) -> None:
        entered = threading.Event()
        cancel_event = threading.Event()

        def fake_install(**kwargs):  # noqa: ANN001
            handle = kwargs["cancel_handle"]
            entered.set()
            end = time.monotonic() + 5.0
            while time.monotonic() < end:
                if handle.is_cancelled:
                    raise app.adb_shell_v2.AdbOperationCancelled("cancelled")
                time.sleep(0.01)
            raise AssertionError("cancel handle was not cancelled")

        errors: list[BaseException] = []

        def run_install() -> None:
            try:
                self._install(cancel_event=cancel_event)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch("app.adb_shell_v2.install_apk", side_effect=fake_install),
        ):
            thread = threading.Thread(target=run_install)
            thread.start()
            self.assertTrue(entered.wait(timeout=2.0))
            self.provider._stop_apk_install()
            thread.join(timeout=2.0)

        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], app.ApkInstallCancelled)
        self.assertTrue(cancel_event.is_set())
        self.assertIsNone(self.provider.apk_install_cancel_hook)

    def test_shell_v2_timeout_keeps_cancel_event_clear_and_sanitizes_serial(self) -> None:
        cancel_event = threading.Event()
        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch("app.adb_shell_v2.install_apk", side_effect=TimeoutError("timeout")),
        ):
            with self.assertRaisesRegex(RuntimeError, "超过 10 分钟"):
                self._install(cancel_event=cancel_event)
        self.assertFalse(cancel_event.is_set())

        with (
            mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
            mock.patch(
                "app.adb_shell_v2.install_apk",
                side_effect=app.adb_shell_v2.AdbShellCommandError(
                    f"device {SERIAL} rejected", exit_code=1
                ),
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                self._install(cancel_event=threading.Event())
        self.assertNotIn(SERIAL, str(ctx.exception))
        self.assertIn("<设备>", str(ctx.exception))

    def test_shell_v2_rejects_concurrent_install(self) -> None:
        self.provider.apk_install_cancel_hook = lambda: None
        try:
            with (
                mock.patch("app.adb_shell_v2.should_use_shell_v2", return_value=True),
                mock.patch("app.adb_shell_v2.install_apk") as mock_install,
            ):
                with self.assertRaisesRegex(RuntimeError, "已有 APK 正在安装"):
                    self._install(cancel_event=threading.Event())
            mock_install.assert_not_called()
        finally:
            self.provider.apk_install_cancel_hook = None


if __name__ == "__main__":
    unittest.main()
