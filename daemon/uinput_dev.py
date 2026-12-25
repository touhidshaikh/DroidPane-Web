"""Virtual input devices through /dev/uinput, with no Python packages needed.

  Pen      - a drawing tablet (pressure, tilt, eraser, barrel button). Works on X11 and Wayland;
             drawing apps such as Krita see a real tablet.
  Pointer  - an absolute mouse (Wayland, where XTest cannot reach native windows).
  Keyboard - a US-layout keyboard (Wayland).

Absolute devices span the whole desktop (all monitors); callers pass desktop coordinates and the
desktop bounds. /dev/uinput needs root, or the udev rule in 99-droidpane-uinput.rules.
"""
import fcntl
import os
import struct
import time

# ioctl numbers (linux/uinput.h)
UI_DEV_CREATE, UI_DEV_DESTROY = 0x5501, 0x5502
UI_DEV_SETUP, UI_ABS_SETUP = 0x405C5503, 0x401C5504
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT, UI_SET_ABSBIT, UI_SET_PROPBIT = (
    0x40045564, 0x40045565, 0x40045566, 0x40045567, 0x4004556E)

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0x00, 0x01, 0x02, 0x03
SYN_REPORT = 0
ABS_X, ABS_Y, ABS_PRESSURE, ABS_TILT_X, ABS_TILT_Y = 0x00, 0x01, 0x18, 0x1A, 0x1B
REL_HWHEEL, REL_WHEEL = 0x06, 0x08
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2 = 0x140, 0x141, 0x14A, 0x14B, 0x14C
INPUT_PROP_POINTER, INPUT_PROP_DIRECT = 0x00, 0x01
BUS_VIRTUAL = 0x06

ABS_MAX = 32767
PRESSURE_MAX = 4095
EVENT = struct.Struct("llHHi")  # struct input_event on 64-bit Linux


def available():
    return os.access("/dev/uinput", os.W_OK)


class _Device:
    def __init__(self, name, product, ev, keys=(), rels=(), abses=(), props=()):
        """abses: (code, min, max, resolution)."""
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        try:
            for e in ev:
                fcntl.ioctl(self.fd, UI_SET_EVBIT, e)
            for k in keys:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
            for r in rels:
                fcntl.ioctl(self.fd, UI_SET_RELBIT, r)
            for p in props:
                fcntl.ioctl(self.fd, UI_SET_PROPBIT, p)
            for code, lo, hi, res in abses:
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, code)
                fcntl.ioctl(self.fd, UI_ABS_SETUP, struct.pack("<H2xiiiiii", code, 0, lo, hi, 0, 0, res))
            fcntl.ioctl(self.fd, UI_DEV_SETUP,
                        struct.pack("<HHHH80sI", BUS_VIRTUAL, 0x1D6B, product, 1, name.encode()[:79], 0))
            fcntl.ioctl(self.fd, UI_DEV_CREATE)
        except OSError:
            os.close(self.fd)
            raise
        time.sleep(0.05)  # let udev/libinput pick the device up before the first event

    def emit(self, events):
        """events: [(type, code, value), ...]; a SYN_REPORT is added."""
        buf = b"".join(EVENT.pack(0, 0, t, c, v) for t, c, v in events) + EVENT.pack(0, 0, EV_SYN, SYN_REPORT, 0)
        try:
            os.write(self.fd, buf)
        except BlockingIOError:
            pass

    def close(self):
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        except OSError:
            pass
        os.close(self.fd)


def _scale(v, lo, size):
    return max(0, min(ABS_MAX, int((v - lo) / max(size - 1, 1) * ABS_MAX)))


class Pen(_Device):
    """A screen tablet. x/y are desktop pixels; pressure 0..1; tilt in degrees (-60..60)."""

    def __init__(self, bounds):
        self.bounds = bounds
        self.tool = None   # BTN_TOOL_PEN / BTN_TOOL_RUBBER while in proximity
        self.touching = False
        self.barrel = False
        super().__init__(
            "DroidPane Pen", 0x0201, ev=(EV_KEY, EV_ABS),
            keys=(BTN_TOOL_PEN, BTN_TOOL_RUBBER, BTN_TOUCH, BTN_STYLUS, BTN_STYLUS2),
            # libinput needs a resolution on tablet axes: units per mm (x/y) and per radian (tilt)
            abses=((ABS_X, 0, ABS_MAX, 100), (ABS_Y, 0, ABS_MAX, 100), (ABS_PRESSURE, 0, PRESSURE_MAX, 0),
                   (ABS_TILT_X, -90, 90, 57), (ABS_TILT_Y, -90, 90, 57)),
            props=(INPUT_PROP_DIRECT,))

    def update(self, x, y, pressure=0.0, tilt_x=0.0, tilt_y=0.0, touching=False, eraser=False, barrel=False):
        x0, y0, w, h = self.bounds
        tool = BTN_TOOL_RUBBER if eraser else BTN_TOOL_PEN
        ev = []
        if self.tool and self.tool != tool:  # switched between tip and eraser: leave, re-enter
            self.out()
        if self.tool is None:
            ev.append((EV_KEY, tool, 1))
            self.tool = tool
        ev += [(EV_ABS, ABS_X, _scale(x, x0, w)), (EV_ABS, ABS_Y, _scale(y, y0, h)),
               (EV_ABS, ABS_PRESSURE, int(max(0.0, min(1.0, pressure)) * PRESSURE_MAX) if touching else 0),
               (EV_ABS, ABS_TILT_X, int(max(-60, min(60, tilt_x)))), (EV_ABS, ABS_TILT_Y, int(max(-60, min(60, tilt_y))))]
        if barrel != self.barrel:
            ev.append((EV_KEY, BTN_STYLUS, int(barrel)))
            self.barrel = barrel
        if touching != self.touching:
            ev.append((EV_KEY, BTN_TOUCH, int(touching)))
            self.touching = touching
        self.emit(ev)

    def out(self):
        """Pen lifted out of range."""
        if self.tool is None:
            return
        ev = []
        if self.touching:
            ev += [(EV_ABS, ABS_PRESSURE, 0), (EV_KEY, BTN_TOUCH, 0)]
            self.touching = False
        if self.barrel:
            ev.append((EV_KEY, BTN_STYLUS, 0))
            self.barrel = False
        ev.append((EV_KEY, self.tool, 0))
        self.tool = None
        self.emit(ev)

    def close(self):
        self.out()
        super().close()


class Pointer(_Device):
    """Absolute mouse spanning the desktop (for Wayland)."""

    BUTTONS = {1: BTN_LEFT, 2: BTN_MIDDLE, 3: BTN_RIGHT}

    def __init__(self, bounds):
        self.bounds = bounds
        super().__init__("DroidPane Pointer", 0x0202, ev=(EV_KEY, EV_ABS, EV_REL),
                         keys=(BTN_LEFT, BTN_RIGHT, BTN_MIDDLE), rels=(REL_WHEEL, REL_HWHEEL),
                         abses=((ABS_X, 0, ABS_MAX, 0), (ABS_Y, 0, ABS_MAX, 0)), props=(INPUT_PROP_POINTER,))

    def move(self, x, y):
        x0, y0, w, h = self.bounds
        self.emit([(EV_ABS, ABS_X, _scale(x, x0, w)), (EV_ABS, ABS_Y, _scale(y, y0, h))])

    def button(self, n, down):
        if n in self.BUTTONS:
            self.emit([(EV_KEY, self.BUTTONS[n], int(down))])

    def wheel(self, ticks):
        self.emit([(EV_REL, REL_WHEEL, int(ticks))])


# ---- keyboard ---------------------------------------------------------------------------
# X keysym names and characters -> Linux key codes, US layout. (code, needs_shift)
_K = {"Escape": 1, "BackSpace": 14, "Tab": 15, "Return": 28, "Control_L": 29, "Shift_L": 42, "Alt_L": 56,
      "space": 57, "Caps_Lock": 58, "F1": 59, "F2": 60, "F3": 61, "F4": 62, "F5": 63, "F6": 64, "F7": 65,
      "F8": 66, "F9": 67, "F10": 68, "F11": 87, "F12": 88, "Home": 102, "Up": 103, "Prior": 104, "Left": 105,
      "Right": 106, "End": 107, "Down": 108, "Next": 109, "Insert": 110, "Delete": 111, "Super_L": 125,
      "Menu": 127, "Print": 99}
_ROW = {"1234567890": 2, "qwertyuiop": 16, "asdfghjkl": 30, "zxcvbnm": 44}
_CHARS = {}
for _row, _start in _ROW.items():
    for _i, _c in enumerate(_row):
        _CHARS[_c] = (_start + _i, False)
for _c in "abcdefghijklmnopqrstuvwxyz":
    _CHARS[_c.upper()] = (_CHARS[_c][0], True)
_CHARS.update({"-": (12, False), "=": (13, False), "[": (26, False), "]": (27, False), ";": (39, False),
               "'": (40, False), "`": (41, False), "\\": (43, False), ",": (51, False), ".": (52, False),
               "/": (53, False), " ": (57, False), "\n": (28, False), "\t": (15, False)})
for _plain, _shifted in zip("1234567890-=[];'`\\,./", "!@#$%^&*()_+{}:\"~|<>?"):
    _CHARS[_shifted] = (_CHARS[_plain][0], True)
MODS = {"ctrl": 29, "alt": 56, "shift": 42, "super": 125, "meta": 125}


class Keyboard(_Device):
    def __init__(self):
        codes = sorted({c for c, _ in _CHARS.values()} | set(_K.values()))
        super().__init__("DroidPane Keyboard", 0x0203, ev=(EV_KEY,), keys=codes)

    @staticmethod
    def lookup(name):
        if name in _K:
            return _K[name], False
        if name in _CHARS:
            return _CHARS[name]
        if name.lower() in MODS:
            return MODS[name.lower()], False
        return None, False

    def _tap(self, code, mods):
        for m in mods:
            self.emit([(EV_KEY, m, 1)])
        self.emit([(EV_KEY, code, 1)])
        self.emit([(EV_KEY, code, 0)])
        for m in reversed(mods):
            self.emit([(EV_KEY, m, 0)])

    def combo(self, spec):
        parts = [p for p in spec.split("+") if p]
        if not parts:
            return False
        mods = [MODS[p.lower()] for p in parts[:-1] if p.lower() in MODS]
        code, shift = self.lookup(parts[-1])
        if code is None:
            return False
        if shift and MODS["shift"] not in mods:
            mods.append(MODS["shift"])
        self._tap(code, mods)
        return True

    def type_text(self, text):
        for ch in text[:2000]:
            code, shift = self.lookup(ch)
            if code is not None:
                self._tap(code, [MODS["shift"]] if shift else [])

    def zoom(self, ticks, pointer=None):
        self.emit([(EV_KEY, MODS["ctrl"], 1)])
        if pointer:
            pointer.wheel(ticks)
        self.emit([(EV_KEY, MODS["ctrl"], 0)])
