"""VOACAP predictions per cell of the polar grid, from the packaged lookup table."""

import datetime

import numpy as np

from .. import voacap_lookup as vl
from .cells import N_CELLS, RINGS_KM


class VoacapGrid:
    def __init__(self, table):
        self.table = table
        self.bands = set(table.bands)
        self._cache = {}

    @classmethod
    def load(cls, path=None):
        return cls(vl.load(path))

    def _key(self, band, t, ssn):
        d = datetime.datetime.fromtimestamp(t + 1800, datetime.timezone.utc)
        return band, d.month, round(ssn), d.hour

    def _cells(self, band, t, ssn):
        d = datetime.datetime.fromtimestamp(t + 1800, datetime.timezone.utc)
        hour = d.hour + d.minute / 60.0 - 0.5
        out = np.empty((3, N_CELLS))
        for c in range(N_CELLS):
            ring, sector = divmod(c, 8)
            out[:, c] = vl.lookup(self.table, band, d.month, ssn, hour % 24, sector * 45.0, RINGS_KM[ring])
        return out

    def _get(self, band, t, ssn):
        if band not in self.bands:
            return None
        k = self._key(band, t, ssn)
        if k not in self._cache:
            self._cache[k] = self._cells(band, t, ssn)
        return self._cache[k]

    def snr(self, band, t, ssn):
        """Predicted SNR (dB in 2500 Hz, 1 kW, isotropic antennas) per cell, or None for a band the
        table does not cover."""
        c = self._get(band, t, ssn)
        return None if c is None else c[0]

    def reliability(self, band, t, ssn):
        c = self._get(band, t, ssn)
        return None if c is None else c[1]

    def mufday(self, band, t, ssn):
        c = self._get(band, t, ssn)
        return None if c is None else c[2]
