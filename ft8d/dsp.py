"""Signal processing: FT8 GFSK synthesis, resampling, waterfall spectra."""

import math
from functools import lru_cache

import numpy as np

FT8_NSYM = 79
FT8_SYMBOL_S = 0.16           # 1920 samples at 12 kHz
FT8_TX_OFFSET_S = 0.5         # nominal signal start inside the 15 s slot
WATERFALL_HZ = 3000.0
WATERFALL_BINS = 512


@lru_cache(maxsize=4)
def _gfsk_pulse(nsps, bt=2.0):
    c = math.pi * math.sqrt(2.0 / math.log(2.0))
    t = (np.arange(3 * nsps) - 1.5 * nsps) / nsps
    erf = np.vectorize(math.erf)
    return 0.5 * (erf(c * bt * (t + 0.5)) - erf(c * bt * (t - 0.5)))


def ft8_waveform(tones, f0, fs=48000, amp=1.0):
    """Continuous-phase GFSK exactly as WSJT-X gen_ft8wave (BT=2, h=1, cosine ramps)."""
    tones = np.asarray(tones, dtype=np.float64)
    nsym = len(tones)
    nsps = int(round(fs * FT8_SYMBOL_S))
    pulse = _gfsk_pulse(nsps)
    dphi_peak = 2 * math.pi / nsps
    dphi = np.zeros((nsym + 2) * nsps)
    for j in range(nsym):
        ib = j * nsps
        dphi[ib:ib + 3 * nsps] += dphi_peak * pulse * tones[j]
    dphi[0:2 * nsps] += dphi_peak * tones[0] * pulse[nsps:3 * nsps]
    dphi[nsym * nsps:(nsym + 2) * nsps] += dphi_peak * tones[-1] * pulse[0:2 * nsps]
    dphi += 2 * math.pi * f0 / fs
    seg = dphi[nsps:nsps + nsym * nsps]
    phi = np.concatenate(([0.0], np.cumsum(seg)[:-1]))
    wave = amp * np.sin(phi)
    nramp = nsps // 8
    i = np.arange(nramp)
    wave[:nramp] *= (1 - np.cos(2 * math.pi * i / (2 * nramp))) / 2
    wave[-nramp:] *= (1 + np.cos(2 * math.pi * i / (2 * nramp))) / 2
    return wave


@lru_cache(maxsize=4)
def _lowpass(fs, cutoff, ntaps):
    n = np.arange(ntaps) - (ntaps - 1) / 2
    h = np.sinc(2 * cutoff / fs * n) * np.blackman(ntaps)
    return h / h.sum()


def fft_filter(x, h):
    n = len(x) + len(h) - 1
    nfft = 1 << (n - 1).bit_length()
    y = np.fft.irfft(np.fft.rfft(x, nfft) * np.fft.rfft(h, nfft), nfft)[:n]
    d = (len(h) - 1) // 2
    return y[d:d + len(x)]


def resample_to_12k(x, fs):
    """Integer-factor decimation to 12 kHz with a linear-phase FIR."""
    if fs == 12000:
        return np.asarray(x, dtype=np.float64)
    q = fs // 12000
    if q * 12000 != fs:
        raise ValueError(f"sample rate {fs} is not a multiple of 12000")
    y = fft_filter(np.asarray(x, dtype=np.float64), _lowpass(fs, 5000.0, 241))
    return y[::q]


def upsample_from_12k(x, fs):
    if fs == 12000:
        return x
    q = fs // 12000
    up = np.zeros(len(x) * q)
    up[::q] = x * q
    return fft_filter(up, _lowpass(fs, 5000.0, 241))


def to_jt9_int16(x):
    """DC-free, level-normalised 16-bit audio. The QMX feeds a large DC bias and a
    low level; normalising before quantising keeps weak signals out of the LSBs."""
    x = np.asarray(x, dtype=np.float64)
    x = x - x.mean()
    rms = float(np.sqrt(np.mean(x * x))) if x.size else 0.0
    if rms < 1e-7:
        return None, -200.0
    y = np.clip(x * (0.03 / rms), -1.0, 1.0)
    return (y * 32767).astype("<i2"), 20 * math.log10(rms)


class Meter:
    """Receiver level over `period` seconds: RMS without DC, and the raw peak (what clips)."""

    def __init__(self, fs, period=1.0):
        self.fs = fs
        self.need = int(fs * period)
        self.sq = self.n = 0
        self.peak = 0.0

    def feed(self, x):
        x = np.asarray(x, dtype=np.float64)
        if not x.size:
            return None
        self.sq += float(np.sum((x - x.mean()) ** 2))
        self.peak = max(self.peak, float(np.max(np.abs(x))))
        self.n += x.size
        if self.n < self.need:
            return None
        rms = math.sqrt(self.sq / self.n)
        out = {"rms_db": round(20 * math.log10(rms), 1) if rms > 1e-7 else None,
               "peak_db": round(20 * math.log10(self.peak), 1) if self.peak > 1e-7 else None}
        self.sq = self.n = 0
        self.peak = 0.0
        return out


class Spectrum:
    """Turns a sample stream into waterfall rows (dB, 0-3000 Hz, 512 bins, ~5.9 Hz/bin)
    at `rows_per_s`, averaging non-overlapping FFTs inside each row."""

    def __init__(self, fs, rows_per_s=2.0):
        self.fs = fs
        self.nfft = int(round(fs * 0.17066666)) & ~1   # 8192 at 48k, 2048 at 12k
        self.bin_hz = fs / self.nfft
        self.nbins = min(WATERFALL_BINS, self.nfft // 2)
        self.win = np.hanning(self.nfft)
        self.per_row = max(1, int(round(fs / rows_per_s / self.nfft)))
        self.buf = np.zeros(0)
        self.acc = np.zeros(self.nbins)
        self.nacc = 0

    def feed(self, x):
        """Returns a list of finished rows (np.float32 dB arrays)."""
        rows = []
        self.buf = np.concatenate((self.buf, np.asarray(x, dtype=np.float64)))
        while len(self.buf) >= self.nfft:
            blk = self.buf[:self.nfft]
            self.buf = self.buf[self.nfft:]
            blk = (blk - blk.mean()) * self.win
            p = np.abs(np.fft.rfft(blk)[:self.nbins]) ** 2
            self.acc += p
            self.nacc += 1
            if self.nacc >= self.per_row:
                rows.append((10 * np.log10(self.acc / self.nacc + 1e-20)).astype(np.float32))
                self.acc[:] = 0
                self.nacc = 0
        return rows


def waterfall_bytes(row_db):
    """Map a dB row onto 0..255 relative to its own noise floor (median)."""
    floor = float(np.median(row_db))
    v = (row_db - floor) * 5.5 + 30.0
    return np.clip(v, 0, 255).astype(np.uint8)


class Listener:
    """Receiver audio for remote listening: DC blocked, decimated to 12 kHz,
    slow AGC, 8-bit mu-law. Keeps filter state across chunks."""

    RATE = 12000
    MU = 255.0

    def __init__(self, fs):
        self.fs = fs
        self.q = fs // self.RATE
        self.h = _lowpass(fs, 5000.0, 121) if self.q > 1 else None
        self.tail = np.zeros(0)
        self.phase = 0
        self.dc = None
        self.gain = None

    def _decimate(self, x):
        if self.h is None:
            return x
        buf = np.concatenate((self.tail, x))
        n = len(self.h)
        if len(buf) < n:
            self.tail = buf
            return np.zeros(0)
        y = np.convolve(buf, self.h, "valid")
        out = y[self.phase::self.q]
        self.phase = (self.phase - len(y)) % self.q
        self.tail = buf[-(n - 1):]
        return out

    def process(self, x):
        x = np.asarray(x, dtype=np.float64)
        if not len(x):
            return b""
        m = float(x.mean())
        self.dc = m if self.dc is None else 0.98 * self.dc + 0.02 * m
        y = self._decimate(x - self.dc)
        if not len(y):
            return b""
        rms = float(np.sqrt(np.mean(y * y)))
        want = min(3000.0, max(1.0, 0.1 / max(rms, 1e-7)))
        self.gain = want if self.gain is None else 0.95 * self.gain + 0.05 * want
        y = np.clip(y * self.gain, -1.0, 1.0)
        c = np.sign(y) * np.log1p(self.MU * np.abs(y)) / np.log1p(self.MU)
        return np.round((c + 1.0) * 127.5).astype(np.uint8).tobytes()


def mulaw_decode(b):
    c = np.frombuffer(b, dtype=np.uint8) / 127.5 - 1.0
    return np.sign(c) * np.expm1(np.abs(c) * np.log1p(Listener.MU)) / Listener.MU
