"""拼多多多语言历史浏览示例脚本的单元测试（不访问真实设备）。"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = PROJECT_ROOT / "examples" / "automation" / "pdd_multilang_history_visit.py"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import automation_backend  # noqa: E402


def _load_script():
    name = "pdd_multilang_history_visit"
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


def _node(
    text: str = "",
    desc: str = "",
    bounds: str = "[0,0][1,1]",
    clickable: bool = False,
    cls: str = "android.widget.TextView",
) -> str:
    return (
        f'<node text="{text}" class="{cls}" package="com.xunmeng.pinduoduo" '
        f'content-desc="{desc}" clickable="{str(clickable).lower()}" bounds="{bounds}" />'
    )


def _hierarchy(*nodes: str) -> str:
    return (
        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
        '<hierarchy rotation="0">'
        '<node index="0" text="" class="android.widget.FrameLayout" '
        'package="com.xunmeng.pinduoduo" content-desc="" clickable="false" '
        'bounds="[0,0][1200,2670]">'
        + "".join(nodes)
        + "</node></hierarchy>"
    )


def _history_tabs(top: int = 260, bottom: int = 374) -> list[str]:
    return [
        _node("商品", bounds=f"[229,{top}][315,{bottom}]", clickable=True, cls="android.widget.ViewGroup"),
        _node("商品视频", bounds=f"[419,{top}][591,{bottom}]", clickable=True, cls="android.widget.ViewGroup"),
        _node("店铺", bounds=f"[695,{top}][781,{bottom}]", clickable=True, cls="android.widget.ViewGroup"),
        _node("直播", bounds=f"[886,{top}][972,{bottom}]", clickable=True, cls="android.widget.ViewGroup"),
    ]


class _FakeTty:
    def __init__(self, text: str) -> None:
        self._stream = io.StringIO(text)

    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return self._stream.readline()


class NextStepperTests(unittest.TestCase):
    def test_control_mode_prints_marker_and_waits_for_stdin_signal(self):
        stdin = io.StringIO("next\n")
        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={"PHONE_MEDIA_AUTOMATION_CONTROL": "1"}, stdin=stdin, stdout=stdout)
        stepper.wait("打开历史浏览")
        self.assertEqual(
            stdout.getvalue().splitlines(),
            ["等待下一步：打开历史浏览", "@@PMD_NEXT@@"],
        )
        self.assertEqual(stepper.count, 1)
        self.assertEqual(stdin.tell(), len("next\n"))

    def test_control_mode_eof_raises_automation_error(self):
        stepper = pdd.NextStepper(env={"PHONE_MEDIA_AUTOMATION_CONTROL": "1"}, stdin=io.StringIO(""), stdout=io.StringIO())
        with self.assertRaises(pdd.AutomationError):
            stepper.wait("打开历史浏览")

    def test_non_tty_manual_mode_auto_advances_without_output(self):
        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=stdout)
        stepper.wait("打开历史浏览")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(stepper.count, 1)

    def test_tty_manual_mode_waits_for_enter(self):
        stdout = io.StringIO()
        stepper = pdd.NextStepper(env={}, stdin=_FakeTty("\n"), stdout=stdout)
        stepper.wait("打开历史浏览")
        self.assertIn("等待下一步：打开历史浏览（按 Enter 继续）", stdout.getvalue())

    def test_signal_marker_matches_automation_backend(self):
        self.assertEqual(pdd.NEXT_SIGNAL_MARKER, automation_backend.NEXT_SIGNAL_MARKER)
        self.assertEqual(pdd.NEXT_SIGNAL_MARKER, "@@PMD_NEXT@@")
        self.assertEqual(pdd.NEXT_SIGNAL_COMMAND, automation_backend.NEXT_SIGNAL_COMMAND)


class PageClassificationTests(unittest.TestCase):
    def test_history_page_without_featured_cards(self):
        xml = _hierarchy(
            *_history_tabs(),
            _node("历史浏览", bounds="[502,134][698,260]"),
            _node(bounds="[0,474][1200,840]", clickable=True, cls="android.widget.ViewGroup"),
            _node("去拼单", bounds="[1000,737][1166,811]", clickable=True),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "history")
        row = pdd.first_history_row(screen)
        self.assertIsNotNone(row)
        self.assertEqual(row.bounds, (0, 474, 1200, 840))

    def test_history_page_with_featured_cards_selects_first_list_row(self):
        xml = _hierarchy(
            *_history_tabs(),
            _node("历史浏览", bounds="[502,134][698,260]"),
            _node(bounds="[23,485][343,842]", clickable=True, cls="android.widget.ViewGroup"),
            _node(bounds="[343,485][663,842]", clickable=True, cls="android.widget.ViewGroup"),
            _node(bounds="[0,982][1200,1348]", clickable=True, cls="android.widget.ViewGroup"),
            _node("去拼单", bounds="[1000,1245][1166,1319]", clickable=True),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "history")
        row = pdd.first_history_row(screen)
        self.assertIsNotNone(row)
        self.assertEqual(row.bounds, (0, 982, 1200, 1348))

    def test_home_with_wide_cards_is_not_history(self):
        xml = _hierarchy(
            _node("All", bounds="[11,277][126,389]", clickable=True, cls="android.widget.TextView"),
            _node("Home Appliances", bounds="[126,277][336,389]", clickable=True, cls="android.widget.TextView"),
            _node("Food &amp; Grocery", bounds="[336,277][719,389]", clickable=True, cls="android.widget.TextView"),
            _node(bounds="[0,849][1200,1129]", clickable=True, cls="android.widget.ViewGroup"),
            _node(desc="Home", bounds="[0,2473][240,2613]", clickable=True, cls="android.widget.RelativeLayout"),
            _node(desc="You", bounds="[960,2473][1200,2613]", clickable=True, cls="android.widget.RelativeLayout"),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "home")
        self.assertFalse(pdd.is_history_page(screen))
        self.assertEqual(pdd.detect_ui_language(screen), "en")

    def test_profile_language_detection_for_all_locales(self):
        cases = [
            ("设置", "历史浏览", "zh"),
            ("Settings", "History", "en"),
            ("การตั้งค่า", "ประวัติ", "th"),
            ("Тохиргоо", "Түүх", "mn"),
        ]
        for settings_label, history_label, expected in cases:
            xml = _hierarchy(
                _node(settings_label, bounds="[995,173][1166,259]", clickable=True, cls="android.widget.ViewGroup"),
                _node(history_label, bounds="[720,739][960,907]", clickable=True, cls="android.widget.ViewGroup"),
            )
            screen = pdd.parse_screen(xml)
            self.assertEqual(screen.state, "profile", settings_label)
            self.assertEqual(pdd.detect_ui_language(screen), expected, settings_label)

    def test_settings_page_is_not_region_or_profile(self):
        xml = _hierarchy(
            _node(desc="返回", bounds="[14,136][134,258]"),
            _node("设置", bounds="[314,162][886,231]"),
            _node("国家与地区/语言/币种", bounds="[114,1097][595,1163]"),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "settings")
        self.assertFalse(pdd.is_region_page(screen))

    def test_region_page_values_for_thai_english_and_chinese(self):
        thai = pdd.parse_screen(
            _hierarchy(
                _node("ตกลง", bounds="[37,1031][1162,1179]"),
                _node("ประเทศ/ภูมิภาคลาว", bounds="[37,288][1200,471]"),
                _node("ภาษาภาษาไทย", bounds="[37,468][1200,651]"),
            )
        )
        self.assertEqual(thai.state, "region")
        values = pdd.read_region_values(thai)
        self.assertEqual(values.country, "laos")
        self.assertEqual(values.language, "th")
        self.assertEqual(values.confirm_label, "ตกลง")
        english = pdd.parse_screen(
            _hierarchy(
                _node("OK", bounds="[37,1031][1162,1179]"),
                _node("Country/RegionLaos", bounds="[37,288][1200,471]"),
                _node("LanguageEnglish", bounds="[37,468][1200,651]"),
            )
        )
        values = pdd.read_region_values(english)
        self.assertEqual(values.country, "laos")
        self.assertEqual(values.language, "en")
        chinese = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区蒙古", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        values = pdd.read_region_values(chinese)
        self.assertEqual(values.country, "mongolia")
        self.assertEqual(values.language, "zh")
        self.assertEqual(values.confirm_label, "确定")
        self.assertEqual(pdd.region_row_center(chinese, "country"), (618, 379))
        self.assertEqual(pdd.region_row_center(chinese, "language"), (618, 559))

    def test_product_page_hero_title(self):
        title = "【小米】盒子5 智能网络电视机顶盒"
        xml = _hierarchy(
            _node(desc=title, bounds="[0,0][1200,1200]", clickable=True, cls="android.widget.ImageView"),
            _node("1/4", bounds="[1096,1106][1174,1166]"),
            _node("发起拼单", bounds="[965,2339][1159,2425]", clickable=True),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "product")
        hero = pdd.find_product_hero(screen)
        self.assertIsNotNone(hero)
        self.assertEqual(hero[0], title)

    def test_picker_ratio_tables_cover_targets(self):
        self.assertEqual(pdd.LANGUAGE_OPTION_Y_RATIO["zh"], 0.616)
        self.assertEqual(pdd.LANGUAGE_OPTION_Y_RATIO["en"], 0.670)
        self.assertEqual(pdd.LANGUAGE_OPTION_Y_RATIO["th"], 0.721)
        self.assertEqual(pdd.LANGUAGE_OPTION_Y_RATIO["mn"], 0.721)
        self.assertEqual(pdd.COUNTRY_OPTION_Y_RATIO["laos"], 0.7022)
        self.assertEqual(pdd.COUNTRY_OPTION_Y_RATIO["mongolia"], 0.8052)
        self.assertIn("ภาษาไทย", pdd.LANGUAGE_LABEL_TOKENS["th"])
        self.assertNotIn("ภาษาลาว", pdd.LANGUAGE_LABEL_TOKENS["th"])
        self.assertIn("Монгол", pdd.LANGUAGE_LABEL_TOKENS["mn"])


class EntrypointTests(unittest.TestCase):
    def test_main_rejects_non_android_platform(self):
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"PHONE_DEVICE_PLATFORM": "iphone"}, clear=False), redirect_stderr(stderr), redirect_stdout(io.StringIO()):
            code = pdd.main([])
        self.assertEqual(code, 2)
        self.assertIn("仅支持 Android", stderr.getvalue())

    def test_main_reports_missing_adb(self):
        stderr = io.StringIO()
        with mock.patch.dict(os.environ, {"PHONE_DEVICE_PLATFORM": "android"}, clear=False), mock.patch.object(pdd, "find_adb", return_value=None), redirect_stderr(stderr), redirect_stdout(io.StringIO()):
            code = pdd.main([])
        self.assertEqual(code, 1)
        self.assertIn("未找到 adb", stderr.getvalue())

    def test_scripts_include_next_step_gate(self):
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertIn("PHONE_MEDIA_AUTOMATION_CONTROL", source)
        self.assertIn("NEXT_SIGNAL_MARKER", source)
        self.assertIn("等待下一步", source)
        self.assertGreaterEqual(source.count(".stepper.wait("), 15)


if __name__ == "__main__":
    unittest.main()
