#!/usr/bin/env python3
"""拼多多多语言历史浏览示例脚本（支持任意国家/地区与语言，中文作跳板）。

效果：
- 按目标列表顺序依次切换国家/地区与语言，打开各语言「历史浏览」日期分组下方的第一个商品。
- 未指定目标（--targets / PDD_MULTILANG_TARGETS）时，默认顺序：
  中文 → 英语 → 马来语 → 日语 → 俄语 → 泰语 → 蒙古语 → 老挝语。
  单个语言自动套用对应默认国家（马来语→马来西亚、日语→日本、俄语→哈萨克斯坦、
  泰语→泰国、蒙古语→蒙古、老挝语→老挝）；中文与英语不切换国家。
  泰语（ภาษาไทย）与老挝语（ພາສາລາວ）是两个不同选项（App 老挝语选项为老挝文）。
- 仅当目标列表中包含「中文」时才会访问中文历史浏览；否则中文只作为跳板使用。

步进方式：
- 在 Phone Media 自动化控制台运行时，后端会注入 PHONE_MEDIA_AUTOMATION_CONTROL=1。
  每个目标只在「点击历史浏览第一个商品/跳转到商详」前打印「等待下一步：…」和控制标记 @@PMD_NEXT@@，
  等待控制台「下一步」按钮或快捷键（→ / 右方向键）写入的 next；切换国家/语言、
  进入个人中心、打开历史浏览等其他过程全部自动完成。
- 直接在终端运行时：TTY 下按 Enter 继续；非交互 stdin（重定向/CI）自动继续。
- 为保持速度，已去掉重复页面校验与等待；仅保留必要的页面切换确认、国家/语言弹层 OCR
  和回读地区页确认。

说明：
- 拼多多国家/地区与语言选择弹层没有 uiautomator 无障碍节点，本脚本复用本机 OCR helper
  （macOS `pmd-ocr`，经环境变量 PHONE_MEDIA_OCR 或项目/安装包目录自动发现）：
  1. 在任意语言界面下用几何结构（底部最右 tab / 顶部右侧设置 / 设置页第 6 行 / 地区页两行）
     进入地区页并切回「中文」跳板；
  2. 在中文界面滚动国家弹层，通过 OCR 精确匹配中文国家名并点击；
  3. 在语言弹层中优先直接 OCR 命中目标语言；遇到 Apple Vision（zh-Hans/en-US）未覆盖的
     小语种文字（泰语、老挝语、蒙古语、俄语、哈萨克语等），基于 OCR 测得的中文/English
     行距动态探测后续行并回读地区页 XML 原文精准确认。
- 脚本为真实 Android 设备设计，不读取模拟数据。

退出码：0 完成；1 设备、ADB、OCR 或界面操作错误；2 参数/平台错误；130 用户中断。
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

PDD_PACKAGE = "com.xunmeng.pinduoduo"
NEXT_SIGNAL_MARKER = "@@PMD_NEXT@@"
NEXT_SIGNAL_COMMAND = "next"
ADB_TIMEOUT = 25.0
OCR_CALL_TIMEOUT = 30.0
PROFILE_WAIT_SECONDS = 25.0
PAGE_STATE_TIMEOUT = 8.0
CONFIRM_TIMEOUT_SECONDS = 16.0
MAX_COUNTRY_SCROLL_PAGES = 14
MAX_LANGUAGE_PROBE_ROWS = 6
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_INPUT_ERROR = 2

# 默认顺序：中 → 英 → 马来语 → 日语 → 俄语 → 泰语 → 蒙古语 → 老挝语。
# 单个语言别名由 DEFAULT_COUNTRY_FOR_LANGUAGE 自动补全默认国家/地区。
DEFAULT_TARGETS_RAW = "中文, 英语, 马来语, 日语, 俄语, 泰语, 蒙古语, 老挝语"
TARGETS_ENV_NAME = "PDD_MULTILANG_TARGETS"

BOUNDS_PATTERN = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
PRIVATE_USE_PATTERN = re.compile(r"[\ue000-\uf8ff]+")
WHITESPACE_PATTERN = re.compile(r"\s+")
TARGET_SPLIT_PATTERN = re.compile(r"[\n,，;；、]+")
TARGET_PAIR_SPLIT_PATTERN = re.compile(r"[:：/]")

Bounds = tuple[int, int, int, int]

PROFILE_SETTINGS_LABELS: dict[str, str] = {
    "zh": "设置",
    "en": "Settings",
    "th": "การตั้งค่า",
    "mn": "Тохиргоо",
    "ru": "Настройки",
}
PROFILE_TAB_LABELS: dict[str, str] = {
    "zh": "个人中心",
    "en": "You",
    "th": "คุณ",
    "mn": "Профайл",
    "ru": "Вы",
}
HOME_TAB_LABELS: dict[str, str] = {
    "zh": "首页",
    "en": "Home",
    "th": "หน้าแรก",
    "mn": "Нүүр",
    "ru": "Главная",
}
HISTORY_ENTRY_LABELS: dict[str, str] = {
    "zh": "历史浏览",
    "en": "History",
    "th": "ประวัติ",
    "mn": "Түүх",
    "ru": "История",
}
HISTORY_TITLE_LABELS = {
    "历史浏览",
    "ประวัติการดู",
    "History",
    "Browsing History",
    "Түүх",
    "История",
}
REGION_ENTRY_LABELS: dict[str, str] = {
    "zh": "国家与地区/语言/币种",
    "en": "Country/Region, Language, Currency",
    "th": "ประเทศ/ภูมิภาค ภาษา และสกุลเงิน",
    "mn": "Улс/Бүс нутаг, хэл, валют",
    "ru": "Страна/Регион, Язык, Валюта",
}
REGION_KEYWORDS = (
    "国家与地区",
    "Country/Region",
    "ประเทศ/ภูมิภาค",
    "Улс/Бүс нутаг",
    "Страна/Регион",
)
CONFIRM_LABELS = ("确定", "OK", "ตกลง", "ОК")
LANGUAGE_LABEL_TOKENS: dict[str, str] = {
    "zh": "中文",
    "en": "English",
    "th": "ภาษาไทย",
    "mn": "Монгол",
    "lo": "ພາສາລາວ",
    "ru": "Русский",
    "kk": "Қазақша",
    "vi": "Tiếng Việt",
    "ja": "日本語",
    "ko": "한국어",
    "km": "ភាសាខ្មែរ",
    "ms": "Bahasa Melayu",
    "id": "Bahasa Indonesia",
    "zh_tw": "繁體中文",
}
COUNTRY_LABEL_TOKENS: dict[str, tuple[str, ...]] = {
    "laos": ("老挝", "Laos", "ลาว", "Лаос"),
    "mongolia": ("蒙古", "Mongolia", "Монгол", "มองโกเลีย"),
    "kazakhstan": ("哈萨克斯坦", "Kazakhstan", "Қазақстан", "Казахстан"),
    "korea": ("韩国", "Korea", "South Korea", "한국", "Корея"),
    "japan": ("日本", "Japan", "Япония"),
    "vietnam": ("越南", "Vietnam", "Việt Nam", "Вьетнам"),
    "thailand": ("泰国", "Thailand", "ประเทศไทย", "Таиланд"),
}
LANGUAGE_NAMES: dict[str, str] = {
    "zh": "中文",
    "en": "English",
    "th": "泰语（ภาษาไทย）",
    "mn": "蒙古语（Монгол）",
    "lo": "老挝语（ພາສາລາວ）",
    "ru": "俄语（Русский）",
    "kk": "哈萨克语（Қазақша）",
    "vi": "越南语（Tiếng Việt）",
    "ja": "日语（日本語）",
    "ko": "韩语（한국어）",
    "km": "高棉语（ភាសាខ្មែរ）",
    "ms": "马来语（Bahasa Melayu）",
    "id": "印尼语（Bahasa Indonesia）",
    "zh_tw": "繁体中文（繁體中文）",
}
PAGE_NAMES: dict[str, str] = {
    "product": "商品详情页",
    "history": "历史浏览页",
    "region": "国家与地区/语言/币种页",
    "profile": "个人中心",
    "settings": "设置页",
    "home": "首页",
    "unknown": "未知页面",
}

# 语言/国家别名表：输入支持中文名、ISO 代码或 App 原文。
LANGUAGE_ALIAS_GROUPS: dict[str, tuple[str, ...]] = {
    "zh": ("中文", "中", "简体中文", "zh", "zh-cn", "zh_cn", "chinese", "中文(简体)"),
    "zh_tw": ("繁体中文", "繁體中文", "繁體", "zh-tw", "zh_tw", "zh-hk", "zh_hk"),
    "en": ("english", "英语", "英文", "英", "en", "en-us", "en_us"),
    "th": ("ภาษาไทย", "泰语", "泰文", "th", "thai"),
    "lo": ("ພາສາລາວ", "ภาษาลาว", "老挝语", "老挝文", "lo", "lao"),
    "mn": ("монгол", "蒙古语", "蒙语", "蒙古文", "mn", "mongolian"),
    "ru": ("русский", "俄语", "俄文", "ru", "russian"),
    "kk": ("қазақша", "қазақ тілі", "哈萨克语", "哈萨克文", "kk", "kazakh"),
    "vi": ("tiếng việt", "越南语", "越南文", "vi", "vietnamese"),
    "ja": ("日本語", "日语", "日文", "ja", "japanese"),
    "ko": ("한국어", "韩语", "韩文", "ko", "korean"),
    "km": ("ភាសាខ្មែរ", "高棉语", "柬埔寨语", "km", "khmer"),
    "ms": ("bahasa melayu", "马来语", "马来文", "ms", "malay"),
    "id": ("bahasa indonesia", "印尼语", "印尼文", "id", "indonesian"),
}
LANGUAGE_MATCH_TOKENS: dict[str, tuple[str, ...]] = {
    "zh": ("中文", "简体中文"),
    "zh_tw": ("繁體中文", "繁体中文", "繁體"),
    "en": ("English",),
    "th": ("ภาษาไทย",),
    "lo": ("ພາສາລາວ", "ภาษาลาว"),
    "mn": ("Монгол",),
    "ru": ("Русский",),
    "kk": ("Қазақша", "Қазақ тілі"),
    "vi": ("Tiếng Việt",),
    "ja": ("日本語",),
    "ko": ("한국어",),
    "km": ("ភាសាខ្មែរ",),
    "ms": ("Bahasa Melayu",),
    "id": ("Bahasa Indonesia",),
}
DEFAULT_COUNTRY_FOR_LANGUAGE: dict[str, str] = {
    "th": "泰国",
    "lo": "老挝",
    "mn": "蒙古",
    "ru": "哈萨克斯坦",
    "kk": "哈萨克斯坦",
    "vi": "越南",
    "ja": "日本",
    "ko": "韩国",
    "km": "柬埔寨",
    "ms": "马来西亚",
    "id": "印度尼西亚",
    "zh_tw": "中国香港",
}
COUNTRY_ZH_ALIASES: dict[str, tuple[str, ...]] = {
    "中国香港": ("中国香港", "香港", "Hong Kong"),
    "中国澳门": ("中国澳门", "澳门", "Macao", "Macau"),
    "中国台湾": ("中国台湾", "台湾", "Taiwan"),
    "日本": ("日本", "Japan"),
    "韩国": ("韩国", "South Korea", "Korea"),
    "老挝": ("老挝", "Laos", "ลาว"),
    "蒙古": ("蒙古", "Mongolia", "Монгол"),
    "哈萨克斯坦": ("哈萨克斯坦", "Kazakhstan", "Қазақстан", "Казахстан"),
    "吉尔吉斯斯坦": ("吉尔吉斯斯坦", "Kyrgyzstan"),
    "塔吉克斯坦": ("塔吉克斯坦", "Tajikistan"),
    "乌兹别克斯坦": ("乌兹别克斯坦", "Uzbekistan"),
    "马来西亚": ("马来西亚", "Malaysia"),
    "菲律宾": ("菲律宾", "Philippines"),
    "新加坡": ("新加坡", "Singapore"),
    "泰国": ("泰国", "Thailand", "ประเทศไทย"),
    "越南": ("越南", "Vietnam", "Việt Nam"),
    "柬埔寨": ("柬埔寨", "Cambodia"),
    "乌克兰": ("乌克兰", "Ukraine"),
    "阿联酋": ("阿联酋", "UAE", "United Arab Emirates"),
    "美国": ("美国", "United States", "USA"),
    "加拿大": ("加拿大", "Canada"),
    "埃及": ("埃及", "Egypt"),
    "阿曼": ("阿曼", "Oman"),
    "巴基斯坦": ("巴基斯坦", "Pakistan"),
    "卡塔尔": ("卡塔尔", "Qatar"),
    "沙特阿拉伯": ("沙特阿拉伯", "Saudi Arabia"),
    "巴林": ("巴林", "Bahrain"),
    "孟加拉国": ("孟加拉国", "Bangladesh"),
    "文莱": ("文莱", "Brunei"),
    "亚美尼亚": ("亚美尼亚", "Armenia"),
    "阿塞拜疆": ("阿塞拜疆", "Azerbaijan"),
    "格鲁吉亚": ("格鲁吉亚", "Georgia"),
    "科威特": ("科威特", "Kuwait"),
    "海外": ("海外", "Overseas"),
}

# 回退坐标（仅当 OCR 不可用或无法测得中文/English 行距时兜底，按 1200x2670 实测）。
LANGUAGE_OPTION_Y_RATIO: dict[str, float] = {
    "zh": 0.616,
    "en": 0.670,
    "th": 0.721,
    "mn": 0.721,
    "lo": 0.773,
}
DEFAULT_LANGUAGE_ROW_STEP_RATIO = 0.054
# 国家/地区选择弹层（1200x2670 实测：列表 y=1075..2650，行高≈138px；单次下滑 0.84→0.49 保留 3-4 行重叠）。
SHEET_TOP_Y_RATIO = 0.40
SHEET_BOTTOM_Y_RATIO = 0.995
SHEET_TEXT_MAX_X_RATIO = 0.72
COUNTRY_SWIPE_START_Y_RATIO = 0.84
COUNTRY_SWIPE_END_Y_RATIO = 0.49
COUNTRY_OPTION_Y_RATIO: dict[str, float] = {
    "laos": 0.7022,
    "mongolia": 0.8052,
}
REGION_COUNTRY_ROW_Y_RATIO = 0.1423
REGION_LANGUAGE_ROW_Y_RATIO = 0.2097
REGION_COUNTRY_BAND = (0.10, 0.135)
REGION_LANGUAGE_BAND = (0.17, 0.205)


class InputError(ValueError):
    """参数、平台或环境不符合要求。"""


class AutomationError(RuntimeError):
    """真实设备、ADB、OCR 或界面状态导致流程无法继续。"""


def clean_text(value: object) -> str:
    """收敛空白并去掉图标私有区字形，便于日志与文本匹配。"""

    if not isinstance(value, str):
        return ""
    return WHITESPACE_PATTERN.sub(" ", PRIVATE_USE_PATTERN.sub("", value)).strip()


def normalize_match_text(text: str) -> str:
    """用于 OCR/XML 文本比对的归一化（统一全半角、去空白与零宽字符、小写化）。"""

    normalized = unicodedata.normalize("NFKC", clean_text(text))
    return WHITESPACE_PATTERN.sub("", normalized).casefold()


def shorten(text: str, limit: int = 140) -> str:
    cleaned = clean_text(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit] + "…"


@dataclass(frozen=True)
class TargetSpec:
    """一个待切换并访问历史浏览第一条商品的目标。"""

    raw: str
    country: str | None
    language: str | None
    country_aliases: tuple[str, ...]
    language_aliases: tuple[str, ...]
    language_code: str | None
    display_name: str

    @property
    def is_chinese(self) -> bool:
        return self.language_code == "zh"


def _resolve_language_alias(raw_lang: str) -> tuple[str | None, tuple[str, ...], str]:
    cleaned = clean_text(raw_lang)
    key = cleaned.casefold()
    for code, aliases in LANGUAGE_ALIAS_GROUPS.items():
        if key in {alias.casefold() for alias in aliases}:
            tokens = LANGUAGE_MATCH_TOKENS[code]
            return code, tokens, LANGUAGE_NAMES.get(code, tokens[0])
    return None, (cleaned,), cleaned


def _country_aliases(country: str) -> tuple[str, ...]:
    cleaned = clean_text(country)
    base = COUNTRY_ZH_ALIASES.get(cleaned, (cleaned,))
    ordered: list[str] = [cleaned]
    for alias in base:
        if alias not in ordered:
            ordered.append(alias)
    return tuple(ordered)


def _strip_region_prefix(text: str) -> str:
    cleaned = clean_text(text)
    for prefix in ("国家/地区", "Country/Region", "ประเทศ/ภูมิภาค", "Улс/Бүс нутаг", "Страна/Регион", "语言", "Language", "ภาษา", "Хэл", "Язык"):
        if cleaned.startswith(prefix):
            return cleaned[len(prefix):].strip()
    return cleaned


def _alias_blocked_by_text(alias_norm: str, target_norm: str) -> bool:
    """统一防误中排除规则：避免简体中文误中繁体、中国误中港澳台、蒙古误中内蒙古。"""
    if alias_norm == "中文" and any(tag in target_norm for tag in ("繁體", "繁体")):
        return True
    if alias_norm == "中国" and any(tag in target_norm for tag in ("香港", "澳门", "台湾")):
        return True
    if alias_norm == "蒙古" and "内蒙古" in target_norm:
        return True
    return False


def _text_matches_aliases(text: str, aliases: Sequence[str]) -> bool:
    needle_target = normalize_match_text(_strip_region_prefix(text))
    raw_norm = normalize_match_text(text)
    for alias in aliases:
        alias_norm = normalize_match_text(alias)
        if not alias_norm:
            continue
        if alias_norm == needle_target or alias_norm in raw_norm:
            if _alias_blocked_by_text(alias_norm, raw_norm):
                continue
            return True
    return False


def _is_language_only_text(language_text: str, aliases: Sequence[str]) -> bool:
    return _text_matches_aliases(language_text, aliases)


def parse_targets(raw: str | None) -> list[TargetSpec]:
    """解析目标国家/语言列表；留空时返回默认 8 项（中、英、马来、日、俄、泰、蒙、老）。"""

    text = DEFAULT_TARGETS_RAW if raw is None or not raw.strip() else raw
    entries = [clean_text(part) for part in TARGET_SPLIT_PATTERN.split(text)]
    entries = [part for part in entries if part]
    if not entries:
        raise InputError("目标国家/语言列表为空；留空将使用默认目标，或填写如「日本:日语, 蒙古:Монгол」。")
    targets: list[TargetSpec] = []
    for entry in entries:
        if TARGET_PAIR_SPLIT_PATTERN.search(entry):
            parts = [clean_text(p) for p in TARGET_PAIR_SPLIT_PATTERN.split(entry, maxsplit=1)]
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise InputError(f"目标格式不正确：「{entry}」。请使用「国家:语言」，例如「哈萨克斯坦:Русский」。")
            country_raw, lang_raw = parts
            lang_code, lang_aliases, lang_display = _resolve_language_alias(lang_raw)
            c_aliases = _country_aliases(country_raw)
            if lang_code == "zh":
                display = f"{country_raw} / 中文"
            else:
                display = f"{country_raw} / {lang_display}"
            targets.append(
                TargetSpec(
                    raw=entry,
                    country=country_raw,
                    language=lang_aliases[0],
                    country_aliases=c_aliases,
                    language_aliases=lang_aliases,
                    language_code=lang_code,
                    display_name=display,
                )
            )
            continue
        lang_code, lang_aliases, lang_display = _resolve_language_alias(entry)
        if lang_code == "zh":
            targets.append(
                TargetSpec(
                    raw=entry,
                    country=None,
                    language="中文",
                    country_aliases=(),
                    language_aliases=LANGUAGE_MATCH_TOKENS["zh"],
                    language_code="zh",
                    display_name="中文",
                )
            )
            continue
        if lang_code == "en":
            targets.append(
                TargetSpec(
                    raw=entry,
                    country=None,
                    language="English",
                    country_aliases=(),
                    language_aliases=LANGUAGE_MATCH_TOKENS["en"],
                    language_code="en",
                    display_name="English",
                )
            )
            continue
        if lang_code is not None and lang_code in DEFAULT_COUNTRY_FOR_LANGUAGE:
            country_raw = DEFAULT_COUNTRY_FOR_LANGUAGE[lang_code]
            targets.append(
                TargetSpec(
                    raw=entry,
                    country=country_raw,
                    language=lang_aliases[0],
                    country_aliases=_country_aliases(country_raw),
                    language_aliases=lang_aliases,
                    language_code=lang_code,
                    display_name=f"{country_raw} / {lang_display}",
                )
            )
            continue
        # 未匹配语言别名时，按「中文国家名 + 该国家默认本地语言（非中/英）」处理。
        c_aliases = _country_aliases(entry)
        targets.append(
            TargetSpec(
                raw=entry,
                country=entry,
                language=None,
                country_aliases=c_aliases,
                language_aliases=(),
                language_code=None,
                display_name=f"{entry} / 本地语言",
            )
        )
    return targets


def resolve_targets(cli_targets: str | None, env: Mapping[str, str] | None = None) -> tuple[list[TargetSpec], str]:
    """按 命令行 --targets > 环境变量 PDD_MULTILANG_TARGETS > 默认列表 的优先级解析。"""

    environment = os.environ if env is None else env
    if cli_targets is not None and cli_targets.strip():
        return parse_targets(cli_targets), "命令行参数 --targets"
    env_raw = environment.get(TARGETS_ENV_NAME)
    if env_raw is not None and env_raw.strip():
        return parse_targets(env_raw), f"环境变量 {TARGETS_ENV_NAME}"
    defaults = parse_targets(DEFAULT_TARGETS_RAW)
    return defaults, "默认列表（" + " → ".join(target.raw for target in defaults) + "）"


class NextStepper:
    """按「下一步」信号推进步骤。

    控制台模式：打印提示与 @@PMD_NEXT@@ 后等待 stdin 的一行输入；EOF 表示控制台已断开。
    手动终端模式：TTY 时等待 Enter；非交互 stdin 时自动继续，避免 CI/旧测试阻塞。
    """

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        stdin: object | None = None,
        stdout: object | None = None,
    ) -> None:
        environment = os.environ if env is None else env
        self.control_mode = (environment.get("PHONE_MEDIA_AUTOMATION_CONTROL") or "").strip() == "1"
        self.stdin = sys.stdin if stdin is None else stdin
        self.stdout = sys.stdout if stdout is None else stdout
        self.count = 0

    def _stdin_is_tty(self) -> bool:
        try:
            return bool(self.stdin.isatty())  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            return False

    def wait(self, prompt: str) -> None:
        self.count += 1
        if self.control_mode:
            print(f"等待下一步：{prompt}", file=self.stdout, flush=True)
            print(NEXT_SIGNAL_MARKER, file=self.stdout, flush=True)
            line = self.stdin.readline()  # type: ignore[attr-defined]
            if line == "":
                raise AutomationError("控制台连接已断开，无法继续等待下一步信号。")
            return
        if not self._stdin_is_tty():
            return
        print(f"等待下一步：{prompt}（按 Enter 继续）", file=self.stdout, flush=True)
        line = self.stdin.readline()  # type: ignore[attr-defined]
        if line == "":
            raise AutomationError("标准输入已结束，无法继续等待下一步确认。")


def parse_bounds(raw: str | None) -> Bounds | None:
    if not raw:
        return None
    match = BOUNDS_PATTERN.fullmatch(raw.strip())
    if not match:
        return None
    left, top, right, bottom = (int(value) for value in match.groups())
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def bounds_center(bounds: Bounds) -> tuple[int, int]:
    left, top, right, bottom = bounds
    return ((left + right) // 2, (top + bottom) // 2)


@dataclass(frozen=True)
class UiElement:
    cls: str
    text: str
    desc: str
    clickable: bool
    bounds: Bounds | None
    resource_id: str = ""

    @property
    def label(self) -> str:
        return clean_text(self.text) or clean_text(self.desc)

    @property
    def combined(self) -> str:
        parts = [part for part in (clean_text(self.text), clean_text(self.desc)) if part]
        return " ".join(parts)


@dataclass(frozen=True)
class RegionValues:
    country_text: str
    language_text: str
    country: str | None
    language: str | None
    confirm_label: str | None
    has_confirm_geometry: bool = False

    @property
    def valid(self) -> bool:
        return (self.confirm_label is not None or self.has_confirm_geometry) and bool(
            self.country_text and self.language_text
        )


@dataclass(frozen=True)
class UiScreen:
    elements: tuple[UiElement, ...]
    width: int
    height: int
    package: str

    @property
    def state(self) -> str:
        return classify_page(self)


def parse_screen(xml: str) -> UiScreen:
    """解析 uiautomator dump 为统一节点列表与页面尺寸。"""

    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise AutomationError("读取到的手机界面结构不是有效 XML，uiautomator dump 可能被截断。") from exc
    raw_nodes = list(root.iter("node"))
    root_bounds = parse_bounds(root.get("bounds"))
    width = root_bounds[2] if root_bounds is not None else 0
    height = root_bounds[3] if root_bounds is not None else 0
    elements: list[UiElement] = []
    package = ""
    for node in raw_nodes:
        node_package = (node.get("package") or "").strip()
        if node_package and not package:
            package = node_package
        bounds = parse_bounds(node.get("bounds"))
        if bounds is not None:
            width = max(width, bounds[2])
            height = max(height, bounds[3])
        elements.append(
            UiElement(
                cls=(node.get("class") or "").strip(),
                text=(node.get("text") or "").strip(),
                desc=(node.get("content-desc") or "").strip(),
                clickable=(node.get("clickable") or "").lower() == "true",
                bounds=bounds,
                resource_id=(node.get("resource-id") or "").strip(),
            )
        )
    if not width or not height:
        raise AutomationError("无法从界面结构中读取屏幕尺寸。")
    return UiScreen(elements=tuple(elements), width=width, height=height, package=package)


def _center_in(
    element: UiElement,
    screen: UiScreen,
    *,
    x_min: float = 0.0,
    x_max: float | None = None,
    y_min: float = 0.0,
    y_max: float | None = None,
) -> bool:
    if element.bounds is None:
        return False
    center_x, center_y = bounds_center(element.bounds)
    upper_x = screen.width if x_max is None else screen.width * x_max
    upper_y = screen.height if y_max is None else screen.height * y_max
    return x_min * screen.width <= center_x <= upper_x and y_min * screen.height <= center_y <= upper_y


def _bounds_contains(outer: Bounds, inner: Bounds) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _prefer_clickable_container(screen: UiScreen, target: UiElement) -> UiElement:
    if target.clickable or target.bounds is None:
        return target
    best: UiElement | None = None
    best_area = 0
    for el in screen.elements:
        if not el.clickable or el.bounds is None:
            continue
        if el.bounds[2] - el.bounds[0] >= screen.width * 0.9:
            continue
        if _bounds_contains(el.bounds, target.bounds):
            area = (el.bounds[2] - el.bounds[0]) * (el.bounds[3] - el.bounds[1])
            if best is None or area < best_area:
                best = el
                best_area = area
    return best if best is not None else target


def find_tappable(
    screen: UiScreen,
    labels: Sequence[str] | set[str],
    *,
    x_min: float = 0.0,
    x_max: float | None = None,
    y_min: float = 0.0,
    y_max: float | None = None,
) -> UiElement | None:
    matches: list[UiElement] = []
    for element in screen.elements:
        if element.bounds is None:
            continue
        text = clean_text(element.text)
        desc = clean_text(element.desc)
        if text not in labels and desc not in labels:
            continue
        if _center_in(element, screen, x_min=x_min, x_max=x_max, y_min=y_min, y_max=y_max):
            matches.append(element)
    for element in matches:
        if element.clickable:
            return element
    return matches[0] if matches else None


def _contains_keyword(element: UiElement, keywords: Sequence[str]) -> bool:
    haystack = element.combined
    return any(keyword in haystack for keyword in keywords)


def find_product_hero(screen: UiScreen) -> tuple[str, Bounds] | None:
    """商品详情页顶部大图/轮播节点，content-desc 即完整商品标题。"""

    height = screen.height
    width = screen.width
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        left, top, right, bottom = bounds
        if left > width * 0.02 or top > height * 0.02:
            continue
        if right < width * 0.98:
            continue
        if not (height * 0.34 <= bottom <= height * 0.56):
            continue
        title = clean_text(element.desc) or clean_text(element.text)
        if len(title) >= 4 and title not in {"返回", "图片", "拍照搜索", "顶部工具栏"}:
            return title, bounds
    return None


def _history_tab_count(screen: UiScreen) -> int:
    count = 0
    for element in screen.elements:
        bounds = element.bounds
        if not element.clickable or bounds is None:
            continue
        left, top, right, bottom = bounds
        width = right - left
        height = bottom - top
        if 0.085 * screen.height <= top <= 0.102 * screen.height and 0.12 * screen.height <= bottom <= 0.16 * screen.height:
            if 0.04 * screen.width <= width <= 0.2 * screen.width and 60 <= height <= 160:
                count += 1
    return count


def first_history_row(screen: UiScreen) -> UiElement | None:
    """历史浏览页面中日期分组下的第一条商品行（宽约整屏、高约 0.10~0.18*H）。"""

    best: UiElement | None = None
    for element in screen.elements:
        bounds = element.bounds
        if not element.clickable or bounds is None:
            continue
        left, top, right, bottom = bounds
        height = bottom - top
        if left > screen.width * 0.05 or right < screen.width * 0.95:
            continue
        if not (0.14 * screen.height <= top <= 0.45 * screen.height):
            continue
        if not (screen.height * 0.10 <= height <= screen.height * 0.18):
            continue
        if best is None or (best.bounds is not None and top < best.bounds[1]):
            best = element
    return best


def is_history_page(screen: UiScreen) -> bool:
    return _history_tab_count(screen) >= 3 and first_history_row(screen) is not None


def _bottom_nav_element(screen: UiScreen, labels: Sequence[str] | set[str]) -> UiElement | None:
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        center_y = bounds_center(bounds)[1]
        if center_y < screen.height * 0.9:
            continue
        if clean_text(element.text) in labels or clean_text(element.desc) in labels:
            return _prefer_clickable_container(screen, element)
    return None


def _bottom_nav_tabs(screen: UiScreen) -> list[UiElement]:
    tabs: list[UiElement] = []
    for el in screen.elements:
        bounds = el.bounds
        if not el.clickable or bounds is None:
            continue
        w = bounds[2] - bounds[0]
        h = bounds[3] - bounds[1]
        cy = bounds_center(bounds)[1]
        if cy >= screen.height * 0.90 and 0.12 * screen.width <= w <= 0.28 * screen.width and 0.03 * screen.height <= h <= 0.10 * screen.height:
            tabs.append(el)
    tabs.sort(key=lambda item: item.bounds[0] if item.bounds else 0)
    return tabs


def has_bottom_nav(screen: UiScreen) -> bool:
    labels = set(PROFILE_TAB_LABELS.values()) | set(HOME_TAB_LABELS.values())
    if _bottom_nav_element(screen, labels) is not None:
        return True
    return len(_bottom_nav_tabs(screen)) >= 4


def _find_profile_tab(screen: UiScreen) -> UiElement | None:
    matched = _bottom_nav_element(screen, set(PROFILE_TAB_LABELS.values()))
    if matched is not None:
        return matched
    tabs = _bottom_nav_tabs(screen)
    if len(tabs) >= 4 and tabs[-1].bounds is not None:
        if bounds_center(tabs[-1].bounds)[0] >= screen.width * 0.80:
            return tabs[-1]
    return None


def _profile_shortcut_cells(screen: UiScreen) -> list[UiElement]:
    """个人中心第 2 行快捷栏（5 等分：收藏 / 钱包 / 优惠券 / 历史浏览 / 售后，高约 0.06~0.08*H）。"""

    cells: list[UiElement] = []
    for el in screen.elements:
        bounds = el.bounds
        if not el.clickable or bounds is None:
            continue
        w = bounds[2] - bounds[0]
        h = bounds[3] - bounds[1]
        cy = bounds_center(bounds)[1]
        if (
            0.26 * screen.height <= cy <= 0.36 * screen.height
            and 0.15 * screen.width <= w <= 0.25 * screen.width
            and 0.04 * screen.height <= h <= 0.09 * screen.height
        ):
            cells.append(el)
    cells.sort(key=lambda item: item.bounds[0] if item.bounds else 0)
    return cells


def _looks_like_home_search_bar(screen: UiScreen) -> bool:
    for el in screen.elements:
        bounds = el.bounds
        if not el.clickable or bounds is None:
            continue
        desc = clean_text(el.desc)
        if desc in {"拍照搜索", "搜索"} and bounds[1] <= screen.height * 0.12 and bounds[0] >= screen.width * 0.75:
            return True
        if bounds[0] <= screen.width * 0.02 and bounds[2] >= screen.width * 0.98 and 0.03 * screen.height <= bounds[1] <= 0.07 * screen.height and bounds[3] <= 0.12 * screen.height:
            return True
    return False


def find_profile_settings_button(screen: UiScreen, lang: str | None = None) -> UiElement | None:
    if lang and lang in PROFILE_SETTINGS_LABELS:
        el = find_tappable(screen, (PROFILE_SETTINGS_LABELS[lang],), x_min=0.65, y_max=0.15)
        if el is not None:
            return _prefer_clickable_container(screen, el)
    el = find_tappable(screen, tuple(PROFILE_SETTINGS_LABELS.values()), x_min=0.65, y_max=0.15)
    if el is not None:
        return _prefer_clickable_container(screen, el)
    if _looks_like_home_search_bar(screen):
        return None
    # 任意语言几何兜底：个人中心右上角可点击设置按钮（[889,173][1166,259] 等）。
    candidates: list[UiElement] = []
    for item in screen.elements:
        bounds = item.bounds
        if not item.clickable or bounds is None:
            continue
        if clean_text(item.desc) in {"拍照搜索", "搜索"}:
            continue
        w = bounds[2] - bounds[0]
        h = bounds[3] - bounds[1]
        cx, cy = bounds_center(bounds)
        if cx >= screen.width * 0.72 and 0.04 * screen.height <= cy <= 0.13 * screen.height:
            if 0.08 * screen.width <= w <= 0.35 * screen.width and 0.015 * screen.height <= h <= 0.08 * screen.height:
                candidates.append(item)
    candidates.sort(key=lambda item: item.bounds[2] if item.bounds else 0, reverse=True)
    return candidates[0] if candidates else None


def find_profile_history_entry(screen: UiScreen, lang: str | None = None) -> UiElement | None:
    if lang and lang in HISTORY_ENTRY_LABELS:
        el = find_tappable(screen, (HISTORY_ENTRY_LABELS[lang],), y_min=0.25, y_max=0.40)
        if el is not None:
            return _prefer_clickable_container(screen, el)
    el = find_tappable(screen, tuple(HISTORY_ENTRY_LABELS.values()), y_min=0.25, y_max=0.40)
    if el is not None:
        return _prefer_clickable_container(screen, el)
    # 任意语言几何兜底：个人中心 5 列快捷栏的第 4 列（0.60~0.80 * W）。
    cells = _profile_shortcut_cells(screen)
    if len(cells) >= 4:
        for cell in cells:
            if cell.bounds is not None and 0.60 * screen.width <= bounds_center(cell.bounds)[0] <= 0.80 * screen.width:
                return cell
    return None


def is_profile_page(screen: UiScreen) -> bool:
    for label in PROFILE_SETTINGS_LABELS.values():
        if find_tappable(screen, (label,), x_min=0.65, y_max=0.15) is not None:
            return True
    if _looks_like_home_search_bar(screen):
        return False
    # 几何判定：个人中心右上角有设置按钮，且存在头像或快捷栏 5 等分网格。
    has_settings_btn = find_profile_settings_button(screen) is not None
    has_avatar = any(
        el.bounds is not None
        and el.clickable
        and el.bounds[0] <= screen.width * 0.10
        and el.bounds[1] <= screen.height * 0.12
        and (
            clean_text(el.desc) == "头像图片"
            or (
                0.07 * screen.width <= el.bounds[2] - el.bounds[0] <= 0.20 * screen.width
                and 0.03 * screen.height <= el.bounds[3] - el.bounds[1] <= 0.08 * screen.height
            )
        )
        for el in screen.elements
    )
    return has_settings_btn and (has_avatar or len(_profile_shortcut_cells(screen)) >= 4)


def _settings_title_rows(screen: UiScreen) -> list[UiElement]:
    rows: list[UiElement] = []
    for el in screen.elements:
        bounds = el.bounds
        if bounds is None or not clean_text(el.text):
            continue
        left, top, _right, bottom = bounds
        if not (0.05 * screen.width <= left <= 0.18 * screen.width):
            continue
        if not (0.10 * screen.height <= top <= 0.96 * screen.height):
            continue
        if 0.015 * screen.height <= bottom - top <= 0.06 * screen.height:
            rows.append(el)
    rows.sort(key=lambda item: item.bounds[1] if item.bounds else 0)
    return rows


def find_settings_region_entry(screen: UiScreen, lang: str | None = None) -> UiElement | None:
    if lang and lang in REGION_ENTRY_LABELS:
        el = find_tappable(screen, (REGION_ENTRY_LABELS[lang],), y_min=0.34, y_max=0.50)
        if el is not None:
            return el
    candidates = [
        el
        for el in screen.elements
        if el.bounds is not None
        and _contains_keyword(el, REGION_KEYWORDS)
        and _center_in(el, screen, y_min=0.34, y_max=0.50)
    ]
    if candidates:
        return candidates[0]
    # 任意语言几何兜底：设置页固定第 6 行（1200x2670 实测 cy=1130 ≈ 0.423*H）。
    target_y = screen.height * 0.423
    in_band = [
        row
        for row in _settings_title_rows(screen)
        if row.bounds is not None and 0.39 * screen.height <= bounds_center(row.bounds)[1] <= 0.46 * screen.height
    ]
    if in_band:
        in_band.sort(key=lambda row: abs(bounds_center(row.bounds)[1] - target_y) if row.bounds else 10**9)
        return in_band[0]
    return None


def is_settings_page(screen: UiScreen) -> bool:
    for element in screen.elements:
        if element.bounds is None:
            continue
        if not _contains_keyword(element, REGION_KEYWORDS):
            continue
        if _center_in(element, screen, y_min=0.34, y_max=0.50):
            return True
    if has_bottom_nav(screen):
        return False
    rows = _settings_title_rows(screen)
    has_header = any(
        el.bounds is not None
        and clean_text(el.text)
        and el.bounds[1] <= 0.09 * screen.height
        and el.bounds[2] >= 0.45 * screen.width
        for el in screen.elements
    )
    return has_header and len(rows) >= 6 and find_settings_region_entry(screen) is not None


def _band_text(screen: UiScreen, top_ratio: float, bottom_ratio: float) -> str:
    wide: list[str] = []
    fallback: list[str] = []
    low = screen.height * top_ratio
    high = screen.height * bottom_ratio
    for element in screen.elements:
        bounds = element.bounds
        text = element.combined
        if bounds is None or not text:
            continue
        if not (low <= bounds[1] <= high):
            continue
        fallback.append(text)
        if bounds[2] - bounds[0] >= screen.width * 0.8:
            wide.append(text)
    if wide:
        return " ".join(wide)
    return " ".join(fallback)


def _token_from_text(text: str, token_map: Mapping[str, str]) -> str | None:
    for code, token in token_map.items():
        if token and token in text:
            return code
    return None


def _country_from_text(text: str) -> str | None:
    for code, tokens in COUNTRY_LABEL_TOKENS.items():
        if any(token in text for token in tokens):
            return code
    return None


def _find_region_confirm_geometric(screen: UiScreen) -> UiElement | None:
    candidates: list[UiElement] = []
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        if not clean_text(element.text) and not clean_text(element.desc):
            continue
        left, top, right, bottom = bounds
        h = bottom - top
        if (
            left <= screen.width * 0.15
            and right >= screen.width * 0.85
            and 0.34 * screen.height <= top <= 0.46 * screen.height
            and 0.03 * screen.height <= h <= 0.09 * screen.height
        ):
            candidates.append(element)
    return candidates[0] if len(candidates) == 1 else (candidates[0] if candidates else None)


def find_region_confirm(screen: UiScreen) -> UiElement | None:
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        label = clean_text(element.text) or clean_text(element.desc)
        if label not in CONFIRM_LABELS:
            continue
        left, top, right, _bottom = bounds
        if left <= screen.width * 0.15 and right >= screen.width * 0.85 and 0.34 * screen.height <= top <= 0.46 * screen.height:
            return element
    return _find_region_confirm_geometric(screen)


def _has_wide_band_row(screen: UiScreen, top_ratio: float, bottom_ratio: float) -> bool:
    low = screen.height * top_ratio
    high = screen.height * bottom_ratio
    return any(
        el.bounds is not None
        and bool(el.combined)
        and el.bounds[2] - el.bounds[0] >= screen.width * 0.80
        and low <= el.bounds[1] <= high
        for el in screen.elements
    )


def read_region_values(screen: UiScreen) -> RegionValues:
    """读取地区页国家/地区行与语言行的当前值及确认按钮（兼容任意语言界面）。"""

    country_text = _band_text(screen, *REGION_COUNTRY_BAND)
    language_text = _band_text(screen, *REGION_LANGUAGE_BAND)
    confirm = None
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        label = clean_text(element.text) or clean_text(element.desc)
        if label not in CONFIRM_LABELS:
            continue
        left, top, right, _bottom = bounds
        if left <= screen.width * 0.15 and right >= screen.width * 0.85 and 0.34 * screen.height <= top <= 0.46 * screen.height:
            confirm = element
            break
    confirm_geo = False
    if confirm is None and _has_wide_band_row(screen, *REGION_COUNTRY_BAND) and _has_wide_band_row(screen, *REGION_LANGUAGE_BAND):
        geo = _find_region_confirm_geometric(screen)
        if geo is not None:
            confirm = geo
            confirm_geo = True
    confirm_label = (clean_text(confirm.text) or clean_text(confirm.desc)) if confirm is not None else None
    return RegionValues(
        country_text=country_text,
        language_text=language_text,
        country=_country_from_text(country_text),
        language=_token_from_text(language_text, LANGUAGE_LABEL_TOKENS),
        confirm_label=confirm_label,
        has_confirm_geometry=confirm_geo,
    )


def is_region_page(screen: UiScreen) -> bool:
    if has_bottom_nav(screen) or find_product_hero(screen) is not None or is_history_page(screen):
        return False
    return read_region_values(screen).valid


def classify_page(screen: UiScreen) -> str:
    if find_product_hero(screen) is not None:
        return "product"
    if is_history_page(screen):
        return "history"
    if is_region_page(screen):
        return "region"
    if is_profile_page(screen):
        return "profile"
    if is_settings_page(screen):
        return "settings"
    if has_bottom_nav(screen):
        return "home"
    return "unknown"


def detect_ui_language(screen: UiScreen) -> str | None:
    """根据已知文案判断当前界面语言；未知语言返回 None。"""

    for code, label in PROFILE_SETTINGS_LABELS.items():
        if find_tappable(screen, (label,), x_min=0.65, y_max=0.15) is not None:
            return code
    for code, label in PROFILE_TAB_LABELS.items():
        if _bottom_nav_element(screen, (label,)) is not None:
            return code
    values = read_region_values(screen)
    if values.valid and values.language in LANGUAGE_NAMES:
        return values.language
    for code, label in HOME_TAB_LABELS.items():
        if _bottom_nav_element(screen, (label,)) is not None:
            return code
    return None


def is_chinese_ui(screen: UiScreen) -> bool:
    if detect_ui_language(screen) == "zh":
        return True
    chinese_markers = ("首页", "个人中心", "历史浏览", "国家与地区", "确定")
    hits = 0
    for el in screen.elements:
        combined = el.combined
        if any(marker in combined for marker in chinese_markers):
            hits += 1
            if hits >= 2:
                return True
    return False


def language_display(code: str | None) -> str:
    if code is None:
        return "未知语言"
    return LANGUAGE_NAMES.get(code, code)


def region_row_center(screen: UiScreen, which: str) -> tuple[int, int]:
    if which == "country":
        top_ratio, bottom_ratio = REGION_COUNTRY_BAND
        fallback_ratio = REGION_COUNTRY_ROW_Y_RATIO
    else:
        top_ratio, bottom_ratio = REGION_LANGUAGE_BAND
        fallback_ratio = REGION_LANGUAGE_ROW_Y_RATIO
    low = screen.height * top_ratio
    high = screen.height * bottom_ratio
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None or not element.combined:
            continue
        if bounds[2] - bounds[0] < screen.width * 0.8:
            continue
        if low <= bounds[1] <= high:
            return bounds_center(bounds)
    return (screen.width // 2, int(round(screen.height * fallback_ratio)))


# ---------------------------------------------------------------------------
# OCR 发现、调用与弹层匹配
# ---------------------------------------------------------------------------


def _platform_executable(name: str) -> str:
    return f"{name}.exe" if platform.system() == "Windows" else name


def _first_existing(candidates: Sequence[Path]) -> str | None:
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _script_project_root() -> Path | None:
    parents = Path(__file__).resolve().parents
    return parents[2] if len(parents) > 2 else None


def _is_executable_file(candidate: Path) -> bool:
    try:
        return candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK))
    except OSError:
        return False


def find_ocr_helper(env: Mapping[str, str] | None = None, script_file: Path | None = None) -> str | None:
    """查找本机 pmd-ocr helper（优先 PHONE_MEDIA_OCR，其次应用包与仓库目录）。"""

    environment = os.environ if env is None else env
    configured = (environment.get("PHONE_MEDIA_OCR") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if _is_executable_file(candidate):
            return str(candidate)
    executable = _platform_executable("pmd-ocr")
    script_path = (script_file or Path(__file__)).resolve()
    app_root = script_path.parents[2] if len(script_path.parents) > 2 else script_path.parent
    candidates = [
        app_root / "native" / executable,
        app_root / "desktop" / "native" / executable,
        app_root / "desktop" / "build" / "native" / executable,
    ]
    for candidate in candidates:
        if _is_executable_file(candidate):
            return str(candidate)
    return None


@dataclass(frozen=True)
class OcrItem:
    text: str
    confidence: float
    x: int
    y: int
    w: int
    h: int

    @property
    def cx(self) -> int:
        return self.x + self.w // 2

    @property
    def cy(self) -> int:
        return self.y + self.h // 2


def parse_ocr_items(raw_items: Sequence[Mapping[str, object]]) -> list[OcrItem]:
    parsed: list[OcrItem] = []
    for raw in raw_items:
        text = raw.get("text")
        box = raw.get("box")
        if not isinstance(text, str) or not isinstance(box, Mapping):
            continue
        x, y, w, h = box.get("x"), box.get("y"), box.get("w"), box.get("h")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y, w, h)):
            continue
        conf = raw.get("confidence", 0.0)
        confidence = float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) else 0.0
        parsed.append(
            OcrItem(
                text=clean_text(text),
                confidence=confidence,
                x=int(x),
                y=int(y),
                w=int(w),
                h=int(h),
            )
        )
    return parsed


def run_ocr(helper_path: str, image_path: Path, *, timeout: float = OCR_CALL_TIMEOUT) -> list[OcrItem]:
    command = [helper_path, "--image", str(image_path)]
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AutomationError(f"OCR helper 超时（{timeout:.0f} 秒）。") from exc
    except FileNotFoundError as exc:
        raise AutomationError(f"找不到 OCR helper：{helper_path}") from exc
    except OSError as exc:
        raise AutomationError(f"无法执行 OCR helper：{exc}") from exc
    detail = (completed.stderr or completed.stdout or "").strip().replace("\n", " ")
    if completed.returncode != 0:
        raise AutomationError(f"OCR helper 执行失败（退出码 {completed.returncode}）：{detail[:300] or '无输出'}")
    try:
        payload = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise AutomationError(f"OCR helper 返回无效 JSON：{detail[:300] or '无输出'}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise AutomationError("OCR helper 输出缺少 items 数组。")
    return parse_ocr_items(payload["items"])


def _sheet_items(items: Sequence[OcrItem], width: int, height: int) -> list[OcrItem]:
    top = height * SHEET_TOP_Y_RATIO
    bottom = height * SHEET_BOTTOM_Y_RATIO
    max_x = width * SHEET_TEXT_MAX_X_RATIO
    return [item for item in items if item.text and top <= item.cy <= bottom and item.x < max_x]


def find_sheet_ocr_hit(
    items: Sequence[OcrItem],
    aliases: Sequence[str],
    width: int,
    height: int,
) -> OcrItem | None:
    """在底部弹层区域内查找匹配项，严格优先精确匹配避免「中国」误中「中国香港」。"""

    norm_aliases = [normalize_match_text(alias) for alias in aliases if normalize_match_text(alias)]
    if not norm_aliases:
        return None
    candidates = _sheet_items(items, width, height)
    # 先精确匹配
    for item in candidates:
        norm_text = normalize_match_text(item.text)
        if norm_text in norm_aliases:
            return item
    # 再允许子串匹配（仅在别名长度 >= 2 且未命中排除规则时启用）
    for item in candidates:
        norm_text = normalize_match_text(item.text)
        if len(norm_text) < 2:
            continue
        for alias in norm_aliases:
            if len(alias) >= 2 and alias in norm_text:
                if _alias_blocked_by_text(alias, norm_text):
                    continue
                return item
    return None


def sheet_ocr_signature(items: Sequence[OcrItem], width: int, height: int) -> tuple[str, ...]:
    ordered = sorted(_sheet_items(items, width, height), key=lambda item: item.cy)
    return tuple(normalize_match_text(item.text) for item in ordered if normalize_match_text(item.text))


def measure_language_sheet_rows(
    items: Sequence[OcrItem],
    width: int,
    height: int,
) -> tuple[int | None, int | None, int]:
    """从语言弹层 OCR 中定位「中文」与「English」的中心 y 与行距。"""

    zh_item = find_sheet_ocr_hit(items, ("中文",), width, height)
    en_item = find_sheet_ocr_hit(items, ("English",), width, height)
    y_zh = zh_item.cy if zh_item is not None else None
    y_en = en_item.cy if en_item is not None else None
    if y_zh is not None and y_en is not None:
        step = y_en - y_zh
        if int(height * 0.035) <= step <= int(height * 0.08):
            return y_zh, y_en, step
    return y_zh, y_en, int(round(height * DEFAULT_LANGUAGE_ROW_STEP_RATIO))


# ---------------------------------------------------------------------------
# ADB 封装
# ---------------------------------------------------------------------------


def find_adb(env: Mapping[str, str] | None = None) -> str | None:
    """按应用、项目和环境变量约定查找 adb。"""

    environment = os.environ if env is None else env
    configured = (environment.get("PHONE_MEDIA_ADB") or "").strip()
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate)
    executable = _platform_executable("adb")
    candidates: list[Path] = []
    python = Path(sys.executable).resolve()
    for parent in (python.parent, python.parent.parent):
        candidates.append(parent / "platform-tools" / executable)
    project_root = _script_project_root()
    if project_root is not None:
        candidates.append(project_root / "platform-tools" / executable)
    discovered = shutil.which(executable)
    if discovered:
        candidates.append(Path(discovered))
    for variable in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        value = environment.get(variable)
        if value:
            candidates.append(Path(value) / "platform-tools" / executable)
    if platform.system() == "Darwin":
        candidates.append(Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / executable)
        candidates.append(Path("/opt/homebrew/bin") / executable)
        candidates.append(Path("/usr/local/bin") / executable)
    elif platform.system() == "Windows":
        local_app_data = environment.get("LOCALAPPDATA")
        if local_app_data:
            candidates.append(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / executable)
    else:
        candidates.append(Path.home() / "Android" / "Sdk" / "platform-tools" / executable)
    return _first_existing(candidates)


class AdbClient:
    """对单台真实 Android 设备的 ADB 封装（一律显式传序列号）。"""

    def __init__(self, adb_path: str, serial: str) -> None:
        self.adb_path = adb_path
        self.serial = serial

    def _run(
        self,
        args: Sequence[str],
        *,
        timeout: float = ADB_TIMEOUT,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        command = [self.adb_path, "-s", self.serial, *args]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise AutomationError(f"ADB 命令超时（{timeout:.0f} 秒）：{' '.join(args[:3])}") from exc
        except FileNotFoundError as exc:
            raise AutomationError(f"找不到 adb：{self.adb_path}") from exc
        except OSError as exc:
            raise AutomationError(f"无法执行 adb：{exc}") from exc
        if check and completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().replace("\n", " ")[:300]
            raise AutomationError(f"ADB 命令失败（{completed.returncode}）：{detail or '无输出'}")
        return completed

    def shell(self, *args: str, timeout: float = ADB_TIMEOUT, check: bool = True) -> str:
        completed = self._run(["shell", *args], timeout=timeout, check=check)
        return (completed.stdout or "").strip()

    def ensure_ready(self) -> None:
        completed = self._run(["get-state"], timeout=15, check=False)
        state = (completed.stdout or "").strip()
        if completed.returncode != 0 or state != "device":
            detail = (completed.stderr or completed.stdout or "").strip() or f"退出码 {completed.returncode}"
            raise AutomationError(
                f"无法连接 Android 设备（{detail}）。请检查数据线、解锁手机并确认 USB 调试授权。"
            )

    def dump_ui(self) -> str:
        """读取当前界面 XML；失败时只重试一次，避免额外等待拖慢流程。"""

        last_error = "无输出"
        for attempt in range(2):
            dump = self._run(["shell", "uiautomator", "dump", "/sdcard/window.xml"], timeout=20, check=False)
            output = (dump.stdout or "").strip()
            if dump.returncode != 0 or "dumped to" not in output:
                last_error = (dump.stderr or output or f"退出码 {dump.returncode}").strip().replace("\n", " ")[:200]
            else:
                cat = self._run(["shell", "cat", "/sdcard/window.xml"], timeout=15, check=False)
                xml = cat.stdout or ""
                if cat.returncode == 0 and "<hierarchy" in xml:
                    return xml
                last_error = "读取界面 XML 失败或内容不完整"
            if attempt == 0:
                time.sleep(0.25)
        raise AutomationError(f"读取手机界面结构失败（uiautomator dump）：{last_error}")

    def screencap_png(self, dest: Path, *, timeout: float = ADB_TIMEOUT) -> Path:
        """截取手机屏幕 PNG，自动剥离多显示器警告前缀。"""

        command = [self.adb_path, "-s", self.serial, "exec-out", "screencap", "-p"]
        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise AutomationError(f"ADB 截屏超时（{timeout:.0f} 秒）。") from exc
        except OSError as exc:
            raise AutomationError(f"无法执行 ADB 截屏：{exc}") from exc
        raw = completed.stdout or b""
        if completed.returncode != 0 or not raw:
            detail = (completed.stderr or b"").decode("utf-8", errors="replace").strip().replace("\n", " ")[:200]
            raise AutomationError(f"ADB 截屏失败（退出码 {completed.returncode}）：{detail or '无数据'}")
        index = raw.find(PNG_SIGNATURE, 0, 4096)
        if index < 0:
            raise AutomationError("ADB 截屏输出不包含有效 PNG 数据。")
        dest.write_bytes(raw[index:])
        return dest

    def tap(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(int(x)), str(int(y)))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 500) -> None:
        self.shell("input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration_ms)))

    def keyevent(self, key: str) -> None:
        self.shell("input", "keyevent", key)


def resolve_serial(adb_path: str, explicit: str | None, env: Mapping[str, str] | None = None) -> str:
    """确定目标 Android 序列号；未指定且在线的设备唯一时自动使用。"""

    environment = os.environ if env is None else env
    serial = (explicit or environment.get("PHONE_DEVICE_SERIAL") or environment.get("ANDROID_SERIAL") or "").strip()
    if serial:
        return serial
    try:
        completed = subprocess.run(
            [adb_path, "devices"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise AutomationError("执行 adb devices 超时。") from exc
    except FileNotFoundError as exc:
        raise AutomationError(f"找不到 adb：{adb_path}") from exc
    except OSError as exc:
        raise AutomationError(f"无法执行 adb devices：{exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip() or f"退出码 {completed.returncode}"
        raise AutomationError(f"执行 adb devices 失败：{detail[:300]}")
    entries: list[tuple[str, str]] = []
    for line in (completed.stdout or "").splitlines()[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith("*"):
            continue
        parts = stripped.split()
        if len(parts) >= 2:
            entries.append((parts[0], parts[1]))
    ready = [serial for serial, state in entries if state == "device"]
    if len(ready) == 1:
        return ready[0]
    if not ready:
        details = "；".join(f"{serial}={state}" for serial, state in entries) or "未发现设备"
        raise AutomationError(
            f"未找到可用的 Android 设备（adb devices：{details}）。请连接并解锁手机，确认 USB 调试授权。"
        )
    listed = "、".join(ready[:5]) + ("…" if len(ready) > 5 else "")
    raise InputError(f"检测到多个已授权 Android 设备（{listed}），请用 --serial 或环境变量 PHONE_DEVICE_SERIAL 指定目标。")


# ---------------------------------------------------------------------------
# 任意国家/语言切换 + 历史浏览流程
# ---------------------------------------------------------------------------


class MultilangRunner:
    """按目标列表顺序切换拼多多国家/地区与语言（中文跳板），访问历史浏览第一个商品。"""

    def __init__(
        self,
        adb: AdbClient,
        stepper: NextStepper,
        *,
        targets: Sequence[TargetSpec] | None = None,
        ocr_helper: str | None = None,
    ) -> None:
        self.adb = adb
        self.stepper = stepper
        self.targets = list(targets) if targets is not None else parse_targets(DEFAULT_TARGETS_RAW)
        self.ocr_helper = ocr_helper
        self.width = 0
        self.height = 0
        self._last_screen: UiScreen | None = None

    # ---------- 底层界面读取、OCR 与点击 ----------

    def _dump_screen(self) -> UiScreen:
        xml = self.adb.dump_ui()
        screen = parse_screen(xml)
        self._last_screen = screen
        if self.width == 0 or self.height == 0:
            self.width = screen.width
            self.height = screen.height
            print(f"  屏幕尺寸：{self.width}×{self.height}", flush=True)
        return screen

    def _ocr_current_sheet(self) -> list[OcrItem]:
        if not self.ocr_helper:
            raise AutomationError(
                "未找到本机 OCR helper（pmd-ocr）；切换任意国家/语言需要它。"
                "请从 macOS Phone Media 控制台运行或设置 PHONE_MEDIA_OCR。"
            )
        with tempfile.TemporaryDirectory(prefix="pmd-lang-ocr-") as directory:
            shot = Path(directory) / "sheet.png"
            self.adb.screencap_png(shot)
            return run_ocr(self.ocr_helper, shot)

    def _scaled_y(self, ratio: float) -> int:
        return int(round(self.height * ratio))

    def _tap_center(self, element: UiElement) -> tuple[int, int]:
        if element.bounds is None:
            raise AutomationError("界面节点缺少可点击坐标。")
        x, y = bounds_center(element.bounds)
        self.adb.tap(x, y)
        return x, y

    def _wait_for_state(self, target: str, *, timeout: float = PAGE_STATE_TIMEOUT, description: str) -> UiScreen:
        deadline = time.monotonic() + max(0.2, timeout)
        last_state = "unknown"
        last_error = ""
        while True:
            try:
                screen = self._dump_screen()
            except AutomationError as exc:
                last_error = str(exc)
                screen = None
            if screen is not None:
                last_state = screen.state
                if last_state == target:
                    return screen
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        suffix = f"；最后一次读取错误：{last_error}" if last_error else ""
        raise AutomationError(f"{description}超时（当前界面：{PAGE_NAMES.get(last_state, last_state)}）{suffix}。")

    def _launch_pdd(self) -> None:
        self.adb._run(
            ["shell", "monkey", "-p", PDD_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1"],
            timeout=15,
            check=False,
        )

    def go_profile(self) -> UiScreen:
        """从任意拼多多页面安全回到个人中心；不在拼多多时自动启动。"""

        deadline = time.monotonic() + PROFILE_WAIT_SECONDS
        last_state = "unknown"
        launches = 0
        while time.monotonic() < deadline:
            try:
                screen = self._dump_screen()
            except AutomationError:
                time.sleep(0.2)
                continue
            if screen.package and screen.package != PDD_PACKAGE:
                if launches >= 2:
                    raise AutomationError(
                        f"当前前台应用不是拼多多（{screen.package}），且自动启动拼多多失败；请先打开拼多多后重试。"
                    )
                print("  拼多多不在前台，正在启动拼多多…", flush=True)
                self._launch_pdd()
                launches += 1
                time.sleep(0.8)
                continue
            last_state = screen.state
            if last_state == "profile":
                return screen
            if has_bottom_nav(screen):
                target = _find_profile_tab(screen)
                if target is not None:
                    self._tap_center(target)
                    time.sleep(0.3)
                    continue
            self.adb.keyevent("KEYCODE_BACK")
            time.sleep(0.3)
        raise AutomationError(f"未能进入拼多多个人中心（当前界面：{PAGE_NAMES.get(last_state, last_state)}）。")

    # ---------- 页面操作 ----------

    def open_settings(self, lang: str | None, *, screen: UiScreen | None = None) -> UiScreen:
        if screen is None:
            screen = self._dump_screen()
        if screen.state != "profile":
            raise AutomationError("当前不在个人中心，无法打开设置。")
        element = find_profile_settings_button(screen, lang)
        if element is None:
            raise AutomationError("未在个人中心找到「设置」按钮。")
        self._tap_center(element)
        return self._wait_for_state("settings", timeout=6.0, description="打开设置页")

    def open_region(self, lang: str | None, *, screen: UiScreen | None = None) -> UiScreen:
        if screen is None:
            screen = self._dump_screen()
        if screen.state != "settings":
            raise AutomationError("当前不在设置页，无法进入国家与地区/语言/币种页面。")
        element = find_settings_region_entry(screen, lang)
        if element is None:
            raise AutomationError("未在设置页找到「国家与地区/语言/币种」入口。")
        self._tap_center(element)
        return self._wait_for_state("region", timeout=6.0, description="打开国家与地区/语言/币种页")

    def _read_region(self) -> RegionValues:
        screen = self._dump_screen()
        if screen.state != "region":
            raise AutomationError(f"当前不在国家/地区/语言页（当前界面：{PAGE_NAMES.get(screen.state, screen.state)}）。")
        self._last_screen = screen
        return read_region_values(screen)

    def _open_picker_sheet(self, which: str) -> None:
        # 调用方刚读取过地区页，直接复用缓存坐标，省掉一次约 2 秒的界面读取。
        screen = self._last_screen
        if screen is None or screen.state != "region":
            screen = self._dump_screen()
        if screen.state != "region":
            raise AutomationError(f"当前不在国家/地区/语言页（当前界面：{PAGE_NAMES.get(screen.state, screen.state)}）。")
        row_x, row_y = region_row_center(screen, which)
        self.adb.tap(row_x, row_y)
        time.sleep(0.4)

    def select_country_in_chinese(self, target: TargetSpec, *, values: RegionValues | None = None) -> RegionValues:
        """在中文界面的国家弹层中滚动并借助 OCR 精确点击目标国家。"""

        if not target.country:
            return values if values is not None else self._read_region()
        if values is None:
            values = self._read_region()
        if _text_matches_aliases(values.country_text, target.country_aliases):
            print(f"  国家/地区已是「{target.country}」，无需重新选择。", flush=True)
            return values
        self._open_picker_sheet("country")
        swipe_start_y = self._scaled_y(COUNTRY_SWIPE_START_Y_RATIO)
        swipe_end_y = self._scaled_y(COUNTRY_SWIPE_END_Y_RATIO)
        for direction_label, start_y, end_y in (
            ("向下", swipe_start_y, swipe_end_y),
            ("向上", swipe_end_y, swipe_start_y),
        ):
            prev_sig: tuple[str, ...] = ()
            unchanged_count = 0
            for page in range(MAX_COUNTRY_SCROLL_PAGES):
                items = self._ocr_current_sheet()
                hit = find_sheet_ocr_hit(items, target.country_aliases, self.width, self.height)
                if hit is not None:
                    print(
                        f"  {direction_label}第 {page + 1} 页 OCR 命中「{hit.text}」({hit.cx},{hit.cy})，点击选择…",
                        flush=True,
                    )
                    self.adb.tap(hit.cx, hit.cy)
                    time.sleep(0.35)
                    values = self._read_region()
                    if _text_matches_aliases(values.country_text, target.country_aliases):
                        return values
                    raise AutomationError(
                        f"点击「{hit.text}」后地区页未显示目标国家「{target.country}」（当前：{shorten(values.country_text, 60) or '未识别'}）。"
                    )
                sig = sheet_ocr_signature(items, self.width, self.height)
                if sig and sig == prev_sig:
                    unchanged_count += 1
                    if unchanged_count >= 2:
                        break
                else:
                    unchanged_count = 0
                prev_sig = sig
                self.adb.swipe(
                    self.width // 2,
                    start_y,
                    self.width // 2,
                    end_y,
                    500,
                )
                time.sleep(0.45)
        self.adb.keyevent("KEYCODE_BACK")
        time.sleep(0.25)
        raise AutomationError(f"在拼多多国家/地区列表中未找到「{target.country}」。")

    def _select_chinese_language_sheet(self) -> RegionValues:
        """从任意语言的语言弹层切回「中文」（OCR 优先，固定比例兜底）。"""

        for attempt in range(2):
            self._open_picker_sheet("language")
            tap_x = self.width // 2
            tap_y = self._scaled_y(LANGUAGE_OPTION_Y_RATIO["zh"])
            if self.ocr_helper:
                items = self._ocr_current_sheet()
                hit = find_sheet_ocr_hit(items, ("中文",), self.width, self.height)
                if hit is not None:
                    tap_x, tap_y = hit.cx, hit.cy
            self.adb.tap(tap_x, tap_y)
            time.sleep(0.35)
            values = self._read_region()
            if _text_matches_aliases(values.language_text, ("中文",)):
                return values
            print(
                f"  选择中文未生效（当前：{shorten(values.language_text, 60) or '未识别'}），重试 {attempt + 1}/2…",
                flush=True,
            )
        raise AutomationError("无法在语言选择器中选择「中文」。")

    def select_language_for_target(self, target: TargetSpec, *, values: RegionValues | None = None) -> RegionValues:
        """在当前国家下选择目标语言：OCR 直接命中优先，否则按动态行距探测并回读 XML。"""

        if values is None:
            values = self._read_region()
        if target.language is not None and _is_language_only_text(values.language_text, target.language_aliases):
            print(f"  语言已是「{shorten(_strip_region_prefix(values.language_text), 40)}」，无需重新选择。", flush=True)
            return values
        self._open_picker_sheet("language")
        sheet_open = True
        items = self._ocr_current_sheet()
        if target.language is not None:
            direct_hit = find_sheet_ocr_hit(items, target.language_aliases, self.width, self.height)
            if direct_hit is not None:
                print(
                    f"  语言弹层 OCR 命中「{direct_hit.text}」({direct_hit.cx},{direct_hit.cy})，点击选择…",
                    flush=True,
                )
                self.adb.tap(direct_hit.cx, direct_hit.cy)
                sheet_open = False
                time.sleep(0.35)
                values = self._read_region()
                if _is_language_only_text(values.language_text, target.language_aliases):
                    return values

        y_zh, y_en, row_step = measure_language_sheet_rows(items, self.width, self.height)
        if y_en is not None:
            base_y = y_en
            start_offset = 1
        elif y_zh is not None:
            base_y = y_zh
            start_offset = 2
        else:
            base_y = self._scaled_y(LANGUAGE_OPTION_Y_RATIO["en"])
            start_offset = 1

        observed: list[str] = []
        for idx_label in (values.language_text,):
            cleaned = _strip_region_prefix(idx_label)
            if cleaned and cleaned not in observed:
                observed.append(cleaned)

        # 从第 3 行（中文/English 之后）开始逐行探测，回读地区页 XML 原文精准确认。
        # 仅与上一轮已探测结果对比，避免默认语言本来就在第 3 行时提前终止而漏探第 4 行。
        prev_probe_norm: str | None = None
        for row_idx in range(2, MAX_LANGUAGE_PROBE_ROWS):
            probe_y = base_y + (row_idx - 2 + start_offset) * row_step
            if probe_y >= int(self.height * 0.96):
                break
            if not sheet_open:
                self._open_picker_sheet("language")
                sheet_open = True
            print(f"  探测语言弹层第 {row_idx + 1} 行 (y={probe_y})…", flush=True)
            self.adb.tap(self.width // 2, probe_y)
            sheet_open = False
            time.sleep(0.35)
            values = self._read_region()
            current_label = _strip_region_prefix(values.language_text)
            if current_label and current_label not in observed:
                observed.append(current_label)
            current_norm = normalize_match_text(current_label)
            if target.language is None:
                if current_label and not _text_matches_aliases(current_label, ("中文", "English")):
                    print(f"  已选中本地语言：{current_label}", flush=True)
                    return values
            elif _is_language_only_text(values.language_text, target.language_aliases):
                print(f"  已确认目标语言：{current_label}", flush=True)
                return values
            if prev_probe_norm is not None and current_norm == prev_probe_norm:
                # 连续点到列表末尾外，选值未变化，停止探测。
                break
            prev_probe_norm = current_norm

        if sheet_open:
            self.adb.keyevent("KEYCODE_BACK")
            time.sleep(0.25)

        found_text = " / ".join(observed) if observed else "无"
        country_hint = f"国家「{target.country}」下" if target.country else "当前国家下"
        wanted = target.language or "非中文/非English的本地语言"
        raise AutomationError(f"{country_hint}未找到目标语言「{wanted}」（实际看到：{found_text}）。")

    def confirm_region_and_wait(self, target: TargetSpec, *, expect_chinese: bool = False) -> UiScreen:
        expected_name = "中文" if expect_chinese else target.display_name
        for attempt in range(2):
            screen = self._last_screen if attempt == 0 else None
            if screen is None or screen.state != "region":
                screen = self._dump_screen()
            confirm = find_region_confirm(screen)
            if confirm is None:
                raise AutomationError("未找到国家与地区页的「确定/OK」按钮。")
            self._tap_center(confirm)
            deadline = time.monotonic() + CONFIRM_TIMEOUT_SECONDS
            last_state = "region"
            last_error = ""
            while time.monotonic() < deadline:
                time.sleep(0.2)
                try:
                    candidate = self._dump_screen()
                except AutomationError as exc:
                    last_error = str(exc)
                    continue
                last_state = candidate.state
                if last_state == "home":
                    if expect_chinese:
                        if is_chinese_ui(candidate):
                            return candidate
                    elif target.language_code in PROFILE_TAB_LABELS:
                        detected = detect_ui_language(candidate)
                        if detected == target.language_code:
                            return candidate
                    elif not is_chinese_ui(candidate):
                        return candidate
            if last_state == "region":
                print("  点击确定后仍停留在国家/地区页，重试一次…", flush=True)
                continue
            suffix = f"；最后一次读取错误：{last_error}" if last_error else ""
            raise AutomationError(
                f"应用设置后未在预期时间内切换到{expected_name}界面（当前界面：{PAGE_NAMES.get(last_state, last_state)}）{suffix}。"
            )
        raise AutomationError(f"应用设置后未能切换到{expected_name}界面。")

    # ---------- 历史浏览第一个商品 ----------

    def _open_history_from_profile(self, lang: str | None, *, screen: UiScreen | None = None) -> UiScreen:
        if screen is None:
            screen = self._dump_screen()
        if screen.state != "profile":
            raise AutomationError("当前不在个人中心，无法打开历史浏览。")
        element = find_profile_history_entry(screen, lang)
        if element is None:
            raise AutomationError("未在个人中心找到「历史浏览」入口。")
        self._tap_center(element)
        return self._wait_for_state("history", timeout=7.0, description="打开历史浏览页")

    def _click_first_history_product(self, language_label: str, *, screen: UiScreen | None = None) -> UiScreen:
        if screen is None or screen.state != "history":
            screen = self._wait_for_state("history", timeout=6.0, description="等待历史浏览页")
        row = first_history_row(screen)
        if row is None or row.bounds is None:
            raise AutomationError("历史浏览页未找到日期分组下的第一条商品（页面结构可能已变化）。")
        left, top, right, bottom = row.bounds
        center_y = (top + bottom) // 2
        image_x = left + max(40, int(screen.width * 0.12))
        print(
            f"  第一条历史商品行：{left},{top} - {right},{bottom}；点击图片区域 ({image_x},{center_y})…",
            flush=True,
        )
        self.adb.tap(image_x, center_y)
        product = self._wait_for_product_after_tap(6.0)
        if product is None:
            content_x = left + int((right - left) * 0.55)
            print("  首次点击未进入商品详情页，改为点击商品信息区域重试…", flush=True)
            self.adb.tap(content_x, center_y)
            product = self._wait_for_product_after_tap(6.0)
        if product is None:
            raise AutomationError("点击历史浏览第一条商品后未进入商品详情页；请确认拼多多界面没有变化。")
        hero = find_product_hero(product)
        if hero is None:
            raise AutomationError("已离开历史浏览页，但未识别到商品详情页顶部商品信息。")
        title = shorten(hero[0], 160)
        print(f"  {language_label}商品详情页已打开：{title}", flush=True)
        return product

    def _wait_for_product_after_tap(self, timeout: float) -> UiScreen | None:
        deadline = time.monotonic() + max(0.3, timeout)
        while True:
            try:
                screen = self._dump_screen()
            except AutomationError:
                screen = None
            if screen is not None and screen.state == "product":
                return screen
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.2)

    def _visit_history_first_product(self, target: TargetSpec, *, start_on_profile: bool) -> str:
        lang = target.language_code
        profile_screen: UiScreen | None = None
        if not start_on_profile:
            profile_screen = self.go_profile()
            if target.is_chinese and not is_chinese_ui(profile_screen):
                raise AutomationError(f"进入个人中心后界面语言不是预期的中文（当前：{language_display(detect_ui_language(profile_screen))}）。")
            print(f"  已进入个人中心（{target.display_name}）。", flush=True)
        history_screen = self._open_history_from_profile(lang, screen=profile_screen)
        print("  历史浏览页已打开。", flush=True)
        # 每个目标仅在跳转到商品详情前等待一次「下一步」，其余页面切换自动完成。
        self.stepper.wait(f"打开历史浏览第一个商品（{target.display_name}）")
        product = self._click_first_history_product(target.display_name, screen=history_screen)
        hero = find_product_hero(product)
        if hero is None:
            raise AutomationError("无法读取当前商品详情页的商品标题。")
        return shorten(hero[0], 160)

    # ---------- 中文跳板与目标切换 ----------

    def _ensure_chinese_ui_from_profile(self, profile_screen: UiScreen) -> None:
        if is_chinese_ui(profile_screen):
            return
        current_lang = detect_ui_language(profile_screen)
        print(f"  当前界面为{language_display(current_lang)}，先切回中文跳板…", flush=True)
        settings_screen = self.open_settings(current_lang, screen=profile_screen)
        region_screen = self.open_region(current_lang, screen=settings_screen)
        values = read_region_values(region_screen)
        if not _text_matches_aliases(values.language_text, ("中文",)):
            self._select_chinese_language_sheet()
        dummy = TargetSpec(
            raw="中文",
            country=None,
            language="中文",
            country_aliases=(),
            language_aliases=("中文",),
            language_code="zh",
            display_name="中文",
        )
        self.confirm_region_and_wait(dummy, expect_chinese=True)
        print("  已切回中文界面。", flush=True)

    def _switch_to_target(self, target: TargetSpec, profile_screen: UiScreen) -> bool:
        """切换到目标国家与语言；返回是否已在个人中心。"""

        if target.is_chinese and target.country is None:
            if is_chinese_ui(profile_screen):
                print("  已在个人中心，当前为中文界面。", flush=True)
                return True
            self._ensure_chinese_ui_from_profile(profile_screen)
            return False

        # 非中文目标或需要指定国家：先确保在中文界面，避免外语国家列表无法滚动或 OCR 无法识别。
        if not is_chinese_ui(profile_screen):
            self._ensure_chinese_ui_from_profile(profile_screen)
            profile_screen = self.go_profile()
        settings_screen = self.open_settings("zh", screen=profile_screen)
        region_screen = self.open_region("zh", screen=settings_screen)
        values = read_region_values(region_screen)
        print(
            f"  当前地区页：国家/地区={shorten(values.country_text, 50) or '未识别'}；语言={shorten(values.language_text, 50) or '未识别'}",
            flush=True,
        )
        changed = False
        if target.country and not _text_matches_aliases(values.country_text, target.country_aliases):
            changed = True
            values = self.select_country_in_chinese(target, values=values)
            print(f"  已选择国家/地区：{shorten(_strip_region_prefix(values.country_text), 40)}", flush=True)
        if target.language is None or not _is_language_only_text(values.language_text, target.language_aliases):
            changed = True
            values = self.select_language_for_target(target, values=values)
            if target.country and not _text_matches_aliases(values.country_text, target.country_aliases):
                print(f"  选择语言后国家/地区变化，重新选择「{target.country}」…", flush=True)
                values = self.select_country_in_chinese(target, values=values)
        if not changed:
            print(f"  国家/地区与语言已是 {target.display_name}，跳过重复确认。", flush=True)
            return False
        print(
            f"  地区页已就绪：{shorten(_strip_region_prefix(values.country_text), 40)} / {shorten(_strip_region_prefix(values.language_text), 40)}",
            flush=True,
        )
        self.confirm_region_and_wait(target, expect_chinese=target.is_chinese)
        print(f"  已切换到 {target.display_name} 界面。", flush=True)
        return False

    # ---------- 主流程 ----------

    def run(self) -> dict[str, str]:
        results: dict[str, str] = {}
        ordered_results: list[tuple[TargetSpec, str]] = []
        total = len(self.targets)
        for index, target in enumerate(self.targets, start=1):
            print("", flush=True)
            print(f"== 阶段 {index}/{total}：{target.display_name} — 访问历史浏览第一个商品 ==", flush=True)
            profile = self.go_profile()
            on_profile = self._switch_to_target(target, profile)
            title = self._visit_history_first_product(target, start_on_profile=on_profile)
            key = target.raw if target.raw not in results else f"{target.raw}#{index}"
            results[key] = title
            ordered_results.append((target, title))

        print("", flush=True)
        print("== 全部完成 ==", flush=True)
        for target, title in ordered_results:
            print(f"{target.display_name} 历史浏览第一个商品：{title}", flush=True)
        print(f"共等待下一步信号 {self.stepper.count} 次；手机停留在 {self.targets[-1].display_name} 商品详情页。", flush=True)
        return results


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------


def _raise_keyboard_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _install_sigterm_handler() -> object | None:
    try:
        return signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    except (AttributeError, OSError, ValueError):
        return None


def _restore_sigterm_handler(previous: object | None) -> None:
    if previous is None:
        return
    try:
        signal.signal(signal.SIGTERM, previous)  # type: ignore[arg-type]
    except (AttributeError, OSError, ValueError):
        pass


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "拼多多任意国家/语言历史浏览：按列表顺序以中文作跳板切换目标国家/语言，"
            "依次打开各语言历史浏览的第一个商品；仅跳转到商品详情前等待控制台「下一步」信号，其余自动完成。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "目标格式示例：\n"
            "  python3 pdd_multilang_history_visit.py --targets \"哈萨克斯坦:Русский, 蒙古:Монгол\"\n"
            "  python3 pdd_multilang_history_visit.py --targets \"越南:Tiếng Việt, English\"\n"
            "\n"
            f"优先级：--targets > 环境变量 {TARGETS_ENV_NAME} > 默认（{DEFAULT_TARGETS_RAW}）。\n"
            "在 Phone Media 自动化控制台里可直接在「目标国家/语言」输入框填写（留空使用默认）。"
        ),
    )
    parser.add_argument("--serial", help="目标 Android 设备序列号（默认取 PHONE_DEVICE_SERIAL / ANDROID_SERIAL）")
    parser.add_argument(
        "--targets",
        help=f"逗号或换行分隔的目标列表（如：日本:日语, 哈萨克斯坦:Русский）；也可通过 {TARGETS_ENV_NAME} 传入",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    print("== 拼多多多语言历史浏览（任意国家/语言 · 中文跳板）==", flush=True)
    print("说明：仅当目标包含中文时访问中文历史；否则中文仅用作国家/语言切换跳板。", flush=True)
    print("步进：仅在跳转到商品详情前（打开历史浏览第一个商品前）等待「下一步」信号（控制台可按 → 推进）。", flush=True)
    try:
        platform_name = (os.environ.get("PHONE_DEVICE_PLATFORM") or "").strip().lower()
        if platform_name and platform_name != "android":
            raise InputError(f"本脚本仅支持 Android 设备；当前自动化目标平台为 {platform_name}。")
        targets, target_source = resolve_targets(args.targets, os.environ)
        adb_path = find_adb()
        if adb_path is None:
            raise AutomationError(
                "未找到 adb；请安装 Android platform-tools，或通过 PHONE_MEDIA_ADB 指定 adb 路径。"
            )
        needs_ocr = any(not (t.is_chinese and t.country is None) for t in targets)
        ocr_helper = find_ocr_helper()
        if needs_ocr and ocr_helper is None:
            raise AutomationError(
                "未找到本机 OCR helper（pmd-ocr）；切换任意国家/语言需要它。"
                "请从 macOS Phone Media 控制台运行或设置 PHONE_MEDIA_OCR。"
            )
        serial = resolve_serial(adb_path, args.serial, os.environ)
        adb = AdbClient(adb_path, serial)
        adb.ensure_ready()
    except InputError as exc:
        print(f"输入错误：{exc}", file=sys.stderr, flush=True)
        return EXIT_INPUT_ERROR
    except AutomationError as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return EXIT_RUNTIME_ERROR
    print(f"目标来源：{target_source}", flush=True)
    print("目标顺序：" + " → ".join(t.display_name for t in targets), flush=True)
    print(f"ADB：{adb_path}", flush=True)
    if ocr_helper:
        print(f"OCR：{ocr_helper}", flush=True)
    stepper = NextStepper()
    runner = MultilangRunner(adb, stepper, targets=targets, ocr_helper=ocr_helper)
    previous_sigterm = _install_sigterm_handler()
    try:
        runner.run()
        return EXIT_OK
    except AutomationError as exc:
        print(f"错误：{exc}", file=sys.stderr, flush=True)
        return EXIT_RUNTIME_ERROR
    except KeyboardInterrupt:
        print("已取消。", flush=True)
        return 130
    finally:
        _restore_sigterm_handler(previous_sigterm)


if __name__ == "__main__":
    sys.exit(main())
