# SPDX-License-Identifier: GPL-3.0-or-later
"""Explicit, local-Xcode-only DDI preparation. Never called by discovery/startup.

Uses pymobiledevice3's GPL-3.0-or-later protocol implementation in a separate
process. Hardware personalization goes ONLY to Apple's HTTPS endpoint with
certificate validation, a bounded reply and no redirects. Never reboots,
enables Developer Mode, rolls a nonce or unmounts another developer image.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
import plistlib
import re
import ssl
import sys
import urllib.request
import urllib.parse

MAX_TSS_REPLY = 2 * 1024 * 1024
APPLE_TSS_URL = "https://gs.apple.com/TSS/controller?action=2"
DEFAULT_RESTORE = Path("/Library/Developer/DeveloperDiskImages/iOS_DDI/Restore")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise RuntimeError("tss_redirect_refused")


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


async def prepare(identifier: str, restore_dir: Path, progress=lambda _stage: None) -> dict:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.exceptions import CryptexdError
    from pymobiledevice3.remote.rsd_tunnel import PreferredRsdTunnel
    from pymobiledevice3.restore.tss import TSSRequest
    from pymobiledevice3.services.cryptexd import CryptexdService, DDI_CRYPTEX_IDENTIFIER, load_cryptex1_assets
    from pymobiledevice3.services.mobile_image_mounter import PersonalizedImageMounter

    if not identifier:
        raise RuntimeError("device_required")
    if not (restore_dir / "BuildManifest.plist").is_file():
        raise RuntimeError("local_xcode_ddi_missing")
    progress("checking_device")
    lockdown = await create_using_usbmux(serial=identifier, connection_type="USB", autopair=False)
    try:
        if not await lockdown.get_developer_mode_status():
            raise RuntimeError("developer_mode_required")
    finally:
        await lockdown.close()
    progress("opening_tunnel")
    async with PreferredRsdTunnel(serial=identifier, autopair=False) as rsd:
        existing = (rsd.peer_info or {}).get("Services", {})
        if "com.apple.coredevice.displayservice" in existing:
            return {"prepared": True, "changed": False}
        cryptex = CryptexdService(rsd)
        installed = await cryptex.copy_installed()
        if any(item.identifier == DDI_CRYPTEX_IDENTIFIER for item in installed):
            return {"prepared": False, "changed": False, "code": "ddi_installed_services_unavailable"}
        async with PersonalizedImageMounter(lockdown=rsd) as mounter:
            await mounter.raise_if_cannot_mount()
            if await mounter.is_image_mounted(PersonalizedImageMounter.IMAGE_TYPE):
                raise RuntimeError("existing_image_not_replaced")
        progress("reading_local_image")
        assets = load_cryptex1_assets(restore_dir)
        request = TSSRequest()
        request.add_cryptex1_tags(
            assets.build_identity, await cryptex.read_personalization_identifiers(),
            await cryptex.cryptex_nonce(assets.nonce_domain),
        )
        progress("apple_authorization")
        ticket = await asyncio.to_thread(sign_personalization, request._request)
        # Ephemeral until reboot: do not silently persist a development image.
        progress("installing_temporary_image")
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
                    return {"prepared": True, "changed": True}
            except Exception:
                pass
            raise RuntimeError("ddi_confirmation_pending") from None
        installed = await cryptex.copy_installed()
        if not any(item.identifier == DDI_CRYPTEX_IDENTIFIER for item in installed):
            raise RuntimeError("ddi_install_not_confirmed")
    return {"prepared": True, "changed": True}


def main() -> None:
    logging.disable(logging.CRITICAL)
    if "--confirm-apple-personalization" not in sys.argv:
        print(json.dumps({"ok": False, "code": "explicit_confirmation_required"}), flush=True)
        raise SystemExit(1)
    identifier = os.environ.get("PMD_COREDEVICE_ID", "")
    restore = Path(os.environ.get("PMD_COREDEVICE_DDI", str(DEFAULT_RESTORE)))
    try:
        result = asyncio.run(asyncio.wait_for(prepare(identifier, restore), timeout=100))
        print(json.dumps({"ok": True, **result}), flush=True)
    except Exception as exc:
        safe = str(exc) if isinstance(exc, RuntimeError) and re.fullmatch(r"[a-z_]{1,80}", str(exc)) else type(exc).__name__
        print(json.dumps({"ok": False, "code": safe[:100]}), flush=True)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
