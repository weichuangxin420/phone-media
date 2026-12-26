#!/usr/bin/env python3
"""Validate and stage the Windows iPhone USB alternative stack files.

The binaries are third-party tools and live in the ignored toolchains cache;
the scripts, notices and authoritative binary manifest live in packaging/windows/ios-usb-stack.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGING_DIR = REPO_ROOT / "packaging" / "windows" / "ios-usb-stack"
MANIFEST_PATH = PACKAGING_DIR / "binaries.json"
COPY_FILES = (
    "install-ios-usb-stack.ps1",
    "uninstall-ios-usb-stack.ps1",
    "remove-legacy-stack.ps1",
    "start-netmuxd.ps1",
    "common.ps1",
    "check-driver.ps1",
    "README.txt",
    "THIRD-PARTY-NOTICES.txt",
    "libwdi-COPYING.txt",
    "libwdi-COPYING.LESSER.txt",
    "netmuxd-LICENSE.txt",
    "libusbK-BSD.txt",
    "libusbK-AUTHORS.txt",
    "libusb0-LGPL.txt",
    "libusb0-GPL.txt",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(manifest_path: Path = MANIFEST_PATH) -> list[dict[str, object]]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = data.get("files")
    if not isinstance(files, list) or not files:
        raise SystemExit("Windows iPhone USB stack manifest has no files: %s" % manifest_path)
    seen: set[str] = set()
    for entry in files:
        name = str(entry.get("file") or "")
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            raise SystemExit("invalid tool file name in manifest: %r" % (name,))
        if name in seen:
            raise SystemExit("duplicate tool file in manifest: %s" % name)
        seen.add(name)
        if not isinstance(entry.get("bytes"), int) or not isinstance(entry.get("sha256"), str):
            raise SystemExit("manifest entry lacks bytes/sha256: %s" % name)
    return files


def verify_tool(source_dir: Path, entry: dict[str, object]) -> None:
    name = str(entry["file"])
    path = source_dir / name
    if not path.is_file():
        raise SystemExit("Windows iPhone USB stack tool is missing: %s" % path)
    if path.stat().st_size != entry["bytes"]:
        raise SystemExit(
            "Windows iPhone USB stack tool size mismatch: %s (expected %s, got %s)"
            % (path, entry["bytes"], path.stat().st_size)
        )
    actual = sha256_file(path)
    if actual != entry["sha256"]:
        raise SystemExit(
            "Windows iPhone USB stack tool sha256 mismatch: %s (expected %s, got %s)"
            % (path, entry["sha256"], actual)
        )


def verify_packaging_docs(packaging_dir: Path = PACKAGING_DIR) -> None:
    any_file = packaging_dir / COPY_FILES[0]
    if not any_file.is_file():
        raise SystemExit("Windows iPhone USB stack packaging directory is incomplete: %s" % packaging_dir)
    for name in COPY_FILES:
        path = packaging_dir / name
        if not path.is_file() or path.stat().st_size == 0:
            raise SystemExit("Windows iPhone USB stack packaging file is missing or empty: %s" % path)


def bootstrap_files(packaging: Path, entries: list[dict[str, object]]) -> dict[str, bytes]:
    # Pin script and binary hashes in the compiled installer and uninstaller.
    hashes = {str(e["file"]): str(e["sha256"]) for e in entries}
    hashes.update({name: sha256_file(packaging / name) for name in COPY_FILES if name.endswith(".ps1")})
    template = (packaging / "bootstrap.ps1").read_text(encoding="utf-8-sig")
    pairs = "\n".join(f"    '{name}' = '{digest}'" for name, digest in hashes.items())
    script = template.replace("# PAYLOAD_HASHES", "\n" + pairs).encode("utf-8")
    digest = hashlib.sha256(script).hexdigest()
    return {"setup.ps1": script, "usb.nsh": f'!define USB_SHA "{digest}"\n'.encode("ascii")}


def verify_destination(
    dest_dir: Path,
    manifest: list[dict[str, object]] | None = None,
    packaging_dir: Path = PACKAGING_DIR,
) -> None:
    entries = manifest if manifest is not None else load_manifest()
    for name, data in bootstrap_files(packaging_dir, entries).items():
        if not (dest_dir / name).is_file() or (dest_dir / name).read_bytes() != data:
            raise SystemExit("invalid iPhone USB bootstrap: " + name)
    for entry in entries:
        verify_tool(dest_dir, entry)
    for name in COPY_FILES:
        path = dest_dir / name
        source = packaging_dir / name
        if not path.is_file() or path.stat().st_size == 0:
            raise SystemExit("staged Windows iPhone USB stack file is missing or empty: %s" % path)
        if not source.is_file():
            raise SystemExit("Windows iPhone USB stack source file is missing: %s" % source)
        if sha256_file(path) != sha256_file(source):
            raise SystemExit("staged Windows iPhone USB stack file differs from source: %s" % path)


def stage(source_dir: Path, dest_dir: Path, packaging_dir: Path = PACKAGING_DIR) -> list[dict[str, object]]:
    manifest_path = packaging_dir / "binaries.json"
    entries = load_manifest(manifest_path)
    verify_packaging_docs(packaging_dir)
    for entry in entries:
        verify_tool(source_dir, entry)
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        name = str(entry["file"])
        shutil.copy2(source_dir / name, dest_dir / name)
    for name in COPY_FILES:
        shutil.copy2(packaging_dir / name, dest_dir / name)
    for name, data in bootstrap_files(packaging_dir, entries).items():
        (dest_dir / name).write_bytes(data)
    verify_destination(dest_dir, entries, packaging_dir)
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_stage = sub.add_parser("stage")
    p_stage.add_argument("source_dir")
    p_stage.add_argument("dest_dir")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("dest_dir")
    p_tools = sub.add_parser("verify-tools")
    p_tools.add_argument("source_dir")
    args = parser.parse_args()
    if args.command == "stage":
        entries = stage(Path(args.source_dir).resolve(), Path(args.dest_dir).resolve())
        print("    Windows iPhone USB stack staged (%d binaries + %d files)" % (len(entries), len(COPY_FILES)))
    elif args.command == "verify-tools":
        source = Path(args.source_dir).resolve()
        entries = load_manifest()
        for entry in entries:
            verify_tool(source, entry)
        print("    Windows iPhone USB stack tool binaries verified (%d files)" % len(entries))
    else:
        verify_destination(Path(args.dest_dir).resolve())
        print("    Windows iPhone USB stack verified (%d binaries + %d files)" % (len(load_manifest()), len(COPY_FILES)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
