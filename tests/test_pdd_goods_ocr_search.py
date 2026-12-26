"""拼多多商品链接搜索与 OCR 匹配示例脚本的单元测试（不访问真实设备）。"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "examples" / "automation" / "pdd_goods_ocr_search.py"


def _load_script():
    name = "pdd_goods_ocr_search"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, SCRIPT_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载示例脚本：{SCRIPT_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


pdd = _load_script()


def _hierarchy(inner: str) -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        '<node index="0" text="" class="android.widget.FrameLayout" '
        'package="com.xunmeng.pinduoduo" clickable="false" focused="false" '
        'bounds="[0,0][1200,2670]">'
        + inner
        + "</node></hierarchy>"
    )


SEARCH_EDIT_TEXT = "https://mobile.yangkeduo.com/goods.html?goods_id=991759644807"
SEARCH_EDIT = (
    '<node index="0" text="' + SEARCH_EDIT_TEXT + '" class="android.widget.EditText" '
    'package="com.xunmeng.pinduoduo" content-desc="搜索" clickable="true" focused="true" '
    'bounds="[120,151][1034,260]" />'
)
SEARCH_BUTTON = (
    '<node index="1" text="搜索" class="android.widget.TextView" '
    'package="com.xunmeng.pinduoduo" content-desc="" clickable="true" focused="false" '
    'bounds="[1034,134][1200,277]" />'
)


class GoodsIdTests(unittest.TestCase):
    def test_separators_and_order_with_dedupe(self):
        raw = "991759644807,1036716899861，1017136735339\n991759644807\t 42"
        self.assertEqual(
            pdd.parse_goods_ids(raw),
            ["991759644807", "1036716899861", "1017136735339", "42"],
        )

    def test_empty_value_is_rejected(self):
        for raw in ("", "   ", "\n,，\t"):
            with self.subTest(raw=raw):
                with self.assertRaisesRegex(pdd.InputError, "为空"):
                    pdd.parse_goods_ids(raw)

    def test_non_digit_token_is_rejected(self):
        with self.assertRaisesRegex(pdd.InputError, "abc") as caught:
            pdd.parse_goods_ids("991759644807, abc")
        self.assertIn("只包含数字", str(caught.exception))

    def test_full_width_digits_are_rejected(self):
        with self.assertRaisesRegex(pdd.InputError, "只包含数字"):
            pdd.parse_goods_ids("１２３")

    def test_build_goods_url(self):
        self.assertEqual(
            pdd.build_goods_url("991759644807"),
            "https://mobile.yangkeduo.com/goods.html?goods_id=991759644807",
        )
        with self.assertRaises(pdd.InputError):
            pdd.build_goods_url("goods-1")


class OcrMatchTests(unittest.TestCase):
    def test_normalize_removes_spaces_and_zero_width_characters(self):
        self.assertEqual(pdd.normalize_text(" 后天\u3000达\u200b "), "后天达")
        self.assertEqual(pdd.normalize_text("２４小时"), "24小时")

    def test_single_item_match_ignores_ocr_spaces(self):
        items = [
            {"text": "20:36"},
            {"text": "本店近期4万人下单后隔日送达"},
            {"text": "后天 达"},
        ]
        match = pdd.find_ocr_match(items, "后天达")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.mode, "item")
        self.assertEqual(match.snippet, "后天 达")

    def test_combined_match_across_adjacent_items(self):
        items = [{"text": "本店近期4万人下单后"}, {"text": "天达，超时必赔"}]
        match = pdd.find_ocr_match(items, "后天达")
        self.assertIsNotNone(match)
        assert match is not None
        self.assertEqual(match.mode, "combined")
        self.assertIn("后天达", match.snippet)

    def test_no_match(self):
        items = [{"text": "本店近期4万人下单后隔日送达"}, {"text": "24小时发货"}]
        self.assertIsNone(pdd.find_ocr_match(items, "后天达"))

    def test_empty_expected_text_is_rejected(self):
        with self.assertRaises(pdd.InputError):
            pdd.find_ocr_match([{"text": "后天达"}], " \u200b")

    def test_hint_lines_filter_and_limit(self):
        items = [
            {"text": "本店近期4万人下单后隔日送达"},
            {"text": "24小时发货"},
            {"text": "与配送无关的文案"},
            {"text": "本店近期4万人下单后隔日送达"},
            {"text": "预计7小时内发货"},
        ]
        hints = pdd.ocr_hint_lines(items, "后天达", limit=2)
        self.assertEqual(hints, ["本店近期4万人下单后隔日送达", "24小时发货"])


class UiStructureTests(unittest.TestCase):
    def test_find_search_input_and_button(self):
        xml = _hierarchy(SEARCH_EDIT + SEARCH_BUTTON)
        field = pdd.find_search_input(xml)
        self.assertIsNotNone(field)
        assert field is not None
        self.assertEqual(field.text, SEARCH_EDIT_TEXT)
        self.assertTrue(field.focused)
        self.assertEqual(field.bounds, (120, 151, 1034, 260))
        self.assertEqual(field.package, "com.xunmeng.pinduoduo")

        button = pdd.find_search_button(xml)
        self.assertIsNotNone(button)
        assert button is not None
        self.assertEqual(button.bounds, (1034, 134, 1200, 277))

    def test_unfocused_search_input_is_reported(self):
        unfocused = SEARCH_EDIT.replace('focused="true"', 'focused="false"')
        field = pdd.find_search_input(_hierarchy(unfocused + SEARCH_BUTTON))
        self.assertIsNotNone(field)
        assert field is not None
        self.assertFalse(field.focused)

    def test_lower_ime_search_button_is_ignored(self):
        ime_button = (
            '<node index="2" text="搜索" class="android.widget.Button" '
            'package="com.sohu.inputmethod.sogou" clickable="true" focused="false" '
            'bounds="[930,2330][1140,2470]" />'
        )
        button = pdd.find_search_button(_hierarchy(SEARCH_EDIT + SEARCH_BUTTON + ime_button))
        self.assertIsNotNone(button)
        assert button is not None
        self.assertEqual(button.bounds, (1034, 134, 1200, 277))

    def test_fallback_top_input_without_description_requires_search_button(self):
        plain_input = SEARCH_EDIT.replace(' content-desc="搜索"', "")
        self.assertIsNotNone(pdd.find_search_input(_hierarchy(plain_input + SEARCH_BUTTON)))
        self.assertIsNone(pdd.find_search_input(_hierarchy(plain_input)))

    def test_product_page_without_edit_text_is_not_search_page(self):
        xml = _hierarchy(
            '<node index="0" text="¥24.33" class="android.widget.TextView" '
            'package="com.xunmeng.pinduoduo" clickable="false" focused="false" '
            'bounds="[40,1080][400,1200]" />'
        )
        self.assertIsNone(pdd.find_search_input(xml))
        self.assertIsNone(pdd.find_search_button(xml))
        self.assertEqual(pdd.page_package(xml), "com.xunmeng.pinduoduo")

    def test_invalid_xml_raises_automation_error(self):
        with self.assertRaises(pdd.AutomationError):
            pdd.page_package("<hierarchy>")

    def test_bounds_center(self):
        self.assertEqual(pdd.bounds_center((1034, 134, 1200, 277)), (1117, 205))


class InputResolutionTests(unittest.TestCase):
    def _write_config(self, directory: Path, payload) -> Path:
        path = directory / "config.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_reads_config_and_parses_ids(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {
                    "goods_ids": "991759644807, 1036716899861\n1017136735339，991759644807",
                    "expected_text": "后天达",
                },
            )
            inputs = pdd.resolve_search_inputs(config=str(config), env={})
        self.assertEqual(
            inputs.goods_ids,
            ["991759644807", "1036716899861", "1017136735339"],
        )
        self.assertEqual(inputs.expected_text, "后天达")
        self.assertEqual(inputs.config_path, config)
        self.assertIn(str(config), inputs.goods_source)
        self.assertIn(str(config), inputs.expected_source)

    def test_environment_overrides_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": "111", "expected_text": "配置文案"},
            )
            inputs = pdd.resolve_search_inputs(
                config=str(config),
                env={"PDD_GOODS_IDS": "222 333", "PDD_EXPECTED_TEXT": "环境文案"},
            )
        self.assertEqual(inputs.goods_ids, ["222", "333"])
        self.assertEqual(inputs.expected_text, "环境文案")
        self.assertIn("PDD_GOODS_IDS", inputs.goods_source)
        self.assertIn("PDD_EXPECTED_TEXT", inputs.expected_source)

    def test_cli_overrides_environment_and_config(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": "111", "expected_text": "配置文案"},
            )
            inputs = pdd.resolve_search_inputs(
                config=str(config),
                goods_ids="444,555",
                expected_text="命令行文案",
                env={"PDD_GOODS_IDS": "222", "PDD_EXPECTED_TEXT": "环境文案"},
            )
        self.assertEqual(inputs.goods_ids, ["444", "555"])
        self.assertEqual(inputs.expected_text, "命令行文案")
        self.assertEqual(inputs.goods_source, "命令行 --goods-ids")
        self.assertEqual(inputs.expected_source, "命令行 --expected-text")

    def test_config_array_form_is_supported(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": [991759644807, "1036716899861"], "expected_text": "后天达"},
            )
            inputs = pdd.resolve_search_inputs(config=str(config), env={})
        self.assertEqual(inputs.goods_ids, ["991759644807", "1036716899861"])

    def test_missing_explicit_config_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / "missing.json"
            with self.assertRaisesRegex(pdd.InputError, "找不到配置文件"):
                pdd.resolve_search_inputs(config=str(missing), env={})

    def test_invalid_json_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "bad.json"
            config.write_text("{invalid", encoding="utf-8")
            with self.assertRaisesRegex(pdd.InputError, "不是有效 JSON"):
                pdd.resolve_search_inputs(config=str(config), env={})

    def test_missing_fields_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            empty = self._write_config(Path(temporary), {})
            with self.assertRaisesRegex(pdd.InputError, "未提供 goodsId"):
                pdd.resolve_search_inputs(config=str(empty), env={})
            goods_only = self._write_config(Path(temporary), {"goods_ids": "123"})
            with self.assertRaisesRegex(pdd.InputError, "未提供预期文案"):
                pdd.resolve_search_inputs(config=str(goods_only), env={})

    def test_invalid_config_goods_id_reports_config_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": "123,abc", "expected_text": "达"},
            )
            with self.assertRaisesRegex(pdd.InputError, "abc") as caught:
                pdd.resolve_search_inputs(config=str(config), env={})
            self.assertIn(str(config), str(caught.exception))

    def test_non_string_expected_text_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": "123", "expected_text": 456},
            )
            with self.assertRaisesRegex(pdd.InputError, "必须是字符串"):
                pdd.resolve_search_inputs(config=str(config), env={})

    def test_blank_normalized_expected_text_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = self._write_config(
                Path(temporary),
                {"goods_ids": "123", "expected_text": " \u200b "},
            )
            with self.assertRaisesRegex(pdd.InputError, "不能为空"):
                pdd.resolve_search_inputs(config=str(config), env={})

    def test_default_config_has_example_inputs(self):
        inputs = pdd.resolve_search_inputs(env={})
        self.assertEqual(
            inputs.goods_ids,
            ["991759644807", "1036716899861", "1017136735339"],
        )
        self.assertEqual(inputs.expected_text, "后天达")
        self.assertEqual(inputs.config_path, pdd.DEFAULT_CONFIG_PATH)


class ClipboardInputTests(unittest.TestCase):
    def _edit_xml(self, text: str, *, focused: bool = True) -> str:
        node = (
            '<node index="0" text="' + text + '" class="android.widget.EditText" '
            'package="com.xunmeng.pinduoduo" content-desc="搜索" clickable="true" '
            f'focused="{"true" if focused else "false"}" bounds="[120,151][1034,260]" />'
        )
        return _hierarchy(node + SEARCH_BUTTON)

    class FakeAdb:
        def __init__(self, states):
            self.states = list(states)
            self.calls = []

        def shell(self, *args):
            self.calls.append(args)
            return ""

        def dump_ui(self):
            if len(self.states) > 1:
                return self.states.pop(0)
            return self.states[0]

    class FakePaster:
        def __init__(self):
            self.pasted = []

        def paste(self, text: str):
            self.pasted.append(text)

    def test_type_goods_url_pastes_without_input_text(self):
        url = "https://mobile.yangkeduo.com/goods.html?goods_id=1036716899861"
        adb = self.FakeAdb([self._edit_xml("旧内容"), self._edit_xml(url)])
        paster = self.FakePaster()
        field = pdd.type_goods_url(adb, url, paster=paster)
        self.assertEqual(field.text, url)
        self.assertEqual(paster.pasted, [url])
        self.assertIn(("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A"), adb.calls)
        self.assertIn(("input", "keyevent", "KEYCODE_DEL"), adb.calls)
        self.assertFalse(any(call[:2] == ("input", "text") for call in adb.calls))

    def test_type_goods_url_falls_back_to_per_char_delete_and_repastes(self):
        url = "https://mobile.yangkeduo.com/goods.html?goods_id=991759644807"
        adb = self.FakeAdb(
            [
                self._edit_xml("旧内容"),
                self._edit_xml("旧内容" + url),
                self._edit_xml(url),
            ]
        )
        paster = self.FakePaster()
        field = pdd.type_goods_url(adb, url, paster=paster)
        self.assertEqual(field.text, url)
        self.assertEqual(paster.pasted, [url, url])
        self.assertIn(("input", "keyevent", "KEYCODE_MOVE_END"), adb.calls)
        delete_calls = [call for call in adb.calls if call[:2] == ("input", "keyevent") and "KEYCODE_DEL" in call[2:]]
        self.assertTrue(any(len(call) > 4 for call in delete_calls))
        self.assertFalse(any(call[:2] == ("input", "text") for call in adb.calls))

    def test_type_goods_url_reports_mismatch_and_does_not_use_input_text(self):
        url = "https://mobile.yangkeduo.com/goods.html?goods_id=991759644807"
        adb = self.FakeAdb(
            [
                self._edit_xml("旧内容"),
                self._edit_xml("被输入法改写"),
                self._edit_xml("仍被改写"),
            ]
        )
        paster = self.FakePaster()
        with self.assertRaisesRegex(pdd.AutomationError, "无法把商品链接粘贴"):
            pdd.type_goods_url(adb, url, paster=paster)
        self.assertEqual(paster.pasted, [url, url])
        self.assertFalse(any(call[:2] == ("input", "text") for call in adb.calls))

    def test_clipboard_paster_lifecycle_and_paste_flag(self):
        created = []

        class FakeWatch:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.started = False
                self.stop_count = 0
                self.clipboard_calls = []
                created.append(self)

            def start(self):
                self.started = True

            def set_clipboard(self, text: str, *, paste: bool = False):
                self.clipboard_calls.append((text, paste))

            def stop(self):
                self.stop_count += 1

        with mock.patch.object(pdd, "_load_clipboard_watch_class", return_value=FakeWatch):
            paster = pdd.ClipboardPaster(serial="serial-demo", adb_path="/fake/adb")
            paster.start()
            paster.paste("https://example.test/goods")
            paster.stop()
            paster.stop()
        self.assertEqual(len(created), 1)
        watch = created[0]
        self.assertEqual(watch.kwargs["identifier"], "serial-demo")
        self.assertEqual(watch.kwargs["adb_path"], "/fake/adb")
        self.assertEqual(watch.kwargs["session_id"], "pdd-ocr")
        self.assertTrue(callable(watch.kwargs["log"]))
        self.assertTrue(watch.started)
        self.assertEqual(watch.clipboard_calls, [("https://example.test/goods", True)])
        self.assertEqual(watch.stop_count, 1)

    def test_clipboard_paster_wraps_start_and_paste_errors(self):
        class FailingStartWatch:
            def __init__(self, **kwargs):
                pass

            def start(self):
                raise RuntimeError("scrcpy-server.jar 不存在")

            def stop(self):
                pass

        with mock.patch.object(pdd, "_load_clipboard_watch_class", return_value=FailingStartWatch):
            paster = pdd.ClipboardPaster(serial="serial-demo", adb_path="/fake/adb")
            with self.assertRaisesRegex(pdd.AutomationError, "无法启动 Android 剪贴板通道"):
                paster.start()
            with self.assertRaisesRegex(pdd.AutomationError, "尚未启动"):
                paster.paste("x")

        class FailingPasteWatch:
            def __init__(self, **kwargs):
                pass

            def start(self):
                pass

            def set_clipboard(self, text: str, *, paste: bool = False):
                raise RuntimeError("手机拒绝写入剪贴板")

            def stop(self):
                pass

        with mock.patch.object(pdd, "_load_clipboard_watch_class", return_value=FailingPasteWatch):
            paster = pdd.ClipboardPaster(serial="serial-demo", adb_path="/fake/adb")
            paster.start()
            with self.assertRaisesRegex(pdd.AutomationError, "无法通过剪贴板粘贴"):
                paster.paste("x")
            paster.stop()

    def test_find_app_python_dir_discovers_packaged_and_dev_layouts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "examples" / "automation" / "pdd_goods_ocr_search.py"
            script.parent.mkdir(parents=True)
            script.write_text("", encoding="utf-8")
            packaged = root / "python"
            packaged.mkdir()
            (packaged / "android_clipboard_watch.py").write_text("", encoding="utf-8")
            self.assertEqual(pdd.find_app_python_dir(script_file=script, env={}), packaged.resolve())

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "examples" / "automation" / "pdd_goods_ocr_search.py"
            script.parent.mkdir(parents=True)
            script.write_text("", encoding="utf-8")
            dev = root / "desktop" / "python"
            dev.mkdir(parents=True)
            (dev / "android_clipboard_watch.py").write_text("", encoding="utf-8")
            self.assertEqual(pdd.find_app_python_dir(script_file=script, env={}), dev.resolve())

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            script = root / "examples" / "automation" / "pdd_goods_ocr_search.py"
            script.parent.mkdir(parents=True)
            script.write_text("", encoding="utf-8")
            extra = root / "custom-python"
            extra.mkdir()
            (extra / "android_clipboard_watch.py").write_text("", encoding="utf-8")
            self.assertEqual(
                pdd.find_app_python_dir(script_file=script, env={"PHONE_MEDIA_PYTHON_DIR": str(extra)}),
                extra.resolve(),
            )
            self.assertIsNone(pdd.find_app_python_dir(script_file=script, env={}))

    def test_script_no_longer_contains_ocr_warmup_step(self):
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertNotIn("OCR_WARMUP_TIMEOUT", source)
        self.assertNotIn("正在预热 OCR", source)
        self.assertNotIn("OCR 预热完成", source)


class NextStepTests(unittest.TestCase):
    def test_control_mode_prints_marker_and_waits_for_stdin_signal(self):
        stdin = io.StringIO("next\n")
        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={"PHONE_MEDIA_AUTOMATION_CONTROL": "1"}, stdin=stdin, stdout=stdout)
        stepper.wait("输入第 1 个商品链接并点击搜索")
        self.assertEqual(
            stdout.getvalue().splitlines(),
            ["等待下一步：输入第 1 个商品链接并点击搜索", "@@PMD_NEXT@@"],
        )
        self.assertEqual(stepper.count, 1)
        self.assertEqual(stdin.tell(), len("next\n"))

    def test_control_mode_eof_raises_automation_error(self):
        stepper = pdd.NextStepper(env={"PHONE_MEDIA_AUTOMATION_CONTROL": "1"}, stdin=io.StringIO(""), stdout=io.StringIO())
        with self.assertRaises(pdd.AutomationError):
            stepper.wait("输入第 1 个商品链接并点击搜索")

    def test_non_tty_manual_mode_auto_advances_without_output(self):
        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=stdout)
        stepper.wait("输入第 1 个商品链接并点击搜索")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stepper.count, 1)

    def test_tty_manual_mode_waits_for_enter(self):
        class FakeTty:
            def __init__(self, text: str) -> None:
                self._stream = io.StringIO(text)

            def isatty(self) -> bool:
                return True

            def readline(self) -> str:
                return self._stream.readline()

        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={}, stdin=FakeTty("\n"), stdout=stdout)
        stepper.wait("输入第 1 个商品链接并点击搜索")
        self.assertIn("等待下一步：输入第 1 个商品链接并点击搜索（按 Enter 继续）", stdout.getvalue())

    def test_signal_marker_constant_and_gates(self):
        self.assertEqual(pdd.NEXT_SIGNAL_MARKER, "@@PMD_NEXT@@")
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("PHONE_MEDIA_AUTOMATION_CONTROL", source)
        self.assertIn("stepper.wait(\"检查手机是否停在拼多多搜索页（顶部搜索输入框可见）\")", source)
        self.assertIn("stepper.wait(\"返回搜索页并结束\")", source)
        self.assertGreaterEqual(source.count(".wait("), 4)


class ToolLocationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "posix", "仅验证 POSIX 可执行权限")
    def test_phone_media_ocr_environment_override(self):
        with tempfile.TemporaryDirectory() as temporary:
            helper = Path(temporary) / "fake-pmd-ocr"
            helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            helper.chmod(helper.stat().st_mode | stat.S_IXUSR)
            found = pdd.find_ocr_helper({"PHONE_MEDIA_OCR": str(helper)})
        self.assertEqual(found, str(helper.resolve()))


if __name__ == "__main__":
    unittest.main()
