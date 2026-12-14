"""Stage pinned adbutils 2.12.0 and its pure-Python dependencies into Windows site-packages.

Supports:
1. Offline wheel directories or offline zip archives (e.g. adbutils-2.12.0-py312-win_amd64-offline.zip).
2. Local cache under desktop/artifacts/toolchains/adbutils-wheels/.
3. Verified PyPI downloads pinned by exact filename, byte size, and SHA-256.

Strips adbutils's bundled legacy adb.exe / AdbWinApi.dll / AdbWinUsbApi.dll so the
packaged app always uses its own official platform-tools/adb.exe without conflicts.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import ssl
import sys
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ADBUTILS_VERSION = "2.12.0"
DESKTOP = Path(__file__).resolve().parents[1]
DEFAULT_CACHE_DIR = DESKTOP / "artifacts" / "toolchains" / "adbutils-wheels"


@dataclass(frozen=True)
class PinnedWheel:
    package: str
    filename: str
    size: int
    sha256: str
    url: str


PINNED_WHEELS: tuple[PinnedWheel, ...] = (
    PinnedWheel(
        package="adbutils",
        filename="adbutils-2.12.0-py3-none-win_amd64.whl",
        size=3339132,
        sha256="e7629bb5783f4aa40942889da1455c879b21f9d1cc057596003b42f3371543be",
        url="https://files.pythonhosted.org/packages/d3/b5/da4d7929d2e4db4fe811efcde669e178539e1695ddc33a9c2741998df805/adbutils-2.12.0-py3-none-win_amd64.whl",
    ),
    PinnedWheel(
        package="deprecation",
        filename="deprecation-2.1.0-py2.py3-none-any.whl",
        size=11178,
        sha256="a10811591210e1fb0e768a8c25517cabeabcba6f0bf96564f8ff45189f90b14a",
        url="https://files.pythonhosted.org/packages/02/c3/253a89ee03fc9b9682f1541728eb66db7db22148cd94f89ab22528cd1e1b/deprecation-2.1.0-py2.py3-none-any.whl",
    ),
    PinnedWheel(
        package="packaging",
        filename="packaging-26.2-py3-none-any.whl",
        size=100195,
        sha256="5fc45236b9446107ff2415ce77c807cee2862cb6fac22b8a73826d0693b0980e",
        url="https://files.pythonhosted.org/packages/df/b2/87e62e8c3e2f4b32e5fe99e0b86d576da1312593b39f47d8ceef365e95ed/packaging-26.2-py3-none-any.whl",
    ),
    PinnedWheel(
        package="retry2",
        filename="retry2-0.9.5-py2.py3-none-any.whl",
        size=6013,
        sha256="f7fee13b1e15d0611c462910a6aa72a8919823988dd0412152bc3719c89a4e55",
        url="https://files.pythonhosted.org/packages/97/49/1cae6d9b932378cc75f902fa70648945b7ea7190cb0d09ff83b47de3e60a/retry2-0.9.5-py2.py3-none-any.whl",
    ),
    PinnedWheel(
        package="decorator",
        filename="decorator-5.2.1-py3-none-any.whl",
        size=9190,
        sha256="d316bb415a2d9e2d2b3abcc4084c6502fc09240e292cd76a76afc106a1c8e04a",
        url="https://files.pythonhosted.org/packages/4e/8c/f3147f5c4b73e7550fe5f9352eaa956ae838d5c51eb58e7a25b9f3e2643b/decorator-5.2.1-py3-none-any.whl",
    ),
    PinnedWheel(
        package="requests",
        filename="requests-2.34.1-py3-none-any.whl",
        size=73085,
        sha256="bf38a3ff993960d3dd819c08862c40b3c703306eb7c744fcd9f4ddbb95b548f0",
        url="https://files.pythonhosted.org/packages/15/5a/4a949d170476de3c04ac036b5466422fbcbf348a917d8042eedf2cac7d1b/requests-2.34.1-py3-none-any.whl",
    ),
    PinnedWheel(
        package="urllib3",
        filename="urllib3-2.7.0-py3-none-any.whl",
        size=131087,
        sha256="9fb4c81ebbb1ce9531cce37674bbc6f1360472bc18ca9a553ede278ef7276897",
        url="https://files.pythonhosted.org/packages/7f/3e/5db95bcf282c52709639744ca2a8b149baccf648e39c8cc87553df9eae0c/urllib3-2.7.0-py3-none-any.whl",
    ),
    PinnedWheel(
        package="idna",
        filename="idna-3.15-py3-none-any.whl",
        size=72340,
        sha256="048adeaf8c2d788c40fee287673ccaa74c24ffd8dcf09ffa555a2fbb59f10ac8",
        url="https://files.pythonhosted.org/packages/d2/23/408243171aa9aaba178d3e2559159c24c1171a641aa83b67bdd3394ead8e/idna-3.15-py3-none-any.whl",
    ),
    PinnedWheel(
        package="certifi",
        filename="certifi-2026.4.22-py3-none-any.whl",
        size=135707,
        sha256="3cb2210c8f88ba2318d29b0388d1023c8492ff72ecdde4ebdaddbb13a31b1c4a",
        url="https://files.pythonhosted.org/packages/22/30/7cd8fdcdfbc5b869528b079bfb76dcdf6056b1a2097a662e5e8c04f42965/certifi-2026.4.22-py3-none-any.whl",
    ),
    PinnedWheel(
        package="charset_normalizer",
        filename="charset_normalizer-3.4.7-py3-none-any.whl",
        size=61958,
        sha256="3dce51d0f5e7951f8bb4900c257dad282f49190fdbebecd4ba99bcc41fef404d",
        url="https://files.pythonhosted.org/packages/db/8f/61959034484a4a7c527811f4721e75d02d653a35afb0b6054474d8185d4c/charset_normalizer-3.4.7-py3-none-any.whl",
    ),
)

REQUIRED_PACKAGES = frozenset(item.package for item in PINNED_WHEELS)
# Offline pip download bundles for adbutils may include Pillow, which is already
# provided by Windows runtime/Lib/site-packages.
IGNORED_OFFLINE_PACKAGES = frozenset({"pillow"})
PINNED_BY_FILENAME = {item.filename: item for item in PINNED_WHEELS}
ADBUTILS_OFFICIAL_SHA256 = {
    "adbutils-2.12.0-py3-none-win_amd64.whl": "e7629bb5783f4aa40942889da1455c879b21f9d1cc057596003b42f3371543be",
}

REQUIRED_SITE_FILES: tuple[str, ...] = (
    "adbutils/__init__.py",
    "adbutils/_adb.py",
    "adbutils/_device.py",
    "adbutils/sync.py",
    "adbutils/errors.py",
    "requests/__init__.py",
    "urllib3/__init__.py",
    "idna/__init__.py",
    "certifi/__init__.py",
    "charset_normalizer/__init__.py",
    "deprecation.py",
    "packaging/__init__.py",
    "retry/__init__.py",
    "decorator.py",
)

FORBIDDEN_ADBUTILS_BINARIES: tuple[str, ...] = (
    "adbutils/binaries/adb.exe",
    "adbutils/binaries/AdbWinApi.dll",
    "adbutils/binaries/AdbWinUsbApi.dll",
    "adbutils/binaries/adb",
)


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "_", name).lower()


def _wheel_package_and_version(filename: str) -> tuple[str, str]:
    stem = filename[:-4] if filename.endswith(".whl") else filename
    parts = stem.split("-")
    if len(parts) < 5:
        raise RuntimeError(f"非法 wheel 文件名：{filename}")
    return _normalize_dist_name(parts[0]), parts[1]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if sys.platform == "darwin" and Path("/etc/ssl/cert.pem").is_file():
        context.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return context


def _download_pinned_wheel(wheel: PinnedWheel, cache_dir: Path) -> Path:
    target = cache_dir / wheel.filename
    if target.is_file() and target.stat().st_size == wheel.size and _sha256_file(target) == wheel.sha256:
        return target
    with urllib.request.urlopen(wheel.url, timeout=30, context=_ssl_context()) as response:
        data = response.read(wheel.size + 1)
    if len(data) != wheel.size or hashlib.sha256(data).hexdigest() != wheel.sha256:
        raise RuntimeError(f"wheel 大小或 SHA-256 校验失败：{wheel.filename}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def _collect_wheels_from_source(source: Path, temp_dir: Path) -> list[Path]:
    if source.is_dir():
        wheels = sorted(p for p in source.rglob("*.whl") if p.is_file())
        if not wheels:
            raise RuntimeError(f"离线 wheel 目录中没有找到 .whl 文件：{source}")
        return wheels
    if source.is_file() and source.suffix.lower() == ".zip":
        extracted: list[Path] = []
        with zipfile.ZipFile(source) as archive:
            for item in archive.infolist():
                if item.is_dir() or not item.filename.lower().endswith(".whl"):
                    continue
                rel = Path(item.filename)
                if rel.is_absolute() or ".." in rel.parts or "\\" in item.filename:
                    raise RuntimeError(f"离线压缩包包含非法路径：{item.filename}")
                out = temp_dir / rel.name
                out.write_bytes(archive.read(item))
                extracted.append(out)
        if not extracted:
            raise RuntimeError(f"离线压缩包中没有找到 .whl 文件：{source}")
        return sorted(extracted)
    raise RuntimeError(f"不支持的 adbutils wheel 来源（需为目录或 .zip 文件）：{source}")


def _validate_offline_wheels(wheels: list[Path]) -> list[Path]:
    selected: dict[str, Path] = {}
    for wheel_path in wheels:
        pkg, version = _wheel_package_and_version(wheel_path.name)
        if pkg in IGNORED_OFFLINE_PACKAGES:
            continue
        if pkg not in REQUIRED_PACKAGES:
            raise RuntimeError(f"离线 wheel 集合包含未允许的包：{wheel_path.name}")
        if pkg == "adbutils":
            if version != ADBUTILS_VERSION:
                raise RuntimeError(
                    f"adbutils 版本不匹配：期望 {ADBUTILS_VERSION}，实际 {version}（{wheel_path.name}）"
                )
            expected_sha = ADBUTILS_OFFICIAL_SHA256.get(wheel_path.name)
            if expected_sha and _sha256_file(wheel_path) != expected_sha:
                raise RuntimeError(f"adbutils wheel SHA-256 校验失败：{wheel_path.name}")
        pinned = PINNED_BY_FILENAME.get(wheel_path.name)
        if pinned is not None:
            if wheel_path.stat().st_size != pinned.size or _sha256_file(wheel_path) != pinned.sha256:
                raise RuntimeError(f"固定 wheel 大小或 SHA-256 校验失败：{wheel_path.name}")
        if pkg in selected:
            raise RuntimeError(f"离线 wheel 集合包含重复包 {pkg}：{selected[pkg].name} / {wheel_path.name}")
        selected[pkg] = wheel_path
    missing = sorted(REQUIRED_PACKAGES - set(selected))
    if missing:
        raise RuntimeError(f"离线 wheel 集合缺少必需依赖：{', '.join(missing)}")
    return [selected[item.package] for item in PINNED_WHEELS]


def _should_skip_member(name: str) -> bool:
    if name.startswith("adbutils/binaries/"):
        lower = name.lower()
        if lower.endswith((".exe", ".dll")) or lower == "adbutils/binaries/adb":
            return True
    parts = Path(name).parts
    if "__pycache__" in parts or name.endswith((".pyc", ".pyo")):
        return True
    return False


def _relocate_wheel_member(name: str) -> Path | None:
    rel = Path(name)
    if rel.is_absolute() or ".." in rel.parts or "\\" in name:
        raise RuntimeError(f"wheel 包含非法路径：{name}")
    parts = rel.parts
    if not parts:
        return None
    if parts[0].endswith(".data"):
        if len(parts) >= 3 and parts[1] in ("purelib", "platlib"):
            return Path(*parts[2:])
        return None
    return rel


def _clean_existing_dist_info(site_packages: Path, package: str) -> None:
    if not site_packages.is_dir():
        return
    for entry in list(site_packages.iterdir()):
        if not entry.is_dir() or not entry.name.endswith(".dist-info"):
            continue
        dist_pkg = _normalize_dist_name(entry.name[:-len(".dist-info")].split("-", 1)[0])
        if dist_pkg == package:
            shutil.rmtree(entry, ignore_errors=True)


def _extract_wheel(wheel_path: Path, site_packages: Path) -> int:
    pkg, _ = _wheel_package_and_version(wheel_path.name)
    _clean_existing_dist_info(site_packages, pkg)
    written = 0
    root_resolved = site_packages.resolve()
    with zipfile.ZipFile(wheel_path) as archive:
        for item in archive.infolist():
            if item.is_dir():
                continue
            name = item.filename
            if _should_skip_member(name):
                continue
            target_rel = _relocate_wheel_member(name)
            if target_rel is None:
                continue
            target = site_packages / target_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.resolve().is_relative_to(root_resolved):
                raise RuntimeError(f"wheel 路径越界：{name}")
            target.write_bytes(archive.read(item))
            written += 1
    return written


def strip_bundled_adb_binaries(site_packages: Path) -> int:
    removed = 0
    for rel in FORBIDDEN_ADBUTILS_BINARIES:
        target = site_packages / rel
        if target.is_file():
            target.unlink()
            removed += 1
    return removed


def verify_adbutils_site_packages(site_packages: Path) -> None:
    if not site_packages.is_dir():
        raise RuntimeError(f"site-packages 目录不存在：{site_packages}")
    for rel in REQUIRED_SITE_FILES:
        target = site_packages / rel
        if not target.is_file() or target.stat().st_size == 0:
            raise RuntimeError(f"site-packages 缺少必需 adbutils 依赖文件：{rel}")
    for rel in FORBIDDEN_ADBUTILS_BINARIES:
        target = site_packages / rel
        if target.exists():
            raise RuntimeError(f"site-packages 不应携带 adbutils 内置 adb 二进制：{rel}")
    metadata_files = sorted(site_packages.glob("adbutils-*.dist-info/METADATA"))
    if not metadata_files:
        raise RuntimeError("site-packages 缺少 adbutils-*.dist-info/METADATA")
    version_found = None
    for meta in metadata_files:
        for line in meta.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Version:"):
                version_found = line.split(":", 1)[1].strip()
                break
        if version_found:
            break
    if version_found != ADBUTILS_VERSION:
        raise RuntimeError(
            f"site-packages 中 adbutils 版本不匹配：期望 {ADBUTILS_VERSION}，实际 {version_found!r}"
        )


def _resolve_auto_offline_source(cache_dir: Path) -> Path | None:
    toolchains_dir = cache_dir.parent
    if toolchains_dir.is_dir():
        for candidate in sorted(toolchains_dir.glob(f"adbutils-{ADBUTILS_VERSION}-*.zip")):
            if candidate.is_file():
                return candidate
    return None


def prepare(
    destination: Path,
    *,
    wheels_source: Path | None = None,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    offline: bool = False,
) -> dict[str, int | str]:
    destination.mkdir(parents=True, exist_ok=True)
    env_source = os.environ.get("PMD_ADBUTILS_WHEELS", "").strip()
    effective_source = wheels_source or (Path(env_source) if env_source else None)

    with tempfile.TemporaryDirectory(prefix="pmd-adbutils-") as tmp:
        temp_dir = Path(tmp)
        wheel_paths: list[Path] | None = None

        if effective_source is not None:
            wheel_paths = _validate_offline_wheels(_collect_wheels_from_source(effective_source, temp_dir))
        else:
            cached = [
                cache_dir / item.filename
                for item in PINNED_WHEELS
                if (cache_dir / item.filename).is_file()
                and (cache_dir / item.filename).stat().st_size == item.size
                and _sha256_file(cache_dir / item.filename) == item.sha256
            ]
            if len(cached) == len(PINNED_WHEELS):
                wheel_paths = cached
            else:
                auto_zip = _resolve_auto_offline_source(cache_dir)
                if auto_zip is not None:
                    wheel_paths = _validate_offline_wheels(_collect_wheels_from_source(auto_zip, temp_dir))
                elif not offline:
                    try:
                        wheel_paths = [_download_pinned_wheel(item, cache_dir) for item in PINNED_WHEELS]
                    except Exception as download_exc:  # noqa: BLE001 - 断网时检查目标是否已预装
                        try:
                            strip_bundled_adb_binaries(destination)
                            verify_adbutils_site_packages(destination)
                            print(
                                f"ADBUTILS_RUNTIME_OK adbutils={ADBUTILS_VERSION} source=preinstalled "
                                "bundled_adb=stripped"
                            )
                            return {"adbutils": ADBUTILS_VERSION, "wheels": 0, "files": 0, "source": "preinstalled"}
                        except RuntimeError:
                            raise RuntimeError(
                                f"无法下载 adbutils 依赖且本地无离线包：{download_exc}。"
                                "请通过 --wheels-source 或 PMD_ADBUTILS_WHEELS 指定离线 wheel 目录或 .zip 包。"
                            ) from download_exc
                else:
                    strip_bundled_adb_binaries(destination)
                    verify_adbutils_site_packages(destination)
                    print(
                        f"ADBUTILS_RUNTIME_OK adbutils={ADBUTILS_VERSION} source=preinstalled "
                        "bundled_adb=stripped"
                    )
                    return {"adbutils": ADBUTILS_VERSION, "wheels": 0, "files": 0, "source": "preinstalled"}

        assert wheel_paths is not None
        total_files = 0
        for wheel_path in wheel_paths:
            total_files += _extract_wheel(wheel_path, destination)
        strip_bundled_adb_binaries(destination)
        verify_adbutils_site_packages(destination)
        print(
            f"ADBUTILS_RUNTIME_OK adbutils={ADBUTILS_VERSION} wheels={len(wheel_paths)} "
            f"files={total_files} bundled_adb=stripped"
        )
        return {
            "adbutils": ADBUTILS_VERSION,
            "wheels": len(wheel_paths),
            "files": total_files,
            "source": str(effective_source or cache_dir),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage or verify Windows adbutils runtime dependencies.")
    parser.add_argument("destination", type=Path, help="Target site-packages directory")
    parser.add_argument(
        "--wheels-source",
        type=Path,
        default=None,
        help="Offline wheel directory or .zip archive (or set PMD_ADBUTILS_WHEELS)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help="Cache directory for pinned wheels",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Do not download from PyPI; use local source/cache or preinstalled site-packages",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify destination site-packages without modifying it",
    )
    args = parser.parse_args(argv)
    if args.verify_only:
        verify_adbutils_site_packages(args.destination)
        print(f"ADBUTILS_VERIFY_OK adbutils={ADBUTILS_VERSION}")
        return 0
    prepare(
        args.destination,
        wheels_source=args.wheels_source,
        cache_dir=args.cache_dir,
        offline=args.offline,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
