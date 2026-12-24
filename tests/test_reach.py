import math
from pathlib import Path
import shutil
import subprocess
import unittest

from ft8d.forecast import sun
from ft8d.geo import grid_to_latlon


class ReachTests(unittest.TestCase):
    def test_sun_vector_matches_elevation(self):
        home = grid_to_latlon("JO70CB")
        for t in (1734800400, 1750500000):
            up, north, east = sun.local_vector(home, t)
            for az, km in [(0, 0), (90, 3000), (225, 16000), (330, 19999)]:
                d, a = km / 6371, math.radians(az)
                z = up * math.cos(d) + (north * math.cos(a) + east * math.sin(a)) * math.sin(d)
                point = sun.destination(home, az, km)
                self.assertAlmostEqual(math.degrees(math.asin(z)), sun.elevation(*point, t))

    @unittest.skipUnless(shutil.which("node"), "JavaScript checks require Node")
    def test_projection_and_heat(self):
        source = (Path(__file__).resolve().parents[1] / "web/reach.js").read_text()
        subprocess.run(["node", "-e", source + """
const assert = require("node:assert/strict");
const km = 6371 * Math.PI / 180;
for (const extent of [3000, 20000]) {
  const unit = 300 * km / extent;
  for (const [lon,lat,dx,dy] of [[179,0,0,0],[-179,0,2,0],[179,10,0,-10],[170,0,-9,0]]) {
    const [x,y] = Reach.project([0,179],[lon,lat],extent);
    assert(Math.abs(x-unit*dx)<1e-8 && Math.abs(y-unit*dy)<1e-8);
  }
}
const cells = Array.from({length:64},(_,i)=>i);
assert.equal(Reach.interpolate(cells,500,337.5),3.5);
assert.equal(Reach.interpolate(cells,750,90),6);
assert.equal(Reach.interpolate(cells,20000,315),63);
assert.equal(Reach.interpolate(cells,3000,360),24);
"""], check=True)
