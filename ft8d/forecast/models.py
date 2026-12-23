"""Three ways to predict what the station hears on a band in a given hour.

Every model is fitted on a list of Samples and answers predict(band, t, sfi, kp) with a Prediction:
expected decodes per hour of listening, the SNR quantiles of what is decoded, the farthest
distance, and the expected decodes in each cell of the polar grid (cells.py)."""

import math
import time
from dataclasses import dataclass, field

import numpy as np

from .cells import N_CELLS, RINGS_KM
from .solar import ssn_from_sfi

FT8_LIMIT_DB = -21.0
HOUR = 3600


@dataclass
class Prediction:
    rate: float
    snr_p10: float = None
    snr_p50: float = None
    snr_p90: float = None
    dist_max: float = None
    cells: list = field(default_factory=lambda: [0.0] * N_CELLS)
    n_eff: float = None
    decodes_per_station: float = 11.0


def dps_of(ss):
    """Decodes per distinct station over a full hour of listening."""
    full = [s for s in ss if s.exposure >= 0.85] or ss
    return sum(s.decodes for s in full) / max(1, sum(s.stations for s in full))


def circ_dist(h1, h2):
    d = abs(h1 - h2) % 24
    return min(d, 24 - d)


def _wmean(w, v):
    ok = [(a, b) for a, b in zip(w, v) if b is not None]
    sw = sum(a for a, _ in ok)
    return sum(a * b for a, b in ok) / sw if sw > 0 else None


class Empirical:
    """Kernel regression over our own samples of the same band: nearby hours of the day, similar
    flux and Kp count most. With little data it shrinks towards the band's overall average."""

    name = "empirical"

    def __init__(self, hour_sigma=2.0, sfi_sigma=20.0, kp_sigma=1.5, shrink=3.0):
        self.hs, self.ss, self.ks, self.shrink = hour_sigma, sfi_sigma, kp_sigma, shrink

    def fit(self, samples):
        self.by_band = {}
        for s in samples:
            self.by_band.setdefault(s.band, []).append(s)
        self.dps = {b: dps_of(v) for b, v in self.by_band.items()}
        return self

    def _weights(self, ss, hour, sfi, kp):
        w = []
        for s in ss:
            x = math.exp(-0.5 * (circ_dist(s.hour, hour) / self.hs) ** 2)
            if sfi is not None and s.sfi is not None:
                x *= math.exp(-0.5 * ((s.sfi - sfi) / self.ss) ** 2)
            if kp is not None and s.kp is not None:
                x *= math.exp(-0.5 * ((s.kp - kp) / self.ks) ** 2)
            w.append(x)
        return w

    def predict(self, band, t, sfi=None, kp=None):
        ss = self.by_band.get(band)
        if not ss:
            return Prediction(0.0, n_eff=0.0)
        w = self._weights(ss, (t % 86400) // HOUR, sfi, kp)
        sw = sum(w)
        n_eff = sw * sw / sum(x * x for x in w) if sw > 0 else 0.0
        prior_w = self.shrink
        ones = [1.0] * len(ss)

        def blend(field_):
            vals = [field_(s) for s in ss]
            loc, glob = _wmean(w, vals), _wmean(ones, vals)
            if loc is None or glob is None:
                return glob
            a = n_eff / (n_eff + prior_w) if n_eff + prior_w > 0 else 0.0
            return a * loc + (1 - a) * glob

        cells = [blend(lambda s, c=c: s.cells.get(c, 0) / s.exposure) for c in range(N_CELLS)]
        return Prediction(blend(lambda s: s.rate), blend(lambda s: s.snr_p10), blend(lambda s: s.snr_p50),
                          blend(lambda s: s.snr_p90), blend(lambda s: s.dist_max), cells, n_eff,
                          self.dps[band])


def open_prob(snr_db, thr=FT8_LIMIT_DB, width=4.0):
    return 1.0 / (1.0 + np.exp(-(np.asarray(snr_db, dtype=float) - thr) / width))


def _cells_dist_max(cells, min_decodes=2.0):
    best = None
    for c, v in enumerate(cells):
        if v >= min_decodes:
            d = RINGS_KM[c // 8]
            best = d if best is None or d > best else best
    return best


class Physics:
    """VOACAP only. `grid.snr(band, t, ssn)` gives the predicted SNR per cell for a reference
    transmitter; the only fitted number is one scale factor (stations per open cell)."""

    name = "physics"
    TYPICAL_STATION_DB = -16.0

    def __init__(self, grid, offset_db=None):
        self.grid = grid
        self.offset = self.TYPICAL_STATION_DB if offset_db is None else offset_db

    def fit(self, samples):
        self.scale = {}
        self.dps = {}
        for b in {s.band for s in samples}:
            ss = [s for s in samples if s.band == b]
            self.dps[b] = dps_of(ss)
            num = den = 0.0
            for s in ss:
                p = self._open(b, s.t, s.sfi)
                if p is None:
                    continue
                num += s.rate * p.sum()
                den += p.sum() ** 2
            self.scale[b] = num / den if den else 0.0
        return self

    def _open(self, band, t, sfi):
        snr = self.grid.snr(band, t, ssn_from_sfi(sfi if sfi is not None else 100.0))
        return None if snr is None else open_prob(snr + self.offset)

    def predict(self, band, t, sfi=None, kp=None):
        p = self._open(band, t, sfi)
        if p is None or band not in self.scale:
            return Prediction(0.0)
        cells = list(self.scale[band] * p)
        return Prediction(float(sum(cells)), dist_max=_cells_dist_max(cells), cells=cells,
                          decodes_per_station=self.dps[band])


class Blend:
    """VOACAP shaped by our decodes: per band a dB offset (our antenna, noise and the typical power
    of the stations we hear), a Kp penalty, and for every cell how many stations live there,
    all fitted on our own samples. The SNR quantiles come from a line fitted to the samples."""

    name = "blend"
    OFFSETS = np.arange(-60.0, 15.1, 2.0)
    KP_PENALTY = (0.0, 1.0, 2.0, 3.0)

    def __init__(self, grid, ridge=0.02):
        self.grid = grid
        self.ridge = ridge

    def _snr_matrix(self, band, ss):
        rows = []
        for s in ss:
            snr = self.grid.snr(band, s.t, ssn_from_sfi(s.sfi if s.sfi is not None else 100.0))
            rows.append(snr)
        return rows

    def _p(self, snr, s_kp, off, kpen):
        pen = kpen * max(0.0, (s_kp if s_kp is not None else 2.0) - 2.0)
        return open_prob(snr + off - pen)

    def fit(self, samples):
        self.par = {}
        for b in sorted({s.band for s in samples}):
            ss = [s for s in samples if s.band == b]
            snrs = self._snr_matrix(b, ss)
            keep = [(s, x) for s, x in zip(ss, snrs) if x is not None]
            if not keep:
                continue
            Y = np.array([[s.cells.get(c, 0) / s.exposure for c in range(N_CELLS)] for s, _ in keep])
            best = None
            for off in self.OFFSETS:
                for kpen in self.KP_PENALTY:
                    P = np.array([self._p(x, s.kp, off, kpen) for s, x in keep])
                    A = np.maximum(0.0, (Y * P).sum(0) / ((P * P).sum(0) + self.ridge))
                    err = float(((Y - A * P) ** 2).sum())
                    if best is None or err < best[0]:
                        best = (err, off, kpen, A)
            _, off, kpen, A = best
            xs, y50, y10, y90 = [], [], [], []
            for s, x in keep:
                p = self._p(x, s.kp, off, kpen) * A
                if p.sum() > 0 and s.snr_p50 is not None:
                    xs.append(float((p * (x + off)).sum() / p.sum()))
                    y50.append(s.snr_p50); y10.append(s.snr_p10); y90.append(s.snr_p90)
            if len(xs) >= 3 and np.ptp(xs) > 1e-6:
                slope, icpt = np.polyfit(xs, y50, 1)
                slope = min(max(slope, 0.0), 1.0)
                icpt = float(np.mean(y50) - slope * np.mean(xs))
            else:
                slope, icpt = 0.0, float(np.mean(y50)) if y50 else -10.0
            d10 = float(np.mean(np.array(y50) - np.array(y10))) if y50 else 8.0
            d90 = float(np.mean(np.array(y90) - np.array(y50))) if y50 else 8.0
            dps = dps_of(ss)
            self.par[b] = {"off": float(off), "kpen": float(kpen), "A": A, "slope": float(slope), "icpt": icpt,
                           "d10": d10, "d90": d90, "dps": dps}
        return self

    def calibrated(self, band):
        return band in self.par

    def _fallback(self):
        ps = list(self.par.values())
        return {k: (np.mean([p[k] for p in ps], axis=0) if k != "A" else np.mean([p["A"] for p in ps], axis=0))
                for k in ps[0]} if ps else None

    def predict(self, band, t, sfi=None, kp=None):
        par = self.par.get(band) or self._fallback()
        if par is None:
            return Prediction(0.0)
        snr = self.grid.snr(band, t, ssn_from_sfi(sfi if sfi is not None else 100.0))
        if snr is None:
            return Prediction(0.0)
        p = self._p(snr, kp, par["off"], par["kpen"]) * par["A"]
        tot = float(p.sum())
        p50 = None
        if tot > 0:
            x = float((p * (snr + par["off"])).sum() / tot)
            p50 = par["icpt"] + par["slope"] * x
        cells = [float(v) for v in p]
        return Prediction(tot, None if p50 is None else p50 - par["d10"], p50,
                          None if p50 is None else p50 + par["d90"], _cells_dist_max(cells), cells,
                          decodes_per_station=par["dps"])


class Climatology:
    """The yardstick: the band's average over the training data, whatever the hour."""

    name = "climatology"

    def fit(self, samples):
        self.m = {}
        for b in {s.band for s in samples}:
            ss = [s for s in samples if s.band == b]
            def avg(f):
                v = [f(s) for s in ss if f(s) is not None]
                return sum(v) / len(v) if v else None
            cells = [avg(lambda s, c=c: s.cells.get(c, 0) / s.exposure) for c in range(N_CELLS)]
            self.m[b] = Prediction(avg(lambda s: s.rate), avg(lambda s: s.snr_p10), avg(lambda s: s.snr_p50),
                                   avg(lambda s: s.snr_p90), avg(lambda s: s.dist_max), cells)
        return self

    def predict(self, band, t, sfi=None, kp=None):
        return self.m.get(band) or Prediction(0.0)


class Mix:
    """The first model (history) and the second (calibrated physics) weighted by how much history
    there is for the hour: n / (n + k) for the first, the rest for the second."""

    name = "mix"

    def __init__(self, models, k=3.0):
        self.models = models
        self.k = k

    def fit(self, samples):
        for m in self.models:
            m.fit(samples)
        return self

    def predict(self, band, t, sfi=None, kp=None):
        a, b = (m.predict(band, t, sfi, kp) for m in self.models)
        n = a.n_eff or 0.0
        w = n / (n + self.k)

        def avg(x, y):
            if x is None or y is None:
                return y if x is None else x
            return w * x + (1 - w) * y

        cells = [w * x + (1 - w) * y for x, y in zip(a.cells, b.cells)]
        return Prediction(avg(a.rate, b.rate), avg(a.snr_p10, b.snr_p10), avg(a.snr_p50, b.snr_p50),
                          avg(a.snr_p90, b.snr_p90), avg(a.dist_max, b.dist_max), cells, n,
                          b.decodes_per_station if b.rate else a.decodes_per_station)


class TodayLevel:
    """Another model's forecast scaled by how the day has gone so far on the band: decodes heard
    in the earlier hours of today against what the model expected for them, (heard + prior) /
    (expected + prior), trusted more the longer we listened (h / (h + half_h)); the SNR quantiles
    move by the same share of today's median-SNR error. The model is fitted on everything up to
    now (with exclude_today: on the days before today only). The defaults were chosen on the first
    half of December's decodes and checked on the second half (docs/forecast-calibration.md)."""

    name = "calibrated"

    def __init__(self, base, half_h=0.25, prior=50.0, cap=3.0, exclude_today=False, snr=True, clock=None):
        self.base = base
        self.half_h = half_h
        self.prior = prior
        self.cap = cap
        self.exclude_today = exclude_today
        self.snr = snr
        self.clock = clock or time.time

    def fit(self, samples):
        self.today = int(self.clock() // 86400)
        train = [s for s in samples if s.day < self.today] if self.exclude_today else samples
        self.base.fit(train or samples)
        self.seen = {}
        for s in samples:
            if s.day == self.today:
                self.seen.setdefault(s.band, []).append(s)
        self._level = {}
        self._seen_pred = {}
        return self

    def _expected(self, s):
        if (s.band, s.t) not in self._seen_pred:
            self._seen_pred[(s.band, s.t)] = self.base.predict(s.band, s.t, s.sfi, s.kp)
        return self._seen_pred[(s.band, s.t)]

    def level(self, band, t):
        """(rate factor, SNR shift in dB) for the band in the hour starting at or containing t."""
        hour = t - t % HOUR
        key = (band, hour)
        if key in self._level:
            return self._level[key]
        heard = expected = hours = 0.0
        dsnr = []
        for s in self.seen.get(band, []):
            if s.t < hour:
                p = self._expected(s)
                heard += s.decodes
                expected += (p.rate or 0.0) * s.exposure
                hours += s.exposure
                if s.snr_p50 is not None and p.snr_p50 is not None:
                    dsnr.append((s.exposure, s.snr_p50 - p.snr_p50))
        f, shift = 1.0, 0.0
        if hours > 0:
            w = hours / (hours + self.half_h)
            f = math.exp(w * math.log((heard + self.prior) / (expected + self.prior)))
            f = min(self.cap, max(1.0 / self.cap, f))
            if self.snr and dsnr:
                shift = w * sum(e * d for e, d in dsnr) / sum(e for e, _ in dsnr)
        self._level[key] = (f, shift)
        return f, shift

    def predict(self, band, t, sfi=None, kp=None):
        p = self.base.predict(band, t, sfi, kp)
        if t // 86400 != self.today:
            return p
        f, shift = self.level(band, t)
        if f == 1.0 and shift == 0.0:
            return p

        def mv(v):
            return None if v is None else v + shift
        return Prediction(None if p.rate is None else p.rate * f, mv(p.snr_p10), mv(p.snr_p50), mv(p.snr_p90),
                          p.dist_max, [v * f for v in p.cells], p.n_eff, p.decodes_per_station)
