"""Audio in and out.

Capture runs continuously into a ring buffer whose samples are tied to wall-clock
time, so any 15 s slot can be cut out exactly on the UTC boundary. Playback writes a
prepared FT8 waveform so that the signal starts 0.5 s into the slot."""

import logging
import os
import re
import select
import subprocess
import threading
import time
from collections import deque

import numpy as np

from .dsp import Spectrum, resample_to_12k

RING_S = 40
log = logging.getLogger("ft8d.audio")


def resolve_device(spec, kind):
    """`match:<substring>` -> the first PulseAudio/PipeWire source/sink containing it; an
    exact name -> itself while that device exists. None when there is no such device."""
    if not spec:
        return None
    try:
        out = subprocess.run(["pactl", "list", "short", kind + "s"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    names = [cols[1] for cols in (line.split("\t") for line in out.splitlines()) if len(cols) > 1]
    if not spec.startswith("match:"):
        return spec if spec in names else None
    return next((n for n in names if spec[6:] in n and not n.endswith(".monitor")), None)


def stream_source(pid):
    """Name of the PulseAudio/PipeWire source that process `pid` is recording from, or None."""
    env = {**os.environ, "LC_ALL": "C"}
    try:
        outs = subprocess.run(["pactl", "list", "source-outputs"], capture_output=True,
                              text=True, timeout=5, env=env).stdout
        srcs = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True,
                              text=True, timeout=5, env=env).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    idx = None
    for block in outs.split("Source Output #")[1:]:
        if f'application.process.id = "{pid}"' in block:
            m = re.search(r"^\s*Source: (\d+)", block, re.M)
            idx = m.group(1) if m else None
    for line in srcs.splitlines():
        cols = line.split("\t")
        if idx is not None and len(cols) > 1 and cols[0] == idx:
            return cols[1]
    return None


def arm_capture_switch(spec):
    """QMX quirk: its 'Digital In' ALSA capture switch resets to OFF on every USB
    re-enumeration, after which every captured sample is a literal zero."""
    if not spec or ":" not in spec:
        return False
    card, control = spec.split(":", 1)
    try:
        r = subprocess.run(["amixer", "-c", card, "sset", control, "cap"],
                           capture_output=True, timeout=5)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def arm_playback_switch(spec):
    """ALSA backend: unmute (and, where the control has one, max out) the radio's
    playback control. The QMX/QDX expose 'PCM' as a switch only."""
    if not spec or ":" not in spec:
        return False
    card, control = spec.split(":", 1)
    try:
        for args in (["100%", "unmute"], ["on"]):
            r = subprocess.run(["amixer", "-c", card, "sset", control, *args],
                               capture_output=True, timeout=5)
            if r.returncode == 0:
                return True
    except (OSError, subprocess.TimeoutExpired):
        pass
    return False


class Capture:
    def __init__(self, cfg, on_rows=None, on_audio=None):
        a = cfg["audio"]
        self.backend = a["backend"]
        self.spec = a["input"]
        self.rate = int(a["rate"])
        self.switch = a.get("alsa_capture_switch", "")
        self.on_rows = on_rows or (lambda rows, t: None)
        self.on_audio = on_audio
        self.ring = np.zeros(self.rate * RING_S, dtype=np.float32)
        self.total = 0
        self.anchors = deque()
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.thread = None
        self.proc = None
        self.device = None
        self.ok = False
        self.error = "starting"
        self.zero_since = None
        self.quiet_until = 0.0

    # ---- timing ----------------------------------------------------------------
    def _anchor(self, t_read):
        cand = t_read - self.total / self.rate
        if self.anchors and cand > min(c for _, c in self.anchors) + 1.0:
            self.anchors.clear()          # stream discontinuity: re-anchor
        self.anchors.append((t_read, cand))
        while self.anchors and self.anchors[0][0] < t_read - 30:
            self.anchors.popleft()

    def t0(self):
        return min(c for _, c in self.anchors) if self.anchors else None

    def _append(self, x, t_read):
        n = len(x)
        with self.lock:
            i = self.total % len(self.ring)
            first = min(n, len(self.ring) - i)
            self.ring[i:i + first] = x[:first]
            if first < n:
                self.ring[:n - first] = x[first:]
            self.total += n
            self._anchor(t_read)

    def raw(self, start, seconds):
        """48 kHz samples for wall-clock [start, start+seconds), or None."""
        with self.lock:
            t0 = self.t0()
            if t0 is None:
                return None
            i0 = int(round((start - t0) * self.rate))
            n = int(seconds * self.rate)
            i1 = i0 + n
            if i1 > self.total:
                return None
            lo = max(i0, self.total - len(self.ring) + 1, 0)
            if i1 - lo < n - 3 * self.rate:
                return None
            out = np.zeros(n, dtype=np.float32)
            out[lo - i0:] = self.ring[np.arange(lo, i1) % len(self.ring)]
            return out

    async def slot_audio(self, start, seconds):
        import asyncio
        for _ in range(20):
            x = self.raw(start, seconds)
            if x is not None:
                return await asyncio.to_thread(resample_to_12k, x, self.rate)
            await asyncio.sleep(0.05)
        return None

    # ---- process -----------------------------------------------------------------
    def _cmd(self, dev):
        if self.backend == "alsa":
            return ["arecord", "-q", "-D", dev, "-c", "1", "-r", str(self.rate), "-f", "FLOAT_LE",
                    "-t", "raw", "--buffer-time=100000"]
        return ["parecord", f"--device={dev}", f"--rate={self.rate}", "--channels=1",
                "--format=float32le", "--raw", "--latency-msec=20",
                "--property=node.dont-reconnect=true"]

    def start(self):
        self.thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_evt.set()
        if self.proc:
            self.proc.kill()

    def _run(self):
        while not self.stop_evt.is_set():
            dev = self.spec if self.backend == "alsa" else resolve_device(self.spec, "source")
            if not dev:
                self.ok, self.error = False, f"input device not found ({self.spec})"
                self.stop_evt.wait(5)
                continue
            self.device = dev
            arm_capture_switch(self.switch)
            try:
                self.proc = subprocess.Popen(self._cmd(dev), stdout=subprocess.PIPE,
                                             stderr=subprocess.DEVNULL, bufsize=0)
            except OSError as e:
                self.ok, self.error = False, f"cannot start capture: {e}"
                self.stop_evt.wait(5)
                continue
            with self.lock:
                self.total = 0
                self.anchors.clear()
            spec = Spectrum(self.rate)
            fd = self.proc.stdout.fileno()
            rem = b""
            last_arm = last_where = time.time()
            while not self.stop_evt.is_set():
                r, _, _ = select.select([fd], [], [], 3.0)
                if not r:
                    self.ok, self.error = False, "audio stalled (radio unplugged?)"
                    break
                data = os.read(fd, 19200)
                if not data:
                    self.ok, self.error = False, "capture process ended"
                    break
                t = time.time()
                data = rem + data
                cut = len(data) - len(data) % 4
                rem = data[cut:]
                x = np.frombuffer(data[:cut], dtype="<f4")
                if not len(x):
                    continue
                self._append(x, t)
                if np.any(x) or t < self.quiet_until:
                    self.zero_since = None
                    self.ok, self.error = True, None
                else:
                    self.zero_since = self.zero_since or t
                    if t - self.zero_since > 2:
                        self.ok, self.error = False, "captured audio is all zeros (capture switch off?)"
                        if t - last_arm > 10:
                            arm_capture_switch(self.switch)
                            last_arm = t
                if self.backend == "pulse" and t - last_where > 10:
                    last_where = t
                    src = stream_source(self.proc.pid)
                    if src and src != dev:
                        self.ok, self.error = False, f"capture was moved to {src}; reconnecting"
                        log.warning("capture was moved from %s to %s; reconnecting", dev, src)
                        break
                rows = spec.feed(x)
                if rows:
                    self.on_rows(rows, t)
                if self.on_audio:
                    self.on_audio(x, t, self.rate)
            try:
                self.proc.kill()
                self.proc.wait(timeout=2)
            except Exception:
                pass
            self.stop_evt.wait(2)

    def info(self):
        return {"ok": self.ok, "error": self.error, "device": self.device}


class Player:
    def __init__(self, cfg):
        a = cfg["audio"]
        self.backend = a["backend"]
        self.spec = a["output"]
        self.rate = int(a["rate"])
        self.level = float(a.get("tx_level", 0.95))
        self.latency = float(a.get("latency_s", 0.05))
        self.set_volume = bool(a.get("set_sink_volume", True))
        self.playback_switch = a.get("alsa_playback_switch", "")

    def _device(self):
        if self.backend == "alsa":
            if self.set_volume:
                arm_playback_switch(self.playback_switch)
            return self.spec
        dev = resolve_device(self.spec, "sink")
        if not dev:
            raise RuntimeError(f"output device not found ({self.spec})")
        if self.set_volume:
            subprocess.run(["pactl", "set-sink-volume", dev, "100%"], capture_output=True, timeout=5)
            subprocess.run(["pactl", "set-sink-mute", dev, "0"], capture_output=True, timeout=5)
        return dev

    def _cmd(self, dev):
        if self.backend == "alsa":
            return ["aplay", "-q", "-D", dev, "-c", "1", "-r", str(self.rate), "-f", "FLOAT_LE",
                    "-t", "raw", "--buffer-time=100000"]
        return ["pacat", "--playback", f"--device={dev}", f"--rate={self.rate}", "--channels=1",
                "--format=float32le", "--raw", "--latency-msec=60",
                "--property=node.dont-reconnect=true"]

    def play(self, wave, start_at, stop_evt, plan=None):
        """Blocking. Returns when the audio has been played (or stopped)."""
        dev = self._device()
        proc = subprocess.Popen(self._cmd(dev), stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        pad = max(0.0, start_at - time.time() - self.latency)
        buf = np.concatenate((np.zeros(int(pad * self.rate)), wave * self.level,
                              np.zeros(int(0.2 * self.rate)))).astype("<f4").tobytes()
        step = int(0.1 * self.rate) * 4
        try:
            for i in range(0, len(buf), step):
                if stop_evt.is_set():
                    proc.kill()
                    return False
                proc.stdin.write(buf[i:i + step])
            proc.stdin.close()
            while proc.poll() is None:
                if stop_evt.wait(0.05):
                    proc.kill()
                    return False
            return True
        except BrokenPipeError:
            return False
        finally:
            if proc.poll() is None:
                proc.kill()
