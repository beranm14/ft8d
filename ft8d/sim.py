"""A simulated band: virtual stations that call CQ, answer our CQ and complete QSOs
by the book. Their signals are synthesised and decoded by the real jt9, so the whole
pipeline except the radio itself is exercised."""

import random

import numpy as np

from .codec import encode
from .dsp import FT8_TX_OFFSET_S, ft8_waveform
from .geo import latlon_to_grid
from .message import parse

FS = 12000
SIGMA = 0.01

PREFIXES = ["DL", "G", "F", "EA", "I", "SP", "OK", "OM", "HA", "S5", "9A", "YO", "LZ", "SV",
            "OH", "SM", "LA", "OZ", "ON", "PA", "UR", "K", "W", "N", "VE", "JA", "VK", "ZS",
            "PY", "LU", "4X", "A6", "EA8", "CT", "TF", "UA"]


def _call(rng):
    p = rng.choice(PREFIXES)
    return f"{p}{rng.randint(1, 9)}{''.join(rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for _ in range(rng.randint(2, 3)))}"


def _grid(rng):
    return latlon_to_grid(rng.uniform(-50, 65), rng.uniform(-125, 150), 4)


def _parity(slot):
    return (int(slot) // 15) % 2


class SimStation:
    def __init__(self, rng, kind):
        self.call = _call(rng)
        self.grid = _grid(rng)
        self.kind = kind                       # "cq" | "caller"
        self.snr = rng.randint(-22, 8)         # how we hear them
        self.our_snr = rng.randint(-20, 5)     # how they hear us
        self.freq = rng.randrange(300, 2600, 7)
        self.parity = rng.randint(0, 1)
        self.last = None                       # last message they sent to us
        self.repeats = 0
        self.worked = False


class SimWorld:
    def __init__(self, me, seed=None, n_cq=6, n_callers=6, p_hear=0.85, fillers=4):
        self.rng = random.Random(seed)
        self.me = me
        self.p_hear = p_hear
        self.fillers = fillers
        self.stations = ([SimStation(self.rng, "cq") for _ in range(n_cq)]
                         + [SimStation(self.rng, "caller") for _ in range(n_callers)])
        self.our_tx = {}

    def hear(self, slot, text, freq):
        self.our_tx[int(slot)] = (text, freq)

    def _reply(self, st, m):
        """What st sends after we addressed it with message m."""
        rpt = f"{st.our_snr:+03d}"
        ex = m.extra
        if ex in ("grid", "none"):
            return f"{self.me} {st.call} {rpt}"
        if ex == "report":
            return f"{self.me} {st.call} R{rpt}"
        if ex == "rreport":
            return f"{self.me} {st.call} RR73"
        if ex in ("rr73", "rrr"):
            st.worked = True
            return f"{self.me} {st.call} 73"
        if ex == "73":
            st.worked = True
            return None
        return None

    def signals(self, slot):
        """[(text, freq, snr, dt)] transmitted by the simulated stations in `slot`."""
        rng = self.rng
        p = _parity(slot)
        prev = self.our_tx.get(int(slot) - 15)
        pm = parse(prev[0]) if prev else None
        out = []
        for st in self.stations:
            msg = None
            addressed = pm is not None and pm.kind == "std" and pm.to == st.call
            if addressed:
                st.parity = p
                if rng.random() < self.p_hear:
                    msg = self._reply(st, pm)
                    st.repeats = 0
                    st.last = msg
                elif st.last:
                    msg = st.last
            elif (pm is not None and pm.kind == "cq" and pm.frm == self.me and st.kind == "caller"
                  and not st.worked and st.last is None and rng.random() < 0.35):
                st.parity = p
                msg = f"{self.me} {st.call} {st.grid}"
                st.last = msg
            elif st.last and st.parity == p and not st.worked:
                st.repeats += 1
                if st.repeats <= 3:
                    msg = st.last
                else:
                    st.last = None
                    st.repeats = 0
            if msg is None and st.kind == "cq" and st.parity == p and st.last is None \
                    and rng.random() < 0.8:
                msg = f"CQ {st.call} {st.grid}"
            if msg:
                out.append((msg, st.freq, st.snr + rng.randint(-2, 2), rng.uniform(-0.2, 0.3)))
        for _ in range(self.fillers):
            a, b = _call(rng), _call(rng)
            out.append((f"{a} {b} {rng.randint(-20, 5):+03d}", rng.randrange(300, 2700, 3),
                        rng.randint(-22, 5), rng.uniform(-0.3, 0.4)))
        return out

    def audio(self, slot, seconds=15.0, np_rng=None):
        np_rng = np_rng or np.random.default_rng(int(slot))
        n = int(seconds * FS)
        x = np_rng.normal(0, SIGMA, n)
        for text, freq, snr, dt in self.signals(slot):
            try:
                tones, _ = encode(text)
            except Exception:
                continue
            amp = np.sqrt(2 * SIGMA ** 2 * (2500 / (FS / 2)) * 10 ** (snr / 10))
            w = ft8_waveform(tones, freq, FS, amp)
            s = int((FT8_TX_OFFSET_S + dt) * FS)
            e = min(n, s + len(w))
            if s < n:
                x[s:e] += w[:e - s]
        return x


class SimSource:
    """Stands in for Capture: serves the simulated band's audio and waterfall in real time."""

    def __init__(self, world, on_rows, tx_slots, on_audio=None):
        import threading
        self.world = world
        self.on_rows = on_rows
        self.on_audio = on_audio
        self.tx_slots = tx_slots
        self.cache = {}
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.ok, self.error, self.device = True, None, "simulated band"
        self.quiet_until = 0.0

    def _slot(self, slot):
        with self.lock:
            if slot not in self.cache:
                if slot in self.tx_slots:
                    x = np.random.default_rng(slot).normal(0, SIGMA * 0.05, int(15 * FS))
                else:
                    x = self.world.audio(slot)
                self.cache[slot] = x
                for k in [k for k in self.cache if k < slot - 60]:
                    del self.cache[k]
            return self.cache[slot]

    async def slot_audio(self, start, seconds):
        import asyncio
        x = await asyncio.to_thread(self._slot, int(start))
        return x[:int(seconds * FS)]

    def start(self):
        import threading
        threading.Thread(target=self._run, name="sim-audio", daemon=True).start()

    def stop(self):
        self.stop_evt.set()

    def _run(self):
        import time
        from .dsp import Spectrum
        spec = Spectrum(FS)
        last = None
        while not self.stop_evt.wait(0.25):
            t = time.time()
            slot = int(t // 15 * 15)
            off = int((t - slot) * FS)
            if last is None or last[0] != slot:
                start = 0 if last else off
                if last:
                    prev = self._slot(last[0])
                    rows = spec.feed(prev[last[1]:])
                    if rows:
                        self.on_rows(rows, t)
                    if self.on_audio:
                        self.on_audio(prev[last[1]:], t, FS)
            else:
                start = last[1]
            x = self._slot(slot)
            rows = spec.feed(x[start:off])
            if rows:
                self.on_rows(rows, t)
            if self.on_audio:
                self.on_audio(x[start:off], t, FS)
            last = (slot, off)

    def info(self):
        return {"ok": True, "error": None, "device": self.device}


class SimPlayer:
    def __init__(self, world):
        self.world = world

    def play(self, wave, start_at, stop_evt, plan=None):
        import time
        if stop_evt.wait(max(0.0, start_at - time.time())):
            return False
        if plan is not None:
            self.world.hear(plan.slot, plan.text, plan.freq)
        return not stop_evt.wait(len(wave) / 48000)
