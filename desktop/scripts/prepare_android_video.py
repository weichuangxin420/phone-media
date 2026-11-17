"""Stage the pinned, verified scrcpy server and its Apache-2.0 license."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

DESKTOP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DESKTOP / "python"))
from android_video import SERVER_SHA256, SERVER_URL, SERVER_VERSION, scrcpy_server_path  # noqa: E402


def prepare(destination: Path) -> None:
    source = scrcpy_server_path()
    if source is None:
        with urllib.request.urlopen(SERVER_URL, timeout=30) as response:
            data = response.read(2 * 1024 * 1024 + 1)
        if hashlib.sha256(data).hexdigest() != SERVER_SHA256:
            raise RuntimeError("scrcpy server SHA-256 校验失败")
        source = DESKTOP / "artifacts" / "toolchains" / f"scrcpy-server-v{SERVER_VERSION}.jar"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / "scrcpy-server.jar"
    shutil.copy2(source, target)
    if hashlib.sha256(target.read_bytes()).hexdigest() != SERVER_SHA256:
        raise RuntimeError("scrcpy server 复制校验失败")
    for name in ("scrcpy-LICENSE.txt", "scrcpy-NOTICE.txt"):
        shutil.copy2(DESKTOP / "third_party" / name, destination / name)
    print(f"ANDROID_VIDEO_COMPONENT_OK version={SERVER_VERSION} bytes={target.stat().st_size}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination)
