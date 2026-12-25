"""DroidPane security: TLS certificate, pairing codes and paired-device tokens.

Model
  * The PC has a long-lived self-signed certificate. Its SHA-256 fingerprint is its identity.
  * Every connection is TLS. The app pins the fingerprint, which it gets from the pairing QR code
    (or, when pairing by hand, after the user compares a short code shown on both screens).
  * Pairing uses a one-time 6-digit code, sent only inside TLS. After pairing the app holds a
    random device token, so the code is never needed again. Tokens are stored hashed and can be
    revoked from the desktop app.
  * Wrong codes are rate-limited: after MAX_FAILS the code is replaced and pairing pauses.
"""
import hashlib
import hmac
import json
import logging
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse

try:
    import pwd
except ImportError:  # Windows
    pwd = None

log = logging.getLogger("droidpane")

MAX_FAILS = 5
LOCK_SECONDS = 60


def owner_ids():
    """(uid, gid) of the desktop user when running as root via sudo/pkexec, else None."""
    if pwd is None or os.geteuid() != 0:
        return None
    uid = int(os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID") or 0)
    if not uid:
        return None
    return uid, pwd.getpwuid(uid).pw_gid


def default_config_dir():
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/DroidPane")
    if os.name == "nt":  # a folder only this Windows user (and administrators) can read
        return os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "DroidPane")
    ids = owner_ids()
    home = pwd.getpwuid(ids[0]).pw_dir if ids else os.path.expanduser("~")
    return os.path.join(home, ".config", "droidpane")


def _give_to_user(path):
    ids = owner_ids()
    if ids:
        try:
            os.chown(path, *ids)
        except OSError:
            pass


def ensure_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    _give_to_user(path)
    return path


def fingerprint_of(cert_pem_path):
    der = ssl.PEM_cert_to_DER_cert(open(cert_pem_path).read())
    return hashlib.sha256(der).hexdigest()


def short_code(fp):
    """What people compare by eye: 12 hex digits in 3 groups, e.g. 3F9A-07C2-B1E4."""
    s = fp[:12].upper()
    return f"{s[0:4]}-{s[4:8]}-{s[8:12]}"


def _make_cert(cert, key):
    """Same certificate as the openssl command, made with the 'cryptography' package (Windows has
    no openssl program)."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"DroidPane {socket.gethostname()}"[:64])])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
         .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=3650))
         .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
         .sign(k, hashes.SHA256()))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption()))
    with open(cert, "wb") as f:
        f.write(c.public_bytes(serialization.Encoding.PEM))


def ensure_cert(conf_dir):
    """Create the PC's certificate once (ECDSA P-256, 10 years). Returns (cert, key, fingerprint)."""
    ensure_dir(conf_dir)
    cert, key = os.path.join(conf_dir, "cert.pem"), os.path.join(conf_dir, "key.pem")
    if not (os.path.exists(cert) and os.path.exists(key)):
        log.info("creating this PC's DroidPane certificate (first run)")
        if os.name == "nt" or sys.platform == "darwin" or not shutil.which("openssl"):  # (macOS has another openssl)
            _make_cert(cert, key)
        else:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                            "-nodes", "-keyout", key, "-out", cert, "-days", "3650",
                            "-subj", f"/CN=DroidPane {socket.gethostname()}"],
                           check=True, capture_output=True)
        os.chmod(key, 0o600)
        for p in (cert, key):
            _give_to_user(p)
    return cert, key, fingerprint_of(cert)


def server_context(cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    return ctx


def pair_uri(host, port, fp, code, name):
    q = urllib.parse.urlencode({"h": host, "p": port, "fp": fp, "c": code, "n": name})
    return f"droidpane://pair?{q}"


def _hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Pairing:
    """Pairing code + paired devices (paired.json in the config dir, editable by the desktop app)."""

    def __init__(self, conf_dir, code=None):
        self.path = os.path.join(conf_dir, "paired.json")
        self.code = code or self._new_code()
        self.fails = 0
        self.locked_until = 0.0
        self.lock = threading.Lock()

    @staticmethod
    def _new_code():
        return f"{secrets.randbelow(10**6):06d}"

    # -- paired devices -----------------------------------------------------------
    def _load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=1)
        os.chmod(tmp, 0o600)
        _give_to_user(tmp)
        os.replace(tmp, self.path)

    def devices(self):
        return self._load()

    def add_device(self, name):
        with self.lock:
            data = self._load()
            dev_id, token = secrets.token_hex(8), secrets.token_urlsafe(32)
            now = int(time.time())
            data[dev_id] = {"name": str(name)[:60] or "Android device", "token_sha256": _hash(token),
                            "paired": now, "last_seen": now}
            self._save(data)
        log.info("paired new device %r (%s)", name, dev_id)
        return dev_id, token

    def check_token(self, dev_id, token):
        """Name of the paired device, or None. Re-reads the file so revocations apply at once."""
        with self.lock:
            data = self._load()
            d = data.get(str(dev_id))
            if not d or not hmac.compare_digest(d.get("token_sha256", ""), _hash(str(token))):
                return None
            d["last_seen"] = int(time.time())
            try:
                self._save(data)
            except OSError:
                pass
            return d.get("name", "device")

    # -- pairing code ---------------------------------------------------------------
    def check_code(self, code):
        """(ok, message). Locks pairing for LOCK_SECONDS after MAX_FAILS wrong codes."""
        with self.lock:
            now = time.time()
            if now < self.locked_until:
                return False, f"Too many wrong codes. Try again in {int(self.locked_until - now) + 1} s."
            if hmac.compare_digest(str(code), self.code):
                self.fails = 0
                self.code = self._new_code()  # one-time: the next device needs a fresh code
                log.info("PIN: %s", self.code)
                return True, ""
            self.fails += 1
            if self.fails >= MAX_FAILS:
                self.fails = 0
                self.locked_until = now + LOCK_SECONDS
                self.code = self._new_code()
                log.warning("%d wrong pairing codes: pairing paused for %d s and a new code issued",
                            MAX_FAILS, LOCK_SECONDS)
                log.info("PIN: %s", self.code)
                return False, f"Too many wrong codes. Try again in {LOCK_SECONDS} s with the new code."
            return False, "Wrong pairing code."
