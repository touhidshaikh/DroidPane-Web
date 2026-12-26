"""Opens the desktop app on Windows or macOS, starts the server in mirror mode, pairs a pretend tablet, and
stops it again. Screenshots go to the folder given as the first argument.

    python tests/gui_smoke.py shots
"""
import faulthandler
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time

# Never hang: after 3 minutes print where every thread is, and fail.
faulthandler.dump_traceback_later(180, exit=True)


def icon_service_answers():
    """GitHub's macos-26-intel machines have a broken icon service: every app with a window hangs there as soon
    as macOS needs an icon. Ask for one without DroidPane; no answer means that this Mac cannot run the test."""
    script = ('ObjC.import("AppKit"); '
              '$.NSWorkspace.sharedWorkspace.iconForFile("/Applications").TIFFRepresentation.length')
    try:
        r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=30)
        print("icon service:", (r.stdout or r.stderr).strip()[:200], flush=True)
    except subprocess.TimeoutExpired:
        return False
    except OSError as exc:
        print("icon service: not checked,", exc, flush=True)
    return True


def where_stuck():
    """macOS: the native calls of this process, which Python's own trace does not show."""
    try:
        out = subprocess.run(["sample", str(os.getpid()), "2", "-mayDie"], capture_output=True, text=True,
                             timeout=25).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired) as exc:
        out = [str(exc)]
    start = next((i for i, ln in enumerate(out) if ln.startswith("Call graph")), 0)
    print("--- still running after 150 s; native calls:", *(ln[:200] for ln in out[start:start + 90]), sep="\n", flush=True)


if sys.platform == "darwin":
    if not icon_service_answers():
        print("::warning title=Desktop app not tested::The icon service of this Mac does not answer (a known fault of "
              "GitHub's macos-26-intel machines), so no app can open a window here. The Apple silicon job tests the app.")
        print("skip desktop app", flush=True)
        os._exit(0)
    stuck = threading.Timer(150, where_stuck)
    stuck.daemon = True
    stuck.start()
print("loading the app", flush=True)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOTS = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.getcwd()
os.makedirs(SHOTS, exist_ok=True)
sys.path.insert(0, os.path.join(ROOT, "daemon"))
sys.argv = ["droidpane", "--no-elevate"]
import droidpane_gui as g  # noqa: E402
from PyQt5 import QtWidgets  # noqa: E402

PORT, fails = 17633, []


def check(name, ok, note=""):
    print("ok  " if ok else "FAIL", name, note, flush=True)
    if not ok:
        fails.append(name)


def spin(seconds, until=lambda: False):
    end = time.time() + seconds
    while time.time() < end and not until():
        app.processEvents()
        time.sleep(0.01)


def no_dialog(_parent, _title, text, *_):
    """A message box would wait for a click that never comes: print it and fail instead."""
    print("FAIL the app opened a message box:", text, flush=True)
    os._exit(1)


for kind in ("warning", "question", "information", "critical"):
    setattr(QtWidgets.QMessageBox, kind, no_dialog)
print("starting Qt", flush=True)
app = QtWidgets.QApplication([])
app.setStyleSheet(g.QSS)
app.setQuitOnLastWindowClosed(False)
print("building the window", flush=True)
win = g.Main()
win.resize(900, 720)
win.show()
print("window shown", flush=True)
win.w["mode"].setCurrentText("mirror")
win.w["encoder"].setCurrentText("x264")
win.w["port"].setText(str(PORT))
win.w["discovery"].setChecked(False)
spin(1)
print("starting the server", flush=True)
win.start()
spin(40, lambda: win.pin and win.fp and win.state_lbl.text() == "Ready")
check("server starts", bool(win.pin and win.fp), win.state_lbl.text())
check("QR code", win.qr.matrix is not None, win.pair_uri()[:40])


def tablet(code):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    s = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
    f = s.makefile("rb")
    s.sendall((json.dumps({"t": "hello", "v": 4, "w": 1280, "h": 800, "pair": code, "name": "Test tablet"}) + "\n").encode())
    while True:
        m = json.loads(f.readline())
        if m["t"] in ("ready", "error"):
            break
    v = ctx.wrap_socket(socket.create_connection(("127.0.0.1", PORT), 10))
    v.sendall((m["token"] + "\n").encode())
    try:
        while v.recv(65536):
            pass
    except OSError:
        pass
    s.close()


threading.Thread(target=tablet, args=(win.pin,), daemon=True).start()
spin(25, lambda: "fps" in win.stats_lbl.text())
check("tablet connects and gets video", win.state_lbl.text().startswith("Connected") and "fps" in win.stats_lbl.text(),
      win.stats_lbl.text())
win.on_volume(60)
tabs = win.findChild(QtWidgets.QTabWidget)
for i in range(tabs.count()):
    tabs.setCurrentIndex(i)
    spin(0.4)
    win.grab().save(os.path.join(SHOTS, f"{i}-{tabs.tabText(i).lower()}.png"))
check("device list", win.dev_table.item(0, 0).text() == "Test tablet")
win.disconnect()
spin(15, lambda: win.state_lbl.text() == "Ready")
check("disconnect", win.state_lbl.text() == "Ready")
win.stop()
spin(20, lambda: not win.running())
check("stop", not win.running(), win.state_lbl.text())
print(win.log.toPlainText()[-3000:] if fails else "all checks passed")
sys.stdout.flush()
os._exit(bool(fails))
