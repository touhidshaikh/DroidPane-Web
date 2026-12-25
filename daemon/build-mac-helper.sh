#!/bin/bash
# Compiles droidpane-mac-helper next to this script, for Apple silicon and Intel.
# Needs Apple's command line tools:  xcode-select --install
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
OUT="${1:-droidpane-mac-helper}"
clang -O2 -Wall -Wextra -Wno-unused-parameter -fobjc-arc -mmacosx-version-min=13.0 -arch arm64 -arch x86_64 \
  -o "$OUT" mac_helper.m -framework AppKit -framework CoreMedia -framework CoreVideo -framework Foundation \
  -framework ScreenCaptureKit -framework VideoToolbox
echo "built $OUT"
