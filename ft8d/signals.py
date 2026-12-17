"""Signal history for the Signals tab: SNR histograms per band and hourly series."""

import statistics

SNR_MIN, SNR_MAX = -30, 30


def _where(t0, t1, band=None, conts=None, dmin=None, dmax=None):
    sql, args = ["slot >= ?", "slot < ?"], [int(t0), int(t1)]
    if band:
        sql.append("band = ?")
        args.append(band)
    if conts:
        known = [c for c in conts if c != "?"]
        parts = []
        if known:
            parts.append(f"cont IN ({','.join('?' * len(known))})")
            args += known
        if "?" in conts:
            parts.append("cont IS NULL")
        sql.append("(" + " OR ".join(parts) + ")")
    if dmin is not None:
        sql.append("dist_km >= ?")
        args.append(float(dmin))
    if dmax is not None:
        sql.append("dist_km <= ?")
        args.append(float(dmax))
    return " AND ".join(sql), args


def timeline(db):
    """Decodes per hour over the whole database, for the date brush."""
    return [{"hour": r[0], "decodes": r[1]} for r in db.execute(
        "SELECT (slot/3600)*3600 AS h, COUNT(*) FROM decodes GROUP BY h ORDER BY h")]


def signals(db, t0, t1, band=None, conts=None, dmin=None, dmax=None):
    where, args = _where(t0, t1, None, conts, dmin, dmax)
    hist = {}
    for b, snr, n in db.execute(
            f"SELECT band, MIN(MAX(snr, {SNR_MIN}), {SNR_MAX}) AS s, COUNT(*) FROM decodes"
            f" WHERE {where} AND snr IS NOT NULL GROUP BY band, s", args):
        h = hist.setdefault(b or "?", [0] * (SNR_MAX - SNR_MIN + 1))
        h[snr - SNR_MIN] += n
    where, args = _where(t0, t1, band, conts, dmin, dmax)
    per = {}
    for h, snr, dist, call in db.execute(
            f"SELECT (slot/3600)*3600, snr, dist_km, from_call FROM decodes WHERE {where}", args):
        p = per.setdefault(h, {"snr": [], "dist": None, "calls": set()})
        if snr is not None:
            p["snr"].append(snr)
        if dist is not None and (p["dist"] is None or dist > p["dist"]):
            p["dist"] = dist
        if call:
            p["calls"].add(call)
    txw, txa = "slot >= ? AND slot < ?", [int(t0), int(t1)]
    if band:
        txw += " AND band = ?"
        txa.append(band)
    tx = {r[0]: r[1:] for r in db.execute(
        f"SELECT (slot/3600)*3600 AS h, COUNT(*), AVG(power_w), MAX(power_w) FROM tx WHERE {txw}"
        " GROUP BY h", txa)}
    hourly = []
    for h in sorted(set(per) | set(tx)):
        p = per.get(h, {"snr": [], "dist": None, "calls": ()})
        n_tx, pw_avg, pw_max = tx.get(h, (0, None, None))
        hourly.append({
            "hour": h, "decodes": len(p["snr"]), "stations": len(p["calls"]),
            "snr_median": statistics.median(p["snr"]) if p["snr"] else None,
            "snr_best": max(p["snr"]) if p["snr"] else None,
            "dist_max": round(p["dist"]) if p["dist"] is not None else None,
            "tx": n_tx, "power_w": round(pw_avg, 1) if pw_avg is not None else None,
            "power_max_w": pw_max})
    where, args = _where(t0, t1, band, None, dmin, dmax)
    conts_seen = {r[0] or "?": r[1] for r in db.execute(
        f"SELECT cont, COUNT(*) FROM decodes WHERE {where} GROUP BY cont", args)}
    return {"from": int(t0), "to": int(t1), "snr_min": SNR_MIN, "snr_max": SNR_MAX,
            "hist": hist, "hourly": hourly, "conts": conts_seen}
