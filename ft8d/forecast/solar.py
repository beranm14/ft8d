"""Solar-flux helpers."""

import math


def ssn_from_sfi(sfi):
    """Smoothed sunspot number from the 10.7 cm flux (inverse of the ITU/VOACAP regression
    SFI = 63.7 + 0.728 R + 0.00089 R^2)."""
    c = 63.7 - float(sfi)
    if c >= 0:
        return 0.0
    a, b = 0.00089, 0.728
    return (-b + math.sqrt(b * b - 4 * a * c)) / (2 * a)
