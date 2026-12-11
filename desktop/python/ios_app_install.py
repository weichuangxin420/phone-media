#!/usr/bin/env python3
"""解析 Volantis/iPA 链接，下载并校验安装包，再安装到 iPhone。

macOS 使用 ideviceinstaller；Windows 优先使用安装包内 coredevice-runtime 的
pymobiledevice3。运行时 CLI 依赖齐全时走 `-m pymobiledevice3 apps install`；
裁剪运行时缺少 CLI 依赖时改走 ios_install_runtime.py 的库 API 子进程；
运行时缺失才回退 ideviceinstaller.exe（见 select_install_backend）。

这个模块既被 sidecar 作为独立子进程调用，也可以单独运行做无安装校验：

    python3 desktop/python/ios_app_install.py --verify-only <链接>

安装阶段只把校验通过的本地 IPA 交给选定后端；本模块不访问 Tk，也不保存
设备 ID、IPA 或安装日志。stdout 只输出供 sidecar 转发的 JSON 行，诊断信息
写 stderr。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MAX_SOURCE_URL_CHARS = 4096
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_MANIFEST_BYTES = 512 * 1024
MAX_IPA_BYTES = 1024 * 1024 * 1024
MAX_INFO_PLIST_BYTES = 4 * 1024 * 1024
MAX_ZIP_ENTRIES = 20_000
DOWNLOAD_TIMEOUT_SECONDS = 180
INSTALL_TIMEOUT_SECONDS = 600
CHUNK_BYTES = 256 * 1024
VOLANTIS_API_BASE = "https://volantis-api.pdd.net/ci/buildindexs/v3/"

Progress = Callable[[int | None, "PackageInfo | None"], None]


class IosAppInstallError(RuntimeError):
    """可展示给用户的中文错误。"""


@dataclass
class PackageInfo:
    ipa_url: str
    size: int | None = None
    md5: str | None = None
    bundle_id: str | None = None
    version: str | None = None
    app_name: str | None = None
    source: str = "direct"


@dataclass
class IpaInfo:
    bundle_id: str
    version: str | None
    build: str | None
    app_name: str | None


@dataclass(frozen=True)
class InstallBackend:
    """一次安装使用的后端。

    macOS 只有 ideviceinstaller；Windows 优先用安装包内 coredevice-runtime 的
    pymobiledevice3（自带 Apple 安装服务实现）。CLI 依赖齐全时用 CLI，
    否则用库 API 子进程；找不到运行时再回退 ideviceinstaller.exe。
    后端与命令只用于本进程/sidecar 诊断，不写完整路径。
    """

    kind: str  # "pymobiledevice3" / "pymobiledevice3-library" / "ideviceinstaller"
    executable: str
    runtime: Path | None = None
    streaming: bool = False


def _debug(message: str) -> None:
    if os.environ.get("PMD_IOS_INSTALL_DEBUG") == "1":
        print(message, file=sys.stderr, flush=True)


def _clean_text(value: object, limit: int = 200) -> str:
    text = str(value or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _ssl_context() -> ssl.SSLContext:
    # Python.framework 自带的 CA 集不含这台内网服务的签发链；macOS 的
    # /etc/ssl/cert.pem 与系统钥匙串一致。Windows 回退默认上下文。
    for cafile in ("/etc/ssl/cert.pem",):
        try:
            if os.path.isfile(cafile):
                return ssl.create_default_context(cafile=cafile)
        except (OSError, ssl.SSLError):
            pass
    try:
        import certifi  # type: ignore[import-not-found]

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl.create_default_context()


def _no_proxy_opener() -> urllib.request.OpenerDirector:
    # Volantis 是内网服务，不能走用户设置的 HTTP(S) 代理；直连也更稳定。
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context()),
    )


def _validate_http_url(value: str, *, https_only: bool = True) -> str:
    text = value.strip()
    if not text or len(text) > MAX_SOURCE_URL_CHARS:
        raise IosAppInstallError("安装链接过长或为空。")
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme not in ({"https"} if https_only else {"http", "https"}):
        raise IosAppInstallError("只支持 https 链接。" if https_only else "只支持 http/https 链接。")
    if not parsed.hostname:
        raise IosAppInstallError("安装链接缺少主机名。")
    return text


def _final_url(response: object, original: str) -> str:
    """校验重定向后的最终地址，防止 https 被降级到 http。"""
    final = getattr(response, "geturl", lambda: original)()
    # 测试/本地链路可能以 http 起步；生产入口已限制为 https。只要 https 起步，
    # 最终地址也必须是 https，防止重定向降级。
    if original.startswith("https://") and (not isinstance(final, str) or not final.startswith("https://")):
        raise IosAppInstallError("下载地址被重定向到不安全的连接。")
    if not isinstance(final, str):
        raise IosAppInstallError("下载地址无效。")
    return final


def _fetch_bytes(url: str, limit: int, timeout: float = 25.0) -> bytes:
    deadline = time.monotonic() + timeout
    try:
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": "PhoneMedia/0.1.36 (+iOS app install)",
                "Accept": "*/*",
            },
        )
        with _no_proxy_opener().open(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise IosAppInstallError("服务器返回 HTTP " + str(status) + "。")
            _final_url(response, url)
            length = response.headers.get("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except ValueError:
                    declared = 0
                if declared > limit:
                    raise IosAppInstallError("服务器返回内容过大。")
            chunks: list[bytes] = []
            total = 0
            while True:
                if time.monotonic() >= deadline:
                    raise IosAppInstallError("获取应用信息超时，请检查网络后重试。")
                chunk = response.read(min(CHUNK_BYTES, limit + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise IosAppInstallError("服务器返回内容过大。")
                chunks.append(chunk)
            return b"".join(chunks)
    except IosAppInstallError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        _debug("fetch failed: " + type(exc).__name__)
        raise IosAppInstallError("无法获取应用信息，请检查网络或链接。") from exc


def _fetch_json(url: str) -> dict:
    raw = _fetch_bytes(url, MAX_METADATA_BYTES)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IosAppInstallError("应用信息不是合法 JSON。") from exc
    if not isinstance(payload, dict):
        raise IosAppInstallError("应用信息格式不正确。")
    return payload


def _manifest_url_from_itms(value: str) -> str:
    parsed = urllib.parse.urlparse(value.strip())
    query = urllib.parse.parse_qs(parsed.query)
    manifest_values = query.get("url") or []
    if len(manifest_values) != 1 or not manifest_values[0].strip():
        raise IosAppInstallError("itms-services 链接缺少清单地址。")
    return _validate_http_url(urllib.parse.unquote(manifest_values[0].strip()))


def _resolve_manifest(manifest_url: str) -> PackageInfo:
    manifest_url = urllib.parse.unquote(manifest_url.strip())
    manifest_url = _validate_http_url(manifest_url)
    raw = _fetch_bytes(manifest_url, MAX_MANIFEST_BYTES)
    try:
        manifest = plistlib.loads(raw)
    except Exception as exc:  # plistlib 对畸形 XML 抛 ExpatError
        raise IosAppInstallError("下载页返回的清单不是合法 plist。") from exc
    items = manifest.get("items") if isinstance(manifest, dict) else None
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise IosAppInstallError("下载页清单缺少应用条目。")
    item = items[0]
    assets = item.get("assets")
    if not isinstance(assets, list):
        raise IosAppInstallError("下载页清单缺少安装包地址。")
    ipa_url: str | None = None
    for asset in assets:
        if isinstance(asset, dict) and asset.get("kind") == "software-package":
            candidate = asset.get("url")
            if isinstance(candidate, str) and candidate.strip():
                ipa_url = _validate_http_url(candidate)
                break
    if ipa_url is None:
        raise IosAppInstallError("下载页清单缺少 IPA 地址。")
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    bundle_id = metadata.get("bundle-identifier")
    version = metadata.get("bundle-version")
    title = metadata.get("title")
    return PackageInfo(
        ipa_url=ipa_url,
        bundle_id=_clean_text(bundle_id, 240) or None,
        version=_clean_text(version, 80) or None,
        app_name=_clean_text(title, 120) or None,
        source="manifest",
    )


def resolve_source(source_url: str) -> PackageInfo:
    """把 Volantis 页面、itms-services 清单或直接 IPA 链接解析成 PackageInfo。"""
    raw = source_url.strip()
    if not raw or len(raw) > MAX_SOURCE_URL_CHARS:
        raise IosAppInstallError("安装链接过长或为空。")
    if raw.startswith("itms-services://"):
        return _resolve_manifest(_manifest_url_from_itms(raw))
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise IosAppInstallError("请粘贴 Volantis 下载页或 .ipa 下载链接。")
    host = (parsed.hostname or "").lower()
    if host.endswith(".pdd.net") and parsed.path.rstrip("/").endswith("downloadApp.html"):
        values = urllib.parse.parse_qs(parsed.query).get("id") or []
        if len(values) != 1 or not re.fullmatch(r"[0-9]{1,20}", values[0]):
            raise IosAppInstallError("下载页链接缺少有效的 id 参数。")
        api_url = VOLANTIS_API_BASE + values[0]
        payload = _fetch_json(api_url)
        if payload.get("success") is False or payload.get("errorCode") not in (0, None):
            raise IosAppInstallError("下载页查询失败，请确认链接是否仍有效。")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise IosAppInstallError("下载页查询结果不完整。")
        if result.get("platform") != "iOS":
            raise IosAppInstallError("这个下载页不是 iOS 应用。")
        download_url = result.get("downloadUrl")
        if not isinstance(download_url, str) or not download_url.startswith("itms-services://"):
            raise IosAppInstallError("下载页没有提供可用的 iOS 安装清单。")
        package = _resolve_manifest(_manifest_url_from_itms(download_url))
        package.size = _optional_positive_int(result.get("size"))
        md5 = result.get("md5")
        if isinstance(md5, str) and re.fullmatch(r"[0-9a-fA-F]{32}", md5):
            package.md5 = md5.lower()
        title = result.get("moduleName")
        if package.app_name is None and isinstance(title, str):
            package.app_name = _clean_text(title, 120) or None
        package.source = "volantis"
        return package
    if parsed.path.lower().endswith(".ipa"):
        return PackageInfo(ipa_url=_validate_http_url(raw), source="direct")
    raise IosAppInstallError("请粘贴 Volantis 下载页或 .ipa 下载链接。")


def _optional_positive_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= MAX_IPA_BYTES else None


def _ipa_info_from_path(path: Path) -> IpaInfo:
    try:
        archive = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise IosAppInstallError("下载的安装包不是有效的 IPA/ZIP 文件。") from exc
    with archive:
        names = archive.namelist()
        if len(names) > MAX_ZIP_ENTRIES:
            raise IosAppInstallError("安装包文件条目过多，已拒绝处理。")
        info_paths = [
            name for name in names
            if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name)
        ]
        if len(info_paths) != 1:
            raise IosAppInstallError("安装包缺少 Payload/<应用>.app/Info.plist。")
        info = archive.getinfo(info_paths[0])
        if info.file_size <= 0 or info.file_size > MAX_INFO_PLIST_BYTES:
            raise IosAppInstallError("安装包的 Info.plist 大小不正确。")
        try:
            plist = plistlib.loads(archive.read(info))
        except Exception as exc:  # plistlib 对畸形 XML 抛 ExpatError，不是 ValueError
            raise IosAppInstallError("无法读取安装包的 Info.plist。") from exc
    if not isinstance(plist, dict):
        raise IosAppInstallError("安装包的 Info.plist 格式不正确。")
    raw_bundle_id = plist.get("CFBundleIdentifier")
    bundle_id = _clean_text(raw_bundle_id, 240) if isinstance(raw_bundle_id, str) else ""
    if not bundle_id:
        raise IosAppInstallError("安装包缺少 CFBundleIdentifier。")
    version = plist.get("CFBundleShortVersionString")
    build = plist.get("CFBundleVersion")
    name = plist.get("CFBundleDisplayName") or plist.get("CFBundleName")
    return IpaInfo(
        bundle_id=bundle_id,
        version=_clean_text(version, 80) or None,
        build=_clean_text(build, 80) or None,
        app_name=_clean_text(name, 120) or None,
    )


def verify_ipa(path: Path, expected: PackageInfo) -> IpaInfo:
    if not path.is_file() or path.stat().st_size <= 0:
        raise IosAppInstallError("下载的安装包为空。")
    if path.stat().st_size > MAX_IPA_BYTES:
        raise IosAppInstallError("安装包超过 1 GB 限制。")
    info = _ipa_info_from_path(path)
    if expected.bundle_id is not None and info.bundle_id != expected.bundle_id:
        raise IosAppInstallError("安装包的应用标识与下载页不一致。")
    # itms 清单的 bundle-version 在不同服务端可能填 CFBundleVersion（构建号）
    # 或 CFBundleShortVersionString（展示版本），两者任一匹配即可。
    if expected.version is not None and expected.version not in {info.version, info.build}:
        raise IosAppInstallError("安装包的版本与下载页不一致。")
    return info


def download_ipa(package: PackageInfo, destination: Path, progress: Progress | None = None) -> tuple[Path, IpaInfo]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    part.unlink(missing_ok=True)
    last_emitted: int | None | object = object()

    def report_percent(percent: int | None) -> None:
        nonlocal last_emitted
        if progress is None or percent == last_emitted:
            return
        last_emitted = percent
        progress(percent, package)

    report_percent(0)
    md5_hash = hashlib.md5()
    total = 0
    declared_total: int | None = package.size
    try:
        request = urllib.request.Request(
            package.ipa_url,
            headers={
                "User-Agent": "PhoneMedia/0.1.36 (+iOS app install)",
                "Accept": "application/octet-stream",
            },
        )
        deadline = time.monotonic() + DOWNLOAD_TIMEOUT_SECONDS
        with _no_proxy_opener().open(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:
            status = getattr(response, "status", 200)
            if status != 200:
                raise IosAppInstallError("安装包下载返回 HTTP " + str(status) + "。")
            _final_url(response, package.ipa_url)
            length_text = response.headers.get("Content-Length")
            if length_text is not None:
                try:
                    content_length = int(length_text)
                except ValueError:
                    content_length = 0
                if content_length > 0:
                    declared_total = content_length
            if declared_total is not None and declared_total > MAX_IPA_BYTES:
                raise IosAppInstallError("安装包超过 1 GB 限制。")
            last_emit = 0.0
            with part.open("wb") as output:
                while True:
                    if time.monotonic() >= deadline:
                        raise IosAppInstallError("下载安装包超时，请检查网络后重试。")
                    chunk = response.read(CHUNK_BYTES)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_IPA_BYTES:
                        raise IosAppInstallError("安装包超过 1 GB 限制。")
                    output.write(chunk)
                    md5_hash.update(chunk)
                    now = time.monotonic()
                    if now - last_emit >= 0.25 or total == declared_total:
                        last_emit = now
                        percent = None
                        if declared_total and declared_total > 0:
                            percent = min(100, int(total * 100 / declared_total))
                        report_percent(percent)
    except IosAppInstallError:
        part.unlink(missing_ok=True)
        raise
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        part.unlink(missing_ok=True)
        _debug("download failed: " + type(exc).__name__)
        raise IosAppInstallError("下载安装包失败，请检查网络后重试。") from exc
    except Exception:
        part.unlink(missing_ok=True)
        raise
    if total <= 0:
        part.unlink(missing_ok=True)
        raise IosAppInstallError("下载到的安装包为空。")
    if package.size is not None and total != package.size:
        part.unlink(missing_ok=True)
        raise IosAppInstallError("安装包大小与下载页不一致，可能下载不完整。")
    digest = md5_hash.hexdigest()
    if package.md5 is not None and digest != package.md5:
        part.unlink(missing_ok=True)
        raise IosAppInstallError("安装包 MD5 校验失败，可能下载不完整。")
    part.replace(destination)
    info = verify_ipa(destination, package)
    report_percent(100)
    return destination, info


CORE_DEVICE_RUNTIME_NAME = "coredevice-runtime"


def _creation_flags(platform_name: str | None = None) -> int:
    """Windows 安装子进程不弹控制台窗口；其它平台返回 0。"""
    if (platform_name or sys.platform) != "win32":
        return 0
    return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def _coredevice_runtime_candidates(platform_name: str) -> list[Path]:
    """安装包内 coredevice-runtime 的候选目录；Windows 只接受 win32 包。"""
    script_dir = Path(__file__).resolve().parent
    desktop = script_dir.parent
    candidates: list[Path] = []
    override = os.environ.get("PMD_COREDEVICE_RUNTIME", "").strip()
    if override:
        candidates.append(Path(override))
    candidates.append(desktop / "native" / CORE_DEVICE_RUNTIME_NAME)
    if platform_name == "win32":
        candidates.append(desktop / "artifacts" / "coredevice-runtime-win32")
    return candidates


def _runtime_is_usable(runtime: Path, platform_name: str = "win32") -> bool:
    """静态核对运行时包含 pymobiledevice3 CLI，且 manifest 平台匹配。"""
    if not runtime.is_dir():
        return False
    apps = runtime / "site-packages" / "pymobiledevice3" / "cli" / "apps.py"
    if not apps.is_file():
        return False
    manifest = runtime / "manifest.json"
    if manifest.is_file():
        try:
            raw = manifest.read_text(encoding="utf-8")
            if len(raw) > 512 * 1024:
                return False
            payload = json.loads(raw)
        except (OSError, ValueError, UnicodeError):
            return False
        if not isinstance(payload, dict):
            return False
        declared = payload.get("platform")
        if declared is not None and declared != platform_name:
            return False
    return True


def _find_coredevice_runtime(platform_name: str | None = None) -> Path | None:
    plat = platform_name or sys.platform
    if plat != "win32":
        return None
    for candidate in _coredevice_runtime_candidates(plat):
        if _runtime_is_usable(candidate, plat):
            return candidate.resolve()
    return None


def _runtime_python(runtime: Path, platform_name: str | None = None) -> str:
    """优先用运行时自带 python.exe；交叉构建的 site-packages 运行时用应用 Python。"""
    for candidate in (
        runtime / "python.exe",
        runtime / "python" / "python.exe",
        runtime / "bin" / "python.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    plat = platform_name or sys.platform
    if plat == "win32" and Path(sys.executable).is_file():
        return sys.executable
    return ""


def _runtime_supports_streaming(runtime: Path) -> bool:
    """静态检查 CLI 是否支持 --streaming；老运行时退回普通 install。"""
    apps = runtime / "site-packages" / "pymobiledevice3" / "cli" / "apps.py"
    try:
        with apps.open("r", encoding="utf-8", errors="replace") as handle:
            source = handle.read(512 * 1024 + 1)
    except OSError:
        return False
    return "--streaming" in source


# CLI 依赖：裁剪后的 coredevice-runtime 只有库依赖，没有 CLI 的 typer/ansilogs。
_CLI_REQUIRED_PACKAGES = (
    "ansilogs",
    "typer",
    "typer_injector",
    "wsproto",
    "click",
    "h11",
)


def _runtime_cli_usable(runtime: Path) -> bool:
    """运行时是否具备 pymobiledevice3 CLI 的导入依赖。"""
    site_packages = runtime / "site-packages"
    return all((site_packages / name).is_dir() for name in _CLI_REQUIRED_PACKAGES)


def _library_install_script() -> Path:
    """库 API 子进程脚本；与 ios_app_install.py 同目录，打包时一起复制。"""
    return Path(__file__).resolve().parent / "ios_install_runtime.py"


def _find_ideviceinstaller(platform_name: str | None = None) -> str | None:
    plat = platform_name or sys.platform
    executable = "ideviceinstaller.exe" if plat == "win32" else "ideviceinstaller"
    script_dir = Path(__file__).resolve().parent
    candidates = [
        os.environ.get("PMD_IDEVICEINSTALLER", ""),
        shutil.which(executable) or "",
        str(script_dir.parents[1] / "bin" / executable),
        str(script_dir.parents[0] / "bin" / executable),
    ]
    if plat != "win32":
        candidates += [
            "/opt/homebrew/bin/ideviceinstaller",
            "/usr/local/bin/ideviceinstaller",
        ]
    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        if plat == "win32" or os.access(candidate, os.X_OK):
            return candidate
    return None


def select_install_backend(
    device: str, *, platform_name: str | None = None
) -> InstallBackend:
    """选择安装后端；Windows 运行时缺失时才回退 ideviceinstaller.exe。"""
    plat = platform_name or sys.platform
    if plat == "win32":
        runtime = _find_coredevice_runtime(plat)
        if runtime is not None:
            python = _runtime_python(runtime, plat)
            if python:
                if _runtime_cli_usable(runtime):
                    return InstallBackend(
                        "pymobiledevice3",
                        python,
                        runtime,
                        _runtime_supports_streaming(runtime),
                    )
                # 裁剪运行时缺少 typer/ansilogs 等 CLI 依赖，但库 API 仍可用；
                # 由子脚本优先流式安装，失败后回退普通 installation_proxy。
                if _library_install_script().is_file():
                    return InstallBackend(
                        "pymobiledevice3-library",
                        python,
                        runtime,
                        True,
                    )
        tool = _find_ideviceinstaller(plat)
        if tool is not None:
            return InstallBackend("ideviceinstaller", tool)
        raise IosAppInstallError(
            "未找到内置的 iOS 安装运行时或 ideviceinstaller.exe，无法安装 iOS 应用。"
        )
    tool = _find_ideviceinstaller(plat)
    if tool is None:
        raise IosAppInstallError("未找到 ideviceinstaller，无法安装 iOS 应用。")
    return InstallBackend("ideviceinstaller", tool)


def _ideviceinstaller_environment() -> dict[str, str]:
    return dict(os.environ, LC_ALL="C")


def _pymobiledevice3_environment(backend: InstallBackend) -> dict[str, str]:
    assert backend.runtime is not None
    env = dict(os.environ)
    # 运行时只带 site-packages，没有独立解释器时需要让应用自带 Python 找到它。
    # 不能用 -I/-E（会忽略 PYTHONPATH）；显式覆盖并去掉 PYTHONHOME，避免用户
    # 环境把导入目录指到别处。
    env["PYTHONPATH"] = str(backend.runtime / "site-packages")
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.pop("PYTHONHOME", None)
    return env


def _install_command(
    backend: InstallBackend,
    device: str,
    ipa_path: Path,
    *,
    upgrade: bool,
    bundle_id: str | None = None,
) -> list[str]:
    if backend.kind == "pymobiledevice3-library":
        command = [
            backend.executable,
            "-B",
            str(_library_install_script()),
            "--udid",
            device,
            "--ipa",
            str(ipa_path),
        ]
        if bundle_id:
            command += ["--bundle-id", bundle_id]
        if not backend.streaming:
            command.append("--no-streaming")
        return command
    if backend.kind == "pymobiledevice3":
        command = [
            backend.executable,
            "-B",
            "-m",
            "pymobiledevice3",
            "apps",
            "install",
            "--udid",
            device,
        ]
        if backend.streaming:
            command.append("--streaming")
        command.append(str(ipa_path))
        return command
    action = "upgrade" if upgrade else "install"
    return [backend.executable, "-u", device, "-w", action, str(ipa_path)]


def _sanitize_runtime_text(
    value: object, device: str, extra_paths: tuple[str, ...] = ()
) -> str:
    """保留最后一行的可读信息，去掉 UDID、IPA/临时目录和用户目录。"""
    text = _clean_text(value, 400)
    if device:
        text = text.replace(device, "<设备>")
    for path in extra_paths:
        if path:
            text = text.replace(path, "<路径>")
    text = re.sub(
        r"(?:[A-Za-z]:\\Users\\[^\s]+|[A-Za-z]:\\Documents and Settings\\[^\s]+"
        r"|/Users/[^\s/]+|/var/folders/[^\s]+)",
        "<路径>",
        text,
    )
    return text[:300]


def _read_pymobiledevice3_stderr(
    stream: object, device: str, state: dict[str, str]
) -> None:
    """只保留最后一行脱敏 stderr，避免把 CLI 的整段日志写进 sidecar.log。"""
    try:
        for raw_line in stream:  # type: ignore[union-attr]
            text = _sanitize_runtime_text(raw_line, device)
            if text:
                state["last"] = text
    except (OSError, ValueError):
        pass


def _app_already_installed(tool: str, device: str, bundle_id: str) -> bool:
    try:
        result = subprocess.run(
            [tool, "-u", device, "list", "-b", bundle_id],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
            env=_ideviceinstaller_environment(),
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and bundle_id in result.stdout


def _map_install_error(raw: str) -> str:
    text = _clean_text(raw, 600)
    lowered = text.lower()
    if "no device connected" in lowered or "device not found" in lowered:
        return "没有找到目标 iPhone，请解锁并重新连接后重试。"
    if (
        "usbmux" in lowered
        or "could not connect" in lowered
        or "connection refused" in lowered
        or "failed to connect" in lowered
    ):
        return "无法连接 iPhone，请确认已安装 Apple Mobile Device 驱动、解锁并信任此电脑。"
    if "developer mode" in lowered:
        return "iPhone 需要开启开发者模式后才能安装。"
    if "developerdiskimage" in lowered or "developer disk image" in lowered or "mount" in lowered:
        return "iPhone 的开发者镜像尚未准备完成，请先在手机上确认后重试。"
    if (
        "invalid service" in lowered
        or "service not found" in lowered
        or "service is not available" in lowered
    ):
        return "iPhone 安装服务不可用，请重启手机后重试。"
    if "coordinator found" in lowered or "coordinated install exists" in lowered:
        return "iPhone 上有一个未完成的安装任务占用了这个应用，请重启 iPhone 后重试。"
    if "applicationverificationfailed" in lowered or "code signature" in lowered or "failed to verify code signature" in lowered:
        return "iPhone 拒绝了这个安装包（签名或描述文件校验失败）。"
    if "applicationalreadyexists" in lowered:
        return "这个应用已经安装，请使用升级安装。"
    if "nospace" in lowered or "not enough space" in lowered:
        return "iPhone 存储空间不足。"
    if "not found" in lowered or "not connected" in lowered:
        return "iPhone 连接已断开，请重新连接后重试。"
    if "apiinternalerror" in lowered:
        return "iPhone 安装服务返回错误，请重启手机后重试。"
    return "iPhone 安装失败，请重试。"


def install_package(
    device: str,
    ipa_path: Path,
    info: IpaInfo,
    emit: Progress | None = None,
    timeout: int = INSTALL_TIMEOUT_SECONDS,
    backend: InstallBackend | None = None,
) -> None:
    """把已校验的 IPA 交给选定后端；只返回明确的成功或中文错误。"""
    if backend is None:
        backend = select_install_backend(device)
    upgrade = False
    if backend.kind == "ideviceinstaller":
        upgrade = _app_already_installed(
            backend.executable, device, info.bundle_id
        )
    # 库 API 后端会用 bundle id 查询已安装应用并选择 Install/Upgrade；
    # CLI 后端仍由 pymobiledevice3 的 apps install 处理。
    command = _install_command(
        backend, device, ipa_path, upgrade=upgrade, bundle_id=info.bundle_id
    )
    if emit is not None:
        emit(0, None)
    stderr_state = {"last": ""}
    stderr_thread: threading.Thread | None = None
    try:
        if backend.kind in {"pymobiledevice3", "pymobiledevice3-library"}:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=_pymobiledevice3_environment(backend),
                creationflags=_creation_flags(),
            )
            if process.stderr is not None:
                stderr_thread = threading.Thread(
                    target=_read_pymobiledevice3_stderr,
                    args=(process.stderr, device, stderr_state),
                    name="pmd-ios-install-stderr",
                    daemon=True,
                )
                stderr_thread.start()
        else:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=_ideviceinstaller_environment(),
                creationflags=_creation_flags(),
            )
    except OSError as exc:
        raise IosAppInstallError("无法启动 iOS 安装程序。") from exc
    assert process.stdout is not None
    lines: list[str] = []
    last_percent: int | None = None
    started = time.monotonic()
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        try:
            process.kill()
        except OSError:
            pass

    timer = threading.Timer(timeout, on_timeout)
    timer.daemon = True
    timer.start()
    try:
        for raw_line in process.stdout:
            line = _clean_text(raw_line, 300)
            if not line:
                continue
            lines.append(line)
            if len(lines) > 80:
                lines.pop(0)
            lower = line.lower()
            percent: int | None = last_percent
            match = re.search(r"(?<![0-9])([0-9]{1,3})%", line)
            if match is not None:
                try:
                    percent = max(0, min(100, int(match.group(1))))
                except ValueError:
                    percent = last_percent
            if "copying" in lower and percent is None:
                percent = 10
            elif ("installing" in lower or "upgrading" in lower) and percent is None:
                percent = 45
            if percent is not None and percent != last_percent and emit is not None:
                last_percent = percent
                emit(percent, None)
            if timed_out.is_set() or time.monotonic() - started > timeout:
                process.kill()
                raise IosAppInstallError("iOS 安装超时，请重启手机后重试。")
        return_code = process.wait(timeout=10)
        if timed_out.is_set():
            raise IosAppInstallError("iOS 安装超时，请重启手机后重试。")
    except subprocess.TimeoutExpired as exc:
        process.kill()
        raise IosAppInstallError("iOS 安装超时，请重启手机后重试。") from exc
    finally:
        timer.cancel()
        if process.poll() is None:
            process.kill()
        if stderr_thread is not None:
            stderr_thread.join(timeout=1)
    if backend.kind in {"pymobiledevice3", "pymobiledevice3-library"} and stderr_state["last"]:
        # 只把最后一行脱敏 stderr 交给 sidecar.log；不写完整 UDID/路径。
        try:
            print(
                "pymobiledevice3: "
                + _sanitize_runtime_text(
                    stderr_state["last"],
                    device,
                    (str(ipa_path), str(ipa_path.parent)),
                ),
                file=sys.stderr,
                flush=True,
            )
        except (OSError, UnicodeError):
            pass
    if return_code != 0:
        if backend.kind in {"pymobiledevice3", "pymobiledevice3-library"}:
            raw_error = stderr_state["last"] or " ".join(lines[-3:])
        else:
            raw_error = next(
                (line for line in reversed(lines) if "error" in line.lower()), ""
            ) or " ".join(lines[-3:])
        raise IosAppInstallError(_map_install_error(raw_error))
    if backend.kind == "ideviceinstaller" and any(
        "error" in line.lower() for line in lines
    ):
        error_line = next(line for line in reversed(lines) if "error" in line.lower())
        raise IosAppInstallError(_map_install_error(error_line))
    if emit is not None:
        emit(100, None)


def _emit_json(event: dict) -> None:
    print(json.dumps(event, ensure_ascii=False), flush=True)


def _progress_event(
    status: str,
    percent: int | None,
    package: PackageInfo | None,
    info: IpaInfo | None = None,
    *,
    backend: str | None = None,
) -> dict:
    return {
        "status": status,
        "progress": None if percent is None else max(0, min(100, int(percent))),
        "appName": (info.app_name if info is not None else package.app_name if package is not None else None),
        "version": (info.version if info is not None else package.version if package is not None else None),
        # sidecar 只把这个字段写进诊断日志，不转发给渲染层；保持事件契约不变。
        "backend": backend,
        "error": None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download and install an iOS IPA from a Volantis link")
    parser.add_argument("source", nargs="?", help="Volantis download page, itms-services manifest, or direct .ipa URL")
    parser.add_argument("--source-file", default="", help="Read the source URL from a 0600 file instead of argv")
    parser.add_argument("--device", default="", help="iPhone UDID")
    parser.add_argument("--verify-only", action="store_true", help="download and validate only; never install")
    parser.add_argument("--work-dir", default="", help="directory for the temporary IPA")
    parser.add_argument("--keep-work", action="store_true", help="do not remove the downloaded IPA")
    args = parser.parse_args(argv)
    owned_work_dir = not args.work_dir
    work_dir = Path(args.work_dir) if args.work_dir else Path(tempfile.mkdtemp(prefix="pmd-ios-app-"))
    package: PackageInfo | None = None
    info: IpaInfo | None = None
    backend: InstallBackend | None = None
    try:
        if args.source_file:
            try:
                source = Path(args.source_file).read_text(encoding="utf-8").strip()
            except OSError as exc:
                raise IosAppInstallError("无法读取安装链接。") from exc
        else:
            source = (args.source or "").strip()
        if not source:
            raise IosAppInstallError("请粘贴 Volantis 下载页或 .ipa 下载链接。")
        if not args.verify_only:
            if not args.device:
                raise IosAppInstallError("没有指定目标 iPhone。")
            # 在下载前选定后端：缺运行时/ideviceinstaller 时立即报中文错误，
            # 不让用户等完整个 IPA 下载才发现无法安装。
            backend = select_install_backend(args.device)
        backend_name = backend.kind if backend is not None else None
        _emit_json(_progress_event("resolving", None, None, backend=backend_name))
        package = resolve_source(source)
        if package.app_name is None and package.bundle_id is not None:
            package.app_name = package.bundle_id

        def on_download(percent: int | None, current: PackageInfo | None) -> None:
            _emit_json(_progress_event("downloading", percent, current, backend=backend_name))

        ipa_path, info = download_ipa(package, work_dir / "app.ipa", on_download)
        _emit_json(_progress_event("installing", 0, package, info, backend=backend_name))
        if args.verify_only:
            _emit_json(_progress_event("verified", 100, package, info, backend=backend_name))
            return 0

        def on_install(percent: int | None, _current: PackageInfo | None) -> None:
            _emit_json(_progress_event("installing", percent, package, info, backend=backend_name))

        install_package(args.device, ipa_path, info, on_install, backend=backend)
        _emit_json(_progress_event("succeeded", 100, package, info, backend=backend_name))
        return 0
    except IosAppInstallError as exc:
        _emit_json({"status": "failed", "progress": None, "appName": package.app_name if package else None, "version": info.version if info else (package.version if package else None), "backend": backend.kind if backend else None, "error": str(exc)})
        return 1
    except Exception as exc:  # noqa: BLE001
        _debug("unexpected: " + type(exc).__name__)
        _emit_json({"status": "failed", "progress": None, "appName": package.app_name if package else None, "version": info.version if info else (package.version if package else None), "backend": backend.kind if backend else None, "error": "安装失败，请重试。"})
        return 1
    finally:
        if owned_work_dir and not args.keep_work:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())