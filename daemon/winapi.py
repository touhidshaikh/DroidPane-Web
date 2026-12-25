"""Windows API calls used by DroidPane, through ctypes only (no extra packages): monitors, DXGI
output numbers, mouse, keyboard, pen, clipboard and sound capture."""
import ctypes
import logging
import threading
import time
import uuid
from ctypes import wintypes as w

log = logging.getLogger("droidpane")

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ULONG_PTR = ctypes.c_size_t


def dpi_aware():
    """Work in real pixels on every monitor; without this Windows lies about positions when a
    monitor is scaled (125 %, 150 % ...) and touches would land beside the finger."""
    try:
        f = user32.SetProcessDpiAwarenessContext
        f.argtypes, f.restype = [ctypes.c_void_p], w.BOOL
        if f(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    user32.SetProcessDPIAware()


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


# ---- monitors ---------------------------------------------------------------------------
class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("DeviceName", w.WCHAR * 32), ("DeviceString", w.WCHAR * 128),
                ("StateFlags", w.DWORD), ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128)]


class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", w.WCHAR * 32), ("dmSpecVersion", w.WORD), ("dmDriverVersion", w.WORD),
                ("dmSize", w.WORD), ("dmDriverExtra", w.WORD), ("dmFields", w.DWORD),
                ("dmPositionX", w.LONG), ("dmPositionY", w.LONG), ("dmDisplayOrientation", w.DWORD),
                ("dmDisplayFixedOutput", w.DWORD), ("dmColor", w.SHORT), ("dmDuplex", w.SHORT),
                ("dmYResolution", w.SHORT), ("dmTTOption", w.SHORT), ("dmCollate", w.SHORT),
                ("dmFormName", w.WCHAR * 32), ("dmLogPixels", w.WORD), ("dmBitsPerPel", w.DWORD),
                ("dmPelsWidth", w.DWORD), ("dmPelsHeight", w.DWORD), ("dmDisplayFlags", w.DWORD),
                ("dmDisplayFrequency", w.DWORD), ("dmICMMethod", w.DWORD), ("dmICMIntent", w.DWORD),
                ("dmMediaType", w.DWORD), ("dmDitherType", w.DWORD), ("dmReserved1", w.DWORD),
                ("dmReserved2", w.DWORD), ("dmPanningWidth", w.DWORD), ("dmPanningHeight", w.DWORD)]


user32.EnumDisplayDevicesW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), w.DWORD]
user32.EnumDisplaySettingsExW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.POINTER(DEVMODEW), w.DWORD]
user32.ChangeDisplaySettingsExW.argtypes = [w.LPCWSTR, ctypes.POINTER(DEVMODEW), w.HWND, w.DWORD, w.LPVOID]
user32.ChangeDisplaySettingsExW.restype = w.LONG
ATTACHED, PRIMARY = 0x1, 0x4
CURRENT = 0xFFFFFFFF
DM_POSITION, DM_PELSWIDTH, DM_PELSHEIGHT, DM_FREQUENCY = 0x20, 0x80000, 0x100000, 0x400000
CDS_UPDATEREGISTRY, CDS_NORESET = 0x1, 0x10000000


def outputs():
    """Every graphics output: name (\\\\.\\DISPLAY1), attached or not, geometry in real pixels, and
    the name and hardware id of the card behind it."""
    outs, i = [], 0
    while True:
        d = DISPLAY_DEVICEW()
        d.cb = ctypes.sizeof(d)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(d), 0):
            return outs
        i += 1
        geom = None
        if d.StateFlags & ATTACHED:
            m = DEVMODEW()
            m.dmSize = ctypes.sizeof(m)
            if user32.EnumDisplaySettingsExW(d.DeviceName, CURRENT, ctypes.byref(m), 0) and m.dmPelsWidth:
                geom = (m.dmPositionX, m.dmPositionY, m.dmPelsWidth, m.dmPelsHeight)
        outs.append({"name": d.DeviceName, "connected": geom is not None, "geom": geom,
                     "primary": bool(d.StateFlags & PRIMARY), "card": d.DeviceString, "id": d.DeviceID})


def set_mode(name, width, height, hz=60, pos=None):
    """Attach the output and/or set its size. True on success."""
    m = DEVMODEW()
    m.dmSize = ctypes.sizeof(m)
    m.dmPelsWidth, m.dmPelsHeight, m.dmDisplayFrequency = width, height, hz
    m.dmFields = DM_PELSWIDTH | DM_PELSHEIGHT | DM_FREQUENCY
    if pos:
        m.dmPositionX, m.dmPositionY = pos
        m.dmFields |= DM_POSITION
    r = user32.ChangeDisplaySettingsExW(name, ctypes.byref(m), None, CDS_UPDATEREGISTRY | CDS_NORESET, None)
    if r == 0:
        r = user32.ChangeDisplaySettingsExW(None, None, None, 0, None)
    if r != 0:
        log.debug("setting %s to %dx%d@%d failed: %d", name, width, height, hz, r)
    return r == 0


def extend_desktop():
    """What Win+P > Extend does."""
    SDC_APPLY, SDC_TOPOLOGY_EXTEND = 0x80, 0x4
    return user32.SetDisplayConfig(0, None, 0, None, SDC_APPLY | SDC_TOPOLOGY_EXTEND) == 0


# ---- COM / DXGI -------------------------------------------------------------------------
class GUID(ctypes.Structure):
    _fields_ = [("b", ctypes.c_ubyte * 16)]

    def __init__(self, s):
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(s).bytes_le))


class Com:
    """A COM pointer with calls by vtable index."""

    def __init__(self, ptr):
        self.p = ptr

    def call(self, index, *args, types=()):
        vt = ctypes.cast(self.p, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        proto = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)
        return proto(vt[index])(self.p, *args) & 0xFFFFFFFF

    def release(self):
        if self.p:
            self.call(2)
            self.p = None


class DXGI_ADAPTER_DESC(ctypes.Structure):
    _fields_ = [("Description", w.WCHAR * 128), ("VendorId", w.UINT), ("DeviceId", w.UINT),
                ("SubSysId", w.UINT), ("Revision", w.UINT), ("DedicatedVideoMemory", ctypes.c_size_t),
                ("DedicatedSystemMemory", ctypes.c_size_t), ("SharedSystemMemory", ctypes.c_size_t),
                ("AdapterLuid", ctypes.c_int64)]


class DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", w.WCHAR * 32), ("DesktopCoordinates", w.RECT), ("AttachedToDesktop", w.BOOL),
                ("Rotation", w.UINT), ("Monitor", w.HMONITOR)]


def dxgi_outputs():
    """{'\\\\.\\DISPLAY1': {'adapter': 0, 'output': 0, 'vendor': 0x10de, 'gpu': 'NVIDIA ...', 'hmonitor': n}}.
    ffmpeg's ddagrab wants these two numbers; they change whenever a monitor comes or goes."""
    found = {}
    try:
        create = ctypes.WinDLL("dxgi").CreateDXGIFactory1
    except (OSError, AttributeError):
        return found
    create.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    fp = ctypes.c_void_p()
    iid = GUID("770aae78-f26f-4dba-a829-253c83d1b387")
    if create(ctypes.byref(iid), ctypes.byref(fp)) != 0:
        return found
    factory, ptr_t = Com(fp), ctypes.POINTER(ctypes.c_void_p)
    ai = 0
    while True:
        ap = ctypes.c_void_p()
        if factory.call(7, ai, ctypes.byref(ap), types=(w.UINT, ptr_t)) != 0:
            break
        adapter, ad = Com(ap), DXGI_ADAPTER_DESC()
        adapter.call(8, ctypes.byref(ad), types=(ctypes.POINTER(DXGI_ADAPTER_DESC),))
        oi = 0
        while True:
            op = ctypes.c_void_p()
            if adapter.call(7, oi, ctypes.byref(op), types=(w.UINT, ptr_t)) != 0:
                break
            out, od = Com(op), DXGI_OUTPUT_DESC()
            out.call(7, ctypes.byref(od), types=(ctypes.POINTER(DXGI_OUTPUT_DESC),))
            out.release()
            found[od.DeviceName] = {"adapter": ai, "output": oi, "vendor": ad.VendorId, "gpu": ad.Description,
                                    "hmonitor": od.Monitor or 0}
            oi += 1
        adapter.release()
        ai += 1
    factory.release()
    return found


# ---- mouse and keyboard --------------------------------------------------------------------
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", w.LONG), ("dy", w.LONG), ("mouseData", w.DWORD), ("dwFlags", w.DWORD),
                ("time", w.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", w.WORD), ("wScan", w.WORD), ("dwFlags", w.DWORD), ("time", w.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", w.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = [w.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.VkKeyScanW.argtypes, user32.VkKeyScanW.restype = [w.WCHAR], w.SHORT
user32.MapVirtualKeyW.argtypes = [w.UINT, w.UINT]
MOVE, ABSOLUTE, VIRTUALDESK, WHEEL = 0x1, 0x8000, 0x4000, 0x800
BUTTONS = {1: (0x2, 0x4), 2: (0x20, 0x40), 3: (0x8, 0x10)}
KEYUP, EXTENDED, UNICODE = 0x2, 0x1, 0x4


def send_inputs(items):
    arr = (INPUT * len(items))(*items)
    n = user32.SendInput(len(items), arr, ctypes.sizeof(INPUT))
    if n != len(items):
        log.debug("SendInput sent %d of %d (error %d)", n, len(items), ctypes.get_last_error())
    return n == len(items)


def _mouse(flags, dx=0, dy=0, data=0):
    i = INPUT(type=0)
    i.u.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, 0)
    return i


def _key(vk, down, scan=None, flags=0):
    i = INPUT(type=1)
    if scan is None:
        scan = user32.MapVirtualKeyW(vk, 0)
    i.u.ki = KEYBDINPUT(vk, scan, flags | (0 if down else KEYUP), 0, 0)
    return i


def virtual_screen():
    """(x, y, w, h) of all monitors together."""
    return tuple(user32.GetSystemMetrics(n) for n in (76, 77, 78, 79))


class Mouse:
    def move(self, x, y):
        vx, vy, vw, vh = virtual_screen()
        # Windows maps 0..65535 onto the desktop as floor(n * size / 65536): aim at pixel centres
        nx = int(((int(x) - vx) * 65536 + 32768) / max(vw, 1))
        ny = int(((int(y) - vy) * 65536 + 32768) / max(vh, 1))
        send_inputs([_mouse(MOVE | ABSOLUTE | VIRTUALDESK, nx, ny)])

    def button(self, n, down):
        if n in BUTTONS:
            send_inputs([_mouse(BUTTONS[n][0 if down else 1])])

    def wheel(self, ticks):
        send_inputs([_mouse(WHEEL, data=int(ticks) * 120)])


VK = {"BackSpace": 0x08, "Tab": 0x09, "Return": 0x0D, "Escape": 0x1B, "space": 0x20, "Prior": 0x21, "Next": 0x22,
      "End": 0x23, "Home": 0x24, "Left": 0x25, "Up": 0x26, "Right": 0x27, "Down": 0x28, "Print": 0x2C,
      "Insert": 0x2D, "Delete": 0x2E, "Menu": 0x5D, "Caps_Lock": 0x14,
      "Control_L": 0xA2, "Alt_L": 0xA4, "Shift_L": 0xA0, "Super_L": 0x5B,
      **{f"F{n}": 0x6F + n for n in range(1, 13)}}
MODS = {"ctrl": 0xA2, "alt": 0xA4, "shift": 0xA0, "super": 0x5B, "meta": 0x5B}
EXT_KEYS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5D}
# the app's gestures use the Linux desktop shortcuts; the same actions on Windows
SHORTCUTS = {"ctrl+alt+Left": "super+ctrl+Left", "ctrl+alt+Right": "super+ctrl+Right"}


class Keyboard:
    @staticmethod
    def lookup(name):
        """(virtual key, modifiers it needs) or (None, [])."""
        if name in VK:
            return VK[name], []
        if name.lower() in MODS:
            return MODS[name.lower()], []
        if len(name) == 1:
            r = user32.VkKeyScanW(name)
            if r != -1:
                shift = r >> 8
                return r & 0xFF, [m for bit, m in ((1, 0xA0), (2, 0xA2), (4, 0xA4)) if shift & bit]
        return None, []

    @staticmethod
    def _ev(vk, down):
        return _key(vk, down, flags=EXTENDED if vk in EXT_KEYS else 0)

    def combo(self, spec):
        spec = SHORTCUTS.get(spec, spec)
        parts = [p for p in spec.split("+") if p] or (["+"] if spec else [])
        if spec.endswith("++"):
            parts.append("+")
        if not parts:
            return False
        mods = [MODS[p.lower()] for p in parts[:-1] if p.lower() in MODS]
        vk, extra = self.lookup(parts[-1])
        if vk is None:
            if not mods and len(parts[-1]) == 1:
                self.type_text(parts[-1])  # a character this keyboard layout does not have
                return True
            return False
        mods += [m for m in extra if m not in mods]
        send_inputs([self._ev(m, True) for m in mods] + [self._ev(vk, True), self._ev(vk, False)]
                    + [self._ev(m, False) for m in reversed(mods)])
        return True

    def type_text(self, text):
        """Types any language: characters are sent as Unicode, not as keys of a certain layout."""
        for ch in text[:2000]:
            if ch in "\n\t":
                self.combo("Return" if ch == "\n" else "Tab")
                continue
            raw = ch.encode("utf-16-le")
            units = [int.from_bytes(raw[i:i + 2], "little") for i in range(0, len(raw), 2)]
            send_inputs([_key(0, True, u, UNICODE) for u in units] + [_key(0, False, u, UNICODE) for u in units])

    def zoom(self, ticks, mouse):
        send_inputs([self._ev(MODS["ctrl"], True)])
        mouse.wheel(ticks)
        send_inputs([self._ev(MODS["ctrl"], False)])


# ---- pen --------------------------------------------------------------------------------------
class POINTER_INFO(ctypes.Structure):
    _fields_ = [("pointerType", ctypes.c_uint32), ("pointerId", ctypes.c_uint32), ("frameId", ctypes.c_uint32),
                ("pointerFlags", ctypes.c_uint32), ("sourceDevice", w.HANDLE), ("hwndTarget", w.HWND),
                ("ptPixelLocation", w.POINT), ("ptHimetricLocation", w.POINT),
                ("ptPixelLocationRaw", w.POINT), ("ptHimetricLocationRaw", w.POINT), ("dwTime", w.DWORD),
                ("historyCount", ctypes.c_uint32), ("InputData", ctypes.c_int32), ("dwKeyStates", w.DWORD),
                ("PerformanceCount", ctypes.c_uint64), ("ButtonChangeType", ctypes.c_int)]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("touchFlags", ctypes.c_uint32), ("touchMask", ctypes.c_uint32),
                ("rcContact", w.RECT), ("rcContactRaw", w.RECT), ("orientation", ctypes.c_uint32),
                ("pressure", ctypes.c_uint32)]


class POINTER_PEN_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("penFlags", ctypes.c_uint32), ("penMask", ctypes.c_uint32),
                ("pressure", ctypes.c_uint32), ("rotation", ctypes.c_uint32), ("tiltX", ctypes.c_int32),
                ("tiltY", ctypes.c_int32)]


class _POINTERUNION(ctypes.Union):
    _fields_ = [("touchInfo", POINTER_TOUCH_INFO), ("penInfo", POINTER_PEN_INFO)]


class POINTER_TYPE_INFO(ctypes.Structure):
    _fields_ = [("type", ctypes.c_uint32), ("u", _POINTERUNION)]


PT_PEN = 3
INRANGE, INCONTACT, FIRSTBUTTON, SECONDBUTTON = 0x2, 0x4, 0x10, 0x20
DOWN, UPDATE, UP = 0x10000, 0x20000, 0x40000
PEN_BARREL, PEN_INVERTED, PEN_ERASER = 0x1, 0x2, 0x4
MASK_PRESSURE_TILT = 0x1 | 0x4 | 0x8


class Pen:
    """A pen with pressure (Windows Ink). Windows drops an injected pen that stays silent, so the
    last state is repeated while the pen is held still."""

    REPEAT = 0.05

    def __init__(self):
        try:
            create = user32.CreateSyntheticPointerDevice
            self._inject = user32.InjectSyntheticPointerInput
            self._destroy = user32.DestroySyntheticPointerDevice
        except AttributeError:
            raise OSError("this Windows version has no pen input (needs Windows 10 version 1809 or later)") from None
        create.argtypes, create.restype = [ctypes.c_uint32, w.ULONG, ctypes.c_int], w.HANDLE
        self._inject.argtypes = [w.HANDLE, ctypes.POINTER(POINTER_TYPE_INFO), ctypes.c_uint32]
        self._destroy.argtypes, self._destroy.restype = [w.HANDLE], None
        self.dev = create(PT_PEN, 1, 1)  # POINTER_FEEDBACK_DEFAULT
        if not self.dev:
            raise OSError(f"Windows refused to create the pen (error {ctypes.get_last_error()})")
        self.lock = threading.Lock()
        self.near = self.touching = False
        self.last = None  # (time, state) to repeat
        self.closed = threading.Event()
        threading.Thread(target=self._repeat, daemon=True).start()

    @staticmethod
    def frame(flags, x, y, pressure, tx, ty, eraser, barrel):
        """The structure Windows expects. Positions count from the top-left of the whole desktop."""
        vx, vy, _, _ = virtual_screen()
        t = POINTER_TYPE_INFO(type=PT_PEN)
        p = t.u.penInfo
        p.pointerInfo.pointerType = PT_PEN
        if flags & INCONTACT:
            flags |= FIRSTBUTTON | (SECONDBUTTON if barrel else 0)
        p.pointerInfo.pointerFlags = flags
        p.pointerInfo.ptPixelLocation = w.POINT(int(x) - vx, int(y) - vy)
        p.penFlags = (PEN_BARREL if barrel else 0) | ((PEN_INVERTED | (PEN_ERASER if flags & INCONTACT else 0))
                                                      if eraser else 0)
        p.penMask = MASK_PRESSURE_TILT
        p.pressure = min(1024, max(0, round(pressure * 1024))) if flags & INCONTACT else 0
        p.tiltX, p.tiltY = max(-90, min(90, int(tx))), max(-90, min(90, int(ty)))
        return t

    def _send(self, flags, *state):
        t = self.frame(flags, *state)
        if not self._inject(self.dev, ctypes.byref(t), 1):
            log.debug("pen input refused (error %d)", ctypes.get_last_error())

    def update(self, x, y, pressure=0.0, tx=0.0, ty=0.0, touching=False, eraser=False, barrel=False):
        state = (x, y, max(pressure, 0.001) if touching else 0.0, tx, ty, eraser, barrel)
        with self.lock:
            if touching:
                if not self.near:  # Windows wants to see the pen hover before it lands
                    self._send(INRANGE | UPDATE, *state)
                self._send(INRANGE | INCONTACT | (UPDATE if self.touching else DOWN), *state)
            else:
                self._send(INRANGE | (UP if self.touching else UPDATE), *state)
            self.near, self.touching = True, touching
            self.last = (time.monotonic(), state)

    def _out(self):
        if self.near and self.last:
            if self.touching:
                self._send(INRANGE | UP, *self.last[1])
            self._send(UPDATE, *self.last[1])
        self.near = self.touching = False
        self.last = None

    def out(self):
        with self.lock:
            self._out()

    def _repeat(self):
        while not self.closed.wait(self.REPEAT):
            with self.lock:
                if self.last and self.touching and time.monotonic() - self.last[0] >= self.REPEAT:
                    self._send(INRANGE | INCONTACT | UPDATE, *self.last[1])

    def close(self):
        self.closed.set()
        with self.lock:
            self._out()
            if self.dev:
                self._destroy(self.dev)
                self.dev = None


# ---- clipboard ---------------------------------------------------------------------------------
CF_UNICODETEXT, GMEM_MOVEABLE = 13, 0x2
user32.OpenClipboard.argtypes = [w.HWND]
user32.GetClipboardData.argtypes, user32.GetClipboardData.restype = [w.UINT], w.HANDLE
user32.SetClipboardData.argtypes, user32.SetClipboardData.restype = [w.UINT, w.HANDLE], w.HANDLE
user32.GetClipboardSequenceNumber.restype = w.DWORD
kernel32.GlobalAlloc.argtypes, kernel32.GlobalAlloc.restype = [w.UINT, ctypes.c_size_t], w.HGLOBAL
kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [w.HGLOBAL], w.LPVOID
kernel32.GlobalUnlock.argtypes = [w.HGLOBAL]
kernel32.GlobalSize.argtypes, kernel32.GlobalSize.restype = [w.HGLOBAL], ctypes.c_size_t
kernel32.GlobalFree.argtypes = [w.HGLOBAL]


def _open_clipboard():
    for _ in range(10):  # another program may hold it for a moment
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def clipboard_get():
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT) or not _open_clipboard():
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        p = kernel32.GlobalLock(h) if h else None
        if not p:
            return ""
        try:
            raw = ctypes.string_at(p, kernel32.GlobalSize(h) & ~1)
        finally:
            kernel32.GlobalUnlock(h)
        return raw.decode("utf-16-le", "replace").split("\0", 1)[0].replace("\r\n", "\n")
    finally:
        user32.CloseClipboard()


def clipboard_set(text):
    raw = (text.replace("\r\n", "\n").replace("\n", "\r\n") + "\0").encode("utf-16-le", "replace")
    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(raw))
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, raw, len(raw))
        kernel32.GlobalUnlock(h)
        if not user32.SetClipboardData(CF_UNICODETEXT, h):
            kernel32.GlobalFree(h)
            return False
        return True
    finally:
        user32.CloseClipboard()


def clipboard_serial():
    return user32.GetClipboardSequenceNumber()


# ---- sound: WASAPI loopback -----------------------------------------------------------------------
class WAVEFORMATEX(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("wFormatTag", w.WORD), ("nChannels", w.WORD), ("nSamplesPerSec", w.DWORD),
                ("nAvgBytesPerSec", w.DWORD), ("nBlockAlign", w.WORD), ("wBitsPerSample", w.WORD),
                ("cbSize", w.WORD)]


LOOPBACK, AUTOCONVERT, SRC_QUALITY = 0x20000, 0x80000000, 0x08000000
BUF_SILENT = 0x2
RATE, FRAME = 48000, 4  # 16-bit stereo


class Loopback:
    """Records what the default speakers play, converted by Windows to 48 kHz 16-bit stereo.
    Use from one thread. read() returns b"" when nothing is playing."""

    def __init__(self):
        self.ole = ctypes.WinDLL("ole32")
        self.ole.CoInitializeEx.argtypes = [ctypes.c_void_p, w.DWORD]
        self.ole.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.c_void_p,
                                              ctypes.POINTER(ctypes.c_void_p)]
        self.ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        self.ole.CoInitializeEx(None, 0)
        self.enum = self.client = self.cap = None
        try:
            p = ctypes.c_void_p()
            self._ok(self.ole.CoCreateInstance(
                ctypes.byref(GUID("BCDE0395-E52F-467C-8E3D-C4579291692E")), None, 0x17,
                ctypes.byref(GUID("A95664D2-9614-4F35-A746-DE8DB63617E6")), ctypes.byref(p)), "no sound system")
            self.enum = Com(p)
            self.device_id = None
            dev, self.device_id = self._default()
            if not dev:
                raise OSError("this PC has no speakers or headphones enabled")
            p = ctypes.c_void_p()
            hr = dev.call(3, ctypes.byref(GUID("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")), 0x17, None, ctypes.byref(p),
                          types=(ctypes.c_void_p, w.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)))
            dev.release()
            self._ok(hr, "cannot open the speakers")
            self.client = Com(p)
            fmt = WAVEFORMATEX(1, 2, RATE, RATE * FRAME, FRAME, 16, 0)
            self._ok(self.client.call(3, 0, LOOPBACK | AUTOCONVERT | SRC_QUALITY, 1_000_000, 0, ctypes.byref(fmt), None,
                                      types=(ctypes.c_int, w.DWORD, ctypes.c_int64, ctypes.c_int64,
                                             ctypes.c_void_p, ctypes.c_void_p)), "cannot record the speakers")
            p = ctypes.c_void_p()
            self._ok(self.client.call(14, ctypes.byref(GUID("C8ADBD64-E71E-48A0-A4DE-185C395CD317")), ctypes.byref(p),
                                      types=(ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))), "no capture service")
            self.cap = Com(p)
            self._ok(self.client.call(10), "cannot start recording")
        except OSError:
            self.close()
            raise

    @staticmethod
    def _ok(hr, what):
        hr &= 0xFFFFFFFF
        if hr & 0x80000000:
            raise OSError(f"{what} (0x{hr:08X})")

    def _default(self):
        p = ctypes.c_void_p()
        if self.enum.call(4, 0, 0, ctypes.byref(p),
                          types=(ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))) != 0:
            return None, None
        dev, s = Com(p), ctypes.c_void_p()
        dev.call(5, ctypes.byref(s), types=(ctypes.POINTER(ctypes.c_void_p),))
        name = ctypes.wstring_at(s.value) if s.value else ""
        self.ole.CoTaskMemFree(s)
        return dev, name

    def device_changed(self):
        dev, name = self._default()
        if dev:
            dev.release()
        return name != self.device_id

    def read(self):
        out = []
        while True:
            n = ctypes.c_uint32()
            self._ok(self.cap.call(5, ctypes.byref(n), types=(ctypes.POINTER(ctypes.c_uint32),)), "speakers went away")
            if not n.value:
                return b"".join(out)
            data, frames, flags = ctypes.c_void_p(), ctypes.c_uint32(), w.DWORD()
            self._ok(self.cap.call(3, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags), None, None,
                                   types=(ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_uint32),
                                          ctypes.POINTER(w.DWORD), ctypes.c_void_p, ctypes.c_void_p)),
                     "speakers went away")
            size = frames.value * FRAME
            if size:
                out.append(bytes(size) if flags.value & BUF_SILENT else ctypes.string_at(data.value, size))
            self.cap.call(4, frames.value, types=(ctypes.c_uint32,))

    def close(self):
        if self.client:
            self.client.call(11)
        for c in (self.cap, self.client, self.enum):
            if c:
                c.release()
        self.cap = self.client = self.enum = None
