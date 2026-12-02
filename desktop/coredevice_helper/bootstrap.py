# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated entry point. No .pth execution, user site or Provider imports."""
from __future__ import annotations

import ctypes
import json
import logging
import os
from pathlib import Path
import platform
import sys
import types

def _arch_key(value: object) -> str:
    raw = str(value or "").strip().lower()
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(raw, raw)


def _configure_win32_vendor(vendor: Path) -> None:
    if sys.platform != "win32":
        return
    dll_dir = vendor / "pywin32_system32"
    if dll_dir.is_dir() and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(dll_dir.resolve()))
    for sub in ("win32/lib", "win32"):
        candidate = vendor / sub
        if candidate.is_dir():
            sys.path.insert(0, str(candidate.resolve()))
    try:
        import win32security  # noqa: F401
    except ImportError:
        stub = types.ModuleType("win32security")
        stub.WinBuiltinAdministratorsSid = 26  # type: ignore[attr-defined]
        stub.CreateWellKnownSid = lambda sid_type, _domain=None: sid_type  # type: ignore[attr-defined]
        stub.CheckTokenMembership = lambda _token, _sid: bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
        sys.modules["win32security"] = stub


sys.dont_write_bytecode = True
logging.disable(logging.CRITICAL)
root = Path(os.environ.get("PMD_COREDEVICE_RUNTIME", ""))
try:
    raw = (root / "manifest.json").read_bytes()
    if len(raw) > 512 * 1024:
        raise ValueError
    manifest = json.loads(raw)
    if (manifest.get("pymobiledevice3") != "11.52.1"
            or manifest.get("python") != f"{sys.version_info.major}.{sys.version_info.minor}"
            or manifest.get("platform") != sys.platform
            or _arch_key(manifest.get("arch")) != _arch_key(platform.machine())):
        raise ValueError
    vendor = root / "site-packages"
    if not (vendor / "pymobiledevice3").is_dir():
        raise ValueError
    sys.path.insert(0, str(vendor.resolve()))
    _configure_win32_vendor(vendor)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if "--prepare-only" in sys.argv:
        from prepare import main as prepare_main

        prepare_main()
    else:
        from worker import main

        main()
except SystemExit:
    raise
except Exception:
    # Do not expose tracebacks, device IDs, SDK error payloads or typed text.
    print(json.dumps({"event": "state", "phase": "error", "ready": False, "code": "runtime_invalid"}), flush=True)
    raise SystemExit(1)
