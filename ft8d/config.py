"""Configuration: built-in defaults overlaid with a TOML file."""

import copy
import os
import tomllib

HUNT_DEFAULTS = {
    "hunt_order": "normal", "hunt_min_km": 0, "hunt_ignore_snr": False,
    "hunt_country_mode": "block", "hunt_countries": [],
    "hunt_continent_mode": "avoid", "hunt_continents": [],
    "hunt_first": "normal", "hunt_daily_limit": 0, "hunt_skip_today": False,
    "hunt_directed": False, "hunt_open": False, "hunt_busy": False,
    "hunt_dupes": False,
}

DEFAULTS = {
    "station": {
        "callsign": "N0CALL",
        "grid": "AA00AA",
    },
    "server": {
        "listen": "0.0.0.0",
        "port": 8073,
        "token": "",                 # empty = no authentication (only for a trusted LAN)
        "data_dir": "~/.local/share/ft8d",
        "retention_days": 120,       # decodes older than this are pruned (QSOs never are)
    },
    "radio": {
        "backend": "qmx",            # qmx | hamlib | none | sim
        "port": "auto",              # qmx: serial port, "auto" = /dev/serial/by-id/*QMX* or ttyACM0
        "rigctld": "127.0.0.1:4532", # hamlib: address of a running rigctld
        "rigctld_args": [],          # hamlib: if set, ft8d starts rigctld with these args
        "hamlib_mode": "PKTUSB",     # hamlib: mode to set with the frequency ("" = leave alone)
        "ptt": "cat",                # cat | vox
        "ptt_lead_s": 0.2,           # PTT before audio starts
        "power_w": 5,                # shown as the output power when the radio can't report it
                                     # (QDX/QMX: fixed by the supply voltage, ~5 W)
    },
    "audio": {
        "backend": "pulse",          # pulse | alsa | sim
        "input": "match:QRP_Labs",       # QMX and QDX both enumerate as QRP_Labs_Q?X_Transceiver
        "output": "match:QRP_Labs",
        "rate": 48000,
        "tx_level": 0.95,            # QMX needs near-full-scale audio to key at all
        "set_sink_volume": True,     # force the output sink to 100 %, unmuted, before TX
        "alsa_capture_switch": "Transceiver:Digital In",  # re-armed on every (re)start; "" = off
        "alsa_playback_switch": "Transceiver:PCM",        # alsa backend: unmuted before each TX
        "latency_s": 0.05,
    },
    "decoder": {
        "jt9": "",
        "ft8code": "",
        "depth": 3,
        "fast_depth": 2,             # parallel quicker pass used when depth 3 is late for TX (0 = off)
        "decode_at_s": 13.6,         # seconds into the slot to start decoding
        "keep_wav": False,
    },
    "bands": {
        "start": "20m",
        "tx": ["40m", "20m"],        # TX is refused on any band not listed here
        "hop": [],                   # e.g. ["40m", "20m"]: rotate between these
        "hop_minutes": 30,
        "hop_mode": "rotate",        # rotate: take turns | best: stay on the band with the most
                                     # stations not worked yet, checking the others every hop_minutes
        "check_slots": 8,            # best: decoded slots listened to on each band per check
    },
    "auto": {
        "mode": "monitor",           # monitor | hunt | cq
        "arm_on_start": False,       # TX stays disarmed after a restart unless this is true
        "tx_freq": 0,                # 0 = choose a clear frequency automatically
        "max_tries": 5,              # repeats of one QSO step before giving up
        "cq_modifier": "",           # "", "DX", "POTA", ...
        "cq_parity": "auto",         # auto | even | odd
        "cq_watchdog": 20,           # CQs without any answer before pausing (0 = never)
        "cq_pause_min": 10,
        "hunt_filter": "new_band",   # new_band | new_call | new_grid | new_dxcc_band | new_dxcc
        "hunt_min_snr": -20,
        **HUNT_DEFAULTS,
        "hunt_cq_mods": ["POTA", "SOTA", "WWFF", "IOTA", "QRP"],
        "hunt_retry_min": 15,
        "operator_timeout_min": 0,   # disarm TX if no client has been seen for this long (0 = off)
        "require_ntp": True,         # refuse to TX while the system clock is not NTP-synced
    },
    "spacewx": {
        "enabled": True,             # every 10 min: Kp and solar flux from NOAA SWPC, MUF(3000)
                                     # of the nearest ionosonde from prop.kc2g.com
        "ionosonde": "auto",         # or a station code from prop.kc2g.com, e.g. "DB049" (Dourbes)
        "max_km": 1000,              # auto: ignore ionosondes farther away than this
        "storm_kp": 5,               # band checks count 20 m and up 30 % less at this Kp or above
    },
    "forecast": {
        "model": "mix",              # mix: history + calibrated VOACAP | calibrated: mix scaled by how
                                     # today has gone so far, our TX slots not counted as listening
    },
    "pskreporter": {
        "upload": False,             # report what we decode to pskreporter.info
        "antenna": "",
        "heard_lookup": True,        # fetch "who heard me" from pskreporter.info every 10 min
    },
    "sim": {
        "seed": 0,
        "cq_stations": 6,
        "callers": 6,
    },
}


def _merge(base, over):
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load(path=None):
    cfg = copy.deepcopy(DEFAULTS)
    if path:
        with open(path, "rb") as f:
            _merge(cfg, tomllib.load(f))
    cfg["station"]["callsign"] = cfg["station"]["callsign"].upper().strip()
    cfg["station"]["grid"] = cfg["station"]["grid"].upper().strip()
    cfg["server"]["data_dir"] = os.path.expanduser(cfg["server"]["data_dir"])
    cfg["bands"]["tx"] = [b.lower() for b in cfg["bands"]["tx"]]
    cfg["bands"]["hop"] = [b.lower() for b in cfg["bands"]["hop"]]
    return cfg
