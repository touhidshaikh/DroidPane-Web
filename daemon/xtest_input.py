"""Pointer injection through the X11 XTest extension, using only libX11/libXtst via ctypes.

Unlike a uinput "tablet", XTest takes exact screen pixel coordinates, so there is no
guessing how X scales a virtual device across several monitors. It needs no /dev/uinput
permission either.
"""
import ctypes
import ctypes.util


class XTest:
    def __init__(self, display=None):
        x11, xtst = ctypes.util.find_library("X11"), ctypes.util.find_library("Xtst")
        if not x11 or not xtst:
            raise RuntimeError("libX11/libXtst not found (Debian/Kali: sudo apt install libxtst6)")
        self._x, self._t = ctypes.CDLL(x11), ctypes.CDLL(xtst)
        x, t = self._x, self._t
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XFlush.argtypes = [ctypes.c_void_p]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong] + [ctypes.c_void_p] * 7
        t.XTestQueryExtension.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_int)] * 4
        t.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

        x.XStringToKeysym.restype = ctypes.c_ulong
        x.XStringToKeysym.argtypes = [ctypes.c_char_p]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XKeycodeToKeysym.restype = ctypes.c_ulong
        x.XKeycodeToKeysym.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_int]
        t.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]

        self.dpy = x.XOpenDisplay(display.encode() if display else None)
        if not self.dpy:
            raise RuntimeError("cannot open the X display (is DISPLAY/XAUTHORITY right when using sudo?)")
        a = [ctypes.c_int() for _ in range(4)]
        if not t.XTestQueryExtension(self.dpy, *[ctypes.byref(v) for v in a]):
            raise RuntimeError("the X server has no XTest extension")

    def move(self, px, py):
        self._t.XTestFakeMotionEvent(self.dpy, -1, int(px), int(py), 0)
        self._x.XFlush(self.dpy)

    def button(self, n, down):
        """X button numbers: 1 left, 2 middle, 3 right, 4 wheel up, 5 wheel down."""
        self._t.XTestFakeButtonEvent(self.dpy, n, 1 if down else 0, 0)
        self._x.XFlush(self.dpy)

    def wheel(self, ticks):
        n = 4 if ticks > 0 else 5
        for _ in range(abs(int(ticks))):
            self._t.XTestFakeButtonEvent(self.dpy, n, 1, 0)
            self._t.XTestFakeButtonEvent(self.dpy, n, 0, 0)
        self._x.XFlush(self.dpy)

    # -- keyboard -----------------------------------------------------------------
    MODS = {"ctrl": "Control_L", "alt": "Alt_L", "shift": "Shift_L", "super": "Super_L", "meta": "Super_L"}

    def keycode(self, name):
        """(keycode, needs_shift) for an X keysym name such as 'Left' or 'a'; (0, False) if unmapped."""
        sym = self._x.XStringToKeysym(name.encode())
        if not sym and len(name) == 1:
            sym = 0x01000000 + ord(name)  # Unicode keysym
        if not sym:
            return 0, False
        kc = self._x.XKeysymToKeycode(self.dpy, sym)
        if not kc:
            return 0, False
        return kc, bool(self._x.XKeycodeToKeysym(self.dpy, kc, 0) != sym)

    def _key(self, kc, down):
        self._t.XTestFakeKeyEvent(self.dpy, kc, 1 if down else 0, 0)

    def combo(self, spec):
        """Press and release e.g. 'ctrl+alt+Left' or 'Escape'. Returns False if a key is unknown."""
        parts = [p for p in spec.split("+") if p]
        if not parts:
            return False
        mods = [self.keycode(self.MODS[p.lower()])[0] for p in parts[:-1] if p.lower() in self.MODS]
        kc, shift = self.keycode(parts[-1])
        if not kc:
            return False
        if shift:
            mods.append(self.keycode("Shift_L")[0])
        for m in mods:
            self._key(m, True)
        self._key(kc, True)
        self._key(kc, False)
        for m in reversed(mods):
            self._key(m, False)
        self._x.XFlush(self.dpy)
        return True

    def type_text(self, text):
        for ch in text[:2000]:
            if ch == "\n":
                self.combo("Return")
            elif ch == "\t":
                self.combo("Tab")
            elif ch == " ":
                self.combo("space")
            else:
                self.combo(ch)

    def zoom(self, ticks):
        """Ctrl + wheel (browser / editor zoom)."""
        ctrl = self.keycode("Control_L")[0]
        self._key(ctrl, True)
        self.wheel(ticks)
        self._key(ctrl, False)
        self._x.XFlush(self.dpy)

    def pointer(self):
        """(x, y, button_mask) of the real pointer; used by tests."""
        v = [ctypes.c_int() for _ in range(2)]
        win = [ctypes.c_ulong() for _ in range(2)]
        rx, ry, wx, wy = (ctypes.c_int() for _ in range(4))
        mask = ctypes.c_uint()
        self._x.XQueryPointer(self.dpy, self._x.XDefaultRootWindow(self.dpy),
                              ctypes.byref(win[0]), ctypes.byref(win[1]), ctypes.byref(rx),
                              ctypes.byref(ry), ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask))
        return rx.value, ry.value, mask.value

    def close(self):
        if self.dpy:
            self._x.XCloseDisplay(self.dpy)
            self.dpy = None
