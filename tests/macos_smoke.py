"""Checks the macOS host on a real Mac (or in CI). No tablet needed: it pairs a pretend one.

    daemon/build-mac-helper.sh
    pip3 install -r packaging/macos/requirements.txt imageio-ffmpeg
    python3 tests/macos_smoke.py [path to the built droidpane-daemon]

Capture needs the Screen Recording permission and mouse checks need Accessibility, both for the program
this is started from (Terminal). GitHub's Macs normally have them. Missing ones are reported as "skip".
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "daemon"))
import host_macos as host  # noqa: E402

PORT, FAILS = 17632, []


def check(name, ok, note=""):
    print(f"{'ok  ' if ok else 'FAIL'} {name} {note}", flush=True)
    if not ok:
        FAILS.append(name)
    return ok


def skip(name, why):
    print(f"skip {name}: {why}", flush=True)


def cursor():
    app, cf = host.frameworks()
    app.CGEventGetLocation.restype, app.CGEventGetLocation.argtypes = host.CGPoint, [ctypes.c_void_p]
    ev = app.CGEventCreate(None)
    p = app.CGEventGetLocation(ev)
    cf.CFRelease(ev)
    return p.x, p.y


def basics(allowed):
    outs = host.init().outputs()
    for o in outs:
        print("    ", o)
    check("displays", any(o["geom"] for o in outs))
    if allowed["input"]:
        dev, bad = host.InputBackend(argparse_like(), True), []
        g = next(o["geom"] for o in outs if o["primary"])
        for px, py in ((g[0] + 200, g[1] + 300), (g[0] + g[2] - 40, g[1] + g[3] - 60)):
            dev.move(px, py)
            time.sleep(0.2)
            at = cursor()
            if abs(at[0] - px) > 1 or abs(at[1] - py) > 1:
                bad.append(((px, py), at))
        check("mouse lands where it should", not bad, str(bad or ""))
        dev.pen.update(g[0] + 300, g[1] + 300, 0.0)
        dev.close()
    else:
        skip("mouse", "no Accessibility permission")


def decode(data):
    """(pictures, errors) of an H.264 stream."""
    import imageio_ffmpeg
    fd, path = tempfile.mkstemp(suffix=".h264")
    with open(fd, "wb") as fh:
        fh.write(data)
    dec = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-stats", "-i", path, "-f", "null", "-"],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True)
    frames = re.findall(r"frame=\s*(\d+)", dec.stderr)
    return int(frames[-1]) if frames else 0, [ln for ln in dec.stderr.splitlines() if ln.strip() and "frame=" not in ln]


def encoder():
    """The encoder without any capture, to tell the two apart."""
    try:
        r = subprocess.run([host.helper_path(), "encodertest", "1280", "800", "30", "6000000"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        n, errors = decode(r.stdout)
        check("encoder", r.returncode == 0 and n >= 25 and not errors, f"{n} frames, {len(r.stdout)} bytes {errors[:2]}")
        print("    |", r.stderr.decode("utf-8", "replace").strip().replace("\n", "\n    | "), flush=True)
    except subprocess.TimeoutExpired as exc:
        check("encoder", False, f"no answer in 30 s; it said: {(exc.stderr or b'').decode('utf-8', 'replace').strip()}")


def capture_service_log():
    """What macOS itself says about the capture, when there was no picture."""
    try:
        out = subprocess.run(["log", "show", "--last", "2m", "--style", "compact", "--predicate",
                              'process == "replayd" OR (process == "droidpane-mac-helper" AND messageType == error)'],
                             capture_output=True, text=True, timeout=60).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired) as exc:
        out = [str(exc)]
    print("--- macOS capture service, last lines")
    for ln in out[-60:]:
        print("    :", ln[:260], flush=True)


def argparse_like():
    class A:
        no_pen, mode, mirror_output, cancel = False, "virtual", None, None
    return A


def session(mode, allowed):
    print(f"--- session, --mode {mode}", flush=True)
    conf = tempfile.mkdtemp(prefix="droidpane-test-")
    prog = sys.argv[1:2] or [sys.executable, "-u", os.path.join(ROOT, "daemon", "droidpane_daemon.py")]
    d = subprocess.Popen([*prog, "--mode", mode, "--bind", "127.0.0.1", "--control-port", str(PORT), "--config-dir", conf,
                          "--stdin-control", "--max-long", "1280", "-v"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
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
    if not check("daemon starts", {"pin", "fp"} <= set(info)):
        return
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

    def connect(token=None):
        c = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
        c.settimeout(45)
        if token:
            c.sendall((token + "\n").encode())
            c.settimeout(2)
        return c
    s = connect()
    check("certificate fingerprint", hashlib.sha256(s.getpeercert(True)).hexdigest() == info["fp"])
    f = s.makefile("rb")
    s.sendall((json.dumps({"t": "hello", "v": 4, "w": 1280, "h": 800, "pen": True, "audio": True, "pair": info["pin"],
                           "name": "CI tablet"}) + "\n").encode())
    msgs = {}
    while "ready" not in msgs and "error" not in msgs:
        m = json.loads(f.readline() or b'{"t":"error","msg":"connection closed"}')
        msgs[m["t"]] = m
    check("pairing", "paired" in msgs)
    if "ready" not in msgs:
        if not allowed["screen"]:
            skip("picture", "no Screen Recording permission")
        else:
            check(f"session ready ({mode})", False, str(msgs["error"]))
        d.stdin.close()
        d.wait(20)
        return
    r = msgs["ready"]
    check(f"session ready ({mode})", r["mode"] == mode, r["mode"])
    v, buf, switched, t1, first, nudged = connect(r["token"]), bytearray(), False, time.time(), None, 0.0
    a = connect(r["audio_token"]) if r.get("audio_token") else None
    v.settimeout(0.5)
    # touch and clipboard first: they do not depend on the picture
    if allowed["input"]:
        s.sendall(b'{"t":"touch","a":"move","x":0.5,"y":0.5}\n')
        time.sleep(1.5)
        geoms = [o["geom"] for o in host.DESK.outputs() if o["geom"]
                 and (o["primary"] if mode == "mirror" else o["geom"][2:] == (1280, 800) and not o["primary"])]
        x, y = cursor()
        check("touch lands in the middle of the tablet's display",
              any(abs(x - g[0] - g[2] / 2) < 3 and abs(y - g[1] - g[3] / 2) < 3 for g in geoms), f"{x},{y} {geoms}")
    s.sendall('{"t":"clip","s":"from tablet \u00e9"}\n'.encode())
    time.sleep(1)
    got = subprocess.run(["pbpaste"], capture_output=True, env={**os.environ, "LANG": "en_US.UTF-8"}).stdout.decode()
    check("clipboard from the tablet", got == "from tablet \u00e9", repr(got[:40]))
    t1 = time.time()
    # 12 seconds from the first picture; the start may take a few attempts
    while time.time() - (first or t1) < (12 if first else 50):
        try:
            data = v.recv(65536)
            if not data:
                break
            buf += data
            first = first or time.time()
        except socket.timeout:
            pass
        now = time.time()
        if allowed["input"] and now - nudged > 0.3:  # something has to move, or there is little to send
            nudged = now
            try:
                s.sendall(b'{"t":"touch","a":"move","x":%.3f,"y":0.4}\n' % (0.2 + now % 3 / 5))
            except OSError:
                break  # the server ended the session
        if not switched and first and now - first > 6:
            switched = True
            s.sendall(b'{"t":"quality","q":"latency"}\n')
    print(f"     first picture after {first - t1:.1f} s" if first else "     no picture at all")
    if a:
        try:
            n = len(a.recv(65536))
        except OSError:
            n = 0
        print(f"     sound: {n} bytes (a Mac without speakers may give none)")
    whole = bytes(buf[:max(buf.rfind(b"\0\0\0\1\x09"), 0)])  # without the last picture, which is cut off
    n, errors = decode(whole)
    if not check("video decodes, also after a preset change", n >= 10 and not errors, f"{n} frames, {len(buf)} bytes {errors[:2]}"):
        capture_service_log()
    d.stdin.write(b"quit\n")
    d.stdin.flush()
    try:
        check("quit", d.wait(20) == 0)
    except subprocess.TimeoutExpired:
        d.kill()
        check("quit", False)
    if mode == "virtual":
        time.sleep(3)
        check("the virtual display is gone again", all((o["geom"] or (0, 0, 0, 0))[2:] != (1280, 800) or o["primary"]
                                                       for o in host.DESK.outputs()))


if __name__ == "__main__":
    faulthandler.dump_traceback_later(390, exit=True)  # never hang: show where it is stuck, and fail
    can = host.permissions()
    print("permissions:", can)
    basics(can)
    encoder()
    session("mirror", can)
    session("virtual", can)
    host.cleanup()
    print("FAILED: " + ", ".join(FAILS) if FAILS else "all checks passed")
    sys.exit(bool(FAILS))
