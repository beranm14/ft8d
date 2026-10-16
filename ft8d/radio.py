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
    pass


class Radio:
    name = "none"

    def __init__(self, cfg):
        self.cfg = cfg
        self.connected = False
        self.error = None
        self.dial = None
        self.lock = threading.Lock()

    def open(self):
        self.connected = True

    def close(self):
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

    def info(self):
        return {"backend": self.name, "connected": self.connected, "error": self.error,
                "dial": self.dial}


class NoRadio(Radio):
    """No CAT. The dial is whatever you set by hand; PTT must be VOX."""
    name = "none"


class SimRadio(Radio):
    name = "sim"


class QmxRadio(Radio):
    """QRP Labs QMX/QDX over its CDC-ACM port, Kenwood-style CAT.

    Rules:
      * never send CR/LF - a carriage return drops the radio into its terminal menu;
      * QMX only: the sideband (Q1) is invisible to Kenwood CAT and can be left at LSB
        by a band change, which makes the receiver deaf to FT8 - so it is asserted to
        USB (Q10) after every frequency change, with DATA mode (MD6). The QDX's
        Q-parameters mean other things, so nothing beyond FA/TX/RX is sent to it."""
    name = "qmx"

    def __init__(self, cfg):
        super().__init__(cfg)
        self.port = cfg["radio"].get("port", "auto")
        self.fd = None
        self.model = None
        self.firmware = None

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
            attrs = termios.tcgetattr(fd)
            cc = list(attrs[6])
            cc[termios.VMIN] = 0
            cc[termios.VTIME] = 0
            termios.tcsetattr(fd, termios.TCSANOW,
                              [0, 0, termios.CS8 | termios.CREAD | termios.CLOCAL, 0,
                               attrs[4], attrs[5], cc])
            termios.tcflush(fd, termios.TCIOFLUSH)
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
            self.connected = True
            self.error = None

    def info(self):
        return {**super().info(), "model": self.model, "firmware": self.firmware}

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

    def _send(self, cmd):
        assert "\r" not in cmd and "\n" not in cmd
        try:
            os.write(self.fd, cmd.encode())
        except (OSError, TypeError) as e:
            self._close()
            raise RadioError(f"CAT write failed: {e}") from None

    def _ask(self, cmd, timeout=1.0):
        termios.tcflush(self.fd, termios.TCIFLUSH)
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

    def set_dial(self, hz):
        with self.lock:
            if self.fd is None:
                raise RadioError("not connected")
            qmx = self.model == "QMX"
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
    """Any rig hamlib supports, through rigctld's TCP protocol."""
    name = "hamlib"

    def __init__(self, cfg):
        super().__init__(cfg)
        host, _, port = cfg["radio"]["rigctld"].rpartition(":")
        self.addr = (host or "127.0.0.1", int(port or 4532))
        self.sock = None
        self.proc = None
        self.mode = cfg["radio"].get("hamlib_mode", "PKTUSB")

    def open(self):
        with self.lock:
            args = self.cfg["radio"].get("rigctld_args") or []
            if args and (self.proc is None or self.proc.poll() is not None):
                self.proc = subprocess.Popen(["rigctld", "-T", self.addr[0], "-t", str(self.addr[1])]
                                             + list(args), stdout=subprocess.DEVNULL,
                                             stderr=subprocess.DEVNULL)
                time.sleep(1.5)
            try:
                self.sock = socket.create_connection(self.addr, timeout=3)
            except OSError as e:
                raise RadioError(f"rigctld at {self.addr[0]}:{self.addr[1]}: {e}") from None
            self.sock.settimeout(3)
            self.connected = True
            self.error = None
        self.dial = self.get_dial()

    def close(self):
        with self.lock:
            if self.sock:
                self.sock.close()
            self.sock = None
            self.connected = False
            if self.proc:
                self.proc.terminate()
                self.proc = None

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
            self.sock = None
            self.connected = False
            raise RadioError(str(e)) from None
        text = data.decode().strip()
        if text.startswith("RPRT") and text != "RPRT 0":
            raise RadioError(f"rigctld: {line!r} -> {text}")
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


def make_radio(cfg):
    b = cfg["radio"]["backend"]
    return {"qmx": QmxRadio, "hamlib": HamlibRadio, "none": NoRadio, "sim": SimRadio}[b](cfg)
