#!/usr/bin/env bash
# 编译常驻 Android 媒体 helper（D8 生成 dex，输出 android-media-helper.jar）。
# 只在更新 helper 源码时运行；正常打包直接使用已提交并校验 SHA-256 的 JAR。
# 用法：bash desktop/scripts/build_android_media_helper.sh [输出文件]
# 依赖：JDK 的 javac/java，以及 R8/D8（用 PMD_D8_JAR 指定，或放到
#       desktop/artifacts/toolchains/r8-9.6.3/r8.jar，或 /tmp/pmd-r8/r8.jar）。
set -euo pipefail

DESKTOP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE_DIR="$DESKTOP_DIR/native/android-media-helper"
OUT="${1:-$DESKTOP_DIR/native/android-media-helper.jar}"
OUT_DIR="$(cd "$(dirname "$OUT")" && pwd)"
OUT="$OUT_DIR/$(basename "$OUT")"

JAVAC="${JAVAC:-$(command -v javac || true)}"
JAVA="${JAVA:-$(command -v java || true)}"
[ -n "$JAVAC" ] && [ -x "$JAVAC" ] || { echo "未找到 javac（需要 JDK 17+）" >&2; exit 1; }
[ -n "$JAVA" ] && [ -x "$JAVA" ] || { echo "未找到 java" >&2; exit 1; }

R8_JAR="${PMD_D8_JAR:-}"
if [ -z "$R8_JAR" ]; then
  for candidate in \
    "$DESKTOP_DIR/artifacts/toolchains/r8-9.6.3/r8.jar" \
    "/tmp/pmd-r8/r8.jar"; do
    if [ -f "$candidate" ]; then R8_JAR="$candidate"; break; fi
  done
fi
[ -n "$R8_JAR" ] && [ -f "$R8_JAR" ] || { echo "未找到 D8/R8 JAR，请设置 PMD_D8_JAR" >&2; exit 1; }

TMP="$(mktemp -d "${TMPDIR:-/tmp}/pmd-android-helper.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/classes" "$TMP/dex" "$TMP/stubjar" "$OUT_DIR"

SOURCES=()
while IFS= read -r source; do SOURCES+=("$source"); done < <(find "$SOURCE_DIR/src" "$SOURCE_DIR/stubs" -name '*.java' -print | sort)
"$JAVAC" -source 8 -target 8 -Xlint:-options -d "$TMP/classes" "${SOURCES[@]}"
(cd "$TMP/classes" && jar cf "$TMP/stubjar/android-stubs.jar" android)
CLASSES=()
while IFS= read -r class_file; do CLASSES+=("$class_file"); done < <(find "$TMP/classes/com" -name '*.class' -print | sort)
"$JAVA" -cp "$R8_JAR" com.android.tools.r8.D8 \
  --min-api 31 --lib "$TMP/stubjar/android-stubs.jar" --output "$TMP/dex" "${CLASSES[@]}"
touch -t 202001010000 "$TMP/dex/classes.dex"
(cd "$TMP/dex" && zip -q -X -j "$TMP/android-media-helper.jar" classes.dex)
cp "$TMP/android-media-helper.jar" "$OUT"
echo "==> 已生成 $OUT"
if command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "$OUT"
elif command -v sha256sum >/dev/null 2>&1; then
  sha256sum "$OUT"
fi