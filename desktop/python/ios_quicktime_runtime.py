"""Pinned user-mode dependency and fixed, privacy-safe Windows probe codes."""
from __future__ import annotations

import hashlib
import importlib.abc
import importlib.util
import json
import re
import sys
from pathlib import Path

PYUSB_VERSION = "1.3.1"
PYUSB_WHEEL_SIZE = 58465
PYUSB_WHEEL_SHA256 = "bf9b754557af4717fe80c2b07cc2b923a9151f5c08d17bdb5345dac09d6a0430"
PYUSB_WHEEL_URL = "https://files.pythonhosted.org/packages/28/b8/27e6312e86408a44fe16bd28ee12dd98608b39f7e7e57884a24e8f29b573/pyusb-1.3.1-py3-none-any.whl"

ERRORS = {
    10: "Windows iPhone 投屏原型仅支持 Windows x64；当前系统或架构不支持。",
    11: "缺少或损坏 Windows iPhone 采集依赖，请重新构建或安装应用。",
    12: "未找到当前 iPhone 的可用 USB 父设备，请关闭个人热点、保持解锁信任并重新连接。",
    13: "当前 iPhone 的 USB 父设备绑定不适合安全采集；应用不会自动替换 Apple 驱动。",
    14: "缺少当前 iPhone 的 libusb0 采集过滤驱动；Apple USB 538 驱动不能替代它。请查看 Windows iPhone 投屏说明。",
    15: "USB 采集过滤驱动未运行、签名不可信或当前设备状态异常。应用不会安装驱动或关闭系统安全功能。",
    16: "无法完成 USB 驱动只读检查，请查看 Windows iPhone 投屏说明。",
    17: "当前 iPhone 已处于其他投屏配置中，请关闭其他投屏软件并重新插拔手机后重试。",
    18: "无法唯一确认所选 iPhone 的 USB 身份，不会自动选择其他手机。",
    19: "无法打开所选 iPhone 的 USB 采集接口，请检查过滤驱动并关闭其他投屏软件。",
    20: "iPhone 返回了不支持或损坏的 QuickTime 视频数据。",
    21: "Windows iPhone USB 画面已断开，请保持手机解锁并重新连接。",
    22: "Windows iPhone 投屏原型目前只验证原生画质，请在设置中选择原生画质后重试。",
    23: "Windows iPhone 画面启动超时，请保持手机解锁并关闭其他投屏软件后重试。",
    24: "本应用的另一个会话正在采集这台 iPhone，请先关闭旧会话。",
    25: "所选 iPhone 暴露了多个 QuickTime 视频配置，暂无法安全选择采集接口。",
    40: "未能确认 USB 配置已恢复，请重新插拔 iPhone 后再使用相册或 Apple Devices。",
}


class CaptureError(RuntimeError):
    def __init__(self, code: int):
        self.code = code
        super().__init__(ERRORS.get(code, ERRORS[21]))


def usb_identifier(identifier: str) -> str:
    """Accept exact UDIDs or WPD USB IDs containing an actual Apple USB serial.

    WPD names, indexes, container GUIDs and generated 6&... instance IDs are not
    unique physical identities. Never match by name or select the first phone.
    """
    if not isinstance(identifier, str) or len(identifier) > 4096:
        raise CaptureError(18)
    candidate = identifier.strip()
    if not re.fullmatch(r"(?:[0-9A-Fa-f]{8}-?[0-9A-Fa-f]{16}|[0-9A-Fa-f]{40})", candidate):
        match = re.search(r"(?:^|[\\#])VID_05AC&PID_12A8(?:&MI_[0-9A-F]{2})?[\\#]([0-9A-F]{24}|[0-9A-F]{40})(?=[\\#]|$)", candidate, re.I)
        if match is None:
            raise CaptureError(18)
        candidate = match.group(1)
    return candidate.replace("-", "").lower()


def runtime_directory() -> Path:
    desktop = Path(__file__).resolve().parents[1]
    packaged = desktop / "vendor" / "ios-quicktime"
    return packaged if packaged.is_dir() else desktop / "artifacts" / "toolchains" / "ios-quicktime"


def _verified_sources(directory: Path | None = None) -> tuple[Path, dict[str, bytes]]:
    root = directory or runtime_directory()
    try:
        manifest_file = root / "runtime.json"
        if manifest_file.is_symlink() or manifest_file.stat().st_size > 64 * 1024:
            raise ValueError()
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        files = manifest["files"]
        if (manifest.get("pyusbVersion") != PYUSB_VERSION or
                manifest.get("wheelSha256") != PYUSB_WHEEL_SHA256 or
                not isinstance(files, dict) or not 1 <= len(files) <= 200 or
                "usb/core.py" not in files or "usb/backend/libusb0.py" not in files or
                not any("LICENSE" in name for name in files)):
            raise ValueError()
        total = 0
        sources = {}
        for name, digest in files.items():
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or "\\" in name:
                raise ValueError()
            path = root / relative
            if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
                raise ValueError()
            if path.stat().st_size > 4 * 1024 * 1024 - total:
                raise ValueError()
            with path.open("rb") as stream:
                content = stream.read(4 * 1024 * 1024 - total + 1)
            total += len(content)
            if total > 4 * 1024 * 1024 or hashlib.sha256(content).hexdigest() != digest:
                raise ValueError()
            if name.startswith("usb/"):
                if not name.endswith(".py"):
                    raise ValueError()
                sources[name] = content
        # Reject extra sources/native modules. Bytecode caches may be present,
        # but the source-only finder below never reads them (-B alone does not
        # prevent Python from executing existing .pyc files).
        if {p.relative_to(root).as_posix() for p in (root / "usb").rglob("*.py")} != {name for name in files if name.startswith("usb/") and name.endswith(".py")}:
            raise ValueError()
        if any(p.suffix.lower() in {".pyd", ".so", ".dll", ".dylib"} for p in (root / "usb").rglob("*")):
            raise ValueError()
        if "usb/__init__.py" not in sources or "usb/backend/__init__.py" not in sources:
            raise ValueError()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CaptureError(11) from exc
    return root, sources


def verify_runtime(directory: Path | None = None) -> Path:
    return _verified_sources(directory)[0]


class _VerifiedUSBImporter(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Only compile the bounded source snapshot whose hashes were checked.

    No runtime path is added to sys.path; package paths are empty. Even a valid
    timestamp/hash .pyc or a later file replacement cannot bypass this loader.
    Missing usb.* modules fail closed instead of falling through to other paths.
    """
    def __init__(self, root: Path, sources: dict[str, bytes]):
        self._root = root
        self._modules = {}
        for name, content in sources.items():
            package = name.endswith("/__init__.py")
            stem = name[:-12] if package else name[:-3]
            self._modules[stem.replace("/", ".")] = (name, content, package)

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "usb" and not fullname.startswith("usb."):
            return None
        if fullname not in self._modules:
            raise ModuleNotFoundError("未校验的 USB 依赖模块。", name=fullname)
        name, _content, package = self._modules[fullname]
        return importlib.util.spec_from_loader(fullname, self, origin=str(self._root / name), is_package=package)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name, content, _package = self._modules[module.__name__]
        module.__file__ = str(self._root / name)
        exec(compile(content, module.__file__, "exec", dont_inherit=True), module.__dict__)


def install_verified_importer(directory: Path | None = None) -> None:
    """Worker-only: install before the first PyUSB import, never in discovery."""
    root, sources = _verified_sources(directory)
    if any(name == "usb" or name.startswith("usb.") for name in sys.modules):
        raise CaptureError(11)
    sys.meta_path.insert(0, _VerifiedUSBImporter(root, sources))
