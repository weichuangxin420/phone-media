from __future__ import annotations

import unittest
from unittest import mock

import app


FAKE_IPHONE = "00008150-0000000000000000"
FAKE_ANDROID = "a1b2c3d4"
FAKE_HARMONY = "68Q0000000000000"
HARMONY_KEY = f"harmony:{FAKE_HARMONY}"
IPHONE_KEY = f"iphone:{FAKE_IPHONE}"
ANDROID_KEY = f"android:{FAKE_ANDROID}"


class OnlineDevicePreferenceTests(unittest.TestCase):
    """当前设备掉线时优先切到在线设备。

    回归现场（2026-10-26 用户截图）：iPhone 在线、鸿蒙设备被 HDC 列成
    `Offline`，旧逻辑因为鸿蒙“还在设备列表里”就一直把它当当前设备，界面
    只能对着掉线的手机反复报「刷新失败：鸿蒙设备当前不可用：HDC offline」，
    旁边的 iPhone 明明可用却不会被选中。

    语义：连续 `ACTIVE_UNAVAILABLE_SWITCH_ROUNDS` 轮发现都不可用、且另有
    在线设备时才切走；单轮抖动不切，掉线设备恢复后计数清零。
    """

    def setUp(self) -> None:
        self.provider = app.AutoMediaProvider()
        self.addCleanup(self.provider.close)
        self.iphone_ids: list[str] = []
        self.android_devices: list[app.AndroidDevice] = []
        self.harmony_devices: list[app.HarmonyDevice] = []
        for patcher in (
            mock.patch.object(app, "connected_device_ids", self._iphone_ids),
            mock.patch.object(app, "read_device_name", lambda _id: "iPhone 名称"),
            mock.patch.object(
                self.provider.android_scanner, "_devices", self._android_devices
            ),
            mock.patch.object(
                self.provider.harmony_scanner, "_devices", self._harmony_scanner_devices
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _iphone_ids(self) -> list[str]:
        return list(self.iphone_ids)

    def _android_devices(self) -> list[app.AndroidDevice]:
        return list(self.android_devices)

    def _harmony_scanner_devices(self) -> list[app.HarmonyDevice]:
        return list(self.harmony_devices)

    def _set_harmony(self, state: str) -> None:
        self.harmony_devices = [app.HarmonyDevice(FAKE_HARMONY, state, "ALT-AL10")]

    def _threshold(self) -> int:
        return app.AutoMediaProvider.ACTIVE_UNAVAILABLE_SWITCH_ROUNDS

    def test_first_discovery_skips_stale_offline_harmony_record(self) -> None:
        self.harmony_devices = [
            app.HarmonyDevice("old", "offline", "旧设备"),
            app.HarmonyDevice(FAKE_HARMONY, "connected", "ALT-AL10"),
        ]
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)
        self.assertEqual(self.provider.active_device_identifier(), FAKE_HARMONY)

    def test_offline_harmony_switches_to_online_iphone(self) -> None:
        self._set_harmony("connected")
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

        # 鸿蒙被拔线/休眠：HDC 仍列出 Offline，iPhone 仍在线。
        self._set_harmony("Offline")
        self.iphone_ids = [FAKE_IPHONE]
        devices = self.provider._discover_devices()
        self.assertIn(HARMONY_KEY, {device.key for device in devices})
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

        # 连续第 2 轮仍不可用：切到在线 iPhone。
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), IPHONE_KEY)
        self.assertIsInstance(self.provider.active, app.AfcMediaProvider)
        self.assertTrue(self.provider.device_connected())
        # 掉线设备仍留在设备列表里，重新连上后可以再切回来。
        self.assertIn(HARMONY_KEY, self.provider.providers)

        self._set_harmony("connected")
        self.provider._discover_devices()
        self.assertTrue(self.provider.select_device(HARMONY_KEY))
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

    def test_offline_device_alone_is_kept(self) -> None:
        self._set_harmony("connected")
        self.provider._discover_devices()

        self._set_harmony("Offline")
        for _ in range(self._threshold() + 2):
            devices = self.provider._discover_devices()

        self.assertEqual([device.key for device in devices], [HARMONY_KEY])
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)
        self.assertIsInstance(self.provider.active, app.HarmonyMediaProvider)

    def test_flapping_device_is_not_switched_away(self) -> None:
        self._set_harmony("connected")
        self.provider._discover_devices()
        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()

        self._set_harmony("Offline")
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

        # 掉线状态在阈值前恢复：计数清零，继续留在鸿蒙。
        self._set_harmony("connected")
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

        self._set_harmony("Offline")
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

    def test_unauthorized_android_switches_to_online_iphone(self) -> None:
        self.android_devices = [
            app.AndroidDevice(serial=FAKE_ANDROID, state="device", model="测试机型")
        ]
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), ANDROID_KEY)

        self.android_devices = [
            app.AndroidDevice(
                serial=FAKE_ANDROID, state="unauthorized", model="测试机型"
            )
        ]
        self.iphone_ids = [FAKE_IPHONE]
        for _ in range(self._threshold()):
            self.provider._discover_devices()

        self.assertEqual(self.provider.active_device_key(), IPHONE_KEY)
        self.assertTrue(self.provider.device_connected())

    def test_offline_harmony_switches_to_online_android(self) -> None:
        self._set_harmony("connected")
        self.provider._discover_devices()

        self._set_harmony("Offline")
        self.android_devices = [
            app.AndroidDevice(serial=FAKE_ANDROID, state="device", model="测试机型")
        ]
        for _ in range(self._threshold()):
            self.provider._discover_devices()

        self.assertEqual(self.provider.active_device_key(), ANDROID_KEY)
        self.assertIsInstance(self.provider.active, app.AndroidMediaProvider)

    def test_explicit_selection_of_offline_device_is_kept_for_one_round(self) -> None:
        self._set_harmony("connected")
        self.provider._discover_devices()
        self._set_harmony("Offline")
        self.iphone_ids = [FAKE_IPHONE]
        self.provider._discover_devices()

        # 用户手动点掉线的鸿蒙：计数清零，不会在同一步里被立刻切走。
        self.assertTrue(self.provider.select_device(HARMONY_KEY))
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), HARMONY_KEY)

        # 但它确实掉线，连续不可用后仍回到在线设备。
        self.provider._discover_devices()
        self.assertEqual(self.provider.active_device_key(), IPHONE_KEY)


if __name__ == "__main__":
    unittest.main()
