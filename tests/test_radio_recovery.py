"""CAT that does not answer: no connect/disconnect event loop, backoff, rigctld restarts."""

import asyncio
import os
import socket
import sys
import tempfile
import time
import unittest
from unittest import mock

from ft8d import config
from ft8d.radio import HamlibRadio, RadioError
from tests.fake_rigctld import CAT_DEAD, HANG, HEALTHY, FakeRigctld

TESTS = os.path.dirname(os.path.abspath(__file__))


def hamlib_cfg(addr, args=()):
    cfg = config.load()
    cfg["radio"].update(backend="hamlib", rigctld=addr, rigctld_args=list(args))
    return cfg


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fast:
    def setUp(self):
        p = mock.patch.object(HamlibRadio, "TIMEOUT", 0.2, create=True)
        p.start()
        self.addCleanup(p.stop)


class HamlibOpenTests(Fast, unittest.TestCase):
    def radio(self, replies):
        rig = FakeRigctld(replies)
        r = HamlibRadio(hamlib_cfg(rig.addr))
        self.addCleanup(rig.close)
        self.addCleanup(r.close)
        return r

    def test_probe_timeout_is_not_connected(self):
        r = self.radio(CAT_DEAD)
        with self.assertRaises(RadioError) as cm:
            r.open()
        self.assertIn("does not answer CAT", str(cm.exception))
        self.assertFalse(r.connected)
        self.assertIsNone(r.sock)

    def test_rprt_timeout_on_frequency_is_not_connected(self):
        r = self.radio({**HEALTHY, "f": "RPRT -5"})
        self.assertRaises(RadioError, r.open)
        self.assertFalse(r.connected)

    def test_dead_link_code_on_optional_probe_is_not_connected(self):
        r = self.radio({**HEALTHY, "l RFPOWER": "RPRT -6"})
        self.assertRaises(RadioError, r.open)
        self.assertFalse(r.connected)

    def test_unsupported_probes_are_fine(self):
        r = self.radio({"f": "7074000", "t": "0"})
        r.open()
        self.assertTrue(r.connected)
        self.assertEqual(r.dial, 7_074_000)
        self.assertFalse(r.power_settable)
        self.assertFalse(r.has_meter)
        self.assertIs(r.keyed(), False)

    def test_healthy_rig(self):
        r = self.radio(HEALTHY)
        r.open()
        self.assertTrue(r.connected)
        self.assertTrue(r.power_settable)
        self.assertEqual((r.power_pct, r.power_w), (50.0, 5.0))
        self.assertIsNone(r.error)

    def test_reopen_does_not_leak_the_old_socket(self):
        r = self.radio(HEALTHY)
        r.open()
        old = r.sock
        r.open()
        self.assertEqual(old.fileno(), -1)
        r.drop()
        self.assertFalse(r.connected)


class EngineRadioLoopTests(Fast, unittest.TestCase):
    """The 2026-12-15 bug: a G90 that stopped answering CAT behind a live rigctld gave
    "Radio connected" + "Radio: not connected" every 13 s, about 6,500 lines a day."""

    def run_loop(self, rig, sleeps, script=None):
        from ft8d import engine as eng
        with tempfile.TemporaryDirectory() as d:
            cfg = hamlib_cfg(rig.addr)
            cfg["server"]["data_dir"] = d
            cfg["audio"]["backend"] = "sim"
            e = eng.Engine(cfg)
            delays = []
            real_sleep = asyncio.sleep

            async def fake_sleep(t, *a, **kw):
                if t in (0, None):
                    return await real_sleep(0)
                delays.append(t)
                if script and len(delays) in script:
                    script[len(delays)](rig, e)
                if len(delays) >= sleeps:
                    raise asyncio.CancelledError
                await real_sleep(0)

            async def run():
                with mock.patch("ft8d.engine.asyncio.sleep", fake_sleep):
                    try:
                        await e.radio_loop()
                    except asyncio.CancelledError:
                        pass
            asyncio.run(run())
            e.radio.close()
            return e, delays

    def texts(self, e, prefix):
        return [x["text"] for x in e.events if x["text"].startswith(prefix)]

    def test_dead_cat_logs_once_and_backs_off(self):
        rig = FakeRigctld(CAT_DEAD)
        try:
            e, delays = self.run_loop(rig, 12)
        finally:
            rig.close()
        self.assertEqual(self.texts(e, "Radio connected"), [])
        self.assertEqual(len(self.texts(e, "Radio")), 1, self.texts(e, "Radio"))
        self.assertFalse(e.radio.connected)
        self.assertEqual(delays[:4], [10, 20, 30, 60])
        self.assertEqual(set(delays[4:]), {60})
        self.assertIn("does not answer CAT", e.radio.error)

    def test_still_down_goes_to_the_journal_rarely(self):
        rig = FakeRigctld(CAT_DEAD)
        try:
            with self.assertLogs("ft8d", "INFO") as logs:
                self.run_loop(rig, 12)
        finally:
            rig.close()
        still = [x for x in logs.output if "still down" in x]
        self.assertEqual(len(still), 1, still)   # same message, well within RADIO_QUIET_LOG_S

    def test_radio_back_then_lost_again(self):
        def heal(rig, e):
            rig.replies = dict(HEALTHY)

        def kill(rig, e):
            rig.replies = {k: HANG for k in HEALTHY}

        rig = FakeRigctld(CAT_DEAD)
        try:
            e, delays = self.run_loop(rig, 12, {3: heal, 6: kill})
        finally:
            rig.close()
        radio = [x["text"] for x in e.events if x["text"].startswith("Radio")]
        self.assertEqual(len(radio), 3, radio)
        self.assertTrue(radio[0].startswith("Radio: "))
        self.assertRegex(radio[1], r"^Radio connected \(hamlib\) after \d+ s without CAT")
        self.assertTrue(radio[2].startswith("Radio lost: "))
        self.assertFalse(e.radio.connected)
        self.assertEqual(delays[:3], [10, 20, 30])


class RigctldRestartTests(Fast, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        exe = os.path.join(d, "rigctld")
        with open(exe, "w") as f:
            f.write(f"#!/bin/sh\nexec {sys.executable} {os.path.join(TESTS, 'fake_rigctld.py')} \"$@\"\n")
        os.chmod(exe, 0o755)
        self.state = os.path.join(d, "state")
        env = {"PATH": d + os.pathsep + os.environ["PATH"], "FAKE_RIGCTLD_STATE": self.state,
               "PYTHONPATH": os.path.dirname(TESTS)}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)

    def pids(self):
        with open(self.state + ".pids") as f:
            return [int(x) for x in f.read().split()]

    def test_hung_rigctld_is_restarted_after_three_failed_opens(self):
        with open(self.state, "w") as f:
            f.write("hang ok")
        r = HamlibRadio(hamlib_cfg(f"127.0.0.1:{free_port()}", ["-m", "3088"]))
        try:
            for _ in range(HamlibRadio.RESTART_AFTER):
                self.assertRaises(RadioError, r.open)
            self.assertEqual(len(self.pids()), 1)
            r.open()
            self.assertTrue(r.connected)
            self.assertEqual(r.restarts, 1)
            self.assertIn("restarted", r.restart_note)
            first, second = self.pids()
            self.assertNotEqual(first, second)
            time.sleep(0.1)
            with self.assertRaises(ProcessLookupError):
                os.kill(first, 0)
        finally:
            r.close()
        self.assertIsNone(r.proc)

    def test_rejected_read_restarts_rigctld_at_the_next_open(self):
        """2026-12-20: the G90 switched back on, but the rigctld started while it was off
        answered 'f' -> RPRT -9 until ft8d restarted it 2-3 retries (10-15 min) later."""
        with open(self.state, "w") as f:
            f.write("rejected ok")
        r = HamlibRadio(hamlib_cfg(f"127.0.0.1:{free_port()}", ["-m", "3088"]))
        try:
            with self.assertRaises(RadioError) as cm:
                r.open()
            self.assertIn("RPRT -9", str(cm.exception))
            r.open()
            self.assertTrue(r.connected)
            self.assertEqual((r.restarts, len(self.pids())), (1, 2))
        finally:
            r.close()

    def test_rigctld_still_starting_is_not_counted_as_failing(self):
        with open(self.state, "w") as f:
            f.write("slow")
        r = HamlibRadio(hamlib_cfg(f"127.0.0.1:{free_port()}", ["-m", "3088"]))
        try:
            with mock.patch.object(HamlibRadio, "START_WAIT", 0.1):
                for _ in range(HamlibRadio.RESTART_AFTER):
                    self.assertRaises(RadioError, r.open)   # connection refused: not listening yet
            self.assertEqual(r.fails, 0)
            time.sleep(0.8)
            r.open()
            self.assertTrue(r.connected)
            self.assertEqual((r.restarts, len(self.pids())), (0, 1))
        finally:
            r.close()

    def test_rigctld_that_exited_is_started_again(self):
        with open(self.state, "w") as f:
            f.write("ok")
        r = HamlibRadio(hamlib_cfg(f"127.0.0.1:{free_port()}", ["-m", "3088"]))
        try:
            r.open()
            r.proc.kill()
            r.proc.wait()
            r.drop()
            r.open()
            self.assertTrue(r.connected)
            self.assertEqual(len(self.pids()), 2)
            self.assertIn("exited", r.restart_note)
        finally:
            r.close()


if __name__ == "__main__":
    unittest.main()
