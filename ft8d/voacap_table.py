"""Build the offline VOACAP table: python -m ft8d.voacap_table --lat LAT --lon LON --out ft8d/data/voacap.json

Needs docker and the pburn-voacapl image (docker/voacap in the repository); the station itself only
loads the resulting JSON through ft8d.voacap_lookup.
"""

import argparse
import datetime
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import voacap
from .bands import FT8_DIAL
from .geo import latlon_to_grid
from .voacap_lookup import RINGS_KM, SECTORS_DEG, Table

BANDS = ["80m", "40m", "30m", "20m", "17m", "15m", "12m", "10m"]
MONTHS = list(range(1, 13))
SSNS = [0, 25, 50, 75, 100, 150]
POWER_KW = 1.0


def target_label(sector, ring):
    return f"S{sector}R{ring}"


def circuits_for(lat, lon):
    out = []
    for si, az in enumerate(SECTORS_DEG):
        for ri, d in enumerate(RINGS_KM):
            out.append(voacap.Circuit(target_label(si, ri), lat, lon, *voacap.destination(lat, lon, az, d)))
    return out


def _one(args):
    circuits, freqs, month, ssn = args
    return voacap.run(circuits, freqs, month, ssn, power_kw=POWER_KW)


def build(lat, lon, workers=voacap.MAX_PARALLEL, log=None):
    circuits = circuits_for(lat, lon)
    freqs = [FT8_DIAL[b] / 1e6 for b in BANDS]
    jobs = [(circuits, freqs, m, s) for m in MONTHS for s in SSNS]
    nb, nm, ns = len(BANDS), len(MONTHS), len(SSNS)
    nsec, nr = len(SECTORS_DEG), len(RINGS_KM)
    n = nb * nm * ns * nsec * nr * 24
    snr, rel, muf = [0.0] * n, [0.0] * n, [0.0] * n
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(workers, voacap.MAX_PARALLEL)) as ex:
        for k, res in enumerate(ex.map(_one, jobs)):
            mi, si = divmod(k, ns)
            for sec in range(nsec):
                for ring in range(nr):
                    hours = res[target_label(sec, ring)]["hours"]
                    for ut in range(24):
                        slots = hours[ut]["freqs"]
                        for bi in range(nb):
                            v = slots[bi]
                            i = ((((bi * nm + mi) * ns + si) * nsec + sec) * nr + ring) * 24 + ut
                            snr[i] = v["snr"] - voacap.SNR_1HZ_TO_2500
                            rel[i] = v["rel"]
                            muf[i] = v["mufday"]
            if log:
                log(f"deck {k + 1}/{len(jobs)} done, {time.time() - t0:.0f} s")
    meta = {
        "version": 1,
        "station": {"lat": round(lat, 4), "lon": round(lon, 4), "grid": latlon_to_grid(lat, lon)},
        "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%MZ"),
        "bands": BANDS,
        "dial_mhz": [FT8_DIAL[b] / 1e6 for b in BANDS],
        "months": MONTHS,
        "ssn": SSNS,
        "sectors": SECTORS_DEG,
        "rings_km": RINGS_KM,
        "hours": "UT 0..23 (VOACAP hour 24 is stored as 0)",
        "layout": "band, month, ssn, sector, ring, hour; one byte per value",
        "snr": "dB in 2500 Hz + 80 (1 kW, isotropic 0 dBi antennas at both ends, clamped to -80..80)",
        "rel": "percent, probability of SNR above the FT8 limit (-21 dB in 2500 Hz)",
        "mufday": "percent of days the frequency is below the MUF",
        "model": "VOACAP voacapl 16.1207W, METHOD 30, CCIR coefficients, man-made noise residential "
                 "(-145 dBW/Hz at 3 MHz), min take-off angle 3 deg, required reliability 90%, "
                 "multipath 3 dB / 0.1 ms",
        "runtime_s": round(time.time() - t0),
    }
    return Table.from_values(meta, snr, rel, muf)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--workers", type=int, default=voacap.MAX_PARALLEL)
    a = ap.parse_args(argv)
    if not voacap.available():
        sys.exit("docker or the pburn-voacapl image is missing")
    t0 = time.time()
    table = build(a.lat, a.lon, a.workers, log=lambda s: print(s, file=sys.stderr))
    text = json.dumps(table.to_dict(), separators=(",", ":"))
    tmp = a.out + ".tmp"
    with open(tmp, "w") as f:
        f.write(text + "\n")
    os.replace(tmp, a.out)
    print(f"{a.out}: {len(text) / 1e6:.2f} MB in {time.time() - t0:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
