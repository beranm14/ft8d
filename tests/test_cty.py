import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ft8d.cty import Cty


class CountryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "cty.dat"
        self.path.write_text("Zed:1:2:NA:0:0:0:Z:\n Z,Z1{SA}(10)[22];\n"
                             "Alpha:1:2:EU:0:0:0:A:\n =Z1ABC;")

    def test_exact_and_continent_override(self):
        c = Cty(self.path)
        self.assertEqual(c.countries(), ["Alpha", "Zed"])
        self.assertEqual(c.lookup("z2abc").cont, "NA")
        self.assertEqual(c.lookup("Z1BCD").cont, "SA")
        self.assertEqual(c.lookup("<z1abc>").name, "Alpha")
        self.assertIsNone(c.lookup("X1ABC"))

    @patch("ft8d.cty.time.monotonic", side_effect=[0, 1, 3600, 7200, 10800])
    def test_refresh(self, clock):
        c = Cty(self.path)
        self.path.write_text("New:1:2:NA:0:0:0:N:\n N;\ntruncated")
        self.assertFalse(c.refresh())
        self.assertFalse(c.refresh())
        self.assertEqual(c.lookup("Z1ABC").name, "Alpha")
        self.assertIsNone(c.lookup("N1ABC"))
        self.path.write_text("New:1:2:NA:0:0:0:N:\n N;")
        self.assertTrue(c.refresh())
        self.assertEqual(c.countries(), ["New"])
        self.assertIsNone(c.lookup("Z1ABC"))
        self.assertFalse(c.refresh())
