#!/usr/bin/env bash
#
# 构建 macOS 应用包，并可选安装到指定的 Applications 目录。
#
# 用法:
#   bash scripts/package_macos_app.sh                     # 只构建 desktop/build/Phone Media.app
#   bash scripts/package_macos_app.sh --no-build          # 跳过 npm run build，直接用现有产物
#   bash scripts/package_macos_app.sh --hdc-dir <目录>     # 指定 hdc + libusb_shared.dylib 所在目录
#   bash scripts/package_macos_app.sh /Volumes/ExtSSD/Applications
#
# 产物布局（Contents/Resources）:
#   app/                     # Electron 应用：dist、dist-electron、python/sidecar.py、runtime.json
#   app.py 等 Provider 文件   # sidecar 的 REPO_ROOT（Resources）里直接 import
#   hdc/hdc + libusb_shared.dylib + NOTICE.txt
#                            # 内置鸿蒙 HDC，命中 app.py 的「应用目录/hdc/hdc」查找路径
#   AppIcon.icns
#
# 说明：
# - 复用本机已安装的 Python 3 + Pillow，不把 Python 运行时打进包内；
# - 内置 OpenHarmony hdc（默认从 DevEco Studio 的 toolchains 目录复制，
#   可用 --hdc-dir 或 PHONE_MEDIA_HDC_DIR 覆盖），不再要求用户安装 DevEco；
# - runtime.json 记录打包时的 Python 解释器与 adb/idevice/ffmpeg 目录，
#   否则从 Finder 启动时 PATH 很短、找不到这些命令；
# - 未做 Developer ID 签名/公证，只适用于本机或开发机。
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(dirname "$DESKTOP_DIR")"
BUILD_DIR="$DESKTOP_DIR/build"
APP_NAME="Phone Media"
APP_BUNDLE="$BUILD_DIR/$APP_NAME.app"
ELECTRON_APP="$DESKTOP_DIR/node_modules/electron/dist/Electron.app"
SKIP_BUILD=0
TARGET_DIR=""
HDC_DIR_ARG=""
DIST_DIR="$DESKTOP_DIR/dist"
DIST_ELECTRON_DIR="$DESKTOP_DIR/dist-electron"

fail() {
  printf '构建失败：%s\n' "$1" >&2
  exit 1
}

# 带值的选项必须真的拿到值：`--hdc-dir --no-build` 不能把后者当成目录，
# 否则最终只会报「目录里没有 hdc」这类误导性错误，还悄悄吞掉一个开关。
need_value() {
  [ "$#" -ge 2 ] || fail "$1 缺少参数"
  case "$2" in
    -*) fail "$1 缺少参数（下一个参数 $2 看起来是另一个选项，不是路径）" ;;
  esac
}

# 打印脚本头部注释块（shebang 之后连续的 # 行），不写死行号：
# 改注释行数不会截断帮助，也不会把 set -euo pipefail 当成帮助内容。
print_usage() {
  awk 'NR == 1 { next } /^#/ { print; next } /^[[:space:]]*$/ { next } { exit }' "${BASH_SOURCE[0]}"
}

# 应用包里出现 .pyc/__pycache__ 说明打包机上运行过源码；清掉并断言为 0。
assert_no_pyc() {
  local hit
  hit="$(find "$1" \( -name '*.pyc' -o -name '*.pyo' -o -name '__pycache__' \) -print -quit 2>/dev/null || true)"
  [ -z "$hit" ] || fail "应用包内仍残留 Python 缓存：$hit"
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --no-build) SKIP_BUILD=1 ;;
    --hdc-dir)
      need_value "$@"
      HDC_DIR_ARG="$2"
      shift
      ;;
    -h|--help) print_usage; exit 0 ;;
    -*) fail "未知参数：$1（使用 --help 查看用法）" ;;
    *) TARGET_DIR="$1" ;;
  esac
  shift
done

command -v npm >/dev/null 2>&1 || fail "未找到 npm"
command -v node >/dev/null 2>&1 || fail "未找到 node"
[ -d "$ELECTRON_APP" ] || fail "未找到 Electron 运行时：$ELECTRON_APP（请先在 desktop/ 执行 npm ci）"

PYTHON_BIN="$(command -v python3 || true)"
[ -n "$PYTHON_BIN" ] || fail "未找到 python3"
"$PYTHON_BIN" -c 'import PIL' >/dev/null 2>&1 || fail "python3 ($PYTHON_BIN) 缺少 Pillow，sidecar 无法读取媒体"

cd "$DESKTOP_DIR"

if [ "$SKIP_BUILD" -eq 0 ]; then
  echo "==> 构建渲染层与 Electron 主进程"
  npm run build
fi

[ -f "$DIST_DIR/index.html" ] || fail "缺少 dist/index.html"
[ -f "$DIST_ELECTRON_DIR/electron/main.js" ] || fail "缺少 dist-electron/electron/main.js"
[ -f "$DIST_ELECTRON_DIR/electron/mcp-server.js" ] || fail "缺少 MCP 运行时，请重新 npm run build"
[ -f "$DIST_ELECTRON_DIR/electron/mcp-licenses.txt" ] || fail "缺少 MCP 依赖许可证，请重新 npm run build"

# 与 package_windows_app.sh 相同的门禁：--no-build 复用现有产物时，dist 不能比
# 源码旧，否则会把旧渲染层/主进程静默打进包（2026-11-04 的 Windows 旧包事故）。
if [ "$SKIP_BUILD" -eq 1 ]; then
  STALE_RENDERER="$(find "$DESKTOP_DIR/src" -type f -newer "$DIST_DIR/index.html" -print -quit 2>/dev/null || true)"
  STALE_MAIN="$(find "$DESKTOP_DIR/src/electron" "$DESKTOP_DIR/src/shared" -type f -newer "$DIST_ELECTRON_DIR/electron/main.js" -print -quit 2>/dev/null || true)"
  if [ -n "$STALE_RENDERER" ] || [ -n "$STALE_MAIN" ]; then
    fail "--no-build 检测到源码比现有 dist 新（${STALE_RENDERER:-$STALE_MAIN}）。请先执行 npm run build，或去掉 --no-build 重新构建后再打包。"
  fi
fi

VERSION="$(node -p "require('./package.json').version")"
echo "==> 组装 ${APP_NAME}.app（版本 ${VERSION}）"
rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR"

echo "==> 编译 iPhone USB 投屏采集 helper"
bash "$DESKTOP_DIR/scripts/build_ios_capture.sh" "$BUILD_DIR/native"
bash "$DESKTOP_DIR/scripts/build_ios_hid.sh" "$BUILD_DIR/native"
bash "$DESKTOP_DIR/scripts/build_macos_trackpad.sh" "$BUILD_DIR/native"
echo "==> 编译屏幕文字识别 helper"
bash "$DESKTOP_DIR/scripts/build_ocr_helper.sh" "$BUILD_DIR/native"

ditto "$ELECTRON_APP" "$APP_BUNDLE"

APP_RES="$APP_BUNDLE/Contents/Resources"
APP_DIR="$APP_RES/app"
INFO_PLIST="$APP_BUNDLE/Contents/Info.plist"
rm -f "$APP_RES/default_app.asar"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR"

ditto "$DESKTOP_DIR/dist" "$APP_DIR/dist"
ditto "$DESKTOP_DIR/dist-electron" "$APP_DIR/dist-electron"
ditto "$DESKTOP_DIR/python" "$APP_DIR/python"
# 预设自动化脚本目录：控制台从 examples/automation 列出并启动脚本，安装版不依赖仓库路径。
mkdir -p "$APP_DIR/examples/automation"
ditto "$REPO_ROOT/examples/automation" "$APP_DIR/examples/automation"
find "$APP_DIR/examples/automation" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$APP_DIR/examples/automation" \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true
for example_file in pdd_goods_ocr_search.py pdd_goods_ocr_search.config.json pdd_multilang_history_visit.py; do
  [ -s "$APP_DIR/examples/automation/$example_file" ] || fail "应用包缺少预设脚本：examples/automation/$example_file"
done
ditto "$BUILD_DIR/native" "$APP_DIR/native"
[ -x "$APP_DIR/native/pmd-ocr" ] || fail "应用包缺少 OCR helper：$APP_DIR/native/pmd-ocr"
ditto "$DESKTOP_DIR/coredevice_helper" "$APP_DIR/coredevice_helper"
mkdir -p "$APP_DIR/coredevice_helper/source-tools"
cp "$DESKTOP_DIR/scripts/prepare_coredevice_runtime.py" "$APP_DIR/coredevice_helper/source-tools/prepare_coredevice_runtime.py"
COREDEVICE_BUNDLE="${PMD_COREDEVICE_BUNDLE:-$DESKTOP_DIR/artifacts/coredevice-runtime}"
if [ -f "$COREDEVICE_BUNDLE/manifest.json" ]; then
  echo "==> 内置独立 iPhone USB 控制运行时与对应源码"
  "$PYTHON_BIN" - "$COREDEVICE_BUNDLE/manifest.json" <<'PY'
import json, platform, sys
from pathlib import Path
m = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if (m.get("pymobiledevice3") != "11.52.1" or m.get("python") != f"{sys.version_info.major}.{sys.version_info.minor}"
        or m.get("platform") != sys.platform or m.get("arch") != platform.machine()):
    raise SystemExit("CoreDevice 运行时版本/架构与打包 Python 不匹配，请重新准备。")
for item in m.get("correspondingSources", []):
    import hashlib
    source = Path(sys.argv[1]).parent / "sources" / item["file"]
    if not source.is_file() or source.stat().st_size != item["size"] or hashlib.file_digest(source.open("rb"), "sha256").hexdigest() != item["sha256"]:
        raise SystemExit("CoreDevice 对应源码缺失或哈希不一致。")
if len(m.get("correspondingSources", [])) < 9:
    raise SystemExit("CoreDevice 对应源码清单不完整。")
PY
  ditto "$COREDEVICE_BUNDLE" "$APP_DIR/native/coredevice-runtime"
else
  echo "    未准备 CoreDevice 可选运行时：仍可投屏及使用蓝牙后备控制。详见 docs/ios-coredevice-control.md。"
fi
"$PYTHON_BIN" "$DESKTOP_DIR/scripts/prepare_android_video.py" "$APP_DIR/native"
# 清掉源码树里可能带进来的 Python 缓存；打包结束前还会对整包再断言一次 0。
find "$APP_BUNDLE" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$APP_BUNDLE" \( -name '*.pyc' -o -name '*.pyo' \) -delete 2>/dev/null || true
assert_no_pyc "$APP_BUNDLE"

cat > "$APP_DIR/package.json" <<EOF
{
  "name": "phone-media-desktop-ts",
  "productName": "$APP_NAME",
  "version": "$VERSION",
  "private": true,
  "main": "dist-electron/electron/main.js"
}
EOF

# sidecar 的 REPO_ROOT = Resources，Provider 文件放在这里才能 import app。
for provider_file in app.py adb_shell_v2.py afc_backend.py automation_backend.py memory_diagnostics.py wpd_backend.py; do
  [ -f "$REPO_ROOT/$provider_file" ] || fail "缺少 Provider 文件：$provider_file"
  cp "$REPO_ROOT/$provider_file" "$APP_RES/$provider_file"
done

echo "==> 内置鸿蒙 HDC"
HDC_SOURCE_DIR="${HDC_DIR_ARG:-${PHONE_MEDIA_HDC_DIR:-}}"
if [ -z "$HDC_SOURCE_DIR" ]; then
  for candidate in \
    "/Applications/DevEco-Studio.app/Contents/sdk/default/openharmony/toolchains" \
    "/Volumes/ExtSSD/Applications/DevEco-Studio.app/Contents/sdk/default/openharmony/toolchains"; do
    if [ -x "$candidate/hdc" ]; then
      HDC_SOURCE_DIR="$candidate"
      break
    fi
  done
fi
[ -n "$HDC_SOURCE_DIR" ] || fail "未找到 hdc。请用 --hdc-dir 或 PHONE_MEDIA_HDC_DIR 指定 DevEco Studio / HarmonyOS SDK 的 toolchains 目录（其中应包含 hdc 与 libusb_shared.dylib）。"
[ -x "$HDC_SOURCE_DIR/hdc" ] || fail "目录里没有可执行的 hdc：$HDC_SOURCE_DIR"
mkdir -p "$APP_RES/hdc"
cp "$HDC_SOURCE_DIR/hdc" "$APP_RES/hdc/hdc"
chmod 755 "$APP_RES/hdc/hdc"
if otool -L "$HDC_SOURCE_DIR/hdc" 2>/dev/null | grep -q 'libusb_shared\.dylib'; then
  [ -f "$HDC_SOURCE_DIR/libusb_shared.dylib" ] || fail "hdc 依赖 libusb_shared.dylib，但目录里没有：$HDC_SOURCE_DIR"
  cp "$HDC_SOURCE_DIR/libusb_shared.dylib" "$APP_RES/hdc/libusb_shared.dylib"
  chmod 755 "$APP_RES/hdc/libusb_shared.dylib"
fi
if [ -f "$HDC_SOURCE_DIR/NOTICE.txt" ]; then
  cp "$HDC_SOURCE_DIR/NOTICE.txt" "$APP_RES/hdc/NOTICE.txt"
  # cp 会保留源文件权限，SDK 里的 NOTICE.txt 常带可执行位，进包后统一成 644。
  chmod 644 "$APP_RES/hdc/NOTICE.txt"
fi
HDC_ARCHS="$(lipo -archs "$APP_RES/hdc/hdc" 2>/dev/null || true)"
HOST_ARCH="$(uname -m)"
case " $HDC_ARCHS " in
  *" $HOST_ARCH "*) ;;
  *) echo "    警告：hdc 架构（${HDC_ARCHS:-未知}）与本机 $HOST_ARCH 不一致，可能无法运行" ;;
esac
echo "    已内置 hdc：$APP_RES/hdc/hdc"

echo "==> 写入 runtime.json（Python 与工具目录）"
"$PYTHON_BIN" - "$APP_DIR" <<'PY'
import json
import os
import shutil
import sys

app_dir = sys.argv[1]
directories = []
for command in ("adb", "idevice_id", "hdc", "ffmpeg", "ffplay"):
    found = shutil.which(command)
    if found:
        # 保留 PATH 中稳定的入口目录，不要 realpath 到 Homebrew Cellar 的
        # 具体版本；brew 升级会删掉旧版本及其依赖，导致应用加载失败。
        directory = os.path.dirname(os.path.abspath(found))
        if directory not in directories:
            directories.append(directory)
for fallback in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"):
    if os.path.isdir(fallback) and fallback not in directories:
        directories.append(fallback)
config = {"pythonPath": os.path.realpath(sys.executable), "pathDirs": directories}
with open(os.path.join(app_dir, "runtime.json"), "w", encoding="utf-8") as handle:
    json.dump(config, handle, ensure_ascii=False, indent=2)
    handle.write("\n")
print("    python:", config["pythonPath"])
print("    PATH 目录数:", len(directories))
PY

echo "==> 生成应用图标"
ICON_SOURCE="$REPO_ROOT/assets/app-icon.png"
if [ -f "$ICON_SOURCE" ]; then
  # iconutil 在本机外置 APFS 卷（/Volumes/ExtSSD）上会报 "Failed to generate
  # ICNS."，但在系统卷临时目录正常；因此 iconset 与 icns 都先放在 TMPDIR，
  # 生成后只把最终文件复制进应用包。
  ICON_WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/pmd-icon.XXXXXX")"
  ICONSET="$ICON_WORK_DIR/AppIcon.iconset"
  mkdir -p "$ICONSET"
  for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$ICON_SOURCE" --out "$ICONSET/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z "$double" "$double" "$ICON_SOURCE" --out "$ICONSET/icon_${size}x${size}@2x.png" >/dev/null
  done
  if (cd "$ICON_WORK_DIR" && iconutil -c icns AppIcon.iconset -o AppIcon.icns); then
    cp "$ICON_WORK_DIR/AppIcon.icns" "$APP_RES/AppIcon.icns"
  else
    echo "    警告：生成 .icns 失败，使用 Electron 默认图标"
  fi
  rm -rf "$ICON_WORK_DIR"
else
  echo "    警告：未找到 assets/app-icon.png，跳过图标"
fi

echo "==> 写入 Info.plist"
plutil -replace CFBundleName -string "$APP_NAME" "$INFO_PLIST"
plutil -replace CFBundleDisplayName -string "$APP_NAME" "$INFO_PLIST"
plutil -replace CFBundleIdentifier -string "local.phone-media-desktop.ts" "$INFO_PLIST"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$INFO_PLIST"
plutil -replace CFBundleVersion -string "$VERSION" "$INFO_PLIST"
# .apk / .hap「打开方式」：声明 Viewer 角色与 Alternate 排名，只作为可选的打开方式，
# 不抢系统默认处理程序；主进程通过 app.on("open-file") 接收路径。
# 注意：鸿蒙 .app 不在 macOS 注册，因为 .app 与系统应用程序包 com.apple.application-bundle
# 冲突；macOS 用户可直接把鸿蒙 .app 文件拖入应用窗口安装。
/usr/libexec/PlistBuddy -c "Delete :CFBundleDocumentTypes" "$INFO_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes array" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0 dict" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeName string APK 安装包" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeRole string Viewer" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:LSHandlerRank string Alternate" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions array" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:0:CFBundleTypeExtensions:0 string apk" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1 dict" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1:CFBundleTypeName string HarmonyOS HAP 安装包" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1:CFBundleTypeRole string Viewer" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1:LSHandlerRank string Alternate" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1:CFBundleTypeExtensions array" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Add :CFBundleDocumentTypes:1:CFBundleTypeExtensions:0 string hap" "$INFO_PLIST"
# 采集 iPhone 屏幕会被 TCC 归到相机服务；没有用途说明时系统会直接拒绝。
/usr/libexec/PlistBuddy -c "Delete :NSCameraUsageDescription" "$INFO_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSCameraUsageDescription string 用于通过 USB 采集 iPhone 屏幕进行投屏显示（只读，不上传）。" "$INFO_PLIST"
# 同一 muxed 采集设备也提供手机声音；macOS 可能按麦克风/音频采集服务弹权限。
/usr/libexec/PlistBuddy -c "Delete :NSMicrophoneUsageDescription" "$INFO_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSMicrophoneUsageDescription string 用于采集 iPhone 投屏时的手机声音并在本机播放（不上传）。" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSAudioCaptureUsageDescription" "$INFO_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSAudioCaptureUsageDescription string 用于采集 iPhone 投屏时的手机声音并在本机播放（不上传）。" "$INFO_PLIST"
/usr/libexec/PlistBuddy -c "Delete :NSBluetoothAlwaysUsageDescription" "$INFO_PLIST" >/dev/null 2>&1 || true
/usr/libexec/PlistBuddy -c "Add :NSBluetoothAlwaysUsageDescription string 用于通过蓝牙向当前选中的 iPhone 发送鼠标点击与滑动，不上传手机数据。" "$INFO_PLIST"
if [ -f "$APP_RES/AppIcon.icns" ]; then
  plutil -replace CFBundleIconFile -string "AppIcon" "$INFO_PLIST"
fi

echo "==> ad-hoc 签名"
if command -v codesign >/dev/null 2>&1; then
  ENTITLEMENTS="$DESKTOP_DIR/native/macos/pmd.entitlements"
  codesign --force --deep --sign - --entitlements "$ENTITLEMENTS" "$APP_BUNDLE" >/dev/null 2>&1 || echo "    警告：ad-hoc 签名失败，仍可尝试直接运行"
  codesign --verify --deep --strict "$APP_BUNDLE" >/dev/null 2>&1 && echo "    签名校验通过" || echo "    警告：签名校验未通过"
else
  echo "    警告：未找到 codesign，跳过签名"
fi

# 打包后（签名完成）再断言一次：交付物里不能有任何 .pyc/__pycache__。
assert_no_pyc "$APP_BUNDLE"
echo "    已确认应用包内无 Python 缓存（.pyc 0 个）"

BUNDLE_SIZE="$(du -sh "$APP_BUNDLE" | awk '{print $1}')"
echo "==> 完成：${APP_BUNDLE}（${BUNDLE_SIZE}）"
echo "    启动：open \"${APP_BUNDLE}\""
echo "    自检：\"${APP_BUNDLE}/Contents/MacOS/Electron\" --self-check --no-sandbox"

if [ -n "$TARGET_DIR" ]; then
  echo "==> 安装到 $TARGET_DIR"
  mkdir -p "$TARGET_DIR"
  INSTALLED_APP="$TARGET_DIR/$APP_NAME.app"
  rm -rf "$INSTALLED_APP"
  ditto "$APP_BUNDLE" "$INSTALLED_APP"
  # 让 LaunchServices 立即登记 .apk「打开方式」；不刷新时新包可能要等系统下次扫描。
  LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
  if [ -x "$LSREGISTER" ]; then
    "$LSREGISTER" -f "$INSTALLED_APP" >/dev/null 2>&1 || echo "    警告：LaunchServices 登记失败，可在「打开方式」中手动选择 Phone Media"
  fi
  echo "==> 已安装：$INSTALLED_APP"
fi
