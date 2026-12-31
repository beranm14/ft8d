"""The station: slot timing, decode, transmit, band control, and fan-out to clients."""

import asyncio
import json
import logging
import os
import struct
import subprocess
import threading
import time
from collections import deque

import numpy as np

from . import __version__
from .audio import Capture, Player
from .bands import FT8_DIAL, band_of
from .codec import Decoder, EncodeError, encode
from .config import HUNT_DEFAULTS
from .cty import Cty
from .dsp import FT8_TX_OFFSET_S, WATERFALL_HZ, Listener, Meter, ft8_waveform, waterfall_bytes
from .freqpick import FreqPicker
from .forecast.service import ForecastService
from .geo import distance_km, grid_to_latlon
from .message import bare
from .radio import RadioError, make_radio
from .sequencer import CONTINENTS, Sequencer, parity
from .store import Store

log = logging.getLogger("ft8d")
MAX_LATE_S = 1.5
RESTART_S = 5
RADIO_RETRY_S = (10, 20, 30, 60)  # a radio switched back on is found within a minute
RADIO_QUIET_LOG_S = 300  # 'radio still down' goes to the journal at most this often (or when it changes)
RADIO_STABLE_S = 120
WATERFALL_KEEP = 14400  # waterfall rows kept in memory for scrolling back: about 2 h, 7 MB


MUF_REOPEN_MHZ = 0.5
STORM_WEIGHT = 0.7


def _ago(s):
    s = int(s)
    return f"{s // 3600} h {s % 3600 // 60} min" if s >= 3600 else f"{s // 60} min" if s >= 60 else f"{s} s"


def choose_band(scores, home, weights=None, margin=1.2, extra=2):
    """The band with the most stations not worked yet; leave `home` only for a clear win."""
    w = {b: scores[b] * (weights or {}).get(b, 1.0) for b in scores}
    best = max(w, key=lambda b: (w[b], b == home))
    if best != home and home in w and w[best] < w[home] * margin + extra:
        return home
    return best


def muf_closed(muf, closed):
    """HF bands above the ionosonde's MUF(3000), with a 0.5 MHz margin before reopening.
    6 m and up are left alone: their openings are sporadic E, which MUF(3000) does not see."""
    if muf is None:
        return set()
    out = set()
    for band, hz in FT8_DIAL.items():
        f = hz / 1e6
        if f > 30:
            continue
        if muf < f or (band in closed and muf < f + MUF_REOPEN_MHZ):
            out.add(band)
    return out


async def sleep_until(t):
    d = t - time.time()
    if d > 0:
        await asyncio.sleep(d)


def ntp_synced():
    try:
        r = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() == "yes"
    except (OSError, subprocess.TimeoutExpired):
        return None


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.me = cfg["station"]["callsign"]
        self.grid = cfg["station"]["grid"]
        self.my_ll = grid_to_latlon(self.grid)
        os.makedirs(cfg["server"]["data_dir"], exist_ok=True)
        self.store = Store(os.path.join(cfg["server"]["data_dir"], "ft8d.db"))
        self.cty = Cty()
        self.forecast = ForecastService.create(self.store, self.grid, self.cty, cfg["radio"].get("power_w"),
                                               model=cfg.get("forecast", {}).get("model", "mix"))
        self.picker = FreqPicker()
        self.seq = Sequencer(cfg, self.store, self.cty, self.picker,
                             on_event=self.event, on_log=self._log_qso)
        d = cfg["decoder"]
        self.decoder = Decoder(os.path.join(cfg["server"]["data_dir"], "jt9"), jt9=d["jt9"] or None,
                               depth=int(d["depth"]), keep_wav=bool(d["keep_wav"]))
        self.ft8code = d["ft8code"] or "ft8code"
        self.decode_at = float(d["decode_at_s"])
        self.fast_depth = int(d.get("fast_depth") or 0)
        self.rate = int(cfg["audio"]["rate"])
        self.band = cfg["bands"]["start"].lower()
        self.dial = FT8_DIAL[self.band]
        self.radio = make_radio(cfg)
        self.tx_slots = set()
        self.world = None
        if cfg["audio"]["backend"] == "sim":
            from .sim import SimPlayer, SimSource, SimWorld
            s = cfg["sim"]
            self.world = SimWorld(self.me, seed=s.get("seed") or None,
                                  n_cq=int(s["cq_stations"]), n_callers=int(s["callers"]))
            self.audio = SimSource(self.world, self._on_rows, self.tx_slots, on_audio=self._on_audio)
            self.player = SimPlayer(self.world)
        else:
            self.audio = Capture(cfg, on_rows=self._on_rows, on_audio=self._on_audio)
            self.player = Player(cfg)
        self.loop = None
        self.clients = set()
        self.recent = deque(maxlen=12)          # [(slot, band, [decode dicts])]
        self.events = deque(maxlen=200)
        self.pending = {}
        self.tx_now = None
        self.tx_stop = threading.Event()
        self.slot_rows = {}
        self.waterfall = deque(maxlen=WATERFALL_KEEP)   # (time, frame as sent to the clients)
        self.last_client = time.time()
        self.ntp = ntp_synced()
        self.started = time.time()
        self.last_decode = None
        self.clock_dt = None
        self.psk = None
        self.heard_by = []
        self.band_lock = asyncio.Lock()
        self.hop_manual_until = 0
        self.radio_keyed = None
        self.listen_count = 0
        self.listener = None
        self.listen_buf = b""
        self.level_meter = None
        self.level = None
        self.gains = self.store.get_setting("rx_gain", {})
        self.seen = deque(maxlen=600)           # (slot, band, calls not worked on that band)
        self.next_check = 0
        self.band_check = None
        self.wx = None
        self.wx_closed = set()
        self.radio_state = None
        self.radio_up_since = 0
        self.radio_down_since = None
        self.radio_restart_logged = False
        self.radio_down_logged = (0.0, None)
        for e in reversed(self.store.events(50)):
            self.events.append(e)

    # ---- events & fan-out -------------------------------------------------------------
    def event(self, level, text):
        e = {"ts": time.time(), "level": level, "text": text}
        self.events.append(e)
        self.store.add_event(e["ts"], level, text)
        log.info("%s", text)
        self.broadcast({"type": "event", **e})

    def broadcast(self, obj):
        if not self.clients:
            return
        data = json.dumps(obj, separators=(",", ":"))
        for c in list(self.clients):
            c.push(data)

    def broadcast_bin(self, data):
        for c in list(self.clients):
            if c.waterfall:
                c.push(data, droppable=True)

    def _on_rows(self, rows, t):
        """Called from the audio thread with finished waterfall rows."""
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self._rows_in_loop, rows, t)

    def _on_audio(self, x, t, fs):
        """Audio thread: the level meter, and receiver audio for clients that pressed Listen."""
        if self.level_meter is None or self.level_meter.fs != fs:
            self.level_meter = Meter(fs)
        lv = self.level_meter.feed(x)
        if lv is not None and self.loop is not None:
            lv["tx"] = bool(self.tx_now) or t < self.audio.quiet_until
            lv["t"] = t
            self.loop.call_soon_threadsafe(self._send_level, lv)
        if not self.listen_count or self.loop is None:
            self.listener = None
            self.listen_buf = b""
            return
        if self.listener is None or self.listener.fs != fs:
            self.listener = Listener(fs)
        self.listen_buf += self.listener.process(x)
        if len(self.listen_buf) >= Listener.RATE // 10:
            frame = struct.pack("<BdH", 2, t, Listener.RATE) + self.listen_buf
            self.listen_buf = b""
            self.loop.call_soon_threadsafe(self._send_listen, frame)

    def _send_level(self, lv):
        self.level = lv
        self.broadcast({"type": "level", **lv})

    def _send_listen(self, frame):
        for c in list(self.clients):
            if c.listen:
                c.push(frame, droppable=True, limit=80)

    def _rows_in_loop(self, rows, t):
        slot = int(t // 15 * 15)
        for r in rows:
            acc = self.slot_rows.setdefault(slot, [np.zeros(len(r)), 0])
            if len(acc[0]) == len(r):
                acc[0] += r
                acc[1] += 1
        for i, r in enumerate(rows):
            ts = t - (len(rows) - 1 - i) * 0.5      # rows finished together still get their own time
            frame = (struct.pack("<BdHf", 1, ts, len(r), WATERFALL_HZ / len(r))
                     + waterfall_bytes(r).tobytes())
            self.waterfall.append((ts, frame))
            self.broadcast_bin(frame)

    def waterfall_history(self, before=None, after=None, limit=600):
        """The newest `limit` kept rows in the time range, oldest first, as concatenated frames."""
        out = []
        for ts, frame in reversed(self.waterfall):
            if after is not None and ts <= after or len(out) >= limit:
                break
            if before is None or ts < before:
                out.append(frame)
        return b"".join(reversed(out))

    # ---- status --------------------------------------------------------------------------
    def status(self):
        q = self.seq.qso
        return {
            "type": "status", "version": __version__, "time": time.time(),
            "callsign": self.me, "grid": self.grid, "band": self.band, "dial": self.dial,
            "mode": self.seq.mode, "tx_enabled": self.seq.tx_enabled,
            "tx_allowed": self.seq.tx_allowed(self.band), "tx_bands": self.cfg["bands"]["tx"],
            "tx_freq": self.seq.tx_freq, "cq_freq": self.seq.cq_freq,
            "cq_paused_until": self.seq.cq_paused_until or None,
            "cq_modifier": self.cfg["auto"].get("cq_modifier", ""),
            **{key: self.cfg["auto"].get(key, default) for key, default in HUNT_DEFAULTS.items()},
            "hunt_filter": self.cfg["auto"].get("hunt_filter"),
            "hunt_min_snr": self.cfg["auto"].get("hunt_min_snr"),
            "max_tries": self.cfg["auto"].get("max_tries"),
            "qso": q.summary() if q and not q.done else None,
            "transmitting": None if not self.tx_now else
            {"slot": self.tx_now.slot, "text": self.tx_now.text, "freq": self.tx_now.freq},
            "next_tx": [{"slot": p.slot, "text": p.text, "freq": p.freq}
                        for p in sorted(self.pending.values(), key=lambda p: p.slot)],
            "radio": {**self.radio.info(), "keyed": self.radio_keyed}, "audio": self.audio.info(),
            "decoder": {"ms": self.decoder.last_ms, "level_db": self.decoder.last_level_db,
                        "last": self.last_decode},
            "level": self.level,
            "ntp": self.ntp, "clock_dt": self.clock_dt, "uptime": time.time() - self.started,
            "bands": list(FT8_DIAL), "hop": self.cfg["bands"]["hop"],
            "hop_minutes": self.cfg["bands"]["hop_minutes"],
            "hop_mode": self.cfg["bands"]["hop_mode"], "band_check": self.band_check,
            "spacewx": self.wx and {**self.wx, "closed": sorted(self.wx_closed, key=FT8_DIAL.get),
                                    "storm": self._storm()},
            "qso_count": self.store.qso_count(),
            "sim": self.world is not None,
            "psk_upload": bool(self.psk),
        }

    def _log_qso(self, rec):
        if rec.get("freq") is None:
            q = self.seq.qso
            rec["freq"] = self.dial + (q.tx_freq if q else 0)
        qid = self.store.add_qso(rec)
        try:
            from .adif import header, qso_record
            path = os.path.join(self.cfg["server"]["data_dir"], "ft8d_log.adi")
            new = not os.path.exists(path)
            with open(path, "a") as f:
                if new:
                    f.write(header())
                f.write(qso_record(rec))
        except OSError as e:
            log.warning("ADIF append failed: %s", e)
        self.broadcast({"type": "qso_logged", "qso": {**rec, "id": qid}})

    def push_status(self):
        self.broadcast(self.status())

    def snapshot(self):
        return {"status": self.status(),
                "slots": [{"slot": s, "band": b, "decodes": d} for s, b, d in self.recent],
                "events": list(self.events)[-100:],
                "heard_by": self.heard_by}

    # ---- decode path ----------------------------------------------------------------------
    def enrich(self, d):
        m = d.msg
        call = bare(m.frm) if m.frm and "..." not in m.frm else None
        ent = self.cty.lookup(call) if call else None
        known = m.grid or (self.store.grid_of(call) if call else None)
        ll = grid_to_latlon(known) if known else None
        dist = round(distance_km(self.my_ll, ll)) if ll and self.my_ll else None
        r = d.to_dict()
        r.update({
            "band": self.band, "dial": self.dial, "from": call, "grid": m.grid,
            "known_grid": known, "country": ent.name if ent else None,
            "prefix": ent.prefix if ent else None, "cont": ent.cont if ent else None,
            "dist_km": dist, "to_me": m.is_to(self.me),
            "worked": bool(call and self.store.worked(call, self.band)),
            "new_entity": bool(ent and not self.store.worked_entity(ent.prefix)),
            "new_entity_band": bool(ent and not self.store.worked_entity(ent.prefix, self.band)),
        })
        return r

    async def slot_loop(self):
        while True:
            now = time.time()
            slot = int(now // 15 * 15)
            if now > slot + self.decode_at:
                slot += 15
            await sleep_until(slot + self.decode_at)
            if slot in self.tx_slots or (self.tx_now and self.tx_now.slot == slot):
                continue
            asyncio.create_task(self._process(slot))
            for s in [s for s in self.tx_slots if s < slot - 120]:
                self.tx_slots.discard(s)

    async def _process(self, slot):
        band, dial = self.band, self.dial
        try:
            x = await self.audio.slot_audio(slot, self.decode_at - 0.1)
            if x is None:
                return
            q = self.seq.qso
            kw = dict(dxcall=q.call if q and not q.done else None,
                      dxgrid=q.grid if q and not q.done else None,
                      rxfreq=(q.their_freq if q and q.their_freq else 1500))
            deep = asyncio.ensure_future(self.decoder.decode(x, slot, self.me, self.grid, **kw))
            late = None
            if self.fast_depth and self.fast_depth < self.decoder.depth:
                fast = asyncio.ensure_future(
                    self.decoder.decode(x, slot, self.me, self.grid, depth=self.fast_depth, **kw))
                deadline = slot + 15 + FT8_TX_OFFSET_S - 0.3
                done, _ = await asyncio.wait({deep}, timeout=max(0.0, deadline - time.time()))
                if done:
                    fast.cancel()
                    decs = deep.result()
                else:
                    decs = await fast
                    late = deep
            else:
                decs = await deep
        except Exception as e:
            log.exception("decode failed")
            self.event("error", f"decode failed: {e}")
            return
        if band != self.band:
            return
        if late is not None:
            asyncio.create_task(self._late_decodes(slot, band, decs, late))
        if self.cty.refresh():
            home = self.cty.lookup(self.me)
            self.seq.my_cont = home.cont if home else None
        rows = [self.enrich(d) for d in decs]
        self.store.add_decodes(rows)
        self.recent.append((slot, band, rows))
        self.seen.append((slot, band, {r["from"] for r in rows if r["from"] and not r["worked"]}))
        self.last_decode = {"slot": slot, "count": len(rows)}
        if rows:
            self.clock_dt = round(float(np.median([r["dt"] for r in rows])), 2)
        acc = self.slot_rows.pop(slot, None)
        for s in [s for s in self.slot_rows if s < slot]:
            del self.slot_rows[s]
        spec = acc[0] / acc[1] if acc and acc[1] else None
        self.picker.observe(parity(slot), [d.freq for d in decs], spec)
        plan = self.seq.on_decodes(slot, decs, band)
        for row, d in zip(rows, decs):
            row["hunt_reason"] = self.seq.reasons[id(d)]
        self.broadcast({"type": "decodes", "slot": slot, "band": band, "decodes": rows})
        if self.psk:
            self.psk.add(rows, dial)
        if plan:
            self.schedule(plan)
        self.push_status()

    async def _late_decodes(self, slot, band, have, task):
        """The deep pass finished after the TX decision: add what only it found."""
        try:
            more = await task
        except Exception:
            return
        seen = {d.text for d in have}
        extra = [d for d in more if d.text not in seen]
        if not extra or band != self.band:
            return
        rows = [dict(self.enrich(d), hunt_reason="Skipped: arrived after decision") for d in extra]
        self.store.add_decodes(rows)
        for s, b, r in self.recent:
            if s == slot:
                r.extend(rows)
        self.broadcast({"type": "decodes_more", "slot": slot, "band": band, "decodes": rows})
        if self.psk:
            self.psk.add(rows, self.dial)

    # ---- transmit path --------------------------------------------------------------------
    def tx_blocker(self):
        if not self.seq.tx_enabled:
            return "TX not armed"
        if not self.seq.tx_allowed(self.band):
            return f"TX not allowed on {self.band}"
        if self.cfg["auto"].get("require_ntp", True) and self.ntp is False:
            return "system clock not NTP-synchronised"
        if not self.radio.connected:
            return "radio not connected"
        if self.cfg["radio"]["ptt"] == "cat" and self.radio.name == "none":
            return "PTT is CAT but there is no CAT radio"
        return None

    def schedule(self, plan):
        old = self.pending.get(plan.slot)
        self.pending[plan.slot] = plan
        if old is None:
            asyncio.create_task(self._transmit(plan.slot))

    async def _transmit(self, slot):
        lead = float(self.cfg["radio"].get("ptt_lead_s", 0.2))
        await sleep_until(slot - 0.6)
        plan = self.pending.get(slot)
        if plan is None:
            return
        t_audio = slot + FT8_TX_OFFSET_S
        try:
            if time.time() - t_audio > MAX_LATE_S:
                self.event("warn", f"TX skipped (too late for the slot): {plan.text}")
                self.seq.on_tx(plan, False, self.dial)
                return
            why = self.tx_blocker()
            if why:
                self.event("warn", f"TX blocked: {why} - {plan.text}")
                self.seq.on_tx(plan, False, self.dial)
                if why == "radio not connected" or why.startswith("system clock"):
                    self.seq.arm(False)
                return
            if self.tx_now:
                return
            try:
                tones, _ = await asyncio.to_thread(encode, plan.text, self.ft8code)
            except EncodeError as e:
                self.event("error", f"cannot encode {plan.text!r}: {e}")
                self.seq.on_tx(plan, False, self.dial)
                return
            wave = await asyncio.to_thread(ft8_waveform, tones, plan.freq, self.rate, 1.0)
            if self.pending.get(slot) is not plan:
                plan = self.pending.get(slot)
                if plan is None:
                    return
                tones, _ = await asyncio.to_thread(encode, plan.text, self.ft8code)
                wave = await asyncio.to_thread(ft8_waveform, tones, plan.freq, self.rate, 1.0)
            self.tx_slots.add(slot)
            self.tx_now = plan
            self.tx_stop = threading.Event()
            stop = self.tx_stop
            start_at = max(t_audio, time.time() + 0.1)
            self.audio.quiet_until = max(self.audio.quiet_until, start_at + len(wave) / self.rate + 1.0)
            self.push_status()
            play = asyncio.ensure_future(asyncio.to_thread(self.player.play, wave, start_at, stop, plan))
            keyed = False
            ok = False
            meter = None
            try:
                await sleep_until(start_at - lead)
                if self.cfg["radio"]["ptt"] == "cat" and not stop.is_set():
                    await asyncio.to_thread(self.radio.ptt, True)
                    keyed = True
                if self.radio.has_meter:
                    meter = asyncio.create_task(self._read_tx_meter(start_at, stop))
                ok = await asyncio.wait_for(play, timeout=16)
            except (RadioError, asyncio.TimeoutError, OSError, RuntimeError) as e:
                stop.set()
                self.event("error", f"TX failed: {e}")
            finally:
                if meter:
                    meter.cancel()
                if keyed:
                    for _ in range(3):
                        try:
                            await asyncio.to_thread(self.radio.ptt, False)
                            break
                        except RadioError as e:
                            self.event("error", f"PTT release failed: {e}")
                            await asyncio.sleep(0.2)
                self.tx_now = None
            self.store.add_tx(slot, self.band, self.dial, plan.freq, plan.text, plan.reason,
                              *self.tx_power(start_at))
            self.broadcast({"type": "tx", "slot": slot, "text": plan.text, "freq": plan.freq,
                            "ok": bool(ok), "band": self.band})
            self.seq.on_tx(plan, bool(ok), self.dial)
        finally:
            self.pending.pop(slot, None)
            self.push_status()

    def tx_power(self, since):
        """(watts, source) of a transmission that started at `since`: what the radio
        measured, else the power it is set to, else the configured power."""
        r = self.radio
        m = r.meter or {}
        if m.get("w") and m.get("ts", 0) >= since:
            return float(m["w"]), "meter"
        if r.power_w and r.power_pct is not None:
            return float(r.power_w), "radio"
        w = self.cfg["radio"].get("power_w")
        return (float(w), "config") if w else (None, None)

    def store_wx(self, wx):
        rows = [("kp", wx.get("kp_time"), wx.get("kp"), "swpc"),
                ("sfi", wx.get("sfi_time"), wx.get("sfi"), "swpc")]
        i = wx.get("iono")
        if i:
            src = f"kc2g:{i.get('code')}"
            rows += [("muf", i.get("time"), i.get("muf"), src), ("fof2", i.get("time"), i.get("fof2"), src)]
        try:
            self.store.add_wx(rows, wx.get("ts"))
        except (TypeError, ValueError) as e:
            log.info("space weather not stored: %s", e)

    async def _read_tx_meter(self, start_at, stop):
        for at in (2.0, 8.0):
            await sleep_until(start_at + at)
            if stop.is_set():
                return
            try:
                m = await asyncio.to_thread(self.radio.tx_meter)
            except RadioError:
                return
            if m:
                self.radio.meter = {**m, "ts": time.time()}
                self.push_status()

    def halt(self):
        self.seq.halt()
        self.pending.clear()
        self.tx_stop.set()
        self.event("warn", "HALT: transmission stopped, TX disarmed")
        self.push_status()

    # ---- client commands ---------------------------------------------------------------------
    async def control(self, cmd):
        a = cmd.get("action")
        if a == "halt":
            self.halt()
        elif a == "arm":
            on = bool(cmd.get("on"))
            if on:
                why = self.tx_blocker_static()
                if why:
                    raise ValueError(why)
            self.seq.arm(on)
            if not on:
                self.pending.clear()
                self.tx_stop.set()
        elif a == "mode":
            self.seq.set_mode(cmd["mode"])
            if cmd["mode"] == "monitor":
                self.pending = {s: p for s, p in self.pending.items() if p.reason != "CQ"}
        elif a == "band":
            self.hop_manual_until = time.time() + 3600
            await self.set_band(cmd["band"])
        elif a == "call":
            await self._manual_call(cmd)
        elif a == "tx_freq":
            f = int(cmd.get("freq") or 0)
            if f and not 200 <= f <= 2900:
                raise ValueError("TX frequency must be 200-2900 Hz")
            self.seq.tx_freq = f
            self.seq.cq_freq = f or None
            if self.seq.qso and f:
                self.seq.qso.tx_freq = f
        elif a == "settings":
            self._settings(cmd.get("values") or {})
        elif a == "rx_gain":
            await self.set_gain(cmd.get("db"))
        elif a == "tx_power":
            await self.set_power(cmd.get("pct"))
        elif a == "skip":
            if self.seq.qso:
                self.seq._finish("skipped by operator", cooldown=True)
                self.pending.clear()
        elif a == "cq_resume":
            self.seq.cq_paused_until = 0
        else:
            raise ValueError(f"unknown action {a!r}")
        self.push_status()

    def tx_blocker_static(self):
        if not self.seq.tx_allowed(self.band):
            return f"TX is not allowed on {self.band} (allowed: {', '.join(self.cfg['bands']['tx'])})"
        if self.cfg["auto"].get("require_ntp", True) and self.ntp is False:
            return "system clock is not NTP-synchronised"
        if not self.radio.connected:
            return "radio is not connected"
        return None

    def _settings(self, v):
        a = self.cfg["auto"]
        modes = {"hunt_order": ("normal", "farthest"), "hunt_first": ("normal", "dxcc", "grid", "band"),
                 "hunt_country_mode": ("block", "only"), "hunt_continent_mode": ("avoid", "only", "prefer")}
        bounds = {"hunt_daily_limit": 999, "hunt_min_km": 20040}
        changes = {}
        for key in HUNT_DEFAULTS.keys() & v.keys():
            value = v[key]
            if key in modes:
                valid = value in modes[key]
            elif key in bounds:
                valid = type(value) is int and 0 <= value <= bounds[key]
            elif key in ("hunt_countries", "hunt_continents"):
                allowed = CONTINENTS if key == "hunt_continents" else set(self.cty.countries()) | set(a.get(key, []))
                valid = isinstance(value, list) and all(isinstance(x, str) and x in allowed for x in value)
                if valid:
                    value = sorted(set(value))
            else:
                valid = type(value) is bool
            if not valid:
                raise ValueError(f"bad {key}")
            changes[key] = value
        if "cq_modifier" in v:
            mod = str(v["cq_modifier"]).strip().upper()
            if mod and not (mod.isalpha() and len(mod) <= 4 or mod.isdigit() and len(mod) == 3):
                raise ValueError("CQ modifier must be 1-4 letters or 3 digits")
            a["cq_modifier"] = mod
        if "hunt_filter" in v:
            if v["hunt_filter"] not in ("new_band", "new_call", "new_grid", "new_dxcc_band", "new_dxcc"):
                raise ValueError("bad hunt filter")
            a["hunt_filter"] = v["hunt_filter"]
        if "hunt_min_snr" in v:
            a["hunt_min_snr"] = max(-30, min(30, int(v["hunt_min_snr"])))
        if "max_tries" in v:
            a["max_tries"] = max(1, min(15, int(v["max_tries"])))
        if "hop" in v:
            hop = [b for b in v["hop"] if b in FT8_DIAL]
            self.cfg["bands"]["hop"] = hop
        if "hop_minutes" in v:
            self.cfg["bands"]["hop_minutes"] = max(5, int(v["hop_minutes"]))
        if "hop_mode" in v:
            if v["hop_mode"] not in ("rotate", "best"):
                raise ValueError("hop mode must be rotate or best")
            if v["hop_mode"] != self.cfg["bands"]["hop_mode"]:
                self.next_check = 0
            self.cfg["bands"]["hop_mode"] = v["hop_mode"]
        a.update(changes)
        self.event("info", "Settings changed: " + ", ".join(f"{k}={v[k]}" for k in v))

    async def set_gain(self, db):
        r = self.radio
        if not r.gain_range:
            raise ValueError(f"the receive gain of this radio ({r.name}) cannot be set from ft8d")
        if not r.connected:
            raise ValueError("radio is not connected")
        lo, hi = r.gain_range
        try:
            db = int(db)
        except (TypeError, ValueError):
            raise ValueError("RX gain must be a whole number of dB") from None
        if not lo <= db <= hi:
            raise ValueError(f"RX gain must be {lo}-{hi} dB")
        async with self.band_lock:
            old = r.gain_db
            try:
                await asyncio.to_thread(r.set_gain, db)
            except RadioError as e:
                raise ValueError(str(e)) from None
            self.gains[self.band] = db
            self.store.set_setting("rx_gain", self.gains)
        self.event("info", f"RX gain on {self.band}: {old} -> {db} dB")

    async def apply_gain(self):
        """The QDX/QMX forget a gain set over CAT when power-cycled: re-apply ours."""
        r = self.radio
        if not r.gain_range or not r.connected:
            return
        want = self.gains.get(self.band)
        try:
            if want is not None and want != await asyncio.to_thread(r.get_gain):
                await asyncio.to_thread(r.set_gain, want)
        except RadioError as e:
            self.event("warn", f"RX gain {want} dB on {self.band} not applied: {e}")

    async def set_power(self, pct):
        r = self.radio
        if not r.power_settable:
            raise ValueError(f"the output power of this radio ({getattr(r, 'model', None) or r.name}) "
                             "cannot be set from ft8d")
        try:
            pct = float(pct)
        except (TypeError, ValueError):
            raise ValueError("TX power must be a number of %") from None
        if not 1 <= pct <= 100:
            raise ValueError("TX power must be 1-100 %")
        old = r.power_pct
        try:
            await asyncio.to_thread(r.set_power, pct)
        except RadioError as e:
            raise ValueError(str(e)) from None
        was = "?" if old is None else f"{old:g}"
        self.event("info", f"TX power: {was} -> {r.power_pct:g} %"
                           + (f" ({r.power_w:g} W)" if r.power_w else ""))

    async def _manual_call(self, cmd):
        d = None
        for s, b, rows in reversed(self.recent):
            if s == int(cmd["slot"]):
                for r in rows:
                    if r["text"] == cmd["text"] and r["freq"] == int(cmd["freq"]):
                        d = r
        if d is None:
            raise ValueError("that decode is no longer current")
        why = self.tx_blocker_static()
        if why:
            raise ValueError(why)
        from .codec import Decode
        from .message import parse
        dec = Decode(slot=d["slot"], snr=d["snr"], dt=d["dt"], freq=d["freq"], text=d["text"],
                     msg=parse(d["text"]))
        now = time.time()
        cur = int(now // 15 * 15)
        p = 1 - parity(dec.slot)
        slot = cur if parity(cur) == p and now < cur + FT8_TX_OFFSET_S + MAX_LATE_S - 0.3 else None
        if slot is None:
            slot = cur + 15 if parity(cur + 15) == p else cur + 30
        self.pending = {s: pl for s, pl in self.pending.items() if s != slot}
        self.seq.call(dec, self.band, slot)
        plan = self.seq.plan(slot, self.band)
        if plan:
            self.schedule(plan)

    # ---- band ----------------------------------------------------------------------------------
    async def set_band(self, band):
        band = band.lower()
        if band not in FT8_DIAL:
            raise ValueError(f"unknown band {band}")
        async with self.band_lock:
            if self.tx_now:
                self.tx_stop.set()
                await asyncio.sleep(0.5)
            if self.seq.qso and not self.seq.qso.done:
                self.seq._finish("band changed")
            self.pending.clear()
            hz = FT8_DIAL[band]
            if self.radio.connected and self.radio.name != "none":
                try:
                    await asyncio.to_thread(self.radio.set_dial, hz)
                except RadioError as e:
                    self.event("error", f"band change failed: {e}")
                    return
            self.band, self.dial = band, hz
            self.radio.dial = hz
            await self.apply_gain()
            self.picker = FreqPicker()
            self.seq.picker = self.picker
            self.seq.cq_parity = None
            self.seq.cq_freq = None
            self.event("info", f"Band {band} ({hz / 1e6:.3f} MHz)")
            self.push_status()

    # ---- background tasks ------------------------------------------------------------------------
    async def _assert_radio_setup(self):
        fixed = await asyncio.to_thread(self.radio.assert_setup)
        if fixed:
            self.event("warn", "Radio settings put back for FT8: " + ", ".join(fixed))

    def _radio_up(self):
        if self.radio_state != "up":
            down = self.radio_state == "down"
            self.event("good", f"Radio connected ({self.radio.name})" + (
                f" after {_ago(time.time() - self.radio_down_since)} without CAT" if down else ""))
        self.radio_state = "up"
        self.radio_up_since = time.monotonic()
        self.push_status()

    def _radio_down(self, msg, lost=False):
        self.radio.error = msg
        if self.radio_state != "down":
            self.event("error", f"Radio lost: {msg}" if lost else f"Radio: {msg}")
            self.radio_state = "down"
            self.radio_down_since = time.time()
            self.push_status()
        else:
            t, last = self.radio_down_logged
            if msg != last or time.monotonic() - t >= RADIO_QUIET_LOG_S:
                log.info("radio still down: %s", msg)
                self.radio_down_logged = (time.monotonic(), msg)
        note = getattr(self.radio, "restart_note", None)
        if note:
            self.radio.restart_note = None
            if self.radio.restarts == 1 or not self.radio_restart_logged:
                self.event("warn", note)
                self.radio_restart_logged = True
            else:
                log.info("%s", note)

    async def _bring_up_radio(self):
        await asyncio.to_thread(self.radio.open)
        try:
            await self._assert_radio_setup()
            if self.radio.name != "none":
                await asyncio.to_thread(self.radio.set_dial, self.dial)
            self.radio.dial = self.dial
            await self.apply_gain()
        except RadioError:
            self.radio.drop()
            raise

    async def radio_loop(self):
        """Keep CAT up. Only changes of state become events; while the radio does not
        answer, the retries back off up to RADIO_RETRY_S[-1] and are only logged."""
        fails = 0
        while True:
            if not self.radio.connected:
                try:
                    await self._bring_up_radio()
                except RadioError as e:
                    fails += 1
                    self._radio_down(str(e))
                    await asyncio.sleep(RADIO_RETRY_S[min(fails, len(RADIO_RETRY_S)) - 1])
                    continue
                self._radio_up()
            await asyncio.sleep(10)
            if self.tx_now or self.pending or self.radio.name in ("none", "sim"):
                continue
            try:
                await self._assert_radio_setup()
                hz = await asyncio.to_thread(self.radio.get_dial)
                if self.radio.gain_range:
                    await asyncio.to_thread(self.radio.get_gain)
                keyed = await asyncio.to_thread(self.radio.keyed)
                self.radio_keyed = keyed
                if keyed and not self.tx_now and not self.pending:
                    await asyncio.to_thread(self.radio.ptt, False)
                    self.event("error", "Radio was transmitting with nothing scheduled - sent RX")
            except RadioError as e:
                if time.monotonic() - self.radio_up_since > RADIO_STABLE_S:
                    fails = 0
                self.radio.drop()
                self.seq.arm(False)
                self._radio_down(str(e), lost=True)
                continue
            if hz != self.dial:
                b = band_of(hz)
                self.event("warn", f"Dial moved on the radio to {hz / 1e6:.6f} MHz")
                self.dial = hz
                if b:
                    self.band = b
                self.push_status()

    async def housekeeping(self):
        last_prune = 0
        while True:
            await asyncio.sleep(30)
            self.ntp = await asyncio.to_thread(ntp_synced)
            tmo = int(self.cfg["auto"].get("operator_timeout_min") or 0)
            if tmo and self.seq.tx_enabled and time.time() - self.last_client > tmo * 60:
                self.seq.arm(False)
                self.event("warn", f"TX disarmed: no client seen for {tmo} min")
            if time.time() - last_prune > 6 * 3600:
                last_prune = time.time()
                await asyncio.to_thread(self.store.prune, int(self.cfg["server"]["retention_days"]))
            self.push_status()

    async def hop_loop(self):
        while True:
            await asyncio.sleep(5)
            if self.cfg["bands"]["hop_mode"] == "best":
                await self._best_band()
            else:
                await self._rotate()

    def _busy(self):
        return (self.seq.qso and not self.seq.qso.done) or self.tx_now or self.pending

    async def _rotate(self):
        hop = self.cfg["bands"]["hop"]
        want = None
        if hop and time.time() > self.hop_manual_until:
            period = int(self.cfg["bands"]["hop_minutes"]) * 60
            want = hop[int(time.time() // period) % len(hop)]
        if not want or want == self.band:
            self.seq.hold = False
            return
        if self._busy():
            if not self.seq.hold:
                self.seq.hold = True
                who = f" with {self.seq.qso.call}" if self.seq.qso else ""
                self.event("info", f"Band hop to {want} due: finishing the QSO{who} first")
            return
        await self.set_band(want)
        self.seq.hold = False

    def band_score(self, band, since=0, n=8):
        """(distinct stations not worked on `band`, decoded slots) over its last n decoded slots."""
        got = [c for s, b, c in self.seen if b == band and s >= since][-n:]
        return len(set().union(*got)), len(got)

    async def _idle(self, why):
        """Finish any QSO first, starting nothing new. False if the operator took over."""
        manual = self.hop_manual_until
        while self._busy():
            if not self.seq.hold:
                self.seq.hold = True
                self.event("info", f"{why}: finishing the QSO with {self.seq.qso.call} first"
                           if self.seq.qso else f"{why}: finishing the transmission first")
            await asyncio.sleep(2)
            if self.hop_manual_until != manual:
                return False
        return self.hop_manual_until == manual

    def _storm(self):
        kp = self.wx and self.wx.get("kp")
        return kp is not None and kp >= float(self.cfg["spacewx"]["storm_kp"])

    def _weights(self):
        if not self._storm():
            return {}
        return {b: STORM_WEIGHT for b, hz in FT8_DIAL.items() if hz >= 14_000_000}

    def _muf_text(self):
        i = self.wx and self.wx.get("iono")
        return f"MUF {i['muf']:.1f} MHz at {i['name'].split(',')[0]}" if i else "MUF unknown"

    async def _best_band(self):
        """Every hop_minutes: leave out the bands above the ionosonde's MUF, listen to each
        other band for a few slots, then stay where the most stations not worked yet were heard."""
        self.seq.hold = False
        b = self.cfg["bands"]
        cands = [x for x in b["hop"] if x in FT8_DIAL]
        n = int(b["check_slots"])
        now = time.time()
        if len(cands) < 2 or now < self.hop_manual_until or now < self.next_check:
            return
        home = self.band
        live = [x for x in cands if x not in self.wx_closed] or cands
        skipped = [x for x in cands if x not in live]
        if live == [home]:
            self.next_check = now + int(b["hop_minutes"]) * 60
            return
        if home in live and self.band_score(home, now - n * 40, n)[1] < n:
            return
        manual = self.hop_manual_until
        try:
            scores = {}
            if home not in live and len(live) == 1:
                best = live[0]
                why = f"{home} closed ({self._muf_text()}) -> {best}"
            else:
                if home in live:
                    scores[home] = self.band_score(home, n=n)[0]
                for band in live:
                    if band == home:
                        continue
                    if not await self._idle(f"Band check on {band}"):
                        return
                    await self.set_band(band)
                    t0 = time.time()
                    while self.band_score(band, t0, n)[1] < n and time.time() - t0 < n * 15 * 3:
                        await asyncio.sleep(5)
                        if self.band != band or self.hop_manual_until != manual:
                            return
                    scores[band] = self.band_score(band, t0, n)[0]
                best = choose_band(scores, home, self._weights())
                why = (f"Band check, stations not worked yet in {n} slots: "
                       + ", ".join(f"{k} {v}" for k, v in scores.items()) + f" -> {best}")
                if skipped:
                    why += f" ({', '.join(skipped)} closed, {self._muf_text()})"
                if self._storm():
                    why += f" (storm, Kp {self.wx['kp']:g}: 20 m and up counted 30 % less)"
            if best != self.band:
                if not await self._idle(f"Moving to {best}"):
                    return
                await self.set_band(best)
            self.band_check = {"ts": time.time(), "scores": scores, "band": best, "slots": n,
                               "closed": skipped, "storm": self._storm(),
                               "muf": self.wx["iono"]["muf"] if self.wx and self.wx.get("iono") else None}
            self.event("info", why)
        finally:
            self.next_check = time.time() + int(b["hop_minutes"]) * 60
            self.seq.hold = False

    def apply_wx(self, wx):
        """New space weather: work out which bands are closed and react if a hop band
        opened or closed."""
        self.wx = wx
        i = wx.get("iono")
        closed = muf_closed(i["muf"] if i else None, self.wx_closed)
        hop = set(self.cfg["bands"]["hop"])
        shut, opened = (closed - self.wx_closed) & hop, (self.wx_closed - closed) & hop
        self.wx_closed = closed
        if i is None and opened:
            self.event("warn", "No fresh ionosonde data: band checks treat every band as open")
        else:
            for band in sorted(shut, key=FT8_DIAL.get):
                self.event("info", f"{band} closed: {self._muf_text()}")
            for band in sorted(opened, key=FT8_DIAL.get):
                self.event("info", f"{band} open again: {self._muf_text()}")
        if (shut or opened) and self.cfg["bands"]["hop_mode"] == "best":
            self.next_check = 0
        self.push_status()

    async def wx_loop(self):
        from .spacewx import fetch
        w = self.cfg["spacewx"]
        while True:
            try:
                wx = await fetch(self.my_ll, float(w["max_km"]), w["ionosonde"])
                await asyncio.to_thread(self.store_wx, wx)
                old = self.wx or {}
                for k in ("kp", "kp_time", "sfi", "sfi_time"):
                    if wx[k] is None:
                        wx[k] = old.get(k)
                if wx["iono"] is None and old.get("iono") and wx["ts"] - old["iono"]["time"] < 3600:
                    wx["iono"] = old["iono"]
                self.apply_wx(wx)
            except Exception as e:
                log.info("space weather lookup failed: %s", e)
            await asyncio.sleep(600)

    async def heard_loop(self):
        from .pskreporter import fetch_heard
        while True:
            try:
                self.heard_by = await fetch_heard(self.me, self.grid)
                self.broadcast({"type": "heard_by", "items": self.heard_by})
            except Exception as e:
                log.info("pskreporter lookup failed: %s", e)
            await asyncio.sleep(600)

    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.event("info", f"ft8d {__version__} starting: {self.me} {self.grid}, {self.band}, "
                           f"radio={self.radio.name}, audio={self.cfg['audio']['backend']}")
        if self.ntp is False:
            self.event("warn", "System clock is NOT NTP-synchronised - FT8 needs +-1 s")
        if subprocess.run(["pgrep", "-x", "wsjtx"], capture_output=True).returncode == 0 \
                and self.world is None:
            self.event("warn", "WSJT-X is running - it will fight ft8d for the radio and audio")
        self.audio.start()
        if self.cfg["auto"].get("arm_on_start"):
            self.seq.arm(True)
        if self.cfg["pskreporter"].get("upload") and self.world is None:
            from .pskreporter import Uploader
            self.psk = Uploader(self.me, self.grid, self.cfg["pskreporter"].get("antenna", ""))
            asyncio.create_task(self.psk.run())
        tasks = [self.slot_loop, self.radio_loop, self.housekeeping, self.hop_loop, self.forecast_loop, self.hunt_forecast_loop]
        if self.cfg["pskreporter"].get("heard_lookup") and self.world is None:
            tasks.append(self.heard_loop)
        if self.cfg["spacewx"].get("enabled") and self.world is None:
            tasks.append(self.wx_loop)
        self.tasks = [asyncio.create_task(self._supervise(t)) for t in tasks]

    async def hunt_forecast_loop(self):
        while True:
            band = self.band
            hour = int(time.time() // 3600)
            if self.cfg["auto"].get("hunt_open") and (band, hour) not in self.seq.open_cells:
                try:
                    fc = await asyncio.to_thread(self.forecast.forecast, band)
                    self.seq.open_cells = {(band, fc["day"] // 3600 + i): h["cells"]
                                           for i, h in enumerate(fc["hours"]) if i == hour % 24}
                except Exception as e:
                    log.warning("Hunt forecast unavailable: %r", e)
            await asyncio.sleep(15)

    async def forecast_loop(self):
        """Refit the forecast model every hour, away from the slot loop."""
        await asyncio.sleep(30)
        while True:
            try:
                await asyncio.to_thread(self.forecast.refresh, True)
            except Exception as e:
                log.warning("forecast refit failed: %r", e)
            await asyncio.sleep(3600)

    async def _supervise(self, make):
        """Keep a background loop alive: an unexpected error is reported and the loop restarted."""
        last = None
        while True:
            try:
                await make()
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.exception("%s crashed", make.__name__)
                text = f"Internal error in {make.__name__}, restarting it: {e!r}"
                if text != last:
                    self.event("error", text)
                    last = text
                await asyncio.sleep(RESTART_S)

    async def stop(self):
        for t in getattr(self, "tasks", []):
            t.cancel()
        await asyncio.gather(*getattr(self, "tasks", []), return_exceptions=True)
        self.pending.clear()
        self.tx_stop.set()
        if self.tx_now and self.cfg["radio"]["ptt"] == "cat":
            try:
                await asyncio.to_thread(self.radio.ptt, False)
            except RadioError:
                pass
        self.audio.stop()
        self.radio.close()
