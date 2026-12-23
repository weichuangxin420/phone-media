"""拼多多循环浏览示例脚本（pdd_product_browser.py）的离线单元测试：设备选择、Android 平台守卫与日志脱敏。"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "examples" / "automation" / "pdd_product_browser.py"


def _load_script():
    """加载脚本；缺少 Appium/Selenium 时返回 None，由测试类整体 skip。"""
    name = "pdd_product_browser"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing, None
    spec = importlib.util.spec_from_file_location(name, SCRIPT_PATH)
    if spec is None or spec.loader is None:
        return None, RuntimeError(f"无法加载示例脚本：{SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except ImportError as exc:
        sys.modules.pop(name, None)
        return None, exc
    return module, None


PddModule, LOAD_ERROR = _load_script()


@unittest.skipIf(
    PddModule is None,
    f"缺少 Appium/Selenium 第三方依赖，跳过 pdd_product_browser 测试：{LOAD_ERROR}",
)
class PddProductBrowserScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = PddModule
        self.assertIsNotNone(self.mod)

    def test_platform_guard_allows_android_and_rejects_non_android_in_chinese(self) -> None:
        self.mod.ensure_android_platform({})
        self.mod.ensure_android_platform({"PHONE_DEVICE_PLATFORM": "android"})
        self.mod.ensure_android_platform({"PHONE_DEVICE_PLATFORM": " Android "})
        with self.assertRaises(RuntimeError) as ios_ctx:
            self.mod.ensure_android_platform({"PHONE_DEVICE_PLATFORM": "ios"})
        self.assertIn("只支持 Android", str(ios_ctx.exception))
        self.assertIn("iPhone", str(ios_ctx.exception))
        with self.assertRaises(RuntimeError) as other_ctx:
            self.mod.ensure_android_platform({"PHONE_DEVICE_PLATFORM": "harmony"})
        self.assertIn("只支持 Android", str(other_ctx.exception))

    def test_env_serial_preferred_over_android_serial_and_auto_discovery(self) -> None:
        checked: list[str] = []
        env = {
            "PHONE_DEVICE_PLATFORM": "android",
            "PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-A",
            "ANDROID_SERIAL": "PMD-TEST-SERIAL-B",
        }
        resolved = self.mod.resolve_target_udid(
            None,
            env=env,
            check_online=lambda serial: checked.append(serial) or True,
            discover=lambda: self.fail("注入序列号可用时不应自动发现设备"),
        )
        self.assertEqual(resolved, "PMD-TEST-SERIAL-A")
        self.assertEqual(checked, ["PMD-TEST-SERIAL-A"])

    def test_android_serial_used_when_phone_device_serial_missing(self) -> None:
        checked: list[str] = []
        env = {
            "PHONE_DEVICE_PLATFORM": "android",
            "PHONE_DEVICE_SERIAL": "   ",
            "ANDROID_SERIAL": " PMD-TEST-SERIAL-B ",
        }
        resolved = self.mod.resolve_target_udid(
            None,
            env=env,
            check_online=lambda serial: checked.append(serial) or True,
            discover=lambda: self.fail("注入序列号可用时不应自动发现设备"),
        )
        self.assertEqual(resolved, "PMD-TEST-SERIAL-B")
        self.assertEqual(checked, ["PMD-TEST-SERIAL-B"])

    def test_env_serial_offline_fails_without_falling_back_to_discovery(self) -> None:
        env = {
            "PHONE_DEVICE_PLATFORM": "android",
            "PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-A",
        }
        with self.assertRaises(RuntimeError) as ctx:
            self.mod.resolve_target_udid(
                None,
                env=env,
                check_online=lambda _serial: False,
                discover=lambda: self.fail("注入序列号离线时不应自动发现其他设备"),
            )
        message = str(ctx.exception)
        self.assertIn("不在线", message)
        self.assertNotIn("PMD-TEST-SERIAL-A", message)

    def test_cli_udid_overrides_env_and_skips_online_check(self) -> None:
        env = {
            "PHONE_DEVICE_PLATFORM": "android",
            "PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-A",
        }
        resolved = self.mod.resolve_target_udid(
            "PMD-TEST-CLI",
            env=env,
            check_online=lambda _serial: self.fail("显式 --udid 保持既有语义，不额外校验"),
            discover=lambda: self.fail("显式 --udid 不应自动发现设备"),
        )
        self.assertEqual(resolved, "PMD-TEST-CLI")

    def test_non_android_platform_blocks_before_serial_check_and_discovery(self) -> None:
        env = {
            "PHONE_DEVICE_PLATFORM": "ios",
            "PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-A",
        }
        with self.assertRaises(RuntimeError) as ctx:
            self.mod.resolve_target_udid(
                None,
                env=env,
                check_online=lambda _serial: self.fail("iPhone 平台不应校验 Android 序列号"),
                discover=lambda: self.fail("iPhone 平台不应自动发现 Android 设备"),
            )
        self.assertIn("只支持 Android", str(ctx.exception))

    def test_auto_discovery_fallback_when_no_injected_serial(self) -> None:
        self.assertEqual(
            self.mod.resolve_target_udid(
                None,
                env={"PHONE_DEVICE_PLATFORM": "android"},
                check_online=lambda _serial: self.fail("没有注入序列号时不应校验"),
                discover=lambda: "PMD-TEST-AUTO",
            ),
            "PMD-TEST-AUTO",
        )
        self.assertEqual(
            self.mod.resolve_target_udid(
                None,
                env={},
                discover=lambda: "PMD-TEST-AUTO-2",
            ),
            "PMD-TEST-AUTO-2",
        )

    def test_adb_online_check_uses_get_state_without_leaking_serial_in_errors(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["adb"], returncode=0, stdout="device\n", stderr=""
        )
        with mock.patch.object(self.mod.shutil, "which", return_value="/fake/adb"), mock.patch.object(
            self.mod.subprocess, "run", return_value=completed
        ) as run:
            self.assertTrue(self.mod.is_adb_device_online("PMD-TEST-SERIAL-A"))
        run.assert_called_once_with(
            ["/fake/adb", "-s", "PMD-TEST-SERIAL-A", "get-state"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        for returncode, stdout in ((0, "offline\n"), (0, "unauthorized\n"), (1, "error: device offline\n")):
            with mock.patch.object(self.mod.shutil, "which", return_value="/fake/adb"), mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr=""),
            ):
                self.assertFalse(self.mod.is_adb_device_online("PMD-TEST-SERIAL-A"))
        with mock.patch.object(self.mod.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.is_adb_device_online("PMD-TEST-SERIAL-A")
            self.assertIn("找不到adb", str(ctx.exception))
            self.assertNotIn("PMD-TEST-SERIAL-A", str(ctx.exception))

    def test_discovery_ambiguity_error_does_not_list_device_serials(self) -> None:
        devices_output = (
            "List of devices attached\n"
            "PMD-TEST-SERIAL-A\tdevice\n"
            "PMD-TEST-SERIAL-B\tdevice\n"
        )
        completed = subprocess.CompletedProcess(
            args=["adb", "devices"], returncode=0, stdout=devices_output, stderr=""
        )
        with mock.patch.object(self.mod.shutil, "which", return_value="/fake/adb"), mock.patch.object(
            self.mod.subprocess, "run", return_value=completed
        ):
            single = (
                "List of devices attached\n"
                "PMD-TEST-SERIAL-A\tdevice\n"
            )
            single_completed = subprocess.CompletedProcess(
                args=["adb", "devices"], returncode=0, stdout=single, stderr=""
            )
            with mock.patch.object(self.mod.subprocess, "run", return_value=single_completed):
                self.assertEqual(self.mod.discover_single_android_device(), "PMD-TEST-SERIAL-A")
            with self.assertRaises(RuntimeError) as ctx:
                self.mod.discover_single_android_device()
        message = str(ctx.exception)
        self.assertIn("2台", message)
        self.assertIn("--udid", message)
        self.assertNotIn("PMD-TEST-SERIAL-A", message)
        self.assertNotIn("PMD-TEST-SERIAL-B", message)

    def test_redact_device_ids(self) -> None:
        self.assertEqual(
            self.mod.redact_device_ids(
                "fail PMD-TEST-SERIAL-12 and PMD-TEST-SERIAL-1",
                ["PMD-TEST-SERIAL-1", "PMD-TEST-SERIAL-12", ""],
            ),
            "fail *** and ***",
        )
        self.assertEqual(self.mod.redact_device_ids("nothing", []), "nothing")

    def test_legacy_connection_timeout_configures_old_selenium_timeout(self) -> None:
        calls: list[int] = []

        class FakeConnection:
            @classmethod
            def set_timeout(cls, seconds: int) -> None:
                calls.append(seconds)

        import types

        fake_module = types.ModuleType("selenium.webdriver.remote.remote_connection")
        fake_module.RemoteConnection = FakeConnection
        with mock.patch.dict(sys.modules, {"selenium.webdriver.remote.remote_connection": fake_module}):
            self.mod.configure_legacy_connection_timeout()
            self.mod.configure_legacy_connection_timeout(7)
        self.assertEqual(calls, [self.mod.LEGACY_CONNECT_TIMEOUT_SECONDS, 7])

    def test_parser_defaults_keep_continuous_browse_and_appium_defaults(self) -> None:
        parser = self.mod.build_parser()
        args = parser.parse_args([])
        self.assertEqual(args.max_products, 0)
        self.assertEqual(args.server, "http://127.0.0.1:4723")
        self.assertIsNone(args.udid)
        self.assertEqual(args.detail_seconds, 0.5)
        self.assertEqual(args.wait_timeout, 6.0)
        self.assertEqual(args.scroll_pause, 1.5)
        self.assertEqual(parser.parse_args(["--max-products", "5"]).max_products, 5)

    def test_main_platform_error_returns_1_and_logs_chinese_error(self) -> None:
        with mock.patch.dict(
            self.mod.os.environ,
            {"PHONE_DEVICE_PLATFORM": "ios", "PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-A"},
            clear=False,
        ):
            with self.assertLogs("pdd-browser", level="ERROR") as logs:
                code = self.mod.main(["--udid", "PMD-TEST-CLI"])
        self.assertEqual(code, 1)
        output = "\n".join(logs.output)
        self.assertIn("只支持 Android", output)
        self.assertNotIn("PMD-TEST-SERIAL-A", output)
        self.assertNotIn("PMD-TEST-CLI", output)

    def test_main_runtime_error_log_redacts_injected_serial(self) -> None:
        with mock.patch.dict(
            self.mod.os.environ, {"PHONE_DEVICE_SERIAL": "PMD-TEST-SERIAL-999"}, clear=False
        ), mock.patch.object(
            self.mod,
            "resolve_target_udid",
            side_effect=RuntimeError("connect PMD-TEST-SERIAL-999 failed"),
        ):
            with self.assertLogs("pdd-browser", level="ERROR") as logs:
                code = self.mod.main(["--udid", "PMD-TEST-CLI"])
        self.assertEqual(code, 1)
        output = "\n".join(logs.output)
        self.assertIn("运行失败", output)
        self.assertIn("***", output)
        self.assertNotIn("PMD-TEST-SERIAL-999", output)


    def test_parser_exposes_goods_input_defaults_and_options(self) -> None:
        parser = self.mod.build_parser()
        defaults = parser.parse_args([])
        self.assertIsNone(defaults.config)
        self.assertIsNone(defaults.goods_ids)
        args = parser.parse_args(["--goods-ids", "123,456", "--config", "/tmp/goods.json"])
        self.assertEqual(args.goods_ids, "123,456")
        self.assertEqual(args.config, "/tmp/goods.json")

    def test_parse_goods_ids_supports_separators_dedupes_and_rejects_invalid(self) -> None:
        self.assertEqual(self.mod.parse_goods_ids(""), [])
        self.assertEqual(
            self.mod.parse_goods_ids(" 991759644807, 1036716899861\n991759644807， 42 "),
            ["991759644807", "1036716899861", "42"],
        )
        with self.assertRaises(self.mod.InputError) as ctx:
            self.mod.parse_goods_ids("991759644807,abc")
        self.assertIn("只包含数字", str(ctx.exception))
        self.assertEqual(self.mod.build_goods_url("123"), "https://mobile.yangkeduo.com/goods.html?goods_id=123")
        with self.assertRaises(self.mod.InputError):
            self.mod.build_goods_url("12x")

    def test_resolve_goods_inputs_default_config_missing_means_home_feed_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with mock.patch.object(self.mod, "DEFAULT_CONFIG_PATH", missing):
                result = self.mod.resolve_goods_inputs(env={})
        self.assertEqual(result.goods_ids, [])
        self.assertEqual(result.source, "")
        self.assertIsNone(result.config_path)

    def test_resolve_goods_inputs_priority_and_value_types(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "pdd_product_browser.config.json"
            config_path.write_text('{"goods_ids": [111, "222", 333]}', encoding="utf-8")
            from_config = self.mod.resolve_goods_inputs(env={"PDD_PRODUCT_BROWSER_CONFIG": str(config_path)})
            self.assertEqual(from_config.goods_ids, ["111", "222", "333"])
            self.assertIn("配置文件", from_config.source)
            from_env = self.mod.resolve_goods_inputs(
                env={"PDD_PRODUCT_BROWSER_CONFIG": str(config_path), "PDD_GOODS_IDS": "444\n555"}
            )
            self.assertEqual(from_env.goods_ids, ["444", "555"])
            self.assertIn("PDD_GOODS_IDS", from_env.source)
            from_cli = self.mod.resolve_goods_inputs(
                config=str(config_path),
                goods_ids="666",
                env={"PDD_GOODS_IDS": "444"},
            )
            self.assertEqual(from_cli.goods_ids, ["666"])
            self.assertIn("--goods-ids", from_cli.source)

    def test_resolve_goods_inputs_reports_missing_explicit_config_and_bad_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            with self.assertRaises(self.mod.InputError) as missing_ctx:
                self.mod.resolve_goods_inputs(config=str(missing), env={})
            self.assertIn("找不到配置文件", str(missing_ctx.exception))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(self.mod.InputError) as bad_ctx:
                self.mod.resolve_goods_inputs(env={"PDD_PRODUCT_BROWSER_CONFIG": str(bad)})
            self.assertIn("不是有效 JSON", str(bad_ctx.exception))

    def test_main_goods_config_error_returns_2_without_connecting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"goods_ids": "12x"}', encoding="utf-8")
            with mock.patch.object(self.mod, "resolve_target_udid", return_value="PMD-TEST-SERIAL-A"):
                with mock.patch.object(self.mod, "create_driver", side_effect=AssertionError("不应连接 Appium")):
                    with self.assertLogs("pdd-browser", level="ERROR") as logs:
                        code = self.mod.main(["--config", str(bad)])
        self.assertEqual(code, 2)
        output = "\n".join(logs.output)
        self.assertIn("配置错误", output)
        self.assertNotIn("PMD-TEST-SERIAL-A", output)


if __name__ == "__main__":
    unittest.main()
