#!/usr/bin/env bash
# Adds DroidPane to your application menu (no root needed).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$HOME/.local/share/applications"
cat > "$HOME/.local/share/applications/droidpane.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=DroidPane
Comment=Use an Android tablet as an extra display
Exec=python3 $HERE/droidpane_gui.py
Icon=$HERE/assets/icon.png
Terminal=false
Categories=Utility;
DESK
echo "Installed. Needs: sudo apt install python3-pyqt5 adb xclip pulseaudio-utils"
