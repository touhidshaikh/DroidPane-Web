#!/usr/bin/env python3
"""DroidPane host daemon.

Creates a virtual extended monitor sized to the tablet's screen, encodes it to H.264 and streams
it to the DroidPane Android app; turns the app's touch, pen and keyboard events into input on the
PC. Linux (X11, Wayland), Windows 10/11 and macOS; what differs between them is in
host_linux.py, host_windows.py and host_macos.py. Every connection is TLS with a pinned certificate.

Protocol (one TCP port, default 7532; every connection starts with a TLS handshake):
  app -> pc : {"t":"hello","v":4,"w":2400,"h":1080,"quality":"balanced","audio":true,"pen":true,
               "id":"<device id>","token":"<device token>"}          (a paired device)
              {"t":"hello","v":4,...,"pair":"123456","name":"Galaxy Tab"}  (pairing with the code)
  pc -> app : {"t":"paired","id":..,"token":..} (after pairing), {"t":"status","msg":..},
              {"t":"ready","w":..,"h":..,"token":..,"video_port":..,"audio_token"?,"pen":bool,
               "bitrate":..,"quality":..} or {"t":"error","msg":..}
  The app opens more connections to the same port and sends "<token>\\n" on each: video (raw
  H.264 Annex B) and audio (16-bit stereo PCM).
  app -> pc : touch / rclick / scroll / zoom / key / text / clip / pen / quality messages.
"""
import argparse
import copy
import json
import logging
import os
import queue
import secrets
import signal
import socket
import ssl
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
if sys.platform == "win32":
    import host_windows as host  # noqa: E402
elif sys.platform == "darwin":
    import host_macos as host  # noqa: E402
else:
    import host_linux as host  # noqa: E402
from encoder import LABELS, PRESETS, Adaptive, fmt_rate, pump_limit  # noqa: E402
from security import Pairing, default_config_dir, ensure_cert, server_context, short_code  # noqa: E402
from streaming import VideoPump, beacon  # noqa: E402

log = logging.getLogger("droidpane")
SCROLL_PX_PER_TICK = 40.0
DESK = None  # the monitor layout (host.init()), set in main()


# ----------------------------------------------------------------------------
# Input
# ----------------------------------------------------------------------------
class Mapper:
    """Maps app coordinates (0..1 over the streamed picture) to desktop pixels. The picture may
    be a letterboxed copy of the monitor, so the monitor sits inside it at an offset. `rect` is
    the monitor's live geometry, kept current by GeometryWatcher."""

    def __init__(self, rect, stream):
        self.rect = rect
        self.stream = stream

    def to_screen(self, nx, ny):
        mx, my, mw, mh = self.rect
        ow, oh = self.stream
        s = min(ow / mw, oh / mh)
        cw, ch = mw * s, mh * s
        u = (nx * ow - (ow - cw) / 2) / cw
        v = (ny * oh - (oh - ch) / 2) / ch
        u, v = min(max(u, 0.0), 1.0), min(max(v, 0.0), 1.0)
        return mx + u * (mw - 1), my + v * (mh - 1)


class Input:
    """Turns the app's messages into pointer, keyboard and pen actions through the platform's
    input backend (host.InputBackend)."""

    def __init__(self, a, mapper, want_pen):
        self.map = mapper
        self.scroll_acc = 0.0
        self.dev = host.InputBackend(a, want_pen)
        self.pen = self.dev.pen
        self.update_bounds = self.dev.update_bounds
        self.move, self.button, self.wheel = self.dev.move, self.dev.button, self.dev.wheel
        self.close = self.dev.close

    def handle(self, msg):
        t = msg.get("t")
        if t == "touch":
            self.move(*self.map.to_screen(float(msg["x"]), float(msg["y"])))
            if msg.get("a") == "down":
                self.button(1, True)
            elif msg.get("a") == "up":
                self.button(1, False)
        elif t == "rclick":
            self.move(*self.map.to_screen(float(msg["x"]), float(msg["y"])))
            self.button(3, True)
            self.button(3, False)
        elif t == "scroll":
            self.scroll_acc += float(msg["dy"]) / SCROLL_PX_PER_TICK
            ticks = int(self.scroll_acc)
            if ticks:
                self.scroll_acc -= ticks
                self.wheel(ticks)
        elif t == "key":
            self.dev.combo(str(msg["k"]))
        elif t == "text":
            self.dev.type_text(str(msg["s"]))
        elif t == "zoom":
            self.dev.zoom(int(msg["n"]))
        elif t == "pen":
            self.handle_pen(msg)

    def handle_pen(self, msg):
        """{"t":"pen","a":"hover|down|move|up|out","pts":[[x,y,p,tx,ty],...],"e":eraser,"b":barrel}"""
        if not self.pen:
            # no tablet device: behave like a mouse so drawing still works without pressure
            pts = msg.get("pts") or [[msg.get("x", 0), msg.get("y", 0)]]
            x, y = self.map.to_screen(float(pts[-1][0]), float(pts[-1][1]))
            a = msg.get("a")
            self.move(x, y)
            if a == "down":
                self.button(1, True)
            elif a in ("up", "out"):
                self.button(1, False)
            return
        a = msg.get("a")
        if a == "out":
            self.pen.out()
            return
        eraser, barrel = bool(msg.get("e")), bool(msg.get("b"))
        touching = a in ("down", "move")
        for pt in msg.get("pts", []):
            x, y = self.map.to_screen(float(pt[0]), float(pt[1]))
            p = float(pt[2]) if len(pt) > 2 else 0.5
            tx = float(pt[3]) if len(pt) > 3 else 0.0
            ty = float(pt[4]) if len(pt) > 4 else 0.0
            self.pen.update(x, y, p, tx, ty, touching=touching, eraser=eraser, barrel=barrel)
        if a == "up" and msg.get("pts"):
            last = msg["pts"][-1]
            x, y = self.map.to_screen(float(last[0]), float(last[1]))
            self.pen.update(x, y, 0.0, touching=False, eraser=eraser, barrel=barrel)


class GeometryWatcher(threading.Thread):
    """Re-reads the tablet monitor's position/size, so touches keep landing on it after it is
    moved or resized in Display Configuration."""

    def __init__(self, output, rect, on_change, interval):
        super().__init__(daemon=True)
        self.output, self.rect, self.on_change, self.interval = output, rect, on_change, interval
        self.bounds = None
        self.stop = threading.Event()

    def run(self):
        while not self.stop.wait(self.interval):
            try:
                outs = DESK.outputs(False)
            except Exception:  # noqa: BLE001 - compositor busy; try again
                continue
            o = next((o for o in outs if o["name"] == self.output), None)
            geoms = [x["geom"] for x in outs if x["geom"]]
            bounds = tuple(geoms)
            changed_layout = bounds != self.bounds
            self.bounds = bounds
            if o and o["geom"] and (o["geom"] != self.rect or changed_layout):
                moved = o["geom"] != self.rect
                self.rect = o["geom"]
                self.on_change(self.rect, moved)


def bitrate_bps(bitrate):
    mult = {"k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6}.get(str(bitrate)[-1:], 1)
    s = str(bitrate)
    return float(s[:-1] if s[-1:] in "kKmM" else s) * mult


def fit(w, h, max_long):
    s = min(1.0, max_long / max(w, h))
    return max(320, int(w * s) // 2 * 2), max(240, int(h * s) // 2 * 2)


def session_quality(a, asked):
    """(preset name, fps, ladder). 'pc' or unknown -> the PC's --quality; 'custom' -> --fps/--bitrate."""
    name = asked if asked in PRESETS else a.quality
    if name == "custom" or name not in PRESETS:
        return "custom", a.fps, [bitrate_bps(a.bitrate)]
    fps, ladder = PRESETS[name]
    return name, fps, list(ladder)


# ----------------------------------------------------------------------------
# Server
# ----------------------------------------------------------------------------
def _lines(rfile):
    """Lines from the app until it disconnects (a dropped TLS link ends the loop quietly)."""
    while True:
        try:
            line = rfile.readline(1 << 20)
        except (OSError, ssl.SSLError):
            return
        if not line:
            return
        yield line


def listen(bind, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if sys.platform == "win32":  # there, SO_REUSEADDR would let another program take the port over
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((bind, port))
    s.listen(4)
    return s


def send_json(conn, obj):
    conn.sendall((json.dumps(obj) + "\n").encode())


class Server:
    """One TCP port serves control, video and audio connections. Each starts with TLS (first byte
    0x16); plain connections are only accepted with --allow-plain (old app versions)."""

    def __init__(self, args):
        self.args = args
        self.ctl = listen(args.bind, args.control_port)
        self.vid = listen(args.bind, args.video_port) if args.allow_plain and args.video_port != args.control_port else None
        self.cert, self.key, self.fp = ensure_cert(args.config_dir)
        self.tls = server_context(self.cert, self.key)
        self.pairing = Pairing(args.config_dir, args.pin)
        self.pending = {}  # token -> queue of sockets waiting for a session
        self.busy = threading.Lock()
        self.current = None
        self.current_dev = None
        self.cancel = threading.Event()  # set to abort the session that is starting up

    def serve_forever(self):
        a = self.args
        log.info("Listening on %s:%d (TLS)%s", a.bind, a.control_port,
                 "; plain connections from older apps are allowed" if a.allow_plain else "")
        log.info("Session: %s (%s)", DESK.session, DESK.backend)
        log.info("FINGERPRINT %s", self.fp)
        log.info("Identity code (compare on the tablet when pairing by hand): %s", short_code(self.fp))
        log.info("PIN: %s", self.pairing.code)
        if self.vid:
            threading.Thread(target=self._accept_loop, args=(self.vid,), daemon=True).start()
        if not a.no_discovery and a.bind != "127.0.0.1":
            threading.Thread(target=beacon, args=(a.control_port, socket.gethostname(), threading.Event()),
                             kwargs={"fp": self.fp}, daemon=True).start()
        if a.stdin_control:
            threading.Thread(target=self.stdin_commands, daemon=True).start()
        self._accept_loop(self.ctl)

    def _accept_loop(self, srv):
        if sys.platform == "win32":
            srv.settimeout(1.0)  # Ctrl+C cannot interrupt a blocking accept() on Windows
        while True:
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            threading.Thread(target=self._dispatch, args=(conn, addr), daemon=True).start()

    def _dispatch(self, conn, addr):
        a = self.args
        try:
            conn.settimeout(10)
            first = conn.recv(1, socket.MSG_PEEK)
            secure = first == b"\x16"
            if secure:
                conn = self.tls.wrap_socket(conn, server_side=True)
            elif not a.allow_plain:
                if first == b"{":
                    send_json(conn, {"t": "error", "msg": "This DroidPane app is too old: update it "
                                                          "(encrypted connections are now required)."})
                conn.close()
                return
            rfile = conn.makefile("rb")
            line = rfile.readline(8192)
            if not line:
                conn.close()
                return
            if line.startswith(b"{"):
                try:
                    hello = json.loads(line)
                except ValueError:
                    conn.close()
                    return
                if not self.busy.acquire(blocking=False):
                    # The same paired tablet coming back (e.g. after a Wi-Fi drop) replaces its old
                    # session at once instead of waiting for the dead connection to time out.
                    same = (secure and hello.get("id") and str(hello["id"]) == self.current_dev
                            and self.pairing.check_token(hello["id"], hello.get("token", "")))
                    if same:
                        log.info("the connected tablet reconnected; replacing its old session")
                        self.disconnect()
                    if not (same and self.busy.acquire(timeout=10)):
                        send_json(conn, {"t": "error", "code": "busy", "msg": "another device is already connected"})
                        conn.close()
                        return
                log.info("control connection from %s (%s)", addr[0], "TLS" if secure else "PLAIN")
                self.current = conn
                self.cancel = threading.Event()
                try:
                    self.session(conn, rfile, hello, secure)
                except Exception:  # noqa: BLE001
                    log.exception("session failed")
                finally:
                    self.current = None
                    self.current_dev = None
                    try:
                        conn.close()
                    except OSError:
                        pass
                    self.busy.release()
                    log.info("session ended")
            else:  # a video/audio connection: "<token>\n"
                q = self.pending.get(line.decode(errors="replace").strip())
                if q:
                    q.put(conn)
                else:
                    conn.close()
        except (OSError, ssl.SSLError) as exc:
            log.debug("connection from %s dropped: %s", addr[0], exc)
            try:
                conn.close()
            except OSError:
                pass

    def disconnect(self):
        self.cancel.set()
        c = self.current
        if c:
            log.info("disconnecting the current device")
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def stdin_commands(self):
        """Lines on stdin control the daemon (used by the desktop app):
        disconnect | quit | newpin | revoke <device id> | volume <0-150> | mute <0|1> (Windows, macOS)"""
        for line in sys.stdin:
            parts = line.strip().split()
            cmd = parts[0].lower() if parts else ""
            if cmd == "disconnect":
                self.disconnect()
            elif cmd == "newpin":
                self.pairing.code = self.pairing._new_code()
                log.info("PIN: %s", self.pairing.code)
            elif cmd == "revoke" and len(parts) > 1:
                if self.current_dev == parts[1]:
                    self.disconnect()
            elif cmd in ("volume", "mute") and len(parts) > 1 and hasattr(host, "set_volume"):
                try:
                    host.set_volume(**{cmd: int(parts[1])})
                except ValueError:
                    pass
            elif cmd == "quit":
                self.quit()
        if host.QUIT_ON_EOF:  # the desktop app went away
            self.quit()

    def quit(self):
        """End the running session properly (remove the virtual monitor, restore the sound output),
        then exit."""
        log.info("stopping")
        self.disconnect()
        if self.busy.acquire(timeout=host.QUIT_WAIT):
            host.cleanup()
        os._exit(0)

    def expect(self, token):
        q = queue.Queue()
        self.pending[token] = q
        return q

    def authenticate(self, conn, hello, secure):
        """Returns (ok, device name). Sends 'paired' or 'error' to the app as needed."""
        a = self.args
        if hello.get("t") != "hello":
            return False, None
        if secure and hello.get("id") and hello.get("token"):
            name = self.pairing.check_token(hello["id"], hello["token"])
            if name:
                self.current_dev = str(hello["id"])
                return True, name
            send_json(conn, {"t": "error", "code": "unpaired",
                             "msg": "This tablet is no longer paired with the PC. Pair it again."})
            return False, None
        code = hello.get("pair") if secure else hello.get("pin")
        if code is None:
            send_json(conn, {"t": "error", "code": "unpaired", "msg": "Pair this tablet first."})
            return False, None
        ok, why = self.pairing.check_code(str(code))
        if not ok:
            time.sleep(1.0)
            send_json(conn, {"t": "error", "code": "bad_pin", "msg": why or "bad PIN"})
            return False, None
        name = str(hello.get("name") or "Android device")
        if secure:
            dev_id, token = self.pairing.add_device(name)
            self.current_dev = dev_id
            send_json(conn, {"t": "paired", "id": dev_id, "token": token, "fp": self.fp})
        elif not a.allow_plain:
            return False, None
        return True, name

    def session(self, conn, rfile, hello, secure):
        a = self.args
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        ok, dev_name = self.authenticate(conn, hello, secure)
        if not ok:
            return
        log.info("device: %s", dev_name)
        conn.settimeout(None)
        ver = int(hello.get("v", 1))
        qname, fps, ladder = session_quality(a, str(hello.get("quality", "pc")))
        sa = copy.copy(a)
        sa.fps = fps
        cancel = sa.cancel = self.cancel
        adaptive = (not a.no_adaptive) and bool(hello.get("adaptive", True)) and len(ladder) > 1
        w, h = fit(int(hello["w"]), int(hello["h"]), a.max_long)
        send_lock = threading.Lock()

        def send(obj):
            with send_lock:
                send_json(conn, obj)

        def status(msg):
            if ver >= 2:
                try:
                    send({"t": "status", "msg": msg})
                except OSError:
                    pass

        monitor, inp, enc, watcher, clip, ctl = host.VirtualMonitor(), None, None, None, None, None
        socks, sound, token, atoken = [], None, None, None
        try:
            try:
                status("Creating virtual display...")
                rect = monitor.create(w, h, sa, status)
                ow, oh = (w, h) if monitor.kind != "mirror" else fit(rect[2], rect[3], a.max_long)
                mapper = Mapper(rect, (ow, oh))
                inp = Input(a, mapper, bool(hello.get("pen")) and ver >= 4)
            except Exception as exc:  # noqa: BLE001 - tell the app why
                detail = getattr(exc, "stderr", None) or str(exc)
                send({"t": "error", "msg": f"host could not create display: {str(detail).strip()[:200]}"})
                raise

            token = secrets.token_hex(16)
            vq = self.expect(token)
            want_audio, audio_note = bool(hello.get("audio")) and not a.no_audio, None
            if want_audio:
                status("Setting up audio...")
                try:
                    sound = host.Audio(a)
                    log.info("audio: streaming %s", sound.setup())
                except Exception as exc:  # noqa: BLE001
                    log.warning("audio disabled: %s", exc)
                    audio_note, want_audio = f"Audio unavailable: {exc}"[:160], False
            atoken = secrets.token_hex(16) if want_audio else None
            aq = self.expect(atoken) if want_audio else None
            ready = {"t": "ready", "w": ow, "h": oh, "token": token, "mode": monitor.kind,
                     "video_port": a.control_port if ver >= 3 else a.video_port,
                     "pen": bool(inp.pen), "quality": qname, "bitrate": ladder[0], "adaptive": adaptive}
            if want_audio:
                ready.update({"audio_token": atoken, "audio_rate": 48000})
            send(ready)
            # read the app's messages from now on, so a tablet that goes away while the stream is
            # still starting is noticed at once
            inbox, gone = queue.Queue(), threading.Event()

            def pull():
                for ln in _lines(rfile):
                    inbox.put(ln)
                gone.set()
                inbox.put(None)
            threading.Thread(target=pull, daemon=True).start()
            if audio_note:
                send({"t": "audio", "ok": False, "msg": audio_note})
            elif want_audio:
                send({"t": "audio", "ok": True, "msg": host.AUDIO_HINT})
            vsock, deadline = None, time.time() + 30
            while vsock is None and time.time() < deadline and not self.cancel.is_set() and not gone.is_set():
                try:
                    vsock = vq.get(timeout=0.5)
                except queue.Empty:
                    pass
            if vsock is None:
                if self.cancel.is_set() or gone.is_set():
                    return
                log.warning("tablet never opened the video connection (for USB, does `adb reverse` forward "
                            "port %d?)", a.control_port)
                return
            socks.append(vsock)
            vsock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            vsock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 262144)
            vsock.settimeout(None)

            enc = host.make_encoder(a, monitor, lambda: mapper.rect, (ow, oh), fps)
            enc.start(ladder[0])
            log.info("quality: %s, %d fps, %s%s", LABELS.get(qname, "Custom"), fps, fmt_rate(ladder[0]),
                     " (adaptive)" if adaptive else "")

            def end():
                log.info("video ended")
                cancel.set()
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            pump = VideoPump(enc.read, vsock, pump_limit(ladder[0]))
            pump.start(end)

            def on_rate(bps):
                try:
                    send({"t": "quality", "bitrate": bps, "quality": qname})
                except OSError:
                    pass

            ctl = Adaptive(enc, pump, ladder, on_rate, enabled=adaptive)
            ctl.start()

            if want_audio:
                def audio():
                    try:
                        asock = aq.get(timeout=30)
                    except queue.Empty:
                        return
                    socks.append(asock)
                    asock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    asock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
                    try:
                        sound.stream(asock)
                    except OSError:
                        pass
                threading.Thread(target=audio, daemon=True).start()

            if monitor.output_name:
                def on_geometry(r, moved):
                    old, mapper.rect = mapper.rect, r
                    inp.update_bounds()
                    if moved:
                        log.info("display moved/resized %dx%d+%d+%d -> %dx%d+%d+%d; touch mapping updated",
                                 old[2], old[3], old[0], old[1], r[2], r[3], r[0], r[1])
                    if moved and monitor.recapture:
                        enc.switch(enc.bitrate)  # the grabber starts again on the new area
                    elif moved and monitor.kind != "evdi" and (r[2], r[3]) != (old[2], old[3]):
                        log.warning("resolution changed while screen-grabbing; ending session so the app can reconnect")
                        try:
                            conn.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

                watcher = GeometryWatcher(monitor.output_name, rect, on_geometry, 1.0 if getattr(DESK, "wayland", False) else 0.5)
                watcher.start()

            if ver >= 3 and not a.no_clipboard:
                clip = host.Clipboard(a, lambda m: send(m))
                clip.start()

            while not cancel.is_set():
                try:
                    line = inbox.get(timeout=0.5)
                except queue.Empty:  # look at `cancel`: on Windows a shut-down socket may not wake pull()
                    continue
                if line is None:
                    break
                try:
                    msg = json.loads(line)
                    t = msg.get("t")
                    if t == "clip" and clip:
                        clip.set(str(msg["s"])[:65536])
                    elif t == "quality":
                        # the app asks for a different preset mid-session
                        n, _, lad = session_quality(a, str(msg.get("q", "pc")))
                        if n != "custom" and PRESETS[n][0] == fps:
                            qname = n
                            ctl.set_ladder(lad, f"switched to {LABELS[n]}")
                        else:
                            send({"t": "status", "msg": "Reconnect to change the frame rate."})
                    elif t == "adaptive":
                        ctl.enabled = bool(msg.get("on", True))
                    else:
                        inp.handle(msg)
                except (ValueError, KeyError, TypeError, IndexError):
                    log.debug("bad message: %r", line)
                except OSError as exc:
                    log.debug("input failed: %s", exc)
        finally:
            self.pending.pop(token, None)
            self.pending.pop(atoken, None)
            if ctl:
                ctl.stop_ev.set()
            if clip:
                clip.stop.set()
            if watcher:
                watcher.stop.set()
            if sound:
                sound.teardown()
            if enc:
                enc.stop()
            for sk in socks:
                try:
                    sk.close()
                except OSError:
                    pass
            if inp:
                inp.close()
            monitor.destroy()


def main(argv=None):
    global DESK
    p = argparse.ArgumentParser(description="DroidPane host daemon")
    p.add_argument("--bind", default="0.0.0.0", help="use 127.0.0.1 for USB-only")
    p.add_argument("--control-port", type=int, default=7532)
    p.add_argument("--video-port", type=int, default=7531, help="legacy video port (only with --allow-plain)")
    p.add_argument("--config-dir", default=None, help="certificate and paired devices (default ~/.config/droidpane)")
    p.add_argument("--allow-plain", action="store_true",
                   help="also accept unencrypted connections from older app versions (not recommended)")
    p.add_argument("--quality", choices=[*PRESETS, "custom"], default="balanced",
                   help="default preset when the app does not choose one; 'custom' uses --fps/--bitrate")
    p.add_argument("--no-adaptive", action="store_true", help="keep the bitrate fixed")
    p.add_argument("--fps", type=int, default=60, help="frame rate for --quality custom")
    p.add_argument("--bitrate", default="8M", help="bitrate for --quality custom")
    p.add_argument("--no-pen", action="store_true", help="no virtual drawing tablet (pen acts as a mouse)")
    p.add_argument("--no-audio", action="store_true", help="never stream audio (it is on whenever the app asks)")
    p.add_argument("--no-audio-default", action="store_true",
                   help="do not make the DroidPane sound card the default output while connected")
    p.add_argument("--no-pc-audio", action="store_true", help="mute the PC speakers while streaming audio")
    p.add_argument("--stdin-control", action="store_true", help="accept commands on stdin (desktop app)")
    p.add_argument("--no-clipboard", action="store_true", help="disable clipboard sync")
    p.add_argument("--no-discovery", action="store_true", help="do not broadcast the discovery beacon")
    p.add_argument("--pin", default=None, help="pairing code (random if omitted)")
    p.add_argument("--max-long", type=int, default=1920, help="cap virtual monitor's long side")
    p.add_argument("--mode", choices=host.MODES, default="auto")
    p.add_argument("--evdi-bridge", default=None, help="path to the evdi-bridge binary")
    p.add_argument("--output", default=None, help="(X11) spare xrandr output to use as the display")
    p.add_argument("--mirror-output", default=None, help="monitor to mirror (default: primary)")
    p.add_argument("--encoder", choices=host.ENCODERS, default="auto")
    p.add_argument("--input", choices=["auto", "xtest", "uinput"], default="auto",
                   help="(Linux) auto: XTest on X11, uinput on Wayland")
    p.add_argument("--vaapi-device", default="/dev/dri/renderD128")
    p.add_argument("--display", default=os.environ.get("DISPLAY", ":0"))
    p.add_argument("--cleanup", action="store_true",
                   help="only remove a virtual monitor left behind by a crash, then exit (Windows)")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args(argv)
    args.config_dir = args.config_dir or default_config_dir()

    if sys.platform == "win32":
        for f in (sys.stdout, sys.stderr):
            if hasattr(f, "reconfigure"):
                f.reconfigure(encoding="utf-8", errors="replace")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    DESK = host.init(args)
    if args.cleanup:
        host.cleanup()
        return
    problems = host.preflight(args)
    for pr in problems:
        log.error(pr)
    if problems:
        sys.exit(1)

    args.encoder = host.pick_encoder(args)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    host.network_setup(args)
    try:
        Server(args).serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        host.cleanup()


if __name__ == "__main__":
    main()
