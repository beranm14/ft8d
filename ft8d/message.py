"""Parse decoded FT8 message text into its parts, and build the standard QSO messages."""

import re
from dataclasses import dataclass

from .geo import is_grid

CALL_RE = re.compile(r"^(?=.*[0-9])(?=.*[A-Z])[A-Z0-9/]{3,11}$")
REPORT_RE = re.compile(r"^[+-]\d{2}$")
RREPORT_RE = re.compile(r"^R[+-]\d{2}$")
STD_CALL_RE = re.compile(r"^(?=.*[A-Z].*[0-9])[A-Z0-9]?[A-Z0-9][0-9][A-Z]{1,3}(/[PR])?$")


def bare(call):
    return call.strip("<>") if call else call


def is_call(tok):
    t = bare(tok)
    return t == "..." or bool(CALL_RE.match(t))


def is_standard_call(call):
    """True when a callsign fits the 28-bit standard encoding (no compound prefix)."""
    return bool(STD_CALL_RE.match(call or ""))


@dataclass
class Msg:
    text: str
    kind: str              # cq | std | multi | free
    to: str = None         # first callsign (or "CQ")
    frm: str = None        # sender callsign
    cq_mod: str = None     # DX, POTA, EU, 123 ...
    grid: str = None
    extra: str = None      # none | grid | report | rreport | rrr | rr73 | 73 | other
    report: int = None

    def is_to(self, call):
        return self.kind == "std" and bare(self.to) == call

    def is_from(self, call):
        return self.frm is not None and bare(self.frm) == call


def _extra(tok):
    if tok is None:
        return "none", None
    if tok == "RRR":
        return "rrr", None
    if tok == "RR73":
        return "rr73", None
    if tok == "73":
        return "73", None
    if REPORT_RE.match(tok):
        return "report", int(tok)
    if RREPORT_RE.match(tok):
        return "rreport", int(tok[1:])
    if is_grid(tok):
        return "grid", None
    return "other", None


def parse(text):
    text = " ".join(text.upper().split())
    t = text.split(" ")
    if ";" in text:
        return Msg(text, "multi")
    if t[0] in ("CQ", "QRZ") and len(t) >= 2:
        m = Msg(text, "cq", to="CQ")
        if len(t) == 2:
            m.frm = t[1]
        elif len(t) == 3:
            if is_grid(t[2]) and is_call(t[1]):
                m.frm, m.grid = t[1], t[2]
            else:
                m.cq_mod, m.frm = t[1], t[2]
        else:
            m.cq_mod, m.frm = t[1], t[2]
            if is_grid(t[3]):
                m.grid = t[3]
        if not is_call(m.frm):
            return Msg(text, "free")
        m.extra = "grid" if m.grid else "none"
        return m
    if 2 <= len(t) <= 4 and is_call(t[0]) and is_call(t[1]):
        m = Msg(text, "std", to=t[0], frm=t[1])
        if len(t) == 4:
            if t[2] == "R" and is_grid(t[3]):
                m.extra, m.grid = "other", t[3]
                return m
            m.extra = "other"
            return m
        m.extra, m.report = _extra(t[2] if len(t) == 3 else None)
        if m.extra == "grid":
            m.grid = t[2]
        return m
    return Msg(text, "free")


def fmt_report(snr):
    snr = max(-50, min(49, int(round(snr))))
    return f"{snr:+03d}"


def qso_message(step, dx, me, grid4, rst=None):
    """The WSJT-X Tx1..Tx6 messages. Compound calls use the hashed forms ft8code accepts."""
    std = is_standard_call(dx) and is_standard_call(me)
    if step == 6:
        return f"CQ {me} {grid4}" if is_standard_call(me) else f"CQ {me}"
    if std:
        return {
            1: f"{dx} {me} {grid4}",
            2: f"{dx} {me} {fmt_report(rst)}",
            3: f"{dx} {me} R{fmt_report(rst)}",
            4: f"{dx} {me} RR73",
            5: f"{dx} {me} 73",
        }[step]
    if not is_standard_call(me):
        return {
            1: f"<{dx}> {me}",
            2: f"{dx} <{me}> {fmt_report(rst)}",
            3: f"{dx} <{me}> R{fmt_report(rst)}",
            4: f"<{dx}> {me} RR73",
            5: f"<{dx}> {me} 73",
        }[step]
    return {
        1: f"{dx} <{me}>",
        2: f"<{dx}> {me} {fmt_report(rst)}",
        3: f"<{dx}> {me} R{fmt_report(rst)}",
        4: f"{dx} <{me}> RR73",
        5: f"{dx} <{me}> 73",
    }[step]
