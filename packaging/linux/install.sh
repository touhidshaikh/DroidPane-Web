#!/usr/bin/env bash
# DroidPane host installer.
#
#   sudo ./install.sh                  install to /usr/local
#   sudo ./install.sh --deps           also install dependencies with apt
#   ./install.sh --prefix ~/.local     per-user install (no root; no udev rule)
#   sudo ./install.sh --uninstall      remove it again
#
# It never edits boot settings (GRUB, Xorg, initramfs). Loading the EVDI driver at boot is a
# separate, manual step that is printed at the end.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Works from a git checkout (packaging/linux/) and from the release tarball (top level).
if [ -d "$SRC/../../daemon" ]; then ROOT="$(cd "$SRC/../.." && pwd)"; else ROOT="$SRC"; fi
TPL="$ROOT/packaging/linux"

PREFIX="/usr/local"
DESTDIR="${DESTDIR:-}"
UDEV_DIR=""
DO_DEPS=0
DO_BRIDGE=1
DO_RELOAD=1
UNINSTALL=0

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)    PREFIX="$2"; shift 2 ;;
    --destdir)   DESTDIR="$2"; shift 2 ;;
    --udev-dir)  UDEV_DIR="$2"; shift 2 ;;
    --deps)      DO_DEPS=1; shift ;;
    --no-bridge) DO_BRIDGE=0; shift ;;
    --no-reload) DO_RELOAD=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help)   usage 0 ;;
    *) echo "unknown option: $1" >&2; usage 1 ;;
  esac
done

BINDIR="$PREFIX/bin"
LIBDIR="$PREFIX/lib/droidpane"
SHAREDIR="$PREFIX/share"
DOCDIR="$SHAREDIR/doc/droidpane"
APPDIR="$SHAREDIR/applications"
ICONDIR="$SHAREDIR/icons/hicolor/256x256/apps"
[ -n "$UDEV_DIR" ] || UDEV_DIR="/etc/udev/rules.d"
RULE="$UDEV_DIR/99-droidpane-uinput.rules"
D="$DESTDIR"

LAUNCHERS="droidpane:droidpane_gui.py droidpane-daemon:droidpane_daemon.py"
PY_FILES="droidpane_gui.py droidpane_daemon.py host_linux.py security.py desktop.py encoder.py streaming.py uinput_dev.py xtest_input.py make_edid.py"

# The udev rule is system-wide, so it is only installed when the target is writable for it.
install_udev=1
if [ -z "$D" ] && [ "$(id -u)" -ne 0 ]; then install_udev=0; fi

if [ "$UNINSTALL" -eq 1 ]; then
  echo "Removing DroidPane from $PREFIX ..."
  for l in $LAUNCHERS; do rm -f "$D$BINDIR/${l%%:*}"; done
  rm -f "$D$BINDIR/droidpane-usb" "$D$APPDIR/droidpane.desktop" "$D$ICONDIR/droidpane.png"
  case "$LIBDIR" in */lib/droidpane) [ -d "$D$LIBDIR" ] && find "$D$LIBDIR" -depth -delete ;; esac
  case "$DOCDIR" in */doc/droidpane) [ -d "$D$DOCDIR" ] && find "$D$DOCDIR" -depth -delete ;; esac
  if [ "$install_udev" -eq 1 ]; then rm -f "$D$RULE"; fi
  echo "Done. Your certificate and paired tablets in ~/.config/droidpane were left alone."
  exit 0
fi

if [ "$DO_DEPS" -eq 1 ]; then
  if command -v apt-get >/dev/null 2>&1; then
    apt-get install -y python3 python3-pyqt5 python3-qrcode ffmpeg openssl adb xclip \
      pulseaudio-utils x11-xserver-utils pkexec gcc libevdi-dev evdi-dkms \
      || echo "Some packages could not be installed; see the apt output above."
  else
    echo "--deps only knows apt. Install these yourself: python3, PyQt5, qrcode, ffmpeg," >&2
    echo "openssl, adb, xclip or wl-clipboard, pactl, xrandr, polkit (pkexec), gcc, libevdi." >&2
  fi
fi

echo "Installing DroidPane to $PREFIX ..."
install -d "$D$LIBDIR/assets" "$D$BINDIR" "$D$APPDIR" "$D$ICONDIR" "$D$DOCDIR"

for f in $PY_FILES; do install -m 0644 "$ROOT/daemon/$f" "$D$LIBDIR/$f"; done
chmod 0755 "$D$LIBDIR/droidpane_gui.py" "$D$LIBDIR/droidpane_daemon.py"
install -m 0644 "$ROOT/daemon/evdi_bridge.c" "$D$LIBDIR/evdi_bridge.c"
install -m 0755 "$ROOT/daemon/build-evdi-bridge.sh" "$D$LIBDIR/build-evdi-bridge.sh"
install -m 0755 "$ROOT/daemon/connect-usb.sh" "$D$LIBDIR/connect-usb.sh"
for a in icon.png tray.png emblem.png logo.png; do install -m 0644 "$ROOT/daemon/assets/$a" "$D$LIBDIR/assets/$a"; done
install -m 0644 "$ROOT/daemon/assets/icon.png" "$D$ICONDIR/droidpane.png"

for l in $LAUNCHERS; do
  name="${l%%:*}"; script="${l##*:}"
  sed -e "s|@LIBDIR@|$LIBDIR|g" -e "s|@SCRIPT@|$script|g" "$TPL/launcher.in" > "$D$BINDIR/$name"
  chmod 0755 "$D$BINDIR/$name"
done
sed -e "s|@LIBDIR@|$LIBDIR|g" -e "s|@SCRIPT@|connect-usb.sh|g" "$TPL/launcher.in" \
  | sed -e 's|^exec python3 |exec |' > "$D$BINDIR/droidpane-usb"
chmod 0755 "$D$BINDIR/droidpane-usb"
sed "s|@BINDIR@|$BINDIR|g" "$TPL/droidpane.desktop.in" > "$D$APPDIR/droidpane.desktop"

install -m 0644 "$ROOT/README.md" "$D$DOCDIR/README.md"
install -m 0644 "$ROOT/LICENSE" "$D$DOCDIR/LICENSE"
[ -f "$ROOT/CHANGELOG.md" ] && install -m 0644 "$ROOT/CHANGELOG.md" "$D$DOCDIR/CHANGELOG.md"
[ -f "$ROOT/VERSION" ] && install -m 0644 "$ROOT/VERSION" "$D$LIBDIR/VERSION"

if [ "$install_udev" -eq 1 ]; then
  install -d "$D$UDEV_DIR"
  install -m 0644 "$ROOT/daemon/99-droidpane-uinput.rules" "$D$RULE"
  if [ -z "$D" ] && [ "$DO_RELOAD" -eq 1 ] && command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload 2>/dev/null || true
    udevadm trigger --subsystem-match=misc --sysname-match=uinput 2>/dev/null || true
  fi
else
  echo "Skipping the udev rule (needs root). The desktop app falls back to asking for your password."
fi

# The EVDI helper is compiled here because it links against the libevdi of THIS machine.
if [ "$DO_BRIDGE" -eq 1 ] && [ -z "$D" ]; then
  if command -v gcc >/dev/null 2>&1 && [ -f /usr/include/evdi_lib.h ]; then
    if [ -w "$LIBDIR" ]; then
      (cd "$LIBDIR" && bash ./build-evdi-bridge.sh) || echo "evdi-bridge did not build; see the message above."
    fi
  else
    echo "evdi-bridge not built (needs: sudo apt install gcc libevdi-dev). The app builds it later if possible."
  fi
fi

cat <<NOTE

Installed. Start it from the application menu ("DroidPane") or run:  droidpane

One manual step for the virtual monitor (EVDI), only if you want extended-display mode:
  sudo apt install evdi-dkms libevdi-dev gcc
  echo evdi | sudo tee /etc/modules-load.d/evdi.conf     # then reboot once
This installer does not touch GRUB, Xorg or initramfs. If the desktop ever fails to start after
adding EVDI, delete /etc/modules-load.d/evdi.conf from a recovery shell.
NOTE
