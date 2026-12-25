# PyInstaller recipe for DroidPane.app: the app, the server (droidpane-daemon) and the native helper.
# Use build.sh, which compiles the helper first and makes the .dmg.
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
DAEMON = os.path.join(ROOT, "daemon")
VERSION = open(os.path.join(ROOT, "VERSION")).read().strip()
ICON = os.path.join(SPECPATH, "droidpane.icns")
IDENTITY = os.environ.get("MACOS_SIGN_IDENTITY") or None   # None: signed "ad hoc", for this Mac only
ENTITLEMENTS = os.path.join(SPECPATH, "entitlements.plist") if IDENTITY else None
OTHER = ["host_linux", "host_windows", "winapi", "uinput_dev", "desktop", "xtest_input", "make_edid", "tkinter",
         "imageio_ffmpeg", "numpy"]
HELPER = [(os.path.join(DAEMON, "droidpane-mac-helper"), ".")]

gui = Analysis([os.path.join(DAEMON, "droidpane_gui.py")], pathex=[DAEMON], binaries=HELPER,
               datas=[(os.path.join(DAEMON, "assets"), "assets")],
               hiddenimports=["host_macos", "security", "streaming"], excludes=OTHER)
srv = Analysis([os.path.join(DAEMON, "droidpane_daemon.py")], pathex=[DAEMON], binaries=HELPER,
               hiddenimports=["host_macos", "cryptography"], excludes=OTHER + ["PyQt5"])
sign = dict(codesign_identity=IDENTITY, entitlements_file=ENTITLEMENTS)
gui_exe = EXE(PYZ(gui.pure), gui.scripts, exclude_binaries=True, name="DroidPane", icon=ICON, console=False, **sign)
srv_exe = EXE(PYZ(srv.pure), srv.scripts, exclude_binaries=True, name="droidpane-daemon", console=True, **sign)
files = COLLECT(gui_exe, gui.binaries, gui.datas, srv_exe, srv.binaries, srv.datas, name="DroidPane")
BUNDLE(files, name="DroidPane.app", icon=ICON, bundle_identifier="dev.droidpane.host", version=VERSION, info_plist={
    "CFBundleExecutable": "DroidPane",
    "CFBundleShortVersionString": VERSION,
    "LSMinimumSystemVersion": "13.0",
    "LSBackgroundOnly": False,
    "NSHighResolutionCapable": True,
    "NSLocalNetworkUsageDescription": "DroidPane announces this Mac so that your tablet can find it.",
    "NSScreenCaptureUsageDescription": "DroidPane shows a screen of this Mac on your tablet.",
    "NSAudioCaptureUsageDescription": "DroidPane plays the sound of this Mac on your tablet.",
})
