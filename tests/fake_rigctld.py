"""A TCP server that answers like hamlib's rigctld, for testing HamlibRadio.

`replies` maps a command (its first word, or the whole line) to the reply text, or to
HANG to never answer, which is what rigctld does while it waits for a radio that does
not answer CAT. Run as a script it stands in for the rigctld binary:
    fake_rigctld.py -T host -t port ...   (behaviour from $FAKE_RIGCTLD_STATE, see main)
"""

import os
import socket
import sys
import threading
import time

HANG = object()
HEALTHY = {"f": "14074000", "F": "RPRT 0", "M": "RPRT 0", "T": "RPRT 0", "t": "0",
           "l RFPOWER": "0.500000", "L": "RPRT 0", "l RFPOWER_METER_WATTS": "0",
           "\\power2mW": "5000", "l SWR": "1.0"}
CAT_DEAD = {"f": "14074000", "l RFPOWER": HANG}


class FakeRigctld:
    def __init__(self, replies=None, host="127.0.0.1", port=0):
        self.replies = dict(HEALTHY if replies is None else replies)
        self.log = []
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, port))
        self.srv.listen(8)
        self.addr = f"{host}:{self.srv.getsockname()[1]}"
        self.conns = []
        threading.Thread(target=self._accept, daemon=True).start()

    def reply(self, line):
        if line in self.replies:
            return self.replies[line]
        return self.replies.get(line.split(" ", 1)[0], "RPRT -11")

    def _accept(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            self.conns.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c):
        buf = b""
        with c:
            while True:
                try:
                    data = c.recv(1024)
                except OSError:
                    return
                if not data:
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    line = line.decode().strip()
                    self.log.append(line)
                    r = self.reply(line)
                    if r is HANG:
                        continue
                    try:
                        c.sendall((r + "\n").encode())
                    except OSError:
                        return

    def close(self):
        self.srv.close()
        for c in self.conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass


def main(argv):
    """As a rigctld stand-in: the state file holds one behaviour per start ("hang",
    "dead", "ok", "rejected" = 'f' answers RPRT -9 like a hamlib that opened the rig while
    the radio was off, "slow" = ok but listens only after 0.6 s); each start takes the next
    word and appends its pid to <state>.pids."""
    host, port = argv[argv.index("-T") + 1], int(argv[argv.index("-t") + 1])
    state = os.environ["FAKE_RIGCTLD_STATE"]
    with open(state) as f:
        modes = f.read().split()
    with open(state + ".pids", "a+") as f:
        f.seek(0)
        n = len(f.read().split())
        f.write(f"{os.getpid()}\n")
    mode = modes[min(n, len(modes) - 1)]
    replies = {"hang": {}, "dead": CAT_DEAD, "ok": HEALTHY, "slow": HEALTHY,
               "rejected": {**HEALTHY, "f": "RPRT -9"}}[mode]
    if mode == "hang":
        replies = {k: HANG for k in HEALTHY}
    if mode == "slow":
        time.sleep(0.6)
    FakeRigctld(replies, host, port)
    threading.Event().wait()


if __name__ == "__main__":
    main(sys.argv[1:])
