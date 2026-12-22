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
