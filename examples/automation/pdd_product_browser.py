#!/usr/bin/env python3
"""拼多多商品访问脚本：按 goodsId 批量访问商详，或循环浏览首页信息流。

两种运行模式：
1. 指定 goodsId：按列表顺序在拼多多 App 中搜索商品链接并逐个进入商品详情页
   （NewPageActivity），停留 detail-seconds 后返回搜索页继续下一个。goodsId 默认读取
   脚本同目录的 pdd_product_browser.config.json 的 goods_ids 字段；也支持
   --goods-ids 或环境变量 PDD_GOODS_IDS 覆盖（优先级：命令行 > 环境变量 > 配置文件）。
2. 未提供 goodsId（配置为空或不存在）：保持原行为，循环点击拼多多首页商品、停留后
   返回并上滑加载新商品，--max-products 0 持续运行。

前置条件（应用不会自动安装组件、不会启动 Appium Server，也不会联网下载依赖）：
- Android 真机已解锁并授权 USB 调试，拼多多已登录；需要可执行的 adb。
- Appium Server 运行在 --server（默认 http://127.0.0.1:4723），且已安装 UiAutomator2 驱动。
- 运行本脚本的 Python 必须能导入 Appium-Python-Client（appium）与 selenium；安装版控制台的
  `.py` 使用应用自带 Python，默认不包含这些第三方包，需自行准备可导入它们的解释器环境。
- 控制台运行时优先使用注入的 PHONE_DEVICE_SERIAL / ANDROID_SERIAL，并先用 adb 校验该设备在线；
  仅当二者都没有时才自动发现唯一在线 Android 设备。PHONE_DEVICE_PLATFORM 非 android（如 iPhone）
  时会直接给出中文错误。
- 首页循环模式要求手机停在拼多多首页；goodsId 模式会从当前拼多多页面（首页/搜索页/商详）
  尝试进入搜索页并逐个搜索，若无法自动进入会给出中文提示。应用不读取 config.properties。
- 退出码：0 正常完成、1 运行/设备/Appium/界面错误、2 goodsId 配置或参数错误、
  130 中断；goodsId 模式部分商品失败时继续处理并在结束时返回 1。日志与错误不打印设备标识。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from appium import webdriver
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.support.ui import WebDriverWait

try:
    # Appium Python Client 2+
    from appium.options.android import UiAutomator2Options
except ImportError:  # pragma: no cover - 兼容机器上已有的旧版0.x客户端
    UiAutomator2Options = None


PDD_PACKAGE = "com.xunmeng.pinduoduo"
PRODUCT_TITLE_ID = f"{PDD_PACKAGE}:id/tv_title"
HOME_ACTIVITY_SUFFIX = "HomeActivity"
DETAIL_ACTIVITY_SUFFIX = "NewPageActivity"
WAIT_POLL_SECONDS = 2.0
MIN_SCROLL_PAUSE_SECONDS = 1.5
GOODS_URL_PREFIX = "https://mobile.yangkeduo.com/goods.html?goods_id="
GOODS_ID_PATTERN = re.compile(r"[0-9]+")
GOODS_SPLIT_PATTERN = re.compile(r"[,，\s]+")
BOUNDS_PATTERN = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")
DEFAULT_CONFIG_NAME = "pdd_product_browser.config.json"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().with_name(DEFAULT_CONFIG_NAME)
ADB_TIMEOUT = 25.0
PAGE_STATE_TIMEOUT = 4.0
RETURN_WAIT_SECONDS = 3.0
MAX_BACK_PRESSES = 3

LOG = logging.getLogger("pdd-browser")

ENV_PLATFORM = "PHONE_DEVICE_PLATFORM"
ENV_SERIAL_KEYS = ("PHONE_DEVICE_SERIAL", "ANDROID_SERIAL")
ENV_GOODS_IDS = "PDD_GOODS_IDS"
ENV_CONFIG = "PDD_PRODUCT_BROWSER_CONFIG"

Bounds = tuple[int, int, int, int]


class InputError(ValueError):
    """goodsId 配置或参数不符合要求。"""


@dataclass(frozen=True)
class Product:
    key: str
    name: str
    element: object
    x: int
    y: int


def find_adb() -> str:
    """定位 adb；找不到时给出清晰中文错误。"""
    adb = shutil.which("adb")
    if not adb:
        raise RuntimeError(
            "找不到adb，请先把Android platform-tools加入PATH，或传--udid"
        )
    return adb


def ensure_android_platform(env: Mapping[str, str] | None = None) -> None:
    """控制台选择 iPhone 等非 Android 设备时立即报中文错误。"""
    values = os.environ if env is None else env
    platform = (values.get(ENV_PLATFORM) or "").strip().lower()
    if platform in ("", "android"):
        return
    if platform == "ios":
        raise RuntimeError(
            "该脚本只支持 Android 设备，当前控制台选中的是 iPhone；"
            "请先切换到 Android 设备后重试"
        )
    raise RuntimeError(
        f"该脚本只支持 Android 设备，当前设备平台为{platform or '未知'}；"
        "请先切换到 Android 设备后重试"
    )


def injected_serial(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """读取控制台注入的设备序列号，优先 PHONE_DEVICE_SERIAL，其次 ANDROID_SERIAL。"""
    values = os.environ if env is None else env
    for key in ENV_SERIAL_KEYS:
        value = (values.get(key) or "").strip()
        if value:
            return value, key
    return None, None


def is_adb_device_online(serial: str) -> bool:
    """通过 adb -s <serial> get-state 校验控制台注入的设备当前在线且已授权。"""
    adb = find_adb()
    try:
        result = subprocess.run(
            [adb, "-s", serial, "get-state"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
    except OSError as exc:
        raise RuntimeError(
            "无法执行adb校验设备在线状态，请检查Android platform-tools"
        ) from exc
    return result.returncode == 0 and result.stdout.strip() == "device"


def resolve_target_udid(
    cli_udid: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    check_online: Callable[[str], bool] | None = None,
    discover: Callable[[], str] | None = None,
) -> str:
    """选择目标设备：--udid > 控制台注入序列号（须在线）> 自动发现唯一在线设备。"""
    values = os.environ if env is None else env
    ensure_android_platform(values)
    if cli_udid:
        return cli_udid
    serial, _key = injected_serial(values)
    if serial:
        checker = is_adb_device_online if check_online is None else check_online
        if not checker(serial):
            raise RuntimeError(
                "控制台指定的 Android 设备当前不在线；"
                "请检查 USB 连接、解锁设备并允许 USB 调试后重试"
            )
        return serial
    lister = discover_single_android_device if discover is None else discover
    return lister()


def collect_device_identifiers(env: Mapping[str, str] | None = None) -> list[str]:
    """收集环境中的设备标识，仅用于异常日志脱敏。"""
    values = os.environ if env is None else env
    identifiers: list[str] = []
    for key in ENV_SERIAL_KEYS:
        value = (values.get(key) or "").strip()
        if value and value not in identifiers:
            identifiers.append(value)
    return identifiers


def redact_device_ids(text: str, device_ids: Iterable[str]) -> str:
    """将异常/日志文本中出现的设备标识替换为 ***，避免写入控制台日志。"""
    redacted = text
    for identifier in sorted({value for value in device_ids if value}, key=len, reverse=True):
        redacted = redacted.replace(identifier, "***")
    return redacted


@dataclass(frozen=True)
class GoodsInputs:
    goods_ids: list[str]
    source: str
    config_path: Path | None


def parse_goods_ids(raw: str) -> list[str]:
    """把逗号/空格/换行分隔的 goodsId 解析为去重后的数字列表；空文本返回空列表。"""
    if not isinstance(raw, str):
        raise InputError("goodsId 列表必须是文本，支持中英文逗号、空格和换行分隔。")
    tokens = [token for token in GOODS_SPLIT_PATTERN.split(raw.strip()) if token]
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


def goods_value_to_text(raw: object, source: str) -> str:
    """把配置中的 goods_ids（文本、整数或数组）转换为待解析文本。"""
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


def load_config_file(path: Path, *, required: bool) -> dict[str, object] | None:
    """读取 goodsId JSON 配置；默认文件缺失时返回 None，显式指定缺失则报错。"""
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


def build_goods_url(goods_id: str) -> str:
    """由已校验的 goodsId 拼接拼多多商品链接。"""
    if not GOODS_ID_PATTERN.fullmatch(goods_id):
        raise InputError(f"goodsId 必须是纯数字：「{goods_id}」。")
    return f"{GOODS_URL_PREFIX}{goods_id}"


def resolve_goods_inputs(
    *,
    config: str | None = None,
    goods_ids: str | None = None,
    env: Mapping[str, str] | None = None,
) -> GoodsInputs:
    """按“命令行 > 环境变量 > 配置文件”的顺序解析 goodsId；未配置时返回空列表（首页循环模式）。"""
    environment = os.environ if env is None else env
    explicit_config = (config or "").strip() or (environment.get(ENV_CONFIG) or "").strip() or None
    config_path = Path(explicit_config).expanduser() if explicit_config else DEFAULT_CONFIG_PATH
    loaded_config = load_config_file(config_path, required=explicit_config is not None)
    config_source = f"配置文件 {config_path}" if loaded_config is not None else ""

    raw: object | None = None
    source = ""
    if goods_ids is not None:
        raw = goods_ids
        source = "命令行 --goods-ids"
    elif (environment.get(ENV_GOODS_IDS) or "").strip():
        raw = environment[ENV_GOODS_IDS]
        source = f"环境变量 {ENV_GOODS_IDS}"
    elif loaded_config is not None and "goods_ids" in loaded_config:
        raw = loaded_config["goods_ids"]
        source = config_source

    if raw is None:
        return GoodsInputs(goods_ids=[], source="", config_path=config_path if loaded_config is not None else None)
    try:
        parsed = parse_goods_ids(goods_value_to_text(raw, source))
    except InputError as exc:
        raise InputError(f"{source or 'goodsId 输入'}：{exc}") from exc
    return GoodsInputs(
        goods_ids=parsed,
        source=source if parsed else "",
        config_path=config_path if loaded_config is not None else None,
    )


def discover_single_android_device() -> str:
    """当只连接一台在线 Android 设备时自动返回其序列号；错误信息不打印设备标识。"""
    adb = find_adb()
    result = subprocess.run(
        [adb, "devices"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    devices = []
    for line in result.stdout.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 2 and fields[1] == "device":
            devices.append(fields[0])

    if len(devices) != 1:
        raise RuntimeError(
            "需要且只能自动识别1台在线 Android 设备，"
            f"当前识别到{len(devices)}台；请使用--udid明确指定"
        )
    return devices[0]


LEGACY_CONNECT_TIMEOUT_SECONDS = 30


def configure_legacy_connection_timeout(seconds: int = LEGACY_CONNECT_TIMEOUT_SECONDS) -> None:
    """旧版 selenium 3.141 + urllib3 2.x 的默认超时是 socket 哨兵对象，池化连接会报类型错误；
    仅在走 Appium 0.x 回退分支时把连接超时显式设为数值。"""
    try:
        from selenium.webdriver.remote.remote_connection import RemoteConnection
    except Exception:
        return
    try:
        RemoteConnection.set_timeout(seconds)
    except Exception:
        pass


def create_driver(server_url: str, udid: str):
    """创建UiAutomator2会话，同时保留当前拼多多页面和登录状态。"""
    capabilities = {
        "platformName": "Android",
        "appium:automationName": "UiAutomator2",
        "appium:udid": udid,
        "appium:noReset": True,
        "appium:dontStopAppOnReset": True,
        "appium:newCommandTimeout": 3600,
    }

    if UiAutomator2Options is not None:
        options = UiAutomator2Options().load_capabilities(capabilities)
        driver = webdriver.Remote(command_executor=server_url, options=options)
    else:
        legacy_capabilities = {
            "platformName": "Android",
            "automationName": "UiAutomator2",
            "udid": udid,
            "noReset": True,
            "dontStopAppOnReset": True,
            "newCommandTimeout": 3600,
        }
        configure_legacy_connection_timeout()
        driver = webdriver.Remote(
            command_executor=server_url,
            desired_capabilities=legacy_capabilities,
        )

    # 页面动画会使UiAutomator2长时间等待空闲，由本脚本统一控制超时。
    driver.update_settings(
        {
            "waitForIdleTimeout": 0,
            "waitForSelectorTimeout": 0,
        }
    )
    LOG.info("已关闭UiAutomator2空闲等待和选择器隐式等待")
    return driver


def element_attribute(element, name: str) -> str:
    """读取元素属性，元素刷新时返回空字符串。"""
    try:
        return (element.get_attribute(name) or "").strip()
    except (StaleElementReferenceException, WebDriverException):
        return ""


def visible_products(driver) -> list[Product]:
    """采集当前屏可操作的商品标题，并排除底部导航栏覆盖区域。"""
    window = driver.get_window_size()
    screen_height = int(window["height"])
    safe_top = int(screen_height * 0.30)
    safe_bottom = int(screen_height * 0.91)

    products: list[Product] = []
    for element in driver.find_elements("id", PRODUCT_TITLE_ID):
        try:
            rect = element.rect
            if rect["width"] <= 0 or rect["height"] <= 0:
                continue
            center_x = int(rect["x"] + rect["width"] / 2)
            center_y = int(rect["y"] + rect["height"] / 2)
            if not (safe_top < center_y < safe_bottom):
                continue

            full_title = element_attribute(element, "content-desc")
            short_title = (
                "" if full_title else element_attribute(element, "text")
            )
            name = full_title or short_title or "未命名商品"
            column = 0 if center_x < window["width"] / 2 else 1
            key = full_title or f"{short_title}|column={column}"
            products.append(
                Product(
                    key=key,
                    name=name,
                    element=element,
                    x=center_x,
                    y=center_y,
                )
            )
        except (StaleElementReferenceException, WebDriverException):
            continue

    return sorted(products, key=lambda item: (item.y, item.x))


def wait_for_home(driver, timeout: float) -> bool:
    """首页判据：首页Activity与至少一个商品标题同时存在。"""

    def is_home(current_driver):
        on_home_activity = current_driver.current_activity.endswith(
            HOME_ACTIVITY_SUFFIX
        )
        return on_home_activity and bool(
            current_driver.find_elements("id", PRODUCT_TITLE_ID)
        )

    try:
        return bool(
            WebDriverWait(
                driver,
                timeout,
                poll_frequency=WAIT_POLL_SECONDS,
            ).until(is_home)
        )
    except TimeoutException:
        return False


def wait_for_detail(driver, timeout: float) -> bool:
    """等待进入NewPageActivity；进入后即判定商品访问成功。"""

    def is_detail(current_driver):
        return current_driver.current_activity.endswith(
            DETAIL_ACTIVITY_SUFFIX
        )

    try:
        return bool(
            WebDriverWait(
                driver,
                timeout,
                poll_frequency=WAIT_POLL_SECONDS,
            ).until(is_detail)
        )
    except TimeoutException:
        return False


@dataclass(frozen=True)
class SearchField:
    text: str
    focused: bool
    bounds: Bounds
    package: str


@dataclass(frozen=True)
class SearchButton:
    bounds: Bounds


def parse_bounds(raw: str | None) -> Bounds | None:
    """解析 uiautomator bounds 字符串；无效或空区域返回 None。"""
    if not raw:
        return None
    match = BOUNDS_PATTERN.fullmatch(raw.strip())
    if match is None:
        return None
    left, top, right, bottom = (int(part) for part in match.groups())
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def bounds_center(bounds: Bounds) -> tuple[int, int]:
    left, top, right, bottom = bounds
    return ((left + right) // 2, (top + bottom) // 2)


def parse_ui(xml: str) -> tuple[list[ET.Element], int, int]:
    """解析 uiautomator dump XML，返回节点列表和屏幕宽高。"""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise RuntimeError("读取到的手机界面结构不是有效 XML，uiautomator dump 可能被截断。") from exc
    nodes = list(root.iter("node"))
    root_bounds = parse_bounds(root.get("bounds"))
    if root_bounds is not None:
        return nodes, root_bounds[2], root_bounds[3]
    width = 0
    height = 0
    for node in nodes:
        bounds = parse_bounds(node.get("bounds"))
        if bounds is not None:
            width = max(width, bounds[2])
            height = max(height, bounds[3])
    return nodes, width, height


def page_package(xml: str) -> str:
    """返回当前界面节点所属的应用包名。"""
    nodes, _, _ = parse_ui(xml)
    for node in nodes:
        package = (node.get("package") or "").strip()
        if package:
            return package
    return ""


def find_search_input(nodes: Sequence[ET.Element], width: int, height: int) -> SearchField | None:
    """查找拼多多搜索输入框；仅当顶部存在可点击「搜索」按钮时才接受回退节点。"""
    del width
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
    if fallback is not None and find_search_button(nodes, height) is not None:
        return fallback
    return None


def find_search_button(nodes: Sequence[ET.Element], height: int) -> SearchButton | None:
    """查找拼多多搜索页顶部可点击的「搜索」按钮。"""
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


def find_home_search_entry(nodes: Sequence[ET.Element], width: int, height: int) -> Bounds | None:
    """在拼多多首页顶部定位搜索栏入口（宽节点优先）。"""
    del width
    best: Bounds | None = None
    best_key: tuple[int, int, int] | None = None
    for node in nodes:
        bounds = parse_bounds(node.get("bounds"))
        if bounds is None:
            continue
        if height > 0 and bounds[1] > height * 0.2:
            continue
        text = (node.get("text") or "").strip()
        desc = (node.get("content-desc") or "").strip()
        resource_id = (node.get("resource-id") or "").lower()
        clickable = (node.get("clickable") or "").lower() == "true"
        is_search = "搜索" in text or "搜索" in desc or ("search" in resource_id and clickable)
        if not is_search:
            continue
        width_px = bounds[2] - bounds[0]
        key = (-width_px, bounds[1], bounds[0])
        if best_key is None or key < best_key:
            best_key = key
            best = bounds
    return best


class AdbClient:
    """对单台真实 Android 设备的 ADB 封装（一律显式传序列号，错误信息不含序列号）。"""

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
            raise RuntimeError(f"ADB 命令超时（{timeout:.0f} 秒）：{' '.join(args[:3])}") from exc
        except FileNotFoundError as exc:
            raise RuntimeError("找不到 adb，请先安装 Android platform-tools 并加入 PATH") from exc
        except OSError as exc:
            raise RuntimeError(f"无法执行 adb：{exc}") from exc
        if check and completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip().replace("\n", " ")[:300]
            raise RuntimeError(f"ADB 命令失败（{completed.returncode}）：{detail or '无输出'}")
        return completed

    def shell(self, *args: str, timeout: float = ADB_TIMEOUT, check: bool = True) -> str:
        completed = self._run(["shell", *args], timeout=timeout, check=check)
        return (completed.stdout or "").strip()

    def dump_ui(self) -> str:
        """读取当前界面 XML；短暂失败时重试。"""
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
        raise RuntimeError(f"读取手机界面结构失败（uiautomator dump）：{last_error}")

    def tap(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(x), str(y))


def current_activity(driver) -> str:
    """读取当前 Activity 名；失败时返回空字符串。"""
    try:
        return str(driver.current_activity or "")
    except Exception:
        return ""


def focus_search_field(adb: AdbClient, field: SearchField) -> SearchField:
    """确认搜索输入框已聚焦；未聚焦时点击一次并复查。"""
    if field.focused:
        return field
    x, y = bounds_center(field.bounds)
    LOG.info("点击拼多多搜索输入框：(%d, %d)", x, y)
    adb.tap(x, y)
    time.sleep(0.4)
    nodes, width, height = parse_ui(adb.dump_ui())
    updated = find_search_input(nodes, width, height)
    if updated is None:
        raise RuntimeError("点击搜索输入框后输入框消失；请确认拼多多停留在搜索页。")
    if not updated.focused:
        raise RuntimeError("点击拼多多搜索输入框后仍未获得输入焦点，请确认手机未锁屏且无弹窗遮挡。")
    return updated


def ensure_goods_search_page(driver, adb: AdbClient, *, timeout: float = PAGE_STATE_TIMEOUT) -> SearchField:
    """确保拼多多停留在搜索输入页：首页点击搜索入口，商详/其他页有限次返回。"""
    deadline = time.monotonic() + max(timeout, PAGE_STATE_TIMEOUT)
    last_package = ""
    launched = False
    back_presses = 0
    while time.monotonic() < deadline:
        xml = adb.dump_ui()
        package = page_package(xml)
        if package:
            last_package = package
        nodes, width, height = parse_ui(xml)
        if last_package and last_package != PDD_PACKAGE:
            if launched:
                raise RuntimeError(
                    f"当前前台应用不是拼多多（{last_package}），无法访问商品；请先打开拼多多后重试。"
                )
            LOG.info("当前前台不是拼多多，尝试打开拼多多 App")
            try:
                adb.shell("monkey", "-p", PDD_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1", timeout=15)
            except RuntimeError as exc:
                raise RuntimeError("无法自动打开拼多多 App，请先手动打开拼多多并停在首页或搜索页后重试。") from exc
            launched = True
            time.sleep(1.5)
            continue
        field = find_search_input(nodes, width, height)
        button = find_search_button(nodes, height)
        if field is not None and button is not None:
            return focus_search_field(adb, field)
        activity = current_activity(driver)
        if not activity or activity.endswith(HOME_ACTIVITY_SUFFIX):
            entry = find_home_search_entry(nodes, width, height)
            if entry is not None:
                x, y = bounds_center(entry)
                LOG.info("点击拼多多首页搜索入口：(%d, %d)", x, y)
                adb.tap(x, y)
                time.sleep(1.0)
                continue
        if back_presses >= MAX_BACK_PRESSES:
            break
        back_presses += 1
        LOG.info("尝试返回上一页以进入拼多多搜索页（第%d次）", back_presses)
        try:
            driver.back()
        except WebDriverException:
            adb.shell("input", "keyevent", "KEYCODE_BACK")
        time.sleep(1.0)
    raise RuntimeError(
        f"未能进入拼多多搜索页（当前前台：{last_package or '未知'}）；"
        "请先打开拼多多首页或搜索页，并确认未锁屏、无弹窗遮挡后重试。"
    )


def type_goods_url(adb: AdbClient, url: str) -> SearchField:
    """清空搜索框旧内容，输入商品链接，并通过界面结构校验写入结果。"""
    adb.shell("input", "keycombination", "KEYCODE_CTRL_LEFT", "KEYCODE_A")
    time.sleep(0.15)
    adb.shell("input", "keyevent", "KEYCODE_DEL")
    time.sleep(0.15)
    adb.shell("input", "text", url)
    time.sleep(0.45)
    nodes, width, height = parse_ui(adb.dump_ui())
    field = find_search_input(nodes, width, height)
    if field is not None and field.text == url:
        return field
    if field is None:
        raise RuntimeError("输入商品链接后未找到拼多多搜索输入框，脚本停止。")
    # 某些输入法/Android 版本全选删除无效时，按当前内容长度逐字删除后再输入。
    current = field.text
    field = focus_search_field(adb, field)
    adb.shell("input", "keyevent", "KEYCODE_MOVE_END")
    delete_count = max(len(current) + 4, 8)
    adb.shell("input", "keyevent", *(["KEYCODE_DEL"] * delete_count))
    time.sleep(0.3)
    adb.shell("input", "text", url)
    time.sleep(0.45)
    nodes, width, height = parse_ui(adb.dump_ui())
    field = find_search_input(nodes, width, height)
    if field is None or field.text != url:
        shown = field.text[:80] if field is not None else "未找到输入框"
        raise RuntimeError(f"无法把商品链接写入拼多多搜索输入框（当前内容：「{shown}」）。")
    return field


def click_search_button(adb: AdbClient) -> tuple[int, int]:
    """点击搜索页顶部的「搜索」按钮。"""
    nodes, width, height = parse_ui(adb.dump_ui())
    button = find_search_button(nodes, height)
    if button is None:
        field = find_search_input(nodes, width, height)
        detail = f"（输入框内容：「{field.text[:80]}」）" if field is not None else ""
        raise RuntimeError(f"未找到拼多多搜索页顶部的「搜索」按钮{detail}。")
    x, y = bounds_center(button.bounds)
    adb.tap(x, y)
    return x, y


def return_to_search_page(driver, adb: AdbClient, timeout: float) -> SearchField:
    """从商品详情或异常页面返回拼多多搜索页；退回首页时会重新点击搜索入口。"""
    for attempt in range(1, MAX_BACK_PRESSES + 1):
        xml = adb.dump_ui()
        nodes, width, height = parse_ui(xml)
        field = find_search_input(nodes, width, height)
        if field is not None and find_search_button(nodes, height) is not None:
            return focus_search_field(adb, field)
        try:
            driver.back()
        except WebDriverException:
            adb.shell("input", "keyevent", "KEYCODE_BACK")
        wait_deadline = time.monotonic() + RETURN_WAIT_SECONDS
        while time.monotonic() < wait_deadline:
            xml = adb.dump_ui()
            nodes, width, height = parse_ui(xml)
            package = page_package(xml)
            if package and package != PDD_PACKAGE:
                raise RuntimeError(f"按返回键后前台应用变成了 {package}，脚本停止。")
            field = find_search_input(nodes, width, height)
            if field is not None and find_search_button(nodes, height) is not None:
                return focus_search_field(adb, field)
            if current_activity(driver).endswith(HOME_ACTIVITY_SUFFIX):
                return ensure_goods_search_page(driver, adb, timeout=max(timeout, PAGE_STATE_TIMEOUT))
            time.sleep(0.3)
    raise RuntimeError(f"连续按 {MAX_BACK_PRESSES} 次返回键后仍未回到拼多多搜索页，脚本停止。")


def browse_goods(
    driver,
    adb: AdbClient,
    goods_ids: Sequence[str],
    *,
    detail_seconds: float,
    wait_timeout: float,
) -> tuple[int, int]:
    """按 goodsId 顺序逐个进入商详，返回 (成功数, 失败数)。"""
    ensure_goods_search_page(driver, adb, timeout=wait_timeout)
    visited = 0
    failed = 0
    total = len(goods_ids)
    for index, goods_id in enumerate(goods_ids, 1):
        url = build_goods_url(goods_id)
        LOG.info("[%d/%d] goodsId=%s，搜索并打开商详：%s", index, total, goods_id, url)
        type_goods_url(adb, url)
        x, y = click_search_button(adb)
        LOG.info("已点击「搜索」(%d, %d)，等待进入商品详情页（%s）", x, y, DETAIL_ACTIVITY_SUFFIX)
        if not wait_for_detail(driver, wait_timeout):
            failed += 1
            LOG.warning(
                "goodsId=%s 在%.1f秒内未进入商品详情页，跳过并恢复搜索页",
                goods_id,
                wait_timeout,
            )
            return_to_search_page(driver, adb, wait_timeout)
            continue
        visited += 1
        LOG.info("已进入商品详情页（%s），累计成功访问%d个商品", DETAIL_ACTIVITY_SUFFIX, visited)
        if detail_seconds > 0:
            time.sleep(detail_seconds)
        return_to_search_page(driver, adb, wait_timeout)
        LOG.info("已返回拼多多搜索页，继续下一个商品")
    return visited, failed


def return_to_home(driver, timeout: float, max_attempts: int = 3) -> bool:
    """返回可能先关闭活动弹窗，因此允许少量、受控的BACK重试。"""
    for attempt in range(1, max_attempts + 1):
        driver.back()
        if wait_for_home(driver, timeout):
            return True
        LOG.warning("第%d次返回后仍未识别到首页", attempt)
    return False


def swipe_up_to_next_screen(driver, duration_ms: int = 350) -> None:
    """手指从屏幕下方向上滑动，露出信息流中更靠下的商品。"""
    size = driver.get_window_size()
    x = int(size["width"] * 0.5)
    start_y = int(size["height"] * 0.85)
    end_y = int(size["height"] * 0.25)
    LOG.info(
        "执行向上滑动：(%d, %d) -> (%d, %d)",
        x,
        start_y,
        x,
        end_y,
    )
    driver.swipe(x, start_y, x, end_y, duration_ms)


def browse(
    driver,
    *,
    max_products: int,
    detail_seconds: float,
    wait_timeout: float,
    scroll_pause: float,
) -> int:
    """持续浏览商品，直到达到目标数量。"""
    if not wait_for_home(driver, wait_timeout):
        raise RuntimeError(
            "当前未识别到拼多多首页商品，"
            "请先把设备停在拼多多首页的“推荐”信息流"
        )

    attempted: set[str] = set()
    visited_count = 0
    empty_rounds = 0

    while max_products == 0 or visited_count < max_products:
        candidates = [
            item for item in visible_products(driver)
            if item.key not in attempted
        ]

        if not candidates:
            empty_rounds += 1
            LOG.info(
                "当前屏没有新商品，手指向上滑动（连续%d次）",
                empty_rounds,
            )
            swipe_up_to_next_screen(driver)
            time.sleep(max(scroll_pause, MIN_SCROLL_PAUSE_SECONDS))
            continue

        empty_rounds = 0
        product = candidates[0]
        LOG.info("[%d] 点击商品：%s", visited_count + 1, product.name)

        try:
            product.element.click()
        except (StaleElementReferenceException, WebDriverException):
            LOG.warning("商品节点已刷新，本轮重新采集")
            continue

        attempted.add(product.key)

        if not wait_for_detail(driver, wait_timeout):
            LOG.warning(
                "等待%.1f秒仍未进入NewPageActivity，"
                "本商品不计入成功数，先恢复首页",
                wait_timeout,
            )
            if (
                not wait_for_home(driver, 1.0)
                and not return_to_home(driver, wait_timeout)
            ):
                raise RuntimeError("无法从异常页面恢复到拼多多首页")
            continue

        visited_count += 1
        LOG.info(
            "已进入NewPageActivity，本次访问成功；累计浏览%d个商品",
            visited_count,
        )
        if detail_seconds > 0:
            time.sleep(detail_seconds)

        if not return_to_home(driver, wait_timeout):
            raise RuntimeError(
                "商品详情返回失败，已停止以免误操作其他页面"
            )

        LOG.info("已返回首页")

    return visited_count


def positive_float(value: str) -> float:
    """解析大于0的浮点参数。"""
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须大于0")
    return number


def build_parser() -> argparse.ArgumentParser:
    """创建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description=(
            "按 goodsId 列表逐个访问拼多多商品详情页；未提供 goodsId 时，"
            "循环点击首页商品、进入详情后返回并上滑浏览新商品。"
        ),
        epilog=(
            "goodsId 输入优先级：命令行 --goods-ids > 环境变量 PDD_GOODS_IDS > 配置文件。\n"
            f"默认读取脚本同目录的 {DEFAULT_CONFIG_NAME} 的 goods_ids 字段；"
            "goods_ids 为空或未提供时保持首页循环浏览。"
        ),
    )
    parser.add_argument(
        "--server",
        default="http://127.0.0.1:4723",
        help="Appium Server地址",
    )
    parser.add_argument(
        "--config",
        help=f"goodsId JSON 配置文件路径（默认：{DEFAULT_CONFIG_PATH}）",
    )
    parser.add_argument(
        "--goods-ids",
        help=(
            "goodsId 列表，支持中英文逗号、空格、换行分隔；"
            "提供后逐个打开对应商品详情页（覆盖环境变量与配置文件）"
        ),
    )
    parser.add_argument(
        "--udid",
        help=(
            "Android设备serial；省略时优先使用控制台注入的"
            "PHONE_DEVICE_SERIAL/ANDROID_SERIAL（校验在线），再回退自动发现唯一设备"
        ),
    )
    parser.add_argument(
        "--max-products",
        type=int,
        default=0,
        help=(
            "最多成功访问多少个商品；以进入NewPageActivity为准。"
            "首页循环模式0表示一直运行，goodsId模式0表示处理全部，默认0"
        ),
    )
    parser.add_argument(
        "--detail-seconds",
        type=float,
        default=0.5,
        help="每个商品详情停留秒数，默认0.5",
    )
    parser.add_argument(
        "--wait-timeout",
        type=positive_float,
        default=6.0,
        help="等待NewPageActivity及返回首页的超时秒数，默认6",
    )
    parser.add_argument(
        "--scroll-pause",
        type=float,
        default=1.5,
        help="每次向上滑动后的加载等待秒数，最少且默认1.5",
    )
    return parser


def validate_args(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> None:
    """校验允许为0但不能为负数的参数。"""
    if args.max_products < 0:
        parser.error("--max-products不能小于0")
    if args.detail_seconds < 0:
        parser.error("--detail-seconds不能小于0")
    if args.scroll_pause < 0:
        parser.error("--scroll-pause不能小于0")


def main(argv: Iterable[str] | None = None) -> int:
    """连接Appium并执行商品浏览主流程。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    validate_args(parser, args)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    def stop_gracefully(signum, frame):
        del signum, frame
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop_gracefully)

    driver = None
    udid: str | None = None
    try:
        udid = resolve_target_udid(args.udid)
        goods_inputs = resolve_goods_inputs(config=args.config, goods_ids=args.goods_ids)
        LOG.info("连接 Android 设备，Appium Server：%s", args.server)
        driver = create_driver(args.server, udid)
        if goods_inputs.goods_ids:
            goods_ids = list(goods_inputs.goods_ids)
            if args.max_products > 0 and len(goods_ids) > args.max_products:
                LOG.info(
                    "goodsId 共%d个，按 --max-products=%d 截取前%d个",
                    len(goods_ids),
                    args.max_products,
                    args.max_products,
                )
                goods_ids = goods_ids[: args.max_products]
            LOG.info(
                "按 goodsId 列表访问商详，共%d个（输入来源：%s）",
                len(goods_ids),
                goods_inputs.source,
            )
            adb = AdbClient(find_adb(), udid)
            visited, failed = browse_goods(
                driver,
                adb,
                goods_ids,
                detail_seconds=args.detail_seconds,
                wait_timeout=args.wait_timeout,
            )
            LOG.info(
                "运行完成，成功访问%d个商品，失败%d个",
                visited,
                failed,
            )
            return 0 if failed == 0 else 1
        LOG.info("未提供 goodsId，按拼多多首页信息流循环浏览")
        count = browse(
            driver,
            max_products=args.max_products,
            detail_seconds=args.detail_seconds,
            wait_timeout=args.wait_timeout,
            scroll_pause=args.scroll_pause,
        )
        LOG.info("运行完成，共浏览%d个商品", count)
        return 0
    except KeyboardInterrupt:
        LOG.info("收到停止信号，安全停止")
        return 130
    except InputError as exc:
        identifiers = collect_device_identifiers()
        if udid:
            identifiers.append(udid)
        LOG.error("配置错误：%s", redact_device_ids(str(exc), identifiers))
        return 2
    except Exception as exc:
        identifiers = collect_device_identifiers()
        if udid:
            identifiers.append(udid)
        LOG.error("运行失败：%s", redact_device_ids(str(exc), identifiers))
        return 1
    finally:
        if driver is not None:
            try:
                driver.quit()
            except WebDriverException:
                pass


if __name__ == "__main__":
    sys.exit(main())
