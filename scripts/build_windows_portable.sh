#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
include_apple_support=0
case "${1:-}" in
  --include-apple-support|--include-apple-installer)
    include_apple_support=1
    shift
    ;;
esac
if test "$#" -ne 0; then
  echo "用法：$0 [--include-apple-support]" >&2
  exit 2
fi
version="$(sed -n 's/^APP_VERSION = "\([0-9.]*\)".*$/\1/p' "$project_dir/app.py")"
test -n "$version" || { echo "无法读取 APP_VERSION" >&2; exit 1; }
python_release="3.12.13+20260804"
python_asset="cpython-${python_release}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
python_url="https://github.com/astral-sh/python-build-standalone/releases/download/20260804/${python_asset/+/%2B}"
adb_url="https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
ffmpeg_url="https://github.com/GyanD/codexffmpeg/releases/download/9.0.1/ffmpeg-9.0.1-essentials_build.zip"
package_suffix=""
if test "$include_apple_support" -eq 1; then
  package_suffix="-apple-devices-full"
fi
package_name="phone-media-desktop-windows-x64-${version}${package_suffix}"
dist_dir="$project_dir/dist/windows"
wpd_bin_dir="$project_dir/bin/wpd"

# WPD interop can only be generated from the Windows Portable Devices type
# library. Cross builds must stage binaries produced by the Windows helper build.
for filename in wpd-helper.exe wpd-bridge.exe Interop.PortableDeviceApiLib.dll; do
  if test ! -s "$wpd_bin_dir/$filename"; then
    echo "缺少 WPD 构建产物：$wpd_bin_dir/${filename}；请先在 Windows 运行 scripts/build_windows_wpd_helper.ps1。" >&2
    exit 1
  fi
done

work_dir="$(mktemp -d /tmp/phone-media-windows-build.XXXXXX)"
package_dir="$work_dir/$package_name"

mkdir -p \
  "$package_dir/runtime/Lib/site-packages" \
  "$package_dir/platform-tools" \
  "$package_dir/bin" \
  "$package_dir/ffmpeg/bin" \
  "$package_dir/licenses" \
  "$dist_dir"

curl -L --fail --retry 3 -o "$work_dir/python-runtime.tar.gz" "$python_url"
curl -L --fail --retry 3 -o "$work_dir/platform-tools.zip" "$adb_url"
curl -L --fail --retry 3 -o "$work_dir/ffmpeg.zip" "$ffmpeg_url"
python3 -m pip download \
  -r "$project_dir/requirements.txt" \
  --dest "$work_dir/wheels" \
  --platform win_amd64 \
  --python-version 312 \
  --implementation cp \
  --abi cp312 \
  --only-binary=:all:

mkdir -p "$work_dir/python" "$work_dir/adb" "$work_dir/ffmpeg" "$work_dir/msys2"
tar -xzf "$work_dir/python-runtime.tar.gz" -C "$work_dir/python"
unzip -q "$work_dir/platform-tools.zip" -d "$work_dir/adb"
unzip -q "$work_dir/ffmpeg.zip" -d "$work_dir/ffmpeg"
cp -R "$work_dir/python/python/." "$package_dir/runtime/"
cp -R "$work_dir/adb/platform-tools/." "$package_dir/platform-tools/"

for executable in ffmpeg.exe ffplay.exe; do
  executable_path="$(find "$work_dir/ffmpeg" -type f -name "$executable" -print -quit)"
  if test -z "$executable_path"; then
    echo "FFmpeg 包中未找到 $executable" >&2
    exit 1
  fi
  cp "$executable_path" "$package_dir/ffmpeg/bin/$executable"
done
ffmpeg_license="$(find "$work_dir/ffmpeg" -type f -name LICENSE -print -quit)"
if test -n "$ffmpeg_license"; then
  cp "$ffmpeg_license" "$package_dir/licenses/FFmpeg-LICENSE.txt"
fi

limd_urls=(
  "https://mirror.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-libimobiledevice-1.3.0-17-any.pkg.tar.zst"
  "https://mirror.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-libusbmuxd-2.1.1-1-any.pkg.tar.zst"
  "https://mirror.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-libimobiledevice-glue-1.3.2-1-any.pkg.tar.zst"
  "https://mirror.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-libplist-2.7.0-4-any.pkg.tar.zst"
  "https://mirror.msys2.org/mingw/ucrt64/mingw-w64-ucrt-x86_64-openssl-3.6.4-1-any.pkg.tar.zst"
)
for url in "${limd_urls[@]}"; do
  archive_path="$work_dir/${url##*/}"
  curl -L --fail --retry 3 -o "$archive_path" "$url"
  zstd -q -d -c "$archive_path" | tar -xf - -C "$work_dir/msys2"
done

for filename in \
  idevice_id.exe \
  ideviceinfo.exe \
  libimobiledevice-1.0.dll \
  libimobiledevice-glue-1.0.dll \
  libplist-2.0.dll \
  libusbmuxd-2.0.dll \
  libcrypto-3-x64.dll \
  libssl-3-x64.dll; do
  cp "$work_dir/msys2/ucrt64/bin/$filename" "$package_dir/bin/$filename"
done

curl -L --fail --retry 3 \
  -o "$package_dir/licenses/libimobiledevice-LGPL-2.1.txt" \
  "https://raw.githubusercontent.com/libimobiledevice/libimobiledevice/1.3.0/COPYING.LESSER"
curl -L --fail --retry 3 \
  -o "$package_dir/licenses/libimobiledevice-GPL-2.0.txt" \
  "https://raw.githubusercontent.com/libimobiledevice/libimobiledevice/1.3.0/COPYING"
curl -L --fail --retry 3 \
  -o "$package_dir/licenses/libusbmuxd-LGPL-2.1.txt" \
  "https://raw.githubusercontent.com/libimobiledevice/libusbmuxd/2.1.1/COPYING"
curl -L --fail --retry 3 \
  -o "$package_dir/licenses/libimobiledevice-glue-LGPL-2.1.txt" \
  "https://raw.githubusercontent.com/libimobiledevice/libimobiledevice-glue/1.3.2/COPYING"
curl -L --fail --retry 3 \
  -o "$package_dir/licenses/libplist-LGPL-2.1.txt" \
  "https://raw.githubusercontent.com/libimobiledevice/libplist/2.7.0/COPYING.LESSER"
cp "$work_dir/msys2/ucrt64/share/licenses/openssl/LICENSE" \
  "$package_dir/licenses/OpenSSL-LICENSE.txt"

# Wheel .data/platlib files must be installed, not left in the ZIP layout.
python3 "$project_dir/scripts/windows_build_helpers.py" \
  install-wheels "$work_dir/wheels" "$package_dir"

cp "$project_dir/app.py" "$package_dir/app.py"
cp "$project_dir/adb_shell_v2.py" "$package_dir/adb_shell_v2.py"
cp "$project_dir/launch_app.py" "$package_dir/launch_app.py"
cp "$project_dir/afc_backend.py" "$package_dir/afc_backend.py"
cp "$project_dir/automation_backend.py" "$package_dir/automation_backend.py"
cp "$project_dir/wpd_backend.py" "$package_dir/wpd_backend.py"
cp "$project_dir/memory_diagnostics.py" "$package_dir/memory_diagnostics.py"
cp "$project_dir/requirements.txt" "$package_dir/requirements.txt"
mkdir -p "$package_dir/native"
cp "$project_dir/desktop/native/android-media-helper.jar" "$package_dir/native/android-media-helper.jar"
cp -R "$project_dir/assets" "$package_dir/assets"
cp -R "$wpd_bin_dir" "$package_dir/bin/wpd"
for filename in \
  "启动应用.cmd" \
  "诊断启动.cmd" \
  "检查依赖.cmd" \
  "首次使用.cmd" \
  "使用说明.txt" \
  "launch_windows.ps1" \
  "setup_windows.ps1" \
  "check_windows.py"; do
  cp "$project_dir/packaging/windows/$filename" "$package_dir/$filename"
done
cp "$project_dir/docs/windows-itunes-validation.md" "$package_dir/iPhone连接排查.md"

if test "$include_apple_support" -eq 1; then
  python3 "$project_dir/scripts/windows_build_helpers.py" \
    stage-apple-offline \
    "$project_dir" \
    "$dist_dir/apple-devices-offline-x64" \
    "$dist_dir/apple-usb-driver-x64-538.0.0.0/driver" \
    "$package_dir"
fi

archive="$dist_dir/$package_name.zip"
python3 "$project_dir/scripts/windows_build_helpers.py" \
  verify-layout "$package_dir"
python3 "$project_dir/scripts/windows_build_helpers.py" \
  normalize "$package_dir"
python3 "$project_dir/scripts/windows_build_helpers.py" \
  zip "$package_dir" "$archive"

echo "WINDOWS_PORTABLE_OK"
echo "$archive"
