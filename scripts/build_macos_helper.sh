#!/bin/zsh
set -euo pipefail

project_dir="${0:A:h:h}"
mkdir -p "$project_dir/bin"

xcrun swiftc \
  -swift-version 5 \
  -O \
  -framework ImageCaptureCore \
  "$project_dir/native/macos/IPhoneMediaHelper.swift" \
  -o "$project_dir/bin/iphone-media-helper"

echo "Built: $project_dir/bin/iphone-media-helper"
