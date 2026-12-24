"""Sun position, for the day/night state and the grey line at both ends of a path."""

import math

GREY_DEG = 6.0


def elevation(lat, lon, t):
    """Solar elevation in degrees at (lat, lon) for Unix time t (NOAA's low-precision formulas)."""
    jd = t / 86400.0 + 2440587.5
    n = jd - 2451545.0
    g = math.radians((357.529 + 0.98560028 * n) % 360)
    q = (280.459 + 0.98564736 * n) % 360
    lam = math.radians(q + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    eps = math.radians(23.439 - 0.00000036 * n)
    dec = math.asin(math.sin(eps) * math.sin(lam))
    ra = math.atan2(math.cos(eps) * math.sin(lam), math.cos(lam))
    gmst = (280.46061837 + 360.98564736629 * n) % 360
    ha = math.radians((gmst + lon) % 360) - ra
    la = math.radians(lat)
    return math.degrees(math.asin(math.sin(la) * math.sin(dec) + math.cos(la) * math.cos(dec) * math.cos(ha)))


def state(lat, lon, t):
    """'day', 'grey' (sun within 6 degrees of the horizon) or 'night'."""
    e = elevation(lat, lon, t)
    return "day" if e > GREY_DEG else "night" if e < -GREY_DEG else "grey"


def midpoint(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    bx, by = math.cos(la2) * math.cos(lo2 - lo1), math.cos(la2) * math.sin(lo2 - lo1)
    lat = math.atan2(math.sin(la1) + math.sin(la2), math.hypot(math.cos(la1) + bx, by))
    lon = lo1 + math.atan2(by, math.cos(la1) + bx)
    return math.degrees(lat), (math.degrees(lon) + 540) % 360 - 180


def destination(a, bearing, km):
    la, lo, br, d = math.radians(a[0]), math.radians(a[1]), math.radians(bearing), km / 6371.0
    lat = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(br))
    lon = lo + math.atan2(math.sin(br) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(lat))
    return math.degrees(lat), (math.degrees(lon) + 540) % 360 - 180


def local_vector(home, t):
    """Sun direction along local up, north and east axes."""
    quarter = math.pi * 6371 / 2
    axes = [home, destination(home, 0, quarter), destination(home, 90, quarter)]
    return [math.sin(math.radians(elevation(*point, t))) for point in axes]
