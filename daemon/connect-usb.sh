#!/usr/bin/env bash
# Wired mode: tunnel the phone's localhost ports to this PC over USB (adb),
# then start the daemon listening on localhost only.
set -euo pipefail
cd "$(dirname "$0")"
adb reverse tcp:7532 tcp:7532   # one port carries control, video and audio
exec python3 droidpane_daemon.py --bind 127.0.0.1 "$@"
