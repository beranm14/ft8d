"""ADIF 3: export our QSOs, and parse other loggers' files for worked-before."""

import calendar
import re
import time

from . import __version__
from .bands import band_of
from .geo import distance_km, grid_to_latlon, is_grid

TAG_RE = re.compile(r"<([A-Za-z0-9_]+)(?::(\d+)(?::[A-Za-z])?)?>")


def _field(name, value):
    if value is None or value == "":
        return ""
    v = str(value)
    return f"<{name}:{len(v.encode())}>{v} "


def qso_record(q):
    on = time.gmtime(q["start"])
    off = time.gmtime(q["end"])
    rec = "".join([
        _field("CALL", q["call"]),
        _field("GRIDSQUARE", q.get("grid")),
        _field("MODE", q.get("mode", "FT8")),
        _field("RST_SENT", q.get("rst_sent")),
        _field("RST_RCVD", q.get("rst_rcvd")),
        _field("QSO_DATE", time.strftime("%Y%m%d", on)),
        _field("TIME_ON", time.strftime("%H%M%S", on)),
        _field("QSO_DATE_OFF", time.strftime("%Y%m%d", off)),
        _field("TIME_OFF", time.strftime("%H%M%S", off)),
        _field("BAND", q.get("band")),
        _field("FREQ", f"{q['freq'] / 1e6:.6f}" if q.get("freq") else None),
        _field("STATION_CALLSIGN", q.get("my_call")),
        _field("MY_GRIDSQUARE", q.get("my_grid")),
        _field("COMMENT", q.get("comment")),
        qsl_fields(q.get("qsl")),
    ])
    return rec + "<EOR>\n"


def qsl_fields(cards):
    """QSL_RCVD and friends for a QSO's confirmations (store.qsos() gives them as q["qsl"])."""
    if not cards:
        return ""
    out = ""
    paper = [c for c in cards if (c.get("via") or "") not in ("eQSL", "LoTW")]
    for c, flag, date in ((next((c for c in cards if c.get("via") == "eQSL"), None), "EQSL_QSL_RCVD", "EQSL_QSLRDATE"),
                          (next((c for c in cards if c.get("via") == "LoTW"), None), "LOTW_QSL_RCVD", "LOTW_QSLRDATE")):
        if c:
            out += _field(flag, "Y") + _field(date, c.get("rcvd"))
    if paper:
        out += (_field("QSL_RCVD", "Y") + _field("QSLRDATE", paper[0].get("rcvd")) +
                _field("QSL_RCVD_VIA", "E") + _field("QSLMSG", paper[0].get("via")))
    return out


VIA_CODES = {"B": "bureau", "D": "direct", "E": "e-mail", "M": "manager"}


def to_qsl(rec, assume_confirmed=False):
    """One parsed record -> a confirmation row for Store.add_qsls, or None if the record
    does not say a QSL was received (QSL_RCVD, EQSL_QSL_RCVD or LOTW_QSL_RCVD = Y).
    `assume_confirmed` takes every record as one, e.g. an eQSL inbox download."""
    call = (rec.get("CALL") or "").upper().strip()
    start = _ts(rec.get("QSO_DATE"), rec.get("TIME_ON"))
    if not call or start is None:
        return None
    y = lambda k: (rec.get(k) or "").upper() == "Y"
    if y("LOTW_QSL_RCVD"):
        via, date = "LoTW", rec.get("LOTW_QSLRDATE")
    elif y("EQSL_QSL_RCVD"):
        via, date = "eQSL", rec.get("EQSL_QSLRDATE")
    elif y("QSL_RCVD") or assume_confirmed:
        via = rec.get("QSLMSG") if rec.get("QSL_RCVD_VIA", "").upper() == "E" and rec.get("QSLMSG") else None
        via = via or VIA_CODES.get((rec.get("QSL_RCVD_VIA") or "").upper()) or (
            "eQSL" if assume_confirmed else "QSL")
        date = rec.get("QSLRDATE")
    else:
        return None
    freq = None
    try:
        freq = int(round(float(rec["FREQ"]) * 1e6)) if rec.get("FREQ") else None
    except ValueError:
        pass
    band = (rec.get("BAND") or "").lower() or (band_of(freq) if freq else None)
    mode = (rec.get("MODE") or "").upper()
    if mode == "MFSK" and rec.get("SUBMODE"):
        mode = rec["SUBMODE"].upper()
    return {"call": call, "band": band, "mode": mode or None, "start": start, "via": via,
            "rcvd": (date or "")[:8] or None, "card": card_name(rec.get("APP_HAMQSL_CARD"))}


CARD_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")


def card_name(name):
    """A safe file name for a QSL card image, or None: no folders, only [A-Za-z0-9._-]."""
    base = re.sub(r"[^A-Za-z0-9._-]", "_", (name or "").replace("\\", "/").rsplit("/", 1)[-1])
    return base if base.lower().endswith(CARD_EXT) and not base.startswith(".") else None


def looks_like_eqsl_inbox(text):
    head = text[:400].lower()
    return "eqsl" in head and "inbox" in head


def header():
    return (f"ft8d ADIF export\n<ADIF_VER:5>3.1.4 <PROGRAMID:4>ft8d "
            f"<PROGRAMVERSION:{len(__version__)}>{__version__} <EOH>\n")


def export(qsos):
    return header() + "".join(qso_record(q) for q in qsos)


def parse(text):
    """All records in an ADI file, as dicts with upper-case field names."""
    i = 0
    eoh = re.search(r"<eoh>", text, re.I)
    eor = re.search(r"<eor>", text, re.I)
    if eoh and (not eor or eoh.start() < eor.start()):
        i = eoh.end()
    recs, cur = [], {}
    while True:
        m = TAG_RE.search(text, i)
        if not m:
            break
        name = m.group(1).upper()
        if name == "EOR":
            if cur:
                recs.append(cur)
            cur = {}
            i = m.end()
            continue
        n = int(m.group(2) or 0)
        cur[name] = text[m.end():m.end() + n].strip()
        i = m.end() + n
    return recs


def _ts(date, hhmmss):
    if not date or len(date) < 8:
        return None
    t = (hhmmss or "0000").strip().ljust(6, "0")[:6]
    try:
        return calendar.timegm(time.strptime(date[:8] + t, "%Y%m%d%H%M%S"))
    except ValueError:
        return None


def to_qso(rec, cty, my_ll=None):
    """One parsed record -> a row for the qsos table, or None if it lacks a call or a date."""
    call = (rec.get("CALL") or "").upper().strip()
    start = _ts(rec.get("QSO_DATE"), rec.get("TIME_ON"))
    if not call or start is None:
        return None
    freq = None
    try:
        freq = int(round(float(rec["FREQ"]) * 1e6)) if rec.get("FREQ") else None
    except ValueError:
        pass
    band = (rec.get("BAND") or "").lower() or (band_of(freq) if freq else None)
    mode = (rec.get("MODE") or "").upper()
    if mode == "MFSK" and rec.get("SUBMODE"):
        mode = rec["SUBMODE"].upper()
    end = _ts(rec.get("QSO_DATE_OFF") or rec.get("QSO_DATE"), rec.get("TIME_OFF")) or start
    grid = (rec.get("GRIDSQUARE") or "").upper()[:6]
    grid = grid if is_grid(grid) else None
    ent = cty.lookup(call)
    ll = grid_to_latlon(grid) if grid else None
    return {
        "start": start, "end": max(end, start), "call": call, "grid": grid, "band": band,
        "freq": freq, "mode": mode or None, "rst_sent": rec.get("RST_SENT") or None,
        "rst_rcvd": rec.get("RST_RCVD") or None,
        "my_call": (rec.get("STATION_CALLSIGN") or rec.get("OPERATOR") or "").upper() or None,
        "my_grid": (rec.get("MY_GRIDSQUARE") or "").upper() or None,
        "country": ent.name if ent else None, "prefix": ent.prefix if ent else None,
        "cont": ent.cont if ent else None,
        "dist_km": round(distance_km(my_ll, ll)) if ll and my_ll else None,
        "role": None, "auto": 0, "comment": rec.get("COMMENT") or None,
    }
