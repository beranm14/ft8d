"""The Forecast tab's brain: fits the chosen model on the station's own samples (at most once an hour),
answers "what to expect today" for a band, power and antenna, and compares today so far with it."""

import statistics
import time

import numpy as np

from ..bands import FT8_DIAL
from ..geo import bearing_deg, distance_km, grid_to_latlon, is_grid
from . import antennas, data, sun
from .cells import N_CELLS, RINGS_KM, cell_name
from .models import Blend, Empirical, FT8_LIMIT_DB, Mix, TodayLevel, _cells_dist_max
from .solar import ssn_from_sfi

HOUR = 3600
REFIT_S = 3600
CONT_NAMES = {"EU": "Europe", "NA": "North America", "SA": "South America", "AS": "Asia", "AF": "Africa",
              "OC": "Oceania", "AN": "Antarctica"}
DEFAULT_SPREAD = (0.5, 1.8)
MODELS = {"mix": "bridge", "calibrated": "rx"}
KAPPA_RANGE = (0.015, 0.06)


def _quantile(v, q):
    v = sorted(v)
    i = q * (len(v) - 1)
    lo = int(i)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (i - lo)


class ForecastService:
    def __init__(self, store, grid, cty=None, power_w=5.0, voacap=None, clock=time.time, model="mix"):
        if model not in MODELS:
            raise ValueError(f"forecast model must be one of {', '.join(MODELS)}")
        self.kind = model
        self.exposure = MODELS[model]
        self.store = store
        self.grid = grid
        self.my_ll = grid_to_latlon(grid)
        self.cty = cty
        self.cfg_power = float(power_w or 5.0)
        self.clock = clock
        self.physics = voacap
        self.fitted_at = 0.0
        self.model = None
        self.samples = []
        self.info = {}

    @classmethod
    def create(cls, store, grid, cty=None, power_w=5.0, table=None, clock=time.time, model="mix"):
        phys = None
        try:
            from .physics import VoacapGrid
            phys = VoacapGrid.load(table)
        except (ImportError, OSError, ValueError, KeyError):
            phys = None
        return cls(store, grid, cty, power_w, phys, clock, model)

    def _make_model(self):
        if self.physics is None:
            base = Empirical()
        else:
            base = Mix([Empirical(shrink=0.0), Blend(self.physics)], k=4.0)
        if self.kind == "calibrated":
            return TodayLevel(base, clock=self.clock)
        return base

    def refresh(self, force=False):
        now = self.clock()
        if (self.model is not None and not force and now - self.fitted_at < REFIT_S
                and now // 86400 == self.fitted_at // 86400):
            return
        cents = data.centroids_from_cty(self.cty) if self.cty else {}
        samples = data.attach_weather(data.load_samples(self.store.db, self.my_ll, cents, t1=now + 1,
                                                        exposure=self.exposure), self.store)
        model = self._make_model().fit(samples)
        info = {"samples": len(samples), "days": len({s.day for s in samples}),
                "listened_hours": round(sum(s.exposure for s in samples), 1),
                "model": getattr(model, "name", "empirical")}
        info["spread"] = self._spread(samples)
        info["kappa"] = self._kappa()
        info["qso_per_decode"] = self._qso_ratio(samples)
        info["ref_power_w"] = self._ref_power()
        info["p90_rate"] = {}
        for b in {s.band for s in samples}:
            r = [s.rate for s in samples if s.band == b]
            info["p90_rate"][b] = _quantile(r, 0.9) if r else 0.0
        info["cont"] = samples.cell_cont or {}
        self.samples, self.model, self.info, self.fitted_at = samples, model, info, now
        self.info["calibration"] = self._calibration(model)

    def _spread(self, samples):
        out = {}
        days = sorted({s.day for s in samples})
        if len(days) < 4:
            return out
        ratios = {}
        for d in days:
            train = [s for s in samples if s.day != d]
            test = [s for s in samples if s.day == d]
            m = self._make_model().fit(train)
            for s in test:
                p = m.predict(s.band, s.t, s.sfi, s.kp)
                if p.rate and p.rate > 1:
                    ratios.setdefault(s.band, []).append(s.rate / p.rate)
        for b, r in ratios.items():
            if len(r) >= 6:
                out[b] = (min(0.8, max(0.2, _quantile(r, 0.2))), max(1.25, min(4.0, _quantile(r, 0.8))))
        return out

    def _kappa(self):
        """How fast the number of stations grows with each dB of extra sensitivity: the slope of
        log10(stations stronger than s) against s, from the decodes' own SNR."""
        out = {}
        rows = self.store.db.execute(
            "SELECT band, snr, COUNT(*) FROM decodes WHERE snr BETWEEN -21 AND 0 GROUP BY band, snr")
        h = {}
        for band, snr, n in rows:
            h.setdefault(band, {})[snr] = n
        for band, d in h.items():
            xs = list(range(-18, -2))
            cum = [sum(n for s, n in d.items() if s >= x) for x in xs]
            if min(cum) > 0:
                slope = -np.polyfit(xs, np.log10(cum), 1)[0]
                out[band] = float(min(max(slope, KAPPA_RANGE[0]), KAPPA_RANGE[1]))
        return out

    def _qso_ratio(self, samples):
        out = {}
        for b in {s.band for s in samples}:
            ss = [s for s in samples if s.band == b and s.tx]
            dec = sum(s.decodes for s in ss)
            if dec:
                out[b] = sum(s.qsos for s in ss) / dec
        allss = [s for s in samples if s.tx]
        dec = sum(s.decodes for s in allss)
        out["*"] = sum(s.qsos for s in allss) / dec if dec else 0.0
        return out

    def _ref_power(self):
        rows = [r[0] for r in self.store.db.execute("SELECT power_w FROM tx WHERE power_w IS NOT NULL")]
        return statistics.median(rows) if rows else self.cfg_power

    def _calibration(self, model):
        out = {}
        blend = None
        if isinstance(model, TodayLevel):
            model = model.base
        if isinstance(model, Mix):
            blend = next((m for m in model.models if isinstance(m, Blend)), None)
        if blend is None:
            return out
        for band, par in blend.par.items():
            n = sum(1 for s in self.samples if s.band == band) if self.samples else 0
            out[band] = {"offset_db": par["off"], "kp_penalty_db": par["kpen"], "band_hours": n}
        return out

    def _kappa_for(self, band):
        k = self.info.get("kappa", {})
        return k.get(band) or (statistics.fmean(k.values()) if k else 0.03)

    def band_defaults(self, band):
        sfi = data.Series(self.store.wx_series("sfi")).at(self.clock())
        kp = data.Series(self.store.wx_series("kp"), step=True).at(self.clock())
        muf = data.Series(self.store.wx_series("muf")).at(self.clock())
        last_muf = self.store.wx_series("muf")
        return {"sfi": sfi, "kp": kp, "muf": muf if last_muf and self.clock() - last_muf[-1][0] < 6 * HOUR else None,
                "power_w": self.info.get("ref_power_w", self.cfg_power)}

    def antenna_shift(self, band, profile, details=None, heading=None, az=None):
        """Gain of the chosen antenna minus the gain of the one the history was recorded with
        (the end-fed wire, as described by `details` when given), in dB. None: unusable on this band."""
        ref = antennas.endfed_details(band, **details) if details else antennas.net_db(antennas.DEFAULT, band)
        if profile == antennas.DEFAULT:
            return 0.0
        cur = antennas.net_db(profile, band, az, heading)
        return None if cur is None or ref is None else cur - ref

    def forecast(self, band, sfi=None, kp=None, muf=None, power_w=None, profile=antennas.DEFAULT,
                 details=None, heading=None, limit_db=FT8_LIMIT_DB, day=None):
        self.refresh()
        now = self.clock()
        d0 = int(day if day is not None else now - now % 86400)
        df = self.band_defaults(band)
        sfi = df["sfi"] if sfi is None else float(sfi)
        kp = df["kp"] if kp is None else float(kp)
        muf = df["muf"] if muf is None else float(muf)
        ref_p = self.info.get("ref_power_w", self.cfg_power)
        power_w = ref_p if not power_w else float(power_w)
        shift_rx = self.antenna_shift(band, profile, details, heading)
        usable = shift_rx is not None
        shift_rx = shift_rx or 0.0
        shift_rx += FT8_LIMIT_DB - limit_db
        shift_tx = shift_rx + antennas.power_db(power_w, ref_p)
        kappa = self._kappa_for(band)
        lo_r, hi_r = self.info.get("spread", {}).get(band, DEFAULT_SPREAD)
        rho = self.info.get("qso_per_decode", {})
        rho_b = rho.get(band) or rho.get("*") or 0.0
        p90s = self.info.get("p90_rate", {})
        p90 = p90s.get(band) or (statistics.median(p90s.values()) if p90s else 1.0) or 1.0
        freq = FT8_DIAL[band] / 1e6
        cell_mult = []
        for c in range(N_CELLS):
            sh = self.antenna_shift(band, profile, details, heading, (c % 8) * 45.0) if usable else None
            cell_mult.append(10 ** (kappa * ((sh or 0.0) + FT8_LIMIT_DB - limit_db)))
        hours = []
        for i in range(24):
            t = d0 + i * HOUR
            pred = self.model.predict(band, t, sfi, kp)
            pen = self._muf_penalty(freq, muf, t, now)
            tot = sum(pred.cells)
            cells = [v * m * 10 ** (-pen * kappa) for v, m in zip(pred.cells, cell_mult)]
            scale = (sum(cells) / tot) if tot > 0 else 10 ** (kappa * shift_rx)
            rate = (pred.rate or 0.0) * scale if usable else 0.0
            mult_rx = 10 ** (kappa * shift_rx)
            mult_tx = 10 ** (kappa * shift_tx)
            dps = pred.decodes_per_station or 11.0
            snr = [None if v is None else min(max(v + 0.8 * (shift_rx - pen), FT8_LIMIT_DB - 3), 25)
                   for v in (pred.snr_p10, pred.snr_p50, pred.snr_p90)]
            regions = self._regions(cells, band)
            far = regions[0] if regions else None
            level = "closed" if rate < 0.04 * p90 else "poor" if rate < 0.2 * p90 else "fair" if rate < 0.55 * p90 else "good"
            dist = _cells_dist_max(cells, max(2.0, 0.01 * sum(cells))) if tot > 0 else pred.dist_max
            hours.append({
                "t": t, "hour": i, "level": level,
                "decodes": {"lo": round(rate * lo_r), "mid": round(rate), "hi": round(rate * hi_r)},
                "stations": round(rate / dps),
                "snr": {"p10": _r(snr[0]), "p50": _r(snr[1]), "p90": _r(snr[2])},
                "dist_max": dist,
                "qsos": round(rate * rho_b * (mult_tx / mult_rx if mult_rx else 1.0), 1),
                "regions": regions, "cells": [round(v, 2) for v in cells],
                "sun": {"vector": sun.local_vector(self.my_ll, t + 1800),
                        "near": sun.state(*self.my_ll, t + 1800),
                        "far": sun.state(*far["ll"], t + 1800) if far else None},
                "n_eff": None if pred.n_eff is None else round(pred.n_eff, 1)})
        return {"band": band, "day": d0, "now": int(now), "usable": usable, "model": self.info.get("model"),
                "inputs": {"sfi": _r(sfi), "kp": _r(kp), "muf": _r(muf), "power_w": power_w, "profile": profile,
                           "limit_db": limit_db, "ref_power_w": round(ref_p, 1)},
                "shift_db": {"rx": round(shift_rx, 1), "tx": round(shift_tx, 1)},
                "ssn": _r(ssn_from_sfi(sfi if sfi is not None else 100.0)),
                "data": {k: self.info[k] for k in ("samples", "days", "listened_hours")},
                "calibration": self.info.get("calibration", {}).get(band),
                "physics": self.physics is not None and band in self.physics.bands,
                "home": self.my_ll, "hours": hours}

    def _muf_penalty(self, freq, muf, t, now):
        if muf is None or freq <= muf:
            return 0.0
        ahead = (t - (now - now % HOUR)) / HOUR
        if ahead < 0 or ahead > 3:
            return 0.0
        return 3.0 * (freq - muf) * (1 - ahead / 4)

    def _regions(self, cells, band, top=4):
        tot = sum(cells) or 1.0
        out = []
        cont = self.info.get("cont", {})
        for c in sorted(range(N_CELLS), key=lambda c: -cells[c])[:top]:
            if cells[c] / tot < 0.02:
                break
            r, s = divmod(c, 8)
            cc = cont.get(c) or {}
            name = CONT_NAMES.get(max(cc, key=cc.get)) if cc else None
            out.append({"cell": c, "label": cell_name(c), "continent": name, "decodes": round(cells[c], 1),
                        "share": round(cells[c] / tot, 3), "ll": sun.destination(self.my_ll, s * 45.0, RINGS_KM[r])})
        return out

    def _dots(self, band, day):
        """Latest located decode per station on this band and UTC day."""
        dots = {}
        for call, grid, snr in self.store.db.execute(
                "SELECT from_call, grid, snr FROM decodes WHERE slot >= ? AND slot < ? AND band = ?"
                " AND grid IS NOT NULL AND snr IS NOT NULL ORDER BY slot DESC, id DESC",
                (day, day + 86400, band)):
            if not call or call in dots or not is_grid(grid):
                continue
            ll = grid_to_latlon(grid)
            dots[call] = {"call": call, "snr": snr, "az": round(bearing_deg(self.my_ll, ll), 2),
                          "dist_km": round(distance_km(self.my_ll, ll))}
        return list(reversed(dots.values()))

    def today(self, band, fc):
        """Observed per hour of the forecast's day, and how it compares with the forecast."""
        d0 = fc["day"]
        samples = data.load_samples(self.store.db, self.my_ll, {}, t0=d0, t1=d0 + 86400, min_exposure=0.0,
                                    exposure=self.exposure)
        by_t = {s.t: s for s in samples if s.band == band}
        rows, obs, exp_ = [], 0, 0.0
        far, best = None, None
        fc_far, fc_best = 0, -99
        for h in fc["hours"]:
            s = by_t.get(h["t"])
            if s is None:
                rows.append({"t": h["t"]})
                continue
            rows.append({"t": h["t"], "decodes": s.decodes, "stations": s.stations, "exposure": round(s.exposure, 2),
                         "snr_p50": s.snr_p50, "snr_max": s.snr_max, "dist_max": s.dist_max, "qsos": s.qsos,
                         "rate": round(s.rate)})
            if s.exposure >= 0.1:
                obs += s.decodes
                exp_ += h["decodes"]["mid"] * s.exposure
                if s.dist_max is not None:
                    far = max(far or 0, s.dist_max)
                    fc_far = max(fc_far, h["dist_max"] or 0)
                if s.snr_max is not None:
                    best = max(best if best is not None else -99, s.snr_max)
                    fc_best = max(fc_best, h["snr"]["p90"] or -99)
        listened = sum(r.get("exposure", 0) for r in rows)
        out = {"hours": rows, "listened_h": round(listened, 2), "decodes": obs, "expected_decodes": round(exp_),
               "ratio": round(obs / exp_, 2) if exp_ > 0 else None,
               "dist_max": far, "forecast_dist_max": fc_far, "snr_max": best, "forecast_snr_p90": _r(fc_best)}
        beats = []
        if listened >= 0.5 and exp_ > 0 and obs >= 1.1 * exp_:
            beats.append("rate")
        if far is not None and fc_far and far > fc_far * 1.1:
            beats.append("distance")
        if best is not None and fc_best > -99 and best >= fc_best + 3:
            beats.append("snr")
        out["dots"] = self._dots(band, d0)
        out["beats"] = beats
        return out

    def calibration_report(self):
        return {"bands": self.info.get("calibration", {}), "reference_power_w": self.info.get("ref_power_w")}


def _r(v, n=1):
    return None if v is None else round(float(v), n)
