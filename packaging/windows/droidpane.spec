# PyInstaller recipe: one folder with DroidPane.exe (the app) and droidpane-daemon.exe (the server).
# Use build.ps1, which also adds ffmpeg.exe and makes the installer.
import os

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
DAEMON = os.path.join(ROOT, "daemon")
ICON = os.path.join(SPECPATH, "droidpane.ico")
LINUX_ONLY = ["host_macos", "host_linux", "uinput_dev", "desktop", "xtest_input", "make_edid"]
UNUSED = ["tkinter", "imageio_ffmpeg", "numpy"]

gui = Analysis([os.path.join(DAEMON, "droidpane_gui.py")], pathex=[DAEMON],
               datas=[(os.path.join(DAEMON, "assets"), "assets"), (os.path.join(SPECPATH, "install-driver.ps1"), "."),
                      (os.path.join(SPECPATH, "uninstall-driver.ps1"), ".")],
               hiddenimports=["host_windows", "winapi", "security", "streaming"], excludes=LINUX_ONLY + UNUSED)
srv = Analysis([os.path.join(DAEMON, "droidpane_daemon.py")], pathex=[DAEMON],
               hiddenimports=["host_windows", "winapi", "cryptography"], excludes=LINUX_ONLY + UNUSED + ["PyQt5"])

gui_exe = EXE(PYZ(gui.pure), gui.scripts, exclude_binaries=True, name="DroidPane", icon=ICON, console=False,
              uac_admin=True)
srv_exe = EXE(PYZ(srv.pure), srv.scripts, exclude_binaries=True, name="droidpane-daemon", icon=ICON, console=True)
COLLECT(gui_exe, gui.binaries, gui.datas, srv_exe, srv.binaries, srv.datas, name="DroidPane")
