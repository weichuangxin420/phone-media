from __future__ import annotations

import unittest
from unittest import mock

import app


FAKE_IPHONE = "00008150-0000000000000000"
FAKE_ANDROID = "a1b2c3d4"


class AutoProviderDeviceSwitchTests(unittest.TestCase):
    """AutoMediaProvider 在当前设备被拔掉后必须改选仍在连接的设备。

    回归目标：iPhone 换成 Android 时，旧实现只保留 `_active_key`，不会切换到
    Android，也不会释放旧 Provider。Tk 界面有 15 秒重试窗口兜底，TypeScript
    桌面端直接展示 provider 快照，于是会一直停留在已拔掉的 iPhone 上持续刷新
    失败，看起来像“检测不到新手机”。
    """

    def setUp(self) -> None:
        self.provider = app.AutoMediaProvider()
        self.addCleanup(self.provider.close)
        self.iphone_ids: list[str] = []
        self.android_devices: list[app.AndroidDevice] = []
        for patcher in (
            mock.patch.object(app, "connected_device_ids", self._iphone_ids),
            mock.patch.object(app, "read_device_name", lambda _id: "iPhone 名称"),
            mock.patch.object(
                self.provider.android_scanner, "_devices", self._android_devices
            ),
            mock.patch.object(
                self.provider.harmony_scanner, "_devices", lambda: []
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _iphone_ids(self) -> list[str]:
        return list(self.iphone_ids)

    def _android_devices(self) -> list[app.AndroidDevice]:
        return list(self.android_devices)

    def _connect_android(self) -> None:
        self.android_devices = [
            app.AndroidDevice(serial=FAKE_ANDROID, state="device", model="测试机型")
        ]

    def test_switches_to_android_when_active_iphone_is_unplugged(self) -> None:
        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()
        iphone_key = f"iphone:{FAKE_IPHONE}"
        self.assertEqual(self.provider.active_device_key(), iphone_key)
        iphone_provider = self.provider.providers[iphone_key]
        self.assertIsInstance(iphone_provider, app.AfcMediaProvider)

        # 拔掉 iPhone、插上 Android；AFC 会话仍被判定有效时保留一轮是既有语义。
        self.iphone_ids = []
        self._connect_android()
        iphone_provider.afc_client = object()
        devices = self.provider._discover_devices()
        self.assertIn(iphone_key, {device.key for device in devices})
        self.assertEqual(self.provider.active_device_key(), iphone_key)

        # 媒体刷新失败后 AFC 会话关闭：必须释放旧 Provider 并切到 Android。
        iphone_provider.afc_client = None
        close_spy = mock.Mock(wraps=iphone_provider.close)
        iphone_provider.close = close_spy
        devices = self.provider._discover_devices()

        self.assertEqual([device.key for device in devices], [f"android:{FAKE_ANDROID}"])
        self.assertEqual(self.provider.active_device_key(), f"android:{FAKE_ANDROID}")
        self.assertIsInstance(self.provider.active, app.AndroidMediaProvider)
        self.assertNotIn(iphone_key, self.provider.providers)
        self.assertTrue(close_spy.called)
        self.assertTrue(self.provider.device_connected())

    def test_clears_active_device_when_no_phone_is_left(self) -> None:
        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()
        self.assertIsNotNone(self.provider.active_device_key())

        self.iphone_ids = []
        devices = self.provider._discover_devices()

        self.assertEqual(devices, [])
        self.assertIsNone(self.provider.active_device_key())
        self.assertIsNone(self.provider.active)
        self.assertEqual(self.provider.providers, {})
        self.assertFalse(self.provider.device_connected())

        # 之后插上 Android：首台可用设备应被自动选中（原有行为）。
        self._connect_android()
        devices = self.provider._discover_devices()

        self.assertEqual([device.key for device in devices], [f"android:{FAKE_ANDROID}"])
        self.assertEqual(self.provider.active_device_key(), f"android:{FAKE_ANDROID}")
        self.assertIsInstance(self.provider.active, app.AndroidMediaProvider)
        self.assertTrue(self.provider.device_connected())

    def test_switches_to_iphone_when_active_android_is_unplugged(self) -> None:
        self._connect_android()
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), f"android:{FAKE_ANDROID}")

        self.android_devices = []
        self.iphone_ids = [FAKE_IPHONE]
        devices = self.provider._discover_devices()

        self.assertEqual([device.key for device in devices], [f"iphone:{FAKE_IPHONE}"])
        self.assertEqual(self.provider.active_device_key(), f"iphone:{FAKE_IPHONE}")
        self.assertIsInstance(self.provider.active, app.AfcMediaProvider)
        self.assertTrue(self.provider.device_connected())

    def test_load_cached_media_delegates_and_swallows_failures(self) -> None:
        """WPD 磁盘列表缓存必须能通过 AutoMediaProvider 转发给 sidecar。

        AFC / Android / HarmonyOS 没有磁盘列表缓存，调用应返回空列表而不是
        抛异常；底层读盘失败也只降级为「没有缓存」，由正常整库查询兜底。
        """
        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()
        active = self.provider.active
        self.assertIsNotNone(active)
        # AFC 通道没有 load_cached_media：返回空列表。
        self.assertEqual(self.provider.load_cached_media(), [])

        sentinel = object()
        active.load_cached_media = mock.Mock(return_value=[sentinel])
        self.assertEqual(self.provider.load_cached_media(), [sentinel])

        active.load_cached_media = mock.Mock(side_effect=OSError("坏缓存"))
        self.assertEqual(self.provider.load_cached_media(), [])

        active.load_cached_media = mock.Mock(return_value=None)
        self.assertEqual(self.provider.load_cached_media(), [])

    def test_first_discovery_selects_the_connected_android(self) -> None:
        self._connect_android()
        devices = self.provider._discover_devices()

        self.assertEqual([device.key for device in devices], [f"android:{FAKE_ANDROID}"])
        self.assertEqual(self.provider.active_device_key(), f"android:{FAKE_ANDROID}")
        self.assertTrue(self.provider.device_connected())

    def test_explicit_selection_is_kept_while_the_device_stays_connected(self) -> None:
        self._connect_android()
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), f"android:{FAKE_ANDROID}")

        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()
        self.assertTrue(self.provider.select_device(f"iphone:{FAKE_IPHONE}"))
        devices = self.provider._discover_devices()

        self.assertEqual(
            {device.key for device in devices},
            {f"android:{FAKE_ANDROID}", f"iphone:{FAKE_IPHONE}"},
        )
        self.assertEqual(self.provider.active_device_key(), f"iphone:{FAKE_IPHONE}")


if __name__ == "__main__":
    unittest.main()
