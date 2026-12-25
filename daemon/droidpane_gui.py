#!/usr/bin/env python3
"""DroidPane for Linux, Windows and macOS: control window + system-tray app for the DroidPane host daemon.

Start/stop the server, see who is connected, control the tablet's volume, read the logs, and let it
keep running in the tray when the window is closed.   Needs PyQt5 (see the README).
"""
import json
import os
import re
import urllib.parse
import platform
import shutil
import subprocess
import sys
import threading
import time
from collections import deque

from PyQt5 import QtCore, QtGui, QtNetwork, QtWidgets
from PyQt5.QtCore import Qt

try:
    import qrcode  # sudo apt install python3-qrcode
except ImportError:
    qrcode = None

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
FROZEN = getattr(sys, "frozen", False)  # the installed Windows version (PyInstaller)
NO_WINDOW = {"creationflags": subprocess.CREATE_NO_WINDOW} if IS_WIN else {}
DAEMON = os.path.join(HERE, "droidpane_daemon.py")
ASSETS = os.path.join(HERE, "assets")
if IS_WIN:
    import host_windows
    from security import default_config_dir
    from streaming import local_ips
    CFG_DIR = default_config_dir()
elif IS_MAC:
    import host_macos
    from security import default_config_dir
    from streaming import local_ips
    CFG_DIR = default_config_dir()
else:
    CFG_DIR = os.path.expanduser("~/.config/droidpane")
TASK = "DroidPane"  # Windows: scheduled task that opens DroidPane at log-on
CFG = os.path.join(CFG_DIR, "gui.json")
AUTOSTART = os.path.expanduser("~/Library/LaunchAgents/dev.droidpane.host.plist" if IS_MAC else
                               "~/.config/autostart/droidpane.desktop")
SINK = "droidpane"
QUALITY = [("balanced", "Balanced (recommended)"), ("latency", "Lowest latency"), ("quality", "Best quality"),
           ("saver", "Data saver (30 fps)"), ("custom", "Custom (fps and bitrate below)")]
DEFAULTS = {"quality": "balanced", "adaptive": True, "pen": True, "allow_plain": False, "mode": "evdi", "encoder": "auto", "fps": "60", "bitrate": "8M", "max_long": "1920", "port": "7532",
            "pin": "", "audio_default": True, "pc_audio": True, "clipboard": True, "usb": True, "discovery": True,
            "audio": True, "verbose": False, "autostart": False, "autoserve": False, "start_hidden": False, "close_to_tray": True,
            "notify": True}
if IS_WIN or IS_MAC:
    DEFAULTS["mode"] = "virtual"

BG, CARD, EDGE, TEXT, MUTED = "#0E1320", "#161D30", "#243049", "#EAF0FF", "#8B97B5"
CYAN, GREEN, PURPLE, RED, AMBER = "#22D3EE", "#4ADE80", "#7C5CFF", "#F87171", "#FBBF24"
FONT = "'Segoe UI'" if IS_WIN else "'Helvetica Neue'" if IS_MAC else "'Inter','Noto Sans','DejaVu Sans'"
MONO = "'Consolas'" if IS_WIN else "'Menlo'" if IS_MAC else "'DejaVu Sans Mono','monospace'"
QSS = f"""
* {{ font-family: {FONT}; font-size: 13px; color: {TEXT}; }}
QMainWindow, QWidget#root {{ background: {BG}; }}
QWidget {{ background: transparent; }}
QFrame#card {{ background: {CARD}; border: 1px solid {EDGE}; border-radius: 14px; }}
QLabel#muted {{ color: {MUTED}; }}
QLabel#big {{ font-size: 22px; font-weight: 700; }}
QLabel#pin {{ font-family: {MONO}; font-size: 34px; font-weight: 700; letter-spacing: 6px; color: {GREEN}; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {MUTED}; padding: 10px 18px; margin-right: 4px; border-bottom: 2px solid transparent; font-weight: 600; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {CYAN}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QPushButton {{ background: {CARD}; border: 1px solid {EDGE}; border-radius: 10px; padding: 9px 16px; font-weight: 600; }}
QPushButton:hover {{ border-color: {CYAN}; }}
QPushButton:disabled {{ color: #4B5675; border-color: #1B2438; }}
QPushButton#primary {{ border: none; color: #04121A; background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CYAN}, stop:1 {GREEN}); }}
QPushButton#primary:disabled {{ background: #1B2438; color: #4B5675; }}
QPushButton#danger {{ color: {RED}; }}
QLineEdit, QComboBox {{ background: #0B101D; border: 1px solid {EDGE}; border-radius: 8px; padding: 7px 10px; selection-background-color: {PURPLE}; }}
QComboBox QAbstractItemView {{ background: {CARD}; border: 1px solid {EDGE}; selection-background-color: {PURPLE}; }}
QCheckBox {{ spacing: 8px; padding: 3px 0; }}
QCheckBox::indicator {{ width: 18px; height: 18px; border-radius: 5px; border: 1px solid {EDGE}; background: #0B101D; }}
QCheckBox::indicator:checked {{ background: {CYAN}; border-color: {CYAN}; }}
QPlainTextEdit {{ background: #0A0F1B; border: 1px solid {EDGE}; border-radius: 10px; font-family: {MONO}; font-size: 12px; padding: 8px; }}
QSlider::groove:horizontal {{ height: 8px; border-radius: 4px; background: #0B101D; border: 1px solid {EDGE}; }}
QSlider::sub-page:horizontal {{ border-radius: 4px; background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 {CYAN}, stop:1 {GREEN}); }}
QSlider::handle:horizontal {{ background: white; width: 18px; height: 18px; margin: -6px 0; border-radius: 9px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; }}
QScrollBar::handle:vertical {{ background: {EDGE}; border-radius: 5px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QToolTip {{ background: {CARD}; color: {TEXT}; border: 1px solid {EDGE}; }}
"""


def autostart_on():
    if not IS_WIN:
        return os.path.exists(AUTOSTART)
    return subprocess.run(["schtasks", "/query", "/tn", TASK], capture_output=True, **NO_WINDOW).returncode == 0


def gui_command(*extra):
    """How to open this app again (installed .exe, or python + this file)."""
    if FROZEN:
        return [sys.executable, *extra]
    exe = sys.executable.replace("python.exe", "pythonw.exe") if IS_WIN else sys.executable
    return [exe, os.path.abspath(__file__), *extra]


def set_autostart_windows(on):
    """A scheduled task, because Windows does not open programs that need administrator rights
    from the normal Startup folder."""
    if on:
        cmd = ["schtasks", "/create", "/f", "/tn", TASK, "/sc", "onlogon", "/rl", "highest", "/it",
               "/ru", f"{os.environ.get('USERDOMAIN', '.')}\\{os.environ.get('USERNAME', '')}",
               "/tr", subprocess.list2cmdline(gui_command("--hidden"))]
    else:
        cmd = ["schtasks", "/delete", "/f", "/tn", TASK]
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", **NO_WINDOW)
    return "" if r.returncode == 0 else (r.stderr or r.stdout).strip()


def card(layout_cls=QtWidgets.QVBoxLayout, margins=16, spacing=8):
    f = QtWidgets.QFrame()
    f.setObjectName("card")
    lay = layout_cls(f)
    lay.setContentsMargins(margins, margins, margins, margins)
    lay.setSpacing(spacing)
    return f, lay


def label(text="", name=None, wrap=False):
    l = QtWidgets.QLabel(text)
    if name:
        l.setObjectName(name)
    l.setWordWrap(wrap)
    return l


class Spark(QtWidgets.QWidget):
    """Tiny live chart of the stream's Mbit/s."""

    def __init__(self):
        super().__init__()
        self.vals = deque([0.0] * 60, maxlen=60)
        self.setMinimumHeight(54)

    def push(self, v):
        self.vals.append(v)
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = self.width(), self.height()
        top = max(1.0, max(self.vals) * 1.2)
        pts = [QtCore.QPointF(i * w / (len(self.vals) - 1), h - 4 - (v / top) * (h - 8)) for i, v in enumerate(self.vals)]
        path = QtGui.QPainterPath(QtCore.QPointF(0, h))
        for pt in pts:
            path.lineTo(pt)
        path.lineTo(w, h)
        g = QtGui.QLinearGradient(0, 0, 0, h)
        g.setColorAt(0, QtGui.QColor(34, 211, 238, 90))
        g.setColorAt(1, QtGui.QColor(34, 211, 238, 0))
        p.fillPath(path, g)
        p.setPen(QtGui.QPen(QtGui.QColor(CYAN), 2))
        p.drawPolyline(QtGui.QPolygonF(pts))


class QrView(QtWidgets.QWidget):
    """Draws a QR code (white quiet zone, dark modules)."""

    def __init__(self, size=176):
        super().__init__()
        self.matrix = None
        self.setFixedSize(size, size)

    def set_text(self, text):
        if qrcode is None or not text:
            self.matrix = None
        else:
            q = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
            q.add_data(text)
            q.make(fit=True)
            self.matrix = q.get_matrix()
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        r = self.rect()
        if not self.matrix:
            p.setPen(QtGui.QColor(MUTED))
            p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 12, 12)
            p.drawText(r, Qt.AlignCenter | Qt.TextWordWrap,
                       "Start the server\nto show the code" if qrcode else "Install python3-qrcode\nfor a QR code")
            return
        n = len(self.matrix)
        cell = min(r.width(), r.height()) // n
        off = (r.width() - cell * n) // 2
        p.fillRect(r, QtGui.QColor("white"))
        p.setPen(Qt.NoPen)
        p.setBrush(QtGui.QColor("#0E1320"))
        for y, row in enumerate(self.matrix):
            for x, on in enumerate(row):
                if on:
                    p.drawRect(off + x * cell, off + y * cell, cell, cell)


class Dot(QtWidgets.QLabel):
    COLORS = {"off": "#4B5675", "ready": AMBER, "live": GREEN, "error": RED}

    def __init__(self):
        super().__init__()
        self.setFixedSize(14, 14)
        self.set("off")

    def set(self, kind):
        self.setStyleSheet(f"background:{self.COLORS[kind]}; border-radius:7px;")


class Main(QtWidgets.QMainWindow):
    usb_text = QtCore.pyqtSignal(str)
    usb_log = QtCore.pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.cfg = dict(DEFAULTS)
        try:
            self.cfg.update(json.load(open(CFG)))
        except (OSError, ValueError):
            pass
        self.setWindowTitle("DroidPane")
        self.setWindowIcon(QtGui.QIcon(os.path.join(ASSETS, "icon.png")))
        self.resize(820, 640)
        self.setMinimumSize(700, 560)
        self.proc = None
        self.pin = ""
        self.fp = ""
        self.ips = []
        self.peer = ""
        self.since = None
        self.wants_quit = False
        self.restarting = False
        self.adb_serials = set()
        self.w = {}
        self._build()
        self._tray()
        self.usb_text.connect(self.usb_lbl.setText)
        self.usb_log.connect(lambda t: self.log_line("INFO " + t))
        threading.Thread(target=self.usb_loop, daemon=True).start()
        self.timer = QtCore.QTimer(self, interval=1000, timeout=self.tick)
        self.timer.start()
        self.set_state("off", "Stopped", "Press Start to let your tablet connect")
        self.refresh_addrs()

    # ------------------------------------------------------------------ UI
    def _build(self):
        root = QtWidgets.QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        v = QtWidgets.QVBoxLayout(root)
        v.setContentsMargins(22, 16, 22, 16)
        head = QtWidgets.QHBoxLayout()
        logo = QtWidgets.QLabel()
        logo.setPixmap(QtGui.QPixmap(os.path.join(ASSETS, "emblem.png")).scaledToHeight(54, Qt.SmoothTransformation))
        head.addWidget(logo)
        title = QtWidgets.QLabel(f'<span style="font-size:26px;font-weight:800">Droid</span>'
                                 f'<span style="font-size:26px;font-weight:800;color:{GREEN}">Pane</span><br>'
                                 f'<span style="color:{MUTED};letter-spacing:2px;font-size:10px">EXTENDED DISPLAY FOR {"WINDOWS" if IS_WIN else "MAC" if IS_MAC else "LINUX"}</span>')
        head.addWidget(title)
        head.addStretch()
        self.dot = Dot()
        self.pill = label("Stopped", "muted")
        head.addWidget(self.dot)
        head.addWidget(self.pill)
        v.addLayout(head)
        tabs = QtWidgets.QTabWidget()
        v.addWidget(tabs, 1)
        tabs.addTab(self._dash(), "Dashboard")
        tabs.addTab(self._devices(), "Devices")
        tabs.addTab(self._audio(), "Audio")
        tabs.addTab(self._settings(), "Settings")
        tabs.addTab(self._logs(), "Logs")

    def _dash(self):
        page = QtWidgets.QWidget()
        g = QtWidgets.QVBoxLayout(page)
        g.setSpacing(12)
        top, tl = card(spacing=4)
        self.state_lbl = label("", "big")
        self.detail_lbl = label("", "muted", True)
        tl.addWidget(self.state_lbl)
        tl.addWidget(self.detail_lbl)
        btns = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("Start")
        self.start_btn.setObjectName("primary")
        self.stop_btn = QtWidgets.QPushButton("Stop")
        self.disc_btn = QtWidgets.QPushButton("Disconnect tablet")
        self.restart_btn = QtWidgets.QPushButton("Restart")
        for b, fn in ((self.start_btn, self.start), (self.stop_btn, self.stop), (self.disc_btn, self.disconnect),
                      (self.restart_btn, self.restart)):
            b.clicked.connect(fn)
            b.setMinimumHeight(38)
            btns.addWidget(b)
        tl.addSpacing(6)
        tl.addLayout(btns)
        g.addWidget(top)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(12)
        pinc, pl = card(QtWidgets.QHBoxLayout, spacing=16)
        self.qr = QrView()
        pl.addWidget(self.qr)
        side = QtWidgets.QVBoxLayout()
        side.addWidget(label("Pair a new tablet", "muted"))
        side.addWidget(label("In the app tap <b>Scan to pair</b>, or type this code:", wrap=True))
        self.pin_lbl = label("------", "pin")
        side.addWidget(self.pin_lbl)
        self.ident_lbl = label("", "muted", True)
        side.addWidget(self.ident_lbl)
        pb = QtWidgets.QHBoxLayout()
        cp = QtWidgets.QPushButton("Copy code")
        cp.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.pin))
        newp = QtWidgets.QPushButton("New code")
        newp.clicked.connect(self.new_pin)
        pb.addWidget(cp)
        pb.addWidget(newp)
        side.addLayout(pb)
        side.addStretch()
        pl.addLayout(side, 1)
        row.addWidget(pinc, 3)
        conn, cl = card()
        cl.addWidget(label("Connect your tablet", "muted"))
        self.addr_lbl = label("", wrap=True)
        self.usb_lbl = label("", wrap=True)
        cl.addWidget(self.addr_lbl)
        cl.addWidget(self.usb_lbl)
        cl.addStretch()
        row.addWidget(conn, 2)
        cl.addWidget(label("Paired tablets reconnect without a code. Manage them in the Devices tab.",
                           "muted", True))
        g.addLayout(row)

        live, ll = card()
        h = QtWidgets.QHBoxLayout()
        h.addWidget(label("Live stream", "muted"))
        h.addStretch()
        self.stats_lbl = label("", "muted")
        h.addWidget(self.stats_lbl)
        ll.addLayout(h)
        self.spark = Spark()
        ll.addWidget(self.spark)
        g.addWidget(live)
        g.addStretch()
        return page

    def _devices(self):
        page = QtWidgets.QWidget()
        g = QtWidgets.QVBoxLayout(page)
        c, l = card(spacing=10)
        l.addWidget(label("Paired tablets", "big"))
        l.addWidget(label("These tablets can connect without a code. Revoke one you lost or no longer use; "
                          "it will need to pair again.", "muted", True))
        self.dev_table = QtWidgets.QTableWidget(0, 4)
        self.dev_table.setHorizontalHeaderLabels(["Name", "Paired", "Last seen", ""])
        self.dev_table.verticalHeader().setVisible(False)
        self.dev_table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.dev_table.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.dev_table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        for col in (1, 2, 3):
            self.dev_table.horizontalHeader().setSectionResizeMode(col, QtWidgets.QHeaderView.ResizeToContents)
        self.dev_table.setStyleSheet(f"QTableWidget {{ background: #0B101D; border: 1px solid {EDGE}; border-radius: 10px; }}"
                                     f"QHeaderView::section {{ background: {CARD}; color: {MUTED}; border: none; padding: 6px; }}")
        l.addWidget(self.dev_table)
        g.addWidget(c, 1)
        c2, l2 = card()
        l2.addWidget(label("This PC's identity", "muted"))
        self.fp_lbl = label("Start the server once to create it.", wrap=True)
        self.fp_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        l2.addWidget(self.fp_lbl)
        l2.addWidget(label("Every connection is encrypted (TLS). The tablet remembers this identity and refuses "
                           "to connect if it ever changes, so nobody can pretend to be your PC.", "muted", True))
        g.addWidget(c2)
        self.refresh_devices()
        return page

    def refresh_devices(self):
        path = os.path.join(CFG_DIR, "paired.json")
        try:
            devs = json.load(open(path))
        except (OSError, ValueError):
            devs = {}
        t = self.dev_table
        t.setRowCount(0)
        fmt = lambda ts: time.strftime("%d %b %Y %H:%M", time.localtime(ts)) if ts else "-"
        for dev_id, d in sorted(devs.items(), key=lambda kv: -kv[1].get("last_seen", 0)):
            r = t.rowCount()
            t.insertRow(r)
            t.setItem(r, 0, QtWidgets.QTableWidgetItem(d.get("name", "device")))
            t.setItem(r, 1, QtWidgets.QTableWidgetItem(fmt(d.get("paired"))))
            t.setItem(r, 2, QtWidgets.QTableWidgetItem(fmt(d.get("last_seen"))))
            b = QtWidgets.QPushButton("Revoke")
            b.setObjectName("danger")
            b.clicked.connect(lambda _=False, i=dev_id, n=d.get("name", "device"): self.revoke(i, n))
            t.setCellWidget(r, 3, b)
        if not devs:
            t.insertRow(0)
            t.setItem(0, 0, QtWidgets.QTableWidgetItem("No paired tablets yet"))

    def revoke(self, dev_id, name):
        if QtWidgets.QMessageBox.question(self, "DroidPane", f"Revoke “{name}”? It will need to pair again.") \
                != QtWidgets.QMessageBox.Yes:
            return
        path = os.path.join(CFG_DIR, "paired.json")
        try:
            devs = json.load(open(path))
            devs.pop(dev_id, None)
            tmp = path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(devs, f, indent=1)
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except (OSError, ValueError) as exc:
            QtWidgets.QMessageBox.warning(self, "DroidPane", f"Could not revoke: {exc}")
            return
        self.command(f"revoke {dev_id}")
        self.log_line(f"INFO revoked {name}")
        self.refresh_devices()

    def _audio(self):
        page = QtWidgets.QWidget()
        g = QtWidgets.QVBoxLayout(page)
        c, l = card(spacing=10)
        l.addWidget(label("Tablet volume", "big"))
        l.addWidget(label("The tablet plays what your computer plays. This slider sets how loud the tablet is; "
                          "the computer's own volume does not change." if IS_WIN or IS_MAC else
                          "DroidPane adds a sound card called “DroidPane” to your PC. While a tablet is connected "
                          "it is the default output, so it also appears (with its own slider) in the KDE/GNOME "
                          "volume control. Move this slider to set how loud the tablet plays.", "muted", True))
        row = QtWidgets.QHBoxLayout()
        self.vol = QtWidgets.QSlider(Qt.Horizontal)
        self.vol.setRange(0, 150)
        self.vol.setValue(100)
        self.vol_lbl = label("100%")
        self.vol_lbl.setMinimumWidth(48)
        self.mute_btn = QtWidgets.QPushButton("Mute")
        self.mute_btn.setCheckable(True)
        self.vol.valueChanged.connect(self.on_volume)
        self.mute_btn.clicked.connect(self.on_mute)
        row.addWidget(self.vol, 1)
        row.addWidget(self.vol_lbl)
        row.addWidget(self.mute_btn)
        l.addLayout(row)
        self.audio_state = label("Start the server and connect the tablet to control its volume.", "muted", True)
        l.addWidget(self.audio_state)
        g.addWidget(c)
        c2, l2 = card()
        l2.addWidget(label("Audio options (apply on next Start)", "muted"))
        l2.addWidget(self.check("audio", "Stream PC audio to the tablet (the tablet app also has a switch)"))
        if not (IS_WIN or IS_MAC):  # these two are about the virtual sound card, which only Linux has
            l2.addWidget(self.check("audio_default", "Make DroidPane the default output while a tablet is connected"))
            l2.addWidget(self.check("pc_audio", "Keep playing on the PC speakers too"))
        g.addWidget(c2)
        g.addStretch()
        self.vol_timer = QtCore.QTimer(self, interval=2000, timeout=self.poll_volume)
        self.vol_timer.start()
        self._vol_busy = False
        return page

    def check(self, key, text):
        cb = QtWidgets.QCheckBox(text)
        cb.setChecked(bool(self.cfg[key]))
        self.w[key] = cb
        return cb

    def combo(self, key, values, editable=True):
        cb = QtWidgets.QComboBox()
        cb.setEditable(editable)
        cb.addItems(values)
        cb.setCurrentText(str(self.cfg[key]))
        self.w[key] = cb
        return cb

    def _settings(self):
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setFrameShape(QtWidgets.QFrame.NoFrame)
        page = QtWidgets.QWidget()
        sc.setWidget(page)
        g = QtWidgets.QVBoxLayout(page)
        c, l = card(QtWidgets.QGridLayout)
        qual = QtWidgets.QComboBox()
        for key, text in QUALITY:
            qual.addItem(text, key)
        keys = [k for k, _ in QUALITY]
        qual.setCurrentIndex(keys.index(self.cfg["quality"]) if self.cfg["quality"] in keys else 0)
        self.w["quality"] = qual
        rows = [("Stream quality", qual),
                ("Custom frames per second", self.combo("fps", ["60", "45", "30"])),
                ("Custom bitrate", self.combo("bitrate", ["4M", "6M", "8M", "12M", "16M", "25M"])),
                ("Display mode", self.combo("mode", ["virtual", "auto", "mirror"] if IS_WIN or IS_MAC else ["evdi", "auto", "mirror"], False)),
                ("Encoder", self.combo("encoder", ["auto", "nvenc", "amf", "qsv", "x264"] if IS_WIN else
                                         ["auto"] if IS_MAC else ["auto", "nvenc", "vaapi", "x264"], False)),
                ("Max long side (px)", self.combo("max_long", ["1280", "1600", "1920", "2560"])),
                ("Port", None)]
        for r, (t, wdg) in enumerate(rows):
            l.addWidget(label(t), r, 0)
            if wdg:
                l.addWidget(wdg, r, 1)
        port = QtWidgets.QLineEdit(str(self.cfg["port"]))
        self.w["port"] = port
        l.addWidget(port, 6, 1)
        l.setColumnStretch(1, 1)
        g.addWidget(c)
        cq, lq = card()
        lq.addWidget(label("Stream and input", "muted"))
        lq.addWidget(self.check("adaptive", "Adapt the bitrate to the network (lower it when Wi-Fi struggles)"))
        lq.addWidget(self.check("pen", "Pen pressure: a stylus works like a pen on a drawing tablet (Krita, Photoshop, ...)" if IS_WIN or IS_MAC else
                                "Pen pressure: a stylus becomes a drawing tablet (Krita, GIMP, Xournal++)"))
        lq.addWidget(self.check("allow_plain", "Also accept older app versions without encryption (not recommended)"))
        lq.addWidget(label("The tablet app can pick its own quality; this is the default when it uses the PC setting.",
                           "muted", True))
        g.addWidget(cq)
        c2, l2 = card()
        l2.addWidget(label("Behaviour", "muted"))
        for k, t in (("usb", "Set up USB automatically when a tablet is plugged in (adb)"),
                     ("clipboard", "Sync clipboard" if IS_WIN or IS_MAC else "Sync clipboard (needs xclip)"),
                     ("discovery", "Announce this PC on the network so the app can find it"),
                     ("autoserve", "Start the server as soon as DroidPane opens"),
                     ("start_hidden", "Open hidden in the tray"),
                     ("close_to_tray", "Closing the window keeps DroidPane running in the tray"),
                     ("notify", "Show a notification when a tablet connects or disconnects"),
                     ("verbose", "Verbose logs")):
            l2.addWidget(self.check(k, t))
        self.w["autostart"] = QtWidgets.QCheckBox("Start DroidPane when I log in")
        self.w["autostart"].setChecked(autostart_on())
        l2.addWidget(self.w["autostart"])
        g.addWidget(c2)
        save = QtWidgets.QPushButton("Save settings")
        save.setObjectName("primary")
        save.setMinimumHeight(38)
        save.clicked.connect(self.save)
        g.addWidget(save)
        g.addWidget(label("Server settings apply the next time you press Start.", "muted"))
        g.addStretch()
        return sc

    def _logs(self):
        page = QtWidgets.QWidget()
        g = QtWidgets.QVBoxLayout(page)
        bar = QtWidgets.QHBoxLayout()
        for t, fn in (("Clear", lambda: self.log.clear()), ("Copy all", lambda: QtWidgets.QApplication.clipboard()
                                                            .setText(self.log.toPlainText())),
                      ("Save...", self.save_log)):
            b = QtWidgets.QPushButton(t)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        self.follow = QtWidgets.QCheckBox("Follow")
        self.follow.setChecked(True)
        bar.addWidget(self.follow)
        g.addLayout(bar)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        g.addWidget(self.log, 1)
        return page

    # ----------------------------------------------------------------- tray
    def _tray(self):
        self.tray = None
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            self.cfg["close_to_tray"] = False
            return
        self.tray = QtWidgets.QSystemTrayIcon(QtGui.QIcon(os.path.join(ASSETS, "tray.png")), self)
        m = QtWidgets.QMenu()
        self.act_show = m.addAction("Open DroidPane", self.show_window)
        m.addSeparator()
        self.act_toggle = m.addAction("Start server", self.toggle_server)
        self.act_disc = m.addAction("Disconnect tablet", self.disconnect)
        m.addSeparator()
        m.addAction("Quit", self.quit_app)
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.show_window() if r in (
            QtWidgets.QSystemTrayIcon.Trigger, QtWidgets.QSystemTrayIcon.DoubleClick) else None)
        self.tray.setToolTip("DroidPane")
        self.tray.show()

    def show_window(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, e):
        if self.wants_quit or not (self.tray and self.w["close_to_tray"].isChecked()):
            self.shutdown()
            e.accept()
            QtWidgets.QApplication.quit()
        else:
            e.ignore()
            self.hide()
            self.notify("Still running in the tray", "Click the tray icon to open DroidPane.")

    def quit_app(self):
        self.wants_quit = True
        self.close()

    def notify(self, title, msg):
        if self.tray and self.w["notify"].isChecked():
            self.tray.showMessage(title, msg, QtWidgets.QSystemTrayIcon.Information, 4000)

    # ---------------------------------------------------------------- state
    def running(self):
        return self.proc is not None and self.proc.state() != QtCore.QProcess.NotRunning

    def set_state(self, kind, title, detail=""):
        self.dot.set(kind)
        self.pill.setText(title.split(":")[0])
        self.state_lbl.setText(title)
        self.detail_lbl.setText(detail)
        run = self.running()
        self.start_btn.setEnabled(not run)
        self.stop_btn.setEnabled(run)
        self.restart_btn.setEnabled(run)
        live = title.startswith("Connected")
        self.disc_btn.setEnabled(live)
        if self.tray:
            self.act_toggle.setText("Stop server" if run else "Start server")
            self.act_disc.setEnabled(live)
            self.tray.setToolTip(f"DroidPane - {title}")

    def refresh_addrs(self):
        try:
            if IS_WIN or IS_MAC:
                raise OSError
            out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=3).stdout
            ips = [m for m in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", out) if not m.startswith("127.")]
        except (OSError, subprocess.SubprocessError):
            ips = local_ips() if IS_WIN or IS_MAC else []
        self.ips = ips
        port = self.w["port"].text() or "7532"
        self.addr_lbl.setText("Wi-Fi: pick this PC in the app's list, or type  <b>" + ", ".join(ips[:3]) +
                              f"</b>  port {port}" if ips else "No network address found")

    def tick(self):
        if self.since:
            s = int(time.time() - self.since)
            self.detail_lbl.setText(f"{self.peer}  ·  connected for {s // 60}:{s % 60:02d}")

    # ------------------------------------------------------------- settings
    def values(self):
        out = {}
        for k, wdg in self.w.items():
            if isinstance(wdg, QtWidgets.QCheckBox):
                out[k] = wdg.isChecked()
            elif isinstance(wdg, QtWidgets.QComboBox):
                out[k] = wdg.currentData() if wdg.currentData() is not None else wdg.currentText()
            else:
                out[k] = wdg.text()
        return out

    def save(self):
        vals = self.values()
        os.makedirs(CFG_DIR, exist_ok=True)
        json.dump({k: v for k, v in vals.items() if k != "autostart"}, open(CFG, "w"))
        if IS_WIN:
            if vals["autostart"] != autostart_on():
                err = set_autostart_windows(vals["autostart"])
                if err:
                    self.log_line("WARNING  could not change 'start when I log in': " + err)
        elif IS_MAC:
            if vals["autostart"]:
                import plistlib
                os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
                with open(AUTOSTART, "wb") as f:
                    plistlib.dump({"Label": "dev.droidpane.host", "ProgramArguments": gui_command("--hidden"),
                                   "RunAtLoad": True, "ProcessType": "Interactive"}, f)
            elif os.path.exists(AUTOSTART):
                os.remove(AUTOSTART)
        elif vals["autostart"]:
            os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
            open(AUTOSTART, "w").write(
                "[Desktop Entry]\nType=Application\nName=DroidPane\nComment=Extended display for Linux\n"
                f"Exec={sys.executable} {os.path.abspath(__file__)} --hidden\nIcon={ASSETS}/icon.png\nTerminal=false\n")
        elif os.path.exists(AUTOSTART):
            os.remove(AUTOSTART)
        self.refresh_addrs()
        self.log_line("INFO settings saved")

    def save_log(self):
        f, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save log", "droidpane.log")
        if f:
            open(f, "w", encoding="utf-8").write(self.log.toPlainText())

    def log_line(self, line):
        color = RED if (" ERROR " in line or "Traceback" in line) else AMBER if " WARNING " in line else \
            GREEN if line.startswith(("$", "INFO USB", "INFO settings")) else TEXT
        esc = line.rstrip().replace("&", "&amp;").replace("<", "&lt;")
        self.log.appendHtml(f'<span style="color:{color}">{esc}</span>')
        if self.follow.isChecked():
            self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    # --------------------------------------------------------------- daemon
    def new_pin(self):
        if self.running():
            self.command("newpin")  # the daemon replies with a "PIN:" line
        else:
            self.log_line("INFO a new pairing code is made each time the server starts")

    def pair_uri(self):
        if not (self.pin and self.fp):
            return ""
        host = (self.ips or ["localhost"])[0]
        q = urllib.parse.urlencode({"h": host, "p": self.w["port"].text() or "7532", "fp": self.fp, "c": self.pin,
                                    "n": platform.node()})
        return f"droidpane://pair?{q}"

    def refresh_pairing(self):
        self.pin_lbl.setText(self.pin or "------")
        self.qr.set_text(self.pair_uri() if self.running() else "")
        if self.fp:
            code = self.fp[:12].upper()
            ident = f"{code[0:4]}-{code[4:8]}-{code[8:12]}"
            self.ident_lbl.setText(f"PC identity: <b>{ident}</b> (check it matches on the tablet)")
            self.fp_lbl.setText(f"Identity code <b>{ident}</b><br><span style='color:{MUTED}'>SHA-256 {self.fp}</span>")

    def build_cmd(self):
        c = self.values()
        for k in ("fps", "max_long", "port"):
            int(c[k])
        args = ["-u", DAEMON, "--mode", c["mode"], "--encoder", c["encoder"], "--quality", c["quality"],
                "--fps", c["fps"], "--bitrate", c["bitrate"], "--max-long", c["max_long"], "--control-port", c["port"],
                "--config-dir", CFG_DIR, "--stdin-control"]
        if not c["adaptive"]:
            args.append("--no-adaptive")
        if not c["pen"]:
            args.append("--no-pen")
        if c["allow_plain"]:
            args.append("--allow-plain")
        off = {"audio_default": True, "pc_audio": True, **c}  # not in the Windows settings
        for key, flag in (("audio", "--no-audio"), ("audio_default", "--no-audio-default"), ("pc_audio", "--no-pc-audio"),
                          ("clipboard", "--no-clipboard"), ("discovery", "--no-discovery")):
            if not off[key]:
                args.append(flag)
        if c["verbose"]:
            args.append("-v")
        prog = sys.executable
        if IS_WIN:
            if FROZEN:
                return os.path.join(os.path.dirname(sys.executable), "droidpane-daemon.exe"), args[2:]
            return prog.replace("pythonw.exe", "python.exe"), args
        if IS_MAC:
            if FROZEN:
                return os.path.join(os.path.dirname(sys.executable), "droidpane-daemon"), args[2:]
            return prog, args
        wayland = os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))
        needs_root = c["mode"] in ("evdi", "auto") or wayland or c["pen"]
        if needs_root and os.geteuid() != 0:
            if not shutil.which("pkexec"):
                raise RuntimeError("pkexec not found (sudo apt install policykit-1), or start DroidPane with sudo")
            # pkexec starts with an empty environment: pass on what the daemon needs to reach this desktop
            env = [f"DISPLAY={os.environ.get('DISPLAY', ':0')}",
                   f"XAUTHORITY={os.environ.get('XAUTHORITY', os.path.expanduser('~/.Xauthority'))}"]
            for k in ("WAYLAND_DISPLAY", "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "DBUS_SESSION_BUS_ADDRESS"):
                if os.environ.get(k):
                    env.append(f"{k}={os.environ[k]}")
            return "pkexec", ["env", *env, prog, *args]
        return prog, args

    def start(self):
        if self.running():
            return
        try:
            prog, args = self.build_cmd()
        except (ValueError, RuntimeError) as exc:
            QtWidgets.QMessageBox.warning(self, "DroidPane", f"Cannot start: {exc}")
            return
        if IS_WIN:
            if self.values()["mode"] == "virtual" and not self.ensure_driver():
                return
        elif IS_MAC:
            if not self.ensure_permissions():
                return
        elif self.values()["mode"] in ("evdi", "auto") and not self.ensure_bridge():
            return
        self.save()
        self.log_line("$ " + prog + " " + " ".join(args))
        self.pin = ""
        self.proc = QtCore.QProcess(self)
        self.proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        self.proc.readyRead.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.start(prog, args)
        self.set_state("ready", "Starting...", "Waiting for the daemon" if IS_WIN or IS_MAC else
                       "Waiting for the daemon (a password prompt may appear)")

    def ensure_permissions(self):
        """macOS: seeing the tablet's display and moving the mouse each need the user's permission."""
        have = host_macos.permissions()
        if not have["screen"]:
            host_macos.request_permission("screen")
            host_macos.open_settings("screen")
            self.set_state("error", "Allow Screen Recording", "Switch DroidPane on in the window that opened, then "
                           "quit DroidPane and open it again")
            QtWidgets.QMessageBox.information(
                self, "DroidPane", "To show a screen on the tablet, macOS needs your permission.\n\n"
                "1. In System Settings > Privacy & Security > Screen Recording, switch DroidPane on.\n"
                "2. Quit DroidPane and open it again.")
            return False
        if not have["input"]:
            host_macos.request_permission("input")
            host_macos.open_settings("input")
            self.log_line("WARNING  touch, pen and typing need System Settings > Privacy & Security > Accessibility: "
                          "switch DroidPane on")
        return True

    def ensure_driver(self):
        """Windows: the virtual monitor comes from a separate driver, installed once."""
        if host_windows.driver_devices():
            return True
        script = next((p for p in (os.path.join(HERE, "install-driver.ps1"),
                                   os.path.join(HERE, "..", "packaging", "windows", "install-driver.ps1"))
                       if os.path.isfile(p)), None)
        if script and QtWidgets.QMessageBox.question(
                self, "DroidPane", "To give the tablet its own screen, DroidPane needs the free, open-source "
                "Virtual Display Driver (signed, from github.com/VirtualDrivers).\n\nDownload and install it now? "
                "Your monitors may blink for a moment, and Windows may ask whether you trust the publisher.\n\n"
                "Without it, set Display mode to \"mirror\" in Settings.") == QtWidgets.QMessageBox.Yes:
            self.set_state("ready", "Installing the display driver...", "See the Logs tab")
            self.installer = QtCore.QProcess(self)
            self.installer.setProcessChannelMode(QtCore.QProcess.MergedChannels)
            self.installer.readyRead.connect(lambda: [self.log_line(x) for x in bytes(
                self.installer.readAll()).decode(errors="replace").splitlines()])
            self.installer.finished.connect(self.driver_done)
            self.installer.start("powershell", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script])
        return False

    def driver_done(self, code, _status):
        if code == 0 and host_windows.driver_devices():
            self.log_line("INFO display driver installed")
            self.start()
        else:
            self.log_line(f" ERROR the display driver was not installed (code {code})")
            self.set_state("error", "Display driver not installed", "See the Logs tab")

    def ensure_bridge(self):
        """The EVDI helper must be compiled once; do it here so Start just works."""
        if os.path.isfile(os.path.join(HERE, "evdi-bridge")) or shutil.which("evdi-bridge"):
            return True
        self.log_line("INFO building evdi-bridge (first run)...")
        r = subprocess.run(["bash", os.path.join(HERE, "build-evdi-bridge.sh")], capture_output=True, text=True)
        self.log_line((r.stdout + r.stderr).strip() or "built")
        if r.returncode != 0:
            QtWidgets.QMessageBox.warning(self, "DroidPane", "Could not build the EVDI helper.\n\n"
                                          "Install the build tools, then press Start again:\n"
                                          "sudo apt install gcc libevdi-dev")
            return False
        return True

    def on_output(self):
        for line in bytes(self.proc.readAll()).decode(errors="replace").splitlines():
            self.log_line(line)
            self.parse(line)

    def on_finished(self, code, _status):
        self.log_line(f"{'INFO' if code in (0, 15) else 'ERROR'} daemon exited with code {code}")
        self.since = None
        self.spark.push(0)
        self.stats_lbl.setText("")
        self.set_state("off" if code in (0, 15) else "error", "Stopped" if code in (0, 15) else "Stopped (error)",
                       "See the Logs tab" if code not in (0, 15) else "Press Start to let your tablet connect")
        self.pin = ""
        self.refresh_pairing()
        if IS_WIN and code not in (0, 15):  # never leave an unseen monitor behind after a crash
            prog, args = self.build_cmd()
            QtCore.QProcess.startDetached(prog, [*args, "--cleanup"])
        if self.restarting:
            self.restarting = False
            QtCore.QTimer.singleShot(300, self.start)

    def command(self, text):
        if self.running():
            self.proc.write((text + "\n").encode())

    def disconnect(self):
        self.command("disconnect")

    def stop(self):
        if not self.running():
            return
        self.command("quit")
        self.set_state("ready", "Stopping...")
        proc = self.proc
        QtCore.QTimer.singleShot(15000 if IS_WIN else 5000, lambda: proc.state() != QtCore.QProcess.NotRunning
                                 and (proc.kill() if IS_WIN else proc.terminate()))

    def restart(self):
        self.restarting = True
        self.stop()

    def toggle_server(self):
        self.stop() if self.running() else self.start()

    def shutdown(self):
        if self.running():
            self.command("quit")
            self.proc.waitForFinished(14000 if IS_WIN else 6000 if IS_MAC else 3000)

    def parse(self, line):
        m = re.search(r"PIN: (\d{6})", line)
        if m:
            self.pin = m.group(1)
            self.refresh_pairing()
        m = re.search(r"FINGERPRINT ([0-9a-f]{64})", line)
        if m:
            self.fp = m.group(1)
            self.refresh_pairing()
        if "paired new device" in line or "revoked" in line:
            self.refresh_devices()
        m = re.search(r"quality: bitrate \S+ -> (\S+)", line)
        if m:
            self.rate_note = f" · bitrate now {m.group(1)}"
        m = re.search(r"control connection from (\S+)", line)
        if m:
            self.peer = m.group(1)
            self.since = time.time()
            self.set_state("live", f"Connected: {self.peer}", "Creating the virtual display...")
            self.notify("Tablet connected", self.peer)
        elif "session ended" in line:
            if self.since:
                self.notify("Tablet disconnected", self.peer)
            self.since = None
            self.stats_lbl.setText("")
            self.set_state("ready", "Ready", "Waiting for the tablet to connect")
        elif "Listening on" in line:
            self.set_state("ready", "Ready", "Waiting for the tablet to connect")
        elif "audio: streaming" in line:
            self.audio_state.setText("Audio is streaming to the tablet. " + (
                "" if IS_WIN or IS_MAC else "Look for “DroidPane” in your PC volume control."))
            self.on_volume(self.vol.value())
            QtCore.QTimer.singleShot(500, self.poll_volume)
        elif "audio disabled" in line:
            self.audio_state.setText("Audio unavailable: " + line.split("audio disabled:", 1)[-1].strip())
        elif " ERROR " in line and self.running():
            self.detail_lbl.setText(line.split(" ERROR ", 1)[1].strip()[:140])
        m = re.search(r"video: ([\d.]+) Mbit/s, (\d+) fps, (\d+) congestion", line)
        if m:
            self.stats_lbl.setText(f"{m.group(2)} fps · {m.group(1)} Mbit/s · dropped bursts {m.group(3)}"
                                   + getattr(self, "rate_note", ""))
            self.spark.push(float(m.group(1)))

    # --------------------------------------------------------------- volume
    def pactl(self, *a):
        return subprocess.run(["pactl", *a], capture_output=True, text=True, timeout=3)

    def poll_volume(self):
        if IS_WIN or IS_MAC or self._vol_busy or not shutil.which("pactl") or not self.running():
            return
        try:
            r = self.pactl("get-sink-volume", SINK)
            m = re.search(r"(\d+)%", r.stdout)
            if r.returncode or not m:
                return
            self._vol_busy = True
            self.vol.setValue(int(m.group(1)))
            self.vol_lbl.setText(f"{m.group(1)}%")
            muted = "yes" in self.pactl("get-sink-mute", SINK).stdout
            self.mute_btn.setChecked(muted)
            self.mute_btn.setText("Unmute" if muted else "Mute")
        except (OSError, subprocess.SubprocessError):
            pass
        finally:
            self._vol_busy = False

    def on_volume(self, v):
        self.vol_lbl.setText(f"{v}%")
        if IS_WIN or IS_MAC:
            self.command(f"volume {v}")
        elif not self._vol_busy and shutil.which("pactl"):
            subprocess.Popen(["pactl", "set-sink-volume", SINK, f"{v}%"], stderr=subprocess.DEVNULL)

    def on_mute(self, on):
        self.mute_btn.setText("Unmute" if on else "Mute")
        if IS_WIN or IS_MAC:
            self.command(f"mute {int(on)}")
        elif shutil.which("pactl"):
            subprocess.Popen(["pactl", "set-sink-mute", SINK, "1" if on else "0"], stderr=subprocess.DEVNULL)

    # ------------------------------------------------------------------ USB
    def usb_loop(self):
        last = None
        while True:
            time.sleep(3)
            if not self.w["usb"].isChecked():
                msg = "automatic USB setup is off"
            else:
                msg = self.usb_check()
            if msg != last:
                last = msg
                self.usb_text.emit("USB: " + msg)

    def usb_check(self):
        adb = host_macos.adb_path() if IS_MAC else shutil.which("adb")
        if IS_MAC and not adb:
            return "adb not found (brew install --cask android-platform-tools, then reopen DroidPane)"
        if IS_WIN and not adb:  # Android Studio's copy
            sdk = os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe")
            adb = sdk if os.path.isfile(sdk) else None
            if not adb:
                return "adb not found (winget install Google.PlatformTools, then reopen DroidPane)"
        if not adb:
            return "adb not installed (sudo apt install adb)"
        try:
            if IS_WIN:  # adb's background server would keep our output pipe open, and run() would wait for it
                subprocess.run([adb, "start-server"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=20, **NO_WINDOW)
            out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=8, **NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return "adb did not answer"
        devs = [ln.split() for ln in out.splitlines()[1:] if ln.strip()]
        ready = [d[0] for d in devs if len(d) > 1 and d[1] == "device"]
        if not devs:
            self.adb_serials.clear()
            return "no tablet plugged in. Plug it in (USB debugging on) for the lowest latency"
        if not ready:
            return "tablet found but not authorised: accept the prompt on the tablet"
        port = self.w["port"].text() or "7532"
        res = ""
        for serial in ready:
            r = subprocess.run([adb, "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"],
                               capture_output=True, text=True, timeout=8, **NO_WINDOW)
            if r.returncode == 0:
                if serial not in self.adb_serials:
                    self.adb_serials.add(serial)
                    self.usb_log.emit(f"USB: forwarded port {port} for {serial}")
                res = f"{serial} ready. In the app use host  localhost  (port {port})"
            else:
                res = "adb reverse failed: " + (r.stderr.strip() or "unknown")[:80]
        return res


def elevate():
    """Windows: switching the virtual monitor on needs administrator rights, so ask once at start
    (True: an elevated copy was opened and this one should close)."""
    import ctypes
    if host_windows.winapi.is_admin() or "--no-elevate" in sys.argv:
        return False
    cmd = gui_command(*sys.argv[1:])
    f = ctypes.windll.shell32.ShellExecuteW
    f.restype = ctypes.c_ssize_t
    return f(None, "runas", cmd[0], subprocess.list2cmdline(cmd[1:]), None, 1) > 32


def main():
    if IS_WIN:
        import ctypes
        if elevate():
            return 0
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("DroidPane")
        QtWidgets.QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
        QtWidgets.QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    if IS_MAC:
        QtWidgets.QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
    app = QtWidgets.QApplication(sys.argv)
    app.setApplicationName("DroidPane")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(QSS)
    # one instance only: a second launch just brings the first one to the front
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer("droidpane-gui")
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        return 0
    QtNetwork.QLocalServer.removeServer("droidpane-gui")
    server = QtNetwork.QLocalServer()
    server.listen("droidpane-gui")
    win = Main()
    if IS_MAC:  # Cmd+Q quits (closing the window only hides it); a click on the Dock icon brings it back
        act = win.menuBar().addMenu("DroidPane").addAction("Quit DroidPane", win.quit_app)
        act.setMenuRole(QtWidgets.QAction.QuitRole)
        act.setShortcut(QtGui.QKeySequence.Quit)
        app.applicationStateChanged.connect(
            lambda st: st == Qt.ApplicationActive and not win.isVisible() and not win.wants_quit and win.show_window())
    server.newConnection.connect(lambda: (server.nextPendingConnection(), win.show_window()))
    if "--hidden" not in sys.argv and not win.cfg["start_hidden"]:
        win.show()
    elif not win.tray:
        win.show()
    if win.cfg["autoserve"] or "--hidden" in sys.argv and win.cfg["autoserve"]:
        QtCore.QTimer.singleShot(500, win.start)
    return app.exec_()


if __name__ == "__main__":
    sys.exit(main())
