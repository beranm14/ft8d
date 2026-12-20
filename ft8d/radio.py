"""Radio control backends. All methods are blocking; the engine calls them from a thread."""

import glob
import os
import socket
import subprocess
import termios
import threading
import time
import fcntl


class RadioError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code


class Radio:
    name = "none"
    gain_range = None           # (lo, hi) dB when the radio's receive gain can be set
    power_settable = False
    has_meter = False

    def __init__(self, cfg):
        self.cfg = cfg
        self.connected = False
        self.error = None
        self.dial = None
        self.lock = threading.Lock()
        self.gain_db = None
        self.power_pct = None
        self.power_w = float(cfg["radio"].get("power_w") or 0) or None
        self.meter = None

    def open(self):
        self.connected = True

    def close(self):
        self.connected = False

    def drop(self):
        """Forget the connection so that the next open() starts afresh."""
        self.connected = False

    def set_dial(self, hz):
        self.dial = hz
        return hz

    def get_dial(self):
        return self.dial

    def ptt(self, on):
        pass

    def keyed(self):
        """True/False if the radio can tell whether it is transmitting, else None."""
        return None

    def assert_setup(self):
        """Put back the radio settings ft8d depends on; returns what had to be changed."""
        return []

    def get_gain(self):
        return self.gain_db

    def set_gain(self, db):
        raise RadioError("this radio's receive gain cannot be set from ft8d")

    def set_power(self, pct):
        raise RadioError("this radio's output power cannot be set from ft8d")

    def tx_meter(self):
        """While transmitting: {"w": watts, "swr": ratio} as far as the radio measures them."""
        return None

    def info(self):
        return {"backend": self.name, "connected": self.connected, "error": self.error,
                "dial": self.dial, "gain_db": self.gain_db, "gain_range": self.gain_range,
                "power_w": self.power_w, "power_pct": self.power_pct,
                "power_settable": self.power_settable, "meter": self.meter}


class NoRadio(Radio):
    """No CAT. The dial is whatever you set by hand; PTT must be VOX."""
    name = "none"


class SimRadio(Radio):
    name = "sim"
    gain_range = (0, 99)
    power_settable = True
    has_meter = True

    def __init__(self, cfg):
        super().__init__(cfg)
        self.gain_db = 54
        self.power_pct = 100.0
        self.max_w = self.power_w or 5.0
        self.power_w = self.max_w

    def set_gain(self, db):
        self.gain_db = int(db)
        return self.gain_db

    def set_power(self, pct):
        self.power_pct = float(pct)
        self.power_w = round(self.max_w * self.power_pct / 100, 1)
        return self.power_pct

    def tx_meter(self):
        return {"w": self.power_w, "swr": 1.1}


class QmxRadio(Radio):
    """QRP Labs QMX/QDX over its CDC-ACM port, Kenwood-style CAT.

    Rules:
      * never send CR/LF - a carriage return drops the radio into its terminal menu;
      * QMX only: the sideband (Q1) is invisible to Kenwood CAT and can be left at LSB
        by a band change, which makes the receiver deaf to FT8 - so it is asserted to
        USB (Q10) after every frequency change, with DATA mode (MD6). The QDX's
        Q-parameters mean other things, so nothing beyond FA/FR/FT/TX/RX/AG is sent to it;
      * receive and transmit both stay on VFO A (FR0, FT0), the only VFO ft8d tunes;
        FR/FT are read first, and never set on a radio that does not answer them;
      * receive gain is per band and lasts until the radio is power-cycled: AG on the
        QDX (where "AG0;" is a set, not the Kenwood read), RG on the QMX (whose AG is
        the headphone volume);
      * neither radio can set its output power (it follows the supply voltage); the
        QMX measures it (PC, tenths of a watt) and SWR (SW) while transmitting."""
    name = "qmx"
    gain_range = (0, 99)

    def __init__(self, cfg):
        super().__init__(cfg)
        self.port = cfg["radio"].get("port", "auto")
        self.fd = None
        self.model = None
        self.firmware = None
        self.vfo_cmds = ()

    def _find_port(self):
        if self.port and self.port != "auto":
            return self.port
        for pat in ("/dev/serial/by-id/*QRP_Labs*", "/dev/serial/by-id/*QMX*", "/dev/ttyACM*"):
            c = sorted(glob.glob(pat))
            if c:
                return c[0]
        raise RadioError("no QMX serial port found (is it plugged in and powered?)")

    def open(self):
        with self.lock:
            self._close()
            port = self._find_port()
            try:
                fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            except OSError as e:
                raise RadioError(f"cannot open {port}: {e.strerror}") from None
            try:
                fcntl.ioctl(fd, termios.TIOCEXCL)
            except OSError:
                pass
            try:
                attrs = termios.tcgetattr(fd)
                cc = list(attrs[6])
                cc[termios.VMIN] = 0
                cc[termios.VTIME] = 0
                termios.tcsetattr(fd, termios.TCSANOW,
                                  [0, 0, termios.CS8 | termios.CREAD | termios.CLOCAL, 0,
                                   attrs[4], attrs[5], cc])
                termios.tcflush(fd, termios.TCIOFLUSH)
            except (OSError, termios.error) as e:
                os.close(fd)
                raise RadioError(f"cannot set up {port}: {e}") from None
            self.fd = fd
            r = self._ask("FA;")
            if not r.startswith("FA"):
                self._close()
                raise RadioError(f"no CAT answer on {port} (radio in terminal mode? "
                                 "power-cycle it; is WSJT-X holding the port?)")
            self.dial = int(r[2:-1])
            vn = self._ask("VN;")
            self.firmware = vn[2:-1] if vn.startswith("VN") else None
            self.model = "QMX" if "QMX" in vn else "QDX" if vn.startswith("VN") else "unknown"
            self.has_meter = self.model == "QMX"
            self.vfo_cmds = tuple(c for c in ("FR", "FT") if self._vfo_of(c) is not None)
            self.connected = True
            self.error = None
            self._read_gain()

    def info(self):
        return {**super().info(), "model": self.model, "firmware": self.firmware}

    def _gain_cmd(self):
        return "RG" if self.model == "QMX" else "AG"

    def _read_gain(self):
        c = self._gain_cmd()
        r = self._ask(c + ";")
        if r.startswith(c) and r.endswith(";") and r[2:-1].isdigit():
            self.gain_db = int(r[2:-1])
        return self.gain_db

    def get_gain(self):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            return self._read_gain()

    def set_gain(self, db):
        lo, hi = self.gain_range
        db = int(db)
        if not lo <= db <= hi:
            raise RadioError(f"gain must be {lo}-{hi} dB")
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            self._send(f"{self._gain_cmd()}{db};")
            time.sleep(0.1)
            if self._read_gain() != db:
                raise RadioError(f"gain did not take: asked {db} dB, radio says {self.gain_db}")
            return db

    def tx_meter(self):
        if not self.has_meter:
            return None
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            pc, sw = self._ask("PC;", timeout=0.5), self._ask("SW;", timeout=0.5)
        w = int(pc[2:-1]) / 10 if pc.startswith("PC") and pc[2:-1].isdigit() else None
        swr = int(sw[2:-1]) / 100 if sw.startswith("SW") and sw[2:-1].isdigit() else None
        return {"w": w, "swr": swr} if w is not None or swr is not None else None

    def _close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
        self.fd = None
        self.connected = False

    def close(self):
        with self.lock:
            self._close()

    def drop(self):
        self.close()

    def _send(self, cmd):
        assert "\r" not in cmd and "\n" not in cmd
        try:
            os.write(self.fd, cmd.encode())
        except (OSError, TypeError) as e:
            self._close()
            raise RadioError(f"CAT write failed: {e}") from None

    def _ask(self, cmd, timeout=1.0):
        try:
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except (OSError, termios.error, TypeError) as e:
            self._close()
            raise RadioError(f"CAT port gone: {e}") from None
        self._send(cmd)
        buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                chunk = os.read(self.fd, 256)
            except BlockingIOError:
                chunk = b""
            except OSError as e:
                self._close()
                raise RadioError(f"CAT read failed: {e}") from None
            if chunk:
                buf += chunk
                if b";" in buf:
                    break
            else:
                time.sleep(0.01)
        return buf.replace(b"\0", b"").decode(errors="replace").strip()

    def _vfo_of(self, cmd):
        r = self._ask(cmd + ";")
        return r[2] if len(r) == 4 and r.startswith(cmd) and r[2].isdigit() and r[3] == ";" else None

    def _put(self, cmd, want, label, names):
        """Read cmd, set it to want if it differs, verify. Returns a change note or None."""
        r = self._ask(cmd + ";")
        if r == f"{cmd}{want};":
            return None
        if not (r.startswith(cmd) and r.endswith(";")):
            return None
        self._send(f"{cmd}{want};")
        time.sleep(0.1)
        got = self._ask(cmd + ";")
        if got != f"{cmd}{want};":
            raise RadioError(f"{label} stuck at {got!r}, wanted {cmd}{want}")
        old = r[len(cmd):-1]
        return f"{label} {names.get(old, old)} → {names.get(want, want)}"

    def _assert_setup(self):
        vfos = {"0": "VFO A", "1": "VFO B", "2": "memory"}
        before = {c: self._vfo_of(c) for c in self.vfo_cmds}
        notes = []
        for c, was in before.items():
            label = "RX" if c == "FR" else "TX"
            self._put(c, "0", label, vfos)
            if was not in (None, "0"):
                notes.append(f"{label} {vfos.get(was, was)} → VFO A")
        if self.model == "QMX":
            notes.append(self._put("MD", "6", "mode", {"1": "LSB", "2": "USB", "3": "CW",
                                                       "4": "FM", "5": "AM", "6": "DIGI",
                                                       "7": "CW-R", "9": "DIGI-R"}))
            notes.append(self._put("Q1", "0", "sideband", {"0": "USB", "1": "LSB"}))
        return [n for n in notes if n]

    def assert_setup(self):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            return self._assert_setup()

    def set_dial(self, hz):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            qmx = self.model == "QMX"
            for c in self.vfo_cmds:
                self._put(c, "0", "RX" if c == "FR" else "TX", {})
            if qmx:
                self._send("MD6;")
            self._send(f"FA{int(hz):011d};")
            time.sleep(0.15)
            r = self._ask("FA;")
            if r != f"FA{int(hz):011d};":
                raise RadioError(f"dial did not take: asked {hz}, radio says {r!r}")
            if qmx and self._ask("Q1;") != "Q10;":
                self._send("Q10;")
                time.sleep(0.1)
                sb = self._ask("Q1;")
                if sb != "Q10;":
                    raise RadioError(f"sideband stuck at {sb!r}, wanted Q10 (USB)")
            self.dial = int(hz)
            return self.dial

    def get_dial(self):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            r = self._ask("FA;")
            if not r.startswith("FA") or not r.endswith(";"):
                raise RadioError(f"bad FA reply {r!r}")
            self.dial = int(r[2:-1])
            return self.dial

    def keyed(self):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            r = self._ask("TQ;", timeout=0.5)
            return {"TQ1;": True, "TQ0;": False}.get(r)

    def ptt(self, on):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            self._send("TX;" if on else "RX;")
            if not on:
                time.sleep(0.05)
                if self._ask("TQ;", timeout=0.5) == "TQ1;":
                    self._send("RX;")


class HamlibRadio(Radio):
    """Any rig hamlib supports, through rigctld's TCP protocol.

    open() only reports connected once the radio itself has answered: rigctld can
    answer the frequency from its cache while CAT is dead. A rigctld that ft8d started
    is restarted when it has died, after RESTART_AFTER failed opens in a row, or at once
    when the radio rejects a plain read (STALE): hamlib 4.5 that opened the rig while the
    radio was off keeps answering RPRT -9 after the radio is back, and a fresh one works."""
    name = "hamlib"
    TIMEOUT = 3.0
    RESTART_AFTER = 3
    DEAD_LINK = {-5, -6, -8, -13, -14}
    STALE = {-9}          # RIG_ERJCTED from a read that the radio answers when hamlib is fresh
    START_WAIT = 15.0     # rigctld listens only after its first try to open the rig (slow when the radio is off)

    def __init__(self, cfg):
        super().__init__(cfg)
        host, _, port = cfg["radio"]["rigctld"].rpartition(":")
        self.addr = (host or "127.0.0.1", int(port or 4532))
        self.sock = None
        self.proc = None
        self.mode = cfg["radio"].get("hamlib_mode", "PKTUSB")
        self.fails = 0
        self.restarts = 0
        self.restart_note = None

    def _start_rigctld(self, args):
        self.proc = subprocess.Popen(["rigctld", "-T", self.addr[0], "-t", str(self.addr[1])]
                                     + list(args), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + self.START_WAIT
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                socket.create_connection(self.addr, timeout=0.5).close()
                return
            except OSError:
                time.sleep(0.1)

    def _stop_rigctld(self):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None

    def _ensure_rigctld(self):
        args = self.cfg["radio"].get("rigctld_args") or []
        if not args:
            return
        if self.proc is not None and self.proc.poll() is not None:
            self.restart_note = f"rigctld had exited (code {self.proc.returncode}): restarted it"
            self.proc = None
            self.restarts += 1
        elif self.proc is not None and self.fails >= self.RESTART_AFTER:
            self.restart_note = (f"rigctld got no answer from the radio {self.fails} times "
                                 "in a row: restarted it")
            self._stop_rigctld()
            self.restarts += 1
            self.fails = 0
        if self.proc is None:
            self._start_rigctld(args)

    def _drop(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None
        self.connected = False

    def drop(self):
        with self.lock:
            self._drop()

    def _optional(self, line):
        """The reply, or None when the rig does not support it; a radio that does not
        answer is an error."""
        try:
            return self._cmd(line)
        except RadioError as e:
            if self.sock is None or e.code in self.DEAD_LINK:
                raise
            return None

    def open(self):
        with self.lock:
            self._drop()
            self._ensure_rigctld()
            try:
                self.sock = socket.create_connection(self.addr, timeout=self.TIMEOUT)
            except OSError as e:
                if self.proc is None or self.proc.poll() is not None:
                    self.fails += 1  # our own rigctld still starting up is not a failure of it
                raise RadioError(f"rigctld at {self.addr[0]}:{self.addr[1]}: {e}") from None
            self.sock.settimeout(self.TIMEOUT)
            try:
                self.dial = int(float(self._cmd("f").splitlines()[0]))
                pwr = self._optional("l RFPOWER")
                self.power_settable = pwr is not None
                if pwr is not None:
                    self.power_pct = round(float(pwr.splitlines()[0]) * 100, 1)
                    self.power_w = None
                    self._power_watts()
                self.has_meter = self._optional("l RFPOWER_METER_WATTS") is not None
                self._optional("t")
            except (RadioError, ValueError, IndexError) as e:
                self._drop()
                self.fails += 1
                if getattr(e, "code", None) in self.STALE:
                    self.fails = max(self.fails, self.RESTART_AFTER)
                raise RadioError(f"the radio does not answer CAT through rigctld ({e})") from None
            self.fails = 0
            self.connected = True
            self.error = None

    def close(self):
        with self.lock:
            self._drop()
            self._stop_rigctld()

    def info(self):
        return {**super().info(), "rigctld_restarts": self.restarts}

    def _cmd(self, line):
        if not self.sock:
            raise RadioError("not connected")
        try:
            self.sock.sendall((line + "\n").encode())
            data = b""
            while not data.endswith(b"\n"):
                chunk = self.sock.recv(1024)
                if not chunk:
                    raise OSError("rigctld closed the connection")
                data += chunk
        except OSError as e:
            self._drop()
            raise RadioError(f"{line!r}: {e or 'timed out'}") from None
        text = data.decode().strip()
        if text.startswith("RPRT") and text != "RPRT 0":
            try:
                code = int(text.split()[1])
            except (IndexError, ValueError):
                code = None
            raise RadioError(f"rigctld: {line!r} -> {text}", code=code)
        return text

    def set_dial(self, hz):
        with self.lock:
            if self.mode:
                self._cmd(f"M {self.mode} 0")
            self._cmd(f"F {int(hz)}")
            self.dial = int(hz)
            return self.dial

    def get_dial(self):
        with self.lock:
            self.dial = int(float(self._cmd("f").splitlines()[0]))
            return self.dial

    def ptt(self, on):
        with self.lock:
            self._cmd(f"T {1 if on else 0}")

    def keyed(self):
        with self.lock:
            r = self._optional("t")
        return None if r is None else r.splitlines()[0].strip() not in ("", "0")

    def _power_watts(self):
        try:
            mw = self._cmd(f"\\power2mW {self.power_pct / 100:.3f} {self.dial or 14074000} "
                           f"{self.mode or 'PKTUSB'}")
            self.power_w = round(int(mw.splitlines()[0]) / 1000, 1)
        except (RadioError, ValueError, IndexError):
            pass

    def _meter_watts(self):
        return float(self._cmd("l RFPOWER_METER_WATTS").splitlines()[0])

    def set_power(self, pct):
        pct = float(pct)
        if not 1 <= pct <= 100:
            raise RadioError("power must be 1-100 %")
        with self.lock:
            self._cmd(f"L RFPOWER {pct / 100:.3f}")
            self.power_pct = round(float(self._cmd("l RFPOWER").splitlines()[0]) * 100, 1)
            self._power_watts()
            return self.power_pct

    def tx_meter(self):
        if not self.has_meter:
            return None
        with self.lock:
            w = self._meter_watts()
            try:
                swr = float(self._cmd("l SWR").splitlines()[0])
            except (RadioError, ValueError, IndexError):
                swr = None
        return {"w": round(w, 1), "swr": round(swr, 2) if swr else None}


def make_radio(cfg):
    b = cfg["radio"]["backend"]
    return {"qmx": QmxRadio, "hamlib": HamlibRadio, "none": NoRadio, "sim": SimRadio}[b](cfg)
