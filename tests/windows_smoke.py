"""Checks the Windows host on a real Windows machine (or in CI). No tablet, driver or administrator
rights needed; it pairs a pretend tablet and mirrors the main monitor.

    python tests\\windows_smoke.py [path to the built droidpane-daemon.exe]
"""
import ctypes
import faulthandler
import hashlib
import json
import os
import queue
import re
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "daemon"))
import host_windows as host  # noqa: E402
import winapi  # noqa: E402

PORT, FAILS = 17632, []


def check(name, ok, note=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name} {note}", flush=True)
    if not ok:
        FAILS.append(name)


def skip(name, why):
    print(f"skip {name}: {why}", flush=True)


def units():
    sizes = {winapi.INPUT: 40, winapi.DISPLAY_DEVICEW: 840, winapi.DEVMODEW: 220, winapi.WAVEFORMATEX: 18,
             winapi.POINTER_INFO: 96, winapi.POINTER_TOUCH_INFO: 144, winapi.POINTER_PEN_INFO: 120,
             winapi.POINTER_TYPE_INFO: 152}
    for c, n in sizes.items():
        check(f"size of {c.__name__}", ctypes.sizeof(c) == n, str(ctypes.sizeof(c)))
    xml = ET.fromstring(host.edit_settings(host.MINIMAL_SETTINGS, 1920, 1200).split("?>", 1)[1])
    first = xml.find("resolutions/resolution")
    check("driver settings", (first.findtext("width"), first.findtext("height"), xml.findtext("monitors/count"))
          == ("1920", "1200", "1"))
    f = winapi.Pen.frame(winapi.INRANGE | winapi.INCONTACT | winapi.DOWN, 5, 6, 0.5, 10, -20, False, True).u.penInfo
    check("pen frame", (f.pressure, f.tiltX, f.tiltY, f.penFlags) == (512, 10, -20, winapi.PEN_BARREL))
    host.set_volume(volume=50)
    check("volume", host.apply_gain(b"\x10\x00\xf0\xff") == b"\x08\x00\xf8\xff")
    host.set_volume(volume=100)
    kb = winapi.Keyboard
    check("key names", all(kb.lookup(k)[0] for k in ("Escape", "Left", "a", "A", "7", "super")))


def desktop():
    outs = host.init().outputs()
    live = [o for o in outs if o["geom"]]
    for o in outs:
        print("    ", o)
    check("monitors", bool(live))
    print("     DXGI:", winapi.dxgi_outputs())
    x, y, w, h = winapi.virtual_screen()
    m, bad = winapi.Mouse(), []
    for px, py in ((x + 1, y + 1), (x + w // 3, y + h // 2), (x + w - 2, y + h - 2), (x + 401, y + 303)):
        m.move(px, py)
        time.sleep(0.1)
        p = ctypes.wintypes.POINT()
        winapi.user32.GetCursorPos(ctypes.byref(p))
        if (p.x, p.y) != (px, py):
            bad.append(((px, py), (p.x, p.y)))
    check("mouse lands on the exact pixel", not bad, str(bad or ""))
    text = "DroidPane \u0928\u092e\u0938\u094d\u0924\u0947 \U0001F58A\nline 2"
    winapi.clipboard_set(text)
    check("clipboard", winapi.clipboard_get() == text)
    try:
        pen = winapi.Pen()
        pen.update(x + 200, y + 200, 0.0)
        pen.update(x + 200, y + 200, 0.5, touching=True)
        pen.update(x + 200, y + 200, 0.0)
        pen.close()
        check("pen device", True)
    except OSError as exc:
        skip("pen device", exc)
    try:
        rec = winapi.Loopback()
        time.sleep(0.2)
        rec.read()
        rec.close()
        check("sound capture opens", True)
    except OSError as exc:
        skip("sound capture", exc)


def session():
    conf = tempfile.mkdtemp(prefix="droidpane-test-")
    prog = sys.argv[1:2] or [sys.executable, "-u", os.path.join(ROOT, "daemon", "droidpane_daemon.py")]
    cmd = [*prog, "--mode", "mirror", "--encoder", "x264",
           "--bind", "127.0.0.1", "--control-port", str(PORT), "--config-dir", conf, "--stdin-control",
           "--max-long", "1280", "-v"]
    d = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines, info = queue.Queue(), {}

    def reader():
        for raw in d.stdout:
            ln = raw.decode("utf-8", "replace").rstrip()
            print("    |", ln[:220], flush=True)
            for key, pat in (("pin", r"PIN: (\d{6})"), ("fp", r"FINGERPRINT (\w{64})")):
                m = re.search(pat, ln)
                if m:
                    info[key] = m.group(1)
            lines.put(ln)
    threading.Thread(target=reader, daemon=True).start()
    t0 = time.time()
    while not {"pin", "fp"} <= set(info) and time.time() - t0 < 60 and d.poll() is None:
        time.sleep(0.2)
    check("daemon starts", {"pin", "fp"} <= set(info))
    if "pin" not in info:
        return
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
    check("certificate fingerprint", hashlib.sha256(s.getpeercert(True)).hexdigest() == info["fp"])
    s.settimeout(60)
    f = s.makefile("rb")
    s.sendall((json.dumps({"t": "hello", "v": 4, "w": 1280, "h": 800, "pen": True, "audio": True, "pair": info["pin"],
                           "name": "CI tablet"}) + "\n").encode())
    msgs = {}
    while "ready" not in msgs and "error" not in msgs:
        m = json.loads(f.readline())
        msgs[m["t"]] = m
    check("pairing", "paired" in msgs)
    check("session ready", "ready" in msgs, str(msgs.get("error", "")))
    if "ready" not in msgs:
        return
    r = msgs["ready"]
    v = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
    v.sendall((r["token"] + "\n").encode())
    v.settimeout(2)
    if r.get("audio_token"):
        a = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
        a.sendall((r["audio_token"] + "\n").encode())
        a.settimeout(5)
        n, t1 = 0, time.time()
        while n < 48000 * 4 and time.time() - t1 < 5:
            n += len(a.recv(65536))
        check("sound stream runs in real time", n >= 48000 * 4, f"{n} bytes in {time.time() - t1:.1f} s")
    else:
        skip("sound stream", "no speakers here")
    buf, switched, t1 = bytearray(), False, time.time()
    while time.time() - t1 < 14:
        try:
            buf += v.recv(65536)
        except socket.timeout:
            pass
        if not switched and time.time() - t1 > 6:
            switched = True
            s.sendall(b'{"t":"quality","q":"latency"}\n')
    host.init()
    s.sendall(b'{"t":"touch","a":"move","x":0.5,"y":0.5}\n')
    time.sleep(0.5)
    p = ctypes.wintypes.POINT()
    winapi.user32.GetCursorPos(ctypes.byref(p))
    g = next(o["geom"] for o in winapi.outputs() if o["primary"])
    check("touch lands in the middle", abs(p.x - g[0] - g[2] / 2) < 3 and abs(p.y - g[1] - g[3] / 2) < 3, f"{p.x},{p.y}")
    s.sendall('{"t":"clip","s":"from tablet \u00e9"}\n'.encode())
    time.sleep(0.8)
    check("clipboard from the tablet", winapi.clipboard_get() == "from tablet \u00e9")
    path = os.path.join(conf, "v.h264")
    with open(path, "wb") as fh:
        fh.write(buf)
    dec = subprocess.run([host.ffmpeg_path(), "-v", "error", "-stats", "-i", path, "-f", "null", "-"],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True)
    frames = re.findall(r"frame=\s*(\d+)", dec.stderr)
    errors = [ln for ln in dec.stderr.splitlines() if ln.strip() and "frame=" not in ln]
    check("video decodes, also after a preset change", bool(frames) and int(frames[-1]) > 20 and not errors,
          f"{frames[-1:] or 'no'} frames, {len(buf)} bytes {errors[:2]}")
    d.stdin.write(b"quit\n")
    d.stdin.flush()
    try:
        check("quit", d.wait(20) == 0)
    except subprocess.TimeoutExpired:
        d.kill()
        check("quit", False)


if __name__ == "__main__":
    faulthandler.dump_traceback_later(240, exit=True)  # never hang: show where it is stuck, and fail
    units()
    desktop()
    session()
    print("FAILED: " + ", ".join(FAILS) if FAILS else "all checks passed")
    sys.exit(bool(FAILS))
