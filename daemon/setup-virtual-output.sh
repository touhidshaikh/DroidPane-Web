#!/usr/bin/env bash
# Make an UNUSED video connector look like a real, connected monitor, so the tablet can be a
# real extended display that shows up in KDE/GNOME "Display Configuration".
#
#   sudo ./setup-virtual-output.sh list
#   sudo ./setup-virtual-output.sh enable  card0-HDMI-A-1 [WIDTH HEIGHT]   # until reboot
#   sudo ./setup-virtual-output.sh disable card0-HDMI-A-1
#   sudo ./setup-virtual-output.sh persist card0-HDMI-A-1                  # prints boot setup
#
# Then:  xrandr            (the connector should now say "connected" with modes)
#        python3 droidpane_daemon.py --output <that xrandr name>
#
# Works on Intel / AMD / nouveau (kernel DRM drivers). It cannot work with NVIDIA's
# proprietary driver. HDMI/VGA connectors are far more reliable than DisplayPort for this.
# It refuses to touch a connector that has a real monitor attached.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
shopt -s nullglob

die() { echo "error: $*" >&2; exit 1; }
need_root() { [ "$(id -u)" -eq 0 ] || die "run with sudo"; }

conn_paths() { # $1 = kernel connector name like card0-HDMI-A-1
  d="/sys/class/drm/$1"
  [ -d "$d" ] || die "no such connector: $1 (see: $0 list)"
  card="${1%%-*}"; idx="${card#card}"; name="${1#*-}"
  dbg="/sys/kernel/debug/dri/$idx/$name/edid_override"
}

cmd="${1:-list}"
case "$cmd" in
list)
  echo "GPUs and kernel drivers in use:"
  lspci -nnk 2>/dev/null | grep -A3 -E 'VGA|3D controller|Display controller' | grep -E 'VGA|3D|Display|driver in use' | sed 's/^/  /' || true
  echo
  echo "Connectors (kernel names, use these with enable/disable):"
  for d in /sys/class/drm/card*-*; do
    printf '  %-26s %-13s %s\n' "$(basename "$d")" "$(cat "$d/status")" "$(cat "$d/enabled")"
  done
  echo
  echo "Pick one that is 'disconnected' and 'disabled' (an unused HDMI/VGA port is best)."
  ;;

enable)
  need_root
  [ $# -ge 2 ] || die "usage: $0 enable CONNECTOR [WIDTH HEIGHT]"
  conn_paths "$2"
  w="${3:-1920}"; h="${4:-1080}"
  st="$(cat "$d/status")"
  [ "$st" != "connected" ] || die "$2 reports a real monitor ('connected'). Pick a disconnected connector."
  tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
  python3 -I "$here/make_edid.py" "$w" "$h" -o "$tmp"
  mountpoint -q /sys/kernel/debug || mount -t debugfs none /sys/kernel/debug
  if [ -w "$dbg" ]; then
    cat "$tmp" > "$dbg"
    echo "loaded a ${w}x${h} EDID into $dbg"
  else
    echo "warning: $dbg not available; the connector will only get the kernel's basic modes." >&2
    echo "         That is usually still fine: the daemon adds its own mode with xrandr." >&2
  fi
  echo on > "$d/status"
  sleep 1
  echo "forced $2 on. Now run:  xrandr   and look for the output that became 'connected'."
  echo "Undo with:  sudo $0 disable $2"
  ;;

disable)
  need_root
  [ $# -ge 2 ] || die "usage: $0 disable CONNECTOR"
  conn_paths "$2"
  echo detect > "$d/status"
  if [ -w "$dbg" ]; then echo reset > "$dbg" || true; fi
  echo "restored automatic detection on $2"
  ;;

persist)
  [ $# -ge 2 ] || die "usage: $0 persist CONNECTOR"
  conn_paths "$2"
  w="${3:-1920}"; h="${4:-1080}"
  edid_out="$(mktemp /tmp/droidpane-edid.XXXXXX.bin)"
  python3 -I "$here/make_edid.py" "$w" "$h" -o "$edid_out"
  cat <<EOF
To keep $2 forced on across reboots (Debian / Ubuntu / Kali, GRUB):

1) Install the fake monitor description:
     sudo mkdir -p /usr/lib/firmware/edid
     sudo cp $edid_out /usr/lib/firmware/edid/droidpane.bin

2) Make sure it is in the initramfs:
     printf '#!/bin/sh\n[ "\$1" = prereqs ] && exit 0\n. /usr/share/initramfs-tools/hook-functions\nmkdir -p "\$DESTDIR/usr/lib/firmware/edid"\ncp /usr/lib/firmware/edid/droidpane.bin "\$DESTDIR/usr/lib/firmware/edid/"\n' | sudo tee /etc/initramfs-tools/hooks/droidpane-edid
     sudo chmod +x /etc/initramfs-tools/hooks/droidpane-edid
     sudo update-initramfs -u

3) Add to GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub (inside the quotes):
     drm.edid_firmware=${2#*-}:edid/droidpane.bin video=${2#*-}:e
   then:  sudo update-grub   and reboot.

After reboot the port shows up as a connected monitor in Display Configuration.
Remove those words from GRUB (and the hook) to undo.
EOF
  ;;

*)
  die "unknown command '$cmd' (use: list | enable | disable | persist)"
  ;;
esac
