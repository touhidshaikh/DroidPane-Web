# Security

DroidPane encrypts every connection with TLS and pins the PC's certificate fingerprint on the
tablet. See "Security and pairing" in the README for the model.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's **Security > Report a vulnerability** on this
repository (private advisory). Include the version (`VERSION` file or the app's About text), what
you did and what happened. Expect a first reply within a few days.

## Things that are by design

- The daemon (or the desktop app, through pkexec) runs as root on the PC, because creating the
  virtual monitor (EVDI) and the pen device (`/dev/uinput`) needs it.
- `--allow-plain` re-enables unencrypted connections for old app versions. It is off by default.
