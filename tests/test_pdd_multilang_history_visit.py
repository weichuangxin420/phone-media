"""拼多多多语言历史浏览示例脚本的单元测试（不访问真实设备）。"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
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

    def test_home_with_search_bar_camera_and_promo_cards_is_not_profile(self):
        xml = _hierarchy(
            _node(bounds="[0,134][1200,277]", clickable=True, cls="android.widget.ViewGroup"),
            _node(desc="拍照搜索", bounds="[1069,174][1200,236]", clickable=True, cls="android.widget.ImageView"),
            _node(bounds="[240,849][480,1129]", clickable=True, cls="android.widget.ViewGroup"),
            _node(bounds="[480,849][720,1129]", clickable=True, cls="android.widget.ViewGroup"),
            _node(bounds="[720,849][960,1129]", clickable=True, cls="android.widget.ViewGroup"),
            _node(bounds="[960,849][1200,1129]", clickable=True, cls="android.widget.ViewGroup"),
            _node(desc="首页", bounds="[0,2473][240,2613]", clickable=True, cls="android.widget.RelativeLayout"),
            _node(desc="个人中心", bounds="[960,2473][1200,2613]", clickable=True, cls="android.widget.RelativeLayout"),
        )
        screen = pdd.parse_screen(xml)
        self.assertEqual(screen.state, "home")
        self.assertFalse(pdd.is_profile_page(screen))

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

    def test_region_page_reads_malay_japanese_and_lao_language_labels(self):
        cases = [
            ("马来西亚", "Bahasa Melayu", "ms"),
            ("日本", "日本語", "ja"),
            ("老挝", "ພາສາລາວ", "lo"),
        ]
        for country, language, expected in cases:
            screen = pdd.parse_screen(
                _hierarchy(
                    _node("OK", bounds="[37,979][1162,1128]"),
                    _node(f"国家/地区{country}", bounds="[37,288][1200,471]"),
                    _node(f"语言{language}", bounds="[37,468][1200,651]"),
                )
            )
            self.assertEqual(screen.state, "region", language)
            values = pdd.read_region_values(screen)
            self.assertEqual(values.language, expected, language)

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
        self.assertNotIn("ພາສາລາວ", pdd.LANGUAGE_LABEL_TOKENS["th"])
        self.assertNotIn("ภาษาลาว", pdd.LANGUAGE_LABEL_TOKENS["th"])
        self.assertEqual(pdd.LANGUAGE_LABEL_TOKENS["lo"], "ພາສາລາວ")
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
        # 精简后只保留每个目标跳转到商详前的一次"下一步"等待。
        self.assertEqual(source.count(".stepper.wait("), 1)
        self.assertIn('self.stepper.wait(f"打开历史浏览第一个商品（{target.display_name}）")', source)


class ArbitraryTargetsAndOcrTests(unittest.TestCase):
    def test_parse_targets_default_and_custom_formats(self):
        defaults = pdd.parse_targets(None)
        self.assertEqual([t.language_code for t in defaults], ["zh", "en", "ms", "ja", "ru", "th", "mn", "lo"])
        self.assertEqual([t.country for t in defaults], [None, None, "马来西亚", "日本", "哈萨克斯坦", "泰国", "蒙古", "老挝"])
        self.assertEqual([t.language for t in defaults], ["中文", "English", "Bahasa Melayu", "日本語", "Русский", "ภาษาไทย", "Монгол", "ພາສາລາວ"])
        self.assertEqual([t.display_name for t in defaults], [
            "中文",
            "English",
            "马来西亚 / 马来语（Bahasa Melayu）",
            "日本 / 日语（日本語）",
            "哈萨克斯坦 / 俄语（Русский）",
            "泰国 / 泰语（ภาษาไทย）",
            "蒙古 / 蒙古语（Монгол）",
            "老挝 / 老挝语（ພາສາລາວ）",
        ])

        custom = pdd.parse_targets("哈萨克斯坦:Русский，越南/Tiếng Việt\n日本：日语; English、新加坡")
        self.assertEqual(len(custom), 5)
        self.assertEqual((custom[0].country, custom[0].language), ("哈萨克斯坦", "Русский"))
        self.assertEqual((custom[1].country, custom[1].language), ("越南", "Tiếng Việt"))
        self.assertEqual((custom[2].country, custom[2].language), ("日本", "日本語"))
        self.assertEqual((custom[3].country, custom[3].language), (None, "English"))
        self.assertEqual((custom[4].country, custom[4].language), ("新加坡", None))

        aliases = pdd.parse_targets("蒙古语, 中文, 哈萨克语")
        self.assertEqual([(t.country, t.language) for t in aliases], [("蒙古", "Монгол"), (None, "中文"), ("哈萨克斯坦", "Қазақша")])

    def test_parse_targets_supports_shorthand_eight_language_order(self):
        short = pdd.parse_targets("中、英、马来语、日语、俄语、泰语、蒙古语、老挝语")
        defaults = pdd.parse_targets(None)
        self.assertEqual([t.language_code for t in short], [t.language_code for t in defaults])
        self.assertEqual([t.country for t in short], [t.country for t in defaults])
        self.assertEqual([t.language_code for t in short], ["zh", "en", "ms", "ja", "ru", "th", "mn", "lo"])

    def test_resolve_targets_default_order_and_precedence(self):
        targets, source = pdd.resolve_targets(None, {})
        self.assertEqual(
            [t.language_code for t in targets],
            ["zh", "en", "ms", "ja", "ru", "th", "mn", "lo"],
        )
        self.assertEqual(source, "默认列表（中文 → 英语 → 马来语 → 日语 → 俄语 → 泰语 → 蒙古语 → 老挝语）")

        env_targets, env_source = pdd.resolve_targets(None, {"PDD_MULTILANG_TARGETS": "日语, 中文"})
        self.assertEqual([t.language_code for t in env_targets], ["ja", "zh"])
        self.assertEqual(env_source, "环境变量 PDD_MULTILANG_TARGETS")

        cli_targets, cli_source = pdd.resolve_targets("泰语, 英语", {"PDD_MULTILANG_TARGETS": "日语"})
        self.assertEqual([t.language_code for t in cli_targets], ["th", "en"])
        self.assertEqual(cli_source, "命令行参数 --targets")

    def test_parse_targets_rejects_invalid_pairs(self):
        for bad in (":日语", "日本:", "日本/"):
            with self.assertRaises(pdd.InputError):
                pdd.parse_targets(bad)

    def test_traditional_chinese_does_not_match_simplified_chinese(self):
        self.assertFalse(pdd._text_matches_aliases("语言繁體中文", ("中文",)))
        self.assertTrue(pdd._text_matches_aliases("语言中文", ("中文",)))
        self.assertTrue(pdd._text_matches_aliases("语言繁體中文", ("繁體中文",)))

    def test_language_independent_geometry_for_unseen_language(self):
        # 构造一个完全不在字典里的假想语言界面，验证几何识别仍能走通。
        profile = pdd.parse_screen(
            _hierarchy(
                _node(desc="头像图片", bounds="[37,151][168,282]", clickable=True, cls="android.widget.ImageView"),
                _node(bounds="[889,173][1166,259]", clickable=True, cls="android.widget.ViewGroup"),
                _node("XSet", bounds="[969,193][1143,238]"),
                _node(bounds="[0,739][240,907]", clickable=True, cls="android.widget.ViewGroup"),
                _node(bounds="[240,739][480,907]", clickable=True, cls="android.widget.ViewGroup"),
                _node(bounds="[480,739][720,907]", clickable=True, cls="android.widget.ViewGroup"),
                _node(bounds="[720,739][960,907]", clickable=True, cls="android.widget.ViewGroup"),
                _node(bounds="[960,739][1200,907]", clickable=True, cls="android.widget.ViewGroup"),
            )
        )
        self.assertEqual(profile.state, "profile")
        self.assertEqual(pdd.find_profile_settings_button(profile).bounds, (889, 173, 1166, 259))
        self.assertEqual(pdd.find_profile_history_entry(profile).bounds, (720, 739, 960, 907))

        settings = pdd.parse_screen(
            _hierarchy(
                _node("XSettingsTitle", bounds="[314,162][886,231]"),
                _node("Row1", bounds="[114,320][400,386]"),
                _node("Row2", bounds="[114,472][400,538]"),
                _node("Row3", bounds="[114,641][400,707]"),
                _node("Row4", bounds="[114,793][400,859]"),
                _node("Row5", bounds="[114,945][400,1011]"),
                _node("XRegionRow", bounds="[114,1097][720,1163]"),
            )
        )
        self.assertEqual(settings.state, "settings")
        self.assertEqual(pdd.find_settings_region_entry(settings).text, "XRegionRow")

        region = pdd.parse_screen(
            _hierarchy(
                _node("XCountry Foo", bounds="[37,288][1200,471]"),
                _node("XLang Bar", bounds="[37,468][1200,651]"),
                _node("XConfirm", bounds="[37,979][1162,1128]"),
            )
        )
        self.assertEqual(region.state, "region")
        self.assertEqual(pdd.find_region_confirm(region).text, "XConfirm")

    def test_sheet_ocr_matching_prefers_exact_and_filters_bounds(self):
        items = [
            pdd.OcrItem("中国", 1.0, 40, 200, 100, 50),  # 顶部标题外，必须忽略
            pdd.OcrItem("中国香港", 1.0, 40, 1100, 180, 50),
            pdd.OcrItem("蒙古", 1.0, 40, 1740, 100, 50),
            pdd.OcrItem("内蒙古", 1.0, 40, 1880, 150, 50),
            pdd.OcrItem("蒙古", 1.0, 1050, 1740, 100, 50),  # 右侧图标区忽略
        ]
        self.assertIsNone(pdd.find_sheet_ocr_hit(items, ("中国",), 1200, 2670))
        hit = pdd.find_sheet_ocr_hit(items, ("蒙古",), 1200, 2670)
        self.assertIsNotNone(hit)
        self.assertEqual((hit.x, hit.cy), (40, 1765))

        lang_items = [
            pdd.OcrItem("中文", 1.0, 40, 1661, 100, 54),
            pdd.OcrItem("English", 1.0, 40, 1806, 160, 55),
        ]
        self.assertEqual(pdd.measure_language_sheet_rows(lang_items, 1200, 2670), (1688, 1833, 145))

    def test_select_country_scrolls_and_verifies_xml(self):
        region_zh = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区蒙古", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        region_kz = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区哈萨克斯坦", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        # 初始读取 + 点击后回读；弹层复用缓存坐标不再多读一次。
        screens = [region_zh, region_kz]
        ocr_pages = [
            [pdd.OcrItem("中国香港", 1.0, 40, 1100, 180, 50)],
            [pdd.OcrItem("哈萨克斯坦", 1.0, 40, 1960, 240, 54)],
        ]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("哈萨克斯坦:Русский")[0]
        with (
            mock.patch.object(runner, "_dump_screen", side_effect=screens),
            mock.patch.object(runner, "_ocr_current_sheet", side_effect=ocr_pages),
            mock.patch.object(pdd.time, "sleep"),
        ):
            values = runner.select_country_in_chinese(target)
        self.assertIn("哈萨克斯坦", values.country_text)
        adb.swipe.assert_called_once()
        adb.tap.assert_any_call(160, 1987)

    def test_select_language_dynamic_row_pitch_probes_cyrillic_and_local(self):
        region_zh = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区哈萨克斯坦", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        region_ru = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区哈萨克斯坦", bounds="[37,288][1200,471]"),
                _node("语言Русский", bounds="[37,468][1200,651]"),
            )
        )
        lang_sheet = [
            pdd.OcrItem("中文", 1.0, 40, 1661, 100, 54),
            pdd.OcrItem("English", 1.0, 40, 1806, 160, 55),
            pdd.OcrItem("PYCCKVi", 0.5, 40, 1944, 180, 52),
        ]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("哈萨克斯坦:Русский")[0]
        with (
            mock.patch.object(runner, "_dump_screen", side_effect=[region_zh, region_ru]),
            mock.patch.object(runner, "_ocr_current_sheet", return_value=lang_sheet),
            mock.patch.object(pdd.time, "sleep"),
        ):
            values = runner.select_language_for_target(target)
        self.assertIn("Русский", values.language_text)
        # 动态测得 y_en=1833, step=145 -> 第 3 行探测 y=1978
        adb.tap.assert_any_call(600, 1978)

    def test_runner_skips_chinese_history_when_not_in_targets(self):
        targets = pdd.parse_targets("蒙古:Монгол")
        adb = mock.Mock()
        runner = pdd.MultilangRunner(
            adb,
            pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()),
            targets=targets,
            ocr_helper="/fake/pmd-ocr",
        )
        fake_profile = object()
        visited: list[str] = []
        with (
            mock.patch.object(runner, "go_profile", return_value=fake_profile),
            mock.patch.object(runner, "_switch_to_target", return_value=False) as switch_mock,
            mock.patch.object(
                runner,
                "_visit_history_first_product",
                side_effect=lambda t, start_on_profile: (visited.append(t.display_name), "商品A")[1],
            ),
        ):
            results = runner.run()
        self.assertEqual(visited, ["蒙古 / 蒙古语（Монгол）"])
        self.assertEqual(results, {"蒙古:Монгол": "商品A"})
        switch_mock.assert_called_once_with(targets[0], fake_profile)

    def test_subprocess_calls_pass_devnull_stdin(self):
        source = SCRIPT_PATH.read_text(encoding="utf-8")
        # 4 处 subprocess.run 都必须显式传 stdin=subprocess.DEVNULL，避免偷吃步进信号。
        self.assertEqual(source.count("subprocess.run("), 4)
        self.assertEqual(source.count("stdin=subprocess.DEVNULL"), 4)

    def test_indonesian_default_country_and_symmetric_alias_blocking(self):
        id_targets = pdd.parse_targets("印尼语, id")
        self.assertEqual([(t.country, t.language_code) for t in id_targets], [("印度尼西亚", "id"), ("印度尼西亚", "id")])

        self.assertFalse(pdd._text_matches_aliases("国家/地区中国香港", ("中国",)))
        self.assertFalse(pdd._text_matches_aliases("国家/地区中国澳门", ("中国",)))
        self.assertFalse(pdd._text_matches_aliases("国家/地区中国台湾", ("中国",)))
        self.assertTrue(pdd._text_matches_aliases("国家/地区中国", ("中国",)))
        self.assertFalse(pdd._text_matches_aliases("国家/地区内蒙古", ("蒙古",)))
        self.assertTrue(pdd._text_matches_aliases("国家/地区蒙古", ("蒙古",)))

        items = [
            pdd.OcrItem("繁體中文", 1.0, 40, 1660, 160, 50),
            pdd.OcrItem("中文(简体)", 1.0, 40, 1800, 160, 50),
        ]
        hit = pdd.find_sheet_ocr_hit(items, ("中文",), 1200, 2670)
        self.assertIsNotNone(hit)
        self.assertEqual(hit.text, "中文(简体)")

    def test_select_language_reopens_after_failed_direct_hit_and_probes_row4(self):
        region_ru = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区哈萨克斯坦", bounds="[37,288][1200,471]"),
                _node("语言Русский", bounds="[37,468][1200,651]"),
            )
        )
        region_kk = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区哈萨克斯坦", bounds="[37,288][1200,471]"),
                _node("语言Қазақша", bounds="[37,468][1200,651]"),
            )
        )
        # OCR 误命中第 3 行后回读仍为 Русский（非 Қазақша），第 1 次探测需重开弹层；
        # 即使当前默认已在第 3 行，也必须继续探测第 4 行并选中 Қазақша。
        lang_sheet = [
            pdd.OcrItem("中文", 1.0, 40, 1661, 100, 54),
            pdd.OcrItem("English", 1.0, 40, 1806, 160, 55),
            pdd.OcrItem("Қазақша", 0.7, 40, 1944, 180, 52),
        ]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("哈萨克斯坦:Қазақша")[0]
        with (
            mock.patch.object(runner, "_open_picker_sheet") as open_mock,
            mock.patch.object(runner, "_dump_screen", side_effect=[region_ru, region_ru, region_ru, region_kk]),
            mock.patch.object(runner, "_ocr_current_sheet", return_value=lang_sheet),
            mock.patch.object(pdd.time, "sleep"),
        ):
            values = runner.select_language_for_target(target)
        self.assertIn("Қазақша", values.language_text)
        # 初始打开 1 次 + direct_hit 关闭后第 3 行重开 1 次 + 第 4 行重开 1 次
        self.assertEqual(open_mock.call_count, 3)
        adb.tap.assert_any_call(600, 2123)

    def test_select_language_closes_sheet_when_probe_y_out_of_bounds(self):
        region_zh = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区日本", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        lang_sheet = [
            pdd.OcrItem("中文", 1.0, 40, 2400, 100, 54),
            pdd.OcrItem("English", 1.0, 40, 2540, 160, 55),
        ]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("日本:日本語")[0]
        with (
            mock.patch.object(runner, "_open_picker_sheet"),
            mock.patch.object(runner, "_dump_screen", return_value=region_zh),
            mock.patch.object(runner, "_ocr_current_sheet", return_value=lang_sheet),
            mock.patch.object(pdd.time, "sleep"),
        ):
            with self.assertRaises(pdd.AutomationError):
                runner.select_language_for_target(target)
        adb.keyevent.assert_called_once_with("KEYCODE_BACK")

    def test_select_language_probes_fourth_row_for_lao_under_laos(self):
        region_zh = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区老挝", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        region_th = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("ประเทศ/ภูมิภาคลาว", bounds="[37,288][1200,471]"),
                _node("ภาษาไทย", bounds="[37,468][1200,651]"),
            )
        )
        region_lo = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("ประเทศ/ภูมิภาคลาว", bounds="[37,288][1200,471]"),
                _node("ພາສາລາວ", bounds="[37,468][1200,651]"),
            )
        )
        lang_sheet = [
            pdd.OcrItem("中文", 1.0, 40, 1661, 100, 54),
            pdd.OcrItem("English", 1.0, 40, 1806, 160, 55),
        ]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("老挝语")[0]
        with (
            mock.patch.object(runner, "_open_picker_sheet") as open_mock,
            mock.patch.object(runner, "_dump_screen", side_effect=[region_zh, region_th, region_lo]),
            mock.patch.object(runner, "_ocr_current_sheet", return_value=lang_sheet),
            mock.patch.object(pdd.time, "sleep"),
        ):
            values = runner.select_language_for_target(target)
        self.assertIn("ພາສາລາວ", values.language_text)
        self.assertEqual((target.country, target.language_code), ("老挝", "lo"))
        self.assertEqual(open_mock.call_count, 2)
        # 第 3 行是 ภาษาไทย（泰语），第 4 行才是 ພາສາລາວ（老挝语，老挝文）
        adb.tap.assert_any_call(600, 1978)
        adb.tap.assert_any_call(600, 2123)

    def test_select_country_scrolls_up_when_down_reaches_end(self):
        region_ru = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区蒙古", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        region_la = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区老挝", bounds="[37,288][1200,471]"),
                _node("语言中文", bounds="[37,468][1200,651]"),
            )
        )
        end_page = [pdd.OcrItem("越南", 1.0, 40, 1800, 120, 50)]
        mid_page = [pdd.OcrItem("泰国", 1.0, 40, 1700, 120, 50)]
        found_page = [pdd.OcrItem("老挝", 1.0, 40, 1600, 120, 50)]
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        runner.width, runner.height = 1200, 2670
        target = pdd.parse_targets("老挝:ภาษาไทย")[0]
        with (
            mock.patch.object(runner, "_dump_screen", side_effect=[region_ru, region_la]),
            mock.patch.object(runner, "_ocr_current_sheet", side_effect=[end_page, end_page, end_page, mid_page, found_page]),
            mock.patch.object(pdd.time, "sleep"),
        ):
            values = runner.select_country_in_chinese(target)
        self.assertIn("老挝", values.country_text)
        # 向下 2 次确认触底，进入向上轮次后首屏仍无目标则向上滑 1 次，在向上第 2 页命中「老挝」。
        self.assertEqual(adb.swipe.call_count, 3)
        self.assertGreater(adb.swipe.call_args_list[0].args[1], adb.swipe.call_args_list[0].args[3])
        self.assertGreater(adb.swipe.call_args_list[1].args[1], adb.swipe.call_args_list[1].args[3])
        self.assertLess(adb.swipe.call_args_list[2].args[1], adb.swipe.call_args_list[2].args[3])

    def test_switch_to_target_skips_confirm_when_already_matching(self):
        profile_zh = pdd.parse_screen(
            _hierarchy(
                _node("设置", bounds="[900,170][1150,250]", clickable=True),
                _node("首页", bounds="[0,2500][240,2650]", clickable=True),
                _node("个人中心", bounds="[960,2500][1200,2650]", clickable=True),
            )
        )
        region_ready = pdd.parse_screen(
            _hierarchy(
                _node("确定", bounds="[37,979][1162,1128]"),
                _node("国家/地区蒙古", bounds="[37,288][1200,471]"),
                _node("语言Монгол", bounds="[37,468][1200,651]"),
            )
        )
        adb = mock.Mock()
        runner = pdd.MultilangRunner(adb, pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()), ocr_helper="/fake/pmd-ocr")
        target = pdd.parse_targets("蒙古:Монгол")[0]
        with (
            mock.patch.object(runner, "open_settings"),
            mock.patch.object(runner, "open_region", return_value=region_ready),
            mock.patch.object(runner, "confirm_region_and_wait") as confirm_mock,
        ):
            on_profile = runner._switch_to_target(target, profile_zh)
        self.assertFalse(on_profile)
        confirm_mock.assert_not_called()

    def test_runner_default_order_visits_all_eight_languages(self):
        runner = pdd.MultilangRunner(
            mock.Mock(),
            pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()),
            ocr_helper="/fake/pmd-ocr",
        )
        visited: list[str] = []
        with (
            mock.patch.object(runner, "go_profile", return_value=object()),
            mock.patch.object(runner, "_switch_to_target", return_value=False),
            mock.patch.object(
                runner,
                "_visit_history_first_product",
                side_effect=lambda target, start_on_profile: (visited.append(target.language_code), f"商品-{target.language_code}")[1],
            ),
        ):
            results = runner.run()
        self.assertEqual(visited, ["zh", "en", "ms", "ja", "ru", "th", "mn", "lo"])
        self.assertEqual(list(results), ["中文", "英语", "马来语", "日语", "俄语", "泰语", "蒙古语", "老挝语"])

    def test_runner_preserves_duplicate_targets_in_results(self):
        targets = pdd.parse_targets("中文, 中文")
        adb = mock.Mock()
        runner = pdd.MultilangRunner(
            adb,
            pdd.NextStepper(env={}, stdin=io.StringIO(""), stdout=io.StringIO()),
            targets=targets,
            ocr_helper="/fake/pmd-ocr",
        )
        with (
            mock.patch.object(runner, "go_profile", return_value=object()),
            mock.patch.object(runner, "_switch_to_target", return_value=True),
            mock.patch.object(runner, "_visit_history_first_product", side_effect=["商品1", "商品2"]),
        ):
            results = runner.run()
        self.assertEqual(results, {"中文": "商品1", "中文#2": "商品2"})

    def test_find_ocr_helper_ignores_non_executable_file(self):
        if os.name == "nt":
            self.skipTest("POSIX executable bit test")
        with tempfile.TemporaryDirectory() as tmp:
            non_exec = Path(tmp) / "pmd-ocr"
            non_exec.write_text("#!/bin/sh\n", encoding="utf-8")
            os.chmod(non_exec, 0o644)
            fake_script = Path(tmp) / "a" / "b" / "script.py"
            fake_script.parent.mkdir(parents=True)
            fake_script.touch()
            self.assertIsNone(pdd.find_ocr_helper(env={"PHONE_MEDIA_OCR": str(non_exec)}, script_file=fake_script))
            os.chmod(non_exec, 0o755)
            self.assertEqual(pdd.find_ocr_helper(env={"PHONE_MEDIA_OCR": str(non_exec)}, script_file=fake_script), str(non_exec))


if __name__ == "__main__":
    unittest.main()
