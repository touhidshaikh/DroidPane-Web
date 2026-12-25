"""Windows side of the DroidPane daemon (Windows 10 version 2004 or later, and Windows 11). Same
names as host_linux.py.

Virtual monitor: the signed, open-source Virtual Display Driver (github.com/VirtualDrivers). Its
"reload settings" command does not work reliably, so DroidPane writes the tablet's resolution to
the driver's settings file and switches the device on when a tablet connects, and off again when it
leaves: the extra monitor only exists while it is being used. This needs administrator rights.

Capture: ffmpeg grabs that one monitor, on the GPU where possible, with slower ways as fallback.
"""
import array
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import winreg

import winapi
from encoder import NO_WINDOW, Encoder

log = logging.getLogger("droidpane")
HERE = os.path.dirname(os.path.abspath(__file__))
ENCODERS = ["auto", "nvenc", "amf", "qsv", "x264"]
MODES = ["auto", "virtual", "mirror"]
AUDIO_HINT = "Audio on. The tablet plays what your PC speakers play."
QUIT_WAIT = 12.0
QUIT_ON_EOF = True      # never leave a virtual monitor behind when the desktop app goes away
HARDWARE_ID = "root\\mttvdd"
SETTINGS_DIR = r"C:\VirtualDisplayDriver"
FIREWALL_RULE = "DroidPane"
DESK = None


def run(cmd, timeout=30):
    log.debug("run: %s", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout,
                          creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)


def ffmpeg_path():
    """ffmpeg.exe shipped next to DroidPane, else the one on PATH, else the imageio-ffmpeg package."""
    for c in (os.path.join(HERE, "ffmpeg.exe"), os.path.join(os.path.dirname(HERE), "ffmpeg.exe"),
              shutil.which("ffmpeg")):
        if c and os.path.isfile(c):
            return c
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return None


# ---- monitors -------------------------------------------------------------------------------
class Desktop:
    session, backend, wayland = "windows", "win32", False

    @staticmethod
    def outputs(probe=False):
        return winapi.outputs()

    @staticmethod
    def bounds():
        return winapi.virtual_screen()


def init(_args=None):
    global DESK
    winapi.dpi_aware()
    DESK = Desktop()
    return DESK


def driver_devices():
    """Device instance ids of the Virtual Display Driver, e.g. ROOT\\DISPLAY\\0000."""
    found, base = [], r"SYSTEM\CurrentControlSet\Enum\ROOT\DISPLAY"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base) as k:
            for i in range(winreg.QueryInfoKey(k)[0]):
                name = winreg.EnumKey(k, i)
                try:
                    with winreg.OpenKey(k, name) as d:
                        ids = winreg.QueryValueEx(d, "HardwareID")[0]
                except OSError:
                    continue
                if HARDWARE_ID in [str(x).lower() for x in ids]:
                    found.append(rf"ROOT\DISPLAY\{name}")
    except OSError:
        pass
    return found


def set_driver(on):
    """Switch the virtual monitor device on or off. Raises RuntimeError with a readable reason."""
    devs = driver_devices()
    if not devs:
        raise RuntimeError("the virtual display driver is not installed (run install-driver.ps1)")
    for dev in devs[:1] if on else devs:
        r = run(["pnputil", "/enable-device" if on else "/disable-device", dev])
        if r.returncode not in (0, 3010) and on:
            if not winapi.is_admin():
                raise RuntimeError("DroidPane needs administrator rights to switch the virtual monitor on")
            raise RuntimeError(f"Windows could not enable the virtual monitor: {(r.stdout or r.stderr).strip()[-200:]}")
        log.debug("driver %s %s: %d", dev, "on" if on else "off", r.returncode)


def is_virtual(o):
    return "mttvdd" in o["id"].lower() or "virtual display driver" in o["card"].lower()


def settings_path():
    folder = SETTINGS_DIR
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\MikeTheTech\VirtualDisplayDriver") as k:
            folder = winreg.QueryValueEx(k, "VDDPATH")[0] or folder
    except OSError:
        pass
    return os.path.join(folder, "vdd_settings.xml")


MINIMAL_SETTINGS = """<?xml version='1.0' encoding='utf-8'?>
<vdd_settings>
    <monitors>
        <count>1</count>
    </monitors>
    <gpu>
        <friendlyname>default</friendlyname>
    </gpu>
    <global>
    </global>
    <resolutions>
    </resolutions>
</vdd_settings>
"""


def edit_settings(xml, w, h, hz=60):
    """The driver's settings with one monitor whose preferred (first) mode is the tablet's. The
    other sections (colour, cursor, logging) stay as they are."""
    modes = [(w, h)] + [m for m in ((1920, 1080), (1280, 720)) if m != (w, h)]
    res = "".join(f"\n        <resolution>\n            <width>{a}</width>\n            <height>{b}</height>\n"
                  f"            <refresh_rate>{hz}</refresh_rate>\n        </resolution>" for a, b in modes)
    for pat, new in ((r"(<monitors>\s*<count>)[^<]*(</count>)", r"\g<1>1\g<2>"),
                     (r"(<global>).*?(</global>)", rf"\g<1>\n        <g_refresh_rate>{hz}</g_refresh_rate>\n    \g<2>"),
                     (r"(<resolutions>).*?(</resolutions>)", rf"\g<1>{res}\n    \g<2>")):
        xml, n = re.subn(pat, new, xml, count=1, flags=re.S)
        if not n:
            raise ValueError("unexpected settings file")
    return xml


def write_settings(w, h):
    path = settings_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    backup = path + ".before-droidpane"
    try:
        with open(path, encoding="utf-8-sig") as f:
            old = f.read()
        if not os.path.exists(backup):
            shutil.copy2(path, backup)
    except OSError:
        old = MINIMAL_SETTINGS
    try:
        new = edit_settings(old, w, h)
    except ValueError:
        log.warning("the driver's settings file looked unusual; writing a fresh one (old one kept as %s)", backup)
        new = edit_settings(MINIMAL_SETTINGS, w, h)
    with open(path, "w", encoding="utf-8") as f:
        f.write(new)


def right_edge(outs):
    return max((o["geom"][0] + o["geom"][2] for o in outs if o["geom"]), default=0)


class VirtualMonitor:
    """virtual: a real extended monitor from the Virtual Display Driver.
    mirror: shows one of the existing monitors (needs no driver)."""

    recapture = True

    def __init__(self):
        self.kind = self.rect = self.output_name = None
        self.on = False

    def create(self, w, h, a, progress=None):
        if a.mode != "mirror":
            try:
                self._virtual(w, h, a, progress)
                return self.rect
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                self.destroy()
                if a.mode == "virtual" or str(exc) == "cancelled":
                    raise
                log.warning("No virtual display (%s), so the tablet will MIRROR a real monitor.", exc)
        live = [o for o in DESK.outputs() if o["geom"] and (not a.mirror_output or o["name"] == a.mirror_output)]
        if not live:
            raise RuntimeError("no active monitor to mirror")
        pick = next((o for o in live if o["primary"]), live[0])
        self.kind, self.rect, self.output_name = "mirror", pick["geom"], pick["name"]
        log.info("mirroring %s (%dx%d%+d%+d)", pick["name"], pick["geom"][2], pick["geom"][3], *pick["geom"][:2])
        return self.rect

    def _virtual(self, w, h, a, progress):
        if not driver_devices():
            raise RuntimeError("the virtual display driver is not installed: run install-driver.ps1 "
                               "(or the DroidPane setup with 'virtual display driver' ticked)")
        t0 = time.time()
        set_driver(False)       # the driver reads its settings only when the device starts
        write_settings(w, h)
        self.on = True
        set_driver(True)
        asked = extended = False
        found = None
        while time.time() - t0 < 40:
            if getattr(a, "cancel", None) is not None and a.cancel.is_set():
                raise RuntimeError("cancelled")
            outs = DESK.outputs()
            mine = [o for o in outs if is_virtual(o)]
            up = next((o for o in mine if o["geom"]), None)
            waited = time.time() - t0
            if up:
                if up["geom"][2:] == (w, h):
                    found = up
                    break
                # Windows remembered another size: ask for the tablet's own
                if not winapi.set_mode(up["name"], w, h) and waited > 15:
                    log.warning("Windows keeps the virtual monitor at %dx%d; the picture will be scaled",
                                *up["geom"][2:])
                    found = up
                    break
            elif mine and waited > 3 and not asked:
                asked = True    # present but not part of the desktop: attach it on the right
                winapi.set_mode(mine[0]["name"], w, h, pos=(right_edge(outs), 0))
            elif waited > 8 and not extended:
                extended = True
                log.info("asking Windows to extend the desktop")
                winapi.extend_desktop()
            if progress:
                progress("Waiting for Windows to enable the new display...")
            time.sleep(0.5)
        if not found:
            raise RuntimeError("the virtual monitor did not appear. Press Win+P, choose Extend, and try again")
        self.kind, self.rect, self.output_name = "virtual", found["geom"], found["name"]
        if found["primary"]:
            log.warning("Windows made the tablet the MAIN display; change this in Settings > System > Display")
        log.info("virtual monitor %s active at %dx%d%+d%+d (after %.1fs)", found["name"], found["geom"][2],
                 found["geom"][3], found["geom"][0], found["geom"][1], time.time() - t0)

    def destroy(self):
        if self.on:
            self.on = False
            try:
                set_driver(False)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                log.warning("could not switch the virtual monitor off: %s", exc)
        self.kind = None


def cleanup():
    """Switch off a virtual monitor nobody is looking at."""
    if driver_devices() and winapi.is_admin():
        try:
            set_driver(False)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            log.debug("cleanup: %s", exc)


# ---- input -----------------------------------------------------------------------------------
class InputBackend:
    def __init__(self, a, want_pen):
        self.mouse, self.kbd, self.pen = winapi.Mouse(), winapi.Keyboard(), None
        self.move, self.button, self.wheel = self.mouse.move, self.mouse.button, self.mouse.wheel
        self.combo, self.type_text = self.kbd.combo, self.kbd.type_text
        if want_pen and not a.no_pen:
            try:
                self.pen = winapi.Pen()
                log.info("pen: Windows Ink pen with pressure ready")
            except OSError as exc:
                log.warning("pen pressure unavailable: %s", exc)

    def update_bounds(self):
        pass  # positions are looked up on every event

    def zoom(self, ticks):
        self.kbd.zoom(ticks, self.mouse)

    def close(self):
        self.button(1, False)
        if self.pen:
            self.pen.close()


# ---- capture and encoders ----------------------------------------------------------------------
def codec_args(enc, bitrate, fps):
    gop, br, buf = str(fps), str(int(bitrate)), str(int(bitrate / 10))  # ~100 ms rate buffer
    rate = ["-g", gop, "-b:v", br, "-maxrate", br, "-bufsize", buf]
    if enc == "nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ll", "-zerolatency", "1", "-bf", "0", "-aud", "1",
                "-forced-idr", "1", *rate]
    if enc == "amf":
        return ["-c:v", "h264_amf", "-usage", "ultralowlatency", "-quality", "speed", "-rc", "cbr", "-bf", "0",
                "-aud", "1", *rate]
    if enc == "qsv":
        return ["-c:v", "h264_qsv", "-preset", "veryfast", "-async_depth", "1", "-bf", "0", "-aud", "1", *rate]
    return ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-bf", "0", *rate,
            "-x264-params", "repeat-headers=1:aud=1"]


def pix_fmt(enc):
    return "yuv420p" if enc == "x264" else "nv12"


def encoder_ok(enc):
    cmd = [ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
           "-frames:v", "4", "-vf", f"format={pix_fmt(enc)}", *codec_args(enc, 4e6, 30), "-f", "null", "-"]
    try:
        return run(cmd, timeout=20).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def pick_encoder(a):
    if a.encoder != "auto":
        return a.encoder
    for enc in ("nvenc", "amf", "qsv"):
        if encoder_ok(enc):
            log.info("encoder: %s (hardware)", enc)
            return enc
        log.info("encoder %s not usable here", enc)
    log.info("encoder: x264 (software)")
    return "x264"


GPU_VENDOR = {"nvenc": 0x10DE, "amf": 0x1002}


def ffmpeg_cmd(enc, how, rect, info, out, bitrate, fps):
    """how: 'gpu' (picture never leaves the graphics card), 'dda' (desktop duplication, then the
    CPU scales), 'wgc' (Windows.Graphics.Capture), 'gdi' (oldest and slowest, works everywhere)."""
    x, y, w, h = rect
    ow, oh = out
    fit = [f"scale={ow}:{oh}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear",
           f"pad={ow}:{oh}:(ow-iw)/2:(oh-ih)/2"] if (w, h) != (ow, oh) else []
    end = [*fit, f"format={pix_fmt(enc)}"]
    pre, inp = [], []
    if how in ("gpu", "dda", "wgc"):
        pre = ["-init_hw_device", f"d3d11va=cap:{info['adapter']}", "-filter_hw_device", "cap"]
    if how in ("gpu", "dda"):
        chain = [f"ddagrab=output_idx={info['output']}:framerate={fps}:draw_mouse=1"]
        if how == "dda":
            chain += ["hwdownload", "format=bgra", *end]
        graph = ["-filter_complex", ",".join(chain)]
    elif how == "wgc":
        graph = ["-filter_complex", ",".join([f"gfxcapture=hmonitor={info['hmonitor']}:max_framerate={fps}",
                                              "hwdownload", "format=bgra", *end])]
    else:
        inp = ["-fflags", "nobuffer", "-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1", "-offset_x", str(x),
               "-offset_y", str(y), "-video_size", f"{w}x{h}", "-i", "desktop"]
        graph = ["-vf", ",".join(end)]
    return [ffmpeg_path(), "-loglevel", "error", *pre, *inp, *graph, *codec_args(enc, bitrate, fps),
            "-bsf:v", "dump_extra=freq=keyframe", "-flush_packets", "1", "-muxdelay", "0", "-muxpreload", "0",
            "-f", "h264", "pipe:1"]


class Grabber:
    """Chooses how to grab the monitor: the fastest way first, the next one when a way produces no
    picture at all. A way that worked and stopped (a UAC prompt, a mode change) is simply restarted."""

    RETRY = 0.5
    GIVE_UP = 240  # restarts without a picture, about two minutes (e.g. a UAC prompt left open)

    def __init__(self, a, monitor, get_rect, out, fps):
        self.enc, self.monitor, self.get_rect, self.out, self.fps = a.encoder, monitor, get_rect, out, fps
        self.failed, self.worked, self.how, self.misses = set(), False, None, 0

    def command(self, bitrate):
        # the size right now, not the last one noticed: a wrong size would change the stream's size
        rect = next((o["geom"] for o in DESK.outputs() if o["name"] == self.monitor.output_name and o["geom"]),
                    None) or self.get_rect()
        info = winapi.dxgi_outputs().get(self.monitor.output_name)
        ways = []
        if info:
            if info["vendor"] == GPU_VENDOR.get(self.enc) and tuple(rect[2:]) == tuple(self.out):
                ways.append("gpu")
            ways += ["dda", "wgc"]
        ways.append("gdi")
        how = next((x for x in ways if x not in self.failed), "gdi")
        if how != self.how:
            self.how = how
            log.info("capture: %s on %s", how, info["gpu"] if info else "GDI")
        return ffmpeg_cmd(self.enc, how, rect, info, self.out, bitrate, self.fps)

    def on_fail(self, produced_video):
        if produced_video:
            self.worked, self.misses = True, 0
            log.info("capture was interrupted; starting it again")
            return 0.2
        if not self.worked:  # this way has never worked here
            if self.how == "gdi":
                return None
            log.info("capture '%s' does not work here; trying another way", self.how)
            self.failed.add(self.how)
            return 0
        self.misses += 1
        return self.RETRY if self.misses < self.GIVE_UP else None


def make_encoder(a, monitor, get_rect, out, fps):
    g = Grabber(a, monitor, get_rect, out, fps)
    return Encoder(g.command, on_fail=g.on_fail)


# ---- sound -------------------------------------------------------------------------------------
_gain = {"volume": 100, "mute": 0}


def set_volume(volume=None, mute=None):
    """How loud the tablet plays; the PC's own volume is not touched."""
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
    s = array.array("h", pcm)
    if g < 1:
        return array.array("h", [int(v * g) for v in s]).tobytes()
    return array.array("h", [max(-32768, min(32767, int(v * g))) for v in s]).tobytes()


class Audio:
    """Streams what the default speakers play. Windows hands out nothing while the PC is silent, so
    silence is filled in to keep the tablet's player running evenly."""

    CHUNK = 960 * winapi.FRAME   # 20 ms
    BEHIND = 0.06                # seconds without sound before silence is sent

    def __init__(self, _a):
        self.stop = threading.Event()

    def setup(self):
        winapi.Loopback().close()  # fails here, with a reason, when there is nothing to record
        return "what the PC speakers play"

    def stream(self, sock):
        rec, sent, t0, checked = None, 0, time.monotonic(), 0.0
        try:
            while not self.stop.wait(0.008):
                now = time.monotonic()
                data = b""
                try:
                    if rec is None:
                        rec = winapi.Loopback()
                        checked = now
                    data = rec.read()
                    if now - checked > 2:
                        checked = now
                        if rec.device_changed():
                            raise OSError("the default speakers changed")
                except OSError as exc:  # headphones plugged in or out: open the new default device
                    log.info("audio: %s", exc)
                    if rec:
                        rec.close()
                    rec = None
                    self.stop.wait(0.5)
                due = int((time.monotonic() - t0) * winapi.RATE)
                if data:
                    data = apply_gain(data)
                    sent += len(data) // winapi.FRAME
                    if sent > due + winapi.RATE // 10:  # clocks drift apart slowly: follow the sound card
                        t0 -= (sent - due) / winapi.RATE
                elif due - sent > self.BEHIND * winapi.RATE:
                    n = min(due - sent, winapi.RATE // 10)
                    data, sent = bytes(n * winapi.FRAME), due
                for i in range(0, len(data), self.CHUNK):
                    sock.sendall(data[i:i + self.CHUNK])
        finally:
            if rec:
                rec.close()

    def teardown(self):
        self.stop.set()


# ---- clipboard ------------------------------------------------------------------------------------
class Clipboard(threading.Thread):
    def __init__(self, _a, send):
        super().__init__(daemon=True)
        self.send, self.stop, self.last = send, threading.Event(), None

    def set(self, text):
        self.last = text.replace("\r\n", "\n")
        winapi.clipboard_set(text)

    def run(self):
        serial, self.last = winapi.clipboard_serial(), winapi.clipboard_get()
        while not self.stop.wait(0.5):
            s = winapi.clipboard_serial()
            if s == serial:
                continue
            serial = s
            cur = winapi.clipboard_get()
            if cur != self.last and 0 < len(cur) <= 65536:
                self.last = cur
                try:
                    self.send({"t": "clip", "s": cur})
                except OSError:
                    return


# ---- start-up ---------------------------------------------------------------------------------------
def network_setup(a):
    """Let the tablet reach this PC through the Windows firewall: this port only, from the local
    network only, and only on networks marked Private (or a company domain)."""
    if a.bind == "127.0.0.1":
        return
    if not winapi.is_admin():
        log.warning("not running as administrator: if Wi-Fi does not connect, allow DroidPane in the Windows firewall")
        return
    fw = ["netsh", "advfirewall", "firewall"]
    try:
        run([*fw, "delete", "rule", f"name={FIREWALL_RULE}"])
        r = run([*fw, "add", "rule", f"name={FIREWALL_RULE}", "dir=in", "action=allow", "protocol=TCP",
                 f"localport={a.control_port}", "remoteip=localsubnet", "profile=private,domain"])
        if r.returncode:
            log.warning("could not add the firewall rule: %s", (r.stdout or r.stderr).strip()[:160])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not add the firewall rule: %s", exc)
    threading.Thread(target=_check_network, daemon=True).start()


def _check_network():
    try:
        r = run(["powershell", "-NoProfile", "-Command",
                 "(Get-NetConnectionProfile | Where-Object NetworkCategory -eq 'Public').Name"])
    except (OSError, subprocess.SubprocessError):
        return
    names = ", ".join(ln.strip() for ln in r.stdout.splitlines() if ln.strip())
    if r.returncode == 0 and names:
        log.warning("The network '%s' is marked Public, so Windows blocks the tablet on it. If this is your home "
                    "network, set it to Private in Settings > Network & internet > Properties. USB is not affected.",
                    names)


def preflight(args):
    problems = []
    if not ffmpeg_path():
        problems.append("missing tool: ffmpeg (winget install Gyan.FFmpeg, or pip install imageio-ffmpeg)")
    try:
        import cryptography  # noqa: F401
    except ImportError:
        problems.append("missing Python package: cryptography (pip install cryptography)")
    if args.mode != "mirror":
        if not driver_devices():
            msg = "the virtual display driver is not installed (run install-driver.ps1 as administrator)"
            if args.mode == "virtual":
                problems.append(msg)
            else:
                log.warning("%s; the tablet will mirror your main monitor", msg)
        elif not winapi.is_admin():
            msg = "administrator rights are needed to switch the virtual monitor on"
            if args.mode == "virtual":
                problems.append(msg)
            else:
                log.warning("%s; the tablet will mirror your main monitor", msg)
        else:
            cleanup()  # left on by a crash, or just installed
    return problems
