# Changelog

## Unreleased
- The Android app moved to its own, separate project and is published on Google Play. This repository holds
  the open-source programs for the computer.
- Mac: no picture, because picture and sound were captured by two processes and macOS cuts one off. They
  now share one capture. A capture that starts without giving a picture is noticed and started again, and
  if sound keeps breaking it, the picture goes on without sound.
- Mac without a hardware video encoder (such as Intel virtual machines): no picture, because Apple's software
  encoder waited for more pictures while DroidPane waited for its output.
- A website for GitHub Pages in `docs/`.

## 0.4.0
- macOS 13 or later (Apple silicon and Intel) as the computer: extra display, ScreenCaptureKit capture,
  VideoToolbox encoding with bitrate changes on the fly, touch, keyboard, pen pressure, sound, clipboard,
  desktop app, .dmg.
- Windows: PyQt5 fixed at 5.15.11 (5.15.12 does not start there); the USB check can no longer hang.

## 0.3.0
- Windows 10 (2004 or later) and Windows 11 as the PC: real extra monitor through the Virtual Display
  Driver, GPU capture and encoding, touch, keyboard, pen pressure (Windows Ink), sound, clipboard,
  desktop app, installer.
- Linux-only code moved to `host_linux.py`; how DroidPane works on Linux is unchanged, except that
  stopping the server while a tablet is connected now restores the PC's sound output first.

## 0.2.0
- TLS on every connection, QR / one-time-code pairing, certificate pinning, revocable devices.
- Quality presets with adaptive bitrate.
- Pen pressure, tilt, eraser and barrel button through a virtual drawing tablet (uinput).
- Wayland: KDE Plasma and wlroots layout detection, uinput mouse and keyboard, wl-clipboard.
- GitHub Actions: Android APK/AAB build, Linux .deb and tarball build, tagged releases.
