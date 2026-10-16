"""python -m ft8d.bench - can this computer decode a busy slot in time to reply?

Times WSJT-X's jt9 on a synthetic slot with about 40 signals at each depth and
prints [decoder] settings to use."""

import asyncio
import tempfile
import time

from .codec import Decoder
from .sim import SimWorld

SLOT = 1_800_000_000
REPLY_BY = 15.3          # seconds into the slot: results needed for an on-time reply
OVERHEAD = 0.3           # cutting and resampling the slot audio
LAST_DECODE_AT = 13.6
FIRST_DECODE_AT = 12.6   # earlier than this drops the last sync block of weak signals


def measure():
    world = SimWorld("PA9XYZ", seed=7, n_cq=20, n_callers=0, fillers=20)
    x = world.audio(SLOT, LAST_DECODE_AT)
    out = {}
    with tempfile.TemporaryDirectory() as d:
        for depth in (1, 2, 3):
            dec = Decoder(d, depth=depth)
            t0 = time.monotonic()
            n = len(asyncio.run(dec.decode(x, SLOT, "PA9XYZ", "JO22DB")))
            out[depth] = (time.monotonic() - t0, n)
    return out


def recommend(times):
    """Quick pass: the deepest depth that is back in time when decoding at 13.6 s;
    on slow machines depth 1, decoding earlier. Deep pass: the deepest depth done
    within 6 s (its extra decodes are added after the reply has been decided)."""
    budget = REPLY_BY - OVERHEAD
    fits = [d for d, (t, _) in times.items() if budget - t >= LAST_DECODE_AT]
    if fits:
        fast, decode_at = max(fits), LAST_DECODE_AT
    elif budget - times[1][0] >= FIRST_DECODE_AT:
        fast, decode_at = 1, round(budget - times[1][0], 1)
    else:
        return None
    deep = max([d for d, (t, _) in times.items() if t <= 6.0] or [fast])
    if deep <= fast:
        return {"depth": fast, "fast_depth": 0, "decode_at_s": decode_at}
    return {"depth": deep, "fast_depth": fast, "decode_at_s": decode_at}


def main():
    times = measure()
    for d, (t, n) in times.items():
        print(f"jt9 depth {d}: {t:4.1f} s for a busy slot ({n} decodes)")
    rec = recommend(times)
    if rec is None:
        print("\nToo slow to reply in the next slot even at depth 1. Use Monitor mode "
              "(receive, log, PSK Reporter), or a faster computer for Hunt/CQ.")
        return 1
    print("\nRecommended config.toml:\n[decoder]")
    for k, v in rec.items():
        print(f"{k} = {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
