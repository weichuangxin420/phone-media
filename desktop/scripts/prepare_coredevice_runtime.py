#!/usr/bin/env python3
"""Stage a pinned, isolated macOS / Windows USB-control & video SDK; never connect to a phone.

Supports native staging from an isolated venv (macOS or Windows) as well as
cross-platform wheel staging for Windows x64 (`--target-platform win32
--python-version 3.12`) from macOS. Build output contains Python source/metadata,
native dependencies, and original corresponding-source archives for copyleft
dependencies. No global pip writes.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid
import zipfile

DESKTOP = Path(__file__).resolve().parents[1]
PROFILE = DESKTOP / "coredevice_helper/runtime-profile.json"
COPYLEFT = frozenset({"pymobiledevice3", "pmd-pytcp", "pmd-net-addr", "pmd-net-proto", "ioregistry",
                      "ipsw-parser", "opack2", "pylzss", "certifi", "pytun-pmd3"})
MACOS_ONLY_PACKAGES = frozenset({"ioregistry"})
WIN32_EXTRA_PACKAGES = {
    "colorama": "0.4.6",
    "win32-setctime": "1.2.1",
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise RuntimeError("source download redirect refused")


def _pypi_release_urls(name: str, version: str) -> list[dict]:
    import truststore
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(
        context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    info_url = f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json"
    with opener.open(info_url, timeout=25) as response:
        raw = response.read(4 * 1024 * 1024 + 1)
    if len(raw) > 4 * 1024 * 1024:
        raise RuntimeError("PyPI metadata too large")
    return json.loads(raw).get("urls", [])


def _download_verified_hosted_file(item: dict, target: Path, cached: Path | None = None) -> None:
    import truststore
    parsed = urllib.parse.urlparse(item["url"])
    filename = item["filename"]
    size, digest = item["size"], item["digests"]["sha256"]
    if (parsed.scheme != "https" or parsed.hostname != "files.pythonhosted.org"
            or Path(filename).name != filename or not 0 < size <= 100 * 1024 * 1024):
        raise RuntimeError(f"download location rejected: {filename}")
    if (cached is not None and cached.is_file() and cached.stat().st_size == size
            and hashlib.file_digest(cached.open("rb"), "sha256").hexdigest() == digest):
        shutil.copyfile(cached, target)
        return
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(
        context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    hasher, total = hashlib.sha256(), 0
    with opener.open(item["url"], timeout=60) as response, target.open("wb") as output:
        while chunk := response.read(256 * 1024):
            total += len(chunk)
            if total > size:
                raise RuntimeError(f"download exceeds declared size: {filename}")
            hasher.update(chunk)
            output.write(chunk)
    if total != size or hasher.hexdigest() != digest:
        raise RuntimeError(f"download hash mismatch: {filename}")


def source_archive(name: str, version: str, destination: Path, previous: Path) -> dict:
    urls = _pypi_release_urls(name, version)
    sdists = [item for item in urls if item.get("packagetype") == "sdist"]
    if len(sdists) != 1:
        raise RuntimeError(f"no unique source archive: {name}")
    item = sdists[0]
    filename = item["filename"]
    target = destination / filename
    _download_verified_hosted_file(item, target, previous / "sources" / filename)
    return {"package": name, "version": version, "file": filename, "url": item["url"],
            "size": item["size"], "sha256": item["digests"]["sha256"]}


def _select_win_amd64_wheel(name: str, version: str, py_major: int, py_minor: int) -> dict:
    cp_tag = f"cp{py_major}{py_minor}"
    wheels = [item for item in _pypi_release_urls(name, version) if item.get("packagetype") == "bdist_wheel"]
    scored: list[tuple[int, dict]] = []
    for item in wheels:
        fn = str(item.get("filename") or "")
        if not fn.endswith(".whl"):
            continue
        parts = fn[:-4].split("-")
        if len(parts) < 5:
            continue
        py_tags = parts[-3].split(".")
        abi_tags = parts[-2].split(".")
        plat_tags = parts[-1].split(".")
        if "win_amd64" in plat_tags:
            if cp_tag in py_tags and (cp_tag in abi_tags or "none" in abi_tags or "abi3" in abi_tags):
                scored.append((100, item))
            elif "abi3" in abi_tags and any(
                tag.startswith(f"cp{py_major}") and tag[3:].isdigit() and int(tag[3:]) <= py_minor
                for tag in py_tags
            ):
                scored.append((90, item))
            elif any(tag in py_tags for tag in ("py3", f"py{py_major}{py_minor}")) and "none" in abi_tags:
                scored.append((80, item))
        elif "any" in plat_tags and "none" in abi_tags and any(
            tag in py_tags for tag in ("py3", "py2", f"py{py_major}")
        ):
            scored.append((50, item))
    if not scored:
        raise RuntimeError(f"no compatible win_amd64/pure wheel found for {name}=={version} ({cp_tag})")
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return scored[0][1]


def _extract_wheel_into(wheel_path: Path, vendor: Path) -> tuple[int, int]:
    count, size = 0, 0
    with zipfile.ZipFile(wheel_path, "r") as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            relative = Path(info.filename)
            if (relative.is_absolute() or ".." in relative.parts or "__pycache__" in relative.parts
                    or relative.suffix in {".pyc", ".pyo", ".pth"}):
                continue
            # Handle PEP 427 .data/purelib and .data/platlib prefixes if present.
            if len(relative.parts) >= 3 and relative.parts[0].endswith(".data") and relative.parts[1] in {"purelib", "platlib"}:
                relative = Path(*relative.parts[2:])
            elif relative.parts and relative.parts[0].endswith(".data"):
                continue
            target = vendor / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            payload = archive.read(info)
            if target.exists() and hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(payload).digest():
                raise RuntimeError(f"SDK file collision: {relative}")
            target.write_bytes(payload)
            count += 1
            size += len(payload)
    return count, size


def profile_for_platform(target_platform: str) -> dict[str, str]:
    raw: dict[str, str] = json.loads(PROFILE.read_text(encoding="utf-8"))
    if target_platform == "win32":
        merged = {k: v for k, v in raw.items() if k not in MACOS_ONLY_PACKAGES}
        for name, version in WIN32_EXTRA_PACKAGES.items():
            merged.setdefault(name, version)
        return dict(sorted(merged.items()))
    if target_platform == "darwin":
        return raw
    raise RuntimeError(f"unsupported target platform: {target_platform}")


def build(destination: Path, *, target_platform: str | None = None, python_version: str | None = None) -> None:
    resolved_platform = target_platform or sys.platform
    if resolved_platform not in {"darwin", "win32"}:
        raise RuntimeError(f"unsupported target platform: {resolved_platform}")
    resolved_python = python_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    if not re.fullmatch(r"3\.[0-9]{1,2}", resolved_python):
        raise RuntimeError(f"invalid python version: {resolved_python}")
    py_major, py_minor = (int(part) for part in resolved_python.split("."))
    cross_mode = (resolved_platform != sys.platform) or (
        resolved_python != f"{sys.version_info.major}.{sys.version_info.minor}"
    )
    if cross_mode and resolved_platform != "win32":
        raise RuntimeError("cross-staging is supported only for win32 x64 targets")

    profile = profile_for_platform(resolved_platform)
    destination = destination.resolve()
    if destination in {Path("/"), Path.home(), DESKTOP, DESKTOP.parent}:
        raise RuntimeError("unsafe output directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="coredevice-runtime.", dir=destination.parent))
    vendor = stage / "site-packages"
    vendor.mkdir()
    count, size = 0, 0

    if not cross_mode:
        distributions = []
        for name, version in profile.items():
            dist = metadata.distribution(name)
            if dist.version != version:
                raise RuntimeError(f"version mismatch: {name} expected {version}, got {dist.version}")
            distributions.append(dist)
        for dist in distributions:
            for entry in dist.files or []:
                relative = Path(str(entry))
                if relative.is_absolute() or ".." in relative.parts or "__pycache__" in relative.parts or relative.suffix in {".pyc", ".pyo", ".pth"}:
                    continue
                source = Path(dist.locate_file(entry))
                if not source.is_file():
                    raise RuntimeError(f"missing SDK file in {dist.metadata['Name']}")
                target = vendor / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists() and hashlib.file_digest(target.open("rb"), "sha256").digest() != hashlib.file_digest(source.open("rb"), "sha256").digest():
                    raise RuntimeError("SDK file collision")
                shutil.copy2(source, target)
                count += 1
                size += source.stat().st_size
        target_arch = platform.machine()
    else:
        wheels_dir = stage / ".wheels"
        wheels_dir.mkdir()
        try:
            for name, version in profile.items():
                wheel_info = _select_win_amd64_wheel(name, version, py_major, py_minor)
                wheel_file = wheels_dir / wheel_info["filename"]
                _download_verified_hosted_file(wheel_info, wheel_file)
                w_count, w_size = _extract_wheel_into(wheel_file, vendor)
                count += w_count
                size += w_size
        finally:
            shutil.rmtree(wheels_dir, ignore_errors=True)
        target_arch = "AMD64"

    sources = stage / "sources"
    sources.mkdir()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(source_archive, name, version, sources, destination)
                   for name, version in profile.items() if name in COPYLEFT]
        originals = [future.result() for future in futures]
    manifest = {"schema": 1, "python": resolved_python,
                "platform": resolved_platform, "arch": target_arch, "pymobiledevice3": profile["pymobiledevice3"],
                "packages": profile, "files": count, "vendorBytes": size, "correspondingSources": originals}
    (stage / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (stage / "SOURCE-NOTICE.txt").write_text(
        "CoreDevice standalone worker: GPL-3.0-or-later.\n"
        "Unmodified Python sources and package metadata/licenses: site-packages/.\n"
        "Original corresponding-source archives for GPL/LGPL/MPL dependencies: sources/.\n"
        "Exact versions, original PyPI URLs and SHA-256: manifest.json.\n"
        "Rebuild SDK wheels in an isolated venv using pip wheel <source-archive>; then run\n"
        "desktop/scripts/prepare_coredevice_runtime.py with that environment.\n"
        "The SDK is imported only by the standalone worker, never by the media Provider.\n"
        "This separation is not a legal conclusion about the combined distribution.\n",
        encoding="utf-8")
    if not cross_mode:
        check = (
            "import sys; sys.path[:0]=sys.argv[1:3]; import worker,prepare,truststore; "
            "from pymobiledevice3.services.cryptexd import CryptexdService; "
            "from pymobiledevice3.remote import userspace_tunnel; print('runtime-import-ok')"
        )
        subprocess.run([sys.executable, "-I", "-B", "-c", check, str(DESKTOP / "coredevice_helper"), str(vendor)],
                       check=True, timeout=25, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    else:
        if not (vendor / "pymobiledevice3" / "__init__.py").is_file():
            raise RuntimeError("staged win32 runtime missing pymobiledevice3")
        if resolved_platform == "win32":
            # pymobiledevice3 imports userspace_tunnel -> tunnel_service -> pytun_pmd3
            # unconditionally. Its Wintun backend is required for iPhone USB control on Windows.
            if not (vendor / "pytun_pmd3" / "wintun.py").is_file() or not (
                vendor / "pytun_pmd3" / "wintun" / "bin" / "amd64" / "wintun.dll"
            ).is_file():
                raise RuntimeError("staged win32 runtime missing pytun-pmd3 Wintun support")
    if destination.exists():
        previous = destination.with_name(destination.name + ".previous-" + uuid.uuid4().hex[:8])
        destination.rename(previous)  # Recoverable build artifacts, no destructive cleanup.
    stage.rename(destination)
    print(f"CoreDevice runtime ({resolved_platform}/{target_arch} py{resolved_python}) prepared: {len(profile)} packages, {count} files, {size / 1024 / 1024:.1f} MiB + corresponding sources")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=DESKTOP / "artifacts/coredevice-runtime")
    parser.add_argument("--target-platform", choices=("darwin", "win32"), default=None,
                        help="target OS platform (defaults to current host)")
    parser.add_argument("--python-version", default=None,
                        help="target CPython major.minor (e.g. 3.12 when cross-staging win32)")
    parser.add_argument("--print-requirements", action="store_true", help="print the minimal pinned profile; no SDK import/network")
    args = parser.parse_args()
    if args.print_requirements:
        for name, version in profile_for_platform(args.target_platform or sys.platform).items():
            print(f"{name}=={version}")
    else:
        build(args.output, target_platform=args.target_platform, python_version=args.python_version)
