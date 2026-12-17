"""pskreporter.info: upload what we hear (IPFIX over UDP), and look up who heard us."""

import asyncio
import logging
import random
import socket
import struct
import time
import xml.etree.ElementTree as ET

from . import __version__
from .bands import band_of
from .geo import bearing_deg, distance_km, grid_to_latlon

log = logging.getLogger("ft8d.psk")
HOST, PORT = "report.pskreporter.info", 4739
ENT = bytes.fromhex("0000768f")   # enterprise number 30351

RX_TEMPLATE = (bytes.fromhex("0003002c99920004 0000".replace(" ", ""))
               + b"".join(bytes.fromhex(f) + ENT for f in ("8002ffff", "8004ffff", "8008ffff", "8009ffff"))
               + b"\0\0")
TX_TEMPLATE = (bytes.fromhex("0002003c99930007")
               + b"".join(bytes.fromhex(f) + ENT for f in
                          ("8001ffff", "80050004", "80060001", "800affff", "8003ffff", "800b0001"))
               + bytes.fromhex("00960004"))


def _s(v):
    b = (v or "").encode()[:254]
    return bytes([len(b)]) + b


def _set(set_id, body):
    body += b"\0" * (-(len(body) + 4) % 4)
    return struct.pack(">HH", set_id, len(body) + 4) + body


class Uploader:
    def __init__(self, call, grid, antenna=""):
        self.call, self.grid, self.antenna = call, grid, antenna
        self.spots = {}
        self.seq = 0
        self.domain = random.getrandbits(32)
        self.sent_templates = 0

    def add(self, rows, dial):
        for r in rows:
            c = r.get("from")
            if not c or r["kind"] not in ("cq", "std") or c.startswith("<"):
                continue
            key = (c, r["band"])
            if key not in self.spots:
                self.spots[key] = (c, dial + r["freq"], r["snr"], r.get("grid") or "", r["slot"])

    def _packet(self, spots):
        rx = _set(0x9992, _s(self.call) + _s(self.grid) + _s(f"ft8d {__version__}") + _s(self.antenna))
        body = b"".join(_s(c) + struct.pack(">Ib", f, max(-128, min(127, snr))) + _s("FT8") + _s(g)
                        + struct.pack(">BI", 1, t) for c, f, snr, g, t in spots)
        payload = b""
        if self.sent_templates < 3 or self.seq % 20 == 0:
            payload += RX_TEMPLATE + TX_TEMPLATE
            self.sent_templates += 1
        payload += rx + _set(0x9993, body)
        self.seq += 1
        return struct.pack(">HHIII", 10, 16 + len(payload), int(time.time()), self.seq,
                           self.domain) + payload

    async def run(self):
        await asyncio.sleep(random.uniform(60, 120))
        while True:
            spots, self.spots = list(self.spots.values()), {}
            if spots:
                try:
                    addr = await asyncio.get_running_loop().getaddrinfo(HOST, PORT, type=socket.SOCK_DGRAM)
                    with socket.socket(addr[0][0], socket.SOCK_DGRAM) as s:
                        for i in range(0, len(spots), 25):
                            s.sendto(self._packet(spots[i:i + 25]), addr[0][4])
                    log.info("pskreporter: uploaded %d spots", len(spots))
                except OSError as e:
                    log.warning("pskreporter upload failed: %s", e)
            await asyncio.sleep(300 + random.uniform(-20, 20))


async def fetch_heard(call, my_grid=None, seconds=3600):
    """Stations that reported hearing `call` in the last hour."""
    import aiohttp
    url = ("https://retrieve.pskreporter.info/query"
           f"?senderCallsign={call}&flowStartSeconds=-{seconds}&rronly=1&noactive=1")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        async with s.get(url, headers={"User-Agent": f"ft8d/{__version__}"}) as r:
            r.raise_for_status()
            text = await r.text()
    me = grid_to_latlon(my_grid) if my_grid else None
    out = {}
    for el in ET.fromstring(text).iter("receptionReport"):
        a = el.attrib
        rc = a.get("receiverCallsign")
        if not rc:
            continue
        g = a.get("receiverLocator", "")
        ll = grid_to_latlon(g[:6]) if g else None
        item = {"call": rc, "grid": g[:6], "freq": int(a.get("frequency") or 0),
                "snr": int(a["sNR"]) if a.get("sNR") else None, "mode": a.get("mode"),
                "time": int(a.get("flowStartSeconds") or 0),
                "dist_km": round(distance_km(me, ll)) if me and ll else None,
                "az": round(bearing_deg(me, ll)) if me and ll else None}
        item["band"] = band_of(item["freq"]) if item["freq"] else None
        if rc not in out or item["time"] > out[rc]["time"]:
            out[rc] = item
    return sorted(out.values(), key=lambda x: -x["time"])
