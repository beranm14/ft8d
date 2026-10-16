"""Offline end-to-end run: SimWorld audio -> real jt9 -> Sequencer -> back into SimWorld.

No clock, no radio: each loop iteration is one 15 s slot. Usage:
    python -m tests.sim_qso_run cq 40
    python -m tests.sim_qso_run hunt 40
"""

import asyncio
import os
import sys
import tempfile

from ft8d import config
from ft8d.codec import Decoder
from ft8d.cty import Cty
from ft8d.freqpick import FreqPicker
from ft8d.sequencer import Sequencer, parity
from ft8d.sim import SimWorld
from ft8d.store import Store


async def run(mode, nslots, seed=1, verbose=True):
    cfg = config.load()
    cfg["station"].update(callsign="PA9XYZ", grid="JO22DB")
    cfg["auto"]["mode"] = mode
    tmp = tempfile.mkdtemp(prefix="ft8d-sim-")
    store = Store(os.path.join(tmp, "t.db"))
    events, logged = [], []

    def on_event(level, text):
        events.append((level, text))
        if verbose:
            print(f"      [{level}] {text}")

    def on_log(q):
        store.add_qso(q)
        logged.append(q)

    seq = Sequencer(cfg, store, Cty(), FreqPicker(), on_event, on_log)
    seq.arm(True)
    world = SimWorld("PA9XYZ", seed=seed)
    dec = Decoder(os.path.join(tmp, "jt9"), depth=2)
    slot = 1_800_000_000
    pending = None
    for _ in range(nslots):
        if pending and pending.slot == slot:
            world.hear(slot, pending.text, pending.freq)
            seq.on_tx(pending, True, 14_074_000)
            if verbose:
                print(f"{slot % 3600:5d} TX  {pending.freq:4d}  {pending.text}")
            pending = None
        else:
            x = world.audio(slot)
            decs = await dec.decode(x, slot, "PA9XYZ", "JO22DB",
                                    dxcall=seq.qso.call if seq.qso else None)
            seq.picker.observe(parity(slot), [d.freq for d in decs])
            if verbose:
                for d in decs:
                    if "PA9XYZ" in d.text:
                        print(f"{slot % 3600:5d} RX  {d.freq:4d}  {d.snr:+3d}  {d.text}")
            pending = seq.on_decodes(slot, decs, "20m")
        slot += 15
    return logged, events


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "cq"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    logged, _ = asyncio.run(run(mode, n))
    print(f"\n{len(logged)} QSOs logged:")
    for q in logged:
        print(f"  {q['call']:10s} {q['grid'] or '':6s} sent {q['rst_sent']} rcvd {q['rst_rcvd']} "
              f"{q['country']}  {q['dist_km']} km  role={q['role']}")
