"""Windows 上 iPhone 连接通道优先级（auto / wpd / afc）的回归测试。

覆盖桌面端设置页切换通道后的发现顺序与后备行为。WPD 枚举与 AFC 列表都用
假的设备数据替换，不启动任何真实子进程，也不需要连接手机。
"""
from __future__ import annotations

import unittest
from unittest import mock

import app
from wpd_backend import WpdDevice


APPLE_DEVICE = WpdDevice(
    pnp_id="apple-pnp-1",
    name="iPhone",
    description="Apple iPhone",
    manufacturer="Apple Inc.",
)
USB_DEVICE = WpdDevice(
    pnp_id="usb-pnp-1",
    name="PMDSHARE",
    description="QEMU HARDDISK",
    manufacturer="QEMU",
)


class IphoneChannelDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = app.AutoMediaProvider()
        self.addCleanup(self.provider.close)
        self.iphone_ids: list[str] = ["00008150-0000000000000000"]
        self.wpd_devices: list[WpdDevice] = []
        for patcher in (
            mock.patch.object(app.platform, "system", return_value="Windows"),
            mock.patch.object(app, "connected_device_ids", lambda: list(self.iphone_ids)),
            mock.patch.object(app, "read_device_name", lambda _id: "iPhone 名称"),
            mock.patch.object(self.provider.android_scanner, "_devices", lambda: []),
            mock.patch.object(self.provider.harmony_scanner, "_devices", lambda: []),
            mock.patch.object(
                self.provider.wpd_scanner,
                "devices",
                lambda: list(self.wpd_devices),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def keys(self) -> list[str]:
        return [device.key for device in self.provider._discover_devices()]

    def test_auto_keeps_afc_first_even_when_wpd_can_see_the_phone(self) -> None:
        self.wpd_devices = [APPLE_DEVICE]
        self.assertEqual(self.keys(), [f"iphone:{self.iphone_ids[0]}"])
        self.assertEqual(self.provider._iphone_channel, "auto")

    def test_wpd_channel_prefers_wpd_over_afc(self) -> None:
        self.wpd_devices = [APPLE_DEVICE]
        self.provider.set_iphone_channel("wpd")
        self.assertEqual(self.keys(), ["wpd:apple-pnp-1"])
        self.assertIsInstance(self.provider.active, app.WpdMediaProvider)
        self.assertTrue(self.provider.device_connected())

    def test_wpd_channel_falls_back_to_afc_when_wpd_only_sees_storage(self) -> None:
        # WPD 会把 U 盘/共享盘当成便携设备；不能让它把 AFC 上的 iPhone 挤掉。
        self.wpd_devices = [USB_DEVICE]
        self.provider.set_iphone_channel("wpd")
        self.assertEqual(self.keys(), [f"iphone:{self.iphone_ids[0]}"])
        self.assertIsInstance(self.provider.active, app.AfcMediaProvider)

    def test_wpd_channel_falls_back_to_afc_when_wpd_is_empty(self) -> None:
        self.provider.set_iphone_channel("wpd")
        self.assertEqual(self.keys(), [f"iphone:{self.iphone_ids[0]}"])

    def test_wpd_channel_sorts_apple_first_but_keeps_original_index(self) -> None:
        self.wpd_devices = [USB_DEVICE, APPLE_DEVICE]
        self.provider.set_iphone_channel("wpd")
        self.assertEqual(self.keys(), ["wpd:apple-pnp-1", "wpd:usb-pnp-1"])
        # provider 的 device_index 必须仍是 helper 的原始枚举序号，不能因排序错位。
        self.assertEqual(self.provider.providers["wpd:usb-pnp-1"].device_index, 0)
        self.assertEqual(self.provider.providers["wpd:apple-pnp-1"].device_index, 1)

    def test_afc_channel_prefers_afc(self) -> None:
        self.wpd_devices = [APPLE_DEVICE]
        self.provider.set_iphone_channel("afc")
        self.assertEqual(self.keys(), [f"iphone:{self.iphone_ids[0]}"])

    def test_afc_channel_falls_back_to_wpd_when_afc_is_empty(self) -> None:
        self.iphone_ids = []
        self.wpd_devices = [APPLE_DEVICE]
        self.provider.set_iphone_channel("afc")
        self.assertEqual(self.keys(), ["wpd:apple-pnp-1"])

    def test_channel_is_ignored_outside_windows(self) -> None:
        with mock.patch.object(app.platform, "system", return_value="Darwin"):
            self.wpd_devices = [APPLE_DEVICE]
            self.provider.set_iphone_channel("wpd")
            self.assertEqual(self.keys(), [f"iphone:{self.iphone_ids[0]}"])

    def test_invalid_channel_is_rejected_without_changing_state(self) -> None:
        for value in ("", "AFC", "auto2", None, 1):
            with self.assertRaises(ValueError):
                self.provider.set_iphone_channel(value)  # type: ignore[arg-type]
        self.assertEqual(self.provider._iphone_channel, "auto")


class IphoneChannelFallbackTests(unittest.TestCase):
    """WPD 读媒体/缩略图被权限拒绝后，Provider 层自动改走 AFC（P1-1）。"""

    def setUp(self) -> None:
        self.provider = app.AutoMediaProvider()
        self.addCleanup(self._close)
        self.iphone_ids: list[str] = ["00008150-0000000000000000"]
        self.wpd_devices: list[WpdDevice] = [APPLE_DEVICE]
        for patcher in (
            mock.patch.object(app.platform, "system", return_value="Windows"),
            mock.patch.object(app, "connected_device_ids", lambda: list(self.iphone_ids)),
            mock.patch.object(app, "read_device_name", lambda _id: "iPhone 名称"),
            mock.patch.object(self.provider.android_scanner, "_devices", lambda: []),
            mock.patch.object(self.provider.harmony_scanner, "_devices", lambda: []),
            mock.patch.object(
                self.provider.wpd_scanner,
                "devices",
                lambda: list(self.wpd_devices),
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _close(self) -> None:
        self.provider.active = None
        self.provider.close()

    def _select_wpd(self) -> None:
        self.provider.set_iphone_channel("wpd")
        keys = [device.key for device in self.provider._discover_devices()]
        self.assertEqual(keys, ["wpd:apple-pnp-1"])
        self.assertIsInstance(self.provider.active, app.WpdMediaProvider)

    def test_access_denied_switches_wpd_to_afc(self) -> None:
        self._select_wpd()
        switched = self.provider.fallback_from_wpd_access_denied(
            RuntimeError("Access is denied 0x80070005")
        )
        self.assertTrue(switched)
        self.assertEqual(self.provider.iphone_channel(), "afc")
        self.assertIsInstance(self.provider.active, app.AfcMediaProvider)

    def test_structured_access_denied_error_switches_to_afc(self) -> None:
        self._select_wpd()
        from wpd_backend import WpdAccessDeniedError

        switched = self.provider.fallback_from_wpd_access_denied(
            WpdAccessDeniedError("无法读取媒体", code="access_denied", exit_code=4)
        )
        self.assertTrue(switched)
        self.assertEqual(self.provider.iphone_channel(), "afc")

    def test_fallback_restores_wpd_when_afc_is_unavailable(self) -> None:
        self._select_wpd()
        self.iphone_ids = []
        # AFC 接不上：恢复用户原先选择的 WPD，不能把设备列表卡死在空通道。
        switched = self.provider.fallback_from_wpd_access_denied(
            RuntimeError("access_denied 0x80070005")
        )
        self.assertFalse(switched)
        self.assertEqual(self.provider.iphone_channel(), "wpd")
        self.assertIsInstance(self.provider.active, app.WpdMediaProvider)

    def test_unrelated_error_does_not_switch_channel(self) -> None:
        self._select_wpd()
        switched = self.provider.fallback_from_wpd_access_denied(
            RuntimeError("设备已拔出")
        )
        self.assertFalse(switched)
        self.assertEqual(self.provider.iphone_channel(), "wpd")
        self.assertIsInstance(self.provider.active, app.WpdMediaProvider)

    def test_fallback_is_ignored_outside_wpd_channel(self) -> None:
        self.provider.set_iphone_channel("auto")
        self.provider._discover_devices()
        switched = self.provider.fallback_from_wpd_access_denied(
            RuntimeError("access_denied 0x80070005")
        )
        # Tk 默认 auto 通道不受影响。
        self.assertFalse(switched)
        self.assertEqual(self.provider.iphone_channel(), "auto")

    def test_fallback_is_ignored_outside_windows(self) -> None:
        self._select_wpd()
        with mock.patch.object(app.platform, "system", return_value="Darwin"):
            switched = self.provider.fallback_from_wpd_access_denied(
                RuntimeError("access_denied 0x80070005")
            )
        self.assertFalse(switched)
        self.assertEqual(self.provider.iphone_channel(), "wpd")


if __name__ == "__main__":
    unittest.main()
