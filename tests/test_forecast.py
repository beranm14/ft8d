import asyncio
import datetime
import math
import os
import tempfile
import types
import unittest

import numpy as np

from ft8d.forecast import antennas, backtest, cells, data, sun
from ft8d.forecast.models import Blend, Climatology, Empirical, Mix, Physics, open_prob
from ft8d.forecast.service import ForecastService
from ft8d.forecast.solar import ssn_from_sfi
from ft8d.store import Store

MY = (50.06, 14.21)
DAY0 = 1796083200
assert DAY0 % 86400 == 0


class FakeGrid:
    """snr(): cell 0 (N, 500 km) is open by day, cell 63 (NW, 16000 km) only at 12 UT."""

    bands = {"20m"}

    def snr(self, band, t, ssn):
        if band != "20m":
            return None
        h = (t % 86400) // 3600
        out = np.full(cells.N_CELLS, -50.0)
        out[0] = out[5] = 20.0 if 6 <= h < 18 else -45.0
        out[63] = 5.0 if h == 12 else -60.0
        return out


def put_decodes(db, slot, band, n, snr=-10, dist=600, grid="JO80", call="DL1X"):
    for i in range(n):
        db.execute("INSERT INTO decodes (slot, band, dial, freq, snr, dt, text, kind, from_call, grid, cont, dist_km)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (slot + 15 * (i % 200), band, 0, 1000, snr, 0.1, "CQ", "cq",
                                                          f"{call}{i % 7}", grid, "EU", dist))


class SunTests(unittest.TestCase):
    def test_noon_and_midnight_in_prague_in_december(self):
        noon = DAY0 + 11 * 3600
        self.assertEqual(sun.state(*MY, noon), "day")
        self.assertEqual(sun.state(*MY, DAY0 + 22 * 3600), "night")
        self.assertAlmostEqual(sun.elevation(*MY, noon), 18.1, delta=0.7)

    def test_grey_line_around_sunrise(self):
        states = [sun.state(*MY, DAY0 + h * 600) for h in range(0, 144)]
        self.assertIn("grey", states)
        self.assertEqual(states[0], "night")

    def test_destination_and_midpoint(self):
        d = sun.destination((0.0, 0.0), 90.0, 111.19)
        self.assertAlmostEqual(d[1], 1.0, delta=0.01)
        m = sun.midpoint((0.0, 0.0), (0.0, 20.0))
        self.assertAlmostEqual(m[1], 10.0, delta=0.01)


class SolarCellsTests(unittest.TestCase):
    def test_ssn_from_sfi(self):
        self.assertEqual(ssn_from_sfi(60), 0.0)
        self.assertAlmostEqual(ssn_from_sfi(63.7 + 0.728 * 100 + 0.00089 * 1e4), 100.0, places=3)

    def test_cells(self):
        self.assertEqual(cells.cell_of(0, 400), 0)
        self.assertEqual(cells.cell_of(359, 400), 0)
        self.assertEqual(cells.cell_of(90, 1500), 2 * 8 + 2)
        self.assertEqual(cells.cell_of(200, 30000), 7 * 8 + 4)
        self.assertEqual(cells.cell_name(0).split()[0], "N")
        self.assertEqual(len({cells.cell_of(a, d) for a in range(0, 360, 5) for d in (300, 900, 2000, 4000, 9000)}),
                         8 * 5)


class AntennaTests(unittest.TestCase):
    def test_default_is_first_and_covers_bands(self):
        self.assertEqual(antennas.DEFAULT, "endfed")
        self.assertTrue(all(antennas.net_db("endfed", b) is not None for b in antennas.BANDS))

    def test_beam_gain_depends_on_heading(self):
        front = antennas.net_db("yagi", "20m", 90, 90)
        back = antennas.net_db("yagi", "20m", 270, 90)
        self.assertGreater(front, 7)
        self.assertAlmostEqual(front - back, 20.0, places=3)
        self.assertEqual(antennas.net_db("yagi", "40m"), None)

    def test_loop_loses_on_40m_and_every_profile_has_a_note(self):
        self.assertLess(antennas.net_db("loop", "40m"), antennas.net_db("loop", "20m") - 3)
        for p in antennas.profile_summary():
            self.assertTrue(p["note"] and p["bands"])

    def test_endfed_details(self):
        res = antennas.endfed_details("40m", length_m=20.0, transformer="49:1", tuner=False)
        off = antennas.endfed_details("40m", length_m=17.0, transformer="49:1", tuner=False)
        self.assertGreater(res, off + 3)
        tuned = antennas.endfed_details("40m", length_m=17.0, transformer="49:1", tuner=True)
        self.assertGreater(tuned, off)
        low = antennas.endfed_details("20m", length_m=20.0, transformer="49:1", height_m=2.0)
        high = antennas.endfed_details("20m", length_m=20.0, transformer="49:1", height_m=12.0)
        self.assertLess(low, high)
        short = antennas.endfed_details("80m", length_m=5.0, transformer="9:1", tuner=True)
        self.assertLess(short, antennas.endfed_details("80m", length_m=40.0, transformer="9:1", tuner=True))

    def test_power_db(self):
        self.assertAlmostEqual(antennas.power_db(100, 10), 10.0)
        self.assertAlmostEqual(antennas.power_db(10, 10), 0.0)
        self.assertAlmostEqual(antennas.power_db(20, 10), 3.0103, places=3)
        self.assertAlmostEqual(antennas.power_db(5, 10), -3.0103, places=3)

    def test_power_db_stays_finite_for_zero_watts(self):
        low = antennas.power_db(0, 10)
        self.assertTrue(math.isfinite(low))
        self.assertLess(low, -50)
        self.assertTrue(math.isfinite(antennas.power_db(10, 0)))


class DataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_exposure_bridges_gaps_up_to_five_minutes(self):
        db = self.store.db
        for s in (0, 15, 30, 600):
            db.execute("INSERT INTO decodes (slot, band, snr) VALUES (?, '20m', -5)", (DAY0 + s,))
        e = data.exposure_hours(db)
        self.assertAlmostEqual(e[("20m", DAY0)], (15 + 15 + 300 + 15) / 3600)

    def test_exposure_splits_across_hours(self):
        db = self.store.db
        db.execute("INSERT INTO decodes (slot, band, snr) VALUES (?, '20m', -5)", (DAY0 + 3600 - 15,))
        db.execute("INSERT INTO decodes (slot, band, snr) VALUES (?, '20m', -5)", (DAY0 + 3600 + 45,))
        e = data.exposure_hours(db)
        self.assertAlmostEqual(e[("20m", DAY0)], 15 / 3600)
        self.assertAlmostEqual(e[("20m", DAY0 + 3600)], 60 / 3600)

    def test_samples_with_cells_qsos_and_weather(self):
        db = self.store.db
        put_decodes(db, DAY0 + 3600 * 10, "20m", 200, snr=-8, dist=600, grid="JO80")
        db.execute("INSERT INTO qsos (start, end, call, band) VALUES (?,?,?,?)", (DAY0 + 10 * 3600 + 5, 0, "X", "20m"))
        self.store.add_tx(DAY0 + 10 * 3600 + 30, "20m", 1, 1, "CQ", "cq", 5.0, "radio")
        self.store.add_wx([("sfi", DAY0, 100.0, "s"), ("sfi", DAY0 + 86400, 120.0, "s"), ("kp", DAY0, 2.0, "s")])
        ss = data.attach_weather(data.load_samples(db, MY, {}, min_exposure=0.1), self.store)
        self.assertEqual(len(ss), 1)
        s = ss[0]
        self.assertEqual((s.band, s.hour, s.decodes, s.qsos, s.tx), ("20m", 10, 200, 1, True))
        self.assertEqual(s.stations, 7)
        self.assertEqual(sum(s.cells.values()), 200)
        self.assertAlmostEqual(s.sfi, 100 + 20 * (10.5 / 24), places=3)
        self.assertEqual(s.kp, 2.0)
        self.assertEqual(ss.cell_cont[next(iter(s.cells))], {"EU": 200})
        self.assertAlmostEqual(s.rate, 200 / s.exposure)

    def test_country_centroid_places_decodes_without_a_grid(self):
        db = self.store.db
        put_decodes(db, DAY0, "20m", 50, grid=None, dist=900)
        db.execute("UPDATE decodes SET country='Italy'")
        ss = data.load_samples(db, MY, {"Italy": (42.0, 12.5)}, min_exposure=0.0)
        self.assertEqual(sum(ss[0].cells.values()), 50)
        ss = data.load_samples(db, MY, {}, min_exposure=0.0)
        self.assertEqual(ss[0].cells, {})

    def test_series_interpolates_and_steps(self):
        lin = data.Series([(0, 0.0), (100, 10.0)])
        self.assertEqual(lin.at(50), 5.0)
        self.assertEqual(lin.at(-5), 0.0)
        self.assertEqual(lin.at(500), 10.0)
        step = data.Series([(0, 1.0), (100, 3.0)], step=True)
        self.assertEqual(step.at(99), 1.0)
        self.assertIsNone(data.Series([]).at(5))


def make_samples(days=6):
    out = []
    for d in range(days):
        for h in range(24):
            day_open = 6 <= h < 18
            n = 600 if day_open else 20
            c = {0: n // 2, 5: n // 2}
            out.append(data.Sample("20m", DAY0 + d * 86400 + h * 3600, 1.0, decodes=n, stations=max(1, n // 10),
                                   snr_p10=-18, snr_p50=-10 if day_open else -20, snr_p90=0, snr_max=5,
                                   dist_max=3000 if day_open else 800, cells=c, qsos=2 if day_open else 0,
                                   tx=True, sfi=100.0 + d, kp=1.0))
    return out


class ModelTests(unittest.TestCase):
    def test_empirical_follows_the_hour_and_shrinks_with_little_data(self):
        ss = make_samples()
        m = Empirical(shrink=0.0).fit(ss)
        day = m.predict("20m", DAY0 + 12 * 3600, 100, 1)
        night = m.predict("20m", DAY0 + 2 * 3600, 100, 1)
        self.assertGreater(day.rate, 500)
        self.assertLess(night.rate, 100)
        self.assertEqual(m.predict("40m", DAY0, 100, 1).rate, 0.0)
        few = Empirical(shrink=3.0).fit(ss[:2])
        self.assertAlmostEqual(few.predict("20m", DAY0 + 12 * 3600).rate, ss[0].rate, delta=ss[1].rate)

    def test_empirical_weights_by_flux(self):
        ss = make_samples()
        for s in ss:
            if s.sfi > 103:
                s.decodes *= 3
        m = Empirical(shrink=0.0, sfi_sigma=3.0).fit(ss)
        hi = m.predict("20m", DAY0 + 12 * 3600, 105, 1).rate
        lo = m.predict("20m", DAY0 + 12 * 3600, 100, 1).rate
        self.assertGreater(hi, lo * 1.3)

    def test_open_prob(self):
        self.assertAlmostEqual(float(open_prob(-21.0)), 0.5)
        self.assertGreater(float(open_prob(0)), 0.99)

    def test_blend_learns_which_cells_are_open_and_when(self):
        ss = make_samples()
        b = Blend(FakeGrid()).fit(ss)
        day = b.predict("20m", DAY0 + 12 * 3600, 100, 1)
        night = b.predict("20m", DAY0 + 2 * 3600, 100, 1)
        self.assertGreater(day.rate, 10 * night.rate)
        self.assertGreater(day.cells[0], 100)
        self.assertEqual(day.cells[10], 0.0)
        self.assertEqual(b.predict("40m", DAY0, 100, 1).rate, 0.0)

    def test_blend_falls_back_to_other_bands_for_an_unseen_band_in_the_table(self):
        grid = FakeGrid()
        grid.bands = {"20m", "15m"}
        orig = grid.snr
        grid.snr = lambda band, t, ssn: orig("20m", t, ssn)
        b = Blend(grid).fit(make_samples())
        self.assertGreater(b.predict("15m", DAY0 + 12 * 3600, 100, 1).rate, 100)

    def test_physics_has_one_scale(self):
        p = Physics(FakeGrid(), offset_db=0.0).fit(make_samples())
        self.assertGreater(p.predict("20m", DAY0 + 12 * 3600, 100, 1).rate, p.predict("20m", DAY0 + 2 * 3600, 100, 1).rate)

    def test_mix_leans_on_physics_without_history(self):
        ss = [s for s in make_samples() if s.hour != 3]
        mix = Mix([Empirical(shrink=0.0), Blend(FakeGrid())], k=4.0).fit(ss)
        far = mix.predict("20m", DAY0 + 3 * 3600, 100, 1)
        self.assertLess(far.rate, 150)
        near = mix.predict("20m", DAY0 + 12 * 3600, 100, 1)
        self.assertGreater(near.rate, 400)

    def test_climatology_is_flat(self):
        c = Climatology().fit(make_samples())
        self.assertEqual(c.predict("20m", DAY0).rate, c.predict("20m", DAY0 + 12 * 3600).rate)


class BacktestTests(unittest.TestCase):
    def test_auc(self):
        self.assertEqual(backtest.auc([0.1, 0.2, 0.9, 0.8], [0, 0, 1, 1]), 1.0)
        self.assertEqual(backtest.auc([0.5, 0.5, 0.5, 0.5], [0, 1, 0, 1]), 0.5)
        self.assertIsNone(backtest.auc([1, 2], [1, 1]))

    def test_leave_one_day_out_shows_skill_over_climatology(self):
        res = backtest.evaluate(make_samples(5), backtest.default_models(FakeGrid()))
        self.assertEqual(set(res), {"climatology", "empirical", "physics", "blend", "mix"})
        self.assertAlmostEqual(res["climatology"]["rate_skill_vs_climatology"], 0.0)
        self.assertGreater(res["mix"]["rate_skill_vs_climatology"], 0.8)
        self.assertGreater(res["empirical"]["rate_corr"], 0.9)
        self.assertEqual(res["mix"]["days"], 5)

    def test_format_table(self):
        res = backtest.evaluate(make_samples(4), backtest.default_models())
        self.assertIn("empirical", backtest.fmt(res))


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(os.path.join(self.tmp.name, "t.db"))
        db = self.store.db
        for d in range(5):
            for h in range(6, 18):
                put_decodes(db, DAY0 - 6 * 86400 + d * 86400 + h * 3600, "20m", 200, snr=-8, dist=600, grid="JO80")
                db.execute("INSERT INTO qsos (start, end, call, band) VALUES (?,?,?,?)",
                           (DAY0 - 6 * 86400 + d * 86400 + h * 3600 + 3, 0, "X", "20m"))
                self.store.add_tx(DAY0 - 6 * 86400 + d * 86400 + h * 3600 + 30, "20m", 1, 1, "CQ", "cq", 5.0, "radio")
        self.store.add_wx([("sfi", DAY0 - 6 * 86400, 100.0, "s"), ("kp", DAY0 - 6 * 86400, 1.0, "s")])
        self.now = DAY0 + 13 * 3600 + 600
        self.svc = ForecastService(self.store, "JO70CB", None, 5.0, FakeGrid(), clock=lambda: self.now)

    def tearDown(self):
        self.tmp.cleanup()

    def fc(self, **kw):
        return self.svc.forecast("20m", **kw)

    def test_forecast_shape_and_daytime_shape(self):
        d = self.fc()
        self.assertEqual(len(d["hours"]), 24)
        self.assertTrue(d["usable"])
        h12, h2 = d["hours"][12], d["hours"][2]
        self.assertGreater(h12["decodes"]["mid"], h2["decodes"]["mid"])
        self.assertLessEqual(h12["decodes"]["lo"], h12["decodes"]["mid"])
        self.assertGreaterEqual(h12["decodes"]["hi"], h12["decodes"]["mid"])
        self.assertEqual(len(h12["cells"]), cells.N_CELLS)
        self.assertEqual(h12["sun"]["near"], "day")
        self.assertEqual(d["hours"][2]["sun"]["near"], "night")
        self.assertEqual(d["inputs"]["power_w"], 5.0)
        self.assertEqual(d["inputs"]["sfi"], 100.0)

    def test_power_and_antenna_change_the_qso_forecast_but_not_the_default(self):
        base = self.fc()
        more = self.fc(power_w=100)
        self.assertGreater(more["hours"][12]["qsos"], base["hours"][12]["qsos"] * 1.5)
        self.assertEqual(more["hours"][12]["decodes"], base["hours"][12]["decodes"])
        cs = base["hours"][12]["cells"]
        c = cs.index(max(cs))
        az = (c % 8) * 45
        beam = self.fc(profile="yagi", heading=az)
        away = self.fc(profile="yagi", heading=az + 180)
        self.assertGreater(beam["hours"][12]["cells"][c], cs[c] * 1.4)
        self.assertLess(away["hours"][12]["cells"][c], cs[c] * 0.6)
        self.assertGreater(beam["shift_db"]["rx"], 5)
        wire = self.fc(profile="endfed", details={"length_m": 20.0, "transformer": "49:1"})
        self.assertEqual(wire["shift_db"]["rx"], 0.0)

    def test_unusable_antenna_and_decode_limit(self):
        d = self.svc.forecast("40m", profile="yagi")
        self.assertFalse(d["usable"])
        self.assertTrue(all(h["decodes"]["mid"] == 0 for h in d["hours"]))
        deaf = self.fc(limit_db=-15)
        keen = self.fc(limit_db=-24)
        self.assertLess(deaf["hours"][12]["decodes"]["mid"], keen["hours"][12]["decodes"]["mid"])

    def test_muf_below_the_band_cuts_the_coming_hours(self):
        free = self.fc()
        low = self.fc(muf=8.0)
        h = (self.now - DAY0) // 3600
        self.assertLess(low["hours"][h]["decodes"]["mid"], free["hours"][h]["decodes"]["mid"])
        self.assertEqual(low["hours"][(h + 6) % 24]["decodes"], free["hours"][(h + 6) % 24]["decodes"])

    def test_map_latest_located_decode_per_call(self):
        db = self.store.db
        d = self.svc.forecast("20m")
        self.assertEqual(d["home"], self.svc.my_ll)
        self.assertEqual(self.svc.today("20m", d)["dots"], [])
        put_decodes(db, DAY0 - 15, "20m", 1, call="OLD")
        put_decodes(db, DAY0, "20m", 2)
        put_decodes(db, DAY0 + 30, "20m", 1, snr=0, grid="JO71CB")
        put_decodes(db, DAY0 + 45, "20m", 1, grid="RR73")
        put_decodes(db, DAY0 + 60, "20m", 1, grid=None)
        put_decodes(db, DAY0 + 75, "40m", 1)
        put_decodes(db, DAY0 + 86400, "20m", 1)
        dots = self.svc.today("20m", d)["dots"]
        self.assertEqual(len(dots), 2)
        self.assertEqual(dots[0]["call"], "DL1X1")
        self.assertEqual(dots[1], {"call": "DL1X0", "snr": 0, "az": 0, "dist_km": 111})

    def test_today_so_far_and_celebration_flags(self):
        d = self.fc()
        put_decodes(self.store.db, DAY0 + 12 * 3600, "20m", 3000, snr=2, dist=15000, grid="JO80")
        t = self.svc.today("20m", d)
        self.assertGreater(t["decodes"], 0)
        self.assertIn("rate", t["beats"])
        self.assertIn("distance", t["beats"])
        quiet = self.svc.today("40m", self.svc.forecast("40m"))
        self.assertEqual(quiet["beats"], [])
        self.assertEqual(quiet["listened_h"], 0)

    def test_refit_cached_for_an_hour(self):
        self.svc.refresh()
        first = self.svc.fitted_at
        self.now += 600
        self.svc.refresh()
        self.assertEqual(self.svc.fitted_at, first)
        self.now += 3600
        self.svc.refresh()
        self.assertGreater(self.svc.fitted_at, first)

    def test_without_a_physics_table_the_history_alone_answers(self):
        svc = ForecastService(self.store, "JO70CB", None, 5.0, None, clock=lambda: self.now)
        d = svc.forecast("20m")
        self.assertEqual(d["model"], "empirical")
        self.assertFalse(d["physics"])
        self.assertGreater(d["hours"][12]["decodes"]["mid"], 0)


class WebTests(unittest.TestCase):
    def test_forecast_and_antenna_endpoints(self):
        from aiohttp.test_utils import TestClient, TestServer

        from ft8d.web import make_app

        tmp = tempfile.TemporaryDirectory()
        store = Store(os.path.join(tmp.name, "t.db"))
        for h in range(6, 12):
            put_decodes(store.db, DAY0 - 86400 + h * 3600, "20m", 100)
        now = DAY0 + 3 * 3600
        eng = types.SimpleNamespace(cfg={"server": {"token": ""}}, store=store, band="20m", clients=set(),
                                    last_client=0, forecast=ForecastService(store, "JO70CB", None, 5.0, FakeGrid(),
                                                                            clock=lambda: now))

        async def run():
            async with TestClient(TestServer(make_app(eng))) as c:
                r = await c.get("/api/forecast?band=20m&power=50&details=%7B%22length_m%22%3A20%7D")
                body = await r.json()
                self.assertEqual(r.status, 200)
                self.assertEqual(len(body["hours"]), 24)
                self.assertIn("today", body)
                self.assertEqual(body["inputs"]["power_w"], 50.0)
                self.assertEqual((await c.get("/api/forecast?band=99m")).status, 400)
                self.assertEqual((await c.get("/api/forecast?profile=nope")).status, 400)
                self.assertEqual((await c.get("/api/forecast?details=notjson")).status, 400)
                self.assertEqual((await c.get("/api/forecast?sfi=abc")).status, 400)
                a = await (await c.get("/api/antennas")).json()
                self.assertEqual(a["default"], "endfed")
                self.assertEqual(a["profiles"][0]["key"], "endfed")
                self.assertNotIn("2m", a["bands"])

        asyncio.run(run())
        tmp.cleanup()


if __name__ == "__main__":
    unittest.main()


class PskHeardTests(unittest.TestCase):
    XML = ('<receptionReports><receptionReport receiverCallsign="DL1ABC" receiverLocator="JO62" '
           'frequency="14075100" sNR="-12" mode="FT8" flowStartSeconds="1000"/>'
           '<receptionReport receiverCallsign="W1XYZ" receiverLocator="FN31" frequency="7075000" '
           'sNR="-20" mode="FT8" flowStartSeconds="900"/></receptionReports>')

    def test_heard_items_carry_bearing_and_band(self):
        import asyncio
        from unittest import mock
        from ft8d import pskreporter

        class Resp:
            def raise_for_status(self): pass
            async def text(self): return PskHeardTests.XML
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass

        class Sess:
            def __init__(self, *a, **k): pass
            def get(self, *a, **k): return Resp()
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass

        with mock.patch("aiohttp.ClientSession", Sess):
            out = asyncio.run(pskreporter.fetch_heard("N0CALL", "JO70CB"))
        by = {x["call"]: x for x in out}
        self.assertEqual(by["DL1ABC"]["band"], "20m")
        self.assertEqual(by["W1XYZ"]["band"], "40m")
        self.assertTrue(0 <= by["DL1ABC"]["az"] < 360)
        self.assertTrue(260 < by["W1XYZ"]["az"] < 320)
        self.assertGreater(by["W1XYZ"]["dist_km"], 5000)
