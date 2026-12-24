"""Charts for docs/forecast-calibration.md from a station database (needs matplotlib).

    python docs/calibration/make_charts.py --db copy.db --cty cty.dat --out docs/calibration
"""

import argparse
import json
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from ft8d.forecast import bandcheck, calibration as C
from ft8d.forecast.cells import RINGS_KM, SECTORS
from ft8d.forecast.physics import VoacapGrid
from ft8d.store import Store

BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
GRAY, TEXT, TEXT2, GRID = "#b8b8b8", "#191919", "#666666", "#e6e6e6"
HELD_OUT = "2026-12-15"

plt.rcParams.update({"font.size": 10, "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2,
                     "ytick.color": TEXT2, "axes.titlesize": 11, "axes.titleweight": "bold",
                     "axes.titlecolor": TEXT, "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6, "figure.dpi": 110})


def save(fig, out, name):
    fig.savefig(os.path.join(out, name), bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print("wrote", name)


def hourly_profile(rows, out):
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.6), sharey=True)
    for ax, band in zip(axes, ("20m", "40m")):
        rb = [(s, p) for s, p in rows if s.band == band]
        hrs = sorted({s.hour for s, _ in rb})
        ax.scatter([s.hour for s, _ in rb], [s.rate for s, _ in rb], s=22, color=GRAY, zorder=2,
                   label="observed, one dot per day", edgecolor="white", linewidth=0.8)
        for name, col, lab in (("mix", BLUE, "forecast now used (mix)"),
                               ("calibrated", ORANGE, "calibrated (today's level)")):
            m = [np.mean([p[name].rate for s, p in rb if s.hour == h]) for h in hrs]
            ax.plot(hrs, m, color=col, lw=2, marker="o", ms=4, label=lab, zorder=3)
        ax.set_title(f"{band}: decodes per hour of listening")
        ax.set_xlabel("hour (UTC)")
        ax.set_xticks(range(6, 21, 2))
    axes[0].set_ylabel("decodes / h")
    axes[0].set_ylim(bottom=0)
    axes[1].legend(frameon=False, loc="lower center", fontsize=8.5)
    fig.suptitle("Forecast (hour ahead, fitted only on earlier data) against what was decoded, 6–23 Dec",
                 color=TEXT2, fontsize=9.5, y=1.02)
    save(fig, out, "fig1-hourly-forecast-vs-observed.png")


def scatter(rows, out):
    held = [(s, p) for s, p in rows if s.day >= C._day(HELD_OUT) and p.get("last hour") is not None]
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.5), sharex=True, sharey=True)
    hi = max(max(s.rate for s, _ in held), max(p[n].rate for _, p in held for n in ("mix", "calibrated")))
    for ax, (name, title, col) in zip(axes, (("mix", "mix (used now)", BLUE),
                                             ("calibrated", "calibrated (new)", ORANGE),
                                             ("last hour", "same as last hour", GRAY))):
        o = np.array([s.rate for s, _ in held])
        e = np.array([p[name].rate for _, p in held])
        ax.plot([0, hi * 1.05], [0, hi * 1.05], color=TEXT2, lw=0.8, ls="--")
        ax.scatter(e, o, s=26, color=col, edgecolor="white", linewidth=1, zorder=3)
        ax.set_title(title, loc="left")
        ax.text(0.04, 0.93, f"error {np.mean(np.abs(e - o)):.0f}/h\nr = {C._corr(o, e):.2f}", transform=ax.transAxes,
                va="top", fontsize=8.5, color=TEXT)
        ax.set_xlabel("forecast, decodes/h")
        ax.set_xlim(2000, hi * 1.05)
        ax.set_ylim(2000, hi * 1.05)
    axes[0].set_ylabel("decoded, decodes/h")
    fig.suptitle(f"Hour ahead on held-out days 15–23 Dec: the {len(held)} band-hours that follow another hour "
                 "on the same band", color=TEXT2, fontsize=9.5, y=1.02)
    save(fig, out, "fig1b-hour-ahead-scatter.png")


def skill_bars(res, out, title, name):
    order = ["climatology", "physics", "blend", "empirical", "mix", "calibrated", "yesterday", "last week",
             "last seen", "last hour"]
    label = {"climatology": "band average", "physics": "VOACAP alone", "blend": "VOACAP calibrated",
             "empirical": "own history", "mix": "mix (used now)", "calibrated": "calibrated (new)",
             "yesterday": "same as yesterday", "last week": "same hour last week",
             "last seen": "same as last time", "last hour": "same as last hour"}
    rs = [(k, res["own"][k]) for k in order if k in res["own"]]
    fig, ax = plt.subplots(figsize=(7.2, 0.36 * len(rs) + 0.9))
    y = np.arange(len(rs))[::-1]
    vals = [r["rate_mae"] for _, r in rs]
    cols = [ORANGE if k == "calibrated" else BLUE if k == "mix" else GRAY for k, _ in rs]
    ax.barh(y, vals, color=cols, height=0.62, edgecolor="white", linewidth=2)
    for yy, (k, r), v in zip(y, rs, vals):
        ax.text(v + 15, yy, f"{v:.0f}   (n={r['band_hours']})", va="center", fontsize=8.5, color=TEXT)
    ax.set_yticks(y, [label[k] for k, _ in rs])
    ax.set_xlabel("mean absolute error, decodes per hour (lower is better)")
    ax.grid(axis="y", visible=False)
    ax.set_xlim(0, max(vals) * 1.25)
    ax.set_title(title, loc="left")
    save(fig, out, name)


def direction_distance(res, out):
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.4))
    cmap = matplotlib.colors.LinearSegmentedColormap.from_list("div", ["#1757ac", "#84b9f3", "#efefef",
                                                                       "#f39b9b", "#c42a2b"])
    for ax, (name, title) in zip(axes, (("physics", "VOACAP alone"), ("mix", "mix (used now)"))):
        b = res["breakdown"][name]
        rings = [str(r) for r in RINGS_KM]
        sec = {k: v["ratio"] for k, v in b["sector"].items()}
        ring = {k: v["ratio"] for k, v in b["ring_km"].items()}
        vals_r = [np.log2(ring[r]) if ring.get(r) else np.nan for r in rings]
        vals_s = [np.log2(sec[s]) if sec.get(s) else np.nan for s in SECTORS]
        x1 = np.arange(len(rings))
        x2 = np.arange(len(SECTORS)) + len(rings) + 1
        for xs, vs in ((x1, vals_r), (x2, vals_s)):
            ax.bar(xs, vs, color=[cmap(0.5 + max(-0.5, min(0.5, v / 6))) for v in vs], width=0.75,
                   edgecolor="white", linewidth=1.5)
        for xs, vs in ((x1, vals_r), (x2, vals_s)):
            for x, v in zip(xs, vs):
                ax.text(x, v + (0.12 if v >= 0 else -0.12), f"{2 ** v:.1f}×" if abs(v) >= 0.3 else "",
                        ha="center", va="bottom" if v >= 0 else "top", fontsize=7, color=TEXT)
        ax.axhline(0, color=TEXT2, lw=0.8)
        ax.set_xticks(list(x1) + list(x2), [f"{int(r) / 1000:g}k" if int(r) >= 1000 else r for r in rings] + SECTORS,
                      fontsize=8)
        ax.set_ylim(-3, 6)
        ax.set_yticks([-2, 0, 2, 4, 6], ["¼×", "1×", "4×", "16×", "64×"])
        ax.set_title(title, loc="left")
        ax.text(np.mean(x1), -2.8, "distance ring (km)", ha="center", fontsize=8, color=TEXT2)
        ax.text(np.mean(x2), -2.8, "compass sector", ha="center", fontsize=8, color=TEXT2)
        ax.grid(axis="x", visible=False)
    axes[0].set_ylabel("forecast ÷ decoded")
    fig.suptitle("Where the decodes come from: forecast total over decoded total, per distance and direction "
                 "(1× = right)", color=TEXT2, fontsize=9.5, y=1.02)
    save(fig, out, "fig3-direction-distance-bias.png")


def dx_timing(rows, out):
    groups = [("<1000", [0, 1]), ("1000–2000", [2]), ("2000–4000", [3]), ("4000–10000", [4, 5]),
              (">10000", [6, 7])]
    models = [("physics", "VOACAP alone", GRAY), ("blend", "VOACAP calibrated", AQUA),
              ("mix", "mix (used now)", BLUE), ("calibrated", "calibrated (new)", ORANGE)]
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.4), sharey=True)
    for ax, band in zip(axes, ("20m", "40m")):
        rb = [(s, p) for s, p in rows if s.band == band]
        for j, (name, lab, col) in enumerate(models):
            o, e = C.cell_matrix(rb, name)
            cs = []
            for _, rg in groups:
                cols = [r * 8 + k for r in rg for k in range(8)]
                cs.append(C._corr(np.log1p(o[:, cols].sum(1)), np.log1p(e[:, cols].sum(1))) or 0.0)
            ax.plot(np.arange(len(groups)) + (j - 1.5) * 0.08, cs, marker="o", ms=7, lw=0 if False else 1.5,
                    color=col, label=lab, markeredgecolor="white", markeredgewidth=1.5)
        ax.axhline(0, color=TEXT2, lw=0.8)
        ax.set_xticks(range(len(groups)), [g for g, _ in groups], fontsize=8)
        ax.set_xlabel("distance (km)")
        ax.set_title(f"{band}: does it know when each distance opens?", loc="left")
    axes[0].set_ylabel("correlation over band-hours")
    axes[0].set_ylim(-0.4, 1.0)
    axes[1].legend(frameon=False, fontsize=8, loc="lower left")
    fig.suptitle("Hour ahead, 6–23 Dec: correlation of forecast and decoded per distance band (1 = perfect timing)",
                 color=TEXT2, fontsize=9.5, y=1.02)
    save(fig, out, "fig4-distance-timing.png")


def band_rules(res, out):
    label = {"current (8 slots, margin)": "current rule", "fair count, margin": "fair count, margin",
             "fair count, no margin": "fair count, no margin", "history at this hour": "history at this hour",
             "fair count + history": "fair count + history", "never move": "never move",
             "always 20m": "always 20 m", "always 40m": "always 40 m"}
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.4), sharey=True)
    for ax, key, title in zip(axes, ("stations", "new"), ("stations heard", "stations never heard on the band before")):
        rs = [(k, v) for k, v in res[key].items() if k != "oracle"]
        y = np.arange(len(rs))[::-1]
        vals = [100 * v["share_of_oracle"] for _, v in rs]
        cols = [BLUE if k.startswith("current") else GRAY for k, _ in rs]
        ax.scatter(vals, y, s=70, color=cols, edgecolor="white", linewidth=1.5, zorder=3)
        for yy, v in zip(y, vals):
            ax.text(v + 0.7, yy, f"{v:.1f} %", va="center", fontsize=8.5, color=TEXT)
        ax.set_yticks(y, [label[k] for k, _ in rs])
        ax.set_xlim(70, 100)
        ax.set_xlabel("% of what always picking the better band would find")
        ax.set_title(title, loc="left")
        ax.grid(axis="y", visible=False)
    fig.suptitle(f"Band checks replayed: {res['intervals']} half-hour intervals on {res['days']} days",
                 color=TEXT2, fontsize=9.5, y=1.02)
    save(fig, out, "fig5-band-choice-rules.png")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--cty")
    ap.add_argument("--grid", default="JO70CB")
    ap.add_argument("--out", required=True)
    ap.add_argument("--json-out")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    g = VoacapGrid.load()
    samples = C.load(a.db, a.grid, a.cty, exposure="rx")
    lo = C._day(HELD_OUT)
    allres = {}
    for origin in ("day", "hour"):
        make = C.model_factory(g, origin)
        names = [m.name for m in make()]
        rows = C.rolling(samples, make, origin=origin, weather=C.known_weather(a.db))
        held = [(s, p) for s, p in rows if s.day >= lo]
        res = C.report(held, names, [m.name for m in C.baselines(origin)])
        allres[origin] = res
        if origin == "hour":
            hourly_profile(rows, a.out)
            scatter(rows, a.out)
            dx_timing(rows, a.out)
            skill_bars(res, a.out, "Hour ahead (refit every hour), held-out days 15–23 Dec", "fig2b-error-hour-ahead.png")
        else:
            skill_bars(res, a.out, "Day ahead (fitted at midnight), held-out days 15–23 Dec", "fig2a-error-day-ahead.png")
    bridge = C.load(a.db, a.grid, a.cty, exposure="bridge")
    rows = C.rolling(bridge, C.model_factory(g, "day"), origin="day", weather=C.known_weather(a.db))
    allres["day_bridge_all"] = C.report(rows, [m.name for m in C.model_factory(g, "day")()])
    direction_distance(allres["day_bridge_all"], a.out)
    checks, ratio = bandcheck.load(Store(a.db).db)
    bres = bandcheck.evaluate(checks)
    bres["parity_ratio"] = ratio
    band_rules(bres, a.out)
    if a.json_out:
        with open(a.json_out, "w") as f:
            json.dump({"forecast": allres, "bandcheck": bres}, f, indent=1)


if __name__ == "__main__":
    main()
