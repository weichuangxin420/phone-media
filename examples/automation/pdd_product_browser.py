#!/usr/bin/env python3
"""循环浏览拼多多首页商品：点击商品、返回首页、手指向上滑动。

前置条件（应用不会自动安装组件、不会启动 Appium Server，也不会联网下载依赖）：
- Android 真机已解锁并授权 USB 调试，拼多多已登录；需要可执行的 adb。
- Appium Server 运行在 --server（默认 http://127.0.0.1:4723），且已安装 UiAutomator2 驱动。
- 运行本脚本的 Python 必须能导入 Appium-Python-Client（appium）与 selenium；安装版控制台的
  `.py` 使用应用自带 Python，默认不包含这些第三方包，需自行准备可导入它们的解释器环境。
- 控制台运行时优先使用注入的 PHONE_DEVICE_SERIAL / ANDROID_SERIAL，并先用 adb 校验该设备在线；
  仅当二者都没有时才自动发现唯一在线 Android 设备。PHONE_DEVICE_PLATFORM 非 android（如 iPhone）
  时会直接给出中文错误。
- 默认 --max-products 0 持续循环浏览，直到在控制台停止或收到中断信号；退出码 0 正常完成、
  130 中断、1 运行/设备/Appium 错误。日志与错误不打印设备标识，不读取 config.properties。
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, Iterable, Mapping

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

LOG = logging.getLogger("pdd-browser")

ENV_PLATFORM = "PHONE_DEVICE_PLATFORM"
ENV_SERIAL_KEYS = ("PHONE_DEVICE_SERIAL", "ANDROID_SERIAL")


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
            "循环点击拼多多首页商品，进入详情后返回，"
            "再向上滑动浏览新商品。"
        ),
    )
    parser.add_argument(
        "--server",
        default="http://127.0.0.1:4723",
        help="Appium Server地址",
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
            "最多成功访问多少个商品；以进入NewPageActivity为准，"
            "0表示一直运行，默认0"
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
        LOG.info("连接 Android 设备，Appium Server：%s", args.server)
        driver = create_driver(args.server, udid)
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
