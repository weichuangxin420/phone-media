#!/usr/bin/env python3
"""Stage a pinned, isolated macOS USB-control SDK; never connect to a phone.

Run with a throwaway venv containing coredevice_helper/requirements.txt.
Build output contains Python source/metadata, native dependencies, and original
corresponding-source archives for copyleft dependencies. No global pip writes.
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
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
import uuid

DESKTOP = Path(__file__).resolve().parents[1]
PROFILE = DESKTOP / "coredevice_helper/runtime-profile.json"
COPYLEFT = frozenset({"pymobiledevice3", "pmd-pytcp", "pmd-net-addr", "pmd-net-proto", "ioregistry",
                      "ipsw-parser", "opack2", "pylzss", "certifi"})


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise RuntimeError("source download redirect refused")


def source_archive(name: str, version: str, destination: Path, previous: Path) -> dict:
    import truststore
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(
        context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    info_url = f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json"
    with opener.open(info_url, timeout=25) as response:
        raw = response.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise RuntimeError("PyPI metadata too large")
    sdists = [item for item in json.loads(raw).get("urls", []) if item.get("packagetype") == "sdist"]
    if len(sdists) != 1:
        raise RuntimeError(f"no unique source archive: {name}")
    item = sdists[0]
    parsed = urllib.parse.urlparse(item["url"])
    filename = item["filename"]
    size, digest = item["size"], item["digests"]["sha256"]
    if (parsed.scheme != "https" or parsed.hostname != "files.pythonhosted.org"
            or Path(filename).name != filename or not 0 < size <= 100 * 1024 * 1024):
        raise RuntimeError("source location rejected")
    target = destination / filename
    cached = previous / "sources" / filename
    if cached.is_file() and cached.stat().st_size == size and hashlib.file_digest(cached.open("rb"), "sha256").hexdigest() == digest:
        shutil.copyfile(cached, target)
    else:
        hasher, total = hashlib.sha256(), 0
        with opener.open(item["url"], timeout=30) as response, target.open("wb") as output:
            while chunk := response.read(256 * 1024):
                total += len(chunk)
                if total > size:
                    raise RuntimeError("source exceeds declared size")
                hasher.update(chunk)
                output.write(chunk)
        if total != size or hasher.hexdigest() != digest:
            raise RuntimeError("source archive hash mismatch")
    return {"package": name, "version": version, "file": filename, "url": item["url"], "size": size, "sha256": digest}


def build(destination: Path) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("this runtime profile is macOS only; Windows DDI mounting remains disabled")
    profile = json.loads(PROFILE.read_text(encoding="utf-8"))
    distributions = []
    for name, version in profile.items():
        dist = metadata.distribution(name)
        if dist.version != version:
            raise RuntimeError(f"version mismatch: {name} expected {version}, got {dist.version}")
        distributions.append(dist)
    destination = destination.resolve()
    if destination in {Path("/"), Path.home(), DESKTOP, DESKTOP.parent}:
        raise RuntimeError("unsafe output directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="coredevice-runtime.", dir=destination.parent))
    vendor = stage / "site-packages"
    vendor.mkdir()
    count, size = 0, 0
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
    sources = stage / "sources"
    sources.mkdir()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(source_archive, name, version, sources, destination)
                   for name, version in profile.items() if name in COPYLEFT]
        originals = [future.result() for future in futures]
    manifest = {"schema": 1, "python": f"{sys.version_info.major}.{sys.version_info.minor}",
                "platform": sys.platform, "arch": platform.machine(), "pymobiledevice3": profile["pymobiledevice3"],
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
    check = "import sys; sys.path[:0]=sys.argv[1:3]; import worker,prepare,truststore; from pymobiledevice3.services.cryptexd import CryptexdService; from pymobiledevice3.remote import native_tunnel,userspace_tunnel; print('runtime-import-ok')"
    subprocess.run([sys.executable, "-I", "-B", "-c", check, str(DESKTOP / "coredevice_helper"), str(vendor)],
                   check=True, timeout=25, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if destination.exists():
        previous = destination.with_name(destination.name + ".previous-" + uuid.uuid4().hex[:8])
        destination.rename(previous)  # Recoverable build artifacts, no destructive cleanup.
    stage.rename(destination)
    print(f"CoreDevice runtime prepared: {len(profile)} packages, {count} files, {size / 1024 / 1024:.1f} MiB + corresponding sources")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", type=Path, default=DESKTOP / "artifacts/coredevice-runtime")
    parser.add_argument("--print-requirements", action="store_true", help="print the minimal pinned profile; no SDK import/network")
    args = parser.parse_args()
    if args.print_requirements:
        for name, version in json.loads(PROFILE.read_text(encoding="utf-8")).items():
            print(f"{name}=={version}")
    else:
        build(args.output)
