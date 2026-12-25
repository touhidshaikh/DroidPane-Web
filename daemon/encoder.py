"""Video encoder process management: quality presets and adaptive bitrate.

ffmpeg cannot change its bitrate while running, so a bitrate change starts a second ffmpeg,
hands it the next whole frame, lets the old one flush and exit, then continues reading from the
new one. The phone sees a key frame with fresh headers and keeps decoding (a hiccup of a few
frames). The controller changes bitrate only on sustained congestion or a long clean stretch.
"""
import logging
import os
import signal
import struct
import subprocess
import threading
import time

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None

log = logging.getLogger("droidpane")

F_SETPIPE_SZ = 1031
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashing up on Windows

# name: (fps, bitrate ladder in bit/s, highest first). The stream starts on the first rung.
PRESETS = {
    "latency": (60, [6e6, 4e6, 2.5e6, 1.5e6]),
    "balanced": (60, [10e6, 7e6, 5e6, 3e6, 2e6]),
    "quality": (60, [20e6, 14e6, 10e6, 6e6, 4e6]),
    "saver": (30, [4e6, 2.5e6, 1.5e6, 1e6]),
}
LABELS = {"latency": "Lowest latency", "balanced": "Balanced", "quality": "Best quality", "saver": "Data saver"}


def fmt_rate(bps):
    return f"{bps / 1e6:.1f}".rstrip("0").rstrip(".") + "M"


def _write_all(fd, data):
    view = memoryview(data)
    try:
        while view:
            n = os.write(fd, view)
            view = view[n:]
        return True
    except OSError:
        return False


def _interrupt(p):
    """Ask ffmpeg to finish. Windows has no SIGINT for other processes, so it is ended there."""
    if os.name == "nt":
        p.terminate()
    else:
        p.send_signal(signal.SIGINT)


def _reaper(p, grace=3.0):
    """Make sure a retired encoder really goes away: SIGINT, then kill."""
    def run():
        for stop in (_interrupt, p.kill):
            try:
                p.wait(grace)
                return
            except subprocess.TimeoutExpired:
                try:
                    stop(p) if stop is _interrupt else stop()
                except OSError:
                    return
    threading.Thread(target=run, daemon=True).start()


def _read_exact(fd, n):
    buf = b""
    while len(buf) < n:
        chunk = os.read(fd, n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return buf


class Encoder:
    """Owns the ffmpeg process(es). make_cmd(bitrate_bps) returns the ffmpeg command line.

    src: the evdi-bridge's stdout (BMP frames) to feed into ffmpeg, or None when ffmpeg grabs
    the screen itself (x11grab)."""

    def __init__(self, make_cmd, src=None, on_fail=None):
        """on_fail(produced_video) -> seconds to wait before starting the encoder again, or None to
        give up. Without it, the session ends when the encoder ends."""
        self.on_fail = on_fail
        self.got_data = False    # the current process has produced video
        self.make_cmd = make_cmd
        self.src = src
        self.cur = None          # process the reader reads from
        self.feed = None         # process the relay writes frames to
        self.retiring = []       # processes flushing out after a switch
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.stopped = False
        self.bitrate = None

    def _spawn(self, bitrate):
        cmd = self.make_cmd(bitrate)
        log.info("ffmpeg: %s", " ".join(cmd))
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                             creationflags=NO_WINDOW)
        if self.src is not None:
            try:
                fcntl.fcntl(p.stdin.fileno(), F_SETPIPE_SZ, 1 << 20)
            except OSError:
                pass
        return p

    def start(self, bitrate):
        self.bitrate = bitrate
        p = self._spawn(bitrate)
        with self.lock:
            self.cur = self.feed = p
        if self.src is not None:
            threading.Thread(target=self._relay, daemon=True).start()

    def switch(self, bitrate):
        """Restart the encoder at a new bitrate without dropping the connection."""
        if self.stopped:
            return
        new = self._spawn(bitrate)
        with self.lock:
            if self.stopped:
                new.kill()
                return
            old = self.feed
            self.feed = new
            self.retiring.append(old)
            self.bitrate = bitrate
        if self.src is None:
            self._finish(old)  # screen grabber: ask it to stop; it flushes its last frame
        # with a relay, the relay closes the old stdin right after its current frame

    @staticmethod
    def _finish(p):
        try:
            p.stdin.write(b"q")
            p.stdin.close()
        except (OSError, ValueError):
            try:
                _interrupt(p)
            except OSError:
                pass
        _reaper(p)

    def _relay(self):
        """Copy whole BMP frames from the bridge to the current ffmpeg (zero-copy with splice)."""
        src = self.src.fileno()
        splice = getattr(os, "splice", None)
        last = None
        try:
            while not self.stopped:
                hdr = _read_exact(src, 54)
                if hdr is None:
                    break
                size = struct.unpack_from("<I", hdr, 2)[0]
                with self.lock:
                    target = self.feed
                if last is not None and target is not last:
                    self._close_input(last)  # old encoder: end of input, it flushes and exits
                last = target
                dst = target.stdin.fileno()
                broken = not _write_all(dst, hdr)
                left = size - 54
                while left > 0:
                    if splice and not broken:
                        try:
                            n = splice(src, dst, min(left, 1 << 20))
                        except OSError:
                            broken = True  # encoder gone; drain the rest of the frame below
                            continue
                    else:
                        data = os.read(src, min(left, 1 << 20))
                        n = len(data)
                        if n and not broken:
                            broken = not _write_all(dst, data)
                    if n <= 0:
                        return  # the bridge ended
                    left -= n
        finally:
            with self.lock:
                p = self.feed
            self._close_input(p)

    def _close_input(self, p):
        try:
            p.stdin.close()
        except OSError:
            pass
        _reaper(p)

    def read(self, n):
        """Encoded H.264 for the VideoPump. Moves to the new encoder when the old one finishes."""
        while True:
            with self.lock:
                p = self.cur
            data = p.stdout.read(n)
            if data:
                self.got_data = True
                return data
            with self.lock:
                if p is not self.feed and not self.stopped:  # an old encoder finished flushing
                    if p in self.retiring:
                        self.retiring.remove(p)
                    self.cur = self.feed
                    self.got_data = False
                    p.wait()
                    continue
            if not self._restart():
                return b""  # the live encoder ended

    def _restart(self):
        """The live encoder ended by itself (screen grabber lost the screen, GPU encoder failed)."""
        delay = None if self.stopped or not self.on_fail else self.on_fail(self.got_data)
        if delay is None:
            return False
        time.sleep(delay)
        with self.lock:
            if self.stopped:
                return False
            if self.cur is self.feed:  # else switch() has just started a new one
                self.cur = self.feed = self._spawn(self.bitrate)
        self.got_data = False
        return True

    def stop(self):
        self.stopped = True
        with self.lock:
            procs = [self.cur, self.feed, *self.retiring]
        for p in procs:
            if p and p.poll() is None:
                p.kill()


class Adaptive(threading.Thread):
    """Steps the bitrate down the ladder when the network falls behind, and back up when it has
    been clean for a while. Reads congestion from the VideoPump."""

    DOWN_AFTER = 2      # congested seconds (of the last 3) before stepping down
    UP_AFTER = 15       # clean seconds before stepping up
    COOLDOWN = 4        # seconds after any change before the next one

    def __init__(self, encoder, pump, ladder, on_change, enabled=True):
        super().__init__(daemon=True)
        self.encoder, self.pump, self.ladder, self.on_change = encoder, pump, ladder, on_change
        self.rung = 0
        self.enabled = enabled
        self.stop_ev = threading.Event()

    def run(self):
        hist, clean, last_change, last_drops = [], 0, time.time(), self.pump.drops
        while not self.stop_ev.wait(1.0):
            peak = self.pump.take_peak()
            congested = self.pump.drops > last_drops or peak > self.pump.limit * 0.5
            last_drops = self.pump.drops
            hist = (hist + [congested])[-3:]
            clean = 0 if congested else clean + 1
            if not self.enabled or time.time() - last_change < self.COOLDOWN:
                continue
            if sum(hist) >= self.DOWN_AFTER and self.rung < len(self.ladder) - 1:
                self.set_rung(self.rung + 1, "network falling behind")
                last_change, hist, clean = time.time(), [], 0
            elif clean >= self.UP_AFTER and self.rung > 0:
                self.set_rung(self.rung - 1, "network has been clear")
                last_change, clean = time.time(), 0

    def set_ladder(self, ladder, why):
        old = self.ladder[self.rung]
        self.ladder, self.rung = list(ladder), 0
        self._apply(old, why)

    def set_rung(self, rung, why):
        old = self.ladder[self.rung]
        self.rung = rung
        self._apply(old, why)

    def _apply(self, old, why):
        new = self.ladder[self.rung]
        log.info("quality: bitrate %s -> %s (%s)", fmt_rate(old), fmt_rate(new), why)
        self.pump.limit = pump_limit(new)
        self.encoder.switch(new)
        self.on_change(new)


def pump_limit(bps):
    """How much unsent video may queue before it is thrown away: about 250 ms, at least 400 KB."""
    return max(400_000, int(bps / 8 * 0.25))
