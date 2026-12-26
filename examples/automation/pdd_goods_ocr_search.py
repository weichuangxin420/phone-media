#!/usr/bin/env python3
"""按 goodsId 列表在拼多多 App 搜索商品链接，并用 OCR 查找预期文案。

流程（全部针对真实 Android 手机，不读取任何模拟数据）：
1. 读取 goodsId 列表与预期文案（配置文件、环境变量或命令行参数）。
2. 确认手机前台是拼多多搜索页，搜索输入框存在且已获得焦点。
3. 通过系统剪贴板粘贴 https://mobile.yangkeduo.com/goods.html?goods_id=<id>（不切换输入法），点击搜索。
4. 对商品页截图调用应用提供的 OCR helper，判断是否出现预期文案。
5. 命中即停止，手机停留在该商品页；未命中则按返回键回到搜索页继续下一个。
   全部 goodsId 都未命中时同样回到搜索页，并以退出码 3 结束。

步进方式：
- 在 Phone Media 自动化控制台运行时（后端注入 PHONE_MEDIA_AUTOMATION_CONTROL=1），每个
  用户步骤开始前打印「等待下一步：…」和一行控制标记 @@PMD_NEXT@@，然后等待控制台
  「下一步」按钮信号；收到信号才执行该步骤。
- 直接在终端运行时：TTY 下按 Enter 继续；非交互 stdin（重定向/CI）自动继续。
- 页面跳转、返回搜索页与 OCR 重试属于步骤内部的条件轮询，保留自动等待，不使用固定
  间隔推进用户步骤。

由桌面应用的“自动化脚本”控制台运行时没有 stdin 和参数输入框，默认从脚本同目录的
pdd_goods_ocr_search.config.json 读取 goods_ids 与 expected_text，因此直接编辑该
文件即可；也支持 --goods-ids/--expected-text 或环境变量 PDD_GOODS_IDS /
PDD_EXPECTED_TEXT 覆盖。

退出码：
    0  找到预期文案并停止
    1  设备、ADB、OCR、界面操作或页面状态错误
    2  配置/参数错误，或目标环境不支持
    3  所有 goodsId 均已检查，但 OCR 未找到预期文案
    130 用户中断
"""

from __future__ import annotations

import argparse
import json
import math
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

GOODS_URL_PREFIX = "https://mobile.yangkeduo.com/goods.html?goods_id="
PDD_PACKAGE = "com.xunmeng.pinduoduo"
NEXT_SIGNAL_MARKER = "@@PMD_NEXT@@"
DEFAULT_CONFIG_NAME = "pdd_goods_ocr_search.config.json"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().with_name(DEFAULT_CONFIG_NAME)
DEFAULT_RESULT_TIMEOUT = 15.0
DEFAULT_POLL_INTERVAL = 0.8
OCR_CALL_TIMEOUT = 30.0
ADB_TIMEOUT = 25.0
PAGE_CHANGE_TIMEOUT = 6.0
PAGE_STATE_TIMEOUT = 4.0
RETURN_WAIT_SECONDS = 3.0
MAX_BACK_PRESSES = 3
OCR_HINT_LIMIT = 5
OCR_HINT_LENGTH = 90
OCR_HINT_KEYWORDS = ("发货", "送达", "预计", "后天", "明天", "今日", "当日", "隔日", "小时")

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_INPUT_ERROR = 2
EXIT_NOT_FOUND = 3

GOODS_ID_PATTERN = re.compile(r"[0-9]+")
BOUNDS_PATTERN = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
WHITESPACE_PATTERN = re.compile(r"[\s\u200b\u200c\u200d\ufeff]+")
GOODS_SPLIT_PATTERN = re.compile(r"[,，\s]+")

Bounds = tuple[int, int, int, int]


class InputError(ValueError):
    """配置或参数不符合要求。"""


class AutomationError(RuntimeError):
    """真实设备、工具或界面状态导致流程无法继续。"""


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


@dataclass(frozen=True)
class SearchField:
    text: str
    focused: bool
    bounds: Bounds
    package: str


@dataclass(frozen=True)
class SearchButton:
    bounds: Bounds


@dataclass(frozen=True)
class OcrResult:
    items: list[dict[str, object]]
    elapsed_ms: float | None


@dataclass(frozen=True)
class OcrMatch:
    mode: str
    snippet: str


@dataclass(frozen=True)
class SearchOutcome:
    matched: bool
    match: OcrMatch | None
    attempts: int
    items: list[dict[str, object]]
    elapsed_seconds: float


@dataclass(frozen=True)
class ResolvedInputs:
    goods_ids: list[str]
    expected_text: str
    goods_source: str
    expected_source: str
    config_path: Path | None


# ---------------------------------------------------------------------------
# 输入解析与纯文本/界面结构判定
# ---------------------------------------------------------------------------


def parse_goods_ids(raw: str) -> list[str]:
    """把中英文逗号、空格或换行分隔的 goodsId 解析为去重后的数字列表。"""

    if not isinstance(raw, str):
        raise InputError("goodsId 列表必须是文本，支持中英文逗号、空格和换行分隔。")
    tokens = [token for token in GOODS_SPLIT_PATTERN.split(raw.strip()) if token]
    if not tokens:
        raise InputError("goodsId 列表为空；请至少填写一个数字 goodsId。")
    invalid = [token for token in tokens if not GOODS_ID_PATTERN.fullmatch(token)]
    if invalid:
        preview = "、".join(f"「{token[:30]}」" for token in invalid[:3])
        more = " 等" if len(invalid) > 3 else ""
        raise InputError(f"goodsId 必须只包含数字，发现无效内容：{preview}{more}。")
    unique: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token not in seen:
            seen.add(token)
            unique.append(token)
    return unique


def build_goods_url(goods_id: str) -> str:
    """由已校验的 goodsId 拼接拼多多商品链接。"""

    if not GOODS_ID_PATTERN.fullmatch(goods_id):
        raise InputError(f"goodsId 必须是纯数字：「{goods_id}」。")
    return f"{GOODS_URL_PREFIX}{goods_id}"


def normalize_text(text: str) -> str:
    """OCR 匹配前归一化：统一全半角并去掉空白与零宽字符。"""

    normalized = unicodedata.normalize("NFKC", text)
    return WHITESPACE_PATTERN.sub("", normalized)


def find_ocr_match(items: Sequence[Mapping[str, object]], expected_text: str) -> OcrMatch | None:
    """在 OCR 行中查找预期文案，返回命中的单行或跨行拼接片段。"""

    needle = normalize_text(expected_text)
    if not needle:
        raise InputError("预期文案去掉空白后不能为空。")
    texts: list[tuple[str, str]] = []
    for item in items:
        text = item.get("text")
        if isinstance(text, str):
            texts.append((text, normalize_text(text)))
    for raw, normalized in texts:
        if needle in normalized:
            return OcrMatch(mode="item", snippet=raw.strip())
    joined = "".join(normalized for _, normalized in texts)
    position = joined.find(needle)
    if position >= 0:
        start = max(0, position - 12)
        end = min(len(joined), position + len(needle) + 12)
        return OcrMatch(mode="combined", snippet=joined[start:end])
    return None


def ocr_hint_lines(items: Sequence[Mapping[str, object]], expected_text: str, limit: int = OCR_HINT_LIMIT) -> list[str]:
    """提取便于排查未命中的页面文案（含预期字或发货/送达等关键词）。"""

    expected_chars = set(normalize_text(expected_text))
    expected_threshold = 1 if len(expected_chars) <= 1 else 2
    lines: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = item.get("text")
        if not isinstance(text, str):
            continue
        candidate = text.strip()
        if not candidate or candidate in seen:
            continue
        normalized = normalize_text(candidate)
        expected_hits = sum(1 for character in expected_chars if character in normalized)
        if expected_hits >= expected_threshold or any(
            keyword in normalized for keyword in OCR_HINT_KEYWORDS
        ):
            seen.add(candidate)
            lines.append(candidate[:OCR_HINT_LENGTH])
            if len(lines) >= limit:
                break
    return lines


def parse_bounds(raw: str | None) -> Bounds | None:
    """解析 uiautomator 的 [l,t][r,b] 坐标。"""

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


def _parse_ui(xml: str) -> tuple[ET.Element, list[ET.Element], int, int]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise AutomationError("读取到的手机界面结构不是有效 XML，uiautomator dump 可能被截断。") from exc
    nodes = list(root.iter("node"))
    root_bounds = parse_bounds(root.get("bounds"))
    if root_bounds is None:
        width = 0
        height = 0
        for node in nodes:
            bounds = parse_bounds(node.get("bounds"))
            if bounds is not None:
                width = max(width, bounds[2])
                height = max(height, bounds[3])
        return root, nodes, width, height
    return root, nodes, root_bounds[2], root_bounds[3]


def page_package(xml: str) -> str:
    """返回当前界面最外层节点的应用包名。"""

    _, nodes, _, _ = _parse_ui(xml)
    for node in nodes:
        package = (node.get("package") or "").strip()
        if package:
            return package
    return ""


def find_search_input(xml: str) -> SearchField | None:
    """查找拼多多搜索输入框。

    优先选择 content-desc 含“搜索”的 EditText；若版本差异导致没有该描述，
    仅在顶部区域、可点击且页面同时存在顶部“搜索”按钮时回退到该输入框，
    避免把商品页底部其他输入框误认为搜索框。
    """

    _, nodes, _, height = _parse_ui(xml)
    fallback: SearchField | None = None
    for node in nodes:
        if not (node.get("class") or "").endswith("EditText"):
            continue
        bounds = parse_bounds(node.get("bounds"))
        if bounds is None:
            continue
        field = SearchField(
            text=node.get("text") or "",
            focused=(node.get("focused") or "").lower() == "true",
            bounds=bounds,
            package=node.get("package") or "",
        )
        if "搜索" in (node.get("content-desc") or ""):
            return field
        if (
            fallback is None
            and height > 0
            and bounds[1] < height * 0.2
            and (node.get("clickable") or "").lower() == "true"
        ):
            fallback = field
    if fallback is not None and find_search_button(xml) is not None:
        return fallback
    return None


def find_search_button(xml: str) -> SearchButton | None:
    """查找搜索页顶部可点击的“搜索”按钮。"""

    _, nodes, _, height = _parse_ui(xml)
    if height <= 0:
        return None
    best: Bounds | None = None
    best_key: tuple[int, int] | None = None
    for node in nodes:
        if (node.get("text") or "").strip() != "搜索":
            continue
        if (node.get("clickable") or "").lower() != "true":
            continue
        bounds = parse_bounds(node.get("bounds"))
        if bounds is None or bounds[1] >= height * 0.25:
            continue
        key = (bounds[1], -bounds[2])
        if best_key is None or key < best_key:
            best_key = key
            best = bounds
    return SearchButton(bounds=best) if best is not None else None


def _load_config(path: Path, *, required: bool) -> dict[str, object] | None:
    try:
        exists = path.exists()
    except OSError as exc:
        raise InputError(f"无法检查配置文件：{path}（{exc}）") from exc
    if not exists:
        if required:
            raise InputError(f"找不到配置文件：{path}")
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise InputError(f"读取配置文件失败：{path}（{exc}）") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(
            f"配置文件不是有效 JSON：{path}（第 {exc.lineno} 行第 {exc.colno} 列：{exc.msg}）"
        ) from exc
    if not isinstance(payload, dict):
        raise InputError(f"配置文件顶层必须是 JSON 对象：{path}")
    return payload


def _goods_value_to_text(raw: object, source: str) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, int) and not isinstance(raw, bool):
        return str(raw)
    if isinstance(raw, list):
        parts: list[str] = []
        for item in raw:
            if isinstance(item, (str, int)) and not isinstance(item, bool):
                parts.append(str(item))
            else:
                raise InputError(f"{source} 的 goods_ids 数组只能包含数字字符串或整数。")
        return "\n".join(parts)
    raise InputError(f"{source} 的 goods_ids 必须是分隔文本、字符串数组或整数。")


def resolve_search_inputs(
    *,
    config: str | None = None,
    goods_ids: str | None = None,
    expected_text: str | None = None,
    env: Mapping[str, str] | None = None,
) -> ResolvedInputs:
    """按“命令行 > 环境变量 > 配置文件”的顺序解析输入。"""

    environment = os.environ if env is None else env
    explicit_config = config or (environment.get("PDD_GOODS_OCR_CONFIG") or "").strip() or None
    config_path = Path(explicit_config).expanduser() if explicit_config else DEFAULT_CONFIG_PATH
    loaded_config = _load_config(config_path, required=explicit_config is not None)
    config_source = f"配置文件 {config_path}" if loaded_config is not None else ""

    goods_raw: object | None = None
    goods_source = ""
    if goods_ids is not None:
        goods_raw = goods_ids
        goods_source = "命令行 --goods-ids"
    elif (environment.get("PDD_GOODS_IDS") or "").strip():
        goods_raw = environment["PDD_GOODS_IDS"]
        goods_source = "环境变量 PDD_GOODS_IDS"
    elif loaded_config is not None and "goods_ids" in loaded_config:
        goods_raw = loaded_config["goods_ids"]
        goods_source = config_source
    if goods_raw is None:
        raise InputError(
            f"未提供 goodsId 列表：请编辑 {DEFAULT_CONFIG_PATH} 的 goods_ids 字段，"
            "或使用 --goods-ids / 环境变量 PDD_GOODS_IDS。"
        )
    try:
        parsed_ids = parse_goods_ids(_goods_value_to_text(goods_raw, goods_source))
    except InputError as exc:
        raise InputError(f"{goods_source or 'goodsId 输入'}：{exc}") from exc

    expected_raw: object | None = None
    expected_source = ""
    if expected_text is not None:
        expected_raw = expected_text
        expected_source = "命令行 --expected-text"
    elif (environment.get("PDD_EXPECTED_TEXT") or "").strip():
        expected_raw = environment["PDD_EXPECTED_TEXT"]
        expected_source = "环境变量 PDD_EXPECTED_TEXT"
    elif loaded_config is not None and "expected_text" in loaded_config:
        expected_raw = loaded_config["expected_text"]
        expected_source = config_source
    if expected_raw is None:
        raise InputError(
            f"未提供预期文案：请编辑 {DEFAULT_CONFIG_PATH} 的 expected_text 字段，"
            "或使用 --expected-text / 环境变量 PDD_EXPECTED_TEXT。"
        )
    if not isinstance(expected_raw, str):
        raise InputError(f"{expected_source or '预期文案输入'} 的 expected_text 必须是字符串。")
    expected = expected_raw.strip()
    if not expected or not normalize_text(expected):
        raise InputError(f"{expected_source or '预期文案输入'} 的预期文案去掉空白后不能为空。")

    return ResolvedInputs(
        goods_ids=parsed_ids,
        expected_text=expected,
        goods_source=goods_source,
        expected_source=expected_source,
        config_path=config_path if loaded_config is not None else None,
    )


# ---------------------------------------------------------------------------
# 外部工具定位与 OCR / ADB 调用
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


def find_ocr_helper(env: Mapping[str, str] | None = None) -> str | None:
    """查找与 macOS 版 pmd-ocr 接口一致的 OCR helper。

    应用在 macOS 运行自动化脚本时会注入 PHONE_MEDIA_OCR；终端手动运行时可
    通过同一变量指定，或使用仓库 / 安装版应用内的 helper。
    """

    environment = os.environ if env is None else env
    candidates: list[Path] = []
    configured = (environment.get("PHONE_MEDIA_OCR") or "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    project_root = _script_project_root()
    if project_root is not None:
        candidates.append(project_root / "desktop" / "native" / "pmd-ocr")
    discovered = shutil.which("pmd-ocr")
    if discovered:
        candidates.append(Path(discovered))
    if platform.system() == "Darwin":
        candidates.append(Path("/Applications/Phone Media.app/Contents/Resources/app/native/pmd-ocr"))
        candidates.append(Path.home() / "Applications" / "Phone Media.app/Contents/Resources/app/native/pmd-ocr")
    for candidate in candidates:
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.resolve())
        except OSError:
            continue
    return None


def find_app_python_dir(
    script_file: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """查找随应用提供的 Android 剪贴板组件所在目录（含 android_clipboard_watch.py）。"""

    environment = os.environ if env is None else env
    script_path = (script_file or Path(__file__)).resolve()
    script_dir = script_path.parent
    app_root = script_dir.parents[1] if len(script_dir.parents) > 1 else script_dir.parent
    candidates: list[Path] = []
    configured = (environment.get("PHONE_MEDIA_PYTHON_DIR") or "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    # 安装版/Windows 包：examples/automation 的上一级 resources/app 下是 python/；
    # 开发态：仓库根目录下是 desktop/python/。
    candidates.append(app_root / "python")
    candidates.append(app_root / "desktop" / "python")
    for candidate in candidates:
        try:
            if (candidate / "android_clipboard_watch.py").is_file():
                return candidate.resolve()
        except OSError:
            continue
    return None


def _load_clipboard_watch_class() -> type:
    """延迟加载应用自带的只读控制剪贴板通道，避免脚本导入时依赖桌面端模块。"""

    python_dir = find_app_python_dir()
    if python_dir is None:
        raise AutomationError(
            "未找到 Phone Media 的 Android 剪贴板组件（android_clipboard_watch.py）；"
            "请从安装版应用或仓库 desktop/python 环境运行，或设置 PHONE_MEDIA_PYTHON_DIR。"
        )
    path_text = str(python_dir)
    if path_text not in sys.path:
        sys.path.insert(0, path_text)
    try:
        from android_clipboard_watch import AndroidClipboardWatch  # type: ignore[import-not-found]
    except Exception as exc:  # noqa: BLE001 - 统一转成中文运行错误
        detail = str(exc).strip().replace("\n", " ")[:200]
        raise AutomationError(
            f"加载 Android 剪贴板组件失败：{type(exc).__name__}：{detail or '无详细信息'}"
        ) from exc
    return AndroidClipboardWatch


class ClipboardPaster:
    """经 Phone Media 的只读控制剪贴板通道粘贴文字，不读取或切换系统输入法。"""

    def __init__(self, *, serial: str, adb_path: str) -> None:
        self._serial = serial
        self._adb_path = adb_path
        self._watch: object | None = None

    def start(self) -> None:
        watch_class = _load_clipboard_watch_class()
        try:
            watch = watch_class(
                identifier=self._serial,
                session_id="pdd-ocr",
                adb_path=self._adb_path,
                log=lambda _message: None,
            )
            watch.start()
        except Exception as exc:  # noqa: BLE001 - 统一转成中文运行错误
            detail = str(exc).strip().replace("\n", " ")[:200]
            raise AutomationError(
                f"无法启动 Android 剪贴板通道（不切换输入法粘贴需要它）：{detail or type(exc).__name__}"
            ) from exc
        self._watch = watch

    def paste(self, text: str) -> None:
        watch = self._watch
        if watch is None:
            raise AutomationError("Android 剪贴板通道尚未启动，无法粘贴商品链接。")
        try:
            watch.set_clipboard(text, paste=True)
        except Exception as exc:  # noqa: BLE001 - 统一转成中文运行错误
            detail = str(exc).strip().replace("\n", " ")[:200]
            raise AutomationError(
                f"无法通过剪贴板粘贴商品链接：{detail or type(exc).__name__}"
            ) from exc

    def stop(self) -> None:
        watch, self._watch = self._watch, None
        if watch is None:
            return
        try:
            watch.stop()
        except Exception:  # noqa: BLE001 - 清理阶段不掩盖原始错误
            pass


def run_ocr(helper_path: str, image_path: Path, *, timeout: float = OCR_CALL_TIMEOUT) -> OcrResult:
    """调用 pmd-ocr 识别截图，返回 items 与 helper 自报耗时。"""

    command = [helper_path, "--image", str(image_path)]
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
        raise AutomationError(f"OCR helper 超时（{timeout:.0f} 秒）：{helper_path}") from exc
    except FileNotFoundError as exc:
        raise AutomationError(f"找不到 OCR helper：{helper_path}") from exc
    except OSError as exc:
        raise AutomationError(f"无法执行 OCR helper：{helper_path}（{exc}）") from exc
    detail = (completed.stderr or completed.stdout or "").strip().replace("\n", " ")
    if completed.returncode != 0:
        raise AutomationError(f"OCR helper 执行失败（退出码 {completed.returncode}）：{detail[:300] or '无输出'}")
    try:
        payload = json.loads((completed.stdout or "").strip())
    except json.JSONDecodeError as exc:
        raise AutomationError(f"OCR helper 返回的不是有效 JSON：{detail[:300] or '无输出'}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise AutomationError("OCR helper 输出缺少 items 数组。")
    items = [
        item
        for item in payload["items"]
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    ]
    elapsed = payload.get("elapsedMs")
    elapsed_ms = float(elapsed) if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) else None
    return OcrResult(items=items, elapsed_ms=elapsed_ms)


class AdbClient:
    """对单台真实 Android 设备的 ADB 封装（一律显式传序列号）。"""

    def __init__(self, adb_path: str, serial: str) -> None:
        self.adb_path = adb_path
        self.serial = serial

    def _run(self, args: Sequence[str], *, timeout: float = ADB_TIMEOUT, check: bool = True) -> subprocess.CompletedProcess[str]:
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
                f"无法连接 Android 设备 {self.serial}：{detail}。请检查数据线、解锁手机并确认 USB 调试授权。"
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

    def screenshot_png(self, target: Path) -> None:
        """获取当前屏幕 PNG；兼容部分机型在 PNG 前混入提示文本的情况。"""

        command = [self.adb_path, "-s", self.serial, "exec-out", "screencap", "-p"]
        try:
            completed = subprocess.run(command, capture_output=True, timeout=25)
        except subprocess.TimeoutExpired as exc:
            raise AutomationError("手机截图超时（25 秒）。") from exc
        except FileNotFoundError as exc:
            raise AutomationError(f"找不到 adb：{self.adb_path}") from exc
        except OSError as exc:
            raise AutomationError(f"无法执行 adb 截图：{exc}") from exc
        data = completed.stdout or b""
        stderr = (completed.stderr or b"").decode("utf-8", errors="replace").strip()
        if completed.returncode != 0:
            raise AutomationError(f"手机截图失败（退出码 {completed.returncode}）：{stderr[:300] or '无输出'}")
        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
            index = data.find(b"\x89PNG\r\n\x1a\n", 0, 4096)
            if index < 0:
                raise AutomationError("手机截图失败：返回内容不是有效 PNG。")
            data = data[index:]
        try:
            target.write_bytes(data)
        except OSError as exc:
            raise AutomationError(f"无法保存截图到临时目录：{exc}") from exc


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
# 界面操作流程
# ---------------------------------------------------------------------------


def _focus_search_field(adb: AdbClient, field: SearchField) -> SearchField:
    if field.focused:
        return field
    x, y = bounds_center(field.bounds)
    print(f"  搜索输入框未聚焦，点击输入框 ({x},{y})…", flush=True)
    adb.shell("input", "tap", str(x), str(y))
    time.sleep(0.4)
    xml = adb.dump_ui()
    updated = find_search_input(xml)
    if updated is None:
        raise AutomationError("点击搜索输入框后输入框消失；请确认拼多多停留在搜索页。")
    if not updated.focused:
        raise AutomationError("点击拼多多搜索输入框后仍未获得输入焦点，脚本停止。")
    return updated


def ensure_search_field(adb: AdbClient, *, timeout: float = PAGE_STATE_TIMEOUT) -> SearchField:
    """确认拼多多搜索输入框存在且已聚焦；不在搜索页时给出明确错误。"""

    deadline = time.monotonic() + max(0.1, timeout)
    last_package = ""
    while True:
        xml = adb.dump_ui()
        package = page_package(xml)
        if package:
            last_package = package
            if package != PDD_PACKAGE:
                raise AutomationError(
                    f"当前前台应用不是拼多多（{package}），请先在拼多多打开搜索输入页后再运行。"
                )
        field = find_search_input(xml)
        if field is not None:
            if field.package and field.package != PDD_PACKAGE:
                raise AutomationError(f"当前搜索输入框不属于拼多多（{field.package}），脚本停止。")
            return _focus_search_field(adb, field)
        if time.monotonic() >= deadline:
            break
        time.sleep(0.35)
    raise AutomationError(
        f"未找到拼多多搜索输入框（当前前台：{last_package or '未知'}）；请先在拼多多打开搜索输入页后再运行。"
    )


def type_goods_url(adb: AdbClient, url: str, *, paster: ClipboardPaster) -> SearchField:
    """清空搜索框旧内容，通过剪贴板粘贴链接，并通过界面结构校验结果。"""

    field = find_search_input(adb.dump_ui())
    if field is None:
        raise AutomationError("未找到拼多多搜索输入框，无法粘贴商品链接。")
    field = _focus_search_field(adb, field)
    adb.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    time.sleep(0.15)
    adb.shell("input", "keyevent", "KEYCODE_DEL")
    time.sleep(0.15)
    paster.paste(url)
    time.sleep(0.35)
    field = find_search_input(adb.dump_ui())
    if field is not None and field.text == url:
        return field
    # 某些输入法/Android 版本全选删除无效时，按当前内容长度逐字删除后再粘贴。
    if field is None:
        raise AutomationError("粘贴商品链接后未找到拼多多搜索输入框，脚本停止。")
    current = field.text
    field = _focus_search_field(adb, field)
    adb.shell("input", "keyevent", "KEYCODE_MOVE_END")
    delete_count = min(max(len(current) + 4, 8), 200)
    adb.shell("input", "keyevent", *(["KEYCODE_DEL"] * delete_count))
    time.sleep(0.3)
    paster.paste(url)
    time.sleep(0.35)
    field = find_search_input(adb.dump_ui())
    if field is None or field.text != url:
        shown = field.text[:80] if field is not None else "未找到输入框"
        raise AutomationError(f"无法把商品链接粘贴到拼多多搜索输入框（当前内容：「{shown}」）。")
    return field


def click_search_button(adb: AdbClient) -> tuple[int, int]:
    xml = adb.dump_ui()
    button = find_search_button(xml)
    if button is None:
        field = find_search_input(xml)
        detail = f"（输入框内容：「{field.text[:80]}」）" if field is not None else ""
        raise AutomationError(f"未找到拼多多搜索页顶部的「搜索」按钮{detail}。")
    x, y = bounds_center(button.bounds)
    adb.shell("input", "tap", str(x), str(y))
    return x, y


def _wait_until_search_page_leaves(adb: AdbClient, *, deadline: float) -> bool:
    while True:
        xml = adb.dump_ui()
        package = page_package(xml)
        if package and package != PDD_PACKAGE:
            raise AutomationError(f"点击搜索后前台应用变成了 {package}，脚本停止。")
        if find_search_input(xml) is None:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.3)


def wait_for_result_page(adb: AdbClient, *, url: str, clicked_at: float, deadline: float) -> None:
    """等待离开搜索页；短暂无跳转时重试点击一次搜索按钮。"""

    first_deadline = min(deadline, clicked_at + PAGE_CHANGE_TIMEOUT)
    if _wait_until_search_page_leaves(adb, deadline=first_deadline):
        return
    xml = adb.dump_ui()
    field = find_search_input(xml)
    button = find_search_button(xml)
    if (
        field is not None
        and field.text == url
        and button is not None
        and time.monotonic() < deadline - 1.0
    ):
        x, y = bounds_center(button.bounds)
        print(f"  页面尚未跳转，重新点击「搜索」({x},{y})…", flush=True)
        adb.shell("input", "tap", str(x), str(y))
        if _wait_until_search_page_leaves(adb, deadline=deadline):
            return
    raise AutomationError("点击搜索后页面仍未跳转、停留在拼多多搜索页，脚本停止。")


def search_goods(
    adb: AdbClient,
    ocr_helper: str,
    *,
    paster: ClipboardPaster,
    goods_id: str,
    index: int,
    total: int,
    expected_text: str,
    timeout: float,
    poll_interval: float,
    verbose: bool,
    screen_path: Path,
) -> SearchOutcome:
    """对单个 goodsId 完成输入、搜索、OCR 轮询；未命中时停在该商品页。"""

    url = build_goods_url(goods_id)
    print(f"[{index}/{total}] goodsId={goods_id}", flush=True)
    print(f"  链接：{url}", flush=True)
    ensure_search_field(adb, timeout=3.0)
    type_goods_url(adb, url, paster=paster)
    print("  已清空搜索框旧内容并通过剪贴板粘贴链接，界面结构校验一致。", flush=True)
    x, y = click_search_button(adb)
    clicked_at = time.monotonic()
    deadline = clicked_at + timeout
    print(f"  点击「搜索」({x},{y})，等待商品页加载…", flush=True)
    wait_for_result_page(adb, url=url, clicked_at=clicked_at, deadline=deadline)
    print("  商品页已打开，开始 OCR 识别…", flush=True)
    time.sleep(0.5)

    attempts = 0
    last_items: list[dict[str, object]] = []
    while True:
        attempts += 1
        adb.screenshot_png(screen_path)
        result = run_ocr(ocr_helper, screen_path)
        last_items = result.items
        match = find_ocr_match(result.items, expected_text)
        elapsed = time.monotonic() - clicked_at
        if match is not None:
            print(f"  OCR 第 {attempts} 次命中（{elapsed:.1f} 秒）：{match.snippet[:120]}", flush=True)
            return SearchOutcome(
                matched=True,
                match=match,
                attempts=attempts,
                items=result.items,
                elapsed_seconds=elapsed,
            )
        print(f"  OCR 第 {attempts} 次未命中（{elapsed:.1f} 秒，识别 {len(result.items)} 行）", flush=True)
        if verbose:
            for item in result.items:
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    print(f"    OCR｜{text[:160]}", flush=True)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))

    return SearchOutcome(
        matched=False,
        match=None,
        attempts=attempts,
        items=last_items,
        elapsed_seconds=time.monotonic() - clicked_at,
    )


def return_to_search_page(adb: AdbClient) -> SearchField:
    """按返回键回到拼多多搜索页，最多尝试三次；前台不再是拼多多则立即停止。"""

    for attempt in range(1, MAX_BACK_PRESSES + 1):
        adb.shell("input", "keyevent", "KEYCODE_BACK")
        wait_deadline = time.monotonic() + RETURN_WAIT_SECONDS
        while True:
            xml = adb.dump_ui()
            package = page_package(xml)
            if package and package != PDD_PACKAGE:
                raise AutomationError(f"按返回键后前台应用变成了 {package}，脚本停止。")
            field = find_search_input(xml)
            if field is not None:
                if field.package and field.package != PDD_PACKAGE:
                    raise AutomationError(f"返回后的搜索输入框不属于拼多多（{field.package}），脚本停止。")
                field = _focus_search_field(adb, field)
                print(f"  已按返回键回到拼多多搜索页（第 {attempt} 次返回）。", flush=True)
                return field
            if time.monotonic() >= wait_deadline:
                break
            time.sleep(0.3)
    raise AutomationError(f"连续按 {MAX_BACK_PRESSES} 次返回键后仍未找到拼多多搜索输入框，脚本停止。")


# ---------------------------------------------------------------------------
# 命令行入口
# ---------------------------------------------------------------------------


def _raise_keyboard_interrupt(signum: int, frame: object) -> None:
    """把停止信号转为 KeyboardInterrupt，确保 finally 能回收剪贴板通道。"""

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
            "按 goodsId 列表在拼多多 App 搜索商品链接，用 Phone Media 的 OCR helper 判断"
            "页面是否出现预期文案；命中即停止，否则返回搜索页继续下一个。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python3 pdd_goods_ocr_search.py --goods-ids \"991759644807,1036716899861\" --expected-text 后天达\n"
            "  python3 pdd_goods_ocr_search.py --config ./my-pdd.json\n"
            "\n"
            "在 Phone Media 的“自动化脚本”控制台里运行时无需参数：默认读取脚本同目录的\n"
            f"{DEFAULT_CONFIG_NAME}。"
        ),
    )
    parser.add_argument("--config", help=f"JSON 配置文件路径（默认：{DEFAULT_CONFIG_PATH}）")
    parser.add_argument(
        "--goods-ids",
        help="goodsId 列表，支持中英文逗号、空格、换行分隔（覆盖配置文件与环境变量）",
    )
    parser.add_argument("--expected-text", help="OCR 必须找到的预期文案（覆盖配置文件与环境变量）")
    parser.add_argument("--serial", help="目标 Android 设备序列号（默认取 PHONE_DEVICE_SERIAL / ANDROID_SERIAL）")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_RESULT_TIMEOUT,
        help=f"每个 goodsId 点击搜索后等待 OCR 命中的最长秒数（默认 {DEFAULT_RESULT_TIMEOUT:.0f} 秒）",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL,
        help=f"未命中时两次 OCR 之间的等待秒数（默认 {DEFAULT_POLL_INTERVAL} 秒）",
    )
    parser.add_argument("--verbose", action="store_true", help="每次 OCR 都打印全部识别文本，便于排查")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    try:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise InputError("--timeout 必须是大于 0 的秒数。")
        if not math.isfinite(args.poll_interval) or args.poll_interval <= 0:
            raise InputError("--poll-interval 必须是大于 0 的秒数。")
        inputs = resolve_search_inputs(
            config=args.config,
            goods_ids=args.goods_ids,
            expected_text=args.expected_text,
            env=os.environ,
        )
    except InputError as exc:
        print(f"输入错误：{exc}", file=sys.stderr, flush=True)
        return EXIT_INPUT_ERROR

    print("== 拼多多商品链接搜索 + OCR 匹配 ==", flush=True)
    print(f"goodsId 数量：{len(inputs.goods_ids)}（{inputs.goods_source}）", flush=True)
    print(f"预期文案：「{inputs.expected_text}」（{inputs.expected_source}）", flush=True)
    if inputs.config_path is not None:
        print(f"配置文件：{inputs.config_path}", flush=True)
    print("匹配方式：OCR 文本去除空白后查找预期文案；全部 goodsId 未命中时退出码为 3。", flush=True)

    try:
        platform_name = (os.environ.get("PHONE_DEVICE_PLATFORM") or "").strip().lower()
        if platform_name and platform_name != "android":
            raise InputError(f"本脚本仅支持 Android 设备；当前自动化目标平台为 {platform_name}。")
        adb_path = find_adb()
        if adb_path is None:
            raise AutomationError(
                "未找到 adb；请安装 Android platform-tools，或通过 PHONE_MEDIA_ADB 指定 adb 路径。"
            )
        helper_path = find_ocr_helper()
        if helper_path is None:
            raise AutomationError(
                "未找到 OCR helper；脚本需要与 macOS 版 pmd-ocr 接口一致的 helper（--image 输出 items JSON）。"
                "通过 Phone Media 自动化控制台在 macOS 运行时会自动注入 PHONE_MEDIA_OCR，"
                "也可手动设置 PHONE_MEDIA_OCR 指向 helper 可执行文件。"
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

    print(f"设备：{serial}", flush=True)
    print(f"ADB：{adb_path}", flush=True)
    print(f"OCR：{helper_path}", flush=True)

    stepper = NextStepper()
    with tempfile.TemporaryDirectory(prefix="pdd-goods-ocr-") as temporary_dir:
        screen_path = Path(temporary_dir) / "screen.png"
        previous_sigterm = _install_sigterm_handler()
        try:
            stepper.wait("检查手机是否停在拼多多搜索页（顶部搜索输入框可见）")
            ensure_search_field(adb, timeout=PAGE_STATE_TIMEOUT)
            print("正在准备剪贴板粘贴通道（不切换输入法）…", flush=True)
            paster = ClipboardPaster(serial=serial, adb_path=adb_path)
            try:
                paster.start()
                print("剪贴板粘贴通道已就绪。", flush=True)
                for index, goods_id in enumerate(inputs.goods_ids, 1):
                    stepper.wait(
                        f"输入第 {index}/{len(inputs.goods_ids)} 个商品链接并点击搜索"
                        f"（goodsId={goods_id}）"
                    )
                    outcome = search_goods(
                        adb,
                        helper_path,
                        paster=paster,
                        goods_id=goods_id,
                        index=index,
                        total=len(inputs.goods_ids),
                        expected_text=inputs.expected_text,
                        timeout=args.timeout,
                        poll_interval=args.poll_interval,
                        verbose=args.verbose,
                        screen_path=screen_path,
                    )
                    if outcome.matched and outcome.match is not None:
                        print("", flush=True)
                        print(
                            f"成功：第 {index} 个 goodsId={goods_id} 的页面 OCR 找到预期文案"
                            f"「{inputs.expected_text}」。",
                            flush=True,
                        )
                        print(f"命中片段：「{outcome.match.snippet[:160]}」", flush=True)
                        print(f"链接：{build_goods_url(goods_id)}", flush=True)
                        print(
                            f"点击搜索后用时 {outcome.elapsed_seconds:.1f} 秒，共 OCR {outcome.attempts} 次。",
                            flush=True,
                        )
                        print("已停止，后续 goodsId 不再检查；手机停留在该商品页面。", flush=True)
                        return EXIT_OK

                    print(f"  未命中「{inputs.expected_text}」。", flush=True)
                    hints = ocr_hint_lines(outcome.items, inputs.expected_text)
                    if hints:
                        print("  页面相关 OCR 文案：" + "；".join(f"「{line}」" for line in hints), flush=True)
                    else:
                        print("  页面未识别到含发货/送达等关键词的文案；可加 --verbose 查看全部 OCR 文案。", flush=True)
                    if index < len(inputs.goods_ids):
                        stepper.wait("返回搜索页，准备检查下一个 goodsId")
                        print("  返回搜索页，准备检查下一个 goodsId…", flush=True)
                    else:
                        stepper.wait("返回搜索页并结束")
                        print("  已是最后一个 goodsId，返回搜索页后结束。", flush=True)
                    try:
                        return_to_search_page(adb)
                    except AutomationError as exc:
                        raise AutomationError(
                            f"第 {index} 个 goodsId（{goods_id}）未命中后返回搜索页失败：{exc}"
                        ) from exc
            finally:
                paster.stop()

            print("", flush=True)
            print(
                f"未找到：{len(inputs.goods_ids)} 个 goodsId 的页面 OCR 均未出现预期文案"
                f"「{inputs.expected_text}」。",
                flush=True,
            )
            print("已停止，手机停留在拼多多搜索页。", flush=True)
            return EXIT_NOT_FOUND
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
