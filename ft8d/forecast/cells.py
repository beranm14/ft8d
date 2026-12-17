"""The polar grid around the station that both the VOACAP table and the decodes are binned into:
8 compass sectors centred on N, NE, ... and 8 distance rings."""

import math

RINGS_KM = [500, 1000, 1500, 3000, 5000, 8000, 12000, 16000]
SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
N_CELLS = len(RINGS_KM) * len(SECTORS)
_EDGES = [math.sqrt(a * b) for a, b in zip(RINGS_KM, RINGS_KM[1:])]


def ring_of(dist_km):
    for i, e in enumerate(_EDGES):
        if dist_km < e:
            return i
    return len(RINGS_KM) - 1


def sector_of(az_deg):
    return int(round((az_deg % 360) / 45.0)) % 8


def cell_of(az_deg, dist_km):
    """Cell index 0..63: ring * 8 + sector."""
    return ring_of(dist_km) * 8 + sector_of(az_deg)


def cell_center(cell):
    return RINGS_KM[cell // 8], (cell % 8) * 45.0


def cell_name(cell):
    r, s = cell // 8, cell % 8
    lo = 0 if r == 0 else int(_EDGES[r - 1])
    hi = int(_EDGES[r]) if r < len(_EDGES) else 20000
    return f"{SECTORS[s]} {lo}–{hi} km"
