"""Streaming helpers for the DroidPane daemon: latency-bounded video pump, discovery beacon,
clipboard sync, audio capture."""
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque

try:
    import pwd
except ImportError:  # Windows
    pwd = None

log = logging.getLogger("droidpane")

SPS_RE = re.compile(rb"\x00\x00\x01[\x27\x47\x67]")  # start code + SPS NAL: only on key frames
AUD = b"\x00\x00\x01\x09"


def resync_point(buf):
    """Index in buf where a decodable key-frame access unit starts, or -1."""
    m = SPS_RE.search(buf)
    if not m:
        return -1
    s = m.start()
    if s > 0 and buf[s - 1] == 0:  # 4-byte start code
        s -= 1
    # keep the access-unit delimiter that precedes the SPS, if it is in this buffer
    if s >= 5 and buf[s - 5:s - 1] == AUD:
        s -= 5
        if s > 0 and buf[s - 1] == 0:
            s -= 1
    return s


class VideoPump:
    """Copies H.264 from the encoder to the phone without ever letting latency build up.

    A reader thread takes data from the encoder at once; a sender thread writes it to the socket.
    If the network is slower than the stream, the backlog would normally just grow (the screen
    appears seconds behind). Instead, when the backlog passes `limit` bytes the stale data is
    dropped and the stream resumes at the next key frame.
    """

    def __init__(self, read, sock, limit, name="video"):
        self.read, self.sock, self.limit = read, sock, limit
        self.q, self.qbytes = deque(), 0
        self.cv = threading.Condition()
        self.closed = False
        self.sent = self.frames = self.drops = 0
        self.resync = False
        self.tail = b""
        self.first = True
        self.stats = (time.time(), 0, 0)
        self.peak = 0  # largest backlog since the last take_peak()

    def take_peak(self):
        p, self.peak = self.peak, self.qbytes
        return p

    def start(self, on_end):
        threading.Thread(target=self._reader, args=(on_end,), daemon=True).start()
        threading.Thread(target=self._sender, daemon=True).start()

    def _reader(self, on_end):
        try:
            while not self.closed:
                data = self.read(65536)
                if not data:
                    break
                if self.resync:
                    buf = self.tail + data
                    i = resync_point(buf)
                    if i < 0:
                        self.tail = buf[-8:]
                        continue
                    data, self.resync, self.tail = buf[i:], False, b""
                self.frames += data.count(AUD)
                with self.cv:
                    self.q.append(data)
                    self.qbytes += len(data)
                    self.peak = max(self.peak, self.qbytes)
                    if self.qbytes > self.limit:
                        self.drops += 1
                        self.q.clear()
                        self.qbytes = 0
                        self.resync = True
                    self.cv.notify()
        finally:
            self.closed = True
            with self.cv:
                self.cv.notify_all()
            on_end()

    def _sender(self):
        try:
            while True:
                with self.cv:
                    while not self.q and not self.closed:
                        self.cv.wait()
                    if not self.q:
                        return
                    data = self.q.popleft()
                    self.qbytes -= len(data)
                if self.first:
                    log.info("video: first data sent to phone")
                    self.first = False
                self.sock.sendall(data)
                self.sent += len(data)
                self._report()
        except OSError:
            pass
        finally:
            self.closed = True

    def _report(self):
        t0, b0, f0 = self.stats
        now = time.time()
        if now - t0 >= 5:
            log.info("video: %.1f Mbit/s, %.0f fps, %d congestion drop(s) so far",
                     (self.sent - b0) * 8 / (now - t0) / 1e6, (self.frames - f0) / (now - t0), self.drops)
            self.stats = (now, self.sent, self.frames)


# ----------------------------------------------------------------------------
def _ifconfig():
    try:
        return subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def local_broadcasts():
    out = {"255.255.255.255"}
    if sys.platform == "darwin":
        out.update(re.findall(r"broadcast (\d+\.\d+\.\d+\.\d+)", _ifconfig()))
        return out
    ip = shutil.which("ip")
    if ip:
        try:
            txt = subprocess.run([ip, "-4", "-o", "addr"], capture_output=True, text=True, timeout=3).stdout
            out.update(re.findall(r"brd (\d+\.\d+\.\d+\.\d+)", txt))
        except (OSError, subprocess.SubprocessError):
            pass
    return out


def local_ips():
    """This PC's IPv4 addresses, without loopback."""
    if sys.platform == "darwin":  # looking up its own name can take many seconds on a Mac
        ips = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", _ifconfig())
    else:
        try:
            ips = socket.gethostbyname_ex(socket.gethostname())[2]
        except OSError:
            ips = []
    try:  # put the address of the default route first (no packet is sent)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ips.insert(0, s.getsockname()[0])
    except OSError:
        pass
    return [ip for ip in dict.fromkeys(ips) if not ip.startswith(("127.", "169.254."))]


def _beacon_windows(msg, stop, port):
    """Windows sends 255.255.255.255 out of one network card only, so send once per address."""
    while not stop.is_set():
        for ip in local_ips():
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                    s.bind((ip, 0))
                    s.sendto(msg, ("255.255.255.255", port))
            except OSError:
                pass
        stop.wait(2.0)


def beacon(port, name, stop, beacon_port=7533, fp=""):
    """UDP broadcast so the app can list this PC without typing an IP."""
    if os.name == "nt":
        msg = json.dumps({"app": "droidpane", "name": name, "port": port, "v": 4, "fp": fp}).encode()
        return _beacon_windows(msg, stop, beacon_port)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = json.dumps({"app": "droidpane", "name": name, "port": port, "v": 4, "fp": fp}).encode()
    while not stop.is_set():
        for dst in local_broadcasts():
            try:
                s.sendto(msg, (dst, beacon_port))
            except OSError:
                pass
        stop.wait(2.0)


# ----------------------------------------------------------------------------
class Clipboard(threading.Thread):
    """Two-way text clipboard sync: wl-clipboard on Wayland, xclip or xsel on X11."""

    def __init__(self, display, send, wayland=False):
        super().__init__(daemon=True)
        self.display, self.send, self.stop = display, send, threading.Event()
        self.last = None
        if wayland:
            self.tool = "wl" if shutil.which("wl-paste") and shutil.which("wl-copy") else None
            hint = "sudo apt install wl-clipboard"
        else:
            self.tool = "xclip" if shutil.which("xclip") else ("xsel" if shutil.which("xsel") else None)
            hint = "sudo apt install xclip"
        if not self.tool:
            log.warning("clipboard sync disabled: %s", hint)

    def _kw(self, **kw):
        k = as_user(**kw)
        env = dict(k.get("env") or os.environ)
        env.setdefault("DISPLAY", self.display)
        k["env"] = env
        return k

    def get(self):
        cmd = {"wl": ["wl-paste", "--no-newline", "--type", "text"],
               "xclip": ["xclip", "-selection", "clipboard", "-o"], "xsel": ["xsel", "-b", "-o"]}[self.tool]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=2, **self._kw())
            return r.stdout.decode("utf-8", "replace") if r.returncode == 0 else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    def set(self, text):
        if not self.tool:
            return
        self.last = text
        cmd = {"wl": ["wl-copy", "--type", "text/plain"],
               "xclip": ["xclip", "-selection", "clipboard", "-i"], "xsel": ["xsel", "-b", "-i"]}[self.tool]
        try:
            subprocess.run(cmd, input=text.encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=3, **self._kw())
        except (OSError, subprocess.SubprocessError):
            pass

    def run(self):
        if not self.tool:
            return
        self.last = self.get()
        while not self.stop.wait(0.7):
            cur = self.get()
            if cur != self.last and 0 < len(cur) <= 65536:
                self.last = cur
                self.send({"t": "clip", "s": cur})


# ----------------------------------------------------------------------------
# Audio. The daemon may run as root (EVDI needs it) but the sound server belongs to the desktop
# user, so every audio command is run as that user, pointed at their PulseAudio/PipeWire socket.
def desktop_user():
    """(uid, gid, env) of the logged-in user when running as root through sudo/pkexec, else None."""
    if pwd is None or os.geteuid() != 0:
        return None
    uid = int(os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID") or 0)
    if not uid:
        return None
    pw = pwd.getpwuid(uid)
    rt = f"/run/user/{uid}"
    env = {**os.environ, "XDG_RUNTIME_DIR": rt, "PULSE_SERVER": f"unix:{rt}/pulse/native",
           "HOME": pw.pw_dir, "USER": pw.pw_name, "LOGNAME": pw.pw_name}
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={rt}/bus")
    return uid, pw.pw_gid, env


def as_user(**kw):
    """Extra subprocess kwargs that run a command as the desktop user."""
    du = desktop_user()
    if du:
        uid, gid, env = du
        return {"user": uid, "group": gid, "extra_groups": [], "env": env, **kw}
    return kw


def pactl(*args):
    r = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5, **as_user())
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"pactl {' '.join(args)} failed")
    return r.stdout.strip()


class AudioRouter:
    """Creates a virtual sound card called DroidPane. While a tablet is connected it is the PC's
    default output (so it shows up with its own volume slider in the system volume control), and
    its monitor is what gets streamed. The PC speakers keep playing through a loopback unless
    pc_audio is False. Everything is undone on disconnect."""

    SINK = "droidpane"

    def __init__(self, route_default=True, pc_audio=True):
        self.route_default, self.pc_audio = route_default, pc_audio
        self.modules, self.prev, self.moved = [], None, []

    def setup(self):
        if not shutil.which("pactl"):
            raise RuntimeError("pactl not found (sudo apt install pulseaudio-utils)")
        sinks = [ln.split("\t")[1] for ln in pactl("list", "short", "sinks").splitlines() if "\t" in ln]
        if self.SINK not in sinks:
            self.modules.append(pactl("load-module", "module-null-sink", f"sink_name={self.SINK}",
                                      "sink_properties=device.description=DroidPane"))
        try:
            self.prev = pactl("get-default-sink")
        except RuntimeError:
            self.prev = None
        if self.route_default:
            pactl("set-default-sink", self.SINK)
            for ln in pactl("list", "short", "sink-inputs").splitlines():
                f = ln.split("\t")
                if len(f) >= 4 and not f[3].startswith("module-"):
                    try:
                        pactl("move-sink-input", f[0], self.SINK)
                        self.moved.append(f[0])
                    except RuntimeError:
                        pass
        if self.pc_audio and self.prev and self.prev != self.SINK:
            try:
                self.modules.append(pactl("load-module", "module-loopback", f"source={self.SINK}.monitor",
                                          f"sink={self.prev}", "latency_msec=40"))
            except RuntimeError as exc:
                log.warning("could not keep PC speakers on: %s", exc)
        return f"{self.SINK}.monitor"

    def teardown(self):
        for m in self.moved:
            try:
                if self.prev:
                    pactl("move-sink-input", m, self.prev)
            except RuntimeError:
                pass
        if self.route_default and self.prev:
            try:
                pactl("set-default-sink", self.prev)
            except RuntimeError:
                pass
        for m in reversed(self.modules):
            try:
                pactl("unload-module", m)
            except RuntimeError:
                pass
        self.modules.clear()


def audio_cmd(source, rate=48000):
    """ffmpeg capturing a PulseAudio/PipeWire source as raw 16-bit stereo PCM."""
    return ["ffmpeg", "-loglevel", "error", "-fflags", "nobuffer", "-f", "pulse", "-i", source,
            "-ac", "2", "-ar", str(rate), "-f", "s16le", "-flush_packets", "1", "pipe:1"]
