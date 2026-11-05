#!/usr/bin/env bash
# 编译本机 Classic Bluetooth HID 输入 helper；仅使用系统框架。
set -euo pipefail
DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${1:-$DESKTOP_DIR/build/native}"
mkdir -p "$OUT_DIR"
/usr/bin/clang -O2 -fobjc-arc -fmodules \
  -framework Foundation -framework IOBluetooth -framework CoreBluetooth \
  "$DESKTOP_DIR/native/macos/pmd_ios_hid.m" -o "$OUT_DIR/pmd-ios-hid"
cp "$DESKTOP_DIR/native/macos/pmd_hid_service.plist" "$OUT_DIR/pmd_hid_service.plist"
codesign --force --sign - --entitlements "$DESKTOP_DIR/native/macos/pmd.entitlements" "$OUT_DIR/pmd-ios-hid" >/dev/null
codesign --verify --strict "$OUT_DIR/pmd-ios-hid"
echo "==> 已生成 $OUT_DIR/pmd-ios-hid"
