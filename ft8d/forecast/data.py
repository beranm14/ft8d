"""Per band-and-hour samples of what the station heard, with the space weather of that hour."""

import bisect
import statistics
from dataclasses import dataclass, field

from ..geo import bearing_deg, grid_to_latlon, is_grid
from .cells import cell_of

HOUR = 3600
LISTEN_BRIDGE_S = 300
MIN_EXPOSURE_H = 0.15
SLOT_S = 15
EXPOSURES = ("bridge", "rx")


class SampleSet(list):
    """Samples plus {cell: {continent: decodes}}, to name the regions of the polar grid."""

    cell_cont = None


@dataclass
class Sample:
    band: str
    t: int
    exposure: float
    decodes: int = 0
    stations: int = 0
    snr_p10: float = None
    snr_p50: float = None
    snr_p90: float = None
    snr_max: float = None
    dist_max: float = None
    cells: dict = field(default_factory=dict)
    qsos: int = 0
    tx: bool = False
    sfi: float = None
    kp: float = None

    @property
    def day(self):
        return self.t // 86400

    @property
    def hour(self):
        return (self.t % 86400) // HOUR

    @property
    def rate(self):
        """Decodes per hour of listening (linear in time, unlike distinct stations)."""
        return self.decodes / self.exposure


def exposure_hours(db, t0=0, t1=2 ** 40, mode="bridge"):
    """{(band, hour start): hours listened}. The station does not record when it listens.
    bridge: a slot with a decode counts as listening until the next slot with one, up to 5 minutes
    (our own transmit slots count as listening too).
    rx: the same without the slots we transmitted in (the tx table)."""
    if mode not in EXPOSURES:
        raise ValueError(f"exposure must be one of {EXPOSURES}")
    out = {}
    rows = db.execute("SELECT DISTINCT slot, band FROM decodes WHERE slot >= ? AND slot < ? ORDER BY slot",
                      (int(t0), int(t1))).fetchall()
    spans = {}
    for i, (slot, band) in enumerate(rows):
        nxt = rows[i + 1][0] if i + 1 < len(rows) else slot + 15
        dur = min(nxt - slot, LISTEN_BRIDGE_S)
        end = slot + dur
        spans.setdefault(band, []).append((slot, end))
        h = slot - slot % HOUR
        while h < end:
            part = min(end, h + HOUR) - max(slot, h)
            if part > 0:
                out[(band, h)] = out.get((band, h), 0.0) + part / HOUR
            h += HOUR
    if mode == "rx":
        starts = {b: [a for a, _ in v] for b, v in spans.items()}
        for slot, band in db.execute("SELECT DISTINCT slot, band FROM tx WHERE slot >= ? AND slot < ?",
                                     (int(t0), int(t1))):
            i = bisect.bisect_right(starts.get(band, []), slot) - 1
            if i < 0:
                continue
            a, e = spans[band][i]
            cut = min(slot + SLOT_S, e) - max(slot, a)
            k = (band, slot - slot % HOUR)
            if cut > 0 and k in out:
                out[k] = max(0.0, out[k] - cut / HOUR)
    return out


def _quantile(sorted_vals, q):
    if not sorted_vals:
        return None
    i = q * (len(sorted_vals) - 1)
    lo = int(i)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (i - lo)


def load_samples(db, my_ll, centroids=None, t0=0, t1=2 ** 40, min_exposure=MIN_EXPOSURE_H, exposure="bridge"):
    """Samples for every band-hour with at least `min_exposure` hours of listening.
    centroids: {country name: (lat, lon)}, to place decodes that carry no grid.
    exposure: how listening time is counted, see exposure_hours."""
    centroids = centroids or {}
    expo = exposure_hours(db, t0, t1, exposure)
    acc = {}
    where_cache = {}

    def place(grid, country):
        key = (grid, country if not grid else None)
        if key in where_cache:
            return where_cache[key]
        ll = None
        if grid and is_grid(grid):
            ll = grid_to_latlon(grid)
        elif country in centroids:
            ll = centroids[country]
        where_cache[key] = None if ll is None else bearing_deg(my_ll, ll)
        return where_cache[key]

    cell_cont = {}
    for slot, band, snr, call, grid, country, dist, cont in db.execute(
            "SELECT slot, band, snr, from_call, grid, country, dist_km, cont FROM decodes"
            " WHERE slot >= ? AND slot < ?", (int(t0), int(t1))):
        h = slot - slot % HOUR
        a = acc.setdefault((band, h), {"n": 0, "snr": [], "calls": set(), "cells": {}, "dist": None})
        a["n"] += 1
        if snr is not None:
            a["snr"].append(snr)
        if dist is not None and (a["dist"] is None or dist > a["dist"]):
            a["dist"] = dist
        az = place(grid, country) if call and dist is not None else None
        cell = None if az is None else cell_of(az, dist)
        if cell is not None:
            a["cells"][cell] = a["cells"].get(cell, 0) + 1
            if cont:
                cc = cell_cont.setdefault(cell, {})
                cc[cont] = cc.get(cont, 0) + 1
        if call:
            a["calls"].add(call)
    qsos, tx = {}, set()
    for band, start in db.execute("SELECT band, start FROM qsos WHERE start >= ? AND start < ?", (int(t0), int(t1))):
        k = (band, int(start) - int(start) % HOUR)
        qsos[k] = qsos.get(k, 0) + 1
    for band, slot in db.execute("SELECT band, slot FROM tx WHERE slot >= ? AND slot < ?", (int(t0), int(t1))):
        tx.add((band, slot - slot % HOUR))
    out = SampleSet()
    out.cell_cont = cell_cont
    for (band, h), a in sorted(acc.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        e = expo.get((band, h), 0.0)
        if e < min_exposure:
            continue
        snr = sorted(a["snr"])
        out.append(Sample(band, h, min(1.0, e), a["n"], len(a["calls"]),
                          _quantile(snr, .1), _quantile(snr, .5), _quantile(snr, .9), snr[-1] if snr else None,
                          a["dist"], a["cells"], qsos.get((band, h), 0), (band, h) in tx))
    return out


class Series:
    """Piecewise-linear (or stepwise) lookup into a stored space-weather series."""

    def __init__(self, points, step=False):
        self.t = [p[0] for p in points]
        self.v = [p[1] for p in points]
        self.step = step

    def __bool__(self):
        return bool(self.t)

    def at(self, t):
        if not self.t:
            return None
        i = bisect.bisect_right(self.t, t)
        if i == 0:
            return self.v[0]
        if i == len(self.t):
            return self.v[-1]
        if self.step:
            return self.v[i - 1]
        t0, t1 = self.t[i - 1], self.t[i]
        return self.v[i - 1] + (self.v[i] - self.v[i - 1]) * (t - t0) / (t1 - t0)


def attach_weather(samples, store):
    sfi = Series(store.wx_series("sfi"))
    kp = Series(store.wx_series("kp"), step=True)
    for s in samples:
        s.sfi = sfi.at(s.t + 1800)
        s.kp = kp.at(s.t + 1800)
    return samples


def centroids_from_cty(cty):
    return {e.name: (e.lat, e.lon) for e in cty.prefixes.values()}


def daily_means(samples, key):
    d = {}
    for s in samples:
        v = key(s)
        if v is not None:
            d.setdefault(s.day, []).append(v)
    return {k: statistics.fmean(v) for k, v in d.items()}
