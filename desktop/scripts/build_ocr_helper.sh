#!/usr/bin/env bash
# 编译 macOS 屏幕文字识别 helper（Apple Vision），并 ad-hoc 签名。
# 用法：bash desktop/scripts/build_ocr_helper.sh [输出目录]
# 默认输出 desktop/native/；打包脚本会显式传入 build/native。
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="$DESKTOP_DIR/native/macos/pmd_ocr.swift"
OUT_DIR="${1:-$DESKTOP_DIR/native}"

[ -f "$SOURCE" ] || { echo "缺少 $SOURCE" >&2; exit 1; }
SWIFTC="$(command -v swiftc || true)"
if [ -z "$SWIFTC" ]; then
  command -v xcrun >/dev/null 2>&1 || { echo "未找到 swiftc（需要 Xcode Command Line Tools）" >&2; exit 1; }
  SWIFTC="$(xcrun --find swiftc 2>/dev/null || true)"
fi
[ -n "$SWIFTC" ] || { echo "未找到 swiftc（需要 Xcode Command Line Tools）" >&2; exit 1; }

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/pmd-ocr"
"$SWIFTC" -O -swift-version 5 -framework Vision -framework ImageIO -framework CoreGraphics -o "$OUT" "$SOURCE"
codesign --force --sign - "$OUT" >/dev/null
codesign --verify --strict "$OUT"
chmod 755 "$OUT"
echo "==> 已生成 $OUT"