"""Linux side of the DroidPane daemon: virtual monitors (EVDI, xrandr), mouse/keyboard/pen devices,
screen capture and encoders, sound routing. The daemon talks to this file and to host_windows.py
through the same names: init, VirtualMonitor, InputBackend, make_encoder, pick_encoder, Audio,
Clipboard, preflight, cleanup and the constants just below.
"""
import logging
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time

import uinput_dev
from desktop import Desktop
from encoder import Encoder
from make_edid import make_edid
from streaming import AudioRouter, audio_cmd, as_user
from streaming import Clipboard as _Clipboard

try:
    from xtest_input import XTest
except Exception:  # noqa: BLE001 - no libX11 (pure Wayland box)
    XTest = None

log = logging.getLogger("droidpane")
DESK = None  # Desktop(), set by init()
ENCODERS = ["auto", "x264", "vaapi", "nvenc"]
MODES = ["auto", "evdi", "mirror", "region"]
AUDIO_HINT = "Audio on. Use the DroidPane device in your PC volume control."
QUIT_WAIT = 2.0         # seconds to let a running session clean up on "quit"
QUIT_ON_EOF = False     # keep running when the desktop app's pipe closes


def init(_args=None):
    global DESK
    DESK = Desktop()
    return DESK


def network_setup(_args):
    pass


def cleanup():
    pass


def run(cmd, check=True):
    log.debug("run: %s", " ".join(cmd))
    return subprocess.run(cmd, capture_output=True, text=True, check=check)


EVDI_SYSFS = "/sys/devices/evdi"  # exists once the evdi kernel module is loaded


def find_bridge(explicit=None):
    here = os.path.dirname(os.path.abspath(__file__))
    for c in (explicit, os.path.join(here, "evdi-bridge"), shutil.which("evdi-bridge")):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def build_bridge():
    """Compile evdi-bridge next to the daemon if it is missing. Returns the path, or None."""
    here = os.path.dirname(os.path.abspath(__file__))
    if not shutil.which("gcc"):
        return None
    out = os.path.join(here, "evdi-bridge")
    log.info("evdi-bridge not found: building it now...")
    r = subprocess.run(["gcc", "-O2", "-Wall", "-pthread", "-o", out, os.path.join(here, "evdi_bridge.c"), "-levdi"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        log.warning("build failed: %s", (r.stderr or r.stdout).strip()[-300:])
        return None
    return out


def link_gpu_providers():
    """X11 only: hook a new EVDI 'Sink Output' GPU to the main GPU so its monitor appears."""
    import re
    try:
        txt = run(["xrandr", "--listproviders"]).stdout
    except Exception:  # noqa: BLE001
        return
    prov = re.compile(r"Provider (\d+): id: (0x[0-9a-fA-F]+) cap: (0x[0-9a-fA-F]+).*?associated providers: (\d+)")
    for line in txt.splitlines():
        m = prov.search(line)
        if m and m.group(1) != "0" and int(m.group(3), 16) & 0x2 and m.group(4) == "0":
            run(["xrandr", "--setprovideroutputsource", m.group(2), "0"], check=False)
            log.info("linked GPU provider %s to the main GPU", m.group(1))


def right_edge(outs):
    return max((g[0] + g[2] for g in (o["geom"] for o in outs) if g), default=0)


class VirtualMonitor:
    """Gives the tablet something to show.
      evdi:   a kernel virtual display (EVDI driver): a real monitor in the desktop's display
              settings on any GPU, on X11 and Wayland. Needs the evdi module + evdi-bridge.
      output: (X11) enable a spare xrandr output with a custom mode.
      mirror: (X11) capture one of the existing monitors.
      region: (X11, legacy) a logical monitor with no output behind it."""

    NAME = "DroidPane"
    recapture = False  # True: restart the grabber when the monitor moves or changes size

    def __init__(self):
        self.kind = None
        self.output = None
        self.mode = None
        self.orig_fb = None
        self.rect = None  # (x, y, w, h) in desktop coordinates
        self.bridge = None
        self.edid_file = None
        self.output_name = None
        self._last_probe = 0.0

    def create(self, w, h, a, progress=None):
        if DESK.wayland:
            if a.mode not in ("auto", "evdi"):
                raise RuntimeError(f"mode '{a.mode}' needs an X11 session; on Wayland DroidPane uses EVDI")
            self._via_evdi(w, h, a, progress)
            return self.rect
        outs = DESK.outputs(probe=True)
        if a.mode == "evdi":
            self._via_evdi(w, h, a, progress)
            return self.rect
        if a.mode != "mirror":
            right = right_edge(outs)
            if a.output:
                spare = [o for o in outs if o["name"] == a.output]
                if not spare:
                    raise RuntimeError(f"xrandr has no output named {a.output}")
                if spare[0]["geom"]:
                    raise RuntimeError(f"{a.output} is already active (a real monitor?); refusing to take it over")
            else:
                spare = sorted((o for o in outs if not o["connected"]),
                               key=lambda o: not o["name"].lower().startswith("virtual"))
            for o in spare:
                try:
                    self._via_output(o["name"], w, h, right)
                    return self.rect
                except Exception as exc:  # noqa: BLE001
                    log.info("output %s unusable (%s); trying next", o["name"], exc)
                    self._undo_output(o["name"])
            if a.mode == "region":
                self._via_region(w, h)
                return self.rect
            if a.mode == "auto" and find_bridge(a.evdi_bridge) and os.path.isdir(EVDI_SYSFS):
                try:
                    self._via_evdi(w, h, a, progress)
                    return self.rect
                except Exception as exc:  # noqa: BLE001
                    log.warning("EVDI virtual display failed (%s); falling back to mirroring", exc)
                    self._stop_bridge()
            log.warning("No virtual display available, so the tablet will MIRROR a real monitor. "
                        "For a real extended display install the EVDI driver (see README).")
        self._mirror(outs, a.mirror_output)
        return self.rect

    # ---- EVDI ---------------------------------------------------------------------
    def _via_evdi(self, w, h, a, progress=None):
        bridge = find_bridge(a.evdi_bridge) or build_bridge()
        if not bridge:
            raise RuntimeError("evdi-bridge could not be built. Run: sudo apt install gcc libevdi-dev "
                               "&& bash daemon/build-evdi-bridge.sh")
        if not os.path.isdir(EVDI_SYSFS):
            raise RuntimeError("the 'evdi' kernel module is not loaded (see README)")
        before_active = {o["name"] for o in DESK.outputs(probe=True) if o["geom"]}
        self.edid_file = tempfile.NamedTemporaryFile(suffix=".edid", delete=False)
        self.edid_file.write(make_edid(w, h))
        self.edid_file.close()
        self.bridge = subprocess.Popen([bridge, self.edid_file.name, str(w), str(h), str(a.fps)],
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        lines = queue.Queue()

        def reader():
            for raw in self.bridge.stderr:
                lines.put(raw.decode(errors="replace").strip())
            lines.put(None)

        threading.Thread(target=reader, daemon=True).start()
        t0 = time.time()
        mode, rect, linked, deadline, last_note = None, None, False, t0 + 45, 0.0
        while time.time() < deadline and not (mode and rect):
            if getattr(a, "cancel", None) is not None and a.cancel.is_set():
                raise RuntimeError("cancelled")
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                line = ""
            if line is None:
                raise RuntimeError("evdi-bridge exited unexpectedly")
            if line.startswith("ERROR"):
                raise RuntimeError(line[6:] or "evdi-bridge failed")
            if line.startswith("MODE"):
                mode = tuple(int(x) for x in line.split()[1:3])
                log.info("EVDI monitor mode %dx%d (after %.1fs)", mode[0], mode[1], time.time() - t0)
            if not linked and not DESK.wayland:
                link_gpu_providers()
                linked = True
            found = self._find_new_output(before_active, w, h)
            if found:
                rect, self.output_name = found
            if progress and time.time() - last_note > 2:
                last_note = time.time()
                progress("Waiting for the desktop to enable the new display...")
        if not (mode and rect):
            raise RuntimeError("the new display did not become active (mode=%s, output=%s); "
                               "enable it in your display settings and retry" % (mode, rect))
        self.rect = rect
        self.kind = "evdi"
        log.info("EVDI virtual monitor %s active at %dx%d+%d+%d (after %.1fs)", self.output_name,
                 rect[2], rect[3], rect[0], rect[1], time.time() - t0)

    def _find_new_output(self, before_active, w, h):
        probe = time.time() - self._last_probe > 2.0
        if probe:
            self._last_probe = time.time()
        try:
            outs = DESK.outputs(probe)
        except Exception as exc:  # noqa: BLE001
            log.debug("output query failed: %s", exc)
            return None
        right = right_edge(outs)
        for o in outs:
            if o["name"] in before_active:
                continue
            if o["geom"]:
                return o["geom"], o["name"]
            if o["connected"] and probe:  # new, connected, not switched on yet
                DESK.enable(o["name"], w, h, right)
        return None

    def _stop_bridge(self):
        b, self.bridge = self.bridge, None
        if b:
            try:
                b.terminate()
                b.wait(timeout=3)
            except Exception:  # noqa: BLE001
                b.kill()
        if self.edid_file:
            try:
                os.unlink(self.edid_file.name)
            except OSError:
                pass
            self.edid_file = None

    # ---- X11-only modes -------------------------------------------------------------
    def _mirror(self, outs, name):
        live = [o for o in outs if o["connected"] and o["geom"]]
        if name:
            live = [o for o in live if o["name"] == name]
        if not live:
            raise RuntimeError("no active monitor to mirror" + (f" named {name}" if name else ""))
        pick = next((o for o in live if o["primary"]), live[0])
        self.rect = pick["geom"]
        self.output_name = pick["name"]
        self.kind = "mirror"
        log.info("mirroring %s (%dx%d+%d+%d)", pick["name"], self.rect[2], self.rect[3], self.rect[0], self.rect[1])

    def _via_output(self, name, w, h, x):
        htotal, vtotal = w + 160, h + 31
        clock = htotal * vtotal * 60 / 1e6
        self.mode = f"DP{w}x{h}"
        self.output = name
        run(["xrandr", "--newmode", self.mode, f"{clock:.2f}", str(w), str(w + 48), str(w + 80), str(htotal),
             str(h), str(h + 3), str(h + 9), str(vtotal), "+HSync", "-VSync"], check=False)
        run(["xrandr", "--addmode", name, self.mode])
        run(["xrandr", "--output", name, "--mode", self.mode, "--pos", f"{x}x0"])
        geom = next((o["geom"] for o in DESK.outputs(True) if o["name"] == name), None)
        if geom is None:
            raise RuntimeError("output did not activate")
        self.rect = geom
        self.output_name = name
        self.kind = "output"
        log.info("virtual monitor on %s at %dx%d+%d+%d", name, geom[2], geom[3], geom[0], geom[1])

    def _undo_output(self, name):
        if not self.mode:
            return
        run(["xrandr", "--output", name, "--off"], check=False)
        run(["xrandr", "--delmode", name, self.mode], check=False)
        run(["xrandr", "--rmmode", self.mode], check=False)
        self.mode = None
        self.output = None

    def _via_region(self, w, h):
        import re
        txt = run(["xrandr", "--current"]).stdout
        m = re.search(r"current (\d+) x (\d+)", txt)
        sw, sh = int(m.group(1)), int(m.group(2))
        self.orig_fb = (sw, sh)
        run(["xrandr", "--fb", f"{sw + w}x{max(sh, h)}"])
        mmw, mmh = int(w * 25.4 / 96), int(h * 25.4 / 96)
        run(["xrandr", "--setmonitor", self.NAME, f"{w}/{mmw}x{h}/{mmh}+{sw}+0", "none"])
        self.rect = (sw, 0, w, h)
        self.kind = "region"

    def destroy(self):
        try:
            if self.kind == "output":
                self._undo_output(self.output)
            elif self.kind == "region":
                run(["xrandr", "--delmonitor", self.NAME], check=False)
                run(["xrandr", "--fb", f"{self.orig_fb[0]}x{self.orig_fb[1]}"], check=False)
        finally:
            self._stop_bridge()
            self.kind = None


class InputBackend:
    """X11: XTest for mouse and keys (exact pixels). Wayland: uinput devices (XTest cannot reach
    native Wayland windows). Pen: uinput tablet."""

    def __init__(self, a, want_pen):
        self.xt = self.ptr = self.kbd = self.pen = None
        use_uinput = a.input == "uinput" or (a.input == "auto" and DESK.wayland)
        if use_uinput:
            if not uinput_dev.available():
                raise RuntimeError("/dev/uinput is not writable: run the daemon as root, or install "
                                   "99-droidpane-uinput.rules")
            bounds = DESK.bounds()
            self.ptr = uinput_dev.Pointer(bounds)
            self.kbd = uinput_dev.Keyboard()
            log.info("input: uinput pointer and keyboard over desktop %dx%d%+d%+d", bounds[2], bounds[3],
                     bounds[0], bounds[1])
        else:
            self.xt = XTest(a.display)
        if want_pen and not a.no_pen:
            if uinput_dev.available():
                try:
                    self.pen = uinput_dev.Pen(DESK.bounds())
                    log.info("pen: virtual drawing tablet with pressure ready")
                except OSError as exc:
                    log.warning("pen pressure unavailable: %s", exc)
            else:
                log.warning("pen pressure unavailable: /dev/uinput not writable (run as root or add the udev rule)")

    def update_bounds(self):
        b = DESK.bounds()
        for d in (self.ptr, self.pen):
            if d:
                d.bounds = b

    def move(self, x, y):
        (self.xt or self.ptr).move(x, y)

    def button(self, n, down):
        (self.xt or self.ptr).button(n, down)

    def wheel(self, ticks):
        (self.xt or self.ptr).wheel(ticks)

    def combo(self, spec):
        (self.xt or self.kbd).combo(spec)

    def type_text(self, text):
        (self.xt or self.kbd).type_text(text)

    def zoom(self, ticks):
        if self.xt:
            self.xt.zoom(ticks)
        else:
            self.kbd.zoom(ticks, self.ptr)

    def close(self):
        for d in (self.pen, self.ptr, self.kbd):
            if d:
                try:
                    d.close()
                except OSError:
                    pass
        if self.xt:
            try:
                self.xt.button(1, False)
            finally:
                self.xt.close()


def enc_chain(a, enc, bitrate, fps):
    """(global args, filters that end the chain, codec args) for an encoder."""
    gop, br, buf = str(fps), str(int(bitrate)), str(int(bitrate / 10))  # ~100 ms rate buffer
    if enc == "vaapi":
        return (["-vaapi_device", a.vaapi_device], ["format=nv12", "hwupload"],
                ["-c:v", "h264_vaapi", "-bf", "0", "-g", gop, "-aud", "1", "-b:v", br, "-maxrate", br])
    if enc == "nvenc":
        return ([], ["format=bgr0"],
                ["-c:v", "h264_nvenc", "-preset", "p1", "-tune", "ll", "-zerolatency", "1", "-bf", "0",
                 "-g", gop, "-aud", "1", "-b:v", br, "-maxrate", br, "-bufsize", buf, "-forced-idr", "1"])
    return ([], ["format=yuv420p"],
            ["-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-bf", "0", "-g", gop,
             "-b:v", br, "-maxrate", br, "-bufsize", buf, "-x264-params", "repeat-headers=1:aud=1"])


def encoder_ok(a, enc):
    pre, tail, codec = enc_chain(a, enc, 4e6, 30)
    cmd = ["ffmpeg", "-loglevel", "error", *pre, "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
           "-frames:v", "4", "-vf", ",".join(["format=bgr0"] + tail), *codec, "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=20).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def pick_encoder(a):
    if a.encoder != "auto":
        return a.encoder
    for enc in ("nvenc", "vaapi"):
        if enc == "vaapi" and not os.path.exists(a.vaapi_device):
            continue
        if encoder_ok(a, enc):
            log.info("encoder: %s (hardware)", enc)
            return enc
        log.info("encoder %s not usable here", enc)
    log.info("encoder: x264 (software). A GPU encoder would use less CPU: see README")
    return "x264"


def ffmpeg_cmd(a, rect, out, raw, bitrate, fps):
    x, y, w, h = rect
    ow, oh = out
    pre, tail, codec = enc_chain(a, a.encoder, bitrate, fps)
    if raw:
        # evdi-bridge sends BMP frames that state their own size; scale+pad keep the stream at
        # ow x oh whatever the monitor's resolution becomes.
        inp = ["-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "32", "-analyzeduration", "0",
               "-f", "image2pipe", "-c:v", "bmp", "-framerate", str(fps), "-i", "pipe:0"]
        vf = [f"scale={ow}:{oh}:force_original_aspect_ratio=decrease:force_divisible_by=2",
              f"pad={ow}:{oh}:(ow-iw)/2:(oh-ih)/2"]
    else:
        inp = ["-fflags", "nobuffer", "-f", "x11grab", "-framerate", str(fps), "-draw_mouse", "1",
               "-video_size", f"{w}x{h}", "-i", f"{a.display}+{x},{y}"]
        vf = [f"scale={ow}:{oh}"] if (ow, oh) != (w, h) else []
    return (["ffmpeg", "-loglevel", "error", *pre, *inp, "-vf", ",".join(vf + tail), *codec,
             "-bsf:v", "dump_extra=freq=keyframe", "-flush_packets", "1",
             "-muxdelay", "0", "-muxpreload", "0", "-f", "h264", "pipe:1"])


def make_encoder(a, monitor, get_rect, out, fps):
    rect, is_evdi = get_rect(), monitor.kind == "evdi"
    return Encoder(lambda br: ffmpeg_cmd(a, rect, out, is_evdi, br, fps),
                   src=monitor.bridge.stdout if is_evdi else None)


class Audio:
    """The PC's sound for one session, as 48 kHz 16-bit stereo PCM."""

    def __init__(self, a):
        self.router = AudioRouter(not a.no_audio_default, not a.no_pc_audio)
        self.source = self.proc = None

    def setup(self):
        self.source = self.router.setup()
        return f"{self.source} (DroidPane is now the PC's default output)"

    def stream(self, sock):
        """Copy sound to the app until either side stops."""
        self.proc = p = subprocess.Popen(audio_cmd(self.source), stdout=subprocess.PIPE, bufsize=0,
                                         stderr=subprocess.PIPE, **as_user())

        def errs():
            for ln in p.stderr:
                log.warning("audio capture: %s", ln.decode(errors="replace").strip())
        threading.Thread(target=errs, daemon=True).start()
        while True:
            d = p.stdout.read(3840)  # 20 ms
            if not d:
                return
            sock.sendall(d)

    def teardown(self):
        self.router.teardown()
        if self.proc:
            self.proc.kill()


def Clipboard(a, send):  # noqa: N802 - same name as the class on the other platform
    return _Clipboard(a.display, send, wayland=DESK.wayland)


def preflight(args):
    problems = []
    for tool in ("ffmpeg", "openssl"):
        if not shutil.which(tool):
            problems.append(f"missing tool: {tool}")
    if DESK.wayland:
        if not uinput_dev.available():
            problems.append("/dev/uinput is not writable; on Wayland touch and keys go through it. "
                            "Run the daemon as root (the desktop app does) or install the udev rule.")
        if DESK.backend == "xrandr":
            log.warning("This Wayland desktop has no kscreen-doctor or wlr-randr; touch mapping may be "
                        "off. KDE Plasma and wlroots compositors are supported.")
    else:
        if not shutil.which("xrandr"):
            problems.append("missing tool: xrandr")
        if args.input in ("auto", "xtest"):
            try:
                if XTest is None:
                    raise RuntimeError("libX11/libXtst not found")
                XTest(args.display).close()
            except Exception as exc:  # noqa: BLE001
                problems.append(f"cannot use X input injection: {exc}")
    if args.input == "uinput" and not uinput_dev.available():
        problems.append("/dev/uinput not writable: run as root or install the udev rule")
    return problems
