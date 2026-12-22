"""The QSO brain: turns each slot's decodes into the next transmission.

Pure logic - no timing, audio or radio. The engine calls `on_decodes()` after every
slot it received, and `on_tx()` after every slot it transmitted."""

import time
from dataclasses import dataclass, field

from .forecast.cells import cell_of
from .geo import bearing_deg, distance_km, grid_to_latlon
from .message import bare, fmt_report, is_standard_call, qso_message

CONTINENTS = {"EU", "NA", "SA", "AF", "AS", "OC", "AN"}
STEP_NAMES = {1: "calling", 2: "report", 3: "roger+report", 4: "RR73", 5: "73"}


def parity(slot):
    return (int(slot) // 15) % 2


@dataclass
class TxPlan:
    slot: int
    text: str
    freq: int
    reason: str
    call: str = None
    step: int = None


@dataclass
class Qso:
    call: str
    role: str                 # "cq": they answered us   "answer": we called them
    parity: int               # our TX parity
    step: int                 # next message we send, Tx1..Tx5
    tx_freq: int
    band: str
    grid: str = None
    their_freq: int = None
    their_snr: int = None
    rst_sent: int = None
    rst_rcvd: int = None
    tries: int = 0
    busy: int = 0
    heard: bool = False       # heard from them in the last received slot
    logged: bool = False
    done: str = None          # reason, once finished
    auto: bool = True
    start: float = field(default_factory=time.time)
    dial: int = None
    entity: object = None
    dist_km: float = None

    def summary(self):
        return {"call": self.call, "grid": self.grid, "role": self.role, "step": self.step,
                "step_name": STEP_NAMES.get(self.step), "tries": self.tries,
                "rst_sent": None if self.rst_sent is None else fmt_report(self.rst_sent),
                "rst_rcvd": None if self.rst_rcvd is None else fmt_report(self.rst_rcvd),
                "tx_freq": self.tx_freq, "their_freq": self.their_freq,
                "their_snr": self.their_snr, "parity": self.parity, "logged": self.logged,
                "country": self.entity.name if self.entity else None,
                "dist_km": self.dist_km, "start": self.start, "auto": self.auto}


class Sequencer:
    def __init__(self, cfg, store, cty, picker, on_event=None, on_log=None):
        self.cfg = cfg
        self.store = store
        self.cty = cty
        self.picker = picker
        self.on_event = on_event or (lambda level, text: None)
        self.on_log = on_log or (lambda q: None)
        st = cfg["station"]
        self.me = st["callsign"].upper()
        self.grid = st["grid"].upper()
        self.my_ll = grid_to_latlon(self.grid)
        ent = cty.lookup(self.me)
        self.my_cont = ent.cont if ent else None
        a = cfg["auto"]
        self.mode = a["mode"]
        self.tx_enabled = False
        self.tx_freq = int(a.get("tx_freq") or 0)      # 0 = pick a clear one
        self.qso = None
        self.callers = []           # (decode) messages to us from the last received slot
        self.cqs = []               # CQ decodes from the last received slot
        self.last_rx_slot = None
        self.cq_parity = None
        self.cq_freq = None
        self.cq_unanswered = 0
        self.cq_paused_until = 0
        self.open_cells = {}
        self.busy_calls = set()
        self.reasons = {}
        self.cooldown = {}
        self.recent_logged = {}
        self.now = time.time()
        self.hold = False

    # ---- helpers -------------------------------------------------------------------
    def event(self, level, text):
        self.on_event(level, text)

    def set_mode(self, mode):
        if mode not in ("monitor", "hunt", "cq"):
            raise ValueError(mode)
        if mode != self.mode:
            self.mode = mode
            self.cq_parity = None
            self.cq_freq = None
            self.cq_unanswered = 0
            self.cq_paused_until = 0
            self.event("info", f"Mode: {mode}")

    def arm(self, on):
        on = bool(on)
        if on != self.tx_enabled:
            self.tx_enabled = on
            self.event("warn" if on else "info", "TX armed" if on else "TX disarmed")
        if not on and self.qso and not self.qso.done:
            self._finish("TX disarmed")
            self.qso = None

    def halt(self):
        self.arm(False)
        self.cq_parity = None

    def _grid4(self):
        return self.grid[:4]

    def _dist(self, grid):
        ll = grid_to_latlon(grid) if grid else None
        if ll and self.my_ll:
            return round(distance_km(self.my_ll, ll))
        return None

    def _max_tries(self, step):
        a = self.cfg["auto"]
        return {4: 2, 5: 2}.get(step, int(a["max_tries"]))

    def tx_allowed(self, band):
        return band in self.cfg["bands"]["tx"]

    # ---- incoming -------------------------------------------------------------------
    def on_decodes(self, slot, decodes, band):
        """Absorb a received slot. Returns the TxPlan for slot+15, or None."""
        self.last_rx_slot = slot
        self.now = slot + 15
        self.reasons = {id(d): "Skipped: uncertain decode" for d in decodes}
        decodes = [d for d in decodes if "?" not in (getattr(d, "ap", "") or "")]
        for c, until in list(self.cooldown.items()):
            if until < self.now:
                del self.cooldown[c]
        self.busy_calls = {bare(d.msg.frm) for d in decodes
                           if d.msg.kind == "std" and d.msg.frm and not d.msg.is_to(self.me)}
        self.callers = [d for d in decodes if d.msg.is_to(self.me) and d.msg.frm
                        and "..." not in d.msg.frm
                        and d.msg.extra in ("grid", "none", "report", "rreport")]
        self.cqs = [d for d in decodes if d.msg.kind == "cq"]
        for d in decodes:
            if self.qso and d.msg.is_from(self.qso.call) and d.msg.is_to(self.me):
                reason = "Current contact"
            elif d not in self.callers and d.msg.kind != "cq":
                reason = "Skipped: neither CQ nor calling us"
            elif not self.tx_enabled or not self.tx_allowed(band):
                reason = "Skipped: TX disabled on this band"
            elif self.hold:
                reason = "Skipped: on hold"
            elif self.mode == "monitor" or (self.mode == "cq" and d.msg.kind == "cq"):
                reason = "Skipped: mode " + self.mode
            else:
                reason = "Skipped: active contact or direct caller takes priority"
            self.reasons[id(d)] = reason
        q = self.qso
        if q and not q.done:
            self._advance(q, decodes)
        return self.plan(slot + 15, band)

    def _advance(self, q, decodes):
        mine = [d for d in decodes if d.msg.is_from(q.call) and d.msg.is_to(self.me)]
        if not mine and q.their_freq is not None:
            anon = [d for d in decodes if d.msg.is_to(self.me) and bare(d.msg.frm) == "..."
                    and abs(d.freq - q.their_freq) <= 30]
            if len(anon) == 1:
                mine = anon
        others =[d for d in decodes if d.msg.is_from(q.call) and not d.msg.is_to(self.me)
                  and d.msg.kind == "std"]
        q.heard = bool(mine)
        if not mine:
            if others:
                q.busy += 1
            return
        order = {"none": 1, "grid": 1, "report": 2, "rreport": 3, "rrr": 4, "rr73": 4, "73": 5}
        d = max(mine, key=lambda d: order.get(d.msg.extra, 0))
        q.their_freq, q.their_snr = d.freq, d.snr
        if d.msg.grid:
            q.grid = d.msg.grid
            q.dist_km = self._dist(q.grid)
        ex = d.msg.extra
        before = q.step
        if ex in ("grid", "none"):
            if q.step <= 2:
                q.step = 2
                if q.rst_sent is None:
                    q.rst_sent = d.snr
        elif ex == "report":
            q.rst_rcvd = d.msg.report
            if q.rst_sent is None:
                q.rst_sent = d.snr
            if q.step <= 3:
                q.step = 3
        elif ex == "rreport":
            q.rst_rcvd = d.msg.report
            if q.rst_sent is None:
                q.rst_sent = d.snr
            if q.step <= 4:
                q.step = 4
        elif ex in ("rrr", "rr73"):
            if q.step < 5:
                q.step = 5
            self._log(q)
        elif ex == "73":
            if q.rst_sent is not None and q.rst_rcvd is not None:
                self._log(q)
            self._finish("73 received")
            return
        if q.step != before:
            q.tries = 0
            self.event("info", f"{q.call}: {d.text}  ->  next {STEP_NAMES[q.step]}")

    # ---- planning -------------------------------------------------------------------
    def plan(self, slot, band):
        if not self.tx_enabled or not self.tx_allowed(band):
            return None
        p = parity(slot)
        q = self.qso
        if q and q.done:
            self.qso = q = None
        if q:
            if q.band != band:
                self._finish("band changed")
                self.qso = q = None
            elif q.parity != p:
                return None
            else:
                plan = self._qso_plan(q, slot)
                if plan:
                    return plan
                self.qso = q = None
        return self._next_action(slot, band, p)

    def _qso_plan(self, q, slot):
        if q.step in (4, 5) and q.tries >= 1 and not q.heard:
            self._finish("complete")
            return None
        if q.step == 1 and q.busy >= 2:
            self._finish("they are working someone else", cooldown=True)
            return None
        if q.tries >= self._max_tries(q.step):
            if q.step >= 4 or q.logged:
                self._finish("complete")
            else:
                self._finish(f"no answer after {q.tries} tries", cooldown=True)
            return None
        rst = q.rst_sent if q.rst_sent is not None else (q.their_snr or -10)
        text = qso_message(q.step, q.call, self.me, self._grid4(), rst)
        return TxPlan(slot=slot, text=text, freq=q.tx_freq, call=q.call, step=q.step,
                      reason=f"QSO {q.call}: {STEP_NAMES[q.step]}")

    def _next_action(self, slot, band, p):
        if self.hold:
            return None
        a = self.cfg["auto"]
        if self.mode in ("cq", "hunt") and self.callers:
            last_p = parity(self.last_rx_slot) if self.last_rx_slot is not None else None
            if last_p == 1 - p:
                best = self._best_caller(band)
                if best:
                    return self._start_from(best, band, p, role="cq", auto=True, slot=slot)
        if self.mode == "hunt" and self.cqs:
            last_p = parity(self.last_rx_slot) if self.last_rx_slot is not None else None
            if last_p == 1 - p:
                best = self._best_cq(band)
                if best:
                    return self._start_from(best, band, p, role="answer", auto=True, slot=slot)
        if self.mode == "cq":
            return self._cq(slot, band, p, a)
        return None

    def _cq(self, slot, band, p, a):
        now = slot
        if now < self.cq_paused_until:
            return None
        if self.cq_parity is None:
            want = a.get("cq_parity", "auto")
            self.cq_parity = {"even": 0, "odd": 1}.get(want, p)
            self.cq_freq = None
        if p != self.cq_parity:
            return None
        limit = int(a.get("cq_watchdog", 20))
        if limit and self.cq_unanswered >= limit:
            pause = int(a.get("cq_pause_min", 10))
            self.cq_paused_until = now + pause * 60
            self.cq_unanswered = 0
            self.cq_freq = None
            self.event("warn", f"CQ paused for {pause} min: no answer to {limit} CQs")
            return None
        if self.cq_freq is None:
            self.cq_freq = self.tx_freq or self.picker.pick(p, prefer=1500)
            self.event("info", f"Calling CQ on {self.cq_freq} Hz ({'even' if p == 0 else 'odd'})")
        mod = (a.get("cq_modifier") or "").strip().upper()
        if mod and is_standard_call(self.me):
            text = f"CQ {mod} {self.me} {self._grid4()}"
        else:
            text = qso_message(6, None, self.me, self._grid4())
        return TxPlan(slot=slot, text=text, freq=self.cq_freq, reason="CQ")

    # ---- choosing who to work --------------------------------------------------------
    def _score(self, call, grid, snr, band):
        ent = self.cty.lookup(call)
        score = snr * 2.0
        if ent and not self.store.worked_entity(ent.prefix):
            score += 1000
        elif ent and not self.store.worked_entity(ent.prefix, band):
            score += 500
        if grid and not self.store.worked_square(grid, band):
            score += 100
        if not self.store.worked(call, band):
            score += 50
        dist = self._dist(grid or self.store.grid_of(call))
        if dist:
            score += dist / 100.0
        return score, ent

    def _load_day(self):
        a = self.cfg["auto"]
        if a.get("hunt_daily_limit") or a.get("hunt_skip_today"):
            self.day_calls, self.day_entities = self.store.worked_day(self.now)

    def _hunt_exclusion(self, call, ent):
        a = self.cfg["auto"]
        if a.get("hunt_busy") and call in self.busy_calls:
            return "answering another station"
        if a.get("hunt_skip_today") and call in self.day_calls:
            return "already worked today"
        countries = a.get("hunt_countries")
        continents = a.get("hunt_continents")
        mode = a.get("hunt_continent_mode", "avoid")
        limit = a.get("hunt_daily_limit")
        if not ent and (countries or limit or (continents and mode != "prefer")):
            return "unknown country"
        if countries:
            only = a.get("hunt_country_mode") == "only"
            if (ent.name in countries) != only:
                return "outside country list" if only else "country on blocklist"
        matches = bool(ent and continents and ent.cont in continents)
        if continents and mode != "prefer" and matches != (mode == "only"):
            return "continent excluded"
        if limit and self.day_entities[ent.prefix] >= limit:
            return "daily country limit"
        return None

    def _best_caller(self, band):
        if self.mode == "hunt":
            self._load_day()
        best, best_s = None, None
        for d in self.callers:
            self.reasons[id(d)] = "Skipped: lower caller priority"
            call = bare(d.msg.frm)
            if self.qso and call == self.qso.call:
                continue
            s, ent = self._score(call, d.msg.grid, d.snr, band)
            if self.mode == "hunt":
                excluded = self._hunt_exclusion(call, ent)
                if excluded:
                    self.reasons[id(d)] = "Skipped: " + excluded
                    continue
            if best_s is None or s > best_s:
                best, best_s = d, s
        if best:
            self.reasons[id(best)] = "Chosen: calling us"
        return best

    def cq_acceptable(self, d):
        mod = d.msg.cq_mod
        if not mod:
            return True
        mod = mod.upper()
        if mod == "DX":
            ent = self.cty.lookup(bare(d.msg.frm))
            return bool(ent and self.my_cont and ent.cont != self.my_cont)
        if mod in CONTINENTS:
            return mod == self.my_cont
        if self.cfg["auto"].get("hunt_directed"):
            home = self.cty.lookup(self.me)
            return bool(home and mod == home.prefix)
        return mod in {m.upper() for m in self.cfg["auto"].get("hunt_cq_mods", [])}

    def _rank_cq(self, d, band):
        a = self.cfg["auto"]
        call = bare(d.msg.frm)
        far = a.get("hunt_order") == "farthest"
        if not call or "..." in call or call == self.me:
            return None, "unknown or own call"
        if call in self.cooldown:
            return None, "retry cooldown"
        if d.snr < int(a.get("hunt_min_snr", -20)) and not (far and a.get("hunt_ignore_snr")):
            return None, "below minimum SNR"
        if not self.cq_acceptable(d):
            return None, "directed CQ outside target"
        if self.store.worked(call, band) and not a.get("hunt_dupes"):
            return None, "already worked on band"
        km = self._dist(d.msg.grid)
        minimum = a.get("hunt_min_km", 0)
        if (far or minimum) and km is None:
            return None, "no CQ grid for distance"
        if minimum and km < minimum:
            return None, "below minimum distance"
        score, ent = self._score(call, d.msg.grid, d.snr, band)
        excluded = self._hunt_exclusion(call, ent)
        if excluded:
            return None, excluded
        filt = a.get("hunt_filter")
        if filt == "new_dxcc" and (not ent or self.store.worked_entity(ent.prefix)):
            return None, "no new DXCC"
        if filt == "new_dxcc_band" and (not ent or self.store.worked_entity(ent.prefix, band)):
            return None, "no new DXCC on band"
        if filt == "new_grid" and (not d.msg.grid or self.store.worked_square(d.msg.grid, band)):
            return None, "no new grid on band"
        if filt == "new_call" and self.store.worked(call):
            return None, "already worked"
        first = a.get("hunt_first")
        new = bool((first == "dxcc" and ent and not self.store.worked_entity(ent.prefix))
                   or (first == "grid" and d.msg.grid and not self.store.worked_square(d.msg.grid))
                   or (first == "band" and not self.store.worked(call, band)))
        preferred = bool(ent and a.get("hunt_continent_mode") == "prefer"
                         and ent.cont in a.get("hunt_continents", []))
        opening = 0
        if a.get("hunt_open") and km is not None:
            cells = self.open_cells.get((band, int(self.now // 3600)))
            if cells:
                az = bearing_deg(self.my_ll, grid_to_latlon(d.msg.grid))
                opening = cells[cell_of(az, km)]
        parts = []
        if new:
            parts.append("new " + first)
        if preferred:
            parts.append("preferred " + ent.cont)
        if opening:
            parts.append(f"forecast {opening:g}")
        if far:
            parts.append(f"{km} km")
        parts.append(f"score {score:.1f}")
        return (new, preferred, opening, km if far else 0, score), ", ".join(parts)

    def _best_cq(self, band):
        self._load_day()
        best, best_rank = None, None
        for d in self.cqs:
            rank, why = self._rank_cq(d, band)
            if rank is None:
                self.reasons[id(d)] = "Skipped: " + why
                continue
            self.reasons[id(d)] = "Skipped: lower priority, " + why
            if best_rank is None or rank > best_rank:
                best, best_rank, best_why = d, rank, why
        if best:
            self.reasons[id(best)] = "Chosen: " + best_why
        return best

    def _start_from(self, d, band, p, role, auto, slot):
        call = bare(d.msg.frm)
        ex = d.msg.extra if d.msg.is_to(self.me) else None
        step = {"grid": 2, "none": 2, "report": 3, "rreport": 4}.get(ex, 1)
        if role == "cq" and self.cq_freq:
            freq = self.cq_freq
        else:
            freq = self.tx_freq or self.picker.pick(p, prefer=self.cq_freq or d.freq)
        grid = d.msg.grid or self.store.grid_of(call)
        q = Qso(call=call, role=role, parity=p, step=step, tx_freq=freq, band=band, grid=grid,
                their_freq=d.freq, their_snr=d.snr, auto=auto, start=slot,
                entity=self.cty.lookup(call), dist_km=self._dist(grid))
        if step >= 2:
            q.rst_sent = d.snr
        if ex in ("report", "rreport"):
            q.rst_rcvd = d.msg.report
        last = self.recent_logged.get(call)
        if last and last[0] == band and self.now - last[1] < 600:
            q.logged = True
        self.qso = q
        self.cq_unanswered = 0
        what = q.entity.name if q.entity else "?"
        dist = f", {q.dist_km} km" if q.dist_km else ""
        self.event("info", f"{'Answering' if role == 'answer' else 'Working'} {call} "
                           f"({what}{dist}, {d.snr:+d} dB) - {d.text}")
        return self._qso_plan(q, slot)

    def call(self, d, band, slot_now):
        """Manual pick from the client: like a double-click in WSJT-X."""
        call = bare(d.msg.frm)
        if not call or "..." in call or call == self.me:
            raise ValueError("no usable callsign in that message")
        if self.qso and not self.qso.done:
            self._finish("replaced by manual call")
        their_p = parity(d.slot)
        p = 1 - their_p
        role = "cq" if d.msg.is_to(self.me) else "answer"
        self.tx_enabled = True
        self.qso = None
        self._start_from(d, band, p, role=role, auto=False, slot=slot_now)
        self.qso.tries = 0
        self.event("warn", f"Manual call: {call} (TX armed)")

    # ---- transmit feedback ----------------------------------------------------------------
    def on_tx(self, plan, sent, dial):
        if not sent:
            return
        self.now = plan.slot + 13
        q = self.qso
        if plan.reason == "CQ":
            self.cq_unanswered += 1
            return
        if not q or q.call != plan.call:
            return
        q.tries += 1
        q.dial = dial
        if plan.step == 4:
            self._log(q)

    # ---- ending ------------------------------------------------------------------------------
    def _log(self, q):
        if q.logged or q.rst_sent is None or q.rst_rcvd is None:
            return
        q.logged = True
        self.recent_logged[q.call] = (q.band, self.now)
        dial = getattr(q, "dial", None)
        rec = {
            "start": int(q.start), "end": int(self.now), "call": q.call, "grid": q.grid,
            "band": q.band, "freq": (dial + q.tx_freq) if dial else None, "mode": "FT8",
            "rst_sent": fmt_report(q.rst_sent), "rst_rcvd": fmt_report(q.rst_rcvd),
            "my_call": self.me, "my_grid": self.grid,
            "country": q.entity.name if q.entity else None,
            "prefix": q.entity.prefix if q.entity else None,
            "cont": q.entity.cont if q.entity else None, "dist_km": q.dist_km,
            "role": q.role, "auto": int(q.auto), "comment": None,
        }
        self.on_log(rec)
        self.event("good", f"QSO logged: {q.call} {q.grid or ''} {q.band} "
                           f"sent {rec['rst_sent']} rcvd {rec['rst_rcvd']}")

    def _finish(self, reason, cooldown=False):
        q = self.qso
        if not q or q.done:
            return
        q.done = reason
        if cooldown and not q.logged:
            self.cooldown[q.call] = self.now + int(self.cfg["auto"].get("hunt_retry_min", 15)) * 60
        lvl = "info" if q.logged or reason == "complete" else "warn"
        self.event(lvl, f"QSO with {q.call} ended: {reason}" + ("" if q.logged else " (not logged)"))
