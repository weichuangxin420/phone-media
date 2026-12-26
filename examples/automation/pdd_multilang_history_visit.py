#!/usr/bin/env python3
"""拼多多多语言历史浏览示例脚本：中文 → 老挝语（ภาษาไทย）→ 蒙古语（Монгол）。

效果：
1. 中文界面：进入个人中心 → 历史浏览 → 打开历史浏览第一个商品。
2. 切换到老挝语（App 语言列表中的 ภาษาไทย，即 Thai）并选择老挝，打开历史浏览第一个商品。
3. 切换到蒙古语（Монгол）并选择蒙古，打开历史浏览第一个商品。

步进方式：
- 在 Phone Media 自动化控制台运行时，后端会注入 PHONE_MEDIA_AUTOMATION_CONTROL=1。
  每个步骤开始前脚本打印「等待下一步：…」和一行控制标记 @@PMD_NEXT@@，然后从 stdin
  等待控制台「下一步」按钮写入的 next；用户每点一次按钮执行一步。
- 直接在终端运行时：TTY 下按 Enter 继续；非交互 stdin（重定向/CI）自动继续。
- 页面加载、OCR 或界面重试等内部过程仍条件轮询；用户步骤之间的等待全部由「下一步」
  信号驱动，不再用固定延时推进步骤。

说明：
- 「历史浏览第一个商品」取历史浏览页面中日期分组下方的第一条商品（顶部横向推荐卡片不点）。
- App 中老挝（Laos）可选语言为 中文 / English / ภาษาไทย / ภาษาลาว；按用户确认的目标，
  本脚本选择 ภาษาไทย（Thai，界面中常被称作老挝语），不是 ภาษาลาว。
- 泰语界面的国家/地区列表只显示一项且无法滚动（App 当前版本限制），所以切蒙古语时先在
  地区页切到 English，在 English 界面选择 Mongolia 与 Монгол。
- 脚本为真实 Android 设备设计，不读取模拟数据；所有界面操作都通过 adb/uiautomator 完成。

退出码：0 完成；1 设备、ADB 或界面操作错误；2 参数/平台错误；130 用户中断。
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

PDD_PACKAGE = "com.xunmeng.pinduoduo"
NEXT_SIGNAL_MARKER = "@@PMD_NEXT@@"
NEXT_SIGNAL_COMMAND = "next"
ADB_TIMEOUT = 25.0
PROFILE_WAIT_SECONDS = 25.0
PAGE_STATE_TIMEOUT = 8.0
CONFIRM_TIMEOUT_SECONDS = 16.0

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_INPUT_ERROR = 2

BOUNDS_PATTERN = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
PRIVATE_USE_PATTERN = re.compile(r"[\ue000-\uf8ff]+")
WHITESPACE_PATTERN = re.compile(r"\s+")

Bounds = tuple[int, int, int, int]

PROFILE_SETTINGS_LABELS: dict[str, str] = {
    "zh": "设置",
    "en": "Settings",
    "th": "การตั้งค่า",
    "mn": "Тохиргоо",
}
PROFILE_TAB_LABELS: dict[str, str] = {
    "zh": "个人中心",
    "en": "You",
    "th": "คุณ",
    "mn": "Профайл",
}
HOME_TAB_LABELS: dict[str, str] = {
    "zh": "首页",
    "en": "Home",
    "th": "หน้าแรก",
    "mn": "Нүүр",
}
HISTORY_ENTRY_LABELS: dict[str, str] = {
    "zh": "历史浏览",
    "en": "History",
    "th": "ประวัติ",
    "mn": "Түүх",
}
HISTORY_TITLE_LABELS = {
    "历史浏览",
    "ประวัติการดู",
    "History",
    "Browsing History",
    "Түүх",
}
REGION_ENTRY_LABELS: dict[str, str] = {
    "zh": "国家与地区/语言/币种",
    "en": "Country/Region, Language, Currency",
    "th": "ประเทศ/ภูมิภาค ภาษา และสกุลเงิน",
    "mn": "Улс/Бүс нутаг, хэл, валют",
}
REGION_KEYWORDS = (
    "国家与地区",
    "Country/Region",
    "ประเทศ/ภูมิภาค",
    "Улс/Бүс нутаг",
)
CONFIRM_LABELS = ("确定", "OK", "ตกลง")
LANGUAGE_LABEL_TOKENS: dict[str, str] = {
    "zh": "中文",
    "en": "English",
    "th": "ภาษาไทย",
    "mn": "Монгол",
    "lo": "ภาษาลาว",
}
COUNTRY_LABEL_TOKENS: dict[str, tuple[str, ...]] = {
    "laos": ("老挝", "Laos", "ลาว", "Лаос"),
    "mongolia": ("蒙古", "Mongolia", "Монгол", "มองโกเลีย"),
}
LANGUAGE_NAMES: dict[str, str] = {
    "zh": "中文",
    "en": "English",
    "th": "老挝语（ภาษาไทย / Thai）",
    "mn": "蒙古语（Монгол）",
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

# 语言选择弹层（无 uiautomator 无障碍节点）的相对 y 坐标，按 1200x2670 实测：
# 第 1 行中文 0.616、第 2 行 English 0.670、第 3 行本地语言 0.721、第 4 行 ภาษาลาว 0.773。
LANGUAGE_OPTION_Y_RATIO: dict[str, float] = {
    "zh": 0.616,
    "en": 0.670,
    "th": 0.721,
    "mn": 0.721,
    "lo": 0.773,
}
# 国家/地区选择弹层：打开后位于列表顶部；一次上滑后（2300→1200，500ms）实测
# 老挝行中心 y≈1875、蒙古行中心 y≈2150（1200x2670）。
COUNTRY_SWIPE_START_Y_RATIO = 0.861
COUNTRY_SWIPE_END_Y_RATIO = 0.449
COUNTRY_OPTION_Y_RATIO: dict[str, float] = {
    "laos": 0.7022,
    "mongolia": 0.8052,
}
REGION_COUNTRY_ROW_Y_RATIO = 0.1423
REGION_LANGUAGE_ROW_Y_RATIO = 0.2097


class InputError(ValueError):
    """参数、平台或环境不符合要求。"""


class AutomationError(RuntimeError):
    """真实设备、ADB 或界面状态导致流程无法继续。"""


def clean_text(value: object) -> str:
    """收敛空白并去掉图标私有区字形，便于日志与文本匹配。"""

    if not isinstance(value, str):
        return ""
    return WHITESPACE_PATTERN.sub(" ", PRIVATE_USE_PATTERN.sub("", value)).strip()


def shorten(text: str, limit: int = 140) -> str:
    cleaned = clean_text(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit] + "…"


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

    @property
    def valid(self) -> bool:
        return self.confirm_label is not None and bool(self.language_text or self.country_text)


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
    """历史浏览页面中日期分组下的第一条商品行（宽 1200、高约 366）。"""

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
        if not (1.0 * screen.height * 0.10 <= height <= 0.18 * screen.height):
            continue
        if best is None or (best.bounds is not None and top < best.bounds[1]):
            best = element
    return best


def is_history_page(screen: UiScreen) -> bool:
    return _history_tab_count(screen) >= 3 and first_history_row(screen) is not None


def is_profile_page(screen: UiScreen) -> bool:
    for label in PROFILE_SETTINGS_LABELS.values():
        if find_tappable(screen, (label,), x_min=0.65, y_max=0.15) is not None:
            return True
    return False


def is_settings_page(screen: UiScreen) -> bool:
    for element in screen.elements:
        if element.bounds is None:
            continue
        if not _contains_keyword(element, REGION_KEYWORDS):
            continue
        if _center_in(element, screen, y_min=0.34, y_max=0.5):
            return True
    return False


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


def find_region_confirm(screen: UiScreen) -> UiElement | None:
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        label = clean_text(element.text) or clean_text(element.desc)
        if label not in CONFIRM_LABELS:
            continue
        left, top, right, bottom = bounds
        if left <= screen.width * 0.15 and right >= screen.width * 0.85 and 0.34 * screen.height <= top <= 0.46 * screen.height:
            return element
    return None


def read_region_values(screen: UiScreen) -> RegionValues:
    """读取地区页国家/地区行与语言行的当前值及确认按钮（兼容多语言界面）。"""

    country_text = _band_text(screen, 0.10, 0.135)
    language_text = _band_text(screen, 0.17, 0.205)
    confirm = find_region_confirm(screen)
    confirm_label = (clean_text(confirm.text) or clean_text(confirm.desc)) if confirm is not None else None
    return RegionValues(
        country_text=country_text,
        language_text=language_text,
        country=_country_from_text(country_text),
        language=_token_from_text(language_text, LANGUAGE_LABEL_TOKENS),
        confirm_label=confirm_label,
    )


def is_region_page(screen: UiScreen) -> bool:
    return read_region_values(screen).valid


def _bottom_nav_element(screen: UiScreen, labels: Sequence[str] | set[str]) -> UiElement | None:
    for element in screen.elements:
        bounds = element.bounds
        if bounds is None:
            continue
        center_y = bounds_center(bounds)[1]
        if center_y < screen.height * 0.9:
            continue
        if clean_text(element.text) in labels or clean_text(element.desc) in labels:
            return element
    return None


def has_bottom_nav(screen: UiScreen) -> bool:
    labels = set(PROFILE_TAB_LABELS.values()) | set(HOME_TAB_LABELS.values())
    return _bottom_nav_element(screen, labels) is not None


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
    """根据个人中心设置按钮、底部个人中心 tab 或地区页语言值判断当前界面语言。"""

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


def language_display(code: str | None) -> str:
    if code is None:
        return "未识别"
    return LANGUAGE_NAMES.get(code, code)


def region_row_center(screen: UiScreen, which: str) -> tuple[int, int]:
    if which == "country":
        top_ratio, bottom_ratio = 0.10, 0.135
        fallback_ratio = REGION_COUNTRY_ROW_Y_RATIO
    else:
        top_ratio, bottom_ratio = 0.17, 0.205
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
        """读取当前界面 XML；失败时重试，避免短暂动画导致误判。"""

        last_error = "无输出"
        for attempt in range(3):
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
            if attempt < 2:
                time.sleep(0.4)
        raise AutomationError(f"读取手机界面结构失败（uiautomator dump）：{last_error}")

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
# 多语言历史浏览流程
# ---------------------------------------------------------------------------


class MultilangRunner:
    """中文 → 老挝语（ภาษาไทย）→ 蒙古语（Монгол）依次访问历史浏览第一个商品。"""

    def __init__(self, adb: AdbClient, stepper: NextStepper) -> None:
        self.adb = adb
        self.stepper = stepper
        self.width = 0
        self.height = 0

    # ---------- 底层界面读取与点击 ----------

    def _dump_screen(self) -> UiScreen:
        xml = self.adb.dump_ui()
        screen = parse_screen(xml)
        if self.width == 0 or self.height == 0:
            self.width = screen.width
            self.height = screen.height
            print(f"  屏幕尺寸：{self.width}×{self.height}", flush=True)
        return screen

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
            time.sleep(0.35)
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
                time.sleep(0.4)
                continue
            if screen.package and screen.package != PDD_PACKAGE:
                if launches >= 2:
                    raise AutomationError(
                        f"当前前台应用不是拼多多（{screen.package}），且自动启动拼多多失败；请先打开拼多多后重试。"
                    )
                print("  拼多多不在前台，正在启动拼多多…", flush=True)
                self._launch_pdd()
                launches += 1
                time.sleep(1.2)
                continue
            last_state = screen.state
            if last_state == "profile":
                return screen
            if has_bottom_nav(screen):
                target = _bottom_nav_element(screen, set(PROFILE_TAB_LABELS.values()))
                if target is not None:
                    self._tap_center(target)
                    time.sleep(0.8)
                    continue
            self.adb.keyevent("KEYCODE_BACK")
            time.sleep(0.8)
        raise AutomationError(f"未能进入拼多多个人中心（当前界面：{PAGE_NAMES.get(last_state, last_state)}）。")

    # ---------- 页面操作 ----------

    def open_settings(self, lang: str) -> UiScreen:
        screen = self._dump_screen()
        if screen.state != "profile":
            raise AutomationError("当前不在个人中心，无法打开设置。")
        label = PROFILE_SETTINGS_LABELS.get(lang)
        element = find_tappable(self._dump_screen(), (label,), x_min=0.65, y_max=0.15) if label else None
        if element is None:
            element = find_tappable(screen, tuple(PROFILE_SETTINGS_LABELS.values()), x_min=0.65, y_max=0.15)
        if element is None:
            raise AutomationError("未在个人中心找到「设置」按钮。")
        self._tap_center(element)
        return self._wait_for_state("settings", timeout=6.0, description="打开设置页")

    def open_region(self, lang: str) -> UiScreen:
        screen = self._dump_screen()
        if screen.state != "settings":
            raise AutomationError("当前不在设置页，无法进入国家与地区/语言/币种页面。")
        label = REGION_ENTRY_LABELS.get(lang)
        element = find_tappable(screen, (label,), y_min=0.34, y_max=0.5) if label else None
        if element is None:
            candidates = [el for el in screen.elements if el.bounds is not None and _contains_keyword(el, REGION_KEYWORDS) and _center_in(el, screen, y_min=0.34, y_max=0.5)]
            element = candidates[0] if candidates else None
        if element is None:
            raise AutomationError("未在设置页找到「国家与地区/语言/币种」入口。")
        self._tap_center(element)
        return self._wait_for_state("region", timeout=6.0, description="打开国家与地区/语言/币种页")

    def _read_region(self) -> RegionValues:
        screen = self._dump_screen()
        if screen.state != "region":
            raise AutomationError(f"当前不在国家/地区/语言页（当前界面：{PAGE_NAMES.get(screen.state, screen.state)}）。")
        return read_region_values(screen)

    def select_country(self, target: str) -> RegionValues:
        token_text = " / ".join(COUNTRY_LABEL_TOKENS[target][:2])
        option_y = self._scaled_y(COUNTRY_OPTION_Y_RATIO[target])
        for attempt in range(3):
            screen = self._dump_screen()
            if screen.state != "region":
                raise AutomationError("当前不在国家/地区/语言页，无法选择国家/地区。")
            row_x, row_y = region_row_center(screen, "country")
            self.adb.tap(row_x, row_y)
            time.sleep(0.9)
            self.adb.swipe(
                screen.width // 2,
                self._scaled_y(COUNTRY_SWIPE_START_Y_RATIO),
                screen.width // 2,
                self._scaled_y(COUNTRY_SWIPE_END_Y_RATIO),
                500,
            )
            time.sleep(0.9)
            self.adb.tap(screen.width // 2, option_y)
            time.sleep(0.7)
            values = self._read_region()
            if values.country == target:
                return values
            print(
                f"  国家/地区选择未生效（当前：{shorten(values.country_text, 60) or '未识别'}），重试 {attempt + 1}/3…",
                flush=True,
            )
        raise AutomationError(f"无法通过国家/地区选择器选择「{token_text}」。")

    def select_language(self, target: str) -> RegionValues:
        option_y = self._scaled_y(LANGUAGE_OPTION_Y_RATIO[target])
        token = LANGUAGE_LABEL_TOKENS[target]
        for attempt in range(3):
            screen = self._dump_screen()
            if screen.state != "region":
                raise AutomationError("当前不在国家/地区/语言页，无法选择语言。")
            row_x, row_y = region_row_center(screen, "language")
            self.adb.tap(row_x, row_y)
            time.sleep(0.85)
            self.adb.tap(screen.width // 2, option_y)
            time.sleep(0.7)
            values = self._read_region()
            if values.language == target:
                return values
            print(
                f"  语言选择未生效（当前：{shorten(values.language_text, 60) or '未识别'}），重试 {attempt + 1}/3…",
                flush=True,
            )
        raise AutomationError(f"无法通过语言选择器选择「{token}」。")

    def confirm_region_and_wait(self, expected_lang: str) -> UiScreen:
        expected_name = LANGUAGE_NAMES[expected_lang]
        for attempt in range(2):
            screen = self._dump_screen()
            confirm = find_region_confirm(screen)
            if confirm is None:
                raise AutomationError("未找到国家与地区页的「确定/OK」按钮。")
            self._tap_center(confirm)
            deadline = time.monotonic() + CONFIRM_TIMEOUT_SECONDS
            last_state = "region"
            last_error = ""
            while time.monotonic() < deadline:
                time.sleep(0.5)
                try:
                    candidate = self._dump_screen()
                except AutomationError as exc:
                    last_error = str(exc)
                    continue
                last_state = candidate.state
                if last_state == "home":
                    detected = detect_ui_language(candidate)
                    if detected == expected_lang:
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

    def _open_history_from_profile(self, lang: str) -> UiScreen:
        label = HISTORY_ENTRY_LABELS[lang]
        screen = self._dump_screen()
        if screen.state != "profile":
            raise AutomationError("当前不在个人中心，无法打开历史浏览。")
        element = find_tappable(screen, (label,), y_min=0.25, y_max=0.4)
        if element is None:
            element = find_tappable(screen, tuple(HISTORY_ENTRY_LABELS.values()), y_min=0.25, y_max=0.4)
        if element is None:
            raise AutomationError("未在个人中心找到「历史浏览」入口。")
        self._tap_center(element)
        return self._wait_for_state("history", timeout=7.0, description="打开历史浏览页")

    def _click_first_history_product(self, language_label: str) -> UiScreen:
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
            time.sleep(0.35)
            try:
                screen = self._dump_screen()
            except AutomationError:
                screen = None
            if screen is not None and screen.state == "product":
                return screen
            if time.monotonic() >= deadline:
                return None

    def _visit_history_first_product(self, lang: str, label: str, *, start_on_profile: bool) -> str:
        if not start_on_profile:
            self.stepper.wait(f"进入个人中心（{PROFILE_TAB_LABELS[lang]}）")
            screen = self.go_profile()
            detected = detect_ui_language(screen)
            if detected != lang:
                raise AutomationError(
                    f"进入个人中心后界面语言不是预期的 {LANGUAGE_NAMES[lang]}（当前：{language_display(detected)}）。"
                )
            print(f"  已进入个人中心（{PROFILE_TAB_LABELS[lang]}）。", flush=True)
        history_prompt = (
            "打开「历史浏览」"
            if lang == "zh"
            else f"打开「{HISTORY_ENTRY_LABELS[lang]}」（历史浏览）"
        )
        self.stepper.wait(history_prompt)
        screen = self._open_history_from_profile(lang)
        print("  历史浏览页已打开。", flush=True)
        product_prompt = (
            "打开历史浏览第一个商品"
            if lang == "zh"
            else f"打开历史浏览第一个商品（{label}）"
        )
        self.stepper.wait(product_prompt)
        self._click_first_history_product(label)
        product = self._wait_for_state("product", timeout=3.0, description="确认商品详情页")
        hero = find_product_hero(product)
        if hero is None:
            raise AutomationError("无法读取当前商品详情页的商品标题。")
        return shorten(hero[0], 160)

    # ---------- 语言/地区切换 ----------

    def _switch_to_chinese_from_profile(self, current_lang: str) -> None:
        print("当前界面不是中文，先切换到中文界面…", flush=True)
        self.stepper.wait(f"打开「{PROFILE_SETTINGS_LABELS[current_lang]}」（设置）")
        self.open_settings(current_lang)
        region_prompt = (
            "点击「国家与地区/语言/币种」"
            if current_lang == "zh"
            else f"点击「{REGION_ENTRY_LABELS[current_lang]}」（国家/地区、语言、币种）"
        )
        self.stepper.wait(region_prompt)
        self.open_region(current_lang)
        values = self._read_region()
        print(f"  当前地区页：国家/地区={shorten(values.country_text, 50) or '未识别'}；语言={shorten(values.language_text, 50) or '未识别'}", flush=True)
        if values.language != "zh":
            self.stepper.wait("选择语言「中文」")
            self.select_language("zh")
        screen = self._dump_screen()
        confirm = find_region_confirm(screen)
        confirm_label = clean_text(confirm.text) or clean_text(confirm.desc) if confirm is not None else "确定/OK"
        self.stepper.wait(f"点击「{confirm_label}」并等待切换到中文界面")
        self.confirm_region_and_wait("zh")
        print("已切换到中文界面。", flush=True)

    def _switch_to_thai_from_chinese_product(self) -> None:
        self.stepper.wait("返回个人中心并打开「设置」")
        profile = self.go_profile()
        lang = detect_ui_language(profile)
        if lang is None:
            raise AutomationError("无法识别当前界面语言，不能打开设置。")
        self.open_settings(lang)
        if lang == "zh":
            region_prompt = "点击「国家与地区/语言/币种」"
        else:
            region_prompt = f"点击「{REGION_ENTRY_LABELS[lang]}」（国家/地区、语言、币种）"
        self.stepper.wait(region_prompt)
        self.open_region(lang)
        values = self._read_region()
        print(f"  当前地区页：国家/地区={shorten(values.country_text, 50) or '未识别'}；语言={shorten(values.language_text, 50) or '未识别'}", flush=True)
        if values.country != "laos":
            self.stepper.wait("选择国家/地区「老挝」")
            values = self.select_country("laos")
            print("  已选择国家/地区：老挝。", flush=True)
        else:
            print("  国家/地区已是老挝，无需重新选择。", flush=True)
        self.stepper.wait("选择语言「ภาษาไทย」（老挝语 / Thai）")
        values = self.select_language("th")
        if values.country != "laos":
            print("  选择语言后国家/地区发生变化，重新选择老挝…", flush=True)
            values = self.select_country("laos")
        print("  地区页已选择：老挝 / ภาษาไทย。", flush=True)
        confirm = find_region_confirm(self._dump_screen())
        confirm_label = clean_text(confirm.text) or clean_text(confirm.desc) if confirm is not None else "确定/OK"
        self.stepper.wait(f"点击「{confirm_label}」并等待切换到老挝语（ภาษาไทย）")
        self.confirm_region_and_wait("th")
        print("已切换到老挝语（ภาษาไทย）界面。", flush=True)

    def _switch_to_mongolian_from_thai_product(self) -> None:
        self.stepper.wait("返回个人中心并打开「设置」")
        profile = self.go_profile()
        lang = detect_ui_language(profile)
        if lang is None:
            raise AutomationError("无法识别当前界面语言，不能打开设置。")
        self.open_settings(lang)
        region_prompt = (
            "点击「国家与地区/语言/币种」"
            if lang == "zh"
            else f"点击「{REGION_ENTRY_LABELS.get(lang, REGION_ENTRY_LABELS['en'])}」（国家/地区、语言、币种）"
        )
        self.stepper.wait(region_prompt)
        self.open_region(lang)
        values = self._read_region()
        print(f"  当前地区页：国家/地区={shorten(values.country_text, 60) or '未识别'}；语言={shorten(values.language_text, 60) or '未识别'}", flush=True)
        if values.language != "en":
            self.stepper.wait("选择语言「English」（先切到英语界面，泰语界面无法滚动选择国家）")
            values = self.select_language("en")
            print("  地区页已选择：English。", flush=True)
        else:
            print("  地区页语言已是 English，无需重新选择。", flush=True)
        confirm = find_region_confirm(self._dump_screen())
        confirm_label = clean_text(confirm.text) or clean_text(confirm.desc) if confirm is not None else "OK"
        self.stepper.wait(f"点击「{confirm_label}」并等待切换到 English 界面")
        self.confirm_region_and_wait("en")
        print("已切换到 English 界面。", flush=True)

        self.stepper.wait("进入个人中心（You）并打开「Settings」")
        profile = self.go_profile()
        lang = detect_ui_language(profile)
        if lang != "en":
            raise AutomationError(f"切换后界面语言不是 English（当前：{language_display(lang)}）。")
        self.open_settings(lang)
        self.stepper.wait("点击「Country/Region, Language, Currency」")
        self.open_region(lang)
        values = self._read_region()
        print(f"  当前地区页：国家/地区={shorten(values.country_text, 60) or '未识别'}；语言={shorten(values.language_text, 60) or '未识别'}", flush=True)
        if values.country != "mongolia":
            self.stepper.wait("选择国家/地区「Mongolia」")
            values = self.select_country("mongolia")
            print("  已选择国家/地区：Mongolia。", flush=True)
        else:
            print("  国家/地区已是 Mongolia，无需重新选择。", flush=True)
        self.stepper.wait("选择语言「Монгол」（蒙古语）")
        values = self.select_language("mn")
        if values.country != "mongolia":
            print("  选择语言后国家/地区发生变化，重新选择 Mongolia…", flush=True)
            values = self.select_country("mongolia")
        print("  地区页已选择：Mongolia / Монгол。", flush=True)
        confirm = find_region_confirm(self._dump_screen())
        confirm_label = clean_text(confirm.text) or clean_text(confirm.desc) if confirm is not None else "OK"
        self.stepper.wait(f"点击「{confirm_label}」并等待切换到蒙古语（Монгол）")
        self.confirm_region_and_wait("mn")
        print("已切换到蒙古语（Монгол）界面。", flush=True)

    # ---------- 主流程 ----------

    def run(self) -> dict[str, str]:
        print("", flush=True)
        print("== 阶段 1/3：中文界面访问历史浏览第一个商品 ==")
        self.stepper.wait("检查拼多多是否在个人中心（不在则自动进入个人中心）")
        profile = self.go_profile()
        current_lang = detect_ui_language(profile)
        print(f"  当前界面语言：{language_display(current_lang)}", flush=True)
        if current_lang != "zh":
            if current_lang is None:
                raise AutomationError("无法识别当前拼多多界面语言。请确认拼多多已正常登录并显示个人中心页面。")
            self._switch_to_chinese_from_profile(current_lang)
            titles_zh = self._visit_history_first_product("zh", "中文", start_on_profile=False)
        else:
            print("  已在个人中心，当前为中文界面。", flush=True)
            titles_zh = self._visit_history_first_product("zh", "中文", start_on_profile=True)

        print("", flush=True)
        print("== 阶段 2/3：切换到老挝语（ภาษาไทย）并访问历史浏览第一个商品 ==")
        self._switch_to_thai_from_chinese_product()
        titles_th = self._visit_history_first_product("th", "老挝语（ภาษาไทย）", start_on_profile=False)

        print("", flush=True)
        print("== 阶段 3/3：切换到蒙古语（Монгол）并访问历史浏览第一个商品 ==")
        self._switch_to_mongolian_from_thai_product()
        titles_mn = self._visit_history_first_product("mn", "蒙古语（Монгол）", start_on_profile=False)

        print("", flush=True)
        print("== 全部完成 ==")
        print(f"中文历史浏览第一个商品：{titles_zh}")
        print(f"老挝语（ภาษาไทย）历史浏览第一个商品：{titles_th}")
        print(f"蒙古语（Монгол）历史浏览第一个商品：{titles_mn}")
        print(f"共等待下一步信号 {self.stepper.count} 次；手机停留在蒙古语商品详情页。")
        return {"zh": titles_zh, "th": titles_th, "mn": titles_mn}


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
            "拼多多多语言历史浏览：中文 → 老挝语（ภาษาไทย）→ 蒙古语（Монгол），"
            "依次打开各语言历史浏览的第一个商品；每一步等待控制台「下一步」信号。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 pdd_multilang_history_visit.py --serial <设备序列号>\n"
            "\n"
            "在 Phone Media 的“自动化脚本”控制台里运行时无需参数；点击「下一步」推进每一步。"
        ),
    )
    parser.add_argument("--serial", help="目标 Android 设备序列号（默认取 PHONE_DEVICE_SERIAL / ANDROID_SERIAL）")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    print("== 拼多多多语言历史浏览：中文 → 老挝语 → 蒙古语 ==", flush=True)
    print("目标：依次打开中文、老挝语（ภาษาไทย）、蒙古语（Монгол）历史浏览的第一个商品。", flush=True)
    print("说明：历史浏览第一个商品取日期分组下第一条；老挝语按 App 的 ภาษาไทย（Thai）选择。", flush=True)
    print("步进：每个步骤前等待控制台「下一步」按钮信号。", flush=True)
    try:
        platform_name = (os.environ.get("PHONE_DEVICE_PLATFORM") or "").strip().lower()
        if platform_name and platform_name != "android":
            raise InputError(f"本脚本仅支持 Android 设备；当前自动化目标平台为 {platform_name}。")
        adb_path = find_adb()
        if adb_path is None:
            raise AutomationError(
                "未找到 adb；请安装 Android platform-tools，或通过 PHONE_MEDIA_ADB 指定 adb 路径。"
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
    print(f"ADB：{adb_path}", flush=True)
    stepper = NextStepper()
    runner = MultilangRunner(adb, stepper)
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
