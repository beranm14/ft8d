"""SQLite storage: every decode, every QSO, every transmission, and an activity log."""

import json
import sqlite3
import time

from .bands import FT8_DIAL

SCHEMA = """
CREATE TABLE IF NOT EXISTS decodes (
  id INTEGER PRIMARY KEY, slot INTEGER NOT NULL, band TEXT, dial INTEGER,
  freq INTEGER, snr INTEGER, dt REAL, text TEXT, ap TEXT, kind TEXT,
  to_call TEXT, from_call TEXT, grid TEXT, country TEXT, prefix TEXT,
  cont TEXT, dist_km REAL);
CREATE INDEX IF NOT EXISTS decodes_slot ON decodes(slot);
CREATE INDEX IF NOT EXISTS decodes_from ON decodes(from_call);
CREATE TABLE IF NOT EXISTS qsos (
  id INTEGER PRIMARY KEY, start INTEGER, end INTEGER, call TEXT, grid TEXT,
  band TEXT, freq INTEGER, mode TEXT, rst_sent TEXT, rst_rcvd TEXT,
  my_call TEXT, my_grid TEXT, country TEXT, prefix TEXT, cont TEXT,
  dist_km REAL, role TEXT, auto INTEGER, comment TEXT);
CREATE INDEX IF NOT EXISTS qsos_start ON qsos(start);
CREATE INDEX IF NOT EXISTS qsos_call ON qsos(call);
CREATE TABLE IF NOT EXISTS tx (
  id INTEGER PRIMARY KEY, slot INTEGER, band TEXT, dial INTEGER, freq INTEGER,
  text TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, ts REAL, level TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS calls (
  call TEXT PRIMARY KEY, grid TEXT, last_seen INTEGER);
CREATE TABLE IF NOT EXISTS settings (
  k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS spacewx (
  kind TEXT NOT NULL, time INTEGER NOT NULL, value REAL NOT NULL, source TEXT NOT NULL,
  fetched INTEGER, PRIMARY KEY (kind, time, source));
CREATE TABLE IF NOT EXISTS qsls (
  id INTEGER PRIMARY KEY, call TEXT, band TEXT, mode TEXT, start INTEGER,
  via TEXT, rcvd TEXT, source TEXT, qso_id INTEGER);
CREATE INDEX IF NOT EXISTS qsls_qso ON qsls(qso_id);
"""
WX_KINDS = ("kp", "sfi", "muf", "fof2", "ssn")

QSL_WINDOW_S = 20 * 60


def base_call(call):
    """The home call of a portable call: OK3MB/P -> OK3MB, F/OK3MB -> OK3MB."""
    parts = (call or "").upper().strip().split("/")
    return max(parts, key=len) if len(parts) > 1 else parts[0]


BAND_ORDER = "CASE band " + " ".join(f"WHEN '{b}' THEN {i}" for i, b in enumerate(FT8_DIAL)) + " END"
QSO_SORTS = {
    "time": "start DESC",
    "time_asc": "start ASC",
    "dist": "dist_km IS NULL, dist_km DESC, start DESC",
    "dist_asc": "dist_km IS NULL, dist_km ASC, start DESC",
    "call": "call ASC, start DESC",
    "country": "country IS NULL, country ASC, call ASC",
    "band": f"{BAND_ORDER} IS NULL, {BAND_ORDER}, start DESC",
    "qsl": "id IN (SELECT qso_id FROM qsls WHERE qso_id IS NOT NULL) DESC, start DESC",
    "report": ("rst_rcvd IS NULL OR rst_rcvd = '' OR COALESCE(mode, 'FT8') NOT IN ('FT8', 'FT4'), "
               "CAST(rst_rcvd AS INTEGER) DESC, start DESC"),
}


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(qsos)")}
        if "source" not in cols:
            self.db.execute("ALTER TABLE qsos ADD COLUMN source TEXT")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(tx)")}
        if "power_w" not in cols:
            self.db.execute("ALTER TABLE tx ADD COLUMN power_w REAL")
            self.db.execute("ALTER TABLE tx ADD COLUMN power_src TEXT")
        self.db.execute("CREATE INDEX IF NOT EXISTS tx_slot ON tx(slot)")
        if "card" not in {r[1] for r in self.db.execute("PRAGMA table_info(qsls)")}:
            self.db.execute("ALTER TABLE qsls ADD COLUMN card TEXT")
        self._reload_worked()

    def _reload_worked(self):
        self.worked_calls = set()
        self.worked_prefix = set()
        self.worked_grid = set()
        for r in self.db.execute("SELECT call, band, prefix, grid FROM qsos"):
            self._remember(r["call"], r["band"], r["prefix"], r["grid"])

    def _remember(self, call, band, prefix, grid):
        self.worked_calls.add((call, band))
        self.worked_calls.add((call, None))
        if prefix:
            self.worked_prefix.add((prefix, band))
            self.worked_prefix.add((prefix, None))
        if grid:
            self.worked_grid.add((grid[:4], band))
            self.worked_grid.add((grid[:4], None))

    # ---- worked-before ------------------------------------------------------------
    def worked_day(self, timestamp):
        from collections import Counter
        start = timestamp - timestamp % 86400
        calls, entities = set(), Counter()
        for call, prefix in self.db.execute(
                "SELECT call, prefix FROM qsos WHERE start >= ? AND start < ?", (start, start + 86400)):
            calls.add(call)
            entities[prefix] += 1
        return calls, entities

    def worked(self, call, band=None):
        return (call, band) in self.worked_calls

    def worked_entity(self, prefix, band=None):
        return (prefix, band) in self.worked_prefix

    def worked_square(self, grid, band=None):
        return bool(grid) and (grid[:4], band) in self.worked_grid

    # ---- writes -------------------------------------------------------------------
    def add_decodes(self, rows):
        with self.db:
            self.db.executemany(
                "INSERT INTO decodes (slot, band, dial, freq, snr, dt, text, ap, kind, to_call,"
                " from_call, grid, country, prefix, cont, dist_km) VALUES"
                " (:slot,:band,:dial,:freq,:snr,:dt,:text,:ap,:kind,:to,:from,:grid,:country,"
                " :prefix,:cont,:dist_km)", rows)
            for r in rows:
                if r.get("grid") and r.get("from") and r["kind"] in ("cq", "std"):
                    self.db.execute(
                        "INSERT INTO calls (call, grid, last_seen) VALUES (?,?,?) ON CONFLICT(call)"
                        " DO UPDATE SET grid=excluded.grid, last_seen=excluded.last_seen",
                        (r["from"].strip("<>"), r["grid"], r["slot"]))

    def grid_of(self, call):
        r = self.db.execute("SELECT grid FROM calls WHERE call=?", (call,)).fetchone()
        return r["grid"] if r else None

    def add_qso(self, q):
        cur = self.db.execute(
            "INSERT INTO qsos (start, end, call, grid, band, freq, mode, rst_sent, rst_rcvd,"
            " my_call, my_grid, country, prefix, cont, dist_km, role, auto, comment, source) VALUES"
            " (:start,:end,:call,:grid,:band,:freq,:mode,:rst_sent,:rst_rcvd,:my_call,:my_grid,"
            " :country,:prefix,:cont,:dist_km,:role,:auto,:comment,:source)",
            {**q, "source": q.get("source")})
        self._remember(q["call"], q["band"], q.get("prefix"), q.get("grid"))
        return cur.lastrowid

    def import_qsos(self, rows, source):
        """-> (imported, duplicates). A duplicate is the same call and band within 2 minutes."""
        imported = dupes = 0
        with self.db:
            for q in rows:
                hit = self.db.execute(
                    "SELECT 1 FROM qsos WHERE call=? AND band IS ? AND ABS(start-?) < 120",
                    (q["call"], q["band"], q["start"])).fetchone()
                if hit:
                    dupes += 1
                    continue
                self.add_qso({**q, "source": source})
                imported += 1
        if imported:
            self.link_qsls()
        return imported, dupes

    def imported_summary(self):
        rows = self.db.execute("SELECT source, COUNT(*) AS n FROM qsos WHERE source LIKE 'import:%'"
                               " GROUP BY source ORDER BY source")
        return [{"file": r["source"][7:], "qsos": r["n"]} for r in rows]

    def delete_imported(self):
        n = self.db.execute("DELETE FROM qsos WHERE source LIKE 'import:%'").rowcount
        self._reload_worked()
        self.link_qsls()
        return n

    def delete_qso(self, qid):
        self.db.execute("DELETE FROM qsos WHERE id=?", (qid,))
        self._reload_worked()
        self.db.execute("UPDATE qsls SET qso_id=NULL WHERE qso_id=?", (qid,))

    # ---- QSL confirmations ------------------------------------------------------------
    def _find_qso(self, call, band, start):
        """The logged QSO a confirmation is for: same home call, same band (if known), start
        within QSL_WINDOW_S; the closest one wins. A confirmation without a time (start
        at 00:00) may match any QSO that day."""
        lo, hi = start - QSL_WINDOW_S, start + QSL_WINDOW_S
        if start % 86400 == 0:
            lo, hi = start, start + 86399
        rows = self.db.execute(
            "SELECT id, call, band, start FROM qsos WHERE start BETWEEN ? AND ?", (lo, hi))
        best = None
        for r in rows:
            if base_call(r["call"]) != base_call(call) or (band and r["band"] != band):
                continue
            if best is None or abs(r["start"] - start) < abs(best["start"] - start):
                best = r
        return best["id"] if best else None

    def add_qsls(self, rows, source):
        """Store confirmations and link each to its QSO. -> (added, duplicates, matched).
        A duplicate is the same call, band and service within 2 minutes."""
        added = dupes = matched = 0
        with self.db:
            for c in rows:
                hit = self.db.execute(
                    "SELECT 1 FROM qsls WHERE call=? AND band IS ? AND via IS ? AND ABS(start-?) < 120",
                    (c["call"], c.get("band"), c.get("via"), c["start"])).fetchone()
                if hit:
                    dupes += 1
                    continue
                qid = self._find_qso(c["call"], c.get("band"), c["start"])
                self.db.execute(
                    "INSERT INTO qsls (call, band, mode, start, via, rcvd, source, qso_id, card)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (c["call"], c.get("band"), c.get("mode"), c["start"], c.get("via"),
                     c.get("rcvd"), source, qid, c.get("card")))
                added += 1
                matched += qid is not None
        return added, dupes, matched

    def link_qsls(self):
        """Match every confirmation again, e.g. after QSOs were imported or removed."""
        with self.db:
            for r in self.db.execute("SELECT id, call, band, start FROM qsls").fetchall():
                self.db.execute("UPDATE qsls SET qso_id=? WHERE id=?",
                                (self._find_qso(r["call"], r["band"], r["start"]), r["id"]))

    def qsl_summary(self):
        t = self.db.execute(
            "SELECT COUNT(*) AS cards, COUNT(DISTINCT qso_id) AS confirmed,"
            " SUM(qso_id IS NULL) AS unmatched FROM qsls").fetchone()
        unmatched = [dict(r) for r in self.db.execute(
            "SELECT call, band, mode, start, via, source, card FROM qsls WHERE qso_id IS NULL"
            " ORDER BY start")]
        return {"cards": t["cards"], "confirmed": t["confirmed"], "unmatched_count": t["unmatched"] or 0,
                "unmatched": unmatched}

    def delete_qsls(self):
        return self.db.execute("DELETE FROM qsls").rowcount

    def _with_qsl(self, rows):
        ids = [r["id"] for r in rows]
        if not ids:
            return rows
        got = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for c in self.db.execute(
                    f"SELECT qso_id, via, rcvd, card FROM qsls WHERE qso_id IN ({','.join('?' * len(chunk))})"
                    " ORDER BY id", chunk):
                q = {"via": c["via"], "rcvd": c["rcvd"]}
                if c["card"]:
                    q["card"] = c["card"]
                got.setdefault(c["qso_id"], []).append(q)
        for r in rows:
            r["qsl"] = got.get(r["id"], [])
        return rows

    def add_tx(self, slot, band, dial, freq, text, reason, power_w=None, power_src=None):
        self.db.execute("INSERT INTO tx (slot, band, dial, freq, text, reason, power_w, power_src)"
                        " VALUES (?,?,?,?,?,?,?,?)",
                        (slot, band, dial, freq, text, reason, power_w, power_src))

    def add_wx(self, rows, fetched=None):
        """rows: (kind, time, value, source). Known (kind, time, source) are kept as they are."""
        fetched = int(fetched or time.time())
        with self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO spacewx (kind, time, value, source, fetched) VALUES (?,?,?,?,?)",
                [(k, int(t), float(v), src, fetched) for k, t, v, src in rows
                 if k in WX_KINDS and t is not None and v is not None])

    def wx_series(self, kind, t0=0, t1=None):
        """[(time, value)] of one kind, the live fetch preferred over archives at the same time."""
        rows = self.db.execute(
            "SELECT time, value, source FROM spacewx WHERE kind=? AND time BETWEEN ? AND ?"
            " ORDER BY time, source LIKE 'archive:%'", (kind, int(t0), int(t1 or 2**40)))
        out = []
        for r in rows:
            if not out or out[-1][0] != r["time"]:
                out.append((r["time"], r["value"]))
        return out

    def get_setting(self, k, default=None):
        r = self.db.execute("SELECT v FROM settings WHERE k=?", (k,)).fetchone()
        return json.loads(r["v"]) if r else default

    def set_setting(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO settings (k, v) VALUES (?,?)", (k, json.dumps(v)))

    def add_event(self, ts, level, text):
        self.db.execute("INSERT INTO events (ts, level, text) VALUES (?,?,?)", (ts, level, text))

    def prune(self, days):
        cutoff = int(time.time() - days * 86400)
        with self.db:
            self.db.execute("DELETE FROM decodes WHERE slot < ?", (cutoff,))
            self.db.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self.db.execute("DELETE FROM tx WHERE slot < ?", (cutoff,))

    # ---- reads --------------------------------------------------------------------
    def qsos(self, limit=200, offset=0, q=None, sort="time"):
        if sort not in QSO_SORTS:
            raise ValueError(f"sort must be one of: {', '.join(QSO_SORTS)}")
        sql = "SELECT * FROM qsos"
        args = []
        if q:
            sql += " WHERE call LIKE ? OR country LIKE ? OR grid LIKE ? OR band = ?"
            like = f"%{q.upper()}%"
            args = [like, f"%{q}%", like, q.lower()]
        sql += f" ORDER BY {QSO_SORTS[sort]} LIMIT ? OFFSET ?"
        return self._with_qsl([dict(r) for r in self.db.execute(sql, args + [limit, offset])])

    def qso_count(self):
        return self.db.execute("SELECT COUNT(*) FROM qsos").fetchone()[0]

    def all_qsos(self, include_imported=False):
        sql = "SELECT * FROM qsos"
        if not include_imported:
            sql += " WHERE source IS NULL OR source NOT LIKE 'import:%'"
        return self._with_qsl([dict(r) for r in self.db.execute(sql + " ORDER BY start")])

    def decodes_since(self, slot, limit=2000, until=None):
        rows = self.db.execute("SELECT * FROM decodes WHERE slot >= ? AND slot <= ?"
                               " ORDER BY slot DESC, snr DESC LIMIT ?",
                               (slot, 1 << 40 if until is None else until, limit))
        return [dict(r) for r in rows]

    def events(self, limit=100):
        rows = self.db.execute("SELECT ts, level, text FROM events ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def tx_log(self, limit=100):
        rows = self.db.execute("SELECT * FROM tx ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def heard(self, since):
        """One row per station heard since `since`, with its best known grid."""
        rows = self.db.execute(
            "SELECT d.from_call AS call, MAX(d.snr) AS snr, MAX(d.slot) AS last, COUNT(*) AS n,"
            " MAX(d.dist_km) AS dist_km, d.country, d.cont, d.band,"
            " COALESCE(MAX(d.grid), c.grid) AS grid"
            " FROM decodes d LEFT JOIN calls c ON c.call = d.from_call"
            " WHERE d.slot >= ? AND d.from_call IS NOT NULL AND d.from_call NOT LIKE '<%'"
            " GROUP BY d.from_call, d.band", (since,))
        return [dict(r) for r in rows]

    def stats(self, since):
        db = self.db
        hourly = [dict(r) for r in db.execute(
            "SELECT (slot/3600)*3600 AS hour, band, COUNT(*) AS decodes,"
            " COUNT(DISTINCT from_call) AS stations FROM decodes WHERE slot >= ?"
            " GROUP BY hour, band ORDER BY hour", (since,))]
        countries = [dict(r) for r in db.execute(
            "SELECT country, cont, COUNT(DISTINCT from_call) AS stations, MAX(dist_km) AS dist_km"
            " FROM decodes WHERE slot >= ? AND country IS NOT NULL GROUP BY country"
            " ORDER BY stations DESC", (since,))]
        best = db.execute(
            "SELECT from_call, grid, country, dist_km, snr, band, slot FROM decodes"
            " WHERE slot >= ? AND dist_km IS NOT NULL ORDER BY dist_km DESC LIMIT 10", (since,))
        bands = [dict(r) for r in db.execute(
            "SELECT band, COUNT(*) AS qsos, COUNT(DISTINCT prefix) AS entities,"
            " SUM(id IN (SELECT qso_id FROM qsls WHERE qso_id IS NOT NULL)) AS confirmed FROM qsos"
            " GROUP BY band", ())]
        totals = db.execute(
            "SELECT COUNT(*) AS qsos, COUNT(DISTINCT call) AS calls, COUNT(DISTINCT prefix)"
            " AS entities, COUNT(DISTINCT substr(grid,1,4)) AS grids, MAX(dist_km) AS best_km,"
            " (SELECT COUNT(DISTINCT qso_id) FROM qsls) AS confirmed,"
            " (SELECT COUNT(DISTINCT q.prefix) FROM qsos q JOIN qsls c ON c.qso_id = q.id)"
            " AS entities_confirmed FROM qsos").fetchone()
        return {"hourly": hourly, "countries": countries,
                "best_heard": [dict(r) for r in best], "qso_bands": bands,
                "qso_totals": dict(totals)}
