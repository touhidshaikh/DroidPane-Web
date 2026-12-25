"""Desktop session helpers: which display server is running, where the monitors are, and how to
switch one on. Works on X11 (xrandr), KDE Plasma Wayland (kscreen-doctor) and wlroots
compositors such as Sway and Hyprland (wlr-randr). GNOME Wayland falls back to XWayland's view.

Every output is a dict: name, connected, geom (x, y, w, h) in the desktop's logical pixels or
None when switched off, primary.
"""
import json
import logging
import os
import re
import shutil
import subprocess

from streaming import as_user

log = logging.getLogger("droidpane")

OUT_RE = re.compile(r"^(\S+) (connected|disconnected)\b(?: primary)?(?: (\d+)x(\d+)\+(\d+)\+(\d+))?")
SCR_RE = re.compile(r"current (\d+) x (\d+)")


def session_type():
    t = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if t in ("wayland", "x11"):
        return t
    return "wayland" if os.environ.get("WAYLAND_DISPLAY") else "x11"


def desktop_name():
    return (os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "").lower()


def _user_run(cmd, timeout=5):
    """Run a desktop tool as the logged-in user (it talks to their compositor)."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **as_user())


# ---- X11 -------------------------------------------------------------------------
def parse_xrandr(txt):
    m = SCR_RE.search(txt)
    sw, sh = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    outs = []
    for line in txt.splitlines():
        m = OUT_RE.match(line)
        if not m:
            continue
        geom = None
        if m.group(3):
            w, h, x, y = (int(m.group(i)) for i in range(3, 7))
            geom = (x, y, w, h)
        outs.append({"name": m.group(1), "connected": m.group(2) == "connected", "geom": geom,
                     "primary": bool(re.match(r"^\S+ connected primary", line))})
    return sw, sh, outs


# ---- KDE Plasma (Wayland) -----------------------------------------------------------
ROTATED = (2, 8)  # kscreen rotation flags: 1 none, 2 left, 4 inverted, 8 right


def parse_kscreen(txt):
    data = json.loads(txt)
    outs = []
    for o in data.get("outputs", []):
        geom = None
        if o.get("enabled") and o.get("connected", True):
            size = None
            cur = str(o.get("currentModeId", ""))
            for md in o.get("modes", []):
                if str(md.get("id")) == cur:
                    size = md.get("size")
                    break
            size = size or o.get("size") or {}
            w, h = int(size.get("width", 0)), int(size.get("height", 0))
            if int(o.get("rotation", 1)) in ROTATED:
                w, h = h, w
            scale = float(o.get("scale", 1) or 1)
            pos = o.get("pos", {})
            if w and h:
                geom = (int(pos.get("x", 0)), int(pos.get("y", 0)), round(w / scale), round(h / scale))
        outs.append({"name": o.get("name", f"output-{o.get('id')}"), "connected": bool(o.get("connected", True)),
                     "geom": geom, "primary": int(o.get("priority", 0) or 0) == 1 or bool(o.get("primary"))})
    return outs


# ---- wlroots (Sway, Hyprland, river, labwc ...) ---------------------------------------
def parse_wlr(txt):
    outs = []
    for o in json.loads(txt):
        geom = None
        if o.get("enabled"):
            cur = next((m for m in o.get("modes", []) if m.get("current")), None)
            if cur:
                w, h = int(cur["width"]), int(cur["height"])
                if o.get("transform") in ("90", "270", "flipped-90", "flipped-270"):
                    w, h = h, w
                s = float(o.get("scale", 1) or 1)
                p = o.get("position", {})
                geom = (int(p.get("x", 0)), int(p.get("y", 0)), round(w / s), round(h / s))
        outs.append({"name": o.get("name"), "connected": True, "geom": geom, "primary": False})
    return outs


class Desktop:
    """Chooses the right backend once, then answers 'where are the monitors?' quickly."""

    def __init__(self):
        self.session = session_type()
        self.backend = "xrandr"
        if self.session == "wayland":
            if shutil.which("kscreen-doctor") and "kde" in desktop_name():
                self.backend = "kscreen"
            elif shutil.which("wlr-randr") and "gnome" not in desktop_name():
                self.backend = "wlr"
            elif shutil.which("kscreen-doctor"):
                self.backend = "kscreen"
            else:
                self.backend = "xrandr"  # XWayland's picture of the outputs (GNOME): best effort
                log.warning("Wayland session without kscreen-doctor or wlr-randr: monitor positions "
                            "come from XWayland and may be wrong with display scaling")

    @property
    def wayland(self):
        return self.session == "wayland"

    def outputs(self, probe=False):
        if self.backend == "kscreen":
            r = _user_run(["kscreen-doctor", "-j"])
            return parse_kscreen(r.stdout)
        if self.backend == "wlr":
            r = _user_run(["wlr-randr", "--json"])
            return parse_wlr(r.stdout)
        txt = subprocess.run(["xrandr", "--query" if probe else "--current"], capture_output=True,
                             text=True, check=True).stdout
        return parse_xrandr(txt)[2]

    def bounds(self):
        """(x0, y0, w, h) of the whole desktop: what an absolute pointer or pen device spans."""
        geoms = [o["geom"] for o in self.outputs() if o["geom"]]
        if not geoms:
            return 0, 0, 1, 1
        x0, y0 = min(g[0] for g in geoms), min(g[1] for g in geoms)
        x1, y1 = max(g[0] + g[2] for g in geoms), max(g[1] + g[3] for g in geoms)
        return x0, y0, x1 - x0, y1 - y0

    def enable(self, name, w, h, x):
        """Switch an output on at w x h, placed at x (to the right of the others)."""
        if self.backend == "kscreen":
            _user_run(["kscreen-doctor", f"output.{name}.enable", f"output.{name}.mode.{w}x{h}@60",
                       f"output.{name}.position.{x},0"])
        elif self.backend == "wlr":
            _user_run(["wlr-randr", "--output", name, "--on", "--mode", f"{w}x{h}", "--pos", f"{x},0"])
        else:
            subprocess.run(["xrandr", "--output", name, "--mode", f"{w}x{h}", "--pos", f"{x}x0"],
                           capture_output=True)
