"""Antenna profiles: a rough realised gain (dBi, losses included) per band, and what each is good for.

The numbers are typical values for a modest installation, not measurements. The forecast only uses the
difference to the profile the station's own data was recorded with (the end-fed wire), and that profile
is calibrated from the station's decodes whenever there is enough of them."""

import math

BANDS = ["80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"]
WAVELENGTH_M = {"160m": 160, "80m": 80, "60m": 60, "40m": 40, "30m": 30, "20m": 20, "17m": 17, "15m": 15, "12m": 12, "10m": 10}
DEFAULT = "endfed"


def _bands(spec):
    return {f"{k[1:]}m": v for k, v in spec.items()}


PROFILES = {
    "endfed": {
        "name": "End-fed wire from the roof",
        "short": "End-fed wire",
        "directional": False,
        "note": "The station's antenna today. A long wire fed at one end through a 49:1 or 9:1 transformer: "
                "works on several bands with a tuner, lobes in many directions, a little lossy. "
                "Details below refine it; the station's own decodes calibrate it.",
        "gain": _bands({"80": (-1.0, -3.0), "40": (1.0, -2.0), "30": (1.5, -2.0), "20": (2.0, -2.0),
                        "17": (2.0, -2.0), "15": (2.0, -2.0), "12": (2.0, -2.5), "10": (2.0, -2.5)}),
    },
    "dipole": {
        "name": "Half-wave dipole or inverted-V",
        "short": "Dipole / inverted-V",
        "directional": False,
        "note": "One band per dipole, simple and efficient. Broadside to the wire is best; an inverted-V is "
                "slightly less directional. Cut for one band only (gain shown is on its own band).",
        "gain": _bands({"80": (0.0, -0.5), "40": (1.5, -0.3), "30": (2.0, -0.3), "20": (3.5, -0.3),
                        "17": (4.0, -0.3), "15": (4.5, -0.3), "12": (4.5, -0.3), "10": (5.0, -0.3)}),
        "single_band": True,
    },
    "fan": {
        "name": "Multi-band fan or trap dipole",
        "short": "Fan / trap dipole",
        "directional": False,
        "note": "Several dipoles on one feedline (fan) or traps that isolate the ends: 2 to 5 bands without a "
                "tuner. Traps cost 1 to 2 dB and narrow the bandwidth.",
        "gain": _bands({"80": (-0.5, -1.5), "40": (1.0, -1.2), "20": (3.0, -1.0), "15": (4.0, -1.0), "10": (4.5, -1.0)}),
    },
    "efhw": {
        "name": "End-fed half-wave (EFHW, 49:1)",
        "short": "EFHW 49:1",
        "directional": False,
        "note": "A half-wave wire with a 49:1 transformer: resonant on 80/40/20/15/10 m (harmonics), no tuner "
                "needed there. Cheap, light and portable; the transformer loses about 1 dB and the feed line "
                "must be choked.",
        "gain": _bands({"80": (-0.5, -2.0), "40": (1.5, -1.2), "20": (2.5, -1.2), "15": (3.0, -1.2), "10": (3.0, -1.5)}),
    },
    "randomwire": {
        "name": "Random-wire end-fed (9:1 unun + tuner)",
        "short": "Random wire + tuner",
        "directional": False,
        "note": "Any length of wire, a 9:1 unun and an antenna tuner: all bands, but losses of 3 dB or more "
                "and a counterpoise is needed. Short wires do badly on 80 m.",
        "gain": _bands({"80": (-3.0, -6.0), "40": (0.0, -3.5), "30": (1.0, -3.5), "20": (2.0, -3.5),
                        "17": (2.0, -3.5), "15": (2.0, -3.5), "12": (2.0, -3.5), "10": (2.0, -3.5)}),
    },
    "windom": {
        "name": "Off-centre-fed dipole (Windom, OCFD)",
        "short": "Windom / OCFD",
        "directional": False,
        "note": "A dipole fed a third of the way along through a 4:1 balun: 80/40/20/10 m (some also 15 m) "
                "without a tuner, with a multi-lobed pattern on the higher bands.",
        "gain": _bands({"80": (0.0, -1.0), "40": (1.5, -1.0), "20": (3.0, -1.0), "15": (3.0, -1.5), "10": (3.5, -1.5)}),
    },
    "g5rv": {
        "name": "G5RV",
        "short": "G5RV",
        "directional": False,
        "note": "A 31 m dipole with a matching section, designed for 20 m and used on 80 to 10 m with a tuner. "
                "Good all-rounder at modest height; the matching section loses a little on the lower bands.",
        "gain": _bands({"80": (-1.0, -2.0), "40": (1.5, -1.5), "30": (1.5, -2.0), "20": (3.5, -1.0),
                        "17": (3.0, -1.5), "15": (3.0, -1.5), "12": (3.0, -2.0), "10": (3.0, -2.0)}),
    },
    "vertical": {
        "name": "Quarter-wave vertical with radials",
        "short": "Vertical + radials",
        "directional": False,
        "note": "Low take-off angle, so strong for DX, and equal in every direction. Needs radials (more is "
                "better); it also hears more local noise than a horizontal wire and is weaker for near stations.",
        "gain": _bands({"80": (-1.0, -3.0), "40": (0.0, -2.0), "30": (0.5, -1.5), "20": (1.0, -1.5),
                        "17": (1.0, -1.5), "15": (1.0, -1.5), "12": (1.0, -1.5), "10": (1.0, -1.5)}),
        "low_angle_bonus_db": 2.0,
    },
    "loop": {
        "name": "Small magnetic loop",
        "short": "Magnetic loop",
        "directional": False,
        "note": "For a balcony or a small garden: about 1 m across, very quiet on receive, narrow bandwidth "
                "(retune often). Efficiency falls steeply towards the lower bands: on 40 m expect to lose 10 dB.",
        "gain": _bands({"40": (1.0, -11.0), "30": (1.5, -8.0), "20": (1.5, -5.0), "17": (1.5, -3.5),
                        "15": (1.5, -2.5), "12": (1.5, -2.0), "10": (1.5, -1.5)}),
        "rx_noise_bonus_db": 3.0,
    },
    "hexbeam": {
        "name": "Hexbeam",
        "short": "Hexbeam",
        "directional": True,
        "front_to_back_db": 20.0,
        "beamwidth_deg": 70.0,
        "note": "A compact rotatable beam for 20 to 10 m (some also 40 m with a wire addition): about 5 dBi of "
                "gain with 20 dB front-to-back, light and wind-friendly. Needs a rotator.",
        "gain": _bands({"20": (5.0, -0.5), "17": (5.5, -0.5), "15": (5.5, -0.5), "12": (5.5, -0.5), "10": (6.0, -0.5)}),
    },
    "yagi": {
        "name": "Yagi (3 elements)",
        "short": "Yagi",
        "directional": True,
        "front_to_back_db": 20.0,
        "beamwidth_deg": 60.0,
        "note": "A rotatable beam on a tower or mast: 7 to 9 dBi forward gain and 20 dB or more front-to-back, "
                "the strongest option for DX on 20 to 10 m. Needs a rotator, a mast and space.",
        "gain": _bands({"20": (8.0, -0.3), "17": (8.0, -0.3), "15": (8.5, -0.3), "12": (8.5, -0.3), "10": (9.0, -0.3)}),
    },
}


def net_db(profile, band, az=None, heading=None):
    """Realised gain in dBi for the profile on the band, towards azimuth `az` for a beam pointing at
    `heading`. None when the profile cannot be used on that band."""
    p = PROFILES[profile]
    g = p["gain"].get(band)
    if g is None:
        return None
    out = g[0] + g[1]
    if p.get("directional") and az is not None and heading is not None:
        d = math.radians(az - heading)
        out -= p["front_to_back_db"] * (1 - math.cos(d)) / 2
    return out


def endfed_details(band, length_m=None, transformer="unknown", tuner=True, height_m=None, slope_deg=0.0):
    """The end-fed profile's net gain (dBi) for the owner's actual wire. Rule of thumb values:
    resonance of a half-wave multiple decides the match, short wires lose, low wires lose DX gain."""
    base = PROFILES["endfed"]["gain"].get(band)
    if base is None:
        return None
    gain, eff = base
    lam = WAVELENGTH_M[band] * 0.95
    if length_m:
        half_waves = length_m / (lam / 2)
        near = abs(half_waves - round(half_waves)) < 0.08 and round(half_waves) >= 1
        if transformer == "49:1":
            if near:
                eff = -1.2
            else:
                eff = -3.0 if tuner else -9.0
        elif transformer == "9:1":
            eff = -3.5 if tuner else -8.0
        elif transformer == "none":
            eff = -2.5 if tuner else -9.0
        if length_m < lam / 4:
            eff -= 6.0 * (1 - length_m / (lam / 4))
        gain = 2.5 if half_waves >= 1 else 0.5 + 2.0 * min(half_waves, 1)
    if height_m is not None:
        h = height_m / WAVELENGTH_M[band]
        if h < 0.5:
            gain -= min(5.0, (0.5 - h) / 0.35 * 5.0)
    if slope_deg and slope_deg >= 30:
        gain += 1.0
    return gain + eff


def profile_summary():
    out = []
    for key, p in PROFILES.items():
        out.append({"key": key, "name": p["name"], "short": p["short"], "note": p["note"],
                    "directional": p["directional"], "default": key == DEFAULT,
                    "single_band": bool(p.get("single_band")),
                    "bands": {b: round(g[0] + g[1], 1) for b, g in p["gain"].items()},
                    "efficiency_db": {b: g[1] for b, g in p["gain"].items()}})
    return out


def power_db(watts, ref_watts):
    return 10 * math.log10(max(watts, 1e-6) / max(ref_watts, 1e-6))
