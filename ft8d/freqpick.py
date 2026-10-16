"""Choose a clear audio frequency to transmit on, per slot parity."""

from collections import deque

import numpy as np

from .dsp import WATERFALL_HZ


class FreqPicker:
    def __init__(self, lo=400, hi=2700, keep=4):
        self.lo, self.hi = lo, hi
        self.decoded = {0: deque(maxlen=keep), 1: deque(maxlen=keep)}
        self.spec = {0: None, 1: None}

    def observe(self, parity, freqs, spectrum_db=None):
        self.decoded[parity].append(list(freqs))
        if spectrum_db is not None and len(spectrum_db):
            s = np.asarray(spectrum_db, dtype=np.float64)
            prev = self.spec[parity]
            self.spec[parity] = s if prev is None or len(prev) != len(s) else 0.6 * prev + 0.4 * s

    def busy(self, parity):
        return sorted(f for slot in self.decoded[parity] for f in slot)

    def pick(self, parity, prefer=None):
        used = self.busy(parity) or self.busy(1 - parity)
        spec = self.spec[parity] if self.spec[parity] is not None else self.spec[1 - parity]
        if spec is not None:
            spec = spec - np.median(spec)
            bin_hz = WATERFALL_HZ / len(spec)
        best, best_cost = None, None
        for f in range(self.lo, self.hi - 50 + 1, 5):
            cost = 0.0
            for g in used:
                if abs(f - g) < 60:
                    cost += 100.0 - abs(f - g)
            if spec is not None:
                a, b = int(f / bin_hz), int((f + 50) / bin_hz) + 1
                cost += float(np.mean(spec[a:b])) * 2.0
            if prefer is not None:
                cost += abs(f - prefer) * 0.004
            if best_cost is None or cost < best_cost:
                best, best_cost = f, cost
        return best
