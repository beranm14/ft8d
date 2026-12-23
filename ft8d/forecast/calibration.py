"""The forecast against what was decoded, the way the station uses it: fitted only on the days
before the one it forecasts (rolling origin), next to the naive forecasts "same as yesterday",
"same hour last week" and "same as the last time we listened at that hour".

    python -m ft8d.forecast.calibration --db copy.db --grid JO70CB --cty cty.dat --json out.json

The comparison runs on the band-hours every model can answer, and is broken down per band,
UTC hour, compass sector and distance ring."""

import argparse
import json
import math
import sys

import numpy as np

from ..cty import Cty
from ..geo import grid_to_latlon
from ..store import Store
from . import data
from .backtest import auc
from .cells import N_CELLS, RINGS_KM, SECTORS
from .models import Prediction

DAY = 86400


class Persistence:
    """Repeat an earlier observation of the same band and UTC hour: `lag` days back exactly, or with
    lag=None the most recent earlier day that has one."""

    def __init__(self, name, lag=None, tolerance=0):
        self.name = name
        self.lag = lag
        self.tol = tolerance

    def fit(self, samples):
        self.obs = {(s.band, s.day, s.hour): s for s in samples}
        self.days = sorted({s.day for s in samples})
        return self

    def _find(self, band, day, hour):
        if self.lag is None:
            for d in reversed(self.days):
                if d < day and (band, d, hour) in self.obs:
                    return self.obs[(band, d, hour)]
            return None
        for k in sorted(range(-self.tol, self.tol + 1), key=abs):
            s = self.obs.get((band, day - self.lag + k, hour))
            if s is not None:
                return s
        return None

    def predict(self, band, t, sfi=None, kp=None):
        s = self._find(band, t // DAY, (t % DAY) // 3600)
        if s is None:
            return None
        return Prediction(s.rate, s.snr_p10, s.snr_p50, s.snr_p90, s.dist_max,
                          [s.cells.get(c, 0) / s.exposure for c in range(N_CELLS)])


def baselines():
    return [Persistence("yesterday", 1), Persistence("last week", 7, tolerance=1), Persistence("last seen")]


def rolling(samples, make_models, min_train_days=3):
    """[(sample, {model name: Prediction or None})] for every sample whose day has at least
    `min_train_days` earlier days with data; each model sees only the earlier days."""
    days = sorted({s.day for s in samples})
    out = []
    for i, d in enumerate(days):
        if i < min_train_days:
            continue
        train = [s for s in samples if s.day < d]
        test = [s for s in samples if s.day == d]
        models = [m.fit(train) for m in make_models()]
        for s in test:
            out.append((s, {m.name: m.predict(s.band, s.t, s.sfi, s.kp) for m in models}))
    return out


def _corr(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    if len(a) < 3 or a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def _log2ratio(est, obs, floor=10.0):
    return np.log2((np.asarray(est, float) + floor) / (np.asarray(obs, float) + floor))


def cell_matrix(rows, name):
    """Observed and predicted decodes per hour, one row per band-hour, one column per cell."""
    obs = np.array([[s.cells.get(c, 0) / s.exposure for c in range(N_CELLS)] for s, _ in rows])
    est = np.array([[(p[name].cells[c] or 0.0) for c in range(N_CELLS)] for _, p in rows])
    return obs, est


def scores(rows, name, ref="climatology"):
    """Metrics of one model over rows [(sample, predictions)]."""
    obs = np.array([s.rate for s, _ in rows])
    est = np.array([p[name].rate or 0.0 for _, p in rows])
    out = {"band_hours": len(rows), "days": len({s.day for s, _ in rows}),
           "rate_mae": float(np.mean(np.abs(est - obs))),
           "rate_factor": float(2 ** np.mean(np.abs(_log2ratio(est, obs)))),
           "rate_bias": float(2 ** np.mean(_log2ratio(est, obs))),
           "rate_corr": _corr(obs, est)}
    if ref and all(p.get(ref) is not None for _, p in rows):
        base = np.array([p[ref].rate or 0.0 for _, p in rows])
        mse_ref = float(np.mean((base - obs) ** 2))
        out["skill_vs_" + ref.replace(" ", "_")] = None if mse_ref == 0 else 1 - float(np.mean((est - obs) ** 2)) / mse_ref
    snr = [(s.snr_p50, p[name].snr_p50) for s, p in rows if s.snr_p50 is not None and p[name].snr_p50 is not None]
    out["snr_median_mae_db"] = float(np.mean([abs(a - b) for a, b in snr])) if snr else None
    co, ce = cell_matrix(rows, name)
    out["cell_auc"] = auc(ce.ravel(), co.ravel() > 0)
    tvd = []
    for o, e in zip(co, ce):
        if o.sum() > 0 and e.sum() > 0:
            tvd.append(0.5 * np.abs(o / o.sum() - e / e.sum()).sum())
    out["cell_share_error"] = float(np.mean(tvd)) if tvd else None
    return out


def breakdown(rows, name):
    """Observed and predicted decodes summed over the rows, per sector, ring, hour and band,
    with the ratio predicted / observed."""
    co, ce = cell_matrix(rows, name)
    w = np.array([s.exposure for s, _ in rows])[:, None]
    co, ce = co * w, ce * w
    sec = {SECTORS[k]: (float(co[:, k::8].sum()), float(ce[:, k::8].sum())) for k in range(8)}
    ring = {RINGS_KM[r]: (float(co[:, r * 8:(r + 1) * 8].sum()), float(ce[:, r * 8:(r + 1) * 8].sum()))
            for r in range(len(RINGS_KM))}
    hour, band = {}, {}
    for (s, p), o, e in zip(rows, co, ce):
        for key, d in ((s.hour, hour), (s.band, band)):
            a = d.setdefault(key, [0.0, 0.0, 0.0, 0.0, 0])
            a[0] += s.decodes
            a[1] += (p[name].rate or 0.0) * s.exposure
            a[2] += o.sum()
            a[3] += e.sum()
            a[4] += 1

    def fmt(d):
        return {str(k): {"observed": round(o), "predicted": round(e), "ratio": None if o <= 0 else round(e / o, 3)}
                for k, (o, e) in d.items()}

    def fmt_hb(d):
        return {str(k): {"band_hours": v[4], "observed": round(v[0]), "predicted": round(v[1]),
                         "ratio": None if v[0] <= 0 else round(v[1] / v[0], 3)} for k, v in sorted(d.items())}
    return {"sector": fmt(sec), "ring_km": fmt(ring), "hour": fmt_hb(hour), "band": fmt_hb(band)}


def common(rows, names):
    return [(s, p) for s, p in rows if all(p.get(n) is not None for n in names)]


def report(rows, names, ref="climatology"):
    """{"common": {...}, "own": {...}, "by_band": {...}, "breakdown": {...}}."""
    both = common(rows, names)
    out = {"common_band_hours": len(both), "common": {}, "own": {}, "by_band": {}, "breakdown": {}}
    for n in names:
        if both:
            out["common"][n] = scores(both, n, ref)
        own = common(rows, [n, ref])
        if own:
            out["own"][n] = scores(own, n, ref)
            out["breakdown"][n] = breakdown(own, n)
        for b in sorted({s.band for s, _ in rows}):
            rb = [(s, p) for s, p in own if s.band == b]
            if rb:
                out["by_band"].setdefault(b, {})[n] = scores(rb, n, ref)
    return out


def load(db_path, grid, cty_path=None):
    st = Store(db_path)
    cents = data.centroids_from_cty(Cty(cty_path)) if cty_path else {}
    return data.attach_weather(data.load_samples(st.db, grid_to_latlon(grid), cents), st)


def model_factory(grid=None, extra=()):
    from .models import Blend, Climatology, Empirical, Mix, Physics

    def make():
        ms = [Climatology(), Empirical()]
        if grid is not None:
            ms += [Physics(grid), Blend(grid), Mix([Empirical(shrink=0.0), Blend(grid)], k=4.0)]
        ms += [f(grid) for f in extra]
        return ms + baselines()
    return make


def fmt_table(res):
    cols = [("rate_mae", "MAE dec/h", "{:.0f}"), ("rate_factor", "x off", "{:.2f}"), ("rate_bias", "bias", "{:.2f}"),
            ("rate_corr", "corr", "{:.2f}"), ("skill_vs_climatology", "skill", "{:.2f}"),
            ("snr_median_mae_db", "SNR MAE", "{:.1f}"), ("cell_auc", "cell AUC", "{:.3f}"),
            ("cell_share_error", "share err", "{:.3f}")]
    lines = [f"{'model':<13}{'n':>4}  " + "  ".join(f"{c[1]:>9}" for c in cols)]
    for name, r in res.items():
        vals = ["-" if r.get(k) is None else f.format(r[k]) for k, _, f in cols]
        lines.append(f"{name:<13}{r['band_hours']:>4}  " + "  ".join(f"{v:>9}" for v in vals))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ft8d.forecast.calibration")
    ap.add_argument("--db", required=True)
    ap.add_argument("--grid", required=True)
    ap.add_argument("--cty")
    ap.add_argument("--voacap")
    ap.add_argument("--min-train-days", type=int, default=3)
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    samples = load(a.db, a.grid, a.cty)
    grid = None
    try:
        from .physics import VoacapGrid
        grid = VoacapGrid.load(a.voacap)
    except (ImportError, OSError) as e:
        print(f"no VOACAP table: {e}", file=sys.stderr)
    make = model_factory(grid)
    names = [m.name for m in make()]
    rows = rolling(samples, make, a.min_train_days)
    res = report(rows, names)
    print(f"{len(samples)} band-hours on {len({s.day for s in samples})} days; {len(rows)} forecast "
          f"(rolling origin), {res['common_band_hours']} answered by every model\n")
    print("Common band-hours:\n" + fmt_table(res["common"]))
    print("\nEach model on the band-hours it can answer:\n" + fmt_table(res["own"]))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(res, f, indent=1)


if __name__ == "__main__":
    main()
