"""A pseudo-terminal that answers like a QMX's Kenwood CAT, for testing QmxRadio."""

import os
import pty
import threading


class FakeQmx:
    def __init__(self, sideband="1", model="QMX", vfo="0", vfo_cmds=True):
        self.model = model
        self.master, slave = pty.openpty()
        self.path = os.ttyname(slave)
        self.slave = slave
        self.fa = 7_074_000
        self.md = "6"
        self.q1 = sideband          # starts on LSB to exercise the Q10 assertion
        self.fr = self.ft = vfo     # "1" = VFO B, as a front-panel A/B press leaves it
        self.vfo_cmds = vfo_cmds
        self.tx = False
        self.ag = 54                # QDX: receive gain; QMX: headphone volume
        self.rg = 60                # QMX: receive gain
        self.log = []
        self.saw_crlf = False
        threading.Thread(target=self._run, daemon=True).start()

    def _reply(self, cmd):
        self.log.append(cmd)
        if cmd == "FA":
            return f"FA{self.fa:011d};"
        if cmd.startswith("FA"):
            self.fa = int(cmd[2:])
        elif cmd in ("FR", "FT") and self.vfo_cmds:
            return f"{cmd}{getattr(self, cmd.lower())};"
        elif cmd.startswith("FR") and self.vfo_cmds:
            self.fr = self.ft = cmd[2:]     # like the real QMX: FR moves TX along with RX
        elif cmd.startswith("FT") and self.vfo_cmds:
            self.ft = cmd[2:]
        elif cmd == "MD":
            return f"MD{self.md};"
        elif cmd.startswith("MD"):
            self.md = cmd[2:]
        elif cmd == "VN":
            return "VN1_04_007QMX;" if self.model == "QMX" else "VN1_10;"
        elif cmd == "Q1":
            return f"Q1{self.q1}\0;"
        elif cmd.startswith("Q1"):
            self.q1 = cmd[2:]
        elif cmd == "TX":
            self.tx = True
        elif cmd == "RX":
            self.tx = False
        elif cmd == "TQ":
            return f"TQ{int(self.tx)};"
        elif cmd == "AG" and self.model == "QDX":
            return f"AG{self.ag:02d};"
        elif cmd.startswith("AG") and self.model == "QDX":
            self.ag = int(cmd[2:])
        elif cmd == "RG" and self.model == "QMX":
            return f"RG{self.rg:03d};"
        elif cmd.startswith("RG") and self.model == "QMX":
            self.rg = int(cmd[2:])
        elif cmd == "PC" and self.model == "QMX":
            return "PC45;" if self.tx else "PC0;"
        elif cmd == "SW" and self.model == "QMX":
            return "SW121;" if self.tx else "SW;"
        else:
            return "?;"
        return None

    def _run(self):
        buf = b""
        while True:
            try:
                data = os.read(self.master, 256)
            except OSError:
                return
            if b"\r" in data or b"\n" in data:
                self.saw_crlf = True
            buf += data
            while b";" in buf:
                cmd, _, buf = buf.partition(b";")
                r = self._reply(cmd.decode())
                if r:
                    os.write(self.master, r.encode())
