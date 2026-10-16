"""Maidenhead locators and great-circle distance."""

import math
import re

GRID_RE = re.compile(r"^[A-R]{2}[0-9]{2}([A-X]{2})?$", re.I)


def is_grid(s):
    return bool(s) and bool(GRID_RE.match(s)) and s.upper() != "RR73"


def grid_to_latlon(grid):
    """Centre of a 4- or 6-character locator, or None."""
    if not grid or not GRID_RE.match(grid):
        return None
    g = grid.upper()
    lon = (ord(g[0]) - 65) * 20 - 180 + int(g[2]) * 2
    lat = (ord(g[1]) - 65) * 10 - 90 + int(g[3])
    if len(g) >= 6:
        lon += (ord(g[4]) - 65) * (2 / 24) + (1 / 24)
        lat += (ord(g[5]) - 65) * (1 / 24) + (1 / 48)
    else:
        lon += 1
        lat += 0.5
    return lat, lon


def latlon_to_grid(lat, lon, precision=6):
    lon += 180.0
    lat += 90.0
    out = chr(65 + int(lon / 20)) + chr(65 + int(lat / 10))
    lon %= 20
    lat %= 10
    out += str(int(lon / 2)) + str(int(lat))
    if precision >= 6:
        lon %= 2
        lat %= 1
        out += chr(65 + int(lon / (2 / 24))) + chr(65 + int(lat / (1 / 24)))
    return out


def distance_km(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a, b):
    lat1, lon1 = map(math.radians, a)
    lat2, lon2 = map(math.radians, b)
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = (math.cos(lat1) * math.sin(lat2)
         - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1))
    return (math.degrees(math.atan2(y, x)) + 360) % 360
