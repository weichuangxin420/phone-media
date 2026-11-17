#!/usr/bin/env bash
# Node-API 8 稳定 ABI，仅在 Electron 主进程过滤本应用的 NSEvent 惯性滚轮。
set -euo pipefail
DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${1:-$DESKTOP_DIR/build/native}"
NODE_PREFIX="$(node -p 'require("path").dirname(require("path").dirname(require("fs").realpathSync(process.execPath)))')"
NODE_VERSION="$(node -p 'process.versions.node')"
NODE_HEADERS_DIR="${PMD_NODE_HEADERS_DIR:-}"
if [ -z "$NODE_HEADERS_DIR" ]; then
  for candidate in "$NODE_PREFIX/include/node" "$HOME/Library/Caches/node-gyp/$NODE_VERSION/include/node" "$HOME/.cache/node-gyp/$NODE_VERSION/include/node"; do
    if [ -f "$candidate/node_api.h" ]; then NODE_HEADERS_DIR="$candidate"; break; fi
  done
fi
if [ ! -f "$NODE_HEADERS_DIR/node_api.h" ]; then
  echo '缺少 Node-API 头文件：安装当前 Node 的开发头文件，或用 PMD_NODE_HEADERS_DIR 指定 include/node。' >&2
  exit 1
fi
mkdir -p "$OUT_DIR"
/usr/bin/clang -O2 -fobjc-arc -fblocks -DNAPI_VERSION=8 -bundle -undefined dynamic_lookup \
  -I "$NODE_HEADERS_DIR" -framework AppKit \
  "$DESKTOP_DIR/native/macos/pmd_trackpad_filter.m" -o "$OUT_DIR/pmd-trackpad-filter.node"
codesign --force --sign - "$OUT_DIR/pmd-trackpad-filter.node" >/dev/null
codesign --verify --strict "$OUT_DIR/pmd-trackpad-filter.node"
echo "==> 已生成 $OUT_DIR/pmd-trackpad-filter.node"
