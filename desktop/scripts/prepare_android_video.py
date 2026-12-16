"""Stage the pinned, verified scrcpy server, its Apache-2.0 license, and the Android media helper JAR."""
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

ANDROID_HELPER_SHA256 = "ab15272ed075db8aa24c75249a2a2eb253d70ab019a980010788a033085e6368"
ANDROID_HELPER_SOURCE = DESKTOP / "native" / "android-media-helper.jar"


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
    if not ANDROID_HELPER_SOURCE.is_file():
        raise RuntimeError("缺少 Android 媒体 helper JAR：desktop/native/android-media-helper.jar")
    helper_target = destination / "android-media-helper.jar"
    shutil.copy2(ANDROID_HELPER_SOURCE, helper_target)
    if hashlib.sha256(helper_target.read_bytes()).hexdigest() != ANDROID_HELPER_SHA256:
        raise RuntimeError("Android 媒体 helper SHA-256 校验失败")
    print(
        f"ANDROID_VIDEO_COMPONENT_OK version={SERVER_VERSION} bytes={target.stat().st_size} "
        f"helper_bytes={helper_target.stat().st_size}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    prepare(parser.parse_args().destination)
