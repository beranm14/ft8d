"""Leave-one-day-out backtest of the forecast models on a station database.

    python -m ft8d.forecast.backtest --db ft8d.db --grid JO70CB [--cty cty.dat] [--json out.json]

Each model is fitted on every day but one and asked about each band-hour of the day it has not
seen; the answers are compared with what was decoded."""

import argparse
import json
import math
import sys

import numpy as np

from ..cty import Cty
from ..geo import grid_to_latlon
from ..store import Store
from . import data
from .cells import N_CELLS
from .models import Blend, Climatology, Empirical, Mix, Physics


def auc(scores, labels):
    scores, labels = np.asarray(scores, float), np.asarray(labels, bool)
    pos, neg = scores[labels], scores[~labels]
    if len(pos) == 0 or len(neg) == 0:
        return None
    ranks = np.argsort(np.argsort(np.concatenate([pos, neg]))) + 1.0
    allv = np.concatenate([pos, neg])
    for v in np.unique(allv):
        m = allv == v
        if m.sum() > 1:
            ranks[m] = ranks[m].mean()
    return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def _corr(a, b):
    if len(a) < 3 or np.std(a) == 0 or np.std(b) == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def evaluate(samples, make_models, min_days=2):
    """{model name: metrics} from leave-one-day-out predictions."""
    days = sorted({s.day for s in samples})
    pred = {}
    for d in days:
        train = [s for s in samples if s.day != d]
        test = [s for s in samples if s.day == d]
        if len({s.day for s in train}) < min_days or not test:
            continue
        for m in make_models():
            m.fit(train)
            for s in test:
                pred.setdefault(m.name, []).append((s, m.predict(s.band, s.t, s.sfi, s.kp)))
    out = {}
    clim = {id(s): p.rate for s, p in pred.get("climatology", [])}
    obs_all = np.array([s.rate for s, _ in next(iter(pred.values()))]) if pred else np.array([])
    for name, rows in pred.items():
        obs = np.array([s.rate for s, _ in rows])
        est = np.array([p.rate or 0.0 for _, p in rows])
        mse = float(np.mean((obs - est) ** 2))
        base = float(np.mean((obs - np.array([clim.get(id(s), 0.0) for s, _ in rows])) ** 2)) if clim else None
        snr = [(s.snr_p50, p.snr_p50) for s, p in rows if s.snr_p50 is not None and p.snr_p50 is not None]
        dist = [(s.dist_max, p.dist_max) for s, p in rows if s.dist_max is not None and p.dist_max is not None]
        sc, lb = [], []
        for s, p in rows:
            if s.cells or s.stations:
                for c in range(N_CELLS):
                    sc.append(p.cells[c] or 0.0)
                    lb.append(s.cells.get(c, 0) > 0)
        out[name] = {
            "band_hours": len(rows), "days": len({s.day for s, _ in rows}),
            "rate_mae": float(np.mean(np.abs(obs - est))), "rate_rmse": math.sqrt(mse),
            "rate_corr": _corr(obs, est),
            "rate_skill_vs_climatology": None if not base else 1 - mse / base,
            "snr_median_mae_db": float(np.mean([abs(a - b) for a, b in snr])) if snr else None,
            "dist_max_mae_km": float(np.mean([abs(a - b) for a, b in dist])) if dist else None,
            "cell_auc": auc(sc, lb) if sc else None,
        }
    return out


def evaluate_unseen_band(samples, grid):
    """Fit on all bands but one, predict the one left out: how the physics-based models behave on a band
    the station never listened to. The yardstick is the other bands' average rate."""
    out = {}
    bands = sorted({s.band for s in samples})
    for held in bands:
        train = [s for s in samples if s.band != held]
        test = [s for s in samples if s.band == held]
        if not train or len(test) < 3:
            continue
        mean_rate = float(np.mean([s.rate for s in train]))
        obs = np.array([s.rate for s in test])
        models = {"other-bands mean": None, "physics": Physics(grid).fit(train), "blend": Blend(grid).fit(train)}
        for name, m in models.items():
            est = np.array([mean_rate if m is None else (m.predict(s.band, s.t, s.sfi, s.kp).rate or 0.0) for s in test])
            out.setdefault(name, []).append({"band": held, "corr": _corr(obs, est),
                                             "mae": float(np.mean(np.abs(obs - est))), "n": len(test)})
    return out


def default_models(grid=None):
    def make():
        ms = [Climatology(), Empirical()]
        if grid is not None:
            ms += [Physics(grid), Blend(grid), Mix([Empirical(shrink=0.0), Blend(grid)], k=4.0)]
        return ms
    return make


def fmt(res):
    cols = [("rate_mae", "MAE dec/h"), ("rate_corr", "corr"), ("rate_skill_vs_climatology", "skill"),
            ("snr_median_mae_db", "SNR MAE dB"), ("dist_max_mae_km", "dist MAE km"), ("cell_auc", "cell AUC")]
    lines = ["model        band-hours  " + "  ".join(f"{c[1]:>11}" for c in cols)]
    for name, r in res.items():
        vals = ["    -" if r[k] is None else f"{r[k]:.2f}" for k, _ in cols]
        lines.append(f"{name:<12} {r['band_hours']:>9}   " + "  ".join(f"{v:>11}" for v in vals))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ft8d.forecast.backtest")
    ap.add_argument("--db", required=True)
    ap.add_argument("--grid", required=True, help="station locator")
    ap.add_argument("--cty")
    ap.add_argument("--voacap", help="voacap.json lookup table (default: the packaged one if present)")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    st = Store(a.db)
    samples = data.attach_weather(
        data.load_samples(st.db, grid_to_latlon(a.grid), data.centroids_from_cty(Cty(a.cty))), st)
    grid = None
    try:
        from .physics import VoacapGrid
        grid = VoacapGrid.load(a.voacap)
    except (ImportError, OSError) as e:
        print(f"no VOACAP table: {e}", file=sys.stderr)
    res = evaluate(samples, default_models(grid))
    print(f"{len(samples)} band-hours, {len({s.day for s in samples})} days\n" + fmt(res))
    unseen = evaluate_unseen_band(samples, grid) if grid is not None else {}
    if unseen:
        print("\nunseen band (fitted on the other bands only):")
        for name, rows in unseen.items():
            print(f"  {name:<17}" + "  ".join(f"{r['band']}: corr {'-' if r['corr'] is None else format(r['corr'], '.2f')} MAE {r['mae']:.0f}" for r in rows))
    if a.json:
        with open(a.json, "w") as f:
            json.dump({"leave_one_day_out": res, "unseen_band": unseen}, f, indent=1)


if __name__ == "__main__":
    main()
