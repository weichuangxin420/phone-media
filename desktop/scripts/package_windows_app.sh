#!/usr/bin/env bash
# 在 macOS 上交叉组装 Windows x64 版，并生成 NSIS 单文件安装器。
# 本轮只构建，不安装、不启动、不修改 Electron/React 源码。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd -P)"
DESKTOP_DIR="$(cd "$SCRIPT_DIR/.." && pwd -P)"
REPO_ROOT="$(cd "$DESKTOP_DIR/.." && pwd -P)"
ARTIFACT_DIR="$DESKTOP_DIR/artifacts/windows-desktop-20261103"
BUILD_DIR="$ARTIFACT_DIR/build"

DEFAULT_ELECTRON_ZIP="$ARTIFACT_DIR/vendor/electron-v45.0.0-win32-x64.zip"
DEFAULT_WINDOWS_RUNTIME="$REPO_ROOT/dist/windows/phone-media-desktop-windows-x64-0.6.13-apple-devices-full"
EXPECTED_ELECTRON_SHA256="ae53887a23bb640369c93dbd38c408a2af5c0deb86f2fa76c6c244cb444b7f47"

ELECTRON_ZIP="$DEFAULT_ELECTRON_ZIP"
WINDOWS_RUNTIME="$DEFAULT_WINDOWS_RUNTIME"
WPD_HELPER_DIR=""
HDC_DIR=""
DEFAULT_APPLE_USB_DRIVER="$REPO_ROOT/dist/windows/apple-usb-driver-x64-538.0.0.0"
APPLE_USB_DRIVER_DIR=""
IOS_USB_STACK_DIR=""
ADBUTILS_WHEELS=""
# 安装器必须放在 desktop/dist 之外：npm run build 的 Vite 构建会先清空 dist，
# 把安装器写在 dist/windows 下会被下一次前端构建误删。
OUT_DIR="$BUILD_DIR/installer"
DIST_DIR="$DESKTOP_DIR/dist"
DIST_ELECTRON_DIR="$DESKTOP_DIR/dist-electron"
DO_BUILD=1
ALLOW_NO_COREDEVICE=0

usage() {
  cat <<'EOF'
用法: package_windows_app.sh [选项]

选项:
  --no-build                 复用已有 dist 与 dist-electron，不执行 npm run build
  --electron-zip <路径>      Electron Windows x64 压缩包（默认 artifacts/.../vendor/electron-v45.0.0-win32-x64.zip）
  --windows-runtime <目录>   Windows Python/ADB/FFmpeg runtime（默认 dist/windows/...-0.6.13-apple-devices-full）
  --wpd-helper-dir <目录>    WPD 助手目录，必须包含 wpd-helper.exe、wpd-bridge.exe 与 Interop.*.dll；
                             默认接受 <windows-runtime>/bin/wpd。WPD 后备通道只能在 Windows 上用
                             scripts/build_windows_wpd_helper.ps1 构建，macOS 不能自行伪造
  --hdc-dir <目录>           鸿蒙 hdc.exe 所在目录（可含同目录 DLL/NOTICE）；默认
                             desktop/artifacts/toolchains/hdc-windows，也可用 PHONE_MEDIA_HDC_DIR
  --allow-no-coredevice      缺少 Windows CoreDevice 运行时时仍继续打包（仅用于验证
                             QuickTime 后备通道；默认缺少该运行时直接失败，避免静默降级）
  --apple-usb-driver-dir <目录>
                             Apple USB 驱动原始包目录（需含 driver/appleusb.inf 等 5 个文件）；
                             默认 dist/windows/apple-usb-driver-x64-538.0.0.0，也可用
                             PHONE_MEDIA_APPLE_USB_DRIVER_DIR。该目录会被放进安装包
                             resources/apple-usb-driver，设置页只展示路径，不自动安装
  --ios-usb-stack-dir <目录> iPhone USB 替代驱动栈二进制目录（需含 wdi-simple.exe、netmuxd.exe、libusbK.dll、libusb0.dll）；
                             默认 desktop/artifacts/toolchains/ios-usb-stack，也可用 PMD_IOS_USB_STACK_DIR。
                             文件会进安装包，由安装器附加任务页的可选项启用（需管理员）
  --adbutils-wheels <路径>   adbutils 2.12.0 离线 wheel 目录或 .zip 包（默认自动复用
                             desktop/artifacts/toolchains/adbutils-wheels 或校验后从 PyPI 下载，
                             也可用 PMD_ADBUTILS_WHEELS）
  --out <目录>               安装器输出目录（默认 desktop/artifacts/windows-desktop-20261103/build/installer；不要用 desktop/dist/windows）
  --dist-dir <目录>          自定义渲染层产物目录（仅配合 --no-build）
  --dist-electron-dir <目录> 自定义 Electron 主进程产物目录（仅配合 --no-build）
  -h, --help                 显示本帮助

示例:
  ./scripts/package_windows_app.sh --no-build
  ./scripts/package_windows_app.sh --no-build --wpd-helper-dir /path/to/bin/wpd
  ./scripts/package_windows_app.sh --no-build --dist-dir artifacts/windows-desktop-20261103/build/compiled/dist --dist-electron-dir artifacts/windows-desktop-20261103/build/compiled/dist-electron

不会安装应用、不会启动 Electron、不会写 HKLM 或注册服务。
EOF
}

fail() {
  printf '错误: %s\n' "$*" >&2
  exit 1
}

# 带值的选项必须真的拿到值：`--hdc-dir --no-build` 不能把后者当成目录，
# 否则后面只会报「目录里没有 hdc.exe」这类误导性错误，还悄悄吞掉一个开关。
need_value() {
  [ "$#" -ge 2 ] || fail "$1 缺少参数"
  case "$2" in
    -*) fail "$1 缺少参数（下一个参数 $2 看起来是另一个选项，不是路径）" ;;
  esac
}

resolve_file() {
  local path="$1"
  if [ ! -f "$path" ]; then
    fail "文件不存在：$path"
  fi
  printf '%s/%s\n' "$(cd "$(dirname "$path")" && pwd -P)" "$(basename "$path")"
}

resolve_dir() {
  local path="$1"
  if [ ! -d "$path" ]; then
    fail "目录不存在：$path"
  fi
  (cd "$path" && pwd -P)
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --no-build)
      DO_BUILD=0
      shift
      ;;
    --electron-zip)
      need_value "$@"
      ELECTRON_ZIP="$2"
      shift 2
      ;;
    --windows-runtime)
      need_value "$@"
      WINDOWS_RUNTIME="$2"
      shift 2
      ;;
    --wpd-helper-dir)
      need_value "$@"
      WPD_HELPER_DIR="$2"
      shift 2
      ;;
    --hdc-dir)
      need_value "$@"
      HDC_DIR="$2"
      shift 2
      ;;
    --apple-usb-driver-dir)
      need_value "$@"
      APPLE_USB_DRIVER_DIR="$2"
      shift 2
      ;;
    --ios-usb-stack-dir)
      need_value "$@"
      IOS_USB_STACK_DIR="$2"
      shift 2
      ;;
    --adbutils-wheels)
      need_value "$@"
      ADBUTILS_WHEELS="$2"
      shift 2
      ;;
    --out)
      need_value "$@"
      OUT_DIR="$2"
      shift 2
      ;;
    --dist-dir)
      need_value "$@"
      DIST_DIR="$2"
      shift 2
      ;;
    --dist-electron-dir)
      need_value "$@"
      DIST_ELECTRON_DIR="$2"
      shift 2
      ;;
    --allow-no-coredevice)
      ALLOW_NO_COREDEVICE=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      fail "未知参数：$1（使用 --help 查看用法）"
      ;;
  esac
done

START_SECONDS=$SECONDS

for cmd in npm node unzip makensis python3; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    fail "缺少命令：$cmd"
  fi
done
if ! python3 -c 'import PIL' >/dev/null 2>&1; then
  fail "缺少 Pillow，无法生成 Windows 图标（pip install pillow）"
fi

[ -f "$DESKTOP_DIR/package.json" ] || fail "缺少 desktop/package.json"
VERSION="$(python3 -c 'import json,sys; data=json.load(open(sys.argv[1], encoding="utf-8")); print(data.get("version", ""))' "$DESKTOP_DIR/package.json")"
[ -n "$VERSION" ] || fail "desktop/package.json 没有 version 字段"
if ! printf '%s\n' "$VERSION" | grep -Eq '^[0-9]+([.][0-9]+){1,3}$'; then
  fail "package.json 版本号格式不支持：$VERSION"
fi
NSIS_VERSION="$(python3 -c 'import sys; parts=sys.argv[1].split("."); parts=(parts+["0","0","0"])[:4]; print(".".join(parts))' "$VERSION")"

if [ "$DO_BUILD" -eq 1 ] && { [ "$DIST_DIR" != "$DESKTOP_DIR/dist" ] || [ "$DIST_ELECTRON_DIR" != "$DESKTOP_DIR/dist-electron" ]; }; then
  fail "构建模式会写入 desktop/dist 与 desktop/dist-electron；使用 --dist-dir/--dist-electron-dir 时必须加 --no-build"
fi

if [ -d "$WINDOWS_RUNTIME" ]; then
  WINDOWS_RUNTIME="$(resolve_dir "$WINDOWS_RUNTIME")"
else
  fail "Windows runtime 目录不存在：$WINDOWS_RUNTIME"
fi
for rel in runtime/python.exe bin/idevice_id.exe bin/ideviceinfo.exe bin/libimobiledevice-1.0.dll ffmpeg/bin/ffmpeg.exe platform-tools/adb.exe; do
  [ -f "$WINDOWS_RUNTIME/$rel" ] || fail "Windows runtime 缺少必需文件：$rel"
done

# WPD 后备通道依赖 Windows 上编译的 .NET 助手。当前 runtime 不含它，也绝不能在
# macOS 用占位文件冒充；要么由 --wpd-helper-dir 指向真实构建产物，要么使用
# runtime 自带的 bin/wpd，两处都没有就在开始组装前给出可操作的失败信息。
if [ -n "$WPD_HELPER_DIR" ]; then
  WPD_HELPER_DIR="$(resolve_dir "$WPD_HELPER_DIR")"
elif [ -d "$WINDOWS_RUNTIME/bin/wpd" ]; then
  WPD_HELPER_DIR="$(resolve_dir "$WINDOWS_RUNTIME/bin/wpd")"
else
  fail "缺少 WPD 助手：$WINDOWS_RUNTIME/bin/wpd 不存在，也没有传 --wpd-helper-dir。Windows WPD 后备通道的 wpd-helper.exe / wpd-bridge.exe 必须在 Windows 上运行 scripts/build_windows_wpd_helper.ps1 构建，然后用 --wpd-helper-dir 指向生成的 bin/wpd 目录；macOS 构建不能伪造这些二进制。"
fi
for rel in wpd-helper.exe wpd-bridge.exe Interop.PortableDeviceApiLib.dll; do
  [ -s "$WPD_HELPER_DIR/$rel" ] || fail "WPD 助手目录缺少必需文件或文件为空：$WPD_HELPER_DIR/${rel}（需要先在 Windows 上构建 WPD 助手）"
done

# Apple USB 驱动：安装包里带原始驱动包，设置页只把目录路径展示给用户，
# 由用户自己右键「安装USB驱动.cmd」手动安装。macOS 构建不能伪造驱动，
# 所以这里先按 driver-manifest.json 逐文件校验 SHA-256，再开始组装。
if [ -z "$APPLE_USB_DRIVER_DIR" ] && [ -n "${PHONE_MEDIA_APPLE_USB_DRIVER_DIR:-}" ]; then
  APPLE_USB_DRIVER_DIR="$PHONE_MEDIA_APPLE_USB_DRIVER_DIR"
fi
if [ -z "$APPLE_USB_DRIVER_DIR" ]; then
  APPLE_USB_DRIVER_DIR="$DEFAULT_APPLE_USB_DRIVER"
fi
[ -d "$APPLE_USB_DRIVER_DIR" ] || fail "未找到 Apple USB 驱动包目录：$APPLE_USB_DRIVER_DIR。请放入 dist/windows/apple-usb-driver-x64-538.0.0.0，或用 --apple-usb-driver-dir / PHONE_MEDIA_APPLE_USB_DRIVER_DIR 指定。"
APPLE_USB_DRIVER_DIR="$(resolve_dir "$APPLE_USB_DRIVER_DIR")"
[ -f "$APPLE_USB_DRIVER_DIR/driver/appleusb.inf" ] || fail "Apple USB 驱动目录缺少 driver/appleusb.inf：$APPLE_USB_DRIVER_DIR"
[ -f "$REPO_ROOT/packaging/windows/apple-usb-driver/driver-manifest.json" ] || fail "缺少驱动清单：packaging/windows/apple-usb-driver/driver-manifest.json"
python3 - "$APPLE_USB_DRIVER_DIR" "$REPO_ROOT/packaging/windows/apple-usb-driver/driver-manifest.json" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

root = Path(sys.argv[1])
manifest = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
for entry in manifest["files"]:
    path = root / entry["file"]
    if not path.is_file():
        raise SystemExit("驱动包缺少文件: %s" % path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != entry["sha256"] or path.stat().st_size != entry["bytes"]:
        raise SystemExit("驱动包文件校验失败: %s" % path)
print("    Apple USB 驱动包校验通过（%d 个文件）" % len(manifest["files"]))
PY

if [ -z "$IOS_USB_STACK_DIR" ] && [ -n "${PMD_IOS_USB_STACK_DIR:-}" ]; then
  IOS_USB_STACK_DIR="$PMD_IOS_USB_STACK_DIR"
fi
if [ -z "$IOS_USB_STACK_DIR" ]; then
  IOS_USB_STACK_DIR="$DESKTOP_DIR/artifacts/toolchains/ios-usb-stack"
fi
IOS_USB_STACK_DIR="$(resolve_dir "$IOS_USB_STACK_DIR")"
for rel in wdi-simple.exe netmuxd.exe libusbK.dll libusb0.dll; do
  [ -s "$IOS_USB_STACK_DIR/$rel" ] || fail "Windows iPhone USB 替代驱动栈缺少文件：$IOS_USB_STACK_DIR/$rel"
done
if ! python3 "$SCRIPT_DIR/prepare_windows_ios_usb_stack.py" verify-tools "$IOS_USB_STACK_DIR"; then
  fail "Windows iPhone USB 替代驱动栈文件校验失败：$IOS_USB_STACK_DIR"
fi

ELECTRON_ZIP="$(resolve_file "$ELECTRON_ZIP")"
ACTUAL_ELECTRON_SHA256="$(python3 - "$ELECTRON_ZIP" <<'PY'
import hashlib
import sys

digest = hashlib.sha256()
with open(sys.argv[1], "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
print(digest.hexdigest())
PY
)"
if [ "$ACTUAL_ELECTRON_SHA256" != "$EXPECTED_ELECTRON_SHA256" ]; then
  fail "Electron 压缩包 SHA-256 不匹配：实际 $ACTUAL_ELECTRON_SHA256"
fi

[ -f "$REPO_ROOT/assets/app-icon.png" ] || fail "缺少 assets/app-icon.png"
for provider in app.py adb_shell_v2.py afc_backend.py automation_backend.py memory_diagnostics.py wpd_backend.py; do
  [ -f "$REPO_ROOT/$provider" ] || fail "仓库根缺少 Provider：$provider"
done

if [ "$DO_BUILD" -eq 1 ]; then
  echo "[1/6] 构建 Electron 主进程与渲染层（npm run build）..."
  # Vite 的构建会清空 desktop/dist；安装器默认放在 build/installer，不能放回 dist 下。
  (cd "$DESKTOP_DIR" && npm run build)
else
  echo "[1/6] 跳过构建，使用已有产物"
fi

DIST_DIR="$(resolve_dir "$DIST_DIR")"
DIST_ELECTRON_DIR="$(resolve_dir "$DIST_ELECTRON_DIR")"
[ -f "$DIST_DIR/index.html" ] || fail "渲染层产物缺少 index.html：$DIST_DIR"
[ -f "$DIST_ELECTRON_DIR/electron/main.js" ] || fail "主进程产物缺少 electron/main.js：$DIST_ELECTRON_DIR"

# --no-build 复用现有 dist 时必须确认它不比源码旧。2026-11-04 的旧安装器
# 就是因为源码已更新、dist 还是旧的而把旧前端重新打进了包；这里在开始
# 组装前直接拒绝，提示先 npm run build，避免同类问题再次静默发生。
if [ "$DO_BUILD" -eq 0 ]; then
  STALE_RENDERER="$(find "$DESKTOP_DIR/src" -type f -newer "$DIST_DIR/index.html" -print -quit 2>/dev/null || true)"
  STALE_MAIN="$(find "$DESKTOP_DIR/src/electron" "$DESKTOP_DIR/src/shared" -type f -newer "$DIST_ELECTRON_DIR/electron/main.js" -print -quit 2>/dev/null || true)"
  if [ -n "$STALE_RENDERER" ] || [ -n "$STALE_MAIN" ]; then
    fail "--no-build 检测到源码比现有 dist 新（${STALE_RENDERER:-$STALE_MAIN}）。请先执行 npm run build，或去掉 --no-build 重新构建后再打包。"
  fi
fi

mkdir -p "$OUT_DIR"
OUT_DIR="$(resolve_dir "$OUT_DIR")"
case "$OUT_DIR" in
  "$DESKTOP_DIR/dist"|"$DESKTOP_DIR/dist/"*)
    fail "安装器输出目录不能位于 desktop/dist 下：npm run build 的 Vite 构建会清空该目录"
    ;;
esac
mkdir -p "$BUILD_DIR"
BUILD_DIR="$(resolve_dir "$BUILD_DIR")"

STAGING_DIR="$BUILD_DIR/staging"
EXTRACT_DIR="$BUILD_DIR/electron-extract"
APP_DIR="$STAGING_DIR/resources/app"
RESOURCES_DIR="$STAGING_DIR/resources"
INSTALLER_NAME="Phone Media Setup $VERSION.exe"
INSTALLER_PATH="$OUT_DIR/$INSTALLER_NAME"
MAKENSIS_LOG="$BUILD_DIR/makensis.log"

# 只删除本次安装器与校验文件，不清理整个 OUT_DIR，避免误删同目录产物。
rm -f "$INSTALLER_PATH" "$INSTALLER_PATH.sha256"
rm -rf "$STAGING_DIR" "$EXTRACT_DIR"
mkdir -p "$STAGING_DIR" "$EXTRACT_DIR"

echo "[2/6] 解压 Electron Windows x64 并组装 staging..."
if ! unzip -q "$ELECTRON_ZIP" -d "$EXTRACT_DIR"; then
  fail "解压 Electron 失败：$ELECTRON_ZIP"
fi
ELECTRON_EXE="$(find "$EXTRACT_DIR" -maxdepth 3 -type f -name 'electron.exe' -print -quit)"
[ -n "$ELECTRON_EXE" ] || fail "Electron 压缩包中找不到 electron.exe"
ELECTRON_ROOT="$(dirname "$ELECTRON_EXE")"
cp -R "$ELECTRON_ROOT"/. "$STAGING_DIR"/
[ -f "$STAGING_DIR/electron.exe" ] || fail "复制 Electron 后缺少 electron.exe"
mv "$STAGING_DIR/electron.exe" "$STAGING_DIR/Phone Media.exe"
rm -rf "$EXTRACT_DIR"

echo "[3/6] 生成 512px 图标与多尺寸 installer.ico..."
python3 "$SCRIPT_DIR/windows/make_icon.py" "$REPO_ROOT/assets/app-icon.png" "$BUILD_DIR/icon.png" "$BUILD_DIR/installer.ico"

echo "[4/6] 复制 app、runtime、Providers 并清理 Python 缓存..."
mkdir -p "$APP_DIR/dist" "$APP_DIR/dist-electron" "$APP_DIR/python" "$APP_DIR/coredevice_helper"
cp -R "$DIST_DIR"/. "$APP_DIR/dist"/
cp -R "$DIST_ELECTRON_DIR"/. "$APP_DIR/dist-electron"/
cp -R "$DESKTOP_DIR/python"/. "$APP_DIR/python"/
cp -R "$DESKTOP_DIR/coredevice_helper"/. "$APP_DIR/coredevice_helper"/
cp "$DESKTOP_DIR/package.json" "$APP_DIR/package.json"
mkdir -p "$APP_DIR/examples/automation"
cp -R "$REPO_ROOT/examples/automation"/. "$APP_DIR/examples/automation"/
find "$APP_DIR/examples/automation" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$APP_DIR/examples/automation" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true
python3 "$DESKTOP_DIR/scripts/prepare_android_video.py" "$APP_DIR/native"
# Windows 系统 OCR helper：main.ts 在 resources/app/native 下按平台解析；仅复制，不执行。
cp "$DESKTOP_DIR/native/windows/pmd_ocr.ps1" "$APP_DIR/native/pmd_ocr.ps1"
WIN_COREDEVICE_BUNDLE="${PMD_WIN_COREDEVICE_BUNDLE:-$DESKTOP_DIR/artifacts/coredevice-runtime-win32}"
BUNDLED_WIN_COREDEVICE=0
if [ -f "$WIN_COREDEVICE_BUNDLE/manifest.json" ]; then
  python3 - "$WIN_COREDEVICE_BUNDLE/manifest.json" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if manifest.get("platform") != "win32" or manifest.get("pymobiledevice3") != "11.52.1":
    raise SystemExit("Windows CoreDevice runtime manifest 不匹配（需要 platform=win32 且 pymobiledevice3=11.52.1）")
PY
  cp -R "$WIN_COREDEVICE_BUNDLE" "$APP_DIR/native/coredevice-runtime"
  BUNDLED_WIN_COREDEVICE=1
  echo "    已内置 Windows CoreDevice USB 投屏与控制运行时：$WIN_COREDEVICE_BUNDLE"
elif [ "$ALLOW_NO_COREDEVICE" -eq 1 ]; then
  echo "    警告：未发现 $WIN_COREDEVICE_BUNDLE，按 --allow-no-coredevice 继续；iPhone 投屏将走需要 libusb0 过滤驱动的 QuickTime 后备通道"
else
  fail "缺少 Windows CoreDevice 运行时：$WIN_COREDEVICE_BUNDLE/manifest.json。缺它时 Windows 上 iPhone 投屏/控制会静默降级为需要 libusb0 过滤驱动的 QuickTime 原型。请先运行 scripts/prepare_coredevice_runtime.py --target-platform win32 --python-version 3.12 artifacts/coredevice-runtime-win32 生成；仅在明确接受降级时使用 --allow-no-coredevice。"
fi
if [ "$BUNDLED_WIN_COREDEVICE" -eq 1 ]; then
  for rel in site-packages/pytun_pmd3/wintun.py site-packages/pytun_pmd3/wintun/bin/amd64/wintun.dll; do
    [ -s "$APP_DIR/native/coredevice-runtime/$rel" ] || fail "Windows CoreDevice 运行时缺少 pytun-pmd3 Wintun 支持：$rel。请用 prepare_coredevice_runtime.py 重新生成 Windows 运行时。"
  done
fi
python3 "$SCRIPT_DIR/prepare_windows_ios_usb_stack.py" stage "$IOS_USB_STACK_DIR" "$APP_DIR/native/ios-usb-stack" || fail "无法准备 Windows iPhone USB 替代驱动栈"
cp "$BUILD_DIR/icon.png" "$APP_DIR/icon.png"
cp "$BUILD_DIR/installer.ico" "$STAGING_DIR/installer.ico"
# Provider .py 在 resources/ 下，AFC DLL 与 WPD 助手必须与它同级放在
# resources/bin；runtime.json 只能引用 resources/app 内的目录（不能使用 ..
# 逃逸），因此 bin 不再出现在 pathDirs 中。
printf '%s\n' '{"pythonPath":"runtime/python.exe","pathDirs":["runtime","ffmpeg/bin","platform-tools"]}' > "$APP_DIR/runtime.json"

mkdir -p "$APP_DIR/runtime" "$RESOURCES_DIR/bin/wpd" "$APP_DIR/ffmpeg/bin" "$APP_DIR/platform-tools"
cp -R "$WINDOWS_RUNTIME/runtime"/. "$APP_DIR/runtime"/
# 将 adbutils 2.12.0 及其纯 Python 依赖打入 Windows 内嵌 Python 的 site-packages，
# 并剔除 adbutils 自带旧版 adb.exe / DLL，统一复用安装包 platform-tools/adb.exe。
if [ -n "$ADBUTILS_WHEELS" ]; then
  python3 "$SCRIPT_DIR/prepare_adbutils.py" "$APP_DIR/runtime/Lib/site-packages" --wheels-source "$ADBUTILS_WHEELS"
else
  python3 "$SCRIPT_DIR/prepare_adbutils.py" "$APP_DIR/runtime/Lib/site-packages"
fi
if [ "$BUNDLED_WIN_COREDEVICE" -eq 1 ]; then
  # 必须只匹配 python312.dll 这类带次版本号的 DLL；python3.dll 是 stable ABI
  # forwarder，名字里没有次版本号，会让下面的正则无法解析版本。
  WINDOWS_PYTHON_DLL="$(find "$APP_DIR/runtime" -maxdepth 1 -type f -name 'python3[0-9]*.dll' -print -quit)"
  [ -n "$WINDOWS_PYTHON_DLL" ] || fail "Windows runtime 缺少 python3*.dll，无法校验 CoreDevice 运行时的 Python 版本"
  python3 - "$APP_DIR/native/coredevice-runtime/manifest.json" "$WINDOWS_PYTHON_DLL" <<'PY'
import json
import re
import sys
from pathlib import Path

manifest = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
match = re.fullmatch(r"python(3)(\d+)\.dll", Path(sys.argv[2]).name)
if not match:
    raise SystemExit("无法从 " + Path(sys.argv[2]).name + " 解析 Windows Python 版本")
runtime_version = match.group(1) + "." + match.group(2)
manifest_version = str(manifest.get("python") or "")
if manifest_version != runtime_version:
    raise SystemExit(
        "Windows CoreDevice runtime 的 Python 版本与安装包 runtime 不一致："
        + "manifest=" + manifest_version + " runtime=" + runtime_version
        + "；请用 prepare_coredevice_runtime.py 重新生成对应版本的运行时"
    )
PY
fi
cp -R "$WINDOWS_RUNTIME/bin"/. "$RESOURCES_DIR/bin"/
cp -R "$WPD_HELPER_DIR"/. "$RESOURCES_DIR/bin/wpd"/
cp -R "$WINDOWS_RUNTIME/platform-tools"/. "$APP_DIR/platform-tools"/
cp "$WINDOWS_RUNTIME/ffmpeg/bin/ffmpeg.exe" "$APP_DIR/ffmpeg/bin/ffmpeg.exe"
for license in "$WINDOWS_RUNTIME/licenses/FFmpeg-LICENSE.txt" "$WINDOWS_RUNTIME/ffmpeg/LICENSE" "$WINDOWS_RUNTIME/ffmpeg/COPYING"; do
  if [ -f "$license" ]; then
    cp "$license" "$APP_DIR/ffmpeg/$(basename "$license")"
    break
  fi
done

for provider in app.py adb_shell_v2.py afc_backend.py automation_backend.py memory_diagnostics.py wpd_backend.py; do
  cp "$REPO_ROOT/$provider" "$RESOURCES_DIR/$provider"
done

# Windows iPhone 原生 H.264 原型只内置已验哈希的 PyUSB 用户态代码和许可证。
# 不携带/安装 libusb0 内核驱动，不替换 Apple 驱动，不挂开发者镜像。
python3 "$SCRIPT_DIR/prepare_ios_quicktime.py" "$APP_DIR/vendor/ios-quicktime"

# 鸿蒙 HDC：app.py 位于 resources/ 根，_find_hdc() 首先查「应用目录/hdc/hdc.exe」，
# 所以必须放在 resources/hdc（不是 resources/app/hdc）。hdc.exe 来自官方 Windows SDK，
# macOS 无法编译；缺失时直接失败，避免产出没有鸿蒙能力的安装包。
if [ -z "$HDC_DIR" ] && [ -n "${PHONE_MEDIA_HDC_DIR:-}" ]; then
  HDC_DIR="$PHONE_MEDIA_HDC_DIR"
fi
if [ -z "$HDC_DIR" ]; then
  HDC_DIR="$DESKTOP_DIR/artifacts/toolchains/hdc-windows"
fi
[ -d "$HDC_DIR" ] || fail "未找到 Windows hdc 目录：$HDC_DIR。请把 OpenHarmony/DevEco Windows SDK 的 hdc.exe 放进该目录，或用 --hdc-dir / PHONE_MEDIA_HDC_DIR 指定。"
HDC_DIR="$(resolve_dir "$HDC_DIR")"
[ -f "$HDC_DIR/hdc.exe" ] || fail "目录里没有 hdc.exe：$HDC_DIR"
mkdir -p "$RESOURCES_DIR/hdc"
cp "$HDC_DIR/hdc.exe" "$RESOURCES_DIR/hdc/hdc.exe"
for extra in "$HDC_DIR"/*.dll "$HDC_DIR"/NOTICE* "$HDC_DIR"/LICENSE*; do
  [ -e "$extra" ] || continue
  cp "$extra" "$RESOURCES_DIR/hdc/"
  # cp 保留源权限，Windows SDK 里的 NOTICE/LICENSE 常带可执行位；进包后统一 644。
  case "$(basename "$extra")" in
    NOTICE*|LICENSE*) chmod 644 "$RESOURCES_DIR/hdc/$(basename "$extra")" ;;
  esac
done
echo "    已内置 hdc.exe：$RESOURCES_DIR/hdc/hdc.exe"
shasum -a 256 "$RESOURCES_DIR/hdc/hdc.exe" | awk '{print "    hdc.exe sha256:", $1}'

# Apple USB 驱动包放到 resources/apple-usb-driver（与 hdc 同级，不在 app 内），
# 设置页拿到的是这个绝对路径；用户手动运行目录里的 .cmd 即可，应用不会自动安装。
mkdir -p "$RESOURCES_DIR/apple-usb-driver"
cp -R "$APPLE_USB_DRIVER_DIR/driver" "$RESOURCES_DIR/apple-usb-driver/driver"
for doc in driver-manifest.json 使用说明.txt 安装USB驱动.cmd 检查USB驱动包.cmd install.ps1; do
  [ -s "$REPO_ROOT/packaging/windows/apple-usb-driver/$doc" ] || fail "缺少驱动包说明/脚本：packaging/windows/apple-usb-driver/$doc"
  cp "$REPO_ROOT/packaging/windows/apple-usb-driver/$doc" "$RESOURCES_DIR/apple-usb-driver/$doc"
done
# 先收集再截取：直接 find | sort | head 时 head 提前退出会让 find 收到 SIGPIPE，
# 在 pipefail + set -e 下整条流水线失败并中断构建。这里让 find 的失败立即暴露
# （命令替换的退出状态就是 find 的退出状态），再用 sed 截取前 12 行；sed 读完
# 全部输入，不会提前关闭管道。
APPLE_DRIVER_FILE_LIST="$(find "$RESOURCES_DIR/apple-usb-driver" -type f -print)"
[ -n "$APPLE_DRIVER_FILE_LIST" ] || fail "内置 Apple USB 驱动包没有任何文件：$RESOURCES_DIR/apple-usb-driver"
APPLE_DRIVER_FILE_LIST="$(printf '%s\n' "$APPLE_DRIVER_FILE_LIST" | LC_ALL=C sort)"
printf '%s\n' "$APPLE_DRIVER_FILE_LIST" | sed -e 's/^/    /' -e '1,12!d'
echo "    已内置 Apple USB 驱动包：$RESOURCES_DIR/apple-usb-driver（共 $(printf '%s\n' "$APPLE_DRIVER_FILE_LIST" | wc -l | tr -d ' ') 个文件，上面最多列 12 个）"

# 整个 staging 都清一遍：resources/app/python 之外，resources 根下的 Provider
# 也可能带进 __pycache__；[6/6] 再对 staging 全量断言为 0。
find "$STAGING_DIR" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true
find "$STAGING_DIR" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true

# 只精简桌面端 staging（共享 Windows runtime 资产不变）：移除未使用的 OpenCV/numpy、
# pip/开发组件、55 个多语言包和多余 platform-tools，保留 adbutils/Apple USB/CoreDevice 等。
python3 "$SCRIPT_DIR/windows/prune_windows_desktop_staging.py" "$STAGING_DIR" || fail "桌面端 staging 精简失败"

echo "[5/6] 编译 NSIS 安装器（LZMA 压缩，可能需要几分钟）..."
if ! makensis -V2 -INPUTCHARSET UTF8 -DAPP_VERSION="$VERSION" -DRESIDENT_PS="$SCRIPT_DIR/windows/pmd-stop-resident.ps1" -DSTAGING_DIR="$STAGING_DIR" -DOUT_FILE="$INSTALLER_PATH" -DICON_FILE="$BUILD_DIR/installer.ico" "$SCRIPT_DIR/windows/installer.nsi" > "$MAKENSIS_LOG" 2>&1; then
  tail -n 50 "$MAKENSIS_LOG" >&2 || true
  fail "NSIS 构建失败，完整日志：$MAKENSIS_LOG"
fi

echo "[6/6] 最小自检..."
assert_pe() {
  python3 - "$1" <<'PY'
import sys

with open(sys.argv[1], "rb") as handle:
    if handle.read(2) != b"MZ":
        raise SystemExit("missing MZ header")
    handle.seek(0x3C)
    offset = int.from_bytes(handle.read(4), "little")
    handle.seek(offset)
    if handle.read(4) != b"PE\0\0":
        raise SystemExit("missing PE header")
PY
}

check_required() {
  local rel="$1"
  [ -s "$STAGING_DIR/$rel" ] || fail "staging 缺少必需文件或文件为空：$rel"
}

# 只校验存在：上游包里有合法的 0 字节文件（例如 pymobiledevice3 的 __init__.py）。
check_present() {
  local rel="$1"
  [ -f "$STAGING_DIR/$rel" ] || fail "staging 缺少必需文件：$rel"
}

check_required "Phone Media.exe"
check_required "installer.ico"
check_required "resources/app.py"
check_required "resources/adb_shell_v2.py"
check_required "resources/afc_backend.py"
check_required "resources/automation_backend.py"
check_required "resources/memory_diagnostics.py"
check_required "resources/wpd_backend.py"
# AFC 与 WPD 助手放在 resources/bin，与 resources/ 下的 Provider .py 构成
# 安装包预期的相对布局；旧布局的 resources/app/bin 不再满足查找路径。
check_required "resources/bin/libimobiledevice-1.0.dll"
check_required "resources/bin/idevice_id.exe"
check_required "resources/bin/ideviceinfo.exe"
check_required "resources/bin/wpd/wpd-helper.exe"
check_required "resources/bin/wpd/wpd-bridge.exe"
check_required "resources/bin/wpd/Interop.PortableDeviceApiLib.dll"
check_required "resources/app/dist/index.html"
check_required "resources/app/dist-electron/electron/main.js"
check_required "resources/app/dist-electron/electron/preload.js"
check_required "resources/app/dist-electron/electron/mcp-server.js"
check_required "resources/app/dist-electron/electron/desktop-platform.js"
check_required "resources/app/dist-electron/electron/mcp-licenses.txt"
check_required "resources/app/python/sidecar.py"
check_required "resources/app/python/audio_transport.py"
check_required "resources/app/python/mirror.py"
check_required "resources/app/python/mirror_recorder.py"
check_required "resources/app/python/mirror_control.py"
check_required "resources/app/python/android_video.py"
check_required "resources/app/python/android_screenrecord_h264.py"
check_required "resources/app/python/android_control.py"
check_required "resources/app/python/android_clipboard_watch.py"
check_required "resources/app/python/android_mcp.py"
check_required "resources/app/python/h264_transport.py"
check_required "resources/app/python/coredevice_control.py"
check_required "resources/app/python/ios_coredevice_video.py"
check_required "resources/app/python/aac_eld_mkv.py"
check_required "resources/app/python/ios_video.py"
check_required "resources/app/python/ios_app_install.py"
check_required "resources/app/python/ios_install_runtime.py"
check_required "resources/app/python/h264_sps.py"
check_required "resources/app/coredevice_helper/bootstrap.py"
check_required "resources/app/coredevice_helper/worker.py"
check_required "resources/app/coredevice_helper/prepare.py"
check_required "resources/app/coredevice_helper/policy.py"
check_required "resources/app/coredevice_helper/runtime-profile.json"
if [ "$BUNDLED_WIN_COREDEVICE" -eq 1 ]; then
  check_required "resources/app/native/coredevice-runtime/manifest.json"
  check_required "resources/app/native/coredevice-runtime/SOURCE-NOTICE.txt"
  check_present "resources/app/native/coredevice-runtime/site-packages/pymobiledevice3/__init__.py"
fi
check_required "resources/app/python/ios_quicktime.py"
check_required "resources/app/python/ios_quicktime_worker.py"
check_required "resources/app/python/ios_quicktime_protocol.py"
check_required "resources/app/python/ios_quicktime_runtime.py"
check_required "resources/app/examples/automation/pdd_goods_ocr_search.py"
check_required "resources/app/examples/automation/pdd_goods_ocr_search.config.json"
check_required "resources/app/examples/automation/pdd_multilang_history_visit.py"
check_required "resources/app/vendor/ios-quicktime/runtime.json"
check_required "resources/app/vendor/ios-quicktime/quicktime-NOTICE.txt"
check_required "resources/app/vendor/ios-quicktime/usb/core.py"
check_required "resources/app/vendor/ios-quicktime/usb/backend/libusb0.py"
check_required "resources/app/native/scrcpy-server.jar"
check_required "resources/app/native/scrcpy-LICENSE.txt"
check_required "resources/app/native/scrcpy-NOTICE.txt"
check_required "resources/app/native/pmd_ocr.ps1"
check_required "resources/app/package.json"
check_required "resources/app/icon.png"
check_required "resources/app/runtime.json"
check_required "resources/app/runtime/python.exe"
check_required "resources/app/runtime/Lib/site-packages/adbutils/__init__.py"
check_required "resources/app/runtime/Lib/site-packages/adbutils/sync.py"
check_required "resources/app/runtime/Lib/site-packages/requests/__init__.py"
check_required "resources/app/runtime/Lib/site-packages/deprecation.py"
check_required "resources/app/runtime/Lib/site-packages/retry/__init__.py"
check_required "resources/app/ffmpeg/bin/ffmpeg.exe"
check_required "resources/app/platform-tools/adb.exe"
check_required "resources/app/platform-tools/AdbWinApi.dll"
check_required "resources/app/platform-tools/AdbWinUsbApi.dll"
check_required "resources/app/platform-tools/NOTICE.txt"
check_required "resources/hdc/hdc.exe"
# 内置 Apple USB 驱动包：设置页会把这个目录原样展示给用户手动安装。
check_required "resources/apple-usb-driver/driver/appleusb.inf"
check_required "resources/apple-usb-driver/driver/AppleUSB.cat"
check_required "resources/apple-usb-driver/driver/AppleLowerFilter.sys"
check_required "resources/apple-usb-driver/driver/AppleKmdfFilter.sys"
check_required "resources/apple-usb-driver/driver/AppleUsbFilter.dll"
check_required "resources/apple-usb-driver/driver-manifest.json"
check_required "resources/apple-usb-driver/使用说明.txt"
check_required "resources/apple-usb-driver/install.ps1"
check_required "resources/apple-usb-driver/安装USB驱动.cmd"
check_required "resources/apple-usb-driver/检查USB驱动包.cmd"
check_required "resources/app/native/ios-usb-stack/wdi-simple.exe"
check_required "resources/app/native/ios-usb-stack/netmuxd.exe"
check_required "resources/app/native/ios-usb-stack/libusb0.dll"
check_required "resources/app/native/ios-usb-stack/libusbK.dll"
check_required "resources/app/native/ios-usb-stack/common.ps1"
check_required "resources/app/native/ios-usb-stack/remove-legacy-stack.ps1"
check_required "resources/app/native/ios-usb-stack/start-netmuxd.ps1"
check_required "resources/app/native/ios-usb-stack/check-driver.ps1"
check_required "resources/app/native/ios-usb-stack/setup.ps1"
check_required "resources/app/native/ios-usb-stack/usb.nsh"
check_required "resources/app/native/ios-usb-stack/install-ios-usb-stack.ps1"
check_required "resources/app/native/ios-usb-stack/uninstall-ios-usb-stack.ps1"
check_required "resources/app/native/ios-usb-stack/README.txt"
check_required "resources/app/native/ios-usb-stack/THIRD-PARTY-NOTICES.txt"
check_required "resources/app/native/ios-usb-stack/libwdi-COPYING.txt"
check_required "resources/app/native/ios-usb-stack/libwdi-COPYING.LESSER.txt"
check_required "resources/app/native/ios-usb-stack/netmuxd-LICENSE.txt"
if [ "$BUNDLED_WIN_COREDEVICE" -eq 1 ]; then
  check_required "resources/app/native/coredevice-runtime/site-packages/pytun_pmd3/wintun.py"
  check_required "resources/app/native/coredevice-runtime/site-packages/pytun_pmd3/wintun/bin/amd64/wintun.dll"
fi
if ! python3 "$SCRIPT_DIR/windows/prune_windows_desktop_staging.py" --verify-only "$STAGING_DIR"; then
  fail "桌面端 staging 精简校验失败"
fi
[ -d "$APP_DIR/dist/assets" ] || fail "staging 缺少渲染层 assets 目录"
[ ! -f "$STAGING_DIR/electron.exe" ] || fail "staging 仍包含未改名的 electron.exe"

if ! assert_pe "$STAGING_DIR/Phone Media.exe"; then
  fail "Phone Media.exe 不是有效 PE 文件"
fi
if ! assert_pe "$RESOURCES_DIR/hdc/hdc.exe"; then
  fail "内置的 hdc.exe 不是有效 PE 文件"
fi
if ! assert_pe "$INSTALLER_PATH"; then
  fail "生成的安装器不是有效 PE 文件"
fi

PYC_HIT="$(find "$STAGING_DIR" \( -name '*.pyc' -o -name '*.pyo' -o -name '__pycache__' \) -print -quit)"
[ -z "$PYC_HIT" ] || fail "staging 仍包含 Python 缓存：$PYC_HIT"
echo "    Python 缓存检查：0 个（staging 全量，含 resources/app 与 resources 根）"
# 构建会主动复制 FFmpeg-LICENSE.txt 等许可证文件，校验时一并放行。
FFMPEG_EXTRA="$(find "$APP_DIR/ffmpeg" -type f ! -name 'ffmpeg.exe' ! -iname '*LICENSE*' ! -iname 'COPYING*' -print -quit)"
[ -z "$FFMPEG_EXTRA" ] || fail "ffmpeg 目录含多余文件：$FFMPEG_EXTRA"

if ! python3 - "$APP_DIR/runtime.json" "$APP_DIR" <<'PY'
import json
import sys
from pathlib import Path

expected = {
    "pythonPath": "runtime/python.exe",
    "pathDirs": ["runtime", "ffmpeg/bin", "platform-tools"],
}
with open(sys.argv[1], encoding="utf-8") as handle:
    actual = json.load(handle)
if actual != expected:
    raise SystemExit("runtime.json 内容不匹配: %r" % (actual,))

app_dir = Path(sys.argv[2])
for rel in actual["pathDirs"]:
    path = Path(rel)
    if path.is_absolute() or ".." in path.parts:
        raise SystemExit("pathDirs 含越界路径: %r" % (rel,))
    if not (app_dir / path).is_dir():
        raise SystemExit("pathDirs 指向的目录不存在: %r" % (rel,))
PY
then
  fail "runtime.json 校验失败"
fi

if ! python3 "$SCRIPT_DIR/prepare_adbutils.py" "$APP_DIR/runtime/Lib/site-packages" --verify-only; then
  fail "runtime/Lib/site-packages adbutils 完整性校验失败"
fi

if ! python3 "$SCRIPT_DIR/prepare_windows_ios_usb_stack.py" verify "$APP_DIR/native/ios-usb-stack"; then
  fail "Windows iPhone USB 替代驱动栈完整性校验失败"
fi

if ! python3 - "$DESKTOP_DIR/python" "$APP_DIR/vendor/ios-quicktime" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from ios_quicktime_runtime import verify_runtime

verify_runtime(Path(sys.argv[2]))
PY
then
  fail "vendor/ios-quicktime 运行时完整性校验失败"
fi

if ! python3 - "$APP_DIR/icon.png" "$STAGING_DIR/installer.ico" <<'PY'
from PIL import Image
import sys

with Image.open(sys.argv[1]) as image:
    if image.size != (512, 512):
        raise SystemExit("icon.png 尺寸不是 512x512: %r" % (image.size,))
expected_sizes = {(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)}
with Image.open(sys.argv[2]) as icon:
    sizes = set(icon.info.get("sizes", set()))
    ico = getattr(icon, "ico", None)
    if ico is not None:
        try:
            sizes.update(ico.sizes())
        except Exception:
            pass
    # Pillow 的 ICO 尺寸是 (宽, 高) 元组；兼容少数返回整数的版本。
    normalized = {s if isinstance(s, tuple) else (s, s) for s in sizes}
    missing = expected_sizes - normalized
    if missing:
        raise SystemExit("installer.ico 缺少尺寸: %r" % (sorted(missing),))
PY
then
  fail "图标校验失败"
fi

INSTALLER_BYTES="$(stat -f '%z' "$INSTALLER_PATH")"
if [ "$INSTALLER_BYTES" -lt 100000000 ]; then
  fail "安装器大小异常（小于 100 MB）：$INSTALLER_BYTES 字节"
fi
INSTALLER_SHA256="$(python3 - "$INSTALLER_PATH" <<'PY'
import hashlib
import sys

digest = hashlib.sha256()
with open(sys.argv[1], "rb") as handle:
    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(chunk)
print(digest.hexdigest())
PY
)"
printf '%s  %s\n' "$INSTALLER_SHA256" "$(basename "$INSTALLER_PATH")" > "$INSTALLER_PATH.sha256"

STAGING_SIZE="$(du -sh "$STAGING_DIR" | awk '{print $1}')"
STAGING_KIB="$(du -sk "$STAGING_DIR" | awk '{print $1}')"
BUILD_SECONDS=$((SECONDS - START_SECONDS))

echo ""
echo "构建完成"
echo "  安装器: $INSTALLER_PATH"
echo "  大小: $INSTALLER_BYTES 字节"
echo "  SHA-256: $INSTALLER_SHA256"
echo "  SHA-256 文件: $INSTALLER_PATH.sha256"
echo "  staging: $STAGING_SIZE ($STAGING_KIB KiB)"
echo "  耗时: $BUILD_SECONDS 秒"
echo "  NSIS 日志: $MAKENSIS_LOG"
echo "  版本: $VERSION (NSIS $NSIS_VERSION)"
