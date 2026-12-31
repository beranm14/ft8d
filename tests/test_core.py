"""python -m unittest discover -s tests -v"""

import asyncio
import sys
import os
import tempfile
import time
import unittest

import numpy as np

from ft8d import adif, config
from ft8d.audio import Capture
from ft8d.codec import Decoder, encode, parse_jt9_output
from ft8d.cty import Cty
from ft8d.dsp import ft8_waveform, resample_to_12k
from ft8d.freqpick import FreqPicker
from ft8d.geo import distance_km, grid_to_latlon, latlon_to_grid
from ft8d.message import parse, qso_message
from ft8d.sequencer import Sequencer
from ft8d.store import Store

CTY_PATH = os.path.join(os.path.dirname(__file__), "data", "cty.dat")


class MessageTests(unittest.TestCase):
    def test_cq(self):
        m = parse("CQ PA9XYZ JO22")
        self.assertEqual((m.kind, m.frm, m.grid, m.cq_mod), ("cq", "PA9XYZ", "JO22", None))
        m = parse("CQ DX JA1XYZ PM95")
        self.assertEqual((m.cq_mod, m.frm, m.grid), ("DX", "JA1XYZ", "PM95"))
        m = parse("CQ I/PA9XYZ")
        self.assertEqual((m.kind, m.frm, m.grid), ("cq", "I/PA9XYZ", None))

    def test_std(self):
        cases = {
            "PA9XYZ W1AW FN31": ("grid", None),
            "PA9XYZ W1AW -12": ("report", -12),
            "PA9XYZ W1AW R+05": ("rreport", 5),
            "PA9XYZ W1AW RR73": ("rr73", None),
            "PA9XYZ W1AW RRR": ("rrr", None),
            "PA9XYZ W1AW 73": ("73", None),
            "PA9XYZ W1AW": ("none", None),
        }
        for text, (extra, rpt) in cases.items():
            m = parse(text)
            self.assertEqual((m.kind, m.to, m.frm, m.extra, m.report), ("std", "PA9XYZ", "W1AW", extra, rpt), text)
            self.assertTrue(m.is_to("PA9XYZ"))

    def test_hashed_and_free(self):
        m = parse("<PA9XYZ> W1AW -10")
        self.assertTrue(m.is_to("PA9XYZ"))
        self.assertEqual(parse("TNX 73 GL").kind, "free")
        self.assertEqual(parse("W1AW RR73; PA9XYZ <K1JT> -12").kind, "multi")

    def test_qso_messages_encode(self):
        for me, dx in (("PA9XYZ", "W1AW"), ("I/PA9XYZ", "W1AW"), ("PA9XYZ", "PJ4/K1ABC")):
            for step in (1, 2, 3, 4, 5):
                text = qso_message(step, dx, me, "JO22", -7)
                tones, _ = encode(text)
                self.assertEqual(len(tones), 79, text)
            encode(qso_message(6, None, me, "JO22"))


class GeoCtyTests(unittest.TestCase):
    def test_grid(self):
        lat, lon = grid_to_latlon("JO22DB")
        self.assertEqual(latlon_to_grid(lat, lon), "JO22DB")
        self.assertAlmostEqual(distance_km(grid_to_latlon("JO22"), grid_to_latlon("FN31")), 5740, delta=150)
        self.assertIsNone(grid_to_latlon("RR73x"))

    def test_cty(self):
        c = Cty(CTY_PATH)
        self.assertEqual(c.lookup("PA9XYZ").name, "Netherlands")
        self.assertEqual(c.lookup("I/PA9XYZ").name, "Italy")
        self.assertEqual(c.lookup("PA9XYZ/P").name, "Netherlands")
        self.assertEqual(c.lookup("W1AW").cont, "NA")
        self.assertEqual(c.lookup("JA1XYZ").name, "Japan")


class CodecTests(unittest.TestCase):
    def test_parse_output(self):
        out = ("000000 -15 -0.0 1500 ~  CQ W1AW FN31                            \n"
               "000000  -3  0.2  800 ~  PA9XYZ W1AW R-12                   a2\n"
               "<DecodeFinished>   0   2        0\n")
        d = parse_jt9_output(out, 100)
        self.assertEqual([x.text for x in d], ["CQ W1AW FN31", "PA9XYZ W1AW R-12"])
        self.assertEqual(d[1].ap, "a2")
        self.assertEqual(d[1].freq, 800)

    def test_roundtrip_48k(self):
        """Our GFSK at 48 kHz, plus DC and noise like the QMX, decimated, decoded by jt9."""
        fs, sigma = 48000, 0.01
        rng = np.random.default_rng(3)
        x = rng.normal(0, sigma, 15 * fs) + 0.11
        for text, f, snr in (("CQ PA9XYZ JO22", 1000, -8), ("PA9XYZ K1ABC FN42", 2000, -16)):
            tones, _ = encode(text)
            a = np.sqrt(2 * sigma ** 2 * (2500 / (fs / 2)) * 10 ** (snr / 10))
            w = ft8_waveform(tones, f, fs, a)
            x[fs // 2:fs // 2 + len(w)] += w
        y = resample_to_12k(x[:int(13.5 * fs)], fs)
        with tempfile.TemporaryDirectory() as d:
            dec = Decoder(d, depth=2)
            res = asyncio.run(dec.decode(y, 1_800_000_000, "PA9XYZ", "JO22DB"))
        got = {r.text: r for r in res}
        self.assertIn("CQ PA9XYZ JO22", got)
        self.assertIn("PA9XYZ K1ABC FN42", got)
        self.assertAlmostEqual(got["CQ PA9XYZ JO22"].dt, 0.0, delta=0.15)
        self.assertAlmostEqual(got["CQ PA9XYZ JO22"].snr, -8, delta=3)


class CaptureSilenceTests(unittest.TestCase):
    def test_zeros_while_transmitting_are_not_a_fault(self):
        import subprocess
        cfg = config.load()
        cfg["audio"].update(backend="alsa", input="null", alsa_capture_switch="")
        cap = Capture(cfg)
        script = "import sys,time\nfor _ in range(100):\n sys.stdout.buffer.write(bytes(19200)); sys.stdout.flush(); time.sleep(0.1)"
        cap._cmd = lambda dev: [sys.executable, "-c", script]
        cap.quiet_until = time.time() + 60
        cap.start()
        time.sleep(3.0)
        self.assertTrue(cap.ok, cap.error)
        cap.quiet_until = 0
        time.sleep(3.0)
        cap.stop()
        self.assertFalse(cap.ok)
        self.assertIn("zeros", cap.error)


class CaptureTimingTests(unittest.TestCase):
    def test_slot_cut_is_aligned(self):
        cfg = config.load()
        cap = Capture(cfg)
        rate = cap.rate
        t_start = 1_800_000_000.0
        # sample k carries value k/rate (= its own timestamp offset); reads arrive with jitter
        rng = np.random.default_rng(0)
        k = 0
        while k < 20 * rate:
            n = 960
            x = (np.arange(k, k + n) / rate).astype(np.float32)
            cap._append(x, t_start + (k + n) / rate + 0.02 + rng.uniform(0, 0.03))
            k += n
        seg = cap.raw(t_start + 3.0, 1.0)
        self.assertIsNotNone(seg)
        self.assertAlmostEqual(float(seg[0]), 3.0, delta=0.025)


def _cfg():
    cfg = config.load()
    cfg["station"].update(callsign="PA9XYZ", grid="JO22DB")
    return cfg


class FakeDecode:
    def __init__(self, slot, text, snr=-10, freq=1200):
        self.slot, self.text, self.snr, self.freq, self.dt = slot, text, snr, freq, 0.1
        self.msg = parse(text)


class SequencerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = Store(os.path.join(self.tmp, "t.db"))
        self.logged = []
        self.seq = Sequencer(_cfg(), self.store, Cty(CTY_PATH), FreqPicker(),
                             on_log=lambda q: (self.store.add_qso(q), self.logged.append(q)))

    def test_disarmed_never_transmits(self):
        self.seq.set_mode("cq")
        self.assertIsNone(self.seq.on_decodes(1_800_000_000, [], "20m"))

    def test_tx_refused_on_unlisted_band(self):
        self.seq.set_mode("cq")
        self.seq.arm(True)
        self.assertIsNone(self.seq.on_decodes(1_800_000_000, [], "15m"))

    def test_cq_qso_by_the_book(self):
        s = self.seq
        s.set_mode("cq")
        s.arm(True)
        t = 1_800_000_010 // 30 * 30        # even slot
        p = s.on_decodes(t - 15, [], "20m")
        self.assertEqual(p.text, "CQ PA9XYZ JO22")
        s.on_tx(p, True, 14_074_000)
        p = s.on_decodes(t + 15, [FakeDecode(t + 15, "PA9XYZ W1AW FN31", snr=-14)], "20m")
        self.assertEqual(p.text, "W1AW PA9XYZ -14")
        s.on_tx(p, True, 14_074_000)
        p = s.on_decodes(t + 45, [FakeDecode(t + 45, "PA9XYZ W1AW R-09")], "20m")
        self.assertEqual(p.text, "W1AW PA9XYZ RR73")
        s.on_tx(p, True, 14_074_000)
        self.assertEqual(len(self.logged), 1)
        self.assertEqual((self.logged[0]["rst_sent"], self.logged[0]["rst_rcvd"]), ("-14", "-09"))
        p = s.on_decodes(t + 75, [FakeDecode(t + 75, "PA9XYZ W1AW 73")], "20m")
        self.assertEqual(p.text, "CQ PA9XYZ JO22")
        self.assertEqual(len(self.logged), 1)

    def test_hunt_answers_and_gives_up(self):
        s = self.seq
        s.set_mode("hunt")
        s.arm(True)
        t = 1_800_000_010 // 30 * 30
        p = s.on_decodes(t, [FakeDecode(t, "CQ JA1XYZ PM95", snr=-12)], "20m")
        self.assertEqual(p.text, "JA1XYZ PA9XYZ JO22")
        sent = 0
        while p and p.call == "JA1XYZ":
            s.on_tx(p, True, 14_074_000)
            sent += 1
            t += 30
            p = s.on_decodes(t, [FakeDecode(t, "CQ JA1XYZ PM95")], "20m")
        self.assertEqual(sent, 5)
        self.assertIn("JA1XYZ", s.cooldown)
        self.assertEqual(self.logged, [])

    def test_hunt_skips_worked_and_wrong_cq_modifier(self):
        s = self.seq
        s.set_mode("hunt")
        s.arm(True)
        self.store.add_qso({"start": 1, "end": 2, "call": "W1AW", "grid": "FN31", "band": "20m",
                            "freq": None, "mode": "FT8", "rst_sent": "-1", "rst_rcvd": "-1",
                            "my_call": "PA9XYZ", "my_grid": "JO22DB", "country": None, "prefix": "K",
                            "cont": "NA", "dist_km": None, "role": "cq", "auto": 1, "comment": None})
        t = 1_800_000_010 // 30 * 30
        self.assertIsNone(s.on_decodes(t, [FakeDecode(t, "CQ W1AW FN31")], "20m"))
        self.assertIsNone(s.on_decodes(t + 30, [FakeDecode(t + 30, "CQ NA K1ABC FN42")], "20m"))
        self.assertIsNone(s.on_decodes(t + 60, [FakeDecode(t + 60, "CQ DX DL1ABC JO62")], "20m"))
        p = s.on_decodes(t + 90, [FakeDecode(t + 90, "CQ DX K1ABC FN42")], "20m")
        self.assertEqual(p.text, "K1ABC PA9XYZ JO22")

    def test_unresolved_hash_from_partner_continues_qso(self):
        s = self.seq
        s.set_mode("cq")
        s.arm(True)
        t = 1_800_000_010 // 30 * 30
        p = s.on_decodes(t - 15, [], "20m")
        s.on_tx(p, True, 14_074_000)
        p = s.on_decodes(t + 15, [FakeDecode(t + 15, "<PA9XYZ> F/G4ABC", snr=-10, freq=1499)], "20m")
        self.assertEqual(p.text, "<F/G4ABC> PA9XYZ -10")
        s.on_tx(p, True, 14_074_000)
        p = s.on_decodes(t + 45, [FakeDecode(t + 45, "PA9XYZ <...> R+06", freq=1501),
                                  FakeDecode(t + 45, "PA9XYZ <...> -12", freq=2400)], "20m")
        self.assertEqual(p.text, "F/G4ABC <PA9XYZ> RR73")
        s.on_tx(p, True, 14_074_000)
        self.assertEqual(self.logged[-1]["call"], "F/G4ABC")
        self.assertEqual(self.logged[-1]["rst_rcvd"], "+06")

    def test_hold_finishes_qso_but_starts_nothing_new(self):
        s = self.seq
        s.set_mode("hunt")
        s.arm(True)
        t = 1_800_000_010 // 30 * 30
        p = s.on_decodes(t, [FakeDecode(t, "CQ JA1XYZ PM95")], "20m")
        s.on_tx(p, True, 14_074_000)
        s.hold = True
        p = s.on_decodes(t + 30, [FakeDecode(t + 30, "PA9XYZ JA1XYZ -05"), FakeDecode(t + 30, "CQ K1ABC FN42")], "20m")
        self.assertEqual(p.text, "JA1XYZ PA9XYZ R-10")
        s.on_tx(p, True, 14_074_000)
        p = s.on_decodes(t + 60, [FakeDecode(t + 60, "PA9XYZ JA1XYZ RR73"), FakeDecode(t + 60, "CQ K1ABC FN42")], "20m")
        self.assertEqual(p.text, "JA1XYZ PA9XYZ 73")
        s.on_tx(p, True, 14_074_000)
        self.assertIsNone(s.on_decodes(t + 90, [FakeDecode(t + 90, "CQ K1ABC FN42")], "20m"))

    def test_halt_clears_qso(self):
        s = self.seq
        s.set_mode("hunt")
        s.arm(True)
        t = 1_800_000_010 // 30 * 30
        self.assertIsNotNone(s.on_decodes(t, [FakeDecode(t, "CQ JA1XYZ PM95")], "20m"))
        s.halt()
        self.assertFalse(s.tx_enabled)
        self.assertIsNone(s.qso)
        self.assertIsNone(s.on_decodes(t + 30, [FakeDecode(t + 30, "PA9XYZ JA1XYZ -05")], "20m"))


class AdifTests(unittest.TestCase):
    def test_record(self):
        rec = adif.qso_record({"start": 1_800_000_000, "end": 1_800_000_090, "call": "W1AW",
                               "grid": "FN31", "band": "20m", "freq": 14_075_500, "mode": "FT8",
                               "rst_sent": "-10", "rst_rcvd": "+02", "my_call": "PA9XYZ",
                               "my_grid": "JO22DB"})
        self.assertIn("<CALL:4>W1AW", rec)
        self.assertIn("<FREQ:9>14.075500", rec)
        self.assertIn("<RST_RCVD:3>+02", rec)
        self.assertTrue(rec.endswith("<EOR>\n"))
        self.assertIn(time.strftime("<QSO_DATE:8>%Y%m%d", time.gmtime(1_800_000_000)), rec)



class QmxCatTests(unittest.TestCase):
    def test_tune_asserts_usb_and_ptt(self):
        from ft8d.radio import QmxRadio
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="1")
        cfg = config.load()
        cfg["radio"]["port"] = fake.path
        r = QmxRadio(cfg)
        r.open()
        self.assertEqual(r.dial, 7_074_000)
        self.assertEqual(r.set_dial(14_074_000), 14_074_000)
        self.assertEqual((fake.fa, fake.md, fake.q1), (14_074_000, "6", "0"))
        r.ptt(True)
        time.sleep(0.05)
        self.assertTrue(fake.tx)
        r.ptt(False)
        self.assertFalse(fake.tx)
        self.assertEqual(r.get_dial(), 14_074_000)
        self.assertFalse(fake.saw_crlf, "QmxRadio sent CR/LF - that drops a QMX into terminal mode")
        r.close()

    def test_qdx_gets_no_qmx_commands(self):
        from ft8d.radio import QmxRadio
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="1", model="QDX")
        cfg = config.load()
        cfg["radio"]["port"] = fake.path
        r = QmxRadio(cfg)
        r.open()
        self.assertEqual(r.model, "QDX")
        r.set_dial(14_074_000)
        self.assertEqual(fake.fa, 14_074_000)
        self.assertFalse([c for c in fake.log if c.startswith(("MD", "Q"))], fake.log)
        r.close()


    def _open(self, fake):
        from ft8d.radio import QmxRadio
        cfg = config.load()
        cfg["radio"]["port"] = fake.path
        r = QmxRadio(cfg)
        r.open()
        return r

    def test_assert_setup_puts_back_vfo_mode_and_sideband(self):
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="1", vfo="1")
        fake.md = "2"
        r = self._open(fake)
        fixed = r.assert_setup()
        self.assertEqual((fake.fr, fake.ft, fake.md, fake.q1), ("0", "0", "6", "0"))
        self.assertEqual(fixed, ["RX VFO B → VFO A", "TX VFO B → VFO A",
                                 "mode USB → DIGI", "sideband LSB → USB"])
        self.assertEqual(r.assert_setup(), [])
        r.close()

    def test_assert_setup_ends_split_tx_on_vfo_b(self):
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="0")
        fake.ft = "1"
        r = self._open(fake)
        self.assertEqual(r.assert_setup(), ["TX VFO B → VFO A"])
        self.assertEqual((fake.fr, fake.ft), ("0", "0"))
        r.close()

    def test_tune_moves_radio_off_vfo_b(self):
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="0", vfo="1")
        r = self._open(fake)
        r.set_dial(14_074_000)
        self.assertEqual((fake.fr, fake.ft, fake.fa), ("0", "0", 14_074_000))
        r.close()

    def test_vfo_left_alone_when_radio_does_not_answer_fr_ft(self):
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(model="QDX", vfo_cmds=False)
        r = self._open(fake)
        self.assertEqual(r.vfo_cmds, ())
        self.assertEqual(r.assert_setup(), [])
        r.set_dial(14_074_000)
        self.assertFalse([c for c in fake.log if c[:2] in ("FR", "FT") and len(c) > 2], fake.log)
        self.assertFalse([c for c in fake.log if c.startswith(("MD", "Q"))], fake.log)
        r.close()

    def test_qdx_gain_is_ag_and_no_meter(self):
        from ft8d.radio import QmxRadio, RadioError
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(model="QDX")
        cfg = config.load()
        cfg["radio"]["port"] = fake.path
        r = QmxRadio(cfg)
        r.open()
        self.assertEqual(r.gain_db, 54)
        self.assertEqual(r.set_gain(40), 40)
        self.assertEqual((fake.ag, r.get_gain()), (40, 40))
        self.assertRaises(RadioError, r.set_gain, 100)
        r.ptt(True)
        self.assertIsNone(r.tx_meter())
        r.ptt(False)
        self.assertNotIn("AG0", fake.log)
        self.assertFalse([c for c in fake.log if c.startswith(("RG", "PC", "SW", "MD", "Q"))], fake.log)
        self.assertEqual(r.info()["power_w"], 5)
        self.assertFalse(r.info()["power_settable"])
        r.close()

    def test_qmx_gain_is_rg_and_meter_reads_power_and_swr(self):
        from ft8d.radio import QmxRadio
        from tests.fake_qmx import FakeQmx
        fake = FakeQmx(sideband="0")
        cfg = config.load()
        cfg["radio"]["port"] = fake.path
        r = QmxRadio(cfg)
        r.open()
        self.assertEqual(r.gain_db, 60)
        r.set_gain(48)
        self.assertEqual((fake.rg, fake.ag), (48, 54))
        r.ptt(True)
        time.sleep(0.05)
        self.assertEqual(r.tx_meter(), {"w": 4.5, "swr": 1.21})
        r.ptt(False)
        r.close()


@unittest.skipUnless(__import__("shutil").which("rigctld"), "hamlib's rigctld is not installed")
class HamlibPowerTests(unittest.TestCase):
    def test_dummy_rig_power(self):
        import socket
        from ft8d.radio import HamlibRadio
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        cfg = config.load()
        cfg["radio"].update(backend="hamlib", rigctld=f"127.0.0.1:{port}", rigctld_args=["-m", "1"])
        r = HamlibRadio(cfg)
        r.open()
        try:
            self.assertTrue(r.power_settable)
            self.assertIsNone(r.gain_range)
            self.assertEqual(r.set_power(40), 40)
            self.assertEqual(r.power_w, 40)
            self.assertIsNotNone(r.tx_meter()["w"])
        finally:
            r.close()


class LevelAndGainTests(unittest.TestCase):
    def test_meter(self):
        from ft8d.dsp import Meter
        m = Meter(12000)
        t = np.arange(12000) / 12000
        x = 0.4 + 0.1 * np.sin(2 * np.pi * 1000 * t)
        self.assertIsNone(m.feed(x[:6000]))
        lv = m.feed(x[6000:])
        self.assertAlmostEqual(lv["rms_db"], 20 * np.log10(0.1 / np.sqrt(2)), delta=0.3)
        self.assertAlmostEqual(lv["peak_db"], 20 * np.log10(0.5), delta=0.1)
        self.assertEqual(m.feed(np.zeros(12000)), {"rms_db": None, "peak_db": None})

    def test_gain_is_remembered_per_band(self):
        from ft8d.engine import Engine
        with tempfile.TemporaryDirectory() as d:
            cfg = config.load()
            cfg["station"].update(callsign="PA9XYZ", grid="JO22DB")
            cfg["server"]["data_dir"] = d
            cfg["radio"]["backend"] = cfg["audio"]["backend"] = "sim"

            async def run():
                e = Engine(cfg)
                e.radio.open()
                await e.set_gain(40)
                await e.set_band("40m")
                await e.set_gain(30)
                await e.set_band("20m")
                self.assertEqual(e.radio.gain_db, 40)
                with self.assertRaises(ValueError):
                    await e.set_gain(120)
                await e.set_power(50)
                self.assertEqual((e.radio.power_pct, e.radio.power_w), (50, 2.5))
                e2 = Engine(cfg)
                e2.radio.open()
                self.assertEqual(e2.gains, {"20m": 40, "40m": 30})
                await e2.set_band("40m")
                self.assertEqual(e2.radio.gain_db, 30)
            asyncio.run(run())


class BestBandTests(unittest.TestCase):
    def test_choose_band(self):
        from ft8d.engine import choose_band
        self.assertEqual(choose_band({"20m": 40, "40m": 12}, "20m"), "20m")
        self.assertEqual(choose_band({"20m": 10, "40m": 13}, "20m"), "20m")
        self.assertEqual(choose_band({"20m": 10, "40m": 14}, "20m"), "40m")
        self.assertEqual(choose_band({"20m": 0, "40m": 3}, "20m"), "40m")
        self.assertEqual(choose_band({"20m": 5, "40m": 5}, "40m"), "40m")
        self.assertEqual(choose_band({"20m": 4, "40m": 9}, "30m"), "40m")

    def test_storm_weights_favour_the_lower_band(self):
        from ft8d.engine import choose_band
        self.assertEqual(choose_band({"20m": 30, "40m": 22}, "40m"), "20m")
        self.assertEqual(choose_band({"20m": 30, "40m": 22}, "40m", {"20m": 0.7}), "40m")

    def engine(self, d, **bands):
        from ft8d.engine import Engine
        cfg = config.load()
        cfg["station"].update(callsign="PA9XYZ", grid="JO22DB")
        cfg["server"]["data_dir"] = d
        cfg["radio"]["backend"] = cfg["audio"]["backend"] = "sim"
        cfg["bands"].update(hop=["20m", "40m"], hop_mode="best", check_slots=2, **bands)
        e = Engine(cfg)
        e.radio.open()
        return e

    def test_closed_home_band_moves_straight_to_the_open_one(self):
        with tempfile.TemporaryDirectory() as d:
            async def run():
                e = self.engine(d)
                e.next_check = time.time() + 999
                iono = {"name": "Dourbes, Belgium", "code": "DB049", "km": 180,
                        "time": time.time(), "muf": 12.9, "fof2": 3.9}
                e.apply_wx({"ts": time.time(), "kp": 2.0, "sfi": 127, "iono": iono})
                self.assertIn("20m", e.wx_closed)
                self.assertNotIn("40m", e.wx_closed)
                self.assertEqual(e.next_check, 0)
                await asyncio.wait_for(e._best_band(), 5)
                self.assertEqual(e.band, "40m")
                self.assertEqual(e.band_check["closed"], ["20m"])
                self.assertIn("20m closed (MUF 12.9 MHz at Dourbes) -> 40m", e.events[-1]["text"])
                st = e.status()["spacewx"]
                self.assertEqual((st["closed"][0], st["storm"]), ("20m", False))
            asyncio.run(run())

    def check(self, home_calls, other_calls):
        from ft8d.engine import Engine
        with tempfile.TemporaryDirectory() as d:
            cfg = config.load()
            cfg["station"].update(callsign="PA9XYZ", grid="JO22DB")
            cfg["server"]["data_dir"] = d
            cfg["radio"]["backend"] = cfg["audio"]["backend"] = "sim"
            cfg["bands"].update(hop=["20m", "40m"], hop_mode="best", check_slots=2)

            async def run():
                e = Engine(cfg)
                e.radio.open()
                now = time.time()
                e.seen.extend([(now - 30, "20m", home_calls[0]), (now - 15, "20m", home_calls[1])])
                task = asyncio.create_task(e._best_band())
                while e.band != "40m":
                    await asyncio.sleep(0.05)
                t = time.time() + 1
                e.seen.extend([(t, "40m", other_calls[0]), (t + 15, "40m", other_calls[1])])
                await asyncio.wait_for(task, 20)
                self.assertGreater(e.next_check, time.time() + 25 * 60)
                self.assertFalse(e.seq.hold)
                return e.band, e.band_check["scores"]
            return asyncio.run(run())

    def test_moves_to_clearly_busier_band(self):
        band, scores = self.check([{"A"}, {"A", "B"}], [{"C", "D", "E"}, {"F", "G"}])
        self.assertEqual((band, scores), ("40m", {"20m": 2, "40m": 5}))

    def test_returns_home_when_not_clearly_better(self):
        band, scores = self.check([{"A", "B"}, {"C"}], [{"D", "E"}, {"F", "D"}])
        self.assertEqual((band, scores), ("20m", {"20m": 3, "40m": 3}))


class SpaceWeatherTests(unittest.TestCase):
    def test_parse(self):
        from ft8d.spacewx import nearest_ionosonde, parse_kp, parse_sfi
        kp = [{"time_tag": "2026-10-16T12:00:00", "Kp": 1.67}, {"time_tag": "2026-10-16T15:00:00", "Kp": 3.33}]
        self.assertEqual(parse_kp(kp)[1], 3.33)
        self.assertEqual(parse_kp([["time_tag", "Kp"], ["2026-10-16 15:00:00.000", "5.33"]])[1], 5.33)
        sfi = [{"time_tag": "2026-10-15T22:00:00", "frequency": 2800, "flux": 127.0},
               {"time_tag": "2026-10-14T22:00:00", "frequency": 2800, "flux": 140.0}]
        self.assertEqual(parse_sfi(sfi)[1], 127.0)
        now = 1792178500
        def st(code, lat, lon, t, muf):
            return {"time": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)), "mufd": muf,
                    "fof2": 4.0, "station": {"code": code, "name": code, "latitude": str(lat), "longitude": str(lon)}}
        data = [st("NEAR_OLD", 50.0, 14.6, now - 7200, 13.0), st("FAR", 30.4, 262.3, now, 28.8),
                st("MID", 47.6, 16.7, now - 600, 14.5), st("NONE", 50.0, 14.6, now, None)]
        me = (50.06, 14.21)
        self.assertEqual(nearest_ionosonde(data, me, now=now)["code"], "MID")
        self.assertIsNone(nearest_ionosonde(data, me, max_km=100, now=now))
        self.assertEqual(nearest_ionosonde(data, me, code="FAR", now=now)["code"], "FAR")

    def test_muf_closes_bands_with_reopen_margin(self):
        from ft8d.engine import muf_closed
        c = muf_closed(13.9, set())
        self.assertTrue({"20m", "17m", "10m"} <= c)
        self.assertFalse({"30m", "40m", "6m", "2m"} & c)
        self.assertIn("20m", muf_closed(14.3, c))
        self.assertNotIn("20m", muf_closed(14.6, c))
        self.assertEqual(muf_closed(None, c), set())


class LogSortTests(unittest.TestCase):
    def test_sorts(self):
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "t.db"))
            base = {"grid": "", "mode": "FT8", "my_call": "PA9XYZ", "my_grid": "JO22DB", "role": "answer",
                    "auto": 1, "comment": "", "freq": 14_074_000, "end": 0, "rst_sent": "-10",
                    "prefix": None, "cont": None}
            for i, (call, band, dist, country, rcvd, mode) in enumerate([
                    ("W1AW", "20m", 5900, "United States", "-12", "FT8"),
                    ("JA1XYZ", "40m", 8900, "Japan", "+03", "FT8"),
                    ("DL1ABC", "20m", 600, "Germany", "-20", "FT8"),
                    ("G4ABC", "80m", None, None, "599", "CW")]):
                st.add_qso({**base, "start": 1000 + i, "call": call, "band": band, "dist_km": dist,
                            "country": country, "rst_rcvd": rcvd, "mode": mode})
            calls = lambda sort: [q["call"] for q in st.qsos(sort=sort)]
            self.assertEqual(calls("time"), ["G4ABC", "DL1ABC", "JA1XYZ", "W1AW"])
            self.assertEqual(calls("time_asc"), ["W1AW", "JA1XYZ", "DL1ABC", "G4ABC"])
            self.assertEqual(calls("dist"), ["JA1XYZ", "W1AW", "DL1ABC", "G4ABC"])
            self.assertEqual(calls("dist_asc"), ["DL1ABC", "W1AW", "JA1XYZ", "G4ABC"])
            self.assertEqual(calls("call"), ["DL1ABC", "G4ABC", "JA1XYZ", "W1AW"])
            self.assertEqual(calls("country"), ["DL1ABC", "JA1XYZ", "W1AW", "G4ABC"])
            self.assertEqual(calls("band"), ["G4ABC", "JA1XYZ", "DL1ABC", "W1AW"])
            self.assertEqual(calls("report"), ["JA1XYZ", "W1AW", "DL1ABC", "G4ABC"])
            self.assertEqual([q["call"] for q in st.qsos(q="20m", sort="dist")], ["W1AW", "DL1ABC"])
            self.assertRaises(ValueError, st.qsos, sort="start; DROP TABLE qsos")


class RecoveryTests(unittest.TestCase):
    def test_port_that_is_not_a_tty_is_a_radio_error(self):
        from ft8d.radio import QmxRadio, RadioError
        cfg = config.load()
        cfg["radio"]["port"] = "/dev/null"
        r = QmxRadio(cfg)
        self.assertRaises(RadioError, r.open)
        self.assertIsNone(r.fd)

    def test_crashed_loop_is_restarted_and_reported(self):
        import ft8d.engine as eng
        with tempfile.TemporaryDirectory() as d:
            cfg = config.load()
            cfg["server"]["data_dir"] = d
            cfg["radio"]["backend"] = cfg["audio"]["backend"] = "sim"
            e = eng.Engine(cfg)
            runs = []

            async def flaky_loop():
                runs.append(1)
                if len(runs) < 3:
                    import termios
                    raise termios.error(5, "Input/output error")

            old, eng.RESTART_S = eng.RESTART_S, 0
            try:
                asyncio.run(e._supervise(flaky_loop))
            finally:
                eng.RESTART_S = old
            self.assertEqual(len(runs), 3)
            errs = [x["text"] for x in e.events if x["level"] == "error"]
            self.assertEqual(len(errs), 1, errs)
            self.assertIn("flaky_loop", errs[0])

    def pactl(self, outputs):
        from unittest import mock
        def run(args, **kw):
            return mock.Mock(stdout=outputs[" ".join(args[1:])])
        return mock.patch("ft8d.audio.subprocess.run", side_effect=run)

    def test_missing_device_never_resolves_to_another(self):
        from ft8d.audio import resolve_device
        sources = ("60\talsa_output.laptop.monitor\tPipeWire\n62\talsa_input.laptop_mic\tPipeWire\n"
                   "70\talsa_input.usb-QRP_Labs_QDX_Transceiver-02.analog-stereo\tPipeWire\n")
        with self.pactl({"list short sources": sources}):
            self.assertEqual(resolve_device("match:QRP_Labs", "source"),
                             "alsa_input.usb-QRP_Labs_QDX_Transceiver-02.analog-stereo")
            self.assertEqual(resolve_device("alsa_input.laptop_mic", "source"), "alsa_input.laptop_mic")
            self.assertIsNone(resolve_device("match:QMX", "source"))
            self.assertIsNone(resolve_device("alsa_input.usb-gone", "source"))
            self.assertIsNone(resolve_device("match:alsa_output.laptop", "source"))

    def test_stream_source_finds_where_our_stream_went(self):
        from ft8d.audio import stream_source
        outs = ('Source Output #5\n\tDriver: PipeWire\n\tSource: 62\n\tProperties:\n'
                '\t\tapplication.process.id = "4242"\n'
                'Source Output #6\n\tSource: 70\n\tProperties:\n\t\tapplication.process.id = "99"\n')
        sources = "62\talsa_input.laptop_mic\tPipeWire\n70\talsa_input.usb-QRP_Labs_QDX\tPipeWire\n"
        with self.pactl({"list source-outputs": outs, "list short sources": sources}):
            self.assertEqual(stream_source(4242), "alsa_input.laptop_mic")
            self.assertEqual(stream_source(99), "alsa_input.usb-QRP_Labs_QDX")
            self.assertIsNone(stream_source(1))


class FreqPickerTests(unittest.TestCase):
    def test_avoids_signals_and_low_edge(self):
        fp = FreqPicker()
        fp.observe(0, [1480, 1500, 1530, 600, 2000])
        f = fp.pick(0, prefer=1500)
        self.assertTrue(400 <= f <= 2650)
        self.assertTrue(all(abs(f - g) >= 60 for g in (1480, 1500, 1530, 600, 2000)), f)

    def test_falls_back_to_other_parity(self):
        fp = FreqPicker()
        fp.observe(1, [1480, 1500, 1530])
        f = fp.pick(0, prefer=1500)
        self.assertTrue(all(abs(f - g) >= 60 for g in (1480, 1500, 1530)), f)


QFT8_STYLE = """qFT8 ADIF Export (qFT8.com)
<adif_ver:5>3.1.6
<eoh>
<call:5>K1ABC <qso_date:8>20260823 <time_on:6>100945 <time_off:6>101513 <qso_date_off:8>20260823 <band:3>20m <mode:3>FT8 <rst_sent:2>-7 <rst_rcvd:2>-7 <gridsquare:4>FN42 <station_callsign:6>PA9XYZ <freq:6>14.076 <comment:12>QSO by qFT8 <eor>
<call:6>JA1XYZ <qso_date:8>20260823 <time_on:4>1037 <mode:4>MFSK <submode:3>FT4 <freq:6>7.0475 <rst_sent:3>-10 <rst_rcvd:3>-19 <eor>
<call:4>W1AW <qso_date:8>20260824 <time_on:6>120000 <band:3>40m <mode:3>SSB <gridsquare:6>FN31pr<eor>
<qso_date:8>20260824 <time_on:6>120000 <band:3>40m<eor>
"""


class AdifImportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
        self.cty = Cty(CTY_PATH)

    def rows(self, text=QFT8_STYLE):
        return [q for q in (adif.to_qso(r, self.cty, grid_to_latlon("JO22DB")) for r in adif.parse(text)) if q]

    def test_parse_qft8_style(self):
        recs = adif.parse(QFT8_STYLE)
        self.assertEqual(len(recs), 4)
        rows = self.rows()
        self.assertEqual([r["call"] for r in rows], ["K1ABC", "JA1XYZ", "W1AW"])
        k, ja, w = rows
        self.assertEqual((k["band"], k["mode"], k["rst_sent"], k["freq"]), ("20m", "FT8", "-7", 14_076_000))
        self.assertEqual(k["end"] - k["start"], 328)
        self.assertEqual((ja["band"], ja["mode"], ja["grid"]), ("40m", "FT4", None))
        self.assertEqual((w["grid"], w["country"], w["mode"]), ("FN31PR", "United States", "SSB"))

    def test_import_dedupes_and_counts_as_worked(self):
        self.assertEqual(self.store.import_qsos(self.rows(), "import:a.adi"), (3, 0))
        self.assertEqual(self.store.import_qsos(self.rows(), "import:a.adi"), (0, 3))
        self.assertTrue(self.store.worked("K1ABC", "20m"))
        self.assertFalse(self.store.worked("K1ABC", "40m"))
        self.assertTrue(self.store.worked("W1AW"))
        self.assertEqual(self.store.all_qsos(), [])
        self.assertEqual(len(self.store.all_qsos(include_imported=True)), 3)
        self.assertEqual(self.store.imported_summary(), [{"file": "a.adi", "qsos": 3}])
        self.assertEqual(self.store.delete_imported(), 3)
        self.assertFalse(self.store.worked("K1ABC", "20m"))

    def test_hunt_skips_imported_station(self):
        self.store.import_qsos(self.rows(), "import:a.adi")
        seq = Sequencer(_cfg(), self.store, self.cty, FreqPicker())
        seq.set_mode("hunt")
        seq.arm(True)
        t = 1_800_000_010 // 30 * 30
        self.assertIsNone(seq.on_decodes(t, [FakeDecode(t, "CQ K1ABC FN42")], "20m"))
        p = seq.on_decodes(t + 30, [FakeDecode(t + 30, "CQ K1ABC FN42")], "40m")
        self.assertEqual(p.text, "K1ABC PA9XYZ JO22")


class WaterfallHistoryTests(unittest.TestCase):
    def test_paging(self):
        import struct
        from collections import deque

        from ft8d.engine import Engine
        eng = Engine.__new__(Engine)
        eng.slot_rows, eng.clients, eng.waterfall = {}, set(), deque(maxlen=5)
        row = np.zeros(512, dtype=np.float32)
        eng._rows_in_loop([row, row], 100.5)        # two rows finished in one audio chunk
        for t in (101.0, 101.5, 102.0, 102.5):
            eng._rows_in_loop([row], t)

        def times(**kw):
            b = eng.waterfall_history(**kw)
            self.assertEqual(len(b) % 527, 0)
            return [struct.unpack_from("<d", b, o + 1)[0] for o in range(0, len(b), 527)]

        self.assertEqual(times(), [100.5, 101.0, 101.5, 102.0, 102.5])   # 100.0 fell out
        self.assertEqual(times(before=102.0, limit=2), [101.0, 101.5])
        self.assertEqual(times(after=101.5), [102.0, 102.5])
        self.assertEqual(times(before=100.5), [])

    def test_decodes_range(self):
        from ft8d.store import Store
        with tempfile.TemporaryDirectory() as d:
            st = Store(os.path.join(d, "t.db"))
            st.db.executemany("INSERT INTO decodes (slot, snr, text) VALUES (?, 0, 'x')",
                              [(15,), (30,), (45,)])
            self.assertEqual([r["slot"] for r in st.decodes_since(30)], [45, 30])
            self.assertEqual([r["slot"] for r in st.decodes_since(15, until=30)], [30, 15])


class ListenTests(unittest.TestCase):
    def run_tone(self, fs, seconds=4.0, chunk=0.1):
        from ft8d.dsp import Listener, mulaw_decode
        lis = Listener(fs)
        n = int(fs * chunk)
        t = np.arange(int(fs * seconds)) / fs
        x = 0.11 + 0.01 * np.sin(2 * np.pi * 1000 * t)
        out = b"".join(lis.process(x[i:i + n]) for i in range(0, len(x), n))
        return mulaw_decode(out)

    def test_48k_capture_is_decimated_dc_free_and_clean(self):
        y = self.run_tone(48000)
        self.assertAlmostEqual(len(y), 4.0 * 12000, delta=200)
        tail = y[len(y) // 2:]
        self.assertLess(abs(tail.mean()), 0.01)
        self.assertAlmostEqual(float(np.sqrt(np.mean(tail ** 2))), 0.1, delta=0.03)
        spec = np.abs(np.fft.rfft(tail * np.hanning(len(tail)))) ** 2
        f = np.fft.rfftfreq(len(tail), 1 / 12000)
        self.assertAlmostEqual(f[np.argmax(spec)], 1000, delta=2)
        near = spec[(f > 990) & (f < 1010)].sum()
        self.assertGreater(near / spec.sum(), 0.97)

    def test_12k_sim_passes_through(self):
        y = self.run_tone(12000)
        self.assertEqual(len(y), 4 * 12000)


class BenchTests(unittest.TestCase):
    def test_recommendations(self):
        from ft8d.bench import recommend
        laptop = {1: (1.0, 24), 2: (1.2, 27), 3: (2.3, 27)}
        pi4 = {1: (1.6, 24), 2: (2.5, 27), 3: (5.0, 27)}
        pi3 = {1: (2.4, 24), 2: (4.5, 27), 3: (9.0, 27)}
        zero = {1: (9.0, 24), 2: (18.0, 27), 3: (35.0, 27)}
        self.assertEqual(recommend(laptop), {"depth": 3, "fast_depth": 2, "decode_at_s": 13.6})
        self.assertEqual(recommend(pi4), {"depth": 3, "fast_depth": 1, "decode_at_s": 13.4})
        self.assertEqual(recommend(pi3), {"depth": 2, "fast_depth": 1, "decode_at_s": 12.6})
        self.assertIsNone(recommend(zero))


if __name__ == "__main__":
    unittest.main()


QSL_ADIF = """ham-qsl confirmations <EOH>
<CALL:5>G0RVY <QSO_DATE:8>20261029 <TIME_ON:4>1828 <BAND:3>40m <MODE:3>FT8
<QSL_RCVD:1>Y <QSLRDATE:8>20261102 <QSL_RCVD_VIA:1>E <QSLMSG:11>direct mail <EOR>
<CALL:5>M7CYY <QSO_DATE:8>20261029 <TIME_ON:6>140800 <BAND:3>40m <MODE:3>FT8
<EQSL_QSL_RCVD:1>Y <EQSL_QSLRDATE:8>20261029 <EOR>
<CALL:5>G4BTY <QSO_DATE:8>20261209 <TIME_ON:4>1156 <BAND:3>20m <MODE:3>FT8 <QSL_RCVD:1>Y <EOR>
<CALL:5>K1ABC <QSO_DATE:8>20261029 <TIME_ON:4>1200 <BAND:3>20m <QSL_RCVD:1>N <EOR>
"""


def _qsl_store():
    """A store with four QSOs: G0RVY 40m, M7CYY/P 40m, M7CYY 20m and K1ABC 20m."""
    store = Store(os.path.join(tempfile.mkdtemp(), "t.db"))
    ts = lambda s: adif._ts(s[:8], s[8:])
    for call, start, band in (("G0RVY", "20261029182730", "40m"), ("M7CYY/P", "20261029140630", "40m"),
                              ("M7CYY", "20261029140630", "20m"), ("K1ABC", "20261029120000", "20m")):
        store.add_qso({"start": ts(start), "end": ts(start) + 60, "call": call, "grid": None,
                       "band": band, "freq": None, "mode": "FT8", "rst_sent": "-10",
                       "rst_rcvd": "-12", "my_call": "OK3MB", "my_grid": "JO70CB",
                       "country": None, "prefix": None, "cont": None, "dist_km": None,
                       "role": None, "auto": 1, "comment": None})
    return store


class QslTests(unittest.TestCase):
    def setUp(self):
        self.store = _qsl_store()

    def rows(self, text=QSL_ADIF, every=False):
        return [c for c in (adif.to_qsl(r, every) for r in adif.parse(text)) if c]

    def test_parse_only_confirmations(self):
        rows = self.rows()
        self.assertEqual([(r["call"], r["via"], r["rcvd"]) for r in rows],
                         [("G0RVY", "direct mail", "20261102"), ("M7CYY", "eQSL", "20261029"),
                          ("G4BTY", "QSL", None)])
        self.assertEqual(len(self.rows(every=True)), 4)

    def test_match_by_home_call_band_and_time(self):
        self.assertEqual(self.store.add_qsls(self.rows(), "q.adi"), (3, 0, 2))
        self.assertEqual(self.store.add_qsls(self.rows(), "q.adi"), (0, 3, 0))
        log = {(q["call"], q["band"]): q["qsl"] for q in self.store.qsos(sort="qsl")}
        self.assertEqual(log[("G0RVY", "40m")], [{"via": "direct mail", "rcvd": "20261102"}])
        self.assertEqual(log[("M7CYY/P", "40m")], [{"via": "eQSL", "rcvd": "20261029"}])
        self.assertEqual(log[("M7CYY", "20m")], [])  # wrong band
        self.assertEqual(log[("K1ABC", "20m")], [])
        self.assertEqual([q["call"] for q in self.store.qsos(sort="qsl")][:2], ["G0RVY", "M7CYY/P"])
        s = self.store.qsl_summary()
        self.assertEqual((s["cards"], s["confirmed"], s["unmatched_count"]), (3, 2, 1))
        self.assertEqual(s["unmatched"][0]["call"], "G4BTY")
        self.assertEqual(self.store.stats(0)["qso_totals"]["confirmed"], 2)
        bands = {b["band"]: b["confirmed"] for b in self.store.stats(0)["qso_bands"]}
        self.assertEqual(bands, {"40m": 2, "20m": 0})

    def test_card_names_are_safe(self):
        self.assertEqual(adif.card_name("cards/1a2_G0RVY.png"), "1a2_G0RVY.png")
        self.assertEqual(adif.card_name("a b.JPG"), "a_b.JPG")
        for bad in ("../../etc/passwd", ".x.jpg", "evil.html", "", None):
            self.assertIsNone(adif.card_name(bad))

    def test_qsl_survives_reimport_and_links_late_qso(self):
        self.store.add_qsls(self.rows(), "q.adi")
        late = "<CALL:5>G4BTY <QSO_DATE:8>20261209 <TIME_ON:4>1155 <BAND:3>20m <MODE:3>FT8 <EOR>"
        rows = [q for q in (adif.to_qso(r, Cty()) for r in adif.parse(late)) if q]
        self.store.import_qsos(rows, "import:late.adi")
        self.assertEqual(self.store.qsl_summary()["unmatched_count"], 0)
        self.store.delete_imported()
        self.assertEqual(self.store.qsl_summary()["unmatched_count"], 1)
        g = [q for q in self.store.qsos() if q["call"] == "G0RVY"][0]
        self.store.delete_qso(g["id"])
        self.assertEqual(self.store.qsl_summary()["unmatched_count"], 2)

    def test_date_only_confirmation_matches_that_utc_day_not_the_day_before(self):
        ts = lambda s: adif._ts(s[:8], s[8:])
        for start in ("20261208235900", "20261209120000"):
            self.store.add_qso({"start": ts(start), "end": ts(start) + 60, "call": "DL1ABC", "grid": None,
                                "band": "20m", "freq": None, "mode": "FT8", "rst_sent": "-10",
                                "rst_rcvd": "-12", "my_call": "OK3MB", "my_grid": "JO70CB",
                                "country": None, "prefix": None, "cont": None, "dist_km": None,
                                "role": None, "auto": 1, "comment": None})
        want = [q for q in self.store.qsos() if q["call"] == "DL1ABC" and q["start"] == ts("20261209120000")][0]["id"]
        self.assertEqual(self.store._find_qso("DL1ABC", "20m", ts("20261209000000")), want)

    def test_export_carries_qsl_fields(self):
        self.store.add_qsls(self.rows(), "q.adi")
        text = adif.export(self.store.all_qsos())
        recs = {r["CALL"]: r for r in adif.parse(text)}
        self.assertEqual((recs["G0RVY"]["QSL_RCVD"], recs["G0RVY"]["QSLRDATE"], recs["G0RVY"]["QSL_RCVD_VIA"]),
                         ("Y", "20261102", "E"))
        self.assertEqual(recs["M7CYY/P"]["EQSL_QSL_RCVD"], "Y")
        self.assertNotIn("QSL_RCVD", recs["M7CYY/P"])
        self.assertNotIn("QSL_RCVD", recs["K1ABC"])
        # a round trip through our own export is read back as the same confirmations
        again = [c for c in (adif.to_qsl(r) for r in adif.parse(text)) if c]
        self.assertEqual(sorted(c["call"] for c in again), ["G0RVY", "M7CYY/P"])


class QslApiTests(unittest.TestCase):
    """The QSL endpoints through aiohttp, with a stand-in engine."""

    def test_stats_window_and_confirmations(self):
        from aiohttp.test_utils import TestClient, TestServer
        from types import SimpleNamespace
        from ft8d.web import make_app
        import time

        store = _qsl_store()
        self.addCleanup(store.db.close)
        now = int(time.time())
        store.db.executemany("INSERT INTO decodes(slot, band, from_call) VALUES (?, '40m', 'K1ABC')",
                             [(now - 60,), (now - 7200,)])
        engine = SimpleNamespace(store=store, clients=set(), cfg={"server": {"token": "test"}})

        async def go():
            async with TestClient(TestServer(make_app(engine))) as c:
                self.assertEqual((await c.get("/api/stats")).status, 401)
                headers = {"Authorization": "Bearer test"}
                day = await (await c.get("/api/stats", headers=headers)).json()
                self.assertEqual(sum(row["decodes"] for row in day["hourly"]), 2)
                self.assertEqual(day["qso_totals"]["confirmed"], 0)
                store.add_qsls([q for r in adif.parse(QSL_ADIF) if (q := adif.to_qsl(r))], "q.adi")
                hour = await (await c.get("/api/stats?hours=1", headers=headers)).json()
                self.assertEqual(sum(row["decodes"] for row in hour["hourly"]), 1)
                self.assertEqual(hour["qso_totals"]["qsos"], 4)
                self.assertEqual(hour["qso_totals"]["confirmed"], 2)
                self.assertEqual({b["band"]: b["confirmed"] for b in hour["qso_bands"]},
                                 {"40m": 2, "20m": 0})
                self.assertEqual((await c.get("/api/stats?hours=x", headers=headers)).status, 400)
        asyncio.run(go())

    def test_stats_tab_shows_a_qsl_section(self):
        web_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web")
        with open(os.path.join(web_dir, "index.html"), encoding="utf-8") as f:
            page = f.read()
        self.assertIn('data-tab="stats">Stats &amp; QSL</button>', page)
        tab = page.split('id="tab-stats"')[1].split("</section>")[0]
        for part in ("<h2>QSL confirmations</h2>", 'for="qsl-file"', 'id="qsl-log"', 'id="stats-qsl"'):
            self.assertIn(part, tab)

    def test_import_list_export_delete(self):
        from aiohttp.test_utils import TestClient, TestServer
        from ft8d.web import make_app

        self.store = _qsl_store()

        class E:
            cfg = {"server": {"token": "t0k", "data_dir": tempfile.mkdtemp()}}
            clients, events = [], []
            me = "OK3MB"
            def __init__(s, st): s.store = st
            def event(s, level, text): s.events.append(text)
            def push_status(s): pass
        eng = E(self.store)

        async def go():
            async with TestClient(TestServer(make_app(eng))) as c:
                r = await c.post("/api/import/qsl", data=QSL_ADIF)
                self.assertEqual(r.status, 401)
                h = {"Authorization": "Bearer t0k"}
                r = await c.post("/api/import/qsl?name=q.adi", data=QSL_ADIF, headers=h)
                j = await r.json()
                self.assertEqual(j["files"][0]["added"], 3)
                self.assertEqual(j["files"][0]["matched"], 2)
                self.assertEqual(j["summary"]["confirmed"], 2)
                j = await (await c.get("/api/qsos?sort=qsl", headers=h)).json()
                self.assertEqual(j["items"][0]["qsl"][0]["via"], "direct mail")
                text = await (await c.get("/api/log.adi?all=1", headers=h)).text()
                self.assertIn("<QSL_RCVD:1>Y", text)
                r = await c.post("/api/import/qsl?name=x.adi", data="<EOH>", headers=h)
                self.assertEqual((await r.json())["files"][0]["confirmations"], 0)
                j = await (await c.delete("/api/qsl", headers=h)).json()
                self.assertEqual(j["removed"], 3)
                j = await (await c.get("/api/qsl", headers=h)).json()
                self.assertEqual(j["cards"], 0)
                self.assertTrue(any("QSL import q.adi" in e for e in eng.events))

                # card images ride along with the ADIF and open from the QSL badge
                from aiohttp import FormData
                fd = FormData()
                fd.add_field("file", QSL_ADIF.replace(
                    "<QSLMSG:11>direct mail", "<QSLMSG:11>direct mail <APP_HAMQSL_CARD:9>g0rvy.png"),
                    filename="cards.adi")
                fd.add_field("file", b"\x89PNG fake", filename="g0rvy.png")
                fd.add_field("file", b"x", filename="../../evil.html")
                j = await (await c.post("/api/import/qsl", data=fd, headers=h)).json()
                self.assertEqual(j["card_images"], 1)
                self.assertEqual(j["files"][0]["file"], "cards.adi")
                self.assertEqual(len(j["files"]), 2)  # evil.html was read as an (empty) ADIF
                j = await (await c.get("/api/qsos?sort=qsl", headers=h)).json()
                self.assertEqual(j["items"][0]["qsl"][0]["card"], "g0rvy.png")
                r = await c.get("/api/qsl/card/g0rvy.png?token=t0k")
                self.assertEqual((r.status, await r.read()), (200, b"\x89PNG fake"))
                self.assertEqual((await c.get("/api/qsl/card/g0rvy.png")).status, 401)
                self.assertEqual((await c.get("/api/qsl/card/..%2Ft.db?token=t0k")).status, 404)
                self.assertFalse(os.path.exists(os.path.join(eng.cfg["server"]["data_dir"], "evil.html")))
        asyncio.run(go())
