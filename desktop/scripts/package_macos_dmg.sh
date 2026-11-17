#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
VERSION="$(node -p "require('./package.json').version")"
APP="$ROOT/build/Phone Media.app"
OUT_DIR="${1:-$ROOT/build}"
DMG="$OUT_DIR/Phone-Media-$VERSION-arm64.dmg"
MOUNT_POINT="$(mktemp -d)"
STAGE_DIR="$(mktemp -d)"

cleanup() {
  hdiutil detach "$MOUNT_POINT" -quiet >/dev/null 2>&1 || true
  rm -rf "$MOUNT_POINT" "$STAGE_DIR"
}
trap cleanup EXIT

if [[ ! -d "$APP" ]]; then
  echo "缺少 ${APP}，请先运行 scripts/package_macos_app.sh" >&2
  exit 1
fi
mkdir -p "$OUT_DIR"
rm -f "$DMG"

echo "==> 制作 macOS dmg（版本 ${VERSION}）"
ditto "$APP" "$STAGE_DIR/Phone Media.app"
ln -s /Applications "$STAGE_DIR/Applications"
hdiutil create \
  -volname "Phone Media" \
  -srcfolder "$STAGE_DIR" \
  -ov -format UDZO -fs HFS+ \
  "$DMG" >/dev/null

hdiutil verify "$DMG" >/dev/null
hdiutil attach "$DMG" -nobrowse -readonly -mountpoint "$MOUNT_POINT" >/dev/null
DMG_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$MOUNT_POINT/Phone Media.app/Contents/Info.plist")"
if [[ "$DMG_VERSION" != "$VERSION" ]]; then
  echo "dmg 内应用版本 $DMG_VERSION 与 $VERSION 不一致" >&2
  exit 1
fi
hdiutil detach "$MOUNT_POINT" -quiet
SIZE="$(stat -f%z "$DMG")"
SHA="$(shasum -a 256 "$DMG" | awk '{print $1}')"
printf '%s  %s\n' "$SHA" "$(basename "$DMG")" > "$DMG.sha256"
echo "==> 完成：$DMG"
echo "    大小：$SIZE"
echo "    sha256：$SHA"
echo "    dmg 内版本：$DMG_VERSION"
