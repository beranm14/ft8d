"""FT8 encode/decode by driving the WSJT-X command-line tools (ft8code, jt9).

jt9 is the WSJT-X decoder itself, so decode sensitivity matches the desktop app,
including a-priori decoding of messages addressed to us (-c/-G/-x/-g)."""

import asyncio
import os
import re
import shutil
import subprocess
import time
import wave
from dataclasses import dataclass, field
from functools import lru_cache

from .dsp import to_jt9_int16
from .message import Msg, parse

DECODE_RE = re.compile(r"^(\d{6})\s+(-?\d+)\s+(-?\d+\.\d)\s+(\d+)\s+~\s+(.*)$")


class EncodeError(Exception):
    pass


def find_tool(name, configured=None):
    if configured:
        return configured
    p = shutil.which(name)
    if not p:
        raise RuntimeError(f"{name} not found - install WSJT-X (apt install wsjtx)")
    return p


@lru_cache(maxsize=512)
def encode(message, ft8code="ft8code"):
    """-> (tones tuple of 79 ints, text as the receiver will decode it)."""
    r = subprocess.run([ft8code, message], capture_output=True, text=True, timeout=10)
    lines = r.stdout.splitlines()
    row = next((ln for ln in lines if re.match(r"^\s*1\.\s", ln)), None)
    if row is None:
        raise EncodeError(f"ft8code gave no result for {message!r}")
    if "*" in row[70:82]:
        raise EncodeError(f"{message!r} cannot be encoded as-is (ft8code: {row[38:75].strip()!r})")
    decoded = row[38:75].strip()
    try:
        i = next(i for i, ln in enumerate(lines) if ln.startswith("Channel symbols"))
    except StopIteration:
        raise EncodeError(f"ft8code printed no channel symbols for {message!r}") from None
    digits = re.sub(r"\D", "", "".join(lines[i + 2:i + 3]))
    if len(digits) != 79:
        raise EncodeError(f"expected 79 tones, got {len(digits)}")
    return tuple(int(c) for c in digits), decoded


@dataclass
class Decode:
    slot: int          # slot start, unix seconds
    snr: int
    dt: float
    freq: int          # audio offset Hz
    text: str
    ap: str = ""       # a-priori flag ("a1".."a7", "?") if jt9 printed one
    msg: Msg = field(default=None, repr=False)

    def to_dict(self):
        m = self.msg
        return {"slot": self.slot, "snr": self.snr, "dt": self.dt, "freq": self.freq,
                "text": self.text, "ap": self.ap, "kind": m.kind, "to": m.to,
                "from": m.frm, "grid": m.grid, "extra": m.extra, "cq_mod": m.cq_mod}


def parse_jt9_output(out, slot):
    res = []
    seen = set()
    for line in out.splitlines():
        m = DECODE_RE.match(line.strip())
        if not m:
            continue
        rest = m.group(5).rstrip()
        parts = re.split(r"\s{2,}", rest)
        text = parts[0].strip()
        ap = parts[1].strip() if len(parts) > 1 else ""
        if not text or text in seen:
            continue
        seen.add(text)
        res.append(Decode(slot=slot, snr=int(m.group(2)), dt=float(m.group(3)),
                          freq=int(m.group(4)), text=text, ap=ap, msg=parse(text)))
    return res


def _kill(proc):
    try:
        proc.kill()
    except ProcessLookupError:
        pass


class Decoder:
    def __init__(self, workdir, jt9=None, depth=3, low=200, high=4000, keep_wav=False):
        self.jt9 = find_tool("jt9", jt9)
        self.workdir = workdir
        self.depth = depth
        self.low, self.high = low, high
        self.keep_wav = keep_wav
        os.makedirs(workdir, exist_ok=True)
        self.last_ms = None
        self.last_level_db = None

    def _write(self, path, pcm):
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(12000)
            w.writeframes(pcm.tobytes())

    async def decode(self, samples12k, slot, mycall, mygrid, dxcall=None, dxgrid=None,
                     rxfreq=1500, depth=None):
        """samples12k: float array starting at the slot boundary. Pads to 15 s.
        Each depth gets its own work directory, so two passes can run at once."""
        import numpy as np
        depth = depth or self.depth
        workdir = os.path.join(self.workdir, f"d{depth}")
        os.makedirs(workdir, exist_ok=True)
        x = np.zeros(180000)
        n = min(len(samples12k), 180000)
        x[:n] = samples12k[:n]
        pcm, level = to_jt9_int16(x[:n])
        self.last_level_db = level
        if pcm is None:
            return []
        full = np.zeros(180000, dtype="<i2")
        full[:n] = pcm
        name = time.strftime("%y%m%d_%H%M%S", time.gmtime(slot)) + ".wav"
        path = os.path.join(workdir, name)
        self._write(path, full)
        args = [self.jt9, "-8", "-d", str(depth), "-L", str(self.low), "-H", str(self.high),
                "-f", str(int(rxfreq)), "-a", workdir, "-t", workdir]
        if mycall:
            args += ["-c", mycall]
        if mygrid:
            args += ["-G", mygrid[:4]]
        if dxcall:
            args += ["-x", dxcall]
            if dxgrid:
                args += ["-g", dxgrid[:4]]
        args.append(name)
        t0 = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=workdir, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        except asyncio.TimeoutError:
            _kill(proc)
            await proc.wait()
            return []
        except asyncio.CancelledError:
            _kill(proc)
            await proc.wait()
            raise
        finally:
            if not self.keep_wav:
                try:
                    os.unlink(path)
                except OSError:
                    pass
        if depth == self.depth:
            self.last_ms = int((time.monotonic() - t0) * 1000)
        return parse_jt9_output(out.decode(errors="replace"), slot)
