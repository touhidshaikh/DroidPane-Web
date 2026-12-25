#!/usr/bin/env bash
# Build the EVDI helper (evdi-bridge) next to the daemon.
# Needs: gcc and the libevdi development files (Debian/Ubuntu/Kali: sudo apt install gcc libevdi-dev)
set -euo pipefail
cd "$(dirname "$0")"
gcc -O2 -Wall -pthread -o evdi-bridge evdi_bridge.c -levdi
echo "built: $(pwd)/evdi-bridge"
