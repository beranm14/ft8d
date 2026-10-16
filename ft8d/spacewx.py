"""Space weather for band choice: the planetary K index and the 10.7 cm solar flux
(NOAA SWPC), and MUF(3000) from the nearest ionosonde (prop.kc2g.com, fed by GIRO)."""

import asyncio
import calendar
import logging
import time

from . import __version__
from .geo import distance_km

log = logging.getLogger("ft8d.spacewx")
KP_URL = "https://services.swpc.noaa.gov/products/noaa-planetary-k-index.json"
SFI_URL = "https://services.swpc.noaa.gov/json/f107_cm_flux.json"
IONO_URL = "https://prop.kc2g.com/api/stations.json"
MUF_MAX_AGE_S = 3600


def _ts(s):
    return calendar.timegm(time.strptime(str(s)[:19].replace(" ", "T"), "%Y-%m-%dT%H:%M:%S"))


def parse_kp(data):
    """(time, Kp) of the latest 3-hour value. Accepts the list-of-objects format and
    the older list-of-rows one with a header row."""
    rows = data[1:] if data and isinstance(data[0], list) else data or []
    best = None
    for r in rows:
        t, kp = (r[0], r[1]) if isinstance(r, list) else (r.get("time_tag"), r.get("Kp"))
        try:
            t, kp = _ts(t), float(kp)
        except (TypeError, ValueError):
            continue
        if best is None or t > best[0]:
            best = (t, kp)
    return best


def parse_sfi(data):
    """(time, flux) of the latest 2800 MHz (10.7 cm) solar flux measurement."""
    best = None
    for r in data or []:
        try:
            t, f = _ts(r["time_tag"]), float(r["flux"])
        except (KeyError, TypeError, ValueError):
            continue
        if r.get("frequency", 2800) == 2800 and (best is None or t > best[0]):
            best = (t, f)
    return best


def nearest_ionosonde(data, ll, max_km=1000, code="auto", now=None):
    """The closest ionosonde with a MUF(3000) less than an hour old, or the one named by `code`."""
    now = now or time.time()
    found = []
    for s in data or []:
        st = s.get("station") or {}
        try:
            t, muf = _ts(s["time"]), float(s["mufd"])
            km = distance_km(ll, (float(st["latitude"]), float(st["longitude"])))
        except (KeyError, TypeError, ValueError):
            continue
        if now - t > MUF_MAX_AGE_S or (code != "auto" and st.get("code") != code):
            continue
        if code == "auto" and km > max_km:
            continue
        found.append((km, {"name": st.get("name"), "code": st.get("code"), "km": round(km),
                           "time": t, "muf": round(muf, 2), "fof2": s.get("fof2")}))
    return min(found, key=lambda x: x[0])[1] if found else None


async def _get_json(session, url):
    try:
        async with session.get(url, headers={"User-Agent": f"ft8d/{__version__}"}) as r:
            r.raise_for_status()
            return await r.json(content_type=None)
    except Exception as e:
        log.info("%s: %s", url, e)
        return None


async def fetch(ll, max_km=1000, code="auto"):
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as s:
        kp, sfi, iono = await asyncio.gather(_get_json(s, KP_URL), _get_json(s, SFI_URL),
                                             _get_json(s, IONO_URL))
    kp, sfi = parse_kp(kp), parse_sfi(sfi)
    return {"ts": time.time(),
            "kp": kp[1] if kp else None, "kp_time": kp[0] if kp else None,
            "sfi": sfi[1] if sfi else None, "sfi_time": sfi[0] if sfi else None,
            "iono": nearest_ionosonde(iono, ll, max_km, code) if ll else None}
