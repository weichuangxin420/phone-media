"""Stage the tiny pinned PyUSB wheel. Never downloads or installs USB drivers."""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import ssl
import sys
import urllib.request
import zipfile
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP / "python"))
from ios_quicktime_runtime import (  # noqa: E402
    PYUSB_VERSION, PYUSB_WHEEL_SHA256, PYUSB_WHEEL_SIZE, PYUSB_WHEEL_URL, verify_runtime,
)


def prepare(destination: Path):
    destination.mkdir(parents=True, exist_ok=True)
    wheel = DESKTOP / "artifacts" / "toolchains" / "pyusb-1.3.1-py3-none-any.whl"
    if not wheel.is_file() or hashlib.sha256(wheel.read_bytes()).hexdigest() != PYUSB_WHEEL_SHA256:
        context = ssl.create_default_context()
        # python.org macOS builds can lack their private CA bundle. Add the
        # system trust roots without disabling certificate/hostname validation.
        if sys.platform == "darwin" and Path("/etc/ssl/cert.pem").is_file():
            context.load_verify_locations(cafile="/etc/ssl/cert.pem")
        with urllib.request.urlopen(PYUSB_WHEEL_URL, timeout=30, context=context) as response:
            data = response.read(PYUSB_WHEEL_SIZE + 1)
        if len(data) != PYUSB_WHEEL_SIZE or hashlib.sha256(data).hexdigest() != PYUSB_WHEEL_SHA256:
            raise RuntimeError("PyUSB wheel 大小或 SHA-256 校验失败")
        wheel.parent.mkdir(parents=True, exist_ok=True)
        wheel.write_bytes(data)
    files = {}
    with zipfile.ZipFile(wheel) as archive:
        for item in archive.infolist():
            name = item.filename
            if item.is_dir() or not (name.startswith("usb/") or ".dist-info/" in name and "LICENSE" in name):
                continue
            relative = Path(name)
            if relative.is_absolute() or ".." in relative.parts or "\\" in name:
                raise RuntimeError("PyUSB wheel 包含非法路径")
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            content = archive.read(item)
            target.write_bytes(content)
            files[name] = hashlib.sha256(content).hexdigest()
    shutil.copy2(DESKTOP / "third_party" / "quicktime-NOTICE.txt", destination / "quicktime-NOTICE.txt")
    (destination / "runtime.json").write_text(json.dumps({
        "pyusbVersion": PYUSB_VERSION, "wheelSha256": PYUSB_WHEEL_SHA256, "files": files,
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    verify_runtime(destination)
    print("IOS_QUICKTIME_RUNTIME_OK pyusb=" + PYUSB_VERSION + " files=" + str(len(files)) + " drivers=not-included")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination)
