from __future__ import annotations

import subprocess
import unittest

import app


def _completed(stdout: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=["hdc"], returncode=returncode, stdout=stdout, stderr=""
    )


class HarmonyDeviceParseTests(unittest.TestCase):
    """hdc 无设备/报错输出不能被解析成一台鸿蒙设备。

    真机复现（Windows 0.1.11，内置 hdc 3.1.0b，无任何手机）：
    `hdc list targets -v` 的原始字节是
    `5b 45 6d 70 74 79 5d 0d 0a 09 68 64 63 0d 0a`，即两行
    `[Empty]` 与缩进的 `hdc`。旧解析器跳过 `[Empty]`，却把 `hdc`
    当成一台 state=connected 的设备；随后 `hdc -t hdc shell param get`
    的报错文本又被当成设备型号写进卡片标题。
    """

    def test_windows_empty_banner_is_not_a_device(self) -> None:
        output = "[Empty]\r\n\thdc\r\n"
        self.assertEqual(app.HarmonyMediaProvider._parse_devices(output), [])

    def test_hdc_error_lines_are_not_devices(self) -> None:
        output = (
            "[Fail][2026-11-10 20:24:40] Send isDead channeiId:670716555\n"
            "[Fail]ExecuteCommand need connect-key? please confirm a device by help info\n"
            "[Fail]Not match target founded, check connect-key please\n"
        )
        self.assertEqual(app.HarmonyMediaProvider._parse_devices(output), [])

    def test_single_serial_is_a_connected_device(self) -> None:
        devices = app.HarmonyMediaProvider._parse_devices("68Q0224718001131\n")
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].identifier, "68Q0224718001131")
        self.assertEqual(devices[0].state, "connected")

    def test_tcp_target_is_a_connected_device(self) -> None:
        devices = app.HarmonyMediaProvider._parse_devices(
            "127.0.0.1:5555\r\n"
        )
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].identifier, "127.0.0.1:5555")
        self.assertEqual(devices[0].state, "connected")

    def test_verbose_device_line_keeps_state_and_name(self) -> None:
        output = (
            "68Q0224718001131\tUSB\tConnected\tlocalhost\t"
            "DeviceName:ALT-AL10\tConnectKey:68Q0224718001131\n"
        )
        devices = app.HarmonyMediaProvider._parse_devices(output)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].identifier, "68Q0224718001131")
        self.assertEqual(devices[0].state, "connected")
        self.assertEqual(devices[0].name, "ALT-AL10")

    def test_plain_chatter_token_is_ignored(self) -> None:
        for token in ("hdc", "HDC", "hdc.exe", "hdc_std", "empty"):
            with self.subTest(token=token):
                self.assertEqual(
                    app.HarmonyMediaProvider._parse_devices(token + "\n"), []
                )

    def test_error_chatter_not_starting_with_bracket_is_ignored(self) -> None:
        # 真机 hdc 也会把报错/提示写到不带行首 [ 的位置；只要行内出现已知
        # 错误标记就不能成为设备。
        for output in (
            "hdc: [Fail]ExecuteCommand need connect-key? please confirm a device\n",
            "ExecuteCommand [Fail]Not match target founded\n",
            "please confirm the device by connect-key\n",
            "need connect-key to continue\n",
        ):
            with self.subTest(output=output):
                self.assertEqual(
                    app.HarmonyMediaProvider._parse_devices(output), []
                )

    def test_pseudo_identifiers_with_digits_are_ignored(self) -> None:
        for token in (
            "device:abc123",
            "hdc:12345",
            "connectkey:19d2f3",
            "key:9f2c7d",
        ):
            with self.subTest(token=token):
                self.assertEqual(
                    app.HarmonyMediaProvider._parse_devices(token + "\n"), []
                )

    def test_pure_letter_serial_is_a_connected_device(self) -> None:
        # 允许纯字母序列号：只按噪声词/形态丢弃，不再要求必须含数字。
        devices = app.HarmonyMediaProvider._parse_devices("ABCDEFGHIJ\n")
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].identifier, "ABCDEFGHIJ")
        self.assertEqual(devices[0].state, "connected")

    def test_tcp_like_noise_still_requires_ipv4_and_port(self) -> None:
        # 带冒号但不是 IPv4:端口 的单列文本不是 TCP 目标，不能当设备。
        for output in ("127.0.0.1:abc", "host:5555", ":5555", "127.0.0.1:"):
            with self.subTest(output=output):
                self.assertEqual(
                    app.HarmonyMediaProvider._parse_devices(output + "\n"), []
                )

    def test_offline_state_is_preserved(self) -> None:
        devices = app.HarmonyMediaProvider._parse_devices(
            "68Q0224718001131\tUSB\tOffline\n"
        )
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].state, "offline")

    def test_windows_uart_com_port_is_ignored(self) -> None:
        # 真机复现（Windows 11 Build 26300，无鸿蒙手机）：
        # `hdc list targets -v` 会把主板串口 COM1 列成 UART Ready，不能识别成鸿蒙手机。
        output = (
            "COM1\t\tUART\tReady\tunknown...\thdc\r\n"
            "COM12\tUART\tConnected\tlocalhost\n"
            "com3\n"
            "ttyUSB0\tUART\tReady\tunknown...\thdc\n"
        )
        self.assertEqual(app.HarmonyMediaProvider._parse_devices(output), [])

    def test_real_usb_harmony_device_kept_alongside_windows_uart(self) -> None:
        output = (
            "COM1\t\tUART\tReady\tunknown...\thdc\r\n"
            "68Q0224718001131\tUSB\tConnected\tlocalhost\t"
            "DeviceName:ALT-AL10\tConnectKey:68Q0224718001131\r\n"
        )
        devices = app.HarmonyMediaProvider._parse_devices(output)
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0].identifier, "68Q0224718001131")
        self.assertEqual(devices[0].name, "ALT-AL10")


class HarmonyPropertySanitizeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = app.HarmonyMediaProvider()

    def test_error_text_is_rejected(self) -> None:
        for text in (
            "[Fail]ExecuteCommand need connect-key? please confirm a device by help info",
            "[Fail]Not match target founded, check connect-key please",
            "error: device offline",
        ):
            with self.subTest(text=text):
                self.provider._run_hdc = lambda *args, _text=text, **kwargs: _completed(  # type: ignore[method-assign]
                    _text + "\n"
                )
                self.assertEqual(
                    self.provider._read_device_property("hdc", "const.product.model"),
                    "",
                )

    def test_normal_value_is_kept(self) -> None:
        self.provider._run_hdc = lambda *args, **kwargs: _completed(  # type: ignore[method-assign]
            "\"ALT-AL10\"\n"
        )
        self.assertEqual(
            self.provider._read_device_property(
                "68Q0224718001131", "const.product.model"
            ),
            "ALT-AL10",
        )


    def test_benign_error_substring_is_kept(self) -> None:
        # 收窄过滤后只拒绝已知前缀/整行报错；厂商型号里出现 error 不能被吞。
        for text in ("ErrorPro", "HUAWEI Mate 60 Pro", "ERROR-X1"):
            with self.subTest(text=text):
                self.provider._run_hdc = lambda *args, _text=text, **kwargs: _completed(  # type: ignore[method-assign]
                    "\"" + _text + "\"\n"
                )
                self.assertEqual(
                    self.provider._read_device_property("hdc", "const.product.model"),
                    text,
                )

    def test_known_error_prefix_and_whole_line_are_rejected(self) -> None:
        for text in (
            "ExecuteCommand need connect-key? please confirm",
            "[Empty]",
            "hdc",
            "unknown",
            "connect server failed",
        ):
            with self.subTest(text=text):
                self.provider._run_hdc = lambda *args, _text=text, **kwargs: _completed(  # type: ignore[method-assign]
                    _text + "\n"
                )
                self.assertEqual(
                    self.provider._read_device_property("hdc", "const.product.model"),
                    "",
                )

if __name__ == "__main__":
    unittest.main()
