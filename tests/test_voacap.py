import os
import unittest

from ft8d import voacap, voacap_lookup as L, voacap_table
from ft8d.geo import distance_km

DATA = os.path.join(os.path.dirname(__file__), "data")
SAMPLE = os.path.join(DATA, "voacap_sample.out")


def deck_lines(**kw):
    c = voacap.Circuit("BELGRADE", 35.80, -5.90, 44.90, 20.50, tx_name="TANGIER, Morocco")
    return voacap.write_deck([c], [6.07, 7.2, 9.7, 11.85, 13.7, 15.35, 17.73, 21.65, 25.89], 6, 100, **kw).splitlines()


class DeckTests(unittest.TestCase):
    def test_lines_match_the_stock_sample_deck(self):
        lines = deck_lines(power_kw=500, year=1994, min_angle=0.1, req_snr_db=73.0, antenna="default/const17.voa",
                           comment="Any VOACAP default cards may be placed in the file: VOACAP.DEF")
        self.assertEqual(lines[:6], [
            "COMMENT    Any VOACAP default cards may be placed in the file: VOACAP.DEF",
            "LINEMAX      55       number of lines-per-page",
            "COEFFS    CCIR",
            "TIME          1   24    1    1",
            "MONTH      1994 6.00",
            "SUNSPOT    100.",
        ])
        self.assertEqual(lines[6:], [
            "LABEL     TANGIER, Morocco    BELGRADE            ",
            "CIRCUIT   35.80N     5.90W    44.90N    20.50E  S     0",
            "SYSTEM       1. 145. 0.10  90. 73.0 3.00 0.10",
            "FPROB      1.00 1.00 1.00 0.00",
            "ANTENNA       1    1    2   30     0.000[default/const17.voa  ]  0.0  500.0000",
            "ANTENNA       2    2    2   30     0.000[default/const17.voa  ]  0.0    0.0000",
            "FREQUENCY  6.07 7.20 9.7011.8513.7015.3517.7321.6525.89 0.00 0.00",
            "METHOD       30    0",
            "EXECUTE",
            "QUIT",
        ])

    def test_default_deck_is_isotropic_1kw_ft8_limit(self):
        c = voacap.Circuit("T0", 50.06, 14.21, -33.87, 151.21)
        lines = voacap.write_deck([c], [7.074, 14.074], 12, 25.0).splitlines()
        self.assertIn("MONTH      202612.00", lines)
        self.assertIn("SUNSPOT     25.", lines)
        self.assertIn("CIRCUIT   50.06N    14.21E    33.87S   151.21E  S     0", lines)
        self.assertIn("SYSTEM       1. 145. 3.00  90. 13.0 3.00 0.10", lines)
        self.assertIn("ANTENNA       1    1    2   30     0.000[default/isotrope     ]  0.0    1.0000", lines)
        self.assertIn("FREQUENCY  7.0714.07 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00 0.00", lines)

    def test_later_circuits_only_repeat_label_circuit_execute(self):
        cs = [voacap.Circuit("A", 50.0, 14.0, 40.0, -74.0), voacap.Circuit("B", 50.0, 14.0, 41.0, 75.5)]
        lines = voacap.write_deck(cs, [14.074], 6, 100).splitlines()
        i = lines.index("EXECUTE")
        self.assertEqual(lines[i + 1:], ["LABEL     TX                  B                   ",
                                         "CIRCUIT   50.00N    14.00E    41.00N    75.50E  S     0", "EXECUTE", "QUIT"])
        self.assertEqual(sum(1 for x in lines if x.startswith("ANTENNA")), 2)

    def test_rejects_bad_input(self):
        c = voacap.Circuit("A", 0, 0, 1, 1)
        with self.assertRaises(ValueError):
            voacap.write_deck([c], [1.0] * 12, 1, 0)
        with self.assertRaises(ValueError):
            voacap.write_deck([c, c], [14.074], 1, 0)

    def test_destination_round_trip(self):
        for az, d in [(0, 1500), (90, 8000), (225, 16000), (315, 500)]:
            p = voacap.destination(50.0, 14.0, az, d)
            self.assertAlmostEqual(distance_km((50.0, 14.0), p), d, delta=1.0)
        lat, lon = voacap.destination(0.0, 179.0, 90, 500)
        self.assertLess(lon, 0)


class ParseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(SAMPLE) as f:
            cls.res = voacap.parse_output(f.read())

    def test_circuits_and_geometry(self):
        self.assertEqual(list(self.res), ["NYC", "SYD"])
        nyc = self.res["NYC"]
        self.assertEqual(nyc["tx"], (50.06, 14.21))
        self.assertEqual(nyc["rx"], (40.71, -74.01))
        self.assertAlmostEqual(nyc["dist_km"], 6558.3)
        self.assertAlmostEqual(nyc["az_tx"], 297.87)
        self.assertAlmostEqual(self.res["SYD"]["dist_km"], 16098.5)

    def test_hours_are_ut_0_to_23(self):
        for c in self.res.values():
            self.assertEqual(sorted(c["hours"]), list(range(24)))

    def test_values_at_ut_0(self):
        h = self.res["NYC"]["hours"][0]
        self.assertEqual(h["muf"], 17.6)
        self.assertEqual(len(h["freqs"]), 2)
        f = h["freqs"][1]
        self.assertEqual((f["freq"], f["mode"], f["tangle"], f["mufday"], f["rel"]), (14.1, "2F2", 3.3, 0.91, 0.91))
        self.assertEqual((f["sdbw"], f["ndbw"], f["snr"], f["snrxx"], f["rpwrg"]), (-121, -162, 41, 14, -1))

    def test_snr_is_signal_minus_noise_in_1_hz(self):
        for c in self.res.values():
            for h in c["hours"].values():
                for f in h["freqs"]:
                    self.assertAlmostEqual(f["snr"], f["sdbw"] - f["ndbw"], delta=1.01)

    def test_mode_with_spaces_and_negatives(self):
        f = self.res["NYC"]["hours"][12]["freqs"][0]
        self.assertEqual((f["mode"], f["snr"], f["rel"]), ("5 E", -95, 0.0))
        self.assertEqual(self.res["SYD"]["hours"][0]["freqs"][0]["mode"], "F2 E")


def tiny_table():
    meta = {"bands": ["20m"], "months": list(range(1, 13)), "ssn": [0, 100], "sectors": L.SECTORS_DEG,
            "rings_km": L.RINGS_KM}
    snr, rel, muf = [], [], []
    for _m in range(12):
        for s in range(2):
            for sec in range(8):
                for ring in range(8):
                    for h in range(24):
                        snr.append(-40 + 5 * sec + 2 * ring + 20 * s + h)
                        rel.append((sec * 10 + ring) / 100)
                        muf.append(h / 100)
    return L.Table.from_values(meta, snr, rel, muf)


class LookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tiny_table()

    def look(self, ssn=0, hour=0, az=0, d=500, month=3):
        return L.lookup(self.t, "20m", month, ssn, hour, az, d)

    def test_exact_nodes(self):
        self.assertEqual(self.look(0, 0, 0, 500), (-40, 0.0, 0.0))
        self.assertEqual(self.look(100, 5, 90, 3000), (-40 + 10 + 6 + 20 + 5, 0.23, 0.05))

    def test_azimuth_wraps(self):
        snr, rel, _ = self.look(az=337.5)
        self.assertAlmostEqual(snr, -40 + 5 * 3.5)
        self.assertAlmostEqual(rel, 0.35)
        self.assertEqual(self.look(az=-45), self.look(az=315))
        self.assertAlmostEqual(self.look(az=22.5)[0], -40 + 2.5)

    def test_ssn_interpolation_and_clamp(self):
        self.assertAlmostEqual(self.look(ssn=50)[0], -30)
        self.assertAlmostEqual(self.look(ssn=25)[0], -35)
        self.assertEqual(self.look(ssn=500), self.look(ssn=100))
        self.assertEqual(self.look(ssn=-10), self.look(ssn=0))

    def test_distance_interpolation_and_clamp(self):
        self.assertAlmostEqual(self.look(d=2250)[0], -40 + 2 * 2.5)
        self.assertEqual(self.look(d=100), self.look(d=500))
        self.assertEqual(self.look(d=40000), self.look(d=16000))

    def test_hour_interpolation_wraps(self):
        self.assertAlmostEqual(self.look(hour=10.5)[0], -40 + 10.5)
        self.assertAlmostEqual(self.look(hour=10.5)[2], 0.105)
        self.assertAlmostEqual(self.look(hour=23.5)[2], 0.115)
        self.assertEqual(self.look(hour=24.0), self.look(hour=0))

    def test_interp_hour_helper(self):
        series = list(range(24))
        self.assertEqual(L.interp_hour(series, 3), 3)
        self.assertAlmostEqual(L.interp_hour(series, 3.25), 3.25)
        self.assertAlmostEqual(L.interp_hour(series, 23.5), 11.5)
        self.assertAlmostEqual(L.interp_hour(series, -0.5), 11.5)

    def test_lookup_day_matches_lookup(self):
        day = L.lookup_day(self.t, "20m", 3, 40, 100, 4000)
        self.assertEqual(len(day), 24)
        for h in (0, 7, 23):
            for a, b in zip(day[h], L.lookup(self.t, "20m", 3, 40, h, 100, 4000)):
                self.assertAlmostEqual(a, b)

    def test_cell_of(self):
        self.assertEqual(L.cell_of(0, 100), (0, 0))
        self.assertEqual(L.cell_of(359, 700), (0, 0))
        self.assertEqual(L.cell_of(350, 750), (0, 1))
        self.assertEqual(L.cell_of(22.4, 1300), (0, 2))
        self.assertEqual(L.cell_of(22.6, 1300), (1, 2))
        self.assertEqual(L.cell_of(200, 2000), (4, 2))
        self.assertEqual(L.cell_of(200, 2200), (4, 3))
        self.assertEqual(L.cell_of(300, 50000), (7, 7))
        self.assertEqual(L.RINGS_KM, [500, 1000, 1500, 3000, 5000, 8000, 12000, 16000])
        self.assertEqual(L.SECTORS_DEG, [0, 45, 90, 135, 180, 225, 270, 315])

    def test_json_round_trip(self):
        t2 = L.Table.from_dict(self.t.to_dict())
        self.assertEqual((t2.snr, t2.rel, t2.mufday), (self.t.snr, self.t.rel, self.t.mufday))
        self.assertEqual(L.lookup(t2, "20m", 3, 33, 5.5, 77, 2345), L.lookup(self.t, "20m", 3, 33, 5.5, 77, 2345))

    def test_dimension_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            L.Table(self.t.meta, self.t.snr[:-1], self.t.rel, self.t.mufday)


class TargetTests(unittest.TestCase):
    def test_polar_grid(self):
        cs = voacap_table.circuits_for(50.0625, 14.2083)
        self.assertEqual(len(cs), 64)
        self.assertEqual(len({c.label for c in cs}), 64)
        c = cs[3 * 8 + 4]
        self.assertEqual(c.label, "S3R4")
        self.assertAlmostEqual(distance_km(c.tx, c.rx), 5000, delta=1)


class RealTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = L.load()

    def test_dimensions(self):
        self.assertEqual(self.t.bands, ["80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"])
        self.assertEqual(len(self.t.snr), 8 * 12 * 6 * 8 * 8 * 24)
        self.assertEqual(self.t.rings, L.RINGS_KM)

    def test_physics(self):
        ssn100 = [L.lookup(self.t, "20m", 6, 100, h, 90, 1500) for h in range(24)]
        self.assertGreater(max(r for _, r, _ in ssn100), 0.9)
        dead = [L.lookup(self.t, "10m", 12, 0, h, 90, 5000)[1] for h in range(24)]
        self.assertLess(max(dead), 0.05)
        day20 = L.lookup(self.t, "20m", 12, 25, 11, 270, 5000)
        night20 = L.lookup(self.t, "20m", 12, 25, 2, 270, 5000)
        self.assertGreater(day20[1], night20[1])
        day40 = L.lookup(self.t, "40m", 12, 25, 11, 90, 3000)
        night40 = L.lookup(self.t, "40m", 12, 25, 22, 90, 3000)
        self.assertGreater(night40[0], -15)
        self.assertGreater(day40[0], -30)

    def test_lookup_is_fast(self):
        import time
        t0 = time.perf_counter()
        for i in range(2000):
            L.lookup(self.t, "20m", 6, 87.3, 13.4, 123.4, 4321.0)
        self.assertLess((time.perf_counter() - t0) / 2000, 0.0005)


@unittest.skipUnless(voacap.available(), "docker or the pburn-voacapl image is missing")
class ContainerTests(unittest.TestCase):
    def test_run_europe_to_us(self):
        c = voacap.Circuit("US", 50.06, 14.21, 40.71, -74.01)
        res = voacap.run([c], [7.074, 14.074], 6, 100)["US"]
        self.assertEqual(sorted(res["hours"]), list(range(24)))
        self.assertAlmostEqual(res["dist_km"], 6558, delta=5)
        f20 = [res["hours"][h]["freqs"][1] for h in range(24)]
        f40 = [res["hours"][h]["freqs"][0] for h in range(24)]
        self.assertGreater(max(f["rel"] for f in f20), 0.5)
        for f in f20 + f40:
            self.assertAlmostEqual(f["snr"], f["sdbw"] - f["ndbw"], delta=1.01)
        self.assertGreater(f40[2]["snr"], f40[12]["snr"])


if __name__ == "__main__":
    unittest.main()
