import os
import tempfile
import unittest

from ft8d import signals, wxarchive
from ft8d.store import Store

DATA = os.path.join(os.path.dirname(__file__), "data")
H = 3600
T0 = 1796000000 - 1796000000 % 3600


def decode(store, slot, band, snr, dist, cont, call="DL1AAA"):
    store.db.execute(
        "INSERT INTO decodes (slot, band, dial, freq, snr, dt, text, kind, from_call, cont, dist_km)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (slot, band, 14074000, 1000, snr, 0.1, "CQ " + call, "cq", call, cont, dist))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        self.store = Store(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_tx_power_migration_keeps_old_rows(self):
        self.store.db.close()
        import sqlite3
        db = sqlite3.connect(self.path)
        db.execute("DROP TABLE tx")
        db.execute("CREATE TABLE tx (id INTEGER PRIMARY KEY, slot INTEGER, band TEXT, dial INTEGER,"
                   " freq REAL, text TEXT, reason TEXT)")
        db.execute("INSERT INTO tx (slot, band, dial, freq, text, reason) VALUES (1,'20m',1,1,'CQ X Y','cq')")
        db.commit()
        db.close()
        s = Store(self.path)
        s.add_tx(2, "20m", 1, 1, "CQ X Y", "cq", 5.0, "radio")
        rows = s.db.execute("SELECT slot, power_w, power_src FROM tx ORDER BY slot").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(1, None, None), (2, 5.0, "radio")])
        Store(self.path)

    def test_wx_keeps_first_value_and_prefers_live(self):
        s = self.store
        s.add_wx([("sfi", 100, 120.0, "archive:gfz"), ("sfi", 100, 121.0, "swpc"), ("kp", 100, 2.0, "swpc"),
                  ("bogus", 100, 1.0, "swpc"), ("sfi", 200, None, "swpc")])
        s.add_wx([("sfi", 100, 999.0, "swpc")])
        self.assertEqual(s.wx_series("sfi"), [(100, 121.0)])
        self.assertEqual(s.wx_series("kp"), [(100, 2.0)])
        self.assertEqual(s.wx_series("sfi", 101), [])


class SignalsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        s = self.store
        decode(s, T0 + 10, "20m", -10, 5000, "NA")
        decode(s, T0 + 25, "20m", -20, 8000, "NA", "K1ABC")
        decode(s, T0 + 40, "20m", 0, 900, "EU", "OK1X")
        decode(s, T0 + H + 5, "20m", -5, 1200, "EU")
        decode(s, T0 + H + 5, "40m", -15, 300, None, "XX1X")
        s.add_tx(T0 + 15, "20m", 1, 1, "CQ A B", "cq", 5.0, "radio")
        s.add_tx(T0 + 30, "20m", 1, 1, "CQ A B", "cq", 10.0, "config")

    def tearDown(self):
        self.tmp.cleanup()

    def test_histogram_per_band_and_clamped(self):
        decode(self.store, T0 + 50, "20m", -40, 100, "EU")
        r = signals.signals(self.store.db, T0, T0 + 2 * H)
        h = r["hist"]["20m"]
        self.assertEqual(len(h), 61)
        self.assertEqual(h[-10 - r["snr_min"]], 1)
        self.assertEqual(h[0], 1)
        self.assertEqual(sum(r["hist"]["40m"]), 1)

    def test_filters(self):
        r = signals.signals(self.store.db, T0, T0 + 2 * H, conts=["NA"])
        self.assertEqual(sum(r["hist"]["20m"]), 2)
        self.assertNotIn("40m", r["hist"])
        r = signals.signals(self.store.db, T0, T0 + 2 * H, conts=["?"])
        self.assertEqual(sum(r["hist"]["40m"]), 1)
        r = signals.signals(self.store.db, T0, T0 + 2 * H, dmin=1000, dmax=6000)
        self.assertEqual(sum(r["hist"]["20m"]), 2)

    def test_hourly_numbers(self):
        r = signals.signals(self.store.db, T0, T0 + 2 * H, band="20m")
        first, second = r["hourly"]
        self.assertEqual(first["hour"], T0)
        self.assertEqual(first["decodes"], 3)
        self.assertEqual(first["snr_median"], -10)
        self.assertEqual(first["snr_best"], 0)
        self.assertEqual(first["dist_max"], 8000)
        self.assertEqual(first["tx"], 2)
        self.assertEqual(first["power_w"], 7.5)
        self.assertEqual(first["power_max_w"], 10.0)
        self.assertEqual(second["decodes"], 1)
        self.assertIsNone(second["power_w"])

    def test_range_is_half_open(self):
        r = signals.signals(self.store.db, T0 + H, T0 + 2 * H)
        self.assertEqual(sum(sum(h) for h in r["hist"].values()), 2)

    def test_timeline(self):
        self.assertEqual(signals.timeline(self.store.db),
                         [{"hour": T0, "decodes": 3}, {"hour": T0 + H, "decodes": 2}])


class ArchiveTests(unittest.TestCase):
    def test_parse_gfz(self):
        text = open(os.path.join(DATA, "gfz_sample.txt")).read()
        rows = wxarchive.parse_gfz(text)
        kinds = {k for k, *_ in rows}
        self.assertEqual(kinds, {"kp", "ssn", "sfi"})
        self.assertEqual(sum(1 for r in rows if r[0] == "kp") % 8, 0)
        kp = sorted(r for r in rows if r[0] == "kp")
        self.assertEqual(kp[1][1] - kp[0][1], 10800)
        self.assertTrue(all(r[3] == "archive:gfz" for r in rows))
        newer = wxarchive.parse_gfz(text, since=kp[-1][1])
        self.assertLess(len(newer), len(rows))

    def test_parse_gfz_skips_junk(self):
        self.assertEqual(wxarchive.parse_gfz("# x\nnot numbers at all " * 3 + "\n\n"), [])

    def test_parse_giro(self):
        text = ("#Time CS foF2 QD MUFD QD\n2026-12-16T10:00:00.000Z 100 5.2 // 17.5 //\n"
                "2026-12-16T10:15:00.000Z 100 --- // 18.0 //\n")
        rows = wxarchive.parse_giro(text, "PQ052")
        self.assertEqual([(r[0], r[2]) for r in rows], [("fof2", 5.2), ("muf", 17.5), ("muf", 18.0)])
        self.assertEqual(rows[0][3], "archive:giro:PQ052")

    def test_cli_loads_files(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "a.db")
            wxarchive.main(["--db", db, "--gfz-file", os.path.join(DATA, "gfz_sample.txt"), "--days", "100000"])
            self.assertGreater(len(Store(db).wx_series("kp")), 10)


if __name__ == "__main__":
    unittest.main()
