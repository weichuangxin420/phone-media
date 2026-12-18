# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit DDI preparation. Never called by discovery or startup.

Uses pymobiledevice3's GPL-3.0-or-later protocol implementation in a separate
process. Hardware personalization goes ONLY to Apple's HTTPS endpoint with
certificate validation, a bounded reply and no redirects. On Windows (when
explicitly confirmed with --allow-ddi-download), Cryptex1 DDI assets are
cached under the bounded local app cache if local Xcode assets are absent.
Never reboots, enables Developer Mode, rolls a nonce or unmounts another image.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import shutil
import ssl
import sys
import time
import urllib.request
import urllib.parse
import uuid

MAX_TSS_REPLY = 2 * 1024 * 1024
APPLE_TSS_URL = "https://gs.apple.com/TSS/controller?action=2"
DEFAULT_RESTORE = Path("/Library/Developer/DeveloperDiskImages/iOS_DDI/Restore")
DDI_RAW_HOST = "raw.githubusercontent.com"
DDI_RAW_BASE_URL = (
    "https://raw.githubusercontent.com/doronz88/DeveloperDiskImage/main/"
    "PersonalizedImages/Xcode_iOS_DDI_Cryptex"
)
DDI_FILES: tuple[tuple[str, int], ...] = (
    ("BuildManifest.plist", 4 * 1024 * 1024),
    ("Image.dmg", 256 * 1024 * 1024),
    ("Image.dmg.trustcache", 4 * 1024 * 1024),
    ("Image.dmg.cryptex_info", 4 * 1024 * 1024),
    ("Image.dmg.root_hash", 4 * 1024 * 1024),
)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise RuntimeError("tss_redirect_refused")


class DdiRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != DDI_RAW_HOST:
            raise RuntimeError("ddi_download_failed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def default_ddi_cache_dir() -> Path:
    explicit = os.environ.get("PMD_COREDEVICE_DDI_CACHE", "").strip()
    if explicit:
        return Path(explicit)
    artifacts = os.environ.get("PMD_ARTIFACTS_DIR", "").strip()
    if artifacts:
        return Path(artifacts) / "cache" / "ios-ddi-cryptex" / "Restore"
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else (Path.home() / "AppData" / "Local")
        return base / "Phone Media" / "Cache" / "ios-ddi-cryptex" / "Restore"
    return Path.home() / "Library" / "Caches" / "Phone Media" / "ios-ddi-cryptex" / "Restore"


def _valid_cached_ddi(directory: Path) -> bool:
    for name, max_bytes in DDI_FILES:
        path = directory / name
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            return False
        if size <= 0 or size > max_bytes:
            return False
    try:
        manifest = plistlib.loads((directory / "BuildManifest.plist").read_bytes())
    except Exception:
        return False
    return isinstance(manifest, dict) and bool(manifest.get("BuildIdentities"))


def ensure_cached_ddi(
    cache_dir: Path,
    progress=lambda _stage: None,
    log_cb=lambda _msg: None,
) -> Path:
    """Return a validated Restore dir containing Cryptex1 DDI files, downloading if missing."""
    if _valid_cached_ddi(cache_dir):
        log_cb("prepare ddi_source=cache files=5")
        return cache_dir
    import truststore

    progress("downloading_ddi")
    started_at = time.monotonic()
    parent = cache_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    staging = parent / f".ddi-stage-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    staging.mkdir(parents=True, exist_ok=True)
    opener = urllib.request.build_opener(
        DdiRedirectHandler(),
        urllib.request.HTTPSHandler(context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
    )
    total_bytes = 0
    try:
        for name, max_bytes in DDI_FILES:
            if Path(name).name != name:
                raise RuntimeError("ddi_download_failed")
            url = f"{DDI_RAW_BASE_URL}/{urllib.parse.quote(name)}"
            req = urllib.request.Request(url, method="GET", headers={"User-Agent": "PhoneMedia/1.0"})
            target = staging / name
            written = 0
            with opener.open(req, timeout=60) as response, target.open("wb") as out:
                final_host = urllib.parse.urlparse(response.url).hostname
                if response.status != 200 or final_host != DDI_RAW_HOST:
                    raise RuntimeError("ddi_download_failed")
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > max_bytes:
                        raise RuntimeError("ddi_download_failed")
                    out.write(chunk)
            if written <= 0:
                raise RuntimeError("ddi_download_failed")
            total_bytes += written
        if not _valid_cached_ddi(staging):
            raise RuntimeError("ddi_download_failed")
        if cache_dir.exists():
            backup = parent / f".ddi-old-{uuid.uuid4().hex[:8]}"
            cache_dir.rename(backup)
            shutil.rmtree(backup, ignore_errors=True)
        staging.rename(cache_dir)
    except RuntimeError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    except Exception as exc:
        shutil.rmtree(staging, ignore_errors=True)
        raise RuntimeError("ddi_download_failed") from exc
    elapsed_ms = int(round((time.monotonic() - started_at) * 1000))
    log_cb(f"prepare ddi_source=download bytes={total_bytes} ms={elapsed_ms}")
    return cache_dir


def sign_personalization(values: dict) -> bytes:
    """The request contains ECID/chip/nonce; never log it or the reply body."""
    import truststore

    request = urllib.request.Request(
        APPLE_TSS_URL, data=plistlib.dumps(values), method="POST",
        headers={"Content-Type": "text/xml; charset=utf-8", "User-Agent": "InetURL/1.0"},
    )
    opener = urllib.request.build_opener(
        NoRedirect(), urllib.request.HTTPSHandler(context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)),
    )
    with opener.open(request, timeout=25) as response:
        if response.status != 200 or response.url != APPLE_TSS_URL:
            raise RuntimeError("tss_response_rejected")
        content = response.read(MAX_TSS_REPLY + 1)
    if len(content) > MAX_TSS_REPLY:
        raise RuntimeError("tss_signing_refused")
    marker = b"REQUEST_STRING="
    if marker not in content:
        raise RuntimeError("tss_ticket_missing")
    prefix = content.split(marker, 1)[0]
    fields = urllib.parse.parse_qs(prefix.decode("ascii", errors="strict"))
    if fields.get("STATUS") != ["0"] or fields.get("MESSAGE") != ["SUCCESS"]:
        raise RuntimeError("tss_signing_refused")
    result = plistlib.loads(content.split(marker, 1)[1])
    ticket = result.get("Cryptex1,Ticket") or result.get("ApImg4Ticket")
    if not isinstance(ticket, bytes) or not ticket or len(ticket) > 1024 * 1024:
        raise RuntimeError("tss_ticket_invalid")
    return ticket


def _safe_ios_version(version: object) -> str:
    raw = str(version or "").strip()
    return raw if re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}", raw) else "unknown"


class UnsupportedIOSVersionError(ValueError):
    def __init__(self, ios_version: str) -> None:
        super().__init__("unsupported_ios")
        self.ios_version = _safe_ios_version(ios_version)


# 开始 iOS 投屏采集时手机 USB 会短暂重新枚举（实测约 1–3 秒）；CoreDevice
# 控制进程如果恰好在这段时间里查设备，会误报 usb_device_not_found 并整场投屏
# 都连不上。首次查不到时在窗口内轮询，等设备重新出现。
USB_DISCOVERY_WAIT_SECONDS = 8.0
USB_DISCOVERY_POLL_SECONDS = 0.4


async def resolve_usb_serial(
    identifier: str,
    *,
    wait_seconds: float = USB_DISCOVERY_WAIT_SECONDS,
    log_cb=None,
) -> str:
    """Resolve the exact case-preserved serial reported by usbmuxd on a wired USB link."""
    from policy import canonical_udid_match
    from pymobiledevice3.usbmux import select_devices_by_connection_type

    if not identifier:
        raise RuntimeError("device_required")
    deadline = time.monotonic() + max(0.0, wait_seconds)
    attempts = 0
    waiting_logged = False
    while True:
        attempts += 1
        usb_devices = await select_devices_by_connection_type("USB")
        matches = [dev for dev in usb_devices if canonical_udid_match(getattr(dev, "serial", ""), identifier)]
        if matches:
            if len(matches) > 1:
                raise RuntimeError("ambiguous_usb_device")
            if waiting_logged and callable(log_cb):
                log_cb("check_device usb_recovered attempts=%d" % attempts)
            return str(matches[0].serial)
        now = time.monotonic()
        if now >= deadline:
            raise RuntimeError("usb_device_not_found")
        if not waiting_logged:
            waiting_logged = True
            if callable(log_cb):
                log_cb("check_device usb_waiting attempts=%d" % attempts)
        await asyncio.sleep(min(USB_DISCOVERY_POLL_SECONDS, max(0.0, deadline - now)))


async def check_usb_lockdown(
    identifier: str,
    *,
    require_dev_mode: bool = False,
    log_cb=lambda _msg: None,
) -> tuple[str, str]:
    """Verify wired USB presence and iOS >= 27.0 via lockdown before any tunnel or DDI work."""
    from packaging.version import Version
    from pymobiledevice3.lockdown import create_using_usbmux

    started = time.monotonic()
    exact_serial = await resolve_usb_serial(identifier, log_cb=log_cb)
    lockdown = await create_using_usbmux(serial=exact_serial, connection_type="USB", autopair=False)
    try:
        # autopair=False 时 SDK 可能返回尚未配对的客户端，不能把读不到版本误报为旧系统。
        if sys.platform == "win32" and not lockdown.paired:
            raise RuntimeError("not_paired")
        raw_ver = getattr(lockdown, "product_version", None) or (getattr(lockdown, "all_values", None) or {}).get("ProductVersion") or ""
        safe_ver = _safe_ios_version(raw_ver)
        try:
            supported = Version(str(raw_ver or "1.0")) >= Version("27.0")
        except Exception:
            supported = False
        if not supported:
            log_cb(f"check_device result=unsupported_ios ios={safe_ver} ms={int(round((time.monotonic() - started) * 1000))}")
            raise UnsupportedIOSVersionError(safe_ver)
        if require_dev_mode and not await lockdown.get_developer_mode_status():
            log_cb(f"check_device result=developer_mode_required ios={safe_ver}")
            raise RuntimeError("developer_mode_required")
    finally:
        await lockdown.close()
    log_cb(f"check_device result=ok ios={safe_ver} ms={int(round((time.monotonic() - started) * 1000))}")
    return exact_serial, safe_ver


async def read_developer_mode(exact_serial: str) -> bool:
    """Read developer-mode status on an already-resolved wired USB serial."""
    from pymobiledevice3.lockdown import create_using_usbmux

    lockdown = await create_using_usbmux(serial=exact_serial, connection_type="USB", autopair=False)
    try:
        return bool(await lockdown.get_developer_mode_status())
    finally:
        await lockdown.close()


async def has_installed_ddi_cryptex(rsd, *, timeout: float = 4.0) -> bool | None:
    """Whether the RSD device already has the DDI cryptex; None when the probe fails."""
    from pymobiledevice3.services.cryptexd import CryptexdService, DDI_CRYPTEX_IDENTIFIER

    try:
        async with asyncio.timeout(timeout):
            installed = await CryptexdService(rsd).copy_installed()
    except Exception:
        return None
    return any(getattr(item, "identifier", None) == DDI_CRYPTEX_IDENTIFIER for item in installed)


@asynccontextmanager
async def open_usb_rsd_tunnel(exact_serial: str):
    """Open a strictly wired-USB RSD tunnel (remotepairing Bonjour fallback disabled)."""
    from pymobiledevice3.exceptions import UserspaceTunnelUnavailableError
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

    tunnel = UserspaceRsdTunnel(serial=exact_serial, autopair=False, remotepairing_fallback=False)
    try:
        rsd = await tunnel.aopen()
    except UserspaceTunnelUnavailableError:
        await tunnel.aclose()
        if sys.platform != "darwin":
            raise
        from pymobiledevice3.remote.native_tunnel import NativeRemotedTunnel

        native = NativeRemotedTunnel(serial=exact_serial)
        try:
            rsd = await native.aopen()
        except BaseException:
            await native.aclose()
            raise
        try:
            yield rsd
        finally:
            await native.aclose()
        return
    except BaseException:
        await tunnel.aclose()
        raise
    try:
        yield rsd
    finally:
        await tunnel.aclose()


async def prepare(
    identifier: str,
    restore_dir: Path,
    progress=lambda _stage: None,
    *,
    allow_download: bool = False,
    cache_dir: Path | None = None,
    log_cb=lambda _msg: None,
    prechecked_serial: str | None = None,
) -> dict:
    from pymobiledevice3.exceptions import CryptexdError
    from pymobiledevice3.restore.tss import TSSRequest
    from pymobiledevice3.services.cryptexd import CryptexdService, DDI_CRYPTEX_IDENTIFIER, load_cryptex1_assets
    from pymobiledevice3.services.mobile_image_mounter import PersonalizedImageMounter

    total_started = time.monotonic()
    if not identifier:
        raise RuntimeError("device_required")
    has_local = (restore_dir / "BuildManifest.plist").is_file()
    if not has_local and not allow_download:
        raise RuntimeError("local_xcode_ddi_missing")
    progress("checking_device")
    if prechecked_serial:
        exact_serial = prechecked_serial
    else:
        exact_serial, _ = await check_usb_lockdown(identifier, require_dev_mode=True, log_cb=log_cb)
    progress("opening_tunnel")
    step_started = time.monotonic()
    async with open_usb_rsd_tunnel(exact_serial) as rsd:
        ios_ver = _safe_ios_version(getattr(rsd, "product_version", ""))
        log_cb(f"prepare stage=opening_tunnel ios={ios_ver} ms={int(round((time.monotonic() - step_started) * 1000))}")
        existing = (rsd.peer_info or {}).get("Services", {})
        if "com.apple.coredevice.displayservice" in existing:
            log_cb(f"prepare result=already_ready totalMs={int(round((time.monotonic() - total_started) * 1000))}")
            return {"prepared": True, "changed": False}
        cryptex = CryptexdService(rsd)
        installed = await cryptex.copy_installed()
        if any(item.identifier == DDI_CRYPTEX_IDENTIFIER for item in installed):
            log_cb("prepare result=ddi_installed_services_unavailable")
            return {"prepared": False, "changed": False, "code": "ddi_installed_services_unavailable"}
        async with PersonalizedImageMounter(lockdown=rsd) as mounter:
            await mounter.raise_if_cannot_mount()
            if await mounter.is_image_mounted(PersonalizedImageMounter.IMAGE_TYPE):
                raise RuntimeError("existing_image_not_replaced")
        if has_local:
            effective_restore = restore_dir
            log_cb("prepare ddi_source=local")
        else:
            effective_restore = await asyncio.to_thread(
                ensure_cached_ddi,
                cache_dir or default_ddi_cache_dir(),
                progress,
                log_cb,
            )
        progress("reading_local_image")
        assets = load_cryptex1_assets(effective_restore)
        request = TSSRequest()
        request.add_cryptex1_tags(
            assets.build_identity, await cryptex.read_personalization_identifiers(),
            await cryptex.cryptex_nonce(assets.nonce_domain),
        )
        progress("apple_authorization")
        tss_started = time.monotonic()
        ticket = await asyncio.to_thread(sign_personalization, request._request)
        log_cb(f"prepare stage=apple_authorization ms={int(round((time.monotonic() - tss_started) * 1000))}")
        # Ephemeral until reboot: do not silently persist a development image.
        progress("installing_temporary_image")
        install_started = time.monotonic()
        try:
            await cryptex.install(
                assets.image, assets.trustcache, ticket, assets.info, assets.volumehash,
                assets.cryptex1_properties, persistence=0, nonce_persistence=0,
            )
        except CryptexdError:
            # A locked device can finish the accepted install only after unlock,
            # past the RPC deadline. Do not replay or claim definite failure.
            try:
                installed = await asyncio.wait_for(cryptex.copy_installed(), 8)
                if any(item.identifier == DDI_CRYPTEX_IDENTIFIER for item in installed):
                    log_cb(f"prepare result=installed_late totalMs={int(round((time.monotonic() - total_started) * 1000))}")
                    return {"prepared": True, "changed": True}
            except Exception:
                pass
            raise RuntimeError("ddi_confirmation_pending") from None
        installed = await cryptex.copy_installed()
        if not any(item.identifier == DDI_CRYPTEX_IDENTIFIER for item in installed):
            raise RuntimeError("ddi_install_not_confirmed")
        log_cb(
            f"prepare stage=installing_temporary_image ms={int(round((time.monotonic() - install_started) * 1000))} "
            f"totalMs={int(round((time.monotonic() - total_started) * 1000))}"
        )
    # Give dtremotedisplayd a brief moment to publish DisplayService on RSD.
    await asyncio.sleep(0.6)
    return {"prepared": True, "changed": True}


def main() -> None:
    logging.disable(logging.CRITICAL)
    if "--confirm-apple-personalization" not in sys.argv:
        print(json.dumps({"ok": False, "code": "explicit_confirmation_required"}), flush=True)
        raise SystemExit(1)
    identifier = os.environ.get("PMD_COREDEVICE_ID", "")
    restore = Path(os.environ.get("PMD_COREDEVICE_DDI", str(DEFAULT_RESTORE)))
    allow_download = "--allow-ddi-download" in sys.argv
    timeout = 180 if allow_download else 100
    try:
        result = asyncio.run(asyncio.wait_for(prepare(identifier, restore, allow_download=allow_download), timeout=timeout))
        print(json.dumps({"ok": True, **result}), flush=True)
    except Exception as exc:
        safe = str(exc) if isinstance(exc, RuntimeError) and re.fullmatch(r"[a-z_]{1,80}", str(exc)) else type(exc).__name__
        print(json.dumps({"ok": False, "code": safe[:100]}), flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
