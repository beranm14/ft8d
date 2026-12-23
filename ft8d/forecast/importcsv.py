"""Load a decodes export (CSV, optionally gzipped) into a station database, to run the backtests
on a copy instead of the live database.

    python -m ft8d.forecast.importcsv decodes.csv.gz --db copy.db

Columns used: slot, band, dial, freq, snr, dt, kind, from_call, grid, country, prefix, cont, dist_km
(missing columns stay empty)."""

import argparse
import csv
import gzip
import io

from ..store import Store

COLS = ["slot", "band", "dial", "freq", "snr", "dt", "kind", "from_call", "grid", "country", "prefix", "cont",
        "dist_km"]
INTS = {"slot", "dial", "freq", "snr"}
FLOATS = {"dt", "dist_km"}


def _open(path):
    if path.endswith(".gz"):
        return io.TextIOWrapper(gzip.open(path, "rb"), encoding="utf-8", newline="")
    return open(path, encoding="utf-8", newline="")


def _value(col, raw):
    if raw is None or raw == "":
        return None
    if col in INTS:
        return int(float(raw))
    if col in FLOATS:
        return float(raw)
    return raw


def rows_from_csv(f):
    for r in csv.DictReader(f):
        yield tuple(_value(c, r.get(c)) for c in COLS)


def import_csv(path, store, replace=False):
    """Number of decodes inserted."""
    with _open(path) as f:
        rows = list(rows_from_csv(f))
    with store.db:
        if replace:
            store.db.execute("DELETE FROM decodes")
        store.db.executemany(f"INSERT INTO decodes ({', '.join(COLS)}) VALUES ({', '.join('?' * len(COLS))})",
                             rows)
    return len(rows)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ft8d.forecast.importcsv")
    ap.add_argument("csv")
    ap.add_argument("--db", required=True)
    ap.add_argument("--replace", action="store_true", help="delete the decodes already in the database first")
    a = ap.parse_args(argv)
    n = import_csv(a.csv, Store(a.db), a.replace)
    print(f"{n} decodes imported into {a.db}")


if __name__ == "__main__":
    main()
