"""VOACAP (voacapl in the pburn-voacapl docker image): deck writer, output parser, container runner.

Everything here is for building the offline table in voacap_table.py; the station itself only reads
that table through voacap_lookup.py and never needs docker.

Hours: VOACAP prints UT hours 1.0 .. 24.0 for a "TIME 1 24 1 1" deck.  24.0 is 00 UT, so parsed
results are keyed by ut = hour % 24 (0 .. 23).

SNR: the SNR, S DBW and N DBW rows are in a 1 Hz bandwidth (N DBW at 3 MHz equals the SYSTEM noise
card, -145 dBW/Hz residential).  WSJT-X reports SNR in 2500 Hz, so snr_2500 = snr_1hz - SNR_1HZ_TO_2500;
the FT8 decode limit of -21 dB in 2500 Hz is FT8_LIMIT_1HZ = 13 dB in 1 Hz, which is the default
required SNR of the deck, so REL is the fraction of days on which an FT8 signal would be decodable.
"""

import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import uuid

IMAGE = "pburn-voacapl"
MAX_PARALLEL = 4
SNR_1HZ_TO_2500 = 10 * math.log10(2500)
FT8_LIMIT_2500 = -21.0
FT8_LIMIT_1HZ = FT8_LIMIT_2500 + SNR_1HZ_TO_2500

ISOTROPE = "default/isotrope"
MAX_FREQS = 11

_slots = threading.BoundedSemaphore(MAX_PARALLEL)

ROWS = {
    "MODE": "mode", "TANGLE": "tangle", "DELAY": "delay", "V HITE": "vhite", "MUFday": "mufday",
    "LOSS": "loss", "DBU": "dbu", "S DBW": "sdbw", "N DBW": "ndbw", "SNR": "snr", "RPWRG": "rpwrg",
    "REL": "rel", "MPROB": "mprob", "S PRB": "sprb", "SIG LW": "sig_lw", "SIG UP": "sig_up",
    "SNR LW": "snr_lw", "SNR UP": "snr_up", "TGAIN": "tgain", "RGAIN": "rgain", "SNRxx": "snrxx",
}


class Circuit:
    def __init__(self, label, tx_lat, tx_lon, rx_lat, rx_lon, tx_name="TX"):
        self.label = label
        self.tx_name = tx_name
        self.tx = (tx_lat, tx_lon)
        self.rx = (rx_lat, rx_lon)

    def __repr__(self):
        return f"Circuit({self.label!r}, {self.tx}, {self.rx})"


def destination(lat, lon, azimuth_deg, dist_km):
    """Point dist_km along the great circle from (lat, lon) at azimuth_deg."""
    d = dist_km / 6371.0
    a = math.radians(azimuth_deg)
    p1, l1 = math.radians(lat), math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(a))
    l2 = l1 + math.atan2(math.sin(a) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def _lat(v, width):
    return f"{abs(v):{width}.2f}{'N' if v >= 0 else 'S'}"


def _lon(v, width):
    return f"{abs(v):{width}.2f}{'E' if v >= 0 else 'W'}"


def circuit_card(c):
    return ("CIRCUIT" + _lat(c.tx[0], 8) + _lon(c.tx[1], 9) + _lat(c.rx[0], 9) + _lon(c.rx[1], 9)
            + "  S" + f"{0:6d}")


def write_deck(circuits, freqs_mhz, month, ssn, power_kw=1.0, year=2026, noise_dbw=145.0,
               min_angle=3.0, req_rel=90.0, req_snr_db=FT8_LIMIT_1HZ, multipath_db=3.0,
               multipath_ms=0.1, antenna=ISOTROPE, method=30, comment="ft8d"):
    """Text of a deck with one METHOD circuit per entry of circuits, all at the same month/SSN."""
    freqs = list(freqs_mhz)
    if not 0 < len(freqs) <= MAX_FREQS:
        raise ValueError(f"1..{MAX_FREQS} frequencies per deck")
    labels = [c.label for c in circuits]
    if len(set(labels)) != len(labels) or any(len(x) > 20 for x in labels):
        raise ValueError("circuit labels must be unique and at most 20 characters")
    ssn_s = f"{int(ssn):7d}." if float(ssn).is_integer() else f"{ssn:8.1f}"
    ant = f"[{antenna:<21s}]"
    lines = [
        f"COMMENT    {comment}",
        "LINEMAX      55       number of lines-per-page",
        "COEFFS    CCIR",
        f"TIME{1:11d}{24:5d}{1:5d}{1:5d}",
        f"MONTH{year:10d}{float(month):5.2f}",
        f"SUNSPOT{ssn_s}",
    ]
    for n, c in enumerate(circuits):
        lines += [f"LABEL     {c.tx_name:<20s}{c.label:<20s}", circuit_card(c)]
        if n == 0:
            lines += [
                f"SYSTEM    {1:4d}.{noise_dbw:4.0f}.{min_angle:5.2f}{req_rel:4.0f}.{req_snr_db:5.1f}"
                f"{multipath_db:5.2f}{multipath_ms:5.2f}",
                "FPROB      1.00 1.00 1.00 0.00",
                f"ANTENNA{1:8d}{1:5d}{2:5d}{30:5d}{0:10.3f}{ant}{0:5.1f}{power_kw:10.4f}",
                f"ANTENNA{2:8d}{2:5d}{2:5d}{30:5d}{0:10.3f}{ant}{0:5.1f}{0:10.4f}",
                "FREQUENCY " + "".join(f"{f:5.2f}" for f in freqs + [0.0] * (MAX_FREQS - len(freqs))),
                f"METHOD{method:9d}{0:5d}",
            ]
        lines.append("EXECUTE")
    lines.append("QUIT")
    return "\n".join(lines) + "\n"


_COORDS = re.compile(
    r"^\s+([\d.]+) ([NS])\s+([\d.]+) ([EW]) -\s+([\d.]+) ([NS])\s+([\d.]+) ([EW])"
    r"\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)\s*$")


def _num(s):
    s = s.strip()
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return s


def parse_output(text):
    """{label: {"tx", "rx", "az_tx", "az_rx", "dist_km", "hours": {ut: {"muf", "freqs": [..]}}}}.

    Each entry of "freqs" is a dict with "freq" (MHz) and the VOACAP rows (see ROWS) for one
    frequency slot in deck order; unused slots are dropped.  "muf" is the circuit MUF in MHz.
    """
    out = {}
    circ = None
    hour = None
    prev = ""
    for line in text.splitlines():
        m = _COORDS.match(line)
        if m:
            label = prev[22:42].strip()
            circ = out.get(label)
            if circ is None:
                la1, h1, lo1, h2, la2, h3, lo2, h4, az1, az2, _nm, km = m.groups()
                circ = out[label] = {
                    "tx": (float(la1) * (1 if h1 == "N" else -1), float(lo1) * (1 if h2 == "E" else -1)),
                    "rx": (float(la2) * (1 if h3 == "N" else -1), float(lo2) * (1 if h4 == "E" else -1)),
                    "az_tx": float(az1), "az_rx": float(az2), "dist_km": float(km), "hours": {},
                }
            hour = None
        elif circ is not None and len(line) >= 66 and line.rstrip().endswith(" FREQ"):
            vals = [_num(line[6 + 5 * i:11 + 5 * i]) for i in range(12)]
            ut = int(float(line[:6])) % 24
            hour = circ["hours"][ut] = {
                "muf": vals[0],
                "freqs": [{"freq": f} for f in vals[1:] if f],
            }
        elif hour is not None and len(line) > 66:
            key = ROWS.get(line[66:].strip())
            if key:
                for i, slot in enumerate(hour["freqs"]):
                    v = line[11 + 5 * i:16 + 5 * i].strip()
                    slot[key] = v if key == "mode" else _num(v)
        prev = line
    return out


def available(image=IMAGE):
    if shutil.which("docker") is None:
        return False
    r = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
    return r.returncode == 0


def run_deck(deck, image=IMAGE, nice=10, timeout=1800, name=None):
    """Run a deck in the container (no network, host uid) and return the text of the .out file."""
    tmp = tempfile.mkdtemp(prefix="voacap-")
    try:
        with open(os.path.join(tmp, "input.dat"), "w") as f:
            f.write(deck)
        name = name or f"pburn-voacap-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        cmd = ["nice", "-n", str(nice), "docker", "run", "--rm", "--network", "none",
               "--user", f"{os.getuid()}:{os.getgid()}", "--name", name, "-v", f"{tmp}:/work", image]
        with _slots:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        path = os.path.join(tmp, "output.out")
        if r.returncode or not os.path.exists(path):
            raise RuntimeError(f"voacap container failed ({r.returncode}): {(r.stderr or r.stdout)[-400:]}")
        with open(path, errors="replace") as f:
            return f.read()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run(circuits, freqs_mhz, month, ssn, image=IMAGE, nice=10, timeout=1800, **deck_args):
    """Write a deck, run it in the container and return parse_output() of the result."""
    deck = write_deck(circuits, freqs_mhz, month, ssn, **deck_args)
    return parse_output(run_deck(deck, image=image, nice=nice, timeout=timeout))
