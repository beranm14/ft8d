"""Lookup of the precomputed VOACAP table (ft8d/data/voacap.json); pure Python, no docker needed.

Table layout, per quantity one flat byte string indexed
((((band * months + month) * ssn + s) * sectors + sector) * rings + ring) * 24 + ut_hour:
  snr     round(dB in 2500 Hz, 1 kW, isotropic antennas at both ends) + SNR_OFFSET, clamped to [-80, 80]
  rel     round(reliability * 100), 0..100, for the FT8 limit (-21 dB in 2500 Hz)
  mufday  round(MUFday * 100), 0..100 (fraction of days the frequency is below the MUF)
Add TX/RX antenna gain (dBi at the take-off angle) and power offsets (10 log10(kW)) to snr afterwards.
"""

import base64
import bisect
import json
import math
import os
import zlib

SECTORS_DEG = [0, 45, 90, 135, 180, 225, 270, 315]
RINGS_KM = [500, 1000, 1500, 3000, 5000, 8000, 12000, 16000]
SNR_OFFSET = 80
SNR_MIN, SNR_MAX = -80, 80
DEFAULT_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "voacap.json")

_RING_EDGES = [math.sqrt(a * b) for a, b in zip(RINGS_KM, RINGS_KM[1:])]


def cell_of(az_deg, dist_km):
    """(sector_index, ring_index) of the table cell a bearing/distance falls in."""
    ring = bisect.bisect_right(_RING_EDGES, dist_km)
    return int(round(az_deg / 45.0)) % 8, ring


def interp_hour(series, hour):
    """Linear interpolation in a per-UT-hour series (wraps 23 -> 0)."""
    n = len(series)
    h = hour % n
    h0 = int(h)
    f = h - h0
    a = series[h0]
    return a if f == 0 else a + (series[(h0 + 1) % n] - a) * f


def enc_snr(v):
    return int(round(min(SNR_MAX, max(SNR_MIN, v)))) + SNR_OFFSET


def enc_frac(v):
    return int(round(min(1.0, max(0.0, v)) * 100))


class Table:
    def __init__(self, meta, snr, rel, mufday):
        self.meta = meta
        self.bands = list(meta["bands"])
        self.months = list(meta["months"])
        self.ssn = list(meta["ssn"])
        self.sectors = list(meta["sectors"])
        self.rings = list(meta["rings_km"])
        self.snr, self.rel, self.mufday = snr, rel, mufday
        nm, ns, nsec, nr = len(self.months), len(self.ssn), len(self.sectors), len(self.rings)
        self._st_ring = 24
        self._st_sec = nr * 24
        self._st_ssn = nsec * nr * 24
        self._st_month = ns * self._st_ssn
        self._st_band = nm * self._st_month
        n = len(self.bands) * self._st_band
        if not (len(snr) == len(rel) == len(mufday) == n):
            raise ValueError("table arrays do not match the declared dimensions")
        self._band_idx = {b: i for i, b in enumerate(self.bands)}
        self._month_idx = {m: i for i, m in enumerate(self.months)}

    @classmethod
    def from_values(cls, meta, snr, rel, mufday):
        """Build from per-cell floats (snr dB, rel 0..1, mufday 0..1) in table order."""
        return cls(meta, bytes(enc_snr(v) for v in snr), bytes(enc_frac(v) for v in rel),
                   bytes(enc_frac(v) for v in mufday))

    @classmethod
    def from_dict(cls, d):
        meta = {k: v for k, v in d.items() if k not in ("snr", "rel", "mufday")}
        arr = [zlib.decompress(base64.b64decode(d[k])) for k in ("snr", "rel", "mufday")]
        return cls(meta, *arr)

    def to_dict(self):
        d = dict(self.meta)
        for k in ("snr", "rel", "mufday"):
            d[k] = base64.b64encode(zlib.compress(getattr(self, k), 9)).decode("ascii")
        return d

    def cell(self, band, month, ssn_i, sector, ring, hour):
        i = (self._band_idx[band] * self._st_band + self._month_idx[month] * self._st_month
             + ssn_i * self._st_ssn + sector * self._st_sec + ring * self._st_ring + hour)
        return self.snr[i] - SNR_OFFSET, self.rel[i] / 100.0, self.mufday[i] / 100.0


def load(path=None):
    with open(path or DEFAULT_PATH) as f:
        return Table.from_dict(json.load(f))


_default = None


def default_table():
    global _default
    if _default is None:
        _default = load()
    return _default


def _bracket(values, x):
    """(i0, i1, weight of i1) of x in the ascending list values, clamped at both ends."""
    if x <= values[0]:
        return 0, 0, 0.0
    if x >= values[-1]:
        n = len(values) - 1
        return n, n, 0.0
    i = bisect.bisect_right(values, x)
    lo, hi = values[i - 1], values[i]
    return i - 1, i, (x - lo) / (hi - lo)


def _terms(t, band, month, ssn, az, dist_km):
    """[(base index without the hour, weight)] over ssn x azimuth x distance corners."""
    m = (int(month) - 1) % 12 + 1
    base = t._band_idx[band] * t._st_band + t._month_idx[m] * t._st_month
    s0, s1, ws = _bracket(t.ssn, ssn)
    r0, r1, wr = _bracket(t.rings, dist_km)
    nsec = len(t.sectors)
    a = (az % 360.0) / (360.0 / nsec)
    c0 = int(a) % nsec
    wa = a - int(a)
    c1 = (c0 + 1) % nsec
    out = []
    for si, w1 in ((s0, 1.0 - ws), (s1, ws)):
        if w1 == 0.0:
            continue
        for ci, w2 in ((c0, 1.0 - wa), (c1, wa)):
            if w2 == 0.0:
                continue
            for ri, w3 in ((r0, 1.0 - wr), (r1, wr)):
                if w3 == 0.0:
                    continue
                out.append((base + si * t._st_ssn + ci * t._st_sec + ri * t._st_ring, w1 * w2 * w3))
    return out


def lookup(table, band, month, ssn, ut_hour, azimuth_deg, dist_km):
    """(snr_db, reliability, mufday) for 1 kW and isotropic antennas, interpolated.

    snr_db is in 2500 Hz (WSJT-X scale); FT8 decodes down to -21.  ssn is interpolated linearly
    between the table SSNs (clamped), azimuth between neighbouring sectors (wrapping), distance
    between rings (clamped), ut_hour between whole UT hours (wrapping 23 -> 0).
    """
    terms = _terms(table, band, month, ssn, azimuth_deg, dist_km)
    h = ut_hour % 24
    h0 = int(h)
    wh = h - h0
    h1 = (h0 + 1) % 24
    snr = rel = muf = 0.0
    sa, ra, ma = table.snr, table.rel, table.mufday
    for base, w in terms:
        i = base + h0
        a, b, c = sa[i], ra[i], ma[i]
        if wh:
            j = base + h1
            a += (sa[j] - a) * wh
            b += (ra[j] - b) * wh
            c += (ma[j] - c) * wh
        snr += a * w
        rel += b * w
        muf += c * w
    return snr - SNR_OFFSET, rel / 100.0, muf / 100.0


def lookup_day(table, band, month, ssn, azimuth_deg, dist_km):
    """[(snr_db, reliability, mufday)] for UT hours 0..23."""
    terms = _terms(table, band, month, ssn, azimuth_deg, dist_km)
    out = []
    for h in range(24):
        snr = rel = muf = 0.0
        for base, w in terms:
            i = base + h
            snr += table.snr[i] * w
            rel += table.rel[i] * w
            muf += table.mufday[i] * w
        out.append((snr - SNR_OFFSET, rel / 100.0, muf / 100.0))
    return out
