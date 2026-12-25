#!/usr/bin/env bash
# Build dist/droidpane_<version>_all.deb  (needs dpkg-deb; run from anywhere)
#   packaging/linux/build-deb.sh [version]      default: the VERSION file
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${1:-$(tr -d '[:space:]' < "$ROOT/VERSION")}"
DEBVER="${VERSION/-/~}"                       # 0.3.0-rc1 -> 0.3.0~rc1 (sorts before 0.3.0)
STAGE="$ROOT/stage/deb"
OUT="$ROOT/dist"

find "$STAGE" -depth -delete 2>/dev/null || true
mkdir -p "$STAGE" "$OUT"

bash "$ROOT/packaging/linux/install.sh" --prefix /usr --destdir "$STAGE" \
  --udev-dir /usr/lib/udev/rules.d --no-bridge --no-reload

# Debian wants the copyright file in the doc directory.
install -m 0644 "$ROOT/LICENSE" "$STAGE/usr/share/doc/droidpane/copyright"
rm -f "$STAGE/usr/share/doc/droidpane/LICENSE"

mkdir -p "$STAGE/DEBIAN"
SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<CTRL
Package: droidpane
Version: $DEBVER
Architecture: all
Section: utils
Priority: optional
Maintainer: DroidPane maintainers <noreply@users.noreply.github.com>
Installed-Size: $SIZE
Depends: python3 (>= 3.8), python3-pyqt5, ffmpeg, openssl, pkexec | policykit-1
Recommends: python3-qrcode, adb, xclip, pulseaudio-utils, x11-xserver-utils, gcc, libevdi-dev
Suggests: evdi-dkms, wl-clipboard, wlr-randr
Description: Use an Android tablet as a touch and pen extra display
 DroidPane turns an Android tablet into an extended monitor for a Linux PC over
 USB or Wi-Fi. Video, audio and input travel over one TLS connection; tablets
 are paired with a QR code and the PC's certificate is pinned.
 .
 Extended-display mode needs the EVDI kernel module (evdi-dkms). Loading it at
 boot is a manual step that this package does not perform; see the README.
CTRL

cat > "$STAGE/DEBIAN/postinst" <<'POST'
#!/bin/sh
set -e
if [ "$1" = configure ]; then
  if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload 2>/dev/null || true
    udevadm trigger --subsystem-match=misc --sysname-match=uinput 2>/dev/null || true
  fi
  # The EVDI helper links against this machine's libevdi, so it is compiled here if possible.
  if command -v gcc >/dev/null 2>&1 && [ -f /usr/include/evdi_lib.h ]; then
    (cd /usr/lib/droidpane && bash ./build-evdi-bridge.sh) \
      || echo "droidpane: evdi-bridge did not build; run /usr/lib/droidpane/build-evdi-bridge.sh as root later."
  else
    echo "droidpane: evdi-bridge not built. For extended-display mode: apt install gcc libevdi-dev evdi-dkms,"
    echo "           then run /usr/lib/droidpane/build-evdi-bridge.sh as root (or just start DroidPane once)."
  fi
fi
exit 0
POST

cat > "$STAGE/DEBIAN/postrm" <<'POSTRM'
#!/bin/sh
set -e
case "$1" in
  remove|purge)
    rm -f /usr/lib/droidpane/evdi-bridge
    rm -rf /usr/lib/droidpane/__pycache__
    rmdir /usr/lib/droidpane/assets /usr/lib/droidpane 2>/dev/null || true
    if command -v udevadm >/dev/null 2>&1; then udevadm control --reload 2>/dev/null || true; fi
    ;;
esac
exit 0
POSTRM
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/postrm"

( cd "$STAGE" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums )

dpkg-deb --root-owner-group --build "$STAGE" "$OUT/droidpane_${DEBVER}_all.deb" >/dev/null
echo "built $OUT/droidpane_${DEBVER}_all.deb"
