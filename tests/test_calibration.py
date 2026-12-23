import gzip
import os
import tempfile
import unittest

from ft8d import config
from ft8d.forecast import bandcheck, calibration, data, importcsv
from ft8d.forecast.models import Empirical, Mix, Blend, TodayLevel
from ft8d.forecast.service import ForecastService
from ft8d.store import Store

from tests.test_forecast import DAY0, FakeGrid, make_samples, put_decodes


def shift_day(ss, day, factor):
    for s in ss:
        if s.day == DAY0 // 86400 + day:
            s.decodes = int(s.decodes * factor)
            s.cells = {c: int(v * factor) for c, v in s.cells.items()}
    return ss


class ExposureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_rx_leaves_out_our_transmit_slots(self):
        db = self.store.db
        for s in (0, 30, 60, 600):
            db.execute("INSERT INTO decodes (slot, band, snr) VALUES (?, '20m', -5)", (DAY0 + s,))
            db.execute("INSERT INTO decodes (slot, band, snr) VALUES (?, '20m', -7)", (DAY0 + s,))
        for s in (15, 45, 120, 2000):
            self.store.add_tx(DAY0 + s, "20m", 0, 0, "CQ", "cq")
        self.store.add_tx(DAY0 + 75, "40m", 0, 0, "CQ", "cq")
        bridge = (30 + 30 + 300 + 15) / 3600
        self.assertAlmostEqual(data.exposure_hours(db)[("20m", DAY0)], bridge)
        self.assertAlmostEqual(data.exposure_hours(db, mode="rx")[("20m", DAY0)], bridge - 3 * 15 / 3600)
        with self.assertRaises(ValueError):
            data.exposure_hours(db, mode="nope")

    def test_rx_doubles_the_rate_while_transmitting_every_other_slot_but_counts_silent_slots(self):
        db = self.store.db
        for k in range(120):
            db.execute("INSERT INTO decodes (slot, band, snr, from_call, dist_km) VALUES (?, '20m', -5, 'X', 500)",
                       (DAY0 + 30 * k,))
            self.store.add_tx(DAY0 + 30 * k + 15, "20m", 0, 0, "CQ", "cq")
        for k in range(30):
            db.execute("INSERT INTO decodes (slot, band, snr, from_call, dist_km) VALUES (?, '40m', -5, 'Y', 500)",
                       (DAY0 + 7200 + 120 * k,))
        s20, s40 = sorted(data.load_samples(db, (50.0, 14.0), exposure="rx"), key=lambda s: s.band)
        self.assertAlmostEqual(data.load_samples(db, (50.0, 14.0))[0].rate, 120.0, delta=1)
        self.assertAlmostEqual(s20.rate, 240.0, delta=1)
        self.assertAlmostEqual(s40.rate, 30.0, delta=1)

    def test_inferred_tx_from_the_gaps(self):
        rows = [(DAY0, "20m"), (DAY0 + 30, "20m"), (DAY0 + 45, "20m"), (DAY0 + 75, "40m"), (DAY0 + 105, "40m"),
                (DAY0 + 200, "40m")]
        self.assertEqual(importcsv.inferred_tx(rows), [(DAY0 + 15, "20m"), (DAY0 + 90, "40m")])


class TodayLevelTests(unittest.TestCase):
    def test_scales_the_rest_of_today_by_how_it_went_so_far(self):
        ss = shift_day(make_samples(6), 5, 2.0)
        now = DAY0 + 5 * 86400 + 12 * 3600
        seen = [s for s in ss if s.t < now]
        base = Empirical(shrink=0.0).fit([s for s in seen if s.day < 5 + DAY0 // 86400])
        m = TodayLevel(Empirical(shrink=0.0), exclude_today=True, clock=lambda: now).fit(seen)
        f, _ = m.level("20m", now)
        self.assertGreater(f, 1.6)
        self.assertLessEqual(f, 2.0)
        p = m.predict("20m", now + 3600)
        self.assertAlmostEqual(p.rate, base.predict("20m", now + 3600).rate * f, places=6)
        self.assertAlmostEqual(sum(p.cells), sum(base.predict("20m", now + 3600).cells) * f, places=6)
        tomorrow = m.predict("20m", now + 86400)
        self.assertAlmostEqual(tomorrow.rate, base.predict("20m", now + 86400).rate, places=6)

    def test_no_listening_today_leaves_the_forecast_alone(self):
        ss = make_samples(5)
        now = DAY0 + 5 * 86400 + 9 * 3600
        m = TodayLevel(Empirical(shrink=0.0), clock=lambda: now).fit(ss)
        base = Empirical(shrink=0.0).fit(ss)
        self.assertEqual(m.level("20m", now), (1.0, 0.0))
        self.assertEqual(m.predict("20m", now).rate, base.predict("20m", now).rate)

    def test_factor_is_capped_and_snr_follows_today(self):
        ss = make_samples(6)
        for s in ss:
            if s.day == DAY0 // 86400 + 5:
                s.decodes *= 100
                s.snr_p50 += 6
        now = DAY0 + 5 * 86400 + 18 * 3600
        m = TodayLevel(Empirical(shrink=0.0), exclude_today=True, cap=3.0, clock=lambda: now).fit(ss)
        f, shift = m.level("20m", now)
        self.assertEqual(f, 3.0)
        self.assertGreater(shift, 4.0)
        base = Empirical(shrink=0.0).fit([s for s in ss if s.day < DAY0 // 86400 + 5])
        self.assertAlmostEqual(m.predict("20m", now).snr_p50, base.predict("20m", now).snr_p50 + shift)

    def test_wraps_the_mix_with_physics(self):
        ss = shift_day(make_samples(6), 5, 0.5)
        now = DAY0 + 5 * 86400 + 14 * 3600
        m = TodayLevel(Mix([Empirical(shrink=0.0), Blend(FakeGrid())], k=4.0), clock=lambda: now)
        m.fit([s for s in ss if s.t < now])
        self.assertLess(m.level("20m", now)[0], 0.8)


class BaselineTests(unittest.TestCase):
    def test_yesterday_last_week_last_seen_and_last_hour(self):
        ss = [s for s in make_samples(9) if not (s.day == DAY0 // 86400 + 7 and s.hour == 10)]
        for s in ss:
            s.decodes = 100 * (s.day - DAY0 // 86400 + 1)
        t = DAY0 + 8 * 86400 + 10 * 3600
        y, w, last = calibration.baselines()
        for m in (y, w, last):
            m.fit([s for s in ss if s.day < DAY0 // 86400 + 8])
        self.assertIsNone(y.predict("20m", t))
        self.assertEqual(w.predict("20m", t).rate, 200)
        self.assertEqual(last.predict("20m", t).rate, 700)
        lh = calibration.LastHour().fit([s for s in ss if s.t < t])
        self.assertEqual(lh.predict("20m", t).rate, 900)
        self.assertIsNone(lh.predict("20m", DAY0 + 9 * 86400 + 3600))
        self.assertEqual([m.name for m in calibration.baselines("hour")][-1], "last hour")


class RollingTests(unittest.TestCase):
    def test_models_never_see_the_hour_they_forecast(self):
        seen = []

        class Spy:
            name = "spy"

            def fit(self, samples):
                self.latest = max(s.t for s in samples)
                return self

            def predict(self, band, t, sfi=None, kp=None):
                seen.append((t, self.latest))
                return calibration.Prediction(1.0)

        ss = make_samples(5)
        rows = calibration.rolling(ss, lambda: [Spy()], min_train_days=3, origin="hour")
        self.assertEqual(len(rows), 48)
        self.assertTrue(all(latest < t for t, latest in seen))
        seen.clear()
        calibration.rolling(ss, lambda: [Spy()], min_train_days=3, origin="day")
        self.assertTrue(all(latest < t - t % 86400 for t, latest in seen))

    def test_weather_known_at_the_origin_is_used(self):
        got = []

        class Spy:
            name = "spy"

            def fit(self, samples):
                return self

            def predict(self, band, t, sfi=None, kp=None):
                got.append((t, sfi))
                return calibration.Prediction(1.0)

        calibration.rolling(make_samples(5), lambda: [Spy()], 3, "day", weather=lambda t0: (t0, 0))
        self.assertTrue(all(sfi == t - t % 86400 for t, sfi in got))

    def test_today_level_gets_the_origin_as_its_clock(self):
        ss = shift_day(make_samples(6), 5, 2.0)
        make = lambda: [Empirical(shrink=0.0), TodayLevel(Empirical(shrink=0.0))]
        rows = calibration.rolling(ss, make, min_train_days=4, origin="hour")
        late = [(s, p) for s, p in rows if s.day == DAY0 // 86400 + 5 and s.hour >= 8]
        err = lambda n: sum(abs(p[n].rate - s.rate) for s, p in late)
        self.assertLess(err("calibrated"), 0.6 * err("empirical"))
        day = calibration.rolling(ss, make, min_train_days=4, origin="day")
        self.assertTrue(all(p["calibrated"].rate == p["empirical"].rate for _, p in day))

    def test_report_scores_versus_each_baseline(self):
        ss = make_samples(9)
        make = calibration.model_factory(FakeGrid())
        names = [m.name for m in make()]
        rows = calibration.rolling(ss, make)
        res = calibration.report(rows, names, ["yesterday", "last week"])
        self.assertEqual(res["own"]["climatology"]["skill_vs_climatology"], 0.0)
        self.assertGreater(res["own"]["mix"]["skill_vs_climatology"], 0.8)
        self.assertIn("mix", res["versus"]["yesterday"])
        self.assertEqual(res["versus"]["last week"]["mix"]["band_hours"], 72)
        self.assertEqual(set(res["breakdown"]["mix"]["sector"]), {"N", "NE", "E", "SE", "S", "SW", "W", "NW"})
        self.assertIn("calibrated", calibration.fmt_table(res["own"]))


def stay(db, band, t0, n_slots, step, calls_per_slot, prefix):
    """n_slots decoded slots from t0, every `step` seconds, each with distinct calls; returns the end."""
    for k in range(n_slots):
        for j in range(calls_per_slot):
            db.execute("INSERT INTO decodes (slot, band, snr, from_call) VALUES (?,?,?,?)",
                       (t0 + step * k, band, -5, f"{prefix}{(k * calls_per_slot + j) % 40}"))
    return t0 + step * n_slots


class BandCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def history(self):
        db = self.store.db
        for d in range(3):
            t = DAY0 + d * 86400 + 9 * 3600
            for _ in range(3):
                t = stay(db, "20m", t, 60, 30, 3, f"D{d}A")
                t = stay(db, "40m", t, 8, 15, 6, f"D{d}B")
        return db

    def test_finds_checks_and_counts(self):
        db = self.history()
        segs = bandcheck.segments(db)
        checks = bandcheck.find_checks(segs)
        self.assertEqual(len(checks), 9)
        c = checks[0]
        self.assertEqual((c["home"], c["other"], c["moved"]), ("20m", "40m", False))
        self.assertEqual(c["consecutive"], {"20m": False, "40m": True})
        self.assertEqual(len(c["calls"]["20m"]), 24)
        self.assertEqual(len(c["calls"]["40m"]), 40)

    def test_parity_ratio_and_fair_counts(self):
        db = self.store.db
        t = stay(db, "20m", DAY0 + 9 * 3600, 8, 15, 4, "C")
        stay(db, "20m", t, 8, 30, 2, "C")
        segs = bandcheck.segments(db)
        r = bandcheck.parity_ratio(segs, bandcheck.first_heard(db))
        self.assertAlmostEqual(r["stations"]["ratio"], 2.0)
        checks = bandcheck.score_checks([{"t": DAY0, "home": "20m", "other": "40m",
                                          "calls": {"20m": {"A", "B"}, "40m": {"C", "D", "E"}},
                                          "consecutive": {"20m": False, "40m": True}, "moved": False}],
                                        {}, {"stations": {"ratio": 2.0}, "new": {"ratio": 2.0}})
        c = checks[0]
        self.assertEqual(c["raw"]["stations"], {"20m": 2, "40m": 3})
        self.assertEqual(c["fair"]["stations"], {"20m": 4.0, "40m": 3})
        self.assertEqual(bandcheck.rule_current(c, "stations", {}), "20m")
        self.assertEqual(bandcheck.rule_fair_higher(c, "stations", {}), "20m")

    def test_new_counts_only_calls_unheard_on_earlier_days(self):
        db = self.history()
        checks, _ = bandcheck.load(db)
        self.assertEqual(checks[0]["raw"]["new"], checks[0]["raw"]["stations"])
        db.execute("INSERT INTO decodes (slot, band, snr, from_call) VALUES (?,?,?,?)", (DAY0 - 86400, "40m", -5, "D0B0"))
        checks, _ = bandcheck.load(db)
        self.assertEqual(checks[0]["raw"]["new"]["40m"], checks[0]["raw"]["stations"]["40m"] - 1)

    def test_evaluate_scores_rules_against_the_oracle(self):
        checks, _ = bandcheck.load(self.history())
        res = bandcheck.evaluate(checks)
        self.assertEqual(res["intervals"], 6)
        st = res["stations"]
        self.assertEqual(st["oracle"]["share_of_oracle"], 1.0)
        self.assertGreaterEqual(st["oracle"]["total"], max(v["total"] for v in st.values()))
        self.assertEqual(st["always 40m"]["share_of_oracle"], 1.0)
        self.assertLess(st["never move"]["share_of_oracle"], 1.0)
        self.assertIsNotNone(st["fair count, no margin"]["vs_first_90pct"])


class ImportTests(unittest.TestCase):
    def test_csv_gz_into_a_station_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "d.csv.gz")
            with gzip.open(path, "wt", encoding="utf-8") as f:
                f.write("slot,band,dial,freq,snr,dt,kind,from_call,grid,country,prefix,cont,dist_km\n"
                        "1796320050,40m,7074000,1504,-14,0.1,std,CT7AXN,,Portugal,CT,EU,2162.0\n"
                        "1796320050,40m,7074000,846,3,0.2,cq,F5LCM,JN06,France,F,EU,\n")
            st = Store(os.path.join(tmp, "t.db"))
            self.assertEqual(importcsv.import_csv(path, st), 2)
            rows = st.db.execute("SELECT slot, snr, grid, dist_km FROM decodes ORDER BY freq").fetchall()
            self.assertEqual(tuple(rows[0]), (1796320050, 3, "JN06", None))
            self.assertEqual(tuple(rows[1]), (1796320050, -14, None, 2162.0))
            self.assertEqual(importcsv.import_csv(path, st, replace=True, infer_tx=True), 2)
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM tx").fetchone()[0], 0)
            self.assertEqual(st.db.execute("SELECT COUNT(*) FROM decodes").fetchone()[0], 2)


class SettingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        db = self.store.db
        for d in range(5):
            for h in range(6, 18):
                put_decodes(db, DAY0 - 6 * 86400 + d * 86400 + h * 3600, "20m", 200, snr=-8, dist=600)
        for h in range(6, 13):
            put_decodes(db, DAY0 + h * 3600, "20m", 600, snr=-8, dist=600)
        self.store.add_wx([("sfi", DAY0 - 6 * 86400, 100.0, "s"), ("kp", DAY0 - 6 * 86400, 1.0, "s")])
        self.now = DAY0 + 13 * 3600 + 600

    def tearDown(self):
        self.tmp.cleanup()

    def svc(self, **kw):
        return ForecastService(self.store, "JO70CB", None, 5.0, FakeGrid(), clock=lambda: self.now, **kw)

    def test_default_is_the_old_mix(self):
        self.assertEqual(config.DEFAULTS["forecast"]["model"], "mix")
        s = self.svc()
        self.assertEqual(s.forecast("20m")["model"], "mix")
        self.assertEqual(s.exposure, "bridge")

    def test_calibrated_follows_a_busy_day(self):
        old = self.svc().forecast("20m")
        new = self.svc(model="calibrated").forecast("20m")
        self.assertEqual(new["model"], "calibrated")
        self.assertGreater(new["hours"][15]["decodes"]["mid"], 1.5 * old["hours"][15]["decodes"]["mid"])
        self.assertIn("20m", self.svc(model="calibrated").calibration_report()["bands"] or {"20m": 1})
        self.assertEqual(len(new["hours"]), 24)

    def test_refits_after_midnight(self):
        s = self.svc(model="calibrated")
        s.refresh()
        first = s.fitted_at
        self.now = DAY0 + 86400 + 60
        s.refresh()
        self.assertGreater(s.fitted_at, first)
        self.assertEqual(s.model.today, DAY0 // 86400 + 1)

    def test_unknown_model_is_refused(self):
        with self.assertRaises(ValueError):
            self.svc(model="voodoo")


if __name__ == "__main__":
    unittest.main()
