#!/usr/bin/env bash
# 编译 iPhone USB 投屏的原生采集 helper，并 ad-hoc 签名。
# 用法：bash scripts/build_ios_capture.sh [输出目录]
# 默认输出 desktop/native/；打包脚本会显式传入 build/native。
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$DESKTOP_DIR/native/macos/pmd_ios_capture.swift"
ENTITLEMENTS="$DESKTOP_DIR/native/macos/pmd.entitlements"
OUT_DIR="${1:-$DESKTOP_DIR/native}"

[ -f "$SOURCE" ] || { echo "缺少 $SOURCE" >&2; exit 1; }
[ -f "$ENTITLEMENTS" ] || { echo "缺少 $ENTITLEMENTS" >&2; exit 1; }
# 优先使用 PATH 里的 /usr/bin/swiftc。部分机器 xcrun 指向的 Xcode
# toolchain 与当前 macOS SDK 版本不匹配，会报 “unable to load standard library”。
SWIFTC="$(command -v swiftc || true)"
if [ -z "$SWIFTC" ]; then
  command -v xcrun >/dev/null 2>&1 || { echo "未找到 swiftc（需要 Xcode Command Line Tools）" >&2; exit 1; }
  SWIFTC="$(xcrun --find swiftc 2>/dev/null || true)"
fi
[ -n "$SWIFTC" ] || { echo "未找到 swiftc（需要 Xcode Command Line Tools）" >&2; exit 1; }

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/pmd-ios-capture"
"$SWIFTC" -O -swift-version 5 -o "$OUT" "$SOURCE"
codesign --force --sign - --entitlements "$ENTITLEMENTS" "$OUT" >/dev/null
codesign --verify --strict "$OUT"
echo "==> 已生成 $OUT"
