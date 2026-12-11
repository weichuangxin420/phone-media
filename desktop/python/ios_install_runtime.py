#!/usr/bin/env python3
"""通过 pymobiledevice3 库 API 安装 IPA（不依赖 CLI 的 typer/ansilogs）。

Windows 的 coredevice-runtime 为 CoreDevice 视频/控制裁剪，缺少
`python -m pymobiledevice3` 所需的 ansilogs/typer 等 CLI 依赖。本脚本由
ios_app_install.py 以子进程方式启动，只通过库 API 安装：优先
StreamingZipConduitService，失败或 --no-streaming 时回退分块 AFC 上传 +
InstallationProxyService（不把整个 IPA 读进内存，并按 bundle id 选择
Install/Upgrade）。stdout 只输出进度，stderr 只输出脱敏短句；不打印
UDID、完整 IPA 路径或用户目录。
"""
from __future__ import annotations

import argparse
import sys
import types
import uuid
from pathlib import Path
from typing import Any


def _redact(value: object, udid: str, ipa: Path) -> str:
    """把异常文本压成一行，并去掉设备 ID、IPA 路径和常见用户目录。"""
    text = " ".join(str(value or "").split())
    if udid:
        text = text.replace(udid, "<设备>")
    text = text.replace(str(ipa), "<路径>")
    text = text.replace(str(ipa.parent), "<路径>")
    home = str(Path.home())
    if home:
        text = text.replace(home, "<路径>")
    for token in text.split():
        if token.startswith(("C:\\Users\\", "/Users/", "/var/folders/")):
            text = text.replace(token, "<路径>")
    return text[:200]


def _emit_progress(percent: Any, *_args: Any) -> None:
    """把库回调的百分比转成 ios_app_install.py 能解析的一行进度。"""
    try:
        value = max(0, min(100, int(percent)))
    except (TypeError, ValueError):
        return
    print("Installing: " + str(value) + "%", flush=True)


def _ensure_pygnuutils_importable() -> None:
    """AFC 模块顶层会 import pygnuutils，但安装流程不调用它的 ls 命令。

    裁剪后的 coredevice-runtime 没有 pygnuutils；安装只使用 AFC 的上传/删除
    等基础方法，因此缺失时注入最小占位模块，避免为一个未使用的 shell 命令
    放大运行时依赖。完整运行时存在 pygnuutils 时完全不介入。
    """
    try:
        import pygnuutils.cli.ls  # noqa: F401
        import pygnuutils.ls  # noqa: F401
        return
    except ModuleNotFoundError:
        # 清掉可能已部分导入的包，避免占位模块和残缺真实包混用。
        for name in list(sys.modules):
            if name == "pygnuutils" or name.startswith("pygnuutils."):
                sys.modules.pop(name, None)

    class _DummyClick:
        """AFC 只在交互式 ls 中访问 click.exceptions.Exit。"""

        class exceptions:
            class Exit(Exception):
                pass

    class _LsStub:
        pass

    class _Ls:
        pass

    package = types.ModuleType("pygnuutils")
    package.__path__ = []  # type: ignore[attr-defined]
    cli = types.ModuleType("pygnuutils.cli")
    cli.__path__ = []  # type: ignore[attr-defined]
    cli_ls = types.ModuleType("pygnuutils.cli.ls")
    cli_ls.click = _DummyClick  # type: ignore[attr-defined]
    cli_ls.ls = lambda *_args, **_kwargs: None  # type: ignore[attr-defined]
    ls_module = types.ModuleType("pygnuutils.ls")
    ls_module.Ls = _Ls  # type: ignore[attr-defined]
    ls_module.LsStub = _LsStub  # type: ignore[attr-defined]
    sys.modules.update({
        "pygnuutils": package,
        "pygnuutils.cli": cli,
        "pygnuutils.cli.ls": cli_ls,
        "pygnuutils.ls": ls_module,
    })


def _load_install_services() -> tuple[type, type]:
    """延迟导入安装服务；只有真正安装时才加载较大的库。"""
    _ensure_pygnuutils_importable()
    from pymobiledevice3.services.installation_proxy import InstallationProxyService
    from pymobiledevice3.services.streaming_zip_conduit import StreamingZipConduitService

    return InstallationProxyService, StreamingZipConduitService


def _install_command_name(installed: dict, bundle_id: str) -> str:
    """已安装同一 bundle 时用 Upgrade；否则用 Install。"""
    return "Upgrade" if bundle_id and bundle_id in installed else "Install"


async def _install_via_afc(
    lockdown: Any, ipa: Path, bundle_id: str, handler: Any
) -> None:
    """分块 AFC 上传后安装，避免 installation_proxy 把整个 IPA 读进内存。"""
    from pymobiledevice3.services.afc import AfcService
    from pymobiledevice3.services.installation_proxy import (
        TEMP_REMOTE_BASEDIR,
        InstallationProxyService,
    )

    remote_path = f"{TEMP_REMOTE_BASEDIR}/{uuid.uuid4()}.ipa"
    async with AfcService(lockdown) as afc:
        await afc.makedirs(TEMP_REMOTE_BASEDIR)
        try:
            # push() 对大于 4 MiB 的文件分块读取；progress_bar=False 避免向
            # stdout 写进度条，安装进度仍由 installation_proxy 回调提供。
            await afc.push(str(ipa), remote_path, progress_bar=False)
            async with InstallationProxyService(lockdown) as service:
                installed: dict = {}
                if bundle_id:
                    try:
                        installed = await service.get_apps(
                            application_type="Any",
                            bundle_identifiers=[bundle_id],
                        )
                    except Exception:
                        installed = {}
                command = _install_command_name(installed, bundle_id)
                await service.send_package(command, {}, handler, remote_path)
        finally:
            try:
                await afc.rm_single(remote_path, force=True)
            except Exception:
                pass


async def _install(
    udid: str, ipa: Path, streaming: bool, bundle_id: str = ""
) -> None:
    """连接 USB 设备，优先流式安装，失败后回退分块 AFC 上传。"""
    from pymobiledevice3.lockdown import create_using_usbmux

    _, StreamingZipConduitService = _load_install_services()
    lockdown = None
    try:
        lockdown = await create_using_usbmux(
            serial=udid,
            autopair=True,
            connection_type="USB",
        )
        if streaming:
            try:
                async with StreamingZipConduitService(lockdown) as service:
                    await service.install(ipa, handler=_emit_progress)
                return
            except Exception:
                # 流式通道失败时只重试一次；最终错误由 main 统一脱敏。
                print("流式安装失败，改用分块上传重试。", file=sys.stderr, flush=True)
        await _install_via_afc(lockdown, ipa, bundle_id, _emit_progress)
    finally:
        if lockdown is not None:
            try:
                await lockdown.close()
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install an IPA through the pymobiledevice3 library")
    parser.add_argument("--udid", required=True, help="Target iPhone UDID")
    parser.add_argument("--ipa", required=True, type=Path, help="Local .ipa file")
    parser.add_argument("--bundle-id", default="", help="Bundle id for Install/Upgrade selection")
    parser.add_argument("--no-streaming", action="store_true", help="Use installation_proxy directly")
    args = parser.parse_args(argv)
    udid = str(args.udid or "").strip()
    ipa = args.ipa
    if not udid or not ipa.is_file():
        print("iOS 安装参数无效。", file=sys.stderr, flush=True)
        return 1
    try:
        from pymobiledevice3.utils import get_asyncio_loop

        loop = get_asyncio_loop()
        try:
            loop.run_until_complete(
                _install(udid, ipa, not args.no_streaming, str(args.bundle_id or "").strip())
            )
        finally:
            loop.close()
    except Exception as exc:
        detail = _redact(exc, udid, ipa)
        print("iOS 应用安装失败：" + (detail or "未知错误"), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
