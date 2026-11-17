# SPDX-License-Identifier: GPL-3.0-or-later
"""Isolated entry point. No .pth execution, user site or Provider imports."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import platform
import sys

sys.dont_write_bytecode = True
logging.disable(logging.CRITICAL)
root = Path(os.environ.get("PMD_COREDEVICE_RUNTIME", ""))
try:
    raw = (root / "manifest.json").read_bytes()
    if len(raw) > 512 * 1024:
        raise ValueError
    manifest = json.loads(raw)
    if (manifest.get("pymobiledevice3") != "11.52.1" or manifest.get("python") != f"{sys.version_info.major}.{sys.version_info.minor}"
            or manifest.get("platform") != sys.platform or manifest.get("arch") != platform.machine()):
        raise ValueError
    vendor = root / "site-packages"
    if not (vendor / "pymobiledevice3").is_dir():
        raise ValueError
    sys.path.insert(0, str(vendor.resolve()))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from worker import main

    main()
except Exception:
    # Do not expose tracebacks, device IDs, SDK error payloads or typed text.
    print(json.dumps({"event": "state", "phase": "error", "ready": False, "code": "runtime_invalid"}), flush=True)
    raise SystemExit(1)
