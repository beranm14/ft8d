"""DXCC entity lookup from a cty.dat file (the one WSJT-X ships)."""

import os
import re
import time
from dataclasses import dataclass, replace

DEFAULT_PATHS = ["/usr/share/wsjtx/cty.dat", "/usr/local/share/wsjtx/cty.dat"]

# suffixes that never change the entity
_IGNORED_SUFFIX = {"P", "M", "MM", "AM", "QRP", "R", "A", "B", "LH", "J", "T"}
_OVERRIDE_RE = re.compile(r"\(\d+\)|\[\d+\]|<[^>]*>|\{[^}]*\}|~[^~]*~")


@dataclass(frozen=True)
class Entity:
    name: str
    prefix: str
    cont: str
    cq: int
    itu: int
    lat: float
    lon: float


class Cty:
    def __init__(self, path=None):
        self.prefixes = {}
        self.exact = {}
        self.maxlen = 1
        self.paths = [path] if path else DEFAULT_PATHS
        self._signature = None
        self._next_check = 0
        self.refresh()

    def countries(self):
        names = {e.name for e in self.prefixes.values()}
        names.update(e.name for e in self.exact.values())
        return sorted(names)

    def refresh(self):
        now = time.monotonic()
        if now < self._next_check:
            return False
        self._next_check = now + 3600
        for path in self.paths:
            try:
                with open(path, encoding="latin-1") as f:
                    st = os.fstat(f.fileno())
                    signature = path, st.st_ino, st.st_mtime_ns, st.st_size
                    if signature == self._signature:
                        return False
                    self._parse(f.read())
                self._signature = signature
                return True
            except (OSError, ValueError):
                continue
        return False

    def _parse(self, text):
        prefixes, exact = {}, {}
        if not text.rstrip().endswith(";"):
            raise ValueError("Incomplete country file")
        for block in text.split(";"):
            block = block.strip()
            if not block:
                continue
            head, _, body = block.partition("\n")
            f = [x.strip() for x in head.split(":")]
            if len(f) < 8 or not f[0] or not body.strip():
                raise ValueError("Invalid country record")
            ent = Entity(name=f[0], prefix=f[7].lstrip("*"), cont=f[3],
                         cq=int(f[1]), itu=int(f[2]),
                         lat=float(f[4]), lon=-float(f[5]))
            for tok in body.replace("\n", "").split(","):
                override = re.search(r"\{([A-Z]{2})\}", tok)
                match = replace(ent, cont=override[1]) if override else ent
                tok = _OVERRIDE_RE.sub("", tok.strip())
                if not tok:
                    continue
                if tok.startswith("="):
                    exact[tok[1:]] = match
                else:
                    prefixes[tok] = match
        if not prefixes and not exact:
            raise ValueError("Empty country file")
        self.maxlen = max(map(len, prefixes), default=1)
        self.prefixes, self.exact = prefixes, exact

    def _match(self, s):
        for n in range(min(len(s), self.maxlen), 0, -1):
            e = self.prefixes.get(s[:n])
            if e:
                return e
        return None

    def lookup(self, call):
        if not call:
            return None
        call = call.strip("<>").upper()
        if call in self.exact:
            return self.exact[call]
        if "/" in call:
            parts = [p for p in call.split("/") if p and p not in _IGNORED_SUFFIX
                     and not (len(p) == 1 and p.isdigit())]
            if not parts:
                return None
            if len(parts) == 1:
                base = parts[0]
            else:
                # the shorter part is the location prefix (I/PA9XYZ, W1AW/KH6)
                base = min(parts[:2], key=len)
                if base in self.exact:
                    return self.exact[base]
                e = self._match(base)
                if e:
                    return e
                base = max(parts[:2], key=len)
            if base in self.exact:
                return self.exact[base]
            return self._match(base)
        return self._match(call)
