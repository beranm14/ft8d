import unittest
from pathlib import Path

from ft8d.cty import Cty
from ft8d.freqpick import FreqPicker
from ft8d.sequencer import Sequencer
from ft8d.store import Store
from tests.test_core import FakeDecode, _cfg


class HuntTests(unittest.TestCase):
    def setUp(self):
        cfg = _cfg()
        cfg["station"].update(grid="JO70CB", callsign="OK1ABC")
        self.a = cfg["auto"]
        self.a.update(mode="hunt")
        self.store = Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.seq = Sequencer(cfg, self.store, Cty(Path(__file__).parent / "data/cty.dat"), FreqPicker())
        self.seq.tx_enabled = True
        self.near = FakeDecode(0, "CQ DL1ABC JO60", 5)
        self.far = FakeDecode(0, "CQ K1ABC FN31", -24)

    def choose(self, *rows):
        self.seq.cqs = rows or [self.near, self.far]
        return self.seq._best_cq("20m")

    def test_distance(self):
        self.a.update(hunt_order="farthest")
        self.assertIs(self.choose(), self.near)
        self.a.update(hunt_ignore_snr=True)
        self.assertIs(self.choose(), self.far)
        self.a.update(hunt_min_km=9000)
        self.assertIsNone(self.choose())
        self.assertIsNone(self.choose(FakeDecode(0, "CQ K1ABC")))
        self.assertIn("distance", self.seq.reasons[id(self.near)])

    def test_lists(self):
        self.a.update(hunt_min_snr=-30, hunt_countries=["Germany"])
        self.assertIs(self.choose(), self.far)
        self.a.update(hunt_country_mode="only")
        self.assertIs(self.choose(), self.near)
        self.a.update(hunt_countries=[], hunt_continents=["NA"], hunt_continent_mode="prefer")
        self.assertIs(self.choose(), self.far)
        self.a.update(hunt_continent_mode="avoid")
        self.assertIs(self.choose(), self.near)
        self.a.update(hunt_continent_mode="only")
        self.assertIs(self.choose(), self.far)

    def test_direct_caller_cannot_bypass_block(self):
        self.a.update(hunt_countries=["Germany"])
        caller = FakeDecode(0, "OK1ABC DL1ABC JO60")
        self.assertIsNone(self.seq.on_decodes(0, [caller], "20m"))
        self.assertIn("blocklist", self.seq.reasons[id(caller)])

    def test_daily(self):
        self.seq.now = 86405
        self.store.db.execute("INSERT INTO qsos(start,call,prefix) VALUES(86400,'DL1ABC','DL')")
        self.a.update(hunt_skip_today=True)
        self.assertIsNone(self.choose())
        self.a.update(hunt_skip_today=False, hunt_daily_limit=1)
        self.assertIsNone(self.choose(FakeDecode(0, "CQ DL2ABC JO60")))
        self.seq.now += 86400
        self.assertIs(self.choose(), self.near)

    def test_first(self):
        self.a.update(hunt_min_snr=-30, hunt_dupes=True)
        self.a.update(hunt_order="farthest")
        self.store.worked_calls.add(("K1ABC", "20m"))
        self.store.worked_prefix.add(("K", None))
        self.store.worked_grid.add(("FN31", None))
        self.assertIs(self.choose(), self.far)
        for key in ("dxcc", "grid", "band"):
            self.a.update(hunt_first=key)
            self.assertIs(self.choose(), self.near)
            self.assertIs(self.choose(self.far), self.far)
        self.a.update(hunt_dupes=False)
        self.assertIsNone(self.choose(self.far))

    def test_directed(self):
        self.a.update(hunt_directed=True)
        for mod, expected in (("EU", True), ("NA", False), ("OK", True), ("POTA", False)):
            self.assertEqual(self.seq.cq_acceptable(FakeDecode(0, f"CQ {mod} DL1ABC JO60")), expected)
        self.assertFalse(self.seq.cq_acceptable(FakeDecode(0, "CQ DX DL1ABC JO60")))
        self.assertTrue(self.seq.cq_acceptable(FakeDecode(0, "CQ DX K1ABC FN31")))

    def test_busy(self):
        self.a.update(hunt_busy=True)
        other = FakeDecode(0, "JA1ABC DL1ABC -10")
        self.assertIsNone(self.seq.on_decodes(0, [other, self.near], "20m"))
        self.assertIn("another station", self.seq.reasons[id(self.near)])
        self.assertIsNotNone(self.seq.on_decodes(30, [self.near], "20m"))
        self.assertIn("Chosen", self.seq.reasons[id(self.near)])

    def test_forecast(self):
        from ft8d.forecast.cells import N_CELLS, cell_of
        from ft8d.geo import bearing_deg, grid_to_latlon
        self.seq.now = 15
        self.a.update(hunt_open=True, hunt_min_snr=-30)
        cells = [0] * N_CELLS
        cells[cell_of(bearing_deg(self.seq.my_ll, grid_to_latlon("JO60")), self.seq._dist("JO60"))] = 9
        self.seq.open_cells["20m", 0] = cells
        self.assertIs(self.choose(), self.near)
        self.assertIn("forecast", self.seq.reasons[id(self.near)])


class HuntApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings(self):
        import tempfile
        from aiohttp.test_utils import TestClient, TestServer
        from ft8d.engine import Engine
        from ft8d.web import make_app

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg()
            cfg["server"]["data_dir"] = tmp
            cfg["radio"]["backend"] = "none"
            cfg["decoder"]["jt9"] = "unused"
            engine = Engine(cfg)
            self.addCleanup(engine.store.db.close)
            engine.cty = engine.seq.cty = Cty(Path(__file__).parent / "data/cty.dat")
            async with TestClient(TestServer(make_app(engine))) as client:
                countries = await (await client.get("/api/countries")).json()
                self.assertIn("Germany", countries)
                values = dict(hunt_order="farthest", hunt_min_km=1500, hunt_countries=["Germany"],
                              hunt_continents=["EU"], hunt_country_mode="only", hunt_continent_mode="prefer",
                              hunt_first="grid", hunt_daily_limit=2, hunt_open=True, hunt_skip_today=True,
                              hunt_busy=True, hunt_directed=True, hunt_dupes=True, hunt_ignore_snr=True)
                cmd = dict(action="settings", values=values)
                response = await client.post("/api/control", json=cmd)
                self.assertEqual(response.status, 200)
                status = (await response.json())["status"]
                self.assertEqual({key: status[key] for key in values}, values)
                for bad in (dict(hunt_min_km=-1), dict(hunt_countries=["unknown"]), dict(hunt_busy="false"),
                            dict(hunt_first="bad"), dict(hunt_continents=["XX"])):
                    cmd["values"] = bad
                    self.assertEqual((await client.post("/api/control", json=cmd)).status, 400)

    async def test_live_decisions(self):
        import tempfile
        from unittest.mock import AsyncMock, Mock
        from ft8d.codec import Decode
        from ft8d.engine import Engine
        from ft8d.message import parse

        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg()
            cfg["server"]["data_dir"] = tmp
            cfg["radio"]["backend"] = "none"
            cfg["decoder"]["jt9"] = "unused"
            cfg["auto"].update(mode="hunt", hunt_countries=["Germany"])
            engine = Engine(cfg)
            self.addCleanup(engine.store.db.close)
            engine.cty = engine.seq.cty = Cty(Path(__file__).parent / "data/cty.dat")
            engine.seq.tx_enabled = True
            engine.band = "20m"
            engine.fast_depth = 0
            engine.schedule = Mock()
            engine.audio.slot_audio = AsyncMock(return_value=[])
            rows = [Decode(0, -10, 0, 1200, text, msg=parse(text))
                    for text in ("CQ DL1ABC JO60", "CQ K1ABC FN31", "CQ JA1ABC PM95")]
            rows[-1].ap = "?"
            engine.decoder.decode = AsyncMock(return_value=rows)
            await engine._process(0)
            engine.schedule.assert_called_once()
            self.assertIn("K1ABC", engine.schedule.call_args.args[0].text)
            reasons = [d["hunt_reason"] for d in engine.snapshot()["slots"][0]["decodes"]]
            self.assertIn("blocklist", reasons[0])
            self.assertIn("Chosen", reasons[1])
            self.assertIn("uncertain", reasons[2])
