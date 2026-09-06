"""Bounded archive helpers for the native Windows portable-package builder."""

from __future__ import annotations

import argparse
import ctypes
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import zipfile


def extract_zstd(archive: Path, destination: Path, build_tools: Path) -> None:
    sys.path.insert(0, str(build_tools))
    import zstandard

    with archive.open("rb") as source:
        with zstandard.ZstdDecompressor().stream_reader(source) as reader:
            with tarfile.open(fileobj=reader, mode="r|") as contents:
                contents.extractall(destination, filter="data")


def verify(package: Path) -> None:
    # Do not let an SDK or developer tool on the host PATH hide a missing DLL.
    windows = Path(os.environ["SystemRoot"])
    os.environ["PATH"] = os.pathsep.join((str(windows / "System32"), str(windows)))
    sys.path.insert(0, str(package))
    import PIL.Image
    import cv2
    import pi_heif
    from tkinterdnd2 import TkinterDnD

    assert sys.version_info[:2] == (3, 12), sys.version
    assert sys.maxsize > 2**32
    assert Path(sys.executable).resolve().is_relative_to(package)
    root = TkinterDnD.Tk()
    root.withdraw()
    try:
        print("TK_DND_OK", root.tk.call("info", "patchlevel"), root.TkdndVersion)
    finally:
        root.destroy()
    with os.add_dll_directory(str(package / "bin")):
        for library in (package / "bin").glob("*.dll"):
            ctypes.CDLL(str(library))
    print("IPHONE_DLL_OK")
    for binary, argument in (
        ("platform-tools/adb.exe", "version"),
        ("ffmpeg/bin/ffmpeg.exe", "-version"),
        ("ffmpeg/bin/ffplay.exe", "-version"),
        ("bin/idevice_id.exe", "--version"),
        ("bin/ideviceinfo.exe", "--version"),
    ):
        result = subprocess.run(
            [str(package / binary), argument], capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise RuntimeError(f"{binary}: exit {result.returncode}: {result.stderr[:1000]!r}")
        print("BINARY_OK", binary, (result.stdout or result.stderr).decode("utf-8", "replace").splitlines()[0])
    versions = {
        name: importlib.metadata.version(name)
        for name in ("Pillow", "pi-heif", "opencv-python", "numpy", "tkinterdnd2")
    }
    (package / "python-dependencies.json").write_text(
        json.dumps(versions, indent=2) + "\n", encoding="utf-8"
    )
    print("PYTHON_DEPENDENCIES_OK", json.dumps(versions))


def normalize_launchers(package: Path) -> None:
    """Cross builds must retain Windows batch line endings and PS 5.1 Unicode."""
    for path in package.iterdir():
        if path.suffix.lower() not in {".cmd", ".ps1"}:
            continue
        text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        encoding = "utf-8-sig" if path.suffix.lower() == ".ps1" else "utf-8"
        path.write_bytes(text.replace("\n", "\r\n").encode(encoding))
    print("WINDOWS_LAUNCHER_ENCODING_OK")


def archive_package(package: Path, destination: Path) -> None:
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(package.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            archive.write(path, path.relative_to(package.parent))
    with zipfile.ZipFile(destination) as archive:
        failed = archive.testzip()
        if failed is not None:
            raise RuntimeError(f"ZIP verification failed: {failed}")
    print("ZIP_CRC_OK", destination)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("extract-zstd", "verify", "zip", "normalize"))
    parser.add_argument("paths", nargs="+", type=Path)
    args = parser.parse_args()
    {"extract-zstd": extract_zstd, "verify": verify, "zip": archive_package,
     "normalize": normalize_launchers}[args.action](*args.paths)


if __name__ == "__main__":
    main()
