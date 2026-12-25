#!/bin/bash
# Builds dist/DroidPane-<version>-macos-<arm64|intel>.dmg for the kind of Mac it runs on.
#   pip3 install -r packaging/macos/requirements.txt pyinstaller
#   bash packaging/macos/build.sh
# Needs Apple's command line tools (xcode-select --install).
#
# Optional, for a DMG that opens without a warning on other Macs (needs a paid Apple Developer account):
#   MACOS_SIGN_IDENTITY="Developer ID Application: Name (TEAMID)"
#   MACOS_NOTARY_PROFILE=name     made once with: xcrun notarytool store-credentials name
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
VERSION="$(tr -d '[:space:]' < VERSION)"
case "$(uname -m)" in arm64) ARCH=arm64 ;; *) ARCH=intel ;; esac
STAGE=stage/macos
DMG="dist/DroidPane-$VERSION-macos-$ARCH.dmg"
mkdir -p dist "$STAGE"

bash daemon/build-mac-helper.sh
python3 -m PyInstaller --noconfirm --clean --distpath "$STAGE" --workpath stage/pyinstaller packaging/macos/droidpane.spec
APP="$STAGE/DroidPane.app"
codesign --verify --deep --strict "$APP"
"$APP/Contents/MacOS/droidpane-daemon" --help > /dev/null

ROOT="$STAGE/dmg"
[ -d "$ROOT" ] && find "$ROOT" -delete
mkdir -p "$ROOT"
ditto "$APP" "$ROOT/DroidPane.app"
ln -s /Applications "$ROOT/Applications"
cp LICENSE "$ROOT/LICENSE.txt"
for try in 1 2 3; do  # "Resource busy" happens now and then
  hdiutil create -volname DroidPane -srcfolder "$ROOT" -ov -format UDZO "$DMG" && break
  [ "$try" = 3 ] && exit 1
  sleep 5
done
if [ -n "${MACOS_SIGN_IDENTITY:-}" ]; then
  codesign --sign "$MACOS_SIGN_IDENTITY" --timestamp "$DMG"
  if [ -n "${MACOS_NOTARY_PROFILE:-}" ]; then
    xcrun notarytool submit "$DMG" --keychain-profile "$MACOS_NOTARY_PROFILE" --wait
    xcrun stapler staple "$DMG"
  fi
fi
ls -l dist
