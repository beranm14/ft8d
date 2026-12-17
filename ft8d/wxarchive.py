"""Backfill the space-weather history from public archives:
GFZ Potsdam (Kp every 3 h, daily sunspot number and 10.7 cm flux) and GIRO DIDBase
(foF2 and MUF(3000) of one ionosonde).

    python -m ft8d.wxarchive --db ~/.local/share/ft8d/ft8d.db [--giro PQ052] [--days 40]
"""

import argparse
import calendar
import datetime
import sys
import urllib.request

from . import __version__
from .store import Store

GFZ_URL = "https://kp.gfz-potsdam.de/app/files/Kp_ap_Ap_SN_F107_nowcast.txt"
GIRO_URL = ("https://lgdc.uml.edu/common/DIDBGetValues?ursiCode={code}&charName=foF2,MUFD"
            "&DMUF=3000&fromDate={start}&toDate={end}")


def parse_gfz(text, since=0):
    """(kind, time, value, source) rows: Kp at the start of each 3-hour interval, the
    sunspot number at noon and the observed flux at 20 UTC (the Penticton local noon)."""
    rows = []
    for line in text.splitlines():
        f = line.split()
        if line.startswith("#") or len(f) < 28:
            continue
        try:
            day = calendar.timegm((int(f[0]), int(f[1]), int(f[2]), 0, 0, 0))
            kps = [float(x) for x in f[7:15]]
            sn, flux = float(f[24]), float(f[25])
        except ValueError:
            continue
        if day + 86400 <= since:
            continue
        rows += [("kp", day + i * 10800, kp, "archive:gfz") for i, kp in enumerate(kps) if kp >= 0]
        if sn >= 0:
            rows.append(("ssn", day + 43200, sn, "archive:gfz"))
        if flux > 0:
            rows.append(("sfi", day + 72000, flux, "archive:gfz"))
    return rows


def parse_giro(text, code):
    """Rows from a DIDBGetValues answer: time, confidence, foF2, QD, MUFD, QD."""
    rows = []
    for line in text.splitlines():
        f = line.split()
        if not f or line.startswith("#") or not f[0][:4].isdigit() or len(f) < 5:
            continue
        try:
            t = calendar.timegm(datetime.datetime.strptime(f[0][:19], "%Y-%m-%dT%H:%M:%S").timetuple())
        except ValueError:
            continue
        for kind, val in (("fof2", f[2]), ("muf", f[4])):
            try:
                rows.append((kind, t, float(val), f"archive:giro:{code}"))
            except ValueError:
                pass
    return rows


def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": f"ft8d/{__version__}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m ft8d.wxarchive", description=__doc__.split("\n")[0])
    ap.add_argument("--db", required=True)
    ap.add_argument("--days", type=int, default=40, help="how far back (the GFZ nowcast file has ~30 days)")
    ap.add_argument("--gfz-file", help="a downloaded GFZ Kp_ap_Ap_SN_F107 file instead of the URL")
    ap.add_argument("--giro", help="ionosonde URSI code, e.g. PQ052 (Pruhonice)")
    ap.add_argument("--giro-file", help="a downloaded DIDBGetValues answer instead of the URL")
    a = ap.parse_args(argv)
    st = Store(a.db)
    now = datetime.datetime.now(datetime.timezone.utc)
    since = now.timestamp() - a.days * 86400
    text = open(a.gfz_file).read() if a.gfz_file else _get(GFZ_URL)
    rows = parse_gfz(text, since)
    if a.giro:
        start = (now - datetime.timedelta(days=a.days)).strftime("%Y/%m/%d")
        end = (now + datetime.timedelta(days=1)).strftime("%Y/%m/%d")
        try:
            g = open(a.giro_file).read() if a.giro_file else _get(GIRO_URL.format(code=a.giro, start=start, end=end))
            rows += parse_giro(g, a.giro)
        except OSError as e:
            print(f"GIRO {a.giro}: {e}", file=sys.stderr)
    before = st.db.execute("SELECT COUNT(*) FROM spacewx").fetchone()[0]
    st.add_wx(rows)
    after = st.db.execute("SELECT COUNT(*) FROM spacewx").fetchone()[0]
    kinds = {}
    for k, *_ in rows:
        kinds[k] = kinds.get(k, 0) + 1
    print(f"{len(rows)} archive values ({', '.join(f'{k} {n}' for k, n in sorted(kinds.items()))}), "
          f"{after - before} new")


if __name__ == "__main__":
    main()
