"""macOS side of the DroidPane daemon (macOS 13 or later, Apple silicon and Intel). Same names as
host_linux.py and host_windows.py.

The native work (virtual display, screen and sound capture, hardware encoding, clipboard) is in a
small helper program, mac_helper.m. Mouse, keyboard and pen events are sent from here. Nothing needs
administrator rights; the user allows two things once in System Settings > Privacy & Security:
Screen Recording (to see the tablet's display) and Accessibility (to move the mouse and type).
"""
import array
import ctypes
import json
import logging
import os
import queue
import shutil
import subprocess
import sys
import threading
import time

log = logging.getLogger("droidpane")
HERE = os.path.dirname(os.path.abspath(__file__))
ENCODERS = ["auto", "videotoolbox"]
MODES = ["auto", "virtual", "mirror"]
AUDIO_HINT = "Audio on. The tablet plays what your Mac plays."
QUIT_WAIT = 4.0
QUIT_ON_EOF = True      # the helpers, and with them the virtual display, end when the daemon ends
HELPER = "droidpane-mac-helper"
DESK = None
SETTINGS_PANES = {"screen": "Privacy_ScreenCapture", "input": "Privacy_Accessibility"}
PANE_NAMES = {"screen": "Screen Recording", "input": "Accessibility"}


def helper_path():
    for folder in (os.environ.get("DROIDPANE_HELPER_DIR"), HERE, os.path.dirname(sys.executable)):
        p = os.path.join(folder, HELPER) if folder else None
        if p and os.access(p, os.X_OK) and os.path.isfile(p):
            return p
    return None


def build_helper():
    """From a git checkout: compile the helper once (needs Apple's command line tools)."""
    script = os.path.join(HERE, "build-mac-helper.sh")
    if not os.path.isfile(script) or subprocess.run(["xcode-select", "-p"], capture_output=True).returncode:
        return "the native helper is not built. Run: xcode-select --install, then bash daemon/build-mac-helper.sh"
    log.info("building the native helper (first run)")
    r = subprocess.run(["bash", script], capture_output=True, text=True)
    return "" if r.returncode == 0 else "building the native helper failed: " + (r.stderr or r.stdout).strip()[-600:]


def helper(*args, **kw):
    path = helper_path()
    if not path:
        raise RuntimeError("the native helper is missing (run: bash daemon/build-mac-helper.sh)")
    log.debug("helper: %s", " ".join(map(str, args)))
    return subprocess.Popen([path, *map(str, args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0, **kw)


def end(p):
    """A helper finishes when its stdin closes."""
    if not p:
        return
    try:
        p.stdin.close()
    except OSError:
        pass

    def reap():
        try:
            p.wait(2)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
    threading.Thread(target=reap, daemon=True).start()


# ---- Apple's frameworks through ctypes: input events and permissions -------------------------------
class CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


_libs = {}


def frameworks():
    """(ApplicationServices, CoreFoundation) with argument types set, loaded on first use."""
    if not _libs:
        app = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        declare(app, cf)
        _libs.update(app=app, cf=cf)
    return _libs["app"], _libs["cf"]


def declare(app, cf):
    ptr, u16, u32, i32, i64, u64, dbl, yes = (ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_int32,
                                              ctypes.c_int64, ctypes.c_uint64, ctypes.c_double, ctypes.c_bool)
    for name, res, args in (
            ("CGEventCreate", ptr, [ptr]),
            ("CGEventCreateMouseEvent", ptr, [ptr, u32, CGPoint, u32]),
            ("CGEventCreateKeyboardEvent", ptr, [ptr, u16, yes]),
            ("CGEventCreateScrollWheelEvent2", ptr, [ptr, u32, u32, i32, i32, i32]),
            ("CGEventKeyboardSetUnicodeString", None, [ptr, ctypes.c_ulong, ctypes.POINTER(u16)]),
            ("CGEventSetType", None, [ptr, u32]),
            ("CGEventSetFlags", None, [ptr, u64]),
            ("CGEventSetLocation", None, [ptr, CGPoint]),
            ("CGEventSetIntegerValueField", None, [ptr, u32, i64]),
            ("CGEventSetDoubleValueField", None, [ptr, u32, dbl]),
            ("CGEventPost", None, [u32, ptr]),
            ("CGPreflightScreenCaptureAccess", yes, []),
            ("CGRequestScreenCaptureAccess", yes, []),
            ("CGPreflightPostEventAccess", yes, []),
            ("CGRequestPostEventAccess", yes, [])):
        f = getattr(app, name)
        f.restype, f.argtypes = res, args
    cf.CFRelease.restype, cf.CFRelease.argtypes = None, [ptr]


def permissions():
    """{'screen': allowed, 'input': allowed}, without asking the user."""
    app, _ = frameworks()
    return {"screen": bool(app.CGPreflightScreenCaptureAccess()), "input": bool(app.CGPreflightPostEventAccess())}


def request_permission(kind):
    """Makes macOS add this app to the list in System Settings (and show its own question once)."""
    app, _ = frameworks()
    return bool(app.CGRequestScreenCaptureAccess() if kind == "screen" else app.CGRequestPostEventAccess())


def open_settings(kind):
    subprocess.Popen(["open", "x-apple.systempreferences:com.apple.preference.security?" + SETTINGS_PANES[kind]])


# ---- displays ---------------------------------------------------------------------------------------
class Desktop:
    """The display list, kept current by a helper: only a program with a main run loop hears about
    display changes."""

    session, backend, wayland = "macos", "quartz", False

    def __init__(self):
        self.lock = threading.Lock()
        self.first = threading.Event()
        self.list = []
        self.proc = None

    def _start(self):
        with self.lock:
            if self.proc and self.proc.poll() is None:
                return
            self.first.clear()
            self.proc = p = helper("displays")
        threading.Thread(target=self._read, args=(p,), daemon=True).start()

    def _read(self, p):
        for line in p.stdout:
            try:
                self.list = json.loads(line)
            except ValueError:
                continue
            self.first.set()

    def outputs(self, _probe=False):
        self._start()
        self.first.wait(5)
        # a mirrored display shows another one's picture and has no place of its own
        return [{"name": str(d["id"]), "connected": True, "primary": bool(d["main"]),
                 "geom": (d["x"], d["y"], d["w"], d["h"]) if d["active"] and not d["mirrors"] else None}
                for d in self.list]

    def bounds(self):
        g = [o["geom"] for o in self.outputs() if o["geom"]]
        x, y = min((r[0] for r in g), default=0), min((r[1] for r in g), default=0)
        return x, y, max((r[0] + r[2] for r in g), default=0) - x, max((r[1] + r[3] for r in g), default=0) - y

    def close(self):
        end(self.proc)


def init(_args=None):
    global DESK
    DESK = Desktop()
    return DESK


class VirtualMonitor:
    """virtual: an extra display that macOS treats like a real one. mirror: shows an existing display."""

    recapture = True  # the capture scales whatever the display becomes; nothing needs to restart

    def __init__(self):
        self.kind = self.rect = self.output_name = self.proc = None

    def create(self, w, h, a, progress=None):
        if not permissions()["screen"]:
            raise RuntimeError("On the Mac, allow DroidPane in System Settings > Privacy & Security > Screen "
                               "Recording, then quit and reopen DroidPane")
        if a.mode != "mirror":
            try:
                self._virtual(w, h, a, progress)
                return self.rect
            except (RuntimeError, OSError) as exc:
                self.destroy()
                if a.mode == "virtual" or str(exc) == "cancelled":
                    raise
                log.warning("No virtual display (%s), so the tablet will MIRROR a real display.", exc)
        live = [o for o in DESK.outputs() if o["geom"] and (not a.mirror_output or o["name"] == a.mirror_output)]
        if not live:
            raise RuntimeError("no active display to mirror")
        pick = next((o for o in live if o["primary"]), live[0])
        self.kind, self.rect, self.output_name = "mirror", pick["geom"], pick["name"]
        log.info("mirroring display %s (%dx%d%+d%+d)", pick["name"], pick["geom"][2], pick["geom"][3], *pick["geom"][:2])
        return self.rect

    def _virtual(self, w, h, a, progress):
        t0 = time.time()
        errors, reply = [], []
        self.proc = p = helper("virtual", w, h, stderr=subprocess.PIPE)

        def errs():
            for raw in p.stderr:
                ln = raw.decode("utf-8", "replace").strip()
                errors.append(ln.replace("helper: ", "", 1))
                log.warning("%s", ln)
        t = threading.Thread(target=errs, daemon=True)
        t.start()
        threading.Thread(target=lambda: reply.append(p.stdout.readline()), daemon=True).start()
        while time.time() - t0 < 25:
            if getattr(a, "cancel", None) is not None and a.cancel.is_set():
                raise RuntimeError("cancelled")
            if reply:
                if not reply[0].strip():
                    t.join(1)
                    raise RuntimeError(errors[-1] if errors else "the helper ended without a display")
                name = str(json.loads(reply[0])["id"])
                o = next((o for o in DESK.outputs() if o["name"] == name and o["geom"]), None)
                if o:
                    break
            if progress:
                progress("Waiting for macOS to add the new display...")
            time.sleep(0.2)
        else:
            raise RuntimeError("the virtual display did not appear")
        self.kind, self.rect, self.output_name = "virtual", o["geom"], name
        if o["primary"]:
            log.warning("macOS made the tablet the MAIN display; change this in System Settings > Displays")
        if o["geom"][2:] != (w, h):
            log.warning("macOS keeps the virtual display at %dx%d; the picture will be scaled", *o["geom"][2:])
        log.info("virtual display %s active at %dx%d%+d%+d (after %.1fs)", name, o["geom"][2], o["geom"][3],
                 o["geom"][0], o["geom"][1], time.time() - t0)

    def destroy(self):
        end(self.proc)
        self.proc = self.kind = None


def cleanup():
    if DESK:
        DESK.close()


# ---- input ---------------------------------------------------------------------------------------------
MOVED, LDOWN, LUP, RDOWN, RUP, LDRAG, RDRAG, ODOWN, OUP, ODRAG = 5, 1, 2, 3, 4, 6, 7, 25, 26, 27
TABLET_PROXIMITY = 24
BUTTONS = {1: (LDOWN, LUP, LDRAG, 0), 3: (RDOWN, RUP, RDRAG, 1), 2: (ODOWN, OUP, ODRAG, 2)}
F_CLICKS, F_PRESSURE, F_SUBTYPE = 1, 2, 7
F_PT_PRESSURE, F_PT_TILT_X, F_PT_TILT_Y, F_PT_DEVICE = 19, 20, 21, 24
F_PX_TABLET, F_PX_POINTER, F_PX_DEVICE, F_PX_CAPS, F_PX_TYPE, F_PX_ENTER = 29, 30, 31, 36, 37, 38
CMD, SHIFT, CTRL, ALT, FN, NUMPAD = 0x100000, 0x20000, 0x40000, 0x80000, 0x800000, 0x200000

# macOS key codes (US layout)
KEYS = {"Return": 36, "Tab": 48, "space": 49, "BackSpace": 51, "Escape": 53, "Delete": 117, "Home": 115, "End": 119,
        "Prior": 116, "Next": 121, "Left": 123, "Right": 124, "Down": 125, "Up": 126, "Insert": 114, "Caps_Lock": 57,
        "Menu": 110, "F1": 122, "F2": 120, "F3": 99, "F4": 118, "F5": 96, "F6": 97, "F7": 98, "F8": 100, "F9": 101,
        "F10": 109, "F11": 103, "F12": 111,
        **dict(zip("asdfhgzxcv", range(10))), "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
        "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
        "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
        ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50}
SHIFTED = dict(zip('!@#$%^&*()_+{}|:"<>?~', "1234567890-=[]\\;',./`"))
MODS = {"ctrl": (59, CTRL), "alt": (58, ALT), "shift": (56, SHIFT), "super": (55, CMD), "meta": (55, CMD)}
FN_KEYS = {"Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next", "Delete", *(f"F{n}" for n in range(1, 13))}
ARROWS = {"Left", "Right", "Up", "Down"}
# The app sends PC shortcuts; these are the same actions on a Mac.
SHORTCUTS = {"ctrl+alt+Left": "ctrl+Left", "ctrl+alt+Right": "ctrl+Right",   # previous / next Space
             "super": "ctrl+Up", "super+d": "F11",                          # Mission Control, show desktop
             "ctrl+y": "super+shift+z", **{f"ctrl+{c}": f"super+{c}" for c in "acfnopstvxz"}}


class InputBackend:
    """Mouse, keyboard and pen as Quartz events. Needs the Accessibility permission."""

    DOUBLE_CLICK = 0.5

    def __init__(self, a, want_pen):
        self.app, self.cf = frameworks()
        self.lock = threading.RLock()
        self.at = (0.0, 0.0)
        self.held = None                 # mouse button that is down
        self.clicks, self.last_down = 0, (0.0, 0.0, 0.0)
        self.pen = Pen(self) if want_pen and not a.no_pen else None
        if not permissions()["input"]:
            log.warning("PERMISSION input: touch and typing need Accessibility: allow DroidPane in System Settings > "
                        "Privacy & Security > Accessibility")
        if self.pen:
            log.info("pen: tablet events with pressure and tilt ready")

    def update_bounds(self):
        pass

    def post(self, ev):
        if ev:
            self.app.CGEventPost(0, ev)
            self.cf.CFRelease(ev)

    def mouse(self, kind, button=0, clicks=0, tablet=None):
        ev = self.app.CGEventCreateMouseEvent(None, kind, CGPoint(*self.at), button)
        if not ev:
            return
        if clicks:
            self.app.CGEventSetIntegerValueField(ev, F_CLICKS, clicks)
        if tablet:
            tablet(ev)
        self.post(ev)

    def move(self, x, y, tablet=None):
        with self.lock:
            self.at = (float(x), float(y))
            if self.held:
                self.mouse(BUTTONS[self.held][2], BUTTONS[self.held][3], tablet=tablet)
            else:
                self.mouse(MOVED, tablet=tablet)

    def button(self, n, down, tablet=None):
        if n not in BUTTONS:
            return
        with self.lock:
            if down:
                now, (t, x, y) = time.monotonic(), self.last_down
                near = abs(self.at[0] - x) < 12 and abs(self.at[1] - y) < 12
                self.clicks = self.clicks % 3 + 1 if near and now - t < self.DOUBLE_CLICK else 1
                self.last_down = (now, *self.at)
                self.held = n
            elif self.held != n:
                return
            else:
                self.held = None
            self.mouse(BUTTONS[n][0 if down else 1], BUTTONS[n][3], max(self.clicks, 1), tablet)

    def wheel(self, ticks):
        self.post(self.app.CGEventCreateScrollWheelEvent2(None, 1, 1, int(ticks) * 3, 0, 0))  # 1: in lines

    def _key(self, code, down, flags):
        ev = self.app.CGEventCreateKeyboardEvent(None, code, down)
        if ev:
            self.app.CGEventSetFlags(ev, flags)
        self.post(ev)

    def combo(self, spec):
        spec = SHORTCUTS.get(spec, spec)
        parts = [p for p in spec.split("+") if p]
        if spec.endswith("+"):
            parts.append("+")
        if not parts:
            return False
        name, mods = parts[-1], [p.lower() for p in parts[:-1] if p.lower() in MODS]
        if name.lower() in MODS:                    # a modifier by itself
            code, flags = MODS[name.lower()]
            self._key(code, True, flags)
            self._key(code, False, 0)
            return True
        if name in SHIFTED or (len(name) == 1 and name.isalpha() and name.isupper()):
            name = SHIFTED.get(name, name.lower())
            mods += [m for m in ["shift"] if m not in mods]
        if name not in KEYS:
            if not mods and len(name) == 1:
                self.type_text(name)
                return True
            return False
        with self.lock:
            flags = 0
            for m in mods:
                flags |= MODS[m][1]
                self._key(MODS[m][0], True, flags)
            extra = (FN if name in FN_KEYS else 0) | (NUMPAD if name in ARROWS else 0)
            self._key(KEYS[name], True, flags | extra)
            self._key(KEYS[name], False, flags | extra)
            for m in reversed(mods):
                flags &= ~MODS[m][1]
                self._key(MODS[m][0], False, flags)
        return True

    def type_text(self, text):
        """Types any language: the characters travel in the event, whatever the keyboard layout."""
        for ch in text[:2000]:
            if ch in "\n\t":
                self.combo("Return" if ch == "\n" else "Tab")
                continue
            units = array.array("H", ch.encode("utf-16-le" if sys.byteorder == "little" else "utf-16-be"))
            buf = (ctypes.c_uint16 * len(units))(*units)
            for down in (True, False):
                ev = self.app.CGEventCreateKeyboardEvent(None, 0, down)
                if ev:
                    self.app.CGEventSetFlags(ev, 0)
                    self.app.CGEventKeyboardSetUnicodeString(ev, len(units), buf)
                self.post(ev)

    def zoom(self, ticks):
        for _ in range(min(abs(int(ticks)), 10)):
            self.combo("super+=" if ticks > 0 else "super+-")

    def close(self):
        if self.pen:
            self.pen.close()
        if self.held:
            self.button(self.held, False)


class Pen:
    """A pen on a drawing tablet: ordinary mouse events that carry pressure and tilt, announced by a
    'pen came near' event, which is how drawing apps on the Mac expect it."""

    DEVICE = 0x4450

    def __init__(self, dev):
        self.dev, self.near, self.touching, self.eraser, self.btn = dev, False, False, False, 1

    def _proximity(self, enter, eraser):
        app = self.dev.app
        ev = app.CGEventCreate(None)
        if not ev:
            return
        app.CGEventSetType(ev, TABLET_PROXIMITY)
        app.CGEventSetLocation(ev, CGPoint(*self.dev.at))
        for field, v in ((F_PX_TABLET, self.DEVICE), (F_PX_POINTER, 1), (F_PX_DEVICE, self.DEVICE),
                         (F_PX_CAPS, 0x0400 | 0x0080 | 0x0100),  # pressure, tilt x, tilt y
                         (F_PX_TYPE, 3 if eraser else 1), (F_PX_ENTER, int(enter))):
            app.CGEventSetIntegerValueField(ev, field, v)
        self.dev.post(ev)

    def update(self, x, y, pressure=0.0, tx=0.0, ty=0.0, touching=False, eraser=False, barrel=False):
        def tablet(ev):
            app = self.dev.app
            app.CGEventSetIntegerValueField(ev, F_SUBTYPE, 1)
            app.CGEventSetIntegerValueField(ev, F_PT_DEVICE, self.DEVICE)
            for field, v in ((F_PRESSURE, p), (F_PT_PRESSURE, p), (F_PT_TILT_X, max(-1.0, min(1.0, tx / 90))),
                             (F_PT_TILT_Y, max(-1.0, min(1.0, -ty / 90)))):
                app.CGEventSetDoubleValueField(ev, field, v)
        p = min(1.0, max(0.0, float(pressure))) if touching else 0.0
        with self.dev.lock:
            if self.near and eraser != self.eraser:
                self.out()
            if not self.near:
                self.dev.at = (float(x), float(y))
                self._proximity(True, eraser)
                self.near, self.eraser = True, eraser
            self.dev.move(x, y, tablet)
            if touching and not self.touching:
                self.btn = 3 if barrel else 1  # the pen's side button is a right click
                self.dev.button(self.btn, True, tablet)
            elif self.touching and not touching:
                self.dev.button(self.btn, False, tablet)
            self.touching = touching

    def out(self):
        with self.dev.lock:
            if self.touching:
                self.dev.button(self.btn, False)
                self.touching = False
            if self.near:
                self._proximity(False, self.eraser)
                self.near = False

    def close(self):
        self.out()


# ---- picture ----------------------------------------------------------------------------------------------
_previous = None  # the last capturing helper


def start_capture(*args, sound=None):
    """Starts the helper that captures picture and sound. macOS takes two processes of the same program for
    one client and cuts both off when either ends, so the old one has to be gone first."""
    global _previous
    old, _previous = _previous, None
    if old:
        end(old)
        try:
            old.wait(3)
        except subprocess.TimeoutExpired:
            old.kill()
            old.wait()
        time.sleep(0.5)  # macOS notices the end a moment later
    if not sound:
        p = helper("stream", *args, 0)
    else:
        r, w = os.pipe()
        try:
            p = helper("stream", *args, w, pass_fds=[w])
        except OSError:
            os.close(r)
            raise
        finally:
            os.close(w)
        threading.Thread(target=sound.feed, args=(r,), daemon=True).start()
    _previous = p
    return p


class MacEncoder:
    """The helper's hardware encoder, with the same methods as encoder.Encoder. The bitrate changes
    while it runs. If the capture stops (the Mac slept, displays changed), it is started again."""

    GIVE_UP = 60    # starts without a picture, one second apart
    SHORT = 12      # seconds; when captures with sound keep ending this early, go on without sound

    def __init__(self, monitor, out, fps):
        self.monitor, self.out, self.fps = monitor, out, fps
        self.bitrate = self.proc = None
        self.stopped, self.worked, self.misses = False, False, 0
        self.sound, self.short, self.began = _sound, 0, 0.0
        self.lock = threading.Lock()

    def _spawn(self):
        self.proc = start_capture(self.monitor.output_name, *self.out, self.fps, int(self.bitrate), sound=self.sound)
        self.began = time.monotonic()

    def start(self, bitrate):
        self.bitrate = bitrate
        self._spawn()

    def switch(self, bitrate):
        with self.lock:
            if self.stopped or bitrate == self.bitrate:
                return
            self.bitrate = bitrate
            try:
                self.proc.stdin.write(f"bitrate {int(bitrate)}\n".encode())
            except (OSError, ValueError):
                pass  # just being restarted; the new one gets the new bitrate

    def read(self, n):
        while True:
            data = self.proc.stdout.read(n)
            if data:
                self.worked, self.misses = True, 0
                return data
            self.misses += 1
            if self.stopped or self.misses > (self.GIVE_UP if self.worked else 4):
                return b""
            if self.sound:
                self.short = self.short + 1 if time.monotonic() - self.began < self.SHORT else 0
                if self.short >= 2:
                    log.warning("audio disabled: capturing with sound keeps failing on this Mac")
                    self.sound = None
            time.sleep(1 if self.worked else 0.3)
            with self.lock:
                if self.stopped:
                    return b""
                log.info("starting the capture again")
                self._spawn()

    def stop(self):
        self.stopped = True
        with self.lock:
            end(self.proc)


def pick_encoder(_a):
    log.info("encoder: VideoToolbox (hardware)")
    return "videotoolbox"


def make_encoder(_a, monitor, _get_rect, out, fps):
    return MacEncoder(monitor, out, fps)


# ---- sound ---------------------------------------------------------------------------------------------------
_gain = {"volume": 100, "mute": 0}


def set_volume(volume=None, mute=None):
    """How loud the tablet plays; the Mac's own volume is not touched."""
    if volume is not None:
        _gain["volume"] = max(0, min(150, volume))
    if mute is not None:
        _gain["mute"] = mute


def apply_gain(pcm):
    g = 0 if _gain["mute"] else _gain["volume"] / 100
    if g == 1:
        return pcm
    if g == 0:
        return bytes(len(pcm))
    return array.array("h", [max(-32768, min(32767, int(v * g))) for v in array.array("h", pcm)]).tobytes()


_sound = None  # the session's Audio; the capture that starts next delivers to it


class Audio:
    """The Mac's sound. It comes from the same helper as the picture (see start_capture)."""

    def __init__(self, _a):
        self.q = queue.Queue(12)  # a quarter of a second
        self.closed = False

    def setup(self):
        global _sound
        if not permissions()["screen"]:
            raise RuntimeError("sound needs the Screen Recording permission")
        _sound = self
        return "what this Mac plays"

    def _put(self, d):
        while True:
            try:
                return self.q.put_nowait(d)
            except queue.Full:  # the tablet is behind or not there yet: drop the oldest
                try:
                    self.q.get_nowait()
                except queue.Empty:
                    pass

    def feed(self, fd):
        """Always empties the pipe, so that sound can never hold up the picture."""
        rest = b""
        with open(fd, "rb", buffering=0) as f:
            while True:
                d = f.read(3840)  # up to 20 ms
                if not d:
                    return
                d = rest + d
                cut = len(d) // 4 * 4  # whole samples only
                rest = d[cut:]
                if cut:
                    self._put(d[:cut])

    def stream(self, sock):
        while not self.closed:
            d = self.q.get()
            if d:
                sock.sendall(apply_gain(d))

    def teardown(self):
        global _sound
        self.closed = True
        if _sound is self:
            _sound = None
        self._put(b"")


# ---- clipboard --------------------------------------------------------------------------------------------------
class _Stop(threading.Event):
    """The daemon sets this to end clipboard sync; that also has to end the helper."""

    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def set(self):
        super().set()
        end(self.owner.proc)


class Clipboard(threading.Thread):
    def __init__(self, _a, send):
        super().__init__(daemon=True)
        self.send, self.proc = send, helper("clipboard")
        self.stop = _Stop(self)

    def set(self, text):
        try:
            self.proc.stdin.write(json.dumps({"s": text}).encode() + b"\n")
        except (OSError, ValueError):
            pass

    def run(self):
        for line in self.proc.stdout:
            try:
                self.send({"t": "clip", "s": json.loads(line)["s"]})
            except (OSError, ValueError, KeyError):
                if self.stop.is_set():
                    return


# ---- start-up -----------------------------------------------------------------------------------------------------
def network_setup(_a):
    pass  # macOS asks the user by itself (firewall, Local Network)


def preflight(_args):
    problems = []
    if int((os.uname().release.split(".") or ["0"])[0]) < 22:
        problems.append("macOS 13 or later is needed")
    if not helper_path():
        err = build_helper()
        if err:
            problems.append(err)
    try:
        import cryptography  # noqa: F401
    except ImportError:
        problems.append("missing Python package: cryptography (pip3 install cryptography)")
    if not problems:
        for kind, ok in permissions().items():
            if not ok:
                request_permission(kind)
                log.warning("PERMISSION %s: allow DroidPane in System Settings > Privacy & Security > %s", kind,
                            PANE_NAMES[kind])
    return problems


def adb_path():
    """adb, also when this app was opened from Finder, which does not know Homebrew's folder."""
    for c in (shutil.which("adb"), "/opt/homebrew/bin/adb", "/usr/local/bin/adb",
              os.path.expanduser("~/Library/Android/sdk/platform-tools/adb")):
        if c and os.path.isfile(c):
            return c
    return None
