"""Replay the band checks of hop_mode = "best" from a decode history and compare the rule ft8d
uses ("stations not worked yet in 8 slots") with other rules.

    python -m ft8d.forecast.bandcheck --db copy.db [--json out.json]

A check is found where the station left a band after a long stay for a short burst of
consecutive slots on another band. At each check both bands have a fresh count: the last
`slots` decoded slots on the band it came from and the first `slots` on the band it checked.
The next check, about hop_minutes later, measures both bands again: that count is the band's
value for the interval (with --both-ends: the mean of the counts at both ends). A rule decides
from what was known at the first check and is scored by the value of the band it picked,
against an oracle that always picks the better one.

Counts: "stations" = distinct calls (every station counts as not worked yet, the export has
no QSO log), "new" = calls never decoded on that band on an earlier day."""

import argparse
import json
import statistics

from ..engine import choose_band
from ..store import Store

GAP_S = 60
LONG_SLOTS = 20
NEXT_MAX_S = 50 * 60


def segments(db, gap_s=600):
    """[(band, [(slot, {calls})...])]: runs of decoded slots on one band."""
    calls = {}
    for slot, band, call in db.execute("SELECT slot, band, from_call FROM decodes ORDER BY slot"):
        calls.setdefault((slot, band), set())
        if call:
            calls[(slot, band)].add(call)
    out = []
    prev = None
    for (slot, band), cs in sorted(calls.items()):
        if out and band == out[-1][0] and slot - prev <= gap_s:
            out[-1][1].append((slot, cs))
        else:
            out.append((band, [(slot, cs)]))
        prev = slot
    return out


def consecutive(window):
    """True if the decoded slots follow each other (both even and odd stations heard), False if
    they alternate (we transmit in between and hear only one half of the stations)."""
    return window[-1][0] - window[0][0] <= 15 * (len(window) + 1)


def find_checks(segs, slots=8):
    """[{"t", "home", "other", "calls": {band: set}, "consecutive": {band: bool}, "moved"}]: a long
    stay on `home` followed within a minute by a burst of at least `slots` slots on `other`."""
    out = []
    for i in range(1, len(segs)):
        (ba, a), (bb, b) = segs[i - 1], segs[i]
        if ba == bb or len(a) < LONG_SLOTS or len(b) < slots or b[0][0] - a[-1][0] > GAP_S:
            continue
        burst = b[:slots]
        if not consecutive(burst):
            continue
        out.append({"t": b[0][0], "home": ba, "other": bb,
                    "calls": {ba: set().union(*(c for _, c in a[-slots:])), bb: set().union(*(c for _, c in burst))},
                    "consecutive": {ba: consecutive(a[-slots:]), bb: True},
                    "moved": len(b) >= LONG_SLOTS})
    return out


def parity_ratio(segs, first, slots=8):
    """{"stations": r, "new": r}: distinct calls in `slots` consecutive decoded slots over those in
    `slots` alternating ones, averaged over the band-hours that have both kinds of window."""
    acc = {}
    for band, sl in segs:
        for i in range(0, len(sl) - slots + 1, slots):
            w = sl[i:i + slots]
            span = w[-1][0] - w[0][0]
            kind = "cons" if span == 15 * (slots - 1) else "alt" if span == 30 * (slots - 1) else None
            if kind is None:
                continue
            calls = set().union(*(c for _, c in w))
            day = w[0][0] // 86400
            k = acc.setdefault((band, w[0][0] // 3600), {})
            k.setdefault(kind, []).append((len(calls), sum(1 for x in calls if first.get((x, band), day) >= day)))
    out = {}
    for j, key in enumerate(("stations", "new")):
        r = []
        for v in acc.values():
            if "cons" in v and "alt" in v:
                alt = statistics.fmean(x[j] for x in v["alt"])
                if alt > 0:
                    r.append(statistics.fmean(x[j] for x in v["cons"]) / alt)
        out[key] = {"ratio": statistics.fmean(r) if r else 1.0, "band_hours": len(r)}
    return out


def first_heard(db):
    """{(call, band): first day it was decoded on that band}."""
    out = {}
    for call, band, slot in db.execute("SELECT from_call, band, MIN(slot) FROM decodes WHERE from_call IS NOT NULL"
                                       " GROUP BY from_call, band"):
        out[(call, band)] = slot // 86400
    return out


def score_checks(checks, first, ratio=None):
    """Adds raw counts ("stations", "new") and counts as if heard in consecutive slots ("fair")."""
    ratio = ratio or {}
    for c in checks:
        day = c["t"] // 86400
        c["raw"] = {"stations": {b: len(v) for b, v in c["calls"].items()},
                    "new": {b: sum(1 for x in v if first.get((x, b), day) >= day) for b, v in c["calls"].items()}}
        c["fair"] = {k: {b: v * (1.0 if c["consecutive"][b] else ratio.get(k, {}).get("ratio", 1.0))
                         for b, v in c["raw"][k].items()} for k in c["raw"]}
    return checks


def intervals(checks):
    """Pairs of consecutive checks between the same two bands, at most 50 minutes apart."""
    out = []
    for a, b in zip(checks, checks[1:]):
        if set(a["calls"]) == set(b["calls"]) and 0 < b["t"] - a["t"] <= NEXT_MAX_S:
            out.append((a, b))
    return out


def rule_current(c, key, ctx):
    return choose_band(c["raw"][key], c["home"])


def rule_fair(c, key, ctx):
    return choose_band(c["fair"][key], c["home"])


def rule_fair_higher(c, key, ctx):
    v = c["fair"][key]
    return max(v, key=lambda b: (v[b], b == c["home"]))


def rule_stay(c, key, ctx):
    return c["home"]


def rule_band(band):
    def r(c, key, ctx):
        return band if band in c["raw"][key] else c["home"]
    return r


def hour_means(checks, key, day):
    """{(band, hour): mean fair count} from the checks of days before `day`."""
    acc = {}
    for c in checks:
        if c["t"] // 86400 >= day:
            continue
        h = (c["t"] % 86400) // 3600
        for b, v in c["fair"][key].items():
            acc.setdefault((b, h), []).append(v)
    return {k: statistics.fmean(v) for k, v in acc.items()}


def rule_history(c, key, ctx):
    """The band that had more at this UTC hour on earlier days (no listening needed);
    the fair count where there is no history yet."""
    m = ctx["hour_means"](key, c["t"] // 86400)
    h = (c["t"] % 86400) // 3600
    est = {b: m.get((b, h)) for b in c["fair"][key]}
    if any(v is None for v in est.values()):
        return rule_fair(c, key, ctx)
    return max(est, key=lambda b: (est[b], b == c["home"]))


def rule_blend(c, key, ctx, w=0.5):
    """Half the fair count, half the history at this hour, then the current rule's margin."""
    m = ctx["hour_means"](key, c["t"] // 86400)
    h = (c["t"] % 86400) // 3600
    sc = {}
    for b, v in c["fair"][key].items():
        hist = m.get((b, h))
        sc[b] = v if hist is None else (1 - w) * v + w * hist
    return choose_band(sc, c["home"])


RULES = {
    "current (8 slots, margin)": rule_current,
    "fair count, margin": rule_fair,
    "fair count, no margin": rule_fair_higher,
    "history at this hour": rule_history,
    "fair count + history": rule_blend,
    "never move": rule_stay,
    "always 20m": rule_band("20m"),
    "always 40m": rule_band("40m"),
}


def evaluate(checks, rules=None, both_ends=False):
    """{objective: {rule: {...}}} for objective "stations" and "new"."""
    rules = rules or RULES
    pairs = intervals(checks)
    cache = {}

    def hm(key, day):
        if (key, day) not in cache:
            cache[(key, day)] = hour_means(checks, key, day)
        return cache[(key, day)]

    ctx = {"hour_means": hm}
    out = {"checks": len(checks), "intervals": len(pairs), "days": len({a["t"] // 86400 for a, _ in pairs})}
    for key in ("stations", "new"):
        res = {}
        def value(a, nb):
            fa, fb = a["fair"][key], nb["fair"][key]
            return {b: (fa[b] + fb[b]) / 2 if both_ends else fb[b] for b in fa}
        oracle = sum(max(value(a, nb).values()) for a, nb in pairs)
        per_day = {}
        for name, rule in rules.items():
            got = agree = moves = 0
            for a, nb in pairs:
                pick = rule(a, key, ctx)
                val = value(a, nb)
                got += val[pick]
                agree += val[pick] == max(val.values())
                moves += pick != a["home"]
                d = per_day.setdefault(a["t"] // 86400, {})
                d[name] = d.get(name, 0.0) + val[pick]
                if name == next(iter(rules)):
                    d["oracle"] = d.get("oracle", 0.0) + max(val.values())
            res[name] = {"total": round(got, 1), "share_of_oracle": round(got / oracle, 4) if oracle else None,
                         "per_interval": round(got / len(pairs), 2) if pairs else None,
                         "best_band_picked": round(agree / len(pairs), 3) if pairs else None,
                         "moves": moves}
        ref = next(iter(rules))
        for name in rules:
            res[name]["vs_first_90pct"] = bootstrap_diff(per_day, name, ref)
        res["oracle"] = {"total": round(oracle, 1), "share_of_oracle": 1.0,
                         "per_interval": round(oracle / len(pairs), 2) if pairs else None}
        out[key] = res
    out["persistence"] = persistence(pairs)
    return out


def bootstrap_diff(per_day, name, ref, n=2000, seed=1):
    """90 % interval of (share of oracle of `name`) - (share of `ref`), resampling whole days."""
    import random
    rnd = random.Random(seed)
    days = list(per_day)
    if len(days) < 3 or name == ref:
        return None
    out = []
    for _ in range(n):
        pick = [per_day[rnd.choice(days)] for _ in days]
        orc = sum(d["oracle"] for d in pick)
        if orc > 0:
            out.append((sum(d[name] for d in pick) - sum(d[ref] for d in pick)) / orc)
    out.sort()
    return [round(out[int(0.05 * len(out))], 4), round(out[int(0.95 * len(out)) - 1], 4)]


def persistence(pairs):
    """How often the band ahead at one check (fair counts) is still ahead at the next."""
    out = {}
    for key in ("stations", "new"):
        same = n = 0
        for a, b in pairs:
            va, vb = a["fair"][key], b["fair"][key]
            if len(set(va.values())) == 1 or len(set(vb.values())) == 1:
                continue
            n += 1
            same += max(va, key=va.get) == max(vb, key=vb.get)
        out[key] = {"pairs": n, "still_ahead": round(same / n, 3) if n else None}
    return out


def load(db):
    segs = segments(db)
    first = first_heard(db)
    ratio = parity_ratio(segs, first)
    return score_checks(find_checks(segs), first, ratio), ratio


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ft8d.forecast.bandcheck")
    ap.add_argument("--db", required=True)
    ap.add_argument("--both-ends", action="store_true", help="value a band by its counts at both checks")
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    checks, ratio = load(Store(a.db).db)
    res = evaluate(checks, both_ends=a.both_ends)
    res["parity_ratio"] = ratio
    moved = sum(c["moved"] for c in checks)
    print("8 consecutive slots hear {:.2f}x the stations of 8 alternating ones ({} band-hours), "
          "{:.2f}x the new ones".format(ratio["stations"]["ratio"], ratio["stations"]["band_hours"],
                                        ratio["new"]["ratio"]))
    print(f"{res['checks']} band checks found ({moved} moved), {res['intervals']} intervals between checks "
          f"on {res['days']} days")
    for key in ("stations", "new"):
        print(f"\n{key}: value of the picked band per interval ({'mean of its counts at both checks' if a.both_ends else 'its count at the next check'})")
        for name, r in res[key].items():
            ci = r.get("vs_first_90pct")
            extra = "" if name == "oracle" else (f"  best band {r['best_band_picked']:.0%}  moves {r['moves']:>2}"
                                                + (f"  vs first rule {ci[0]:+.1%}..{ci[1]:+.1%}" if ci else ""))
            print(f"  {name:<28}{r['per_interval']:>7}  {r['share_of_oracle']:.1%} of oracle{extra}")
    p = res["persistence"]
    print(f"\nband ahead at a check still ahead at the next: stations {p['stations']['still_ahead']} "
          f"({p['stations']['pairs']} pairs), new {p['new']['still_ahead']} ({p['new']['pairs']} pairs)")
    if a.json:
        with open(a.json, "w") as f:
            json.dump(res, f, indent=1)


if __name__ == "__main__":
    main()
