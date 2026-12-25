# DroidPane

[![CI](../../actions/workflows/ci.yml/badge.svg)](../../actions/workflows/ci.yml)

Use an Android tablet (or phone) as a touch- and pen-enabled extra monitor for a Linux or
Windows PC or a Mac. Linux: X11 and Wayland (KDE Plasma, wlroots). Windows: 10 (2004 or later) and 11.
macOS: 13 or later. USB or Wi-Fi, every connection encrypted.

```
 Linux PC (Windows: see below)                    Android tablet
 ┌──────────────────────────────────┐  TLS :7532  ┌────────────────────────────┐
 │ EVDI   → virtual monitor          │ <────────── │ touch, pen, keys, clipboard │
 │ ffmpeg → H.264 (adaptive bitrate) │ ──────────> │ MediaCodec → screen         │
 │ XTest / uinput → mouse, keys, pen │             │ audio player                │
 └──────────────────────────────────┘             └────────────────────────────┘
```

## 1. Install on a Linux PC

Download from the [latest release](../../releases/latest) (or from the **Actions** tab, artifact
`linux`, for an unreleased build).

**Debian / Ubuntu / Kali: the .deb**

```bash
sudo apt install ./droidpane_0.4.0_all.deb      # pulls in PyQt5, ffmpeg, openssl, polkit
sudo apt install adb python3-qrcode xclip pulseaudio-utils    # recommended: USB, QR code, clipboard, audio
droidpane
```

**Any other distribution: the tarball**

```bash
tar xzf droidpane-0.4.0-linux.tar.gz && cd droidpane-0.4.0
sudo ./install.sh --deps        # --deps uses apt; elsewhere install the packages listed below yourself
droidpane                       # or "DroidPane" in the application menu
```

`./install.sh --prefix ~/.local` installs for your user only (no root, no udev rule).
`sudo ./uninstall.sh` removes it again; your certificate and paired tablets in
`~/.config/droidpane` are kept.

**From a git checkout, without installing:** `python3 daemon/droidpane_gui.py`

Needed on the PC: Python 3, PyQt5, ffmpeg, openssl, polkit (`pkexec`); optional: `python3-qrcode`
(QR code), `adb` (USB), `xclip` or `wl-clipboard`, `pactl` (audio), `xrandr`, `wlr-randr`.

**Extended-display mode (EVDI)** needs the driver and one boot-time step that the installer does
**not** do for you:

```bash
sudo apt install evdi-dkms libevdi-dev gcc
echo evdi | sudo tee /etc/modules-load.d/evdi.conf     # then reboot once; don't modprobe it live
```

The helper `evdi-bridge` is compiled against your libevdi when the package is installed (or on the
first Start). If the desktop fails to start after installing: the only boot-time change is
`/etc/modules-load.d/evdi.conf`. Delete it from a recovery shell. Never add Xorg or GRUB settings
for DroidPane.

Press **Start**. The first start creates this PC's certificate and asks for your password (the
virtual monitor and the pen device need root). The Dashboard then shows a **QR code** and a
**pairing code**.

## 1b. Install on a Windows PC

Needs Windows 10 version 2004 or later, or Windows 11, and administrator rights.

1. Run `DroidPane-0.4.0-windows-setup.exe` from the release and leave **Install the Virtual Display
   Driver** ticked. The setup is not code-signed, so SmartScreen shows "Windows protected your PC":
   choose **More info > Run anyway** if you downloaded it from this repository.
2. If Windows asks about the driver's publisher **SignPath Foundation**, choose **Install**. Your
   monitors may blink once.
3. Open DroidPane, accept the administrator prompt, press **Start**, and pair as on Linux.
4. Wi-Fi: your network must be set to **Private** (Settings > Network & internet > Properties).
   DroidPane opens its port in the firewall for Private networks only.
5. USB: `winget install Google.PlatformTools`, reopen DroidPane, plug the tablet in.

There is also a portable `.zip`; with that, DroidPane offers to install the driver at the first Start.

**From a git checkout:** `powershell -ExecutionPolicy Bypass -File packaging\windows\run-from-source.ps1`

How it works: the driver ([Virtual Display Driver](https://github.com/VirtualDrivers/Virtual-Display-Driver),
MIT, signed) is downloaded in a fixed version and checked by SHA-256 and signature. DroidPane writes the
tablet's resolution to `C:\VirtualDisplayDriver\vdd_settings.xml` (the original is kept beside it as
`.before-droidpane`), switches the virtual monitor on when a tablet connects and off when it leaves.
If you use the same driver for something else, such as Sunshine, DroidPane takes it over while it runs.

**If a screen stays on that you cannot see:** press Win+P and choose *PC screen only*, or disable
"Virtual Display Driver" in Device Manager > Display adapters. To remove it for good, run
`uninstall-driver.ps1` (in `_internal` in the install folder) as administrator. No boot setting is changed.

| | Linux | Windows |
| --- | --- | --- |
| Extra monitor | EVDI (`--mode evdi`) | Virtual Display Driver (`--mode virtual`) |
| Hardware encoders | NVENC, VAAPI | NVENC, AMF (AMD), QSV (Intel) |
| Sound | own sound card with volume slider | copy of what the speakers play; volume in the app |
| Not possible | mirror mode on Wayland | touching the UAC prompt and the lock screen |

## 1c. Install on a Mac

Needs macOS 13 or later. Choose the `.dmg` for your Mac: `arm64` for Apple silicon (M1 and later), `intel`
for Intel.

1. Open the `.dmg` and drag **DroidPane** to Applications.
2. Open it. It is not notarized by Apple, so macOS blocks it the first time: go to **System Settings >
   Privacy & Security**, scroll down and choose **Open Anyway**. Do this only if you downloaded it from this
   repository.
3. Press **Start**. macOS asks for two permissions, in System Settings > Privacy & Security:
   **Screen Recording** (to see the tablet's display and record sound) and **Accessibility** (for touch, pen
   and typing). Switch DroidPane on in both, then **quit it and open it again**.
4. If macOS asks about the local network or incoming connections, allow both (needed for Wi-Fi).
5. Press **Start** and pair as on Linux. USB: `brew install --cask android-platform-tools`, reopen DroidPane.

After installing a new version you may have to give both permissions again: remove DroidPane from the two
lists with the minus button, then add it again. This stops once the app is signed with a Developer ID.

**From a git checkout:** `pip3 install -r packaging/macos/requirements.txt`, then
`python3 daemon/droidpane_gui.py` (needs `xcode-select --install`; the permissions then go to Terminal).

How it works: a small native helper (`daemon/mac_helper.m`) makes the extra display with `CGVirtualDisplay`,
the private Apple API that BetterDisplay and similar apps use. No driver, no administrator rights. The display
exists only while a tablet is connected. Because the API is private, a macOS update can break it and the app
cannot go into the Mac App Store; if the display cannot be made, choose *auto* or *mirror* as display mode.

PC shortcuts from a keyboard on the tablet become Mac ones: Ctrl+C, V, X, A, Z, S, F, N, O, P and T are sent
as Cmd. Three-finger swipes: left and right change Space, up opens Mission Control, down shows the desktop.
Keys follow the US layout; typed text works in any language.

## 2. Install on the tablet

Install **DroidPane** from Google Play. The app is free; DroidPane Pro (one payment, inside the app) adds
pen pressure, PC sound, best quality, several PCs, and removes ads. The programs for the computer in this
repository are free and open source, without limits.

1. **First time:** tap **Scan to pair** and scan the QR code on the PC. Or type the PC's address and
   the pairing code, then confirm that the identity code the tablet shows matches the one on the PC.
2. **After that:** the tablet appears as "paired" in the app's lists; one tap connects, no code.
3. **USB (fastest):** turn on USB debugging and plug in; the desktop app runs `adb reverse` for you.
   Use host `localhost`. A QR code scanned while on USB falls back to `localhost` automatically.

## Security and pairing

- Every connection (control, video, audio) is **TLS**. The PC has a self-signed certificate created
  on first start (`~/.config/droidpane/cert.pem`); its SHA-256 fingerprint is the PC's identity.
- The app **pins** that fingerprint: it learns it from the QR code (or after you compare the short
  identity code by eye) and refuses to connect if it ever changes. Old app versions without TLS are
  refused unless you tick "accept older app versions".
- The **pairing code** is one-time: it changes after each successful pairing. After **5 wrong codes**
  pairing pauses for 60 seconds and a new code is issued.
- Paired tablets get a random device token (stored hashed in `~/.config/droidpane/paired.json`).
  **Devices** tab in the desktop app: see paired tablets and **Revoke** one; it is disconnected at once.
- `droidpane://pair` links opened from outside the app always ask before connecting.

## Quality and adaptive bitrate

Pick a preset in the app (main screen, or **Quality** in the stream's ☰ menu, live) or as the PC default:

| Preset | Frame rate | Starting bitrate | Steps down to |
| --- | --- | --- | --- |
| Lowest latency | 60 | 6 Mbit/s | 1.5 Mbit/s |
| Balanced | 60 | 10 Mbit/s | 2 Mbit/s |
| Best quality | 60 | 20 Mbit/s | 4 Mbit/s |
| Data saver | 30 | 4 Mbit/s | 1 Mbit/s |

With **adaptive bitrate** on (default), the daemon steps down one level when the network falls
behind for 2 of the last 3 seconds, and steps back up after 15 clean seconds. A change restarts the
encoder at a frame boundary; the stream continues with a fresh key frame (a brief hiccup). The log
shows `quality: bitrate 10M -> 7M (network falling behind)`, and the Stats overlay shows the target.

## Pen pressure

With "Pen pressure" on (app and PC), a stylus becomes a real **drawing tablet** on the PC: pressure
(4096 levels), tilt, the eraser end, and the barrel button, with every intermediate sample Android
batches. Krita, GIMP, Xournal++ and MyPaint see it as a tablet named "DroidPane Pen". Hovering moves
the cursor. Without `/dev/uinput` access the pen falls back to acting as a mouse.

The pen device spans the whole desktop and DroidPane converts tablet coordinates to desktop pixels.
If strokes land on the wrong monitor on KDE Wayland, open System Settings > Drawing Tablet and set
"DroidPane Pen" to map to the whole desktop (the default).

## Wayland

Supported: **KDE Plasma** (monitor layout from `kscreen-doctor`) and **wlroots** compositors such as
Sway and Hyprland (`wlr-randr`). The virtual monitor comes from EVDI, which works the same on Wayland.
Mouse, keyboard and pen use uinput devices because XTest cannot reach native Wayland windows.
Clipboard sync uses `wl-clipboard`.

Limits on Wayland: EVDI mode only (no mirror mode), keyboard text is US-layout ASCII, and GNOME
Wayland only gets XWayland's view of the monitor layout (touch may be off with display scaling).

## Daemon options (for running it without the desktop app)

`sudo -E python3 daemon/droidpane_daemon.py [options]`

| Option | Meaning |
| --- | --- |
| `--quality balanced\|latency\|quality\|saver\|custom` | Default preset (`custom` uses `--fps` and `--bitrate`) |
| `--no-adaptive` | Keep the bitrate fixed |
| `--no-pen` | No drawing-tablet device |
| `--allow-plain` | Also accept unencrypted old app versions (not recommended) |
| `--config-dir DIR` | Certificate and paired devices (default `~/.config/droidpane`) |
| `--encoder auto\|nvenc\|vaapi\|x264` | Auto tries NVENC, then VAAPI, then x264 |
| `--input auto\|xtest\|uinput` | Auto: XTest on X11, uinput on Wayland |
| `--mode auto\|evdi\|mirror` | Mirror is X11 only |
| `--no-audio`, `--no-pc-audio`, `--no-audio-default` | Audio behaviour |
| `--no-clipboard`, `--no-discovery`, `--bind 127.0.0.1` | Privacy and USB-only |
| `--stdin-control` | Accept `disconnect`, `newpin`, `revoke <id>`, `quit` on stdin |

## Gestures

Tap = click · drag = drag · long-press or two-finger tap = right click · two-finger drag = scroll ·
pinch = zoom (Ctrl+wheel) · three-finger swipe left/right = switch virtual desktop, up = Meta,
down = Meta+D · ☰ = keyboard, Esc, Tab, Ctrl/Alt/Shift, arrows, Quality, Stats.

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| "This DroidPane app is too old" | Install the new app; v0.2 is required for encryption |
| "PC identity changed" | Expected after reinstalling or deleting `~/.config/droidpane`: forget the PC and pair again. Otherwise someone may be intercepting |
| "Pair again" | The tablet was revoked on the PC; scan the QR code again |
| Pairing paused | 5 wrong codes: wait 60 s and use the new code |
| Laggy | USB, a GPU encoder, the Lowest latency preset; read `video:` and `quality:` lines in the Logs tab |
| Pen acts like a mouse | Pen pressure off on the PC, or `/dev/uinput` not writable (run through the desktop app) |
| Windows: Wi-Fi does not connect | Set the network to Private; the Logs tab warns when it is Public. Or use USB |
| Windows: "virtual monitor did not appear" | Press Win+P, choose Extend, start again |
| Windows: slow picture | The `capture:` line in the Logs tab should say `gpu` or `dda`; `gdi` is the slow fallback |
| Mac: "Allow Screen Recording" keeps coming back | Remove DroidPane from the Screen Recording list, add it again, quit and reopen it |
| Mac: picture works, touch does not | Switch DroidPane on under Privacy & Security > Accessibility |
| Mac: the tablet mirrors instead of extending | The Logs tab says why; look for `helper:` |
| No QR code | `sudo apt install python3-qrcode`; the pairing code still works |

## Building and releasing

The version lives in one place, the `VERSION` file. All package versions are derived from it.

| Workflow | When | What it does |
| --- | --- | --- |
| `ci.yml` | every push to `main` and every pull request | checks the Python and shell scripts; builds the .deb and tarball, installs the .deb on the runner, runs it and removes it |
| `build-windows.yml` | called by both | tests the Windows host on a real Windows machine (mirror mode, no driver), then builds the setup.exe and portable .zip |
| `build-macos.yml` | called by both | compiles the helper, builds the .dmg, then tests it on a real Mac. Releases also get an Intel build |
| `release.yml` | a tag `vX.Y.Z` | the same builds, then a GitHub Release with the .deb, tarball, Windows setup and .zip, and `SHA256SUMS.txt` |

**Build locally**

```bash
# Linux packages (need only dpkg-deb)
bash packaging/linux/build-deb.sh          # dist/droidpane_<version>_all.deb
bash packaging/linux/build-tarball.sh      # dist/droidpane-<version>-linux.tar.gz
```

**Publish a release**

```bash
# 1. edit VERSION (and CHANGELOG.md), commit, push
# 2. tag it; the tag must be "v" + the contents of VERSION
git tag v0.4.0 && git push origin v0.4.0
```

macOS (on a Mac): `pip3 install -r packaging/macos/requirements.txt pyinstaller`, then
`bash packaging/macos/build.sh`. Signing and notarizing with a paid Apple Developer account are described at the
top of that script. In private repositories GitHub charges far more for Mac minutes than for Linux ones; remove
the `macos` job from `ci.yml` to build for the Mac only on releases.

## Website

The website is in `docs/`: plain HTML, no build step. To put it online: **Settings > Pages > Deploy from a branch**,
branch `main`, folder `/docs`. Its address is then `https://<owner>.github.io/<repository>/`.

Fill in `docs/config.js` first (your name, email, and later the Google Play link). The download buttons find the
files of the newest GitHub Release by themselves. The privacy policy for Google Play is at `.../privacy.html`.

## Tested

PC side, in a test environment with a dummy X server, a stand-in for the EVDI driver and Python
TLS clients: pairing, one-time code rotation, lockout, token reconnect, reconnect over a dead
session, revocation, plain-connection refusal, certificate fingerprint, preset switches without
decode errors, adaptive bitrate stepping down under a throttled link and back up, pen and keyboard
event sequences for uinput, and the KDE / wlroots / xrandr layout parsers on sample output.

Not tested: real EVDI hardware, NVENC/VAAPI, a real Wayland session, and real uinput devices with
libinput.

Windows: the desktop app and the server ran with a Windows Python and as built .exe files under Wine: pairing, video through the
GDI fallback, preset changes, mouse position, clipboard, clean stop. The driver on/off logic was run
against stand-ins. **Not yet run on real Windows:** the virtual monitor, GPU capture and encoders, pen,
recording the speakers, the driver script and the setup program.

macOS: the server and the app ran against stand-ins for the native helper and for Apple's input functions
(pairing, video, bitrate changes, restart after a lost capture, sound, clipboard, pen, clean stop). The helper
was only type-checked. On GitHub's Mac the
helper compiled, and the display list and mouse position worked; capture and the virtual display are not confirmed yet.

The packaging and the GitHub workflows: the .deb and the tarball installer were built, installed,
run (`--help` and module imports) and removed in a sandbox, and the workflow files pass `actionlint`
and `shellcheck`. 

## License

GPL-3.0-or-later; see `LICENSE`. (The desktop app uses PyQt5, which is GPL.) This covers everything in this
repository. The Android app is a separate program with its own licence; it only talks to these programs over
the network.
